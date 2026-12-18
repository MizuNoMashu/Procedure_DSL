// Shared by manual Plan → Execute, the trajectory builder and pick & place.
const MoveItFlow = (() => {
  function checkStop(version) {
    if (version !== CobotSession.stopVersion()) throw new Error('STOP richiesto: sequenza interrotta.');
  }

  async function pipelineStatus(moveit) {
    const {ok, data} = await moveit('GET', 'moveit/status');
    if (!ok || !data.ready || data.busy || data.task_lease_active ||
        !(data.mode === 'cobot' || (data.mode === 'ros' && data.cobot_handoff))) {
      throw new Error(data.error || data.lease_error || 'Pipeline: serve Cobot oppure ROS con delega FCI disponibile.');
    }
    return data;
  }

  async function native(plan, moveit, version) {
    checkStop(version);
    if (plan.executor !== 'ros' || !plan.plan_id) throw new Error('Piano ROS non disponibile.');
    const {ok, data} = await moveit('POST','moveit/execute',{plan_id:plan.plan_id});
    if (!ok || !data.success) throw new Error(data.error || data.error_name || 'Esecuzione ROS non confermata.');
    checkStop(version);
    return data;
  }

  function ordered(trajectory, names) {
    const order = trajectory.joint_names;
    if (!Array.isArray(order) || order.length !== 7 || !names.every(name=>order.includes(name)) || !trajectory.points?.length) {
      throw new Error('Piano MoveIt privo di punti o con giunti incompatibili.');
    }
    return trajectory.points.map(point=>{
      if (point.positions?.length !== 7 || !point.positions.every(Number.isFinite)) throw new Error('Posizioni MoveIt non valide.');
      return names.map(name=>point.positions[order.indexOf(name)]);
    });
  }

  async function prepareCobot(plan, moveit, readPositions, start, version) {
    checkStop(version);
    if (plan.executor === 'ros') {
      if (!plan.plan_id) throw new Error('Piano ROS non disponibile.');
      const {ok, data} = await moveit('POST','moveit/handoff',{plan_id:plan.plan_id});
      if (!ok || !data.released) throw new Error(data.error || 'Passaggio FCI a Cobot non confermato.');
    } else if (plan.executor !== 'cobot') throw new Error('Esecuzione disabilitata.');
    checkStop(version);
    const actual = await readPositions();
    checkStop(version);
    if (start.some((q,i)=>!Number.isFinite(actual[i]) || Math.abs(q-actual[i]) > .005)) {
      throw new Error('Il robot non è più nella posizione iniziale: ripianificare.');
    }
  }

  async function readyCobot(cobot) {
    const {ok,data} = await cobot('GET','api/robot/status');
    if (!ok || !data.connected || data.busy || data.stop_requested || data.delegated_to_moveit || data.mode !== 'ready') {
      throw new Error(data.error || 'Controllo FCI di Cobot non confermato.');
    }
    return data;
  }
  return {checkStop, pipelineStatus, native, ordered, prepareCobot, readyCobot};
})();
