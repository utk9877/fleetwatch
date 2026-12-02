import argparse
import base64
import json
import logging
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE_URL = "http://localhost:8000"
RUN_LOCAL = str(ROOT / "scripts" / "run_local.sh")
logger = logging.getLogger("e2e")
results: list[bool] = []


def read_env_file(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text().splitlines():
        key, _, value = line.partition("=")
        if key and not key.startswith("#"):
            values[key.strip()] = value.strip()
    return values


def get_json(path: str, auth: str) -> dict:
    request = urllib.request.Request(BASE_URL + path, headers={"Authorization": f"Basic {auth}"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.load(response)


def backend_is_up() -> bool:
    try:
        urllib.request.urlopen(BASE_URL + "/healthz", timeout=2)
    except (urllib.error.URLError, ConnectionError):
        return False
    return True


def record(name: str, passed: bool, detail: str) -> None:
    results.append(passed)
    logger.info("%s  %s  %s", "PASS" if passed else "FAIL", name, detail)


def poll_until(condition, timeout: float, interval: float = 1.0):
    started = time.monotonic()
    while True:
        value = condition()
        if value:
            return value, time.monotonic() - started
        if time.monotonic() - started > timeout:
            return None, time.monotonic() - started
        time.sleep(interval)


def down_alert(auth: str, node: str):
    for alert in get_json("/api/state", auth)["alerts"]:
        if alert["node_name"] == node and alert["type"] == "down":
            return alert
    return None


def three_nodes_up(auth: str) -> bool:
    nodes = get_json("/api/state", auth)["nodes"]
    return len([node for node in nodes if node["status"] == "up"]) >= 3


def check_m2(auth: str, down_after: int) -> None:
    stopped_at = time.monotonic()
    subprocess.run([RUN_LOCAL, "stop", "local-2"], check=True, cwd=ROOT)
    try:
        alert, _ = poll_until(lambda: down_alert(auth, "local-2"), down_after + 10)
        since_stop = time.monotonic() - stopped_at
        record(
            "m2 DOWN alert raised after stopping local-2",
            alert is not None,
            f"{since_stop:.1f}s after stop (limit {down_after + 10}s)",
        )
        if alert is not None:
            gap = (datetime.fromisoformat(alert["raised_at"]) - datetime.fromisoformat(alert["last_seen_at_raise"])).total_seconds()
            record(
                "m2 DOWN detected DOWN_AFTER_SECONDS after the last heartbeat",
                down_after <= gap <= down_after + 10,
                f"raised {gap:.1f}s after last_seen ({alert['message']})",
            )
    finally:
        subprocess.run([RUN_LOCAL, "start", "local-2"], check=True, cwd=ROOT)
    started = time.monotonic()
    cleared, _ = poll_until(lambda: down_alert(auth, "local-2") is None, 15, interval=0.5)
    record("m2 DOWN alert cleared after restarting local-2", bool(cleared), f"{time.monotonic() - started:.1f}s after start")


def main() -> int:
    parser = argparse.ArgumentParser(description="FleetWatch end-to-end check")
    parser.add_argument("--only", choices=["m2", "m3"])
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(message)s")
    if args.only == "m3":
        logger.info("FAIL  m3 checks do not exist yet: they arrive with milestone M3")
        return 1
    if args.only is None:
        logger.info("SKIP  m3 checks do not exist yet: they arrive with milestone M3")

    env_path = ROOT / "local" / "backend.env"
    if not env_path.exists():
        env_path = ROOT / "local" / "backend.env.example"
    env = read_env_file(env_path)
    auth = base64.b64encode(f"{env['ADMIN_USER']}:{env['ADMIN_PASSWORD']}".encode()).decode()
    down_after = int(env.get("DOWN_AFTER_SECONDS", "45"))

    runner = None
    if backend_is_up():
        logger.info("using the already running backend at %s", BASE_URL)
    else:
        (ROOT / "state").mkdir(exist_ok=True)
        log_file = open(ROOT / "state" / "e2e_run_local.log", "w")
        runner = subprocess.Popen([RUN_LOCAL], cwd=ROOT, stdout=log_file, stderr=subprocess.STDOUT)
        logger.info("started run_local.sh (pid %d)", runner.pid)
    try:
        started = time.monotonic()
        ready, _ = poll_until(lambda: backend_is_up() and three_nodes_up(auth), 90)
        record("3 nodes UP", bool(ready), f"{time.monotonic() - started:.1f}s")
        if ready:
            check_m2(auth, down_after)
    finally:
        if runner is not None:
            runner.send_signal(signal.SIGTERM)
            runner.wait(timeout=60)
            logger.info("stopped run_local.sh")
    passed = all(results) and bool(results)
    logger.info("%s: %d of %d checks passed", "PASS" if passed else "FAIL", sum(results), len(results))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
