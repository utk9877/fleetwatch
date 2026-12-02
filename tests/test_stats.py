from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from backend.app import stats
from backend.app.db import Alert, AlertType, Rollout, RolloutStatus, RolloutStep, StepStatus, create_session_factory
from backend.app.main import create_app
from tests.test_alerts import AUTH, T0, make_node, make_settings


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture
def session(settings):
    with create_session_factory(settings.database_path)() as session:
        yield session


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as client:
        yield client


def add_down_alert(session, detection_seconds: float, with_last_seen: bool = True) -> None:
    session.add(Alert(
        node_name="aws-1", type=AlertType.down, message="down", raised_at=T0 + timedelta(seconds=detection_seconds),
        cleared_at=T0 + timedelta(hours=1), last_seen_at_raise=T0 if with_last_seen else None,
    ))


def add_rollout(session, seconds: float | None, status: RolloutStatus = RolloutStatus.succeeded) -> Rollout:
    finished = None if seconds is None else T0 + timedelta(seconds=seconds)
    rollout = Rollout(tag="v2", status=status, started_at=T0, finished_at=finished, message=None)
    session.add(rollout)
    session.flush()
    return rollout


def add_step(session, rollout, position, deploy_seconds=None, rollback_seconds=None) -> None:
    session.add(RolloutStep(
        rollout_id=rollout.id, position=position, node_name=f"aws-{position}", status=StepStatus.succeeded,
        deploy_seconds=deploy_seconds, rolled_back=rollback_seconds is not None, rollback_seconds=rollback_seconds,
    ))


def test_down_detection_median_and_max_over_an_odd_number_of_samples(session):
    for seconds in (47, 50, 46):
        add_down_alert(session, seconds)
    session.commit()

    assert stats.down_detection(session) == {"count": 3, "median": 47.0, "max": 50.0}


def test_down_detection_median_is_the_mean_of_the_middle_two_for_an_even_number_of_samples(session):
    for seconds in (46, 48, 60, 47):
        add_down_alert(session, seconds)
    session.commit()

    assert stats.down_detection(session) == {"count": 4, "median": 47.5, "max": 60.0}


def test_down_detection_ignores_alerts_without_last_seen_and_disk_alerts(session):
    add_down_alert(session, 47)
    add_down_alert(session, 900, with_last_seen=False)
    session.add(Alert(node_name="aws-1", type=AlertType.disk, message="disk", raised_at=T0 + timedelta(seconds=99),
                      last_seen_at_raise=T0))
    session.commit()

    assert stats.down_detection(session) == {"count": 1, "median": 47.0, "max": 47.0}


def test_rollout_durations_count_only_finished_successful_rollouts(session):
    add_rollout(session, 60)
    add_rollout(session, 100)
    add_rollout(session, 10, RolloutStatus.failed)
    add_rollout(session, None, RolloutStatus.running)
    session.commit()

    assert stats.rollout_durations(session) == {"count": 2, "median": 80.0, "max": 100.0}


def test_deploy_seconds_median_and_max_over_odd_and_even_sample_counts(session):
    rollout = add_rollout(session, 60)
    for position, seconds in enumerate((12.0, 30.0, 18.0), start=1):
        add_step(session, rollout, position, deploy_seconds=seconds)
    session.commit()
    assert stats.deploy_durations(session) == {"count": 3, "median": 18.0, "max": 30.0}

    add_step(session, rollout, 4, deploy_seconds=40.0)
    session.commit()
    assert stats.deploy_durations(session) == {"count": 4, "median": 24.0, "max": 40.0}


def test_rollback_seconds_use_only_steps_that_rolled_back(session):
    rollout = add_rollout(session, 60)
    add_step(session, rollout, 1, deploy_seconds=12.0, rollback_seconds=8.5)
    add_step(session, rollout, 2, deploy_seconds=14.0)
    session.commit()

    assert stats.rollback_durations(session) == {"count": 1, "median": 8.5, "max": 8.5}


def test_figures_are_rounded_to_two_decimals(session):
    add_rollout_with_steps = add_rollout(session, 60)
    add_step(session, add_rollout_with_steps, 1, deploy_seconds=1.23456)
    session.commit()

    assert stats.deploy_durations(session)["median"] == 1.23


def test_agent_footprint_lists_each_node_and_averages_across_nodes(session):
    first, second = make_node("aws-1", T0), make_node("aws-2", T0)
    first.agent_cpu_percent, first.agent_rss_mb = 0.2, 20.0
    second.agent_cpu_percent, second.agent_rss_mb = 0.4, 30.0
    session.add_all([second, first])
    session.commit()

    assert stats.agent_footprint(session) == {
        "count": 2,
        "nodes": [
            {"name": "aws-1", "cpu_percent": 0.2, "rss_mb": 20.0},
            {"name": "aws-2", "cpu_percent": 0.4, "rss_mb": 30.0},
        ],
        "average_cpu_percent": 0.3,
        "average_rss_mb": 25.0,
    }


def test_empty_database_gives_null_figures_and_zero_counts(client):
    response = client.get("/api/stats", auth=AUTH)

    assert response.status_code == 200
    empty = {"count": 0, "median": None, "max": None}
    assert response.json() == {
        "down_detection_seconds": empty,
        "rollout_seconds": empty,
        "deploy_seconds": empty,
        "rollback_seconds": empty,
        "agent": {"count": 0, "nodes": [], "average_cpu_percent": None, "average_rss_mb": None},
    }


def test_stats_endpoint_returns_the_figures_from_the_database(settings, client):
    with create_session_factory(settings.database_path)() as session:
        add_down_alert(session, 47)
        add_step(session, add_rollout(session, 90), 1, deploy_seconds=20.0)
        session.add(make_node("aws-1", T0))
        session.commit()

    body = client.get("/api/stats", auth=AUTH).json()

    assert body["down_detection_seconds"] == {"count": 1, "median": 47.0, "max": 47.0}
    assert body["rollout_seconds"] == {"count": 1, "median": 90.0, "max": 90.0}
    assert body["deploy_seconds"] == {"count": 1, "median": 20.0, "max": 20.0}
    assert body["rollback_seconds"]["median"] is None
    assert body["agent"]["nodes"] == [{"name": "aws-1", "cpu_percent": 0.1, "rss_mb": 20.0}]


def test_stats_endpoint_rejects_a_missing_or_wrong_admin_login(client):
    assert client.get("/api/stats").status_code == 401
    assert client.get("/api/stats", auth=("admin", "wrong")).status_code == 401
    assert client.get("/api/stats", auth=("other", "pw")).status_code == 401
    assert client.get("/api/stats", headers={"Authorization": "Bearer token"}).status_code == 401
