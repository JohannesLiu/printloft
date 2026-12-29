"""PrintFloor（上游 v0.31.0，不改它的源码）的启动脚本：先在内存里补几样东西，再照常把它跑起来。

  1. 摄像头：绕过上游三处缺陷，否则墙上没有画面；再把打印机自己的 H.264 原样发给浏览器。
  2. 「校准中」状态：上游在没有打印任务时只会说 Idle。
  3. 实时控制：上游对原厂 Kobra 只会暂停、继续、停止；打印机还收速度、温度、风扇、灯的命令，接到上游现成的面板接口上。
  4. 打印板没清：任务结束后页面提示移走零件，直到有人点「已取走」或下一个任务开打。
  5. 任务结束时拍一张：摄像头截图存下来，「总览」点开看，邮件附上。上游的邮件只有一行字，
     还把正常打完的也说成「Print ended」：结果照打印机说的写。
  6. 首页加几个小文件（loft.js / loft.css）：卡片上直接显示摄像头画面，状态上显示「校准中」；页面文件压缩后再发，
     隔着远的网络打开快好几倍。另外发三个自己的页面：「总览」（只看，也能挂在墙上的屏幕上）、「控制」与「人员」（只看）。
  7. 谁在用：上游没有账号。farm.py 认人（没有登录，或者看登录网关写的头），记下每一次操作，把网页上开的打印记在开打的人名下。
  8. 给程序用的 /api/v1/：不过登录、只认令牌的一组地址，都在 api_v1.py 里，这里只把它挂上。
  9. 原厂固件，还是原厂上又装了 Rinkhals：隔几分钟问一次打印机的 Moonraker，写在固件号后面；装了的给管理员一个去它自己那一页的链接。
     看状态、控制、开打、拍照照旧只走局域网协议，这里一条命令也不发。
 10. 每台打印机可以另外配一个摄像头：站点去取，再转给看的人；没有配就和没有这一节一样。
 11. 用时：打印机刚接到新任务时，报的「已用时间」还是上一个任务的；不采信，不然打印记录和邮件里的用时会多出几个小时。
 12. 「切片」页料槽的颜色：那一页自己不看料盒，把料盒报的颜色抄给它，不然四个槽都是橙色。

本文件在 compose.yaml 里挂到容器的 /loft。升级上游后这里的 assert 报错 = 上游改过那一段，要重新看一遍。
"""
import asyncio
import collections
import contextlib
import copy
import datetime
import hashlib
import io
import json
import logging
import os
import pathlib
import re
import runpy
import secrets
import shutil
import struct
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request
import uuid

sys.path[0] = os.getcwd()  # 直接跑文件时 sys.path[0] 是 /loft，上游的 app 包在镜像的工作目录里

import av  # noqa: E402
from app import cameras, history, manager, mcp, notify, shell, web  # noqa: E402
from app.drivers import anycubic  # noqa: E402
from app.drivers.anycubic import parse  # noqa: E402
from app.errors import ControlRefused, PrinterUnreachable  # noqa: E402
from app.models import JobState  # noqa: E402
from starlette.middleware.gzip import GZipMiddleware  # noqa: E402
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
sys.path.append(str(HERE))
import api_v1  # noqa: E402
import farm  # noqa: E402

ROUTES = {}  # 另加的地址，上游的 app 建好之后一起挂上。以 "POST " 开头的只收 POST（跨站的写请求由上游的 guard.py 挡）
LAYERS = []  # 另加的最外层：每项是 (app) -> None，上游把自己的几层加完之后再加，所以排在它们外面
log = logging.getLogger("loft")


def add_routes():
    create_app = web.create_app

    def with_ours(*args, **kw):
        app = create_app(*args, **kw)
        for path, answer in ROUTES.items():
            app.router.add_route(path.removeprefix("POST "), answer, methods=["POST" if path.startswith("POST ") else "GET"])
        for layer in LAYERS:
            layer(app)
        return app
    web.create_app = with_ours


# ---------------------------------------------------------------- 1. 摄像头
#   ① 一次取图只让视频流保持 8 秒，自己却要等首帧 12 秒；原厂 S1 首帧要 8–14 秒，流总在出图前被关掉。
#      改成保持 35 秒、等 25 秒。浏览器取图的那个地址（camera.jpg）不挂着等：最多 1 秒就回话，还没有就过一会儿再来问。
#      浏览器对一个网站最多同时开 6 条连接，几个窗口都挂着等画面，「停止打印」就排不上了（layer/loft-share.js）。
#   ② 解码遇到一个坏包就断开整条流重连，画面定住 15 秒以上。我们试过的一台每次连上后第 41 个包固定是坏的，
#      跳过它后面照常解码，只顿 2 秒。连着 20 个包都坏才放行异常，走上游原来的重连。
#   ③ 打开流时 FFmpeg 默认先「分析」5 秒的内容，我们试过的一台每秒只有 4 帧，要等 16 秒。格式是已知的，少看一点：2–4 秒出图。
#   ④ 上游把视频解开，再一张张发 JPEG：每张 54 KB，网络慢时一秒也到不了几张。打印机自己的 H.264 平均一帧 2–9 KB，
#      所以把原始的包另外发一路给浏览器（/api/printers/<id>/camera.h264），由浏览器解码（layer/loft-cam.js）。
#      JPEG 那一路不动：老浏览器和上游的其他功能还用它。
CONFIG, KEY, DELTA, NOTE = 0, 1, 2, 3
LATE_S = 2.5


def message(kind, data):
    """一条消息：长度、类型、服务器此刻的时间（毫秒），然后是内容。视频自带的时间戳是编的（每帧固定 0.1 秒），用不得。"""
    return struct.pack(">IBd", len(data), kind, time.time() * 1000) + data


class Viewer:
    """一个在看的人。网慢、积压超过 LATE_S 就整段丢掉，从下一个关键帧接着看：监控要的是现在，不是每一帧。"""
    def __init__(self):
        self.loop, self.more = asyncio.get_running_loop(), asyncio.Event()
        self.config, self.waiting, self.skipping = b"", [], True

    def give(self, kind, data):
        now = time.monotonic()
        if kind == CONFIG:
            self.config, self.waiting, self.skipping = data, [], True
        else:
            if self.waiting and now - self.waiting[0][0] > LATE_S:
                self.waiting, self.skipping = [], True
            self.skipping = self.skipping and kind != KEY
            if not self.skipping:
                self.waiting.append((now, data))
        self.more.set()

    async def take(self, timeout):
        """等到有东西为止，一次全拿走；等不到就是空的。"""
        try:
            await asyncio.wait_for(self.more.wait(), timeout)
        except asyncio.TimeoutError:
            return b""
        out = self.config + b"".join(data for _, data in self.waiting)
        self.config, self.waiting = b"", []
        self.more.clear()
        return out


class Tap:
    """一台打印机的原始视频。publish 在取流的线程里调，join 在事件循环里调。"""
    def __init__(self):
        self.lock, self.viewers, self.config, self.recent, self.at = threading.Lock(), set(), b"", [], 0.0
        self.whole = True  # 眼下的画面是不是完整的（坏包之后、下一个关键帧之前是花的）

    def publish(self, kind, data):
        data = message(kind, data)
        with self.lock:
            if kind == CONFIG:
                self.config, self.recent = data, []
            elif kind == KEY:
                self.recent = [(kind, data)]
            elif self.recent:
                self.recent.append((kind, data))
            self.at = time.monotonic()
            for viewer in self.viewers:
                viewer.loop.call_soon_threadsafe(viewer.give, kind, data)

    def join(self):
        """新来的人从最近一个关键帧看起，不用等下一个；流早就停了的话，不拿旧画面充数。"""
        viewer = Viewer()
        with self.lock:
            if self.config:
                viewer.give(CONFIG, self.config)
            if time.monotonic() - self.at < 5:
                for kind, data in self.recent:
                    viewer.give(kind, data)
            self.viewers.add(viewer)
        return viewer


TAPS = collections.defaultdict(Tap)


async def camera_h264(request):
    pid, manager = request.path_params["pid"], request.app.state.mgr
    printer = manager.store.get(pid)
    source = cameras.source_for(printer) if printer else None
    if not isinstance(source, cameras.AnycubicFlv):
        return JSONResponse({"detail": "this camera has no H.264 stream"}, 404 if source is None else 415)
    feed, tap = manager.cameras.feed(printer), TAPS[pid]
    feed.lease()

    async def body():
        feed.add_viewer()  # 在这里才算人数：还没开始收就走掉的，不会让摄像头一直开着
        viewer = tap.join()
        try:
            yield message(NOTE, b"")  # 浏览器拿它对时
            while True:
                yield await viewer.take(4) or message(NOTE, (feed.error or "").encode())
        finally:
            tap.viewers.discard(viewer)
            feed.remove_viewer()
    return StreamingResponse(body(), media_type="application/octet-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def complete(data):
    """一个包 = 一串「4 字节长度 + 内容」，正好用完才是完整的。解码器是多线程的，坏包要晚几个包才报错，那时早就发给浏览器了。"""
    at = 0
    while at + 4 < len(data):
        at += 4 + int.from_bytes(data[at:at + 4], "big")
    return at == len(data)


class Packet:
    def __init__(self, stream, packet):
        self.stream, self.packet = stream, packet

    def decode(self):
        try:
            frames = self.packet.decode()
        except av.error.InvalidDataError:
            self.stream.bad += 1
            self.stream.whole = self.stream.tap.whole = False
            if self.stream.bad >= 20:
                raise
            return []
        self.stream.bad, data = 0, bytes(self.packet)
        self.stream.whole = self.stream.tap.whole = complete(data) and (self.stream.whole or self.packet.is_keyframe)
        if self.stream.whole and data:  # 坏包之后的几帧是花的，等下一个关键帧
            self.stream.tap.publish(KEY if self.packet.is_keyframe else DELTA, data)
        return frames


class Stream:
    bad, whole = 0, False

    def __init__(self, container, tap):
        self.container, self.tap = container, tap
        tap.publish(CONFIG, container.streams.video[0].codec_context.extradata or b"")

    def __getattr__(self, name):
        return getattr(self.container, name)

    def demux(self, *args):
        return (Packet(self, p) for p in self.container.demux(*args))


class Quick:
    """代替 av 模块交给上游的 _open：打开时少分析一点。"""
    def __init__(self, module):
        self.module = module

    def __getattr__(self, name):
        return getattr(self.module, name)

    def open(self, url, options=None, **kw):
        return self.module.open(url, options={**(options or {}), "analyzeduration": "300000", "probesize": "50000",
                                              "fpsprobesize": "0", "fflags": "nobuffer"}, **kw)


def fix_camera():
    assert getattr(cameras, "LEASE_S", 99) <= getattr(cameras, "FRAME_TIMEOUT_S", 0) \
        and hasattr(cameras.AnycubicFlv, "_open"), "upstream changed the camera code: drop this workaround"
    cameras.LEASE_S = 35.0
    for module, wait in ((cameras, 25.0), (mcp, 25.0), (web, 1.0)):  # 后两个在 import 时各抄了一份，只改 cameras 不起作用；web 里只有 camera.jpg 用它
        assert hasattr(module, "FRAME_TIMEOUT_S"), f"upstream changed the camera wait in {module.__name__}"
        module.FRAME_TIMEOUT_S = wait
    open_flv = cameras.AnycubicFlv._open
    cameras.AnycubicFlv._open = lambda self, av_: Stream(open_flv(self, Quick(av_)), TAPS[self.cfg.id])
    ROUTES["/api/printers/{pid}/camera.h264"] = camera_h264


# ---------------------------------------------------------------- 2. 校准中
#   打印机的局域网报文：info.state 只有 free / busy；有任务时 info.project 不为空，任务里的调平会写成单独一步。
#   在打印机屏幕上单独做校准时没有任务：只看得到「busy、没有任务」。有的固件会把步骤名写在 print 报文里，
#   有名字就按名字显示，没有就写 Calibrating / busy —— 手动进退料时读数可能一样，不能说死。
#   用上游自己的 busy_with 字段（意思是「没在打印，但别断电」），状态仍是 idle：不产生打印记录，
#   不发开始 / 结束提醒，也不出现 Pause / Stop。
STEPS = {"auto_leveling": "bed leveling", "z_offset_calibrating": "Z offset", "frequency_sweeping": "vibration test"}
JOB_STEPS = ("leveling", *STEPS)  # 任务里的校准步骤：上游记在 sub_state


def busy_with(state):
    """没有任务却在忙时，返回显示用的说法；否则 None。"""
    if state.project is not None or state.status_word != "busy" and not state.loft_step:
        return None
    return f"Calibrating: {STEPS[state.loft_step]}" if state.loft_step else "Calibrating / busy"


def note(state, msg, kind):
    """没有任务却在忙的时候，把打印机说的话记下来（同样的话一次忙碌只记一遍），好知道它怎么称呼这些步骤。
    只记类型、动作、状态词与字段名：报文里有带签名的上传地址，不能进日志。"""
    if state.project is not None or state.status_word != "busy" and (kind != "print" or not msg.get("data")):
        state.loft_seen = frozenset()
        return
    data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
    said = tuple(str(x)[:60] for x in (kind, msg.get("action"), msg.get("state"), data.get("state"),
                                       ",".join(sorted(map(str, data)))[:400]))
    if said not in state.loft_seen and len(state.loft_seen) < 200:
        state.loft_seen = state.loft_seen | {said}
        log.info("no job, but the printer says: type=%s action=%s state=%s data.state=%s fields=%s", *said)


def ended(state, job, msg):
    """任务刚没了：结果写在 last_project 里（上游不看它，于是正常打完的也记成 unknown）。结果只报一次，下一份报文起就是空闲。
    实测：打完 state=finished，中途停 state=stoped；print_status 两种都是 2，不能拿它分。"""
    if job is None:
        state.job_state = JobState.IDLE
        return
    data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
    last = data.get("last_project") if isinstance(data.get("last_project"), dict) else {}
    state.loft_last = last if last.get("filename") == job.get("filename") else {}  # 上一个任务的，不算
    result = parse.TEXT_STATE.get(str(state.loft_last.get("state")))
    if state.job_state == JobState.IDLE and result in (JobState.FINISHED, JobState.CANCELLED, JobState.FAILED):
        state.job_state = result


def add_calibrating():
    merge, status = parse.State.merge, parse.State.status
    parse.State.loft_step, parse.State.loft_seen, parse.State.loft_last = None, frozenset(), {}
    for word in STEPS:  # 任务里的这几步也算「准备中」，页面再写成 Calibrating
        parse.TEXT_STATE.setdefault(word, JobState.PREPARING)

    def loft_merge(self, msg, kind):
        idle, paused, error, job = self.project is None, self.job_state == JobState.PAUSED, self.error, self.project
        changed = merge(self, msg, kind)
        if self.error is error and (idle and self.project is not None or paused and self.job_state == JobState.PRINTING):
            self.error = None  # 上游从不清掉旧故障：换了任务、处理好又接着打，报错还一直挂着
        if kind == "info" and self.project is None:
            ended(self, job, msg)
        word = msg.get("state")
        if kind == "print" and isinstance(word, str):
            self.loft_step = word if word in STEPS else None
        elif self.status_word == "free" or self.project is not None:
            self.loft_step = None
        note(self, msg, kind)
        return changed and self.status_word is not None  # 刚（重）连上、还没收到 info：这时发布出去，打到一半的任务会被当成结束了

    def loft_status(self, printer_id):
        st = status(self, printer_id)
        st.busy_with = busy_with(self) or st.busy_with
        if st.busy_with and st.state in (JobState.UNKNOWN, JobState.PRINTING, JobState.PREPARING):
            st.state = JobState.IDLE
        if st.job and st.job.sub_state == "downloading":  # 是打印机在收文件，不是谁在下载
            st.job.sub_state = "receiving the file"
        if st.state == JobState.PREPARING and not st.job.total_layers:  # 还在加热、调平：0 层、剩 0 分钟是还没算出来，不是快好了
            st.job.layer = st.job.total_layers = st.job.remaining_s = st.job.eta = None
            st.job.elapsed_s = None  # 这时报的是上一个任务的用时（见第 11 节）
        return st

    parse.State.merge, parse.State.status = loft_merge, loft_status


# 连不上的时候，上游把程序里的报错原样写到页面上（no answer on port 18910 ([Errno 113] No route to host)、URLError: …）。
# 页面上换成该看什么，原来那句写进日志。这两句的中文在 loft-zh.js；「打印」页自己的那一句在 print_page.py 的 WHY（unreachable）。
UNREACHABLE = "can't reach the printer; check that it is switched on and that its address is right"
NO_CAMERA = "the camera isn't answering"


def plain_reasons():
    session, fail = anycubic.AnycubicPrinter._session, cameras.Feed._fail

    async def loft_session(self):
        try:
            return await session(self)
        except PrinterUnreachable as e:
            if self._cloud or str(e).startswith(("connection lost", "no data for")):  # 连上过、后来断了的，上游这两句看得懂；走 Anycubic 云的与地址无关
                raise
            if getattr(self, "loft_why", None) != str(e):  # 每隔几秒到一分钟就再试一次，同一个原因只记一遍
                self.loft_why = str(e)
                log.info("printer %s: %s", self.config.id, e)
            raise PrinterUnreachable(UNREACHABLE) from None

    def loft_fail(self, why):  # 「类型: 原话」是上游没料到的报错，它自己已经写进日志了；别的是写给人看的
        fail(self, NO_CAMERA if re.match(r"\w+: ", why) else why)

    anycubic.AnycubicPrinter._session, cameras.Feed._fail = loft_session, loft_fail


# ---------------------------------------------------------------- 3. 实时控制
#   报文格式照 anycubic-lan 的 PROTOCOL.md 写（S1、固件 2.7.2.7；没有抄它的代码），另有两个独立项目的写法一致。
#   这里定范围：热端 300 °C、热床 110 °C 封顶；打印中喷嘴不许低于 170 °C（料化不开，会堵）；
#   没有任务时只许关加热，不许从网页上把一台没人看着的打印机烧热。
SPEEDS = {"1": "Silent", "2": "Standard", "3": "Sport"}
HEATERS = {"nozzle": ("Nozzle", 0, "target_nozzle_temp", 170, 300), "bed": ("Bed", 1, "target_hotbed_temp", 0, 110)}
FANS = {"part": "fan_speed_pct", "aux": "aux_fan_speed_pct"}


def working(printer):
    return printer._state.project is not None and printer.status.state in (JobState.PRINTING, JobState.PREPARING, JobState.PAUSED)


def calibrating(printer):
    state = printer._state  # 步骤名有时只写在任务的 state 里，上游没把它记进 sub_state
    return bool(printer.status.busy_with) or state.sub_state in JOB_STEPS or (state.project or {}).get("state") in JOB_STEPS


def whole(value, low, high, what):
    if type(value) is not int or not low <= value <= high:
        raise ControlRefused(f"{what} must be a whole number from {low} to {high}.")
    return value


def order(printer, action, args):
    """页面上的一次操作 → 打印机的报文（类型、动作、内容）。不合适的当场拒绝。"""
    if action == "light":
        on = args.get("on") is True
        return "light", "control", {"type": anycubic.LIGHT_TYPE, "status": int(on), "brightness": 100 if on else 0}
    if calibrating(printer):
        raise ControlRefused("The printer is calibrating or busy. Wait until it's done.")
    if action == "speed":
        if not working(printer):
            raise ControlRefused("Nothing is printing.")
        mode = whole(args.get("level"), 1, 3, "The speed")
        return "print", "update", {"taskid": printer._state.task_id or "-1", "settings": {"print_speed_mode": mode}}
    if action == "temp" and args.get("heater") in HEATERS:
        name, number, key, low, high = HEATERS[args["heater"]]
        target = whole(args.get("target"), 0, high, f"{name} temperature")
        if working(printer) and target < low:
            raise ControlRefused(f"{name} temperature can't go below {low} °C while a print is running.")
        if target and not working(printer):
            raise ControlRefused("Nothing is printing: from here you can only turn the heating off (0).")
        # 另一个加热器照填它现在的目标：协议说 type 之外的那个数不起作用，万一起作用，也不会把热床关掉。
        # 刚重连上、第一份温度还没到时目标是未知，不是 0：这时不收，免得把正在打的那一台关掉加热
        now = {k: parse._int(printer._state.temp.get(k)) for _, _, k, _, _ in HEATERS.values()}
        if None in now.values():
            raise ControlRefused("The printer hasn't reported its temperatures yet. Try again in a few seconds.")
        return "tempature", "set", {"type": number, **now, key: target}
    if action == "fan" and args.get("fan") in FANS:
        return "fan", "setSpeed", {FANS[args["fan"]]: whole(args.get("percent"), 0, 100, "The fan speed")}
    raise ControlRefused(f"unknown action {action!r}")


AGAIN_S = 3  # 平时 15 秒才问一次。刚改过就马上问；打印机可能还没换过来，隔几秒再问一次，两个页面才不会各说各的


def ask(self):
    with contextlib.suppress(ControlRefused):
        for kind in ("info", "tempature", "fan", "light"):
            self._publish_msg(kind, "query")


async def panel_do(self, action, args):
    message, error = order(self, action, args), self._state.error
    try:
        answered = await self._command(*message)
    except ControlRefused:
        self._state.error = error  # 拒绝了一次操作，不是打印机出了故障
        raise
    finally:
        ask(self)
        asyncio.get_running_loop().call_later(AGAIN_S, ask, self)
    return "Done." if answered else "Sent. The printer didn't answer; watch its status."


def panel_info(self):
    state, temps = self._state, {t.key: t for t in self.status.temps}
    light, mode = state.lights.get(anycubic.LIGHT_TYPE), (state.project or {}).get("print_speed_mode") or state.info.get("print_speed_mode")
    return {"family": "anycubic", "working": working(self), "calibrating": calibrating(self), "light": bool(light.get("status")) if light else None,
            "speed": parse._int(mode) if working(self) else None, "speeds": SPEEDS,  # 空闲时报的是上次的设置，不是现在的速度
            "heaters": [{"key": k, "label": name, "current": temps[k].current, "target": temps[k].target, "min": low, "max": high}
                        for k, (name, _, _, low, high) in HEATERS.items() if k in temps],
            "fans": [{"key": f.key, "label": f.label, "percent": f.percent} for f in self.status.fans if f.key in FANS],
            "slots": [], "start": False}


def add_panel():
    printer = anycubic.AnycubicPrinter
    assert not printer.can_panel and hasattr(printer, "_command") and hasattr(printer, "control_blocked"), \
        "upstream changed the Anycubic driver (it may have its own control panel now)"
    printer.can_panel, printer.panel_blocked = True, printer.control_blocked
    printer.panel_info, printer.panel_do = panel_info, panel_do


# ---------------------------------------------------------------- 4. 打印板没清
#   打印机不报板上有没有东西：局域网报文里没有这一项，也没有它自己 AI 检测的结果。摄像头画面也认不准（磨砂板反光）。
#   所以按任务记：一开打就记下来，结束时补上结果；页面在打印中不提示，停下来了才提示（打完的、中途停的都算）。
#   开打就记，是因为任务可能正好在本服务重启时结束，那样就收不到结束的消息。
PLATE = "loft_plate"  # 记在上游自己的设置表里，重启不丢


def noted(store, key):
    """我们记在上游设置表里的 {打印机编号: {…}}。不是这个样子的一律当没记过：/api/printers 每次都读它，健康检查又靠 /api/printers。"""
    said = store.get_app_setting(key)
    return {pid: one for pid, one in said.items() if isinstance(one, dict)} if isinstance(said, dict) else {}


def note_plate(mgr, pid, left=None):
    """记下（或划掉）一台打印机板上留着的东西，并马上告诉开着的页面。"""
    plates = noted(mgr.store, PLATE)
    if plates.pop(pid, None) is None and left is None:
        return
    mgr.store.set_app_setting(PLATE, {**plates, pid: left} if left else plates)
    mgr.broadcast_printers()


async def plate_taken(request):
    mgr, pid = request.app.state.mgr, request.path_params["pid"]
    if mgr.store.get(pid) is None:
        return JSONResponse({"detail": "no such printer"}, 404)
    note_plate(mgr, pid)
    return JSONResponse({"message": "Done."})


def add_plate():
    on_job_event, printer_view = manager.Manager.on_job_event, manager.Manager.printer_view

    def loft_job_event(self, ev):
        on_job_event(self, ev)
        try:
            note_plate(self, ev["printer_id"], {"job": ev.get("job"), "result": ev.get("result"), "since": time.time()})
        except Exception:  # noqa: BLE001 - 上游紧接着还要处理下一个任务的开始，不能因为没记成就丢掉
            log.exception("bed reminder: could not save")

    def loft_view(self, cfg, locs=None):
        return {**printer_view(self, cfg, locs), "plate": noted(self.store, PLATE).get(cfg.id)}

    manager.Manager.on_job_event, manager.Manager.printer_view = loft_job_event, loft_view
    ROUTES["POST /api/printers/{pid}/plate"] = plate_taken


# ---------------------------------------------------------------- 5. 任务结束时拍一张
#   打完（或中途停了）马上拍一张摄像头画面，按打印记录的编号存下来：「总览」的最近打印记录点开看得到，邮件也附上。
#   只有这一张原图：不另出校正成俯视的床面图。
SHOTS = pathlib.Path(os.environ.get("PRINTER_DASH_DATA", "/data")) / "loft-photos"
KEEP = 500  # 留最近这么多次的，每次一张，再早的删掉
SHOOTING = set()


class Letter(str):
    pictures = ()  # 上游排队发信只有标题与正文两样，照片挂在正文上跟着走


@contextlib.contextmanager
def logged(what):
    try:
        yield
    except Exception:  # noqa: BLE001 - 少一张图也要接着发信
        log.exception("%s failed", what)


def keep(job, pictures):
    SHOTS.mkdir(exist_ok=True)
    for name, data in pictures:
        (SHOTS / f"{job}{name}").write_bytes(data)
    # 按打印编号排，不按文件时间（文件时间靠不住）。以前每次还多存一张俯视图（N-top.jpg）：没有页面再用它，一并删掉
    plain = sorted((f for f in SHOTS.glob("[0-9]*.jpg") if f.stem.isdigit()), key=lambda f: int(f.stem))
    for old in [*SHOTS.glob("[0-9]*-top.jpg"), *plain[:-KEEP]]:
        old.unlink()


async def shoot(mgr, ev):
    """拍一张并存下来。返回 [(文件名后缀, JPEG)…] 与两行说明。要的是新的一帧，而且不能是花的。"""
    pid, pictures = ev["printer_id"], []
    last = getattr(getattr(mgr.drivers.get(pid), "_state", None), "loft_last", None) or {}
    said = f"Layer {last.get('curr_layer')}/{last.get('total_layers')}\n" if last.get("total_layers") else ""
    until = time.monotonic() + cameras.FRAME_TIMEOUT_S
    try:
        feed = mgr.cameras.feed(mgr.store.get(pid))
        feed.lease()
        while not pictures and (got := await feed.next_frame(feed.seq, until - time.monotonic())):
            pictures = [(".jpg", got[1])] if TAPS[pid].whole else []
    except Exception as e:  # noqa: BLE001 - 没有摄像头、连不上：信还是要发
        log.warning("no picture of %s: %s", pid, type(e).__name__)
    now = time.strftime("%Y-%m-%d %H:%M:%S %z")
    if not pictures:
        return [], said + f"No camera picture: the camera didn't answer ({now})"
    said += f"Camera picture taken {now}"
    with logged("saving the picture"):
        await asyncio.to_thread(keep, ev["job_id"], pictures)
    return pictures, said


async def photos(_request):
    return JSONResponse(sorted(f.name for f in SHOTS.glob("*.jpg")))


async def photo(request):
    name = request.path_params["name"]
    if not re.fullmatch(r"\d+\.jpg", name) or not (SHOTS / name).is_file():
        return JSONResponse({"detail": "no such picture"}, 404)
    return FileResponse(SHOTS / name, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


def add_photos():
    on_job_event, enqueue, send_now = manager.Manager.on_job_event, notify.Notifier._enqueue, notify.Notifier.send_now

    def spawn(work):
        task = asyncio.get_running_loop().create_task(work)
        SHOOTING.add(task)  # 没人拿着的 task 会被回收掉
        task.add_done_callback(SHOOTING.discard)
        return task

    def loft_job_event(self, ev):
        self.notifier.loft_shot = spawn(shoot(self, ev)) if ev["type"] == "job_ended" else None
        try:
            on_job_event(self, ev)  # 这里面会排队发信（loft_enqueue）
        finally:
            self.notifier.loft_shot = None  # 之后的提醒（离线、暂停…）不关这张照片的事

    def loft_enqueue(self, title, body, urls, event, pid):
        shot = getattr(self, "loft_shot", None)
        if shot is None:
            return enqueue(self, title, body, urls, event, pid)

        async def go():
            pictures, said = await shot
            letter = Letter(f"{body}\n\n{said}")
            letter.pictures = pictures
            enqueue(self, title, letter, urls, event, pid)
        spawn(go())

    async def loft_send(self, title, body, urls):
        if not getattr(body, "pictures", ()):
            return await send_now(self, title, body, urls)
        failed = [why for ok, why in await asyncio.gather(*(one(self, title, body, url) for url in urls)) if not ok]
        return not failed, failed[0] if failed else None

    async def one(self, title, body, url):  # 一个地址一封：有一个发不出去，不能让别的地址再收一遍
        def go():
            import apprise
            with tempfile.TemporaryDirectory() as tmp:
                files, stamp = [], time.strftime("%Y%m%d-%H%M%S")
                for name, data in body.pictures:
                    files.append(f"{tmp}/{stamp}{name}")
                    pathlib.Path(files[-1]).write_bytes(data)
                box = apprise.Apprise()
                box.add(url)
                return bool(box.notify(title=title, body=str(body), attach=files))
        begun = time.monotonic()
        try:
            if await asyncio.wait_for(asyncio.to_thread(go), notify.SEND_TIMEOUT_S):
                return True, None
        except Exception as e:  # noqa: BLE001
            log.warning("message with pictures failed: %s", type(e).__name__)
        if time.monotonic() - begun > notify.SEND_TIMEOUT_S / 3:  # Apprise 自己等 15 秒就算失败；信说不定已经送到了，再发一封就重了
            return False, "the service didn't answer in time"
        return await send_now(self, title, f"{body}\n(The pictures could not be attached.)", [url])

    manager.Manager.on_job_event = loft_job_event
    notify.Notifier._enqueue, notify.Notifier.send_now = loft_enqueue, loft_send
    ROUTES["/api/photos"], ROUTES["/api/photos/{name}"] = photos, photo


# ---------------------------------------------------------------- 6. 首页的小文件与自己的三个页面
USED = ("function thumbEl(p, big = false)", "function pillEl(st, p)", "function pillText(st, withStage = false, p = null)",
        "function renderAll()", "const esc =", "const state =", "f.dataset.app = a.key", "function openCamera(id)",
        "function startTile(id)", "function setCamFull(on)", "function camFullNow()", "var wall =", "async function openPanel(id)",
        "const ACTIVE =", "function fmtDur(s)", "function fmtTemp(t)", '$("#camImg")', "loops: new Map()",
        "const $ = (s, el = document) =>", "window.pfShell = {", "open(key, route)", 'class="pill" title="', 'closest("[data-camera]")', '$("#camDlg").dataset.for = ',
        'kind === "builtin"', "new Option(b.textContent, b.dataset.mode)", "root.dataset.theme = t",
        "async function api(method, url, body)", "function ringEl(", "function kv(rows)", '"Firmware", `${esc(st.firmware)}',
        "x.id === state.detailsId", "function morphChildren(oldParent, newParent)", "morphChildren(target, tpl.content)",
        'const es = new EventSource("/api/events");', "es.onmessage = (m) => {", "const ev = JSON.parse(m.data);")  # loft.js、loft-share.js 用到的上游名字
# ---------------------------------------------------------------- 7. 谁在用
#   认人、记活动、记归属都在 farm.py；这里只把它接到上游上：包在最外层，把「打印机编号 → 短名」「文件编号 → 文件名」
#   这两件要问上游或「打印」页的事交给它，并在打印机自己报出任务开始 / 结束时认领、结算「这一次是谁开的」。
def short(name):
    """打印机的短名：切片页的发送口令、API 里的 slug 都是这个写法（Left Kobra S1 → left-kobra-s1）。"""
    return re.sub(r"\W+", "-", (name or "").lower()).strip("-")


SYSTEM_KEY = pathlib.Path(os.environ.get("LOFT_SYSTEM_KEY", "/tmp/loft-system.key"))


def gate_key():
    """「打印」页的门钥匙。compose.yaml 里由 keys 那一步生成、放在只有几个容器读得到的盘上，用 LOFT_GATE_KEY_FILE 指过来；也可以直接给 LOFT_GATE_KEY。"""
    given, place = os.environ.get("LOFT_GATE_KEY", "").strip(), os.environ.get("LOFT_GATE_KEY_FILE", "")
    with contextlib.suppress(OSError):
        given = given or pathlib.Path(place or os.devnull).read_text(encoding="ascii").strip()
    return given


def system_key():
    """启动钥匙：本机来的请求拿得出它才算 system（compose.yaml 的 setup 那一步读这个文件）。每次启动换一把。"""
    key = secrets.token_hex(32)
    SYSTEM_KEY.unlink(missing_ok=True)
    with os.fdopen(os.open(SYSTEM_KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(key)
    return key


def real_peer():
    """请求是谁连来的，只认真正连上来的那一头。上游起 uvicorn 时没说，uvicorn 默认会相信本机发来的 X-Forwarded-For：
    那样站点里自己发给自己的请求只要带上这个头，就成了「外面来的」，认人那一层（farm.person）会去读它带的登录头。
    入口不是本机，它带的这个头本来就没人信，所以对正常的请求没有变化。"""
    import uvicorn
    run = uvicorn.run

    def loft_run(*args, **more):
        return run(*args, **{**more, "proxy_headers": False})
    uvicorn.run = loft_run


# 提醒能发到的几种服务：地址最前面的那一段 → 它在 Apprise 里的类名
SERVICES = {"mailto": "NotifyEmail", "mailtos": "NotifyEmail", "ntfy": "NotifyNtfy", "ntfys": "NotifyNtfy", "tgram": "NotifyTelegram", "discord": "NotifyDiscord", "pover": "NotifyPushover"}


def one_address(url):
    """这一条是不是「单独一个地址」。上游只看最前面的 scheme，而 Apprise 会把一条里用空白、逗号、分号隔开的几个地址
    拆开各发各的（2.4.0 实测：`mailto://…/x json://…` 上游的检查放过，发的时候是一封邮件加一个 webhook）。被拆出来的第二个
    地址必须自带 "://"，所以 "://" 只许出现一次。"""
    url = (url or "").strip()
    return notify.scheme_of(url) in SERVICES and url.count("://") == 1


def sends_to(url):
    """Apprise 真的会把这一条发到哪几种服务（类名）。不靠我们自己对它拆法的理解：让它拆，看拆出来的是什么。"""
    import apprise
    box = apprise.Apprise()
    box.add(url)
    return [type(service).__name__ for service in box]


def known_services():
    """提醒只许发到上面那几种服务，一条只许一个地址。上游还许填通用 webhook（json:// form:// 一类）：能打开本站的人就能指使站点带着任意的头
    往任意地址发请求，连站点自己和「打印」页也在内。留下的几种不行：Telegram、Discord、Pushover 的服务器是写死的；ntfy 可以填自己的服务器，
    但头和地址由不得人写，「打印」页那边没有门钥匙也进不去。存的时候按 one_address 拒绝；发的时候按 sends_to 再核一遍（以前存下的、
    或者别的路进来的），凡是 Apprise 会发到别处去的，整条不发。"""
    assert {*SERVICES, "json", "form"} <= set(notify.ALLOWED_SCHEMES), "upstream notify.ALLOWED_SCHEMES changed"
    notify.ALLOWED_SCHEMES = frozenset(SERVICES)
    check, send_now = notify.check_url, notify.Notifier.send_now

    def loft_check_url(url):
        why = check(url)
        return why if why or one_address(url) else "enter one address here, nothing after it"

    def known(url):
        try:
            return sends_to(url) == [SERVICES.get(notify.scheme_of(url.strip()))]
        except Exception:  # noqa: BLE001 - 读不出会发到哪里，就不发
            log.exception("notifications: could not tell where an address would send to")
            return False

    async def loft_send_now(self, title, body, urls):
        fine = [u for u in urls if await asyncio.to_thread(known, u)]
        if len(fine) != len(urls):
            log.warning("notifications: %d address(es) of a kind this site does not send to were skipped", len(urls) - len(fine))
        if not fine:
            return False, "this site doesn't send to an address of this kind"
        return await send_now(self, title, body, fine)
    notify.check_url, notify.Notifier.send_now = loft_check_url, loft_send_now


def add_farm():
    rules = farm.read_rules(os.environ)
    data = pathlib.Path(os.environ.get("PRINTER_DASH_DATA", "/data"))
    try:
        book = farm.open_book(data / "loft-farm.db")
        live = book.live()
    except Exception:  # noqa: BLE001 - 记账的库打不开（盘满、只读…）不能让整个站起不来：先记在临时盘上，重启就没了
        log.exception("activity: cannot use the book on the data disk; keeping it on the temporary disk until the next restart")
        book = farm.open_book(pathlib.Path(tempfile.gettempdir()) / "loft-farm.db")
        live = book.live()
    apps = {a.split("|")[0]: a.split("|")[-1] for a in os.environ.get("PF_APPS", "").split(";") if a.count("|") == 2}
    page, known, key = apps.get("print", "").rstrip("/"), {}, system_key()
    assert page.startswith("http"), "PF_APPS no longer names the print page"
    door = gate_key()  # 「打印」页的门钥匙
    if len(door) < 32:  # 没有它站点照常起来（看打印机、总览都不靠它），只是「打印」页一律拒绝
        log.error("LOFT_GATE_KEY is missing: the print page will refuse every request from this site")
        door = ""

    async def ask(what, **how):
        import httpx  # 上游自己的转发（shell.py）也用它
        if door:
            how["headers"] = {**how.get("headers", {}), farm.PASS_HEADER: door}
        async with httpx.AsyncClient(timeout=4) as http:
            got = await http.request(how.pop("method", "GET"), f"{page}/api/{what}", **how)
            got.raise_for_status()
            return got.json()

    async def listed(what, pick, ref):  # 「打印」页上的清单，一分钟问一次；要找的不在里面（刚送来的文件、刚加的打印机）就当场再问
        at, have = known.get(what, (-1e9, {}))
        if time.monotonic() - at > 60 or ref and ref not in have:
            have = pick(await ask(what))
            known[what] = time.monotonic(), have
        return have

    def layer(app):
        async def resolve(kind, ref):
            if kind == "pf":
                cfg = app.state.mgr.store.get(ref)
                return short(cfg.name) if cfg else None
            if kind == "print":  # 没点名就是它的第一台，和「打印」页自己的选法一样（上游 _choose）
                names = await listed("printers", lambda rows: {p["id"]: p["name"] for p in rows}, ref)
                return short(names.get(ref) if ref else next(iter(names.values()), None)) or None
            if kind == "file":
                return (await listed("history", lambda rows: {r["job"]: r.get("model") for r in rows if r.get("job")}, ref)).get(ref)
            return None

        async def tell(name):  # name 为空 = 刚才那一次没送成，把条子收回
            await ask("sender", **({"method": "POST", "headers": {"x-loft-user": name}} if name else {"method": "DELETE"}))

        # 8. 给程序用的 /api/v1/（api_v1.py）：门由它自己把（令牌），认人那一层在这组地址上不看登录头。在这里挂，是因为它记活动、
        #    记「谁开的」用的是上面打开的那本账；从它那里上传的文件「是谁送的」，留的也是 tell 这同一张条子。它自己去问「打印」页
        #    的那些请求不经过认人那一层，所以门钥匙也交给它一把。
        for methods, path, answer in api_v1.routes(globals(), tell=tell, door=door):
            app.router.add_route(path, answer, methods=methods)
        app.add_middleware(farm.Gate, book=book, resolve=resolve, tell=tell, key=key, door=door, api_host=os.environ.get("LOFT_API_HOST", ""),
                           manage=os.environ.get("LOFT_ACCESS_URL", ""), rules=rules)
    LAYERS.append(layer)

    passed, shown = manager.Manager.on_job_event, manager.Manager.printer_view

    def farm_job_event(self, ev):
        try:
            pid = ev["printer_id"]
            if ev.get("type") == "job_started":
                live[pid] = book.started(pid, short(ev.get("printer")))
            elif ev.get("type") == "job_ended":
                live.pop(pid, None)
                book.ended(pid, ev.get("job_id"))
        except Exception:  # noqa: BLE001 - 记不上人名不能耽误上游处理这个任务
            log.exception("could not note who started this print")
        passed(self, ev)

    def farm_view(self, cfg, locs=None):
        return {**shown(self, cfg, locs), "by": live.get(cfg.id)}

    manager.Manager.on_job_event, manager.Manager.printer_view = farm_job_event, farm_view


# ---------------------------------------------------------------- 9. 原厂，还是原厂 + Rinkhals
#   Rinkhals 是装在原厂固件上面的一层：打印机照旧收局域网协议（本站只用它），另外在 7125 开了 Moonraker、在 80 开了 Mainsail。
#   这里只向 Moonraker 问两句话（GET，只读）。问得越少越好：已知它忙起来会干扰正在打的任务。所以启动时问一遍，之后约 5 分钟一遍；
#   一台一台、一句一句问，3 秒没答完就算了，不开 websocket。
#   连接被拒 = 没有装；答了，而且配置文件叫 rinkhals_… = 装了；别的（没等到、连不上、答得不对）= 不知道，沿用上一次知道的，不改口。
#   记的时候连地址一起记：打印机换了地址，原来那句话说的就是别的机器了，当作还不知道，等下一遍问到再写。
MOONRAKER, ASK_S, ROUND_S, MOST = 7125, 3, 300, 1 << 20
LAYER = "loft_layer"  # 打印机编号 → {layer: stock / rinkhals, host: 问的是哪个地址}，记在上游自己的设置表里，重启不丢
TROUBLE = ("startup", "shutdown", "error", "disconnected")  # 打印控制程序（Klippy）没就绪时报的状态。报了别的一律写成 other：页面上不出现它自己的字
KLIPPY = {}  # 打印机编号 → 上面的一种。只算最近一次问到的；就绪、没问到都是 None


async def moonraker(host, path):
    """问一句，返回答案里的 result。ASK_S 是从连接到读完一共的时间。答了、但不是要的样子：ValueError。"""
    async def ask():
        reader, writer = await asyncio.open_connection(host, MOONRAKER)
        try:
            writer.write(f"GET {path} HTTP/1.0\r\nHost: {host}:{MOONRAKER}\r\nAccept: application/json\r\nConnection: close\r\n\r\n".encode())
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            size = re.search(r"(?im)^content-length: *(\d+)\s*$", head)
            if not re.match(r"HTTP/1\.\d 200\b", head) or not size or int(size[1]) > MOST:
                raise ValueError("not an answer we can use")
            return json.loads(await reader.readexactly(int(size[1])))["result"]
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, LookupError, TypeError) as e:
            raise ValueError("not an answer we can use") from e
        finally:
            writer.close()
    said = await asyncio.wait_for(ask(), ASK_S)
    if not isinstance(said, dict):
        raise ValueError("not an answer we can use")
    return said


def layer_of(store, cfg):
    """这台是哪一种：stock / rinkhals；没问到过、换过地址、记的东西认不出来，都是 None。"""
    one = noted(store, LAYER).get(cfg.id, {})
    return one["layer"] if one.get("host") == cfg.host and one.get("layer") in ("stock", "rinkhals") else None


async def look(mgr, cfg):
    """问一台，记下是哪一种。没有变化就不写、也不惊动开着的页面。"""
    was = now = layer_of(mgr.store, cfg)
    klippy = None
    try:
        with contextlib.suppress(ValueError):  # 打印控制程序没起来时，Moonraker 在这一句上报错；下面那一句照样能问
            if str((await moonraker(cfg.host, "/printer/info")).get("config_file")).startswith("rinkhals_"):
                now = "rinkhals"
        if now == "rinkhals":
            with contextlib.suppress(OSError, ValueError, asyncio.TimeoutError):
                klippy = (await moonraker(cfg.host, "/server/info")).get("klippy_state")
    except ConnectionRefusedError:
        now = "stock"
    except (OSError, asyncio.TimeoutError):
        pass
    klippy = None if klippy == "ready" or not isinstance(klippy, str) else klippy if klippy in TROUBLE else "other"
    if (now, klippy) == (was, KLIPPY.get(cfg.id)):
        return
    KLIPPY[cfg.id] = klippy
    if now != was:
        log.info("firmware of %s: %s", cfg.id, now)
        mgr.store.set_app_setting(LAYER, {**noted(mgr.store, LAYER), cfg.id: {"layer": now, "host": cfg.host}})
    mgr.broadcast_printers()


async def console(request):
    """去打印机自己那一页（Mainsail）的地址：只给管理员，而且只有装了 Rinkhals 的才有。/api/printers 是发给每一个人的，所以不放在那里面。"""
    who, mgr, pid = request.scope.get("loft.person"), request.app.state.mgr, request.path_params["pid"]
    if not who or not who.admin:
        return JSONResponse({"detail": "Only administrators can see this."}, 403)
    cfg = mgr.store.get(pid)
    if cfg is None or layer_of(mgr.store, cfg) != "rinkhals":
        return JSONResponse({"detail": "This printer has no page of its own."}, 404)
    return JSONResponse({"url": f"http://{cfg.host}/"}, headers={"Cache-Control": "no-store"})


def add_layer():
    assert hasattr(manager.PrinterStore, "list"), "upstream changed how its printers are listed"
    start, printer_view = manager.Manager.start, manager.Manager.printer_view

    async def watch(mgr):
        while True:
            with logged("asking the printers' Moonraker"):
                printers = mgr.store.list()
                for cfg in printers:
                    with logged("asking a printer's Moonraker"):  # 一台出了怪事，别的照问
                        await look(mgr, cfg)
                with logged("copying the spool colours to the slicer"):
                    await copy_inks(mgr, printers)
            await asyncio.sleep(ROUND_S)

    async def loft_start(self, *args, **kw):
        await start(self, *args, **kw)
        self.loft_watch = asyncio.get_running_loop().create_task(watch(self))  # 要有人拿着，不然会被回收掉

    def loft_view(self, cfg, locs=None):
        layer = layer_of(self.store, cfg)
        return {**printer_view(self, cfg, locs), "layer": layer, "klippy": KLIPPY.get(cfg.id) if layer == "rinkhals" else None}

    manager.Manager.start, manager.Manager.printer_view = loft_start, loft_view
    ROUTES["/api/printers/{pid}/console"] = console


# ---------------------------------------------------------------- 10. 另外装的摄像头
#   打印机自己的画面照旧。这一个多半是树莓派之类接着 USB 摄像头、发 MJPEG 的（.env 里的 SECOND_CAMERAS）。
#   取流用上游现成的：一路源不管几个人看只开一次，最后一个人走了 10 秒后关掉，断了自己重连。给它单独一个编号，和机内那一路互不相干。
#   发给浏览器的是一张张 JPEG（loft-cam.js 的那条退路），约一秒一张。源地址只留在服务端：页面数据里只有名字，取不到画面时也不说原因，
#   因为上游记的原因里可能带着地址。结束时的照片、邮件、挂墙屏都不用它。
#   有人开打之前靠画面看板上空不空，所以旧的画面不能当成现在的：每张都记着什么时候到的，页面按这个写已经停了多久。
#   上游关流只是打个招呼，那条线程要等手上这一口读完才走，走之前还会再交一张；这一张要是留着，下一个来看的人先看到的就是它。
#   所以流停过就换一份新的 Feed（second_jpg），旧线程交的落在旧的那份里，没有人看；它没走之前，新的也不去连源（Side）。
SECOND = {}  # 打印机的短名（left-kobra-s1）或编号 → 交给上游取流的那份配置（name 是给人看的名字）
FIRST_S = 1  # 头一张最多等这么久就回话；还没有的，浏览器过一会儿再来问
NOT_YET = "camera did not send a picture yet"  # 上游 camera.jpg 的原话；loft-cam.js 照这一句认「再等等」
TURN = collections.defaultdict(threading.Lock)  # 每个源一把锁：同一时刻只有一条线程连着它


def second_camera(pid, label, url):
    return cameras.PrinterConfig(id=f"{pid}/second", name=label, driver="loft.second", host="", settings={"camera_url": url})


def second_of(cfg):
    """配给这台打印机的另一个摄像头。按编号找，再按短名找：编号是站点起的，写配置的人手上只有名字。"""
    return cfg and (SECOND.get(cfg.id) or SECOND.get(short(getattr(cfg, "name", ""))))


class Shot(bytes):
    came = None  # 这一张是什么时候开始收的（time.monotonic）。上游只存画面，时间就跟着画面走


class Stay(urllib.request.BaseHandler):
    """源说「去别处取」：不去。配的是哪个地址就只连哪个，不能被它带着去连别的东西。"""
    handler_order = 400  # 排在 urllib 自己跟着跳转的那一个（500）前面

    def http_error_302(self, req, fp, code, _msg, headers):
        raise urllib.error.HTTPError(req.full_url, code, "it points to another address; not followed", headers, fp)
    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


class Side(cameras.MjpegUrl):
    """上游的 MjpegUrl，改三处：上一条线程走了才连；不跟跳转；到多少读多少（上游攒够 64 KB 才拆一次，慢的源会晚好几秒）。"""
    def __init__(self, cfg, url):
        super().__init__(cfg, url)
        self.turn = TURN[cfg.id]

    def run(self, emit, stop):
        began = None

        def read(size):
            nonlocal began
            data = r.read1(size)
            began = began or time.monotonic()  # 从头一口算起，不从收齐算起：源慢的时候，一张要收好几秒
            return data

        def arrived(picture):
            nonlocal began
            shot = Shot(picture)
            shot.came, began = began or time.monotonic(), None
            emit(shot)
        with self.turn:
            if stop.is_set():  # 等的时候看的人已经走了
                return
            opener, url = cameras._opener_for(self.url)
            opener.add_handler(Stay())
            with opener.open(url, timeout=10) as r:
                cameras._read_mjpeg(types.SimpleNamespace(read=read), arrived, stop)


def usable(url):
    """能不能原样交给 urllib。口令里的 / ? 没有写成 %2F %3F 的，端口那一段读不成数字：这种也不收，不然半截口令会进上游的日志。"""
    with contextlib.suppress(ValueError):
        parts = urllib.parse.urlsplit(url)
        return bool(re.fullmatch(r"https?://[!-\"$-~]+", url) and parts.hostname and (parts.port is None or parts.port))
    return False


def second_cameras(text):
    """读 LOFT_SECOND_CAMERAS：{"<打印机的短名或编号>": {"label": "…", "url": "http://…"}}。写错的那一条不算，别的照用；整段读不懂就一个也没有：
    少一个画面，不能让整个站起不来。日志里只说错在哪一台，不写地址。"""
    try:
        given = json.loads(text) if text.strip() else {}
        pairs = [(pid, str(one["label"]).strip(), str(one["url"]).strip()) if isinstance(one, dict) and {"label", "url"} <= set(one) else (pid, "", "")
                 for pid, one in given.items()]
    except (ValueError, AttributeError):
        log.error("LOFT_SECOND_CAMERAS cannot be read: no second cameras")
        return {}
    for pid in [pid for pid, label, url in pairs if not label or not usable(url)]:
        log.error("LOFT_SECOND_CAMERAS: the entry for %s needs a label and an http(s) url; skipped", pid)
        pairs = [pair for pair in pairs if pair[0] != pid]
    return {pid: second_camera(pid, label, url) for pid, label, url in pairs}


async def second_jpg(request):
    """比 after 新的一张；没有更新的给 204。约定和上游的 camera.jpg 一样，多两条：源断了就说没有画面，不拿断之前的那一张充数
    （上游在下一张到的时候才清掉 error）；每张都写明已经到了几秒（X-Frame-Age）。"""
    mgr, pid, after = request.app.state.mgr, request.path_params["pid"], request.query_params.get("after") or "0"
    side = second_of(mgr.store.get(pid))
    if side is None or not re.fullmatch(r"\d{1,12}", after):
        return JSONResponse({"detail": "no such camera"}, 404)
    feed = mgr.cameras.feed(side)
    if not feed.running:  # 停过：换一份新的，旧线程走之前交的那一张就到不了这里（见本节开头）
        mgr.cameras.forget(feed.cfg.id)
        feed = mgr.cameras.feed(side)
    after = int(after) if int(after) <= feed.seq else 0  # 流重开过，编号会从头算：不拿旧编号干等
    feed.add_viewer()
    try:
        got = await feed.next_frame(after, 0 if feed.seq else FIRST_S)
    finally:
        feed.remove_viewer()
    if feed.error or not feed.seq:
        return JSONResponse({"detail": "" if feed.error else NOT_YET}, 503)
    if got is None:
        return Response(b"", 204, {"Cache-Control": "no-store"})
    came = getattr(got[1], "came", None)  # 万一没有：不写，页面就不说这一张是现在的
    age = {} if came is None else {"X-Frame-Age": f"{time.monotonic() - came:.1f}"}
    return Response(bytes(got[1]), 200, {"Cache-Control": "no-store", "X-Frame-Seq": str(got[0]), **age}, "image/jpeg")


def reads_alike():
    """上游拆地址、拆画面的那两个函数还是不是原来的用法：拿一小段假的流走一遍。"""
    got, stream = [], io.BytesIO(b"--x\r\n\r\n\xff\xd8.\xff\xd9\r\n")
    opener, url = cameras._opener_for("http://u:p@x/a")
    with contextlib.suppress(ConnectionError):  # 读到头了，上游就这样报
        cameras._read_mjpeg(types.SimpleNamespace(read=stream.read), got.append, threading.Event())
    return hasattr(opener, "add_handler") and url == "http://x/a" and got == [b"\xff\xd8.\xff\xd9"]


def add_second():
    source_for = cameras.source_for
    assert all(hasattr(cameras, n) for n in ("_opener_for", "_read_mjpeg")) and reads_alike() \
        and all(hasattr(cameras.Cameras, n) for n in ("feed", "forget")) \
        and all(hasattr(cameras.Feed, n) for n in ("running", "add_viewer", "remove_viewer", "next_frame")) \
        and "source_for" in cameras.Feed.ensure_running.__code__.co_names, "upstream changed how it takes an external camera"
    cameras.source_for = lambda cfg: Side(cfg, cfg.settings["camera_url"]) if cfg.driver == "loft.second" else source_for(cfg)
    SECOND.update(second_cameras(os.environ.get("LOFT_SECOND_CAMERAS", "")))
    printer_view = manager.Manager.printer_view

    def loft_view(self, cfg, locs=None):
        return {**printer_view(self, cfg, locs), "second": side.name if (side := second_of(cfg)) else None}

    manager.Manager.printer_view = loft_view
    ROUTES["/api/printers/{pid}/second.jpg"] = second_jpg


# ---------------------------------------------------------------- 11. 用时
#   打印机要到真正开始打才把「已用时间」归零；之前（下载、加热、调平的几分钟）报的还是上一个任务的。
#   上游拿它倒推开始时刻、又当作已经打了的时间，记录会因此多出几个小时。
#   这里只加一条常识：一个任务不会早于「最后一次看到打印机没在打它」的时候开始，用时也不会比开始到现在还长。
#   没看到过的（本站在打印途中才启动）照旧听打印机的。
def add_durations():
    kept = history.History
    assert [f.__code__.co_varnames[1:f.__code__.co_argcount] for f in (kept.observe, kept._start, kept._close)] == \
        [("cfg", "st"), ("cfg", "key", "sig", "job", "now"), ("cfg", "cur", "result", "printer_elapsed")], "upstream changed how it keeps the print history"
    observe, start, close = kept.observe, kept._start, kept._close

    def loft_observe(self, cfg, st):
        events = observe(self, cfg, st)
        name, active = (st.job.file_name or st.job.name or "").strip(), st.state in history.ACTIVE
        if st.connection == history.ConnState.ONLINE and st.state != JobState.UNKNOWN and (name or not active):  # 在打、却还没报是哪一份：说明不了什么
            vars(self).setdefault("loft_without", {})[cfg.id] = (name if active else "", history._now())  # 当时在打哪一份（没在打是空的）、什么时候
        return events

    def loft_start(self, cfg, key, sig, job, now):
        name, at = vars(self).get("loft_without", {}).get(cfg.id, (sig, now))
        if name != sig and job.elapsed_s:
            job = copy.copy(job)  # 状态页也在用这一份，不改它
            job.elapsed_s = min(job.elapsed_s, max(int((now - at).total_seconds()), 0))
        return start(self, cfg, key, sig, job, now)

    def loft_close(self, cfg, cur, result, printer_elapsed):
        if printer_elapsed:  # 还没开始打就取消的：打印机报的也是上一个任务的
            with self.lock:
                began = self.db.execute("SELECT started_at FROM jobs WHERE id = ?", (cur.row_id,)).fetchone()[0]
            printer_elapsed = min(printer_elapsed, (history._now() - datetime.datetime.fromisoformat(began)).total_seconds())
        return close(self, cfg, cur, result, printer_elapsed)

    kept.observe, kept._start, kept._close = loft_observe, loft_start, loft_close


HOME = ("loft.css", "loft-cam.js", "loft.js")
FIRST = ("loft-share.js",)  # 要排在上游的 app.js 前面：它一起来就开一路状态更新，那一路也归这里管
WORDS = ("loft-zh.js", "loft-words.js")  # 中文界面：词表，和用它的那一小段。排在首页最前面，网页一边收一边就换好
OWN = ("loft-pages.css", "loft-shape.js", "loft-pages.js", "loft-slicer.css")
WALL = os.environ.get("LOFT_WALL_ORIGIN", "").strip().rstrip("/")  # 别的站（墙上屏幕的轮播页）要把「总览」嵌在自己里面，把它的地址写在这里；空的 = 谁也不许嵌
if WALL and not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:\d+)?", WALL):
    raise SystemExit("WALL_ORIGIN must look like https://wall.example.org: no path, one address")
# loft.css、loft.js、loft-pages.js 点到的名字里，不去上游找的（loft 开头的不用列）：我们自己加的画面 canvas；loft-pages.js 给自己两页的根元素挂的
# wall、framed（上游首页也有个类叫 wall，是它的摄像头墙，同名而已）；PF_APPS 里的页名；下拉框里的 floor（上游照 data-mode 写成的，那两样都核了）
OURS = {"canvas", ".wall", ".framed", '[data-app="slicer"]', '[value="floor"]'}


# names、missing 两个函数和 print_page.py 里的一字不差（两个容器，各读各的）
def names(css):
    """一份样式表点到的名字：选择器里的标签、.类、#编号、[属性]，和 --变量；再加其中由它自己写值的变量。loft 开头的是我们自己的，不算。"""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    heads = " ".join(h for h in re.findall(r"([^{};]+)\{", css) if not h.strip().startswith("@"))
    tags = re.sub(r"\[[^\]]*\]|:lang\([^)]*\)|::?[\w-]+|[.#][\w-]+", " ", heads)
    found = re.findall(r"\[[^\]]*\]|[.#][A-Za-z][\w-]*", heads) + re.findall(r"[a-z][\w-]*", tags) + re.findall(r"(?<![\w-])--[\w-]+", css)
    return {n for n in found if not re.match(r"\W*(data-)?loft\b", n)}, set(re.findall(r"(?<![\w-])(--[\w-]+)\s*:", css))


def missing(css, page, styles, own):
    """css 点到的名字里，上游已经没有的。page 是上游的 html 和 js，styles 是上游的样式表，own 是我们自己加的、不用找的。
    比的是整个名字，而且要在它该在的位置上（class="…"、id="…"）：modeSegment 不算 modeSeg，别处碰巧有这个词也不算。"""
    wanted, sets = names(css)

    def there(n):
        word = rf"(?<![\w-]){re.escape(n.lstrip('.#'))}(?![\w-])"
        if n[0] == ".":
            return re.search(rf"""class=("[^"]*?{word}|'[^']*?{word})|className\s*\+?=[^;\n]*?{word}|classList\.\w+\([^)]*?{word}""", page)
        if n[0] == "#":
            return re.search(rf"""(?<![\w-])id\s*=\s*["'`]{word}["'`]""", page)
        if n[0] == "-":  # 变量：我们改写的，上游要还在读它；我们只读的，上游要还在定义它
            return re.search(rf"var\({word}" if n in sets else rf"{word}\s*:", styles + page)
        if n[0] != "[":
            return re.search(rf"""<{word}|\(["'`]{word}["'`]""", page)
        key, value = re.match(r"""\[([\w-]+)[*~|^$]?=?["']?([^"'\]]*)""", n).groups()
        written = re.findall(rf"""(?<![\[\w-]){key}=["']([\w.-]+)["']""", page)
        if value in written:
            return True
        script = "dataset." + re.sub(r"-(\w)", lambda m: m[1].upper(), key.removeprefix("data-"))  # 由脚本写的：dataset.state = …
        if value in ("", "true", "false"):
            return re.search(rf"(?<![\w-]){key}(?![\w-])|{script}\b", page)
        return not written and re.search(rf"{script}\s*=[^=]", page) and re.search(rf"""["'`]{re.escape(value)}["'`]""", page)

    return sorted(n for n in wanted - set(own) if not there(n))


def add_page_files():
    target = pathlib.Path(tempfile.gettempdir()) / "static"
    ver = hashlib.sha256(b"".join((HERE / n).read_bytes() for n in ("pages.html", *HOME, *FIRST, *WORDS, *OWN))).hexdigest()[:10]
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(web.STATIC, target)
    for n in HOME + FIRST + WORDS + OWN:
        shutil.copy(HERE / n, target / n)
    index = target / "index.html"
    page = index.read_text(encoding="utf-8")
    code = "".join(p.read_text(encoding="utf-8") for p in web.STATIC.glob("*.js"))
    gone = [u for u in USED if u not in code]
    # 自己的三个页面和首页同一套样子：pf-ui.css 是上游给各个页面公用的，整份用；它底下垫着 theme.css 的变量（圆角、字体…），
    # 那一份只摘变量，不然连 .top、.card 这些类名也会一起管过来
    colors = "\n".join(re.findall(r"^@font-face \{[^}]*\}|^:root[^{]*\{[^}]*\}|^@media \(prefers-color-scheme: dark\) \{ :root[^{]*\{[^}]*\}[^{}]*\}",
                                  (web.STATIC / "theme.css").read_text(encoding="utf-8"), re.M))
    (target / "loft-theme.css").write_text(colors, encoding="utf-8")
    shared = (web.STATIC / "pf-ui.css").read_text(encoding="utf-8")
    gone += [c for c in set(re.findall(r"var\((--[\w-]+)\)", (HERE / "loft-pages.css").read_text(encoding="utf-8"))) if f"{c}:" not in colors + shared]
    gone += [look for look in ('[data-look="b"] {', '[data-look="b"][data-theme="dark"] {') if look not in shared or 'data-look="b"' not in page]
    # 首页：loft.css 点到的名字，加上 loft.js 里拿来找元素的选择器（在切片页里找的那几个不算，tests/test_pages.py 核）。都从这两个文件里读出来，page、code 是上游的原文
    text = {n: (HERE / n).read_text(encoding="utf-8") for n in ("pages.html", *HOME, *OWN)}
    picked = [a or b for _, a, b in re.findall(r"""(?:(?<![\w.])\$|document\.querySelector(?:All)?)\((["'`])(.+?)\1\)|(?:tile|card)\([\w.]+, "(.+?)"\)""", text["loft.js"])]
    picked = "".join(re.sub(r"\$\{[^}]*\}", "", p) + " {}\n" for p in picked)
    styles = "\n".join(p.read_text(encoding="utf-8") for p in web.STATIC.glob("*.css"))
    gone += missing(text["loft.css"] + picked, page + code, styles, OURS)
    # loft.js 给自己的元素用的上游类（「已取走」是 btn，卡片上的画面是 thumb）：样子由上游的样式表给
    dressed = {c for cls in re.findall(r'class="([^"$]*)', text["loft.js"]) for c in cls.split() if not c.startswith("loft-")}
    gone += sorted(f".{c} (css)" for c in dressed if not re.search(rf"\.{c}(?![\w-])", styles))
    # 自己的两个页面：挂在根元素上的上游类名，和 pf-ui.css 里这边不再另写的两条规则（顶栏下面那一行、键盘焦点框）。光有名字不够，规则要还是那样写的
    rules = re.findall(r"^(:root[^{}]*?)\s*\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", shared, flags=re.S), re.M)
    gone += [f".{c}" for c in sorted(set(re.findall(r'root\.classList\.toggle\("([\w-]+)"', text["loft-pages.js"])))
             if f".{c}" not in OURS and not re.search(rf"\.{c}(?![\w-])", shared)]
    if not any(re.search(r"\.in-shell(?![\w-]).* \.top(:not\(\[hidden\]\))?$", head) and all(re.search(rf"(?<![\w-]){p}:", body) for p in ("background", "border", "padding"))
               for head, body in rules):
        gone.append("pf-ui.css: .in-shell .top { background, border, padding }")
    if not any(head.endswith(" :focus-visible") and re.search(r"(?<![\w-])outline:\s*2px solid\b", body) for head, body in rules):
        gone.append("pf-ui.css: :focus-visible { outline: 2px solid }")
    # 我们的文件从 /static/ 取的上游文件；最后那个字体是「打印」页的 print-wide.css 用的
    files = {f for t in text.values() for f in re.findall(r"/static/([\w./-]+)", t)} - {*HOME, *FIRST, *OWN, "loft-theme.css"} | {"fonts/inter-tight-latin-wght-normal.woff2"}
    gone += sorted(f"/static/{f}" for f in files if not (web.STATIC / f).is_file())
    assert not gone, f"upstream changed what our page files build on: {gone}"
    for anchor, extra in (("</head>", f'<link rel="stylesheet" href="/static/loft.css?v={ver}">\n' + "".join(f'<script src="/static/{n}?v={ver}" data-for="floor"></script>\n' for n in FIRST + WORDS)),
                          ("</body>", "".join(f'<script src="/static/{n}?v={ver}"></script>\n' for n in HOME[1:]))):
        assert page.count(anchor) == 1, f"upstream changed index.html: {anchor}"
        page = page.replace(anchor, extra + anchor)
    index.write_text(page, encoding="utf-8")
    web.STATIC = target
    plain = web.RevalidatedStatic
    web.RevalidatedStatic = lambda **kw: GZipMiddleware(plain(**kw), minimum_size=1000)

    ours = (HERE / "pages.html").read_text(encoding="utf-8").replace("{ver}", ver)

    async def loft_page(request):
        name, rest = request.path_params["page"], request.path_params["rest"]
        if name not in ("overview", "control", "people") or rest not in ("", "api/version"):
            return JSONResponse({"detail": "not found"}, 404)
        if rest:  # 上游的标签栏拿它判断页面有没有更新；挂墙屏上的那一页拿它决定要不要重新载入
            return JSONResponse({"version": f"1-{ver}"})
        frames = "'self'" + (f" {WALL}" if WALL and name == "overview" else "")  # 能操作打印机的、写着人名的那两页，别的站一律不许嵌
        return HTMLResponse(ours.replace("{page}", name), headers={
            "Cache-Control": "no-cache", "X-Frame-Options": "SAMEORIGIN",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                                       f"object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors {frames}"})
    ROUTES["/loft/{page}/{rest:path}"] = loft_page


def add_down_page():
    """「切片」「打印」没在运行时，上游现做一页英文说明：也带上词表，中文界面里就是中文"""
    made, tags = shell._page, "".join(f'<script src="/static/{n}" data-for="floor"></script>' for n in WORDS).encode()

    def loft_down(status, title, text):
        status, heads, body = made(status, title, text)
        body = body.replace(b"<title>", tags + b"<title>", 1)
        return status, [(k, str(len(body)).encode() if k == b"content-length" else v) for k, v in heads], body
    shell._page = loft_down


# ---------------------------------------------------------------- 12. 「切片」页料槽的颜色
#   「切片」页（PancakeSlicer）不看料盒，只看它自己存的那份设置。那里没写颜色，它就画成橙色（#F2754E，「不知道颜色」时的占位色），
#   切出来的文件里记的也是橙色。所以每一轮（ROUND_S）把料盒报的颜色抄过去，只改 slots[].colour 这一项，按打印机的名字和槽的先后对。
#   那份设置里还有人在页面上改的别的东西，不能碰坏：
#     · 整份读来、只换颜色、整份写回，带着读到的版本号。从读到写之间有人存过，它回 409：这一次作罢，下一轮重新读。
#     · 槽里还没有颜色，或者料盒里换了颜色，才写。有人在「切片」页上自己挑过颜色，换料之前都留着。
#     · 料盒读不到、那个槽空着或没报颜色：不动，留着上次的。
#   它在哪、只答哪个名字（Host 不对回 421），都照这个容器的环境变量：PF_APPS 里的「切片」、PRINTER_DASH_ALLOWED_HOSTS。没有「切片」页就什么也不做。
INKS = "loft_inks"  # 打印机编号 → {inks: 每个槽上次看到的颜色}，记在上游自己的设置表里，重启不丢


def slicer_at():
    return next((a.split("|")[2].rstrip("/") for a in os.environ.get("PF_APPS", "").split(";") if a.startswith("slicer|")), "")


def slicer(document=None):
    """「切片」页存的那份设置：不给就是读，给了就是写回去。"""
    host = os.environ.get("PRINTER_DASH_ALLOWED_HOSTS", "").split(",")[0].strip() or "localhost"
    body = document and json.dumps({"operationId": f"loft-inks-{uuid.uuid4()}", "expectedRevision": document["revision"], "document": document}).encode()
    req = urllib.request.Request(f"{slicer_at()}/slicer/api/library", body, {"Host": host, "Content-Type": "application/json"}, method="PUT" if body else "GET")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())["document"]


def inks_in(st):
    """料盒里每个槽报的颜色，按先后；空的、没报的是 None。"""
    return [s.color_hex or None if s.present else None for unit in (st.filament if st else []) for s in unit.slots]


async def copy_inks(mgr, printers):
    now = {cfg.name: (cfg.id, inks) for cfg in printers if any(inks := inks_in(mgr.status.get(cfg.id)))}
    if not now or not slicer_at():
        return
    have, was, seen = await asyncio.to_thread(slicer), noted(mgr.store, INKS), {}
    new = copy.deepcopy(have)
    for printer in new["printers"]:
        if printer["name"] not in now or printer.get("archived"):
            continue
        pid, inks = now[printer["name"]]
        last = was.get(pid, {}).get("inks")
        last = [*(last if isinstance(last, list) else []), *[None] * len(inks)][:len(inks)]
        for slot, ink, old in zip(printer["slots"], inks, last):
            if ink and (not slot.get("colour") or old not in (None, ink)):
                slot["colour"] = ink
        seen[pid] = {"inks": [ink or old for ink, old in zip(inks, last)]}
    if new != have:
        try:
            await asyncio.to_thread(slicer, new)
        except urllib.error.HTTPError as e:
            if e.code != 409:
                raise
            return  # 有人刚存过：没写成，也不记「看到过」，下一轮重来
        log.info("spool colours copied to the slicer")
    if {**was, **seen} != was:
        mgr.store.set_app_setting(INKS, {**was, **seen})


if __name__ == "__main__":
    fix_camera()
    add_calibrating()
    plain_reasons()
    add_panel()
    add_plate()
    add_photos()
    known_services()  # 在 add_photos 之后：带照片的那条发信路也要先过这一道
    add_page_files()
    add_down_page()
    add_farm()
    add_layer()
    add_second()
    add_durations()
    add_routes()
    real_peer()
    runpy.run_module("app", run_name="__main__")
