import asyncio
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Literal
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import alerts, config, rollouts, stats
from .auth import require_admin, require_agent
from .db import Alert, Command, Node, create_session_factory
from .notify import notify

logger = logging.getLogger("fleetwatch")
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


class Heartbeat(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    cloud: str
    hostname: str
    os: str
    cpu_percent: float
    mem_percent: float
    disk_percent: float
    app_tag: str | None
    app_healthy: bool | None
    agent_cpu_percent: float
    agent_rss_mb: float
    agent_version: str
    sent_at: datetime


class DeployResult(BaseModel):
    status: Literal["succeeded", "failed"]
    new_tag: str | None = None
    restored_tag: str | None = None
    rolled_back: bool = False
    deploy_seconds: float | None = None
    rollback_seconds: float | None = None
    error: str | None = None
    logs_tail: str | None = None


def configure_logging() -> None:
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s", "%Y-%m-%dT%H:%M:%SZ")
    formatter.converter = time.gmtime
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    logging.getLogger("httpx").setLevel(logging.WARNING)


def seconds_ago_text(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} s ago"
    if seconds < 3600:
        return f"{seconds // 60} m ago"
    return f"{seconds // 3600} h ago"


def log_tick_failure(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.error("tick loop crashed, alerts have stopped", exc_info=task.exception())


def run_tick(sessions, settings: config.Settings) -> None:
    with sessions() as session:
        now = config.clock()
        messages = alerts.check_down(session, settings, now) + alerts.check_disk(session, settings, now)
        messages += rollouts.advance(session, settings, now)
    for message in messages:
        notify(settings, message)


async def tick_loop(sessions, settings: config.Settings) -> None:
    while True:
        await asyncio.to_thread(run_tick, sessions, settings)
        await asyncio.sleep(settings.tick_seconds)


def create_app(settings: config.Settings | None = None) -> FastAPI:
    configure_logging()
    settings = settings or config.load_settings()
    sessions = create_session_factory(settings.database_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(tick_loop(sessions, settings))
        task.add_done_callback(log_tick_failure)
        yield
        task.cancel()

    app = FastAPI(title="FleetWatch", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings

    def get_session():
        with sessions() as session:
            yield session

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    @app.post("/api/heartbeat", dependencies=[Depends(require_agent)])
    def heartbeat(beat: Heartbeat, session: Session = Depends(get_session)) -> dict:
        now = config.clock()
        node = session.get(Node, beat.name)
        if node is None:
            node = Node(name=beat.name, first_seen=now)
            session.add(node)
        for field, value in beat.model_dump(exclude={"agent_version", "sent_at"}).items():
            setattr(node, field, value)
        node.last_seen = now
        session.commit()
        recovered = alerts.clear_down(session, node.name, now)
        if recovered:
            notify(settings, recovered)
        logger.info("heartbeat from %s cpu=%.1f%% mem=%.1f%%", node.name, node.cpu_percent, node.mem_percent)
        return {"status": "ok"}

    @app.get("/api/agents/{name}/command", dependencies=[Depends(require_agent)])
    def agent_command(name: str, session: Session = Depends(get_session)) -> dict:
        command = rollouts.next_command(session, name, config.clock())
        if command is None:
            return {"command": None}
        return {"command": {"id": command.id, "action": command.action, "tag": command.tag}}

    @app.post("/api/agents/{name}/commands/{command_id}/result", dependencies=[Depends(require_agent)])
    def command_result(
        name: str, command_id: str, result: DeployResult, session: Session = Depends(get_session)
    ) -> dict:
        command = session.get(Command, command_id)
        if command is None or command.node_name != name:
            raise HTTPException(404, "no such command for this node")
        stored = rollouts.store_result(session, command, result.model_dump(), config.clock())
        logger.info("result for command %s from %s: %s", command_id, name, result.status)
        return {"status": "stored" if stored else "ignored"}

    @app.get("/rollouts/new", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
    def new_rollout_form(request: Request):
        return templates.TemplateResponse(request, "new_rollout.html", {"error": None, "tag": ""})

    @app.post("/rollouts", dependencies=[Depends(require_admin)])
    def create_rollout(request: Request, tag: str = Form(), session: Session = Depends(get_session)):
        try:
            message = rollouts.start_rollout(session, settings, tag, config.clock())
        except rollouts.RolloutRejected as rejection:
            context = {"error": str(rejection), "tag": tag}
            return templates.TemplateResponse(request, "new_rollout.html", context, status_code=400)
        notify(settings, message)
        return RedirectResponse("/", status_code=303)

    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
    def dashboard(request: Request, session: Session = Depends(get_session)):
        now = config.clock()
        nodes = session.scalars(select(Node).order_by(Node.name)).all()
        rows = [
            {
                "node": node,
                "is_up": node.is_up(now, settings.down_after_seconds),
                "last_seen": seconds_ago_text((now - node.last_seen).total_seconds()),
            }
            for node in nodes
        ]
        active = session.scalars(select(Alert).where(Alert.cleared_at.is_(None)).order_by(Alert.raised_at.desc())).all()
        cleared = session.scalars(
            select(Alert).where(Alert.cleared_at.is_not(None)).order_by(Alert.cleared_at.desc()).limit(20)
        ).all()
        cleared_rows = [
            {"alert": alert, "lasted": alerts.alert_duration(alert)}
            for alert in cleared
        ]
        context = {
            "rows": rows, "active_alerts": active, "cleared_alerts": cleared_rows,
            "rollouts": rollouts.recent_rollouts(session),
        }
        return templates.TemplateResponse(request, "dashboard.html", context)

    @app.get("/api/state", dependencies=[Depends(require_admin)])
    def state(session: Session = Depends(get_session)) -> dict:
        now = config.clock()
        nodes = session.scalars(select(Node).order_by(Node.name)).all()
        active = session.scalars(select(Alert).where(Alert.cleared_at.is_(None)).order_by(Alert.raised_at)).all()
        return {
            "nodes": [
                {
                    **{column: getattr(node, column) for column in Node.__table__.columns.keys()},
                    "status": "up" if node.is_up(now, settings.down_after_seconds) else "down",
                }
                for node in nodes
            ],
            "alerts": [
                {column: getattr(alert, column) for column in Alert.__table__.columns.keys()} for alert in active
            ],
            "rollouts": rollouts.recent_rollouts(session),
        }

    @app.get("/api/stats", dependencies=[Depends(require_admin)])
    def stats_route(session: Session = Depends(get_session)) -> dict:
        return stats.collect(session)

    return app
