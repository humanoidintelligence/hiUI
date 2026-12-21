# hiUI examples

How to use hiUI from your own code. Each example runs against a hiUI server you start
yourself (`hiui`); the [HTTP API](../docs/api.md) lists every route.

| Example | What it does |
|---|---|
| [drive_agent_panel.py](drive_agent_panel.py) | Drives the agent panel (`/#agent`) of a robot a person has handed to the agent: opens it in headless Chrome at 1280×800 and clicks its buttons, saving a screenshot and the action of every step. `--fake` replays a script ([agent_panel_arm.json](agent_panel_arm.json), [agent_panel_arm_zh.json](agent_panel_arm_zh.json) with `--lang zh`, [agent_panel_bench.json](agent_panel_bench.json)) with no model; `--model openai` or `--model anthropic` lets a computer-use model click (needs `OPENAI_API_KEY` or `ANTHROPIC_API_KEY`); `--mode api` gives the model the agent API as tools instead of screenshots. Needs Chrome or Chromium and `websockets`. The model paths have not been run against the real APIs yet. |
| [walk_over_http.py](walk_over_http.py) | Connects Mondo Beni in MuJoCo, switches it to its walking controller and walks it forward for 3 s over the HTTP API, then stands it and disconnects. Needs `hiui[wbc]` and the controller's files; standard library only. `--config`, `--vx`/`--vy`/`--wz`, `--seconds` and `--url` change what it does. |
