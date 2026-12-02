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
