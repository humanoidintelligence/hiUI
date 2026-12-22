# Configure hiUI

English | [简体中文](./config.zh-CN.md)

hiUI has no configuration file. Everything is a command-line flag of `hiui` or an
environment variable, listed here. `hiui --help` prints the same flags.

## Contents

- [Command-line flags](#command-line-flags)
- [Environment variables](#environment-variables)
- [Presets](#presets)
- [Connection modes](#connection-modes)
- [Accounts and login](#accounts-and-login)
- [Open hiUI from a phone or another computer](#open-hiui-from-a-phone-or-another-computer)
- [Behind a tunnel or reverse proxy](#behind-a-tunnel-or-reverse-proxy)
- [Settings kept in the browser](#settings-kept-in-the-browser)

## Command-line flags

| Flag | Default | Meaning |
|---|---|---|
| `--config NAME` | none | Connect to this robot at start: a robot config name from the picker, such as `unitree_g1_mujoco` or `g1_sonic`, or a config file. Without it the browser opens on the robot picker. |
| `--mode {sim,view,control}` | `sim` | How to connect with `--config` ([Connection modes](#connection-modes)). |
| `--host ADDR` | `127.0.0.1` | Address to listen on. The default lets only this computer in. Any other address requires an account. |
| `--port N` | `8600` | Port to listen on. |
| `--no-browser` | off | Do not open a browser at start. |
| `--page NAME` | `overview` | Page the browser opens on: `overview`, `motion`, `info`, `cameras`, `joints`, `skills`, `log`, `agent` or `bench`. |
| `--login` | off | Require an account even when listening on this computer only. Use it behind a tunnel or reverse proxy. |
| `--users FILE` | `$HIUI_HOME/users.json` | Accounts file. Used only when accounts are on. With `HIUI_HOME` unset that is `~/.cache/hiui/users.json`; older versions (when hiUI was called hiApp) kept it in `~/.cache/hiapp/users.json` or `~/.hiapp/users.json`, which is still used (with a note at start) until the new file exists. |
| `--mcp-host NAME` | none | Another host name `/mcp` answers to besides the listening address, such as a tunnel's ([api.md](api.md#mcp-tools)). May repeat. |
| `--bench DIR` | `$HIUI_HOME/bench` | Directory of hiBench results the Bench page lists. Runs started from the page write there too. |

At start hiUI prints what it set up:

```
hiUI: http://127.0.0.1:8600/
hiUI on the network: http://192.168.1.20:8600/     (with --host 0.0.0.0 or ::)
hiUI accounts: <the --users file>                  (with accounts on)
hiUI setup code: 1a2b3c4d  (no accounts yet: register the admin with this code)
```

## Environment variables

| Variable | Read by | Meaning |
|---|---|---|
| `HIUI_HOME` | hiUI | hiUI's data folder, `~/.cache/hiui` by default. The accounts file is `users.json` in it unless `--users` is given. The old name `HIAPP_HOME` is still read when `HIUI_HOME` is unset. |
| `HIUI_BENCH_RESULTS` | hiUI | The default of `--bench`. |
| `HIUI_HIBENCH` | hiUI | The `hibench` command the Bench page runs (a path or a command name). Unset: `hibench` on `PATH`. |
| `HIUI_BENCH_STOP_S` | hiUI | Seconds between SIGINT and SIGTERM when a run is stopped from the page, 10 by default. |
| `HIUI_PRESETS` | hiUI | A presets file of your own, merged over the shipped one ([Presets](#presets)). |
| `HIAGENT_MCP_TOKEN` | hiAgent | The MCP token hiAgent sends to hiUI's `/mcp` (`hiui token issue`, [api.md](api.md#mcp-tools)). |
| `MUJOCO_GL` | MuJoCo | OpenGL backend for MuJoCo's camera rendering. Set `egl` (or `osmesa`) on a computer without a display. |
| `NUMPY_MADVISE_HUGEPAGE` | numpy | `hiui` sets it to `0` at start unless it is already set. That avoids control-loop stalls over 20 ms from huge-page compaction while recordings are saved. Set it to `1` to keep numpy's default. |
| `PYTHONUNBUFFERED` | Python | Set to `1` when hiUI's output goes to a file or a pipe, so the addresses above show up at once. |

## Presets

The choices hiUI makes per config are in `presets.yaml`, shipped in the package
(`src/hiui/presets.yaml`, whose comments list every key): which configs the picker features
and in what order, the motion control a featured config connects with, a robot's card icon,
which overview panels a config hides (`ui`), and the benchmark section's Featured suites. A
config that is not in the file follows what the robot reports.

To change them, write a file of the same shape and point `HIUI_PRESETS` at it. It is merged
over the shipped file: a config's or robot's entry key by key, `bench.featured` replaced.
hiUI reads it again when it changes; a file that does not read is an error naming the file
and the key.

```yaml
configs:
  my_lab_arm: {featured: arm, ui: {hide: [force], main_camera: wrist}}
  unitree_g1_dex3_mujoco: {default_motion: g1_unitree_loco}
robots:
  my-lab-arm: {glyph: "🦾"}
bench:
  featured: [robodojo, libero]
```

## Connection modes

The mode is picked in the connect dialog, or with `--mode` together with `--config`.

| Mode | How hiUI builds the robot | What you can do |
|---|---|---|
| `sim` | `make_robot(config)` | Everything. hiUI takes control at once and asks for no confirmations. |
| `view` | `hirobot.sim.view.open_read_only(config)` | Watch only. The driver opens no command channel, and the control buttons are hidden. |
| `control` | `make_robot(config, overrides=...)` | Command a real robot. Taking control, Reset, Zero and each skill ask for a confirmation first. |

In `sim`, a config runs in MuJoCo when its body model is on this machine, and on hiRobot's
toy body (joints only, no physics, no camera images) when it is not
([install.md](install.md#4-robots-in-mujoco)). A `*_mujoco` config is simulation only and
needs its model: without it, connecting is refused with **Model not installed**.

For the real modes the connect dialog asks for the robot's network interface and passes it
as `overrides={"body": {"driver": {"network_interface": ...}}}`. Try every config in `sim`
before `control`, and start a real robot in `view`. Switching motion controls and walking
work in `sim` only.

## Accounts and login

Accounts are on when hiUI listens on any address other than `127.0.0.1`, `localhost` or
`::1`, or when `--login` is given. Then every API call and the WebSocket need a logged-in
account. The page itself and its static files do not, so the login page can show.

- **First account.** The first account registered becomes the admin. Registering it needs
  the setup code hiUI prints in the terminal. A new code is made at each start and is
  printed only while there is no account.
- **Later accounts** wait until an admin approves them on the Users page. An admin can
  approve and remove accounts, but cannot remove their own.
- **Names and passwords.** A username is 1 to 32 letters, digits, `_`, `.` or `-`, unique
  regardless of case. A password has at least 8 characters.
- **Failed logins.** After five wrong passwords for one name within 5 minutes, logins for
  that name answer 429 until the oldest of those failures is 5 minutes old.
- **Login sessions.** A login sets the `hiui_session` cookie (HttpOnly, SameSite=Strict;
  Secure when the request came over HTTPS). It stays valid across restarts and expires
  after 30 days without use. Logging out, or an admin removing the account, closes the
  WebSocket at once.
- **The accounts file** (`--users`) holds scrypt password hashes and SHA-256 digests of
  session ids, never the passwords or ids themselves. It is written with mode 0600.
  Deleting it removes every account; the next start prints a setup code again.

Anyone with an approved account can move the robot: there are no read-only accounts.

## Open hiUI from a phone or another computer

Nothing is installed on the phone. Listen on every interface and open the "on the network"
address on the phone:

```bash
hiui --host 0.0.0.0 --config unitree_g1_mujoco
# hiUI on the network: http://192.168.1.20:8600/   <- open this on the phone
# hiUI setup code: 1a2b3c4d  (no accounts yet: register the admin with this code)
```

- The address printed is the one on the computer's default route. On a computer with
  several networks (wired, Wi-Fi, VPN) use the address of the network the phone is on
  (`ip addr`).
- If the phone cannot open the page, the phone and the computer are on different networks,
  the Wi-Fi isolates its clients, or a firewall on the computer blocks the port
  (`sudo ufw allow 8600/tcp`).
- Plain HTTP shows passwords to anyone watching the network. Outside a trusted network, use
  HTTPS through a tunnel or reverse proxy.

## Behind a tunnel or reverse proxy

A tunnel (for example a Cloudflare tunnel) or a reverse proxy reaches hiUI on
`127.0.0.1`, so hiUI cannot tell the request came from outside. Always add `--login`:

```bash
# terminal 1: listen on this machine only, and require accounts
hiui --login --config unitree_g1_mujoco --no-browser
# terminal 2: prints https://<random-name>.trycloudflare.com
cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8600
```

- When the proxy sends `X-Forwarded-Proto: https`, the login cookie is marked Secure.
- A proxy must forward WebSocket upgrades for `/api/stream`.
- A Cloudflare quick tunnel's address changes on every start. A fixed address needs a
  Cloudflare account and domain, or another tunnel (Tailscale, frp).

## Settings kept in the browser

These are stored in the browser's local storage, not on the server:

- The language (English or Chinese; the first time it follows the browser) and the theme
  (light or dark; the first time it follows the system). The two buttons in the top bar
  switch them.
- For each robot config, the last connection mode and network interface used.

A page can be opened directly by its address: `http://127.0.0.1:8600/#info`.
