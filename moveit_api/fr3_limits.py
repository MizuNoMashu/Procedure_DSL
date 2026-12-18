"""
Limiti cinematici FR3 del progetto, senza dipendenze da ROS né da numpy.

Copia manuale di cobot/src/franka_controller/kinematics.py (FR3_Q_MIN,
FR3_Q_MAX, FR3_DQ_MAX) e trajectory_validation.py (FR3_DDQ_MAX): l'immagine
moveit_api non contiene il pacchetto cobot. tests/test_joint_limits.py
confronta queste costanti con i sorgenti del controller quando sono presenti.
"""

FR3_JOINT_NAMES = tuple(f"fr3_joint{i}" for i in range(1, 8))

FR3_Q_MIN = (-2.7437, -1.7837, -2.9007, -3.0421, -2.8065, 0.5445, -3.0159)
FR3_Q_MAX = (2.7437, 1.7837, 2.9007, -0.1518, 2.8065, 4.5169, 3.0159)
FR3_DQ_MAX = (2.62, 2.62, 2.62, 2.62, 5.26, 4.18, 5.26)
FR3_DDQ_MAX = (10.0,) * 7

_PARAM_PREFIX = "robot_description_planning.joint_limits"


def acceleration_param_names(joint_names) -> list:
    """Parametri di move_group da leggere per sapere se le accelerazioni sono definite."""
    return [
        f"{_PARAM_PREFIX}.{joint}.{key}"
        for joint in joint_names
        for key in ("has_acceleration_limits", "max_acceleration")
    ]


def acceleration_limits_status(values: dict, joint_names) -> dict:
    """
    Stato dei limiti di accelerazione di MoveIt dai parametri di move_group.

    `values` associa il nome del parametro al valore Python (None = non impostato).
    Un giunto è definito solo con has_acceleration_limits true e max_acceleration > 0.
    """
    missing = []
    for joint in joint_names:
        enabled = values.get(f"{_PARAM_PREFIX}.{joint}.has_acceleration_limits")
        maximum = values.get(f"{_PARAM_PREFIX}.{joint}.max_acceleration")
        if enabled is not True or isinstance(maximum, bool) or not isinstance(maximum, (int, float)) or not maximum > 0:
            missing.append(joint)
    if not missing:
        return {"defined": True, "missing_joints": [], "message": None}
    return {
        "defined": False,
        "missing_joints": missing,
        "message": (
            f"MoveIt: limiti di accelerazione non definiti per i giunti {', '.join(missing)}; "
            "MoveIt usa 1 rad/s² di default: i tempi dei piani non sono affidabili."
        ),
    }
