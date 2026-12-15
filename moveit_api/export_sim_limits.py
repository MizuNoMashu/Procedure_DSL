"""Build-time defaults for the FR3 controller embedded in the simulator image."""
import json
from pathlib import Path

from franka_controller.trajectory_validation import (
    FR3_Q_MIN, FR3_Q_MAX, FR3_DQ_MAX, FR3_DDQ_MAX, ValidationLimits,
)

limits = ValidationLimits.from_env()
Path('/app/controller_limits.json').write_text(json.dumps({
    'lower': (FR3_Q_MIN + limits.joint_margin).tolist(),
    'upper': (FR3_Q_MAX - limits.joint_margin).tolist(),
    'velocity': (FR3_DQ_MAX * limits.velocity_fraction).tolist(),
    'acceleration': (FR3_DDQ_MAX * limits.acceleration_fraction).tolist(),
}))
