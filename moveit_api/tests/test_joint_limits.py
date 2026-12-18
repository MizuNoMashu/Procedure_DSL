"""Limiti FR3 passati a move_group: yaml, costanti e collegamento nel launch upstream."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COBOT_SRC = ROOT.parent / "cobot" / "src" / "franka_controller"


@pytest.fixture
def limits(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    import fr3_limits
    return fr3_limits


def test_yaml_has_acceleration_limits_for_all_joints(limits):
    yaml = pytest.importorskip("yaml")
    joints = yaml.safe_load((ROOT / "joint_limits.yaml").read_text())["joint_limits"]
    assert list(joints) == list(limits.FR3_JOINT_NAMES)
    for i, name in enumerate(limits.FR3_JOINT_NAMES):
        joint = joints[name]
        assert joint["has_acceleration_limits"] is True
        assert joint["max_acceleration"] == limits.FR3_DDQ_MAX[i]
        assert joint["has_velocity_limits"] is True
        assert joint["max_velocity"] == limits.FR3_DQ_MAX[i]
        assert joint["has_position_limits"] is True
        assert (joint["min_position"], joint["max_position"]) == (limits.FR3_Q_MIN[i], limits.FR3_Q_MAX[i])
        assert isinstance(joint["max_acceleration"], float)


@pytest.mark.skipif(not COBOT_SRC.is_dir(), reason="sorgenti del controller Cobot non presenti")
def test_constants_match_cobot_controller(limits):
    kinematics = (COBOT_SRC / "kinematics.py").read_text()
    validation = (COBOT_SRC / "trajectory_validation.py").read_text()

    def array(text, name):
        body = re.search(rf"^{name} = np\.array\(\[([^\]]*)\]\)", text, re.M).group(1)
        return tuple(float(v) for v in body.split(","))

    assert limits.FR3_Q_MIN == array(kinematics, "FR3_Q_MIN")
    assert limits.FR3_Q_MAX == array(kinematics, "FR3_Q_MAX")
    assert limits.FR3_DQ_MAX == array(kinematics, "FR3_DQ_MAX")
    assert limits.FR3_DDQ_MAX == (float(re.search(r"^FR3_DDQ_MAX = np\.full\(7, ([\d.]+)\)", validation, re.M).group(1)),) * 7


UPSTREAM_LAUNCH = """\
    kinematics_yaml = load_yaml(
        'franka_fr3_moveit_config', 'config/kinematics.yaml'
    )
    run_move_group_node = Node(
        parameters=[
            robot_description,
            robot_description_semantic,
            kinematics_yaml,
            ompl_planning_pipeline_config,
            trajectory_execution,
        ],
    )
    rviz_node = Node(
        parameters=[
            robot_description,
            ompl_planning_pipeline_config,
            kinematics_yaml,
        ],
    )
"""


def test_launch_patch_passes_limits_to_move_group_only(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    import apply_joint_limits

    patched = apply_joint_limits.patch_launch(UPSTREAM_LAUNCH)
    assert "'config/joint_limits.yaml'" in patched
    assert patched.count("            robot_description_planning,\n") == 1
    assert patched.index("robot_description_planning,") < patched.index("rviz_node")
    assert apply_joint_limits.patch_launch(patched) == patched
    compile("def generate_launch_description():\n" + patched, "launch", "exec")
    with pytest.raises(ValueError):
        apply_joint_limits.patch_launch("def generate_launch_description(): pass")


def test_apply_copies_yaml_and_patches_launch(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT))
    import apply_joint_limits

    (tmp_path / "launch").mkdir()
    (tmp_path / "config").mkdir()
    (tmp_path / "launch" / "moveit.launch.py").write_text(UPSTREAM_LAUNCH)
    apply_joint_limits.apply(tmp_path, ROOT / "joint_limits.yaml")
    assert (tmp_path / "config" / "joint_limits.yaml").read_text() == (ROOT / "joint_limits.yaml").read_text()
    assert "robot_description_planning" in (tmp_path / "launch" / "moveit.launch.py").read_text()
