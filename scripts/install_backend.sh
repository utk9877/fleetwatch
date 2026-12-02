#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALL_DIR=/opt/fleetwatch/backend
ENV_FILE=/etc/fleetwatch/backend.env
SWAPFILE=/swapfile

usage() {
  echo "usage: sudo install_backend.sh [--discord-webhook URL] [--agent-token T] [--admin-password P]" >&2
  exit 1
}

webhook_flag=""
token_flag=""
password_flag=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --discord-webhook) webhook_flag="${2:?--discord-webhook needs a value}"; shift 2 ;;
    --agent-token) token_flag="${2:?--agent-token needs a value}"; shift 2 ;;
    --admin-password) password_flag="${2:?--admin-password needs a value}"; shift 2 ;;
    *) usage ;;
  esac
done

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

env_value() {
  if [ -f "$1" ]; then
    sed -n "s/^$2=//p" "$1" | head -n 1
  fi
}

value_for() {
  local flag="$1" key="$2" existing
  if [ -n "$flag" ]; then
    echo "$flag"
    return 0
  fi
  existing="$(env_value "$ENV_FILE" "$key")"
  if [ -n "$existing" ]; then
    echo "$existing"
    return 0
  fi
  openssl rand -hex 16
}

write_env_file() {
  local token="$1" password="$2" webhook="$3" admin_user tmp
  admin_user="$(env_value "$ENV_FILE" ADMIN_USER)"
  install -d -m 755 /etc/fleetwatch
  tmp="$(mktemp /etc/fleetwatch/backend.env.XXXXXX)"
  chmod 600 "$tmp"
  {
    echo "AGENT_TOKEN=$token"
    echo "ADMIN_USER=${admin_user:-admin}"
    echo "ADMIN_PASSWORD=$password"
    echo "DISCORD_WEBHOOK_URL=$webhook"
  } > "$tmp"
  mv "$tmp" "$ENV_FILE"
}

install_code() {
  install -d -m 755 /opt/fleetwatch "$INSTALL_DIR"
  rm -rf "${INSTALL_DIR:?}/app"
  tar -C "$ROOT/backend" --exclude=__pycache__ -cf - app | tar -C "$INSTALL_DIR" -xf -
  install -m 644 "$ROOT/backend/requirements.txt" "$INSTALL_DIR/requirements.txt"
  if [ ! -x "$INSTALL_DIR/.venv/bin/python" ]; then
    python3 -m venv "$INSTALL_DIR/.venv"
  fi
  "$INSTALL_DIR/.venv/bin/pip" install --quiet --disable-pip-version-check -r "$INSTALL_DIR/requirements.txt"
}

public_ip() {
  local token ip
  if token="$(curl -fsS --max-time 2 -X PUT http://169.254.169.254/latest/api/token \
    -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')" \
    && ip="$(curl -fsS --max-time 2 -H "X-aws-ec2-metadata-token: $token" \
      http://169.254.169.254/latest/meta-data/public-ipv4)"; then
    echo "$ip"
    return 0
  fi
  curl -fsS --max-time 5 ifconfig.me
}

ensure_swap
apt-get update -qq
apt-get install -y -qq python3-venv openssl curl > /dev/null

agent_token="$(value_for "$token_flag" AGENT_TOKEN)"
admin_password="$(value_for "$password_flag" ADMIN_PASSWORD)"
if [ -n "$webhook_flag" ]; then
  webhook="$webhook_flag"
else
  webhook="$(env_value "$ENV_FILE" DISCORD_WEBHOOK_URL)"
fi
write_env_file "$agent_token" "$admin_password" "$webhook"

install_code
install -m 644 "$ROOT/deploy/fleetwatch-backend.service" /etc/systemd/system/fleetwatch-backend.service
systemctl daemon-reload
systemctl enable fleetwatch-backend.service
systemctl restart fleetwatch-backend.service

if ! ip="$(public_ip)"; then
  echo "could not determine the public IP, replace <server-ip> below" >&2
  ip="<server-ip>"
fi
echo
echo "Dashboard:   http://$ip:8000"
echo "Login:       $(env_value "$ENV_FILE" ADMIN_USER) / $admin_password"
echo "AGENT_TOKEN: $agent_token"
echo "Open TCP 8000 in the instance's security group."
