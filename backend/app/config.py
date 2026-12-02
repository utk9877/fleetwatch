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
    discord_webhook_url: str
    disk_alert_percent: float
    tick_seconds: float
    deploy_timeout_seconds: int = 180


def load_settings() -> Settings:
    return Settings(
        agent_token=required("AGENT_TOKEN"),
        admin_user=os.environ.get("ADMIN_USER", "admin"),
        admin_password=required("ADMIN_PASSWORD"),
        database_path=os.environ.get("DATABASE_PATH", "./fleetwatch.db"),
        down_after_seconds=int(os.environ.get("DOWN_AFTER_SECONDS", "45")),
        discord_webhook_url=os.environ.get("DISCORD_WEBHOOK_URL", ""),
        disk_alert_percent=float(os.environ.get("DISK_ALERT_PERCENT", "90")),
        tick_seconds=float(os.environ.get("TICK_SECONDS", "2")),
        deploy_timeout_seconds=int(os.environ.get("DEPLOY_TIMEOUT_SECONDS", "180")),
    )
