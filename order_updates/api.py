from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .auth import client_address
from .errors import ApiError
from .kinds import KIND_INFO, KINDS
from .models import Order
from .readiness import build_readiness
from .schemas import (
    ConfigView,
    KindView,
    LoginBody,
    NewOrderBody,
    OrderDetailView,
    OrderView,
    ReadinessView,
    StatusBody,
    TrackView,
    order_detail,
    order_view,
    track_view,
)
from .state import AppState, get_session, get_state

State = Annotated[AppState, Depends(get_state)]
DbSession = Annotated[Session, Depends(get_session)]

public = APIRouter(prefix="/api")
session_router = APIRouter(prefix="/api/admin")


def require_admin(request: Request, state: State) -> None:
    state.auth.require(request)


admin = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])


@public.get("/config")
def get_config(state: State) -> ConfigView:
    settings = state.settings
    kinds = [
        KindView(
            kind=kind,
            label=KIND_INFO[kind].label,
            template=settings.template_candidates(kind)[0],
            preview=KIND_INFO[kind].preview,
            has_buttons=KIND_INFO[kind].has_buttons,
        )
        for kind in KINDS
    ]
    return ConfigView(
        business_name=settings.business_name,
        timezone=settings.business_timezone,
        default_country_code=settings.default_country_code,
        carriers=settings.carrier_list,
        sandbox=settings.sent_sandbox,
        kinds=kinds,
        public_base_url=settings.tracking_base or None,
        privacy_url=settings.privacy_url or None,
        terms_url=settings.terms_url or None,
    )


@public.get("/track/{token}")
def get_tracking(token: str, state: State, session: DbSession) -> TrackView:
    order = session.scalar(select(Order).where(Order.tracking_token == token).options(selectinload(Order.messages)))
    if order is None:
        raise ApiError(404, "We could not find that order.", "not_found")
    return track_view(order, state.settings.business_name)


@session_router.get("/session")
def get_session_state(request: Request, state: State) -> dict[str, bool]:
    return {"required": state.auth.required, "signedIn": state.auth.signed_in(request)}


@session_router.post("/login")
def login(body: LoginBody, request: Request, response: Response, state: State) -> dict[str, bool]:
    state.auth.login(request, response, body.password)
    return {"ok": True}


@session_router.post("/logout")
def logout(request: Request, response: Response, state: State) -> dict[str, bool]:
    state.auth.logout(request, response)
    return {"ok": True}


@admin.get("/readiness")
def get_readiness(state: State) -> ReadinessView:
    return build_readiness(state.gateway, state.settings)


@admin.get("/orders")
def list_orders(state: State, session: DbSession) -> list[OrderView]:
    return [order_view(order) for order in state.service.list_orders(session)]


@admin.post("/orders", status_code=201)
def create_order(
    body: NewOrderBody,
    request: Request,
    state: State,
    session: DbSession,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> OrderDetailView:
    data = state.service.parse_new_order(body)
    if not state.order_limiter.allow(client_address(request, state.settings.proxy_hops)):
        raise ApiError(429, "Too many orders from this address. Try again later.", "rate_limited")
    key: str | None = None
    if idempotency_key is not None:
        try:
            key = str(UUID(idempotency_key))
        except ValueError as exc:
            raise ApiError(422, "Idempotency-Key must be a UUID.", "invalid_idempotency_key") from exc
    return order_detail(state.service.create_order(session, data, key))


@admin.get("/orders/{order_id}")
def get_order(order_id: str, state: State, session: DbSession) -> OrderDetailView:
    return order_detail(state.service.detail(session, order_id))


@admin.post("/orders/{order_id}/status")
def update_status(order_id: str, body: StatusBody, state: State, session: DbSession) -> OrderDetailView:
    return order_detail(state.service.advance(session, order_id, body))


@admin.post("/messages/{message_id}/retry")
def retry_message(message_id: str, state: State, session: DbSession) -> OrderDetailView:
    return order_detail(state.service.retry(session, message_id))
