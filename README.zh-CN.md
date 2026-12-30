# printloft

**Anycubic Kobra S1 的自托管 Web 控制台。在局域网内完成监控、切片、打印与设备控制，无需厂商云账号。**

[English](README.md)

> **基于** [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor)、[PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer) 和
> [kobra-s1-print](https://github.com/mZ738/kobra-s1-print) 开发。
> **开发者**：[JohannesLiu](https://github.com/JohannesLiu)，共同开发者：[Claude Code](https://claude.com/claude-code)。

![两台打印机的总览：实时画面、上次任务、任务队列与打印记录](docs/screenshots/overview.png)

printloft 将三个开源项目整合到同一个地址下，打通从模型到成品的完整流程，并补齐它们之间缺少的功能。使用 Docker Compose 部署在与打印机同一局域网的电脑上。

## 功能对比

下表对比 printloft 与它所基于的项目，**以使用原厂固件、开启局域网模式的 Kobra S1 为准**。上游项目使用固定版本，其文件未作改动；新增的部分位于 [`layer/`](layer)，在启动时加载。

| | [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor) 0.31.0 | [kobra-s1-print](https://github.com/mZ738/kobra-s1-print) 2.3.0 | [PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer) 0.6.0 | **printloft** |
|---|---|---|---|---|
| **监控** | | | | |
| 状态、进度、温度 | ✅ | ✅ | – | ✅ |
| 实时画面 | MJPEG | H.264 | – | H.264，叠加时间与状态 ¹ |
| 总览：画面、任务队列、最近打印 | – | – | – | ✅ |
| 大屏展示 | 摄像头墙 | – | – | ✅ 总览 |
| **切片** | | | | |
| 完整切片：摆放、上色、支撑、逐层预览 | – | – | ✅ | ✅ |
| 单个模型快速切片（Anycubic 官方参数） | – | ✅ | – | ✅ |
| 首次启动自动创建 Kobra S1 打印机与参数 | – | – | – | ✅ |
| **打印** | | | | |
| 上传到打印机并开始打印 | – | 仅自身的快速切片 | – | 快速切片与完整切片的结果 |
| ACE 料槽映射、耗材烘干 | 仅显示料槽 | ✅ | – | ✅ |
| 开始打印前的检查 | – | 已确认打印板为空、打印机空闲 | – | 已确认打印板为空、打印机空闲、没有其他正在进行的启动 |
| 打印机自带的 AI 检测 | – | 关闭 | – | 每次打印均开启 |
| **控制** | | | | |
| 暂停、继续、停止 | ✅ | ✅ | – | ✅ |
| 速度模式、机箱照明 | – | ✅ | – | ✅ |
| 喷嘴与热床温度、风扇 | – | – | – | ✅ |
| **记录与提醒** | | | | |
| 打印历史 | ✅ | 默认保留最近 30 个任务 | – | ✅ |
| 打印结束时拍照留档 | – | – | – | ✅ |
| 提醒 | 文字 | – | – | 文字与照片 |
| 提醒取走成品 | – | – | – | ✅ |
| 操作日志：谁开始、停止或更改了什么 | – | – | – | ✅ |
| **集成** | | | | |
| API | 只读 MCP | – | – | 令牌认证的 REST API、只读 MCP |
| 登录 | – | 一个共用密码 | 一个共用令牌 | 经登录网关，区分用户 |
| 界面语言 | 英文 | 英文、德文 | 英文 | 中文、英文 ² |
| 其他品牌打印机 | ✅ | – | ✅ | 仅限「设备」页面 |
| 许可证 | MIT | MIT | AGPL-3.0 | MIT ³ |

¹ 需通过 `https://` 或 `localhost` 访问。其他设备以普通 `http://` 访问时，画面为每秒一张图片。
² 切片页面仅有英文。
³ 指本项目自身的代码，详见[致谢与许可](#致谢与许可)。

## 截图

截图取自本项目的前身：一套连接两台真实打印机的自用部署。名称、地址、文件名与零件外形已打码。

| | |
|---|---|
| ![设备](docs/screenshots/printers.png) **设备** | ![切片](docs/screenshots/slicer.png) **切片**（单独打开时的原始配色） |
| ![打印](docs/screenshots/print.png) **打印** | ![控制](docs/screenshots/control.png) **控制** |

## 安全

**3D 打印机的喷嘴温度可达 300 °C，热床可达 110 °C，运动时不会感知周围环境。任何能打开本站的人都可以启动打印。**

- 默认**仅限本机访问**（`BIND=127.0.0.1`），且**没有登录**。
- `BIND=0.0.0.0` 会向局域网内的所有设备开放，包括访客设备。仅在可信网络中使用。未启用登录时，所有操作都记录在同一个名称下。
- **不要将本站的端口转发到公网。** 远程访问请使用 VPN，或在前面部署[登录网关](#前面放一个登录网关)。
- **紧急情况请在打印机上停止：** 使用机器屏幕或电源开关。网页上的停止按钮依赖电脑、网络和浏览器。
- 首次打印须全程看护，之后每次打印也应留在附近。摄像头不能代替烟雾报警器。
- 本站**无法检测打印板是否为空**，只记录上一次打印已结束、且尚未有人确认取走。每次开始前请查看画面或打印机。
- 页面提示无法确定打印是否已开始时，不要重复启动，请先检查打印机。
- 每次打印都会开启 AI 检测，但它只是辅助手段，曾有零件脱落而未被识别的情况。

## 运行要求

| | 支持 | 不支持或未测试 |
|---|---|---|
| 打印机 | Anycubic Kobra S1，原厂固件，局域网模式，0.4 mm 喷嘴；可同时安装 [Rinkhals](https://github.com/jbatonnet/Rinkhals) | 「切片」「打印」「控制」不支持其他机型和其他喷嘴直径 |
| 耗材 | 单料盘，或一台 ACE | 多台 ACE 未经测试 |
| 电脑 | x86-64，Docker 25+、Compose 2.24+；约 5 GB 磁盘、4 GB 可用内存 | 树莓派等 ARM 设备：Anycubic Slicer Next 仅提供 x86-64 版本 |
| 网络 | 打印机与电脑在同一网络，使用内网 IPv4 地址 | IPv6、公网地址 |
| 浏览器 | 新版 Chrome 或 Edge | Firefox 159 与 WebKit 仅验证过「总览」；Safari 未经测试 |

带曲面顶层（非平面）的 G-code 会被拒绝，因为打印头可能撞到零件。不提供无人值守的连续打印：打印板需要人工清理，因此每次打印都由人启动。

**测试情况。** 本项目源自一套管理两台 Kobra S1 的自用部署（固件 2.7.2.7，其中一台配四槽 ACE）。公开版本目前只用自带的[模拟打印机](#无打印机演示)测试过，尚未连接真实打印机。首次使用请从小零件开始，并在打印机旁看护。
以下两项同样未经测试：完整的 `docker compose up --build`（「打印」页面是用同一份源码在普通 Ubuntu 容器中测试的）；`AUTH=proxy` 接入真实网关（仅用构造的请求头测试过）。

## 安装

1. **打印机：** 在机器屏幕的设置中开启局域网模式并重启，在路由器中为其分配固定地址。
2. **电脑：** 安装 [Docker](https://docs.docker.com/engine/install/) 与 Compose，然后执行

   ```sh
   git clone https://github.com/JohannesLiu/printloft.git
   cd printloft
   cp .env.example .env
   ```

3. **编辑 `.env`：** 在 `PRINTERS` 中填写打印机，例如 `PRINTERS=Workshop=192.168.1.50 slots=4`。名称可使用英文字母、数字、空格、点和连字符。
4. **启动：**

   ```sh
   docker compose up -d --build
   docker compose logs setup      # 列出已添加的打印机；若尚无输出，几秒后再次执行
   ```

   首次启动需要数分钟：下载两个镜像（约 1.4 GB），并从源码构建「打印」页面，其中包括从 Anycubic 服务器下载 Anycubic Slicer Next（150 MB）。
5. 打开 <http://localhost:8765>。无法打开时请参阅[故障排查](#故障排查)。

**首次打印：** 「切片」→ 添加模型 → *Slice plate* → *Send* → *Upload only*，文件随即出现在「打印」页面的「等着打的文件」中。点击「打印…」，选择料盘，确认打印板为空且清洁，再点击「开始打印」。

每个页面顶部显示的 **PF PrintFloor** 是本站所基于的项目名称。如需更改：右上角齿轮 →「常用」→「名字」。

### 修改配置

编辑 `.env` 后重新执行 `docker compose up -d --build`。该操作只添加和更新，不会删除。在切片软件中手动创建的打印机会保留；与 `.env` 中同名的会直接沿用。删除打印机需在「设备」页面和「打印」页面的设置中分别操作。

如果在 `PRINTERS` 填写正确之前使用过切片软件自带的 *Set up printer* 对话框，首次成功运行时会将其创建的打印参数从 *Curved tops* 改为 *Flat layers*，因为曲面层会被拒绝。

不要在打印即将结束时重启，否则会丢失该次打印的照片和提醒。

### 升级

执行 `git pull && docker compose up -d --build`。上游版本固定在 `compose.yaml` 中。如果上游的变化影响到本项目依赖的部分，站点会在启动时停止并提示 `upstream changed …`。

### 数据

打印历史、照片、G-code 文件和切片项目保存在 Docker 卷中。`docker compose down` 会保留数据，`docker compose down -v` 会删除数据。

### 故障排查

Docker 提示 `dependency failed to start: container … is unhealthy` 时，容器名对应出错的服务，原因见该服务的日志：

```sh
docker compose ps -a           # 已停止或状态不是 healthy 的服务
docker compose logs site       # 例如 AUTH、OWNER_NAME 有误，或 `upstream changed …`
docker compose logs setup      # PRINTERS 或邮件设置有误时，逐条列出
docker compose logs print      # 「打印」页面
```

- **`/loft` 中的文件提示 `Permission denied`：** 克隆仓库时 umask 为 077，而容器以其他用户身份运行。执行 `chmod -R go+rX .`；如果 `.env` 中包含密码，再执行 `chmod 600 .env`。
- **`port is already allocated`：** 在 `.env` 中更换 `PORT`。
- **打印机始终离线：** 检查局域网模式、`PRINTERS` 中的地址，以及打印机与电脑是否在同一网络。

### 无打印机演示

仓库自带两台模拟打印机，一小时的打印任务约一分钟完成：

```sh
cp .env.example .env
docker compose -p printloft-demo -f compose.yaml -f demo/compose.yaml up -d --build
docker compose -p printloft-demo -f compose.yaml -f demo/compose.yaml down -v          # 删除演示环境
```

与正式站点同时运行时请更换端口：`PORT=8766 docker compose -p printloft-demo …`。如果网络中已使用 10.231.77.x，请设置 `DEMO_NET=10.99.88`。

## 配置

所有设置均在 `.env` 中，说明见 [`.env.example`](.env.example)。只有 `PRINTERS` 必填。

| 设置 | 默认值 | 说明 |
|---|---|---|
| `PRINTERS` | 两台示例 | `名称=IP 地址`，以逗号分隔；配有 ACE 的打印机加上 `slots=4` |
| `BIND`、`PORT` | `127.0.0.1`、`8765` | 监听地址与端口。`0.0.0.0` 表示整个局域网，参阅[安全](#安全) |
| `ALLOWED_HOSTS` | 空 | 地址栏中使用的主机名，如 `printers.lan`。IP 地址与 `localhost` 始终可用 |
| `SITE_URL` | 空 | 邮件中链接使用的地址 |
| `TZ` | `UTC` | 邮件使用的时区。网页使用浏览器的时区 |
| `AUTH`、`OWNER_NAME` | `open`、`owner` | `open` 为无登录，所有操作记录在 `OWNER_NAME` 名下；`proxy` 为使用[登录网关](#前面放一个登录网关) |
| `AUTH_USER_HEADER`、`AUTH_GROUPS_HEADER`、`ADMIN_GROUPS`、`MAIL_DOMAIN`、`ACCESS_URL` | 空 | 配合 `AUTH=proxy` 使用 |
| `SMTP_*`、`MAIL_FROM`、`MAIL_TO` | 空 | 打印结束时通过自己的邮箱账号发送带照片的邮件 |
| `API_KEYS`、`API_ONLY_HOST` | 空 | 供程序访问，参阅 [API](#api) |
| `SECOND_CAMERAS` | 空 | 为每台打印机增加一个 MJPEG 摄像头 |
| `WALL_ORIGIN` | 空 | 允许嵌入「总览」的网页。`/overview/?wall=1` 为大屏模式：字号更大，不显示用户名 |

### 提醒

在右上角齿轮 →「提醒」中，可为每个人分别设置打印机、事件以及一个或多个接收地址。

- **支持的服务：** 邮件、[ntfy](https://ntfy.sh)（包括自建服务器）、Telegram、Discord、Pushover。PrintFloor 提供的其他服务会被拒绝，因为其中一部分会让任何能打开页面的人向局域网内的任意地址发送请求。
- **测试情况：** 自建 ntfy 服务器已收到测试消息、「开始」以及带照片的「完成」提醒。ntfy.sh、Telegram、Discord、Pushover 和真实邮件服务器未经测试，仅核对过地址格式。

### 从其他设备访问

设置 `BIND=0.0.0.0`，执行 `docker compose up -d`，然后打开 `http://<电脑地址>:8765`。请先阅读[安全](#安全)。浏览器仅在 `https://` 或 `localhost` 下播放实时视频；如需在其他设备上观看视频，请部署带证书的反向代理。

### 前面放一个登录网关

本站没有用户账号。设置 `AUTH=proxy` 后，由 oauth2-proxy、Authelia、Authentik 等网关完成认证，并通过请求头传递用户名。

- **只允许网关访问该端口。** 能直接访问的人可以冒充任何用户。保持 `BIND=127.0.0.1` 并将网关部署在同一台电脑上，或将网关接入 Compose 网络。
- 网关必须在每个请求中**覆盖**这些请求头，不得转发浏览器传来的值。
- 默认请求头为 `X-Auth-Request-Email` 与 `X-Auth-Request-Groups`（nginx `auth_request` 配合开启 `--set-xauthrequest` 的 oauth2-proxy）。由 oauth2-proxy 直接转发请求时，使用 `X-Forwarded-Email` 与 `X-Forwarded-Groups`；Authelia 使用 `Remote-User` 与 `Remote-Groups`。
- 请求头内容为**邮箱地址时，必须设置 `MAIL_DOMAIN`。** 仅接受该域名的地址，@ 之前的部分作为用户名。
- `ADMIN_GROUPS` 决定谁能查看所有用户的操作日志。**它不是打印权限：** 网关放行的所有用户都可以启动、停止打印和更改设置。
- 没有有效用户名的请求不能进行任何更改。读取操作在网关之后不再重复检查。

## API

默认关闭，设置 `API_KEYS=名称=令牌` 后启用（可用 `openssl rand -hex 32` 生成令牌）。令牌通过请求头 `X-PrintFarm-Key` 传递。所有更改类请求都必须附带简短的 `reason`，并写入操作日志。

```sh
curl -H "X-PrintFarm-Key: $TOKEN" http://localhost:8765/api/v1/printers
curl -H "X-PrintFarm-Key: $TOKEN" -H "Content-Type: application/json" -d '{"reason": "too noisy at night", "level": 1}' \
     http://localhost:8765/api/v1/printers/left-kobra-s1/speed
```

| `/api/v1` 下的路径 | |
|---|---|
| `GET /me`、`GET /printers`、`GET /printers/<名称>` | 当前身份；各打印机的状态及当前可执行的操作（`can`） |
| `GET /printers/<名称>/camera.jpg` | 当前画面 |
| `POST /printers/<名称>/pause`、`resume`、`stop`、`speed`、`temperature`、`fan`、`light`、`plate-cleared` | 设备控制 |
| `GET /files`、`POST /files`、`DELETE /files/<编号>` | 待打印文件 |
| `POST /files/<编号>/print` | 开始打印 |
| `GET /jobs`、`GET /jobs/<编号>/photo.jpg`、`GET /activity` | 打印历史、照片、操作日志 |

- **开始打印前请先查看 `camera.jpg`。** API 返回的「就绪」依据记录得出，并不反映打印板的实际状态。
- `"outcome": "unknown"` 表示命令已发出但结果未知。不要重复发送，请读取状态或检查打印机。
- 通过 API 启动的打印使用单料盘，不使用 ACE。
- 字段说明见 `layer/api_v1.py`。

PrintFloor 自身还提供两个接口，所有能打开本站的人均可访问：

- `/docs` 与 `/openapi.json` 描述其页面使用的内部地址，会随版本变化，不适合用于集成。
- `/mcp` 供 AI 助手只读访问打印机、打印历史和摄像头。默认关闭，在齿轮 →「外部连接」→「让 AI 助手看打印机（MCP）」中创建令牌后启用。

## 已知限制

- 切片页面自带的 *Print* 按钮始终不可用，且可能显示打印机正忙。这是有意的设计：只能从「打印」页面开始打印。
- 请在「正在启动切片软件…」消失后再添加模型，提前添加的模型会丢失且没有提示。
- 原厂固件每秒最多提供 10 帧画面，首帧需要 2 至 6 秒。
- 点击「开始打印」后，同一台打印机在 90 秒内不接受再次启动，即使前一次已取消；打印机已报告开始并停止的除外。
- 在打印机屏幕上启动的打印没有用户名。两人在几秒内先后发送文件时，用户名可能互换。
- 站点停止期间开始并结束的打印不会被记录。
- 本站面向一至两台打印机设计。五台及以上时，摄像头可能占满浏览器对单个站点的六条连接（推算，未经测试）。
- 切片项目与参数由所有用户共用。
- 同一份数据只能运行一个实例。
- `docker compose up --wait` 可能在一切正常时报错，因为有两个服务在执行一次后即退出。

## 测试

```sh
python3 tests/run.py            # 数分钟；--quick 更短，--all 执行全部故障注入
```

需要 Python 3.12+、Node 18+、git、Chromium 和 Liberation Sans 字体，不需要 Docker 或打印机。在 Ubuntu 24.04 上：

```sh
sudo apt install git nodejs python3-venv libatomic1 fonts-liberation fonts-noto-cjk
python3 -m venv .venv
. .venv/bin/activate
pip install playwright
playwright install --with-deps chromium-headless-shell
python3 tests/run.py
```

首次运行会从 GitHub 获取 PrintFloor 与 kobra-s1-print 的源码，用真实页面进行校验。测试还会向本项目的代码注入故障，并要求每一处都能被检出。在配置较低或负载较高的电脑上可设置 `TEST_WORKERS=2`。

## 架构

```
浏览器 ── site :8765 ─┬─ PrintFloor + layer/launcher.py ──── 打印机（状态、命令、摄像头）
                      ├─ /print/   → print    kobra-s1-print + layer/print_page.py ── 打印机（上传、启动）
                      └─ /slicer/  → pancake  PancakeSlicer ── Send ─→ handover（只保存文件，不启动打印）
```

只有 `site` 对外开放端口。「打印」页面只响应携带密钥的请求，密钥在首次启动时生成。切片软件无法访问局域网和互联网。

## 致谢与许可

由 [JohannesLiu](https://github.com/JohannesLiu) 开发，共同开发者为 Anthropic 的编程智能体 [Claude Code](https://claude.com/claude-code)。本项目建立在以下项目的成果之上，请支持它们的作者：

- [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor)，Danny Pomeroy，MIT
- [PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer)，Zimeng Xiong 及贡献者，AGPL-3.0，基于 [OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer)
- [kobra-s1-print](https://github.com/mZ738/kobra-s1-print)，mZ738，MIT
- [Anycubic Slicer Next](https://github.com/ANYCUBIC-3D/AnycubicSlicerNext) 2.0.0.7，Anycubic，AGPL-3.0
- [Rinkhals](https://github.com/jbatonnet/Rinkhals)，以及整理打印机局域网协议的作者，见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)

本仓库不包含上述程序，它们由 Docker 在构建和启动时从各自作者处获取。**构建后的**「打印」页面镜像包含 Anycubic Slicer Next，分发该镜像须遵守 AGPL-3.0。

**本项目自身的代码**采用 MIT 许可证，见 [LICENSE](LICENSE)。例外：[`setup/slicer.json`](setup/slicer.json) 的数值来自 PancakeSlicer 与 Anycubic Slicer Next，采用 [AGPL-3.0](LICENSES/AGPL-3.0.txt)；[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 中列出的部分沿用各自的许可证。

截图展示了 PF PrintFloor、PancakeSlicer 与 kobra-s1-print 的页面，其中打印机与打印板的图像归 Anycubic 所有。Anycubic、Kobra、ACE 等名称归各自权利人所有，此处仅用于说明兼容性。本项目与 Anycubic、Anthropic 及上游项目的作者均无隶属关系，也未获得其认可。本项目不提供任何担保，操作打印机的风险由使用者自行承担。
