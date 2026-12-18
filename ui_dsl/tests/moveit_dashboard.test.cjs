const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const html = require('fs').readFileSync(`${__dirname}/../src/templates/cobot.html`, 'utf8');
const script = html.slice(html.indexOf('  const FR3_JOINT_NAMES'), html.indexOf('  // ── Force control'));
const flowScript = require('fs').readFileSync(`${__dirname}/../src/static/moveit_flow.js`, 'utf8');

for (const joint of [true,false]) for (const flow of ['ros','timed','fly','point','failed','stale','static']) {
  test(`${joint ? 'joint' : 'pose'} ${flow}`, async () => {
    const prefix = joint ? 'mv-joint' : 'mv';
    const elements = {};
    const calls = [];
    const names = Array.from({length:7}, (_,i)=>`fr3_joint${i+1}`);
    const plan = {executor:'ros', plan_id:'id', success:true, trajectory:{joint_names:names, points:[
      {positions:names.map(()=>0), time_from_start:0}, {positions:names.map(()=>.1), time_from_start:1}]}};
    const ctx = vm.createContext({document:{getElementById:id=>elements[id] ??= {}},
      CobotSession:{ensure:async()=>{},stopVersion:()=>0}, confirm:()=>true, n:()=>.7, getJointVals:()=>names.map(()=>.1), setResult(){}, showState(){},
      readRealJointPositions:async()=>Object.fromEntries(names.map(name=>[name,flow==='stale'?1:0])),
      mf:async (_,path,body)=>{
        calls.push(path);
        if(path==='moveit/status') return {ok:true,data:{mode:'ros',ready:true,target:'ROS hardware',cobot_handoff:flow!=='static'}};
        if(path.startsWith('moveit/plan-')) return {ok:true,data:plan};
        assert.equal(body.plan_id,'id');
        return {ok:flow!=='failed',data:{released:flow!=='failed',success:true}};
      }});
    vm.runInContext(flowScript+script,ctx);
    ctx.executeTrajectoryAndReport=async endpoint=>calls.push(endpoint);
    await (joint ? ctx.planMoveItJoints() : ctx.planMoveItPose());
    assert.equal(calls.length,2);
    assert.equal(elements[`${prefix}-fly-btn`].disabled,flow==='static');
    assert.equal(elements[`${prefix}-cobot-timed-btn`].hidden, flow==='static');
    if(flow==='static') return;
    if(flow==='ros') await ctx.executePlan(joint);
    else if(flow==='timed') await ctx.executePlan(joint,true);
    else if(flow==='point') await (joint ? ctx.executeJointPlannedTrajectory() : ctx.executePlannedTrajectory());
    else await (joint ? ctx.executeJointPlannedTrajectoryFly() : ctx.executePlannedTrajectoryFly());
    const expected = flow==='ros' ? ['moveit/execute'] : ['moveit/handoff'];
    if(flow==='timed') expected.push('api/motion/execute-timed');
    if(flow==='fly'||flow==='point') expected.push('api/motion/execute-trajectory'+(flow==='fly'?'-fly':''));
    assert.deepEqual(calls.slice(2),expected);
    assert.equal(elements[`${prefix}-fly-btn`].disabled,true);
  });
}

const builder = require('fs').readFileSync(`${__dirname}/../src/templates/trajectory_builder.html`, 'utf8');
for (const mode of ['auto','fly','point','timed','stop','uncertain']) {
  test(`pipeline ${mode}`, async()=>{
    const calls=[];
    const names=Array.from({length:7},(_,i)=>`fr3_joint${i+1}`);
    let stop=0;
    const ctx=vm.createContext({FR3_JOINT_NAMES:names,CobotSession:{stopVersion:()=>stop},operationError:(last,fallback)=>new Error(last?.error||fallback),OperationError:Error,
      setPipelineResult(){},waitForCobotIdle:async()=>{},trajectoryTimeoutMs:()=>5000,
      cobot:async (method,path)=>{
        if(method==='POST') calls.push(path);
        return {ok:true,data:{connected:true,mode:'ready',joint_positions:names.map(()=>0),status:'accepted',last_operation:{completed_at:calls.length,success:true}}};
      },
      moveit:async (_,path)=>{
        calls.push(path);
        if(path==='moveit/status') return {ok:true,data:{mode:'ros',ready:true,cobot_handoff:true}};
        if(path==='moveit/plan-joint') return {ok:true,data:{executor:'ros',plan_id:'p',success:true,trajectory:{joint_names:names,points:[{positions:names.map(()=>0),time_from_start:1}]}}};
        if(mode==='stop') stop++;
        return {ok:mode!=='uncertain',data:{released:true,success:true}};
      }});
    vm.runInContext(flowScript+builder.slice(builder.indexOf('  async function executeMoveIt('),builder.indexOf('  async function executeGripper(')),ctx);
    const run=ctx.executeMoveIt({type:'moveit_joint'}, {execution:mode==='stop'?'fly':mode==='uncertain'?'auto':mode,segment_duration:.7,blend_radius:.1,speed_factor:.2});
    if(['stop','uncertain'].includes(mode)) await assert.rejects(run);
    else await run;
    const actions=calls.filter(p=>p!=='moveit/status');
    const expected=['moveit/plan-joint', ['auto','uncertain'].includes(mode)?'moveit/execute':'moveit/handoff'];
    if(['fly','point','timed'].includes(mode)) expected.push('api/motion/'+{fly:'execute-trajectory-fly',point:'execute-trajectory',timed:'execute-timed'}[mode]);
    assert.deepEqual(actions,expected);
  });
}

const builderSlice = (from, to) => builder.slice(builder.indexOf(from), builder.indexOf(to));
const infoScript = builderSlice('  const TYPE_INFO', '  const JOINT_LABELS') + builderSlice("  const MOVE_TYPES", "  function addStep(");
const validateScript = builderSlice('  function validateExtraParams', '  // Il cobot esegue un pre-check');
const stepsScript = builderSlice('  async function executeDirectStep', '  // ── Pose da file');
const JOINT_LABELS = Array.from({length:7}, (_,i)=>`J${i+1}`);

test('builder exposes every sequence operation of the dashboard plus gripper stop', () => {
  const ctx = vm.createContext({});
  vm.runInContext(infoScript + ';this.TYPE_INFO=TYPE_INFO;this.TYPE_GROUPS=TYPE_GROUPS;', ctx);
  for (const type of ['move_home','joint_impedance','pick_place','pick_place_moveit','force_press','force_insert','force_screw','collision_behavior','gripper_stop']) {
    assert.ok(ctx.TYPE_INFO[type], type);
    assert.ok(ctx.TYPE_GROUPS[ctx.TYPE_INFO[type].kind].includes(type), `${type} selectable in its group`);
    assert.ok(builder.includes(`addStep('${type}')`), `${type} add button`);
  }
  assert.ok(builder.includes('onclick="stopPipeline()"') && builder.includes('onclick="basicGripperStop()"'));
});

test('force and collision parameters are validated like on the dashboard', () => {
  const ctx = vm.createContext({});
  vm.runInContext(infoScript + validateScript, ctx);
  const force = {force:10, approach_speed:.01, approach_dist_mm:50, lateral_stiffness:300};
  assert.doesNotThrow(() => ctx.validateExtraParams({type:'force_press'}, {...force, hold:5}));
  assert.throws(() => ctx.validateExtraParams({type:'force_press'}, {...force, force:41, hold:5}), /forza/);
  assert.throws(() => ctx.validateExtraParams({type:'force_screw'}, {...force, angle:0, angular_speed:.3, max_torque:2, passes:1}), /angolo/);
  assert.throws(() => ctx.validateExtraParams({type:'force_insert'}, {...force, depth_mm:10, max_time:0}), /timeout/);
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.collisionBody({lower_force:'[1,2,3,4,5,6,7]', upper_force:''}))), {lower_force:[1,2,3,4,5,6,7]});
  assert.throws(() => ctx.collisionBody({}), /almeno una soglia/);
  assert.throws(() => ctx.collisionBody({lower_force:'[1,2]'}), /7 numeri/);
});

test('new steps call the same cobot endpoints as the dashboard', async () => {
  const calls = [];
  const ctx = vm.createContext({JOINT_LABELS, MoveItFlow:{checkStop(){}}, CobotSession:{stopVersion:()=>0}, setPipelineResult(){},
    executeDirectMotion: async (endpoint, body, timeout) => { calls.push({endpoint, body, timeout}); return {ok:true}; },
    executeGripper: async step => { calls.push({gripper:step.type}); return 'ok'; },
    executeMoveIt: async (step, params) => { calls.push({moveit:step.type, x:params.x}); return 'ok'; },
    cobot: async (method, path, body) => { calls.push({path, body}); return {ok:true, data:{}}; }});
  vm.runInContext(infoScript + validateScript + stepsScript, ctx);
  const force = {force:10, approach_speed:.01, approach_dist_mm:50, lateral_stiffness:300};
  await ctx.executeStep({type:'move_home'}, {speed_factor:.2});
  await ctx.executeStep({type:'force_insert'}, {...force, depth_mm:10, max_time:30});
  await ctx.executeStep({type:'force_screw'}, {...force, angle:2, angular_speed:.3, max_torque:2, stop_at_torque:true, passes:2, regrasp_mode:'retract', rewind_speed:1, retract_mm:5});
  await ctx.executeStep({type:'collision_behavior'}, {upper_force:'[99,99,99,99,99,99,99]'});
  await ctx.executeStep({type:'gripper_stop'}, {});
  await ctx.executeStep({type:'pick_place_moveit'}, {start_x:.1, end_x:.2, width_mm:40, force:60, speed_factor:.2});
  const direct = calls.filter(c => c.endpoint);
  assert.deepEqual(direct.map(c => c.endpoint), ['api/motion/move-home', 'api/motion-force/insert', 'api/motion-force/screw']);
  assert.equal(direct[1].body.target_depth, .01);
  assert.equal(direct[1].body.max_approach_distance, .05);
  assert.equal(direct[2].body.iterations, 2);
  assert.equal(direct[2].body.retract_distance, .005);
  assert.ok(direct[2].timeout > 90000);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.find(c => c.path === 'api/robot/collision-behavior').body)), {upper_force:[99,99,99,99,99,99,99]});
  assert.deepEqual(calls.filter(c => c.gripper).map(c => c.gripper),
    ['gripper_stop', 'gripper_home', 'gripper_open', 'gripper_grasp', 'gripper_release']);
  assert.deepEqual(calls.filter(c => c.moveit).map(c => c.x), [.1, .2]);
});

test('pipeline is saved in the browser and restored without invalid blocks', () => {
  const store = {};
  const ctx = vm.createContext({localStorage:{getItem:k=>store[k] ?? null, setItem:(k,v)=>{store[k]=v;}, removeItem:k=>{delete store[k];}}});
  vm.runInContext(infoScript + builderSlice('  const STEPS_KEY', '  let running = false;') + ';this.api={get steps(){return steps}, get nextId(){return nextId}, persistSteps, loadSavedSteps, set(v){steps=v}};', ctx);
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.api.steps)), []);
  ctx.api.set([{id:3,type:'move_home',params:{speed_factor:.3}}, {id:7,type:'force_press',params:{force:NaN,hold:5}}]);
  ctx.api.persistSteps();
  const restored = JSON.parse(JSON.stringify(ctx.loadSavedSteps(store.pipelineSteps)));
  assert.deepEqual(restored, [{id:3,type:'move_home',params:{speed_factor:.3}}, {id:7,type:'force_press',params:{hold:5}}]);
  const dirty = JSON.stringify({steps:[{id:1,type:'unknown',params:{}}, {id:2,type:'move_home'}, {id:4,type:'move_home',params:{}}, {id:4,type:'move_home',params:{}}]});
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.loadSavedSteps(dirty))).map(s=>s.id), [4]);
  assert.equal(ctx.loadSavedSteps('not json').length, 0);
  ctx.api.set([]);
  ctx.api.persistSteps();
  assert.equal(store.pipelineSteps, undefined);
  assert.ok(builder.includes("addEventListener('beforeunload'"));
});


const waitScript = builderSlice('  async function waitForCobotIdle', '  async function executeDirectMotion');
const moveitScript = builderSlice('  async function executeMoveIt(', '  async function executeGripper(');
const chainScript = builderSlice('  async function executeBlendedChain', '  async function executeStep(') ;

function waitContext(statuses, stopVersion = () => 0) {
  let clock = 1000;
  const ctx = vm.createContext({
    setTimeout: fn => { clock += 300; fn(); },
    Date: { now: () => clock, parse: Date.parse },
    CobotSession: { stopVersion }, MoveItFlow: { checkStop(version) { if (version !== stopVersion()) throw new Error('STOP richiesto'); } },
    setPipelineResult() {}, activeStepTitle: () => '',
    cobot: async () => ({ ok: true, data: statuses.length > 1 ? statuses.shift() : statuses[0] }),
  });
  vm.runInContext(infoScript + waitScript, ctx);
  return ctx;
}

test('the UI keeps waiting while the cobot is still moving instead of declaring a timeout (bug 11)', async () => {
  const busy = { connected: true, busy: true, current_operation: 'execute_trajectory_fly (31 waypoint)', progress: 40 };
  const statuses = [...Array(400).fill(busy), { connected: true, busy: false, last_operation: { success: true } },
    { connected: true, busy: false, last_operation: { success: true } }];
  // timeout nominale 5 s, ma il robot resta occupato per ~2 minuti simulati
  await waitContext(statuses).waitForCobotIdle(5000, 1000);
});

test('waiting ends with the real reason, a stop or a lost connection', async () => {
  const failed = { connected: true, busy: false, last_operation: { success: false, completed_at: new Date(5000).toISOString(),
    error: 'Limiti non rispettati: velocità: giunto 3', error_code: 'limits_rejected' } };
  await assert.rejects(waitContext([failed, failed]).waitForCobotIdle(5000, 0),
    error => error.code === 'limits_rejected' && /giunto 3/.test(error.message));
  const locked = { connected: true, mode: 'error_locked', busy: false, last_operation: { success: false, error: 'Move command aborted!', error_code: 'safety_rule' } };
  await assert.rejects(waitContext([locked]).waitForCobotIdle(5000, 0), error => error.code === 'safety_rule');
  await assert.rejects(waitContext([{ connected: true, busy: true, connection_lost: true, connection_error: 'Connection reset' }]).waitForCobotIdle(5000, 0),
    error => error.code === 'connection_lost');
  let version = 0;
  const ctx = waitContext([{ connected: true, busy: true }], () => version);
  const waiting = ctx.waitForCobotIdle(60000, 0);
  version = 1;
  await assert.rejects(waiting, /STOP/);
});

test('popups are raised for limits, safety rules and the like, not for a plain STOP', () => {
  const shown = [];
  const ctx = vm.createContext({ showPopup: (title, message) => shown.push([title, message]) });
  vm.runInContext(infoScript + builderSlice('  function popupForError', '  let moveitNoticeTimer'), ctx);
  for (const code of ['limits_rejected', 'safety_rule', 'reflex', 'collision', 'connection_lost', 'gripper_not_homed']) {
    ctx.popupForError({ code, message: 'dettaglio' });
  }
  ctx.popupForError({ code: 'emergency_stop', message: 'x' });
  ctx.popupForError(new Error('altro'));
  assert.equal(shown.length, 6);
  assert.match(shown[0][0], /Limiti/);
  assert.match(shown[1][0], /regola di sicurezza/);
});

test('missing acceleration limits are announced once as a notice and a popup', () => {
  const shown = [];
  const notices = [];
  const ctx = vm.createContext({ showPopup: (t, m, k) => shown.push([t, m, k]), setNotice: (key, text) => notices.push([key, text]) });
  vm.runInContext(builderSlice('  function checkAccelerationLimits', '  async function refreshMoveItNotices'), ctx);
  ctx.checkAccelerationLimits({ acceleration_limits: { defined: null } });
  ctx.checkAccelerationLimits({ acceleration_limits: { defined: true } });
  assert.equal(shown.length, 0);
  ctx.checkAccelerationLimits({ acceleration_limits: { defined: false, message: 'MoveIt: limiti di accelerazione non definiti per fr3_joint1' } });
  assert.equal(shown.length, 1);
  assert.match(shown[0][1], /accelerazione/);
  assert.equal(shown[0][2], 'warning');
  assert.deepEqual(notices.at(-1), ['acceleration', 'MoveIt: limiti di accelerazione non definiti per fr3_joint1']);
});

test('sequence file round-trips with executor, note and pose source and rejects bad files', () => {
  const store = {};
  const ctx = vm.createContext({ localStorage: { getItem: k => store[k] ?? null } });
  vm.runInContext(infoScript + builderSlice('  const SEQUENCE_FORMAT', '  function saveSequence'), ctx);
  const steps = [
    { id: 1, type: 'moveit_pose', params: { execution: 'fly', note: 'avvicinamento', x: 0.4, y: 0, z: 0.3, speed_factor: .2, duration_mode: 'custom', total_duration: 12, blend_next: true }, source: { kind: 'file', name: 'posa1' } },
    { id: 2, type: 'gripper_open', params: { width_mm: 80, speed: .1, junk: NaN } },
  ];
  const text = JSON.stringify(ctx.serializeSequence(steps));
  const file = JSON.parse(text);
  assert.equal(file.format, 'procedure-dsl-sequence');
  assert.equal(file.steps[0].executor, 'fly');
  assert.equal(file.steps[0].note, 'avvicinamento');
  assert.equal(file.steps[0].params.execution, undefined);
  assert.deepEqual(file.steps[0].pose_source, { kind: 'file', name: 'posa1' });
  assert.equal(file.steps[1].params.junk, undefined);
  const back = JSON.parse(JSON.stringify(ctx.parseSequence(text)));
  assert.equal(back[0].params.execution, 'fly');
  assert.equal(back[0].params.note, 'avvicinamento');
  assert.equal(back[0].params.blend_next, true);
  assert.deepEqual(back[0].source, { kind: 'file', name: 'posa1' });
  assert.deepEqual(back[1].params, { width_mm: 80, speed: .1 });
  // sequenza scritta a mano: basta tipo e parametri
  assert.equal(ctx.parseSequence('[{"type":"move_home","params":{"speed_factor":0.3}}]').length, 1);
  for (const bad of ['non json', '{}', '{"steps":[]}', '{"steps":[{"type":"inventato"}]}',
    '{"steps":[{"type":"move_home","params":{"speed_factor":"veloce?","x":{}}}]}',
    '{"steps":[{"type":"moveit_pose","executor":"volo"}]}']) {
    assert.throws(() => ctx.parseSequence(bad), /./, bad);
  }
});

test('consecutive movement blocks marked "passa senza fermarti" form one chain; grippers break it', () => {
  const ctx = vm.createContext({});
  vm.runInContext(infoScript + chainScript, ctx);
  const item = (type, blend) => ({ step: { type }, params: { blend_next: blend } });
  const list = [item('moveit_pose', true), item('joint_absolute', true), item('move_home', false), item('moveit_pose', true), item('gripper_open', true)];
  assert.equal(ctx.chainEnd(list, 0), 2);
  assert.equal(ctx.chainEnd(list, 3), 3);  // il blocco successivo è un gripper: resta una sosta
  assert.equal(ctx.chainEnd([item('cartesian_pose', true), item('move_home', false)], 0), 0);
});

test('a blended chain plans each block from the end of the previous one and runs a single fly path', async () => {
  const names = Array.from({length:7},(_,i)=>`fr3_joint${i+1}`);
  const calls = [];
  const trajectory = values => ({ joint_names: names, points: values.map((v,i)=>({positions:names.map(()=>v), time_from_start:i*2})) });
  const plans = [trajectory([0, 0.2]), trajectory([0.2, 0.4])];
  const ctx = vm.createContext({
    FR3_JOINT_NAMES: names, JOINT_LABELS, CobotSession: { stopVersion: () => 0 }, setPipelineResult() {},
    waitForCobotIdle: async () => {}, trajectoryTimeoutMs: () => 1000, OperationError: Error,
    operationError: (last, fallback) => new Error(last?.error || fallback), checkAccelerationLimits() {},
    cobot: async (method, path, body) => {
      if (method === 'POST') calls.push({ path, body });
      return { ok: true, data: { connected: true, mode: 'ready', joint_positions: names.map(() => 0), status: 'accepted', duration: 9.5,
        last_operation: { completed_at: calls.length, success: true } } };
    },
    moveit: async (method, path, body) => {
      calls.push({ path, body });
      if (path === 'moveit/status') return { ok: true, data: { mode: 'cobot', ready: true } };
      return { ok: true, data: { success: true, executor: 'cobot', plan_id: 'p' + calls.length, trajectory: plans.shift() } };
    },
  });
  vm.runInContext(flowScript + infoScript + moveitScript + chainScript, ctx);
  const q = Array.from({ length: 7 }, (_, i) => i / 10);
  const items = [
    { step: { type: 'moveit_pose' }, params: { x: .4, y: 0, z: .3, roll: 3, pitch: 0, yaw: 0, speed_factor: .2, blend_radius: .1, simplify_tolerance: .02, blend_next: true } },
    { step: { type: 'moveit_line' }, params: { x: .4, y: .2, z: .3, roll: 3, pitch: 0, yaw: 0, speed_factor: .3, max_step_mm: 5, avoid_collisions: true } },
  ];
  const result = await ctx.executeBlendedChain(items);
  const plansCalled = calls.filter(c => c.path?.startsWith('moveit/plan'));
  assert.deepEqual(plansCalled.map(c => c.path), ['moveit/plan-pose', 'moveit/plan-cartesian']);
  assert.equal(plansCalled[1].body.start_joint_positions.fr3_joint1, .2);  // parte dalla fine del blocco precedente
  assert.equal(plansCalled[1].body.max_step, .005);
  const fly = calls.filter(c => c.path === 'api/motion/execute-trajectory-fly');
  assert.equal(fly.length, 1);  // un solo controllo
  assert.equal(fly[0].body.waypoints.length, 4);
  assert.deepEqual(Array.from(fly[0].body.keep_indices), [1, 3]);  // i confini dei blocchi restano via-point
  assert.equal(fly[0].body.total_duration, 4);
  assert.equal(fly[0].body.speed_factor, .2);
  assert.equal(fly[0].body.blend_radius, .1);
  assert.match(result, /2 blocchi.*9\.5 s/);
});

test('fly sends one total duration and waits for the real duration reported by the cobot', async () => {
  const names = Array.from({length:7},(_,i)=>`fr3_joint${i+1}`);
  const timeouts = [];
  const posts = [];
  const ctx = vm.createContext({ FR3_JOINT_NAMES: names, CobotSession: { stopVersion: () => 0 }, setPipelineResult() {},
    waitForCobotIdle: async () => {}, trajectoryTimeoutMs: (n, duration) => { timeouts.push(duration); return 1000; },
    OperationError: Error, operationError: (last, f) => new Error(last?.error || f),
    cobot: async (method, path, body) => {
      if (method === 'POST') posts.push({ path, body });
      return { ok: true, data: { connected: true, mode: 'ready', joint_positions: names.map(() => 0), status: 'accepted', duration: 209.5,
        last_operation: { completed_at: posts.length, success: true } } };
    },
    moveit: async (_, path) => {
      if (path === 'moveit/status') return { ok: true, data: { mode: 'cobot', ready: true } };
      return { ok: true, data: { success: true, executor: 'cobot', trajectory: { joint_names: names, points: [
        { positions: names.map(() => 0), time_from_start: 0 }, { positions: names.map(() => .1), time_from_start: 7.5 }] } } };
    } });
  vm.runInContext(flowScript + moveitScript, ctx);
  await ctx.executeMoveIt({ type: 'moveit_joint' }, { execution: 'fly', speed_factor: .2, blend_radius: .15, simplify_tolerance: .03 });
  assert.equal(posts[0].body.total_duration, 7.5);  // durata di MoveIt, già scalata dallo speed factor
  assert.equal(posts[0].body.simplify_tolerance, .03);
  assert.equal(posts[0].body.segment_duration, undefined);
  assert.equal(timeouts.at(-1), 209.5);  // si aspetta la durata vera, non quella nominale
  await ctx.executeMoveIt({ type: 'moveit_joint' }, { execution: 'point', duration_mode: 'custom', total_duration: 12, speed_factor: .2 });
  assert.equal(posts.at(-1).path, 'api/motion/execute-trajectory');
  assert.equal(posts.at(-1).body.total_duration, 12);
});

test('move to contact and straight-line MoveIt blocks use the new endpoints', async () => {
  const calls = [];
  const ctx = vm.createContext({ JOINT_LABELS, MoveItFlow: { checkStop() {} }, CobotSession: { stopVersion: () => 0 }, setPipelineResult() {},
    executeDirectMotion: async (endpoint, body, timeout) => { calls.push({ endpoint, body, timeout }); return { ok: true }; } });
  vm.runInContext(infoScript + validateScript + stepsScript, ctx);
  const force = { force: 5, approach_speed: .01, approach_dist_mm: 50, lateral_stiffness: 300 };
  await ctx.executeStep({ type: 'force_contact' }, force);
  assert.equal(calls[0].endpoint, 'api/motion-force/contact');
  assert.equal(calls[0].body.max_approach_distance, .05);
  assert.throws(() => ctx.validateExtraParams({ type: 'force_contact' }, { ...force, approach_speed: 0 }), /avvicinamento/);
  assert.ok(builder.includes("addStep('moveit_line')") && builder.includes("addStep('force_contact')"));
  assert.ok(builder.includes('id="resume-pipeline"') && builder.includes('saveSequence()') && builder.includes('sequence-file-input'));
});
