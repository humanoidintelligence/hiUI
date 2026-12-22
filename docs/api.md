# hiUI HTTP API

English | [简体中文](./api.zh-CN.md)

The web page uses this API, and so can your own scripts. The running server also serves
an interactive OpenAPI page at `/api/docs` (FastAPI's Swagger UI).

## Contents

- [Conventions](#conventions)
- [Accounts](#accounts)
- [Robots and the session](#robots-and-the-session)
- [Motion controls](#motion-controls)
- [Commands](#commands)
- [Agent mode](#agent-mode)
- [hiBench evaluations](#hibench-evaluations)
- [Readings](#readings)
- [Live stream (WebSocket)](#live-stream-websocket)
- [Cameras](#cameras)
- [3D model](#3d-model)
- [Example](#example)

## Conventions

- Bodies and answers are JSON. Angles are in rad, angular rates in rad/s, speeds in m/s.
- **Joints go by name**, never by index: `{"left_elbow": 0.3}`. Arrays in answers
  (`joint_pos`, `target`, ...) follow the order of `joints` in `GET /api/session`.
  A reading the robot does not have is `null`.
- When accounts are on, every `/api/*` route except `GET /api/auth/me` and
  `POST /api/auth/{login,register,logout}` needs the `hiui_session` cookie from a login.
  Without it the answer is 401 `{"detail", "code": "login_required", "args": {}}`.
  `/api/auth/users*` answers 403 (`"code": "admin_only"`) to a non-admin.
- Errors:

  | Status | When |
  |---|---|
  | 400 | Bad input: an unknown joint name, a bad mode, a motion control the robot does not have, a bad depth range, a bad username or a short password. |
  | 401 | Not logged in, or a wrong username or password. |
  | 403 | The command needs control (`"take control first"`), the robot is e-stopped (`"e-stopped: reset the robot first"`), the connection is read-only, the command does not fit the robot (a walk command to a robot without a walking controller, a joint target to a joint the controller drives), switching motion controls on a real robot, a wrong setup code, or the account is not approved. |
  | 404 | No such user, mesh or 3D model; a camera with no depth image; accounts are off. |
  | 409 | No robot connected (`"no robot connected"`); a sim model not installed (`"code": "model_missing"`); a username is taken; a mesh asked for under an old model key. |
  | 429 | Too many failed logins for this name. |
  | 500 | The robot refused or failed: the `detail` is the error's type and message, for example `"SafetyError: ..."` or `"RobotBusyError: ..."`. |
  | 501 | A camera stream without OpenCV installed. |

  Account errors and `model_missing` carry a stable `code` and its `args` besides `detail`.

## Accounts

| Route | Body | Answer |
|---|---|---|
| `GET /api/auth/me` | | `{"required": false, "user": null}` with accounts off; else `{"required": true, "user": USER or null, "first": true when no account exists}` |
| `POST /api/auth/register` | `{"name", "password", "setup_code"}` | `USER`. `setup_code` is needed for the first account only. |
| `POST /api/auth/login` | `{"name", "password"}` | `USER`, and sets the `hiui_session` cookie |
| `POST /api/auth/logout` | | `{"ok": true}`, clears the cookie |
| `GET /api/auth/users` | | `[USER, ...]` (admins) |
| `POST /api/auth/users/{name}/approve` | | `USER` (admins) |
| `DELETE /api/auth/users/{name}` | | `{"ok": true}` (admins; not yourself) |

`USER` is `{"name", "admin", "approved", "created", "role"}`, `created` in Unix seconds,
`role` `"user"` or `"agent"` (see [Agent mode](#agent-mode)).

## Robots and the session

The server has at most one session: one connected robot.

| Route | Body | Answer |
|---|---|---|
| `GET /api/configs` | | `[CONFIG, ...]`, the robot picker. A config that does not load is `{"name", "error", "motion": []}`. |
| `GET /api/session` | | `{"connected": false}`, or `{"connected": true, ...SESSION}` |
| `POST /api/session` | `{"config", "mode": "sim" \| "view" \| "control", "overrides": {}}` | `{"connected": true, ...SESSION}`. Closes the current session first. In `sim` the session takes control at once. A `sim` config whose model file is missing answers 409 `{"detail", "code": "model_missing", "args": {"why"}}`, and the current session stays. |
| `DELETE /api/session` | | `{"connected": false}`. Releases control and disconnects. |

`CONFIG` is one picker card:

| Field | Meaning |
|---|---|
| `name`, `robot`, `kind`, `group` | Config name, robot name, `humanoid` / `arm` / ..., and the picker's filter group (`kind`, or `dog` for a robot dog). |
| `dofs`, `floating_base` | Joint count; whether the base floats. |
| `cameras`, `end_effectors` | Names. |
| `layers` | The `type` of each layer in the config, `["wbc"]` for a whole-body controller. |
| `sim`, `sim_only`, `sim_why` | `sim`: "sim" mode runs MuJoCo (else the toy body, with the reason in `sim_why`). `sim_only`: a `*_mujoco` config, simulation only. |
| `missing` | Why the config cannot connect in `sim`: its model file is not installed, and how to put it in place. `""` when nothing is missing. |
| `motion` | The ids of its motion controls ([Motion controls](#motion-controls)). |
| `featured` | The kind of robot this config stands for on the picker (`arm`, `bimanual`, `humanoid`, `toy`, `dog`), or `null`. Featured configs come first. |
| `default_motion` | The motion control the page connects a featured config with in sim (one of `motion`), or `null`. |
| `glyph` | The card's icon when [presets](config.md#presets) give the robot one, else `null` (the page picks one by `group`). |
| `ui` | `{"hide": [panel ids], "main_camera": name}`, both optional: what the overview hides for this config by default ([presets](config.md#presets)). A featured config hides `depth` and `force`. |

A motion control config (`g1_sonic`, `engineai_pm01_loco`, ...) is not a card of its own; it
is listed under its base robot's `motion`. `POST /api/session` takes it by name.

`SESSION` describes the robot:

| Field | Meaning |
|---|---|
| `config`, `config_name`, `mode`, `name`, `kind` | The config built, its picker name, connection mode, robot name, `humanoid` / `arm` / ... |
| `ui` | The `ui` of `config_name` as in `CONFIG`; a motion control has its base config's. |
| `motion` | The motion control it runs: an id, `"none"` (joint control of a robot that has motion controls), or `null`. |
| `floating_base`, `simulated` | Booleans. |
| `sim_backend`, `sim_error` | In `sim`: `"mujoco"` or `"toy"`, and why it is not MuJoCo. |
| `control_hz` | The control loop's nominal rate. |
| `joints` | `[{"name", "limit": [low, high] or null, "slide", "group"}, ...]`, in the order of every joint array. `slide` (true: a sliding joint, in m) is there only when the MuJoCo model says. `group` (the limb: `left_arm`, `waist`, `front_left_leg`, ...) only when the robot declares it (hiRobot `Joint.group`); the Joints card uses it before guessing from names. |
| `parts` | Part tree: `{path: {"joints", "cameras", "end_effectors", "children"}}`; the root is `"(root)"`. |
| `cameras`, `cameras_with_frames` | Camera names; those that have given an image so far. |
| `cameras_info` | `[{"name", "role"}, ...]`, one per camera: `role` (`head`, `wrist`, `chest`, `scene`, `base`, or another string) is hiRobot's `Camera.role`, `null` when the robot does not say. |
| `depth_cameras`, `cameras_with_depth` | RGB-D cameras (configured with `depth: true`); those that have given a depth image so far. |
| `end_effectors` | Names. |
| `action_modes` | Control modes the robot accepts. |
| `skills` | `[{"name", "description", "parameters" (JSON Schema), "requires", "duration_s", ...}]` |
| `max_speed` | Joint speed limit for targets, rad/s (0.5). |
| `joint_control`, `walking` | `joint_control`: the robot takes joint position targets. `walking`: a whole-body controller drives it; send walk commands, not joint targets. |
| `direct_joints` | Under a whole-body controller, the joints it leaves free for `targets`. |
| `velocity_joints` | Joints driven by velocity (wheels) in joint control: `{name: slider limit in rad/s}`, `{}` for most robots. |
| `velocity_limits` | Walk limits `[[min, max] for vx, vy, wz]` (m/s, m/s, rad/s). |
| `force_sensors` | Force / torque and tactile sensors, as hiRobot's live monitor declares them (`name`, `kind`, `units`, `layout`, ...); `[]` for most robots. |
| `locomotion` | For a walking robot, hiWBC's start hints for its controller (`start_speed` per axis, `turn_in_place`), else `null`. |
| `agent`, `ik_note` | Connected for [agent mode](#agent-mode); why an arm got no end-effector IK (`""` when it did). |

`overrides` is passed to hiRobot's `make_robot(config, overrides=...)`, for example
`{"body": {"driver": {"network_interface": "eth0"}}}`. `view` ignores it.

## Motion controls

| Route | Body | Answer |
|---|---|---|
| `GET /api/motion` | | `{"base", "active", "options", "sibling", "switchable", "reason", "why"}` |
| `POST /api/motion` | `{"id"}` | `{"connected": true, ...SESSION}`. Reconnects the simulation with that option, from the start. |

- `base`: the robot config the options belong to, `null` when the robot has none.
- `active`: the option running now; `"none"` is joint control.
- `options`: `[{"id", "profile", "description", "joint_names", "free_joints", "velocity_limits",
  "missing_files", "model_missing"}, ...]`, first `"none"`, then each whole-body controller.
  `joint_names` are the joints it drives, `missing_files` the controller's files that are not
  in place, `model_missing` why the robot's model is not installed (`""` when it is).
- `sibling`: for a robot with no options, another config of the same robot that has some
  (the hung G1 points to `unitree_g1_mujoco_standing`).
- `switchable`: `false` on a real robot (`"reason": "real"`, `why` says so); `POST` then
  answers 403. An id that is not in `options` answers 400.

## Commands

All of these answer 409 without a session. `targets`, `velocity`, `gripper`, `joint_velocity`, `align`,
`hold` and `skills/{name}` also need control and no e-stop, and answer 403 otherwise. On a
read-only (`view`) connection, `claim` and `reset` answer 403.

| Route | Body | Answer | What it does |
|---|---|---|---|
| `POST /api/claim` | | `{"control": true}` | Take the command lease (named `hiui`) and set the targets to the measured pose. |
| `POST /api/release` | | `{"control": false}` | Hold, then give the lease back. |
| `POST /api/targets` | `{"targets": {"joint": rad, ...}}` | `{"ok": true}` | Change the targets of the joints given; the others keep theirs. The control loop moves toward them at `max_speed` at most. Under a whole-body controller, only `direct_joints`. |
| `POST /api/velocity` | `{"velocity": [vx, vy, wz]}` | `{"ok": true}` | Walk a `walking` robot (body frame, m/s, m/s, rad/s), clipped to `velocity_limits`. Lasts 0.3 s: repeat it while walking. All zeros stands the robot at once. |
| `POST /api/gripper` | `{"openings": {"ee": 0..1, ...}}` | `{"ok": true}` | Open or close grippers and hands (0 closed, 1 open; a hand moves all its fingers together). 400 for an end effector with no gripper reading. |
| `POST /api/joint_velocity` | `{"velocities": {"joint": rad/s, ...}}` | `{"ok": true}` | Spin `velocity_joints` (wheels), clipped to their limits; the others keep theirs. Lasts 0.3 s like a walk command, then the joint goes back to 0. Not while a walking controller drives the wheels. |
| `POST /api/align` | | `{"ok": true}` | Targets := measured pose. |
| `POST /api/hold` | | `{"ok": true}` | `hold()` through the lease; the held pose becomes the target. |
| `POST /api/reset` | | `{"ok": true}` | Clear an e-stop and reset the robot (takes control if needed). |
| `POST /api/estop` | | `{"estopped": true}` | The robot's `estop()`, at once. Needs no control. |
| `POST /api/skills/{name}` | `{"args": {...}}` | `{"result": ...}` | Run a robot skill and wait for it (120 s at most). |
| `DELETE /api/skills` | | `{"ok": true}` | Stop the running skill. |

Targets are position targets. hiUI sends them from its control loop, at the robot's
`control_hz`, through the lease, hiRobot's arbiter and safety gate, then the driver.

## Agent mode

For a model that works a computer screen (screenshots and clicks): the agent panel on the home page (the side nav's
Agent item, `/#agent`) offers one button per bounded action, and the server runs each one to its end.
Simulation only (`mode: "sim"`), on any simulated robot: a person hands it to the agent with
`POST /api/agent/start`, and the agent then holds it through a lease named `hiui-agent`.
Connecting with `POST /api/session` and `"agent": true` does that at once, and also gives a
single-body arm without its own IK hiRobot's `mink_ik` layer (when it cannot, `ik_note` in the
session says why); the panel's "Reconnect with end-effector IK" button does this for the robot
on the page.

| Route | Body | Answer | What it does |
|---|---|---|---|
| `GET /api/agent/state` | | `STATE` | Everything the page shows (it polls this). |
| `POST /api/agent/actions` | `{"kind", "args": {}}` | `ACTION` | Start one action. 409 while another runs; 403 when the agent does not hold the robot, the robot is e-stopped, the session is not agent sim, or the robot cannot do it. |
| `GET /api/agent/actions/{id}` | | `ACTION` | One action and how it went (the last 200 are kept). |
| `POST /api/agent/stop` | | `{"stopped": id or null}` | End the running action (`stopped`) and hold. |
| `POST /api/agent/start` | | `STATE` | Hand the robot (back) to the agent. |
| `POST /api/takeover` | | `{"control": true}` | A person takes the robot back (hiRobot `Priority.TAKEOVER`, lease `hiui`); a running action ends `taken_over`. The agent does not take it back by itself. |

Kinds and their `args` (larger values are clipped, and `clipped` says so):

| `kind` | `args` | Limit |
|---|---|---|
| `move` | `{"dx", "dy"}` m, body frame | 0.5 m |
| `turn` | `{"deg"}`, left positive | 45° |
| `ee` | `{"ee", "d": [dx, dy, dz]}` m to move, or `{"ee", "rot_deg": [rx, ry, rz]}` degrees to turn (a rotation vector); base frame, one of the two | 0.05 m, 30° |
| `gripper` | `{"ee"}` and one of `"d"` (a step, negative closes), `"to"` (an opening) or `"open": true \| false` (at once); 0 closed .. 1 open | 0 .. 1 |
| `joint` | `{"joint", "d"}` rad (m for a sliding joint), from where the joint is | 10° (0.02 m) |
| `skill` | `{"name"}`, a skill without arguments | the skill's own |
| `hold` | | |

`joint` takes the joints hiUI gives targets to: all of them on a joint-controlled robot, the
`direct_joints` of a walking one, never a wheel. A joint whose limits span less than 0.5 is taken
as sliding (hiRobot's `Joint` has no type). The target stays inside the joint's limits (then
`clipped` is true and `result.args.limit` is set) and goes the way a person's slider does
(`max_speed`, arbitration, the e-stop). It ends `done` within 0.5° (1 mm), or after 1 s without
getting closer (`agent.res.joint_stalled`, still `done`).

Each action other than `skill` and `gripper` ends within 5 s (a turn that walks, below, within
10 s). `move` / `turn` are closed loop on `base_position` and yaw when the robot reports them,
else timed (`moved_open`, no odometry). They go at half the walk limit, and no slower than
what starts the robot from standstill: the near end of a range that excludes 0, or hiWBC's
measured `start_speed` (`locomotion` in the session, from hiWBC's `profile_info`). A robot
hiWBC says does not turn in place (`turn_in_place: false`, PM01 and T800) walks forward while
it turns (`agent.res.turned_walking`).

`ACTION` is `{"id", "kind", "args", "status", "started", "ended", "result": {"key", "args"},
"detail", "clipped", "progress", "elapsed"}`. `status` is `running`, `done`, `refused`,
`stopped`, `taken_over`, `timeout`, `estopped` or `failed`; `result.key` is an i18n key
(`agent.res.*`) with its values; `detail` is the robot's own message when it refused.

`STATE` has `allowed` / `why`, `robot`, `holder` (lease name), `agent_control`, `estopped`,
`fault`, `battery`, `max_joint_temperature`, `base` (`{x, y, yaw_deg}` or `null`), `ee`
(position per end effector), `gripper`, `camera`, `ik_note`, `groups` (the buttons, from the
robot's capabilities: `base`, `arm:<ee>` (an arm under IK, or a hand a whole-body controller
tracks; there a moved hand stays until `hold`), `gripper:<ee>` (a gripper reading, or a hand
whose finger joints hiUI drives: close and open move them to the curled and flat pose), `joints` or `joints:<part>` (one per
top-level part of an assembly; `fold: true`, the page folds them), `skill`, `other`),
`joints` (where each of those joints is, in degrees or cm), `running`, `last` and `limits`.

Accounts with role `agent` (`POST /api/auth/users/{name}/role` `{"role": "agent" | "user"}`,
admins; an admin cannot be an agent) may use `/api/agent/*`, `POST /api/estop`, `GET` routes
and logout; everything else answers 403 `{"code": "agent_only"}`.

Each finished action is one line in `$HIUI_HOME/agent/<date>.jsonl` (with the robot's command
events of that time).

### Agent mode on a hiBench episode

While an evaluation started from the Bench page with the `hiui_agent` policy
(`--policy <hiUI>/examples/benchmark/hibench_policy.py:HiUiAgentPolicy`, simulated suites only)
is running and has opened an episode, the agent routes drive that episode's robot instead of
the connected one. The policy serves the evaluator with hiRobot's `serve_while` (MCP on
127.0.0.1, a bearer token made for that run); hiUI is its only client. `GET /api/agent/state`
then has `"source": "bench"`, `bench` (`run`, `going`, `episodes`, `episode`: `benchmark`,
`task_id`, `trial`, `seed`, `instruction`, `max_steps`, `max_wall_s`, `wait_s`, `state`
`open` | `ended` | `finished` | `error`, `reason`, `error`) and `blocked` (why no action can
run now, `""` when one can). Otherwise it has `"source": "robot"`.

On an episode the action kinds are `ee` (`{"ee", "d"}`, one `move_to_pose`), `gripper`,
`joint`, `move`, `turn`, `hold` and `finish` (`{"success": true | false}`: the agent's own
report, recorded next to the evaluator's verdict and never scored). `joint` (`{"joint", "d"}`,
the `joints` group, within `limits.joint_rad` / `joint_m` and the joint's limits) is offered
when the suite takes `position` actions and the observation names its joints (never one in the
mode's `action_mode_info.position.ignored_joints`, e.g. the legs a whole-body controller owns:
no button, and `joint` on it is refused): MCP
`send_actions` with every joint's target (the others where they are), a few steps at a time,
until within 0.5° (1 mm), no closer for 1 s of simulated time (`joint_stalled`), or
`limits.seconds` of simulated time. `gripper` (`gripper:<ee>`) rides on an arm action:
cartesian when the suite takes it (LIBERO), else, on a `position`-only suite with joint buttons
(RoboDojo's two X5 arms), a `position` action with every joint where it is and every gripper's
opening. `move` / `turn` (the `base` group) are offered when it
takes `base_velocity`: 0.25 m/s or 15°/s for whole control steps (VLN-CE's discrete
actions at 1 Hz), measured from the base pose when the observation has one (else `_open`
results); a point agent with no joints gets forward and turns only, sideways only a humanoid.
`joints` in the state gives each joint's position (degrees, or cm for a sliding joint).
`bench_note` is an i18n key when the episode has no motion buttons
(`agent.bench_note.latent` for a motion-latent suite, else `agent.bench_note.none`), `""`
otherwise. An action that the episode's end interrupts
finishes as `episode_over`. `POST /api/estop` sends MCP `stop` and blocks the agent until
the evaluation ends; stop the evaluation itself on the Bench page. `POST /api/takeover`
blocks it until a person calls `POST /api/agent/start`. `POST /api/agent/episode/end` ends
the episode with no report (not for `agent` accounts). The picture is the run's monitor frame
(`GET /api/bench/live/frames/{camera}`).

### Driving the panel with a model

[`examples/drive_agent_panel.py`](../examples/drive_agent_panel.py) opens `/#agent` in
headless Chrome at 1280×800 and presses the panel's buttons once a person has handed the robot
to the agent. It saves every step's screenshot and action under `--out` (default
`agent_driver/<time>/` in the current folder, as `NNN.png` and `steps.jsonl`):

```bash
python examples/drive_agent_panel.py --url http://127.0.0.1:8600 --fake examples/agent_panel_arm.json
ANTHROPIC_API_KEY=... python examples/drive_agent_panel.py --model anthropic --task "lift the gripper 4 cm"
OPENAI_API_KEY=... python examples/drive_agent_panel.py --model openai --mode api --task "close the gripper"
```

`--fake` replays a script of `click` (a button's text), `expect` (text on the page) and
`wait` entries with no model. `--model openai` uses the Responses API `computer_use_preview`
tool; `--model anthropic` uses Claude's computer use tool (default `claude-opus-5-5`;
`--anthropic-tool` and `--anthropic-beta` set the tool version). `--mode api` gives the model
`agent_state`, `agent_action` and `agent_stop` as tools instead of screenshots: the same
routes, fewer steps. OpenAI's `pending_safety_checks` are asked in the terminal; only `y`
acknowledges one. With accounts on, pass an `agent` account's session cookie with `--cookie`
(or `HIUI_COOKIE`). The model paths have not been run against the real APIs yet.

### MCP tools

The agent actions are also MCP tools, for an agent that calls tools instead of clicking
(hiAgent's `connect_mcp`, or any MCP client): `POST /mcp` on hiUI's own port
(`http://127.0.0.1:8600/mcp` by default). The tools use the same runner as the panel, so an
action started over MCP shows on the page, and the page's take-over and e-stop end it.

Transport: MCP streamable HTTP with JSON replies (protocol 2025-03-26, 2025-06-18 or
2025-11-25; no server-sent stream, so `GET /mcp` answers 405). `initialize` returns an
`Mcp-Session-Id` header; later requests carry it (404 without it: initialize again), and
`DELETE /mcp` with it ends the session. Methods: `initialize`, `ping`, `tools/list`,
`tools/call`, and notifications.

| Tool | Arguments | `data` |
|---|---|---|
| `agent_capabilities` | | `groups` (the panel's buttons: pass a button's `kind` and `args` to `agent_act`), `limits`, `kinds`, `allowed` / `why`, `note` |
| `agent_observe` | `{"image": true, "camera": "cam_head"}` | `STATE` without `groups`; with `image`, one camera as a JPEG image block (at most 640 px wide): `camera` (a name from `cameras`) or, without it, the first one. A name not in `cameras` is `INVALID_INPUT`, with the list. On a hiBench episode `cameras` are the run's monitor cameras |
| `agent_act` | `{"kind", "args": {}, "wait": true}` | `ACTION` plus `text`, the result in English; with `wait` it answers when the action ends |
| `agent_result` | `{"id", "wait": false}` | `ACTION` plus `text` |
| `agent_stop` | | `{"stopped": id or null}` |

Each result has a text block (`<tool>: ok, <message>` or `<tool> failed: <CODE>: <message>`,
then `data` as JSON) and `structuredContent` `{ok, code, message, data, frames}`, as hiRobot's
MCP server does. Anything that did not work is a tool result with `isError: true`, never a
JSON-RPC error: `BUSY` (another action, or another waiting call: one at a time), `NO_ROBOT`,
`LEASE_PREEMPTED` (a person took the robot), `ESTOPPED`, `REFUSED` (not agent sim, or this
robot cannot), `INVALID_INPUT`, `NOT_FOUND`, and for an action that ended badly its status
(`TIMEOUT`, `STOPPED`, `FAILED`, ...). `agent_observe` and `agent_stop` answer while an action
runs. There is no e-stop tool and no tool to hand the robot back: a person does those on the
page. Actions from MCP are logged with `"via": "mcp"`.

`Host` must be `127.0.0.1`, `localhost`, `[::1]`, the address hiUI listens on (with
`--host 0.0.0.0`: this machine's network address and name) or a `--mcp-host NAME`. An `Origin`,
when sent (only browsers send one), must be this server's own origin. Anything else is 403
`{"code": "mcp_origin"}`, so a web page cannot reach `/mcp` (DNS rebinding, another site).

**With accounts** (`--login`, or a `--host` other than this machine), every `/mcp` request
needs an agent account's token:

```
Authorization: Bearer hiui_mcp_...
```

No token, a wrong one, or a revoked one all get the same 401 `{"code": "mcp_token"}` (with
`WWW-Authenticate: Bearer`); a login cookie is not a token. The tools reach what that account
reaches through `/api/agent`, nothing more. An MCP session belongs to the token's account. On
this machine without accounts nothing changes: no token.

Tokens are issued and revoked with `hiui token` by whoever runs the server, from the same
machine (it edits the accounts' directory):

```bash
hiui token issue bot          # bot: an approved account with the agent role (Users page)
hiui token list               # id, account, when made, still valid; never the token
hiui token revoke 29ccadc9    # one token; or --account bot for all of an account's
```

`issue` prints the token once; only its SHA-256 is kept, in `users.tokens.json` next to the
accounts file (mode 0600). The running server sees an issue or a revoke at once. A token stops
working when its account is deleted, loses the agent role or is no longer approved (an account
deleted and made again under the same name does not get the old tokens back). Pass
`--users FILE` when the server was started with one. hiAgent sends the token from
`HIAGENT_MCP_TOKEN`: `HIAGENT_MCP_TOKEN=hiui_mcp_... hiagent run --mcp http://HOST:PORT/mcp`.

## hiBench evaluations

The Bench page and the picker's benchmark section use these. hiUI never imports hiBench: it
runs the `hibench` command (`$HIUI_HIBENCH`, else `hibench` on `PATH`), and reads results
from `--bench` (default `$HIUI_HOME/bench`), where runs started here also write. Errors carry a
stable `code` (`bench_busy`, `bench_unavailable`, `bench_not_ready`, `bench_no_suite`,
`bench_env_missing`, `bench_bad_field`, ...) and its `args` besides `detail`.

Results, read-only:

| Route | Answer |
|---|---|
| `GET /api/bench/runs` | `{"root", "runs": [RUN, ...]}`: the runs under the results directory, newest first (200 at most). |
| `GET /api/bench/runs/{id}` | One `RUN` with `spec`, `versions`, `tasks`, `groups`, `per_episode` and `ended_counts`. 404 when there is no such run. |

`RUN` is `{"id", "benchmark", "policy", "state", "host", "started", "finished", "modified",
"episodes", "episodes_expected", "summary", "files", ...}`; `state` is `finished`, `running`
or `stopped`.

Starting a run (start and stop, and the episode start below: with accounts on, an approved account
that is not an `agent`, else 403 `bench_not_allowed`; a request whose `Origin` is another site is
refused the same way):

| Route | Body | Answer |
|---|---|---|
| `GET /api/bench/launch` | | `{"available", "hibench", "why", "suites", "run", "log", "may_start"}`: whether hibench is there, its suites, the run started here and its last output lines. |
| `POST /api/bench/launch/suites` | | The suite list read again from hibench (the setup check, a few seconds). |
| `POST /api/bench/launch` | `{"suite", "policy", "tasks", "trials", "max_steps", "options", "policy_options", "continue_on_error"}` | Starts `hibench run`; answers `{"run", "log"}`. A policy file must be an absolute path. 409 `bench_busy` while a run started here is going. |
| `POST /api/bench/launch/stop` | | Stops that run and answers `{"run", "log"}` (SIGINT, then SIGTERM after `HIUI_BENCH_STOP_S` seconds, default 10). 409 `bench_not_running` when none is going. |

One episode for the agent panel (the picker's benchmark section):

| Route | Body | Answer |
|---|---|---|
| `GET /api/bench/catalog?refresh=false` | | `{"available", "why", "suites": [...], "featured": [suite, ...]}`, one card per suite (LIBERO, RoboDojo, LocoManiLab), no task lists. `featured`: the section's Featured suites in order ([presets](config.md#presets)). |
| `GET /api/bench/catalog/{suite}?variant=` | | The suite with its tasks: `title`, `robot`, `simulator`, `tasks`, `ready`, `why`, `variants`, `trial_pick`, `panel_note`. 404 for an unknown suite, 400 for an unknown variant. |
| `POST /api/bench/catalog/start` | `{"suite", "task", "trial": 0, "variant": null}` | Starts one episode with the `hiui_agent` policy on hibench's agent track (RoboDojo also with `-o cartesian=true` when that hibench has it, for the arm buttons; `agent_options` in the suite's answer); answers `{"run", "log"}`. 409 `bench_not_ready` or `bench_task_assets` when the suite or task cannot run here. |

The live view of the run started here:

| Route | Answer |
|---|---|
| `GET /api/bench/live` | `{"status", "reason", "run", "episode", "state", "episodes", "cameras", "scene", ...}` from hibench's monitor; `{"status": "none"}` before a run, `"unavailable"` with `"reason": "no_monitor"` for a hibench without `--monitor`. Each camera's `n` changes with each new frame. |
| `GET /api/bench/live/frames/{camera}` | That camera's newest JPEG. 404 before the first. |

With no robot connected and an episode driven from here, `GET /api/model*` draw the
episode's whole scene; an `agent` account gets 403 there.

## Readings

| Route | Answer |
|---|---|
| `GET /api/status` | The robot's health and the alerts, from a cache the control loop refreshes every second: `battery`, `max_joint_temperature`, `joint_temperature` (by joint name), `board_temperature`, `joint_faults`, `fault`, `audit`, `safety`, `command`, `extra` (vendor status fields), `skill_running`, `sources`, `limits`, `alerts`. A field the robot does not report is `null` or empty. |
| `GET /api/events?since=N` | Command events from index `N` on: `[{"t", "kind", "lease", "priority", "call", "detail", "parts"}, ...]` |

Each alert is `{"level": "red" | "yellow", "key", "section", "text", "args"}`; red ones
come first.

## Live stream (WebSocket)

`WS /api/stream` pushes JSON messages, 20 a second:

- `{"type": "idle"}` when no robot is connected.
- `{"type": "obs", ...}`: the latest observation. `t`, `loop_hz`, `control_hz`, `obs_age`
  (seconds), `sources` (`{name: {"age", "seq"}}`), `control`, `lease_note`, `estopped`,
  `error`, `target`, `sent`, `velocity` (the walk command in force, or `null`), `joint_pos`,
  `joint_vel`, `joint_torque`, `base_rpy`, `base_position`, `gripper`, `ee_poses`, `cameras`,
  `depth` (cameras with a depth image), and `extra`: the robot's readings from
  `Observation.extra`, numbers or arrays of at most 16 numbers, such as Mondo Beni's
  `head_angular_velocity`. A robot with `velocity_joints` also gets `joint_velocity_cmd`
  (`{name: rad/s}`, 0 when idle). `agent_control` is true while the agent's lease holds the
  robot. `wrench`, `tactile` and `tactile_full` are the force and tactile readings, in the
  shape of hiRobot's live monitor (`docs/live.md`); the sensors are `force_sensors` in
  `GET /api/session`. A tactile array of more than 1024 cells has its summary only.
- Once a second, also `{"type": "status", ...}`: the same fields as `GET /api/status`,
  plus `events`, the command events since the last status message.

Camera images come on the same socket. Send `{"type": "cameras", "views": [...]}` with
camera names, or `depth:<name>` for a depth image (at most 16 views; each new message
replaces the list). Each new image is a binary message: one byte with the length of the view
name, the name in UTF-8, then a JPEG (about 15 a second per view).

With accounts on, the handshake needs the login cookie. The server checks it again every
second and closes with code 4401 after a logout or when the account is removed. When the
socket closes while it holds control of a real robot, hiUI releases control and the robot
holds.

## Cameras

Each stream needs OpenCV (`hiui[camera]`; 501 without it) and is MJPEG
(`multipart/x-mixed-replace`), at most 640 px wide, about 15 frames a second.

| Route | Answer |
|---|---|
| `GET /api/cameras/{name}.mjpg` | The camera's colour images. 204 when it has not given an image in this session. |
| `GET /api/cameras/{name}/depth.mjpg?near=0.2&far=5` | The camera's depth in false colour: `near` m and nearer blue, `far` m and farther red, no reading black. 204 when it has not given a depth image; 400 unless `0 <= near < far <= 65`. |
| `GET /api/cameras/{name}/depth` | The latest depth image's `{"min", "max", "valid", "near", "far"}`: nearest and farthest reading (m), the share of pixels with a reading, and the colour scale's default ends. 404 for a camera with no depth image. |

## 3D model

Read-only: these draw the robot and never command it.

| Route | Answer |
|---|---|
| `GET /api/model` | `{"available": true, "bodies", "geoms", "meshes", "key", "unmatched_joints"}`, or `{"available": false, "reason", "detail"}` when the robot has no model to draw. |
| `GET /api/model/mesh/{i}?k=KEY` | Mesh `i`: little-endian `u4` vertex count, `u4` face count, float32 vertices, uint32 faces. gzip when asked. 409 when `KEY` is not the current model's. |
| `GET /api/model/pose` | `{"key", "t", "pose"}`: one `[x, y, z, qw, qx, qy, qz]` row per body, from the latest observation. |

## Example

Connect the MuJoCo G1 (in `sim` the session takes control at once), bend the left elbow,
then release control and disconnect:

```bash
B=http://127.0.0.1:8600
curl -s -X POST $B/api/session -H 'content-type: application/json' \
     -d '{"config": "unitree_g1_mujoco", "mode": "sim"}' > /dev/null
curl -s -X POST $B/api/targets -H 'content-type: application/json' \
     -d '{"targets": {"left_elbow": 0.5}}'          # {"ok":true}
sleep 2                                             # 0.5 rad at 0.5 rad/s: 1 s
curl -s -X POST $B/api/release                      # {"control":false}
curl -s -X DELETE $B/api/session                    # {"connected":false}
```

To walk a robot from a script, see
[`examples/walk_over_http.py`](../examples/walk_over_http.py): it connects Mondo Beni in
MuJoCo, switches it to its walking controller (`POST /api/motion`), sends
`POST /api/velocity` every 0.1 s, then stands it and disconnects. It needs `hiui[wbc]` and
the controller's files.

With accounts on, log in first and send the cookie:

```bash
curl -s -c cookies.txt -X POST $B/api/auth/login -H 'content-type: application/json' \
     -d '{"name": "alice", "password": "..."}'
curl -s -b cookies.txt $B/api/session
```
