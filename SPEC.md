# FleetWatch: build spec for an AI coding agent (Claude Code + pstack)


---

## 0. Your job (read first)

You are building **FleetWatch** from scratch in this repository.

- Follow this spec exactly. Don't add features that aren't listed here.
- Don't stop to ask questions unless you are truly blocked. When something is unspecified, pick the simplest option that works and record it in the README under **"Decisions"**.
- Build in the milestone order in section 9. Each milestone ends with the quality gate in section 2.3.
- Keep it small: at most **1,400 lines of Python in total, not counting tests**, `stats.py` included.
  Counted as raw lines of every `.py` file outside `tests/`, blank lines included. `scripts/e2e_local.py`
  is a test harness by function, so it does not count; it is reported separately. Use plain functions and no clever abstractions. Don't compress code to stay under the cap; remove duplication if you need room. Report the final count at M5.
- Everything must cost **$0** to build and run (section 4).
- **Machines involved:**
  - **Development:** a **Mac** (macOS, Apple Silicon or Intel) with Docker Desktop. There is no Linux or Windows dev machine.
  - **Real servers:** **AWS EC2 Ubuntu 24.04** instances only. No other cloud.

## 1. First step: project memory and pstack setup

Before writing any product code:

1. **Create `CLAUDE.md`** in the repo root. Keep it under 40 lines:
   - one line saying the full spec is in `SPEC.md` and must be followed
   - a short copy of the rules in section 2
   - the pstack skills to use (section 2.4)

   Claude Code loads this file into every new session, so the rules survive new chats and context resets.
2. **Find the pstack plugin folder.** Run `find ~/.claude/plugins -type d -path '*pstack/skills' | head -1`; the folder **above** `skills/` is `<pstack>`.
   - Read `<pstack>/docs/harness/claude-code.md` once per session and use its name mappings.
   - If pstack isn't installed, stop and tell Utkarsh. Don't continue without it.
3. **Run pstack skills by reading them.** In Claude Code, read `<pstack>/skills/<name>/SKILL.md` and follow it. The `Skill` tool refuses most pstack skills, so don't use it for them.
4. **Skip what isn't available.** The `cursor-team-kit` plugin is **not installed**. Skip these steps, with the one-line `Skipped in Claude Code: …` note the adapter describes:
   - `/deslop`
   - `control-ui` and `control-cli`
   - Bugbot and Automations
5. **No pull requests and no worktrees.** Skip the **Opening a PR** playbook step and commit straight to `main`.
6. **Nothing paid.** Don't use any skill, tool or service that costs money or needs an extra sign-in.

## 2. Non-negotiable rules

### 2.1 Fix root causes, never patch symptoms

- **Every bug** goes through pstack's **Bug fix** playbook (`<pstack>/skills/poteto-mode/playbooks/bug-fix.md`), plus the **principle-fix-root-causes** and **tdd** skills:
  1. Reproduce it on the real surface (a failing test, `scripts/e2e_local.py`, or an exact command).
  2. Narrow it down to one surviving root-cause hypothesis.
  3. Fix it at the first place the system went wrong.
  4. Commit the failing test first and the fix on top.
  5. Re-run the full test suite and the original reproduction.
- **Banned**, because these hide bugs instead of fixing them:
  - **Catching and ignoring errors:** `try/except` that swallows errors, `except Exception: pass`, catch-and-return-a-default, clamping or discarding bad state
  - **Papering over timing problems:**
    - adding `sleep`, retries or longer timeouts to hide a race or a slow path
    - raising a timeout until a test passes
  - **Weakening tests:**
    - `pytest.skip` / `xfail`
    - deleting or loosening assertions
    - editing a test so it expects the buggy behaviour
  - **Faking the result:** special-casing test inputs, or hard-coding values that only make the demo work
  - **Silencing warnings:** `# type: ignore`, `# noqa`, or turning off warnings
  - **Monkeypatching production code outside tests**
- Retries, timeouts and error handling are allowed **only where this spec explicitly designs them**:
  - the agent's network calls catch `requests.RequestException`, log it and keep looping
  - posting results retries 5 times
  - the deploy health checks
  - notification failures are logged

  These must catch **specific** exceptions, never a bare `Exception`.
- If two fixes that share one assumption fail, apply **principle-attack-the-premise** and test the assumption itself.
- If the real fix needs a design change outside this spec, **stop and explain**. After **3 failed attempts** on the same bug, stop and report what you found.

### 2.2 Comment budget: 10%

- Comment and docstring lines must stay **≤ 10% of the lines in each Python file**.
- Comment only a non-obvious *why* forced by something outside our code, such as a protocol, Docker or systemd behaviour.
- **Banned:**
  - `TODO`, `FIXME`, `HACK`, `XXX`
  - "workaround", "temporary" or "for now" comments
  - commented-out code
  - comments that justify a shortcut
- Clear names and small functions replace comments. Explanations for humans belong in `docs/HOW_IT_WORKS.md`, not in the code.
- Before every review, run the **no-comments** skill (its Comment Sicko agent). Any code it flags `MUST KILL` gets fixed at the root, per 2.1.

### 2.3 Quality gate at the end of every milestone

Run these in order. Fix what they find by root cause (2.1), then re-run:

1. `pytest -q` passes, once tests exist.
2. **Prove it works on the real surface** (**principle-prove-it-works**):
   - from M2 on, run `python scripts/e2e_local.py` (section 8.8) against the real local system on the Mac
   - in M1, start `scripts/run_local.sh` and read the real API output
3. **no-comments** on the milestone's diff.
4. **interrogate** at the end of **M3 and M5** only:
   - Its intent statement must include section 10's security requirements, so the adversaries also try wrong tokens, tag injection and command injection.
   - Fix every verified finding through the Bug fix playbook.
   - In Claude Code, non-Claude reviewers in its panel run on the session model, which is expected.
5. Check the comment budget with a quick count. Don't commit the counting script.
6. Commit with a clear `type(scope): subject` message.

### 2.4 pstack skills used in this project

| When | Skill |
|---|---|
| Building each milestone | **poteto-mode**, **Feature** playbook (architect → implement → verify → small commits) |
| Any bug or failing check | **poteto-mode**, **Bug fix** playbook + **principle-fix-root-causes** + **tdd** |
| Writing or changing tests | **principle-test-behavior-not-implementation** |
| Before declaring a milestone done | **principle-prove-it-works** |
| Before review | **no-comments** |
| Review (M3, M5) | **interrogate** |
| A measured number for the README | **benchmark-checklist** |
| Docs | **technical-writing** |

Use no other pstack skills unless a playbook step routes to one. Don't use `arena`, `swarm`, `automate-me`, `make-bot-ui`, `ketchup-video` or formal verification.

## 3. Context: why this exists

- **Owner:** Utkarsh, a final-year B.Tech CS student. This is a portfolio project for an Ericsson **Developer** application. That team works on cloud infrastructure: server/hardware management (discovery, alarms, lifecycle), **upgrades**, system integration, and AWS.
- **FleetWatch is a small version of that idea for cloud VMs.** It knows which servers exist and how healthy they are, raises alarms, and upgrades servers **safely, one at a time, with automatic rollback**.
- **Utkarsh must be able to explain every file in an interview**, so prefer obvious code.
- **His resume describes the project like this.** The finished build must make every sentence true:
  1. "Built a Python agent (systemd service) that reports each Linux server's CPU, memory, disk use and running app version to a FastAPI + SQLite backend every 15 s, shown on a live status page."
  2. "Added Discord alerts for unreachable servers and nearly full disks: a server that misses three check-ins is marked down, and the alert clears automatically when it recovers."
  3. "Built one-click rolling upgrades across AWS EC2 servers: each server updates only after the previous one passes a health check, and a failed check rolls that server back and halts the rollout, leaving the rest untouched."

## 4. Hard constraints

- **$0 total.**
  - No paid services, APIs or SaaS.
  - The only external services allowed are a **Discord webhook** (optional; if it's unset, alerts go to the log) and **public images on Docker Hub**.
  - Not allowed: managed databases, Redis, queues, Kubernetes, Terraform, cloud SDKs (boto3), paid monitoring, or GCP/Azure.
- **Servers:** AWS EC2 `t3.micro` (1 GB RAM, x86_64), **Ubuntu 24.04 LTS**.
- **Dev machine:** macOS with Docker Desktop (Apple Silicon or Intel). Everything except the install scripts must run on the Mac.
  - Disk usage reads `psutil.disk_usage("/")`.
  - The OS name comes from `/etc/os-release` `PRETTY_NAME`, falling back to `"macOS " + platform.mac_ver()[0]`, then `platform.platform()`.
- **Python 3.11+.** Ubuntu 24.04 ships 3.12; on the Mac use Homebrew's `python@3.12`.
- **Dependencies.** Use only these, pinned in the requirements files:
  - Backend: `fastapi`, `uvicorn[standard]`, `sqlalchemy>=2`, `jinja2`, `httpx`, `python-multipart`
  - Agent: `psutil`, `requests`
  - Dev: `pytest`
- **Frontend.** Server-rendered Jinja2 HTML with a little inline CSS. **No React, no Node, no build step.**
- **Docker** is used **only for the demo app**. The agent controls it through the `docker` CLI via `subprocess.run([...])` with a **list of args**. Never use `shell=True`.
- **Demo images are multi-arch** (`linux/amd64` and `linux/arm64`) so the same tags run natively on an Apple Silicon Mac and on x86 EC2.
- **Configuration.**
  - All settings come from environment variables.
  - Commit `.env.example` files only, never real secrets.
  - `.gitignore` covers `*.env` (except the examples), `*.db`, `.venv/`, `__pycache__/` and `state/`.
- **Timestamps** are UTC, ISO 8601. Use `logging`, not `print`.

## 5. Architecture

```
            Admin's browser ──HTTP Basic──►  ┌───────────────────────────┐
                                             │ Backend (FastAPI + SQLite) │──► Discord webhook
                                             │  • status page             │
                                             │  • alert checker (tick)    │
                                             │  • rollout state machine   │
                                             └─────────────▲─────────────┘
                     heartbeats every 15 s │  poll for commands every 3 s │  post command results
                     (Bearer AGENT_TOKEN)  │                              │
          ┌────────────────────────────────┼──────────────────────────────┼─────────────┐
   ┌──────┴───────┐                 ┌──────┴───────┐                ┌─────┴────────┐
   │ EC2 aws-1    │                 │ EC2 aws-2    │                │ EC2 aws-3    │
   │ backend +    │                 │ agent        │                │ agent        │
   │ agent        │                 │ demo app     │                │ demo app     │
   │ demo app     │                 │ (Docker)     │                │ (Docker)     │
   └──────────────┘                 └──────────────┘                └──────────────┘
```

**Pull model.** Agents always call out to the backend; the backend never connects to agents. Only the backend's port 8000 is open to the internet.

## 6. Repository layout

```
fleetwatch/
├── SPEC.md
├── README.md
├── CLAUDE.md
├── docs/HOW_IT_WORKS.md
├── backend/
│   ├── requirements.txt
│   ├── .env.example
│   └── app/
│       ├── main.py          # FastAPI app, routes, tick loop startup
│       ├── config.py        # env vars → settings; injectable clock()
│       ├── db.py            # SQLAlchemy 2.x engine, session, models
│       ├── auth.py          # agent bearer token, admin HTTP Basic
│       ├── alerts.py        # down/disk rules
│       ├── rollouts.py      # rollout state machine
│       ├── notify.py        # Discord webhook or log fallback
│       ├── stats.py         # /api/stats
│       └── templates/ (dashboard.html, new_rollout.html)
├── agent/
│   ├── requirements.txt
│   ├── agent.py             # heartbeat thread + command loop
│   └── deploy.py            # pull → swap → health check → rollback (docker runner injected)
├── demo-app/ (Dockerfile, app.py)
├── deploy/ (fleetwatch-agent.service, fleetwatch-backend.service, agent.env.example)
├── local/ (node-1.env.example, node-2.env.example, node-3.env.example)
├── scripts/
│   ├── build_demo_images.sh # multi-arch build + push of v1, v2, v3 (broken)
│   ├── run_local.sh         # macOS: backend + 3 agents, one command, Ctrl+C stops all
│   ├── install_backend.sh   # Ubuntu (EC2) only
│   └── install_agent.sh     # Ubuntu (EC2) only
├── tests/ (test_alerts.py, test_rollouts.py, test_deploy.py, test_agent_config.py, test_stats.py)
├── scripts/e2e_local.py     # real end-to-end check on the Mac (not run in CI)
└── .github/workflows/tests.yml
```

## 7. Data model (SQLAlchemy 2.x, SQLite)

| Table | Columns |
|---|---|
| `nodes` | `name` (PK), `cloud`, `hostname`, `os`, `cpu_percent`, `mem_percent`, `disk_percent`, `app_tag`, `app_healthy`, `agent_cpu_percent`, `agent_rss_mb`, `first_seen`, `last_seen` |
| `alerts` | `id`, `node_name`, `type` (`down`\|`disk`), `message`, `raised_at`, `cleared_at` (null = active), `last_seen_at_raise` |
| `rollouts` | `id`, `tag`, `status` (`running`\|`succeeded`\|`failed`), `started_at`, `finished_at`, `message` |
| `rollout_steps` | `id`, `rollout_id` (FK -> `rollouts.id`), `position`, `node_name`, `status` (`pending`\|`in_progress`\|`succeeded`\|`skipped`\|`failed`\|`timed_out`\|`not_started`), `started_at`, `finished_at`, `deploy_seconds`, `rolled_back`, `rollback_seconds`, `error` |
| `commands` | `id` (UUID4 string), `node_name`, `action` (`deploy`), `tag`, `rollout_step_id` (FK -> `rollout_steps.id`, unique, null for a command outside a rollout), `status` (`queued`\|`sent`\|`done`), `created_at`, `sent_at`, `completed_at`, `result_json` |

Create tables at startup (`Base.metadata.create_all`). Don't use Alembic.

**Command ids are random UUID4 strings**, not autoincrementing integers, so an id can never repeat after the
backend database is rebuilt. The agent's `STATE_DIR` idempotency check is unchanged: a saved id can no longer
collide with a new command.

**Foreign keys are enforced.** SQLite ignores `REFERENCES` unless `PRAGMA foreign_keys=ON` is set per
connection, so set it from an engine `connect` event. An orphan `rollout_step` or `command` must fail to insert.

## 8. Component specs

### 8.1 Agent (`agent/agent.py`, `agent/deploy.py`)

**Config.** Settings come from environment variables, plus an `--env-file PATH` flag with a tiny `KEY=VALUE` parser.

| Variable | Default | Meaning |
|---|---|---|
| `FLEETWATCH_URL` | required | Backend base URL |
| `AGENT_TOKEN` | required | Sent as `Authorization: Bearer …` |
| `NODE_NAME` | hostname | e.g. `aws-1` |
| `CLOUD` | `local` | `aws` on EC2, `local` on the Mac |
| `APP_IMAGE` | required | `docker.io/<user>/fleetwatch-demo`. **The agent only ever runs tags of this image.** |
| `APP_CONTAINER` | `fleetwatch-app` | Unique per agent when running locally |
| `APP_PORT` | `8080` | Host port, bound to `127.0.0.1` only |
| `HEALTH_URL` | `http://127.0.0.1:{APP_PORT}/health` | |
| `HEARTBEAT_SECONDS` / `COMMAND_POLL_SECONDS` | `15` / `3` | |
| `HEALTH_RETRIES` / `HEALTH_INTERVAL_SECONDS` | `10` / `2` | |
| `PULL_TIMEOUT_SECONDS` | `120` | Timeout for one `docker pull` |
| `STATE_DIR` | `./state/<NODE_NAME>` locally, `/var/lib/fleetwatch-agent` on EC2 | Stores the last executed command id and its result |

**Heartbeat thread.** Every 15 s, `POST /api/heartbeat` with:

```json
{"name":"aws-1","cloud":"aws","hostname":"ip-172-31-5-9","os":"Ubuntu 24.04.1 LTS",
 "cpu_percent":3.1,"mem_percent":41.0,"disk_percent":23.5,"app_tag":"v2","app_healthy":true,
 "agent_cpu_percent":0.4,"agent_rss_mb":28.7,"agent_version":"1.0.0","sent_at":"2026-12-03T10:00:00Z"}
```

- `app_tag` comes from `docker inspect` of the container; it's `null` if there's no container.
- `app_healthy` is one GET to `HEALTH_URL` with a 2 s timeout.
- The `agent_*` values come from `psutil.Process()`.

**Command loop.**
- Every 3 s, `GET /api/agents/{name}/command`. The response is `{"command": null}` or `{"command": {"id": "3f1c…-uuid", "action": "deploy", "tag": "v3"}}`.
- **Idempotency:** if the command id equals the last executed id saved in `STATE_DIR`, don't run it again; re-post the saved result.
- After running a command, `POST /api/agents/{name}/commands/{id}/result`, retrying up to 5 times with backoff.

**Deploy procedure (`deploy.py`).** Write it as a pure function that takes a `run(cmd: list[str]) -> (code, stdout, stderr)` callable and an HTTP-check callable, so tests can fake Docker.

1. Validate the tag against `^[A-Za-z0-9._-]{1,64}$`. If it's invalid, report `failed` and run nothing.
2. Record `prev_tag`.
3. Run `docker pull {APP_IMAGE}:{tag}` with a `PULL_TIMEOUT_SECONDS` timeout. If it fails, report `failed` with `rolled_back=false` and leave the old container untouched.
4. Run `docker rm -f {APP_CONTAINER}`, then `docker run -d --name {APP_CONTAINER} --restart unless-stopped -p 127.0.0.1:{APP_PORT}:8080 {APP_IMAGE}:{tag}`.
5. Health check up to `HEALTH_RETRIES` times, `HEALTH_INTERVAL_SECONDS` apart. Healthy means HTTP 200.
6. **If healthy:** report `succeeded` with `new_tag` and `deploy_seconds` (timed from step 3).
7. **If not healthy:**
   - Save the last 20 lines of `docker logs` and remove the container.
   - Re-run `prev_tag` the same way and health-check it.
   - Report `failed` with `rolled_back=true`, `restored_tag`, `rollback_seconds`, `error` and `logs_tail`.

**Result body:**

```json
{"status":"failed","new_tag":null,"restored_tag":"v2","rolled_back":true,
 "deploy_seconds":24.8,"rollback_seconds":6.1,"error":"health check failed: HTTP 500","logs_tail":"..."}
```

### 8.2 Backend (`backend/app/…`)

**Config env vars:**

| Variable | Default / notes |
|---|---|
| `AGENT_TOKEN` | Required |
| `ADMIN_USER` | `admin` |
| `ADMIN_PASSWORD` | Required |
| `DATABASE_PATH` | `./fleetwatch.db` |
| `DISCORD_WEBHOOK_URL` | Optional; if empty, notifications are logged |
| `DOWN_AFTER_SECONDS` | `45` (three missed 15 s heartbeats) |
| `DISK_ALERT_PERCENT` | `90` (set it to `10` to demo the disk alert) |
| `DEPLOY_TIMEOUT_SECONDS` | `300`. Above the agent's worst case: pull 120 + health 20 + rollback with health ~40 |
| `TICK_SECONDS` | `2` |

**Auth:**
- Agent endpoints require `Authorization: Bearer <AGENT_TOKEN>`, checked with `secrets.compare_digest`.
- Admin pages, `/api/state` and `/api/stats` require HTTP Basic.
- `/healthz` is public.

**Agent API:**
- **`POST /api/heartbeat`**
  - Upserts the node and sets `last_seen = now`.
  - Clears an active `down` alert right away and sends a "recovered" notification.
- **`GET /api/agents/{name}/command`** returns the oldest `queued` or `sent` command for that node and marks it `sent`.
- **`POST /api/agents/{name}/commands/{id}/result`**
  - Stores the result, marks the command `done`, and updates the linked rollout step.
  - Repeated posts for a done command are ignored.

**Admin pages and API:**
- **`GET /`** is the dashboard.
- **`GET /rollouts/new`** is a separate page with the tag form, kept off the dashboard because the dashboard auto-refreshes.
- **`POST /rollouts`** (form field `tag`)
  - Starts a rollout and redirects to `/`.
  - If the rollout can't start, the form is re-rendered with the reason:
    - another rollout is already running
    - a node is down
    - there are no nodes
    - the tag is invalid
- **`GET /api/state`** returns the nodes, active alerts, and the 10 most recent rollouts with their steps.
- **`GET /api/stats`** returns:
  - down-detection times (`raised_at − last_seen_at_raise`, with median and max)
  - rollout durations
  - `deploy_seconds` (median and max)
  - `rollback_seconds`
  - the latest agent CPU/RSS per node, plus the average

**Tick loop.** One `asyncio` task runs every `TICK_SECONDS`. All state lives in the DB, so a restart resumes cleanly. On each tick:

1. **Down alerts.** If `now − last_seen > DOWN_AFTER_SECONDS` and there's no active `down` alert, raise one, store `last_seen_at_raise`, and notify.
   - Raise: `🔴 DOWN: aws-2 has not reported for 47 s`
   - Recover: `🟢 RECOVERED: aws-2 is reporting again (down for 2m 10s)`
2. **Disk alerts.** Raise at `disk_percent ≥ DISK_ALERT_PERCENT` and clear below it. Allow only one active alert per (node, type).
   - Raise: `🟠 DISK: aws-3 disk at 91%`
   - Clear: `🟢 DISK OK: aws-3 disk at 72%`
3. **Advance the running rollout.**

**Rollout state machine:**
- **Creating a rollout:**
  - Rejected if another rollout is running, there are no nodes, any node is down, or the tag is invalid.
  - Otherwise it creates one step per node, ordered by node name. The first node acts as the canary.
- **On each tick, for the first step that isn't finished:**
  - **`pending`:**
    - If the node is already on the tag, mark the step `skipped`.
    - Otherwise create a `deploy` command and mark the step `in_progress`.
  - **`in_progress`:**
    - If its command has a result, mark the step `succeeded` or `failed` (copying in the rollback fields).
    - If there's no result after `DEPLOY_TIMEOUT_SECONDS`, mark it `timed_out`.
    - A result that arrives after its step timed out is **still stored on the command**, but the step stays
      `timed_out` and the rollout stays `failed`. The node's real version comes from its heartbeats.
- **When a step ends `failed` or `timed_out`:** mark the rollout `failed`, mark the later steps `not_started`, and notify. **Never send commands to the remaining nodes.**
  - Example: `❌ ROLLOUT v3 FAILED on aws-1 (health check failed, rolled back to v2). 2 servers untouched.`
- **When all steps succeeded or were skipped:** mark the rollout `succeeded` and notify, e.g. `✅ ROLLOUT v2 complete on 3 servers in 1m 42s`.
- **Notifications** also go out when a rollout starts.
- **Notifications** use `httpx` with a 5 s timeout, catching `httpx.HTTPError` and logging it.

**Dashboard.**
- The page refreshes every 5 s with a meta refresh. It uses plain, readable CSS.
- **Servers table:** name, cloud, an UP/DOWN badge, CPU %, memory %, disk %, app version, app health, and last seen ("8 s ago").
- **Alerts:** the active ones first, then the last 20 cleared ones with how long they lasted.
- **Rollouts:** the current rollout's per-node steps with status and seconds, the last 10 rollouts, and a link to **Start rolling upgrade**.
- **Stats box.**

### 8.3 Demo app (`demo-app/`)

- `app.py` uses the standard library only (`http.server`) and listens on `0.0.0.0:8080`.
- **`GET /`** returns `FleetWatch demo app {VERSION}`.
- **`GET /health`** returns `200 {"status":"ok","version":"{VERSION}"}`, or `500 {"status":"broken"}` when `BROKEN=1`.
- The **`Dockerfile`** is based on `python:3.12-slim`, with `ARG VERSION` and `ARG BROKEN=0` set as `ENV`.
- **`scripts/build_demo_images.sh <dockerhub_user>`** (macOS):
  1. It creates and uses a buildx builder if needed:
     ```bash
     docker buildx create --name fleetwatch --driver docker-container --use || docker buildx use fleetwatch
     ```
  2. It builds and pushes each tag with `docker buildx build --platform linux/amd64,linux/arm64 --push`:
     - `v1` and `v2`, both healthy
     - `v3`, built with `BROKEN=1`

### 8.4 Local run on the Mac (`scripts/run_local.sh`)

1. Create `.venv`, install the backend and agent requirements, and copy `local/*.env.example` to `local/*.env` if they're missing.
2. Start the backend on `localhost:8000` (with a dev token and password from `local/backend.env`) and 3 agents (`local-1/2/3`, app ports `8081`, `8082` and `8083`) as background processes.
3. Print the dashboard URL and the login.
4. `trap` Ctrl+C so it stops all of them, and remove the 3 app containers on exit.
5. Support `scripts/run_local.sh stop local-2` and `scripts/run_local.sh start local-2`, so you can stop one agent alone to demo DOWN. `e2e_local.py` uses these too.

### 8.5 EC2 install scripts (Ubuntu 24.04 only)

Both scripts are **idempotent** (safe to run twice), must be run with `sudo`, and take flags rather than prompts.
Each service owns a **separate state directory**, so the backend and an agent can be installed on one host.

**`scripts/install_backend.sh [--discord-webhook URL] [--agent-token T] [--admin-password P]`**
1. Add a 1 GB swapfile if there's no swap.
2. Install `python3-venv`, `openssl` and `curl`.
3. Put the code in `/opt/fleetwatch/backend` with a venv.
4. Write `/etc/fleetwatch/backend.env` (mode 600). Generate the secrets with `openssl rand -hex 16` if they aren't given.
5. Install and start `fleetwatch-backend.service`:
   - uvicorn on `0.0.0.0:8000`
   - `Restart=always`
   - `DynamicUser=yes` with `StateDirectory=fleetwatch-backend`, so the DB is not root owned
   - the DB at `/var/lib/fleetwatch-backend/fleetwatch.db`
6. **Print** the dashboard URL (using the EC2 public IP from IMDSv2, falling back to `curl -s ifconfig.me`), the admin login and the `AGENT_TOKEN`.

**`scripts/install_agent.sh --url URL --token T --name NAME --image docker.io/<user>/fleetwatch-demo [--initial-tag v1]`**
1. Add a swapfile, as for the backend.
2. `apt-get install -y docker.io python3-venv curl`, then `systemctl enable --now docker`.
3. Put the code in `/opt/fleetwatch/agent` with a venv, and write `/etc/fleetwatch/agent.env` (mode 600) with `CLOUD=aws`.
4. Start the `--initial-tag` container once if there's none.
5. Install and start `fleetwatch-agent.service`:
   - runs as root
   - `Restart=always`, `RestartSec=5`
   - `StateDirectory=fleetwatch-agent`, so `STATE_DIR=/var/lib/fleetwatch-agent`
6. Print the `journalctl` command for watching logs.

### 8.6 Tests (fast, no Docker, no network, no real sleeping)

Time is injected through `config.clock()`.

- **`test_alerts.py`:**
  - down after 45 s
  - cleared on the next heartbeat
  - disk alert raise and clear
  - one active alert per (node, type)
- **`test_rollouts.py`** (TestClient with 3 simulated agents):
  - `v2` succeeds on all 3
  - `v3` fails on the first node, so the rollout is `failed`, nodes 2 and 3 **never received a command**, and their steps are `not_started`
  - a timeout gives `timed_out`, and a result arriving after that is stored on the command while the step and the rollout stay failed
  - a command id from a rebuilt database does not collide with an id saved in an agent's `STATE_DIR`
  - an orphan `rollout_step` or `command` insert fails
  - a rollout is rejected when a node is down or another rollout is running
  - a node already on the tag is `skipped`
  - an invalid tag is rejected
  - a wrong token or wrong Basic auth is rejected
- **`test_deploy.py`** (fake docker runner and health checker):
  - the success path
  - a failed health check rolls back to `prev_tag`
  - a pull failure leaves the old container alone
  - an invalid tag runs nothing
  - a repeated command id carrying a different tag is executed, not replayed
- **`test_agent_config.py`** (`load_config()`, env set with `monkeypatch`):
  - `STATE_DIR` defaults to `/var/lib/fleetwatch-agent` when `CLOUD=aws`, and to `./state/<NODE_NAME>` otherwise
- **`test_stats.py`** (figures computed from rows the test inserts):
  - median and max over an even and an odd number of samples
  - every figure is `null` rather than an error when there is no data yet
- **`.github/workflows/tests.yml`:** Ubuntu runner, Python 3.12, `pytest -q`. This is free for public repos.

### 8.7 Docs

**`README.md`:**
- a 3-line pitch
- the architecture diagram
- features
- a **Local quickstart (macOS)** using `run_local.sh`
- **AWS setup**
- a **Demo script**, which doubles as the 2-minute recording:
  1. Show the dashboard.
  2. Stop one agent; DOWN plus a Discord ping.
  3. Start it again; RECOVERED.
  4. Upgrade to `v2`; all servers update one by one.
  5. Upgrade to `v3`; the first server fails and rolls back to `v2`, and the rest are untouched.
- a **Measured results** table with blanks, filled from `/api/stats`
- Decisions, Limitations, Security notes (including the security findings from **interrogate**), and **Cost: $0**

**`docs/HOW_IT_WORKS.md`** is plain-English interview prep:
- what each file does, in 1–2 lines
- walkthroughs of:
  - (a) a heartbeat
  - (b) a server going down and recovering
  - (c) a successful rollout
  - (d) a failed rollout with rollback
- **12 likely interview questions with short answers**, including:
  - Why a pull model?
  - Why one server at a time?
  - What happens if the backend restarts mid-rollout?
  - What if the agent crashes mid-deploy?
  - Why 45 s?
  - How would you scale to 1,000 servers?
  - How would you secure it for production?
  - How does this relate to hardware management tools like Ericsson SDI?

### 8.8 End-to-end check on the Mac (`scripts/e2e_local.py`)

This is the "prove it works" surface. It runs against the **real** local system: the backend, 3 agents and Docker. It is not part of CI.

1. Start `scripts/run_local.sh`, or use the copy already running.
2. Wait until 3 nodes are UP.
3. Check **M2 behaviour:**
   - Stop `local-2`.
   - Assert a DOWN alert within `DOWN_AFTER_SECONDS + 10` s.
   - Start `local-2` again.
   - Assert the alert clears.
4. Check **M3 behaviour:**
   - POST a rollout to `v2` (with Basic auth).
   - Assert all 3 nodes end on `v2`, upgraded in name order.
   - POST a rollout to `v3`.
   - Assert the rollout is `failed`, `local-1` is back on `v2`, `local-2` and `local-3` never got a command, and the 3 demo containers answer `/health` with 200.
5. Print each check as PASS/FAIL with the timings it measured, and exit non-zero on any FAIL.
6. Add flags `--only m2` and `--only m3` so earlier milestones can run just their part.

The images come from `APP_IMAGE` on Docker Hub, so `scripts/build_demo_images.sh` must have been run once. If the images are missing, the script stops with a clear message saying so. It must not fake the result.

## 9. Milestones

| # | Build | Done when (then run the section 2.3 gate) |
|---|---|---|
| M1 | `CLAUDE.md`, backend skeleton, DB, heartbeat API, agent heartbeat, dashboard servers table, `run_local.sh` | 3 local agents appear on `http://localhost:8000` within 15 s and their numbers update |
| M2 | Alerts + Discord notify + `e2e_local.py --only m2` | Stopping one agent gives a DOWN alert within ~45–50 s. Restarting it clears the alert immediately. Disk alert works with `DISK_ALERT_PERCENT=10`. The e2e m2 checks PASS |
| M3 | Demo app + multi-arch build script + command API + `deploy.py` + rollout state machine + rollout pages + e2e m3 | Rollout `v2` updates local-1 → local-2 → local-3 in order. Rollout `v3` fails on local-1 and rolls it back to `v2`, while local-2 and local-3 stay untouched. The e2e checks PASS, then **interrogate** |
| M4 | systemd units + EC2 install scripts | `bash -n` and `shellcheck` pass (shellcheck from Homebrew), and the scripts are reviewed for idempotency |
| M5 | Full tests + `/api/stats` + README + HOW_IT_WORKS + CI | `pytest -q` passes, the full e2e passes, **interrogate** has run, and the docs are complete |

## 10. Security requirements

- Agents only switch **tags of their own configured image**. The backend never sends image names, commands or paths.
- Validate tags in both the backend and the agent.
- Run subprocesses with list arguments, never `shell=True`.
- The demo app binds to `127.0.0.1` only.
- Compare secrets with `secrets.compare_digest`. Never log secrets. Env files are mode 600.
- Plain HTTP on port 8000 is acceptable for this demo. Write a README note that production would add TLS and per-node tokens, and that the token should be rotated after the demo.

## 11. Out of scope (do NOT build)

- React or any JS framework
- WebSockets
- user accounts
- metrics history or graphs
- Kubernetes, Terraform, Ansible, or cloud SDKs
- GCP, Azure, or anything other than AWS EC2
- auto-discovery of VMs
- OS patching
- multiple apps per server
- parallel or batch rollouts
- email or SMS alerts
- Postgres
- Dockerizing the backend or agent
- Windows or Linux dev tooling
- Cursor-specific files (`.cursor/`), PRs or worktrees

If time is left over, stop and report. Don't add extras.