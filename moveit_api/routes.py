"""
Pianificazione e, solo in modalità ros, esecuzione esplicita dell'ultimo piano.

POST /moveit/plan-joint, /plan-named, /plan-pose (obiettivo per OMPL) e
/plan-cartesian (retta del TCP con compute_cartesian_path).
"""

from __future__ import annotations

from flask import Blueprint, jsonify, request

import cartesian_path
from moveit_client.interface import MoveItNotReadyError, PlanningBusyError, error_code_name, MoveItErrorCodes

moveit_bp = Blueprint("moveit", __name__, url_prefix="/moveit")

_interface = None  # iniettato da app.py con init_routes()
_task_lease = None


def init_routes(interface, task_lease=None) -> None:
    global _interface, _task_lease
    _interface = interface
    _task_lease = task_lease


def _plan_with_task_lease(plan_call):
    if _task_lease is None or not _task_lease.enabled:
        return plan_call()

    _task_lease.begin_plan()
    try:
        result = plan_call()
    except Exception as exc:
        try:
            _task_lease.finish_plan(False)
        except Exception as cleanup_error:
            raise RuntimeError(
                f"{exc}; rilascio FCI dopo errore di planning fallito: {cleanup_error}"
            ) from exc
        raise

    _task_lease.finish_plan(result.success and result.plan_id is not None)
    return result


def _not_ready():
    return jsonify({
        "error": "MoveIt non ancora pronto",
        "detail": _interface.discovery_error if _interface else "interface non inizializzata",
    }), 503


def _planning_available() -> bool:
    return _interface is not None and (
        _interface.is_ready or (_task_lease is not None and _task_lease.enabled)
    )


def _busy():
    return jsonify({"error": "un'altra richiesta di pianificazione è già in corso"}), 409


def _plan_result_response(result):
    status_code = 200 if result.success else 422
    extra = {}
    if getattr(result, "error", None) is not None:
        extra["error"] = result.error
    if getattr(result, "fraction", None) is not None:
        extra.update(
            fraction=result.fraction,
            max_joint_jump=result.max_joint_jump,
            path_length_m=result.path_length_m,
            warnings=result.warnings,
        )
    return jsonify({
        **extra,
        "success": result.success,
        'plan_id': result.plan_id,
        'executor': _interface.policy.mode,
        "error_code": result.error_code,
        "error_name": result.error_name,
        "planning_time": result.planning_time,
        "trajectory": {
            "joint_names": result.joint_names,
            "points": [
                {
                    "positions": p.positions,
                    "velocities": p.velocities,
                    "accelerations": p.accelerations,
                    "time_from_start": p.time_from_start,
                }
                for p in result.points
            ],
        },
    }), status_code


@moveit_bp.route("/groups", methods=["GET"])
def groups():
    """Planning group, target nominati (group_state) ed end-effector scoperti dall'SRDF."""
    if _interface is None or not _interface.is_ready:
        return _not_ready()
    return jsonify(_interface.groups_info()), 200


@moveit_bp.route("/status", methods=["GET"])
def status():
    if _interface is None:
        return jsonify({"ready": False, "busy": False}), 200
    result = _interface.status_dict()
    if _task_lease is not None and _task_lease.enabled:
        lease_status = _task_lease.status_dict()
        result.update(lease_status)
        result["ready"] = True
        result["robot_ready"] = lease_status["driver_active"] and _interface.is_ready
    return jsonify(result), 200


@moveit_bp.route("/state", methods=["GET"])
def state():
    if _interface is None or not _interface.is_ready:
        return _not_ready()
    try:
        joint_state = _interface.latest_joint_state()
    except MoveItNotReadyError as exc:
        return jsonify({'error': str(exc)}), 503
    if joint_state is None:
        return jsonify({"error": "nessun /joint_states ricevuto ancora"}), 503
    return jsonify({"joint_state": joint_state, "busy": _interface.is_busy}), 200


@moveit_bp.route("/pose", methods=["GET"])
def pose():
    """Pose (FK) corrente dell'end-effector, calcolata dall'ultimo /joint_states noto
    a questo processo (che se USE_FAKE_HARDWARE=true riflette il fake hardware, non
    necessariamente lo stato reale del robot pilotato da 'cobot')."""
    if _interface is None or not _interface.is_ready:
        return _not_ready()
    link_name = request.args.get("link_name")
    try:
        return jsonify(_interface.get_fk_pose(link_name=link_name)), 200
    except MoveItNotReadyError as exc:
        return jsonify({"error": str(exc)}), 503
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 500


@moveit_bp.route("/plan-joint", methods=["POST"])
def plan_joint():
    """
    Body:
      joint_positions      : {joint_name: radianti, ...}  (richiesto, target)
      group                : string (opzionale, default = gruppo arm scoperto)
      speed_factor         : float (0,1] (default 0.2, scala velocità/accelerazione della traiettoria)
      tolerance            : radianti (default 0.001)
      planning_time        : secondi (default 5.0)
      start_joint_positions: {joint_name: radianti, ...} (opzionale). Se assente, si pianifica
                             dallo stato che move_group conosce come "corrente" (che con
                             USE_FAKE_HARDWARE=true NON è lo stato reale del robot pilotato
                             da cobot). Per pianificare da uno stato reale, passarlo esplicitamente
                             (es. letto da GET /api/robot/state del servizio cobot).
    """
    if not _planning_available():
        return _not_ready()

    body = request.get_json(silent=True) or {}
    joint_positions = body.get("joint_positions")
    if not joint_positions or not isinstance(joint_positions, dict):
        return jsonify({"error": "joint_positions deve essere un oggetto {joint_name: valore}"}), 400

    start_joint_positions = body.get("start_joint_positions")

    try:
        result = _plan_with_task_lease(
            lambda: _interface.plan_joint(
                joint_positions={k: float(v) for k, v in joint_positions.items()},
                group=body.get("group"),
                speed_factor=float(body.get("speed_factor", 0.2)),
                tolerance=float(body.get("tolerance", 0.001)),
                planning_time=float(body.get("planning_time", 5.0)),
                start_joint_positions=(
                    {k: float(v) for k, v in start_joint_positions.items()}
                    if start_joint_positions else None
                ),
            )
        )
    except PlanningBusyError:
        return _busy()
    except MoveItNotReadyError as exc:
        return jsonify({'error': str(exc)}), 503
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 500

    return _plan_result_response(result)


@moveit_bp.route("/plan-named", methods=["POST"])
def plan_named():
    """
    Body:
      name                 : nome dello stato SRDF (es. "ready")  (richiesto)
      group                : string (opzionale, default = gruppo arm scoperto)
      speed_factor         : float (0,1] (default 0.2)
      start_joint_positions: vedi /moveit/plan-joint (opzionale)
    """
    if not _planning_available():
        return _not_ready()

    body = request.get_json(silent=True) or {}
    state_name = body.get("name")
    if not state_name:
        return jsonify({"error": "'name' richiesto"}), 400

    start_joint_positions = body.get("start_joint_positions")

    try:
        result = _plan_with_task_lease(
            lambda: _interface.plan_named(
                state_name=state_name,
                group=body.get("group"),
                speed_factor=float(body.get("speed_factor", 0.2)),
                planning_time=float(body.get("planning_time", 5.0)),
                start_joint_positions=(
                    {k: float(v) for k, v in start_joint_positions.items()}
                    if start_joint_positions else None
                ),
            )
        )
    except PlanningBusyError:
        return _busy()
    except MoveItNotReadyError as exc:
        return jsonify({'error': str(exc)}), 503
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 500

    return _plan_result_response(result)


@moveit_bp.route("/plan-pose", methods=["POST"])
def plan_pose():
    """
    Body:
      position             : {x, y, z}  (richiesto, metri)
      orientation           : {x, y, z, w}  (quaternione; alternativo a rpy)
      rpy                   : [roll, pitch, yaw]  (radianti; alternativo a orientation)
      group                 : string (opzionale)
      link_name             : string (opzionale, default = end-effector scoperto dall'SRDF)
      frame_id              : string (opzionale, default = base_link del gruppo)
      speed_factor          : float (0,1] (default 0.2)
      tolerance_position    : metri (default 0.01)
      tolerance_orientation : radianti (default 0.02)
      start_joint_positions : vedi /moveit/plan-joint (opzionale)
    """
    if not _planning_available():
        return _not_ready()

    body = request.get_json(silent=True) or {}
    position = body.get("position")
    if not position or not all(k in position for k in ("x", "y", "z")):
        return jsonify({"error": "position deve contenere x, y, z"}), 400

    orientation = body.get("orientation")
    rpy = body.get("rpy")
    if orientation is None and rpy is None:
        return jsonify({"error": "specificare 'orientation' (quaternione) oppure 'rpy'"}), 400

    start_joint_positions = body.get("start_joint_positions")

    try:
        result = _plan_with_task_lease(
            lambda: _interface.plan_pose(
                position=position,
                orientation=orientation,
                rpy=rpy,
                group=body.get("group"),
                link_name=body.get("link_name"),
                frame_id=body.get("frame_id"),
                speed_factor=float(body.get("speed_factor", 0.2)),
                tolerance_position=float(body.get("tolerance_position", 0.01)),
                tolerance_orientation=float(body.get("tolerance_orientation", 0.02)),
                planning_time=float(body.get("planning_time", 5.0)),
                start_joint_positions=(
                    {k: float(v) for k, v in start_joint_positions.items()}
                    if start_joint_positions else None
                ),
            )
        )
    except PlanningBusyError:
        return _busy()
    except MoveItNotReadyError as exc:
        return jsonify({'error': str(exc)}), 503
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 500

    return _plan_result_response(result)


@moveit_bp.route("/plan-cartesian", methods=["POST"])
def plan_cartesian():
    """
    Percorso rettilineo del TCP (compute_cartesian_path), temporizzato da fermo a fermo.
    Body:
      waypoints             : [{position:{x,y,z}, rpy:[r,p,y] | orientation:{x,y,z,w}}, ...]
                              (almeno una posa; una sola = bersaglio)
      position, rpy|orientation : in alternativa a waypoints, una posa singola al livello superiore
      group, link_name, frame_id : come /moveit/plan-pose (opzionali)
      speed_factor          : float (0,1] (default 0.2)
      max_step              : metri tra i punti del percorso, (0, 0.05] (default 0.005)
      jump_threshold        : salto massimo di un giunto tra due punti, in rad (default 1.0)
      avoid_collisions      : bool (default true)
      min_fraction          : frazione minima di percorso raggiunta, (0,1] (default 1.0)
      start_joint_positions : vedi /moveit/plan-joint (opzionale)
    Risposta: come gli altri plan-* più fraction, max_joint_jump, path_length_m, warnings
    e, se success è false, error leggibile (error_name PATH_INCOMPLETE, JOINT_JUMP, ...).
    """
    if not _planning_available():
        return _not_ready()

    body = request.get_json(silent=True) or {}
    try:
        params = cartesian_path.parse_request(body)
        start_joint_positions = body.get("start_joint_positions")
        if start_joint_positions is not None and not isinstance(start_joint_positions, dict):
            raise ValueError("start_joint_positions deve essere un oggetto {joint_name: valore}")
        start = (
            {k: float(v) for k, v in start_joint_positions.items()}
            if start_joint_positions else None
        )
    except (ValueError, TypeError) as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        result = _plan_with_task_lease(
            lambda: _interface.plan_cartesian(start_joint_positions=start, **params)
        )
    except PlanningBusyError:
        return _busy()
    except MoveItNotReadyError as exc:
        return jsonify({'error': str(exc)}), 503
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 500

    return _plan_result_response(result)


@moveit_bp.post('/handoff')
def handoff():
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get('plan_id'), str):
        return jsonify(error='plan_id richiesto'), 400
    if not _task_lease or not _task_lease.enabled:
        return jsonify(error='Delega FCI non attiva'), 409
    try:
        _task_lease.handoff(body['plan_id'])
    except (RuntimeError, ValueError) as exc:
        return jsonify(error=str(exc)), 409
    except OSError as exc:
        return jsonify(error=str(exc)), 503
    return jsonify(released=True), 200


@moveit_bp.post('/execute')
def execute():
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get('plan_id'), str):
        return jsonify(error='plan_id richiesto'), 400
    task_started = False
    error_response = None
    result_code = None
    cleanup_error = None
    result_known = True
    try:
        if _task_lease is not None and _task_lease.enabled:
            _task_lease.begin_execution(body['plan_id'])
            task_started = True
        try:
            result_code = _interface.execute(body['plan_id'])
        except ValueError:
            raise
        except Exception:
            result_known = False
            raise
    except PermissionError as exc:
        error_response = (jsonify(error=str(exc)), 403)
    except (PlanningBusyError, ValueError) as exc:
        error_response = (jsonify(error=str(exc)), 409)
    except TimeoutError as exc:
        error_response = (jsonify(error=str(exc)), 504)
    except RuntimeError as exc:
        error_response = (jsonify(error=str(exc)), 503)
    finally:
        if task_started:
            try:
                _task_lease.finish_execution(result_known=result_known)
            except Exception as exc:
                cleanup_error = exc
    if cleanup_error is not None:
        return jsonify(
            error="esecuzione terminata ma ripristino ownership FCI fallito",
            detail=str(cleanup_error),
        ), 503
    if error_response is not None:
        return error_response
    success = result_code == MoveItErrorCodes.SUCCESS
    return jsonify(success=success, error_name=error_code_name(result_code), error_code=result_code), 200 if success else 422


@moveit_bp.post("/release")
def release():
    if _task_lease is None or not _task_lease.enabled:
        return jsonify({"released": False, "reason": "lease on-demand non attiva"}), 409
    try:
        _task_lease.release()
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 409
    except Exception as exc:
        return jsonify({"error": "rilascio FCI fallito", "detail": str(exc)}), 503
    return jsonify({"released": True}), 200


@moveit_bp.route("/cancel", methods=["POST"])
def cancel():
    """Richiede l'annullamento del goal ROS attivo."""
    if _interface is None:
        return _not_ready()
    cancelled = _interface.cancel()
    if (
        _task_lease is not None
        and _task_lease.enabled
        and _task_lease.status_dict()['lease_state'] == 'plan_pending'
    ):
        try:
            _task_lease.release(pending_only=True)
        except Exception as exc:
            return jsonify({"cancelled": cancelled, "error": str(exc)}), 503
    return jsonify({"cancelled": cancelled}), 200
