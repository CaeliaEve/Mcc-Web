<div align="center">
  <img src="mcc_web/static/logo.svg" alt="MCC-web Logo" width="96" height="96">
  <h1>MCC-web</h1>
  <p>面向 <strong>Minecraft 1.7.10 Forge / GT: New Horizons (GTNH)</strong> 的纯 Python 轻量级无头客户端与 Web 控制台</p>
  <p>
    <a href="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/ci.yml"><img src="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
    <a href="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/docker.yml"><img src="https://github.com/CaeliaEve/Mcc-Web/actions/workflows/docker.yml/badge.svg" alt="Docker"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPLv3-blue.svg" alt="License: GPL v3"></a>
    <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.10%2B-3776AB.svg" alt="Python 3.10+"></a>
  </p>
  <p><strong>简体中文</strong> | <a href="README.en.md">English</a></p>
</div>

打开浏览器即可多开挂机、实时管理背包、浏览 2D 任务书、领奖直丢以及售货机自动购入。

## 核心功能

- **纯 Python 轻量化运行**：无需安装 Java 客户端，支持「纯净挂机」与「GTNH 交互」热切换；挂机期间正常累计游戏与 FTB 在线时长并支持断线自动重连。单个活跃实例仅占约 **65 MiB** 内存，同服多开自动共享静态数据。
- **实时玩家背包**：同步 4 护甲槽 + 27 主背包 + 9 快捷栏，支持拖拽/点击换位、切换手持快捷栏、丢弃单个或整组以及右键使用手持物（如开启战利品袋）。
- **任务书双视图（列表 + 2D 画布）**：提供常规章节列表与独立的 **`任务书 2D`** 拖拽缩放画布；支持多选奖励、防背包溢出检测、单领 / 一键全领，以及**领取后直接丢出**（方便配合游戏内收集装置自动拾取）。
- **售货机交互与自动购入**：支持自动定位周边售货机或手动配置坐标，实时查看 14 种硬币余额（含 ME Uplink）并存入硬币；支持买完直接丢出、输出槽直丢与**自定义自动购入订阅**（按队伍在线人数动态计算可购次数、刷新即买），结束或异常断开时自动释放机器锁。
- **多实例与安全防护**：支持微软设备码、外置皮肤站（Yggdrasil）与离线登录，各实例沙箱隔离并可配置独立 PIN 锁；首次启动自动生成一次性随机密码并提示在页面修改，内置 CSRF 校验与受信任代理限流。
- **双主题像素风界面**：内置深色 / 浅色两套像素风主题，适配桌面端与移动端浏览器。

## 快速开始

### Docker Compose（推荐）

官方多架构镜像（`linux/amd64` / `linux/arm64`）发布在 GHCR：`ghcr.io/caeliaeve/mcc-web:latest`，默认以非 root 用户运行并内置 `/healthz` 健康检查。

```sh
# 1. 下载编排文件
curl -fsSLO https://raw.githubusercontent.com/CaeliaEve/Mcc-Web/main/docker-compose.yml

# 2. 启动（留空密码将自动生成一次性随机密码）
MCC_INITIAL_PASSWORD="replace-with-a-strong-password" docker compose up -d

# 3. 查看日志（未预设密码时可在此获取随机初始密码）
docker compose logs -f mcc-web
```

启动后访问 `http://127.0.0.1:8088`。日常更新镜像执行 `docker compose pull && docker compose up -d`。

### 本地 Python 运行

环境要求：**Python 3.10 及以上**。

```sh
git clone https://github.com/CaeliaEve/Mcc-Web.git
cd Mcc-Web
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install -e .
mcc-web --host 127.0.0.1 --port 8088 --data-dir ./data
```

启动后打开 `http://127.0.0.1:8088`，使用 `MCC_INITIAL_PASSWORD` 或终端日志打印的一次性随机密码登录。

## GTNH 离线物品库与图标（可选）

如需在背包、任务书与售货机中展示完整的 GTNH 中文物品名、Tooltip 与物品图标，可通过 [NeoNEI-Exporter](https://github.com/CaeliaEve/NeoNEI-Exporter) 导出目录在本地构建紧凑的只读 SQLite 数据库：

```sh
python scripts/build_gtnh_catalog.py \
  --dumps-dir "/path/to/neonei-exporter/dumps/<dump-id>" \
  --output ./gtnh_data/gtnh_catalog.db
```

- **Docker 部署**：在 `docker-compose.yml` 中取消 `./gtnh_data:/gtnh_data:ro` 以及 `MCC_GTNH_CATALOG_DB` / `MCC_GTNH_ICONS_TAR` 注释后重启容器。
- **本地运行**：将 `gtnh_catalog.db` 和同目录下的 `icons.tar` 放入 `<data-dir>/gtnh_data/` 后重启即可（缺失时自动降级显示注册名）。

## 高级配置与部署

<details>
<summary>环境变量参考</summary>

#### 面板运行参数

| 变量 | 用途 |
| --- | --- |
| `MCC_INITIAL_PASSWORD` | 首次创建 `web_config.json` 时的初始面板密码（仅保存哈希）。未设置时自动生成一次性随机密码并强制提示修改；修改此变量不会覆盖已有密码。 |
| `MCC_TRUSTED_PROXIES` | 逗号分隔的受信任反向代理 IP 或 CIDR，默认 `127.0.0.1,::1`。 |
| `MCC_DEFAULT_SERVER` | 新建实例未填写服务器地址时的默认值（如 `mc.example.com:25565`），默认 `127.0.0.1:25565`。 |
| `MCC_DEFAULT_AUTH_URL` | 新建 Yggdrasil 实例未填写皮肤站地址时的默认 API 地址（如 `https://skin.example.com/api/yggdrasil`），默认为空。 |
| `MCC_MS_CLIENT_ID` | 可选的自定义 Microsoft OAuth 应用 Client ID。 |
| `MCC_GTNH_CATALOG_DB` | 可选的离线物品库路径，默认 `<data-dir>/gtnh_data/gtnh_catalog.db`。 |
| `MCC_GTNH_ICONS_TAR` | 可选的物品图标包路径，默认 `<data-dir>/gtnh_data/icons.tar`。 |

#### 自动化部署脚本参数（`deploy/deploy.py`）

| 变量 | 用途 |
| --- | --- |
| `MCC_REMOTE_HOST` | SSH 目标主机及公网 HTTPS 使用的 IP 或域名（可用 `--host` 覆盖）。 |
| `MCC_REMOTE_USER` | SSH 登录用户，默认 `root`（可用 `--user` 覆盖）。 |
| `MCC_REMOTE_PASS` | 未使用私钥时的 SSH 密码。 |
| `MCC_SSH_KEY` | SSH 私钥路径（可用 `--ssh-key` 覆盖）。 |
| `MCC_HTTPS_PORT` | 对外 Nginx HTTPS 端口，默认 `22322`（可用 `--https-port` 覆盖）。 |
| `MCC_WEB_PASS` | 可选，用于部署后的公网登录态烟测。 |
| `MCC_INSECURE_TLS` | 设为 `1`/`true`/`yes` 等同于 `--insecure-tls`。 |
| `MCC_SSH_TRUST_UNKNOWN_HOST` | 设为 `1`/`true`/`yes` 等同于 `--trust-host-key`。 |

</details>

<details>
<summary>单行 <code>docker run</code> 与本地自建镜像</summary>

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

如需本地自建镜像，取消 `docker-compose.yml` 中的 `build: .` 注释并执行 `docker compose up -d --build`。

</details>

<details>
<summary>Linux systemd + Nginx HTTPS 一键部署</summary>

目标服务器需准备 `systemd`、Nginx（`sites-available`/`sites-enabled`）、OpenSSL、Python 3.10+ 与 `aiohttp>=3.9`、`cryptography>=42.0`（Debian 12 / Ubuntu LTS 建议使用 `/opt/mcc/.venv` 独立虚拟环境）。

1. 在服务器创建 `/etc/mcc-web/env`（`root` 持有，权限 `0600`）：
   ```sh
   MCC_INITIAL_PASSWORD=replace-with-a-strong-password
   ```
2. 本地执行部署脚本：
   ```sh
   pip install -e ".[deploy]"
   python deploy/deploy.py --host <IP_OR_DOMAIN> --setup-https
   ```

脚本会自动创建非特权用户 `mcc`、配置仅监听 `127.0.0.1:8088` 的 systemd 服务、生成 SAN 自签名证书并配置 Nginx HTTPS 反代（默认端口 `22322`）。请仅对公网放行 HTTPS 端口，切勿直接暴露 `8088`。

</details>

<details>
<summary>项目结构与开发测试</summary>

```text
Mcc-Web/
├── mcc_web/             # 面板后端、多实例管理、1.7.10 Forge/GTNH 协议栈与像素风前端
├── scripts/             # NeoNEI-Exporter 离线物品库构建脚本
├── deploy/              # systemd 服务模板与 SSH + Nginx HTTPS 部署脚本
├── Dockerfile           # 多阶段非 root 容器镜像构建定义
├── docker-compose.yml   # Docker Compose 编排配置
└── tests/               # 单元测试与契约测试
```

```sh
pip install -e ".[dev,deploy]"
pytest
node --check mcc_web/static/app.js mcc_web/static/gtnh_views.js
```

</details>

## 致谢

- [Minecraft-Console-Client](https://github.com/MCCTeam/Minecraft-Console-Client) — 感谢该项目带来的早期灵感。
- [NeoNEI-Exporter](https://github.com/CaeliaEve/NeoNEI-Exporter) — 提供 GTNH 离线物品目录与图标导出支持。
- [GT: New Horizons](https://github.com/GTNewHorizons) — 感谢 GTNH 社区以及 BetterQuesting、VendingMachine、ModularUI2 等模组维护者。

## 免责声明

- 本项目仅供学习交流与个人服务器管理使用，请自觉遵守所游玩 Minecraft 服务器的规则；因违反服务器规定（如禁止无头挂机、自动交互等）导致的账号封禁、数据损失或其他后果，作者不承担任何责任。
- 本项目为独立开源项目，与 Mojang AB、Microsoft、MCCTeam 及 GT: New Horizons 官方团队均无隶属或背书关系。
- 请妥善保管面板登录密码、实例 PIN 与认证凭据；公网部署时请务必通过 HTTPS 反向代理暴露服务，切勿向公网直接开放明文端口。

## 开源协议

基于 **GNU General Public License v3.0 (GPL-3.0)** 开源，详见 [LICENSE](LICENSE)。

`Copyright (C) 2026 CaeliaEve`
