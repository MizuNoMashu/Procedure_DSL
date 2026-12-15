const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const html = require('fs').readFileSync(`${__dirname}/../src/templates/cobot.html`, 'utf8');
const script = html.slice(html.indexOf('  const FR3_JOINT_NAMES'), html.indexOf('  // ── Force control'));

for (const joint of [true,false]) for (const flow of ['ros','fly','point','failed','stale','static']) {
  test(`${joint ? 'joint' : 'pose'} ${flow}`, async () => {
    const prefix = joint ? 'mv-joint' : 'mv';
    const elements = {};
    const calls = [];
    const names = Array.from({length:7}, (_,i)=>`fr3_joint${i+1}`);
    const plan = {executor:'ros', plan_id:'id', success:true, trajectory:{joint_names:names, points:[
      {positions:names.map(()=>0), time_from_start:0}, {positions:names.map(()=>.1), time_from_start:1}]}};
    const ctx = vm.createContext({document:{getElementById:id=>elements[id] ??= {}},
      confirm:()=>true, n:()=>.7, getJointVals:()=>names.map(()=>.1), setResult(){}, showState(){},
      readRealJointPositions:async()=>Object.fromEntries(names.map(name=>[name,flow==='stale'?1:0])),
      mf:async (_,path,body)=>{
        calls.push(path);
        if(path==='moveit/status') return {ok:true,data:{mode:'ros',ready:true,target:'ROS hardware',cobot_handoff:flow!=='static'}};
        if(path.startsWith('moveit/plan-')) return {ok:true,data:plan};
        assert.equal(body.plan_id,'id');
        return {ok:flow!=='failed',data:{released:flow!=='failed',success:true}};
      }});
    vm.runInContext(script,ctx);
    ctx.executeTrajectoryAndReport=async endpoint=>calls.push(endpoint);
    await (joint ? ctx.planMoveItJoints() : ctx.planMoveItPose());
    assert.equal(calls.length,2);
    assert.equal(elements[`${prefix}-fly-btn`].disabled,flow==='static');
    if(flow==='static') return;
    if(flow==='ros') await ctx.executePlan(joint);
    else if(flow==='point') await (joint ? ctx.executeJointPlannedTrajectory() : ctx.executePlannedTrajectory());
    else await (joint ? ctx.executeJointPlannedTrajectoryFly() : ctx.executePlannedTrajectoryFly());
    const expected = flow==='ros' ? ['moveit/execute'] : ['moveit/handoff'];
    if(flow==='fly'||flow==='point') expected.push('api/motion/execute-trajectory'+(flow==='fly'?'-fly':''));
    assert.deepEqual(calls.slice(2),expected);
    assert.equal(elements[`${prefix}-fly-btn`].disabled,true);
  });
}
