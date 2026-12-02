from pathlib import Path

import pytest

from agent.agent import load_config


@pytest.fixture(autouse=True)
def base_env(monkeypatch):
    monkeypatch.setenv("APP_IMAGE", "reg/demo")
    monkeypatch.setenv("FLEETWATCH_URL", "http://backend:8000")
    monkeypatch.setenv("AGENT_TOKEN", "t")
    monkeypatch.setenv("NODE_NAME", "node-a")
    monkeypatch.delenv("STATE_DIR", raising=False)
    monkeypatch.delenv("CLOUD", raising=False)


def test_state_dir_on_aws_is_the_agents_own_directory(monkeypatch):
    monkeypatch.setenv("CLOUD", "aws")
    assert load_config().state_dir == Path("/var/lib/fleetwatch-agent")


def test_state_dir_is_per_node_when_cloud_is_unset():
    assert load_config().state_dir == Path("./state/node-a")


def test_state_dir_is_per_node_when_cloud_is_local(monkeypatch):
    monkeypatch.setenv("CLOUD", "local")
    assert load_config().state_dir == Path("./state/node-a")
