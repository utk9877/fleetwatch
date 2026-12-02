import argparse
import base64
import json
import logging
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE_URL = "http://localhost:8000"
RUN_LOCAL = str(ROOT / "scripts" / "run_local.sh")
NODE_NAMES = ["local-1", "local-2", "local-3"]
ROLLOUT_TIMEOUT_SECONDS = 240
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


def read_node_env(name: str) -> dict[str, str]:
    path = ROOT / "local" / f"node-{name.removeprefix('local-')}.env"
    if not path.exists():
        path = path.with_suffix(".env.example")
    return read_env_file(path)


def docker_inspect(container: str, template: str) -> str:
    result = subprocess.run(["docker", "inspect", "--format", template, container], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ""


def container_tag(name: str) -> str:
    image = docker_inspect(read_node_env(name)["APP_CONTAINER"], "{{.Config.Image}}")
    return image.rpartition(":")[2]


def container_identity(name: str) -> str:
    return docker_inspect(read_node_env(name)["APP_CONTAINER"], "{{.Id}} {{.State.StartedAt}}")


def health_status(name: str) -> int:
    url = f"http://127.0.0.1:{read_node_env(name)['APP_PORT']}/health"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except urllib.error.URLError:
        return 0


def pull_failures(image: str, tags: list[str]) -> list[str]:
    failed = []
    for tag in tags:
        pulled = subprocess.run(["docker", "pull", "--quiet", f"{image}:{tag}"], capture_output=True, text=True)
        if pulled.returncode != 0:
            failed.append(f"{tag} ({pulled.stderr.strip()})")
    return failed


def post_rollout(auth: str, tag: str) -> tuple[int | None, str]:
    request = urllib.request.Request(
        BASE_URL + "/rollouts",
        data=urllib.parse.urlencode({"tag": tag}).encode(),
        headers={"Authorization": f"Basic {auth}"},
    )
    try:
        urllib.request.urlopen(request, timeout=10).close()
    except urllib.error.HTTPError as error:
        return None, f"HTTP {error.code}: {error.read().decode()[:300]}"
    return get_json("/api/state", auth)["rollouts"][0]["id"], "started"


def find_rollout(auth: str, rollout_id: int) -> dict:
    return next(rollout for rollout in get_json("/api/state", auth)["rollouts"] if rollout["id"] == rollout_id)


def run_rollout(auth: str, tag: str) -> tuple[dict | None, float]:
    started = time.monotonic()
    rollout_id, detail = post_rollout(auth, tag)
    if rollout_id is None:
        record(f"m3 rollout to {tag} accepted", False, detail)
        return None, 0.0
    finished, took = poll_until(
        lambda: find_rollout(auth, rollout_id)["status"] != "running" and find_rollout(auth, rollout_id),
        ROLLOUT_TIMEOUT_SECONDS,
    )
    if finished is None:
        record(f"m3 rollout to {tag} finished", False, f"still running after {took:.0f}s")
        return None, took
    return finished, time.monotonic() - started


def clock_times(rollout: dict) -> str:
    return ", ".join(
        f"{step['node_name']} {step['started_at'][11:23]} to {(step['finished_at'] or '-')[11:23]}" for step in rollout["steps"]
    )


def check_rolled_out_to_v2(auth: str) -> None:
    rollout, took = run_rollout(auth, "v2")
    if rollout is None:
        return
    steps = rollout["steps"]
    record("m3 rollout to v2 succeeded", rollout["status"] == "succeeded", f"{took:.1f}s: {rollout['message']}")
    in_order = (
        [step["node_name"] for step in steps] == NODE_NAMES
        and all(step["status"] == "succeeded" for step in steps)
        and all(a["finished_at"] <= b["started_at"] for a, b in zip(steps, steps[1:]))
    )
    deploy_times = ", ".join(f"{step['node_name']} {step['deploy_seconds']}s" for step in steps)
    record("m3 v2 upgraded one server at a time in name order", in_order, f"{clock_times(rollout)} (deploy {deploy_times})")
    tags = {name: container_tag(name) for name in NODE_NAMES}
    record("m3 all 3 containers run v2", set(tags.values()) == {"v2"}, str(tags))


def check_failed_rollout_to_v3(auth: str) -> None:
    untouched_before = {name: container_identity(name) for name in NODE_NAMES[1:]}
    rollout, took = run_rollout(auth, "v3")
    if rollout is None:
        return
    steps = rollout["steps"]
    statuses = [step["status"] for step in steps]
    record("m3 rollout to v3 failed", rollout["status"] == "failed", f"{took:.1f}s: {rollout['message']}")
    record(
        "m3 v3 failed on local-1 and the others were never started",
        statuses == ["failed", "not_started", "not_started"],
        f"{statuses}",
    )
    record(
        "m3 local-2 and local-3 never got a command",
        [step["command_id"] for step in steps[1:]] == [None, None],
        f"command ids {[step['command_id'] for step in steps]}",
    )
    canary = steps[0]
    record(
        "m3 local-1 was rolled back to v2",
        canary["rolled_back"] and container_tag("local-1") == "v2",
        f"deploy {canary['deploy_seconds']}s, rollback {canary['rollback_seconds']}s, container on {container_tag('local-1')}",
    )
    untouched_after = {name: container_identity(name) for name in NODE_NAMES[1:]}
    record("m3 local-2 and local-3 containers were not restarted", untouched_before == untouched_after, str(untouched_after))
    health = {name: health_status(name) for name in NODE_NAMES}
    record("m3 all 3 demo containers answer /health with 200", set(health.values()) == {200}, str(health))


def check_m3(auth: str) -> None:
    image = read_node_env("local-1")["APP_IMAGE"]
    started = time.monotonic()
    missing = pull_failures(image, ["v1", "v2", "v3"])
    record(
        "m3 demo images v1, v2 and v3 are pullable",
        not missing,
        f"{image} ({time.monotonic() - started:.1f}s)" if not missing
        else f"missing {', '.join(missing)}: run scripts/build_demo_images.sh once, then re-run",
    )
    if missing:
        return
    seed, took = run_rollout(auth, "v1")
    record("m3 start from v1 (seed rollout)", seed is not None and seed["status"] == "succeeded", f"{took:.1f}s")
    if seed is None or seed["status"] != "succeeded":
        return
    check_rolled_out_to_v2(auth)
    check_failed_rollout_to_v3(auth)


def main() -> int:
    parser = argparse.ArgumentParser(description="FleetWatch end-to-end check")
    parser.add_argument("--only", choices=["m2", "m3"])
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(message)s")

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
        if ready and args.only in (None, "m2"):
            check_m2(auth, down_after)
        if ready and args.only in (None, "m3"):
            check_m3(auth)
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
