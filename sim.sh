#!/bin/sh
# Select the simulation adapter by Docker server architecture, not host OS.
set -eu
cd "$(dirname "$0")"
arch=$(docker info --format '{{.Architecture}}')
if [ "$#" -eq 0 ]; then
    set -- up -d --build --wait ui
fi
case "$arch" in
    arm64|aarch64) set -- -f compose.sim.arm64.yaml "$@" ;;
esac
exec docker compose -f docker-compose.yml -f compose.sim.yaml "$@"
