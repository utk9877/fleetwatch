import argparse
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

import psutil
import requests

AGENT_VERSION = "1.0.0"
logger = logging.getLogger("fleetwatch-agent")


@dataclass(frozen=True)
class Config:
    url: str
    token: str
    node_name: str
    cloud: str
    app_container: str
    health_url: str
    heartbeat_seconds: float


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
    app_port = os.environ.get("APP_PORT", "8080")
    return Config(
        url=required("FLEETWATCH_URL").rstrip("/"),
        token=required("AGENT_TOKEN"),
        node_name=node_name,
        cloud=os.environ.get("CLOUD", "local"),
        app_container=os.environ.get("APP_CONTAINER", "fleetwatch-app"),
        health_url=os.environ.get("HEALTH_URL") or f"http://127.0.0.1:{app_port}/health",
        heartbeat_seconds=float(os.environ.get("HEARTBEAT_SECONDS", "15")),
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
    image = result.stdout.strip()
    name, _, tag = image.rpartition(":")
    return tag if name and "/" not in tag else None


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
        "app_tag": app_tag(config.app_container),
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
    thread = threading.Thread(target=heartbeat_loop, args=(config, stop))
    thread.start()
    thread.join()


if __name__ == "__main__":
    main()
