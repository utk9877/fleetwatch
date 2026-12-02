from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app import alerts, config
from backend.app.config import Settings
from backend.app.db import Alert, AlertType, Node, create_session_factory
from backend.app.main import create_app

T0 = datetime(2026, 12, 3, 10, 0, 0, tzinfo=timezone.utc)
AUTH = ("admin", "pw")


def make_settings(tmp_path, **overrides) -> Settings:
    values = dict(
        agent_token="token", admin_user="admin", admin_password="pw",
        database_path=str(tmp_path / "test.db"), down_after_seconds=45,
        discord_webhook_url="", disk_alert_percent=90.0, tick_seconds=2.0,
    )
    return Settings(**{**values, **overrides})


def make_node(name: str, last_seen: datetime, disk_percent: float = 40.0) -> Node:
    return Node(
        name=name, cloud="aws", hostname="host", os="Ubuntu", cpu_percent=1.0, mem_percent=1.0,
        disk_percent=disk_percent, app_tag=None, app_healthy=None, agent_cpu_percent=0.1,
        agent_rss_mb=20.0, first_seen=last_seen, last_seen=last_seen,
    )


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture
def session(settings):
    with create_session_factory(settings.database_path)() as session:
        yield session


def all_alerts(session) -> list[Alert]:
    return list(session.scalars(select(Alert).order_by(Alert.id)))


def test_down_alert_raised_only_after_45_seconds(session, settings):
    session.add(make_node("aws-2", T0))
    session.commit()

    assert alerts.check_down(session, settings, T0 + timedelta(seconds=45)) == []
    assert all_alerts(session) == []

    messages = alerts.check_down(session, settings, T0 + timedelta(seconds=47))
    assert messages == ["🔴 DOWN: aws-2 has not reported for 47 s"]
    [alert] = all_alerts(session)
    assert (alert.node_name, alert.type, alert.cleared_at) == ("aws-2", AlertType.down, None)
    assert alert.last_seen_at_raise == T0


def test_later_ticks_never_clear_a_down_alert(session, settings):
    session.add(make_node("aws-2", T0))
    session.commit()
    alerts.check_down(session, settings, T0 + timedelta(seconds=47))

    session.get(Node, "aws-2").last_seen = T0 + timedelta(seconds=60)
    session.commit()

    assert alerts.check_down(session, settings, T0 + timedelta(seconds=61)) == []
    assert all_alerts(session)[0].cleared_at is None


def test_down_alert_cleared_by_recovery_reports_downtime(session, settings):
    session.add(make_node("aws-2", T0))
    session.commit()
    alerts.check_down(session, settings, T0 + timedelta(seconds=47))

    recovered_at = T0 + timedelta(seconds=130)
    message = alerts.clear_down(session, "aws-2", recovered_at)

    assert message == "🟢 RECOVERED: aws-2 is reporting again (down for 2m 10s)"
    assert all_alerts(session)[0].cleared_at == recovered_at
    assert alerts.clear_down(session, "aws-2", recovered_at) is None


def test_heartbeat_clears_down_alert_over_http(tmp_path):
    settings = make_settings(tmp_path)
    now = config.clock()
    with create_session_factory(settings.database_path)() as session:
        session.add(make_node("aws-2", now - timedelta(seconds=100)))
        session.commit()
        alerts.check_down(session, settings, now)
    client = TestClient(create_app(settings))
    assert [a["type"] for a in client.get("/api/state", auth=AUTH).json()["alerts"]] == ["down"]

    beat = {
        "name": "aws-2", "cloud": "aws", "hostname": "host", "os": "Ubuntu", "cpu_percent": 1.0,
        "mem_percent": 1.0, "disk_percent": 40.0, "app_tag": None, "app_healthy": None,
        "agent_cpu_percent": 0.1, "agent_rss_mb": 20.0, "agent_version": "1.0.0",
        "sent_at": "2026-12-03T10:00:00Z",
    }
    response = client.post("/api/heartbeat", json=beat, headers={"Authorization": "Bearer token"})

    assert response.status_code == 200
    state = client.get("/api/state", auth=AUTH).json()
    assert state["alerts"] == []
    assert [node["status"] for node in state["nodes"]] == ["up"]


def test_state_requires_admin_login(tmp_path):
    client = TestClient(create_app(make_settings(tmp_path)))
    assert client.get("/api/state").status_code == 401


def test_disk_alert_raised_at_threshold_and_cleared_below(session, settings):
    session.add(make_node("aws-3", T0, disk_percent=91.0))
    session.commit()

    assert alerts.check_disk(session, settings, T0) == ["🟠 DISK: aws-3 disk at 91%"]
    assert alerts.check_disk(session, settings, T0 + timedelta(seconds=2)) == []

    session.get(Node, "aws-3").disk_percent = 72.0
    session.commit()
    cleared_at = T0 + timedelta(seconds=4)

    assert alerts.check_disk(session, settings, cleared_at) == ["🟢 DISK OK: aws-3 disk at 72%"]
    [alert] = all_alerts(session)
    assert (alert.type, alert.cleared_at) == (AlertType.disk, cleared_at)


def test_disk_exactly_at_threshold_raises(session, settings):
    session.add(make_node("aws-3", T0, disk_percent=90.0))
    session.commit()
    assert len(alerts.check_disk(session, settings, T0)) == 1


def test_repeated_checks_keep_one_active_alert_per_node_and_type(session, settings):
    session.add(make_node("aws-2", T0, disk_percent=95.0))
    session.commit()
    late = T0 + timedelta(seconds=60)

    for _ in range(3):
        alerts.check_down(session, settings, late)
        alerts.check_disk(session, settings, late)

    assert sorted(alert.type for alert in all_alerts(session)) == [AlertType.disk, AlertType.down]


def test_alert_can_be_raised_again_after_it_clears(session, settings):
    session.add(make_node("aws-2", T0))
    session.commit()
    alerts.check_down(session, settings, T0 + timedelta(seconds=50))
    alerts.clear_down(session, "aws-2", T0 + timedelta(seconds=55))
    session.get(Node, "aws-2").last_seen = T0 + timedelta(seconds=55)
    session.commit()

    alerts.check_down(session, settings, T0 + timedelta(seconds=120))

    history = all_alerts(session)
    assert [alert.cleared_at is None for alert in history] == [False, True]


def test_database_rejects_a_second_active_alert(session):
    for _ in range(2):
        session.add(Alert(node_name="aws-2", type=AlertType.down, message="m", raised_at=T0))
    with pytest.raises(IntegrityError):
        session.commit()


@pytest.mark.parametrize("seconds,text", [(0, "0s"), (59, "59s"), (60, "1m 0s"), (130, "2m 10s")])
def test_format_duration(seconds, text):
    assert alerts.format_duration(seconds) == text


def test_cleared_down_alert_lasted_matches_the_recovered_message(session, settings):
    session.add(make_node("aws-2", T0))
    session.commit()
    alerts.check_down(session, settings, T0 + timedelta(seconds=47))
    recovered_at = T0 + timedelta(seconds=130)

    message = alerts.clear_down(session, "aws-2", recovered_at)

    assert alerts.alert_duration(all_alerts(session)[0]) in message
