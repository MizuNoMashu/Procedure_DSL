/*
 * Pose del cobot: lettura live, conversione RPY, salvataggio/caricamento .json.
 *
 * Formato file (compatibile con i file salvati dal cobot):
 *   { "q_rad": [7 giunti, rad], "O_T_EE": [[4x4 riga per riga]] }
 * Il salvataggio aggiunge anche "xyz" (m) e "rpy" (rad), R = Rz(yaw)·Ry(pitch)·Rx(roll).
 * In lettura sono accettati anche joint_positions/q, O_T_EE piatto (16, column-major
 * come libfranka) oppure x,y,z,roll,pitch,yaw.
 */
(function () {
  const DEG = 180 / Math.PI;
  const round = (v, d = 6) => Math.round(v * 10 ** d) / 10 ** d;

  function rpyFromMatrix(m) {
    const pitch = Math.asin(Math.max(-1, Math.min(1, -m[2][0])));
    if (Math.abs(m[2][0]) > 0.999999) {
      return { roll: Math.atan2(-m[1][2], m[1][1]), pitch, yaw: 0 };
    }
    return { roll: Math.atan2(m[2][1], m[2][2]), pitch, yaw: Math.atan2(m[1][0], m[0][0]) };
  }

  function toMatrix(value) {
    if (!Array.isArray(value)) return null;
    if (value.length === 4 && value.every(r => Array.isArray(r) && r.length === 4)) return value.map(r => r.map(Number));
    if (value.length === 16) {
      const m = [[], [], [], []];
      for (let i = 0; i < 16; i++) m[i % 4][Math.floor(i / 4)] = Number(value[i]);
      return m;
    }
    return null;
  }

  // Normalizza un oggetto qualsiasi in { joints?, xyz?, rpy?, matrix? }
  function normalize(raw) {
    if (!raw || typeof raw !== 'object') throw new Error('File posa non valido');
    const pose = {};
    const q = raw.q_rad || raw.joint_positions || raw.q;
    if (q !== undefined) {
      if (!Array.isArray(q) || q.length !== 7 || q.some(v => !Number.isFinite(Number(v)))) {
        throw new Error('q_rad deve contenere 7 numeri');
      }
      pose.joints = q.map(Number);
    }
    const matrix = toMatrix(raw.O_T_EE || raw.O_T_EE_matrix);
    if (matrix) {
      pose.matrix = matrix;
      pose.xyz = [matrix[0][3], matrix[1][3], matrix[2][3]];
      const r = rpyFromMatrix(matrix);
      pose.rpy = [r.roll, r.pitch, r.yaw];
    } else if (Array.isArray(raw.xyz) && raw.xyz.length === 3 && raw.xyz.every(v => Number.isFinite(Number(v)))) {
      pose.xyz = raw.xyz.map(Number);
      pose.rpy = Array.isArray(raw.rpy) && raw.rpy.length === 3 ? raw.rpy.map(Number) : [0, 0, 0];
    } else if (['x', 'y', 'z'].every(k => Number.isFinite(Number(raw[k])))) {
      pose.xyz = [Number(raw.x), Number(raw.y), Number(raw.z)];
      pose.rpy = [Number(raw.roll || 0), Number(raw.pitch || 0), Number(raw.yaw || 0)];
    }
    if (!pose.joints && !pose.xyz) throw new Error('Il file non contiene né q_rad né O_T_EE');
    return pose;
  }

  // Posa live da /api/robot/state
  async function readLive() {
    const response = await fetch('/cobot-proxy/api/robot/state');
    const state = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(state.error || 'Stato robot non disponibile');
    const pose = {};
    if (Array.isArray(state.joint_positions) && state.joint_positions.length === 7) pose.joints = state.joint_positions.map(Number);
    const cart = state.cartesian_pose;
    if (cart && cart.position) {
      pose.xyz = [cart.position.x, cart.position.y, cart.position.z];
      const matrix = cart.orientation && toMatrix(cart.orientation.matrix);
      if (matrix) {
        pose.matrix = [
          [...matrix[0], pose.xyz[0]], [...matrix[1], pose.xyz[1]], [...matrix[2], pose.xyz[2]], [0, 0, 0, 1],
        ];
        const r = rpyFromMatrix(matrix);
        pose.rpy = [r.roll, r.pitch, r.yaw];
      }
    }
    if (!pose.joints) throw new Error('Posa live non disponibile (robot in movimento o non connesso)');
    return pose;
  }

  function toFileObject(pose) {
    const out = {};
    if (pose.joints) out.q_rad = pose.joints.map(v => round(v, 9));
    if (pose.matrix) out.O_T_EE = pose.matrix.map(r => r.map(v => round(v, 9)));
    if (pose.xyz) out.xyz = pose.xyz.map(v => round(v));
    if (pose.rpy) out.rpy = pose.rpy.map(v => round(v));
    return out;
  }

  function download(pose, name) {
    const blob = new Blob([JSON.stringify(toFileObject(pose), null, 4)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = name || `pose_${new Date().toISOString().replace(/[:.]/g, '-')}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  // Apre il selettore file e restituisce la posa normalizzata
  function pickFile() {
    return new Promise((resolve, reject) => {
      const input = document.createElement('input');
      input.type = 'file';
      input.accept = '.json,application/json';
      input.addEventListener('change', async () => {
        const file = input.files && input.files[0];
        if (!file) return reject(new Error('Nessun file selezionato'));
        try { resolve(normalize(JSON.parse(await file.text()))); }
        catch (error) { reject(error instanceof SyntaxError ? new Error('JSON non valido') : error); }
      });
      input.click();
    });
  }

  window.CobotPose = { DEG, rpyFromMatrix, normalize, readLive, download, pickFile, toFileObject };
})();
