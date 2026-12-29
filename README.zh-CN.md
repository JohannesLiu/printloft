# printloft

**给家里或工作室的一两台 Anycubic Kobra S1 用的网页：看、切片、开打、控制，都在一个地址里。不用厂商的云账号。**

[English](README.md)

> **基于** [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor)、[PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer)、
> [kobra-s1-print](https://github.com/mZ738/kobra-s1-print) 三个开源项目。[它们各做什么、我们补了什么](#基于哪些项目我们补了什么)。
>
> **开发者**：[JohannesLiu](https://github.com/JohannesLiu)，共同开发者 [Claude Code](https://claude.com/claude-code)。

![总览：两台打印机、摄像头、等着打的文件、最近的打印](docs/screenshots/overview-zh.png)

printloft 把三个开源程序放到一个网址下面，再补上它们之间缺的东西。它用 Docker 跑在一台一直开着的电脑上，和打印机在同一个网络里。
每一页的最上面写的是 **PF PrintFloor**：网站是在这个程序上面做的，没有装错。想换成别的名字：右上角的齿轮 →「常用」→「名字」。

| 页 | 做什么 | 来自 |
|---|---|---|
| **总览** | 每台打印机的画面、进度、剩余时间、温度，等着打的文件，最近的打印和照片 | 本项目 |
| **设备** | 摄像头、暂停和停止、历史、耗材用量、[提醒](#提醒) | [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor) |
| **切片** | 网页里的完整切片软件：摆放、上色、支撑、逐层预览 | [PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer)（OrcaSlicer 引擎） |
| **打印** | 选料盘、确认打印板是空的、开始打印；也能快速切一个模型 | [kobra-s1-print](https://github.com/mZ738/kobra-s1-print)，用 Anycubic Slicer Next |
| **控制** | 打印时暂停、继续、停止，改速度、温度、风扇、灯 | 本项目 |
| **人员** | 谁用过这个站、改了什么 | 本项目 |

## 基于哪些项目，我们补了什么

你看到的大部分是下面这几个上游项目的成果。版本是固定的，**它们的文件我们没有改**；我们的文件在 [`layer/`](layer) 里，它们启动时一起装进去。

**[PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor) 0.31.0**（Danny Pomeroy，MIT）是网站本身：设备、摄像头、历史、耗材用量、提醒。我们在它上面补了：

- 「总览」「控制」「人员」三页；
- 打印时改速度、温度、风扇、灯。对原厂固件的 Kobra，PrintFloor 能暂停、继续、停止；
- 摄像头是连续的视频，不是一张张的图；画面上有时间和 LIVE；
- 会显示「校准中」；打完了提醒把零件取走；
- 每次打完拍一张照片，提醒里也有；
- 记下每个文件、每次开打、停止、改设置是谁做的；
- 一组给程序用的 [API](#给程序用的-api)；
- 它那几页的中文，跟着浏览器的语言走。

**[kobra-s1-print](https://github.com/mZ738/kobra-s1-print) 2.3.0**（mZ738，MIT）是「打印」页：把文件送到打印机、开始打印，也用
[Anycubic Slicer Next](https://github.com/ANYCUBIC-3D/AnycubicSlicerNext) 2.0.0.7（Anycubic，AGPL-3.0）切单个模型。我们在它上面补了：

- 「切片」页送来的文件列在这里，已经选好是给哪一台的；开打前能把零件转着看；
- 一次只开一次：文件还在往打印机传的时候再点一下，不会开两次；
- 每次开打都打开打印机自带的 AI 检测；
- 打印机重启以后，自己重新登录。

**[PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer) 0.6.0**（Zimeng Xiong 等人，AGPL-3.0，用的是 [OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer) 引擎）是「切片」页。我们在它上面补了：

- 点 *Send*，文件就到了「打印」页；
- 第一次启动就建好 Kobra S1 的打印机和参数；
- 颜色和字体跟网站别的页一样。

完整的清单，包括这个仓里用到的别人的片段，见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

<details><summary>更多截图（用假打印机和编的文件名拍的）</summary>

| | |
|---|---|
| ![设备](docs/screenshots/printers.png) 设备 | ![切片](docs/screenshots/slicer.png) 切片 |
| ![打印](docs/screenshots/print.png) 打印 | ![控制](docs/screenshots/control.png) 控制 |
| ![人员](docs/screenshots/people.png) 人员 | ![英文的总览](docs/screenshots/overview.png) 英文的总览 |

</details>

## 安全：先看这一节

**3D 打印机的喷嘴会热到 300 °C，热床会热到 110 °C，它动的时候不看周围。谁打得开这个网站，谁就能让它开始打。**

- 装好以后，网站**只有本机打得开**（`BIND=127.0.0.1`），而且**没有登录**。
- 改成 `BIND=0.0.0.0`，你的网络里谁都打得开，连你 Wi-Fi 的客人、智能电视也算。只在信得过每个人的网络里这样用。这时分不出是谁，都记在同一个名字下。
- **不要把它的端口转发到公网。** 要在外面用，走连回家的 VPN，或者在前面放一个[登录网关](#前面放一个登录网关)。
- **要紧急停下，去机器那里停：** 按它自己屏幕上的停止，或者关它的电源。网页上的按钮要电脑、网络、浏览器都好好的才管用。
- 第一次打印要守在机器旁边，打印时人别走远。摄像头代替不了烟雾报警器。
- 网站**看不出打印板是不是空的**。它只记得上一次打完了、还没有人点过「已取走」。开打前先看摄像头，或者去看机器。
- 页面说不知道有没有开始的时候，别再点。先去看机器。
- 从这里开打，都会打开打印机自带的 AI 检测。它只是帮忙，不保险：零件松了它没看出来的情况有过。

## 支持什么、不支持什么

**支持**

- Anycubic **Kobra S1**，原厂固件，开着**局域网模式**，**0.4 mm 喷嘴**。原厂固件上又装了 [Rinkhals](https://github.com/jbatonnet/Rinkhals) 的也行，网站还是跟原厂那一部分说话。
- 有没有 ACE 料盒都行。一台接两个以上料盒的没有试过。
- 64 位 Intel 或 AMD 的电脑（x86-64），装了 Docker 25 以上和 Compose 2.24 以上。大约要 5 GB 硬盘、4 GB 空着的内存，切大模型要更多。打印机要在同一个网络里，用 IPv4 地址。
- 新版的 Chrome、Edge。我们的测试在 Chromium 里跑。Firefox 159 和 WebKit（Safari 用的就是它）在 Linux 上打开「总览」，摄像头都对；别的几页没有在它们里面查过，真的 Safari 还没有人试过。

**不支持**

- 树莓派这类 ARM 电脑：Anycubic 的切片软件只有 x86-64 的。
- 别的打印机。PrintFloor 自己认得更多牌子，可以在它那一页上加，但「切片」「打印」「控制」三页只管 Kobra S1。
- 别的喷嘴，还有带曲面顶层的 G-code：「打印」页不收，因为喷头可能撞到零件。
- 自动接着打下一个。打印板要人来清，所以每一次都要人来开。

**试过什么。** 它来自一个自用的版本，那个版本管着两台 Kobra S1（固件 2.7.2.7，其中一台带四个料槽）。**这个**公开版本到现在只和自带的[假打印机](#没有打印机也能试)一起跑过，没有连过真的机器。
你要是第一个，先打个小东西，人守在旁边。
还有两样也没试过：从头到尾的 `docker compose up --build`（我们试的时候，「打印」页是把同一份源码放在普通的 Ubuntu 容器里跑的，不是 `compose.yaml` 构建出来的那个镜像）；
`AUTH=proxy` 接真的登录网关（只用手写的请求头试过）。

## 安装

1. **每台打印机上**：在它自己的屏幕上，到设置里打开局域网模式，然后重启它。在路由器里给它一个固定的地址。
2. **电脑上**：装好 [Docker](https://docs.docker.com/engine/install/) 和 Compose，然后

   ```sh
   git clone https://github.com/JohannesLiu/printloft.git
   cd printloft
   cp .env.example .env
   ```

3. **改 `.env`**：把你的打印机写进 `PRINTERS`，比如 `PRINTERS=Workshop=192.168.1.50 slots=4`（名字用英文字母、数字、空格、点、横线）。别的先不用动。
4. **启动**：

   ```sh
   docker compose up -d --build
   docker compose logs setup      # 会说加了哪几台。还什么都没有？等几秒再运行一次
   ```

   第一次要好几分钟：下载两个镜像（约 1.4 GB），再从源码构建「打印」页，构建时从 Anycubic 的服务器下载 Anycubic Slicer Next（150 MB）。
5. 打开 <http://localhost:8765>。打不开就看「[起不来怎么办](#起不来怎么办)」。

接着：「切片」页拖进模型 → *Slice plate* → *Send* → *Upload only*。文件就到了「打印」页的「等着打的文件」。点「打印…」，选料盘，确认打印板是空的、干净的，点「开始打印」。

**以后要改**（加打印机、改邮件设置、换地址）：改 `.env`，再跑一次 `docker compose up -d --build`。它只加、只更新，从不删。你自己在切片软件里建的打印机照样留着；名字和 `.env` 里的一样，就用那一台，不再加一台。如果 `PRINTERS` 还没写对的时候，你先在切片软件自己的 *Set up printer* 窗口里建过打印机，那么第一次跑通时，会把它建的打印参数从 *Curved tops*（曲面顶层）改成 *Flat layers*（平的层），因为「打印」页不收曲面层。
要删一台打印机，到「设备」页和「打印」页的设置里各删一次。
别在快打完的时候重启：那一次的照片和提醒会丢。

**升级**：`git pull && docker compose up -d --build`。三个程序的版本写死在 `compose.yaml` 里。它们改了我们要用到的东西时，网站启动就停下来，写着 `upstream changed …`，不会带着毛病跑。

**你的数据**在 Docker 的卷里（`docker volume ls`）：历史、照片、G-code、切片项目。`docker compose down` 会留着，`docker compose down -v` 会删掉。

### 起不来怎么办

Docker 自己只说 `dependency failed to start: container … is unhealthy`。容器的名字说的是哪一部分，原因在那一部分的日志里：

```sh
docker compose ps -a           # 哪一个停了，或者不是 healthy
docker compose logs site       # 比如 AUTH、OWNER_NAME 写错了，或者 `upstream changed …`
docker compose logs setup      # PRINTERS、邮件设置写错了：错的每一条都会列出来
docker compose logs print      # 「打印」页
```

- `/loft` 里的文件报 `Permission denied`：克隆下来的文件只有你自己读得了（umask 是 077），而容器用的是另一个用户。运行 `chmod -R go+rX .`；`.env` 里有口令的话，再 `chmod 600 .env`。
- `port is already allocated`：这个端口有别的程序在用。在 `.env` 里换一个 `PORT`。
- 网站开了，打印机一直离线：看局域网模式开了没有、`PRINTERS` 里的地址对不对、打印机和电脑是不是在同一个网络里。

### 没有打印机也能试

自带两台假打印机。什么都不会加热，什么都不会动，一小时的打印一分钟就完：

```sh
cp .env.example .env
docker compose -p printloft-demo -f compose.yaml -f demo/compose.yaml up -d --build
docker compose -p printloft-demo -f compose.yaml -f demo/compose.yaml down -v          # 试完删掉
```

真的那个站也开着的话，前面换一个端口：`PORT=8766 docker compose -p printloft-demo …`。你的网络里已经用了 10.231.77.x 的话，加上 `DEMO_NET=10.99.88`。

## 设置

都在 `.env` 里，每一行怎么写见 [`.env.example`](.env.example)。非改不可的只有 `PRINTERS`。

| 设置 | 默认 | 意思 |
|---|---|---|
| `PRINTERS` | 两台示例 | `名字=IP 地址`，用逗号隔开；有料盒的写 `slots=4` |
| `BIND`、`PORT` | `127.0.0.1`、`8765` | 网站在哪里等人来连。`0.0.0.0` = 整个局域网，先看「[安全](#安全先看这一节)」 |
| `ALLOWED_HOSTS` | 空 | 你在地址栏里打的名字，比如 `printers.lan`。没写的话「切片」页或者整个网站不认这个名字；IP 地址和 `localhost` 总是可以 |
| `SITE_URL` | 空 | 邮件里的链接 |
| `TZ` | `UTC` | 你的时区，邮件里的时间用它。网页上的时间跟着浏览器 |
| `AUTH`、`OWNER_NAME` | `open`、`owner` | 不登录，或者 `proxy`；不登录时记在哪个名字下 |
| `AUTH_USER_HEADER`、`AUTH_GROUPS_HEADER`、`ADMIN_GROUPS`、`MAIL_DOMAIN`、`ACCESS_URL` | 空 | `AUTH=proxy` 时用，见下面 |
| `SMTP_*`、`MAIL_FROM`、`MAIL_TO` | 空 | 打完了发一封带照片的邮件，用你自己的邮箱账号发 |
| `API_KEYS`、`API_ONLY_HOST` | 空 | 给程序用的令牌 |
| `SECOND_CAMERAS` | 空 | 每台打印机再加一个摄像头，MJPEG 的都行 |
| `WALL_ORIGIN` | 空 | 允许哪个网页把「总览」嵌进去，给墙上的屏幕用。地址写 `/overview/?wall=1`：字更大，不写人名 |

### 提醒

上面的邮件设置是省事的办法。想要更多，点右上角的齿轮 →「提醒」：每个人各选要哪几台、哪些事，填一个或几个地址。

- **能用的地址有五种：** 邮箱、[ntfy](https://ntfy.sh)（自己的服务器也行）、Telegram、Discord、Pushover。PrintFloor 自己的英文写着「and more」，本站不收别的：有几种会让打得开网页的人指使网站去连你网络里的任何地址。
- 试过的：我们测试网络里的一台 ntfy，收到了试发的那条、「开始了」、带照片的「打完了」。**没有试过：** ntfy.sh、Telegram、Discord、Pushover 和真的邮件服务器，只核对过这几种地址读得对。

### 用手机或别的电脑看

设 `BIND=0.0.0.0`，再跑一次 `docker compose up -d`，打开 `http://<那台电脑的地址>:8765`。先看「[安全](#安全先看这一节)」。

浏览器只在 `https://` 或 `localhost` 下放得了这种视频。别的设备用普通的 `http://` 打开，摄像头就退成**一秒一张图**，别的都一样。想看视频，前面放一个带证书的反向代理。

### 前面放一个登录网关

网站自己没有账号。你要是已经有 oauth2-proxy、Authelia、Authentik 这类网关，设 `AUTH=proxy`：网关认人，把名字放在请求头里带进来，网站相信这个头。

- **只许网关连得到这个端口。** 谁能直接连上，谁就能自称任何人。`BIND` 留着 `127.0.0.1`，网关跑在同一台电脑上，或者把它接进 compose 的网络。
- 网关必须在每个请求里**盖掉**这几个头，不能把浏览器带来的传进去。
- 默认认 `X-Auth-Request-Email` 和 `X-Auth-Request-Groups`：nginx 用 `auth_request` 去问 oauth2-proxy、它又开了 `--set-xauthrequest` 时就是这两个。oauth2-proxy 自己转发请求的话，改成 `X-Forwarded-Email`
  和 `X-Forwarded-Groups`；Authelia 是 `Remote-User` 和 `Remote-Groups`。
- 头里是**邮箱地址的，一定要设 `MAIL_DOMAIN`。** 只认这个域的地址，@ 前面的那一段当名字。
- `ADMIN_GROUPS` 只决定谁在「人员」页看得到所有人的记录。**它不管谁能开打：** 网关放进来的人都能开打、停止、改设置。
- 头里读不出名字的请求一律改不了东西，但**看**的请求网站不再查一遍：过了网关的都能看。

这一种我们只用自己造的请求头试过，没有接过真的网关。

## 给程序用的 API

默认关着。设了 `API_KEYS=名字=令牌` 才能用（`openssl rand -hex 32` 生成一个令牌）。令牌放在请求头 `X-PrintFarm-Key` 里。每个会改东西的请求都要写一句 `reason`（为什么），会记进活动里。

```sh
curl -H "X-PrintFarm-Key: $TOKEN" http://localhost:8765/api/v1/printers
curl -H "X-PrintFarm-Key: $TOKEN" -H "Content-Type: application/json" -d '{"reason": "too noisy at night", "level": 1}' \
     http://localhost:8765/api/v1/printers/left-kobra-s1/speed
```

| `/api/v1` 下面的地址 | |
|---|---|
| `GET /me`、`GET /printers`、`GET /printers/<名字>` | 你是谁；每台在做什么、现在收哪些操作（`can`） |
| `GET /printers/<名字>/camera.jpg` | 现在的画面 |
| `POST /printers/<名字>/pause`、`resume`、`stop`、`speed`、`temperature`、`fan`、`light`、`plate-cleared` | 「控制」页上的那些按钮 |
| `GET /files`、`POST /files`、`DELETE /files/<编号>` | 「打印」页上的文件 |
| `POST /files/<编号>/print` | 开打 |
| `GET /jobs`、`GET /jobs/<编号>/photo.jpg`、`GET /activity` | 以前的打印、照片、谁做了什么 |

- **开打之前先取一张 `camera.jpg` 看过。** API 说「可以开」是照记录推的，不是看了打印板。
- 回答里有 `"outcome": "unknown"`，意思是请求发出去了，办没办成不知道。别再发一次：先读状态，或者去看机器。
- 从 API 开打只用单料盘，不用料盒。
- 有哪些字段写在 `layer/api_v1.py` 里。

PrintFloor 自己还带着两样接口，打得开网站的人都碰得到：

- `/docs` 和 `/openapi.json` 列着它的网页用的那些地址，一直开着。别拿它们来写程序，换个版本就会变。
- `/mcp` 让 AI 程序来看打印机、以前的打印、摄像头。它什么也改不了。**默认关着**，要有人在齿轮 →「外部连接」→「让 AI 助手看打印机（MCP）」里生成一个令牌才开；打得开网站的人都能去生成。

## 已知的限制

- **「切片」页自己的 *Print* 按钮永远是灰的**，它还可能说打印机正在打印。两样都是故意的：*Send → Upload only* 只把文件送到「打印」页，只有在那里才能开打。
- 「切片」页只有英文。别的页有英文和中文（「打印」页还有德文）。
- 等「正在启动切片软件…」消失以后再加模型。加早了的会不声不响地没了，那个切片软件启动时就是这样。
- 原厂固件一秒最多给 10 张画面，Wi-Fi 弱就更少。头一张画面要等 2 到 6 秒。
- 点了「开始打印」以后，同一台打印机 90 秒内不再收第二次，取消了也一样：头一次它可能还会动。页面会写还要等几秒。打印机自己报过「开始打这个文件」、后来又报「停了」，就马上可以再开。
- 同一个浏览器的几个窗口，每个摄像头合用一条连接，因为浏览器对一个网站只开六条。关掉正在取画面的那个窗口，别的窗口要等一两秒才有新画面。本站是给一两台打印机用的；到了五台，摄像头可能把六条都占满，按钮就要排队（算出来的，没有试过）。
- 在打印机自己的屏幕上开的打印，没有人名。
- 两个人在几秒之内都点了 *Send*，两个文件的人名可能记反。
- 「请移走完成品」只是照记录给的提醒。网站停着的时候开始、又在那期间打完的，没有记录，也没有提醒。
- 打印机的地址只能是内网的 IPv4 地址（192.168.x.x、10.x.x.x、172.16–31.x.x）。
- 「切片」页的项目和参数是大家共用的一份。
- 只能跑一份，不要用同一份数据跑两个站。
- `docker compose up --wait` 可能会报错，其实没事：有两个服务本来就是跑一次就完的。
- 「总览」「控制」「人员」三页的时间一律是 24 小时制，别的页跟着浏览器。
- 深色跟着系统，看得比浅色少。

**没有给 Kubernetes 的文件。** 一两台打印机用不着集群；这个站又只能跑一份；没有人在跑的样例很快就不对了。`compose.yaml` 不长，要的话照着翻就行：六个容器、两张网、五个卷。

## 测试

```sh
python3 tests/run.py            # 几分钟；--quick 更短，--all 把故意弄坏的每一处都试一遍
```

要有 Python 3.12 以上、node 18 以上、git、Chromium 和 Liberation Sans 字体；不用 Docker，也不用打印机。在 Ubuntu 24.04 上：

```sh
sudo apt install git nodejs python3-venv libatomic1 fonts-liberation fonts-noto-cjk
python3 -m venv .venv
. .venv/bin/activate
pip install playwright
playwright install --with-deps chromium-headless-shell
python3 tests/run.py
```

缺了什么，`tests/run.py` 会说。头一次会从 GitHub 取 PrintFloor 和 kobra-s1-print 的源码，拿真的页面来对。测试还会故意把我们自己的代码改坏一行，看有没有哪条检查报错。最多六个一起跑；电脑小或者正忙，就设 `TEST_WORKERS=2`。

## 里面是怎么接的

```
浏览器 ── site :8765 ─┬─ PrintFloor + layer/launcher.py ──── 打印机（状态、命令、摄像头）
                      ├─ /print/   → print    kobra-s1-print + layer/print_page.py ── 打印机（传文件、开打）
                      └─ /slicer/  → pancake  PancakeSlicer ── Send ─→ handover（只存文件，从不开打）
```

只有 `site` 开端口。「打印」页只答带着钥匙的请求，钥匙在第一次启动时生成。切片软件连不到你的局域网，也连不到互联网。

## 致谢与许可

作者是 [JohannesLiu](https://github.com/JohannesLiu)，共同开发者是 [Claude Code](https://claude.com/claude-code)（Anthropic 的编程助手）。

这个项目靠的是别人的成果，请支持他们：

- [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor)，Danny Pomeroy，MIT
- [PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer)，Zimeng Xiong 等人，AGPL-3.0，用的是 [OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer)
- [kobra-s1-print](https://github.com/mZ738/kobra-s1-print)，mZ738，MIT
- [Anycubic Slicer Next](https://github.com/ANYCUBIC-3D/AnycubicSlicerNext)，Anycubic，AGPL-3.0
- [Rinkhals](https://github.com/jbatonnet/Rinkhals)，还有把打印机的局域网协议写清楚的人，见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)

这个仓里没有上面这些程序，是 Docker 在启动时从各自的作者那里取的。你要是把**构建好的**「打印」页镜像给别人，里面有 Anycubic Slicer Next，给出去的东西就要守 AGPL-3.0。

**我们自己的代码**用 MIT 许可，见 [LICENSE](LICENSE)。有两样不算在内：[`setup/slicer.json`](setup/slicer.json) 按 [AGPL-3.0](LICENSES/AGPL-3.0.txt)，因为里面的数来自 PancakeSlicer 和 Anycubic Slicer Next；
还有 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 里列的别的部分。

截图里是 PF PrintFloor、PancakeSlicer、kobra-s1-print 的页面，打印机和打印板的图是 Anycubic 的。
Anycubic、Kobra、ACE 等名字归各自的主人，这里提到只是为了说明能和什么一起用。本项目和 Anycubic、Anthropic、那三个程序的作者都没有关系，他们也没有看过。没有任何担保：机器会发烫，用了出事要自己承担。
