from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .db import Alert, AlertType, Node


def format_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    return f"{seconds // 60}m {seconds % 60}s"


def alert_duration(alert) -> str:
    began = alert.last_seen_at_raise or alert.raised_at
    return format_duration((alert.cleared_at - began).total_seconds())


def find_active(session: Session, node_name: str, type: AlertType) -> Alert | None:
    return session.scalars(
        select(Alert).where(Alert.node_name == node_name, Alert.type == type, Alert.cleared_at.is_(None))
    ).first()


def raise_alert(
    session: Session, node_name: str, type: AlertType, message: str, now: datetime,
    last_seen_at_raise: datetime | None = None,
) -> None:
    session.add(
        Alert(
            node_name=node_name, type=type, message=message, raised_at=now,
            last_seen_at_raise=last_seen_at_raise,
        )
    )


def check_down(session: Session, settings: Settings, now: datetime) -> list[str]:
    messages = []
    for node in session.scalars(select(Node).order_by(Node.name)):
        silent_seconds = (now - node.last_seen).total_seconds()
        if silent_seconds > settings.down_after_seconds and find_active(session, node.name, AlertType.down) is None:
            message = f"🔴 DOWN: {node.name} has not reported for {int(silent_seconds)} s"
            raise_alert(session, node.name, AlertType.down, message, now, node.last_seen)
            messages.append(message)
    session.commit()
    return messages


def clear_down(session: Session, node_name: str, now: datetime) -> str | None:
    alert = find_active(session, node_name, AlertType.down)
    if alert is None:
        return None
    alert.cleared_at = now
    session.commit()
    down_for = format_duration((now - alert.last_seen_at_raise).total_seconds())
    return f"🟢 RECOVERED: {node_name} is reporting again (down for {down_for})"


def check_disk(session: Session, settings: Settings, now: datetime) -> list[str]:
    messages = []
    for node in session.scalars(select(Node).order_by(Node.name)):
        alert = find_active(session, node.name, AlertType.disk)
        over = node.disk_percent >= settings.disk_alert_percent
        if over and alert is None:
            message = f"🟠 DISK: {node.name} disk at {node.disk_percent:.0f}%"
            raise_alert(session, node.name, AlertType.disk, message, now)
            messages.append(message)
        elif not over and alert is not None:
            alert.cleared_at = now
            messages.append(f"🟢 DISK OK: {node.name} disk at {node.disk_percent:.0f}%")
    session.commit()
    return messages
