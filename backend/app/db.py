from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import DateTime, Enum, Index, String, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.types import TypeDecorator


class UtcDateTime(TypeDecorator):
    """SQLite drops tzinfo, so store naive UTC and restore tzinfo on read."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=timezone.utc)


class Base(DeclarativeBase):
    pass


class Node(Base):
    __tablename__ = "nodes"

    name: Mapped[str] = mapped_column(String, primary_key=True)
    cloud: Mapped[str]
    hostname: Mapped[str]
    os: Mapped[str]
    cpu_percent: Mapped[float]
    mem_percent: Mapped[float]
    disk_percent: Mapped[float]
    app_tag: Mapped[str | None]
    app_healthy: Mapped[bool | None]
    agent_cpu_percent: Mapped[float]
    agent_rss_mb: Mapped[float]
    first_seen: Mapped[datetime] = mapped_column(UtcDateTime)
    last_seen: Mapped[datetime] = mapped_column(UtcDateTime)

    def is_up(self, now: datetime, down_after_seconds: int) -> bool:
        return (now - self.last_seen).total_seconds() <= down_after_seconds


class AlertType(StrEnum):
    down = "down"
    disk = "disk"


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (
        Index("ix_alerts_active", "node_name", "type", unique=True, sqlite_where=text("cleared_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    node_name: Mapped[str]
    type: Mapped[AlertType] = mapped_column(Enum(AlertType, native_enum=False, create_constraint=True))
    message: Mapped[str]
    raised_at: Mapped[datetime] = mapped_column(UtcDateTime)
    cleared_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    last_seen_at_raise: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


def create_session_factory(database_path: str) -> sessionmaker:
    engine = create_engine(f"sqlite:///{database_path}")
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)
