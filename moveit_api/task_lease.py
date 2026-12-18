"""On-demand ROS driver lifecycle for one MoveIt plan-and-execute task.

Contratto Cobot ``POST /acquire`` (campo opzionale ``joint_positions``): la
risposta può includere, oltre a ``lease_id`` e ``robot_ip``, i 7 giunti letti
da Cobot prima di cedere la FCI, in ordine fr3_joint1..7 e in radianti
(``"joint_positions": [q1, ..., q7]``). Su hardware il driver è pronto solo
quando /joint_states coincide con essi entro MOVEIT_DRIVER_JOINT_TOLERANCE
(default 0,05 rad): il primo messaggio arriva da joint_state_publisher con tutti
i giunti a 0, prima che joint_state_broadcaster pubblichi lo stato reale. Se il
campo manca, si accetta solo uno stato plausibile (non tutto a zero e dentro i
limiti FR3).
"""

from __future__ import annotations

import json
import math
import logging
import os
import secrets
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request

from fr3_limits import FR3_JOINT_NAMES, FR3_Q_MAX, FR3_Q_MIN

logger = logging.getLogger("moveit-api.task-lease")


class MoveItTaskLease:
    def __init__(self, interface, ros_node) -> None:
        self._interface = interface
        self._ros_node = ros_node
        self._enabled = os.getenv("MOVEIT_DRIVER_LAZY", "false").lower() == "true"
        self._hardware = os.getenv("USE_FAKE_HARDWARE", "true").lower() == "false"
        self._ttl = float(os.getenv("MOVEIT_PLAN_TTL", "60"))
        self._start_timeout = float(os.getenv("MOVEIT_DRIVER_START_TIMEOUT", "120"))
        self._stop_timeout = float(os.getenv("MOVEIT_DRIVER_STOP_TIMEOUT", "30"))
        self._joint_tolerance = float(os.getenv("MOVEIT_DRIVER_JOINT_TOLERANCE", "0.05"))
        self._cobot_url = os.getenv("COBOT_DELEGATION_URL", "").rstrip("/")
        self._robot_ip = os.getenv("FRANKA_ROBOT_IP", "172.16.0.2")
        self._lock = threading.RLock()
        self._process: subprocess.Popen | None = None
        self._cobot_lease_id: str | None = None
        self._cobot_joint_positions: list[float] | None = None
        self._release_timer: threading.Timer | None = None
        self._busy = False
        self._state = "idle"
        self._last_error: str | None = None

        if self._enabled and os.getenv("MOVEIT_EXECUTOR", "cobot") != "ros":
            raise ValueError("MOVEIT_DRIVER_LAZY richiede MOVEIT_EXECUTOR=ros.")
        if self._enabled and self._hardware and not self._cobot_url:
            raise ValueError("COBOT_DELEGATION_URL richiesto per la lease FCI hardware.")

    @property
    def enabled(self) -> bool:
        return self._enabled

    def status_dict(self) -> dict:
        with self._lock:
            active = self._process is not None and self._process.poll() is None
            return {
                'cobot_handoff': self._enabled and self._hardware,
                "driver_active": active,
                "task_lease_active": active or self._cobot_lease_id is not None,
                "fci_owner": "moveit" if active else (
                    "transition" if self._cobot_lease_id is not None else (
                        "cobot" if self._hardware else "none"
                    )
                ),
                "task_busy": self._busy,
                "lease_state": self._state,
                "lease_error": self._last_error,
            }

    def begin_plan(self) -> None:
        if not self._enabled:
            return
        with self._lock:
            if self._state not in ('idle', 'plan_pending'):
                raise RuntimeError(f'FCI non disponibile: {self._state}')
            if self._busy:
                raise RuntimeError("Un task MoveIt è già in corso.")
            self._cancel_release_timer()
            self._busy = True
            self._last_error = None
            try:
                if self._process is None or self._process.poll() is not None:
                    self._acquire_cobot()
                    self._start_driver()
                self._state = "planning"
            except Exception as exc:
                self._busy = False
                try:
                    self._release_locked()
                except Exception as cleanup_error:
                    message = f"{exc}; ripristino ownership FCI fallito: {cleanup_error}"
                    self._last_error = message
                    raise RuntimeError(message) from exc
                self._last_error = str(exc)
                raise

    def finish_plan(self, keep_lease: bool) -> None:
        if not self._enabled:
            return
        with self._lock:
            self._busy = False
            if keep_lease:
                self._state = "plan_pending"
                self._schedule_release()
                return
            self._release_locked()

    def _require_pending(self):
        if self._busy or self._state != 'plan_pending':
            raise RuntimeError(f'Nessun piano eseguibile: {self._state}')
        if self._process is None or self._process.poll() is not None:
            raise RuntimeError('Driver MoveIt non attivo: ripianificare')

    def handoff(self, plan_id: str) -> None:
        """Consume exactly this plan and return FCI before a dashboard motion."""
        with self._lock:
            self._require_pending()
            if not self._hardware or self._cobot_lease_id is None:
                raise RuntimeError('Nessuna delega FCI da restituire a Cobot')
            self._interface.policy.take(plan_id)
            self._release_locked()

    def begin_execution(self, plan_id: str) -> None:
        if not self._enabled:
            return
        with self._lock:
            self._require_pending()
            self._interface.policy.validate(plan_id)
            self._cancel_release_timer()
            self._busy = True
            self._state = "executing"
            self._last_error = None

    def finish_execution(self, result_known: bool = True) -> None:
        if not self._enabled:
            return
        with self._lock:
            self._busy = False
            if not result_known:
                self._state = "execution_uncertain"
                self._last_error = (
                    "Esito ROS non determinabile; verificare che il robot sia fermo "
                    "prima di chiamare POST /moveit/release."
                )
                return
            self._release_locked()

    def release(self, *, pending_only=False) -> None:
        if not self._enabled:
            return
        with self._lock:
            if pending_only and self._state != 'plan_pending':
                return
            if self._busy:
                raise RuntimeError("Impossibile rilasciare la FCI durante un task MoveIt.")
            self._cancel_release_timer()
            self._release_locked()

    def shutdown(self) -> None:
        if not self._enabled:
            return
        try:
            self._interface.cancel()
        except Exception:
            logger.exception("Annullamento MoveIt non riuscito durante lo shutdown")
        with self._lock:
            self._busy = False
            self._cancel_release_timer()
            self._release_locked()

    def _acquire_cobot(self) -> None:
        if not self._hardware:
            return
        lease_id = secrets.token_urlsafe(32)
        self._cobot_joint_positions = None
        self._cobot_lease_id = lease_id
        response = self._post_json(
            f"{self._cobot_url}/acquire",
            {"lease_id": lease_id},
        )
        if response.get("lease_id") != lease_id:
            raise RuntimeError("Cobot non ha confermato la lease FCI richiesta.")
        robot_ip = response.get("robot_ip")
        if not isinstance(robot_ip, str) or not robot_ip:
            raise RuntimeError("Cobot non ha restituito l'indirizzo del robot ceduto.")
        self._robot_ip = robot_ip
        self._cobot_joint_positions = self._parse_joint_positions(response.get("joint_positions"))
        self._state = "cobot_released"

    def _start_driver(self) -> None:
        args = [
            "ros2", "launch", "franka_fr3_moveit_config", "moveit.launch.py",
            f"robot_ip:={self._robot_ip}",
            f"use_rviz:={os.getenv('MOVEIT_RVIZ', 'false')}",
            "use_fake_hardware:=false" if self._hardware else "use_fake_hardware:=true",
            f"load_gripper:={os.getenv('LOAD_GRIPPER', 'true')}",
        ]
        namespace = os.getenv("MOVEIT_NS", "").strip("/")
        if namespace:
            args.insert(4, f"namespace:={namespace}")

        self._process = subprocess.Popen(args, start_new_session=True)
        self._state = "starting_moveit"
        deadline = time.monotonic() + self._start_timeout
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                raise RuntimeError(
                    f"Driver MoveIt terminato durante l'avvio "
                    f"(exit code {self._process.returncode})."
                )
            if self._driver_ready():
                self._state = "moveit_ready"
                return
            time.sleep(0.25)
        raise TimeoutError(
            f"MoveIt non è diventato pronto entro {self._start_timeout:g} secondi."
        )

    def _driver_ready(self) -> bool:
        if not self._interface.discover() or not self._interface.action_servers_ready(0.1):
            return False
        joint_state = self._interface.latest_joint_state()
        if joint_state is None:
            return False
        nodes = self._ros_node.get_node_names_and_namespaces()
        if not any(node_name == "controller_manager" for node_name, _namespace in nodes):
            return False
        if not self._hardware:
            return True
        return self._joint_state_from_robot(joint_state)

    @staticmethod
    def _parse_joint_positions(value) -> list[float] | None:
        if value is None:
            return None
        if (
            isinstance(value, list) and len(value) == 7
            and all(type(q) in (int, float) and math.isfinite(q) for q in value)
        ):
            return [float(q) for q in value]
        logger.warning("joint_positions di Cobot ignorato: attesi 7 numeri finiti")
        return None

    def _joint_state_from_robot(self, joint_state) -> bool:
        """True se /joint_states riflette il robot reale e non il valore iniziale a zero."""
        try:
            by_name = dict(zip(joint_state["name"], joint_state["position"]))
            q = [float(by_name[name]) for name in FR3_JOINT_NAMES]
        except (KeyError, TypeError, ValueError):
            return False
        if not all(math.isfinite(v) for v in q) or all(abs(v) < 1e-6 for v in q):
            return False
        expected = self._cobot_joint_positions
        if expected is not None:
            return all(abs(a - b) <= self._joint_tolerance for a, b in zip(q, expected))
        # Senza lo stato di Cobot: un giunto fuori dai limiti FR3 (es. il giunto 4 a 0)
        # indica il valore predefinito di joint_state_publisher, non il robot.
        margin = self._joint_tolerance
        return all(lo - margin <= v <= hi + margin for v, lo, hi in zip(q, FR3_Q_MIN, FR3_Q_MAX))

    def _release_locked(self) -> None:
        self._cancel_release_timer()
        self._state = "stopping_moveit"
        try:
            self._stop_driver()
            if self._cobot_lease_id is not None:
                response = self._post_json(
                    f"{self._cobot_url}/release",
                    {"lease_id": self._cobot_lease_id},
                )
                if response.get("status") != "connected":
                    raise RuntimeError(
                        f"Cobot non ha confermato il ripristino FCI: {response}"
                    )
                self._cobot_lease_id = None
            self._cobot_joint_positions = None
            self._state = "idle"
            self._last_error = None
        except Exception as exc:
            self._state = "ownership_recovery_failed"
            self._last_error = str(exc)
            raise

    def _stop_driver(self) -> None:
        process = self._process
        if process is None:
            return
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGINT)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=self._stop_timeout)
            except subprocess.TimeoutExpired as exc:
                raise TimeoutError(
                    "Il driver MoveIt non si è arrestato; Cobot resta disconnesso "
                    "per evitare due proprietari FCI."
                ) from exc
        self._process = None

    def _schedule_release(self) -> None:
        self._cancel_release_timer()
        self._release_timer = threading.Timer(self._ttl, self._expire_plan)
        self._release_timer.daemon = True
        self._release_timer.start()

    def _expire_plan(self) -> None:
        try:
            with self._lock:
                if threading.current_thread() is self._release_timer:
                    self.release(pending_only=True)
        except Exception:
            logger.exception("Scadenza lease MoveIt: rilascio FCI non riuscito")

    def _cancel_release_timer(self) -> None:
        timer = self._release_timer
        self._release_timer = None
        if timer is not None:
            timer.cancel()

    @staticmethod
    def _post_json(url: str, payload: dict) -> dict:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Richiesta a {url} fallita ({exc.code}): {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Servizio Cobot non raggiungibile su {url}: {exc}") from exc
        if not isinstance(result, dict):
            raise RuntimeError(f"Risposta non valida da {url}.")
        return result
