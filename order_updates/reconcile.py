from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .db import Database
from .errors import Explained
from .lifecycle import FINAL, POLL_LIMIT, due_for_poll, past_max_poll_age, refresh
from .models import Message, utcnow
from .updates import OrderService

log = logging.getLogger("order_updates")

SWEEP_SECONDS = 60
PENDING_LIMIT = 50
PENDING_GRACE = timedelta(minutes=5)
RESEND_WINDOW = timedelta(hours=1)
STALE_AFTER = timedelta(minutes=10)
OUTCOME_UNKNOWN_CODE = "outcome_unknown"
NO_RECEIPT_CODE = "no_receipt"

OUTCOME_UNKNOWN = Explained(
    "We could not confirm whether Sent accepted this update.",
    "Look for the message in the Sent dashboard before you retry, because a retry can text the customer again.",
    OUTCOME_UNKNOWN_CODE,
)
NO_RECEIPT = Explained(
    "Sent has not reported a delivery result for this update in three days, so the app stopped checking.",
    "Look the message up in the Sent dashboard. A carrier that never sends a receipt can cause this.",
    NO_RECEIPT_CODE,
)


@dataclass
class SweepReport:
    resent: list[str] = field(default_factory=list)
    outcome_unknown: list[str] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)
    no_receipt: list[str] = field(default_factory=list)


def _explain(message: Message, explained: Explained, now: datetime) -> None:
    message.reason_code = explained.code
    message.reason_message = explained.message
    message.reason_fix = explained.fix
    message.updated_at = now


def _recover_pending(session: Session, service: OrderService, now: datetime, report: SweepReport) -> None:
    stuck = session.scalars(
        select(Message)
        .where(
            Message.status == "pending",
            Message.sent_message_id.is_(None),
            Message.updated_at <= now - PENDING_GRACE,
        )
        .order_by(Message.updated_at)
        .limit(PENDING_LIMIT)
        .with_for_update(skip_locked=True)
    ).all()

    # A pending row has no Sent id, so last_polled_at is free to mark that the sweep already sent it
    # once. Each row is claimed or flagged before the single commit that releases the row locks, so a
    # second sweep sees the claim and never sends the same row at the same time.
    resend: list[Message] = []
    for message in stuck:
        if message.last_polled_at is not None and now - message.last_polled_at < PENDING_GRACE:
            continue
        if message.last_polled_at is None and now - message.updated_at < RESEND_WINDOW:
            message.last_polled_at = now
            resend.append(message)
            continue
        message.status = "error"
        message.status_at = now
        _explain(message, OUTCOME_UNKNOWN, now)
        report.outcome_unknown.append(message.id)
    session.commit()

    for message in resend:
        log.warning("Sending update %s again after it was left pending.", message.id)
        service.resend_stuck(session, message)
        report.resent.append(message.id)


def _check_stale(session: Session, service: OrderService, now: datetime, report: SweepReport) -> None:
    stale = session.scalars(
        select(Message)
        .where(
            Message.sent_message_id.is_not(None),
            Message.status.not_in(FINAL),
            func.coalesce(Message.status_at, Message.created_at) <= now - STALE_AFTER,
            or_(Message.reason_code.is_(None), Message.reason_code != NO_RECEIPT_CODE),
        )
        .order_by(func.coalesce(Message.last_polled_at, Message.created_at))
        .limit(POLL_LIMIT)
        .with_for_update(skip_locked=True)
    ).all()

    for message in stale:
        if past_max_poll_age(message, now):
            _explain(message, NO_RECEIPT, now)
            report.no_receipt.append(message.id)
    due = [message for message in stale if due_for_poll(message, now)]
    report.checked.extend(message.id for message in due)
    refresh(session, service.gateway, due, now)
    session.commit()


def sweep(session: Session, service: OrderService, now: datetime) -> SweepReport:
    report = SweepReport()
    _recover_pending(session, service, now, report)
    # Sandbox messages cannot be read back from Sent, so they stay queued on purpose.
    if not service.settings.sent_sandbox:
        _check_stale(session, service, now, report)
    return report


def run_once(db: Database, service: OrderService) -> SweepReport:
    with db.session() as session:
        return sweep(session, service, utcnow())


async def run_forever(db: Database, service: OrderService) -> None:
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        try:
            report = await asyncio.to_thread(run_once, db, service)
        except Exception:
            log.exception("The sweep for stuck updates failed.")
            continue
        if report.resent or report.outcome_unknown or report.no_receipt:
            log.info(
                "Stuck updates: %d sent again, %d marked unknown, %d without a receipt.",
                len(report.resent),
                len(report.outcome_unknown),
                len(report.no_receipt),
            )
