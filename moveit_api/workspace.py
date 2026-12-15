"""Simulator measurements in fr3_link0 (metres, radians)."""
import math
import secrets
import time


class ExecutionPolicy:
    """Access serialized by the planning lock. Only the latest ROS plan is valid."""
    def __init__(self, mode, external, ttl):
        if mode not in ('none', 'cobot', 'ros') or not 0 < ttl <= 3600:
            raise ValueError('Controllare MOVEIT_EXECUTOR e MOVEIT_PLAN_TTL')
        if external and mode == 'ros':
            raise ValueError('Il simulatore esterno richiede MOVEIT_EXECUTOR=cobot o none')
        self.mode, self.ttl = mode, ttl
        self.pending = None

    def store(self, trajectory):
        self.pending = None
        if self.mode == 'ros' and trajectory is not None:
            token = secrets.token_urlsafe(24)
            self.pending = (token, time.monotonic()+self.ttl, trajectory)
            return token

    def validate(self, token):
        if not self.pending or self.pending[0] != token or time.monotonic() >= self.pending[1]:
            raise ValueError('Piano non valido, già usato o scaduto: ripianificare')

    def take(self, token):
        self.validate(token)
        trajectory = self.pending[2]
        self.pending = None
        return trajectory


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def snapshot(data):
    if not isinstance(data, dict):
        raise ValueError('stato simulatore non valido')
    age = data.get('age_sec')
    if not finite(age) or not 0 <= age <= 1:
        raise ValueError('telemetria simulatore assente o scaduta')
    q = data.get('q')
    if not isinstance(q, list) or len(q) != 7 or not all(map(finite, q)):
        raise ValueError('attesi 7 giunti FR3 finiti')
    z = data['contact_z']
    if z is not None and (not finite(z) or not -.5 <= z <= 1.5):
        raise ValueError('contact_z non valida')
    joints = {f'fr3_joint{i}': float(v) for i, v in enumerate(q, 1)}
    if 'gripper_width' in data:
        width = data['gripper_width']
        if not finite(width) or not 0 <= width <= .08:
            raise ValueError('Apertura gripper non valida')
        joints.update(fr3_finger_joint1=width/2, fr3_finger_joint2=width/2)
    return joints, z


def table_box(z, bounds):
    if z is None:
        return None
    if not finite(z):
        raise ValueError('Quota del piano non valida')
    x0, x1, y0, y1, thickness = map(float, bounds.split(',') if isinstance(bounds, str) else bounds)
    if not all(map(math.isfinite, (x0, x1, y0, y1, thickness))) or x0 >= x1 or y0 >= y1 or thickness <= 0:
        raise ValueError('SIM_TABLE_BOUNDS: attesi xmin,xmax,ymin,ymax,spessore in metri')
    return ([(x0+x1)/2, (y0+y1)/2, z-thickness/2], [x1-x0, y1-y0, thickness])
