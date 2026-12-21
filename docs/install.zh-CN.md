# 安装和启动 hiUI

[English](./install.md) | 简体中文

本页从新建的 Python 环境开始，到在浏览器里打开 hiUI、连上一台仿真机器人。命令行参数和环境变量见
[config.zh-CN.md](config.zh-CN.md)；每个页面能做什么见 [features.zh-CN.md](features.zh-CN.md)。

## 目录

- [需要什么](#需要什么)
- [1. 建 Python 环境](#1-建-python-环境)
- [2. 装 hiRobot 和 hiUI](#2-装-hirobot-和-hiui)
- [3. 启动 hiUI](#3-启动-hiui)
- [4. MuJoCo 里的机器人](#4-mujoco-里的机器人)
- [5. 会走路的机器人（可选）](#5-会走路的机器人可选)
- [6. 没有显示器的电脑](#6-没有显示器的电脑)
- [7. 检查安装](#7-检查安装)
- [常见问题](#常见问题)

## 需要什么

- Linux 或 macOS，Python 3.10 或更新版本。
- 同一台电脑上的浏览器，或者同一网络里的手机、另一台电脑（见
  [config.zh-CN.md](config.zh-CN.md#从手机或另一台电脑打开)）。
- 不需要 GPU，也不需要机器人。先在仿真里熟悉界面，再接真机。

## 1. 建 Python 环境

任何 Python 3.10 或更新版本的环境都行：virtualenv、conda 环境或别的工具。用标准库的 `venv`：

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
```

## 2. 装 hiRobot 和 hiUI

hiUI 通过 [hiRobot](https://github.com/humanoidintelligence/hiRobot) 0.0.18 或更新版本驱动机器人。
两个都在 PyPI 上（[hiui](https://pypi.org/project/hiui/)、[hirobot](https://pypi.org/project/hirobot/)）：

```bash
pip install 'hirobot[sim,assets]'
pip install 'hiui[camera]'
```

要改 hiUI 自己的代码，就从克隆目录装：`git clone https://github.com/humanoidintelligence/hiUI.git`、`cd hiUI`，
再 `pip install -e '.[camera,dev]'`（见 [CONTRIBUTING](https://github.com/humanoidintelligence/hiUI/blob/main/CONTRIBUTING.md)）。

- `hirobot[sim]` 带上 MuJoCo，用于仿真机器人；`[assets]` 带上模型下载（第 4 步）。hiUI 的 `[camera]`
  带上 OpenCV，相机画面要用；没装时相机显示 "camera view needs opencv-python"。
- `[wbc]` 带上走路控制器（第 5 步）。

## 3. 启动 hiUI

```bash
hiui
```

hiUI 打印地址，并在浏览器里打开它：

```
hiUI: http://127.0.0.1:8600/
```

第一页是机器人选择页，每个 hiRobot 内置配置一张卡片。点一张卡片，保持"仿真"，点"连接"。
想启动时就连上，就写出配置名：

```bash
hiui --config unitree_g1_mujoco
```

按 Ctrl-C 停止服务。自己打开页面时加 `--no-browser`，8600 端口被占时用 `--port N`。

## 4. MuJoCo 里的机器人

hiRobot 不带机器人的本体模型，先下载一次：

```bash
hirobot assets fetch --all          # 或者只下几个：hirobot assets fetch unitree_g1 mondo_beni
hirobot assets list                 # 看已经有哪些
```

"仿真"方式下，配置按下面三种之一运行：

- `*_mujoco` 配置（`unitree_g1_mujoco`、`mondo_beni_mujoco`……）用它自己的仿真设置在 MuJoCo 里跑。
  没有模型文件时，卡片上标**模型未安装**并写明怎么拿到文件，不能连接。hiUI 运行中下载好的模型马上就能用。
- 其他配置的本体模型在本机时也在 MuJoCo 里跑，浮动基座固定住，像吊在架子上的机器人。
- 没有模型的配置跑 hiRobot 的 toy 本体：只有关节，没有物理，相机显示"还没有画面"。

仿真里 hiUI 一连上就获取控制，拖关节滑条就能让仿真机器人动。

## 5. 会走路的机器人（可选）

```bash
pip install 'hiui[camera,wbc]'
```

这会装上 [hiWBC](https://github.com/humanoidintelligence/hiWBC) 0.0.10 或更新版本，即让 Unitree G1
（`unitree_g1_mujoco_standing`）、Mondo Beni、EngineAI PM01 和 T800、RoboParty RPO 和 RP1（`<robot>_mujoco`）
走路的全身控制器。每个控制器还要它的运行库和策略文件，要哪些、放在哪里见 hiWBC。在"仿真"方式下连上机器人，
再到运控页选控制器（见 [features.zh-CN.md](features.zh-CN.md#运控)）。走路只在仿真里能用。

## 6. 没有显示器的电脑

MuJoCo 用 OpenGL 渲染相机。在没有显示器的电脑上（SSH 登录、服务器、机器人的机载电脑）让它用 EGL：

```bash
MUJOCO_GL=egl hiui --config unitree_g1_mujoco --no-browser
```

EGL 需要系统的 EGL 库（Debian 和 Ubuntu 上是 `libegl1`）。没有可用的 OpenGL 上下文时机器人照常运行，只是没有相机画面。

## 7. 检查安装

服务运行时，在另一个终端里：

```bash
curl -s http://127.0.0.1:8600/api/session
```

没连机器人时回 `{"connected":false}`；连着时回机器人的关节、部件和相机。

## 常见问题

| 看到什么 | 怎么办 |
|---|---|
| `pip` 找不到 `hirobot>=0.0.18` | 先从 PyPI 装 hiRobot（第 2 步）；用了镜像时加 `-i https://pypi.org/simple`。 |
| `address already in use` | 8600 端口被别的程序占了：`hiui --port 8601`。 |
| 卡片上标**模型未安装** | 运行卡片上写的命令，或 `hirobot assets fetch --all`（第 4 步）。 |
| 服务器上相机格子一直是黑的 | 启动时加 `MUJOCO_GL=egl`（第 6 步）。 |
| "camera view needs opencv-python" | `pip install 'hiui[camera]'`。 |
| 侧栏没有"运控" | 装 `.[wbc]`（第 5 步），再连一台会走路的机器人。 |
