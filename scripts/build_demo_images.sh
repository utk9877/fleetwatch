#!/usr/bin/env bash
set -euo pipefail

if [ $# -ne 1 ]; then
  echo "usage: $0 <dockerhub_user | registry_prefix>" >&2
  exit 1
fi

case "$1" in
  */* | *.* | *:*) PREFIX="$1" ;;
  *) PREFIX="docker.io/$1" ;;
esac

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$PREFIX/fleetwatch-demo"

docker buildx create --name fleetwatch --driver docker-container --driver-opt network=host --use || docker buildx use fleetwatch

build_and_push() {
  local tag="$1" broken="$2"
  docker buildx build --platform linux/amd64,linux/arm64 \
    --build-arg "VERSION=$tag" --build-arg "BROKEN=$broken" \
    --tag "$REPO:$tag" --push "$ROOT/demo-app"
  echo "pushed $REPO:$tag"
}

build_and_push v1 0
build_and_push v2 0
build_and_push v3 1
