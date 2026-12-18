"""
Installa joint_limits.yaml in franka_fr3_moveit_config e lo passa a move_group.

Il launch upstream (moveit.launch.py) non imposta robot_description_planning:
senza di esso MoveIt usa 1 rad/s^2 come accelerazione di default. Va eseguito
nel Dockerfile PRIMA di colcon build:

    python3 apply_joint_limits.py /franka_ros2_ws/src/franka_fr3_moveit_config

Fallisce con codice di uscita diverso da zero se il launch upstream non ha la
forma attesa, per non produrre un'immagine che ignora i limiti in silenzio.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

MARKER = "robot_description_planning"

_LOAD_ANCHOR = (
    "    kinematics_yaml = load_yaml(\n"
    "        'franka_fr3_moveit_config', 'config/kinematics.yaml'\n"
    "    )\n"
)
_LOAD_PATCH = (
    "\n"
    "    # Limiti di giunto FR3 (apply_joint_limits.py di moveit_api)\n"
    "    robot_description_planning = {\n"
    "        'robot_description_planning': load_yaml(\n"
    "            'franka_fr3_moveit_config', 'config/joint_limits.yaml'\n"
    "        )\n"
    "    }\n"
)

_PARAMS_ANCHOR = (
    "            kinematics_yaml,\n"
    "            ompl_planning_pipeline_config,\n"
    "            trajectory_execution,\n"
)
_PARAMS_PATCH = (
    "            kinematics_yaml,\n"
    "            robot_description_planning,\n"
    "            ompl_planning_pipeline_config,\n"
    "            trajectory_execution,\n"
)


def patch_launch(text: str) -> str:
    """Restituisce il launch con i limiti di giunto collegati a move_group."""
    if MARKER in text:
        return text
    if text.count(_LOAD_ANCHOR) != 1 or text.count(_PARAMS_ANCHOR) != 1:
        raise ValueError(
            "moveit.launch.py upstream diverso dal previsto: "
            "aggiornare apply_joint_limits.py"
        )
    text = text.replace(_LOAD_ANCHOR, _LOAD_ANCHOR + _LOAD_PATCH)
    return text.replace(_PARAMS_ANCHOR, _PARAMS_PATCH)


def apply(package_dir: Path, limits_file: Path) -> None:
    launch = package_dir / "launch" / "moveit.launch.py"
    patched = patch_launch(launch.read_text())
    shutil.copyfile(limits_file, package_dir / "config" / "joint_limits.yaml")
    launch.write_text(patched)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("uso: apply_joint_limits.py <franka_fr3_moveit_config>")
    try:
        apply(Path(sys.argv[1]), Path(__file__).with_name("joint_limits.yaml"))
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
