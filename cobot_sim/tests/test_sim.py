import math
import os
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
os.environ["SIM_SPEED"] = "0"
os.environ["SIM_PUBLISH_HZ"] = "0"
sys.path.insert(0, str(ROOT / "cobot_sim" / "shim"))
external = ROOT.parents[1] / 'cobot_franka/cobot-assembly-components/cobot'
sys.path.insert(0, str(Path(os.getenv('COBOT_DIR', external if external.exists() else ROOT / 'cobot')) / 'src'))

import pylibfranka  # noqa: E402
from franka_controller.kinematics import FR3_Q_MAX  # noqa: E402


@pytest.fixture()
def robot():
    robot = pylibfranka.Robot("sim")
    robot._core.recover()
    robot._core.q = np.array(pylibfranka._sim.HOME_Q)
    return robot


def test_table_footprint(robot):
    core = robot._core
    assert core.snapshot()['table_bounds'] == list(core.table_bounds)
    x, y, z = core.snapshot()['ee']
    core.contact_z = z + .0001
    core.table_bounds = (x+1, x+2, y-1, y+1, .05)
    core.update_contacts(.001)
    assert core.ext_wrench_base[2] == 0
    core.table_bounds = (x-1, x+1, y-1, y+1, .05)
    core.update_contacts(.001)
    assert core.ext_wrench_base[2] > 0
    core.contact_z = None


def test_moveit_timed(robot):
    franka = _franka(robot)
    from franka_controller.timed import TimedTrajectory
    start = np.asarray(franka.get_state().q_d).tolist()
    end = start.copy()
    end[0] += .02
    path = TimedTrajectory(dict(joint_names=[f'fr3_joint{i}' for i in range(1, 8)], points=[
        dict(positions=q, velocities=[0]*7, time_from_start=t) for t, q in [(0,start), (.5,end)]]))
    assert franka.motion.execute_timed(path)
    assert np.allclose(franka.get_state().q, end)
    with pytest.raises(ValueError, match='ripianificare'):
        franka.motion.execute_timed(path)


def run_joint_move(robot, target, steps=500):
    control = robot.start_joint_position_control(pylibfranka.ControllerMode.JointImpedance)
    q0 = np.array(robot.read_once().q)
    for i in range(1, steps + 1):
        control.readOnce()
        cmd = pylibfranka.JointPositions((q0 + (target - q0) * i / steps).tolist())
        cmd.motion_finished = i == steps
        control.writeOnce(cmd)


def test_joint_position_control_reaches_target(robot):
    target = np.array(pylibfranka._sim.HOME_Q) + 0.1
    run_joint_move(robot, target)
    assert np.allclose(robot.read_once().q, target, atol=1e-9)


def test_velocity_limit_violation_raises_and_recovers(robot):
    control = robot.start_joint_position_control()
    control.readOnce()
    with pytest.raises(pylibfranka.ControlException):
        control.writeOnce(pylibfranka.JointPositions((np.array(robot.read_once().q) + 0.5).tolist()))
    with pytest.raises(pylibfranka.ControlException):
        robot.start_joint_position_control()
    robot.automatic_error_recovery()
    robot.start_joint_position_control()


def test_cartesian_pose_control_tracks_target(robot):
    state = robot.read_once()
    pose = np.array(state.O_T_EE).reshape((4, 4), order="F")
    target = pose.copy()
    target[2, 3] -= 0.05
    control = robot.start_cartesian_pose_control()
    for i in range(1, 801):
        control.readOnce()
        step = pose.copy()
        step[2, 3] = pose[2, 3] + (target[2, 3] - pose[2, 3]) * i / 800
        cmd = pylibfranka.CartesianPose(step.reshape(-1, order="F").tolist())
        cmd.motion_finished = i == 800
        control.writeOnce(cmd)
    final = np.array(robot.read_once().O_T_EE).reshape((4, 4), order="F")
    assert np.allclose(final[:3, 3], target[:3, 3], atol=1e-3)


def test_gripper_grasp_and_homing():
    gripper = pylibfranka.Gripper("sim")
    assert gripper.homing()
    assert gripper.grasp(0.03, 0.1, 20.0)
    state = gripper.read_once()
    assert state.is_grasped and state.width == pytest.approx(0.03)
    assert gripper.move(0.08, 0.1)
    assert not gripper.read_once().is_grasped


def test_joint_limits_are_enforced(robot):
    control = robot.start_joint_position_control()
    control.readOnce()
    target = np.array(robot.read_once().q)
    target[0] = FR3_Q_MAX[0] + 0.01
    with pytest.raises(pylibfranka.ControlException):
        control.writeOnce(pylibfranka.JointPositions(target.tolist()))
    robot.automatic_error_recovery()


# ── Scena: oggetti afferrabili, foro filettato ─────────────────────────────

def tcp_pose(robot):
    return np.array(robot.read_once().O_T_EE).reshape((4, 4), order="F")


def put_scene(robot, objects, fixtures=()):
    robot._core.scene.load({"objects": objects, "fixtures": list(fixtures)})
    robot._core.contact_z = None


def screw_at(pos):
    from pylibfranka import _scene

    obj = _scene._screw("S1", pos[0], pos[1], 0.0)
    obj["pos"] = list(pos)
    return obj


def test_empty_scene_keeps_legacy_grasp(robot):
    robot._core.scene.load(None)
    gripper = pylibfranka.Gripper("sim")
    gripper.homing()
    assert gripper.grasp(0.03, 0.1, 10.0) is True


def test_grasp_needs_object_and_matching_width(robot):
    pos = tcp_pose(robot)[:3, 3]
    obj = screw_at(pos)
    put_scene(robot, [obj])
    gripper = pylibfranka.Gripper("sim")
    gripper.homing()
    assert gripper.grasp(0.03, 0.1, 10.0) is False  # larghezza sbagliata
    assert robot._core.scene.held_object() is None
    gripper.homing()
    assert gripper.grasp(0.006, 0.1, 10.0) is True
    assert robot._core.scene.held_object()["id"] == "S1"
    assert gripper.read_once().width == pytest.approx(0.006)


def test_grasp_fails_when_nothing_in_reach(robot):
    pos = tcp_pose(robot)[:3, 3] + np.array([0.2, 0.0, 0.0])
    put_scene(robot, [screw_at(pos)])
    gripper = pylibfranka.Gripper("sim")
    assert gripper.grasp(0.006, 0.1, 10.0) is False


def test_held_object_follows_hand_and_release_drops_it(robot):
    pos = tcp_pose(robot)[:3, 3]
    put_scene(robot, [screw_at(pos)])
    gripper = pylibfranka.Gripper("sim")
    assert gripper.grasp(0.006, 0.1, 10.0) is True
    target = np.array(pylibfranka._sim.HOME_Q) + 0.1
    run_joint_move(robot, target)
    moved = tcp_pose(robot)[:3, 3]
    assert np.allclose(robot._core.scene.objects["S1"]["pos"], moved, atol=1e-6)
    gripper.move(0.08, 0.1)
    obj = robot._core.scene.objects["S1"]
    assert not obj["held"]
    assert obj["pos"][2] == pytest.approx(obj["tip_len"])  # appoggiata al pavimento (z = 0)


def _hole_setup(robot, lateral_offset=0.0):
    from pylibfranka import _scene

    pose = tcp_pose(robot)
    obj = screw_at(pose[:3, 3])
    top_z = pose[2, 3] + obj["tip_len"] * -1 - 0.003  # punta 3 mm sopra la superficie
    # l'asse del tool punta verso il basso: la punta sta sotto il TCP
    top_z = pose[2, 3] - obj["tip_len"] - 0.003
    hole = _scene._hole("H1", pose[0, 3] + lateral_offset, pose[1, 3], top_z)
    put_scene(robot, [obj], [hole])
    gripper = pylibfranka.Gripper("sim")
    assert gripper.grasp(0.006, 0.1, 10.0) is True
    return hole


def _franka(robot):
    from franka_controller.robot import FrankaRobot

    frobot = FrankaRobot("sim")
    return frobot


def test_insert_into_aligned_hole_reaches_pilot_depth(robot):
    from franka_controller.force_control import make_params

    _hole_setup(robot)
    franka = _franka(robot)
    params = make_params("insert", 8.0, target_depth=0.004, approach_speed=0.01, max_time=20.0)
    assert franka.motion.run_force_task(params) is True
    assert robot._core.scene.objects["S1"]["hole"] == "H1"


def test_insert_into_misaligned_hole_stalls(robot):
    from franka_controller.force_control import ForceTaskFailed, make_params

    _hole_setup(robot, lateral_offset=0.01)
    franka = _franka(robot)
    params = make_params("insert", 8.0, target_depth=0.004, approach_speed=0.01, max_time=10.0)
    with pytest.raises(ForceTaskFailed):
        franka.motion.run_force_task(params)
    assert robot._core.scene.objects["S1"]["hole"] is None


def test_screw_passes_advance_thread_and_seat(robot):
    from franka_controller.force_control import make_params, make_regrasp

    hole = _hole_setup(robot)
    franka = _franka(robot)
    insert = make_params("insert", 8.0, target_depth=0.004, approach_speed=0.01, max_time=20.0)
    assert franka.motion.run_force_task(insert) is True
    screw = make_params(
        "screw", 8.0, angle=2.0, angular_speed=1.0, max_torque=2.0, stop_at_torque=True,
        approach_speed=0.0, max_time=60.0,
    )
    regrasp = make_regrasp(mode="gripper", grasp_width_mm=6.0)
    assert franka.motion.run_screw_passes(screw, regrasp, iterations=12) is True
    obj = robot._core.scene.objects["S1"]
    theta_max = 2.0 * math.pi * hole["thread_len"] / hole["pitch"]
    assert obj["theta"] >= theta_max  # filetto finito: vite a battuta
    assert robot._core.scene._state_of(obj) == "seated"


def test_grasp_fails_when_tool_points_up_relative_to_object(robot):
    pos = tcp_pose(robot)[:3, 3]
    put_scene(robot, [screw_at(pos)])
    # oggetto capovolto rispetto alla mano (asse locale verso l'alto): mano non allineata
    robot._core.scene.objects["S1"]["rot"] = np.eye(3)
    gripper = pylibfranka.Gripper("sim")
    assert gripper.grasp(0.006, 0.1, 10.0) is False
    assert "allineata" in robot._core.scene.last_event


def _screwed_in(robot, passes=3):
    from franka_controller.force_control import make_params, make_regrasp

    hole = _hole_setup(robot)
    franka = _franka(robot)
    insert = make_params("insert", 8.0, target_depth=0.004, approach_speed=0.01, max_time=20.0)
    assert franka.motion.run_force_task(insert) is True
    screw = make_params("screw", 8.0, angle=1.5, angular_speed=1.0, max_torque=2.0,
                        approach_speed=0.0, max_time=60.0)
    regrasp = make_regrasp(mode="gripper", grasp_width_mm=6.0)
    assert franka.motion.run_screw_passes(screw, regrasp, iterations=passes) is True
    return franka, hole


def test_threaded_screw_cannot_be_pulled_out_without_unscrewing(robot):
    franka, _ = _screwed_in(robot, passes=2)
    assert robot._core.scene.objects["S1"]["theta"] > 1.0
    assert franka.motion.move_cartesian_relative(0.0, 0.0, -0.02, speed_factor=0.1) is False  # dz è nel frame del tool: -z = su


def test_unscrew_with_negative_angle_then_pull_out(robot):
    from franka_controller.force_control import make_params, make_regrasp

    franka, _ = _screwed_in(robot, passes=2)
    theta = robot._core.scene.objects["S1"]["theta"]
    unscrew = make_params("screw", 3.0, angle=-1.2, angular_speed=1.0, max_torque=2.0,
                          approach_speed=0.0, max_time=60.0, contact_threshold=0.5)
    regrasp = make_regrasp(mode="gripper", grasp_width_mm=6.0)
    assert franka.motion.run_screw_passes(unscrew, regrasp, iterations=3) is True
    obj = robot._core.scene.objects["S1"]
    assert obj["theta"] < theta - 1.0  # ha svitato
    # fuori dal filetto (a qualche mm dall'inizio) si estrae sollevando
    assert franka.motion.move_cartesian_relative(0.0, 0.0, -0.03, speed_factor=0.2) is True
    assert robot._core.scene.objects["S1"]["hole"] is None
