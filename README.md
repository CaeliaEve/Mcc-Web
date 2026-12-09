# Mcc-Web

[![CI](https://github.com/CaeliaEve/Mcc-Web/actions/workflows/ci.yml/badge.svg)](https://github.com/CaeliaEve/Mcc-Web/actions/workflows/ci.yml)
[![Docker](https://github.com/CaeliaEve/Mcc-Web/actions/workflows/docker.yml/badge.svg)](https://github.com/CaeliaEve/Mcc-Web/actions/workflows/docker.yml)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](pyproject.toml)

面向 **Minecraft 1.7.10 Forge / GT: New Horizons (GTNH)** 的纯 Python 轻量级无头客户端与 Web 控制台——支持多实例热切换挂机 / 交互模式、实时背包操作、**BetterQuesting 列表与 2D 画布任务书**、**VendingMachine 售货机自动购入**以及跨实例低内存共享架构。

*Pure-Python lightweight headless client & Web console for Minecraft 1.7.10 Forge / GTNH — multi-instance AFK & interactive panel with real-time inventory, 2D BetterQuesting canvas, VendingMachine auto-buy, and cross-instance memory sharing.*

> [!NOTE]
> **独立开源项目声明**：`Mcc-Web` 是从零编写的独立纯 Python 开源项目，采用 **GNU GPL v3.0** 协议发布，**并非 MCCTeam 官方项目**，仓库中**不包含任何 `Minecraft-Console-Client` 的源码或二进制文件**。项目早期曾作为 MCC 的 Web 面板起步，因此沿用了 `Mcc-Web` 名称与部分 `MinecraftClient.ini` 配置迁移兼容，现已完全演进为独立的纯 Python 1.7.10 Forge / GTNH 无头控制台。

---

## 核心特性

### 纯 Python 1.7.10 Forge / GTNH 协议栈
- **零外部客户端依赖**：无需安装 Java、.NET 或 C# `MinecraftClient` 可执行文件，单进程即可管理多个无头游戏连接。
- **双模式热切换**：支持在 **纯净挂机（`afk`）** 与 **GTNH 交互（`gtnh_interactive`）** 之间切换，无需重启面板服务。
- **有效挂机时长**：挂机期间以 20Hz 发送标准 `C03` 玩家心跳包，确保服务器与 FTB 在线游戏时长正常累计；内置断线自动重连守护。

### 两级低内存优化
- **单实例轻量化**：采用 `__slots__` NBT 节点、256 KiB 分块流式 GZIP 任务同步、物品展示懒加载、压缩任务描述、服务端任务分页（`offset`/`limit`）与低缓存只读 SQLite 查询；实测单个活跃 GTNH 交互实例私有内存约 **65 MiB**，面板空闲时约 **29 MiB**。
- **多实例共享静态数据（`SharedServerStore`）**：连接同一 `(host, port)` 的多个实例按引用计数共享静态任务配置、2D 任务布局、售货机商品目录与 Forge 物品注册表，多开时静态数据不重复驻留内存。

### 多实例与账号安全
- **实例沙箱隔离**：每个实例运行在 `instances/` 下的独立工作目录，独立保存配置、认证凭据与售货机自动购入规则。
- **多认证方式**：支持 **Microsoft 设备码登录**（Web 页面直接展示设备码与验证链接）、**Yggdrasil 外置皮肤站登录**以及 **离线模式**。
- **实例 PIN 锁**：可为单个实例配置独立 PIN，保护启停、删除实例、控制台指令及背包 / 任务书 / 售货机写入操作。

### 双主题像素风 Web UI（深色 / 浅色 · 桌面 / 移动端自适应）
- **聊天终端 & 挂机守护**：WebSocket 实时推送控制台日志、连接状态与挂机守护配置。
- **玩家背包**：实时查看 4 护甲槽 + 27 主背包 + 9 快捷栏；支持拖拽或点击换位、切换手持快捷栏、丢弃单个 / 整组以及右键使用手持物（如开启战利品袋）。
- **任务书（双视图：`任务书` 列表 + `任务书 2D` 独立画布）**：
  - 支持按章节浏览与搜索，**`任务书 2D`** 独立标签页提供游戏内风格的 BetterQuesting 2D 节点拖拽、缩放、依赖连线与主线任务外框。
  - 支持多选奖励选择、防背包溢出检测、单领与一键全部领取，以及 **领取后直接丢出**（按领取前后背包快照差值精准丢出新获得物品，便于配合游戏内收集装置自动化拾取）。
- **售货机（VendingMachine + ModularUI2）**：
  - 支持自动定位周边售货机或手动配置坐标；实时查看 14 种硬币余额（含 ME Uplink）并存入当前手持硬币。
  - 支持购买并收入背包、**买完直接丢出**与**输出槽物品直接丢出**。
  - 支持自定义**自动购入订阅**：按队伍在线人数动态计算刷新可购次数，监听 `vendingmachine:trade_notification` 刷新通知自动下单；操作完成或异常断开时自动关闭容器并发送 `reset_vmuser` 释放机器锁。

### 公网访问安全加固
- 首次启动若未设置 `MCC_INITIAL_PASSWORD`，自动生成一次性随机强密码并输出至日志，Web 端登录后会提示并引导立即修改密码（`POST /api/auth/password`）。
- 密码与 PIN 使用 PBKDF2-HMAC-SHA256 存储；会话 Token 经 SHA-256 哈希存储、30 天自动过期，通过 `HttpOnly` + `SameSite=Lax`（HTTPS 下自动启用 `Secure`）Cookie 下发。
- 所有写操作执行 CSRF（`Origin` / `Sec-Fetch-Site` / `Referer`）校验，并支持受信任反向代理限流（`MCC_TRUSTED_PROXIES`）。

---

## 快速开始（本地运行）

环境要求：**Python 3.10 及以上**（无需安装 Java 或 MCC 二进制）。

```sh
git clone https://github.com/CaeliaEve/Mcc-Web.git
cd Mcc-Web
python -m venv .venv
```

激活虚拟环境（Windows PowerShell 使用 `.\.venv\Scripts\Activate.ps1`，Linux / macOS 使用 `source .venv/bin/activate`），然后安装并启动：

```sh
pip install -e .
python -m mcc_web.main --host 127.0.0.1 --port 8088 --data-dir ./data
```

安装后也可以直接使用内置入口命令：

```sh
mcc-web --host 127.0.0.1 --port 8088 --data-dir ./data
```

启动后在浏览器访问 `http://127.0.0.1:8088`：
- 若首次启动前设置了 `MCC_INITIAL_PASSWORD`，直接使用该密码登录。
- 若未设置，终端日志会打印一次性随机初始密码；登录后页面顶部会弹出修改密码提示，请立即修改。

> `--data-dir` 默认值为 `/opt/mcc`（兼容旧参数别名 `--mcc-dir`）。

---

## 环境变量

### 面板运行参数

| 变量 | 用途 |
| --- | --- |
| `MCC_INITIAL_PASSWORD` | 首次创建 `web_config.json` 时的初始面板密码（仅保存哈希）。未设置时自动生成一次性随机密码并强制提醒修改；修改此变量不会覆盖已有密码。 |
| `MCC_TRUSTED_PROXIES` | 逗号分隔的受信任反向代理 IP 或 CIDR，默认 `127.0.0.1,::1`。仅受信任代理的转发头会被用于客户端 IP 识别与限流。 |
| `MCC_DEFAULT_SERVER` | 新建实例未填写服务器地址时的默认值（如 `mc.example.com:25565`），默认 `127.0.0.1:25565`。 |
| `MCC_DEFAULT_AUTH_URL` | 新建 Yggdrasil 实例未显式传入皮肤站地址时的默认 API 地址（如 `https://skin.example.com/api/yggdrasil`），默认为空。 |
| `MCC_MS_CLIENT_ID` | 可选的自定义 Microsoft OAuth 应用 Client ID，未设置时使用内置默认值。 |
| `MCC_GTNH_CATALOG_DB` | 可选的 GTNH 离线物品中文名称 / Tooltip 只读 SQLite 数据库路径，默认 `<data-dir>/gtnh_data/gtnh_catalog.db`。缺失时自动降级显示注册名。 |
| `MCC_GTNH_ICONS_TAR` | 可选的 NeoNEI-Exporter `icons.tar` 路径，默认 `<data-dir>/gtnh_data/icons.tar`。配合目录中的字节偏移索引提供物品 PNG 图标，缺失时降级为文字与模组徽章。 |

### 自动化部署脚本参数（`deploy/deploy.py`）

| 变量 | 用途 |
| --- | --- |
| `MCC_REMOTE_HOST` | SSH 目标主机及公网 HTTPS 使用的 IP 或域名，可用 `--host` 覆盖。 |
| `MCC_REMOTE_USER` | SSH 登录用户，默认 `root`，可用 `--user` 覆盖。 |
| `MCC_REMOTE_PASS` | 未使用私钥时的 SSH 密码；未设置时在交互终端提示输入，非交互模式下报错。 |
| `MCC_SSH_KEY` | SSH 私钥路径，可用 `--ssh-key` 覆盖；指定私钥时忽略密码。 |
| `MCC_HTTPS_PORT` | 对外 Nginx HTTPS 端口，默认 `22322`，可用 `--https-port` 覆盖。 |
| `MCC_WEB_PASS` | 部署完成后执行公网鉴权烟测使用的现有面板密码；留空时跳过登录后接口检查，仅检查首页与回环服务。 |
| `MCC_INSECURE_TLS` | 设为 `1`、`true` 或 `yes` 等同于 `--insecure-tls`，用于自签名证书场景下的部署烟测。 |
| `MCC_SSH_TRUST_UNKNOWN_HOST` | 设为 `1`、`true` 或 `yes` 等同于 `--trust-host-key`，允许首次连接未知 SSH 主机密钥。 |

---

## GTNH 离线物品库与图标（可选）

若希望在背包、任务书和售货机界面中展示完整的 GTNH 中文物品名、Tooltip 与物品图标，可在本地以只读方式从 NeoNEI-Exporter 导出目录生成紧凑的 SQLite 数据库（不会修改源导出目录）：

```sh
python scripts/build_gtnh_catalog.py \
  --dumps-dir "/path/to/neonei-exporter/dumps/<dump-id>" \
  --output ./data/gtnh_data/gtnh_catalog.db
```

将生成的 `gtnh_catalog.db` 以及同目录下的 `icons.tar` 放入 `<data-dir>/gtnh_data/`（或通过 `MCC_GTNH_CATALOG_DB` / `MCC_GTNH_ICONS_TAR` 指定路径），重启面板即可自动生效。

---

## Docker 部署（推荐）

官方多架构镜像（`linux/amd64` / `linux/arm64`）由 GitHub Actions 自动构建并发布至 **GHCR**：`ghcr.io/caeliaeve/mcc-web:latest`。容器默认以非特权用户 `mcc`（`UID 1000`）运行，内置 `/healthz` 健康检查与 `SIGTERM` 优雅停机。

### 使用 Docker Compose（开箱即用）

```sh
# 1. 下载 docker-compose.yml（或直接克隆本仓库）
curl -fsSLO https://raw.githubusercontent.com/CaeliaEve/Mcc-Web/main/docker-compose.yml

# 2. 启动（可选通过环境变量指定初始密码，留空将自动生成一次性随机密码）
MCC_INITIAL_PASSWORD="replace-with-a-strong-password" docker compose up -d

# 3. 查看日志（若未设置 MCC_INITIAL_PASSWORD，可在此获取随机初始密码）
docker compose logs -f mcc-web
```

启动后访问 `http://127.0.0.1:8088`（公网环境建议保持 `127.0.0.1:8088:8088` 并前置 Nginx / Caddy HTTPS 反向代理）。

### 单行 `docker run`

```sh
docker run -d \
  --name mcc-web \
  --restart unless-stopped \
  --init \
  --security-opt no-new-privileges:true \
  -p 127.0.0.1:8088:8088 \
  -v mcc-data:/data \
  -e MCC_INITIAL_PASSWORD="replace-with-a-strong-password" \
  ghcr.io/caeliaeve/mcc-web:latest
```

### 挂载离线 GTNH 物品库与更新镜像

- **挂载物品库与图标**：在 `docker-compose.yml` 中取消 `- ./gtnh_data:/gtnh_data:ro` 以及 `MCC_GTNH_CATALOG_DB` / `MCC_GTNH_ICONS_TAR` 注释，重启容器即可生效。
- **更新至最新版**：

```sh
docker compose pull && docker compose up -d
```

- **本地自建镜像**：取消 `docker-compose.yml` 中的 `build: .` 注释，执行 `docker compose up -d --build`。

---

## 生产环境公网部署（systemd + Nginx HTTPS）

目标 Linux 服务器需要：`systemd`、Nginx（使用 `sites-available` 与 `sites-enabled`）、OpenSSL、Python 3.10+ 以及满足版本要求的 `aiohttp>=3.9`、`cryptography>=42.0`。

> [!TIP]
> 在 Debian 12 / Ubuntu LTS 等系统上，发行版自带的 `python3-aiohttp` 可能低于 `3.9`。建议在服务器上创建独立虚拟环境 `/opt/mcc/.venv`（如 `apt-get install -y python3-venv && python3 -m venv /opt/mcc/.venv && /opt/mcc/.venv/bin/pip install aiohttp cryptography`），并将 `mcc-web.service` 中的 `ExecStart` 指向 `/opt/mcc/.venv/bin/python`。

1. 在首次启动服务前，在服务器上创建 `/etc/mcc-web/env`（由 `root` 持有，权限 `0600`），写入强初始密码与可选默认配置：

```sh
MCC_INITIAL_PASSWORD=replace-with-a-strong-password
# 可选：为新建实例预填默认地址
# MCC_DEFAULT_SERVER=mc.example.com:25565
# MCC_DEFAULT_AUTH_URL=https://skin.example.com/api/yggdrasil
```

2. 在本地安装部署依赖并执行一键部署：

```sh
pip install -e ".[deploy]"
python deploy/deploy.py --host <IP_OR_DOMAIN> --setup-https
```

`deploy/deploy.py` 会自动完成：
- 创建非特权系统账号 `mcc`，上传 `mcc_web/` 与加固后的 `deploy/mcc-web.service`（`NoNewPrivileges`、`ProtectSystem=strict`、`PrivateTmp`、`UMask=0077`，仅监听 `127.0.0.1:8088`）。
- 收紧 `/opt/mcc/` 内凭据与配置权限至 `0600`。
- 生成匹配目标 IP / 域名的 SAN 自签名证书（若尚未存在），配置 Nginx HTTPS 反向代理（含 `/ws` WebSocket 升级与安全响应头）。
- 执行回环健康检查、服务内存检查与公网 HTTPS 可达性验证（使用自签名证书时可附带 `--insecure-tls`）。

请在服务器防火墙放行对外 HTTPS 端口（默认 `22322`），切勿直接向公网暴露后端 `8088` 端口。

---

## 项目结构与开发测试

```text
Mcc-Web/
├── mcc_web/
│   ├── main.py              # CLI 入口（mcc-web / python -m mcc_web.main）
│   ├── server.py            # aiohttp REST API、鉴权、CSRF、限流与 WebSocket
│   ├── instances.py         # 多实例沙箱生命周期、模式切换与 PIN 管理
│   ├── config.py            # Web 配置、密码/Token 哈希与兼容迁移
│   ├── gtnh/                # 1.7.10 Forge/FML、NBT、认证、背包、任务书、售货机与共享存储
│   └── static/              # 双主题像素风 Web UI（HTML / CSS / JS）
├── scripts/                 # NeoNEI-Exporter 离线物品库构建脚本
├── deploy/                  # systemd 服务模板与 SSH + Nginx HTTPS 部署脚本
├── Dockerfile               # 多阶段非 root 容器镜像构建定义
├── docker-compose.yml       # 开箱即用 Docker Compose 编排配置
└── tests/                   # 后端协议、API、前端契约与部署/容器单元测试
```

运行全量测试与前端语法检查（无需真实 Minecraft 服务器或外网凭据）：

```sh
pip install -e ".[dev,deploy]"
pytest
node --check mcc_web/static/app.js mcc_web/static/gtnh_views.js
```

---

## 致谢

- 感谢 [MCCTeam / Minecraft-Console-Client](https://github.com/MCCTeam/Minecraft-Console-Client) 带来的早期灵感。本项目虽已完全重写为独立的纯 Python 实现且不包含任何 MCC 源码或二进制，但最初为 MCC 打造 Web 控制台的思路促成了 `Mcc-Web` 的诞生。
- 感谢 [GT: New Horizons](https://github.com/GTNewHorizons) 社区及 BetterQuesting、VendingMachine、ModularUI2、NeoNEI-Exporter 等模组维护者。

---

## 开源协议

本项目基于 **GNU General Public License v3.0 (GPL-3.0)** 开源，详见 [LICENSE](LICENSE)。

```text
Mcc-Web
Copyright (C) 2026 CaeliaEve

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.
```
