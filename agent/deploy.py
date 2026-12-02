import re
import time
from collections.abc import Callable
from dataclasses import dataclass

TAG_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
DOCKER_TIMEOUT_SECONDS = 60
LOG_LINES = 20

Run = Callable[[list[str], float], tuple[int, str, str]]


@dataclass(frozen=True)
class AppTarget:
    image: str
    container: str
    port: str
    health_retries: int
    health_interval_seconds: float
    pull_timeout_seconds: float


def parse_image_tag(image: str) -> str | None:
    name, _, tag = image.rpartition(":")
    return tag if name and "/" not in tag else None


def outcome(status: str, **fields) -> dict:
    body = {
        "status": status, "new_tag": None, "restored_tag": None, "rolled_back": False,
        "deploy_seconds": None, "rollback_seconds": None, "error": None, "logs_tail": None,
    }
    return {**body, **fields}


def current_tag(target: AppTarget, run: Run) -> str | None:
    code, stdout, _ = run(["docker", "inspect", "--format", "{{.Config.Image}}", target.container], DOCKER_TIMEOUT_SECONDS)
    return parse_image_tag(stdout.strip()) if code == 0 else None


def replace_container(target: AppTarget, tag: str, run: Run) -> str | None:
    code, _, stderr = run(["docker", "rm", "-f", target.container], DOCKER_TIMEOUT_SECONDS)
    if code != 0:
        return f"docker rm failed: {stderr.strip()}"
    command = [
        "docker", "run", "-d", "--name", target.container, "--restart", "unless-stopped",
        "-p", f"127.0.0.1:{target.port}:8080", f"{target.image}:{tag}",
    ]
    code, _, stderr = run(command, DOCKER_TIMEOUT_SECONDS)
    return None if code == 0 else f"docker run failed: {stderr.strip()}"


def is_healthy(target: AppTarget, check_health: Callable[[], bool], sleep: Callable[[float], None]) -> bool:
    for attempt in range(target.health_retries):
        if check_health():
            return True
        if attempt < target.health_retries - 1:
            sleep(target.health_interval_seconds)
    return False


def start_and_check(
    target: AppTarget, tag: str, run: Run, check_health: Callable[[], bool], sleep: Callable[[float], None]
) -> str | None:
    error = replace_container(target, tag, run)
    if error is not None:
        return error
    if is_healthy(target, check_health, sleep):
        return None
    return f"health check failed after {target.health_retries} attempts"


def logs_tail(target: AppTarget, run: Run) -> str:
    _, stdout, stderr = run(["docker", "logs", "--tail", str(LOG_LINES), target.container], DOCKER_TIMEOUT_SECONDS)
    return "\n".join((stdout + stderr).splitlines()[-LOG_LINES:])


def deploy(
    tag: str, target: AppTarget, run: Run, check_health: Callable[[], bool], sleep: Callable[[float], None]
) -> dict:
    if not TAG_PATTERN.fullmatch(tag):
        return outcome("failed", error=f"invalid tag {tag!r}")
    prev_tag = current_tag(target, run)
    started = time.monotonic()
    code, _, stderr = run(["docker", "pull", f"{target.image}:{tag}"], target.pull_timeout_seconds)
    if code != 0:
        return outcome("failed", error=f"docker pull failed: {stderr.strip()}")
    error = start_and_check(target, tag, run, check_health, sleep)
    deploy_seconds = round(time.monotonic() - started, 1)
    if error is None:
        return outcome("succeeded", new_tag=tag, deploy_seconds=deploy_seconds)

    tail = logs_tail(target, run)
    if prev_tag is None:
        code, _, stderr = run(["docker", "rm", "-f", target.container], DOCKER_TIMEOUT_SECONDS)
        removal = "" if code == 0 else f"; docker rm failed: {stderr.strip()}"
        return outcome(
            "failed", error=f"{error}; no previous version to restore{removal}",
            deploy_seconds=deploy_seconds, logs_tail=tail,
        )
    rollback_started = time.monotonic()
    rollback_error = start_and_check(target, prev_tag, run, check_health, sleep)
    rollback_seconds = round(time.monotonic() - rollback_started, 1)
    if rollback_error is not None:
        error = f"{error}; rollback to {prev_tag} failed: {rollback_error}"
    return outcome(
        "failed", rolled_back=rollback_error is None, restored_tag=prev_tag if rollback_error is None else None,
        deploy_seconds=deploy_seconds, rollback_seconds=rollback_seconds, error=error, logs_tail=tail,
    )
