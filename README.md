# FleetWatch

FleetWatch watches a small fleet of Linux servers and upgrades them safely. An agent on each server
reports CPU, memory, disk and app version every 15 s; a FastAPI and SQLite backend shows them on one
page, alerts when a server goes quiet or fills its disk, and rolls out a new app version one server at
a time, rolling back automatically when a health check fails.

Built to run for **$0**: no paid service, no managed queue, no agent that needs an inbound port.

## Architecture

Every arrow points **into** the backend. The backend never connects to an agent, so agents need no
inbound port, no public IP and no SSH from the backend. An agent behind NAT works unchanged.

```
                      browser (HTTP Basic)
                             |
                             v
   +--------------------------------------------------------------+
   |  backend                       EC2 #1 (or the same instance)  |
   |  FastAPI + SQLite + Jinja2, no JavaScript framework           |
   |                                                               |
   |  GET  /                 dashboard: servers, alerts, rollouts   |
   |  GET  /api/state        same data as JSON                      |
   |  GET  /api/stats        measured medians and maxima            |
   |  POST /rollouts         start a rolling upgrade                |
   |                                                               |
   |  tick loop, every TICK_SECONDS (2 s):                          |
   |    1. down alerts   (silent > DOWN_AFTER_SECONDS)              |
   |    2. disk alerts   (>= DISK_ALERT_PERCENT)                    |
   |    3. advance the running rollout by one step                  |
   +--------------------------------------------------------------+
         ^                        ^                        ^
         |  POST /api/heartbeat every 15 s                  |
         |  GET  /api/agents/{name}/command every 3 s       |
         |  POST /api/agents/{name}/commands/{id}/result    |
         |                        |                        |
   +-----------+            +-----------+            +-----------+
   |  agent    |            |  agent    |            |  agent    |
   |  local-1  |            |  local-2  |            |  local-3  |
   +-----------+            +-----------+            +-----------+
         |  docker pull, swap container, health check
         v
   +-----------+            +-----------+            +-----------+
   | demo app  |            | demo app  |            | demo app  |
   | :8080     |            | :8080     |            | :8080     |
   +-----------+            +-----------+            +-----------+
```

A rolling upgrade walks the servers in name order. Server N+1 is commanded **only** after server N
reports success. On a failed health check the agent restores the previous tag, the rollout stops, and
every later server is never sent a command at all.

## Features

- **Live fleet view.** CPU, memory, disk, app version and app health per server, plus UP or DOWN.
  UP is derived from `last_seen` on every read and never stored, so there is no status field to go stale.
- **Down alerts.** Raised when a server is silent for longer than `DOWN_AFTER_SECONDS` (45 s), cleared by
  the next heartbeat, and reported with how long the server was gone.
- **Disk alerts.** Raised at `DISK_ALERT_PERCENT` and cleared below it.
- **Discord notifications**, with a log fallback when no webhook is set. The webhook URL is never logged.
- **One-at-a-time rolling upgrades** with a per-server health check, automatic rollback to the previous
  tag, and a hard stop that leaves later servers untouched.
- **Honest failure reporting.** `rolled_back=true` only ever means the previous version is running and
  healthy again.
- **Measured numbers** from `/api/stats`, each carrying its sample count.
- **One-command local run** of a three-server fleet on a Mac, and idempotent EC2 installers.

## Local quickstart (macOS)

Needs Python 3.12 or 3.11 and Docker Desktop. The demo images are already public on Docker Hub, so
step 1 is only needed if you want to rebuild them under your own account.

```bash
# 1. build and push the three demo images (once)
docker login
./scripts/build_demo_images.sh utk9877

# 2. point the agents at them
#    set APP_IMAGE=docker.io/utk9877/fleetwatch-demo in local/node-1.env,
#    local/node-2.env and local/node-3.env (run_local.sh creates these from the .example files)

# 3. start a backend and three agents
./scripts/run_local.sh
```

Open <http://localhost:8000>. The admin login is printed by the script. Three servers appear within 15 s.

```bash
./scripts/run_local.sh stop          # stop everything
./scripts/run_local.sh stop local-2  # stop one agent, to watch a DOWN alert
./scripts/run_local.sh start local-2 # bring it back, to watch RECOVERED
.venv/bin/python scripts/e2e_local.py  # the full end-to-end check, 15 assertions
```

The three images differ only in what `/health` returns: `v1` and `v2` are healthy, and **`v3` is broken
on purpose** so the rollback path can be demonstrated.

## AWS setup

Ubuntu 24.04 only. Both installers are idempotent, take flags rather than prompts, and need `sudo`.
Each service owns its own state directory, so one instance can run the backend and an agent together.

```bash
# on the backend instance: clone the repo, then
sudo ./scripts/install_backend.sh --discord-webhook 'https://discord.com/api/webhooks/...'
# prints the dashboard URL, the admin login and the AGENT_TOKEN. Keep them.

# on each agent instance: clone the repo, then
sudo ./scripts/install_agent.sh \
  --url http://<backend-private-ip>:8000 \
  --token <AGENT_TOKEN from above> \
  --name aws-1 \
  --image docker.io/utk9877/fleetwatch-demo \
  --initial-tag v1
```

On the backend's security group, open port 8000 to your own IP and to the agents' security group, and
port 22 for SSH. Give the agents the backend's **private** IP in `--url`, so their traffic stays inside
the VPC and matches that rule. Agents need **no** inbound port.
Watch either service with `journalctl -u fleetwatch-backend -f` or `journalctl -u fleetwatch-agent -f`.
Run the checklist at the end of this file on the first install.

## Demo script

This doubles as the two-minute recording.

1. **Show the dashboard.** Three servers UP, each with live CPU, memory, disk and app version `v1`.
2. **Stop one agent** (`./scripts/run_local.sh stop local-2`). Within about 46 s it turns DOWN and a
   `DOWN` alert appears, with a Discord ping if a webhook is set.
3. **Start it again.** The next heartbeat clears the alert and reports how long it was gone.
4. **Upgrade to `v2`.** Servers update one at a time in name order; each finishes before the next begins,
   and the rollout ends `complete on 3 servers`.
5. **Upgrade to `v3`,** which is deliberately broken. The first server fails its health check, is rolled
   back to `v2`, and the rollout stops: `FAILED on local-1 (health check failed after 10 attempts,
   rolled back to v2). 2 servers untouched.` The other two were never sent a command.

## Measured results

From `/api/stats` after one full `scripts/e2e_local.py` run on 2026-12-03, on this exact code. Every
figure carries its sample count, because most of these are a handful of observations, not a benchmark.

| Figure | Samples | Median | Max |
|---|---|---|---|
| Down detection | 1 | 46.77 s | 46.77 s |
| Rollout duration (succeeded) | 2 | 35.34 s | 36.14 s |
| Deploy per server | 7 | 6.60 s | 22.40 s |
| Rollback | 1 | 2.40 s | 2.40 s |
| Agent CPU | 3 nodes | 0.23 % (mean) | 0.3 % |
| Agent memory (RSS) | 3 nodes | 24.6 MB (mean) | 25.2 MB |

**How these were produced, and what they do not mean.** Three agents and one backend on a single
MacBook, pulling real images from Docker Hub over a home connection, against local SQLite. These are
not EC2 numbers and not a benchmark; they are what one real run did.

- **Down detection is a floor, not an achievement.** It is `DOWN_AFTER_SECONDS` (45 s) plus up to one
  2 s tick, measured from the server's last heartbeat. It cannot be faster than 45 s by design, and the
  only way to improve it is to lower the threshold and accept false alarms.
- **The 22.40 s deploy maximum is the failed `v3` attempt,** which spends 10 health-check retries 2 s
  apart before giving up. It is a timeout budget, not a slow deploy. `deploy_seconds` counts every
  attempt, failures included, so the maximum and the median describe different things.
- **Rollout duration counts succeeded rollouts only.** A failed rollout stops partway, so including it
  would average two unlike quantities.
- Deploy time is dominated by the image pull. Against a registry on the same host the same deploys took
  about 2.5 s instead of 6.6 s.

## Security notes

What the design does:

- Agents switch **tags of their own configured image** only. The backend sends a tag and nothing else,
  never an image name, a path or a command. `APP_IMAGE` is set once in the agent's env file.
- Tags are validated on both sides against `^[A-Za-z0-9._-]{1,64}$` with `fullmatch`, so `v2;rm -rf /`,
  `../x` and `v2\n` are all rejected before anything runs.
- Every subprocess is a list of arguments. There is no `shell=True` anywhere.
- Secrets are compared with `secrets.compare_digest`. Env files are mode 600, and installers reuse an
  existing secret rather than regenerating it.
- The Discord webhook URL is never written to a log. `httpx`'s own request logger is raised to WARNING,
  because at INFO it writes the full URL, token included, on every notification.
- `/healthz` is the only route without credentials. `/docs` and `/openapi.json` are disabled.
- The app port is published to `127.0.0.1` only, by `docker run -p 127.0.0.1:{APP_PORT}:8080`, so a
  server's app is not reachable from outside that host. See the Decisions note on why the app itself
  binds `0.0.0.0` inside its container.

Findings from the adversarial review (`interrogate`), including what is **not** fixed:

- **The backend trusts an agent's result.** An agent that posts `succeeded` without deploying completes
  its step, and the rollout reports success while heartbeats still show the old version. Verifying a
  deploy against the next heartbeat needs a grace period the design does not have, since heartbeats
  arrive up to 15 s later. This is the trust boundary: a compromised agent can lie about its own server.
  Closing it properly means signing results or verifying the running image from the backend side.
- **`AGENT_TOKEN` is shared by the whole fleet,** so any agent can post heartbeats or results under any
  server's name. Per-agent credentials are the fix and are not implemented.
- **Installer flags are visible in `ps`** while an installer runs, so a password passed on the command
  line is briefly readable by other users on that host.
- Fixed during the reviews: the backend accepted a result for a command no agent had been given; the
  backend accepted a success claimed under the wrong tag; an agent whose command loop crashed kept
  reporting UP forever while taking no further commands; the webhook URL was logged at INFO.

## Limitations

- **One backend, one SQLite file, no HA.** Fine for tens of servers, wrong for thousands.
- **The backend trusts agent-reported results**, as above.
- **Name order is lexicographic**, so `node-10` is upgraded before `node-2`.
- **Agent CPU and memory are the latest heartbeat only.** No history is stored, so there is no trend.
- **No authentication between agents and a specific identity**, and no TLS: the dashboard and the agent
  API are plain HTTP, so this belongs behind a VPN, an SSH tunnel or a reverse proxy.
- **A rollout is not resumable across a change of fleet.** Steps are fixed when the rollout starts.
- **Three EC2 steps are unverified** off EC2: real `swapon`, the agent's first `docker run`, and the
  IMDSv2 token path. The checklist at the end of this file covers them.

## Cost

**$0.** AWS free-tier instances, public Docker Hub images, a free Discord webhook, and GitHub Actions
on a public repository. No managed database, queue, log service or monitoring vendor.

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
- The recovered message reports how long the node was silent: from the node's `last_seen` when the alert was raised to the recovering heartbeat. The dashboard's "Lasted" column reports **the same span**, measured from `last_seen_at_raise`, so one outage never shows two different durations. The alert row keeps its raise message after clearing.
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
- A step that times out also marks its command `done` with no result, so a command still waiting for an agent that is down is never delivered later. A result that arrives after the timeout **is stored on the command**, because it is evidence of what the node did, but the step stays `timed_out` and the rollout stays `failed`. The node's real version comes from its heartbeats.
- A deploy that is unhealthy and has no previous container to restore reports `rolled_back=false` with the reason. A rollback that is itself unhealthy also reports `rolled_back=false` and `restored_tag=null`. `rolled_back=true` always means the previous tag is running and healthy.
- A pull failure and an invalid tag report `restored_tag=null` and `rolled_back=false`, because nothing was replaced.
- `check_health` is a plain `() -> bool`, so the result error is "health check failed after N attempts" and the container's last 20 log lines carry the HTTP status the demo app returned.
- A rollout's `message` column holds its final notification text, and the dashboard shows it. A step with `deploy_seconds` and `rollback_seconds` copies them from the agent's result, and `finished_at` is the time the result reached the backend.
- `/api/state` steps carry an extra `command_id` (null when the step never created a command). `e2e_local.py` uses it to show local-2 and local-3 never got a command.
- The agent saves `last_command.json` (`{"id": "<uuid>", "tag": "v2", "result": {...}}`) in `STATE_DIR` before it posts the result, writing a temporary file and renaming it. A failed post after 5 attempts is logged, and the next poll re-posts the saved result without running Docker again. The replay check compares **both** the id and the tag, so a different tag under the same id is treated as new work rather than a repeat.
- Command ids are random UUID4 strings, not database counters, so rebuilding the backend database can never mint an id that an agent already has saved in `STATE_DIR`. Because UUIDs do not sort by age, `next_command` orders by `created_at`.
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
- A deploy result may only describe work the agent was actually handed. `store_result` refuses a result for a command still `queued`, so a result for a command no agent has polled for cannot complete a step.
- `finish_step` fails a step whose result claims `succeeded` under a tag other than the one commanded. Without that check an agent could report success for the wrong version and the rollout would print a green message for work that did not happen.
- A missing binary is a failed deploy, not a crash: `run_command` turns `FileNotFoundError` into exit 127 with `"<name>: command not found"`, which travels to the backend as the deploy error.
- `run_agent` sets the stop event in a `finally` and joins the heartbeat thread, so a command loop that dies ends the process and systemd restarts it. The heartbeat thread is not a daemon, so without this an unexpected exception left a live process that kept reporting UP and never took another command.
- The app is built with `docs_url`, `redoc_url` and `openapi_url` set to `None`, leaving `/healthz` as the only route without credentials.
- `commands.rollout_step_id` carries a unique index and a foreign key, and `rollout_steps.rollout_id` a foreign key, with `PRAGMA foreign_keys=ON` set from an engine `connect` event because SQLite ignores `REFERENCES` without it. Two commands for one step used to make `finish_step` raise `MultipleResultsFound` and kill the single task that drives both rollouts and alerts.
- `/api/stats` reports `null` rather than `0` for a figure with no data, and carries a sample `count` beside every median, so a median over one observation cannot read as a trend.
- `stats.py` counts only succeeded rollouts in `rollout_seconds`, because a failed rollout halts partway and its duration describes nothing comparable.
- SPEC.md 10 asks for the demo app to bind `127.0.0.1` only. It binds `0.0.0.0` **inside its container**,
  and the restriction is applied one layer out by `docker run -p 127.0.0.1:{APP_PORT}:8080`, which is
  what limits exposure to the host's loopback. Binding `127.0.0.1` inside the container would make the
  published port unreachable, because Docker's proxy connects to the container's own address, not its
  loopback. The requirement's intent is met; its literal wording cannot be for a container.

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
