#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

BACKEND_URL="http://localhost:8000"
AGENT_NAMES=(local-1 local-2 local-3)
PYTHON_SEARCH_DIRS=("$HOME/.local/bin" /opt/homebrew/opt/python@3.12/bin /opt/homebrew/bin)

is_supported_python() {
  "$1" -c 'import sys; sys.exit(0 if sys.version_info[:2] in ((3, 11), (3, 12)) else 1)' 2>/dev/null
}

find_python() {
  local name dir candidate
  for name in python3.12 python3.11; do
    for dir in "${PYTHON_SEARCH_DIRS[@]}"; do
      candidate="$dir/$name"
      if [ -x "$candidate" ] && is_supported_python "$candidate"; then
        echo "$candidate"
        return 0
      fi
    done
    if candidate="$(command -v "$name")" && is_supported_python "$candidate"; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

setup() {
  if [ ! -x .venv/bin/python ]; then
    local python
    if ! python="$(find_python)"; then
      echo "No Python 3.11 or 3.12 found (looked for python3.12 and python3.11 in ${PYTHON_SEARCH_DIRS[*]} and PATH)." >&2
      exit 1
    fi
    "$python" -m venv .venv
  fi
  if ! is_supported_python .venv/bin/python; then
    echo ".venv is not Python 3.11 or 3.12. Delete .venv and re-run." >&2
    exit 1
  fi
  .venv/bin/pip install --quiet --disable-pip-version-check --timeout 120 --retries 5 \
    -r backend/requirements.txt -r agent/requirements.txt
  local example
  for example in local/*.env.example; do
    if [ ! -f "${example%.example}" ]; then
      cp "$example" "${example%.example}"
      chmod 600 "${example%.example}"
    fi
  done
}

env_value() {
  sed -n "s/^$2=//p" "$1" | head -n 1
}

pid_file() {
  echo "state/$1/$2.pid"
}

is_running() {
  local file pid
  file="$(pid_file "$1" "$2")"
  [ -f "$file" ] || return 1
  pid="$(cat "$file")"
  ps -p "$pid" -o command= 2>/dev/null | grep -q "$3"
}

stop_process() {
  local file pid
  file="$(pid_file "$1" "$2")"
  if is_running "$1" "$2" "$3"; then
    pid="$(cat "$file")"
    kill "$pid"
    while kill -0 "$pid" 2>/dev/null; do sleep 0.2; done
    echo "stopped $1"
  fi
  rm -f "$file"
}

start_backend() {
  mkdir -p state/backend
  if is_running backend backend uvicorn; then
    echo "backend is already running" >&2
    exit 1
  fi
  (
    set -a
    . local/backend.env
    set +a
    exec .venv/bin/python -m uvicorn app.main:create_app --factory \
      --app-dir backend --host 127.0.0.1 --port 8000
  ) > state/backend/backend.log 2>&1 &
  echo $! > "$(pid_file backend backend)"
  local attempt
  for attempt in $(seq 1 60); do
    if curl -fsS "$BACKEND_URL/healthz" > /dev/null 2>&1; then
      return 0
    fi
    sleep 0.5
  done
  echo "backend did not become ready, see state/backend/backend.log" >&2
  exit 1
}

start_agent() {
  local name="$1" node_env
  case "$name" in
    local-[123]) node_env="local/node-${name#local-}.env" ;;
    *) echo "unknown agent '$name', expected local-1, local-2 or local-3" >&2; exit 1 ;;
  esac
  mkdir -p "state/$name"
  if is_running "$name" agent agent.agent; then
    echo "$name is already running" >&2
    exit 1
  fi
  AGENT_TOKEN="$(env_value local/backend.env AGENT_TOKEN)" \
    nohup .venv/bin/python -m agent.agent --env-file "$node_env" \
    > "state/$name/agent.log" 2>&1 &
  echo $! > "$(pid_file "$name" agent)"
  echo "started $name"
}

stop_agent() {
  stop_process "$1" agent agent.agent
}

remove_app_containers() {
  local name container existing
  for name in "${AGENT_NAMES[@]}"; do
    container="$(env_value "local/node-${name#local-}.env" APP_CONTAINER)"
    existing="$(docker ps -aq --filter "name=^${container}\$")"
    if [ -n "$existing" ]; then
      docker rm -f "$container" > /dev/null
      echo "removed container $container"
    fi
  done
}

stop_all() {
  local name
  for name in "${AGENT_NAMES[@]}"; do
    stop_agent "$name"
  done
  stop_process backend backend uvicorn
  remove_app_containers
}

run_all() {
  setup
  trap stop_all EXIT
  trap 'exit 130' INT TERM
  start_backend
  local name
  for name in "${AGENT_NAMES[@]}"; do
    start_agent "$name"
  done
  echo
  echo "Dashboard: $BACKEND_URL"
  echo "Login:     $(env_value local/backend.env ADMIN_USER) / $(env_value local/backend.env ADMIN_PASSWORD)"
  echo "Logs:      state/<name>/agent.log, state/backend/backend.log"
  echo "Ctrl+C stops everything."
  wait "$(cat "$(pid_file backend backend)")"
}

case "${1:-}" in
  "") run_all ;;
  start) start_agent "${2:?usage: run_local.sh start local-N}" ;;
  stop) stop_agent "${2:?usage: run_local.sh stop local-N}" ;;
  *) echo "usage: run_local.sh [start|stop local-N]" >&2; exit 1 ;;
esac
