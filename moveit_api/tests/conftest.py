"""Fixture comuni: moveit_client.interface importato con i messaggi ROS sostituiti da stub."""
import importlib
import sys
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

ROS_MODULES = ['rclpy.action', 'rclpy.node', 'geometry_msgs.msg', 'moveit_msgs.action',
               'moveit_msgs.msg', 'moveit_msgs.srv', 'rcl_interfaces.srv', 'sensor_msgs.msg',
               'shape_msgs.msg', 'std_msgs.msg', 'trajectory_msgs.msg', 'builtin_interfaces.msg']


def completed(value):
    future = Future()
    future.set_result(value)
    return future


@pytest.fixture
def ros_env(monkeypatch):
    """(routes, interface module, MagicMock-free stubs) con MOVEIT_EXECUTOR=ros."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    monkeypatch.setenv('MOVEIT_EXECUTOR', 'ros')
    monkeypatch.delenv('ROBOT_STATE_URL', raising=False)
    with patch.dict(sys.modules, {name: MagicMock() for name in ROS_MODULES}):
        api = importlib.import_module('routes')
        ros = importlib.import_module('moveit_client.interface')
        ros.MoveItErrorCodes.SUCCESS = 1
        ros.ActionClient.side_effect = lambda *_: MagicMock()
        for name in ('Pose', 'Point', 'Quaternion', 'Header', 'JointState', 'RobotState',
                     'JointTrajectory', 'JointTrajectoryPoint', 'Duration'):
            setattr(ros, name, NS)
        ros.RobotTrajectory = NS
        ros.ExecuteTrajectory.Goal.side_effect = NS
        ros.GetCartesianPath.Request.side_effect = lambda: NS(start_state=NS())
        ros.GetPositionFK.Request.side_effect = lambda: NS()
        yield api, ros


@pytest.fixture
def client_for(ros_env):
    api, ros = ros_env

    def build(interface, lease=None):
        app = Flask(__name__)
        api.init_routes(interface, lease)
        app.register_blueprint(api.moveit_bp)
        return app.test_client()

    return build
