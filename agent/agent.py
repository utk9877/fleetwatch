import argparse
import json
import logging
import os
import platform
import signal
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import psutil
import requests

from . import deploy

AGENT_VERSION = "1.0.0"
RESULT_ATTEMPTS = 5
logger = logging.getLogger("fleetwatch-agent")


@dataclass(frozen=True)
class Config:
    url: str
    token: str
    node_name: str
    cloud: str
    app: deploy.AppTarget
    health_url: str
    state_dir: Path
    heartbeat_seconds: float
    command_poll_seconds: float


def parse_env_file(path: str) -> dict[str, str]:
    values = {}
    with open(path) as handle:
        for line in handle:
            line = line.strip()
            if line and not line.startswith("#"):
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
    return values


def required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"environment variable {name} is required")
    return value


def load_config() -> Config:
    node_name = os.environ.get("NODE_NAME") or socket.gethostname()
    cloud = os.environ.get("CLOUD", "local")
    app_port = os.environ.get("APP_PORT", "8080")
    default_state_dir = "/var/lib/fleetwatch-agent" if cloud == "aws" else f"./state/{node_name}"
    app = deploy.AppTarget(
        image=required("APP_IMAGE"),
        container=os.environ.get("APP_CONTAINER", "fleetwatch-app"),
        port=app_port,
        health_retries=int(os.environ.get("HEALTH_RETRIES", "10")),
        health_interval_seconds=float(os.environ.get("HEALTH_INTERVAL_SECONDS", "2")),
        pull_timeout_seconds=float(os.environ.get("PULL_TIMEOUT_SECONDS", "120")),
    )
    return Config(
        url=required("FLEETWATCH_URL").rstrip("/"),
        token=required("AGENT_TOKEN"),
        node_name=node_name,
        cloud=cloud,
        app=app,
        health_url=os.environ.get("HEALTH_URL") or f"http://127.0.0.1:{app_port}/health",
        state_dir=Path(os.environ.get("STATE_DIR") or default_state_dir),
        heartbeat_seconds=float(os.environ.get("HEARTBEAT_SECONDS", "15")),
        command_poll_seconds=float(os.environ.get("COMMAND_POLL_SECONDS", "3")),
    )


def os_name() -> str:
    try:
        with open("/etc/os-release") as handle:
            for line in handle:
                if line.startswith("PRETTY_NAME="):
                    return line.partition("=")[2].strip().strip('"')
    except FileNotFoundError:
        pass
    mac_version = platform.mac_ver()[0]
    return f"macOS {mac_version}" if mac_version else platform.platform()


def app_tag(container: str) -> str | None:
    command = ["docker", "inspect", "--format", "{{.Config.Image}}", container]
    try:
        result = subprocess.run(command, capture_output=True, text=True)
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    return deploy.parse_image_tag(result.stdout.strip())


def app_healthy(health_url: str) -> bool:
    try:
        return requests.get(health_url, timeout=2).status_code == 200
    except requests.RequestException:
        return False


def build_heartbeat(config: Config, process: psutil.Process) -> dict:
    return {
        "name": config.node_name,
        "cloud": config.cloud,
        "hostname": socket.gethostname(),
        "os": os_name(),
        "cpu_percent": psutil.cpu_percent(interval=1),
        "mem_percent": psutil.virtual_memory().percent,
        "disk_percent": psutil.disk_usage("/").percent,
        "app_tag": app_tag(config.app.container),
        "app_healthy": app_healthy(config.health_url),
        "agent_cpu_percent": process.cpu_percent(interval=None),
        "agent_rss_mb": round(process.memory_info().rss / (1024 * 1024), 1),
        "agent_version": AGENT_VERSION,
        "sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    }


def send_heartbeat(config: Config, process: psutil.Process) -> None:
    response = requests.post(
        f"{config.url}/api/heartbeat",
        json=build_heartbeat(config, process),
        headers={"Authorization": f"Bearer {config.token}"},
        timeout=5,
    )
    response.raise_for_status()
    logger.info("heartbeat sent for %s", config.node_name)


def heartbeat_loop(config: Config, stop: threading.Event) -> None:
    process = psutil.Process()
    process.cpu_percent(interval=None)
    while True:
        started = time.monotonic()
        try:
            send_heartbeat(config, process)
        except requests.RequestException as error:
            logger.error("heartbeat failed: %s", error)
        if stop.wait(max(0.0, config.heartbeat_seconds - (time.monotonic() - started))):
            return


def run_command(command: list[str], timeout: float) -> tuple[int, str, str]:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout:.0f} s"
    except FileNotFoundError:
        return 127, "", f"{command[0]}: command not found"
    return result.returncode, result.stdout, result.stderr


def last_command_file(config: Config) -> Path:
    return config.state_dir / "last_command.json"


def load_last_command(config: Config) -> dict | None:
    try:
        return json.loads(last_command_file(config).read_text())
    except FileNotFoundError:
        return None


def save_last_command(config: Config, command_id: str, tag: str, result: dict) -> None:
    path = last_command_file(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps({"id": command_id, "tag": tag, "result": result}))
    os.replace(pending, path)


def post_result(config: Config, command_id: str, result: dict, stop: threading.Event) -> None:
    for attempt in range(1, RESULT_ATTEMPTS + 1):
        try:
            response = requests.post(
                f"{config.url}/api/agents/{config.node_name}/commands/{command_id}/result",
                json=result,
                headers={"Authorization": f"Bearer {config.token}"},
                timeout=5,
            )
            response.raise_for_status()
            logger.info("posted result of command %s: %s", command_id, response.json()["status"])
            return
        except requests.RequestException as error:
            logger.error("posting result of command %s failed (attempt %d of %d): %s", command_id, attempt, RESULT_ATTEMPTS, error)
            if attempt == RESULT_ATTEMPTS:
                raise
            stop.wait(2 ** (attempt - 1))


def handle_command(config: Config, command: dict, stop: threading.Event) -> None:
    last = load_last_command(config)
    if last is not None and last["id"] == command["id"] and last.get("tag") == command["tag"]:
        logger.info("command %s was already executed, re-posting its result", command["id"])
        result = last["result"]
    else:
        logger.info("running command %s: deploy %s", command["id"], command["tag"])
        result = deploy.deploy(command["tag"], config.app, run_command, lambda: app_healthy(config.health_url), time.sleep)
        save_last_command(config, command["id"], command["tag"], result)
        logger.info("command %s finished: %s", command["id"], result["status"])
    post_result(config, command["id"], result, stop)


def poll_command(config: Config, stop: threading.Event) -> None:
    response = requests.get(
        f"{config.url}/api/agents/{config.node_name}/command",
        headers={"Authorization": f"Bearer {config.token}"},
        timeout=5,
    )
    response.raise_for_status()
    command = response.json()["command"]
    if command is not None:
        handle_command(config, command, stop)


def command_loop(config: Config, stop: threading.Event) -> None:
    while True:
        try:
            poll_command(config, stop)
        except requests.RequestException as error:
            logger.error("command poll failed: %s", error)
        if stop.wait(config.command_poll_seconds):
            return


def run_agent(config: Config, stop: threading.Event, command_loop_fn=None, heartbeat_fn=None) -> None:
    command_loop_fn = command_loop_fn or command_loop
    heartbeat_fn = heartbeat_fn or heartbeat_loop
    thread = threading.Thread(target=heartbeat_fn, args=(config, stop))
    thread.start()
    try:
        command_loop_fn(config, stop)
    finally:
        stop.set()
        thread.join()


def main() -> None:
    parser = argparse.ArgumentParser(description="FleetWatch agent")
    parser.add_argument("--env-file")
    args = parser.parse_args()
    if args.env_file:
        for key, value in parse_env_file(args.env_file).items():
            os.environ.setdefault(key, value)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%SZ")
    logging.Formatter.converter = time.gmtime
    config = load_config()

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    run_agent(config, stop)


if __name__ == "__main__":
    main()
