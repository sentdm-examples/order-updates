from __future__ import annotations

import os
import time
from collections.abc import Callable
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from order_updates import reconcile
from order_updates.lifecycle import MAX_POLL_INTERVAL, POLL_SECONDS, due_for_poll, poll_interval
from order_updates.models import Message, utcnow
from order_updates.reconcile import NO_RECEIPT_CODE, OUTCOME_UNKNOWN_CODE, SweepReport, sweep
from order_updates.sentclient import MessageSnapshot, SendRequest, SnapshotEvent

from .conftest import PHONE, Env

ORDER = {
    "customerName": "Maria Lopez",
    "phone": PHONE,
    "summary": "Two pairs of running socks",
    "carrier": "UPS",
    "channelMode": "auto",
}


def sweep_at(env: Env, at: datetime) -> SweepReport:
    with env.state.db.session() as session:
        return sweep(session, env.state.service, at)


def only_message(env: Env) -> Message:
    with env.state.db.session() as session:
        message = session.scalars(select(Message)).one()
        session.expunge(message)
        return message


def strand_pending(env: Env, monkeypatch: pytest.MonkeyPatch) -> datetime:
    """Sent accepts the update, then the write that records its id fails and the process gives up."""
    real_commit = Session.commit

    def commit(self: Session) -> None:
        if env.gateway.sent:
            raise RuntimeError("the database went away")
        real_commit(self)

    monkeypatch.setattr(Session, "commit", commit)
    started = utcnow()
    response = env.client.post("/api/admin/orders", json=ORDER)
    monkeypatch.setattr(Session, "commit", real_commit)

    assert response.status_code == 500
    assert len(env.gateway.sent) == 1
    message = only_message(env)
    assert message.status == "pending"
    assert message.sent_message_id is None
    return started


def dedupe_like_sent(env: Env, monkeypatch: pytest.MonkeyPatch) -> list[SendRequest]:
    """Answer a repeated idempotency key with the first message, as Sent does for 24 hours."""
    attempts: list[SendRequest] = []
    first: dict[str, str] = {}
    send = env.gateway.send

    def deduped(request: SendRequest) -> str:
        attempts.append(request)
        if request.idempotency_key not in first:
            first[request.idempotency_key] = send(request)
        return first[request.idempotency_key]

    monkeypatch.setattr(env.gateway, "send", deduped)
    return attempts


def test_a_stuck_pending_update_is_sent_again_with_the_same_request(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    started = strand_pending(env, monkeypatch)

    assert sweep_at(env, started + timedelta(minutes=1)) == SweepReport()
    assert len(env.gateway.sent) == 1

    report = sweep_at(env, started + timedelta(minutes=10))

    message = only_message(env)
    assert report.resent == [message.id]
    assert env.gateway.sent[1] == env.gateway.sent[0]
    assert message.status == "queued"
    assert message.sent_message_id is not None
    assert message.retry_count == 0


def test_the_customer_is_texted_once_and_a_receipt_that_came_early_is_applied(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = dedupe_like_sent(env, monkeypatch)
    started = strand_pending(env, monkeypatch)

    early = env.webhook("msg-1", "delivered")
    assert early.json()["result"] == "unknown_message"  # type: ignore[attr-defined]

    sweep_at(env, started + timedelta(minutes=10))

    assert len(attempts) == 2
    assert attempts[0] == attempts[1]
    assert len(env.gateway.sent) == 1
    message = only_message(env)
    assert message.sent_message_id == "msg-1"
    assert message.status == "delivered"


def test_the_sweep_sends_a_stuck_update_again_only_once(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    started = strand_pending(env, monkeypatch)
    real_commit = Session.commit

    def commit(self: Session) -> None:
        if len(env.gateway.sent) == 2:
            raise RuntimeError("the database went away again")
        real_commit(self)

    monkeypatch.setattr(Session, "commit", commit)
    first = started + timedelta(minutes=10)
    with pytest.raises(RuntimeError):
        sweep_at(env, first)
    monkeypatch.setattr(Session, "commit", real_commit)
    assert len(env.gateway.sent) == 2
    assert only_message(env).status == "pending"

    assert sweep_at(env, first) == SweepReport()
    assert sweep_at(env, first + timedelta(minutes=1)) == SweepReport()
    report = sweep_at(env, first + timedelta(minutes=6))

    message = only_message(env)
    assert report.outcome_unknown == [message.id]
    assert len(env.gateway.sent) == 2
    assert message.status == "error"
    assert message.reason_code == OUTCOME_UNKNOWN_CODE


def test_an_old_stuck_update_is_flagged_instead_of_sent(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    started = strand_pending(env, monkeypatch)

    report = sweep_at(env, started + timedelta(hours=2))

    message = only_message(env)
    assert report.outcome_unknown == [message.id]
    assert report.resent == []
    assert len(env.gateway.sent) == 1
    assert message.status == "error"
    assert message.reason_code == OUTCOME_UNKNOWN_CODE
    detail = env.get(message.order_id)
    update = detail["messages"][0]  # type: ignore[index]
    assert update["status"] == "error"
    assert update["reason"]["code"] == OUTCOME_UNKNOWN_CODE

    retried = env.client.post(f"/api/admin/messages/{message.id}/retry")
    assert retried.status_code == 200
    assert env.gateway.sent[1].idempotency_key == env.gateway.sent[0].idempotency_key


def test_a_stale_queued_update_is_read_back_in_webhook_mode(env: Env) -> None:
    created = env.order()
    env.gateway.snapshots["msg-1"] = MessageSnapshot(status="delivered", channel="sms")
    for _ in range(3):
        env.client.get("/api/admin/orders")
        env.get(created["id"])
    assert env.gateway.status_calls == []
    queued_at = only_message(env).status_at
    assert queued_at is not None

    assert sweep_at(env, queued_at + timedelta(minutes=5)) == SweepReport()
    report = sweep_at(env, queued_at + timedelta(minutes=30))

    assert env.gateway.status_calls == ["msg-1"]
    assert report.checked == [only_message(env).id]
    assert env.get(created["id"])["status"] == "confirmed"
    assert only_message(env).status == "delivered"


def test_the_sweep_checks_an_old_update_less_and_less_often(env: Env) -> None:
    env.order()
    queued_at = only_message(env).status_at
    assert queued_at is not None
    env.gateway.snapshots["msg-1"] = MessageSnapshot(status="queued", events=[SnapshotEvent("queued", queued_at)])

    for hours, calls in ((3, 1), (4, 1), (7, 1), (9, 2), (14, 2), (15, 3)):
        sweep_at(env, queued_at + timedelta(hours=hours))
        assert len(env.gateway.status_calls) == calls, hours


def test_an_update_with_no_receipt_for_days_is_flagged_and_left_alone(env: Env) -> None:
    created = env.order()
    queued_at = only_message(env).status_at
    assert queued_at is not None

    report = sweep_at(env, queued_at + timedelta(days=4))

    message = only_message(env)
    assert report.no_receipt == [message.id]
    assert env.gateway.status_calls == []
    assert message.status == "queued"
    assert message.reason_code == NO_RECEIPT_CODE
    assert sweep_at(env, queued_at + timedelta(days=5)) == SweepReport()

    env.webhook("msg-1", "delivered")
    message = only_message(env)
    assert message.status == "delivered"
    assert message.reason_code is None
    assert env.get(created["id"])["messages"][0]["reason"] is None  # type: ignore[index]


def test_final_updates_are_never_touched(env: Env) -> None:
    env.order()
    env.webhook("msg-1", "delivered")
    before = only_message(env)

    assert sweep_at(env, utcnow() + timedelta(days=30)) == SweepReport()

    after = only_message(env)
    assert env.gateway.status_calls == []
    assert (after.status, after.updated_at, after.last_polled_at) == (
        before.status,
        before.updated_at,
        before.last_polled_at,
    )


def test_sandbox_updates_stay_queued(make_env: Callable[..., Env]) -> None:
    sandbox = make_env(sent_sandbox=True, sent_dm_webhook_secret="")
    sandbox.order()

    assert sweep_at(sandbox, utcnow() + timedelta(days=4)) == SweepReport()
    assert sandbox.gateway.status_calls == []
    assert only_message(sandbox).status == "queued"


def test_polling_backs_off_with_age_and_stops_at_a_cap() -> None:
    start = datetime(2026, 1, 1, tzinfo=utcnow().tzinfo)
    message = Message(status="sent", sent_message_id="msg-1", status_at=start, created_at=start)

    ages = [timedelta(0), timedelta(minutes=20), timedelta(hours=1), timedelta(hours=3), timedelta(days=2)]
    intervals = [poll_interval(message, start + age) for age in ages]

    assert intervals[0] == timedelta(seconds=POLL_SECONDS)
    assert intervals == sorted(intervals)
    assert intervals[-1] == MAX_POLL_INTERVAL
    assert due_for_poll(message, start + timedelta(days=2))
    assert not due_for_poll(message, start + timedelta(days=3))

    message.status = "scheduled"
    assert due_for_poll(message, start + timedelta(days=30))


def test_the_sweep_runs_in_the_background_until_shutdown(
    make_env: Callable[..., Env], monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[float] = []

    def run_once(*_args: object) -> SweepReport:
        runs.append(time.monotonic())
        if len(runs) == 1:
            raise RuntimeError("one bad sweep")
        return SweepReport()

    monkeypatch.setattr(reconcile, "SWEEP_SECONDS", 0.01)
    monkeypatch.setattr(reconcile, "run_once", run_once)
    env = make_env()
    deadline = time.monotonic() + 5
    while len(runs) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(runs) >= 3

    env.client.__exit__(None, None, None)
    stopped = len(runs)
    time.sleep(0.1)
    assert len(runs) == stopped


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="row locks need Postgres")
def test_a_row_another_worker_holds_is_skipped(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    started = strand_pending(env, monkeypatch)
    with env.state.db.session() as other:
        other.scalars(select(Message).with_for_update()).one()

        assert sweep_at(env, started + timedelta(minutes=10)) == SweepReport()
        assert len(env.gateway.sent) == 1
        other.rollback()

    assert sweep_at(env, started + timedelta(minutes=10)).resent == [only_message(env).id]
