<div align="center">
  <img src="mcc_web/static/logo.svg" alt="MCC-web Logo" width="96" height="96">
  <h1>MCC-web</h1>
  <p>面向 <strong>Minecraft 1.7.10 Forge / GT: New Horizons (GTNH)</strong> 的纯 Python 轻量级无头客户端与 Web 控制台</p>
  <p>
    <a href="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/ci.yml"><img src="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
    <a href="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/docker.yml"><img src="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/docker.yml/badge.svg" alt="Docker"></a>
    <a href="https://github.com/CaeliaEve/Mcc-Web/releases"><img src="https://img.shields.io/github/v/release/CaeliaEve/Mcc-Web" alt="GitHub Release"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPLv3-blue.svg" alt="License: GPL v3"></a>
    <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.10%2B-3776AB.svg" alt="Python 3.10+"></a>
  </p>
  <p><strong>简体中文</strong> | <a href="README.en.md">English</a></p>
</div>

<p align="center">
  纯 Python 无 Java · 零打包原生 ESM + 4 断点触屏像素 UI · 0x03 零发包 GTNH 天文台 · 纯标准库 RBAC &amp; TOTP 2FA · 宿主机命名代理池 · 590+ 项自动化测试
</p>

## 核心能力

### 1. GTNH 深度交互
- **实时背包与通用容器安全透视**：同步 4 护甲槽 + 27 主背包 + 9 快捷栏（含 Backhand 副手），支持拖拽/点击换位、切换手持快捷栏、丢弃单个或整组以及右键使用手持物；内置只读通用容器透视窗（`0x2D`–`0x32`），与售货机交互严格互斥以避免窗口 ID 冲突。
- **双视图任务书、可重复任务精确冷却与 2D 预设工作台**：同时提供章节列表与可拖拽缩放的 **`任务书 2D`** 画布，实时计算并展示可重复任务冷却倒计时（`冷却 · 2h 15m` / `可重复 · 可领`）与顶部最快恢复汇总；内置**全屏 2D 自选奖励预设工作台**（仅高亮多选奖励任务、5 态节点着色、冲突计数、一键跳转未绑定、`仅领预设多选`、领完直丢与 JSON 导入导出）。
- **售货机交互与自动购入订阅**：支持自动扫描定位周边售货机或手动绑定坐标，查看 14 种 GTNH 硬币与 ME Uplink 余额并存入硬币；支持买完直丢、输出槽直丢与**按队伍在线人数动态计算可购次数的自动购入订阅**，结束或异常断线时必定释放机器占用锁。

### 2. 挂机守护、生存遥测与雷达坐标簿
- **流式省流跳过与双模式热切换**：对区块、粒子、方块批量变更等高体量无关包执行流式零分配跳过，并内置**协议抓包诊断窗（Packet Tap）**直观查看省流比例与 Forge 通道流量；无需重启即可在「纯净挂机（AFK）」与「GTNH 交互」间热切换并保持 `C08` 时长累计。
- **实时生存探针、0x03 零发包 GTNH 天文台、周边玩家雷达与坐标簿**：实时解析生命值、饱食度、经验等级、TPS 与 Tab 玩家列表；基于已有 `0x03` 时间包零发包推算游戏天数、昼夜倒计时、8 相月相与 TPS 加权满月倒计时（支持 `doDaylightCycle=false` 冻结识别与 `moon_phase` 满月提前告警）；内置**周边玩家实体雷达**与独立实例**坐标簿/自动死亡记录**。
- **残血保命与异常保护**：支持残血自动断线保命、告警通知或自动发送重生包（`0x16`），并提供低 TPS 阈值告警与指数退避自动重连。

### 3. 网络隧道、告警通知与受控远控
- **免登录 SLP 探针、DNS SRV 与出站代理隧道**：无需启动实例即可发起 1.7.10 SLP 连通性测速（真实 RTT、在线人数/样本、Forge 模组数与差异、SRV 标识）；原生支持 `_minecraft._tcp` DNS SRV 自动解析及宿主机级 `SOCKS5` / `SOCKS5h` / `HTTP CONNECT` 游戏与认证出站代理。
- **零额外依赖多通道告警**：原生基于 `aiohttp` 异步投递 **Discord / Telegram / 自定义 Webhook**，覆盖 14 类本地化事件（上下线、重连耗尽、微软设备码、自动购入、售货机/锁异常、可领任务、聊天关键词、残血、死亡、低 TPS、周边玩家靠近与**满月提前告警**）；内置 DNS 绑定级 SSRF 拦截。
- **Telegram 数字白名单远控**：可选启用 Telegram Long-Polling 远控，严格校验数字 `allowed_chat_ids` 白名单，仅开放固定安全枚举指令（`/help`、`/status`、`/start`、`/stop`、`/relog` 及预设多选 `/claim`），并拒绝修改已设 PIN 锁的实例状态。
- **加密整包备份与脱敏审计**：支持一键导出整包配置与预设备份（默认自动剥离密钥；勾选包含凭据时强制采用 **PBKDF2-SHA256 + AES-256-GCM** 口令加密），并持久化定长自动脱敏的 `audit_log.jsonl` 审计日志。

### 4. 多实例认证与界面体验
- **多账号认证、轻量 RBAC 与纯标准库 TOTP 2FA**：支持微软 OAuth 设备码登录、Yggdrasil 外置皮肤站与离线模式；内置 100% 向后兼容单密码模式的轻量级 **RBAC（`Admin` / `Operator` / `Viewer` + 实例白名单 + Viewer 种子自动脱敏）** 与零外部依赖 **RFC 6238 TOTP 双因素认证**（内联纯 Python QR SVG + 抗重放 + 8 组一次性恢复码）。
- **四断点触屏像素 UI、原生 1.7.10 彩色聊天与双主题 PWA**：针对手机竖屏（底部 5 槽导航 + 软键盘吸底）、手机横屏（52px 左侧竖轨）、平板（64px 可展开头像轨 + 2D 任务侧滑详情）与桌面端深度适配，支持双指捏合缩放 2D 任务画布与长按槽位菜单；默认英文界面并支持简体中文热切、深色/经典浅色两套像素风主题。

## 2 分钟快速开始

### Docker Compose（推荐）

多架构镜像（`linux/amd64` / `linux/arm64`）托管于 GHCR：`ghcr.io/caeliaeve/mcc-web:latest`，默认以非 root 用户（UID `1000`）运行并内置 `/healthz` 探针。

```sh
# 1. 下载编排配置（可选下载 .env.example 参考完整环境变量）
curl -fsSLO https://raw.githubusercontent.com/CaeliaEve/Mcc-Web/main/docker-compose.yml

# 2. 启动容器（留空 MCC_INITIAL_PASSWORD 将自动生成一次性随机密码）
MCC_INITIAL_PASSWORD="replace-with-a-strong-password" docker compose up -d

# 3. 查看日志（未预设密码时从此处获取一次性初始密码）
docker compose logs -f mcc-web
```

浏览器打开 `http://127.0.0.1:8088` 登录即可。更新版本执行 `docker compose pull && docker compose up -d`。

### 本地 Python 源码运行

环境要求：**Python 3.10+**（仅依赖 `aiohttp` 与 `cryptography`，无需 Java）。

```sh
git clone https://github.com/CaeliaEve/Mcc-Web.git
cd Mcc-Web
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install -e .
mcc-web --host 127.0.0.1 --port 8088 --data-dir ./data
```

### 可选：构建 GTNH 离线物品库与图标

使用 [NeoNEI-Exporter](https://github.com/CaeliaEve/NeoNEI-Exporter) 导出目录可在本地生成只读 SQLite 物品库与图标包，用于渲染中文物品名、Tooltip 与像素图标（未配置时自动降级显示注册名）：

```sh
python scripts/build_gtnh_catalog.py \
  --dumps-dir "/path/to/neonei-exporter/dumps/<dump-id>" \
  --output ./gtnh_data/gtnh_catalog.db
```

- **Docker**：取消 `docker-compose.yml` 中 `./gtnh_data:/gtnh_data:ro` 与 `MCC_GTNH_CATALOG_DB` / `MCC_GTNH_ICONS_TAR` 的注释并重启容器。
- **本地源码**：将 `gtnh_catalog.db` 与 `icons.tar` 放入 `<data-dir>/gtnh_data/` 目录后重启。

## 安全模型（Security Model）

- **默认回环监听**：`docker-compose.yml` 与 `deploy/mcc-web.service` 默认仅绑定 `127.0.0.1:8088`，面向公网时应通过 Nginx / Caddy HTTPS 反向代理暴露。
- **初始随机口令与 PBKDF2 存储**：未显式传入 `MCC_INITIAL_PASSWORD` 时自动生成一次性高熵密码并强制提示修改；面板密码与实例 PIN 均以 PBKDF2-HMAC-SHA256 哈希存储。
- **实例沙箱与 PIN 锁**：各实例配置、Token 与运行态文件按安全 ID 严格限制在独立目录内，PIN 锁定时阻断未授权启停、配置读写与远控指令变更。
- **CSRF 与可信代理限流**：所有写接口强制校验会话级 CSRF Token；登录与 PIN 验证限流仅信任 `MCC_TRUSTED_PROXIES` 白名单内的转发头。
- **原子落盘与 `0600` 权限**：凭据、微软 Token、通知通道、奖励预设与审计日志均通过临时文件原子替换并以 `0600` 权限落盘。
- **Webhook SSRF 与宿主机代理隔离**：自定义 Webhook 默认对 DNS 解析结果逐条校验并阻断回环/私网/链路本地地址；代理与 API 中继变量仅由宿主机环境读取，前端不可读写。
- **备份加密与远控收敛**：备份默认剔除全部敏感凭据，包含密钥时强制要求至少 8 位口令进行 PBKDF2-SHA256 + AES-256-GCM 认证加密；Telegram 远控仅响应数字白名单 Chat ID 与 6 条只读/受控操作指令。

发现安全问题请参阅 [SECURITY.md](SECURITY.md) 通过 GitHub Private Vulnerability Reporting 私密提交。

## 高级参考

<details>
<summary>完整环境变量速查表（与代码及 <code>.env.example</code> 一致）</summary>

#### 1. 面板运行参数

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `MCC_INITIAL_PASSWORD` | 空（自动生成） | 首次创建 `web_config.json` 时的初始密码（仅保存哈希）；不会覆盖已有密码。 |
| `MCC_TRUSTED_PROXIES` | `127.0.0.1,::1` | 逗号分隔的受信任反向代理 IP 或 CIDR，用于解析真实客户端地址限流。 |
| `MCC_DEFAULT_SERVER` | `127.0.0.1:25565` | 新建实例未指定服务器地址时的默认值（如 `mc.example.com:25565`）。 |
| `MCC_DEFAULT_AUTH_URL` | 空 | 新建 Yggdrasil 实例时的默认外置认证 API 地址。 |
| `MCC_MS_CLIENT_ID` | 内置公共 ID | 可选的自定义 Microsoft OAuth 应用 Client ID。 |
| `MCC_GTNH_CATALOG_DB` | `<data-dir>/gtnh_data/gtnh_catalog.db` | 离线 GTNH SQLite 物品库文件路径。 |
| `MCC_GTNH_ICONS_TAR` | `<data-dir>/gtnh_data/icons.tar` | 离线 GTNH 物品图标归档路径。 |

#### 2. 游戏/认证出站代理、DNS SRV 与告警中继（仅宿主机运维层配置）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `MCC_MC_PROXY` | 空 | Minecraft TCP 游戏连接与免登录 SLP 测速出站代理（支持 `socks5://`、`socks5h://`、`http://`；若为 `http://` 且未设 `MCC_AUTH_PROXY`，认证请求亦复用）。 |
| `MCC_PROXY_POOL_<ALIAS>` | 空 | 宿主机命名代理池（如 `MCC_PROXY_POOL_JP1=socks5h://127.0.0.1:1080`），实例仅绑定别名、杜绝原始 URL SSRF。 |
| `MCC_DISABLE_RATE_LIMIT` | `false` | 设为 `true`/`1` 可关闭双层令牌桶（IP API/SLP + 游戏写动作）限流。 |
| `MCC_AUTH_PROXY` | 空 | 微软 / Mojang / Yggdrasil 认证专用 HTTP(S) 出站代理（优先于 `MCC_MC_PROXY`）。 |
| `MCC_DNS_SERVERS` | 系统解析器 | 逗号分隔的自定义 DNS 服务器地址（如 `127.0.0.1:53,[::1]:53`），用于 `_minecraft._tcp` SRV 解析。 |
| `MCC_DISABLE_SRV` | `false` | 设为 `1`/`true`/`yes` 时禁用 `_minecraft._tcp` DNS SRV 记录自动发现。 |
| `MCC_NOTIFY_PROXY` | 空 | Discord / Telegram / Webhook 出站 HTTP(S) 代理地址。 |
| `MCC_TELEGRAM_API_BASE` | `https://api.telegram.org` | Telegram Bot API 反代或中继基地址。 |
| `MCC_DISCORD_API_BASE` | `https://discord.com` | Discord Webhook API 反代或中继基地址。 |
| `MCC_NOTIFY_ALLOW_PRIVATE_URLS` | `false` | 设为 `1`/`true`/`yes` 时允许告警请求访问内网或回环地址（默认拦截以防 SSRF）。 |

#### 3. 自动化部署脚本参数（`deploy/deploy.py`）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `MCC_REMOTE_HOST` | 必填（或 `--host`） | SSH 目标主机及公网 HTTPS 域名或 IP。 |
| `MCC_REMOTE_USER` | `root` | SSH 登录用户名（可用 `--user` 覆盖）。 |
| `MCC_REMOTE_PASS` | 空 | 未使用私钥时的 SSH 登录密码。 |
| `MCC_SSH_KEY` | 空 | SSH 私钥路径（可用 `--ssh-key` 覆盖）。 |
| `MCC_HTTPS_PORT` | `22322` | Nginx 对外 HTTPS 监听端口（可用 `--https-port` 覆盖）。 |
| `MCC_WEB_PASS` | 空 | 可选，用于部署完成后的公网登录态烟测。 |
| `MCC_INSECURE_TLS` | `false` | 设为 `1`/`true`/`yes` 等同于 `--insecure-tls`（自签名证书校验跳过）。 |
| `MCC_SSH_TRUST_UNKNOWN_HOST` | `false` | 设为 `1`/`true`/`yes` 等同于 `--trust-host-key`。 |

</details>

<details>
<summary>单行 <code>docker run</code> 与本地镜像构建</summary>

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

本地构建镜像：取消 `docker-compose.yml` 中的 `build: .` 注释并执行 `docker compose up -d --build`。

</details>

<details>
<summary>Linux <code>systemd</code> + Nginx HTTPS 一键部署</summary>

目标主机需具备 `systemd`、Nginx（`sites-available`/`sites-enabled`）、OpenSSL 及 Python 3.10+（Debian / Ubuntu 建议使用 `/opt/mcc/.venv`）。

1. 在目标主机创建 `/etc/mcc-web/env`（`root` 持有，权限 `0600`）：
   ```sh
   MCC_INITIAL_PASSWORD=replace-with-a-strong-password
   ```
2. 本地执行一键部署：
   ```sh
   pip install -e ".[deploy]"
   python deploy/deploy.py --host <IP_OR_DOMAIN> --setup-https
   ```

部署流程会在覆盖代码前**自动将远端运行配置与实例状态快照备份至 `/opt/mcc/backups`**（`0700` 权限，默认保留最近 10 份），配置 `TimeoutStopSec=15s` 的最小权限 `systemd` 单元（仅监听 `127.0.0.1:8088`），并在重启后自动校验公网 HTTPS `/` 与 `/healthz` 就绪状态。

</details>

<details>
<summary>项目结构与本地自检命令</summary>

```text
Mcc-Web/
├── mcc_web/             # Web 后端（server.py, context.py, config.py, totp.py, rate_limit.py 等）
│   ├── routes/          # 认证/RBAC、实例、GTNH 交互、运维备份审计与 WebSocket 路由模块
│   ├── gtnh/            # 1.7.10 Forge 协议栈、天文台、SLP 探针、代理隧道、抓包、雷达、背包/任务/售货机
│   └── static/          # 零打包原生 ESM + CSS @layer 双语四断点像素前端（css/*, js/*, index.html, sw.js）
├── scripts/             # NeoNEI-Exporter 离线物品库构建工具
├── deploy/              # systemd 服务单元与 SSH + Nginx HTTPS 部署脚本
├── tests/               # 590+ 项协议、API、安全治理、前端与容器契约测试
├── Dockerfile           # 多阶段非 root 容器构建定义
└── docker-compose.yml   # 默认回环绑定的容器编排配置
```

```sh
pip install -e ".[dev,deploy]"
node --check mcc_web/static/i18n.js mcc_web/static/app.js mcc_web/static/gtnh_views.js mcc_web/static/sw.js
find mcc_web/static/js -name '*.mjs' -print0 | xargs -0 -n1 node --check
python -m pytest
```

参与贡献请参阅 [CONTRIBUTING.md](CONTRIBUTING.md)，版本变更记录见 [CHANGELOG.md](CHANGELOG.md)。

</details>

## 致谢

- [Minecraft-Console-Client](https://github.com/MCCTeam/Minecraft-Console-Client) — 感谢该项目带来的早期灵感。
- [NeoNEI-Exporter](https://github.com/CaeliaEve/NeoNEI-Exporter) — 提供 GTNH 离线物品目录与图标导出支持。
- [GT: New Horizons](https://github.com/GTNewHorizons) — 感谢 GTNH 社区以及 BetterQuesting、VendingMachine、ModularUI2 等模组维护者。

## 免责声明

- 本项目仅供技术学习与个人服务器运维管理使用，请自觉遵守所连接 Minecraft 服务器的相关规定；因违反服务器规则导致的账号封禁、数据损失或其他后果，作者不承担任何责任。
- 本项目为独立开源软件，与 Mojang AB、Microsoft、MCCTeam 及 GT: New Horizons 官方团队均无隶属或背书关系。
- 公网环境请务必配合 HTTPS 反向代理部署，妥善保管面板密码、实例 PIN、备份口令及第三方凭据。

## 开源协议

基于 **GNU General Public License v3.0 (GPL-3.0)** 开源，详见 [LICENSE](LICENSE)。

`Copyright (C) 2026 CaeliaEve`
