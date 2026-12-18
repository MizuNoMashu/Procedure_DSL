"""Parametrizzazione temporale e validazione dei percorsi cartesiani (senza ROS)."""
import math
from pathlib import Path

import numpy as np
import pytest


@pytest.fixture
def cp(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import cartesian_path
    import fr3_limits
    return cartesian_path, fr3_limits


def straight(n=60, delta=(0.3, -0.2, 0.25, -0.15, 0.1, 0.2, -0.3)):
    base = np.array([0.0, -0.4, 0.0, -2.0, 0.0, 1.6, 0.7])
    return [(base + np.array(delta) * i / (n - 1)).tolist() for i in range(n)]


def curved(n=80):
    base = np.array([0.0, -0.4, 0.0, -2.0, 0.0, 1.6, 0.7])
    return [(base + 0.4 * np.array([math.sin(i / 20), 0.5 * (1 - math.cos(i / 15)), 0.1 * i / 40, 0.0, 0.2 * math.sin(i / 30), 0.0, 0.0])).tolist()
            for i in range(n)]


def cobot_check(points, fraction):
    """Riproduce TimedTrajectory.check_limits del controller Cobot (cobot/src/franka_controller/timed.py)."""
    from fr3_limits import FR3_DDQ_MAX, FR3_DQ_MAX
    t = np.array([p["time_from_start"] for p in points])
    q, v, a = (np.array([p[k] for p in points]) for k in ("positions", "velocities", "accelerations"))
    dt = np.diff(t)[:, None]
    d, e = v[:-1] * dt / 5, v[1:] * dt / 5
    controls = np.stack([q[:-1], q[:-1] + d, q[:-1] + 2 * d + a[:-1] * dt ** 2 / 20,
                         q[1:] - 2 * e + a[1:] * dt ** 2 / 20, q[1:] - e, q[1:]], axis=1)
    dt3 = dt[:, None]
    vel = 5 * np.diff(controls, axis=1) / dt3
    acc = 4 * np.diff(vel, axis=1) / dt3
    return (np.abs(vel) <= np.array(FR3_DQ_MAX) * fraction).all() and (np.abs(acc) <= np.array(FR3_DDQ_MAX) * fraction).all()


@pytest.mark.parametrize("path", [straight(), straight(2), straight(5, (1e-4,) * 7), curved()])
@pytest.mark.parametrize("speed", [0.05, 0.2, 1.0])
def test_time_parameterization_is_valid(cp, path, speed):
    module, limits = cp
    points = module.time_parameterize(path, speed)
    assert [p["positions"] for p in points] == [list(map(float, p)) for p in path]
    assert points[0]["velocities"] == [0.0] * 7 and points[-1]["velocities"] == [0.0] * 7
    assert points[0]["time_from_start"] == 0.0
    steps = np.diff([p["time_from_start"] for p in points])
    assert (steps >= 0.001).all()
    v = np.abs([p["velocities"] for p in points])
    a = np.abs([p["accelerations"] for p in points])
    assert (v <= np.array(limits.FR3_DQ_MAX) * speed).all()
    assert (a <= np.array(limits.FR3_DDQ_MAX) * speed).all()
    assert cobot_check(points, 0.8)


def test_lower_speed_factor_takes_longer(cp):
    module, _ = cp
    slow = module.time_parameterize(straight(), 0.1)[-1]["time_from_start"]
    fast = module.time_parameterize(straight(), 0.5)[-1]["time_from_start"]
    assert slow > fast


def test_sharp_corner_stops_midway(cp):
    module, _ = cp
    first, second = straight(20), straight(20, (-0.3, 0.2, 0.0, 0.0, 0.0, 0.1, 0.0))
    path = first + [[a + b - c for a, b, c in zip(first[-1], p, second[0])] for p in second[1:]]
    points = module.time_parameterize(path, 0.3)
    stopped = [i for i, p in enumerate(points[1:-1], 1) if p["velocities"] == [0.0] * 7]
    assert len(stopped) == 1 and points[stopped[0]]["positions"] == list(map(float, path[19]))
    assert np.diff([p["time_from_start"] for p in points]).min() >= 0.001
    assert cobot_check(points, 0.8)


def test_duplicates_are_dropped_and_static_path_rejected(cp):
    module, _ = cp
    path = straight(5)
    points = module.time_parameterize([path[0], path[0]] + path[1:], 0.2)
    assert len(points) == 5
    with pytest.raises(ValueError):
        module.time_parameterize([path[0], path[0]], 0.2)
    with pytest.raises(ValueError):
        module.time_parameterize(path, 0)


def test_max_joint_jump(cp):
    module, _ = cp
    assert module.max_joint_jump([[0] * 7]) == 0.0
    assert module.max_joint_jump([[0] * 7, [0.1] * 7, [0.1, 0.1, 1.6] + [0.1] * 4]) == pytest.approx(1.5)


def test_parse_request_defaults_and_single_pose(cp):
    module, _ = cp
    parsed = module.parse_request({"position": {"x": 0.4, "y": 0, "z": 0.3}, "rpy": [math.pi, 0, 0]})
    assert parsed["speed_factor"] == 0.2 and parsed["max_step"] == 0.005
    assert parsed["jump_threshold"] == 1.0 and parsed["min_fraction"] == 1.0
    assert parsed["avoid_collisions"] is True
    assert parsed["waypoints"] == [{"position": {"x": 0.4, "y": 0.0, "z": 0.3}, "orientation": None, "rpy": [math.pi, 0.0, 0.0]}]
    quat = module.parse_request({"waypoints": [{"position": {"x": 0, "y": 0, "z": 0}, "orientation": {"x": 0, "y": 0, "z": 0, "w": 2}}]})
    assert quat["waypoints"][0]["orientation"]["w"] == 1.0


@pytest.mark.parametrize("body, message", [
    ({}, "position deve contenere x, y, z"),
    ({"position": {"x": 1, "y": 2, "z": 3}}, "specificare 'orientation'"),
    ({"waypoints": []}, "almeno una posa"),
    ({"waypoints": [{"position": {"x": 1, "y": 2}, "rpy": [0, 0, 0]}]}, "waypoints[0]: position deve contenere"),
    ({"position": {"x": 1, "y": 2, "z": "a"}, "rpy": [0, 0, 0]}, "numero finito"),
    ({"position": {"x": 1, "y": 2, "z": 3}, "rpy": [0, 0]}, "rpy"),
    ({"position": {"x": 1, "y": 2, "z": 3}, "orientation": {"x": 0, "y": 0, "z": 0, "w": 0}}, "nullo"),
    ({"position": {"x": 1, "y": 2, "z": 3}, "rpy": [0, 0, 0], "max_step": 0}, "max_step"),
    ({"position": {"x": 1, "y": 2, "z": 3}, "rpy": [0, 0, 0], "max_step": 0.06}, "max_step"),
    ({"position": {"x": 1, "y": 2, "z": 3}, "rpy": [0, 0, 0], "speed_factor": 1.5}, "speed_factor"),
    ({"position": {"x": 1, "y": 2, "z": 3}, "rpy": [0, 0, 0], "jump_threshold": -1}, "jump_threshold"),
    ({"position": {"x": 1, "y": 2, "z": 3}, "rpy": [0, 0, 0], "min_fraction": 0}, "min_fraction"),
    ({"position": {"x": 1, "y": 2, "z": 3}, "rpy": [0, 0, 0], "avoid_collisions": "si"}, "avoid_collisions"),
])
def test_parse_request_rejects_invalid_input(cp, body, message):
    module, _ = cp
    with pytest.raises(ValueError, match=message.replace("[", r"\[").replace("]", r"\]")):
        module.parse_request(body)
