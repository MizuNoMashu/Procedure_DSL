"""Verify that the ROS driver owns FCI only for a plan-and-execute task."""

from pathlib import Path
from unittest.mock import MagicMock
import pytest


READY_Q = [0.0, -0.774335, 0.0, -2.0, 0.0, 1.6, 0.8]


def joint_state(q):
    return {"name": [f"fr3_joint{i}" for i in range(1, 8)] + ["fr3_finger_joint1"],
            "position": list(q) + [0.0], "velocity": [0.0] * 8}


@pytest.mark.parametrize('executor', ['ros', 'cobot'])
def test_hardware_lease_returns_fci_to_cobot(monkeypatch, executor):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    monkeypatch.setenv("MOVEIT_DRIVER_LAZY", "true")
    monkeypatch.setenv("MOVEIT_EXECUTOR", "ros")
    monkeypatch.setenv("USE_FAKE_HARDWARE", "false")
    monkeypatch.setenv("COBOT_DELEGATION_URL", "http://127.0.0.1:5001/api/robot/moveit-lease")

    import task_lease

    class Process:
        pid = 1234
        returncode = None

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            self.returncode = 0
            return self.returncode

    interface = MagicMock()
    interface.discover.return_value = True
    interface.action_servers_ready.return_value = True
    interface.latest_joint_state.return_value = joint_state(READY_Q)
    ros_node = MagicMock()
    ros_node.get_node_names_and_namespaces.return_value = [("controller_manager", "")]

    lease = task_lease.MoveItTaskLease(interface, ros_node)
    def post_json(url, payload):
        if url.endswith("/acquire"):
            return {"lease_id": payload["lease_id"], "robot_ip": "172.16.0.2"}
        return {"status": "connected"}

    lease._post_json = MagicMock(side_effect=post_json)
    monkeypatch.setattr(task_lease.subprocess, "Popen", MagicMock(return_value=Process()))
    kill_process_group = MagicMock()
    monkeypatch.setattr(task_lease.os, "killpg", kill_process_group)

    lease.begin_plan()
    assert lease.status_dict()["fci_owner"] == "moveit"
    lease.finish_plan(keep_lease=True)
    assert lease.status_dict()["lease_state"] == "plan_pending"

    if executor == 'cobot':
        interface.policy.take.side_effect = ValueError('piano obsoleto')
        with pytest.raises(ValueError):
            lease.handoff('old')
        assert lease.status_dict()['fci_owner'] == 'moveit'
        interface.policy.take.side_effect = None
        lease.handoff('valid')
        interface.policy.take.assert_called_with('valid')
        with pytest.raises(RuntimeError):
            lease.handoff('valid')
    else:
        lease.begin_execution('valid')
        lease.finish_execution()

    assert lease.status_dict()["fci_owner"] == "cobot"
    assert lease.status_dict()["task_lease_active"] is False
    assert kill_process_group.call_count == 1
    acquire_call, release_call = lease._post_json.call_args_list
    assert acquire_call.args[0] == (
        "http://127.0.0.1:5001/api/robot/moveit-lease/acquire"
    )
    assert release_call.args == (
        "http://127.0.0.1:5001/api/robot/moveit-lease/release",
        acquire_call.args[1],
    )


def test_unready_driver_restores_cobot_connection(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    monkeypatch.setenv("MOVEIT_DRIVER_LAZY", "true")
    monkeypatch.setenv("MOVEIT_EXECUTOR", "ros")
    monkeypatch.setenv("USE_FAKE_HARDWARE", "false")
    monkeypatch.setenv("COBOT_DELEGATION_URL", "http://127.0.0.1:5001/api/robot/moveit-lease")
    monkeypatch.setenv("MOVEIT_DRIVER_START_TIMEOUT", "0.01")

    import task_lease

    class Process:
        pid = 4321
        returncode = None

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            self.returncode = 0
            return self.returncode

    interface = MagicMock()
    interface.discover.return_value = False
    ros_node = MagicMock()
    lease = task_lease.MoveItTaskLease(interface, ros_node)
    def post_json(url, payload):
        if url.endswith("/acquire"):
            return {"lease_id": payload["lease_id"], "robot_ip": "172.16.0.2"}
        return {"status": "connected"}

    lease._post_json = MagicMock(side_effect=post_json)
    monkeypatch.setattr(task_lease.subprocess, "Popen", MagicMock(return_value=Process()))
    monkeypatch.setattr(task_lease.os, "killpg", MagicMock())
    monkeypatch.setattr(task_lease.time, "sleep", lambda _seconds: None)

    try:
        lease.begin_plan()
    except TimeoutError:
        pass
    else:
        raise AssertionError("l'avvio MoveIt non pronto deve fallire esplicitamente")

    assert lease.status_dict()["fci_owner"] == "cobot"
    assert lease.status_dict()["task_lease_active"] is False
    assert lease._post_json.call_count == 2


def test_unknown_execution_outcome_keeps_ros_owner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    monkeypatch.setenv("MOVEIT_DRIVER_LAZY", "true")
    monkeypatch.setenv("MOVEIT_EXECUTOR", "ros")
    monkeypatch.setenv("USE_FAKE_HARDWARE", "true")

    import task_lease

    class Process:
        def poll(self):
            return None

    lease = task_lease.MoveItTaskLease(MagicMock(), MagicMock())
    lease._process = Process()
    lease._busy = True

    lease.finish_execution(result_known=False)

    status = lease.status_dict()
    assert status["driver_active"] is True
    assert status["task_lease_active"] is True
    assert status["lease_state"] == "execution_uncertain"
    with pytest.raises(RuntimeError):
        lease.begin_plan()
    with pytest.raises(RuntimeError):
        lease.begin_execution('stale')
    with pytest.raises(RuntimeError):
        lease.handoff('stale')
    lease._expire_plan()
    assert lease.status_dict()['lease_state'] == 'execution_uncertain'


def hardware_lease(monkeypatch, acquire_extra=None, hardware="false"):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    monkeypatch.setenv("MOVEIT_DRIVER_LAZY", "true")
    monkeypatch.setenv("MOVEIT_EXECUTOR", "ros")
    monkeypatch.setenv("USE_FAKE_HARDWARE", hardware)
    monkeypatch.setenv("COBOT_DELEGATION_URL", "http://127.0.0.1:5001/api/robot/moveit-lease")

    import task_lease

    interface = MagicMock()
    interface.discover.return_value = True
    interface.action_servers_ready.return_value = True
    ros_node = MagicMock()
    ros_node.get_node_names_and_namespaces.return_value = [("controller_manager", "")]
    lease = task_lease.MoveItTaskLease(interface, ros_node)
    lease._post_json = MagicMock(
        return_value={"lease_id": "x", "robot_ip": "172.16.0.2", **(acquire_extra or {})}
    )
    return lease, interface


def acquire(lease):
    lease._post_json.return_value["lease_id"] = "x"
    lease._post_json.side_effect = lambda url, payload: {**lease._post_json.return_value, "lease_id": payload["lease_id"]}
    lease._acquire_cobot()


def test_hardware_waits_for_joint_states_from_robot(monkeypatch):
    """Il primo /joint_states (tutto a zero da joint_state_publisher) non rende pronto il driver."""
    lease, interface = hardware_lease(monkeypatch, {"joint_positions": READY_Q})
    acquire(lease)

    interface.latest_joint_state.return_value = joint_state([0.0] * 7)
    assert lease._driver_ready() is False
    interface.latest_joint_state.return_value = joint_state([0.0, 0.0, 0.0, -2.0, 0.0, 1.6, 0.8])
    assert lease._driver_ready() is False
    interface.latest_joint_state.return_value = joint_state(READY_Q)
    assert lease._driver_ready() is True
    interface.latest_joint_state.return_value = joint_state([q + 0.04 for q in READY_Q])
    assert lease._driver_ready() is True
    interface.latest_joint_state.return_value = joint_state([q + 0.06 for q in READY_Q])
    assert lease._driver_ready() is False


def test_hardware_rejects_incomplete_or_missing_joint_states(monkeypatch):
    lease, interface = hardware_lease(monkeypatch, {"joint_positions": READY_Q})
    acquire(lease)
    interface.latest_joint_state.return_value = {"name": ["fr3_joint1"], "position": [0.0]}
    assert lease._driver_ready() is False
    interface.latest_joint_state.return_value = None
    assert lease._driver_ready() is False


@pytest.mark.parametrize("extra", [{}, {"joint_positions": None}, {"joint_positions": [1, 2, 3]},
                                   {"joint_positions": ["a"] * 7}, {"joint_positions": [float("nan")] * 7}])
def test_hardware_without_cobot_pose_requires_plausible_state(monkeypatch, extra):
    lease, interface = hardware_lease(monkeypatch, extra)
    acquire(lease)
    assert lease._cobot_joint_positions is None
    interface.latest_joint_state.return_value = joint_state([0.0] * 7)
    assert lease._driver_ready() is False
    # il giunto 4 a 0 è fuori dai limiti FR3: stato di joint_state_publisher, non del robot
    interface.latest_joint_state.return_value = joint_state([0.0, -0.77, 0.0, 0.0, 0.0, 1.6, 0.8])
    assert lease._driver_ready() is False
    interface.latest_joint_state.return_value = joint_state(READY_Q)
    assert lease._driver_ready() is True


def test_fake_hardware_ready_at_first_joint_state(monkeypatch):
    lease, interface = hardware_lease(monkeypatch, hardware="true")
    interface.latest_joint_state.return_value = joint_state([0.0] * 7)
    assert lease._driver_ready() is True
    interface.latest_joint_state.return_value = None
    assert lease._driver_ready() is False


def test_cobot_pose_is_forgotten_after_release(monkeypatch):
    lease, _ = hardware_lease(monkeypatch, {"joint_positions": READY_Q})
    acquire(lease)
    assert lease._cobot_joint_positions == READY_Q
    lease._post_json.side_effect = lambda url, payload: {"status": "connected"}
    lease._release_locked()
    assert lease._cobot_joint_positions is None
