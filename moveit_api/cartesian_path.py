"""
Logica pura per i percorsi cartesiani rettilinei (nessuna dipendenza da ROS).

- validazione e normalizzazione del corpo di POST /moveit/plan-cartesian;
- controllo dei salti articolari del percorso restituito da MoveIt;
- parametrizzazione temporale del percorso articolare non temporizzato di
  compute_cartesian_path, con partenza e arrivo a riposo.

I limiti FR3 sono quelli del controller Cobot (fr3_limits.py). Il controller
verifica la traiettoria con frazioni dei limiti (default 0,8) e con i poligoni
di controllo di Bernstein: qui si pianifica con LIMIT_FRACTION < 0,8 e si
ripete lo stesso controllo, allungando i tempi finché è rispettato.
"""

from __future__ import annotations

import math
from typing import Any, Optional, Sequence

from fr3_limits import FR3_DDQ_MAX, FR3_DQ_MAX

MAX_WAYPOINTS = 200
MAX_POINTS = 10000       # limite del controller Cobot (TimedTrajectory)
MAX_DURATION = 600.0     # idem
MIN_DT = 0.001           # intervallo minimo tra punti accettato da Cobot
_DT_TARGET = 0.0012
LIMIT_FRACTION = 0.75    # margine sotto il 0,8 del pre-check Cobot
CORNER_ANGLE = math.radians(30.0)
_DUPLICATE_EPS = 1e-9

# Picchi della legge minimum-jerk s(tau) = 10 tau^3 - 15 tau^4 + 6 tau^5.
_PEAK_S1 = 1.875
_PEAK_S2 = 5.7735


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} deve essere un numero finito")
    return float(value)


def parse_pose(spec: Any, label: str = "") -> dict:
    """Valida una posa {position, orientation|rpy}; idempotente sul risultato."""
    prefix = f"{label}: " if label else ""
    if not isinstance(spec, dict):
        raise ValueError(f"{prefix}la posa deve essere un oggetto")
    position = spec.get("position")
    if not isinstance(position, dict) or not all(k in position for k in ("x", "y", "z")):
        raise ValueError(f"{prefix}position deve contenere x, y, z")
    result: dict = {
        "position": {k: _number(position[k], f"{prefix}position.{k}") for k in ("x", "y", "z")},
        "orientation": None,
        "rpy": None,
    }
    orientation = spec.get("orientation")
    rpy = spec.get("rpy")
    if orientation is None and rpy is None:
        raise ValueError(f"{prefix}specificare 'orientation' (quaternione) oppure 'rpy'")
    if orientation is not None:
        if not isinstance(orientation, dict) or not all(k in orientation for k in "xyzw"):
            raise ValueError(f"{prefix}orientation deve contenere x, y, z, w")
        quat = [_number(orientation[k], f"{prefix}orientation.{k}") for k in "xyzw"]
        norm = math.sqrt(sum(c * c for c in quat))
        if norm < 1e-6:
            raise ValueError(f"{prefix}orientation non può essere un quaternione nullo")
        result["orientation"] = dict(zip("xyzw", (c / norm for c in quat)))
    else:
        if not isinstance(rpy, (list, tuple)) or len(rpy) != 3:
            raise ValueError(f"{prefix}rpy deve essere [roll, pitch, yaw]")
        result["rpy"] = [_number(v, f"{prefix}rpy") for v in rpy]
    return result


def waypoints_from_body(body: dict) -> list:
    """Elenco `waypoints` oppure posa singola `position` + `rpy`/`orientation`."""
    if "waypoints" in body:
        waypoints = body["waypoints"]
        if not isinstance(waypoints, list) or not waypoints:
            raise ValueError("waypoints deve essere una lista con almeno una posa")
        if len(waypoints) > MAX_WAYPOINTS:
            raise ValueError(f"waypoints: al massimo {MAX_WAYPOINTS} pose")
        return [parse_pose(w, f"waypoints[{i}]") for i, w in enumerate(waypoints)]
    return [parse_pose(body)]


def validate_options(
    speed_factor: Any, max_step: Any, jump_threshold: Any, min_fraction: Any, avoid_collisions: Any,
) -> dict:
    speed_factor = _number(speed_factor, "speed_factor")
    max_step = _number(max_step, "max_step")
    jump_threshold = _number(jump_threshold, "jump_threshold")
    min_fraction = _number(min_fraction, "min_fraction")
    if not 0 < speed_factor <= 1:
        raise ValueError("Atteso 0 < speed_factor <= 1")
    if not 0 < max_step <= 0.05:
        raise ValueError("Atteso 0 < max_step <= 0.05 m")
    if jump_threshold <= 0:
        raise ValueError("jump_threshold deve essere > 0 (rad per passo)")
    if not 0 < min_fraction <= 1:
        raise ValueError("Atteso 0 < min_fraction <= 1")
    if not isinstance(avoid_collisions, bool):
        raise ValueError("avoid_collisions deve essere true o false")
    return {
        "speed_factor": speed_factor,
        "max_step": max_step,
        "jump_threshold": jump_threshold,
        "min_fraction": min_fraction,
        "avoid_collisions": avoid_collisions,
    }


def parse_request(body: dict) -> dict:
    """Corpo JSON di /moveit/plan-cartesian → argomenti di plan_cartesian (senza start)."""
    for key in ("group", "link_name", "frame_id"):
        if body.get(key) is not None and not isinstance(body[key], str):
            raise ValueError(f"{key} deve essere una stringa")
    options = validate_options(
        body.get("speed_factor", 0.2),
        body.get("max_step", 0.005),
        body.get("jump_threshold", 1.0),
        body.get("min_fraction", 1.0),
        body.get("avoid_collisions", True),
    )
    return {
        "waypoints": waypoints_from_body(body),
        "group": body.get("group"),
        "link_name": body.get("link_name"),
        "frame_id": body.get("frame_id"),
        **options,
    }


def max_joint_jump(positions: Sequence[Sequence[float]]) -> float:
    """Massimo salto di un singolo giunto (rad) tra punti consecutivi."""
    return max(
        (abs(b - a) for p, q in zip(positions, positions[1:]) for a, b in zip(p, q)),
        default=0.0,
    )


def _dist(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((y - x) ** 2 for x, y in zip(a, b)))


def _dedupe(positions: Sequence[Sequence[float]]) -> list:
    points: list = []
    for p in positions:
        p = [float(v) for v in p]
        if not points or _dist(points[-1], p) > _DUPLICATE_EPS:
            points.append(p)
    return points


def _corners(points: list) -> list:
    """Indici dei punti in cui il percorso articolare cambia direzione di oltre 30°."""
    corners = []
    for i in range(1, len(points) - 1):
        d1 = [b - a for a, b in zip(points[i - 1], points[i])]
        d2 = [b - a for a, b in zip(points[i], points[i + 1])]
        cos = sum(x * y for x, y in zip(d1, d2)) / (math.sqrt(sum(x * x for x in d1)) * math.sqrt(sum(y * y for y in d2)))
        if math.acos(max(-1.0, min(1.0, cos))) > CORNER_ANGLE:
            corners.append(i)
    return corners


def _min_jerk_inverse(s: float) -> float:
    if s <= 0.0:
        return 0.0
    if s >= 1.0:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if 10 * mid ** 3 - 15 * mid ** 4 + 6 * mid ** 5 < s:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _bernstein_ok(knots: list, vmax: Sequence[float], amax: Sequence[float]) -> bool:
    """Stesso controllo di TimedTrajectory.check_limits del controller Cobot."""
    for (t0, q0, v0, a0), (t1, q1, v1, a1) in zip(knots, knots[1:]):
        dt = t1 - t0
        for j in range(7):
            d, e = v0[j] * dt / 5, v1[j] * dt / 5
            c = [q0[j], q0[j] + d, q0[j] + 2 * d + a0[j] * dt * dt / 20,
                 q1[j] - 2 * e + a1[j] * dt * dt / 20, q1[j] - e, q1[j]]
            vel = [5 * (c[k + 1] - c[k]) / dt for k in range(5)]
            if any(abs(v) > vmax[j] for v in vel):
                return False
            if any(abs(4 * (vel[k + 1] - vel[k]) / dt) > amax[j] for k in range(4)):
                return False
    return True


def _section(points: list, vmax: Sequence[float], amax: Sequence[float]) -> list:
    """Tratto da riposo a riposo: [(t, q, v, a)] con legge minimum-jerk sull'ascissa curvilinea."""
    n = len(points)
    sigma = [0.0]
    for p, q in zip(points, points[1:]):
        sigma.append(sigma[-1] + _dist(p, q))
    length = sigma[-1]

    tangent = []
    for i in range(n):
        lo, hi = max(i - 1, 0), min(i + 1, n - 1)
        span = sigma[hi] - sigma[lo]
        tangent.append([(points[hi][j] - points[lo][j]) / span for j in range(7)])
    curvature = [[0.0] * 7]
    for i in range(1, n - 1):
        span = sigma[i + 1] - sigma[i - 1]
        curvature.append([(tangent[i + 1][j] - tangent[i - 1][j]) / span for j in range(7)])
    curvature.append([0.0] * 7)

    c = [max(abs(tangent[i][j]) for i in range(n)) for j in range(7)]
    k = [max(abs(curvature[i][j]) for i in range(n)) for j in range(7)]
    duration = max(
        max(_PEAK_S1 * c[j] * length / vmax[j] for j in range(7)),
        math.sqrt(max((_PEAK_S2 * c[j] * length + _PEAK_S1 ** 2 * k[j] * length ** 2) / amax[j] for j in range(7))),
        _DT_TARGET,
    )
    tau = [0.0] + [_min_jerk_inverse(s / length) for s in sigma[1:-1]] + [1.0]
    s1 = [30 * x ** 2 * (1 - x) ** 2 for x in tau]
    s2 = [60 * x - 180 * x ** 2 + 120 * x ** 3 for x in tau]
    s1[0] = s1[-1] = s2[0] = s2[-1] = 0.0
    min_tau_step = min(b - a for a, b in zip(tau, tau[1:]))

    for _ in range(200):
        if min_tau_step * duration < _DT_TARGET:
            duration = _DT_TARGET / min_tau_step * 1.01
        knots = []
        for i in range(n):
            speed = length / duration * s1[i]
            accel = length / duration ** 2 * s2[i]
            knots.append((
                tau[i] * duration,
                points[i],
                [tangent[i][j] * speed + 0.0 for j in range(7)],
                [curvature[i][j] * speed * speed + tangent[i][j] * accel + 0.0 for j in range(7)],
            ))
        if _bernstein_ok(knots, vmax, amax):
            return knots
        duration *= 1.1
    raise ValueError("impossibile rispettare i limiti di velocità/accelerazione dei giunti")


def time_parameterize(
    positions: Sequence[Sequence[float]],
    speed_factor: float,
    vel_limits: Sequence[float] = FR3_DQ_MAX,
    acc_limits: Sequence[float] = FR3_DDQ_MAX,
    fraction: float = LIMIT_FRACTION,
) -> list:
    """
    Associa tempi, velocità e accelerazioni ai punti del percorso articolare.

    Le posizioni restano quelle di MoveIt (si scartano solo i punti consecutivi
    coincidenti). Il moto parte e termina a riposo; nei punti di svolta
    brusca (>30° nello spazio dei giunti, ad es. tra waypoint) si ferma
    anche a metà percorso. Restituisce dict positions/velocities/accelerations/
    time_from_start con time_from_start strettamente crescente (dt >= 1 ms).
    """
    if not 0 < speed_factor <= 1:
        raise ValueError("Atteso 0 < speed_factor <= 1")
    points = _dedupe(positions)
    if len(points) < 2:
        raise ValueError("percorso senza movimento")
    if len(points) > MAX_POINTS:
        raise ValueError(f"percorso con {len(points)} punti: massimo {MAX_POINTS}; aumentare max_step")
    scale = speed_factor * fraction
    vmax = [v * scale for v in vel_limits]
    amax = [a * scale for a in acc_limits]

    bounds = [0] + _corners(points) + [len(points) - 1]
    knots: list = []
    offset = 0.0
    for start, end in zip(bounds, bounds[1:]):
        section = _section(points[start:end + 1], vmax, amax)
        for index, (t, q, v, a) in enumerate(section):
            if index == 0 and knots:
                continue
            knots.append((offset + t, q, v, a))
        offset += section[-1][0]
    if offset > MAX_DURATION:
        raise ValueError(f"durata {offset:.0f} s oltre il massimo di {MAX_DURATION:.0f} s: aumentare speed_factor")
    return [
        {"positions": list(q), "velocities": v, "accelerations": a, "time_from_start": t}
        for t, q, v, a in knots
    ]


def polyline_length(points: Sequence[Sequence[float]]) -> float:
    return sum(_dist(a, b) for a, b in zip(points, points[1:]))


def fraction_message(fraction: float, minimum: float) -> Optional[str]:
    if fraction + 1e-9 >= minimum:
        return None
    return (
        f"Percorso cartesiano completato solo al {fraction * 100:.1f}% "
        f"(richiesto almeno {minimum * 100:.1f}%): ostacolo, singolarità o limiti di giunto lungo la retta."
    )
