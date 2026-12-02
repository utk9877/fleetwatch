from statistics import mean, median

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Alert, AlertType, Node, Rollout, RolloutStatus, RolloutStep


def summarize(values: list[float]) -> dict:
    if not values:
        return {"count": 0, "median": None, "max": None}
    return {"count": len(values), "median": round(median(values), 2), "max": round(max(values), 2)}


def down_detection(session: Session) -> dict:
    alerts = session.scalars(
        select(Alert).where(Alert.type == AlertType.down, Alert.last_seen_at_raise.is_not(None))
    )
    return summarize([(alert.raised_at - alert.last_seen_at_raise).total_seconds() for alert in alerts])


def rollout_durations(session: Session) -> dict:
    rollouts = session.scalars(
        select(Rollout).where(Rollout.status == RolloutStatus.succeeded, Rollout.finished_at.is_not(None))
    )
    return summarize([(rollout.finished_at - rollout.started_at).total_seconds() for rollout in rollouts])


def deploy_durations(session: Session) -> dict:
    return summarize(
        list(session.scalars(select(RolloutStep.deploy_seconds).where(RolloutStep.deploy_seconds.is_not(None))))
    )


def rollback_durations(session: Session) -> dict:
    return summarize(
        list(session.scalars(select(RolloutStep.rollback_seconds).where(RolloutStep.rollback_seconds.is_not(None))))
    )


def agent_footprint(session: Session) -> dict:
    nodes = session.scalars(select(Node).order_by(Node.name)).all()
    return {
        "count": len(nodes),
        "nodes": [
            {"name": node.name, "cpu_percent": node.agent_cpu_percent, "rss_mb": node.agent_rss_mb} for node in nodes
        ],
        "average_cpu_percent": round(mean(node.agent_cpu_percent for node in nodes), 2) if nodes else None,
        "average_rss_mb": round(mean(node.agent_rss_mb for node in nodes), 2) if nodes else None,
    }


def collect(session: Session) -> dict:
    return {
        "down_detection_seconds": down_detection(session),
        "rollout_seconds": rollout_durations(session),
        "deploy_seconds": deploy_durations(session),
        "rollback_seconds": rollback_durations(session),
        "agent": agent_footprint(session),
    }
