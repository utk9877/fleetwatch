import json
import re
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .alerts import format_duration
from .config import Settings
from .db import (
    TERMINAL_STEP_STATUSES, Command, CommandAction, CommandStatus, Node, Rollout, RolloutStatus,
    RolloutStep, StepStatus,
)

TAG_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class RolloutRejected(Exception):
    pass


def valid_tag(tag: str) -> bool:
    return TAG_PATTERN.fullmatch(tag) is not None


def plural_servers(count: int) -> str:
    return f"{count} server" if count == 1 else f"{count} servers"


def start_rollout(session: Session, settings: Settings, tag: str, now: datetime) -> str:
    if not valid_tag(tag):
        raise RolloutRejected("The tag must be 1 to 64 characters from A-Z a-z 0-9 . _ -")
    nodes = session.scalars(select(Node).order_by(Node.name)).all()
    if not nodes:
        raise RolloutRejected("No servers have reported yet, so there is nothing to upgrade.")
    down = [node.name for node in nodes if not node.is_up(now, settings.down_after_seconds)]
    if down:
        raise RolloutRejected(f"Cannot start while a server is down: {', '.join(down)}.")
    rollout = Rollout(tag=tag, status=RolloutStatus.running, started_at=now)
    session.add(rollout)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise RolloutRejected("Another rollout is already running.")
    for position, node in enumerate(nodes, start=1):
        session.add(RolloutStep(rollout_id=rollout.id, position=position, node_name=node.name, status=StepStatus.pending))
    session.commit()
    return f"🚀 ROLLOUT {tag} started on {plural_servers(len(nodes))}"


def next_command(session: Session, node_name: str, now: datetime) -> Command | None:
    command = session.scalars(
        select(Command)
        .where(Command.node_name == node_name, Command.status.in_([CommandStatus.queued, CommandStatus.sent]))
        .order_by(Command.created_at)
    ).first()
    if command is not None and command.status == CommandStatus.queued:
        command.status = CommandStatus.sent
        command.sent_at = now
        session.commit()
    return command


def store_result(session: Session, command: Command, result: dict, now: datetime) -> bool:
    if command.status == CommandStatus.queued or command.result_json is not None:
        return False
    command.result_json = json.dumps(result)
    if command.status != CommandStatus.done:
        command.status = CommandStatus.done
        command.completed_at = now
    session.commit()
    return True


def begin_step(session: Session, rollout: Rollout, step: RolloutStep, now: datetime) -> None:
    node = session.get(Node, step.node_name)
    step.started_at = now
    if node.app_tag == rollout.tag:
        step.status = StepStatus.skipped
        step.finished_at = now
        return
    session.add(
        Command(
            node_name=step.node_name, action=CommandAction.deploy, tag=rollout.tag,
            rollout_step_id=step.id, status=CommandStatus.queued, created_at=now,
        )
    )
    step.status = StepStatus.in_progress


def finish_step(session: Session, settings: Settings, step: RolloutStep, now: datetime) -> None:
    command = session.scalars(select(Command).where(Command.rollout_step_id == step.id)).one()
    if command.status == CommandStatus.done and command.result_json is not None:
        result = json.loads(command.result_json)
        step.status = StepStatus(result["status"])
        if step.status == StepStatus.succeeded and result["new_tag"] != command.tag:
            step.status = StepStatus.failed
            result = {**result, "error": f"agent reported tag {result['new_tag']!r}, not {command.tag!r}"}
        step.finished_at = command.completed_at
        step.deploy_seconds = result["deploy_seconds"]
        step.rolled_back = result["rolled_back"]
        step.rollback_seconds = result["rollback_seconds"]
        step.error = result["error"]
    elif (now - step.started_at).total_seconds() > settings.deploy_timeout_seconds:
        step.status = StepStatus.timed_out
        step.finished_at = now
        step.error = f"no result after {settings.deploy_timeout_seconds} s"
        command.status = CommandStatus.done
        command.completed_at = now


def failure_message(rollout: Rollout, failed: RolloutStep, untouched: int, restored_tag: str | None) -> str:
    detail = failed.error
    if failed.rolled_back:
        detail = f"{failed.error}, rolled back to {restored_tag}"
    return (
        f"❌ ROLLOUT {rollout.tag} FAILED on {failed.node_name} ({detail}). "
        f"{plural_servers(untouched)} untouched."
    )


def restored_tag_of(session: Session, step: RolloutStep) -> str | None:
    command = session.scalars(select(Command).where(Command.rollout_step_id == step.id)).one()
    if command.result_json is None:
        return None
    return json.loads(command.result_json)["restored_tag"]


def advance(session: Session, settings: Settings, now: datetime) -> list[str]:
    rollout = session.scalars(select(Rollout).where(Rollout.status == RolloutStatus.running)).first()
    if rollout is None:
        return []
    steps = session.scalars(select(RolloutStep).where(RolloutStep.rollout_id == rollout.id).order_by(RolloutStep.position)).all()
    current = next((step for step in steps if step.status not in TERMINAL_STEP_STATUSES), None)
    if current is not None and current.status == StepStatus.pending:
        begin_step(session, rollout, current, now)
    elif current is not None:
        finish_step(session, settings, current, now)
    session.flush()

    failed = next((step for step in steps if step.status in (StepStatus.failed, StepStatus.timed_out)), None)
    if failed is not None:
        later = [step for step in steps if step.position > failed.position]
        for step in later:
            step.status = StepStatus.not_started
        rollout.status = RolloutStatus.failed
        rollout.message = failure_message(rollout, failed, len(later), restored_tag_of(session, failed))
    elif all(step.status in (StepStatus.succeeded, StepStatus.skipped) for step in steps):
        rollout.status = RolloutStatus.succeeded
        took = format_duration((now - rollout.started_at).total_seconds())
        rollout.message = f"✅ ROLLOUT {rollout.tag} complete on {plural_servers(len(steps))} in {took}"
    else:
        session.commit()
        return []
    rollout.finished_at = now
    session.commit()
    return [rollout.message]


def recent_rollouts(session: Session, limit: int = 10) -> list[dict]:
    rollouts = session.scalars(select(Rollout).order_by(Rollout.id.desc()).limit(limit)).all()
    view = []
    for rollout in rollouts:
        steps = session.scalars(
            select(RolloutStep).where(RolloutStep.rollout_id == rollout.id).order_by(RolloutStep.position)
        ).all()
        command_ids = dict(
            session.execute(
                select(Command.rollout_step_id, Command.id).where(Command.rollout_step_id.in_([step.id for step in steps]))
            ).all()
        )
        view.append(
            {
                **{column: getattr(rollout, column) for column in Rollout.__table__.columns.keys()},
                "steps": [
                    {
                        **{column: getattr(step, column) for column in RolloutStep.__table__.columns.keys()},
                        "command_id": command_ids.get(step.id),
                    }
                    for step in steps
                ],
            }
        )
    return view
