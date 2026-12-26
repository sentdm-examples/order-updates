from __future__ import annotations

import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Event

import pytest
from sqlalchemy import delete, select, update

from order_updates.db import Database, backfill_opt_outs
from order_updates.models import OptOut, Order, RequestKey
from order_updates.sentclient import SendRequest
from tests.conftest import BASE_URL, PHONE, Env

FUTURE = (date.today() + timedelta(days=3)).isoformat()


def test_idempotency_key_replays_order(env: Env) -> None:
    key = str(uuid.uuid4())
    payload = {"customerName": "Maria Lopez", "phone": PHONE, "summary": "Two pairs of running socks", "carrier": "UPS"}
    first = env.client.post("/api/admin/orders", json=payload, headers={"Idempotency-Key": key})
    second = env.client.post("/api/admin/orders", json=payload, headers={"Idempotency-Key": key})
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert len(env.gateway.sent) == 1


def test_idempotency_key_rejects_different_order(env: Env) -> None:
    key = str(uuid.uuid4())
    payload = {"customerName": "Maria Lopez", "phone": PHONE, "summary": "Two pairs of running socks", "carrier": "UPS"}
    env.client.post("/api/admin/orders", json=payload, headers={"Idempotency-Key": key})
    response = env.client.post(
        "/api/admin/orders", json={**payload, "summary": "A cotton shirt"}, headers={"Idempotency-Key": key}
    )
    assert response.status_code == 422
    assert response.json()["code"] == "idempotency_mismatch"


def test_expired_idempotency_key_can_be_reused(env: Env) -> None:
    key = str(uuid.uuid4())
    payload = {"customerName": "Maria Lopez", "phone": PHONE, "summary": "Two pairs of running socks", "carrier": "UPS"}
    first = env.client.post("/api/admin/orders", json=payload, headers={"Idempotency-Key": key})
    with env.state.db.session() as session:
        session.execute(
            update(RequestKey).where(RequestKey.key == key).values(created_at=datetime.now(UTC) - timedelta(hours=25))
        )
        session.commit()
    second = env.client.post("/api/admin/orders", json=payload, headers={"Idempotency-Key": key})
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] != second.json()["id"]


def test_concurrent_idempotent_orders_create_once(env: Env) -> None:
    key = str(uuid.uuid4())
    payload = {"customerName": "Maria Lopez", "phone": PHONE, "summary": "Two pairs of running socks", "carrier": "UPS"}

    def submit() -> object:
        return env.client.post("/api/admin/orders", json=payload, headers={"Idempotency-Key": key})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: submit(), range(2)))
    assert [response.status_code for response in responses] == [201, 201]
    assert responses[0].json()["id"] == responses[1].json()["id"]
    assert len(env.gateway.sent) == 1


def test_replay_during_first_send_returns_same_order(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    key = str(uuid.uuid4())
    payload = {"customerName": "Maria Lopez", "phone": PHONE, "summary": "Two pairs of running socks", "carrier": "UPS"}
    sending, release = Event(), Event()
    send = env.gateway.send

    def slow_send(request: SendRequest) -> str:
        sending.set()
        assert release.wait(10)
        return send(request)

    monkeypatch.setattr(env.gateway, "send", slow_send)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(env.client.post, "/api/admin/orders", json=payload, headers={"Idempotency-Key": key})
        try:
            assert sending.wait(10)
            replay = env.client.post("/api/admin/orders", json=payload, headers={"Idempotency-Key": key})
        finally:
            release.set()
        original = first.result()
    assert original.status_code == replay.status_code == 201
    assert replay.json()["id"] == original.json()["id"]
    assert messages(replay.json())[0]["status"] == "pending"
    assert messages(original.json())[0]["status"] == "queued"
    assert len(env.gateway.sent) == 1


def test_malformed_idempotency_key_is_rejected(env: Env) -> None:
    payload = {"customerName": "Maria Lopez", "phone": PHONE, "summary": "Two pairs of running socks", "carrier": "UPS"}
    response = env.client.post("/api/admin/orders", json=payload, headers={"Idempotency-Key": "bad"})
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_idempotency_key"


def messages(order: dict[str, object]) -> list[dict[str, object]]:
    found: list[dict[str, object]] = order["messages"]  # type: ignore[assignment]
    return found


def test_creating_an_order_sends_the_confirmation(env: Env) -> None:
    order = env.order()
    assert order["number"] == "MSG-10001"
    assert order["status"] == "confirmed"
    (request,) = env.gateway.sent
    assert request.to == PHONE
    assert request.template == "order_confirmed_tracking"
    assert request.channel is None
    assert request.idempotency_key == f"order-{order['id']}-confirmed"
    assert request.parameters == {
        "customer_name": "Maria",
        "order_number": "MSG-10001",
        "tracking_link": f"{BASE_URL}/track/{order['trackingToken']}",
    }
    assert order["latest"]["status"] == "queued"  # type: ignore[index]


def test_order_numbers_are_sequential_and_prefixed(env: Env) -> None:
    assert [env.order()["number"] for _ in range(3)] == ["MSG-10001", "MSG-10002", "MSG-10003"]


@pytest.mark.parametrize(
    ("name", "prefix"),
    [("Maple Street Goods", "MSG"), ("Birch", "BIR"), ("Bob's Bikes & Parts Shop Online", "BBP"), ("!!!", "ORD")],
)
def test_order_number_prefix(make_env: Callable[..., Env], name: str, prefix: str) -> None:
    assert make_env(business_name=name).order()["number"] == f"{prefix}-10001"


@pytest.mark.parametrize("mode", ["sms", "whatsapp", "rcs"])
def test_pinned_modes_send_the_pinned_channel(env: Env, mode: str) -> None:
    env.order(channelMode=mode)
    assert env.gateway.sent[0].channel == mode


def test_auto_mode_sends_no_channel(env: Env) -> None:
    env.order(channelMode="auto")
    assert env.gateway.sent[0].channel is None


def test_full_lifecycle_sends_one_text_per_step(env: Env) -> None:
    order = env.order()
    env.move(order["id"], "shipped", trackingNumber="1Z999AA10123456784")
    env.move(order["id"], "out_for_delivery", deliveryDate=FUTURE)
    detail = env.move(order["id"], "delivered").json()  # type: ignore[attr-defined]
    assert detail["status"] == "delivered"
    assert [m["kind"] for m in messages(detail)] == ["confirmed", "shipped", "out_for_delivery", "delivered"]
    assert [r.template for r in env.gateway.sent] == [
        "order_confirmed_tracking",
        "order_shipped_tracking",
        "order_out_for_delivery_tracking",
        "order_delivered_tracking",
    ]
    assert detail["trackingNumber"] == "1Z999AA10123456784"
    assert detail["deliveryDate"] == FUTURE
    keys = [r.idempotency_key for r in env.gateway.sent]
    assert len(set(keys)) == 4


def test_out_for_delivery_parameters_use_the_date(env: Env) -> None:
    order = env.order()
    env.move(order["id"], "out_for_delivery", deliveryDate=FUTURE)
    parameters = env.gateway.sent[1].parameters
    assert set(parameters) == {"order_number", "delivery_date", "tracking_link"}
    assert parameters["delivery_date"][-4:] == FUTURE[:4]


def test_out_for_delivery_without_a_date_uses_today(env: Env) -> None:
    order = env.order()
    env.move(order["id"], "out_for_delivery")
    assert env.gateway.sent[1].parameters["delivery_date"]


def test_ready_for_pickup_uses_the_given_location(env: Env) -> None:
    order = env.order()
    env.move(order["id"], "shipped")
    env.move(order["id"], "ready_for_pickup", pickupLocation="Front desk, 12 Main Street")
    assert env.gateway.sent[2].parameters["pickup_location"] == "Front desk, 12 Main Street"


def test_ready_for_pickup_falls_back_to_settings_then_business_name(make_env: Callable[..., Env]) -> None:
    env = make_env(pickup_location="Warehouse door 4")
    order = env.order()
    env.move(order["id"], "shipped")
    env.move(order["id"], "ready_for_pickup")
    assert env.gateway.sent[2].parameters["pickup_location"] == "Warehouse door 4"
    plain = make_env()
    other = plain.order()
    plain.move(other["id"], "shipped")
    plain.move(other["id"], "ready_for_pickup")
    assert plain.gateway.sent[2].parameters["pickup_location"] == "Maple Street Goods"


def test_pickup_location_is_validated(env: Env) -> None:
    order = env.order()
    env.move(order["id"], "shipped")
    assert env.move(order["id"], "ready_for_pickup", pickupLocation="x").status_code == 400  # type: ignore[attr-defined]
    assert len(env.gateway.sent) == 2


@pytest.mark.parametrize(
    ("steps", "blocked"),
    [
        (["delivered"], "shipped"),
        (["shipped", "delivered"], "out_for_delivery"),
        (["shipped", "ready_for_pickup", "delivered"], "shipped"),
        (["out_for_delivery", "delivered"], "ready_for_pickup"),
    ],
)
def test_orders_cannot_move_backwards(env: Env, steps: list[str], blocked: str) -> None:
    order = env.order()
    for step in steps:
        assert env.move(order["id"], step).status_code == 200  # type: ignore[attr-defined]
    sent = len(env.gateway.sent)
    response = env.move(order["id"], blocked)
    assert response.status_code == 400  # type: ignore[attr-defined]
    assert response.json()["code"] == "invalid_transition"  # type: ignore[attr-defined]
    assert len(env.gateway.sent) == sent


def test_skipping_steps_is_allowed(env: Env) -> None:
    order = env.order()
    assert env.move(order["id"], "delivered").json()["status"] == "delivered"  # type: ignore[attr-defined]
    assert [m["kind"] for m in messages(env.get(order["id"]))] == ["confirmed", "delivered"]


@pytest.mark.parametrize("status", ["confirmed", "nonsense", "", "SHIPPED"])
def test_invalid_target_statuses(env: Env, status: str) -> None:
    order = env.order()
    assert env.move(order["id"], status).status_code == 400  # type: ignore[attr-defined]
    assert len(env.gateway.sent) == 1


def test_posting_the_same_status_twice_sends_once(env: Env) -> None:
    order = env.order()
    env.move(order["id"], "shipped")
    env.move(order["id"], "shipped")
    env.move(order["id"], "shipped")
    assert len(env.gateway.sent) == 2
    assert [m["kind"] for m in messages(env.get(order["id"]))] == ["confirmed", "shipped"]


def test_moving_an_unknown_order_is_a_404(env: Env) -> None:
    response = env.move("0" * 32, "shipped")
    assert response.status_code == 404  # type: ignore[attr-defined]
    assert env.client.get("/api/admin/orders/nope").status_code == 404


def test_status_update_validates_tracking_and_date(env: Env) -> None:
    order = env.order()
    assert env.move(order["id"], "shipped", trackingNumber="ab").status_code == 400  # type: ignore[attr-defined]
    assert env.move(order["id"], "shipped", deliveryDate="2020-01-01").status_code == 400  # type: ignore[attr-defined]
    assert env.get(order["id"])["status"] == "confirmed"
    assert len(env.gateway.sent) == 1


def test_order_list_is_newest_first(env: Env) -> None:
    first, second = env.order(), env.order()
    listed = env.client.get("/api/admin/orders").json()
    assert [o["id"] for o in listed] == [second["id"], first["id"]]


def test_send_failure_marks_the_update_as_error_and_retry_works(env: Env) -> None:
    env.gateway.errors.append(RuntimeError("network down"))
    order = env.order()
    latest = order["latest"]
    assert latest["status"] == "error"  # type: ignore[index]
    assert latest["reason"]["fix"]  # type: ignore[index]
    retried = env.client.post(f"/api/admin/messages/{latest['id']}/retry").json()  # type: ignore[index]
    assert retried["latest"]["status"] == "queued"
    assert len(env.gateway.sent) == 1


def test_posting_the_status_again_retries_an_errored_update(env: Env) -> None:
    order = env.order()
    env.gateway.errors.append(RuntimeError("network down"))
    errored = env.move(order["id"], "shipped").json()  # type: ignore[attr-defined]
    assert errored["latest"]["status"] == "error"
    again = env.move(order["id"], "shipped").json()  # type: ignore[attr-defined]
    assert again["latest"]["status"] == "queued"
    assert len(env.gateway.sent) == 2


def test_retry_rules(env: Env) -> None:
    order = env.order()
    message_id = order["latest"]["id"]  # type: ignore[index]
    in_flight = env.client.post(f"/api/admin/messages/{message_id}/retry")
    assert in_flight.status_code == 200
    assert len(env.gateway.sent) == 1
    env.webhook("msg-1", "delivered")
    delivered = env.client.post(f"/api/admin/messages/{message_id}/retry")
    assert delivered.status_code == 400
    assert delivered.json()["code"] == "not_retryable"
    assert env.client.post("/api/admin/messages/unknown/retry").status_code == 404


def test_failed_updates_can_be_retried_and_count_retries(env: Env) -> None:
    order = env.order()
    env.webhook("msg-1", "failed", reason_code="DELIVERY_003")
    failed = env.get(order["id"])["latest"]
    assert failed["status"] == "failed"  # type: ignore[index]
    env.client.post(f"/api/admin/messages/{failed['id']}/retry")  # type: ignore[index]
    assert len(env.gateway.sent) == 2
    assert env.gateway.sent[1].idempotency_key == f"{env.gateway.sent[0].idempotency_key}-r1"


def test_opted_out_customers_are_never_texted(env: Env) -> None:
    order = env.order()
    env.webhook("msg-1", "blocked", reason_code="BUSINESS_004")
    assert env.get(order["id"])["optedOut"] is True
    moved = env.move(order["id"], "shipped").json()  # type: ignore[attr-defined]
    assert moved["status"] == "shipped"
    assert moved["latest"]["status"] == "blocked"
    assert moved["latest"]["reason"]["code"] == "BUSINESS_004"
    assert len(env.gateway.sent) == 1
    retry = env.client.post(f"/api/admin/messages/{moved['latest']['id']}/retry")
    assert retry.status_code == 400
    assert retry.json()["code"] == "BUSINESS_004"


def test_retry_errors_that_come_from_sent_keep_a_fix_hint(env: Env) -> None:
    order = env.order()
    env.webhook("msg-1", "failed", reason_code="DELIVERY_003", reason="no sender")
    reason = env.get(order["id"])["latest"]["reason"]  # type: ignore[index]
    assert reason["code"] == "DELIVERY_003"
    assert "sender" in reason["fix"].lower()


def test_template_falls_back_until_the_own_template_is_approved(env: Env) -> None:
    env.gateway.statuses["order_confirmed_tracking"] = "PENDING"
    env.order()
    assert env.gateway.sent[-1].template == "sent_Order_Confirmed"
    env.gateway.statuses["order_confirmed_tracking"] = "APPROVED"
    env.order()
    assert env.gateway.sent[-1].template == "order_confirmed_tracking"


def test_unreadable_template_statuses_use_the_last_name(env: Env) -> None:
    def boom() -> dict[str, str]:
        raise RuntimeError("down")

    env.gateway.template_statuses = boom  # type: ignore[method-assign]
    env.order()
    assert env.gateway.sent[-1].template == "sent_Order_Confirmed"


def test_without_a_public_address_the_link_is_left_out(make_env: Callable[..., Env]) -> None:
    env = make_env(public_base_url="")
    env.order()
    request = env.gateway.sent[0]
    assert request.template == "sent_Order_Confirmed"
    assert "tracking_link" not in request.parameters


def test_every_status_uses_its_own_template_first(env: Env) -> None:
    order = env.order()
    for status in ("shipped", "out_for_delivery", "ready_for_pickup", "delivered"):
        assert env.move(order["id"], status).status_code == 200  # type: ignore[attr-defined]
    assert [r.template for r in env.gateway.sent] == [
        "order_confirmed_tracking",
        "order_shipped_tracking",
        "order_out_for_delivery_tracking",
        "order_ready_for_pickup_tracking",
        "order_delivered_tracking",
    ]


def test_order_creation_is_rate_limited_per_address(make_env: Callable[..., Env]) -> None:
    env = make_env(orders_per_hour_per_ip=2)
    env.order()
    env.order()
    response = env.client.post(
        "/api/admin/orders",
        json={"customerName": "Maria Lopez", "phone": PHONE, "summary": "Socks", "carrier": "UPS"},
    )
    assert response.status_code == 429
    assert response.json()["code"] == "rate_limited"
    assert len(env.gateway.sent) == 2


def test_rate_limit_uses_the_forwarded_address_behind_a_proxy(make_env: Callable[..., Env]) -> None:
    env = make_env(orders_per_hour_per_ip=1, trust_proxy="1")
    body = {"customerName": "Maria Lopez", "phone": PHONE, "summary": "Socks", "carrier": "UPS"}
    first = env.client.post("/api/admin/orders", json=body, headers={"x-forwarded-for": "203.0.113.5"})
    second = env.client.post("/api/admin/orders", json=body, headers={"x-forwarded-for": "203.0.113.6"})
    third = env.client.post("/api/admin/orders", json=body, headers={"x-forwarded-for": "203.0.113.5"})
    assert (first.status_code, second.status_code, third.status_code) == (201, 201, 429)


def test_simultaneous_clicks_send_one_text(env: Env) -> None:
    from concurrent.futures import ThreadPoolExecutor

    order = env.order()
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(lambda _: env.move(order["id"], "shipped"), range(8)))
    assert [r.status_code for r in responses] == [200] * 8  # type: ignore[attr-defined]
    assert len(env.gateway.sent) == 2
    assert [m["kind"] for m in messages(env.get(order["id"]))] == ["confirmed", "shipped"]


def test_simultaneous_orders_get_distinct_numbers(env: Env) -> None:
    from concurrent.futures import ThreadPoolExecutor

    def make(_: int) -> str:
        return str(env.order()["number"])

    with ThreadPoolExecutor(max_workers=6) as pool:
        numbers = list(pool.map(make, range(6)))
    assert len(set(numbers)) == 6


OTHER_PHONE = "+14155550199"


def opt_out_first_order(env: Env) -> dict[str, object]:
    first = env.order()
    env.webhook("msg-1", "blocked", reason_code="BUSINESS_004")
    assert env.get(first["id"])["optedOut"] is True
    return first


def test_an_opt_out_covers_later_orders_for_the_same_phone(env: Env) -> None:
    opt_out_first_order(env)
    second = env.order(summary="A wool hat")
    assert len(env.gateway.sent) == 1
    assert second["optedOut"] is True
    assert second["latest"]["status"] == "blocked"  # type: ignore[index]
    assert second["latest"]["reason"]["code"] == "BUSINESS_004"  # type: ignore[index]
    retry = env.client.post(f"/api/admin/messages/{second['latest']['id']}/retry")  # type: ignore[index]
    assert retry.status_code == 400
    assert retry.json()["code"] == "BUSINESS_004"
    assert len(env.gateway.sent) == 1


def test_an_opt_out_matches_the_phone_however_it_was_typed(env: Env) -> None:
    opt_out_first_order(env)
    second = env.order(phone="+1 (415) 555-0132")
    assert second["latest"]["status"] == "blocked"  # type: ignore[index]
    assert len(env.gateway.sent) == 1


def test_an_opt_out_does_not_affect_other_phones(env: Env) -> None:
    opt_out_first_order(env)
    other = env.order(phone=OTHER_PHONE)
    assert other["optedOut"] is False
    assert len(env.gateway.sent) == 2
    assert env.gateway.sent[1].to == OTHER_PHONE


def test_an_opt_out_survives_deleting_the_order_it_came_from(env: Env) -> None:
    first = opt_out_first_order(env)
    with env.state.db.session() as session:
        session.execute(delete(Order).where(Order.id == first["id"]))
        session.commit()
    second = env.order()
    assert second["latest"]["status"] == "blocked"  # type: ignore[index]
    assert len(env.gateway.sent) == 1


def test_orders_opted_out_before_the_change_are_backfilled(env: Env) -> None:
    legacy = env.order()
    assert len(env.gateway.sent) == 1
    with env.state.db.session() as session:
        order = session.get(Order, legacy["id"])
        assert order is not None
        order.opted_out = True
        session.execute(delete(OptOut))
        session.commit()
        backfill_opt_outs(session)
        session.commit()
    second = env.order()
    assert second["latest"]["status"] == "blocked"  # type: ignore[index]
    assert len(env.gateway.sent) == 1


def test_the_database_backfills_opt_outs_when_it_starts(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path}/legacy.db"
    first = Database(url)
    with first.session() as session:
        session.add(
            Order(
                id="legacy",
                number_seq=1,
                number="MSG-1",
                customer_name="Maria Lopez",
                phone=PHONE,
                summary="Socks",
                carrier="UPS",
                tracking_token="token",
                opted_out=True,
            )
        )
        session.commit()
    first.dispose()
    again = Database(url)
    with again.session() as session:
        assert session.scalar(select(OptOut.phone)) == PHONE
    again.dispose()
