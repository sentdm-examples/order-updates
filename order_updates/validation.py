from __future__ import annotations

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from .errors import ApiError
from .kinds import CHANNEL_MODES, MONTHS, ChannelMode

E164 = re.compile(r"^\+[1-9][0-9]{6,14}$")
TRACKING = re.compile(r"[A-Za-z0-9][A-Za-z0-9 \-]{2,38}[A-Za-z0-9]")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NAME_EXTRA = frozenset(" '\u2019-")


def invalid(message: str) -> ApiError:
    return ApiError(400, message, "invalid_input")


def today(timezone: str) -> date:
    return datetime.now(ZoneInfo(timezone)).date()


def format_date(value: date) -> str:
    return f"{MONTHS[value.month - 1]} {value.day}, {value.year}"


def clean_name(value: str) -> str:
    name = " ".join(value.split())
    valid = 2 <= len(name) <= 40 and name[0].isalpha() and all(char.isalpha() or char in NAME_EXTRA for char in name)
    if not valid:
        raise invalid("Enter a name with 2 to 40 letters. Spaces, apostrophes and hyphens are allowed.")
    return name


def clean_phone(value: str) -> str:
    phone = re.sub(r"[\s().-]", "", value)
    if not E164.fullmatch(phone):
        raise invalid("Enter the phone number with its country code, like +14155550142.")
    return phone


def clean_text(value: str, label: str, low: int, high: int) -> str:
    text = " ".join(value.split())
    if not low <= len(text) <= high:
        raise invalid(f"{label} must be {low} to {high} characters.")
    return text


def clean_carrier(value: str, carriers: list[str]) -> str:
    for carrier in carriers:
        if carrier.casefold() == value.strip().casefold():
            return carrier
    raise invalid(f"Choose a carrier from the list: {', '.join(carriers)}.")


def clean_tracking(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    tracking = " ".join(value.split())
    if not TRACKING.fullmatch(tracking):
        raise invalid("Use 4 to 40 letters, numbers, spaces or hyphens for the tracking number.")
    return tracking


def clean_delivery_date(value: str | None, timezone: str) -> date | None:
    if value is None or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = date.fromisoformat(text) if ISO_DATE.fullmatch(text) else None
    except ValueError:
        parsed = None
    if parsed is None:
        raise invalid("Enter the delivery date as a real calendar date in the form YYYY-MM-DD.")
    if parsed < today(timezone):
        raise invalid("The delivery date cannot be in the past.")
    return parsed


def clean_channel_mode(value: str) -> ChannelMode:
    for mode in CHANNEL_MODES:
        if mode == value:
            return mode
    raise invalid("Choose Auto, SMS, WhatsApp or RCS.")
