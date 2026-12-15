# cobot_sim — simulated Franka FR3 on ROS 2

Lets the UI and the `cobot` API run without a physical robot. Instead of talking to
libfranka, the cobot code talks to a drop-in `pylibfranka` replacement
(`shim/pylibfranka`) that simulates the arm and the Franka Hand. Nothing in
`cobot/` or `ui_dsl/` is mocked: sessions, queue, trajectory pre-checks, force
control and emergency stop are the real code.

```
browser ─ ui_dsl ─ /cobot-proxy ─▶ cobot API (python, :5001) ─ pylibfranka sim
                                         │                         │ UDP 30 Hz
                          fake Desk API (:8080, internal)          ▼
                                                            ros_bridge ─▶ /joint_states
                                          robot_state_publisher ◀─┘      /cobot_sim/ee_pose
                                          3D viewer (:8090, local page) ◀── same process as ros_bridge
```

## Run

```bash
COBOT_SERVICE_URL=http://cobot-sim:5001 SIM_SERVICE_URL=http://cobot-sim:8080 docker compose --profile sim up ui cobot-sim --build
```

Do not run it together with the `cobot` service: both use port 5001.

1. UI → Cobot page → *Connect Desk* → *Prepare and connect* (any IP/credentials; the Desk API is simulated via `FRANKA_DESK_URL`).
2. Send motions from the UI, the Trajectory Builder or the DSL page. The first command opens a session; if someone else holds the robot you are queued and the badge bottom-right shows your position.
3. Watch the robot: http://localhost:8090 (3D viewer served by the container itself, no account, no cloud; the JS libraries are downloaded at image build time). API docs: http://localhost:5001/api/docs/, queue debugger: http://localhost:5001/debug.

ROS topics (domain `SIM_ROS_DOMAIN_ID`, default 20): `/joint_states`, `/cobot_sim/ee_pose`, `/cobot_sim/status`, `/tf` (usable from RViz or any ROS 2 tool in the same domain).

## What is simulated

| Area | Behaviour |
| --- | --- |
| Joint / velocity control | ideal tracking; joint limits and 1.05× velocity limit raise `ControlException` (robot → `ERROR_LOCKED`, `POST /api/robot/recovery` clears it) |
| Cartesian control | near-undamped IK with null space towards home; singularities trigger a velocity reflex |
| Torque control (impedance, force tasks) | diagonal inertia + viscous friction, gravity compensated |
| Contact | optional horizontal plane so `apply` / `insert` / `screw` find a surface: set it from the UI (Cobot page → *Simulator · contact surface*, e.g. "Place under TCP");  collision thresholds from `set_collision_behavior` are honoured |
| Gripper | homing, move, grasp, stop. With an empty scene `grasp` always succeeds; with a scene it only succeeds on a real object (see *Scene*) |
| Desk API | token, operating mode, joint brakes, FCI, safety recovery |

Not simulated: link/environment collisions, real dynamics, real-time jitter. Treat results as functional checks, not as validation of gains on the real robot.

## Scene: objects, screw and threaded hole

Optional (Cobot page → *Simulator · scene*, or `POST :8080/sim/scene`). Presets: `screw_demo` (screw S1 on a pad + board with hole H1), `pick_demo` (cube, cylinder, sphere), `all`. The objects and holes show up in the 3D viewer; each object lists its position and has a *Grasp pose .json* download (tool pointing down, roll = π) that you can drop into the Trajectory Builder.

* **Grasp**: succeeds only if the TCP is within 12 mm (radial) / 20 mm (axial) of the object, the tool axis is within 25° of the object's axis (a tool pointing up, roll ≈ 0, fails) and the requested width matches the object's width ± epsilon (screw head: 6 mm). A failed grasp closes the fingers empty. The held object follows the hand; opening the gripper releases it (it drops onto the board or the floor, z = 0).
* **Insertion**: the tip of the held screw rests on the board. If it is within ±2.5 mm of the hole axis and within 6° of vertical it enters the 6 mm *pilot* with 3 N of friction (self-centering); otherwise it stalls on the surface, so `insert` fails with "bloccato".
* **Screwing**: beyond the pilot the screw only goes down by turning: 1 mm per turn over a 3 mm thread (3 turns ≈ 19 rad, i.e. several `screw` passes with regrasp, since joint 7 only turns ~2 rad per pass). The thread opposes 0.15 Nm of friction; at the end of the thread a seating torque grows with the extra angle, so `stop_at_torque` ends the task with "coppia di serraggio raggiunta". Releasing the screw in the hole keeps its thread state (regrasp mode `gripper`).
* Simplifications: symmetric objects (no yaw alignment of the fingers), no collisions between arm and objects, fixed M3-like geometry (edit `_scene.py` or POST custom `objects` / `fixtures`).

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `SIM_SPEED` | `1` | simulated time / wall time; `0` = as fast as possible |
| `SIM_CONTACT_Z` | empty | initial height of the contact plane (the UI panel overrides it at runtime), empty = no contact |
| `SIM_ROS_DOMAIN_ID` | `20` | ROS domain (keep it different from `moveit`, 10) |
| `COBOT_SESSION_IDLE_TIMEOUT` | `60` | seconds before an idle session loses its turn |

## MoveIt

`moveit` runs its own ROS fake hardware, so by default it believes the arm is at *its* home. Set `ROBOT_STATE_URL=http://cobot-sim:8090/state` and MoveIt plans from the simulated arm instead (start state, `/moveit/state`, `/moveit/pose`). Run both together:

```bash
docker compose -f docker-compose.yml -f compose.sim.yaml up --build ui
```

Here the cobot API executes the timed trajectory in the simulator. The separate native ROS executor targets ROS controllers, not this viewer. See [configuration](../moveit_api/README.md) for `COBOT_DIR` and table geometry.

## Singularities

* **Joint-space moves** (`move_joints`, trajectories) pass through any configuration, as on the real robot. The cobot's own trajectory pre-check (`σ_min(J)` along the path) is what rejects dangerous ones — it runs unchanged in the sim.
* **Cartesian moves** use an almost undamped IK: near a singularity (arm fully stretched, wrist aligned) the required joint velocity explodes and the sim raises the same `joint_velocity_limits_violation` reflex as the robot (`ERROR_LOCKED`, then *Recovery*). Try `move_cartesian` to x = 0.80, z = 0.45.
* The 3D viewer shows `σ_min(J)` live and turns red below 0.05. `SIM_IK_DAMPING` (default `1e-6`) tunes how aggressive this is.

## Tests

```bash
python -m pytest cobot_sim/tests   # needs numpy + pytest
```
