"""POST /moveit/plan-cartesian con compute_cartesian_path simulato (senza ROS)."""
import math
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import numpy as np
import pytest

from conftest import completed

BASE = np.array([0.0, -0.4, 0.0, -2.0, 0.0, 1.6, 0.7])
NAMES = [f'fr3_joint{i}' for i in range(1, 8)]
START = dict(zip(NAMES, BASE.tolist()))
TARGET = {'position': {'x': 0.4, 'y': 0.1, 'z': 0.3}, 'rpy': [math.pi, 0, 0]}


def path_response(n=40, fraction=1.0, error=1, jump_at=None, jump=0.0, names=NAMES):
    rows = [(BASE + np.array([0.3, -0.2, 0.25, -0.15, 0.1, 0.2, -0.3]) * i / max(n - 1, 1)).tolist() for i in range(n)]
    if jump_at:
        rows[jump_at][2] += jump
    points = [NS(positions=r, time_from_start=NS(sec=0, nanosec=0)) for r in rows]
    return NS(fraction=fraction, error_code=NS(val=error),
              solution=NS(joint_trajectory=NS(joint_names=names, points=points)))


@pytest.fixture
def setup(ros_env, client_for):
    _, ros = ros_env

    def build(response=None, lease=None):
        interface = ros.MoveItInterface(MagicMock())
        interface._srdf = NS(groups={'arm': NS(base_link='fr3_link0', joint_names=NAMES)})
        interface._cartesian_client = MagicMock()
        interface._cartesian_client.wait_for_service.return_value = True
        interface._cartesian_client.call_async.return_value = completed(response or path_response())
        interface._fk_client = MagicMock()
        interface._fk_client.wait_for_service.return_value = True
        interface._fk_client.call_async.return_value = completed(
            NS(pose_stamped=[NS(pose=NS(position=NS(x=0.3, y=0.0, z=0.3)))]))
        interface._move_action_client = MagicMock()
        interface._execute_client = MagicMock()
        return interface, client_for(interface, lease)

    return build


def body(**extra):
    return {'group': 'arm', 'link_name': 'fr3_hand_tcp', 'start_joint_positions': START, **extra}


def test_success_response_and_execute(setup):
    interface, client = setup()
    reply = client.post('/moveit/plan-cartesian', json=body(**TARGET, speed_factor=0.3))
    assert reply.status_code == 200, reply.json
    data = reply.json
    assert data['success'] and data['error_name'] == 'SUCCESS' and data['executor'] == 'ros'
    assert data['fraction'] == 1.0 and data['plan_id']
    assert data['max_joint_jump'] == pytest.approx(0.3 / 39, rel=1e-6)
    assert data['path_length_m'] == pytest.approx(math.dist((0.3, 0, 0.3), (0.4, 0.1, 0.3)))
    assert data['warnings'] == []
    trajectory = data['trajectory']
    assert trajectory['joint_names'] == NAMES
    points = trajectory['points']
    assert len(points) == 40
    assert points[0]['velocities'] == [0.0] * 7 and points[-1]['velocities'] == [0.0] * 7
    times = [p['time_from_start'] for p in points]
    assert times[0] == 0.0 and min(np.diff(times)) >= 0.001
    assert points[0]['positions'] == BASE.tolist()

    request = interface._cartesian_client.call_async.call_args.args[0]
    assert (request.group_name, request.link_name) == ('arm', 'fr3_hand_tcp')
    assert request.header.frame_id == 'fr3_link0'
    assert (request.max_step, request.jump_threshold, request.avoid_collisions) == (0.005, 0.0, True)
    assert request.start_state.is_diff is False
    assert request.waypoints[0].position.x == 0.4
    assert request.waypoints[0].orientation.x == pytest.approx(1.0)

    handle = NS(accepted=True, get_result_async=lambda: completed(NS(result=NS(error_code=NS(val=1)))))
    interface._execute_client.send_goal_async.return_value = completed(handle)
    assert client.post('/moveit/execute', json={'plan_id': data['plan_id']}).status_code == 200
    sent = interface._execute_client.send_goal_async.call_args.args[0].trajectory
    assert len(sent.joint_trajectory.points) == 40
    assert sent.joint_trajectory.points[-1].time_from_start.nanosec == round(times[-1] * 1e9) % 10 ** 9
    assert client.post('/moveit/execute', json={'plan_id': data['plan_id']}).status_code == 409


def test_waypoints_and_quaternion(setup):
    interface, client = setup()
    reply = client.post('/moveit/plan-cartesian', json=body(waypoints=[
        {'position': {'x': 0.4, 'y': 0, 'z': 0.3}, 'orientation': {'x': 0, 'y': 0, 'z': 0, 'w': 2}},
        {'position': {'x': 0.4, 'y': 0.2, 'z': 0.3}, 'rpy': [0, 0, 0]},
    ], max_step=0.01, avoid_collisions=False, frame_id='world'))
    assert reply.status_code == 200, reply.json
    request = interface._cartesian_client.call_async.call_args.args[0]
    assert [w.position.y for w in request.waypoints] == [0.0, 0.2]
    assert request.waypoints[0].orientation.w == 1.0
    assert (request.max_step, request.avoid_collisions, request.header.frame_id) == (0.01, False, 'world')


def test_incomplete_path_is_failure_without_plan(setup):
    lease = MagicMock()
    lease.enabled = True
    interface, client = setup(path_response(fraction=0.5), lease)
    reply = client.post('/moveit/plan-cartesian', json=body(**TARGET))
    assert reply.status_code == 422
    assert reply.json['success'] is False and reply.json['error_name'] == 'PATH_INCOMPLETE'
    assert '50.0%' in reply.json['error'] and reply.json['fraction'] == 0.5
    assert reply.json['plan_id'] is None and reply.json['trajectory']['points'] == []
    lease.begin_plan.assert_called_once()
    lease.finish_plan.assert_called_once_with(False)

    interface._cartesian_client.call_async.return_value = completed(path_response(fraction=0.5))
    partial = client.post('/moveit/plan-cartesian', json=body(**TARGET, min_fraction=0.4))
    assert partial.status_code == 200 and partial.json['fraction'] == 0.5


def test_joint_jump_is_rejected(setup):
    interface, client = setup(path_response(jump_at=20, jump=1.5))
    reply = client.post('/moveit/plan-cartesian', json=body(**TARGET))
    assert reply.status_code == 422 and reply.json['error_name'] == 'JOINT_JUMP'
    assert reply.json['max_joint_jump'] > 1.4 and 'rad' in reply.json['error']
    assert reply.json['plan_id'] is None
    interface._cartesian_client.call_async.return_value = completed(path_response(jump_at=20, jump=1.5))
    assert client.post('/moveit/plan-cartesian', json=body(**TARGET, jump_threshold=2.0)).status_code == 200


def test_service_error_and_empty_path(setup):
    interface, client = setup(path_response(error=-10, fraction=0.0))
    reply = client.post('/moveit/plan-cartesian', json=body(**TARGET))
    assert reply.status_code == 422 and reply.json['error_name'] == 'START_STATE_IN_COLLISION'
    interface._cartesian_client.call_async.return_value = completed(path_response(n=1, fraction=1.0))
    assert client.post('/moveit/plan-cartesian', json=body(**TARGET)).json['error_name'] == 'PATH_EMPTY'


def test_joint_order_is_normalized(setup):
    reversed_names = NAMES[::-1]
    response = path_response(names=reversed_names)
    for p in response.solution.joint_trajectory.points:
        p.positions = p.positions[::-1]
    _, client = setup(response)
    reply = client.post('/moveit/plan-cartesian', json=body(**TARGET))
    assert reply.status_code == 200 and reply.json['trajectory']['joint_names'] == NAMES
    assert reply.json['trajectory']['points'][0]['positions'] == BASE.tolist()


@pytest.mark.parametrize('payload', [
    {}, {'position': {'x': 1, 'y': 2}, 'rpy': [0, 0, 0]}, {'position': {'x': 1, 'y': 2, 'z': 3}},
    {**TARGET, 'max_step': 0.5}, {**TARGET, 'speed_factor': 0}, {**TARGET, 'waypoints': []},
    {**TARGET, 'start_joint_positions': [1]}, {**TARGET, 'group': 3},
])
def test_invalid_requests_do_not_reach_moveit(setup, payload):
    lease = MagicMock()
    lease.enabled = True
    interface, client = setup(lease=lease)
    reply = client.post('/moveit/plan-cartesian', json=payload)
    assert reply.status_code == 400 and reply.json['error']
    interface._cartesian_client.call_async.assert_not_called()
    lease.begin_plan.assert_not_called()


def test_missing_service_is_503_and_releases_lease(setup):
    lease = MagicMock()
    lease.enabled = True
    interface, client = setup(lease=lease)
    interface._cartesian_client.wait_for_service.return_value = False
    reply = client.post('/moveit/plan-cartesian', json=body(**TARGET))
    assert reply.status_code == 503
    lease.finish_plan.assert_called_once_with(False)
    assert not interface.is_busy


def test_simulator_table_warning_and_external_start(setup, ros_env):
    _, ros = ros_env
    interface, client = setup()
    interface._external_state = lambda: ({**START}, ([0.5, 0, 0.1], [0.5, 0.5, 0.1]))
    reply = client.post('/moveit/plan-cartesian', json=body(**TARGET))
    assert reply.status_code == 200
    assert 'tavolo' in reply.json['warnings'][0]
    interface._external_state = lambda: ({**START, 'fr3_joint1': 0.5}, None)
    assert client.post('/moveit/plan-cartesian', json=body(**TARGET)).status_code == 400
