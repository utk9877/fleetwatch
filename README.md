# FleetWatch

FleetWatch watches a small fleet of cloud servers. A Python agent on each server reports CPU, memory, disk and app version to a FastAPI + SQLite backend every 15 s.
A live status page shows every server and whether it is UP or DOWN. Alerts and safe rolling upgrades arrive in later milestones.

Run it on a Mac with `scripts/run_local.sh`, then open http://localhost:8000. The login is printed by the script.

## Decisions

- Node UP or DOWN is derived and never stored. A node is UP when `clock() - last_seen <= DOWN_AFTER_SECONDS`. `last_seen` is the single source of truth, so the later down alerts read the same field.
- SPEC.md 7 has no `agent_version` or `sent_at` column on `nodes`. The backend accepts both fields in the heartbeat body and stores neither.
- The backend is started with `uvicorn --factory app.main:create_app`, so settings are read when the app is built and not at import time.
- Timestamps are stored as naive UTC in SQLite and returned as timezone-aware UTC.
- Agent env-file values fill in variables that are not already set. A real environment variable wins over the file.
- `run_local.sh` reads `AGENT_TOKEN` only from `local/backend.env` and passes it to each agent through its environment, so the token lives in one file.
- Each agent keeps its pid file and log in `state/<NODE_NAME>/`. The backend owns `state/backend/`. No file is written by two processes.
- The agent requires `APP_IMAGE` and reads `STATE_DIR`, `COMMAND_POLL_SECONDS`, `HEALTH_RETRIES` and `HEALTH_INTERVAL_SECONDS` as SPEC.md 8.1 lists them.
- Before starting agents, `run_local.sh` polls `/healthz` until the backend answers, so the first immediate heartbeat is not lost.
- `run_local.sh` picks `python3.12`, then `python3.11`, from fixed directories and then PATH. It exits with a message if neither is found.
- `stop` and `start` check that the recorded pid still belongs to the expected process before sending a signal.
- The dashboard shows `-` for app version and app health when the agent reports none.
- Down and disk alerts are plain functions in `alerts.py` that take `now` as a parameter and never read the clock, so tests fabricate time without patching anything. There is no rule registry because the two rules differ (down clears on a heartbeat and reports a duration, disk clears on a tick and reports a value).
- At most one active alert per (node, type) is enforced by a partial unique index on `alerts (node_name, type) WHERE cleared_at IS NULL`, so the database rejects a duplicate. Clearing sets `cleared_at`, which frees the slot for a later alert. `type` is a non-native enum, so the database also rejects any value other than `down` or `disk`.
- Durations are written as `Ns` under a minute and `Nm Ns` from one minute up, in whole seconds.
- The recovered message reports how long the node was silent: from the node's `last_seen` when the alert was raised to the recovering heartbeat. The dashboard's "Lasted" column is the alert's own life, `cleared_at - raised_at`, so it is shorter by the detection time. The alert row keeps its raise message after clearing.
- "Not reported for N s" and the disk percentage are whole numbers (seconds truncated, percent rounded). A disk alert raises at exactly `DISK_ALERT_PERCENT` (`>=`).
- Disk alerts are checked for every node, including a node that is currently down, using its last reported value.
- Alert functions return the notification messages they produced and the caller sends them after the database commit, so a slow or failing webhook never holds a transaction open. The tick body runs in a worker thread (`asyncio.to_thread`) because `notify` uses blocking `httpx`.
- A crashed tick task is logged by a done-callback and not restarted. The tick body has no try/except, so a bug is visible and not swallowed.
- A webhook failure logs the HTTP status code when there is one, and otherwise the exception class name. The exception text is never logged, because it can contain the webhook URL.
- `httpx`'s own request logger is raised to WARNING in `configure_logging`. Left at INFO it writes the full webhook URL, token included, into the backend log on every notification, which SPEC.md 10 forbids.
- A down alert for a node that never reported cannot exist, since a node row is created by its first heartbeat.
- `/api/state` returns `nodes` (with a derived `status` of `up` or `down`), the active `alerts`, and the 10 most recent `rollouts` with their steps.
- `scripts/e2e_local.py` uses only the standard library. With no `--only` it runs the M2 checks and then the M3 checks. If it started `run_local.sh` it stops it with SIGTERM, because bash cannot trap SIGINT when it is ignored at entry in a background job.
- The down-detection time is counted from the node's last heartbeat (`DOWN_AFTER_SECONDS` plus up to one tick), not from the moment the agent was stopped. Stopping an agent just after a heartbeat gives about 46 s, just before the next one about 31 s.
- On this Mac `psutil.disk_usage("/")` reports the sealed read-only system volume (about 23%), not the data volume, so the disk alert demo needs `DISK_ALERT_PERCENT=10`.
- `requirements-dev.txt` at the repo root pins `pytest`.
- `build_demo_images.sh` treats its argument as a Docker Hub username when it has none of `/`, `.` or `:` (`utkarsh` becomes `docker.io/utkarsh/fleetwatch-demo`), and as a full repository prefix otherwise (`127.0.0.1:5000` becomes `127.0.0.1:5000/fleetwatch-demo`). This lets the script be proven against a local registry without a Docker Hub login.
- The buildx builder is created with `--driver-opt network=host` in addition to the SPEC.md 8.3 command. Without it the builder container's `127.0.0.1` is the container itself, so a push to a registry on the host fails with `connection refused`. Docker Hub pushes are unaffected. A `fleetwatch` builder created earlier without this option must be removed with `docker buildx rm fleetwatch` before pushing to a local registry.
- The demo app requires `VERSION` and fails at start-up with a `KeyError` if it is unset. `BROKEN` is true only when it equals `1`. Any path other than `/` and `/health` returns 404.
- The demo app's request log goes through `logging` with UTC ISO 8601 timestamps instead of the `http.server` default of writing to stderr.
- Image tags double as the `VERSION` build arg, so `v3` reports `v3` on `/` while its `/health` is broken.
- A rollout is rejected in this order: invalid tag, no servers, a server down, another rollout running. The "another rollout running" rule is enforced by a partial unique index on `rollouts (status) WHERE status = 'running'`, so two simultaneous requests cannot both start. `POST /rollouts` answers a rejection with HTTP 400 and the form re-rendered with the reason, and a started rollout with a 303 redirect to `/`.
- Tags are matched with `fullmatch`. `re.match` with `$` accepts `v2\n`, because `$` matches before a trailing newline.
- Rollout steps and commands are advanced by the tick only, one step transition per tick. The result endpoint stores the result and marks the command `done`, and the next tick copies it into the step. One writer for step state means no two code paths can disagree. A step therefore ends up to `TICK_SECONDS` after the result arrives.
- A step that times out also marks its command `done` with no result. A command still waiting for an agent that is down is therefore never delivered later, and a late result from a slow agent is ignored.
- A deploy that is unhealthy and has no previous container to restore reports `rolled_back=false` with the reason. A rollback that is itself unhealthy also reports `rolled_back=false` and `restored_tag=null`. `rolled_back=true` always means the previous tag is running and healthy.
- A pull failure and an invalid tag report `restored_tag=null` and `rolled_back=false`, because nothing was replaced.
- `check_health` is a plain `() -> bool`, so the result error is "health check failed after N attempts" and the container's last 20 log lines carry the HTTP status the demo app returned.
- A rollout's `message` column holds its final notification text, and the dashboard shows it. A step with `deploy_seconds` and `rollback_seconds` copies them from the agent's result, and `finished_at` is the time the result reached the backend.
- `/api/state` steps carry an extra `command_id` (null when the step never created a command). `e2e_local.py` uses it to show local-2 and local-3 never got a command.
- The agent saves `last_command.json` (`{"id": N, "result": {...}}`) in `STATE_DIR` before it posts the result, writing a temporary file and renaming it. A failed post after 5 attempts is logged, and the next poll re-posts the saved result without running Docker again. Command ids come from the backend database, so deleting the database while keeping `STATE_DIR` would make an agent treat a new command with a reused id as already executed.
- Result posting waits 1, 2, 4 and 8 seconds between its 5 attempts.
- A deploy runs inside the agent's command loop, so the agent finishes the deploy before it polls again, and a SIGTERM during a deploy waits for it to end. Heartbeats continue on their own thread.
- `STATE_DIR` defaults to `./state/<NODE_NAME>` unless `CLOUD=aws`, when it is `/var/lib/fleetwatch-agent`. The local examples set it explicitly.
- `local/node-N.env.example` has `APP_IMAGE=docker.io/your-dockerhub-user/fleetwatch-demo` as a placeholder that fails the pull with a clear message until it is edited. `run_local.sh` does not start any demo container, so the first rollout creates them. `e2e_local.py` therefore begins with a rollout to `v1` so every node starts from a known version, then rolls out `v2` and `v3`.
- `e2e_local.py` verifies the images by running `docker pull` on `v1`, `v2` and `v3`, and stops with a message to run `scripts/build_demo_images.sh` if any pull fails. It reads the app image and ports from `local/node-N.env`.
- On exit `run_local.sh` removes only the three containers named by `APP_CONTAINER` in the node env files, and only if they exist.
- The Dashboard shows the steps of the newest rollout (labelled Current while it runs, Latest afterwards), so a finished failed rollout stays visible.
- `DEPLOY_TIMEOUT_SECONDS` defaults to 300 in `Settings` itself, so earlier tests that build `Settings` by hand keep working.
- The installers copy code from the checkout they run from, so the repo must be on the server (clone or `scp`). The agent is installed as the package `/opt/fleetwatch/agent` and started with `python -m agent.agent` from `WorkingDirectory=/opt/fleetwatch`, because `agent.py` uses a relative import.
- The backend unit runs with `DynamicUser=yes` and `StateDirectory=fleetwatch-backend`, so the SQLite file `/var/lib/fleetwatch-backend/fleetwatch.db` is not owned by root. The agent unit runs as root as SPEC.md 8.5 says, with `StateDirectory=fleetwatch-agent`. Each service owns its own state directory, so the backend and an agent can share one host: a single free tier instance can run the whole demo. An earlier version gave both `StateDirectory=fleetwatch`, which collided because `DynamicUser` stores the backend's copy under `/var/lib/private`.
- Installers keep existing secrets: a value already in `/etc/fleetwatch/backend.env` is reused unless the matching flag is passed, and only a missing one is generated with `openssl rand -hex 16`. The env file is written to a mode 600 temp file and renamed, so it is never world readable. Flags are visible in `ps` while the installer runs.
- The backend installer restarts the service on every run so a changed env file or code takes effect. It also installs `openssl` and `curl`, which it uses. If the public IP cannot be found it prints `<server-ip>` and says so on stderr.
- The agent installer writes only the settings it was given plus `APP_CONTAINER=fleetwatch-app`, `APP_PORT=8080` and `STATE_DIR=/var/lib/fleetwatch-agent`; `deploy/agent.env.example` lists every variable the agent reads.

## First run on EC2: verify

Three steps of the installers cannot be exercised off EC2, so check them by hand the first time.
Each command below must print what the comment after it describes.

**1. The swapfile is real swap.** Proven only with a stub so far, because a container shares the host's swap.

```bash
swapon --show                  # one row: NAME /swapfile, SIZE 1G
free -h | awk '/Swap/ {print}' # Swap total 1.0Gi, not 0B
grep /swapfile /etc/fstab      # exactly one line, so a second install added nothing
```

**2. The agent's first app container actually starts.** Nested overlayfs blocked this in the test container.

```bash
docker ps --filter name=fleetwatch-app --format '{{.Names}} {{.Image}} {{.Status}}'
curl -s localhost:8080/health  # {"status":"ok","tag":"v1"}
```

If the container is missing, read `journalctl -u fleetwatch-agent -n 50`: the installer exits non-zero
on a failed `docker run` rather than continuing, so a silent absence means the install did not finish.

**3. IMDSv2 returns the public IP.** Off EC2 the token request times out and the installer falls back to
`ifconfig.me`, so the token path itself is unproven.

```bash
TOKEN=$(curl -s -X PUT http://169.254.169.254/latest/api/token \
  -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')
curl -s -H "X-aws-ec2-metadata-token: $TOKEN" \
  http://169.254.169.254/latest/meta-data/public-ipv4   # the instance's public IPv4
```

That address must match the dashboard URL `install_backend.sh` printed. If the installer printed
`<server-ip>`, both IMDSv2 and `ifconfig.me` failed, and the security group or egress is the first
thing to check.

Then confirm the pair works end to end: open the dashboard, see the node listed UP, and start a rollout.
