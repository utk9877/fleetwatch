import os
from dataclasses import dataclass
from datetime import datetime, timezone


def clock() -> datetime:
    return datetime.now(timezone.utc)


def required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"environment variable {name} is required")
    return value


@dataclass(frozen=True)
class Settings:
    agent_token: str
    admin_user: str
    admin_password: str
    database_path: str
    down_after_seconds: int


def load_settings() -> Settings:
    return Settings(
        agent_token=required("AGENT_TOKEN"),
        admin_user=os.environ.get("ADMIN_USER", "admin"),
        admin_password=required("ADMIN_PASSWORD"),
        database_path=os.environ.get("DATABASE_PATH", "./fleetwatch.db"),
        down_after_seconds=int(os.environ.get("DOWN_AFTER_SECONDS", "45")),
    )
