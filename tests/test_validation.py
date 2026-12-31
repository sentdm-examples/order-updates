from __future__ import annotations

from datetime import date, timedelta

import pytest

from tests.conftest import Env

TOMORROW = (date.today() + timedelta(days=2)).isoformat()


def create(env: Env, **fields: object) -> object:
    body = {
        "customerName": "Maria Lopez",
        "phone": "+14155550132",
        "summary": "Two pairs of running socks",
        "carrier": "UPS",
        **fields,
    }
    return env.client.post("/api/admin/orders", json=body)


def rejected(response: object, code: str = "invalid_input") -> None:
    assert response.status_code == 400, response.text  # type: ignore[attr-defined]
    assert response.json()["code"] == code  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "name",
    ["Maria Lopez", "Zoë Müller", "Jean-Luc Picard", "Conan O'Brien", "Conan O\u2019Brien", "Li", "Åsa Öberg"],
)
def test_accepts_real_names(env: Env, name: str) -> None:
    assert create(env, customerName=name).status_code == 201  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "name",
    ["", " ", "A", "4ever young", "Robert'); DROP TABLE", "x" * 41, "Maria 🙂", "-Maria", "<b>Maria</b>"],
)
def test_rejects_bad_names(env: Env, name: str) -> None:
    rejected(create(env, customerName=name))
    assert env.gateway.sent == []


def test_name_whitespace_is_collapsed(env: Env) -> None:
    created = create(env, customerName="  Maria  \n Lopez  ").json()  # type: ignore[attr-defined]
    assert created["customerName"] == "Maria Lopez"
    assert env.gateway.sent[0].parameters["customer_name"] == "Maria"


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("+14155550132", "+14155550132"),
        ("+1 (415) 555-0132", "+14155550132"),
        ("+1 (202) 555-0147", "+12025550147"),
        ("+44 20 7123 4567", "+442071234567"),
        ("+91 98765 43210", "+919876543210"),
        ("+4915112345678", "+4915112345678"),
    ],
)
def test_phone_numbers_are_normalised(env: Env, typed: str, stored: str) -> None:
    assert create(env, phone=typed).json()["phone"] == stored  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "phone",
    [
        "",
        "4155550132",
        "+0155550132",
        "+1415",
        "+1415555013212345",
        "+1415abc0132",
        "+1415\u0665550132",
        "+141555501\uff132",
        "00 44 20 7123 4567",
        "++14155550132",
    ],
)
def test_rejects_bad_phone_numbers(env: Env, phone: str) -> None:
    rejected(create(env, phone=phone))


@pytest.mark.parametrize("summary", ["", "ab", "x" * 121, "   "])
def test_rejects_bad_summaries(env: Env, summary: str) -> None:
    rejected(create(env, summary=summary))


def test_summary_length_limits(env: Env) -> None:
    assert create(env, summary="abc").status_code == 201  # type: ignore[attr-defined]
    assert create(env, summary="x" * 120).status_code == 201  # type: ignore[attr-defined]


@pytest.mark.parametrize("carrier", ["DHL", "", "ups; drop"])
def test_rejects_unknown_carriers(env: Env, carrier: str) -> None:
    rejected(create(env, carrier=carrier))


def test_carrier_is_matched_ignoring_case(env: Env) -> None:
    assert create(env, carrier="fedex").json()["carrier"] == "FedEx"  # type: ignore[attr-defined]


@pytest.mark.parametrize("tracking", ["1Z999AA10123456784", "1234", "AB-12 34", "x" * 40])
def test_accepts_tracking_numbers(env: Env, tracking: str) -> None:
    assert create(env, trackingNumber=tracking).status_code == 201  # type: ignore[attr-defined]


@pytest.mark.parametrize("tracking", ["abc", "x" * 41, "12<34>", "-1234", "1234-"])
def test_rejects_bad_tracking_numbers(env: Env, tracking: str) -> None:
    rejected(create(env, trackingNumber=tracking))


def test_tracking_whitespace_is_collapsed(env: Env) -> None:
    assert create(env, trackingNumber="12\n  34").json()["trackingNumber"] == "12 34"  # type: ignore[attr-defined]


def test_blank_optional_fields_are_ignored(env: Env) -> None:
    created = create(env, trackingNumber="  ", deliveryDate="").json()  # type: ignore[attr-defined]
    assert created["trackingNumber"] is None
    assert created["deliveryDate"] is None


@pytest.mark.parametrize("value", ["2026-02-30", "31/12/2030", "tomorrow", "2026-13-01", "20261231", "2026-1-5"])
def test_rejects_bad_delivery_dates(env: Env, value: str) -> None:
    rejected(create(env, deliveryDate=value))


def test_rejects_past_delivery_dates(env: Env) -> None:
    rejected(create(env, deliveryDate=(date.today() - timedelta(days=2)).isoformat()))


def test_accepts_future_delivery_dates(env: Env) -> None:
    assert create(env, deliveryDate=TOMORROW).json()["deliveryDate"] == TOMORROW  # type: ignore[attr-defined]


@pytest.mark.parametrize("mode", ["", "email", "SMS", "sms ", "push"])
def test_rejects_unknown_channel_modes(env: Env, mode: str) -> None:
    rejected(create(env, channelMode=mode))


@pytest.mark.parametrize("body", [{}, {"customerName": 5}, {"phone": None, "customerName": "Maria Lopez"}])
def test_malformed_bodies_are_rejected(env: Env, body: dict[str, object]) -> None:
    response = env.client.post("/api/admin/orders", json=body)
    rejected(response)


def test_non_json_body_is_rejected(env: Env) -> None:
    response = env.client.post("/api/admin/orders", content=b"not json", headers={"content-type": "application/json"})
    rejected(response)


def test_invalid_orders_send_nothing_and_store_nothing(env: Env) -> None:
    rejected(create(env, phone="nope"))
    assert env.gateway.sent == []
    assert env.client.get("/api/admin/orders").json() == []
