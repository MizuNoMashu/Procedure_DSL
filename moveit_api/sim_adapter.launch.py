"""MoveIt planning on a simulator host without building the Franka FCI driver."""
import json
import os
from pathlib import Path

import xacro
from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import ExecuteProcess, Shutdown
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    if (os.environ.get('USE_FAKE_HARDWARE') != 'true'
            or os.environ.get('ROBOT_STATE_URL') != 'http://cobot-sim:8090/state'
            or os.environ.get('MOVEIT_EXECUTOR') not in ('cobot', 'none')):
        raise RuntimeError('Adapter riservato a compose.sim.yaml con esecutore cobot o none')
    model = Path(get_package_share_directory('franka_description')) / 'robots/fr3'
    limits = json.loads(Path('/app/controller_limits.json').read_text())

    def description(kind):
        doc = xacro.process_file(str(model / f'fr3.{kind}.xacro'),
                                 mappings={'hand': 'true', 'ee_id': 'franka_hand'})
        if kind == 'urdf':
            joints = {j.getAttribute('name'): j for j in doc.getElementsByTagName('joint')
                      if j.getAttribute('type') == 'revolute'}
            for i in range(7):
                joint = joints[f'fr3_joint{i+1}']
                bound = joint.getElementsByTagName('limit')[0]
                for key, clamp in [('lower', max), ('upper', min), ('velocity', min)]:
                    value = clamp(float(bound.getAttribute(key)), limits[key][i])
                    bound.setAttribute(key, str(value))
                    if key != 'velocity':
                        for safety in joint.getElementsByTagName('safety_controller'):
                            attr = f'soft_{key}_limit'
                            safety.setAttribute(attr, str(clamp(float(safety.getAttribute(attr)), value)))
        return ParameterValue(doc.toxml(), value_type=str)

    parameters = {
        'robot_description': description('urdf'),
        'robot_description_semantic': description('srdf'),
        'robot_description_kinematics': {'fr3_arm': {
            'kinematics_solver': 'kdl_kinematics_plugin/KDLKinematicsPlugin',
            'kinematics_solver_timeout': 0.1,
            'kinematics_solver_search_resolution': 0.005,
        }},
        'robot_description_planning': {'joint_limits': {
            f'fr3_joint{i}': {'has_acceleration_limits': True, 'max_acceleration': limits['acceleration'][i-1]}
            for i in range(1, 8)
        }},
        'allow_trajectory_execution': False,
        'moveit_controller_manager': 'moveit_simple_controller_manager/MoveItSimpleControllerManager',
        'moveit_manage_controllers': False,
        'planning_pipelines': ['ompl'],
        'default_planning_pipeline': 'ompl',
        'ompl': {
            'planning_plugin': 'ompl_interface/OMPLPlanner',
            'request_adapters': ' '.join('default_planner_request_adapters/' + name for name in (
                'AddTimeOptimalParameterization', 'ResolveConstraintFrames', 'FixWorkspaceBounds',
                'FixStartStateBounds', 'FixStartStateCollision', 'FixStartStatePathConstraints')),
            'planner_configs': {'RRTConnect': {'type': 'geometric::RRTConnect'}},
            'fr3_arm': {'planner_configs': ['RRTConnect'], 'default_planner_config': 'RRTConnect'},
        },
    }
    return LaunchDescription([
        Node(package='moveit_ros_move_group', executable='move_group', output='screen',
             namespace=os.getenv('MOVEIT_NS') or '/', parameters=[parameters],
             remappings=[('joint_states', '/joint_states')], on_exit=Shutdown()),
        ExecuteProcess(cmd=['python3', '/app/app.py'], output='screen', on_exit=Shutdown()),
    ])
