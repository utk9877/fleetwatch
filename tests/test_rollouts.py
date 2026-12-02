import json
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from agent import agent as agent_module
from backend.app import config, rollouts
from backend.app.db import Command, Rollout, RolloutStatus, RolloutStep, StepStatus, create_session_factory
from backend.app.main import create_app
from tests.test_alerts import AUTH, make_node, make_settings
from tests.test_deploy import make_agent_config

NODES = ["local-1", "local-2", "local-3"]
BEARER = {"Authorization": "Bearer token"}
SUCCEEDED = {
    "status": "succeeded", "new_tag": "v2", "restored_tag": None, "rolled_back": False,
    "deploy_seconds": 12.5, "rollback_seconds": None, "error": None, "logs_tail": None,
}
FAILED_AND_ROLLED_BACK = {
    "status": "failed", "new_tag": None, "restored_tag": "v2", "rolled_back": True,
    "deploy_seconds": 24.8, "rollback_seconds": 6.1,
    "error": "health check failed after 10 attempts", "logs_tail": "HTTP 500",
}


class Fleet:
    """The backend under test plus three simulated agents driven by the test."""

    def __init__(self, tmp_path, app_tags=None, down=()):
        self.settings = make_settings(tmp_path)
        self.client = TestClient(create_app(self.settings))
        self.sessions = create_session_factory(self.settings.database_path)
        app_tags = app_tags or {}
        for name in NODES:
            if name in down:
                self.insert_down_node(name)
            else:
                self.heartbeat(name, app_tags.get(name, "v1"))

    def insert_down_node(self, name):
        with self.sessions() as session:
            session.add(make_node(name, config.clock() - timedelta(seconds=300)))
            session.commit()

    def heartbeat(self, name, app_tag):
        body = {
            "name": name, "cloud": "local", "hostname": "host", "os": "macOS", "cpu_percent": 1.0,
            "mem_percent": 1.0, "disk_percent": 40.0, "app_tag": app_tag, "app_healthy": True,
            "agent_cpu_percent": 0.1, "agent_rss_mb": 20.0, "agent_version": "1.0.0",
            "sent_at": "2026-12-03T10:00:00Z",
        }
        assert self.client.post("/api/heartbeat", json=body, headers=BEARER).status_code == 200

    def start(self, tag):
        return self.client.post("/rollouts", data={"tag": tag}, auth=AUTH, follow_redirects=False)

    def tick(self, seconds=0):
        with self.sessions() as session:
            return rollouts.advance(session, self.settings, config.clock() + timedelta(seconds=seconds))

    def poll(self, name):
        response = self.client.get(f"/api/agents/{name}/command", headers=BEARER)
        assert response.status_code == 200
        return response.json()["command"]

    def report(self, name, command_id, result):
        return self.client.post(f"/api/agents/{name}/commands/{command_id}/result", json=result, headers=BEARER)

    def latest(self):
        return self.client.get("/api/state", auth=AUTH).json()["rollouts"][0]

    def run_agents(self, outcomes):
        received = []
        for _ in range(12):
            self.tick()
            for name in NODES:
                command = self.poll(name)
                if command is not None:
                    received.append(name)
                    assert self.report(name, command["id"], outcomes[name]).json() == {"status": "stored"}
        return received

    def command_rows(self):
        with self.sessions() as session:
            return list(session.scalars(select(Command).order_by(Command.created_at)))


@pytest.fixture
def fleet(tmp_path):
    return Fleet(tmp_path)


def step_statuses(rollout):
    return [step["status"] for step in rollout["steps"]]


def test_rollout_to_v2_upgrades_all_three_servers_one_at_a_time_in_name_order(fleet):
    assert fleet.start("v2").status_code == 303

    fleet.tick()
    assert fleet.poll("local-2") is None
    assert fleet.poll("local-3") is None
    first = fleet.poll("local-1")
    assert first == {"id": first["id"], "action": "deploy", "tag": "v2"}
    assert fleet.poll("local-2") is None

    assert fleet.report("local-1", first["id"], SUCCEEDED).status_code == 200
    received = ["local-1"] + fleet.run_agents({name: SUCCEEDED for name in NODES})

    rollout = fleet.latest()
    assert received == NODES
    assert rollout["status"] == "succeeded"
    assert step_statuses(rollout) == ["succeeded"] * 3
    assert [step["node_name"] for step in rollout["steps"]] == NODES
    assert [step["deploy_seconds"] for step in rollout["steps"]] == [12.5] * 3
    for earlier, later in zip(rollout["steps"], rollout["steps"][1:]):
        assert earlier["finished_at"] <= later["started_at"]
    assert rollout["message"].startswith("✅ ROLLOUT v2 complete on 3 servers in ")
    assert rollout["finished_at"] is not None


def test_rollout_to_v3_halts_at_the_canary_and_never_commands_the_others(fleet):
    fleet.start("v3")
    outcomes = {name: FAILED_AND_ROLLED_BACK for name in NODES}

    received = fleet.run_agents(outcomes)

    rollout = fleet.latest()
    assert received == ["local-1"]
    assert rollout["status"] == "failed"
    assert step_statuses(rollout) == ["failed", "not_started", "not_started"]
    canary = rollout["steps"][0]
    assert (canary["rolled_back"], canary["rollback_seconds"], canary["deploy_seconds"]) == (True, 6.1, 24.8)
    assert canary["error"] == "health check failed after 10 attempts"
    assert [step["command_id"] for step in rollout["steps"][1:]] == [None, None]
    assert [command.node_name for command in fleet.command_rows()] == ["local-1"]
    assert rollout["message"] == (
        "❌ ROLLOUT v3 FAILED on local-1 (health check failed after 10 attempts, rolled back to v2). "
        "2 servers untouched."
    )
    assert fleet.tick() == []
    assert fleet.poll("local-2") is None
    assert fleet.poll("local-3") is None


def test_failure_on_a_later_server_leaves_only_the_remaining_servers_untouched(fleet):
    fleet.start("v3")
    outcomes = {"local-1": {**SUCCEEDED, "new_tag": "v3"}, "local-2": FAILED_AND_ROLLED_BACK}

    received = fleet.run_agents(outcomes)

    rollout = fleet.latest()
    assert received == ["local-1", "local-2"]
    assert step_statuses(rollout) == ["succeeded", "failed", "not_started"]
    assert rollout["message"].endswith("1 server untouched.")


def test_tick_reports_the_final_message_once(fleet):
    fleet.start("v3")
    fleet.tick()
    fleet.report("local-1", fleet.poll("local-1")["id"], FAILED_AND_ROLLED_BACK)

    messages = fleet.tick()

    assert len(messages) == 1 and messages[0].startswith("❌ ROLLOUT v3 FAILED on local-1")
    assert fleet.tick() == []


def test_server_that_never_answers_times_out_and_halts_the_rollout(fleet):
    fleet.start("v2")
    fleet.tick()
    command = fleet.poll("local-1")

    assert fleet.tick(seconds=fleet.settings.deploy_timeout_seconds - 1) == []
    assert step_statuses(fleet.latest())[0] == "in_progress"
    messages = fleet.tick(seconds=fleet.settings.deploy_timeout_seconds + 1)

    rollout = fleet.latest()
    assert step_statuses(rollout) == ["timed_out", "not_started", "not_started"]
    assert rollout["status"] == "failed"
    waited = fleet.settings.deploy_timeout_seconds
    assert rollout["steps"][0]["error"] == f"no result after {waited} s"
    assert messages == [
        f"❌ ROLLOUT v2 FAILED on local-1 (no result after {waited} s). 2 servers untouched."
    ]
    assert fleet.poll("local-1") is None
    assert fleet.command_rows()[0].result_json is None

    assert fleet.report("local-1", command["id"], SUCCEEDED).json() == {"status": "stored"}

    assert json.loads(fleet.command_rows()[0].result_json)["new_tag"] == "v2"
    fleet.tick()
    late = fleet.latest()
    assert step_statuses(late) == ["timed_out", "not_started", "not_started"]
    assert late["status"] == "failed"
    assert late["steps"][0]["error"] == f"no result after {waited} s"
    assert fleet.report("local-1", command["id"], FAILED_AND_ROLLED_BACK).json() == {"status": "ignored"}
    assert json.loads(fleet.command_rows()[0].result_json)["new_tag"] == "v2"


def test_server_already_on_the_tag_is_skipped_without_a_command(tmp_path):
    fleet = Fleet(tmp_path, app_tags={"local-1": "v2"})
    fleet.start("v2")

    received = fleet.run_agents({name: SUCCEEDED for name in NODES})

    rollout = fleet.latest()
    assert received == ["local-2", "local-3"]
    assert step_statuses(rollout) == ["skipped", "succeeded", "succeeded"]
    assert rollout["steps"][0]["command_id"] is None
    assert rollout["status"] == "succeeded"


def test_rollout_where_every_server_is_already_on_the_tag_sends_nothing(tmp_path):
    fleet = Fleet(tmp_path, app_tags={name: "v2" for name in NODES})
    fleet.start("v2")

    received = fleet.run_agents({})

    assert received == []
    assert step_statuses(fleet.latest()) == ["skipped"] * 3
    assert fleet.latest()["status"] == "succeeded"


def test_rollout_is_rejected_while_a_server_is_down(tmp_path):
    fleet = Fleet(tmp_path, down=["local-3"])

    response = fleet.start("v2")

    assert response.status_code == 400
    assert "local-3" in response.text and "down" in response.text
    assert fleet.client.get("/api/state", auth=AUTH).json()["rollouts"] == []


def test_rollout_is_rejected_with_no_servers(tmp_path):
    client = TestClient(create_app(make_settings(tmp_path)))

    response = client.post("/rollouts", data={"tag": "v2"}, auth=AUTH, follow_redirects=False)

    assert response.status_code == 400
    assert "No servers" in response.text


def test_second_rollout_is_rejected_while_one_is_running(fleet):
    assert fleet.start("v2").status_code == 303

    response = fleet.start("v3")

    assert response.status_code == 400
    assert "already running" in response.text
    rollouts_seen = fleet.client.get("/api/state", auth=AUTH).json()["rollouts"]
    assert [(rollout["tag"], rollout["status"]) for rollout in rollouts_seen] == [("v2", "running")]


def test_new_rollout_is_allowed_after_the_previous_one_finished(fleet):
    fleet.start("v2")
    fleet.run_agents({name: SUCCEEDED for name in NODES})

    assert fleet.start("v3").status_code == 303


@pytest.mark.parametrize("tag", ["", " ", "v2;rm -rf /", "a b", "../x", "$(id)", "v2\n", "x" * 65, "v2&&ls"])
def test_invalid_tag_is_rejected_and_creates_nothing(fleet, tag):
    response = fleet.start(tag)

    assert response.status_code in (400, 422)
    assert fleet.client.get("/api/state", auth=AUTH).json()["rollouts"] == []
    assert fleet.command_rows() == []


def test_invalid_tag_shows_the_reason_on_the_form(fleet):
    response = fleet.start("v2;rm")

    assert response.status_code == 400
    assert "The tag must be" in response.text
    assert 'value="v2;rm"' in response.text


def test_command_goes_to_the_node_it_was_made_for_and_repeats_until_a_result_arrives(fleet):
    fleet.start("v2")
    fleet.tick()

    first = fleet.poll("local-1")
    again = fleet.poll("local-1")

    assert first == again
    assert fleet.command_rows()[0].status.value == "sent"
    assert fleet.poll("local-2") is None


def test_repeated_result_for_a_done_command_is_ignored(fleet):
    fleet.start("v3")
    fleet.tick()
    command = fleet.poll("local-1")
    assert fleet.report("local-1", command["id"], FAILED_AND_ROLLED_BACK).json() == {"status": "stored"}

    assert fleet.report("local-1", command["id"], SUCCEEDED).json() == {"status": "ignored"}

    fleet.tick()
    assert step_statuses(fleet.latest())[0] == "failed"
    assert fleet.command_rows()[0].result_json.count('"succeeded"') == 0


def test_result_for_an_unknown_command_or_another_nodes_command_is_rejected(fleet):
    fleet.start("v2")
    fleet.tick()
    command = fleet.poll("local-1")

    assert fleet.report("local-1", str(uuid.uuid4()), SUCCEEDED).status_code == 404
    assert fleet.report("local-2", command["id"], SUCCEEDED).status_code == 404
    assert fleet.report("local-1", command["id"], {**SUCCEEDED, "status": "bogus"}).status_code == 422
    assert fleet.command_rows()[0].status.value == "sent"


def test_agent_endpoints_reject_a_wrong_or_missing_token(fleet):
    fleet.start("v2")
    fleet.tick()
    command = fleet.poll("local-1")
    wrong = {"Authorization": "Bearer nope"}

    assert fleet.client.get("/api/agents/local-1/command", headers=wrong).status_code == 401
    assert fleet.client.get("/api/agents/local-1/command").status_code == 401
    result_url = f"/api/agents/local-1/commands/{command['id']}/result"
    assert fleet.client.post(result_url, json=SUCCEEDED, headers=wrong).status_code == 401
    assert fleet.client.post(result_url, json=SUCCEEDED).status_code == 401
    assert fleet.command_rows()[0].status.value == "sent"


def test_admin_endpoints_reject_wrong_or_missing_basic_auth(fleet):
    for auth in (None, ("admin", "wrong"), ("nobody", "pw")):
        assert fleet.client.post("/rollouts", data={"tag": "v2"}, auth=auth, follow_redirects=False).status_code == 401
        assert fleet.client.get("/rollouts/new", auth=auth).status_code == 401
    assert fleet.client.get("/api/state", headers=BEARER).status_code == 401
    assert fleet.client.get("/rollouts/new", headers=BEARER).status_code == 401
    assert fleet.client.get("/api/state", auth=AUTH).json()["rollouts"] == []


def test_pages_show_the_rollout_form_and_the_rollout_table(fleet):
    form = fleet.client.get("/rollouts/new", auth=AUTH)
    assert form.status_code == 200 and 'name="tag"' in form.text

    fleet.start("v3")
    fleet.run_agents({name: FAILED_AND_ROLLED_BACK for name in NODES})
    dashboard = fleet.client.get("/", auth=AUTH)

    assert dashboard.status_code == 200
    assert "Start rolling upgrade" in dashboard.text
    assert "not_started" in dashboard.text
    assert "FAILED on local-1" in dashboard.text


@pytest.fixture
def session(tmp_path):
    with create_session_factory(make_settings(tmp_path).database_path)() as session:
        yield session


def test_database_rejects_a_second_running_rollout(session):
    session.add(Rollout(tag="v2", status=RolloutStatus.succeeded, started_at=config.clock()))
    session.add(Rollout(tag="v3", status=RolloutStatus.running, started_at=config.clock()))
    session.commit()
    session.add(Rollout(tag="v4", status=RolloutStatus.running, started_at=config.clock()))
    with pytest.raises(IntegrityError):
        session.commit()


@pytest.fixture
def parent_rollout_id(session):
    rollout = Rollout(tag="v1", status=RolloutStatus.succeeded, started_at=config.clock())
    session.add(rollout)
    session.commit()
    return rollout.id


@pytest.mark.parametrize(
    "insert",
    [
        "INSERT INTO rollouts (tag, status, started_at) VALUES ('v2', 'bogus', '2026-12-03')",
        "INSERT INTO rollout_steps (rollout_id, position, node_name, status, rolled_back) VALUES (:rollout, 1, 'n', 'bogus', 0)",
        "INSERT INTO commands (id, node_name, action, tag, status, created_at) VALUES (:id, 'n', 'deploy', 'v2', 'bogus', '2026-12-03')",
        "INSERT INTO commands (id, node_name, action, tag, status, created_at) VALUES (:id, 'n', 'reboot', 'v2', 'queued', '2026-12-03')",
    ],
)
def test_database_rejects_values_outside_the_status_enums(session, parent_rollout_id, insert):
    with pytest.raises(IntegrityError, match="CHECK constraint failed"):
        session.execute(text(insert), {"rollout": parent_rollout_id, "id": str(uuid.uuid4())})


def test_database_rejects_duplicate_positions_and_nodes_within_a_rollout(session, parent_rollout_id):
    session.add(RolloutStep(rollout_id=parent_rollout_id, position=1, node_name="a", status=StepStatus.pending))
    session.commit()
    for position, node in ((1, "b"), (2, "a")):
        session.add(RolloutStep(rollout_id=parent_rollout_id, position=position, node_name=node, status=StepStatus.pending))
        with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
            session.commit()
        session.rollback()


def test_database_rejects_a_rollout_step_with_no_rollout(session):
    with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
        session.execute(
            text(
                "INSERT INTO rollout_steps (rollout_id, position, node_name, status, rolled_back) "
                "VALUES (999, 1, 'n', 'pending', 0)"
            )
        )


def test_database_rejects_a_command_with_no_rollout_step(session):
    with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
        session.execute(
            text(
                "INSERT INTO commands (id, node_name, action, tag, rollout_step_id, status, created_at) "
                "VALUES (:id, 'n', 'deploy', 'v2', 999, 'queued', '2026-12-03')"
            ),
            {"id": str(uuid.uuid4())},
        )


def test_database_accepts_a_step_and_command_that_have_real_parents(session, parent_rollout_id):
    step = RolloutStep(rollout_id=parent_rollout_id, position=1, node_name="a", status=StepStatus.pending)
    session.add(step)
    session.commit()
    session.add(
        Command(
            id=str(uuid.uuid4()), node_name="a", action="deploy", tag="v2", rollout_step_id=step.id,
            status="queued", created_at=config.clock(),
        )
    )
    session.commit()


def test_a_result_claiming_success_for_another_tag_does_not_succeed_the_step(tmp_path):
    fleet = Fleet(tmp_path)
    assert fleet.start("v3").status_code == 303
    fleet.tick()
    command = fleet.poll("local-1")

    fleet.report("local-1", command["id"], {**SUCCEEDED, "new_tag": "v2"})
    fleet.tick()

    rollout = fleet.latest()
    assert [step["status"] for step in rollout["steps"]] == ["failed", "not_started", "not_started"]
    assert rollout["status"] == "failed"


def test_database_rejects_a_second_command_for_one_rollout_step(tmp_path):
    fleet = Fleet(tmp_path)
    fleet.start("v2")
    fleet.tick()
    with fleet.sessions() as session:
        step_id = session.scalars(select(RolloutStep.id).order_by(RolloutStep.position)).first()
        with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
            session.execute(
                text(
                    "insert into commands (id, node_name, action, tag, rollout_step_id, status, created_at) "
                    "values (:id, 'local-1', 'deploy', 'v2', :step, 'queued', '2026-12-03 10:00:00')"
                ),
                {"id": str(uuid.uuid4()), "step": step_id},
            )


def test_command_ids_are_uuid4_strings(fleet):
    fleet.start("v2")
    fleet.tick()

    command = fleet.poll("local-1")

    assert isinstance(command["id"], str)
    assert uuid.UUID(command["id"]).version == 4


def test_oldest_command_is_returned_even_when_its_id_sorts_last(session):
    first, second = sorted(str(uuid.uuid4()) for _ in range(2))
    earlier, later = config.clock(), config.clock() + timedelta(seconds=5)
    for command_id, created_at in ((second, earlier), (first, later)):
        session.add(
            Command(
                id=command_id, node_name="a", action="deploy", tag="v2", status="queued", created_at=created_at,
            )
        )
    session.commit()

    command = rollouts.next_command(session, "a", config.clock())

    assert command.id == second


def test_command_id_from_a_rebuilt_database_is_not_mistaken_for_a_saved_one(tmp_path, monkeypatch):
    import threading

    deployed = []

    def fake_deploy(tag, *_args, **_kwargs):
        deployed.append(tag)
        return SUCCEEDED

    monkeypatch.setattr(agent_module.deploy, "deploy", fake_deploy)
    monkeypatch.setattr(agent_module, "post_result", lambda *_args: None)
    agent_config = make_agent_config(tmp_path / "agent_state")
    stop = threading.Event()
    seen = []
    for database in ("first", "rebuilt"):
        (tmp_path / database).mkdir()
        fleet = Fleet(tmp_path / database)
        fleet.start("v2")
        fleet.tick()
        command = fleet.poll("local-1")
        seen.append(command["id"])
        agent_module.handle_command(agent_config, command, stop)

    assert seen[0] != seen[1]
    assert deployed == ["v2", "v2"]


def test_deploy_timeout_defaults_to_300_seconds(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TOKEN", "token")
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    monkeypatch.delenv("DEPLOY_TIMEOUT_SECONDS", raising=False)

    assert config.load_settings().deploy_timeout_seconds == 300
    assert make_settings(tmp_path).deploy_timeout_seconds == 300


def test_result_for_a_command_the_agent_never_received_is_not_accepted(fleet):
    fleet.start("v2")
    fleet.tick()
    [command] = fleet.command_rows()
    assert command.status.value == "queued"

    response = fleet.report("local-1", command.id, {**SUCCEEDED, "new_tag": "v2"})

    assert response.json() == {"status": "ignored"}
    fleet.tick()
    assert step_statuses(fleet.latest())[0] == "in_progress"
    assert fleet.command_rows()[0].result_json is None


def test_the_api_schema_and_docs_pages_are_not_served(fleet):
    assert fleet.client.get("/openapi.json").status_code == 404
    assert fleet.client.get("/docs").status_code == 404
