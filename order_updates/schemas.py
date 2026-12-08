from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from .kinds import KIND_INFO, ChannelMode, Kind, kind_order
from .lifecycle import PRE_ROUTE_CHANNELS
from .models import Message, MessageEvent, Order

MessageStatus = Literal[
    "pending",
    "queued",
    "scheduled",
    "routed",
    "sent",
    "delivered",
    "read",
    "failed",
    "blocked",
    "filtered",
    "cancelled",
    "error",
]


class CamelModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class LoginBody(CamelModel):
    password: str = ""


class NewOrderBody(CamelModel):
    customer_name: str = ""
    phone: str = ""
    summary: str = ""
    carrier: str = ""
    tracking_number: str | None = None
    delivery_date: str | None = None
    channel_mode: str = "auto"


class StatusBody(CamelModel):
    status: str = ""
    tracking_number: str | None = None
    delivery_date: str | None = None
    pickup_location: str | None = None


class KindView(CamelModel):
    kind: Kind
    label: str
    template: str
    preview: str
    has_buttons: bool


class ConfigView(CamelModel):
    business_name: str
    timezone: str
    default_country_code: str
    carriers: list[str]
    sandbox: bool
    kinds: list[KindView]
    public_base_url: str | None
    privacy_url: str | None
    terms_url: str | None


class StepView(CamelModel):
    kind: Kind
    label: str
    done: bool
    at: datetime | None


class TrackView(CamelModel):
    business_name: str
    order_number: str
    first_name: str
    status: Kind
    summary: str
    carrier: str
    tracking_number: str | None
    delivery_date: str | None
    steps: list[StepView]


class ReasonView(CamelModel):
    code: str | None
    message: str
    fix: str | None


class AttemptView(CamelModel):
    channel: str
    status: str
    at: datetime
    reason: str | None


class MessageView(CamelModel):
    id: str
    order_id: str
    kind: Kind
    template: str
    requested_channel: ChannelMode
    status: MessageStatus
    final_channel: Literal["sms", "whatsapp", "rcs", "mms"] | None
    rerouted: bool
    attempts: list[AttemptView]
    body: str | None
    reason: ReasonView | None
    created_at: datetime
    updated_at: datetime


class OrderView(CamelModel):
    id: str
    number: str
    customer_name: str
    phone: str
    summary: str
    carrier: str
    tracking_number: str | None
    delivery_date: str | None
    status: Kind
    channel_mode: ChannelMode
    tracking_token: str
    opted_out: bool
    created_at: datetime
    updated_at: datetime
    latest: MessageView | None


class OrderDetailView(OrderView):
    messages: list[MessageView]


class ChannelReadiness(CamelModel):
    name: Literal["sms", "whatsapp", "rcs"]
    status: Literal["ready", "missing"]
    detail: str


class ReadinessView(CamelModel):
    onboarded: bool | None
    channels: list[ChannelReadiness]
    fallback_ready: bool
    us_sending: Literal["ready", "needs_registration", "unknown"]
    hints: list[str]


def sorted_messages(order: Order) -> list[Message]:
    return sorted(order.messages, key=lambda message: (message.created_at, kind_order(message.kind)))


def _attempt(event: MessageEvent) -> AttemptView:
    channel = event.channel if event.channel and event.channel not in PRE_ROUTE_CHANNELS else "auto"
    return AttemptView(channel=channel, status=event.status, at=event.at, reason=event.reason)


def _rerouted(events: list[MessageEvent]) -> bool:
    routed = [event for event in events if event.status == "routed"]
    return len(routed) > 1 or len({event.channel for event in routed if event.channel}) > 1


def message_view(message: Message) -> MessageView:
    events = sorted(message.events, key=lambda event: (event.at, event.id or 0))
    reason = (
        ReasonView(code=message.reason_code, message=message.reason_message, fix=message.reason_fix)
        if message.reason_message
        else None
    )
    return MessageView.model_validate(
        {
            "id": message.id,
            "order_id": message.order_id,
            "kind": message.kind,
            "template": message.template,
            "requested_channel": message.requested_channel,
            "status": message.status,
            "final_channel": message.final_channel,
            "rerouted": _rerouted(events),
            "attempts": [_attempt(event) for event in events],
            "body": message.body,
            "reason": reason,
            "created_at": message.created_at,
            "updated_at": message.updated_at,
        }
    )


def order_fields(order: Order) -> dict[str, object]:
    messages = sorted_messages(order)
    return {
        "id": order.id,
        "number": order.number,
        "customer_name": order.customer_name,
        "phone": order.phone,
        "summary": order.summary,
        "carrier": order.carrier,
        "tracking_number": order.tracking_number,
        "delivery_date": order.delivery_date.isoformat() if order.delivery_date else None,
        "status": order.status,
        "channel_mode": order.channel_mode,
        "tracking_token": order.tracking_token,
        "opted_out": order.is_opted_out,
        "created_at": order.created_at,
        "updated_at": order.updated_at,
        "latest": message_view(messages[-1]) if messages else None,
    }


def order_view(order: Order) -> OrderView:
    return OrderView.model_validate(order_fields(order))


def order_detail(order: Order) -> OrderDetailView:
    return OrderDetailView.model_validate(
        {**order_fields(order), "messages": [message_view(message) for message in sorted_messages(order)]}
    )


def track_view(order: Order, business_name: str) -> TrackView:
    sent = {message.kind: message for message in order.messages}
    reached = kind_order(order.status)
    pickup = order.status == "ready_for_pickup" or "ready_for_pickup" in sent
    delivery_step = "out_for_delivery" in sent or not pickup
    kinds: list[str] = ["confirmed", "shipped"]
    if delivery_step:
        kinds.append("out_for_delivery")
    if pickup:
        kinds.append("ready_for_pickup")
    kinds.append("delivered")
    steps = [
        StepView.model_validate(
            {
                "kind": kind,
                "label": KIND_INFO[kind].label,
                "done": kind in sent or kind_order(kind) <= reached,
                "at": sent[kind].created_at if kind in sent else None,
            }
        )
        for kind in kinds
    ]
    return TrackView.model_validate(
        {
            "business_name": business_name,
            "order_number": order.number,
            "first_name": order.customer_name.split()[0],
            "status": order.status,
            "summary": order.summary,
            "carrier": order.carrier,
            "tracking_number": order.tracking_number,
            "delivery_date": order.delivery_date.isoformat() if order.delivery_date else None,
            "steps": steps,
        }
    )
