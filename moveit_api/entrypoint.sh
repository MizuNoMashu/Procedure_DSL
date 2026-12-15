#!/usr/bin/env bash
set -Eeuo pipefail

# ROS setup scripts reference optional variables while they are being sourced.
set +u
source /opt/ros/humble/setup.bash
source /franka_ros2_ws/install/setup.bash
set -u

FRANKA_ROBOT_IP="${FRANKA_ROBOT_IP:-172.16.0.2}"
USE_FAKE_HARDWARE="${USE_FAKE_HARDWARE:-true}"
LOAD_GRIPPER="${LOAD_GRIPPER:-true}"
MOVEIT_DRIVER_LAZY="${MOVEIT_DRIVER_LAZY:-false}"
if [[ "${USE_FAKE_HARDWARE}" != true && "${USE_FAKE_HARDWARE}" != false ]]; then
    echo 'USE_FAKE_HARDWARE deve essere true o false' >&2
    exit 1
fi
if [[ "${MOVEIT_DRIVER_LAZY}" != true && "${MOVEIT_DRIVER_LAZY}" != false ]]; then
    echo 'MOVEIT_DRIVER_LAZY deve essere true o false' >&2
    exit 1
fi
if [[ "${USE_FAKE_HARDWARE}" == false && ( "${MOVEIT_EXECUTOR:-cobot}" == cobot || -n "${ROBOT_STATE_URL:-}" ) ]]; then
    echo 'Usare USE_FAKE_HARDWARE=true con esecutore cobot o simulatore esterno: una sola connessione FCI.' >&2
    exit 1
fi
launch_args=("use_rviz:=${MOVEIT_RVIZ:-false}")
if [[ -n "${MOVEIT_NS:-}" ]]; then
    launch_args=("namespace:=${MOVEIT_NS}" "${launch_args[@]}")
fi

shutdown() {
    echo "Arresto MoveIt API..."

    if [[ -n "${API_PID:-}" ]]; then
        kill -TERM "${API_PID}" 2>/dev/null || true
    fi

    if [[ -n "${MOVEIT_PID:-}" ]]; then
        kill -TERM "${MOVEIT_PID}" 2>/dev/null || true
    fi

    wait 2>/dev/null || true
}

trap shutdown SIGINT SIGTERM EXIT

MOVEIT_PID=""
if [[ "${MOVEIT_DRIVER_LAZY}" == "true" ]]; then
    if [[ "${MOVEIT_EXECUTOR:-cobot}" != "ros" || "${USE_FAKE_HARDWARE}" != "false" ]]; then
        echo 'MOVEIT_DRIVER_LAZY richiede MOVEIT_EXECUTOR=ros e USE_FAKE_HARDWARE=false.' >&2
        exit 1
    fi
    echo "MoveIt ROS hardware verrà avviato solo durante un task plan/execute"
elif [[ "${USE_FAKE_HARDWARE}" == "true" ]]; then
    echo "Avvio MoveIt con fake hardware"

    ros2 launch franka_fr3_moveit_config moveit.launch.py \
        robot_ip:=dont-care \
        "${launch_args[@]}" \
        use_fake_hardware:=true \
        load_gripper:="${LOAD_GRIPPER}" &
    MOVEIT_PID=$!

else
    if [[ -z "${FRANKA_ROBOT_IP}" ]]; then
        echo "FRANKA_ROBOT_IP non configurato"
        exit 1
    fi

    echo "Avvio MoveIt con Franka reale: ${FRANKA_ROBOT_IP}"

    ros2 launch franka_fr3_moveit_config moveit.launch.py \
        robot_ip:="${FRANKA_ROBOT_IP}" \
        "${launch_args[@]}" \
        use_fake_hardware:=false \
        load_gripper:="${LOAD_GRIPPER}" &
    MOVEIT_PID=$!
fi

python3 /app/app.py &
API_PID=$!

if [[ -n "${MOVEIT_PID:-}" ]]; then
    wait -n "${MOVEIT_PID}" "${API_PID}"
else
    wait "${API_PID}"
fi

echo "Uno dei processi principali si è arrestato."
exit 1
