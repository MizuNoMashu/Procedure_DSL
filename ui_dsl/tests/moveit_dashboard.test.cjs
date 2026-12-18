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
    const ctx=vm.createContext({FR3_JOINT_NAMES:names,CobotSession:{stopVersion:()=>stop},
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
