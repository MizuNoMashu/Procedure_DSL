"""Live simulator check through the UI proxy. Plans only; never sends motion."""
import json
from urllib.request import Request, urlopen


def api(path, payload=None):
    req = Request('http://localhost:8000/moveit-proxy/moveit/' + path,
                  data=json.dumps(payload).encode() if payload else None,
                  headers={'Content-Type': 'application/json'})
    with urlopen(req, timeout=25) as response:
        return json.load(response)


if __name__ == '__main__':
    status = api('status')
    assert status['ready'] and status['target'] == 'simulator', status
    state = api('state')['joint_state']
    q = dict(zip(state['name'], state['position']))
    names = [f'fr3_joint{i}' for i in range(1, 8)]
    target = {name: q[name] for name in names}
    target[names[0]] += .08 if q[names[0]] <= 0 else -.08
    plan = api('plan-joint', {'joint_positions': target, 'speed_factor': .1})
    trajectory = plan['trajectory']
    points = trajectory['points']
    order = trajectory['joint_names']
    assert plan['success'] and set(order) == set(names) and len(points) > 1
    assert all(abs(q[n]-v) < .001 for n,v in zip(order,points[0]['positions']))
    assert all(abs(target[n]-v) < .002 for n,v in zip(order,points[-1]['positions']))
    assert all(a['time_from_start'] < b['time_from_start'] for a,b in zip(points,points[1:]))
    print(f"{len(points)} punti, {points[-1]['time_from_start']:.3f} s, esecutore: {plan['executor']}")
    with urlopen('http://localhost:5002/health', timeout=5) as response:
        adapter = json.load(response)['ros'].get('sim_adapter')
    if adapter:
        # The controller rejects joint 6 below 0.5445 rad (plus its margin).
        # The broader manufacturer URDF by itself permits this position.
        from urllib.error import HTTPError
        try:
            api('plan-joint', {'joint_positions': {**target, 'fr3_joint6': .51}, 'planning_time': 1})
        except HTTPError as exc:
            assert exc.code == 400 and 'fr3_joint6' in json.load(exc)['error'], exc
        else:
            raise AssertionError('MoveIt accepted an out-of-range joint 6')
