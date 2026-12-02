import pytest

from agent.deploy import AppTarget, deploy

TARGET = AppTarget(image="reg/demo", container="app", port="8081", health_retries=3, health_interval_seconds=2.0, pull_timeout_seconds=120.0)


class FakeDocker:
    def __init__(self, running_tag="v2", pull_ok=True, broken_tags=("v3",), logs="line1\nline2"):
        self.running_tag = running_tag
        self.pull_ok = pull_ok
        self.broken_tags = broken_tags
        self.logs = logs
        self.calls = []
        self.timeouts = {}

    def run(self, command, timeout):
        self.calls.append(command)
        self.timeouts[command[1]] = timeout
        action = command[1]
        if action == "inspect":
            return (0, f"{TARGET.image}:{self.running_tag}\n", "") if self.running_tag else (1, "", "no such container")
        if action == "pull":
            return (0, "", "") if self.pull_ok else (1, "", "manifest unknown")
        if action == "rm":
            self.running_tag = None
            return 0, "", ""
        if action == "run":
            self.running_tag = command[-1].rpartition(":")[2]
            return 0, "container-id", ""
        if action == "logs":
            return 0, self.logs, ""
        raise AssertionError(f"unexpected docker command {command}")

    def check_health(self):
        return self.running_tag is not None and self.running_tag not in self.broken_tags


class Sleeper:
    def __init__(self):
        self.naps = []

    def __call__(self, seconds):
        self.naps.append(seconds)


def run_deploy(docker, tag, sleeper=None):
    sleeper = sleeper or Sleeper()
    return deploy(tag, TARGET, docker.run, docker.check_health, sleeper)


def test_healthy_new_tag_replaces_the_container():
    docker = FakeDocker(running_tag="v1")

    result = run_deploy(docker, "v2")

    assert result["status"] == "succeeded"
    assert (result["new_tag"], result["rolled_back"], result["error"]) == ("v2", False, None)
    assert result["deploy_seconds"] >= 0
    assert docker.running_tag == "v2"
    assert ["docker", "pull", "reg/demo:v2"] in docker.calls
    assert [
        "docker", "run", "-d", "--name", "app", "--restart", "unless-stopped", "-p", "127.0.0.1:8081:8080", "reg/demo:v2",
    ] in docker.calls


def test_first_deploy_with_no_container_succeeds():
    docker = FakeDocker(running_tag=None)

    result = run_deploy(docker, "v1")

    assert result["status"] == "succeeded"
    assert docker.running_tag == "v1"


def test_unhealthy_tag_rolls_back_to_the_previous_tag():
    docker = FakeDocker(running_tag="v2", logs="boot\nHTTP 500 on /health")
    sleeper = Sleeper()

    result = run_deploy(docker, "v3", sleeper)

    assert result["status"] == "failed"
    assert (result["rolled_back"], result["restored_tag"], result["new_tag"]) == (True, "v2", None)
    assert "health check failed" in result["error"]
    assert result["logs_tail"] == "boot\nHTTP 500 on /health"
    assert result["rollback_seconds"] >= 0
    assert docker.running_tag == "v2"
    assert sleeper.naps == [2.0, 2.0]


def test_logs_tail_keeps_only_the_last_20_lines():
    docker = FakeDocker(running_tag="v2", logs="\n".join(f"line {number}" for number in range(50)))

    result = run_deploy(docker, "v3")

    assert result["logs_tail"].splitlines() == [f"line {number}" for number in range(30, 50)]
    assert ["docker", "logs", "--tail", "20", "app"] in docker.calls


def test_unhealthy_tag_with_no_previous_container_reports_it_could_not_roll_back():
    docker = FakeDocker(running_tag=None)
    docker.broken_tags = ("v1",)

    result = run_deploy(docker, "v1")

    assert (result["status"], result["rolled_back"], result["restored_tag"]) == ("failed", False, None)
    assert "no previous version" in result["error"]
    assert docker.running_tag is None


def test_rollback_that_is_also_unhealthy_is_not_reported_as_rolled_back():
    docker = FakeDocker(running_tag="v2", broken_tags=("v2", "v3"))

    result = run_deploy(docker, "v3")

    assert (result["status"], result["rolled_back"], result["restored_tag"]) == ("failed", False, None)
    assert "rollback to v2 failed" in result["error"]


def test_pull_failure_leaves_the_old_container_alone():
    docker = FakeDocker(running_tag="v2", pull_ok=False)

    result = run_deploy(docker, "v9")

    assert (result["status"], result["rolled_back"]) == ("failed", False)
    assert "docker pull failed" in result["error"]
    assert docker.running_tag == "v2"
    assert not [call for call in docker.calls if call[1] in ("rm", "run")]


@pytest.mark.parametrize("tag", ["", "v2;rm -rf /", "a b", "../x", "$(id)", "v2\n", "x" * 65, "v2 && ls"])
def test_invalid_tag_runs_nothing(tag):
    docker = FakeDocker()

    result = run_deploy(docker, tag)

    assert (result["status"], result["rolled_back"]) == ("failed", False)
    assert "invalid tag" in result["error"]
    assert docker.calls == []


@pytest.mark.parametrize("tag", ["v1", "1.2.3", "v1.2-rc_1", "x" * 64])
def test_valid_tag_shapes_are_accepted(tag):
    docker = FakeDocker(running_tag="v1")
    assert run_deploy(docker, tag)["status"] == "succeeded"


def make_agent_config(tmp_path):
    from agent.agent import Config

    return Config(
        url="http://backend", token="t", node_name="local-1", cloud="local", app=TARGET,
        health_url="http://127.0.0.1:8081/health", state_dir=tmp_path, heartbeat_seconds=15.0,
        command_poll_seconds=3.0,
    )


def test_same_command_id_with_a_different_tag_is_not_treated_as_a_replay(tmp_path, monkeypatch):
    import threading

    from agent import agent as agent_module

    deployed, posted = [], []

    def fake_deploy(tag, *_args, **_kwargs):
        deployed.append(tag)
        return {"status": "succeeded", "new_tag": tag, "restored_tag": None, "rolled_back": False,
                "deploy_seconds": 1.0, "rollback_seconds": None, "error": None, "logs_tail": None}

    monkeypatch.setattr(agent_module.deploy, "deploy", fake_deploy)
    monkeypatch.setattr(agent_module, "post_result", lambda _c, i, r, _s: posted.append((i, r["new_tag"])))
    config = make_agent_config(tmp_path)
    stop = threading.Event()

    agent_module.handle_command(config, {"id": "cmd-1", "action": "deploy", "tag": "v2"}, stop)
    agent_module.handle_command(config, {"id": "cmd-1", "action": "deploy", "tag": "v3"}, stop)

    assert deployed == ["v2", "v3"]
    assert posted == [("cmd-1", "v2"), ("cmd-1", "v3")]


AGENT_ENV = {"APP_IMAGE": "reg/demo", "FLEETWATCH_URL": "http://backend", "AGENT_TOKEN": "t"}


def agent_config_from_env(monkeypatch, **extra):
    from agent.agent import load_config

    monkeypatch.delenv("PULL_TIMEOUT_SECONDS", raising=False)
    for name, value in {**AGENT_ENV, **extra}.items():
        monkeypatch.setenv(name, value)
    return load_config()


def test_docker_pull_gets_the_default_pull_timeout_of_120_seconds(monkeypatch):
    docker = FakeDocker(running_tag="v1")
    app = agent_config_from_env(monkeypatch).app

    deploy("v2", app, docker.run, docker.check_health, Sleeper())

    assert docker.timeouts["pull"] == 120


def test_docker_pull_gets_the_configured_pull_timeout(monkeypatch):
    docker = FakeDocker(running_tag="v1")
    app = agent_config_from_env(monkeypatch, PULL_TIMEOUT_SECONDS="45").app

    deploy("v2", app, docker.run, docker.check_health, Sleeper())

    assert docker.timeouts["pull"] == 45


def test_run_command_reports_a_missing_binary_instead_of_raising():
    from agent.agent import run_command

    code, _, stderr = run_command(["fleetwatch-no-such-binary"], 5)

    assert code == 127
    assert "fleetwatch-no-such-binary" in stderr


def test_a_dead_command_loop_stops_the_agent_so_systemd_can_restart_it(tmp_path):
    import threading

    from agent import agent as agent_module

    config = make_agent_config(tmp_path)
    stop = threading.Event()

    def heartbeat_that_waits(_config, stop_event):
        stop_event.wait(5)

    def command_loop_that_dies(_config, _stop_event):
        raise FileNotFoundError("docker")

    with pytest.raises(FileNotFoundError):
        agent_module.run_agent(config, stop, command_loop_that_dies, heartbeat_that_waits)

    assert stop.is_set(), "a dead command loop must stop the heartbeat thread so the process can exit"
    stop.set()
