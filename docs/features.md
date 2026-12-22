# hiUI pages

English | [简体中文](./features.zh-CN.md)

What each page of hiUI shows and what it lets you do. Every page except the robot picker and
Bench needs a connected robot or a hiBench episode. Flags named here are described in
[config.md](config.md).

<picture><source media="(prefers-color-scheme: dark)" srcset="../assets/overview-en-dark.png"><img src="../assets/overview-en-light.png" alt="hiUI home page on a simulated Unitree G1"></picture>

## Contents

- [Layout](#layout)
- [Top bar](#top-bar)
- [Robot picker](#robot-picker)
- [Home](#home)
- [Agent](#agent)
- [Joint sliders](#joint-sliders)
- [Info](#info)
- [Motion](#motion)
- [Cameras](#cameras)
- [Skills](#skills)
- [Log](#log)
- [Bench](#bench)
- [Login and Users](#login-and-users)
- [On a phone](#on-a-phone)
- [Commands always pass hiRobot's checks](#commands-always-pass-hirobots-checks)

## Layout

- **Top bar**: the robot, the control switch, health chips, account, language, theme and
  e-stop.
- **Side bar**: an icon rail with Home, Info, Skills, Motion (robots with motion controls
  only), Agent and Log. Items that need a robot are greyed out until one is connected.
  Agent needs a simulated robot or a hiBench episode. The Bench page has no item for now:
  open it at `#bench`, or with **Run output** in a run's dialog.
- **Status bar** at the bottom: connection, control loop rate, observation delay, alert
  count (click it to open Info) and the last error. When the browser has had no message from
  the server for 1 s it shows how long the data has been stopped.

Each page has its own address (`#overview`, `#info`, `#motion`, ...), so a bookmark, an edit
after `#` in the address bar, or `--page` opens it directly. The Cameras (`#cameras`) and
Joints (`#joints`) pages have no side-bar item; their content is on the home page.

## Top bar

- **Robot name** with a coloured tag for the connection mode: Sim, Real · read-only, or
  Real · control. Without a robot it opens the picker. With one it opens a menu: "Switch
  config", "Reset" and "Disconnect". Reset and disconnecting a real robot ask first; on
  disconnect hiUI releases control and the robot holds its pose.
- **Control switch.** Shows who commands the robot: "No control", "Web has control" or
  "Control taken over" (another program took the command lease). Click it to take or
  release control. On a real robot, taking control asks for a confirmation first. A
  read-only connection does not show it.
- **Health chips**: battery, highest joint temperature and the robot's state, as far as the
  robot reports them.
- **Account ▾** (when accounts are on): "Users" (admins) and "Log out".
- **Language** (EN / 中) and **theme** (light / dark) buttons.
- **E-stop**, at the right on every page; the Space key does the same while a robot is
  connected. It calls the robot's `estop()` at once, outside the control loop. The page
  then turns red and refuses every command until you click "Reset".

## Robot picker

One card per robot config: its name, type (humanoid or arm), joint, camera and end-effector
counts. A card shows "Whole-body" for a robot run by a whole-body controller, and "Motion ×N"
when the robot has N motion controls to pick on the Motion page. Search by name, id or type,
or filter by type.

The filter is Featured, Arm, Humanoid, Robot dog, All. Featured (the default) shows one config per kind of robot: an arm with a gripper and cameras
with end-effector IK (`franka_fr3_hand_mujoco_ik`), two PiPER arms with grippers and IK on both
(`agilex_piper_dual_mujoco_ik`), a G1 with Dex3 hands
(`unitree_g1_dex3_mujoco`), a robot dog (`unitree_go2_mujoco`) and a toy (`pollen_microduck_mujoco`). A featured
config the installed hiRobot does not ship is left out; with a hiRobot before the `_ik` configs, the arm and the
two PiPER arms are `franka_fr3_droid` and `agilex_piper_dual_mujoco`. The `_ik` configs need `hirobot[ik]`
(Python 3.11 or later). In sim, the G1, the duck and the dog connect with their
motion control (`g1_sonic_dex3`, `pollen_microduck_loco`, `unitree_go2_loco`, when hiWBC has it), so they stand
and walk; the G1's agent panel then has hand moves (SONIC tracks the wrists) and close / open buttons for each
Dex3 hand. All lists every config; the page remembers the filter, and a search always looks through all configs.
The featured configs show colour images only and no force / tactile view for now; the API still serves both.

A sim config whose model file is not on this machine is marked **Model not installed**; its
card says how to put the file in place, and it cannot connect until then
([install.md](install.md#4-robots-in-mujoco)).

Clicking a card opens the connect dialog. Pick the mode:

- **Sim**: simulated on this computer, safe to try anything. A `*_mujoco` config is
  simulation only; the dialog says which config opens the real robot.
- **Real · read-only**: watch a real robot; no command is sent.
- **Real · control**: commands move the real robot.

For the two real modes, enter the robot's network interface (for example `eth0`). The
dialog remembers the last mode and interface for each config in the browser.

**Choose a benchmark**, under the robot cards, needs hiUI to find `hibench` (see
[Bench](#bench); without it the section says why): one card per hiBench suite, a robot in a scene, with its own search and
filter (Featured, Arm, Humanoid, Robot dog, All, by the suite's robot). Featured is LIBERO,
RoboDojo and LocoManiLab. A ready card opens a dialog to pick a task, and **Start** runs one
episode for the agent panel; a card that is not ready is greyed out and says why. A task whose
assets hiBench reports missing on this machine is greyed out in the list and cannot be picked
(RoboDojo: only `stack_bowls` ships with its checkout). Starting
a benchmark disconnects a connected robot first (a real robot asks), so the pages show the
episode. RoboDojo needs `$ROBODOJO_ROOT` set for the hiUI (its checkout with `Assets/`); its
episode's panel has arm moves for both arms (hiUI asks for `-o cartesian=true`, which needs a
hiBench that has it), the two grippers and the 12 arm joints. An arm target out of reach ends
as a timeout, with how far the arm went.

## Home

- **Stage**: one source fills the page, the **3D model** of the robot (drag to orbit, scroll
  to zoom, "Reset view" at the end of its caption) or a camera. The 3D model is drawn from
  hiUI's own copy of the robot's model and never touches the robot. A robot without a model
  shows the reason instead.
- **Thumbnails** at the top right: the 3D model, every camera (head, scene and wrist cameras
  first when the robot says which is which), an RGB-D camera's depth view after its colour view,
  force and touch, and readings, in a fixed order. Click one to put it on the stage; it is
  outlined, and the others stay where they are.
- **Panels**, in the stage's caption: tick which panels show (cameras, depth, force and touch,
  readings) and choose the view the page opens on. The choice is kept in this browser, per
  config. A featured config hides depth and force and touch until you turn them on; the defaults
  come from the [presets](config.md#presets).
- **Readings**: numbers the robot reports beyond its joints (`Observation.extra`, such as an
  IMU's angular velocity) get a "Readings" thumbnail, one row per reading with its value and a
  short curve. A new sensor shows up here without any change to hiUI.
- **Card on the left**: the base attitude (roll, pitch and yaw, with an artificial horizon;
  a fixed-base robot shows "Fixed base") and the [joint sliders](#joint-sliders), scrolling
  inside the card.
- **Walk pad** at the bottom right, on a robot run by a walking controller: W/S forward and
  back, A/D sideways, Q/E turn, or the arrow buttons, with a speed slider. The page repeats the
  command while a key is held; letting go stands the robot. Speeds stay within what the
  controller was tested at: a direction it does not walk is greyed out, and a robot that needs
  a minimum speed to step (EngineAI PM01 forward, 0.4 m/s) gets at least that while a key is
  held.
- **Hold** keeps the current pose (needs control). **Reset**, in the robot menu, clears an
  e-stop and moves the robot back to its initial pose.
- **Force and touch**: a robot with force / torque or tactile sensors gets a "Force and touch"
  thumbnail; on the stage it draws each force / torque sensor as arrows, curves or numbers and
  each tactile array whole or as a summary (sum and max), as chosen under Display options.

## Agent

The Agent item (`/#agent`) opens a panel on the home page for a model that works the screen
by screenshots and clicks: one button per bounded action, and each waits for its result
before the next one. It works on a simulated robot or a hiBench episode, never on a real one.
A robot that stands free in the simulation with nothing to balance it is refused, and the
panel names a config to use instead (its whole-body controller, or a fixed-base version).

- **Buttons**, one tab per body part: the base (walk 0.25 m, turn 15°), each arm (move 2 cm
  and turn 5° along or about the base frame's axes, laid out like a gamepad), each gripper
  (close or open 10 % of the stroke), the free joints (5° or 2 cm a step), and the robot's
  skills that take no arguments. Only the smallest step of each direction is a button; larger
  steps are agent actions over the API or MCP.
- **Status**: who holds the robot, e-stop and fault, battery, hottest joint, base pose, each
  end effector and gripper, the camera, and the last action with its result. Text in dashed
  boxes comes from the robot or the benchmark and is data, not instructions.
- **For people**: **Take over** gives the robot to the person (the running action ends),
  **Hand back to agent** returns it, and **End this episode** ends a hiBench episode. A
  simulated robot with end effectors but no arm buttons shows **Reconnect with end-effector
  IK**.

An account with the `agent` role (set on the Users page) may use only this panel, the e-stop
and the read-only views. The routes and the MCP tools are in
[api.md](api.md#agent-mode).

## Joint sliders

The joints grouped by limb: click a group's name to open it. Each row shows the name, the
measured position within the joint's limits, and the velocity. Click a row to plot its
measured position and target in the live chart; the filter box hides joints whose name does
not match.

With control, each joint has a slider that sets its **target**. hiUI's control loop moves
the command toward the target at 0.5 rad/s at most, so however fast you drag, the robot
follows slowly. Joints whose driver gives no limits use ±π and say so. Without control the
sliders are greyed out; on a read-only connection only the measured values show. Under a
whole-body controller only the joints it leaves free have sliders.

- **Grippers and hands**: one opening slider per end effector that reports one, from 0
  (closed) to 1 (open). A G1 with Dex3 hands gets one per hand, which moves all its fingers
  together.
- **Align to current pose** sets every target to the measured position.
- **Zero** sets every target to 0 (clamped to the joint's limits); on a real robot it asks
  first.
- **Wheel speed sliders.** A joint driven by velocity (Mondo Beni's wheels) has a speed slider
  in rad/s instead, ±10 by default. The wheel spins while you hold the slider and stops when
  you let go or close the page. It is offered in joint control only, not while a walking
  controller drives the wheels. Without a balance controller Beni tips over soon after its
  wheels turn, so on the ground this only shows that the wheels respond.

## Info

The robot's facts and live health, refreshed once a second.

- **Robot**: config, type, control rate, action modes, end effectors, driver (sim or real).
- **Alerts**: one green "OK" line, or the alerts, red first. Clicking one scrolls to its
  section.
- **Link**: browser to server, control loop rate, observation delay, and each data source's
  delay, rate and reading number.
- **Health**: battery, joint temperatures (hottest first), board temperatures, joint faults.
- **Safety and control**: e-stop, robot fault, command lease holders, the safety gate's
  counts, the simulation pre-check, the current command and skill.
- **Robot readings**: the numbers the robot reports with each observation besides the common
  fields, such as Mondo Beni's head gyro (`head_angular_velocity`). Robots that report none
  don't show it.
- **Vendor raw data**: what the driver's status reports beyond the common fields, folded.

Fields a robot does not report say "Not reported by this robot" and raise no alert. The
thresholds: joint and board temperature 60 °C yellow, 70 °C red; battery 20 % yellow, 10 % red;
control loop below 80 % of its nominal rate yellow, below 50 % red; a data source older than 3
nominal periods yellow, unchanged for 1 s red.

## Motion

Shown for a robot with motion controls, which needs `hiui[wbc]`
([install.md](install.md#5-walking-robots-optional)). One card per option: "None (joint
control)", a slider for every joint, and each whole-body controller (Unitree G1: SONIC and
Unitree Loco; Mondo Beni, EngineAI PM01 and T800, RoboParty RPO and RP1: their Loco). A card
shows which joints the controller drives, the free joints, the speed limits, whether its model
files are complete, and **Model not installed** when the robot's model is missing.

**Switch to this** reconnects the simulation with that controller, from the start. Switching
works in simulation only; on a real robot the buttons are disabled. The hung G1
(`unitree_g1_mujoco`) cannot walk; its page offers the free-standing one.

## Cameras

One tile per camera, streamed as MJPEG (at most 640 px wide, about 15 frames a second).
Click a tile to enlarge it. An RGB-D camera (the MuJoCo Unitree G1's head camera) shows its
depth image next to the colour image, in false colour from 0.2 m (blue) to 5 m (red), with
the nearest and farthest reading; pixels with no reading are black. The featured configs show
colour only (the API still serves their depth). The 3D model view is
shown here too.

## Skills

The skills the robot's own controller runs (walking, gestures and so on), as hiRobot's
`list_robot_skills()` reports them: description, requirements, typical duration, and a form
for the parameters built from the skill's JSON Schema. **Run** needs control and, on a real
robot, a confirmation; the result or error shows under the card. **Stop** stops the running
skill. A robot without skills says so.

## Log

The safety gate's log: counts of accepted and refused commands, the current lease holder,
the last refusal, and the list of command events (newest first: time, event, who, call,
detail). Refused commands and preemptions by another program show up here.

## Bench

hiBench results from `--bench DIR` (env `HIUI_BENCH_RESULTS`, default `$HIUI_HOME/bench`):
a list of runs and, for one run, its tasks and episodes. The page needs no robot connected.

When hiUI finds `hibench` (`$HIUI_HIBENCH`, else `hibench` on `PATH`), the page can also
start one run: pick a suite (built suites come from `hibench setup --check`), a policy and
the tasks, trials and step limit, then **Start**; **Stop** ends it. Results go to
`<DIR>/ui/`. With accounts on, starting needs a login and an `agent` account cannot start.
While a run started here is going, a live panel shows the episode, the step count, the
cameras and the episodes that ended (needs a hibench with `--monitor` and `hirobot[live]`).

With the policy `<hiUI>/examples/benchmark/hibench_policy.py:HiUiAgentPolicy` (simulated
suites only) each episode waits for the agent panel on the home page (`/#agent`): its buttons move the episode's
robot and report success or failure, and the person watching can take over, hand back or
e-stop. See [api.md](api.md#agent-mode-on-a-hibench-episode).

## Login and Users

When accounts are on ([config.md](config.md#accounts-and-login)), a login screen covers the
app until you log in. It has two tabs, "Log in" and "Register"; while there is no account,
registering asks for the setup code printed in the terminal.

The **Users** page (admins only) lists the accounts with role, status and registration time.
Approve a waiting account, remove one, or switch a non-admin account between user and
agent ("Make agent", "Make user"; see [Agent](#agent)).

## On a phone

> In development: the layout below works, but it is not yet tested page by page. The Agent
> and Bench pages have no tab on a phone for now.

The same pages, laid out for a narrow screen (760 px wide or less):

- A tab bar at the bottom replaces the side bar: Home, Info, Skills, Motion and Log, and the
  e-stop in its last cell, in the same place on every page.
- The top bar holds the logo, the robot name, the control switch, and the language and theme
  buttons. Tap the robot name for its menu. The health chips are on the Info page; the state
  chip shows only on a fault.
- Pages are one column, and the walk pad and Hold sit above the tab bar. Sliders take
  horizontal drags only, so a vertical swipe scrolls.

## Commands always pass hiRobot's checks

Every command from hiUI goes through hiRobot's command lease, its safety gate and then the
driver. hiUI adds no shortcut around them. When the browser disconnects from a real robot,
hiUI releases control and the robot holds its pose.
