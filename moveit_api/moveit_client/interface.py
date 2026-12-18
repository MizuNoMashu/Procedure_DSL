"""
Client rclpy verso le action/service pubbliche esposte dal nodo move_group.

Non usa moveit_py: franka_fr3_moveit_config costruisce la propria
configurazione MoveIt "a mano" (yaml sparsi passati al nodo move_group),
non tramite MoveItConfigsBuilder, quindi caricare moveit_py in-process
richiederebbe duplicare quella configurazione in un altro formato. Qui
invece si parla con il move_group già avviato da entrypoint.sh, esattamente
come fa MoveGroupInterface in C++ (stesse action/service ROS 2 standard).

plan_cartesian usa il servizio compute_cartesian_path (moveit_msgs/GetCartesianPath):
il percorso articolare non temporizzato viene parametrizzato in Python
(cartesian_path.py) perché l'immagine non include i binding MoveIt.

Le richieste plan-* non muovono il robot. In modalità ros l'azione separata
ExecuteTrajectory può eseguire l'ultimo piano su richiesta esplicita.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Optional

from rclpy.action import ActionClient
from rclpy.node import Node

from builtin_interfaces.msg import Duration
from geometry_msgs.msg import Point, Pose, PoseStamped, Quaternion
from moveit_msgs.action import ExecuteTrajectory, MoveGroup
from moveit_msgs.msg import (
    BoundingVolume,
    CollisionObject,
    Constraints,
    JointConstraint,
    MoveItErrorCodes,
    OrientationConstraint,
    PositionConstraint,
    RobotState,
    RobotTrajectory,
)
from moveit_msgs.srv import GetCartesianPath, GetPositionFK
from rcl_interfaces.srv import GetParameters
from sensor_msgs.msg import JointState
from shape_msgs.msg import SolidPrimitive
from std_msgs.msg import Header
from trajectory_msgs.msg import JointTrajectory, JointTrajectoryPoint

from .srdf import SrdfInfo, parse_srdf
import cartesian_path
from fr3_limits import (
    FR3_JOINT_NAMES, acceleration_limits_status, acceleration_param_names,
)
from workspace import ExecutionPolicy, snapshot, table_box

logger = logging.getLogger("moveit-api.interface")

# Costanti moveit_msgs/MoveItErrorCodes più comuni, per messaggi d'errore leggibili.
_ERROR_CODE_NAMES = {
    1: "SUCCESS",
    99999: "FAILURE",
    -1: "PLANNING_FAILED",
    -2: "INVALID_MOTION_PLAN",
    -3: "MOTION_PLAN_INVALIDATED_BY_ENVIRONMENT_CHANGE",
    -4: "CONTROL_FAILED",
    -5: "UNABLE_TO_AQUIRE_SENSOR_DATA",
    -6: "TIMED_OUT",
    -7: "PREEMPTED",
    -10: "START_STATE_IN_COLLISION",
    -11: "START_STATE_VIOLATES_PATH_CONSTRAINTS",
    -12: "GOAL_IN_COLLISION",
    -13: "GOAL_VIOLATES_PATH_CONSTRAINTS",
    -14: "GOAL_CONSTRAINTS_VIOLATED",
    -15: "INVALID_GROUP_NAME",
    -16: "INVALID_GOAL_CONSTRAINTS",
    -17: "INVALID_ROBOT_STATE",
    -18: "INVALID_LINK_NAME",
    -19: "INVALID_OBJECT_NAME",
}


def error_code_name(val: int) -> str:
    return _ERROR_CODE_NAMES.get(val, f"UNKNOWN({val})")


def euler_to_quaternion(roll: float, pitch: float, yaw: float) -> Quaternion:
    """Convenzione standard REP-103 (roll=X, pitch=Y, yaw=Z, fixed-frame ZYX)."""
    cr, sr = math.cos(roll * 0.5), math.sin(roll * 0.5)
    cp, sp = math.cos(pitch * 0.5), math.sin(pitch * 0.5)
    cy, sy = math.cos(yaw * 0.5), math.sin(yaw * 0.5)

    return Quaternion(
        x=sr * cp * cy - cr * sp * sy,
        y=cr * sp * cy + sr * cp * sy,
        z=cr * cp * sy - sr * sp * cy,
        w=cr * cp * cy + sr * sp * sy,
    )


class PlanningBusyError(RuntimeError):
    pass


class MoveItNotReadyError(RuntimeError):
    pass


@dataclass
class TrajectoryPoint:
    positions: list[float]
    velocities: list[float]
    accelerations: list[float]
    time_from_start: float


@dataclass
class PlanResult:
    success: bool
    error_code: int
    error_name: str
    planning_time: Optional[float] = None
    joint_names: list[str] = field(default_factory=list)
    points: list[TrajectoryPoint] = field(default_factory=list)
    plan_id: Optional[str] = None
    error: Optional[str] = None


@dataclass
class CartesianPlanResult(PlanResult):
    fraction: float = 0.0
    max_joint_jump: float = 0.0
    path_length_m: Optional[float] = None
    warnings: list[str] = field(default_factory=list)


class MoveItInterface:
    """
    Singolo punto di accesso a MoveIt per l'app Flask.

    - discover(): legge l'SRDF dal nodo move_group e ricava group/eef di default.
    - plan_joint / plan_named / plan_pose: sincroni, bloccano il thread Flask
      chiamante finché move_group non ha finito di pianificare (plan_only=True,
      nessuna esecuzione), serializzati con un lock non bloccante (una
      pianificazione alla volta). Il risultato include la traiettoria calcolata.
    """

    _ACCEL_RETRY_SEC = 5.0
    _CARTESIAN_TIMEOUT_SEC = 30.0

    def __init__(
        self,
        node: Node,
        namespace: str = "",
        default_group_override: Optional[str] = None,
        default_eef_link_override: Optional[str] = None,
        service_timeout_sec: float = 5.0,
    ) -> None:
        self._node = node
        self._ns = namespace.rstrip("/")
        self._default_group_override = default_group_override
        self._default_eef_link_override = default_eef_link_override
        self._service_timeout_sec = service_timeout_sec
        self._sim_bounds = {}
        if os.getenv('MOVEIT_SIM_ADAPTER') == 'true':
            with open('/app/controller_limits.json') as handle:
                limits = json.load(handle)
            self._sim_bounds = {f'fr3_joint{i}': pair for i, pair in
                                enumerate(zip(limits['lower'], limits['upper']), 1)}

        self._srdf: Optional[SrdfInfo] = None
        self._discovery_error: Optional[str] = None
        self._discovery_lock = threading.Lock()

        self._planning_lock = threading.Lock()
        self.policy = ExecutionPolicy(os.getenv('MOVEIT_EXECUTOR', 'cobot'), bool(os.getenv('ROBOT_STATE_URL')),
                                      float(os.getenv('MOVEIT_PLAN_TTL', '60')))
        self._execute_client = ActionClient(node, ExecuteTrajectory, f'{self._ns}/execute_trajectory') if self.policy.mode == 'ros' else None
        self._current_goal_handle = None
        self._cancel_requested = threading.Event()
        self._current_operation: Optional[str] = None

        self._joint_state_lock = threading.Lock()
        self._latest_joint_state: Optional[JointState] = None

        self._accel_lock = threading.Lock()
        self._accel_status: Optional[dict[str, Any]] = None
        self._accel_thread: Optional[threading.Thread] = None
        self._accel_next_try = 0.0

        self._move_action_client = ActionClient(
            node, MoveGroup, f"{self._ns}/move_action"
        )
        self._fk_client = node.create_client(
            GetPositionFK, f"{self._ns}/compute_fk"
        )
        self._cartesian_client = node.create_client(
            GetCartesianPath, f"{self._ns}/compute_cartesian_path"
        )
        self._get_params_client = node.create_client(
            GetParameters, f"{self._ns}/move_group/get_parameters"
        )

        node.create_subscription(
            JointState, f"{self._ns}/joint_states", self._on_joint_state, 10
        )

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    @property
    def is_ready(self) -> bool:
        return self._srdf is not None

    @property
    def discovery_error(self) -> Optional[str]:
        return self._discovery_error

    def start_discovery_loop(self, retry_period_sec: float = 3.0) -> None:
        def _loop():
            while True:
                if self.discover():
                    return
                time.sleep(retry_period_sec)

        threading.Thread(target=_loop, name="moveit-discovery", daemon=True).start()

    def discover(self) -> bool:
        with self._discovery_lock:
            if self._srdf is not None:
                return True
            try:
                xml_text = self._fetch_srdf_param()
                self._srdf = parse_srdf(xml_text)
                self._discovery_error = None
                logger.info(
                    "SRDF scoperto: groups=%s default_group=%s default_eef_link=%s",
                    list(self._srdf.groups.keys()),
                    self._srdf.default_group(),
                    self._srdf.default_eef_link(self._srdf.default_group()),
                )
                return True
            except Exception as exc:  # noqa: BLE001
                self._discovery_error = str(exc)
                logger.warning("Discovery SRDF fallita, riprovo: %s", exc)
                return False

    def _fetch_srdf_param(self) -> str:
        if not self._get_params_client.wait_for_service(timeout_sec=self._service_timeout_sec):
            raise MoveItNotReadyError(
                f"servizio {self._ns}/move_group/get_parameters non disponibile"
            )

        request = GetParameters.Request(names=["robot_description_semantic"])
        response = self._call_service_sync(self._get_params_client, request)

        if not response.values:
            raise MoveItNotReadyError("parametro robot_description_semantic vuoto")

        value = response.values[0]
        # PARAMETER_STRING = 4, ma leggiamo direttamente il campo per non
        # dipendere da un import aggiuntivo di rcl_interfaces.msg.ParameterType.
        if not value.string_value:
            raise MoveItNotReadyError(
                "robot_description_semantic non è una stringa non vuota"
            )
        return value.string_value

    # ------------------------------------------------------------------
    # Introspection helpers usati dalle route
    # ------------------------------------------------------------------

    def groups_info(self) -> dict[str, Any]:
        if self._srdf is None:
            raise MoveItNotReadyError("SRDF non ancora disponibile")
        srdf = self._srdf
        return {
            "groups": {
                name: {
                    "joint_names": g.joint_names,
                    "base_link": g.base_link,
                    "tip_link": g.tip_link,
                }
                for name, g in srdf.groups.items()
            },
            "group_states": srdf.group_states,
            "end_effectors": [
                {
                    "name": ee.name,
                    "parent_link": ee.parent_link,
                    "parent_group": ee.parent_group,
                    "group": ee.group,
                }
                for ee in srdf.end_effectors
            ],
            "default_group": self.default_group(),
            "default_eef_link": self.default_eef_link(),
        }

    def default_group(self) -> Optional[str]:
        if self._default_group_override:
            return self._default_group_override
        if self._srdf is None:
            return None
        return self._srdf.default_group()

    def default_eef_link(self, group_name: Optional[str] = None) -> Optional[str]:
        if self._default_eef_link_override:
            return self._default_eef_link_override
        if self._srdf is None:
            return None
        return self._srdf.default_eef_link(group_name or self.default_group())

    @property
    def is_busy(self) -> bool:
        return self._planning_lock.locked()

    def action_servers_ready(self, timeout_sec: float = 0.1) -> bool:
        if not self._move_action_client.wait_for_server(timeout_sec=timeout_sec):
            return False
        return (
            self._execute_client is None
            or self._execute_client.wait_for_server(timeout_sec=timeout_sec)
        )

    def status_dict(self) -> dict[str, Any]:
        return {
            "ready": self.is_ready,
            "busy": self.is_busy,
            "current_operation": self._current_operation,
            "discovery_error": self._discovery_error,
            "acceleration_limits": self.acceleration_limits(),
            'mode': self.policy.mode,
            'target': ('simulator' if os.getenv('ROBOT_STATE_URL') else 'cobot') if self.policy.mode == 'cobot' else (
                'disabled' if self.policy.mode == 'none' else ('ROS fake' if os.getenv('USE_FAKE_HARDWARE', 'true') == 'true' else 'ROS hardware')),
        }

    def acceleration_limits(self) -> dict[str, Any]:
        """
        Limiti di accelerazione noti a move_group: {defined, missing_joints, message}.

        Non blocca mai: la lettura dei parametri avviene in un thread, al più ogni
        _ACCEL_RETRY_SEC; finché non riesce (o se move_group non risponde) defined
        è None. Dopo la prima lettura riuscita il risultato resta in cache.
        """
        with self._accel_lock:
            if self._accel_status is not None:
                return self._accel_status
            if self._accel_thread is None or not self._accel_thread.is_alive():
                if time.monotonic() >= self._accel_next_try:
                    self._accel_thread = threading.Thread(
                        target=self._refresh_acceleration_limits,
                        name="moveit-accel-limits", daemon=True,
                    )
                    self._accel_thread.start()
        return {"defined": None, "missing_joints": [], "message": None}

    def _refresh_acceleration_limits(self) -> None:
        try:
            joints = FR3_JOINT_NAMES
            if self._srdf is not None:
                group = self._srdf.groups.get(self.default_group())
                joints = tuple(group.joint_names) if group and group.joint_names else joints
            values = self._read_move_group_params(acceleration_param_names(joints))
            status = acceleration_limits_status(values, joints)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Lettura limiti di accelerazione non riuscita: %s", exc)
            with self._accel_lock:
                self._accel_next_try = time.monotonic() + self._ACCEL_RETRY_SEC
            return
        with self._accel_lock:
            self._accel_status = status
        if status["defined"] is False:
            logger.warning(status["message"])

    def _read_move_group_params(self, names: list[str]) -> dict[str, Any]:
        """Valori dei parametri di move_group (None se non impostati)."""
        if not self._get_params_client.wait_for_service(timeout_sec=1.0):
            raise MoveItNotReadyError("move_group/get_parameters non disponibile")
        response = self._call_service_sync(
            self._get_params_client, GetParameters.Request(names=names), timeout_sec=2.0
        )
        if len(response.values) != len(names):
            raise RuntimeError("risposta get_parameters incompleta")
        # ParameterType: 1 bool, 2 integer, 3 double (altri tipi/non impostato -> None)
        fields = {1: "bool_value", 2: "integer_value", 3: "double_value"}
        return {
            name: getattr(value, fields[value.type]) if value.type in fields else None
            for name, value in zip(names, response.values)
        }

    def _external_state(self):
        """Stato articolare del robot simulato (ROBOT_STATE_URL), se configurato.

        Con il simulatore cobot-sim il robot "vero" è lui, non il fake hardware di
        questo container: lo stato di partenza della pianificazione si legge da lì.
        """
        url = os.getenv("ROBOT_STATE_URL")
        bounds = os.getenv('SIM_TABLE_BOUNDS', '0.15,1.0,-0.8,0.8,0.05')
        if not url:
            z = os.getenv('MOVEIT_TABLE_Z')
            return None, table_box(float(z), bounds) if z else None
        try:
            with urllib.request.urlopen(url, timeout=1.5) as response:
                data = json.load(response)
            joints, z = snapshot(data)
            return joints, table_box(z, data['table_bounds'])
        except Exception as exc:
            raise MoveItNotReadyError(f'Stato simulatore non disponibile: {exc}') from exc

    def latest_joint_state(self) -> Optional[dict[str, Any]]:
        external, _ = self._external_state()
        if external is not None:
            return {
                "name": list(external.keys()),
                "position": list(external.values()),
                "velocity": [0.0] * len(external),
            }
        with self._joint_state_lock:
            js = self._latest_joint_state
        if js is None:
            return None
        return {
            "name": list(js.name),
            "position": list(js.position),
            "velocity": list(js.velocity),
        }

    def _on_joint_state(self, msg: JointState) -> None:
        with self._joint_state_lock:
            self._latest_joint_state = msg

    # ------------------------------------------------------------------
    # Planning primitives
    # ------------------------------------------------------------------

    def plan_joint(
        self,
        joint_positions: dict[str, float],
        group: Optional[str] = None,
        speed_factor: float = 0.2,
        tolerance: float = 0.001,
        planning_time: float = 5.0,
        start_joint_positions: Optional[dict[str, float]] = None,
    ) -> PlanResult:
        group = group or self.default_group()
        if not group:
            raise MoveItNotReadyError("nessun planning group disponibile/configurato")

        constraints = Constraints()
        for joint_name, position in joint_positions.items():
            # MoveIt can otherwise silently clamp a goal to the URDF boundary.
            if joint_name in self._sim_bounds:
                lower, upper = self._sim_bounds[joint_name]
                if not lower <= position <= upper:
                    raise ValueError(f'{joint_name}: target {position} rad fuori da [{lower}, {upper}] rad')
            constraints.joint_constraints.append(
                JointConstraint(
                    joint_name=joint_name,
                    position=float(position),
                    tolerance_above=tolerance,
                    tolerance_below=tolerance,
                    weight=1.0,
                )
            )

        return self._plan(
            group=group,
            goal_constraints=[constraints],
            speed_factor=speed_factor,
            planning_time=planning_time,
            operation_name="plan_joint",
            start_joint_positions=start_joint_positions,
        )

    def plan_named(
        self,
        state_name: str,
        group: Optional[str] = None,
        speed_factor: float = 0.2,
        planning_time: float = 5.0,
        start_joint_positions: Optional[dict[str, float]] = None,
    ) -> PlanResult:
        group = group or self.default_group()
        if not group:
            raise MoveItNotReadyError("nessun planning group disponibile/configurato")
        if self._srdf is None:
            raise MoveItNotReadyError("SRDF non ancora disponibile")

        states_for_group = self._srdf.group_states.get(group, {})
        joint_positions = states_for_group.get(state_name)
        if joint_positions is None:
            known = sorted(states_for_group.keys())
            raise ValueError(
                f"stato '{state_name}' non trovato per il gruppo '{group}'. "
                f"Stati noti: {known}"
            )

        return self.plan_joint(
            joint_positions,
            group=group,
            speed_factor=speed_factor,
            planning_time=planning_time,
            start_joint_positions=start_joint_positions,
        )

    def plan_pose(
        self,
        position: dict[str, float],
        orientation: Optional[dict[str, float]] = None,
        rpy: Optional[list[float]] = None,
        group: Optional[str] = None,
        link_name: Optional[str] = None,
        frame_id: Optional[str] = None,
        speed_factor: float = 0.2,
        tolerance_position: float = 0.01,
        tolerance_orientation: float = 0.02,
        planning_time: float = 5.0,
        start_joint_positions: Optional[dict[str, float]] = None,
    ) -> PlanResult:
        group = group or self.default_group()
        if not group:
            raise MoveItNotReadyError("nessun planning group disponibile/configurato")

        link_name = link_name or self.default_eef_link(group)
        if not link_name:
            raise ValueError(
                "impossibile determinare il link end-effector: nessun <end_effector> "
                "trovato nell'SRDF. Specificare esplicitamente 'link_name' nella richiesta "
                "oppure impostare MOVEIT_EEF_LINK."
            )

        if orientation is not None:
            quat = Quaternion(
                x=float(orientation["x"]),
                y=float(orientation["y"]),
                z=float(orientation["z"]),
                w=float(orientation["w"]),
            )
        elif rpy is not None:
            quat = euler_to_quaternion(float(rpy[0]), float(rpy[1]), float(rpy[2]))
        else:
            raise ValueError("specificare 'orientation' (quaternione) oppure 'rpy'")

        planning_frame = frame_id or (self._srdf.groups[group].base_link if self._srdf and group in self._srdf.groups else None) or "world"

        pose = Pose(
            position=Point(x=float(position["x"]), y=float(position["y"]), z=float(position["z"])),
            orientation=quat,
        )
        header = Header(frame_id=planning_frame)

        constraints = Constraints()

        position_constraint = PositionConstraint(
            header=header,
            link_name=link_name,
            weight=1.0,
        )
        position_constraint.constraint_region = BoundingVolume(
            primitives=[SolidPrimitive(type=SolidPrimitive.SPHERE, dimensions=[tolerance_position])],
            primitive_poses=[pose],
        )
        constraints.position_constraints.append(position_constraint)

        orientation_constraint = OrientationConstraint(
            header=header,
            link_name=link_name,
            orientation=quat,
            absolute_x_axis_tolerance=tolerance_orientation,
            absolute_y_axis_tolerance=tolerance_orientation,
            absolute_z_axis_tolerance=tolerance_orientation,
            weight=1.0,
        )
        constraints.orientation_constraints.append(orientation_constraint)

        return self._plan(
            group=group,
            goal_constraints=[constraints],
            speed_factor=speed_factor,
            planning_time=planning_time,
            operation_name="plan_pose",
            start_joint_positions=start_joint_positions,
        )

    def plan_cartesian(
        self,
        waypoints: list[dict],
        group: Optional[str] = None,
        link_name: Optional[str] = None,
        frame_id: Optional[str] = None,
        speed_factor: float = 0.2,
        max_step: float = 0.005,
        jump_threshold: float = 1.0,
        avoid_collisions: bool = True,
        min_fraction: float = 1.0,
        start_joint_positions: Optional[dict[str, float]] = None,
    ) -> CartesianPlanResult:
        """
        Percorso rettilineo del TCP attraverso le pose date (compute_cartesian_path).

        `waypoints`: pose {position:{x,y,z}, orientation:{x,y,z,w} | rpy:[r,p,y]}.
        `jump_threshold` è il salto massimo di un giunto (rad) tra due punti
        consecutivi: il controllo è fatto qui, al servizio si passa 0 (disattivo).
        """
        options = cartesian_path.validate_options(
            speed_factor, max_step, jump_threshold, min_fraction, avoid_collisions
        )
        if not isinstance(waypoints, (list, tuple)) or not waypoints:
            raise ValueError("waypoints deve contenere almeno una posa")
        poses = [cartesian_path.parse_pose(w, f"waypoints[{i}]") for i, w in enumerate(waypoints)]

        group = group or self.default_group()
        if not group:
            raise MoveItNotReadyError("nessun planning group disponibile/configurato")
        link_name = link_name or self.default_eef_link(group)
        if not link_name:
            raise ValueError(
                "impossibile determinare il link end-effector: nessun <end_effector> "
                "trovato nell'SRDF. Specificare esplicitamente 'link_name' nella richiesta "
                "oppure impostare MOVEIT_EEF_LINK."
            )
        planning_frame = frame_id or (self._srdf.groups[group].base_link if self._srdf and group in self._srdf.groups else None) or "world"

        ros_poses = []
        for pose in poses:
            if pose["orientation"] is not None:
                quat = Quaternion(**pose["orientation"])
            else:
                quat = euler_to_quaternion(*pose["rpy"])
            ros_poses.append(Pose(position=Point(**pose["position"]), orientation=quat))

        if not self._planning_lock.acquire(blocking=False):
            raise PlanningBusyError("un'altra richiesta di pianificazione è già in corso")
        try:
            self._cancel_requested.clear()
            if not self._cartesian_client.wait_for_service(timeout_sec=self._service_timeout_sec):
                raise MoveItNotReadyError(f"servizio {self._ns}/compute_cartesian_path non disponibile")

            self.policy.store(None)
            start_joint_positions, table = self._resolve_start(start_joint_positions)
            warnings: list[str] = []
            if table and options["avoid_collisions"]:
                warnings.append(
                    "Il piano di lavoro simulato non fa parte della scena di compute_cartesian_path: "
                    "la collisione col tavolo non è verificata."
                )

            request = GetCartesianPath.Request()
            request.header = Header(frame_id=planning_frame)
            if start_joint_positions:
                request.start_state = RobotState(
                    joint_state=JointState(
                        name=list(start_joint_positions.keys()),
                        position=[float(v) for v in start_joint_positions.values()],
                    ),
                    is_diff=False,
                )
            else:
                request.start_state.is_diff = True
            request.group_name = group
            request.link_name = link_name
            request.waypoints = ros_poses
            request.max_step = options["max_step"]
            request.jump_threshold = 0.0
            request.avoid_collisions = options["avoid_collisions"]

            self._current_operation = "plan_cartesian"
            started = time.monotonic()
            response = self._call_service_sync(
                self._cartesian_client, request, timeout_sec=self._CARTESIAN_TIMEOUT_SEC
            )
            elapsed = time.monotonic() - started

            fraction = min(1.0, max(0.0, float(response.fraction)))
            joint_trajectory = response.solution.joint_trajectory
            names = list(joint_trajectory.joint_names)
            raw = [list(p.positions) for p in joint_trajectory.points]
            jump = cartesian_path.max_joint_jump(raw)

            def failure(code: int, name: str, error: str) -> CartesianPlanResult:
                return CartesianPlanResult(
                    success=False, error_code=code, error_name=name, error=error,
                    planning_time=elapsed, fraction=fraction, max_joint_jump=jump,
                    warnings=warnings,
                )

            error_val = response.error_code.val
            if error_val != MoveItErrorCodes.SUCCESS:
                name = error_code_name(error_val)
                return failure(error_val, name, f"compute_cartesian_path fallito: {name}")
            if len(raw) < 2:
                return failure(-1, "PATH_EMPTY", "MoveIt non ha trovato nessun tratto di percorso cartesiano.")
            incomplete = cartesian_path.fraction_message(fraction, options["min_fraction"])
            if incomplete:
                return failure(-1, "PATH_INCOMPLETE", incomplete)
            if jump > options["jump_threshold"]:
                return failure(
                    -2, "JOINT_JUMP",
                    f"Salto articolare di {jump:.3f} rad tra due punti del percorso "
                    f"(massimo {options['jump_threshold']:.3f} rad): possibile cambio di configurazione IK.",
                )

            try:
                order = [names.index(joint) for joint in FR3_JOINT_NAMES]
            except ValueError:
                raise ValueError(
                    "plan-cartesian richiede il gruppo con i 7 giunti fr3_joint1..7"
                ) from None
            ordered = [[row[i] for i in order] for row in raw]
            timed = cartesian_path.time_parameterize(ordered, options["speed_factor"])

            message = RobotTrajectory()
            message.joint_trajectory = JointTrajectory(
                joint_names=list(FR3_JOINT_NAMES),
                points=[],
            )
            points = []
            for p in timed:
                nanos = round(p["time_from_start"] * 1e9)
                message.joint_trajectory.points.append(JointTrajectoryPoint(
                    positions=p["positions"],
                    velocities=p["velocities"],
                    accelerations=p["accelerations"],
                    time_from_start=Duration(sec=nanos // 10**9, nanosec=nanos % 10**9),
                ))
                points.append(TrajectoryPoint(
                    positions=p["positions"],
                    velocities=p["velocities"],
                    accelerations=p["accelerations"],
                    time_from_start=nanos / 1e9,
                ))

            path_length = self._cartesian_length(
                start_joint_positions, link_name, planning_frame, poses, fraction, warnings
            )
            return CartesianPlanResult(
                success=True,
                error_code=MoveItErrorCodes.SUCCESS,
                error_name=error_code_name(MoveItErrorCodes.SUCCESS),
                planning_time=elapsed,
                joint_names=list(FR3_JOINT_NAMES),
                points=points,
                plan_id=self.policy.store(message),
                fraction=fraction,
                max_joint_jump=jump,
                path_length_m=path_length,
                warnings=warnings,
            )
        finally:
            self._current_operation = None
            self._planning_lock.release()

    def _cartesian_length(self, start_joint_positions, link_name, frame, poses, fraction, warnings):
        """Stima della lunghezza (m): spezzata TCP di partenza → waypoint, per la frazione raggiunta."""
        try:
            if not start_joint_positions:
                state = self.latest_joint_state()
                if state is None:
                    raise MoveItNotReadyError("nessun /joint_states ricevuto ancora")
                start_joint_positions = dict(zip(state["name"], state["position"]))
            if not self._fk_client.wait_for_service(timeout_sec=self._service_timeout_sec):
                raise MoveItNotReadyError(f"servizio {self._ns}/compute_fk non disponibile")
            request = GetPositionFK.Request()
            request.header = Header(frame_id=frame)
            request.fk_link_names = [link_name]
            request.robot_state = RobotState(
                joint_state=JointState(
                    name=list(start_joint_positions.keys()),
                    position=[float(v) for v in start_joint_positions.values()],
                ),
                is_diff=False,
            )
            response = self._call_service_sync(self._fk_client, request)
            start = response.pose_stamped[0].pose.position
            corners = [[start.x, start.y, start.z]] + [
                [p["position"]["x"], p["position"]["y"], p["position"]["z"]] for p in poses
            ]
            return cartesian_path.polyline_length(corners) * fraction
        except Exception as exc:  # noqa: BLE001
            logger.warning("Lunghezza del percorso cartesiano non calcolabile: %s", exc)
            warnings.append("path_length_m non disponibile: FK della posa di partenza non riuscita.")
            return None

    def cancel(self) -> bool:
        """Richiede l'annullamento dell'azione ROS in corso."""
        self._cancel_requested.set()
        goal_handle = self._current_goal_handle
        if goal_handle is None:
            return False
        cancel_future = goal_handle.cancel_goal_async()
        done_event = threading.Event()
        cancel_future.add_done_callback(lambda _f: done_event.set())
        return done_event.wait(self._service_timeout_sec) and bool(cancel_future.result().goals_canceling)

    def execute(self, plan_id):
        if self._execute_client is None:
            raise PermissionError('Esecuzione ROS disabilitata')
        if not self._planning_lock.acquire(blocking=False):
            raise PlanningBusyError('MoveIt occupato')
        try:
            self._cancel_requested.clear()
            if not self._execute_client.wait_for_server(timeout_sec=self._service_timeout_sec):
                raise MoveItNotReadyError('ExecuteTrajectory non disponibile')
            trajectory = self.policy.take(plan_id)
            self._current_operation = 'execute_trajectory'
            result, _ = self._send_goal_sync(ExecuteTrajectory.Goal(trajectory=trajectory), client=self._execute_client)
            return result.error_code.val
        finally:
            self._current_operation = self._current_goal_handle = None
            self._planning_lock.release()

    def get_fk_pose(self, link_name: Optional[str] = None) -> dict[str, Any]:
        group = self.default_group()
        link_name = link_name or self.default_eef_link(group)
        if not link_name:
            raise ValueError("link_name non specificato e nessun default disponibile")

        joint_state = self.latest_joint_state()
        if joint_state is None:
            raise MoveItNotReadyError("nessun /joint_states ricevuto ancora")

        if not self._fk_client.wait_for_service(timeout_sec=self._service_timeout_sec):
            raise MoveItNotReadyError(f"servizio {self._ns}/compute_fk non disponibile")

        request = GetPositionFK.Request()
        request.header = Header(frame_id='fr3_link0')
        request.fk_link_names = [link_name]
        request.robot_state = RobotState(
            joint_state=JointState(
                name=joint_state["name"],
                position=joint_state["position"],
            ),
            is_diff=False,
        )

        response = self._call_service_sync(self._fk_client, request)
        if not response.pose_stamped:
            raise RuntimeError(
                f"compute_fk fallito: {error_code_name(response.error_code.val)}"
            )

        pose_stamped: PoseStamped = response.pose_stamped[0]
        return {
            "link_name": link_name,
            "frame_id": pose_stamped.header.frame_id,
            "position": {
                "x": pose_stamped.pose.position.x,
                "y": pose_stamped.pose.position.y,
                "z": pose_stamped.pose.position.z,
            },
            "orientation": {
                "x": pose_stamped.pose.orientation.x,
                "y": pose_stamped.pose.orientation.y,
                "z": pose_stamped.pose.orientation.z,
                "w": pose_stamped.pose.orientation.w,
            },
        }

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _plan(
        self,
        group: str,
        goal_constraints: list[Constraints],
        speed_factor: float,
        planning_time: float,
        operation_name: str,
        start_joint_positions: Optional[dict[str, float]] = None,
    ) -> PlanResult:
        if not 0 < speed_factor <= 1 or not 0 < planning_time <= 120:
            raise ValueError('Attesi 0 < speed_factor <= 1 e 0 < planning_time <= 120 s')
        if not self._planning_lock.acquire(blocking=False):
            raise PlanningBusyError("un'altra richiesta di pianificazione è già in corso")

        try:
            self._cancel_requested.clear()
            if not self._move_action_client.wait_for_server(timeout_sec=self._service_timeout_sec):
                raise MoveItNotReadyError(f"action {self._ns}/move_action non disponibile")

            self.policy.store(None)
            goal = MoveGroup.Goal()
            goal.request.group_name = group
            goal.request.goal_constraints = goal_constraints
            start_joint_positions, table = self._resolve_start(start_joint_positions)
            scene = goal.planning_options.planning_scene_diff
            scene.is_diff = True
            scene.robot_state.is_diff = True
            if table:
                center, size = table
                obj = CollisionObject(id='sim_worktable', header=Header(frame_id='fr3_link0'))
                obj.pose.orientation.w = 1.0
                obj.operation = CollisionObject.ADD
                obj.primitives = [SolidPrimitive(type=SolidPrimitive.BOX, dimensions=size)]
                obj.primitive_poses = [Pose(position=Point(x=center[0], y=center[1], z=center[2]),
                                            orientation=Quaternion(w=1.0))]
                scene.world.collision_objects = [obj]
            if start_joint_positions:
                goal.request.start_state = RobotState(
                    joint_state=JointState(
                        name=list(start_joint_positions.keys()),
                        position=[float(v) for v in start_joint_positions.values()],
                    ),
                    is_diff=False,
                )
            else:
                # Nessuno stato iniziale esplicito: usa lo stato corrente noto
                # a move_group (dal suo planning scene monitor, non dal robot
                # reale se questo processo gira con USE_FAKE_HARDWARE=true).
                goal.request.start_state.is_diff = True
            goal.request.num_planning_attempts = 5
            goal.request.allowed_planning_time = float(planning_time)
            goal.request.max_velocity_scaling_factor = float(speed_factor)
            goal.request.max_acceleration_scaling_factor = float(speed_factor)
            # Solo pianificazione: mai eseguita su hardware reale o fake.
            goal.planning_options.plan_only = True

            self._current_operation = operation_name
            result, _ = self._send_goal_sync(goal)

            error_val = result.error_code.val
            joint_trajectory = result.planned_trajectory.joint_trajectory
            points = [
                TrajectoryPoint(
                    positions=list(p.positions),
                    velocities=list(p.velocities),
                    accelerations=list(p.accelerations),
                    time_from_start=p.time_from_start.sec + p.time_from_start.nanosec * 1e-9,
                )
                for p in joint_trajectory.points
            ]

            return PlanResult(
                success=(error_val == MoveItErrorCodes.SUCCESS),
                error_code=error_val,
                error_name=error_code_name(error_val),
                planning_time=getattr(result, "planning_time", None),
                joint_names=list(joint_trajectory.joint_names),
                points=points,
                plan_id=self.policy.store(result.planned_trajectory) if points and error_val == MoveItErrorCodes.SUCCESS else None,
            )
        finally:
            self._current_goal_handle = None
            self._current_operation = None
            self._planning_lock.release()

    def _resolve_start(self, start_joint_positions):
        """Start effettivo e piano di lavoro: con il simulatore esterno lo stato è il suo."""
        external, table = self._external_state()
        if external:
            if start_joint_positions and any(
                name in external and not math.isclose(value, external[name], abs_tol=.01)
                for name, value in start_joint_positions.items()
            ):
                raise ValueError('Stato simulatore diverso dallo start richiesto: ripianificare')
            start_joint_positions = {**external, **(start_joint_positions or {})}
        return start_joint_positions, table

    def _send_goal_sync(self, goal_msg, timeout_sec: float = 120.0, client=None):
        if self._cancel_requested.is_set():
            raise RuntimeError('Azione annullata prima dell’invio')
        send_future = (client or self._move_action_client).send_goal_async(goal_msg)
        sent_event = threading.Event()
        send_future.add_done_callback(lambda _: sent_event.set())
        if not sent_event.wait(self._service_timeout_sec):
            send_future.add_done_callback(lambda f: f.result().cancel_goal_async() if not f.exception() and f.result().accepted else None)
            raise TimeoutError("timeout nell'invio del goal a move_group")

        goal_handle = send_future.result()
        if not goal_handle.accepted:
            raise RuntimeError("goal rifiutato da move_group")

        self._current_goal_handle = goal_handle
        if self._cancel_requested.is_set():
            goal_handle.cancel_goal_async()
        result_future = goal_handle.get_result_async()
        result_event = threading.Event()
        result_future.add_done_callback(lambda _: result_event.set())
        if not result_event.wait(timeout_sec):
            self.cancel()
            raise TimeoutError("timeout in attesa del risultato da move_group")

        return result_future.result().result, goal_handle

    def _call_service_sync(self, client, request, timeout_sec: Optional[float] = None):
        timeout_sec = timeout_sec or self._service_timeout_sec
        future = client.call_async(request)
        done_event = threading.Event()
        future.add_done_callback(lambda _f: done_event.set())
        if not done_event.wait(timeout_sec):
            raise TimeoutError(f"timeout chiamando il servizio {client.srv_name}")
        exc = future.exception()
        if exc is not None:
            raise exc
        return future.result()
