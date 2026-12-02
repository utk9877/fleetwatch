import uuid
from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import DateTime, Enum, ForeignKey, Index, String, Text, create_engine, event, text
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


class RolloutStatus(StrEnum):
    running = "running"
    succeeded = "succeeded"
    failed = "failed"


class StepStatus(StrEnum):
    pending = "pending"
    in_progress = "in_progress"
    succeeded = "succeeded"
    skipped = "skipped"
    failed = "failed"
    timed_out = "timed_out"
    not_started = "not_started"


TERMINAL_STEP_STATUSES = frozenset(
    {StepStatus.succeeded, StepStatus.skipped, StepStatus.failed, StepStatus.timed_out, StepStatus.not_started}
)


class CommandAction(StrEnum):
    deploy = "deploy"


class CommandStatus(StrEnum):
    queued = "queued"
    sent = "sent"
    done = "done"


class Rollout(Base):
    __tablename__ = "rollouts"
    __table_args__ = (
        Index("ix_rollout_running", "status", unique=True, sqlite_where=text("status = 'running'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    tag: Mapped[str]
    status: Mapped[RolloutStatus] = mapped_column(Enum(RolloutStatus, native_enum=False, create_constraint=True))
    started_at: Mapped[datetime] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    message: Mapped[str | None]


class RolloutStep(Base):
    __tablename__ = "rollout_steps"
    __table_args__ = (
        Index("ix_rollout_steps_position", "rollout_id", "position", unique=True),
        Index("ix_rollout_steps_node", "rollout_id", "node_name", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    rollout_id: Mapped[int] = mapped_column(ForeignKey("rollouts.id"))
    position: Mapped[int]
    node_name: Mapped[str]
    status: Mapped[StepStatus] = mapped_column(Enum(StepStatus, native_enum=False, create_constraint=True))
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    deploy_seconds: Mapped[float | None]
    rolled_back: Mapped[bool] = mapped_column(default=False)
    rollback_seconds: Mapped[float | None]
    error: Mapped[str | None]


class Command(Base):
    __tablename__ = "commands"
    __table_args__ = (Index("ix_commands_step", "rollout_step_id", unique=True),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    node_name: Mapped[str]
    action: Mapped[CommandAction] = mapped_column(Enum(CommandAction, native_enum=False, create_constraint=True))
    tag: Mapped[str]
    rollout_step_id: Mapped[int | None] = mapped_column(ForeignKey("rollout_steps.id"), nullable=True)
    status: Mapped[CommandStatus] = mapped_column(Enum(CommandStatus, native_enum=False, create_constraint=True))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    sent_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    result_json: Mapped[str | None] = mapped_column(Text)


def enable_foreign_keys(connection, _record) -> None:
    cursor = connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def create_session_factory(database_path: str) -> sessionmaker:
    engine = create_engine(f"sqlite:///{database_path}")
    event.listen(engine, "connect", enable_foreign_keys)
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)
