from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from .models import Base, OptOut, Order, utcnow

BUSY_TIMEOUT_MS = 5000


def _is_memory(database: str | None) -> bool:
    return database in (None, "", ":memory:")


def _configure_sqlite(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def on_connect(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        cursor.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        cursor.execute("PRAGMA journal_mode = WAL")
        cursor.execute("PRAGMA synchronous = NORMAL")
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.close()

    @event.listens_for(engine, "begin")
    def on_begin(connection: Any) -> None:
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def make_engine(url: str) -> Engine:
    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite":
        return create_engine(url, pool_pre_ping=True)

    if _is_memory(parsed.database):
        engine = create_engine(url, connect_args={"check_same_thread": False}, poolclass=StaticPool)
    else:
        assert parsed.database is not None
        Path(parsed.database).expanduser().parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(url, connect_args={"check_same_thread": False})
    _configure_sqlite(engine)
    return engine


def record_opt_out(session: Session, phone: str, sent_message_id: str | None) -> None:
    values = {"phone": phone, "sent_message_id": sent_message_id, "opted_out_at": utcnow()}
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        session.execute(postgresql.insert(OptOut).values(values).on_conflict_do_nothing(index_elements=["phone"]))
    elif dialect == "sqlite":
        session.execute(sqlite.insert(OptOut).values(values).on_conflict_do_nothing(index_elements=["phone"]))
    elif session.get(OptOut, phone) is None:
        session.add(OptOut(**values))
        session.flush()


def backfill_opt_outs(session: Session) -> None:
    phones = session.scalars(
        select(Order.phone).where(Order.opted_out.is_(True)).where(Order.phone.not_in(select(OptOut.phone))).distinct()
    ).all()
    for phone in phones:
        record_opt_out(session, phone, None)


class Database:
    def __init__(self, url: str) -> None:
        self.engine = make_engine(url)
        self.factory = sessionmaker(self.engine, expire_on_commit=False)
        Base.metadata.create_all(self.engine)
        for index in Base.metadata.tables["orders"].indexes:
            index.create(self.engine, checkfirst=True)
        with self.factory() as session:
            backfill_opt_outs(session)
            session.commit()

    @contextmanager
    def session(self) -> Iterator[Session]:
        with self.factory() as session:
            yield session

    def dispose(self) -> None:
        self.engine.dispose()
