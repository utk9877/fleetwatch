#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALL_DIR=/opt/fleetwatch/agent
ENV_FILE=/etc/fleetwatch/agent.env
SWAPFILE=/swapfile
APP_CONTAINER=fleetwatch-app
APP_PORT=8080

usage() {
  echo "usage: sudo install_agent.sh --url URL --token T --name NAME --image docker.io/<user>/fleetwatch-demo [--initial-tag v1]" >&2
  exit 1
}

url=""
token=""
name=""
image=""
initial_tag="v1"
while [ "$#" -gt 0 ]; do
  case "$1" in
    --url) url="${2:?--url needs a value}"; shift 2 ;;
    --token) token="${2:?--token needs a value}"; shift 2 ;;
    --name) name="${2:?--name needs a value}"; shift 2 ;;
    --image) image="${2:?--image needs a value}"; shift 2 ;;
    --initial-tag) initial_tag="${2:?--initial-tag needs a value}"; shift 2 ;;
    *) usage ;;
  esac
done

for required in url token name image; do
  if [ -z "${!required}" ]; then
    echo "missing required flag --$required" >&2
    usage
  fi
done

if ! [[ "$initial_tag" =~ ^[A-Za-z0-9._-]{1,64}$ ]]; then
  echo "invalid --initial-tag '$initial_tag'" >&2
  exit 1
fi

if [ "$(id -u)" -ne 0 ]; then
  echo "run this script with sudo" >&2
  exit 1
fi

ensure_swap() {
  if [ -n "$(swapon --show --noheadings)" ]; then
    return 0
  fi
  fallocate -l 1G "$SWAPFILE"
  chmod 600 "$SWAPFILE"
  mkswap "$SWAPFILE" > /dev/null
  swapon "$SWAPFILE"
  if ! grep -qs "^$SWAPFILE " /etc/fstab; then
    echo "$SWAPFILE none swap sw 0 0" >> /etc/fstab
  fi
}

write_env_file() {
  local tmp
  install -d -m 755 /etc/fleetwatch
  tmp="$(mktemp /etc/fleetwatch/agent.env.XXXXXX)"
  chmod 600 "$tmp"
  {
    echo "FLEETWATCH_URL=$url"
    echo "AGENT_TOKEN=$token"
    echo "NODE_NAME=$name"
    echo "CLOUD=aws"
    echo "APP_IMAGE=$image"
    echo "APP_CONTAINER=$APP_CONTAINER"
    echo "APP_PORT=$APP_PORT"
    echo "STATE_DIR=/var/lib/fleetwatch-agent"
  } > "$tmp"
  mv "$tmp" "$ENV_FILE"
}

install_code() {
  install -d -m 755 /opt/fleetwatch "$INSTALL_DIR"
  install -m 644 "$ROOT/agent/__init__.py" "$ROOT/agent/agent.py" "$ROOT/agent/deploy.py" \
    "$ROOT/agent/requirements.txt" "$INSTALL_DIR/"
  if [ ! -x "$INSTALL_DIR/.venv/bin/python" ]; then
    python3 -m venv "$INSTALL_DIR/.venv"
  fi
  "$INSTALL_DIR/.venv/bin/pip" install --quiet --disable-pip-version-check -r "$INSTALL_DIR/requirements.txt"
}

start_initial_container() {
  if [ -z "$(docker ps -aq --filter "name=^${APP_CONTAINER}\$")" ]; then
    docker run -d --name "$APP_CONTAINER" --restart unless-stopped \
      -p "127.0.0.1:$APP_PORT:8080" "$image:$initial_tag" > /dev/null
  fi
}

ensure_swap
apt-get update -qq
apt-get install -y -qq docker.io python3-venv curl > /dev/null
systemctl enable --now docker

write_env_file
install_code
start_initial_container

install -m 644 "$ROOT/deploy/fleetwatch-agent.service" /etc/systemd/system/fleetwatch-agent.service
systemctl daemon-reload
systemctl enable fleetwatch-agent.service
systemctl restart fleetwatch-agent.service

echo
echo "Agent '$name' installed. Watch its logs with:"
echo "  sudo journalctl -u fleetwatch-agent -f"
