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
