from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from .config import Settings
from .errors import ApiError, Explained, explain_code, explain_exception
from .kinds import KIND_INFO, KINDS, TRANSITIONS, ChannelMode, Kind
from .lifecycle import OPT_OUT_CODE, RETRYABLE, refresh, replay_unmatched
from .models import Message, OptOut, Order, RequestKey, utcnow
from .schemas import NewOrderBody, StatusBody
from .sentclient import SendRequest, SentGateway, resolve_template
from .validation import (
    clean_carrier,
    clean_channel_mode,
    clean_delivery_date,
    clean_name,
    clean_phone,
    clean_text,
    clean_tracking,
    format_date,
    invalid,
    today,
)

log = logging.getLogger("order_updates")

FIRST_ORDER_SEQ = 10001
NUMBER_ATTEMPTS = 25
IN_FLIGHT = frozenset({"pending", "queued", "scheduled", "routed", "sent"})


@dataclass(frozen=True)
class NewOrder:
    customer_name: str
    phone: str
    summary: str
    carrier: str
    tracking_number: str | None
    delivery_date: date | None
    channel_mode: ChannelMode


def not_found_order() -> ApiError:
    return ApiError(404, "We could not find that order.", "not_found")


class OrderService:
    def __init__(self, settings: Settings, gateway: SentGateway) -> None:
        self.settings = settings
        self.gateway = gateway

    def parse_new_order(self, body: NewOrderBody) -> NewOrder:
        return NewOrder(
            customer_name=clean_name(body.customer_name),
            phone=clean_phone(body.phone),
            summary=clean_text(body.summary, "The order summary", 3, 120),
            carrier=clean_carrier(body.carrier, self.settings.carrier_list),
            tracking_number=clean_tracking(body.tracking_number),
            delivery_date=clean_delivery_date(body.delivery_date, self.settings.business_timezone),
            channel_mode=clean_channel_mode(body.channel_mode),
        )

    def _polling(self) -> bool:
        return not self.settings.sent_dm_webhook_secret and not self.settings.sent_sandbox

    def _parameters(self, order: Order, kind: Kind, pickup_location: str | None) -> dict[str, str]:
        first_name = order.customer_name.split()[0]
        if kind == "out_for_delivery":
            due = order.delivery_date or today(self.settings.business_timezone)
            parameters = {"order_number": order.number, "delivery_date": format_date(due)}
        else:
            parameters = {"customer_name": first_name, "order_number": order.number}
        if kind == "ready_for_pickup":
            parameters["pickup_location"] = (
                pickup_location or self.settings.pickup_location or self.settings.business_name
            )
        if self.settings.tracking_base:
            parameters["tracking_link"] = f"{self.settings.tracking_base}/track/{order.tracking_token}"
        return parameters

    def _new_message(self, order: Order, kind: Kind, pickup_location: str | None = None) -> Message:
        return Message(
            id=uuid.uuid4().hex,
            order_id=order.id,
            kind=kind,
            template=self.settings.template_candidates(kind)[0],
            requested_channel=order.channel_mode,
            parameters=self._parameters(order, kind, pickup_location),
            status="pending",
        )

    def load(self, session: Session, order_id: str, *, lock: bool = False) -> Order:
        statement = (
            select(Order)
            .where(Order.id == order_id)
            .options(selectinload(Order.messages).selectinload(Message.events))
            .execution_options(populate_existing=True)
        )
        if lock:
            statement = statement.with_for_update()
        order = session.scalar(statement)
        if order is None:
            raise not_found_order()
        return order

    def list_orders(self, session: Session) -> list[Order]:
        orders = list(
            session.scalars(
                select(Order)
                .options(selectinload(Order.messages).selectinload(Message.events))
                .order_by(Order.created_at.desc(), Order.number_seq.desc())
                .execution_options(populate_existing=True)
            )
        )
        if self._polling():
            latest = [max(order.messages, key=lambda m: m.created_at) for order in orders if order.messages]
            refresh(session, self.gateway, latest)
        return orders

    def detail(self, session: Session, order_id: str) -> Order:
        order = self.load(session, order_id)
        if self._polling():
            refresh(session, self.gateway, order.messages)
        return order

    def create_order(self, session: Session, data: NewOrder, request_key: str | None = None) -> Order:
        if request_key is not None:
            digest = hashlib.sha256(json.dumps(data.__dict__, sort_keys=True, default=str).encode()).hexdigest()
            cutoff = utcnow() - timedelta(hours=24)
            session.query(RequestKey).filter(RequestKey.created_at < cutoff).delete(synchronize_session=False)
            session.commit()
            existing = session.get(RequestKey, request_key)
            if existing is not None:
                session.rollback()
                if existing.request_hash != digest:
                    raise ApiError(
                        422, "This idempotency key was used for different order details.", "idempotency_mismatch"
                    )
                return self.load(session, existing.order_id)
        order = self._insert_order(session, data)
        if request_key is not None:
            session.add(RequestKey(key=request_key, request_hash=digest, order_id=order.id))
            try:
                session.flush()
            except IntegrityError as exc:
                session.rollback()
                existing = session.get(RequestKey, request_key)
                if existing is None:
                    raise
                if existing.request_hash != digest:
                    raise ApiError(
                        422, "This idempotency key was used for different order details.", "idempotency_mismatch"
                    ) from exc
                return self.load(session, existing.order_id)
        message = self._new_message(order, "confirmed")
        session.add(message)
        session.commit()
        self._dispatch(session, message, order)
        return self.load(session, order.id)

    def _insert_order(self, session: Session, data: NewOrder) -> Order:
        for _ in range(NUMBER_ATTEMPTS):
            highest = session.scalar(select(func.max(Order.number_seq))) or FIRST_ORDER_SEQ - 1
            sequence = highest + 1
            order = Order(
                id=uuid.uuid4().hex,
                number_seq=sequence,
                number=f"{self.settings.order_prefix}-{sequence}",
                customer_name=data.customer_name,
                phone=data.phone,
                summary=data.summary,
                carrier=data.carrier,
                tracking_number=data.tracking_number,
                delivery_date=data.delivery_date,
                status="confirmed",
                channel_mode=data.channel_mode,
                tracking_token=secrets.token_urlsafe(24),
            )
            session.add(order)
            try:
                session.flush()
            except IntegrityError:
                session.rollback()
                time.sleep(secrets.randbelow(20_000) / 1_000_000)
                continue
            return order
        raise ApiError(503, "Could not assign an order number. Try again.", "busy")

    def advance(self, session: Session, order_id: str, body: StatusBody) -> Order:
        kind = self._target_kind(body.status)
        order = self.load(session, order_id, lock=True)
        existing = next((message for message in order.messages if message.kind == kind), None)

        if kind == order.status:
            session.rollback()
            if existing is not None and existing.status == "error":
                return self.retry(session, existing.id)
            return self.load(session, order_id)

        if kind not in TRANSITIONS[order.status]:
            session.rollback()
            current, target = KIND_INFO[order.status].label.lower(), KIND_INFO[kind].label.lower()
            raise ApiError(400, f"An order that is {current} cannot move to {target}.", "invalid_transition")

        tracking = clean_tracking(body.tracking_number)
        due = clean_delivery_date(body.delivery_date, self.settings.business_timezone)
        pickup = clean_text(body.pickup_location, "The pickup location", 3, 120) if body.pickup_location else None
        if tracking:
            order.tracking_number = tracking
        if due:
            order.delivery_date = due
        order.status = kind
        order.updated_at = utcnow()
        message = self._new_message(order, kind, pickup)
        session.add(message)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return self.load(session, order_id)
        self._dispatch(session, message, order)
        return self.load(session, order_id)

    def _target_kind(self, status: str) -> Kind:
        for kind in KINDS:
            if kind == status and kind != "confirmed":
                return kind
        raise invalid("Choose shipped, out for delivery, ready for pickup or delivered.")

    def retry(self, session: Session, message_id: str) -> Order:
        message = session.scalar(select(Message).where(Message.id == message_id).with_for_update())
        if message is None:
            raise ApiError(404, "We could not find that update.", "not_found")
        order = self.load(session, message.order_id)
        if message.status in IN_FLIGHT:
            session.rollback()
            return self.load(session, order.id)
        if message.status not in RETRYABLE:
            session.rollback()
            raise ApiError(400, "That update was already delivered.", "not_retryable")
        if self._opted_out(session, order):
            session.rollback()
            raise ApiError(400, explain_code(OPT_OUT_CODE).message, OPT_OUT_CODE)

        if message.status != "error":
            message.retry_count += 1
        for event in list(message.events):
            session.delete(event)
        message.status = "pending"
        message.status_at = None
        message.sent_message_id = None
        message.final_channel = None
        message.body = None
        message.reason_code = message.reason_message = message.reason_fix = None
        message.last_polled_at = None
        message.updated_at = utcnow()
        session.commit()
        self._dispatch(session, message, order)
        return self.load(session, order.id)

    def resend_stuck(self, session: Session, message: Message) -> None:
        # retry_count is left alone, so the request carries the same idempotency key as the lost
        # attempt and Sent answers with that message instead of sending a second text.
        order = self.load(session, message.order_id)
        session.commit()
        self._dispatch(session, message, order)

    def _fail(self, session: Session, message: Message, explained: Explained, status: str = "error") -> None:
        message.status = status
        message.status_at = utcnow()
        message.reason_code = explained.code
        message.reason_message = explained.message
        message.reason_fix = explained.fix
        message.updated_at = utcnow()
        session.commit()

    def _opted_out(self, session: Session, order: Order) -> bool:
        return order.opted_out or session.get(OptOut, order.phone) is not None

    def _dispatch(self, session: Session, message: Message, order: Order) -> None:
        if self._opted_out(session, order):
            self._fail(session, message, explain_code(OPT_OUT_CODE), "blocked")
            return

        message.template = resolve_template(self.gateway, self.settings.template_candidates(message.kind))
        session.commit()
        mode = order.channel_mode
        label = f"{message.kind} update for {order.number}"
        request = SendRequest(
            to=order.phone,
            template=message.template,
            parameters={key: str(value) for key, value in message.parameters.items()},
            idempotency_key=message.idempotency_key,
            channel=None if mode == "auto" else mode,
        )
        try:
            sent_id = self.gateway.send(request)
        except Exception as exc:
            log.warning("Sending the %s failed: %r", label, exc)
            self._fail(session, message, explain_exception(exc))
            return

        try:
            message.sent_message_id = sent_id
            message.status = "queued"
            message.status_at = utcnow()
            message.updated_at = utcnow()
            session.flush()
            replay_unmatched(session, message)
            session.commit()
        except SQLAlchemyError:
            session.rollback()
            log.exception("Sent accepted the %s but saving the result failed.", label)
            self._fail(
                session,
                message,
                Explained(
                    "The update was sent but saving the result failed.",
                    "Retry the update. Sent uses the same request key, so it is not sent twice.",
                ),
            )
