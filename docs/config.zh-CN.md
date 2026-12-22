# 配置 hiUI

[English](./config.md) | 简体中文

hiUI 没有配置文件，所有设置都是 `hiui` 的命令行参数或环境变量，全部列在这里。`hiui --help` 打印同样的参数。

## 目录

- [命令行参数](#命令行参数)
- [环境变量](#环境变量)
- [预设](#预设)
- [连接方式](#连接方式)
- [账号和登录](#账号和登录)
- [从手机或另一台电脑打开](#从手机或另一台电脑打开)
- [经过隧道或反向代理](#经过隧道或反向代理)
- [存在浏览器里的设置](#存在浏览器里的设置)

## 命令行参数

| 参数 | 默认 | 作用 |
|---|---|---|
| `--config NAME` | 无 | 启动时连这台机器人：选择页里的机器人配置名（如 `unitree_g1_mujoco`、`g1_sonic`）或配置文件。不给时浏览器打开机器人选择页。 |
| `--mode {sim,view,control}` | `sim` | 和 `--config` 一起用时的连接方式（见[连接方式](#连接方式)）。 |
| `--host ADDR` | `127.0.0.1` | 监听地址。默认只有本机能连；其他地址都要账号。 |
| `--port N` | `8600` | 监听端口。 |
| `--no-browser` | 关 | 启动时不打开浏览器。 |
| `--page NAME` | `overview` | 浏览器打开的页面：`overview`、`motion`、`info`、`cameras`、`joints`、`skills`、`log`、`agent` 或 `bench`。 |
| `--login` | 关 | 只听本机时也要账号。经过隧道或反向代理时用。 |
| `--users FILE` | `$HIUI_HOME/users.json` | 账号文件，只在开了账号时用。没设 `HIUI_HOME` 时是 `~/.cache/hiui/users.json`。旧版（hiUI 那时叫 hiApp）放在 `~/.cache/hiapp/users.json` 或 `~/.hiapp/users.json`；新文件还没有时继续用旧文件，启动时提示一句。 |
| `--mcp-host NAME` | 无 | 除监听地址外 `/mcp` 还接受的主机名，比如隧道的（[api.zh-CN.md](api.zh-CN.md#mcp-工具)）。可以给多次。 |
| `--bench DIR` | `$HIUI_HOME/bench` | 评测页列出的 hiBench 结果目录。从页面启动的评测也写在这里。 |

启动时 hiUI 打印它准备好的东西：

```
hiUI: http://127.0.0.1:8600/
hiUI on the network: http://192.168.1.20:8600/     （--host 0.0.0.0 或 :: 时）
hiUI accounts: <--users 指定的文件>                 （开了账号时）
hiUI setup code: 1a2b3c4d  (no accounts yet: register the admin with this code)
```

## 环境变量

| 变量 | 谁读 | 作用 |
|---|---|---|
| `HIUI_HOME` | hiUI | hiUI 的数据目录，默认 `~/.cache/hiui`。没给 `--users` 时，账号文件是其中的 `users.json`。没设 `HIUI_HOME` 时仍读旧名 `HIAPP_HOME`。 |
| `HIUI_BENCH_RESULTS` | hiUI | `--bench` 的默认值。 |
| `HIUI_HIBENCH` | hiUI | 评测页运行的 `hibench` 命令（路径或命令名）。没设时用 `PATH` 上的 `hibench`。 |
| `HIUI_PRESETS` | hiUI | 自己的预设文件，合并到包里那份上面（[预设](#预设)）。 |
| `HIUI_BENCH_STOP_S` | hiUI | 从页面停止评测时，SIGINT 和 SIGTERM 之间等的秒数，默认 10。 |
| `HIAGENT_MCP_TOKEN` | hiAgent | hiAgent 发给 hiUI `/mcp` 的 MCP token（`hiui token issue`，[api.zh-CN.md](api.zh-CN.md#mcp-工具)）。 |
| `MUJOCO_GL` | MuJoCo | MuJoCo 渲染相机用的 OpenGL 后端。没有显示器的电脑上设成 `egl`（或 `osmesa`）。 |
| `NUMPY_MADVISE_HUGEPAGE` | numpy | 没设时 `hiui` 启动时设成 `0`，避免保存录制时大页内存整理让控制循环卡顿超过 20 ms。设成 `1` 保留 numpy 的默认行为。 |
| `PYTHONUNBUFFERED` | Python | hiUI 的输出写到文件或管道时设成 `1`，上面的地址才会马上出现。 |

## 预设

hiUI 按配置做的选择写在包里的 `presets.yaml`（`src/hiui/presets.yaml`，注释里列了每个键）：选择页精选哪些配置、
什么顺序，精选配置默认连哪个运控，机器人卡片的图标，概览为某个配置隐藏哪些面板（`ui`），评测区"精选"的套件。
文件里没写的配置按机器人自己报告的能力显示。

要改的话，写一个同样格式的文件，用 `HIUI_PRESETS` 指向它。它合并到包里那份上面：一个配置或机器人的条目按键合并，
`bench.featured` 整个替换。文件改了 hiUI 会重新读；读不了的文件报错，写明是哪个文件、哪个键。

```yaml
configs:
  my_lab_arm: {featured: arm, ui: {hide: [force], main_camera: wrist}}
  unitree_g1_dex3_mujoco: {default_motion: g1_unitree_loco}
robots:
  my-lab-arm: {glyph: "🦾"}
bench:
  featured: [robodojo, libero]
```

## 连接方式

在连接对话框里选，或者用 `--mode` 配合 `--config`。

| 方式 | hiUI 怎么建机器人 | 能做什么 |
|---|---|---|
| `sim`（仿真） | `make_robot(config)` | 全部操作。一连上就获取控制，不弹确认。 |
| `view`（真机只读） | `hirobot.sim.view.open_read_only(config)` | 只看。驱动不建命令通道，控制按钮都隐藏。 |
| `control`（真机控制） | `make_robot(config, overrides=...)` | 控制真机。获取控制、复位、回零和每次运行技能前都先确认。 |

`sim` 方式下，本体模型在本机的配置跑 MuJoCo，不在的跑 hiRobot 的 toy 本体（只有关节，没有物理，没有相机画面），
见 [install.zh-CN.md](install.zh-CN.md#4-mujoco-里的机器人)。`*_mujoco` 配置只能仿真，而且要有模型：没有时连接会被拒绝，
提示**模型未安装**。

真机的两种方式下，连接对话框会问机器人的网卡名，作为 `overrides={"body": {"driver": {"network_interface": ...}}}`
传下去。每个配置都先用 `sim` 试过再用 `control`；真机先用 `view` 连。切换运控和走路只在 `sim` 里能用。

## 账号和登录

hiUI 听 `127.0.0.1`、`localhost`、`::1` 以外的地址，或者给了 `--login` 时，开启账号。这时所有 API 和 WebSocket
都要登录。页面本身和静态文件不要登录，好显示登录页。

- **第一个账号**是管理员，注册时要填 hiUI 打印在终端里的初始化码。初始化码每次启动重新生成，只在还没有账号时打印。
- **之后的账号**要等管理员在"用户管理"页批准。管理员能批准、删除账号，不能删自己。
- **用户名和密码**：用户名 1 到 32 个字母、数字、`_`、`.` 或 `-`，不分大小写不能重名；密码至少 8 位。
- **登录失败**：同一个用户名 5 分钟内错 5 次后，这个名字的登录回 429，直到最早那次失败过了 5 分钟。
- **登录状态**：登录发 `hiui_session` cookie（HttpOnly、SameSite=Strict；请求走 HTTPS 时加 Secure）。
  重启服务不掉，30 天没用才过期。退出登录或被管理员删除后，WebSocket 马上断开。
- **账号文件**（`--users`）存 scrypt 密码哈希和会话 id 的 SHA-256，不存密码和会话 id 本身，权限 0600。
  删掉它就删掉了所有账号，下次启动会再打印初始化码。

账号被批准的人都能让机器人动，没有只读账号。

## 从手机或另一台电脑打开

手机上不用装任何东西。让服务听所有网卡，在手机上打开 "on the network" 那个地址：

```bash
hiui --host 0.0.0.0 --config unitree_g1_mujoco
# hiUI on the network: http://192.168.1.20:8600/   <- 在手机上打开这个
# hiUI setup code: 1a2b3c4d  (no accounts yet: register the admin with this code)
```

- 打印的是电脑默认路由那张网卡的地址。电脑有几张网卡（有线、Wi-Fi、VPN）时，换成手机所在网络的那个地址（`ip addr`）。
- 手机打不开时，常见原因是手机和电脑不在同一个网段、Wi-Fi 开了客户端隔离，或者电脑上的防火墙挡了端口
  （`sudo ufw allow 8600/tcp`）。
- 普通 HTTP 会把密码暴露给网络上能抓包的人。出了可信网络，请经过隧道或反向代理用 HTTPS。

## 经过隧道或反向代理

隧道（比如 Cloudflare 隧道）或反向代理从 `127.0.0.1` 连到 hiUI，hiUI 看不出请求来自外网。所以一定要加 `--login`：

```bash
# 终端 1：只听本机，并且要账号
hiui --login --config unitree_g1_mujoco --no-browser
# 终端 2：打印 https://<随机名字>.trycloudflare.com
cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8600
```

- 代理带 `X-Forwarded-Proto: https` 时，登录 cookie 会加 Secure。
- 代理要转发 `/api/stream` 的 WebSocket 升级请求。
- Cloudflare 临时隧道的地址每次启动都变。固定地址要 Cloudflare 账号和域名，或者换别的隧道（Tailscale、frp）。

## 存在浏览器里的设置

下面这些存在浏览器的 localStorage 里，不在服务端：

- 语言（中文或英文，第一次跟浏览器）和主题（亮色或暗色，第一次跟系统）。顶栏的两个按钮切换。
- 每个机器人配置上次用的连接方式和网卡名。

页面可以按地址直接打开：`http://127.0.0.1:8600/#info`。
