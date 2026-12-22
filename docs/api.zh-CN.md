# hiUI HTTP 接口

[English](./api.md) | 简体中文

网页用的就是这套接口，你自己的脚本也能用。运行中的服务还在 `/api/docs` 提供一个可交互的 OpenAPI 页面
（FastAPI 的 Swagger UI）。

## 目录

- [约定](#约定)
- [账号](#账号)
- [机器人和会话](#机器人和会话)
- [运控](#运控)
- [命令](#命令)
- [agent 模式](#agent-模式)
- [hiBench 评测](#hibench-评测)
- [读数](#读数)
- [实时推送（WebSocket）](#实时推送websocket)
- [相机](#相机)
- [3D 模型](#3d-模型)
- [示例](#示例)

## 约定

- 请求体和回复都是 JSON。角度单位 rad，角速度 rad/s，速度 m/s。
- **关节按名字传**，不按下标：`{"left_elbow": 0.3}`。回复里的数组（`joint_pos`、`target`……）按
  `GET /api/session` 里 `joints` 的顺序。机器人没有的读数是 `null`。
- 开了账号时，除了 `GET /api/auth/me` 和 `POST /api/auth/{login,register,logout}`，所有 `/api/*` 都要登录得到的
  `hiui_session` cookie。没有时回 401 `{"detail", "code": "login_required", "args": {}}`。
  非管理员访问 `/api/auth/users*` 回 403（`"code": "admin_only"`）。
- 错误：

  | 状态码 | 什么时候 |
  |---|---|
  | 400 | 输入不对：未知关节名、错误的连接方式、机器人没有的运控、错误的深度范围、不合规的用户名、太短的密码。 |
  | 401 | 没登录，或用户名、密码错。 |
  | 403 | 命令要先获取控制（`"take control first"`）、机器人已急停（`"e-stopped: reset the robot first"`）、只读连接、命令和机器人对不上（给没有走路控制器的机器人发走路命令，给控制器驱动的关节发目标）、在真机上切换运控、初始化码错，或账号还没被批准。 |
  | 404 | 没有这个用户、网格或 3D 模型；相机没有深度图；没开账号。 |
  | 409 | 没连机器人（`"no robot connected"`）；仿真模型未安装（`"code": "model_missing"`）；用户名已被占用；用旧的模型 key 取网格。 |
  | 429 | 这个用户名登录失败次数太多。 |
  | 500 | 机器人拒绝或出错：`detail` 是错误类型和消息，比如 `"SafetyError: ..."` 或 `"RobotBusyError: ..."`。 |
  | 501 | 没装 OpenCV 时请求相机流。 |

  账号相关的错误和 `model_missing` 除了 `detail` 还带固定的 `code` 和对应的 `args`。

## 账号

| 路由 | 请求体 | 回复 |
|---|---|---|
| `GET /api/auth/me` | | 没开账号时 `{"required": false, "user": null}`；开了时 `{"required": true, "user": USER 或 null, "first": 还没有任何账号时为 true}` |
| `POST /api/auth/register` | `{"name", "password", "setup_code"}` | `USER`。只有第一个账号要 `setup_code`。 |
| `POST /api/auth/login` | `{"name", "password"}` | `USER`，并设 `hiui_session` cookie |
| `POST /api/auth/logout` | | `{"ok": true}`，清掉 cookie |
| `GET /api/auth/users` | | `[USER, ...]`（管理员） |
| `POST /api/auth/users/{name}/approve` | | `USER`（管理员） |
| `DELETE /api/auth/users/{name}` | | `{"ok": true}`（管理员；不能删自己） |

`USER` 是 `{"name", "admin", "approved", "created", "role"}`，`created` 是 Unix 秒，`role` 是
`"user"` 或 `"agent"`（见 [agent 模式](#agent-模式)）。

## 机器人和会话

服务端最多一个会话，也就是一台连着的机器人。

| 路由 | 请求体 | 回复 |
|---|---|---|
| `GET /api/configs` | | `[CONFIG, ...]`，即机器人选择页。加载不了的配置是 `{"name", "error", "motion": []}`。 |
| `GET /api/session` | | `{"connected": false}`，或 `{"connected": true, ...SESSION}` |
| `POST /api/session` | `{"config", "mode": "sim" \| "view" \| "control", "overrides": {}}` | `{"connected": true, ...SESSION}`。先关掉当前会话。`sim` 下会话一连上就获取控制。`sim` 配置缺模型文件时回 409 `{"detail", "code": "model_missing", "args": {"why"}}`，当前会话保留。 |
| `DELETE /api/session` | | `{"connected": false}`。放开控制并断开。 |

`CONFIG` 是一张选择页卡片：

| 字段 | 含义 |
|---|---|
| `name`、`robot`、`kind`、`group` | 配置名、机器人名、`humanoid` / `arm` / ……，以及选择页的筛选组（`kind`，机器狗是 `dog`）。 |
| `dofs`、`floating_base` | 关节数；是否浮动基座。 |
| `cameras`、`end_effectors` | 名字列表。 |
| `layers` | 配置里每个 layer 的 `type`，全身控制器是 `["wbc"]`。 |
| `sim`、`sim_only`、`sim_why` | `sim`："仿真"方式跑 MuJoCo（否则跑 toy 本体，原因在 `sim_why`）。`sim_only`：`*_mujoco` 配置，只能仿真。 |
| `missing` | 这个配置在 `sim` 下为什么连不上：模型文件没装，以及怎么放好。什么都不缺时是 `""`。 |
| `motion` | 它的运控 id（见[运控](#运控)）。 |
| `featured` | 这个配置在选择页上代表哪类机器人（`arm`、`bimanual`、`humanoid`、`toy`、`dog`），不代表时是 `null`。代表配置排在最前面。 |
| `default_motion` | 页面在仿真里连接这个精选配置时用的运控（`motion` 里的一个），没有时是 `null`。 |
| `glyph` | [预设](config.zh-CN.md#预设)给这个机器人的卡片图标，没有时是 `null`（页面按 `group` 选）。 |
| `ui` | `{"hide": [面板 id], "main_camera": 相机名}`，都可以没有：概览默认为这个配置隐藏什么（[预设](config.zh-CN.md#预设)）。精选配置隐藏 `depth` 和 `force`。 |

运控配置（`g1_sonic`、`engineai_pm01_loco`……）不单独成卡片，列在它的基础机器人的 `motion` 里。`POST /api/session`
按名字也能连它。

`SESSION` 描述机器人：

| 字段 | 含义 |
|---|---|
| `config`、`config_name`、`mode`、`name`、`kind` | 实际建的配置、选择页里的名字、连接方式、机器人名、`humanoid` / `arm` / …… |
| `ui` | `config_name` 的 `ui`，和 `CONFIG` 里一样；运控用它的基础配置的。 |
| `motion` | 正在跑的运控：一个 id；`"none"`（有运控的机器人在关节控制下）；或 `null`。 |
| `floating_base`、`simulated` | 布尔值。 |
| `sim_backend`、`sim_error` | `sim` 下：`"mujoco"` 或 `"toy"`，以及为什么不是 MuJoCo。 |
| `control_hz` | 控制循环的额定频率。 |
| `joints` | `[{"name", "limit": [下限, 上限] 或 null, "slide", "group"}, ...]`，所有关节数组都按这个顺序。`slide`（true：滑动关节，单位 m）只在 MuJoCo 模型给出时才有。`group`（所属肢体：`left_arm`、`waist`、`front_left_leg`…）只在机器人声明时才有（hiRobot `Joint.group`），关节卡片先用它，没有才按名字猜。 |
| `parts` | 部件树：`{路径: {"joints", "cameras", "end_effectors", "children"}}`；根是 `"(root)"`。 |
| `cameras`、`cameras_with_frames` | 相机名；到目前为止出过画面的相机。 |
| `cameras_info` | `[{"name", "role"}, ...]`，每个相机一项：`role`（`head`、`wrist`、`chest`、`scene`、`base` 或别的字符串）是 hiRobot 的 `Camera.role`，机器人没说时是 `null`。 |
| `depth_cameras`、`cameras_with_depth` | RGB-D 相机（配置里 `depth: true`）；到目前为止出过深度图的相机。 |
| `end_effectors` | 名字列表。 |
| `action_modes` | 机器人接受的控制模式。 |
| `skills` | `[{"name", "description", "parameters"（JSON Schema）, "requires", "duration_s", ...}]` |
| `max_speed` | 目标的关节速度上限，rad/s（0.5）。 |
| `joint_control`、`walking` | `joint_control`：机器人接受关节位置目标。`walking`：全身控制器驱动它，要发走路命令，不发关节目标。 |
| `direct_joints` | 有全身控制器时，它留给 `targets` 的空闲关节。 |
| `velocity_joints` | 关节控制下按速度驱动的关节（轮子）：`{名字: 滑条上限 rad/s}`，大多数机器人是 `{}`。 |
| `velocity_limits` | 走路速度范围 `[[min, max]，依次为 vx、vy、wz]`（m/s、m/s、rad/s）。 |
| `force_sensors` | 力/力矩和触觉传感器，按 hiRobot 实时监视器的声明格式（`name`、`kind`、`units`、`layout`……）；大多数机器人是 `[]`。 |
| `locomotion` | 走路机器人的 hiWBC 起步提示（每个轴的 `start_speed`、`turn_in_place`），否则 `null`。 |
| `agent`、`ik_note` | 是否为 [agent 模式](#agent-模式)连接；手臂为什么没有末端 IK（有时是 `""`）。 |

`overrides` 原样传给 hiRobot 的 `make_robot(config, overrides=...)`，比如
`{"body": {"driver": {"network_interface": "eth0"}}}`。`view` 不用它。

## 运控

| 路由 | 请求体 | 回复 |
|---|---|---|
| `GET /api/motion` | | `{"base", "active", "options", "sibling", "switchable", "reason", "why"}` |
| `POST /api/motion` | `{"id"}` | `{"connected": true, ...SESSION}`。用那个选项重新连接仿真，从头开始。 |

- `base`：这些选项所属的机器人配置，机器人没有运控时是 `null`。
- `active`：现在跑的选项；`"none"` 是关节控制。
- `options`：`[{"id", "profile", "description", "joint_names", "free_joints", "velocity_limits",
  "missing_files", "model_missing"}, ...]`，第一个是 `"none"`，后面是各个全身控制器。`joint_names` 是它驱动的关节，
  `missing_files` 是控制器缺的文件，`model_missing` 是机器人模型为什么没装（装了是 `""`）。
- `sibling`：没有选项的机器人，同一台机器人另一个有选项的配置（吊着的 G1 指向 `unitree_g1_mujoco_standing`）。
- `switchable`：真机上是 `false`（`"reason": "real"`，`why` 说明原因），这时 `POST` 回 403。不在 `options` 里的 id 回 400。

## 命令

没有会话时都回 409。`targets`、`velocity`、`gripper`、`joint_velocity`、`align`、`hold` 和 `skills/{name}` 还要已获取控制、
没急停，否则回 403。只读（`view`）连接上 `claim` 和 `reset` 回 403。

| 路由 | 请求体 | 回复 | 做什么 |
|---|---|---|---|
| `POST /api/claim` | | `{"control": true}` | 获取命令租约（名字是 `hiui`），把目标设成实测姿态。 |
| `POST /api/release` | | `{"control": false}` | 先保持，再交还租约。 |
| `POST /api/targets` | `{"targets": {"关节": rad, ...}}` | `{"ok": true}` | 改给出的关节的目标，其余不变。控制循环以最多 `max_speed` 的速度向目标靠近。有全身控制器时只能给 `direct_joints`。 |
| `POST /api/velocity` | `{"velocity": [vx, vy, wz]}` | `{"ok": true}` | 让 `walking` 的机器人走（机体坐标系，m/s、m/s、rad/s），超出 `velocity_limits` 的截断。管 0.3 秒：走的时候要一直重复发。全 0 马上站住。 |
| `POST /api/gripper` | `{"openings": {"末端": 0..1, ...}}` | `{"ok": true}` | 开合夹爪和手（0 合上，1 张开；一只手所有手指一起动）。没有夹爪读数的末端回 400。 |
| `POST /api/joint_velocity` | `{"velocities": {"关节": rad/s, ...}}` | `{"ok": true}` | 让 `velocity_joints`（轮子）转，超出上限的截断，其余不变。和走路命令一样管 0.3 秒，之后回 0。走路控制器驱动轮子时不能用。 |
| `POST /api/align` | | `{"ok": true}` | 目标 := 实测姿态。 |
| `POST /api/hold` | | `{"ok": true}` | 经租约调用 `hold()`；保持的姿态成为目标。 |
| `POST /api/reset` | | `{"ok": true}` | 清除急停并复位机器人（需要时自动获取控制）。 |
| `POST /api/estop` | | `{"estopped": true}` | 马上调用机器人的 `estop()`。不需要控制。 |
| `POST /api/skills/{name}` | `{"args": {...}}` | `{"result": ...}` | 运行一个机器人技能并等它结束（最多 120 秒）。 |
| `DELETE /api/skills` | | `{"ok": true}` | 停下正在运行的技能。 |

目标是位置目标。hiUI 从自己的控制循环里按机器人的 `control_hz` 发出，经过租约、hiRobot 的仲裁器和安全门，再到驱动。

## agent 模式

给靠截图和点击操作电脑的模型用：首页的 agent 面板（左边导航栏的 Agent 项，`/#agent`）上每个按钮对应一个有上限的动作，由服务端执行到结束。
只能在仿真（`mode: "sim"`）里用，任何仿真机器人都行：人用 `POST /api/agent/start` 把机器人交给 agent，之后 agent 通过名为
`hiui-agent` 的租约控制它。用 `POST /api/session` 加 `"agent": true` 连接会直接交给 agent，还会给没有自带 IK 的单 body
机械臂加上 hiRobot 的 `mink_ik` 层（加不上时，会话里的 `ik_note` 写明原因）；面板里的"重新连接并加末端 IK"按钮对当前机器人做这件事。

| 路由 | 请求体 | 回复 | 做什么 |
|---|---|---|---|
| `GET /api/agent/state` | | `STATE` | 页面要显示的全部内容（页面轮询它）。 |
| `POST /api/agent/actions` | `{"kind", "args": {}}` | `ACTION` | 开始一个动作。另一个动作在跑时回 409；agent 没有控制权、已急停、不是 agent 仿真会话，或机器人做不了时回 403。 |
| `GET /api/agent/actions/{id}` | | `ACTION` | 某个动作和它的结果（保留最近 200 个）。 |
| `POST /api/agent/stop` | | `{"stopped": id 或 null}` | 结束正在跑的动作（`stopped`）并保持。 |
| `POST /api/agent/start` | | `STATE` | 把机器人（重新）交给 agent。 |
| `POST /api/takeover` | | `{"control": true}` | 人把机器人收回（hiRobot `Priority.TAKEOVER`，租约 `hiui`）；正在跑的动作以 `taken_over` 结束。agent 不会自己再抢回去。 |

动作种类和 `args`（超过上限的值会被截断，`clipped` 会标出来）：

| `kind` | `args` | 上限 |
|---|---|---|
| `move` | `{"dx", "dy"}` m，机体坐标系 | 0.5 m |
| `turn` | `{"deg"}`，向左为正 | 45° |
| `ee` | 移动给 `{"ee", "d": [dx, dy, dz]}` m，转动给 `{"ee", "rot_deg": [rx, ry, rz]}` 度（旋转向量）；基座坐标系，二选一 | 0.05 m、30° |
| `gripper` | `{"ee"}` 加 `"d"`（一步，负数是合）、`"to"`（开度）或 `"open": true \| false`（立即）之一；0 合上 .. 1 张开 | 0 .. 1 |
| `joint` | `{"joint", "d"}` rad（移动关节是 m），从关节现在的位置算 | 10°（0.02 m） |
| `skill` | `{"name"}`，不带参数的技能 | 技能自己的 |
| `hold` | | |

`joint` 只对 hiUI 自己下关节目标的关节：关节控制的机器人是全部关节，走路的机器人是 `direct_joints`，轮子不算。限位范围小于 0.5
的关节当作移动关节（hiRobot 的 `Joint` 没有类型）。目标不超出关节限位（这时 `clipped` 为 true，`result.args.limit` 有值），
走的和人拖滑条一样（`max_speed`、仲裁、急停）。误差到 0.5°（1 mm）以内算 `done`；1 秒没有更近也结束（`agent.res.joint_stalled`，状态仍是 `done`）。

除 `skill` 和 `gripper` 外，每个动作 5 秒内结束（下面说的边走边转是 10 秒）。机器人报告 `base_position` 和朝向时，
`move` / `turn` 按它们闭环；不报告时按时间算（`moved_open`，没有里程计）。速度取走路上限的一半，但不低于机器人从静止
起步要的速度：速度范围不含 0 时取近端，或者取 hiWBC 实测的 `start_speed`（session 里的 `locomotion`，来自 hiWBC 的
`profile_info`）。hiWBC 说不能原地转的机器人（`turn_in_place: false`，PM01 和 T800），转向时同时往前走
（`agent.res.turned_walking`）。

`ACTION` 是 `{"id", "kind", "args", "status", "started", "ended", "result": {"key", "args"}, "detail",
"clipped", "progress", "elapsed"}`。`status` 是 `running`、`done`、`refused`、`stopped`、`taken_over`、
`timeout`、`estopped` 或 `failed`；`result.key` 是 i18n 键（`agent.res.*`）和它的参数；被拒时 `detail` 是机器人自己的消息。

`STATE` 含 `allowed` / `why`、`robot`、`holder`（租约名）、`agent_control`、`estopped`、`fault`、`battery`、
`max_joint_temperature`、`base`（`{x, y, yaw_deg}` 或 `null`）、`ee`（各末端位置）、`gripper`、`camera`、`ik_note`、
`groups`（按钮组，按机器人的能力生成：`base`、`arm:<ee>`（IK 下的臂，或全身控制器跟踪的手；后者移过的手一直留在那里，直到 `hold`）、
`gripper:<ee>`（有夹爪读数的，或手指关节由 hiUI 驱动的手：合上、张开把手指移到弯曲、伸平的位置）、`joints` 或 `joints:<part>`（组合体每个顶层部件一组；
`fold: true`，页面上可折叠）、`skill`、`other`）、`joints`（这些关节现在的位置，度或厘米）、`running`、`last` 和 `limits`。

角色为 `agent` 的账号（`POST /api/auth/users/{name}/role` `{"role": "agent" | "user"}`，管理员调用；管理员不能
设为 agent）只能用 `/api/agent/*`、`POST /api/estop`、`GET` 路由和退出登录，其他请求回 403 `{"code": "agent_only"}`。

每个结束的动作在 `$HIUI_HOME/agent/<日期>.jsonl` 里记一行（附那段时间机器人的命令事件）。

### 在 hiBench 回合上用 agent 模式

从 Bench 页用 `hiui_agent` 策略启动的评测（`--policy <hiUI>/examples/benchmark/hibench_policy.py:HiUiAgentPolicy`，
只限仿真套件）在跑、而且打开了回合时，agent 路由驱动这个回合的机器人，不驱动连着的那台。策略用 hiRobot 的
`serve_while` 给评测器开服务（127.0.0.1 上的 MCP，每次评测新生成的 bearer token），hiUI 是唯一的客户端。这时
`GET /api/agent/state` 有 `"source": "bench"`、`bench`（`run`、`going`、`episodes`、`episode`：`benchmark`、
`task_id`、`trial`、`seed`、`instruction`、`max_steps`、`max_wall_s`、`wait_s`、`state`
`open` | `ended` | `finished` | `error`、`reason`、`error`）和 `blocked`（现在为什么不能执行动作，能执行时是 `""`）。
其他时候是 `"source": "robot"`。

回合上的动作有 `ee`（`{"ee", "d"}`，一次 `move_to_pose`）、`gripper`、`joint`、`move`、`turn`、`hold` 和 `finish`
（`{"success": true | false}`：agent 自己的报告，记在评测器判定的旁边，不计分）。
套件收 `position` 动作、观测里有关节名时给 `joint`（`action_mode_info.position.ignored_joints` 里的关节除外，比如全身控制器管的腿：没有按钮，`joint` 拒绝；`{"joint", "d"}`，`joints` 组，不超过 `limits.joint_rad` /
`joint_m` 和关节限位）：用 MCP `send_actions` 发所有关节的目标（其他关节保持原位），每次几步，直到误差在 0.5°
（1 毫米）以内、仿真时间 1 秒内没再靠近（`joint_stalled`），或到 `limits.seconds` 的仿真时间。`gripper`（`gripper:<ee>` 组）跟着一个机械臂动作发：
套件收笛卡尔动作时用笛卡尔动作（LIBERO）；只收 `position`、有关节按钮的套件（RoboDojo 的两条 X5）用 `position`
动作，所有关节保持原位，带上每个夹爪的开度。套件收
`base_velocity` 时给 `move` / `turn`（`base` 组）：按 0.25 米/秒或 15°/秒发整数个控制步（VLN-CE 1 Hz 的离散动作），
观测里有底盘位姿就按实测报告，没有就是 `_open` 结果；没有关节的点状 agent 只有前进和转向，只有人形才有横移。
状态里的 `joints` 是各关节的位置（度，滑动关节为厘米）。回合没有运动按钮时 `bench_note` 是一个 i18n key
（运动隐变量套件为 `agent.bench_note.latent`，其他为 `agent.bench_note.none`），有按钮时为 `""`。被回合结束打断的动作以
`episode_over` 结束。`POST /api/estop` 发 MCP `stop`，并让 agent 在评测结束前都不能动；评测本身在 Bench 页停。
`POST /api/takeover` 让 agent 不能动，直到有人调用 `POST /api/agent/start`。`POST /api/agent/episode/end`
不带报告结束回合（`agent` 账号不能用）。画面是评测 monitor 的帧（`GET /api/bench/live/frames/{camera}`）。

### 用模型操作面板

[`examples/drive_agent_panel.py`](../examples/drive_agent_panel.py) 在无界面的 Chrome 里以 1280×800 打开
`/#agent`，在人把机器人交给 agent 之后按面板上的按钮。每一步的截图和动作存在 `--out`（默认
当前目录下的 `agent_driver/<时间>/`，文件是 `NNN.png` 和 `steps.jsonl`）：

```bash
python examples/drive_agent_panel.py --url http://127.0.0.1:8600 --fake examples/agent_panel_arm.json
ANTHROPIC_API_KEY=... python examples/drive_agent_panel.py --model anthropic --task "把夹爪抬高 4 厘米"
OPENAI_API_KEY=... python examples/drive_agent_panel.py --model openai --mode api --task "闭合夹爪"
```

`--fake` 不用模型，回放一个脚本，条目有 `click`（按钮上的字）、`expect`（页面上出现的字）和 `wait`。
`--model openai` 用 Responses API 的 `computer_use_preview` 工具；`--model anthropic` 用 Claude 的 computer
use 工具（默认 `claude-opus-5-5`，`--anthropic-tool` 和 `--anthropic-beta` 指定工具版本）。`--mode api`
不发截图，把 `agent_state`、`agent_action`、`agent_stop` 作为工具给模型：调的是同样的接口，步数少得多。
OpenAI 的 `pending_safety_checks` 在终端里问人，只有输入 `y` 才确认。开了账号时，用 `--cookie`（或
`HIUI_COOKIE`）传一个 `agent` 账号的会话 cookie。用模型的两条路还没有对真的 API 跑过。

### MCP 工具

agent 动作也开成了 MCP 工具，给调工具、不点按钮的 agent 用（hiAgent 的 `connect_mcp`，或任何 MCP 客户端）：
在 hiUI 自己的端口上 `POST /mcp`（默认 `http://127.0.0.1:8600/mcp`）。工具和面板用同一个 runner：MCP 发的动作
页面上看得到，页面上的接管和急停也会结束它。

传输：MCP streamable HTTP，只用 JSON 回复（协议 2025-03-26、2025-06-18 或 2025-11-25；没有服务端推送流，
`GET /mcp` 回 405）。`initialize` 回 `Mcp-Session-Id` 头，之后的请求要带上（没带回 404，要重新 initialize），
带着它 `DELETE /mcp` 结束会话。支持的方法：`initialize`、`ping`、`tools/list`、`tools/call` 和通知。

| 工具 | 参数 | `data` |
|---|---|---|
| `agent_capabilities` | | `groups`（面板上的按钮：把按钮的 `kind` 和 `args` 原样传给 `agent_act`）、`limits`、`kinds`、`allowed` / `why`、`note` |
| `agent_observe` | `{"image": true, "camera": "cam_head"}` | 去掉 `groups` 的 `STATE`；`image` 为真时加一个相机的 JPEG 图片块（宽不超过 640 像素）：`camera` 指定的（`cameras` 里的名字），不给就是第一个。名字不在 `cameras` 里答 `INVALID_INPUT`，并列出可选的。hiBench 回合上 `cameras` 是评测的监控相机 |
| `agent_act` | `{"kind", "args": {}, "wait": true}` | `ACTION` 加 `text`（英文的结果）；`wait` 为真时等动作结束再回 |
| `agent_result` | `{"id", "wait": false}` | `ACTION` 加 `text` |
| `agent_stop` | | `{"stopped": 编号或 null}` |

每个结果有一个 text 块（`<工具>: ok, <message>` 或 `<工具> failed: <CODE>: <message>`，后面跟 `data` 的 JSON），
`structuredContent` 是 `{ok, code, message, data, frames}`，和 hiRobot 的 MCP 服务一样。没做成的一律是
`isError: true` 的工具结果，不是 JSON-RPC 错误：`BUSY`（另一个动作在跑，或另一个等待中的调用：一次一个）、
`NO_ROBOT`、`LEASE_PREEMPTED`（人接管了）、`ESTOPPED`、`REFUSED`（不是 agent 仿真，或这台机器人做不了）、
`INVALID_INPUT`、`NOT_FOUND`；动作没做好时是它的状态（`TIMEOUT`、`STOPPED`、`FAILED` 等）。动作在跑时
`agent_observe` 和 `agent_stop` 照常回。没有急停工具，也没有"交还给 agent"的工具：这两件事由人在页面上做。
MCP 发的动作在日志里带 `"via": "mcp"`。

`Host` 必须是 `127.0.0.1`、`localhost`、`[::1]`、hiUI 监听的地址（`--host 0.0.0.0` 时是本机的网络地址和
主机名），或 `--mcp-host NAME` 给的名字。带了 `Origin` 的（只有浏览器会带）必须和服务器同源。其他情况一律
403 `{"code": "mcp_origin"}`，网页（DNS rebinding、别的网站）进不来。

**开了账号时**（`--login`，或 `--host` 不是本机地址），每个 `/mcp` 请求都要带一个 agent 账号的 token：

```
Authorization: Bearer hiui_mcp_...
```

没带、带错、或已吊销，回的都是同一个 401 `{"code": "mcp_token"}`（带 `WWW-Authenticate: Bearer`）；登录
cookie 不算 token。工具能做的和这个账号走 `/api/agent` 一样，不多。MCP 会话属于发 token 的账号。本机、
没开账号时一切照旧，不用 token。

token 由起服务器的人在同一台机器上用 `hiui token` 签发和吊销（它改的是账号文件所在的目录）：

```bash
hiui token issue bot          # bot：已批准、角色是 agent 的账号（在"用户"页设置）
hiui token list               # 编号、账号、签发时间、是否有效；不显示 token
hiui token revoke 29ccadc9    # 吊销一个；--account bot 吊销这个账号的全部
```

`issue` 只显示一次 token；服务器只存它的 SHA-256，放在账号文件旁边的 `users.tokens.json`（权限 0600）。
签发和吊销对正在跑的服务器立即生效。账号被删除、不再是 agent、或不再是已批准状态时，它的 token 跟着失效
（删掉后重建的同名账号拿不回旧 token）。服务器用了 `--users FILE` 时这里也要传。hiAgent 从
`HIAGENT_MCP_TOKEN` 读 token：`HIAGENT_MCP_TOKEN=hiui_mcp_... hiagent run --mcp http://HOST:PORT/mcp`。

## hiBench 评测

评测页和选择页的评测区用这些路由。hiUI 从不 import hiBench，而是运行 `hibench` 命令（`$HIUI_HIBENCH`，否则
`PATH` 上的 `hibench`），从 `--bench`（默认 `$HIUI_HOME/bench`）读结果，这里启动的评测也写在那里。出错时除了
`detail` 还有固定的 `code`（`bench_busy`、`bench_unavailable`、`bench_not_ready`、`bench_no_suite`、`bench_env_missing`、
`bench_bad_field`……）和它的 `args`。

结果，只读：

| 路由 | 回复 |
|---|---|
| `GET /api/bench/runs` | `{"root", "runs": [RUN, ...]}`：结果目录下的评测，新的在前（最多 200 个）。 |
| `GET /api/bench/runs/{id}` | 一个 `RUN`，另加 `spec`、`versions`、`tasks`、`groups`、`per_episode` 和 `ended_counts`。没有这个评测时回 404。 |

`RUN` 是 `{"id", "benchmark", "policy", "state", "host", "started", "finished", "modified", "episodes",
"episodes_expected", "summary", "files", ...}`；`state` 是 `finished`、`running` 或 `stopped`。

启动评测（启动、停止，以及下面的回合启动：开了账号时要已批准、不是 `agent` 的账号，否则 403 `bench_not_allowed`；`Origin` 是别的网站的请求同样被拒）：

| 路由 | 请求体 | 回复 |
|---|---|---|
| `GET /api/bench/launch` | | `{"available", "hibench", "why", "suites", "run", "log", "may_start"}`：有没有 hibench、它的套件、这里启动的评测和最近几行输出。 |
| `POST /api/bench/launch/suites` | | 重新向 hibench 读套件列表（setup 检查，要几秒）。 |
| `POST /api/bench/launch` | `{"suite", "policy", "tasks", "trials", "max_steps", "options", "policy_options", "continue_on_error"}` | 启动 `hibench run`；回复 `{"run", "log"}`。policy 文件要给绝对路径。这里启动的评测还在跑时回 409 `bench_busy`。 |
| `POST /api/bench/launch/stop` | | 停掉那次评测，回复 `{"run", "log"}`（SIGINT，`HIUI_BENCH_STOP_S` 秒后 SIGTERM，默认 10）。没有在跑的回 409 `bench_not_running`。 |

给 agent 面板跑一个回合（选择页的评测区）：

| 路由 | 请求体 | 回复 |
|---|---|---|
| `GET /api/bench/catalog?refresh=false` | | `{"available", "why", "suites": [...], "featured": [套件, ...]}`，每个套件一张卡（LIBERO、RoboDojo、LocoManiLab），不带任务列表。`featured`：评测区"精选"的套件和顺序（[预设](config.zh-CN.md#预设)）。 |
| `GET /api/bench/catalog/{suite}?variant=` | | 套件和它的任务：`title`、`robot`、`simulator`、`tasks`、`ready`、`why`、`variants`、`trial_pick`、`panel_note`。未知套件回 404，未知变体回 400。 |
| `POST /api/bench/catalog/start` | `{"suite", "task", "trial": 0, "variant": null}` | 用 `hiui_agent` policy 在 hibench 的 agent 轨道上启动一个回合（RoboDojo 在 hibench 支持时还加 `-o cartesian=true`，面板才有机械臂按钮；套件的回复里是 `agent_options`）；回复 `{"run", "log"}`。套件或任务在这里跑不了时回 409 `bench_not_ready` 或 `bench_task_assets`。 |

这里启动的评测的实时画面：

| 路由 | 回复 |
|---|---|
| `GET /api/bench/live` | 来自 hibench monitor 的 `{"status", "reason", "run", "episode", "state", "episodes", "cameras", "scene", ...}`；还没有评测时 `{"status": "none"}`，hibench 不支持 `--monitor` 时 `"unavailable"`、`"reason": "no_monitor"`。每个相机的 `n` 随每一帧变化。 |
| `GET /api/bench/live/frames/{camera}` | 那个相机最新的 JPEG。第一帧之前回 404。 |

没连机器人、在这里驱动一个回合时，`GET /api/model*` 画的是回合的整个场景；`agent` 账号在那里回 403。

## 读数

| 路由 | 回复 |
|---|---|
| `GET /api/status` | 机器人的健康读数和告警，来自控制循环每秒刷新一次的缓存：`battery`、`max_joint_temperature`、`joint_temperature`（按关节名）、`board_temperature`、`joint_faults`、`fault`、`audit`、`safety`、`command`、`extra`（厂商状态字段）、`skill_running`、`sources`、`limits`、`alerts`。机器人不报告的字段是 `null` 或空。 |
| `GET /api/events?since=N` | 从第 `N` 条起的命令事件：`[{"t", "kind", "lease", "priority", "call", "detail", "parts"}, ...]` |

每条告警是 `{"level": "red" | "yellow", "key", "section", "text", "args"}`，红色在前。

## 实时推送（WebSocket）

`WS /api/stream` 每秒推 20 条 JSON 消息：

- 没连机器人时是 `{"type": "idle"}`。
- `{"type": "obs", ...}`：最新的观测。`t`、`loop_hz`、`control_hz`、`obs_age`（秒）、`sources`
  （`{名字: {"age", "seq"}}`）、`control`、`lease_note`、`estopped`、`error`、`target`、`sent`、`velocity`
  （生效中的走路命令，或 `null`）、`joint_pos`、`joint_vel`、`joint_torque`、`base_rpy`、`base_position`、`gripper`、
  `ee_poses`、`cameras`、`depth`（有深度图的相机），以及 `extra`：机器人 `Observation.extra` 里的读数，数字或最多
  16 个数的数组，比如 Mondo Beni 的 `head_angular_velocity`。有 `velocity_joints` 的机器人还有 `joint_velocity_cmd`
  （`{名字: rad/s}`，不转时为 0）。`agent_control` 在 agent 的租约拿着机器人时为 true。`wrench`、`tactile` 和
  `tactile_full` 是力和触觉读数，格式同 hiRobot 的实时监视器（`docs/live.md`）；传感器列表是 `GET /api/session` 的
  `force_sensors`。超过 1024 个单元的触觉阵列只有汇总。
- 每秒还有一条 `{"type": "status", ...}`：字段和 `GET /api/status` 一样，另加 `events`，即上一条 status 以来的命令事件。

相机画面也走这个连接。发 `{"type": "cameras", "views": [...]}`，里面是相机名，深度图写 `depth:<名字>`（最多 16 个，
每条新消息替换整个列表）。每张新画面是一条二进制消息：一个字节的视图名长度、UTF-8 的视图名、然后是 JPEG（每个视图约每秒 15 张）。

开了账号时，握手要带登录 cookie。服务端每秒再查一次，退出登录或账号被删后以 4401 关闭连接。
连接断开时如果它正控制着真机，hiUI 放开控制，机器人保持姿态。

## 相机

每个流都要 OpenCV（`hiui[camera]`，没有时回 501），格式是 MJPEG（`multipart/x-mixed-replace`），最宽 640 像素，
每秒约 15 帧。

| 路由 | 回复 |
|---|---|
| `GET /api/cameras/{name}.mjpg` | 相机的彩色画面。本次会话里还没出过画面时回 204。 |
| `GET /api/cameras/{name}/depth.mjpg?near=0.2&far=5` | 相机的深度图，伪彩色：`near` 米及更近是蓝色，`far` 米及更远是红色，没有读数是黑色。没出过深度图时回 204；不满足 `0 <= near < far <= 65` 时回 400。 |
| `GET /api/cameras/{name}/depth` | 最新深度图的 `{"min", "max", "valid", "near", "far"}`：最近和最远的读数（米）、有读数的像素占比，以及色标的默认两端。没有深度图的相机回 404。 |

## 3D 模型

只读：这些只用来画机器人，从不命令它。

| 路由 | 回复 |
|---|---|
| `GET /api/model` | `{"available": true, "bodies", "geoms", "meshes", "key", "unmatched_joints"}`；机器人没有可画的模型时是 `{"available": false, "reason", "detail"}`。 |
| `GET /api/model/mesh/{i}?k=KEY` | 第 `i` 个网格：小端 `u4` 顶点数、`u4` 面数、float32 顶点、uint32 面。请求时可 gzip。`KEY` 不是当前模型的时回 409。 |
| `GET /api/model/pose` | `{"key", "t", "pose"}`：按最新观测，每个刚体一行 `[x, y, z, qw, qx, qy, qz]`。 |

## 示例

连上 MuJoCo 里的 G1（`sim` 下会话一连上就获取控制），弯一下左肘，然后放开控制并断开：

```bash
B=http://127.0.0.1:8600
curl -s -X POST $B/api/session -H 'content-type: application/json' \
     -d '{"config": "unitree_g1_mujoco", "mode": "sim"}' > /dev/null
curl -s -X POST $B/api/targets -H 'content-type: application/json' \
     -d '{"targets": {"left_elbow": 0.5}}'          # {"ok":true}
sleep 2                                             # 0.5 rad，0.5 rad/s：1 秒
curl -s -X POST $B/api/release                      # {"control":false}
curl -s -X DELETE $B/api/session                    # {"connected":false}
```

用脚本让机器人走路，见 [`examples/walk_over_http.py`](../examples/walk_over_http.py)：
它连上 MuJoCo 里的 Mondo Beni，切到走路控制器（`POST /api/motion`），每 0.1 秒发一次
`POST /api/velocity`，最后让它站住并断开。要装 `hiui[wbc]`，控制器的文件也要放好。

开了账号时，先登录，再带上 cookie：

```bash
curl -s -c cookies.txt -X POST $B/api/auth/login -H 'content-type: application/json' \
     -d '{"name": "alice", "password": "..."}'
curl -s -b cookies.txt $B/api/session
```
