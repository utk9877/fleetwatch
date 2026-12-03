# How FleetWatch works

Plain-English interview prep. `README.md` is the pitch; this is the inside.

## What each file does

**Backend** (`backend/app/`)

- `main.py` — builds the FastAPI app, holds every route, and starts the tick loop. `create_app(settings)`
  is a factory, so settings are read when the app is built rather than at import time.
- `config.py` — reads environment variables into a frozen `Settings`, and owns `clock()`. Every function
  that needs the time takes it as an argument instead of calling the clock, which is why tests can
  fabricate time without patching anything.
- `db.py` — SQLAlchemy models, the engine, and the invariants the database enforces itself: partial
  unique indexes, CHECK constraints on every status enum, foreign keys, and `PRAGMA foreign_keys=ON`.
- `auth.py` — the agent bearer token and the admin HTTP Basic login, both compared with
  `secrets.compare_digest`.
- `alerts.py` — the down and disk rules, as plain functions taking `now`. They return the messages they
  produced; the caller sends them after the commit.
- `rollouts.py` — the rollout state machine: start, hand out the next command, store a result, begin and
  finish a step, and `advance()`, which moves exactly one step per tick.
- `notify.py` — posts to the Discord webhook, falling back to the log. It logs a status code or an
  exception class, never the exception text, because that can contain the webhook URL.
- `stats.py` — the figures behind `/api/stats`. Each is a median, a max and a sample count.
- `templates/` — two Jinja2 pages, server-rendered. No JavaScript framework and no build step.

**Agent** (`agent/`)

- `agent.py` — one heartbeat thread and one command loop. Collects metrics with `psutil`, reads the
  running version with `docker inspect`, probes the app's `/health`, polls for commands, and saves the
  last command's result so a failed post can be retried without deploying twice.
- `deploy.py` — the deploy itself: pull, swap the container, health check, roll back on failure. It takes
  its `run`, `check_health` and `sleep` as arguments, so the tests drive it with no Docker and no waiting.

**Everything else**

- `demo-app/` — a ~40-line stdlib HTTP server with `/` and `/health`. Its `VERSION` comes from the image
  tag, and `BROKEN=1` makes `/health` fail, which is how `v3` demonstrates rollback.
- `deploy/` — the two systemd units and `agent.env.example`. Each service has its own `StateDirectory`.
- `scripts/run_local.sh` — starts a backend and three agents on a Mac, waits for `/healthz`, and stops
  everything on Ctrl+C.
- `scripts/build_demo_images.sh` — multi-arch build and push of `v1`, `v2` and `v3`.
- `scripts/install_backend.sh`, `scripts/install_agent.sh` — idempotent Ubuntu 24.04 installers.
- `scripts/e2e_local.py` — the real end-to-end check: 15 assertions against a running fleet.
- `tests/` — 97 tests, no Docker, no network, no real sleeping.
- `.github/workflows/tests.yml` — Ubuntu, Python 3.12, `pytest -q`.

## Walkthrough (a): a heartbeat

1. Every 15 s the agent's heartbeat thread builds a body: `psutil` for CPU, memory and disk;
   `docker inspect --format '{{.Config.Image}}'` on its own container for the running tag; a 2 s GET to
   the app's `/health` for app health; and its own CPU and RSS.
2. It POSTs to `/api/heartbeat` with `Authorization: Bearer <AGENT_TOKEN>`.
3. The backend validates the token, inserts the node row on first sight or updates it, and sets
   `last_seen` to the server's clock, not the agent's. A lagging or skewed agent clock cannot make a
   server look alive.
4. If a `down` alert is active for that node, this heartbeat clears it and returns the recovery message.
5. The dashboard computes UP or DOWN on every read as `clock() - last_seen <= DOWN_AFTER_SECONDS`.

If `docker` is absent the agent reports `app_tag: null` and the dashboard shows `-`. The heartbeat still
arrives, because not knowing the version is not the same as being down.

## Walkthrough (b): a server goes down and comes back

1. The agent stops. Nothing happens immediately: no one is watching for a missing heartbeat.
2. Each tick, `check_down` compares `now - last_seen` with `DOWN_AFTER_SECONDS` (45 s). While it is
   under, nothing happens, and the dashboard already shows DOWN once the threshold passes, because the
   status is derived.
3. On the first tick past 45 s, an alert row is written with `last_seen_at_raise` recording the node's
   last heartbeat, and `🔴 DOWN: local-2 has not reported for 46 s` is sent to Discord or the log.
4. A partial unique index on `alerts (node_name, type) WHERE cleared_at IS NULL` means the database
   itself refuses a second active alert, so a repeated tick cannot duplicate it.
5. The agent restarts and heartbeats. That request sets `cleared_at` and reports
   `🟢 RECOVERED: local-2 is reporting again (down for 1m 3s)`, measured from `last_seen_at_raise`, so
   the dashboard's "Lasted" column and the message agree.

## Walkthrough (c): a rollout that succeeds

1. `POST /rollouts` with a tag. It is rejected, in this order, for an invalid tag, no servers, any server
   down, or a rollout already running. The last is enforced by a partial unique index on
   `rollouts (status) WHERE status = 'running'`, so two simultaneous requests cannot both win.
2. One `rollout` row and one `rollout_step` per server are written, ordered by name, all `pending`.
3. A tick calls `advance()`, which finds the first non-terminal step and begins it: if the node's last
   heartbeat already shows the target tag the step is `skipped` with no command, otherwise a `command`
   row is written with a UUID4 id and the step becomes `in_progress`.
4. The agent's next poll (within 3 s) returns that command. The backend marks it `sent`.
5. The agent pulls the image (up to `PULL_TIMEOUT_SECONDS`, 120 s), records the currently running tag,
   removes the old container, starts the new one, and probes `/health` up to 10 times 2 s apart.
6. On success it writes `last_command.json`, then POSTs the result. The backend stores it and marks the
   command `done`.
7. The next tick copies the result into the step: `succeeded`, with `deploy_seconds`. `advance()` then
   begins the next step. **Only one writer touches step state**, so no two code paths can disagree.
8. When every step is `succeeded` or `skipped`, the rollout becomes `succeeded` and its message is
   `✅ ROLLOUT v2 complete on 3 servers in 36s`.

Server N+1 is commanded only in a tick that runs after server N's result was copied in, which is what
makes "one at a time" true rather than merely intended.

## Walkthrough (d): a rollout that fails and rolls back

1. Steps 1 to 5 above are the same, with tag `v3`, whose `/health` always fails.
2. The health check fails 10 times over 20 s. The agent restores the tag it recorded in step 5,
   restarts it, and health-checks **that** too.
3. It reports `status: failed`, `rolled_back: true`, `restored_tag: v2`, both durations, the error, and
   the container's last 20 log lines. `rolled_back: true` is only ever sent when the previous version is
   running and healthy again.
4. The next tick copies that in, marking the step `failed`. In the same `advance()` call every later step
   is set to `not_started` and the rollout becomes `failed`:
   `❌ ROLLOUT v3 FAILED on local-1 (health check failed after 10 attempts, rolled back to v2).
   2 servers untouched.`
5. Because later steps go terminal in the same call that fails the rollout, there is no tick in which a
   later server could be handed a command. The proof is at the data layer: those steps have no `command`
   row at all, which `e2e_local.py` asserts by checking their `command_id` is `null`.

If the agent never answers, the step times out after `DEPLOY_TIMEOUT_SECONDS` (300 s) and the rollout
fails the same way. A result arriving later is still stored on the command as evidence, but the step
stays `timed_out`.

## Twelve likely interview questions

**1. Why a pull model?**
Agents make all the connections, so no agent needs an inbound port, a public IP or a security-group rule,
and one behind NAT works unchanged. It also means the backend never blocks on a dead server: a push
model has the backend connecting out and waiting on timeouts, which couples its health to the fleet's.
The cost is latency — a command waits up to one poll interval (3 s) — and constant background traffic
whether or not anything is happening.

**2. Why one server at a time?**
Because the point is to contain a bad version. One at a time means a broken release reaches exactly one
server before the rollout stops, and the other servers are untouched. Updating in parallel is faster and
risks the whole fleet. The real-world middle ground is a canary and then batches, which is the natural
extension here: the step list is already ordered, so batching is a change to how many steps `advance()`
begins at once.

**3. What happens if the backend restarts mid-rollout?**
It resumes. All rollout state is rows in SQLite — the rollout, its steps, and the commands — and nothing
lives in memory between ticks. On restart the tick loop picks up the running rollout, finds the first
non-terminal step, and carries on. If a result arrived while the backend was down the agent retries it
up to 5 times with backoff, and keeps it saved in `STATE_DIR` to re-post on the next poll.

**4. What if the agent crashes mid-deploy?**
The container may be left stopped or replaced, and no result is posted. The step times out after 300 s,
the rollout fails, and later servers are never touched. On restart systemd brings the agent back and it
re-reads the command; if it had already finished and saved a result, it re-posts that instead of
deploying again. The honest gap is that a crash between removing the old container and starting the new
one leaves that one server down until the next deploy, and the heartbeat is what surfaces it.

**5. Why 45 s?**
Three missed 15 s heartbeats. One missed heartbeat is normal under a brief network blip or a slow tick;
three in a row means something is actually wrong. It sets the floor on detection: with a 2 s tick the
alert fires at about 46 s, and `/api/stats` measured 46.73 s. Lowering it makes detection faster and
false alarms more frequent, which is a product decision, not a technical one.

**6. How would you scale to 1,000 servers?**
SQLite and one process are the limits, in that order. At 1,000 agents the heartbeat write rate is about
67 per second, which a single SQLite writer will struggle with, so the first move is Postgres. Then the
tick loop becomes the bottleneck, because it scans every node each tick: partition the fleet and run a
worker per shard. The rollout state machine itself does not change shape, but one-at-a-time becomes
unusable at that size, so batches with a failure budget replace it. The pull model actually helps here —
agents are stateless clients, so scaling is a backend problem only.

**7. How would you secure it for production?**
In order: TLS everywhere, since the dashboard and the agent API are plain HTTP today; per-agent
credentials instead of one shared `AGENT_TOKEN`, which currently lets any agent report under any
server's name; and then the trust boundary — the backend believes what an agent reports about itself, so
a compromised agent can claim a successful deploy it never did. Closing that means verifying the running
image from outside the agent, or signing results with a per-agent key. After that, real session auth for
the dashboard instead of HTTP Basic, and audit rows for who started which rollout.

**8. How does this relate to hardware management tools like Ericsson SDI?**
The shape is the same: a fleet of machines you cannot reach directly, each running an agent that reports
inventory and health upward, and a control plane that issues changes and must never leave the fleet in an
unknown state. The specific habits transfer — derive status instead of storing it so it cannot go stale,
make the agent's work idempotent so a retry is safe, stop a rollout at the first failure rather than
pressing on, and treat "did it actually happen" as a separate question from "did we ask for it". A
firmware or hardware upgrade is a deploy with a much longer timeout and a much worse rollback story,
which makes those habits matter more, not less.

**9. Why derive UP and DOWN instead of storing a status?**
A stored flag has to be written by someone, and it is wrong in the gap between the server dying and the
next tick. Deriving it from `last_seen` means there is no gap and nothing to reconcile: every reader
computes the same answer from one timestamp. It also means a bug can make the alert late but never make
the dashboard lie — and `last_seen` is the single field both the dashboard and the alert rule read.

**10. Why SQLite?**
It is the right size for the problem and costs nothing to run. A few hundred rows a minute, one writer,
no replication, and the whole state in one file I can copy or inspect with `sqlite3`. It also pushed real
invariants into the schema: at most one active alert per node and type, at most one running rollout, at
most one command per step, all as partial unique indexes, so the database rejects the bad state rather
than trusting my code to avoid it. The ceiling is real, and question 6 is where it breaks.

**11. How do you know the rollout never reports success for something that did not happen?**
Three checks, each added after a review proved it was needed. A step only succeeds from a result whose
`new_tag` matches the tag that was commanded, so an agent cannot report success for the wrong version.
A result is refused for a command that is still `queued`, so a result for a command no agent was ever
handed cannot complete a step. And later steps are set terminal in the same `advance()` call that fails
the rollout, so there is no window in which a later server gets a command. What is left is a lying
agent, which is question 7's trust boundary, and it is written down in the README rather than hidden.

**12. What was the hardest bug?**
An adversarial review found that a rollout printed `✅ ROLLOUT v3 complete on 3 servers` while the server
was still running `v2`. Every test passed and the end-to-end check passed, because the backend trusted
the agent's `status` field and never compared the reported tag with the tag it had asked for. It is the
bug class worth remembering: the system was not broken in a way that failed, it was broken in a way that
reported success. The fix was three lines. Finding it took an adversary whose only job was to disbelieve
the green message.
