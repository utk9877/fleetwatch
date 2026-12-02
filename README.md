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
- The agent only reads the variables M1 uses. `APP_IMAGE` and `STATE_DIR` arrive with the deploy work.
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
- `/api/state` returns `nodes` (with a derived `status` of `up` or `down`) and the active `alerts`. It has no `rollouts` key until rollouts exist in M3.
- `scripts/e2e_local.py` uses only the standard library. With no `--only` it runs the checks that exist (M2) and prints a SKIP line for M3. `--only m3` prints that the checks do not exist and exits non-zero. If it started `run_local.sh` it stops it with SIGTERM, because bash cannot trap SIGINT when it is ignored at entry in a background job.
- The down-detection time is counted from the node's last heartbeat (`DOWN_AFTER_SECONDS` plus up to one tick), not from the moment the agent was stopped. Stopping an agent just after a heartbeat gives about 46 s, just before the next one about 31 s.
- On this Mac `psutil.disk_usage("/")` reports the sealed read-only system volume (about 23%), not the data volume, so the disk alert demo needs `DISK_ALERT_PERCENT=10`.
- `requirements-dev.txt` at the repo root pins `pytest`.
