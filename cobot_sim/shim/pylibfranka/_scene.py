"""
Scena del simulatore: oggetti afferrabili, piani di appoggio e fori filettati.

Tutto è geometria semplificata (nessun motore fisico):

  * oggetti (cube, cylinder, sphere, screw) con una larghezza di presa;
    grasp() riesce solo se il TCP è sull'oggetto, l'asse del tool è allineato
    e la larghezza richiesta coincide con quella dell'oggetto (±epsilon);
    l'oggetto afferrato segue la mano;
  * piani di appoggio ("pad") e tavole con un foro ("hole"): la punta
    dell'oggetto afferrato (o il TCP se la mano è vuota) appoggia sul piano;
  * foro: se la vite è centrata (lateral_tol) e dritta (tilt_tol) la punta
    entra nel tratto "pilot" con un attrito costante; oltre il pilot la vite
    scende solo ruotando (filetto: pitch m/giro). Il filetto oppone una coppia
    di attrito e, a fine corsa, una coppia di serraggio che cresce con
    l'angolo in eccesso;
  * convenzione: l'asse z locale di un oggetto punta dalla presa verso la
    punta (come lo z del tool con la mano rivolta verso il basso). Un oggetto
    appoggiato ha quindi rotazione Rx(180°).

Con la scena vuota il simulatore si comporta come prima (grasp sempre riuscito,
solo il piano SIM_CONTACT_Z).
"""

import copy
import math

import numpy as np

REST_ROT = np.diag([1.0, -1.0, -1.0])  # z locale verso il basso
CONTACT_K = 3000.0
CONTACT_D = 60.0
GRASP_RADIAL_TOL = 0.012
GRASP_AXIAL_TOL = 0.02
GRASP_TILT_TOL = math.radians(25.0)
THREAD_FRICTION_TORQUE = 0.15  # Nm
SEAT_STIFFNESS = 10.0  # Nm/rad oltre la fine del filetto


def _object(oid, kind, pos, width, height, tip_len, color):
    return {
        "id": oid, "kind": kind, "pos": list(pos), "width": width, "height": height,
        "tip_len": tip_len, "color": color,
    }


def _screw(oid, x, y, floor_z):
    # M3: testa Ø6 mm, gambo 12 mm; il centro di presa è sulla testa
    tip_len = 0.0135
    return _object(oid, "screw", [x, y, floor_z + tip_len], 0.006, 0.0165, tip_len, "#c0c7d0")


def _cube(oid, x, y, side, color):
    return _object(oid, "cube", [x, y, side / 2], side, side, side / 2, color)


def _cylinder(oid, x, y, dia, height, color):
    return _object(oid, "cylinder", [x, y, height / 2], dia, height, height / 2, color)


def _sphere(oid, x, y, dia, color):
    return _object(oid, "sphere", [x, y, dia / 2], dia, dia, dia / 2, color)


def _hole(fid, x, y, top_z):
    return {
        "id": fid, "kind": "hole", "pos": [x, y], "top_z": top_z, "board_r": 0.08,
        "pilot": 0.006, "thread_len": 0.003, "pitch": 0.001,
        "lateral_tol": 0.0025, "tilt_tol_deg": 6.0, "friction": 3.0, "guide_k": 1500.0,
    }


def _pad(fid, x, y, top_z):
    return {"id": fid, "kind": "pad", "pos": [x, y], "top_z": top_z, "board_r": 0.05}


def _preset_screw():
    return {
        "fixtures": [_pad("P1", 0.40, -0.12, 0.05), _hole("H1", 0.45, 0.10, 0.05)],
        "objects": [_screw("S1", 0.40, -0.12, 0.05)],
    }


def _preset_pick():
    return {
        "fixtures": [],
        "objects": [
            _cube("C1", 0.50, -0.15, 0.04, "#d9534f"),
            _cylinder("Y1", 0.55, 0.0, 0.03, 0.06, "#5b9bd5"),
            _sphere("B1", 0.45, 0.15, 0.04, "#70ad47"),
        ],
    }


def _preset_all():
    screw, pick = _preset_screw(), _preset_pick()
    return {"fixtures": screw["fixtures"], "objects": screw["objects"] + pick["objects"]}


PRESETS = {"screw_demo": _preset_screw, "pick_demo": _preset_pick, "all": _preset_all}


def _angle_between(a, b):
    return math.acos(float(np.clip(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)), -1.0, 1.0)))


def on_table(point, bounds):
    xmin, xmax, ymin, ymax, _ = bounds
    return xmin <= point[0] <= xmax and ymin <= point[1] <= ymax


class Scene:
    def __init__(self):
        self.objects = {}
        self.fixtures = {}
        self.floor_z = 0.0
        self.preset = None
        self.last_event = None

    @property
    def enabled(self):
        return bool(self.objects or self.fixtures)

    # ------------------------------------------------------------------
    # Caricamento
    # ------------------------------------------------------------------

    def load(self, config):
        """config: {"preset": nome} oppure {"objects": [...], "fixtures": [...]}; None/{} = scena vuota."""
        self.objects, self.fixtures, self.last_event, self.preset = {}, {}, None, None
        if not config:
            return
        if config.get("preset"):
            builder = PRESETS.get(config["preset"])
            if builder is None:
                raise ValueError(f"scena sconosciuta: {config['preset']}")
            self.preset = config["preset"]
            config = {**builder(), "floor_z": config.get("floor_z", 0.0)}
        self.floor_z = float(config.get("floor_z", 0.0))
        for obj in copy.deepcopy(config.get("objects", [])):
            obj.setdefault("kind", "cube")
            obj.setdefault("color", "#cccccc")
            obj["pos"] = [float(v) for v in obj["pos"]]
            obj["rot"] = REST_ROT.copy()
            obj.update(held=False, hole=None, theta=0.0, p_rel=None, r_rel=None)
            self.objects[obj["id"]] = obj
        for fixture in copy.deepcopy(config.get("fixtures", [])):
            self.fixtures[fixture["id"]] = fixture

    # ------------------------------------------------------------------
    # Presa e rilascio
    # ------------------------------------------------------------------

    def held_object(self):
        return next((o for o in self.objects.values() if o["held"]), None)

    def try_grasp(self, pose, width, eps_in, eps_out):
        """Ritorna (ok, oggetto, motivo). L'oggetto è None se nessun oggetto è alla portata."""
        p, rot = pose[:3, 3], pose[:3, :3]
        axis = rot[:, 2]
        best, best_dist = None, None
        for obj in self.objects.values():
            if obj["held"]:
                continue
            delta = p - np.asarray(obj["pos"])
            axial = float(delta @ axis)
            radial = float(np.linalg.norm(delta - axial * axis))
            if radial <= GRASP_RADIAL_TOL and abs(axial) <= GRASP_AXIAL_TOL:
                dist = math.hypot(radial, axial)
                if best is None or dist < best_dist:
                    best, best_dist = obj, dist
        if best is None:
            return False, None, "nessun oggetto tra le dita (TCP troppo lontano)"
        tilt = _angle_between(axis, best["rot"][:, 2])
        if tilt > GRASP_TILT_TOL:
            return False, best, (
                f"mano non allineata all'oggetto {best['id']} ({math.degrees(tilt):.0f}° di inclinazione): "
                "serve il tool rivolto verso il basso (roll ≈ 180°)"
            )
        if not (width - eps_in <= best["width"] <= width + eps_out):
            return False, best, (
                f"larghezza di presa {width * 1000:.1f} mm diversa dall'oggetto {best['id']} "
                f"({best['width'] * 1000:.1f} mm)"
            )
        return True, best, "ok"

    def attach(self, pose, obj):
        rot = pose[:3, :3]
        obj["held"] = True
        obj["p_rel"] = rot.T @ (np.asarray(obj["pos"]) - pose[:3, 3])
        obj["r_rel"] = rot.T @ obj["rot"]
        self.last_event = f"{obj['id']} afferrato"

    def release(self):
        obj = self.held_object()
        if obj is None:
            return
        obj["held"] = False
        if obj["hole"]:
            self.last_event = f"{obj['id']} lasciato nel foro {obj['hole']}"
            return
        support = self._support_height(obj["pos"][0], obj["pos"][1])
        obj["rot"] = REST_ROT.copy()
        obj["pos"][2] = support + obj["tip_len"]
        obj["theta"] = 0.0
        self.last_event = f"{obj['id']} lasciato, appoggiato a z = {support:.3f} m"

    def _support_height(self, x, y):
        top = self.floor_z
        for fixture in self.fixtures.values():
            if math.hypot(x - fixture["pos"][0], y - fixture["pos"][1]) <= fixture["board_r"]:
                top = max(top, fixture["top_z"])
        return top

    # ------------------------------------------------------------------
    # Passo di simulazione: oggetto in mano e forze di contatto
    # ------------------------------------------------------------------

    def contact(self, pose, jac, dq, dt, contact_z, bounds):
        """Aggiorna l'oggetto afferrato e ritorna il wrench (6, frame base, applicato al TCP)."""
        p_ee, rot = pose[:3, 3], pose[:3, :3]
        held = self.held_object()
        if held is not None:
            held["pos"] = (p_ee + rot @ held["p_rel"]).tolist()
            held["rot"] = rot @ held["r_rel"]
            axis = held["rot"][:, 2]
            point = np.asarray(held["pos"]) + axis * held["tip_len"]
        else:
            axis = rot[:, 2]
            point = p_ee

        twist = jac @ dq
        omega = twist[3:]
        vel = twist[:3] + np.cross(omega, point - p_ee)

        force = np.zeros(3)
        torque_axis = 0.0

        def push(penetration):
            return max(0.0, CONTACT_K * penetration - CONTACT_D * vel[2])

        force[2] += push(self.floor_z - point[2]) if point[2] < self.floor_z else 0.0
        if contact_z is not None and point[2] < contact_z and on_table(point, bounds):
            force[2] += push(contact_z - point[2])

        in_hole = None
        for fixture in self.fixtures.values():
            rel = point[:2] - np.asarray(fixture["pos"])
            if np.linalg.norm(rel) > fixture["board_r"]:
                continue
            penetration = fixture["top_z"] - point[2]
            if penetration <= 0.0:
                continue
            threaded = held is not None and held["kind"] == "screw" and fixture["kind"] == "hole"
            if threaded:
                tilt = _angle_between(axis, np.array([0.0, 0.0, -1.0]))
                threaded = (
                    float(np.linalg.norm(rel)) <= fixture["lateral_tol"]
                    and tilt <= math.radians(fixture["tilt_tol_deg"])
                )
            if not threaded:
                force[2] += push(penetration)
                continue

            in_hole = fixture["id"]
            theta_max = 2.0 * math.pi * fixture["thread_len"] / fixture["pitch"]
            advance = fixture["pitch"] * min(max(held["theta"], 0.0), theta_max) / (2.0 * math.pi)
            allowed = fixture["pilot"] + advance
            if advance > 2e-4:
                # il filetto tiene la vite in entrambi i versi: non si estrae senza svitare
                wall = max(-80.0, CONTACT_K * (penetration - allowed) - CONTACT_D * vel[2])
            else:
                wall = push(penetration - allowed) if penetration > allowed else 0.0
            friction = fixture["friction"] * math.tanh(-vel[2] / 0.002)
            force[2] += wall + friction
            force[:2] += -fixture["guide_k"] * rel - 0.4 * math.sqrt(fixture["guide_k"]) * vel[:2]

            omega_axial = float(omega @ axis)
            engaged = penetration >= fixture["pilot"] - 5e-4
            if engaged and (wall >= 0.5 or omega_axial < 0.0):
                held["theta"] = max(0.0, held["theta"] + omega_axial * dt)
            excess = max(0.0, held["theta"] - theta_max)
            if engaged:
                torque_axis = (
                    THREAD_FRICTION_TORQUE * math.tanh(omega_axial / 0.05) + SEAT_STIFFNESS * excess
                )

        if held is not None:
            if in_hole is None and held["hole"] is not None:
                held["theta"] = 0.0  # estratta dal foro: il filetto riparte da zero
            held["hole"] = in_hole

        wrench = np.zeros(6)
        wrench[:3] = force
        wrench[3:] = np.cross(point - p_ee, force) - axis * torque_axis
        return wrench

    # ------------------------------------------------------------------
    # Descrizione (viewer, UI)
    # ------------------------------------------------------------------

    def _state_of(self, obj):
        fixture = self.fixtures.get(obj["hole"]) if obj["hole"] else None
        if fixture is not None:
            theta_max = 2.0 * math.pi * fixture["thread_len"] / fixture["pitch"]
            if obj["theta"] >= theta_max - 1e-3:
                return "seated"
            return "in_hole"
        return "held" if obj["held"] else "free"

    def describe(self):
        objects = []
        for obj in self.objects.values():
            fixture = self.fixtures.get(obj["hole"]) if obj["hole"] else None
            turns = obj["theta"] / (2.0 * math.pi)
            objects.append({
                "id": obj["id"], "kind": obj["kind"], "color": obj["color"],
                "pos": [round(float(v), 5) for v in obj["pos"]],
                "rot": [round(float(v), 5) for v in obj["rot"].reshape(-1)],
                "width": obj["width"], "height": obj["height"], "tip_len": obj["tip_len"],
                "held": obj["held"], "state": self._state_of(obj),
                "hole": obj["hole"], "turns": round(turns, 2),
                "advance_mm": round(obj["theta"] * fixture["pitch"] / (2.0 * math.pi) * 1000.0, 2) if fixture else 0.0,
            })
        fixtures = []
        for fixture in self.fixtures.values():
            fixtures.append({k: v for k, v in fixture.items()})
        return {
            "preset": self.preset, "floor_z": self.floor_z, "objects": objects,
            "fixtures": fixtures, "last_event": self.last_event,
        }
