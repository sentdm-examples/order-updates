from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from .db import record_opt_out
from .errors import explain_code
from .models import Message, MessageEvent, WebhookEvent, utcnow
from .sentclient import DELIVERY_CHANNELS, MessageSnapshot, SentGateway

log = logging.getLogger("order_updates")

RANK = {
    "pending": 0,
    "queued": 1,
    "scheduled": 1,
    "routed": 2,
    "sent": 3,
    "failed": 4,
    "filtered": 4,
    "blocked": 4,
    "cancelled": 4,
    "delivered": 5,
    "read": 6,
}
EVENT_STATUSES = frozenset(RANK) - {"pending"}
STICKY = frozenset({"delivered", "read"})
ROUTE_RESULT = frozenset({"sent", "delivered", "read", "failed", "filtered", "blocked"})
BAD_OUTCOMES = frozenset({"failed", "filtered", "blocked"})
RETRYABLE = frozenset({"error", "failed", "blocked", "filtered", "cancelled"})
FINAL = frozenset({"delivered", "read", "failed", "blocked", "filtered", "cancelled", "error"})
OPT_OUT_CODE = "BUSINESS_004"
POLL_SECONDS = 4
POLL_SCHEDULED_SECONDS = 60
POLL_BACKOFF_STEP = timedelta(minutes=15)
POLL_BACKOFF_MAX_STEPS = 16
MAX_POLL_INTERVAL = timedelta(hours=6)
MAX_POLL_AGE = timedelta(days=3)
POLL_WORKERS = 8
POLL_LIMIT = 24
PRE_ROUTE_CHANNELS = frozenset({"sent", "auto"})


@dataclass(frozen=True)
class EventData:
    status: str
    at: datetime
    channel: str | None = None
    reason_code: str | None = None
    reason: str | None = None
    body: str | None = None
    key: str | None = None


def normalize_channel(value: str | None) -> str | None:
    channel = (value or "").strip().lower()
    return channel or None


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _sort_key(event: MessageEvent) -> tuple[datetime, int, int]:
    return (event.at, RANK.get(event.status, 0), event.id or 0)


def recompute(message: Message, events: Sequence[MessageEvent]) -> None:
    ordered = sorted(events, key=_sort_key)
    if not ordered:
        return

    status: str | None = None
    status_at: datetime | None = None
    for event in ordered:
        if status in STICKY and not (status == "delivered" and event.status == "read"):
            continue
        status, status_at = event.status, event.at
    assert status is not None

    final_channel: str | None = None
    for event in ordered:
        if event.status in ROUTE_RESULT and event.channel in DELIVERY_CHANNELS:
            final_channel = event.channel

    with_body = [event for event in ordered if event.body is not None]
    on_final = [event for event in with_body if event.channel == final_channel]
    pool = on_final or with_body
    chosen = pool[-1] if pool else None

    message.status = status
    message.status_at = status_at
    message.final_channel = final_channel
    message.body = chosen.body if chosen else None
    message.updated_at = utcnow()

    failure = next(
        (event for event in reversed(ordered) if event.status == status and event.status in BAD_OUTCOMES), None
    )
    if failure:
        explained = explain_code(failure.reason_code, failure.reason)
        message.reason_code = explained.code
        message.reason_message = explained.message
        message.reason_fix = explained.fix
    else:
        message.reason_code = message.reason_message = message.reason_fix = None

    if any(event.reason_code == OPT_OUT_CODE and event.status in BAD_OUTCOMES for event in ordered):
        message.order.opted_out = True
        message.order.updated_at = utcnow()
        session = object_session(message)
        if session is not None:
            record_opt_out(session, message.order.phone, message.sent_message_id)


def ingest(session: Session, message: Message, data: EventData) -> bool:
    key = data.key or f"{data.status}@{data.at.astimezone(UTC):%Y-%m-%dT%H:%M:%S}"
    existing = session.scalar(
        select(MessageEvent).where(MessageEvent.message_id == message.id, MessageEvent.dedupe_key == key)
    )
    if existing:
        existing.channel = existing.channel or data.channel
        existing.reason_code = existing.reason_code or data.reason_code
        existing.reason = existing.reason or data.reason
        existing.body = existing.body if existing.body is not None else data.body
    else:
        session.add(
            MessageEvent(
                message_id=message.id,
                dedupe_key=key,
                status=data.status,
                channel=data.channel,
                at=data.at,
                reason_code=data.reason_code,
                reason=data.reason,
                body=data.body,
            )
        )
    session.flush()
    events = session.scalars(select(MessageEvent).where(MessageEvent.message_id == message.id)).all()
    recompute(message, events)
    session.expire(message, ["events"])
    return existing is None


def event_from_payload(raw: dict[str, object], fallback_time: datetime) -> EventData | None:
    payload = raw.get("payload")
    if not isinstance(payload, dict):
        return None
    name = str(raw.get("event") or "")
    status = str(payload.get("message_status") or name.removeprefix("message.")).lower()
    if status not in EVENT_STATUSES:
        return None

    def text(key: str) -> str | None:
        value = payload.get(key)
        return value if isinstance(value, str) and value != "" else None

    at = parse_time(text("updated_at")) or parse_time(str(raw.get("timestamp") or "")) or fallback_time
    body = payload.get("body")
    return EventData(
        status=status,
        at=at,
        channel=normalize_channel(text("channel")),
        reason_code=text("reason_code"),
        reason=text("reason"),
        body=body if isinstance(body, str) else None,
    )


def replay_unmatched(session: Session, message: Message) -> None:
    if not message.sent_message_id:
        return
    pending = session.scalars(
        select(WebhookEvent)
        .where(WebhookEvent.sent_message_id == message.sent_message_id, WebhookEvent.applied.is_(False))
        .order_by(WebhookEvent.received_at)
    ).all()
    for stored in pending:
        try:
            raw = json.loads(stored.payload)
        except ValueError:
            continue
        data = event_from_payload(raw, stored.received_at) if isinstance(raw, dict) else None
        if data:
            ingest(session, message, data)
        stored.applied = True


def snapshot_events(snapshot: MessageSnapshot, now: datetime) -> list[EventData]:
    ordered = sorted((event for event in snapshot.events if event.status in EVENT_STATUSES), key=lambda e: e.at)
    if not ordered:
        if snapshot.status not in EVENT_STATUSES:
            return []
        return [
            EventData(
                status=snapshot.status,
                at=now,
                channel=snapshot.channel,
                reason_code=snapshot.reason_code,
                reason=snapshot.reason,
                body=snapshot.body,
                key=f"{snapshot.status}@poll",
            )
        ]
    latest = ordered[-1]
    return [
        EventData(
            status=event.status,
            at=event.at,
            channel=snapshot.channel if event is latest else None,
            reason_code=event.reason_code or (snapshot.reason_code if event is latest else None),
            reason=event.reason or (snapshot.reason if event is latest else None),
            body=snapshot.body if event is latest else None,
        )
        for event in ordered
    ]


def poll_age(message: Message, now: datetime) -> timedelta:
    return max(now - (message.status_at or message.created_at), timedelta(0))


def poll_interval(message: Message, now: datetime) -> timedelta:
    # The age comes from status_at, which only moves on a transition, so the interval keeps growing
    # while a message sits in one status. last_polled_at moves on every poll and cannot carry it.
    base = timedelta(seconds=POLL_SCHEDULED_SECONDS if message.status == "scheduled" else POLL_SECONDS)
    steps = min(int(poll_age(message, now) / POLL_BACKOFF_STEP), POLL_BACKOFF_MAX_STEPS)
    return min(base * (1 << steps), MAX_POLL_INTERVAL)


def past_max_poll_age(message: Message, now: datetime) -> bool:
    return message.status != "scheduled" and poll_age(message, now) >= MAX_POLL_AGE


def due_for_poll(message: Message, now: datetime) -> bool:
    if not message.sent_message_id or message.status in FINAL or past_max_poll_age(message, now):
        return False
    return message.last_polled_at is None or now - message.last_polled_at >= poll_interval(message, now)


def refresh(session: Session, gateway: SentGateway, messages: Iterable[Message], now: datetime | None = None) -> None:
    now = now or utcnow()
    due = [message for message in messages if due_for_poll(message, now)][:POLL_LIMIT]
    if not due:
        return
    for message in due:
        message.last_polled_at = now
    session.commit()

    def fetch(message: Message) -> MessageSnapshot | None:
        assert message.sent_message_id is not None
        try:
            return gateway.status(message.sent_message_id)
        except Exception:
            log.info("Could not read the status of message %s from Sent.", message.sent_message_id, exc_info=True)
            return None

    with ThreadPoolExecutor(max_workers=min(POLL_WORKERS, len(due))) as pool:
        snapshots = list(pool.map(fetch, due))

    for message, snapshot in zip(due, snapshots, strict=True):
        if snapshot is None:
            continue
        for data in snapshot_events(snapshot, now):
            ingest(session, message, data)
    session.commit()
