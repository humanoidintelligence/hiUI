# Changelog

User-facing changes in each hiUI (formerly hiApp) release, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Before 0.1.0, any
release may change the interface incompatibly; such changes are listed under
"Removed" or "Changed" and marked **breaking**.

## [0.0.10] - 2026-12-22

The home page builds its panels from what the robot reports, and the choices hiUI made per
config move into a presets file. Needs hiRobot 0.0.18; reads hiRobot 0.0.20's joint groups,
camera roles and `quadruped` kind when they are there.

### Added

- Panels button in the home page's stage caption: show or hide each panel (cameras, depth,
  force and touch, readings) and choose the view the page opens on, kept per config in the
  browser. A hidden panel comes back from the same menu.
- Readings panel: the numbers a robot reports in `Observation.extra` (an IMU's angular
  velocity, ...), one row each with its value and a short curve, with no change to hiUI for a
  new sensor.
- `GET /api/session` gives each joint's `group` and `cameras_info` (`[{name, role}]`) when the
  robot declares them (hiRobot `Joint.group`, `Camera.role`). The Joints card groups by
  `group` before guessing from names, the thumbnails put head, scene and wrist cameras first,
  and agent mode opens on the head (else a scene) camera.
- A robot of kind `quadruped` is listed under "Robot dog", and a quadruped hiBench episode gets
  the agent's sideways walk buttons.

- Presets: the choices hiUI makes per config (the picker's featured configs and their order,
  default motion controls, robot icons, the overview panels a config hides, the benchmark
  section's Featured suites) are in the package's `presets.yaml`; `HIUI_PRESETS=<file>`
  merges a file of your own over it. See the configuration docs, "Presets". `GET /api/configs`
  gives each config's `glyph` and `ui`, `GET /api/session` its `ui`, and
  `GET /api/bench/catalog` the `featured` suites.

### Changed

- Featured configs hide depth and force and touch by default, as before, but the Panels menu
  can now turn them on.
- Starting a benchmark episode while another runs asks whether to end that one, then starts
  the new one; before, the start was refused as busy.
- `pyyaml` is a direct dependency (it came with hiRobot before).

## [0.0.9] - 2026-12-21

Agent mode: a panel and MCP tools for a model to drive a simulated robot or a hiBench episode,
and a benchmark section and Bench page that start hiBench runs. Needs hiRobot 0.0.18.

### Added

- `agent_observe` takes `camera` (a name from `cameras`): that camera's image instead of the
  first one's, so an agent on a RoboDojo episode can look through the wrist cameras.
- MCP tools for agent mode: `POST /mcp` on hiUI's own port serves the agent actions to an
  agent that calls tools (hiAgent, any MCP client over streamable HTTP): `agent_capabilities`,
  `agent_observe` (state and a camera image), `agent_act`, `agent_result` and `agent_stop`, with
  the hi* result shape `{ok, code, message, data, frames}`. Same actions as the panel; the
  person's take-over and e-stop stay on the page. With accounts (`--login`, or off this
  machine) it needs an agent account's token, `Authorization: Bearer <token>`, issued and revoked
  with the new `hiui token issue|list|revoke`; on this machine without accounts, no token. See the
  API's "MCP tools".
- Agent mode walks at speeds that start the robot: no slower than hiWBC's measured
  `start_speed` (hiWBC 0.0.10, `profile_info()["locomotion"]`), so RP1, H2 and Microduck now
  finish a 0.5 m walk and a 45° turn. PM01 and T800, which do not turn in place, walk forward
  while they turn, with 10 s for a turn.
- Agent mode gives end effector buttons to more simulated robots: hiUI now adds
  `mink_ik` to any config MuJoCo loads, not only the `*_mujoco` presets, and one layer can
  serve several bodies (two arms). With hiRobot 0.0.18, 25 of the 54 simulated configs get them
  (11 before). Robots whose end effectors have no frame still get none, and two-body arms
  (`franka_ur5e_dual`, `ur5e_dual`) wait for hiRobot to give `mink_ik` the combined MuJoCo
  model; the session's `ik_note` says which.
- **Choose a benchmark** on the robot picker, under the robot cards: one card per hiBench suite
  (Featured: LIBERO, RoboDojo, LocoManiLab), with its own search and filter. A card opens a task
  list and **Start** runs one episode for the agent panel on hibench's agent track; tasks whose
  assets are missing here are greyed out. Starting disconnects a connected robot first (a real
  one asks).
- On a RoboDojo episode the panel has arm moves for both arms (with a hiBench that takes
  `-o cartesian=true`), and every run camera, wrist cameras included, is on the rail;
  `agent_observe` takes `camera` to look through one of them.
- A benchmark episode shows its whole simulated scene in 3D (with a hiBench whose monitor
  sends the scene), with no robot connected.
- The agent panel's end effector, gripper and base buttons are laid out as a gamepad; end
  effectors also turn; a person gets hand opening sliders.
- Force and tactile display for robots with those sensors: wrench as arrows, curves or
  numbers, tactile as a heat map or summary.
- Featured configs: `franka_fr3_hand_mujoco_ik` (arm with gripper, cameras and IK) and
  `agilex_piper_dual_mujoco_ik` (two PiPER arms with IK), the G1 with Dex3 hands, the duck and
  the Go2 robot dog (a new Robot dog filter). The top bar's robot menu has **Switch config**.
- Agent mode (simulation only): an agent panel on the home page (`/#agent` and
  `hiui --page agent` open it) for a model that works a screen by screenshots and clicks: a
  fixed 440 px column on the right with large labelled buttons, the status as text on the left,
  the camera or 3D view in between, and no animation while it shows. Each button
  is one bounded action (walk, turn, end effector move, gripper, skill, hold) that the server
  runs to its end and reports in words; one action runs at a time. The robot menu can connect
  in agent mode, hand the robot to the agent and take it back. A single-body arm gets
  hiRobot's `mink_ik` in agent mode so its end effector buttons work (needs `hirobot[ik]`,
  Python 3.11 or later). Each action is one log line under `$HIUI_HOME/agent/`. The API is
  in `docs/api.md`, "Agent mode".
- Bench page (no robot needed): the hiBench results under `--bench DIR` (default
  `$HIUI_HOME/bench`), a run's tasks and episodes. With `hibench` found (`$HIUI_HIBENCH` or
  `PATH`) it starts and stops one run; with a hibench that takes `--monitor` it shows the run
  live (episode, steps, cameras). Starting needs a login when accounts are on; `agent` accounts
  cannot start. See `docs/features.md`, "Bench".
- The agent panel can drive a hiBench episode, with no robot connected in hiUI: run a
  simulated suite with the policy `examples/benchmark/hibench_policy.py:HiUiAgentPolicy` and
  the home page shows the run's camera with the panel; each episode's robot takes the panel's
  end effector, gripper and hold buttons, and a person can take over, hand back or end the
  episode from the buttons under the status; the agent reports success or failure (recorded,
  not scored). See `docs/api.md`, "Agent mode
  on a hiBench episode".
- On a hiBench episode the agent panel also has joint "+"/"−" buttons when the suite takes
  joint positions, and forward / turn buttons (sideways for a humanoid) when it takes base
  velocity, as on a robot connected in hiUI. A suite that takes motion latents gets no buttons,
  and the status says why.
- An `agent` account role (users page, "Make agent"): it may use the agent routes, the e-stop
  and read-only requests only. Existing user files read as role `user`.
- `examples/drive_agent_panel.py` drives the agent panel in headless Chrome (no Playwright):
  it replays a click script (`--fake`, no model) or lets OpenAI's or Claude's computer-use
  model click the panel (`--model openai|anthropic`, needs the API key), or gives the model
  the agent API as tools (`--mode api`). Every step's screenshot and action are saved. The
  model paths have not been run against the real APIs yet. See `docs/api.md`, "Driving the
  panel with a model".

### Changed

- The robot picker shows one config per kind of robot (arm with gripper and cameras, two
  arms, walking humanoid, toy) under the new Featured filter; the
  filters are Featured, Arm, Humanoid, All, and a search looks through all configs. `GET /api/configs` gives each config's `featured` kind.
- **Requires hiRobot 0.0.18 or later** (was 0.0.15); `hiui[wbc]` installs hiWBC 0.0.10 or later (was 0.0.8).
- Side nav order: Home, Info, Skills, Motion, Agent, Log (Skills and Motion swapped, Log
  last). The Bench page has no side nav item for now: open it at `#bench`. The phone tab bar
  keeps five tabs (Home, Info, Skills, Motion, Log); Agent has none there yet. The README notes
  the phone layout is still in development.
- Camera views come over the page's WebSocket instead of one MJPEG connection each, so many
  cameras no longer use up the browser's connections.
- Larger text and controls: body text 15 px (was 14), buttons 36 px tall (was 32), the side
  nav 72 px wide (was 64), the status bar 32 px.
- The subtitle is now "The Interface for the hiAgent Framework" (README, docs site, package
  description, `hiui --help`).

## [0.0.8] - 2026-12-15

The walking extra installs hiWBC from PyPI.

### Changed

- `pip install 'hiui[wbc]'` installs hiWBC 0.0.8 or later from PyPI; it was hiWBC 0.0.7 from its
  git repository. The install instructions also take hiRobot from PyPI.

## [0.0.7] - 2026-12-15

hiApp is now hiUI.

### Changed

- **breaking**: hiApp is renamed hiUI. The package is `hiui` (`pip install hiui`, `import hiui`),
  the command is `hiui`, and the repository and online docs move to
  <https://github.com/humanoidintelligence/hiUI> and <https://humanoidintelligence.github.io/hiUI/>.
  The data folder is `~/.cache/hiui` and its variable `HIUI_HOME`; the other variables are
  `HIUI_DATA` and `HIUI_VIZ`. An existing `~/.cache/hiapp/users.json` or `~/.hiapp/users.json`
  is still used until `~/.cache/hiui/users.json` exists, and `HIAPP_HOME` is still read when
  `HIUI_HOME` is unset. `HIAPP_DATA` and `HIAPP_VIZ` are no longer read. The browser forgets
  its saved language, theme and last connection settings once.

## [0.0.6] - 2026-12-13

Online docs, a walking example for scripts, and a new default place for the accounts file.
Needs hiRobot 0.0.15.

### Added

- Online documentation at <https://humanoidintelligence.github.io/hiApp/>, in English and
  Chinese: install, the pages, configuration, and the HTTP API. The same pages are in `docs/`.
- `examples/walk_over_http.py` walks Mondo Beni in MuJoCo from a script over the HTTP API
  (needs `hiapp[wbc]`); `examples/README.md` lists the examples. They are in the source
  distribution, not in the wheel.

### Changed

- **breaking**: the accounts file is now `~/.cache/hiapp/users.json` by default, and the new `HIAPP_HOME`
  environment variable moves the folder (`--users` still picks the file). If only the old
  `~/.hiapp/users.json` exists, hiApp keeps using it and says at start where the new default
  is; move the file there to switch. Nothing is moved or deleted for you.

## [0.0.5] - 2026-12-12

hiRobot's new simulated robots, walking for all of them, and wheel speed control on Mondo
Beni. Needs hiRobot 0.0.15.

### Added

- hiRobot's new MuJoCo robots: Mondo Beni (`mondo_beni_mujoco`), EngineAI PM01 and T800
  (`engineai_pm01_mujoco`, `engineai_t800_mujoco`), and RoboParty RPO and RP1
  (`roboparty_rpo_mujoco`, `roboparty_rp1_mujoco`). Their joints are grouped by limb
  (left / right leg, arm, wheel, head) with short names.
- With `hiapp[wbc]`, each of them gets a walking controller on the Motion page (Beni Loco,
  EngineAI Loco, RoboParty Loco), walked with the keys or the arrow pad like the G1.
- Mondo Beni's wheels have a speed slider in rad/s (±10) in joint control. A wheel spins
  while the slider is held and stops when it is let go or the page is closed. It is not
  offered while a walking controller drives the wheels. Without a balance controller Beni
  tips over soon after its wheels turn, so on the ground this only shows that the wheels
  respond.
- The Info page lists **Robot readings**: the numbers a robot reports with each observation,
  such as Beni's head gyro (`head_angular_velocity`). Robots that report none don't show it.
- A sim robot whose model file is not on this machine is marked **Model not installed** in
  the picker and on the Motion page, and cannot connect. Its card says how to put the model
  in place (hiRobot's `fetch_hint`). A model installed while hiApp runs is picked up at once.

### Changed

- Walking speeds follow each controller's tested range on every axis, which may be one-sided
  or zero. A direction the robot does not walk is greyed out on the arrow pad. A robot that
  needs a minimum speed to step (EngineAI PM01 forward, 0.4 m/s) gets at least that speed
  while a key is held, and the speed slider runs from that minimum up to the maximum.
- hiApp needs hiRobot 0.0.15 or later (was 0.0.14); `hiapp[wbc]` installs hiWBC 0.0.7 (was 0.0.4).

## [0.0.4] - 2026-12-11

Depth images from RGB-D cameras, and hiRobot's Pollen Robotics robots. Needs
Python 3.10 and hiRobot 0.0.14.

### Added

- hiRobot's Pollen Robotics configs: Reachy Mini (`pollen_reachy_mini`,
  `pollen_reachy_mini_mujoco`, with `pip install 'hirobot[reachy_mini]'`) and microduck
  (`pollen_microduck`, `pollen_microduck_mujoco`), with their 3D models.
- The Cameras page shows an RGB-D camera's depth image next to its colour image, in false
  colour from 0.2 m (blue) to 5 m (red), with the nearest and farthest reading. Pixels with
  no reading are black. Depth comes from hiRobot's `Observation.depth`, for cameras configured
  with `depth: true`, such as the simulated Unitree G1's head camera.
- The home page lists an RGB-D camera's depth view after its colour view among the camera
  thumbnails. Click it to put it on the stage, where its caption shows the colour scale and
  the nearest and farthest reading.

### Changed

- **breaking**: hiApp needs Python 3.10 or later (was 3.9). hiRobot's MuJoCo simulation
  needs mujoco 3.16, which has no Python 3.9 build.
- hiApp needs hiRobot 0.0.14 or later (was 0.0.9).

## [0.0.3] - 2026-11-29

A fix for the 3D view on older MuJoCo.

### Fixed

- The 3D view draws the Fourier GR1T1 and GR1T2 again with MuJoCo older than 4.0 (what
  Python 3.9 gets): it failed with "Error opening file" because MuJoCo looked for every
  URDF mesh in the URDF's own folder.

## [0.0.2] - 2026-11-28

Walking robots that run a whole-body controller (hiWBC), a Motion page, a new home page
layout and fixes to the 3D view. Needs hiRobot 0.0.9.

### Added

- **Whole-body-controlled robots** (a config with hiWBC's `wbc` layer): hiApp no longer sends
  joint targets to them, which the controller refuses. Walk them with W/S (forward, back),
  A/D (sideways), Q/E (turn) or the arrow pad on the home page, with a speed slider. Letting go
  stands the robot (`hold()`, the controller's own stand). Only the joints the controller leaves
  free get sliders. `POST /api/velocity`. Robot cards show a "Whole-body" tag. In simulation,
  time keeps passing while the robot stands.
- `wbc` extra: `pip install 'hiapp[wbc]'` (Python 3.10 or later) installs hiWBC 0.0.4, for walking
  whole-body-controlled robots and the Motion page.
- An assembly with the `wbc` layer on one part (`layers: [{type: wbc, part: g1}]`) walks too: that
  part walks, the other parts' joints get sliders.
- **Motion page**: a "Motion" nav item for robots with motion controls (with hiWBC installed: SONIC
  and Unitree LSTM on the free-standing MuJoCo G1). One card per controller shows which joints it
  drives, the speed limits and whether its model files are present; switching reconnects the
  simulation with that controller. Switching is simulation-only for now. The hung G1 points to the
  free-standing one. `GET` / `POST /api/motion`.
- Editing the page name after `#` in the address bar opens that page.

### Changed

- The robot list no longer shows motion-control configs (`g1_sonic`, `g1_unitree_loco`) on their own:
  their base robot's card shows "Motion ×2" and you pick one on the Motion page. `--config g1_sonic`
  still works.
- Home page layout: the side nav is a 64 px icon rail (Home, Info, Motion, Skills, Log); the 3D view
  fills the page with a card on the left, cameras top right and the walk pad, speed and Hold at the
  bottom right. The card holds the base attitude and the joint sliders, scrolling inside the card;
  it replaces the joint history charts and the Parts chips. A camera on the big area sits at the
  card's right edge. The 3D view's reset button is at the end of its caption, bottom left. On a
  phone the controls sit above the tab bar. **Reset** moved from the home page into the robot menu
  (click the robot name), which a phone now opens too.
- Base attitude: the horizon and roll / pitch / yaw are centred in the box; a fixed-base robot shows
  only "Fixed base".
- Narrow windows: below 1100 px the top bar's health chips show their icon only (value on hover)
  and the mode tag drops the simulator name; a phone shows the state chip only on a fault.
- Robot search also matches the robot id and kind, with space, `_` and `-` treated alike.
- Subtitle: "An App for hi-Series Agentic Robot Software Stacks" (README, `hiapp --help`).

### Fixed

- 3D view: Unitree H1 with Inspire hands moves its fingers and waist; URDF robots (Fourier
  GR1T1 / GR1T2) are drawn with their visual meshes instead of collision cylinders; a robot that
  fell is drawn where it lies.
- The loop rate in the status bar is the real average (a 100 Hz GR2 showed 140–159 Hz).
- The horizon resets when you switch robots, and the status bar clears after disconnecting.
- Chinese joint names are fully translated (fingers, pan, lift, forearm and others); ALOHA's
  grippers are named alike on both arms; English says "1 camera" and "1 end effector"; the
  no-motion text for a fixed-base arm no longer says the robot falls.
- CI: Python 3.9 runs on Ubuntu 24.04; the MuJoCo camera test is skipped when the G1 model is
  not fetched.

## [0.0.1] - 2026-11-27

First public release: a browser app that drives one [hiRobot](https://github.com/humanoidintelligence/hiRobot)
robot, in simulation or on real hardware, without writing code. Every command goes through
hiRobot's command lease and safety gate. Needs hiRobot 0.0.8 or later.

### Added

- **Robot picker**: every built-in hiRobot config, searchable and filtered by type (humanoid,
  arm), each opened in one of three modes: Sim, Real · read-only or Real · control.
  `--config` and `--mode` connect at start. In Sim, every config with a body model runs in
  MuJoCo; the others run on hiRobot's toy body.
- **Home page**: the 3D model of the robot posed from its joint readings (drag to orbit, scroll
  to zoom), or a camera, on a large stage; the other cameras as clickable thumbnails. A side
  panel has the base attitude and a joint history chart per limb (last 10 s) with a legend of
  live values. The 3D view also draws multi-body configs (`franka_ur5e_dual`, `ur5e_dual`).
- **Joint sliders**: a card per limb, a slider per joint within its limits. Targets are
  followed at 0.5 rad/s at most. "Align to current pose" and "Zero".
- **Control switch** that takes or releases the command lease, and shows when another
  program took it. Hold and Reset.
- **E-stop** on every page and on the Space key: calls the robot's `estop()` at once,
  outside the control loop, and refuses every command until Reset.
- **Info page**: the robot's config, joints, control rate, action modes, end effectors,
  health (battery, temperatures, faults) and link timing, with alerts.
- **Skills page**: runs the robot's own actions (walking, gestures) with parameters checked
  against each skill's schema.
- **Log page**: every command the safety gate refused or another program preempted.
- **Accounts**: listening on any address other than localhost, or `--login`, requires a
  login. The first account is the admin (registered with a setup code printed in the
  terminal); later ones wait for the admin's approval. Works behind a tunnel or reverse
  proxy.
- English and Chinese interface, light and dark theme; a phone layout.

[0.0.10]: https://github.com/humanoidintelligence/hiUI/compare/v0.0.9...v0.0.10
[0.0.9]: https://github.com/humanoidintelligence/hiUI/compare/v0.0.8...v0.0.9
[0.0.8]: https://github.com/humanoidintelligence/hiUI/compare/v0.0.7...v0.0.8
[0.0.7]: https://github.com/humanoidintelligence/hiUI/compare/v0.0.6...v0.0.7
[0.0.6]: https://github.com/humanoidintelligence/hiUI/compare/v0.0.5...v0.0.6
[0.0.5]: https://github.com/humanoidintelligence/hiUI/compare/v0.0.4...v0.0.5
[0.0.4]: https://github.com/humanoidintelligence/hiUI/compare/v0.0.3...v0.0.4
[0.0.3]: https://github.com/humanoidintelligence/hiUI/compare/v0.0.2...v0.0.3
[0.0.2]: https://github.com/humanoidintelligence/hiUI/compare/v0.0.1...v0.0.2
[0.0.1]: https://github.com/humanoidintelligence/hiUI/releases/tag/v0.0.1
