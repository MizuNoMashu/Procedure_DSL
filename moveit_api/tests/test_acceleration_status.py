"""Campo acceleration_limits di /moveit/status, con lettura dei parametri simulata."""
import threading
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest

from conftest import completed

NAMES = [f'fr3_joint{i}' for i in range(1, 8)]
PREFIX = 'robot_description_planning.joint_limits'


def params(missing=(), accel=10.0):
    values = {}
    for joint in NAMES:
        defined = joint not in missing
        values[f'{PREFIX}.{joint}.has_acceleration_limits'] = defined or None
        values[f'{PREFIX}.{joint}.max_acceleration'] = accel if defined else None
    return values


@pytest.fixture
def make(ros_env, client_for):
    _, ros = ros_env

    def build(reader, lease=None):
        interface = ros.MoveItInterface(MagicMock())
        interface._read_move_group_params = reader
        return interface, client_for(interface, lease)

    return build


def wait(interface):
    thread = interface._accel_thread
    if thread is not None:
        thread.join(2)


def test_defined_limits(make):
    interface, client = make(lambda names: params())
    assert interface.status_dict()['acceleration_limits']['defined'] is None  # lettura in background
    wait(interface)
    assert client.get('/moveit/status').json['acceleration_limits'] == {
        'defined': True, 'missing_joints': [], 'message': None}


def test_missing_limits_message(make):
    interface, client = make(lambda names: params(missing=NAMES))
    interface.status_dict()
    wait(interface)
    status = client.get('/moveit/status').json['acceleration_limits']
    assert status['defined'] is False and status['missing_joints'] == NAMES
    assert status['message'].startswith('MoveIt: limiti di accelerazione non definiti per i giunti fr3_joint1')
    assert '1 rad/s²' in status['message'] and 'non sono affidabili' in status['message']


@pytest.mark.parametrize('values', [
    {**params(), f'{PREFIX}.fr3_joint3.max_acceleration': 0.0},
    {**params(), f'{PREFIX}.fr3_joint3.has_acceleration_limits': False},
    {k: v for k, v in params().items() if 'joint3' not in k},
])
def test_partial_limits_list_only_missing_joints(make, values):
    interface, _ = make(lambda names: values)
    interface._refresh_acceleration_limits()
    status = interface.acceleration_limits()
    assert status['defined'] is False and status['missing_joints'] == ['fr3_joint3']
    assert 'fr3_joint3;' in status['message']


def test_unreadable_is_unknown_and_retried_later(make, monkeypatch, ros_env):
    _, ros = ros_env
    calls = []

    def reader(names):
        calls.append(names)
        if len(calls) == 1:
            raise TimeoutError('move_group assente')
        return params()

    interface, client = make(reader)
    now = [100.0]
    monkeypatch.setattr(ros.time, 'monotonic', lambda: now[0])
    interface.status_dict()
    wait(interface)
    assert client.get('/moveit/status').json['acceleration_limits'] == {
        'defined': None, 'missing_joints': [], 'message': None}
    assert len(calls) == 1  # nessun nuovo tentativo prima di _ACCEL_RETRY_SEC
    now[0] += 6
    interface.status_dict()
    wait(interface)
    assert interface.acceleration_limits()['defined'] is True
    interface.status_dict()
    interface.status_dict()
    assert len(calls) == 2  # in cache dopo il primo successo


def test_status_never_blocks_on_slow_move_group(make):
    release = threading.Event()
    interface, _ = make(lambda names: release.wait(5) and params())
    assert interface.status_dict()['acceleration_limits']['defined'] is None
    assert interface.status_dict()['acceleration_limits']['defined'] is None  # un solo thread alla volta
    release.set()
    wait(interface)
    assert interface.status_dict()['acceleration_limits']['defined'] is True


def test_status_with_task_lease_includes_field(make):
    lease = MagicMock()
    lease.enabled = True
    lease.status_dict.return_value = {'driver_active': False, 'lease_state': 'idle'}
    interface, client = make(lambda names: params(missing=['fr3_joint7']), lease)
    interface.status_dict()
    wait(interface)
    body = client.get('/moveit/status').json
    assert body['lease_state'] == 'idle' and body['acceleration_limits']['missing_joints'] == ['fr3_joint7']


def test_real_reader_converts_parameter_values(ros_env):
    _, ros = ros_env
    interface = ros.MoveItInterface(MagicMock())
    interface._get_params_client = MagicMock()
    interface._get_params_client.wait_for_service.return_value = True
    values = [NS(type=1, bool_value=True), NS(type=3, double_value=10.0),
              NS(type=0), NS(type=2, integer_value=4)]
    interface._get_params_client.call_async.return_value = completed(NS(values=values))
    names = ['a', 'b', 'c', 'd']
    assert interface._read_move_group_params(names) == {'a': True, 'b': 10.0, 'c': None, 'd': 4}
    interface._get_params_client.wait_for_service.return_value = False
    with pytest.raises(ros.MoveItNotReadyError):
        interface._read_move_group_params(names)
