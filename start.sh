#!/bin/sh
set -eu
cd "$(dirname "$0")"

if [ "$#" -ne 1 ] || { [ "$1" != sim ] && [ "$1" != real ]; }; then
    echo 'Uso: ./start.sh sim | ./start.sh real' >&2
    exit 2
fi

# Both modes share the dashboard, MoveIt container name and Cobot port.
# Never replace a running stack with one targeting a different device.
active=$(docker ps --format '{{.Names}}')
if [ "$1" = sim ]; then
    if printf '%s\n' "$active" | grep -qx procedure-cobot; then
        echo 'Cobot reale attivo. Arresta lo stack reale prima di avviare il simulatore.' >&2
        exit 1
    fi
    exec ./sim.sh
fi

case "$(docker info --format '{{.Architecture}}')" in
    amd64|x86_64) ;;
    *) echo 'Il driver FCI reale richiede il server Docker Linux x86-64.' >&2; exit 1 ;;
esac
if printf '%s\n' "$active" | grep -qx procedure-cobot-sim; then
    echo 'Simulatore attivo. Esegui ./sim.sh stop prima di avviare il robot reale.' >&2
    exit 1
fi

exec docker compose -f docker-compose.yml -f compose.ros.yaml \
    up -d --build --wait --no-deps ui cobot moveit
