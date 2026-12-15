"""Check startup routing without starting a robot or touching running containers."""
import os
from pathlib import Path
import subprocess


def launch(tmp_path, *args, arch='x86_64', active=''):
    docker = tmp_path / 'docker'
    docker.write_text('''#!/bin/sh
case "$1" in
  info) echo "$ARCH" ;;
  ps) echo "$ACTIVE" ;;
  compose) echo "$@" ;;
  *) exit 99 ;;
esac
''')
    docker.chmod(0o755)
    script = Path(__file__).resolve().parents[1] / 'start.sh'
    return subprocess.run(['sh', str(script), *args], cwd=tmp_path, text=True, capture_output=True,
                          env=dict(os.environ, PATH=f'{tmp_path}:{os.environ["PATH"]}', ARCH=arch, ACTIVE=active))


def test_sim_adapter_only_on_arm(tmp_path):
    arm = launch(tmp_path, 'sim', arch='aarch64')
    assert arm.returncode == 0 and 'compose.sim.arm64.yaml' in arm.stdout
    linux = launch(tmp_path, 'sim')
    assert linux.returncode == 0 and 'compose.sim.yaml' in linux.stdout and 'arm64' not in linux.stdout
    assert 'compose.ros.yaml' not in arm.stdout + linux.stdout


def test_real_requires_explicit_mode(tmp_path):
    real = launch(tmp_path, 'real')
    assert real.returncode == 0 and 'compose.ros.yaml' in real.stdout
    assert '--no-deps' in real.stdout and 'ui cobot moveit' in real.stdout
    assert 'compose.sim' not in real.stdout
    for args in [(), ('planner',), ('real', 'sim')]:
        assert launch(tmp_path, *args).returncode != 0
    assert launch(tmp_path, 'real', arch='arm64').returncode != 0


def test_no_switch_while_other_stack_runs(tmp_path):
    assert launch(tmp_path, 'real', active='procedure-cobot-sim').returncode != 0
    assert launch(tmp_path, 'sim', active='procedure-cobot').returncode != 0
    assert launch(tmp_path, 'sim', active='procedure-cobot-sim').returncode == 0
