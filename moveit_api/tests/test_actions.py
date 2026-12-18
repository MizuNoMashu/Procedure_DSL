"""Exercise HTTP -> action dispatch without installing ROS or commanding hardware."""
import importlib
import sys
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

from flask import Flask


def completed(value):
    future = Future()
    future.set_result(value)
    return future


def test_ros_execution(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    monkeypatch.setenv('MOVEIT_EXECUTOR', 'ros')
    monkeypatch.delenv('ROBOT_STATE_URL', raising=False)
    modules = ['rclpy.action', 'rclpy.node', 'geometry_msgs.msg', 'moveit_msgs.action',
               'moveit_msgs.msg', 'moveit_msgs.srv', 'rcl_interfaces.srv', 'sensor_msgs.msg',
               'shape_msgs.msg', 'std_msgs.msg', 'trajectory_msgs.msg', 'builtin_interfaces.msg']
    with patch.dict(sys.modules, {name: MagicMock() for name in modules}):
        api = importlib.import_module('routes')
        ros = importlib.import_module('moveit_client.interface')
        ros.MoveItErrorCodes.SUCCESS = 1
        ros.ActionClient.side_effect = lambda *_: MagicMock()
        ros.ExecuteTrajectory.Goal.side_effect = NS
        interface = ros.MoveItInterface(MagicMock())
        interface._srdf = MagicMock()
        app = Flask(__name__)
        api.init_routes(interface)
        app.register_blueprint(api.moveit_bp)
        client = app.test_client()
        result = NS(error_code=NS(val=1), planned_trajectory=NS(joint_trajectory=NS(
            joint_names=['joint'], points=[NS(positions=[.2], velocities=[0], accelerations=[0],
                                               time_from_start=NS(sec=1, nanosec=0))])))
        handle = NS(accepted=True, get_result_async=lambda: completed(NS(result=result)))
        planner = interface._move_action_client.send_goal_async
        executor = interface._execute_client.send_goal_async
        planner.return_value = executor.return_value = completed(handle)
        plan = client.post('/moveit/plan-joint', json={'group': 'arm', 'joint_positions': {'joint': .2}})
        assert plan.status_code == 200, plan.json
        assert planner.call_args.args[0].planning_options.plan_only is True
        executor.assert_not_called()
        body = {'plan_id': plan.json['plan_id']}
        assert client.post('/moveit/execute', json=body).status_code == 200
        assert executor.call_args.args[0].trajectory is result.planned_trajectory
        assert client.post('/moveit/execute', json=body).status_code == 409
        executor.assert_called_once()

        lease = MagicMock()
        lease.enabled = True
        interface._srdf = None
        lease.begin_plan.side_effect = lambda: setattr(interface, '_srdf', MagicMock())
        api.init_routes(interface, lease)
        leased_plan = client.post(
            '/moveit/plan-joint',
            json={'group': 'arm', 'joint_positions': {'joint': .3}},
        )
        assert leased_plan.status_code == 200, leased_plan.json
        lease.begin_plan.assert_called_once()
        lease.finish_plan.assert_called_once_with(True)
        assert client.post(
            '/moveit/execute',
            json={'plan_id': leased_plan.json['plan_id']},
        ).status_code == 200
        lease.begin_execution.assert_called_once_with(leased_plan.json['plan_id'])
        assert client.post('/moveit/handoff', json={'plan_id':'selected'}).status_code == 200
        lease.handoff.assert_called_once_with('selected')
        lease.finish_execution.assert_called_once_with(result_known=True)

        monkeypatch.setenv('MOVEIT_EXECUTOR', 'cobot')
        monkeypatch.setenv('ROBOT_STATE_URL', 'http://cobot-sim:8090/state')
        sim = ros.MoveItInterface(MagicMock())
        sim._srdf = MagicMock()
        api.init_routes(sim)
        sim._move_action_client.send_goal_async.return_value = completed(handle)
        with patch.object(ros.urllib.request, 'urlopen') as reader:
            reader.return_value.__enter__.return_value.read.return_value = (
                b'{"q":[0,0,0,-2,0,1.5,0],"age_sec":0.01,"contact_z":0.2,"table_bounds":[0.2,0.8,-0.4,0.4,0.1]}'
            )
            payload = {'group':'arm', 'joint_positions':{'fr3_joint1':.2}, 'start_joint_positions':{'fr3_joint1':0}}
            assert client.post('/moveit/plan-joint', json=payload).status_code == 200
            goal = sim._move_action_client.send_goal_async.call_args.args[0]
            assert len(goal.planning_options.planning_scene_diff.world.collision_objects) == 1
            assert abs(ros.Point.call_args.kwargs['z'] - .15) < 1e-9
            reader.side_effect = OSError('offline')
            assert client.post('/moveit/plan-joint', json=payload).status_code == 503
            sim._move_action_client.send_goal_async.assert_called_once()
            assert client.post('/moveit/execute', json=body).status_code == 403
