#!/usr/bin/env python3
"""网站 API v1（layer/api_v1.py）的行为。离线跑：python3 tests/test_api_v1.py

这组地址不过登录，门由 api_v1.py 自己把；它还能替人开打、停打、调温度。下面每一条单独改坏，网站照样起得来、
页面照样能开，所以逐条用行为来核：

  1. 令牌：没带、带错、没配，一律 401（HEAD 也一样；写在地址里、写在别的头里的不算）；调用方自己带来的身份头不算数；
     猜令牌的越猜越慢（同时等着的有上限，等完把位子还回去），带对令牌的不受拖累；两个名字配了同一把令牌的都不算数；
     没有的地址（末尾有没有斜杠、什么方法都一样）带了令牌才说 404，方法不对的 405，都不跳转：跳转的 Location 里是容器网络里的主机名；
  2. 不外泄：把每个地址都调一遍（成的、被拒的都调），回答与日志里不许出现打印机的地址、序列号、访问码、摄像头地址、令牌；
  3. 每个只读地址回的内容与说明里的形状逐字段一致；编号、文件名先核形状，带 ../ 之类的到不了「打印」页那个容器；
  4. 会改东西的请求都要写明原因；范围与时机由 launcher.py 的 order() 定（这里执行的是它的原文，不是照抄的一份）；
  5. 开打：板上没清、在忙、离线都不发；发且只发一次（真的那条线也只发一次），点名发给要的那一台——地址里与内容里各写一处，
     哪一处丢了另一处还点着它；发出去没等到回答 = 不知道，不重发；答复调用方之后 90 秒内同一台不再发，从答复的那一刻算
     （「打印」页回话可能在几分钟之后，假的那一页「等」的时候假时钟跟着走）；
  6. 每一次会改东西的请求记一行，成没成都记；只看不改的不记；
  7. 上传的文件是谁送的：收件口不信请求头里的名字，所以上传之前先在「打印」页留一张条子（launcher.py 的 tell，写的是令牌的
     程序名），没被收下就收回；条子留不上不耽误上传。开打：没连上、被明确拒绝（4xx）的把「是谁开的」收回（farm.clear_running），
     不知道开没开的、「打印」页答 5xx 的留着；
  8. 同时上传最多两个，第三个当场 409；办完位子还回去，临时文件不留。

假的东西照真的来，出处：
  - 打印机给页面的内容（Manager.printer_view）、打印记录（History.jobs）、照片清单：照 GET /api/printers、
    /api/history?limit=3、/api/photos 真的回答的形状写的，值都是编的。地址、序列号、访问码、摄像头地址是下面埋的假值。
  - 「打印」页的文件清单与打印机清单：照 GET /print/api/history、/print/api/settings 真的回答的形状写的，值是编的。
  - 「打印」页对开打的回答（ANSWERS）：拿真的上游 kobra-s1-print v2.3.0（main.py、printer.py，由 layer/print_page.py
    启动，只有打印机是假的）跑出来，逐字抄的。上一次还在往打印机传文件时再来一次，它答 409（print_page.py 的 one_start）；
    「开始」要等文件传完才到打印机，所以 Page.started 也到那时才算（Page.flying）。
  - 「打印」页对删除、床面确认的回答，收件口对上传的回答：照上游的 main.py 与 layer/handover.py 的源码写的
    开打发给哪一台照 main.py 的 print_job 与 _choose：
    Content-Type 以 application/json 开头才读内容里的 printer，否则看地址里的 ?printer=，都没有就是它的第一台。
  - 等：假的那一页不回话时，调用方肯等多久（read_s），假时钟就走多久；回话晚的（Page.takes）也一样。
  - 速度、温度、风扇、灯、板上没清：不是假的。order() / panel_do() / panel_info() / note_plate() 从 layer/launcher.py 里
    原样取出来执行，只把它们脚下的驱动换成假的。launcher.py 改了名字或删了哪一样，这里马上报错。
  - farm：假账本，七个函数的签名照 layer/farm.py 里的同名函数；events 的 since 是秒。
  - 条子（Page.tell）：照 layer/launcher.py 里 add_farm() 的 tell() 与 layer/print_page.py 的 /api/sender 写的：名字不合写法、
    「打印」页不在时它会抛错；收件口一收到上传就把条子取走（handover.py 的 upload() 第一行），被它拒掉的那一次也一样。
    真的那个 tell 由 test_pages.py 经 launcher.py 挂上去再走一遍。
  - 上游的路由（starlette）：api_v1.py 不 import 它，只收它给的 request、交回一个 ASGI 的回答，这里用一个假的 request 照样走。
    本机装了真的 starlette 与 httpx 时，另用它把整条路走一遍，结尾一行写明走没走。

纯 stdlib。自带故障注入：把 api_v1.py 逐处改坏，每一处都要让对应的那条检查报错（改出语法错误不算数）。
"""
import ast
import asyncio
import collections
import concurrent.futures
import contextlib
import datetime
import enum
import functools
import hashlib
import http.client
import http.server
import inspect
import json
import logging
import os
import pathlib
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import types

ROOT = pathlib.Path(__file__).resolve().parent.parent
SOURCE = ROOT / "layer" / "api_v1.py"

# ---------------------------------------------------------------- 埋的假值：出现在任何回答或日志里都算泄露
TOKEN, TOKEN_2 = "PLANTED-TOKEN-0123456789abcdef-one", "PLANTED-TOKEN-fedcba9876543210-two"
KEYS = f"print-bot={TOKEN}, ci-bot={TOKEN_2}"
DOOR = "d" * 40  # 「打印」页的门钥匙（假的）：launcher.py 从 LOFT_GATE_KEY 读了交给 Api
ONE, TWO = "aaaa11112222", "bbbb33334444"  # 两台打印机在 PrintFloor 里的编号
THEIR = {ONE: "d100000000001", TWO: "d100000000002"}  # 「打印」页自己给它们的编号；右边那台排在第一
HOST = {ONE: "10.99.77.11", TWO: "10.99.77.12"}
SERIAL = {ONE: "SERIALPLANTED0001", TWO: "SERIALPLANTED0002"}
CODE = {ONE: "ACCESSCODEPLANTED01", TWO: "ACCESSCODEPLANTED02"}
CAMERA = f"http://{HOST[ONE]}:18088/flv?token=CAMERATOKENPLANTED"
FORBIDDEN = [TOKEN, TOKEN_2, *HOST.values(), *SERIAL.values(), *CODE.values(), "CAMERATOKENPLANTED", "18088"]
# 猜的一把：摘要的头两个字节与真的那把相同（只比了摘要开头的话，它就进来了）
NEAR = next(guess for guess in map("guess-{}".format, range(1 << 24))
            if hashlib.sha256(guess.encode()).digest()[:2] == hashlib.sha256(TOKEN.encode()).digest()[:2])


class Refused(Exception):
    """上游的 app.errors.ControlRefused。"""


class JobState(str, enum.Enum):  # 上游 app.models.JobState
    IDLE, PREPARING, PRINTING, PAUSED = "idle", "preparing", "printing", "paused"
    FINISHED, CANCELLED, FAILED, ERROR, UNKNOWN = "finished", "cancelled", "failed", "error", "unknown"


# ---------------------------------------------------------------- launcher.py 里 api_v1.py 靠的那几样：取原文执行
WANTED = ("SPEEDS", "HEATERS", "FANS", "STEPS", "JOB_STEPS", "working", "calibrating", "whole", "order", "AGAIN_S", "ask",
          "panel_do", "panel_info", "PLATE", "noted", "note_plate")


def from_launcher(source):
    tree = ast.parse(source)
    named = lambda n: ([n.name] if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))  # noqa: E731
                       else [t.id for t in n.targets if isinstance(t, ast.Name)] if isinstance(n, ast.Assign) else [])
    picked = [n for n in tree.body if set(named(n)) & set(WANTED)]
    missing = set(WANTED) - {name for n in picked for name in named(n)}
    assert not missing, f"layer/launcher.py 里没有 {sorted(missing)} 了，api_v1.py 靠它们"
    space = {"asyncio": asyncio, "contextlib": contextlib, "ControlRefused": Refused, "JobState": JobState,
             "anycubic": types.SimpleNamespace(LIGHT_TYPE=2),  # 上游 drivers/anycubic/__init__.py
             "parse": types.SimpleNamespace(_int=lambda v: None if v is None else int(float(v)))}
    exec(compile(ast.Module(picked, []), "launcher.py", "exec"), space)
    return space


LAUNCHER = from_launcher((ROOT / "layer" / "launcher.py").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 假的上游：驱动、Manager
def live_status(pid):
    """GET /api/printers 里的 status：ONE 正在打，右边空闲。"""
    if pid == ONE:
        return {"printer_id": ONE, "connection": "online", "connection_detail": None, "state": "printing", "errors": [], "reason": None,
                "firmware": "2.7.2.7", "device_name": "Anycubic Kobra S1", "updated_at": "2026-12-26T04:20:00.500000Z", "busy_with": None,
                "job": {"name": "vase_big_v8", "file_name": "vase_big_v8.gcode", "progress_pct": 75.0, "elapsed_s": 7200, "remaining_s": 2400,
                        "eta": "2026-12-26T05:00:00.500000Z", "layer": 30, "total_layers": 80, "sub_state": None, "task_id": "-1"},
                "temps": [{"key": "nozzle", "label": "Nozzle", "current": 221.0, "target": 220.0},
                          {"key": "bed", "label": "Bed", "current": 60.0, "target": 60.0}],
                "fans": [{"key": "part", "label": "Part", "percent": 100}, {"key": "aux", "label": "Aux", "percent": 60}]}
    return {"printer_id": TWO, "connection": "online", "connection_detail": None, "state": "idle", "errors": [], "reason": None,
            "firmware": "2.7.2.7", "device_name": "Anycubic Kobra S1", "updated_at": "2026-12-26T04:20:00.250000Z", "busy_with": None,
            "job": {"name": None, "file_name": None, "progress_pct": None, "elapsed_s": None, "remaining_s": None, "eta": None,
                    "layer": None, "total_layers": None, "sub_state": None, "task_id": None},
            "temps": [{"key": "nozzle", "label": "Nozzle", "current": 20.0, "target": 0.0}, {"key": "bed", "label": "Bed", "current": 18.0, "target": 0.0}],
            "fans": [{"key": "part", "label": "Part", "percent": 0}, {"key": "aux", "label": "Aux", "percent": 0}]}


class Printer:
    """上游 AnycubicPrinter 里用得着的那几样。发给打印机的报文都记在 sent 里，一条都不会真发出去。"""
    can_control = can_panel = True
    panel_info, panel_do = LAUNCHER["panel_info"], LAUNCHER["panel_do"]  # launcher.py 的 add_panel() 就是这样装上去的

    def __init__(self, st, project=None):
        self.st, self.sent, self.answer, self.blocked = st, [], {"code": 200}, None
        self._state = types.SimpleNamespace(project=project, task_id="t9", sub_state=None, error=None, info={}, lights={2: {"status": 1}},
                                            temp={"target_nozzle_temp": 220, "target_hotbed_temp": "60"})

    @property
    def status(self):
        return types.SimpleNamespace(state=JobState(self.st["state"]), busy_with=self.st["busy_with"],
                                     temps=[types.SimpleNamespace(**t) for t in self.st["temps"]],
                                     fans=[types.SimpleNamespace(**f) for f in self.st["fans"]])

    def control_blocked(self):
        return self.blocked

    panel_blocked = control_blocked

    async def _command(self, *message):
        self.sent.append(message)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def _publish_msg(self, kind, action):
        pass


class Feed:
    """上游 cameras.Feed：frame 是存着的最后一帧；next_frame(after) 只在有比 after 新的一帧时才给。"""

    def __init__(self, taps, pid):
        self.taps, self.pid, self.seq, self.leased, self.coming, self.broken = taps, pid, 7, 0, [], None

    def lease(self):
        if self.broken:
            raise self.broken
        self.leased += 1

    async def next_frame(self, after, _timeout):
        if after < self.seq:
            return self.seq, b"STALE-FRAME"
        if not self.leased or not self.coming:
            return None
        whole, data = self.coming.pop(0)
        self.taps[self.pid].whole, self.seq = whole, self.seq + 1
        return self.seq, data


class Manager:
    """上游 manager.Manager 里用得着的那几样，加上 launcher.py 给 printer_view 补的 plate。"""
    CONTROL_STATES = {"pause": {JobState.PRINTING, JobState.PREPARING}, "resume": {JobState.PAUSED},
                      "stop": {JobState.PRINTING, JobState.PREPARING, JobState.PAUSED}}  # 抄自上游 manager.py

    def __init__(self, taps):
        mk = types.SimpleNamespace
        self.cfgs = [mk(id=ONE, name="Left Kobra S1", driver="anycubic.kobra_s1", host=HOST[ONE], serial=SERIAL[ONE], sort_order=0,
                        settings={"camera_port": 18088, "camera_url": CAMERA}, secrets={"access_code": CODE[ONE]}),
                     mk(id=TWO, name="Right Kobra S1", driver="anycubic.kobra_s1", host=HOST[TWO], serial=SERIAL[TWO], sort_order=1,
                        settings={"camera_port": 18088}, secrets={"access_code": CODE[TWO]})]
        self.drivers = {ONE: Printer(live_status(ONE), {"state": "printing", "print_speed_mode": 2}), TWO: Printer(live_status(TWO))}
        # 板上记着的两条：ONE 正在打（结果还没有），右边上一次是中途停的、零件还没拿走
        self.settings = {"loft_plate": {ONE: {"job": "vase_big_v8", "result": None, "since": 1798251000.0},
                                       TWO: {"job": "first_test_plate", "result": "cancelled", "since": 1798224480.0}}}
        self.store = mk(list=lambda: list(self.cfgs), get=lambda pid: next((c for c in self.cfgs if c.id == pid), None),
                        get_app_setting=lambda key: json.loads(json.dumps(self.settings.get(key))),
                        set_app_setting=lambda key, value: self.settings.__setitem__(key, value))
        self.told, self.controlled, self.control_fails = 0, [], None
        self.feeds = {c.id: Feed(taps, c.id) for c in self.cfgs}
        self.cameras, self.history = mk(feed=lambda cfg: self.feeds[cfg.id]), mk(jobs=self.jobs)
        self.rows = [  # 照 GET /api/history 的样子；第四行是右边那台、结果未知
            {"id": 9, "usage_key": f"anycubic:{SERIAL[ONE]}", "printer_id": ONE, "printer_name": "Left Kobra S1", "job": "vase_big_v8",
             "file_name": "vase_big_v8.gcode", "started_at": "2026-12-26T02:20:00+00:00", "ended_at": None, "result": "running",
             "print_seconds": 7200.25, "filament": [], "source": "dashboard"},
            {"id": 8, "usage_key": f"anycubic:{SERIAL[ONE]}", "printer_id": ONE, "printer_name": "Left Kobra S1", "job": "vase_small_v8",
             "file_name": "vase_small_v8.gcode", "started_at": "2026-12-26T01:00:00+00:00", "ended_at": "2026-12-26T02:00:00+00:00",
             "result": "finished", "print_seconds": 3600.75, "filament": [], "source": "dashboard"},
            {"id": 7, "usage_key": f"anycubic:{SERIAL[ONE]}", "printer_id": ONE, "printer_name": "Left Kobra S1", "job": "clip_set1_v6",
             "file_name": "clip_set1_v6.gcode", "started_at": "2026-12-25T23:00:00+00:00", "ended_at": "2026-12-25T23:45:00+00:00",
             "result": "cancelled", "print_seconds": 2400.5, "filament": [], "source": "dashboard"},
            {"id": 6, "usage_key": f"anycubic:{SERIAL[TWO]}", "printer_id": TWO, "printer_name": "Right Kobra S1", "job": "first_test_plate",
             "file_name": None, "started_at": "2026-12-25T20:00:00+00:00", "ended_at": None, "result": "unknown",
             "print_seconds": None, "filament": [], "source": "dashboard"}]

    def printer_view(self, cfg, locs=None):  # 字段照真的回答；host、serial、settings、camera 这几样上游真的会给页面
        drv = self.drivers.get(cfg.id)
        return {"id": cfg.id, "name": cfg.name, "driver": cfg.driver, "host": cfg.host, "serial": cfg.serial,
                "settings": {k: v for k, v in cfg.settings.items() if k != "camera_url"}, "sort_order": cfg.sort_order,
                "created_at": "2026-12-25T10:52:01+00:00", "secrets_set": {k: True for k in cfg.secrets}, "maker": "Anycubic",
                "model": "Kobra S1 (LAN Mode)", "family": "anycubic", "fields": [], "tags": [], "follow_name": False,
                "reported_name": f"Kobra-{cfg.serial}", "location": "0000aaaa",
                "camera": {"kind": "anycubic", "url": cfg.settings.get("camera_url", ""), "url_kind": "auto"},
                "status": drv.st if drv else None, "power": None,
                "control": {"supported": bool(drv and drv.can_control), "blocked": drv.control_blocked() if drv and drv.can_control else None,
                            "panel": bool(drv and drv.can_panel and drv.panel_blocked() is None),
                            "panel_blocked": drv.panel_blocked() if drv and drv.can_panel else None},
                "autocycle": None, "plate": (self.store.get_app_setting("loft_plate") or {}).get(cfg.id)}

    async def control(self, pid, action):  # 抄自上游 Manager.control
        drv = self.drivers.get(pid)
        if drv is None:
            raise KeyError(pid)
        state = JobState(drv.st["state"])
        if state not in self.CONTROL_STATES[action]:
            word = {"pause": "printing", "resume": "paused", "stop": "printing or paused"}[action]
            raise Refused(f"Only works while the printer is {word} (it's {state.value} now).")
        if self.control_fails:
            raise self.control_fails
        self.controlled.append((pid, action))
        return {"ok": True, "message": {"pause": "Pausing…", "resume": "Resuming…", "stop": "Stopping…"}[action]}

    def broadcast_printers(self):
        self.told += 1

    def jobs(self, keys=None, result=None, limit=50, before_id=None):
        return [dict(r) for r in self.rows if not keys or r["usage_key"] in keys][:limit]


def usage_key(cfg):  # 抄自上游 history.usage_key：里面有序列号，所以它本身不许出站
    return f"{cfg.driver.split('.')[0]}:{cfg.serial}" if cfg.serial else f"printer:{cfg.id}"


class Farm:
    """假账本。七个函数的签名是与 farm.py 约好的；PASS_HEADER 是 farm.py 里门钥匙那个头的名字（真的 farm.py 与真的 api_v1.py
    合着跑的那一遍在 test_pages.py）。"""
    PASS_HEADER = "x-loft-gate"

    def __init__(self):
        self.rows, self.owners, self.running, self.asked, self.owned = [], {("job", "8"): "sam"}, {ONE: "sam"}, [], []
        self.cleared = []

    def record(self, who, via, action, *, printer=None, target=None, detail=None, reason=None, actor=None, ok=True):
        self.rows.append({"by": who, "via": via, "action": action, "printer": printer, "target": target, "detail": detail,
                          "reason": reason, "actor": actor, "ok": ok})

    def events(self, limit=100, by=None, printer=None, since=None):
        self.asked.append((limit, by, printer, since))
        return [{"at": "2026-12-26T04:00:00Z", **r} for r in reversed(self.rows)][:limit]

    def owner(self, kind, key):
        return self.owners.get((kind, str(key)))

    def set_owner(self, kind, key, who):
        self.owned.append((kind, str(key), who))  # API 这一层不该写它：打印记录归谁由站点在任务结束时记，文件归谁记在文件上

    def running_by(self, printer_id):
        return self.running.get(printer_id)

    def set_running(self, printer_id, who):
        self.running[printer_id] = who

    def clear_running(self, printer_id, who):  # farm.py：只收回这个人自己留的、还没被认领的那一笔
        self.cleared.append((printer_id, who))
        if self.running.get(printer_id) == who:
            del self.running[printer_id]


# ---------------------------------------------------------------- 假的「打印」页与收件口
GCODE = (b"; printer_model = Anycubic Kobra S1\n; nozzle_diameter = 0.4\n; filament used [g] = 7.03\n; filament_type = PLA\n"
         b"; estimated printing time (normal mode) = 20m 30s\nG28\nG1 X10 Y10 Z0.2 E1\n")
A, B, STL = "20261226-060030-abc001", "20261226-060010-abc00d", "20261225-101010-aaaaaa"


def entry(job, when, model, took, grams):
    """GET /print/api/history 里一条 job 的样子。"""
    return {"job": job, "time": when, "model": model, "quality": "0.20mm Standard @Anycubic Kobra S1 0.4 nozzle",
            "material": "Anycubic PLA @Anycubic Kobra S1 0.4 nozzle", "scale": 100, "rotation": 0, "copies": 1,
            "values": {"print_time": took, "filament_g": grams, "layers": "127"},
            "filaments": [{"index": 0, "type": "PLA", "color": "#F2F2F2", "grams": grams}], "printed": [], "printed_on": None,
            "scaled_down": None, "supports": "", "colors": None, "bookings": [], "kind": "job"}


def refusal(code, message, params="{}"):
    return f'{{"error":{{"code":"{code}","params":{params},"message":"{message}"}}}}'


# 「打印」页对开打的回答，逐字（怎么来的见文件头）。打印机明确不收文件的是 502 TypeError，不是 409：上游的
# PrinterError(code, …, code=…) 自己先抛了错。不肯开始的本来也一样，现在由 print_page.py 报成 409 start_rejected
ANSWERS = {
    "ok": (200, '{"ok":true,"drying":null}'),
    "bed": (409, refusal("bed_not_confirmed", "Please confirm first that the print bed is clear.")),
    "not_ready": (409, refusal("printer_not_ready", "Printer is not ready (not connected, report too old or busy).")),
    "another": (409, refusal("start_on_its_way", "Nothing was started. Another start is still on its way to this printer: its file is being sent. Wait until that one is done.")),
    "just_sent": (409, refusal("start_just_sent", "Nothing was started. A start was sent to this printer a moment ago. Wait 60 s, then try again.", '{"s":60}')),
    # 文件传了，「开始」没发：传的时候它忙过；临发前问它不答；传的时候换了地址
    "was_busy": (409, refusal("busy_while_sending", "Nothing was started. While the file was being sent, the printer was busy or lost its connection, so someone may have used it. "
                                                    "Check that nothing is printing and the bed is empty, then try again.")),
    "no_answer": (409, refusal("silent_before_start", "Nothing was started. The file was sent, but then the printer did not answer. "
                                                      "Check that it is on and connected, then try again. The file will be sent again.")),
    "moved": (409, refusal("moved_while_sending", "Nothing was started. The address of the printer you chose was changed, or the printer was removed, while the file was being sent. "
                                                  "Ask whoever looks after the printers before you try again.")),
    "http": (409, refusal("upload_rejected_http", "Upload rejected (HTTP 500).", '{"status":500}')),
    "refused": (409, refusal("start_rejected", "The printer rejected the start (code 10112).", '{"code":"10112"}')),  # 「开始」发了，打印机答「不」
    # 「开始」发了，60 秒没回话，它也没报出正在打的是这个文件：不知道开没开，所以是 5xx
    "unanswered": (502, refusal("start_unanswered", "The start was sent, but the printer did not answer. It may be printing already. "
                                                    "Do not press “Start print” again; go and look at the printer first.")),
    # 同一件事的另一种答法；也代表这里不认识的任何一个 409：都是不知道
    "no_reply": (409, refusal("no_reply", "No reply to print/start within 10 s.", '{"what":"print/start","seconds":10}')),
    "rejected": (502, refusal("print_start_failed", "Print start failed (TypeError).", '{"type":"TypeError"}')),
    "gone": (502, refusal("print_start_failed", "Print start failed (RemoteDisconnected).", '{"type":"RemoteDisconnected"}')),
    "no_printer": (503, refusal("no_printer", "No printer connected (settings: add printer).")),
}
REFUSALS = {  # 确定没开的那几种，API 逐字怎么说
    "was_busy": "The printer was busy, or lost its connection, while the file was being sent to it, so somebody may have used it. "
                "Have somebody check that nothing is printing and the bed is empty before trying again. Nothing was started.",
    "no_answer": "The file was sent, but then the printer did not answer when asked whether it was ready. Check that it is on and connected, then try again. "
                 "The file will be sent again. Nothing was started.",
    "moved": "The address of the printer was changed, or the printer was removed, while the file was being sent to it. "
             "Ask whoever looks after the printers before trying again. Nothing was started.",
    "refused": "The printer refused the start. Nothing was started.",
}
HOLD = 90  # 「开始」发出去以后，「打印」页自己再挡这么多秒
for _said in ("another", "just_sent", "was_busy", "no_answer", "moved", "unanswered"):  # 这几句是 print_page.py 自己写的：那边改了字或代码，这里跟着改
    _error = json.loads(ANSWERS[_said][1])["error"]
    _error["message"] = _error["message"].replace("60 s,", "{s} s,")
    assert all(f'"{_error[k]}"' in (ROOT / "layer" / "print_page.py").read_text(encoding="utf-8") for k in ("code", "message")), _said
assert f'HOLD_S = float(os.environ.get("PRINTFARM_START_GAP_S") or {HOLD})' in (ROOT / "layer" / "print_page.py").read_text(encoding="utf-8")


class Deaf(Exception):
    """「打印」页没收下条子（不在、或名字不合写法）。真的 tell 抛的是 httpx 的错，这里只要不是 api_v1 认得的那几种就行。"""


class Page:
    """与 api_v1.Wire 同样两个函数，外加留条子的 tell。里面装着「打印」页（8080）与收件口（8081）会有的反应，照它们的源码写的。
    calls 记下每一个请求；started 是到了打印机的「开始」（哪台，用「打印」页的编号；哪个文件）：文件传完才算到。
    note 是「打印」页桌上那张条子（next-sender.txt）此刻写的名字；told 是每一次留（名字）与收回（None）。
    now 是 World 的假时钟：等回话的时候它跟着走。waits 记下每个请求肯等几秒。"""
    PAGE, INBOX = "http://print:8080", "http://handover:8081"  # compose.yaml 里的两个名字

    def __init__(self, mod, now):
        self.mod, self.now, self.calls, self.uploads, self.waits = mod, now, [], [], []
        self.flying, self.landed = {}, []  # 哪台打印机正在收文件：{编号: (几时传完, 文件)}；已经到了打印机的「开始」
        self.held = {}  # 「开始」发出去以后，那台到几时为止不再收下一次：{编号: 几时}
        self.jobs = {A: entry(A, "2026-12-26 06:00", "clip_set1_v6.gcode", "4h 10m 0s", "70.00"),
                     B: entry(B, "2026-12-26 06:00", "bracket_v2.gcode", "20m 30s", "7.00"),
                     STL: entry(STL, "2026-12-25 10:10", "bracket.stl", "1h 2m 3s", "12.00")}
        self.sizes, self.targets, self.senders = {A: 4199000, B: 1048576, STL: 5}, {A: "right-kobra-s1"}, {B: "kim"}
        self.printers = [{"id": THEIR[TWO], "name": "Right Kobra S1", "ip": HOST[TWO]}, {"id": THEIR[ONE], "name": "Left Kobra S1", "ip": HOST[ONE]}]
        self.bed_clear, self.idle = {p["id"]: False for p in self.printers}, {THEIR[TWO]: True, THEIR[ONE]: False}
        self.old = False  # True = 旧的「打印」页：还没有 /api/targets 与 /api/senders
        self.down, self.silent = set(), set()  # 这些地址连不上 / 收了请求不回话
        self.start, self.hold, self.reached = "ok", {}, {}  # hold[地址片段] = 一个 threading.Event：请求到了先等它
        self.takes = 0  # 开打的请求到了以后，过几秒才有结果（真的那一页要先把文件传给打印机，再发「开始」）
        self.odd = b"{}"  # start = "odd" 时回的 200 里写着什么
        self.loses = None  # 开打的请求在路上丢了哪一处："address" = 地址里的 ?printer=，"type" = Content-Type
        self.no_bed = None  # 不收床面确认时回的状态码
        self.on_bed_clear = None  # 床面确认那一步办完时顺手做的事（模拟这一会儿里别处有了变化）
        self.on_start = None  # 开打的请求到的那一刻顺手做的事
        self.note, self.told, self.deaf = None, [], False  # deaf = 「打印」页不收条子
        self.knocks, self.barred, self.spilled = [], [], []  # 每个请求带的门钥匙；没带对的；把钥匙带到收件口去的

    async def tell(self, name):
        """launcher.py 的 tell()：name 有值 = POST /api/sender 带 x-loft-user 留条子；为空 = DELETE /api/sender 收回。"""
        self.calls.append(("POST" if name else "DELETE", "/api/sender"))
        self.told.append(name)
        if self.deaf or (name and not self.mod.re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", name)):  # print_page.py 的 sender()
            raise Deaf("the print page did not take the note")
        self.note = name or None

    @staticmethod
    def at(marks, path):
        """path 是不是 marks 里点到的地址。"/print" 只指开打（/api/jobs/<编号>/print），别的按片段算。"""
        return any(path.endswith(m) if m == "/print" else m in path for m in marks)

    def choose(self, their):  # 上游 _choose：没点名就是第一台，点了不认识的就是没有
        if their:
            return their if their in self.bed_clear else None
        return self.printers[0]["id"]

    @staticmethod
    def error(code, status, message):  # 上游 _error
        return status, {}, json.dumps({"error": {"code": code, "params": {}, "message": message}}).encode()

    def land(self):
        """文件传完了的，「开始」这时才到打印机。"""
        for their, (at, job) in list(self.flying.items()):
            if at <= self.now[0]:
                del self.flying[their]
                self.landed.append((their, job))
        return self.landed
    started = property(land)

    def begin(self, their, job):
        """上游的 Printer.print_file，外面包着 print_page.py 的 one_start。返回答的是 ANSWERS 里的哪一个。"""
        self.land()
        if their in self.flying:
            return "another"
        if self.now[0] < self.held.get(their, 0):
            return "just_sent"
        if not self.bed_clear[their]:
            return "bed"
        if not self.idle[their] or self.start == "not_ready":
            return "not_ready"
        if self.start in ("http", "rejected", "gone", "was_busy", "no_answer", "moved", "refused"):  # 传文件的时候就断了、被拒了，或者传完了而「开始」不该发、打印机不肯：没开成
            return self.start
        self.bed_clear[their], self.flying[their] = False, (self.now[0] + self.takes, job)
        self.held[their] = self.now[0] + self.takes + HOLD
        return self.start if self.start in ("unanswered", "no_reply") else "ok"

    def web(self, their, job):
        """有人在「打印」页的网页上按 Start print：页面先说一句床面已清，再开打。"""
        self.bed_clear[their] = True
        return self.begin(their, job)

    def call(self, method, url, headers=None, body=None, connect_s=5.0, read_s=20.0, most=16 << 20):
        to = self.mod.urllib.parse.urlsplit(url)
        path, query = to.path, dict(self.mod.urllib.parse.parse_qsl(to.query))
        assert f"{to.scheme}://{to.netloc}" == self.PAGE, f"发到了别处：{to.scheme}://{to.netloc}"
        self.calls.append((method, path + (f"?{to.query}" if to.query else "")))
        self.waits.append((method, path, read_s))
        for part, gate in list(self.hold.items()):
            if self.at([part], path):
                self.reached.setdefault(part, threading.Event()).set()
                gate.wait(5)
        key = [v for k, v in (headers or {}).items() if k.lower() == "x-loft-gate"]
        self.knocks.append((method, path, key))
        if key != [DOOR]:  # print_page.py 的 Door：没带对门钥匙的一律 403（它放行的两个探针地址，这里没有请求会用到）
            self.barred.append((method, path))
            return 403, {"content-type": "application/json"}, b'{"detail":"Only through the site."}'
        if self.at(self.down, path):
            raise self.mod.NotSent("ConnectionRefusedError")
        if self.at(self.silent, path):
            self.now[0] += read_s
            raise self.mod.NoAnswer("TimeoutError")
        ok = lambda data: (200, {"content-type": "application/json"}, json.dumps(data).encode())  # noqa: E731
        missing = (404, {}, b"Not Found")
        job = path.split("/")[3] if path.startswith("/api/jobs/") else None
        if (method, path) == ("GET", "/api/history"):
            booked = {"kind": "print", "time": "2026-12-26 09:58", "model": "vase_small_v8.gcode", "bookings": [{"printer": "Left Kobra S1"}], "job_removed": False}
            return ok([booked, *sorted(self.jobs.values(), key=lambda e: e["time"], reverse=True)])
        if (method, path) == ("GET", "/api/targets"):
            return missing if self.old else ok(self.targets)
        if (method, path) == ("GET", "/api/senders"):
            return missing if self.old else ok(self.senders)
        if (method, path) == ("GET", "/api/settings"):
            return ok({"values": {"printers": self.printers, "poll_printing_s": 10, "keep_jobs": 30, "language": "auto"}, "defaults": {}})
        if method == "HEAD" and path == f"/api/jobs/{job}/file":
            return (200, {"content-length": str(self.sizes[job])}, b"") if job in self.jobs else (404, {}, b"")
        if method == "DELETE" and path == f"/api/jobs/{job}":
            return ok({"ok": True}) if self.jobs.pop(job, None) else (404, {}, b"")
        if (method, path) == ("POST", "/api/printer/bed-clear"):
            their = self.choose(query.get("printer"))
            if self.no_bed:
                return self.error("not_now", self.no_bed, "The bed confirmation was not taken.")
            if not their:
                return self.error("no_printer", 503, "no printer")
            self.bed_clear[their] = True
            if self.on_bed_clear:
                self.on_bed_clear()
            return ok({"bed_clear": True})
        if method == "POST" and path == f"/api/jobs/{job}/print":  # 上游 print_job + Printer.print_file
            if self.on_start:
                self.on_start()
            if job not in self.jobs:
                return 404, {}, b""
            # 发给哪一台，照 main.py 的 print_job 与 _choose：Content-Type 以 application/json 开头才读内容（读不懂回 400），
            # 内容里没点名再看地址里的 ?printer=，都没有就是它的第一台
            kind = {k.lower(): v for k, v in (headers or {}).items()}.get("content-type", "") if self.loses != "type" else ""
            try:
                asked = json.loads(body or b"") if kind.startswith("application/json") else {}
            except ValueError:
                return self.error("invalid_json", 400, "Invalid JSON.")
            named = str(asked.get("printer") or "") if isinstance(asked, dict) else ""
            their = self.choose(named or (query.get("printer") if self.loses != "address" else None))
            says = self.begin(their, job) if their else "no_printer"
            if says in ("ok", "unanswered", "no_reply", "gone", "rejected"):
                # silent = 一直不回话，调用方等满它肯等的时间；cut = 过了 takes 秒线断了；比调用方肯等的还晚的，也是没等到
                self.now[0] += read_s if self.start == "silent" else min(self.takes, read_s)
                if self.start in ("silent", "cut") or self.takes > read_s:
                    raise self.mod.NoAnswer("TimeoutError")
                if self.start == "odd":
                    return 200, {}, self.odd
            status, text = ANSWERS[says]
            return status, {"content-type": "application/json"}, text.encode()
        return missing

    def upload(self, url, path, name, headers=None, read_s=None):  # 收件口 handover.py 的 upload() + store() + describe()
        assert url == f"{self.INBOX}/api/files/local", f"上传发到了别处：{url}"
        data, headers = pathlib.Path(path).read_bytes(), {k.lower(): v for k, v in (headers or {}).items()}
        self.calls.append(("UPLOAD", "/api/files/local"))
        self.waits.append(("UPLOAD", "/api/files/local", read_s))
        if "x-loft-gate" in headers:
            self.spilled.append(headers["x-loft-gate"])
        if "inbox" in self.down:
            raise self.mod.NotSent("ConnectionRefusedError")
        by, self.note = self.note, None  # 收件口第一件事就是把条子取走，用一次就没了；请求头里自称的名字它不看
        self.uploads.append({"name": name, "bytes": data, "headers": headers, "by": by})
        if "inbox" in self.silent:
            self.now[0] += read_s or 0
            raise self.mod.NoAnswer("TimeoutError")
        if b"printer_model = Anycubic Kobra S1" not in data:
            return 415, {}, json.dumps({"error": "This G-code is for an unknown printer, not for the Anycubic Kobra S1. "
                                                 "Choose the Anycubic Kobra S1 in the slicer and slice again."}).encode()
        job = f"20261226-12000{len(self.uploads)}-abc123"
        self.jobs[job], self.sizes[job] = entry(job, "2026-12-26 12:00", name, "20m 30s", "7.00"), len(data)
        if headers.get("x-api-key"):
            self.targets[job] = headers["x-api-key"]
        if by:
            self.senders[job] = by
        return 201, {}, json.dumps({"files": {"local": {"name": name, "path": job, "origin": "local"}}, "done": True}).encode()

    def sent(self, method, part):
        return [c for c in self.calls if c[0] == method and part in c[1]]

    def starts(self):
        """发到「打印」页的开打请求。"""
        return [c for c in self.calls if c[0] == "POST" and c[1].split("?")[0].endswith("/print")]

    def changes(self):
        """发到「打印」页那边的、会改东西的请求。"""
        return [c for c in self.calls if c[0] not in ("GET", "HEAD")]


# ---------------------------------------------------------------- 一套环境
class Logs(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(f"{record.levelname} {record.getMessage()}")


class World:
    """假的上游、假的「打印」页、假账本，加上被测的那份 api_v1（mod 可能是改坏的版本）。每一个回答与每一行日志都留着。"""

    def __init__(self, mod, keys=KEYS, door=DOOR, **env):
        self.mod, self.tmp, self.logs = mod, pathlib.Path(tempfile.mkdtemp(prefix="loft-api-test-")), Logs()
        mod.log.handlers[:], mod.log.propagate = [self.logs], False
        mod.log.setLevel(logging.DEBUG)
        taps = collections.defaultdict(lambda: types.SimpleNamespace(whole=True))
        self.farm, self.mgr, self.slept, self.now, self.seen = Farm(), Manager(taps), [], [1000.0], []
        self.page = Page(mod, self.now)
        (self.tmp / "loft-photos").mkdir()
        for name in ("7-top.jpg", "7.jpg", "8.jpg"):  # GET /api/photos 的清单
            (self.tmp / "loft-photos" / name).write_bytes(b"\xff\xd8" + name.encode())
        (self.tmp / "outside.jpg").write_bytes(b"OUTSIDE")
        self.house = types.SimpleNamespace(
            ControlRefused=Refused, note_plate=LAUNCHER["note_plate"], SHOTS=self.tmp / "loft-photos", TAPS=taps,
            cameras=types.SimpleNamespace(FRAME_TIMEOUT_S=25.0), manager=types.SimpleNamespace(usage_key=usage_key))
        self.env = {"PRINTFARM_INBOX_URL": Page.INBOX, "PRINTFARM_API_KEYS": keys, "PRINTFARM_SPOOL_DIR": str(self.tmp), **env}

        async def sleep(seconds):
            self.slept.append(seconds)
        self.more = {"wire": self.page, "tick": lambda: self.now[0], "sleep": sleep, "tell": self.page.tell, "door": door}
        self.api = mod.Api(self.house, self.farm, self.env, **self.more)

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def request(self, method, name, params=None, query=None, body=None, key=TOKEN, headers=None, raw=None, piece=7):
        head = {**({"x-printfarm-key": key} if key else {}), **(headers or {})}
        data = raw if raw is not None else b"" if body is None else json.dumps(body).encode()

        async def stream():
            for at in range(0, len(data), piece):
                yield data[at:at + piece]
        return self.mod.Ask(params, query, head, stream), method, name

    async def go(self, method, name, **how):
        ask, method, name = self.request(method, name, **how)
        status, answer = await self.api.handle(self.mgr, method, name, ask)
        self.seen.append((name, status, answer))
        return status, answer

    def ask(self, method, name, **how):
        return asyncio.run(self.go(method, name, **how))

    def write(self, name, printer=None, body=None, file=None, reason="test run", **how):
        """一个会改东西的请求，原因写在内容里（上传和删除的写在地址里，由调用处自己给 query）。"""
        params = {**({"printer": printer} if printer else {}), **({"file": file} if file else {})}
        body = {**(body or {}), **({"reason": reason} if reason is not None else {})}
        return self.ask("DELETE" if name == "delete" else "POST", name, params=params, body=body, **how)

    def free(self, pid):
        """把一台打印机变成：在线、空闲、板上没东西（PrintFloor 与「打印」页两边都是）。"""
        self.mgr.drivers[pid].st = {**live_status(TWO), "printer_id": pid}
        self.mgr.drivers[pid]._state.project = None
        self.mgr.settings["loft_plate"].pop(pid, None)
        self.page.idle[THEIR[pid]] = True

    def everything(self):
        """到目前为止说出去的每一个字：回答（图除外，另核）与日志。"""
        said = [json.dumps(answer, ensure_ascii=False) for _, _, answer in self.seen if not isinstance(answer, (bytes, pathlib.Path))]
        return "\n".join(said + self.logs.lines)


# ---------------------------------------------------------------- 期望：layer/api_v1.py 开头写的形状
PRINTER_LEFT = {
    "id": ONE, "slug": "left-kobra-s1", "name": "Left Kobra S1", "model": "Anycubic Kobra S1", "online": True, "state": "printing", "busy_with": None,
    "job": {"name": "vase_big_v8.gcode", "progress_pct": 75.0, "layer": 30, "total_layers": 80, "elapsed_s": 7200, "remaining_s": 2400,
            "eta": "2026-12-26T05:00:00Z", "started_by": "sam"},
    "nozzle": {"current": 221.0, "target": 220.0}, "bed": {"current": 60.0, "target": 60.0}, "speed": {"level": 2, "label": "Standard"},
    "light": True, "fans": [{"key": "part", "label": "Part", "percent": 100}, {"key": "aux", "label": "Aux", "percent": 60}], "errors": [],
    "plate": None, "can": {"start": False, "pause": True, "resume": False, "stop": True, "speed": True, "temperature": True, "fan": True, "light": True}}
PRINTER_WH = {
    "id": TWO, "slug": "right-kobra-s1", "name": "Right Kobra S1", "model": "Anycubic Kobra S1", "online": True, "state": "idle", "busy_with": None,
    "job": None, "nozzle": {"current": 20.0, "target": 0.0}, "bed": {"current": 18.0, "target": 0.0}, "speed": None, "light": True,
    "fans": [{"key": "part", "label": "Part", "percent": 0}, {"key": "aux", "label": "Aux", "percent": 0}], "errors": [],
    "plate": {"result": "cancelled"},
    "can": {"start": False, "pause": False, "resume": False, "stop": False, "speed": False, "temperature": True, "fan": True, "light": True}}
FILE_A = {"id": A, "name": "clip_set1_v6.gcode", "sent_at": "2026-12-26T06:00:30Z", "sent_by": None, "for_printer": "right-kobra-s1",
          "material": "PLA", "estimate_s": 15000, "size_bytes": 4199000}
FILE_B = {"id": B, "name": "bracket_v2.gcode", "sent_at": "2026-12-26T06:00:10Z", "sent_by": "kim", "for_printer": None,
          "material": "PLA", "estimate_s": 1230, "size_bytes": 1048576}
JOBS = [
    {"id": 9, "printer": "left-kobra-s1", "name": "vase_big_v8.gcode", "state": "printing", "started_at": "2026-12-26T02:20:00Z", "ended_at": None,
     "duration_s": 7200, "started_by": "sam", "photo": False},
    {"id": 8, "printer": "left-kobra-s1", "name": "vase_small_v8.gcode", "state": "finished", "started_at": "2026-12-26T01:00:00Z",
     "ended_at": "2026-12-26T02:00:00Z", "duration_s": 3600, "started_by": "sam", "photo": True},
    {"id": 7, "printer": "left-kobra-s1", "name": "clip_set1_v6.gcode", "state": "cancelled", "started_at": "2026-12-25T23:00:00Z",
     "ended_at": "2026-12-25T23:45:00Z", "duration_s": 2400, "started_by": None, "photo": True},
    {"id": 6, "printer": "right-kobra-s1", "name": "first_test_plate", "state": "unknown", "started_at": "2026-12-25T20:00:00Z",
     "ended_at": None, "duration_s": None, "started_by": None, "photo": False}]
WRITES = ("files", "delete", "print", "pause", "resume", "stop", "speed", "temperature", "fan", "light", "plate")


def differ(got, want):
    """两份内容哪里不一样（只说头一处）。"""
    if isinstance(got, dict) and isinstance(want, dict):
        for key in sorted(set(got) | set(want)):
            if key not in got or key not in want:
                return f"{'多了' if key in got else '少了'} {key}"
            if why := differ(got[key], want[key]):
                return f"{key}: {why}"
        return None
    if isinstance(got, list) and isinstance(want, list) and len(got) == len(want):
        return next((f"[{n}] {why}" for n, (g, w) in enumerate(zip(got, want)) if (why := differ(g, w))), None)
    return None if got == want and type(got) is type(want) else f"是 {got!r}，应为 {want!r}"


# ---------------------------------------------------------------- 一条条核
def gate_errors(mod):
    """令牌。"""
    errs, w = [], World(mod)
    for case, how in (("没带令牌", {"key": None}), ("带错令牌", {"key": TOKEN[:-1] + "x"}), ("只带了令牌的前一半", {"key": TOKEN[:20]}),
                      ("令牌多了一截", {"key": TOKEN + "0"}), ("带的是程序名", {"key": "print-bot"}), ("大小写不对", {"key": TOKEN.lower()}),
                      ("大小写不对", {"key": TOKEN.upper()}), ("摘要只有开头对得上", {"key": NEAR})):
        for method, name in (("GET", "me"), ("GET", "printers"), ("POST", "stop")):
            status, answer = w.ask(method, name, params={"printer": ONE}, body={"reason": "x"}, **how)
            if status != 401 or set(answer) != {"detail"}:
                errs.append(f"[令牌] {case}，{name} 没有回 401：{status} {answer}")
    # 上游的路由给每个 GET 地址都配了 HEAD：同一道门
    for name in [name for methods, _, name in mod.PATHS if "GET" in methods]:
        for key in (None, TOKEN[:-1] + "x"):
            if (got := w.ask("HEAD", name, params={"printer": ONE, "job": "8"}, key=key))[0] != 401:
                errs.append(f"[HEAD 也要令牌] HEAD {name} 没带对令牌，应当 401：{got[0]}")
    # 令牌只认 X-PrintFarm-Key 这一个头：写在地址里的会进各处的访问日志，写在别的头里的也不算
    for query in ({"key": TOKEN}, {"token": TOKEN}, {"api_key": TOKEN}, {"x-printfarm-key": TOKEN}):
        if w.ask("GET", "me", key=None, query=query)[0] != 401 or w.ask("POST", "stop", key=None, query=query, params={"printer": ONE}, body={"reason": "x"})[0] != 401:
            errs.append(f"[令牌只看一个头] 令牌写在地址里（?{next(iter(query))}=），应当 401")
    for head in ({"authorization": f"Bearer {TOKEN}"}, {"authorization": TOKEN}, {"x-api-key": TOKEN}, {"cookie": f"x-printfarm-key={TOKEN}"}):
        if w.ask("GET", "me", key=None, headers=head)[0] != 401:
            errs.append(f"[令牌只看一个头] 令牌写在 {next(iter(head))} 里，应当 401")
    if w.mgr.controlled or w.farm.rows:
        errs.append("[令牌] 令牌不对的请求动了打印机，或者被记成了一次操作")
    if w.ask("GET", "me") != (200, {"name": "print-bot", "kind": "service"}):
        errs.append("[令牌] 带对了令牌，/me 没有说出这个程序的名字")
    if w.ask("GET", "me", key=TOKEN_2) != (200, {"name": "ci-bot", "kind": "service"}):
        errs.append("[令牌] 第二把令牌没有认成它自己的名字")
    # 调用方自己带来的身份头：一个都不认
    forged = {"x-auth-request-email": "administrator", "x-auth-request-user": "administrator", "x-auth-request-groups": "administrators",
              "x-loft-user": "administrator", "x-loft-system": "boot-key", "x-loft-gate": DOOR, "x-forwarded-user": "administrator",
              "remote-user": "administrator"}
    if w.ask("GET", "me", key=None, headers=forged)[0] != 401:
        errs.append("[身份头] 没带令牌、只带了登录头的请求进来了")
    if w.ask("GET", "me", headers=forged)[1].get("name") != "print-bot":
        errs.append("[身份头] 带了令牌又带了别人的登录头，/me 说的不是令牌的名字")
    w.write("light", ONE, {"on": True}, headers=forged)
    if [r["by"] for r in w.farm.rows] != ["print-bot"]:
        errs.append(f"[身份头] 活动里记的不是令牌的名字：{[r['by'] for r in w.farm.rows]}")
    w.close()

    # 没配令牌：什么都进不来，启动时说一声
    for keys in ("", "   ", ","):
        w = World(mod, keys=keys)
        said = [line for line in w.logs.lines if "401" in line]
        if len(said) != 1 or not said[0].startswith("WARNING"):
            errs.append(f"[没配令牌] 启动时没有恰好一行警告：{w.logs.lines}")
        for key in (TOKEN, "", None, "open"):
            if w.ask("GET", "me", key=key)[0] != 401 or w.ask("POST", "stop", params={"printer": ONE}, body={"reason": "x"}, key=key)[0] != 401:
                errs.append(f"[没配令牌] 没配令牌（{keys!r}）时，带 {key!r} 的请求进来了")
        if w.mgr.controlled:
            errs.append("[没配令牌] 没配令牌时打印机被停了")
        w.close()
    # 写得不对的那一项不算数，别的照常；太短的令牌不算数
    w = World(mod, keys=f"short=abc123,=nameless{TOKEN},Bad Name={TOKEN_2},system={TOKEN_2},print-bot={TOKEN}")
    if w.ask("GET", "me")[0] != 200 or any(w.ask("GET", "me", key=key)[0] != 401 for key in ("abc123", f"nameless{TOKEN}", TOKEN_2)):
        errs.append("[短令牌] 太短的令牌、没有名字的、名字不像程序名的、叫 system 的，应当不算数，别的照常")
    if not any("ignored" in line for line in w.logs.lines):
        errs.append("[短令牌] 有一项令牌没被采用，启动时没有说")
    if any(secret in w.everything() for secret in ("abc123", TOKEN, TOKEN_2)):
        errs.append("[写错的那一项] 没被采用的那一项里也有令牌（多半只是名字写错了）：只许说是第几项，不许把它写进日志")
    w.close()
    # 两个名字配了同一把令牌：认不出是谁，几个名字都不算数；启动时说一声是哪几个名字，不说令牌。别的程序照常
    w = World(mod, keys=f"alpha={TOKEN}, ci-bot={TOKEN_2}, beta={TOKEN}")
    said = [line for line in w.logs.lines if "alpha" in line or "beta" in line]
    if w.ask("GET", "me")[0] != 401 or w.ask("GET", "me", key=TOKEN_2) != (200, {"name": "ci-bot", "kind": "service"}):
        errs.append(f"[同一把令牌] alpha 与 beta 配了同一把：带着它来的应当 401，ci-bot 照常：{w.seen}")
    if len(said) != 1 or not said[0].startswith("WARNING") or "alpha" not in said[0] or "beta" not in said[0]:
        errs.append(f"[同一把令牌] 启动时应当恰好一行警告，两个名字都写上：{said}")
    if TOKEN in w.everything():
        errs.append("[同一把令牌] 令牌进了日志")
    w.close()
    w = World(mod, keys=f"alpha={TOKEN},alpha={TOKEN_2}")  # 同一个名字写了两遍：先写的那一把算数
    if w.ask("GET", "me")[1].get("name") != "alpha" or w.ask("GET", "me", key=TOKEN_2)[0] != 401 or not any("ignored" in line for line in w.logs.lines):
        errs.append("[短令牌] 同一个名字写了两遍：应当只认先写的那一把，后写的不算数，并说一声")
    w.close()

    # 猜令牌的越来越慢；带对令牌的不受拖累；猜的那一把不进日志
    w = World(mod)
    for _ in range(20):
        w.ask("GET", "me", key="WRONG-GUESS-PLANTED")
    if "WRONG-GUESS-PLANTED" in w.everything():
        errs.append("[猜的令牌] 不对的令牌进了回答或日志（多半是打错一两个字的真令牌）")
    slow = list(w.slept)
    if slow != [min(5.0, 0.5 * n) for n in range(1, 18)]:
        errs.append(f"[越来越慢] 一分钟里错 20 次：头 3 次不等，之后一次比一次久，封顶 5 秒。实际等了 {slow}")
    del w.slept[:]
    if w.ask("GET", "me")[0] != 200 or w.slept:
        errs.append(f"[令牌对的] 别人猜错很多次之后，带对令牌的请求被拖慢了（等了 {w.slept}）")
    w.now[0] += 61
    w.ask("GET", "me", key="guess")
    if w.slept:
        errs.append("[越来越慢] 过了一分钟，以前的错还在算")
    w.close()

    # 同时让多少人等着有上限（50）：再多的马上回，不然猜令牌的能把请求越攒越多。等完的把位子还回去，不然攒满一次以后就再也不减速了
    w = World(mod)

    async def crowd(many=63):
        go, inside, record = asyncio.Event(), [], w.api.sleep

        async def sleep(seconds):
            inside.append(seconds)
            await go.wait()
        w.api.sleep = sleep
        tasks = [asyncio.create_task(w.go("GET", "me", key="guess")) for _ in range(many)]
        until = time.monotonic() + 5
        while len(inside) + sum(t.done() for t in tasks) < many and time.monotonic() < until:
            await asyncio.sleep(0)
        waiting, answered = len(inside), sum(t.done() for t in tasks)
        go.set()
        got = {status for status, _ in await asyncio.gather(*tasks)}
        w.api.sleep = record
        return waiting, answered, got
    if (got := asyncio.run(crowd())) != (50, 13, {401}):  # 13 = 头 3 次本来就不等，加上位子满了以后的 10 次
        errs.append(f"[等着的人数] 63 个猜令牌的同时来：应当 50 个等着、13 个马上回，都是 401：{got}")
    del w.slept[:]
    w.ask("GET", "me", key="guess")
    if w.slept != [5.0]:
        errs.append(f"[还位子] 那一批等完之后，再猜的应当照样要等：{w.slept}")
    w.close()

    # 附带的标签
    w = World(mod)
    if w.ask("GET", "me", headers={"x-printfarm-actor": "a" * 81})[0] != 400 or w.ask("GET", "me", headers={"x-printfarm-actor": "a\x07b"})[0] != 400:
        errs.append("[标签] X-PrintFarm-Actor 超过 80 个字符或带控制字符，应当 400")
    w.write("light", ONE, {"on": False}, headers={"x-printfarm-actor": "  agent 7 / session 12  "})
    if [r["actor"] for r in w.farm.rows] != ["agent 7 / session 12"]:
        errs.append(f"[标签] 活动里的 actor 不对：{[r['actor'] for r in w.farm.rows]}")
    if w.ask("GET", "activity", headers={"x-printfarm-actor": "administrator"})[0] != 200 or w.ask("GET", "me", headers={"x-printfarm-actor": "x"})[1].get("name") != "print-bot":
        errs.append("[标签] 标签不该改变「这个程序是谁」")
    w.close()
    # 标签写成别人的账号名：开打算在谁名下、文件是谁送的、活动里是谁做的，都还是令牌的程序名
    w, posing = World(mod), {"x-printfarm-actor": "sam"}
    w.free(TWO)
    got = (w.write("print", file=A, body={"printer": "right-kobra-s1"}, headers=posing),
           w.ask("POST", "files", query={"name": "posing.gcode", "reason": "x"}, raw=GCODE, headers=posing))
    if [status for status, _ in got] != [200, 200] or w.farm.running.get(TWO) != "print-bot" or w.page.told != ["print-bot"] or got[1][1].get("sent_by") != "print-bot":
        errs.append(f"[标签不是身份] 开打与上传都应当记在令牌的程序名下，不是标签写的那个名字：{w.farm.running.get(TWO)} {w.page.told} {got}")
    if [(r["by"], r["actor"]) for r in w.farm.rows] != [("print-bot", "sam")] * 2:
        errs.append(f"[标签不是身份] 活动里「谁」应当是程序名，标签另放一栏：{[(r['by'], r['actor']) for r in w.farm.rows]}")
    w.close()
    return errs


def read_errors(mod):
    """只看不改的那几个地址。"""
    errs, w = [], World(mod)
    status, answer = w.ask("GET", "printers")
    for got, want in zip(answer.get("printers", []) if status == 200 else [{}, {}], (PRINTER_LEFT, PRINTER_WH)):
        if why := differ(got, want):
            errs.append(f"[形状] /printers 里 {want['slug']} 与说明不符：{why}")
    for ref in ("left-kobra-s1", ONE, "Left Kobra S1", "LEFT-KOBRA-S1"):
        if why := differ(w.ask("GET", "printer", params={"printer": ref})[1], PRINTER_LEFT):
            errs.append(f"[形状] 按 {ref!r} 找打印机：{why}")
    for ref in ("nope", "", "left", "../left-kobra-s1", THEIR[ONE]):
        if w.ask("GET", "printer", params={"printer": ref})[0] != 404:
            errs.append(f"[形状] 没有 {ref!r} 这台打印机，应当 404")
    if any("carried" in line for line in w.logs.lines):
        errs.append("[不该出站] 正常的回答里本来就不该带着地址或序列号，却靠最后一道涂掉才没出去")
    # 状态的几种样子
    w.mgr.drivers[TWO].st.update(connection="offline")
    off = w.ask("GET", "printer", params={"printer": TWO})[1]
    if (off.get("online"), off.get("state"), off.get("can", {}).get("light")) != (False, "offline", False):
        errs.append("[形状] 掉线的打印机应当是 offline，什么都不能按")
    w.mgr.drivers[TWO].st.update(connection="connecting")  # 上游 models.py 的 ConnState：connecting / online / offline
    off = w.ask("GET", "printer", params={"printer": TWO})[1]
    if (off.get("online"), off.get("state"), off.get("can", {}).get("light")) != (False, "offline", False):
        errs.append("[形状] 还在连的打印机不算在线")
    w.mgr.drivers[TWO].st.update(connection="online", state="finished", busy_with="Calibrating: bed leveling", errors=[{"code": "11407", "message": "Filament runout"}])
    busy = w.ask("GET", "printer", params={"printer": TWO})[1]
    if (busy.get("state"), busy.get("busy_with"), busy.get("errors"), busy.get("can", {}).get("fan")) != ("idle", "Calibrating: bed leveling", [{"code": "11407", "message": "Filament runout"}], False):
        errs.append(f"[形状] 打完的（上游说 finished）算空闲；校准中要写出来，而且不能调风扇：{busy}")
    w.mgr.settings["loft_plate"][TWO]["result"] = None
    w.mgr.drivers[TWO].st.update(state="idle", busy_with=None)
    if w.ask("GET", "printer", params={"printer": TWO})[1].get("plate") != {"result": "unknown"}:
        errs.append("[形状] 空闲、板上那条记录没有结果（任务在重启时结束的）：应当仍然算没清")
    del w.mgr.drivers[ONE]
    if w.ask("GET", "printer", params={"printer": ONE})[0] != 200:
        errs.append("[形状] 驱动还没起来的打印机也要答得出来")
    w.close()

    # 上游出了岔子：回一句话，报错的原话（里面可能有地址）不进回答也不进日志
    w = World(mod)

    def broken(*_):
        raise RuntimeError(f"cannot reach {HOST[ONE]} serial {SERIAL[ONE]}")
    w.mgr.printer_view = broken
    got = w.ask("GET", "printers")
    if got[0] != 502 or set(got[1]) != {"detail"} or any(secret in w.everything() for secret in FORBIDDEN):
        errs.append(f"[日志] 上游读不出来时应当 502 一句话，报错的原话不进回答和日志：{got[0]}")
    w.mgr.store.list = broken  # 连最后那道核对都做不了
    got = w.ask("GET", "me")
    if got[0] != 502 or set(got[1]) != {"detail"} or any(secret in w.everything() for secret in FORBIDDEN):
        errs.append(f"[日志] 最后那道核对做不了时，只看不改的请求应当 502 一句话，报错的原话不进回答和日志：{got}")
    got = w.ask("POST", "light", params={"printer": ONE}, body={"on": True, "reason": "x"})
    if got[0] != 500 or got[1].get("outcome") != "unknown" or any(secret in w.everything() for secret in FORBIDDEN):
        errs.append(f"[日志] 会改东西的请求遇到意料之外的错：应当 500、说明不知道做没做，报错的原话不进回答和日志：{got}")
    w.close()

    # 摄像头
    w = World(mod)
    feed = w.mgr.feeds[ONE]
    feed.coming = [(False, b"GARBLED"), (True, b"\xff\xd8FRESH")]
    status, picture = w.ask("GET", "camera", params={"printer": ONE})
    if status != 200 or not isinstance(picture, mod.Picture) or bytes(picture) != b"\xff\xd8FRESH" or not feed.leased:
        errs.append(f"[旧画面] 摄像头要给新来的、完整的一帧（花的跳过，存着的旧画面不算）：{status} {bytes(picture)[:12] if isinstance(picture, bytes) else picture}")
    if w.ask("GET", "camera", params={"printer": ONE})[0] != 404:
        errs.append("[旧画面] 等不到新的一帧时应当 404，不能拿旧画面充数")
    feed.broken = RuntimeError(f"rtsp://{HOST[ONE]}/live refused")
    if w.ask("GET", "camera", params={"printer": ONE})[0] != 404 or w.ask("GET", "camera", params={"printer": "nope"})[0] != 404:
        errs.append("[旧画面] 摄像头连不上、没有这台打印机，都应当 404")
    if any(secret in w.everything() for secret in FORBIDDEN):
        errs.append("[日志] 摄像头连不上时，地址进了回答或日志")
    w.close()

    # 文件清单
    w = World(mod)
    status, answer = w.ask("GET", "files")
    if status != 200 or (why := differ(answer, {"files": [FILE_A, FILE_B]})):
        errs.append(f"[只算 G-code] /files 与说明不符（新的在前，.stl 的不算）：{status} {why if status == 200 else answer}")
    heads = len(w.page.sent("HEAD", "/file"))
    w.ask("GET", "files")
    if heads != 2 or len(w.page.sent("HEAD", "/file")) != 2:
        errs.append(f"[只算 G-code] 文件大小每个文件只问一次：问了 {heads} 次，再列一遍后共 {len(w.page.sent('HEAD', '/file'))} 次")
    w.farm.owners[("file", B)] = "someone-else"
    w.page.senders[A] = {"not": "a name"}
    got = w.ask("GET", "files")[1]["files"]
    if (got[0]["sent_by"], got[1]["sent_by"]) != (None, "kim"):
        errs.append(f"[谁送的] 文件是谁送的只看「打印」页记在文件上的那一个（sent_by），不看账本；不是字的当没有：{[f['sent_by'] for f in got]}")
    del w.page.senders[A]
    w.page.old = True  # 旧的「打印」页
    status, answer = w.ask("GET", "files")
    if status != 200 or [(f["id"], f["for_printer"]) for f in answer["files"]] != [(A, None), (B, None)]:
        errs.append(f"[只算 G-code] 「打印」页还没有 /api/targets 时，清单应当照出、for_printer 为空：{status} {answer}")
    w.page.down.add("/api/history")
    if w.ask("GET", "files")[0] != 502:
        errs.append("[只算 G-code] 「打印」页连不上时 /files 应当 502")
    w.close()

    # 打印记录
    w = World(mod)
    status, answer = w.ask("GET", "jobs")
    if status != 200 or (why := differ(answer, {"jobs": JOBS})):
        errs.append(f"[记录] /jobs 与说明不符：{status} {why if status == 200 else answer}")
    if any("carried" in line for line in w.logs.lines):
        errs.append("[不该出站] /jobs 的回答里本来就不该带着序列号（usage_key），却靠最后一道涂掉才没出去")
    if [j["id"] for j in w.ask("GET", "jobs", query={"printer": "right-kobra-s1"})[1].get("jobs", [])] != [6]:
        errs.append("[按打印机] /jobs?printer= 没有只给那一台的")
    if [j["id"] for j in w.ask("GET", "jobs", query={"by": "sam"})[1].get("jobs", [])] != [9, 8]:
        errs.append("[记录] /jobs?by= 没有只给那个人开的")
    if [j["id"] for j in w.ask("GET", "jobs", query={"limit": "2"})[1].get("jobs", [])] != [9, 8]:
        errs.append("[记录] /jobs?limit=2 应当给最新的两条")
    if w.ask("GET", "jobs", query={"printer": "nope"})[0] != 404:
        errs.append("[记录] /jobs?printer= 给了不存在的打印机，应当 404")
    for name, most in (("jobs", 200), ("activity", 500)):
        for bad in ("0", str(most + 1), "-1", "ten", "1e2", "99999"):
            if w.ask("GET", name, query={"limit": bad})[0] != 400:
                errs.append(f"[limit] /{name}?limit={bad} 应当 400")
        if w.ask("GET", name, query={"limit": str(most)})[0] != 200:
            errs.append(f"[limit] /{name}?limit={most} 应当可以")

    # 结束时拍的照片
    shots = w.tmp / "loft-photos"
    for query, want in (({}, shots / "8.jpg"), ({"view": "camera"}, shots / "8.jpg")):
        if w.ask("GET", "photo", params={"job": "8"}, query=query) != (200, want):
            errs.append(f"[照片] /jobs/8/photo.jpg {query} 应当是 {want.name}")
    if w.ask("GET", "photo", params={"job": "7"}, query={"view": "top"})[0] != 404:
        errs.append("[俯视图] 俯视的那一张不再给了（launcher.py 只留摄像头的原图）：盘上还留着旧的 7-top.jpg，view=top 也应当 404")
    for job, query, want in (("8", {"view": "top"}, 404), ("9", {}, 404), ("8", {"view": "side"}, 400), ("../outside", {}, 404),
                             ("8.jpg/../../outside", {}, 404), ("", {}, 404), ("7-top", {}, 404)):
        if w.ask("GET", "photo", params={"job": job}, query=query)[0] != want:
            errs.append(f"[照片] /jobs/{job}/photo.jpg {query} 应当 {want}（编号只能是数字，出不了照片目录）")

    # 活动
    w.write("light", ONE, {"on": True})
    status, answer = w.ask("GET", "activity", query={"limit": "5", "by": "print-bot", "printer": "Left Kobra S1", "since": "2026-12-26T00:00:00Z"})
    want = {"at": "2026-12-26T04:00:00Z", "by": "print-bot", "via": "api", "actor": None, "action": "light.set", "printer": "left-kobra-s1",
            "target": None, "detail": "on", "reason": "test run", "ok": True}
    if status != 200 or (why := differ(answer, {"events": [want]})):
        errs.append(f"[活动] /activity 与说明不符：{status} {why if status == 200 else answer}")
    if w.farm.asked[-1] != (5, "print-bot", "left-kobra-s1", 1798243200.0):
        errs.append(f"[活动] 筛选条件没有原样交给账本（打印机换成短名，时刻换成秒）：{w.farm.asked[-1]}")
    w.ask("GET", "activity", query={"printer": "old-printer", "since": "2026-12-26T08:00:00+02:00"})
    if w.farm.asked[-1] != (100, None, "old-printer", 1798264800.0):
        errs.append(f"[活动] 已经不在的打印机也要查得到；带时区的时刻要换对：{w.farm.asked[-1]}")
    if w.ask("GET", "activity", query={"since": "yesterday"})[0] != 400:
        errs.append("[活动] since 读不懂应当 400")
    reads = [name for _, _, name in mod.PATHS if name not in WRITES] + ["files"]
    before = len(w.farm.rows)
    for name in reads:
        w.ask("GET", name, params={"printer": ONE, "job": "8"})
    if len(w.farm.rows) != before:
        errs.append("[活动] 只看不改的请求也被记成了操作")
    w.close()
    return errs


def write_errors(mod):
    """会改东西的请求：原因、暂停继续停止、速度温度风扇灯、板上已清。"""
    errs = []
    bodies = {"speed": {"level": 2}, "temperature": {"heater": "nozzle", "target": 210}, "fan": {"fan": "part", "percent": 50},
              "light": {"on": True}, "print": {"printer": "right-kobra-s1"}}

    def attempt(w, name, **how):
        if name == "files":
            return w.ask("POST", "files", query={"name": "part.gcode", **how.get("query", {})}, raw=GCODE)
        if name == "delete":
            return w.ask("DELETE", "delete", params={"file": A}, query=how.get("query", {}))
        return w.ask("POST", name, params={"file": A} if name == "print" else {"printer": ONE}, query=how.get("extra", {}),
                     body={**bodies.get(name, {}), **how.get("body", {})})

    # 每一个都要写明原因；没写的什么都不做，但要记下来，并且写清是冲着哪台、哪个文件来的
    aimed = {"files": (None, "part.gcode"), "delete": (None, A), "print": ("right-kobra-s1", A)}
    for name in WRITES:
        for case, how in (("没写", {}), ("空的", {"body": {"reason": "  "}, "query": {"reason": " "}}), ("太长", {"body": {"reason": "x" * 201}, "query": {"reason": "x" * 201}}),
                          ("不是字", {"body": {"reason": 5}}), ("带换行", {"body": {"reason": "a\nb"}, "query": {"reason": "a\nb"}})):
            w = World(mod)
            if name != "plate":  # plate 留着：板上记着一条
                w.free(ONE)
            status, answer = attempt(w, name, **how)
            if status != 400 or "reason" not in answer.get("detail", ""):
                errs.append(f"[说明] {name}：原因{case}，应当 400 并说要写原因：{status} {answer}")
            if w.page.changes() or w.mgr.controlled or w.mgr.drivers[ONE].sent or w.page.uploads or (name == "plate" and ONE not in w.mgr.settings["loft_plate"]):
                errs.append(f"[说明] {name}：原因{case}，却已经动手了")
            if [(r["action"], r["ok"], r["reason"]) for r in w.farm.rows] != [(mod.ACTIONS[name], False, None)]:
                errs.append(f"[被拒的也要记] {name}：原因{case}的那一次没有记成一行不成功的操作：{w.farm.rows}")
            elif (w.farm.rows[0]["printer"], w.farm.rows[0]["target"]) != aimed.get(name, ("left-kobra-s1", None)):
                errs.append(f"[被拒的写清对象] {name}：原因{case}的那一行应当写着 {aimed.get(name, ('left-kobra-s1', None))}：{w.farm.rows}")
            w.close()
    w = World(mod)
    attempt(w, "pause", extra={"name": "evil.gcode", "for_printer": "right-kobra-s1"})  # 地址里多带的字，不许进这一行
    w.ask("POST", "pause", params={"printer": "nope"}, body={})
    w.ask("POST", "print", params={"file": "../../etc"}, body={"printer": ["left-kobra-s1"]})
    w.ask("POST", "light", params={"printer": ONE}, raw=b"{not json")
    if [(r["action"], r["printer"], r["target"], r["ok"]) for r in w.farm.rows] != [
            ("print.pause", "left-kobra-s1", None, False), ("print.pause", None, None, False), ("print.start", None, None, False),
            ("light.set", "left-kobra-s1", None, False)]:
        errs.append(f"[被拒的写清对象] 认不出的留空，别处带来的字不算：{w.farm.rows}")
    w.close()
    w = World(mod)
    status, _ = w.write("light", ONE, {"on": True}, reason="x" * 200)
    if status != 200 or w.farm.rows[-1]["reason"] != "x" * 200:
        errs.append("[说明] 200 个字符的原因应当可以，并原样记下")
    if w.ask("POST", "light", params={"printer": ONE}, raw=b"[1, 2]")[0] != 400 or w.ask("POST", "light", params={"printer": ONE}, raw=b"{not json")[0] != 400:
        errs.append("[说明] 内容不是 JSON 对象应当 400")
    if w.ask("POST", "light", params={"printer": ONE}, raw=b'{"reason": "x", "pad": "' + b"x" * 70000 + b'"}', piece=4096)[0] != 413:
        errs.append("[说明] 内容太大应当 413")
    w.close()

    # 暂停、继续、停止：能不能按由上游定，拒绝的原话照转
    w = World(mod)
    for name, want in (("pause", (200, {"ok": True, "message": "Pausing…"})), ("stop", (200, {"ok": True, "message": "Stopping…"})),
                       ("resume", (409, {"detail": "Only works while the printer is paused (it's printing now)."}))):
        if w.write(name, "left-kobra-s1") != want:
            errs.append(f"[按钮] ONE 正在打，{name} 应当是 {want}")
    if w.mgr.controlled != [(ONE, "pause"), (ONE, "stop")] or w.mgr.told != 2:
        errs.append(f"[按钮] 发给上游的应当是 pause、stop 各一次，并让开着的页面马上刷新：{w.mgr.controlled}")
    if w.write("stop", TWO) != (409, {"detail": "Only works while the printer is printing or paused (it's idle now)."}):
        errs.append("[按钮] 空闲的打印机 stop 应当 409，话是上游的原话")
    if w.write("stop", "nope")[0] != 404:
        errs.append("[按钮] 没有这台打印机应当 404")
    want = [("print.pause", "left-kobra-s1", True), ("print.stop", "left-kobra-s1", True), ("print.resume", "left-kobra-s1", False),
            ("print.stop", "right-kobra-s1", False), ("print.stop", None, False)]
    if [(r["action"], r["printer"], r["ok"]) for r in w.farm.rows] != want or {(r["by"], r["via"], r["reason"]) for r in w.farm.rows} != {("print-bot", "api", "test run")}:
        errs.append(f"[ok] 五次操作应当各记一行，成没成照实写：{[(r['action'], r['printer'], r['ok']) for r in w.farm.rows]}")
    w.mgr.control_fails = OSError(f"connect to {HOST[ONE]}:9883 failed, serial {SERIAL[ONE]}")
    status, answer = w.write("pause", ONE)
    if status != 502 or answer.get("outcome") != "unknown" or w.farm.rows[-1]["ok"]:
        errs.append(f"[不知道] 发到一半出了岔子：应当 502、说明不知道做没做、记成不成功：{status} {answer}")
    if [r["detail"] for r in w.farm.rows] != [None] * 5 + ["outcome unknown"]:
        errs.append(f"[活动里分得出] 不知道做没做的那一行，说明里应当写着 outcome unknown；做成的、被拒的都不写：{[r['detail'] for r in w.farm.rows]}")
    if any(secret in w.everything() for secret in FORBIDDEN):
        errs.append("[日志] 上游报错的原话（里面有打印机的地址）进了回答或日志")
    del w.mgr.drivers[ONE]
    if w.write("pause", ONE)[0] != 409:
        errs.append("[按钮] 驱动没起来的打印机应当 409")
    w.close()

    # 账本写不进去：做了的照样说做了，报错的原话不进日志
    w = World(mod)

    def full(*_, **__):
        raise RuntimeError(f"disk full while noting {HOST[ONE]} serial {SERIAL[ONE]}")
    w.farm.record = full
    if w.write("light", ONE, {"on": True})[0] != 200 or any(secret in w.everything() for secret in FORBIDDEN):
        errs.append(f"[日志] 活动记不上时：做成了的仍应当答 200，报错的原话（里面有打印机的地址）不进回答和日志：{w.seen[-1][1:]}")
    w.close()

    # 速度、温度、风扇、灯：发给打印机的报文由 launcher.py 的 order() 写，这里核的是「交给它的东西对不对」
    w = World(mod)
    left = w.mgr.drivers[ONE]
    for name, body, sent, detail in (
            ("speed", {"level": 3}, ("print", "update", {"taskid": "t9", "settings": {"print_speed_mode": 3}}), "Sport"),
            ("temperature", {"heater": "nozzle", "target": 210}, ("tempature", "set", {"type": 0, "target_nozzle_temp": 210, "target_hotbed_temp": 60}), "nozzle 210 °C"),
            ("temperature", {"heater": "bed", "target": 0}, ("tempature", "set", {"type": 1, "target_nozzle_temp": 220, "target_hotbed_temp": 0}), "bed 0 °C"),
            ("fan", {"fan": "aux", "percent": 40}, ("fan", "setSpeed", {"aux_fan_speed_pct": 40}), "aux 40%"),
            ("light", {"on": False}, ("light", "control", {"type": 2, "status": 0, "brightness": 0}), "off"),
            ("light", {"on": True}, ("light", "control", {"type": 2, "status": 1, "brightness": 100}), "on")):
        del left.sent[:]
        got = w.write(name, ONE, body)
        if got != (200, {"ok": True, "message": "Done."}) or left.sent != [sent]:
            errs.append(f"[面板] {name} {body}：应当成功，并发出 {sent}；实际 {got} {left.sent}")
        if (w.farm.rows[-1]["action"], w.farm.rows[-1]["detail"], w.farm.rows[-1]["ok"]) != (mod.ACTIONS[name], detail, True):
            errs.append(f"[面板] {name} {body}：活动里应当写「{detail}」：{w.farm.rows[-1]}")
    # 该拒绝的：范围与时机是 launcher.py 说了算（409，原话）；形状不对是这里说了算（400）。都不许发出任何报文
    for pid, name, body, want, said in (
            (ONE, "speed", {"level": 4}, 409, "The speed must be a whole number from 1 to 3."),
            (TWO, "speed", {"level": 2}, 409, "Nothing is printing."),
            (ONE, "temperature", {"heater": "nozzle", "target": 150}, 409, "Nozzle temperature can't go below 170 °C while a print is running."),
            (ONE, "temperature", {"heater": "nozzle", "target": 301}, 409, "Nozzle temperature must be a whole number from 0 to 300."),
            (ONE, "temperature", {"heater": "bed", "target": 111}, 409, "Bed temperature must be a whole number from 0 to 110."),
            (TWO, "temperature", {"heater": "bed", "target": 60}, 409, "Nothing is printing: from here you can only turn the heating off (0)."),
            (ONE, "fan", {"fan": "part", "percent": 101}, 409, "The fan speed must be a whole number from 0 to 100."),
            (ONE, "speed", {"level": "3"}, 400, "level"), (ONE, "speed", {"level": True}, 400, "level"), (ONE, "speed", {"level": 2.0}, 400, "level"),
            (ONE, "speed", {}, 400, "level"), (ONE, "temperature", {"heater": "chamber", "target": 40}, 400, "nozzle, bed"),
            (ONE, "temperature", {"heater": "nozzle", "target": "210"}, 400, "target"), (ONE, "temperature", {"target": 210}, 400, "heater"),
            (ONE, "fan", {"fan": "box", "percent": 10}, 400, "part, aux"), (ONE, "fan", {"fan": "part", "percent": None}, 400, "percent"),
            (ONE, "light", {"on": "yes"}, 400, "on"), (ONE, "light", {"on": 1}, 400, "on"), (ONE, "light", {}, 400, "on"),
            ("nope", "light", {"on": True}, 404, "No such printer")):
        for drv in w.mgr.drivers.values():
            del drv.sent[:]
        status, answer = w.write(name, pid, body)
        if status != want or said not in answer.get("detail", "") or any(d.sent for d in w.mgr.drivers.values()) or w.farm.rows[-1]["ok"]:
            errs.append(f"[拒绝] {name} {body} 对 {pid}：应当 {want}「{said}」、什么都不发、记成不成功；实际 {status} {answer} {[d.sent for d in w.mgr.drivers.values()]}")
    left.st["busy_with"] = "Calibrating / busy"
    if w.write("fan", ONE, {"fan": "part", "percent": 10}) != (409, {"detail": "The printer is calibrating or busy. Wait until it's done."}):
        errs.append("[拒绝] 校准中调风扇应当 409（launcher.py 的原话）")
    left.st["busy_with"], left.blocked = None, "Not connected to the printer right now."
    del left.sent[:]
    if w.write("light", ONE, {"on": True}) != (409, {"detail": "Not connected to the printer right now."}) or left.sent:
        errs.append(f"[拒绝] 驱动说现在控制不了（没连上）：应当 409、不发报文；发了 {left.sent}")
    left.blocked, left.answer = None, {}
    status, answer = w.write("light", ONE, {"on": True})
    if status != 502 or answer.get("outcome") != "unknown" or "didn't answer" not in answer.get("detail", "") or w.farm.rows[-1]["ok"]:
        errs.append(f"[没回话] 报文发了、打印机没回话：应当 502 并说明不知道做没做：{status} {answer}")
    if w.farm.rows[-1]["detail"] != "on; outcome unknown":
        errs.append(f"[活动里分得出] 打印机没回话的那一行，说明里应当既有改成什么，又有 outcome unknown：{w.farm.rows[-1]}")
    left.answer = Refused(f"The printer refused: bad request from {HOST[ONE]} code {CODE[ONE]}")
    status, answer = w.write("light", ONE, {"on": True})
    if status != 409 or "[hidden]" not in answer.get("detail", "") or any(secret in w.everything() for secret in FORBIDDEN):
        errs.append(f"[泄露] 打印机拒绝时的原话里带着地址和访问码：应当照转这句话，但把那两样涂掉：{status} {answer}")
    left.answer, left.can_panel = {"code": 200}, False
    del left.sent[:]
    if w.write("light", ONE, {"on": True})[0] != 409 or left.sent:
        errs.append(f"[拒绝] 驱动没有面板（launcher.py 没给它装上）：应当 409、不发报文；发了 {left.sent}")
    w.close()

    # 板上已清：与页面上点「已取走」是同一件事
    w = World(mod)
    if w.write("plate", "right-kobra-s1") != (200, {"ok": True, "message": "Done."}) or TWO in w.mgr.settings["loft_plate"] or w.mgr.told != 1:
        errs.append(f"[板上] plate-cleared 之后那条记录应当划掉，并让开着的页面马上刷新：{w.mgr.settings} {w.mgr.told}")
    got = w.ask("GET", "printer", params={"printer": TWO})[1]
    if got.get("plate") is not None or got.get("can", {}).get("start") is not True:
        errs.append("[板上] 划掉之后 plate 应当为空、can.start 为真")
    if w.write("plate", "nope")[0] != 404 or [(r["action"], r["printer"], r["ok"]) for r in w.farm.rows] != [("plate.cleared", "right-kobra-s1", True), ("plate.cleared", None, False)]:
        errs.append(f"[板上] plate-cleared 的两次（一成一败）应当各记一行：{w.farm.rows}")
    w.close()
    return errs


class Gone(Exception):
    """调用方半路断了。真的那一样是 starlette.requests.ClientDisconnect，也是直接继承 Exception，不是 OSError。"""


def crowd_errors(mod):
    """同时上传最多两个（每个先落在容器的临时盘上，最大 200 MB）：第三个当场 409，一个字节都不读；办完、断了，位子都还回去，临时文件不留。"""
    errs, w, read = [], World(mod), []
    left = lambda: sorted(p.name for p in w.tmp.glob("loft-api-*"))  # noqa: E731

    def upload(n, gate=None, cut=False, **headers):
        async def stream():
            read.append(n)
            yield GCODE[:40]
            if gate:
                await gate.wait()
            if cut:
                raise Gone
            yield GCODE[40:]
        ask = mod.Ask({}, {"name": f"part{n}.gcode", "reason": "crowd"}, {"x-printfarm-key": TOKEN, **headers}, stream)
        return w.api.handle(w.mgr, "POST", "files", ask)

    async def crowd():
        go = asyncio.Event()
        two = [asyncio.create_task(upload(n, go)) for n in (1, 2)]
        until = time.monotonic() + 5
        while len(read) < 2 and not any(t.done() for t in two) and time.monotonic() < until:  # 有一个没卡住就结束了的，不等
            await asyncio.sleep(0.005)
        during = w.api.uploading, len(left())
        try:
            third = await asyncio.wait_for(upload(3), 5)  # 第三个的内容不卡，所以放它进来的话也走得完
        except asyncio.TimeoutError:
            third = "一直没有回答", {}
        during += (w.api.uploading,)
        go.set()
        return during, third, await asyncio.gather(*two)
    during, third, two = asyncio.run(crowd())
    if third[0] != 409 or "Two uploads" not in third[1].get("detail", "") or 3 in read or any(u["name"] == "part3.gcode" for u in w.page.uploads):
        errs.append(f"[同时上传] 两个上传还没完，第三个应当当场 409，内容一个字节都不读、不交给收件口：{third} 读过 {read}")
    if [status for status, _ in two] != [200, 200] or during != (2, 2, 2):
        errs.append(f"[同时上传] 头两个都应当办成；卡着的时候在办两个、临时文件两个、第三个被拒之后仍是两个：{during} {two}")
    if w.api.uploading != 0 or left():
        errs.append(f"[同时上传] 都办完之后，在办的应当是 0 个、临时文件不留：{w.api.uploading} {left()}")
    for n in (4, 5, 6):  # 半路断了的：说清楚什么都没存，位子也要还，不然断过两次以后谁都传不了
        status, answer = asyncio.run(upload(n, cut=True))
        if status != 400 or "cut off" not in answer.get("detail", "") or w.api.uploading != 0 or left() or w.page.told[2:]:
            errs.append(f"[同时上传] 半路断了的上传：应当 400、位子还回去、临时文件不留、不留条子：{status} {answer} {w.api.uploading} {left()} {w.page.told[2:]}")
    for _ in range(3):  # 没有内容的也一样要还
        if w.ask("POST", "files", query={"name": "empty.gcode", "reason": "crowd"}, raw=b"")[0] != 400 or w.api.uploading != 0 or left():
            errs.append(f"[同时上传] 没有内容的上传：应当 400、位子还回去、临时文件不留：{w.seen[-1][1:]} {w.api.uploading} {left()}")
    if asyncio.run(upload(7))[0] != 200:
        errs.append("[同时上传] 前面的都办完了，再来一个应当可以")
    del read[:]
    if asyncio.run(upload(8, **{"content-length": str(201 << 20)}))[0] != 413 or read:
        errs.append(f"[太大] 报的大小就超过 200 MB 的，应当当场 413，内容一个字节都不读：读过 {read}")
    w.close()
    return errs


def file_errors(mod):
    """上传、删除，以及编号与文件名的形状。"""
    errs, w = [], World(mod)
    forged = {"x-loft-user": "administrator", "x-api-key": "left-kobra-s1", "content-length": str(len(GCODE))}
    status, answer = w.ask("POST", "files", query={"name": "支架 (v2).gcode", "for_printer": "Right Kobra S1", "reason": "fixture for the wall"}, raw=GCODE, headers=forged)
    new = "20261226-120001-abc123"
    want = {"id": new, "name": "支架 (v2).gcode", "sent_at": "2026-12-26T12:00:01Z", "sent_by": "print-bot", "for_printer": "right-kobra-s1",
            "material": "PLA", "estimate_s": 1230, "size_bytes": len(GCODE)}
    if status != 200 or (why := differ(answer, want)):
        errs.append(f"[上传] 回的应当是这个文件：{status} {why if status == 200 else answer}")
    got = w.page.uploads[0] if w.page.uploads else {"bytes": b"", "headers": {}, "name": None}
    if got["bytes"] != GCODE or got["name"] != "支架 (v2).gcode":
        errs.append("[上传] 交给收件口的内容或文件名与收到的不一样")
    if got["headers"].get("x-api-key") != "right-kobra-s1":
        errs.append(f"[谁送的] 交给收件口的「给哪台」应当来自 for_printer，不是调用方带来的头：{got['headers']}")
    if "x-loft-user" in got["headers"]:
        errs.append(f"[条子] 收件口不信请求头里自称的名字：「是谁送的」不该再放在给它的头里：{got['headers']}")
    notes = lambda: [c for c in w.page.calls if c[1] in ("/api/sender", "/api/files/local")]  # noqa: E731
    if notes() != [("POST", "/api/sender"), ("UPLOAD", "/api/files/local")] or w.page.told != ["print-bot"]:
        errs.append(f"[条子] 上传之前应当先在「打印」页留一张条子、写的是令牌的程序名（不是调用方带来的头），收下之后不再动它：{notes()} {w.page.told}")
    if got.get("by") != "print-bot" or w.page.note is not None:
        errs.append(f"[条子] 收件口取到的条子应当是这个程序的，取完桌上不该还留着一张：{got.get('by')} {w.page.note}")
    if w.farm.owned:
        errs.append(f"[谁送的] 文件归谁记在文件上（收件口的 sent_by），不该再往账本里写：{w.farm.owned}")
    row = w.farm.rows[-1] if w.farm.rows else {}
    if (row.get("action"), row.get("printer"), row.get("target"), row.get("reason"), row.get("ok")) != ("file.upload", "right-kobra-s1", "支架 (v2).gcode", "fixture for the wall", True):
        errs.append(f"[上传] 活动里那一行不对：{row}")
    if list(w.tmp.glob("loft-api-*")):
        errs.append("[上传] 临时文件没有删掉")
    if (waits := [s for method, _, s in w.page.waits if method == "UPLOAD"]) != [180.0]:
        errs.append(f"[等多久] 等收件口答复一个上传，应当肯等 180 秒（它要把最多 200 MB 收完、核过、存好才回话）：{waits}")
    # 文件名：只收看得懂的名字，带路径或引号的一概不收，也不往收件口发
    del w.page.uploads[:], w.page.calls[:]
    for name in ("../../etc/passwd.gcode", "a/b.gcode", "a\\b.gcode", 'x".gcode', "x\r\nX-Api-Key: y.gcode", "model.stl", "model.gcode.exe", "", ".gcode", "x" * 121 + ".gcode"):
        status, _ = w.ask("POST", "files", query={"name": name, "reason": "x"}, raw=GCODE)
        if status != 400 or w.page.calls:
            errs.append(f"[文件名] 文件名 {name!r} 应当 400，而且什么都不往「打印」页发：{status} {w.page.calls}")
            del w.page.calls[:]
    if w.ask("POST", "files", query={"name": "a.gcode", "for_printer": "nope", "reason": "x"}, raw=GCODE)[0] != 404 or w.page.uploads:
        errs.append("[文件名] for_printer 给了不存在的打印机，应当 404")
    if w.ask("POST", "files", query={"name": "a.gcode", "reason": "x"}, raw=b"")[0] != 400:
        errs.append("[文件名] 没有内容的上传应当 400")
    if w.page.told != ["print-bot"] or w.page.note is not None:
        errs.append(f"[条子] 还没走到上传那一步就被拒的（名字不对、没有这台、没内容），不该留下一张没人取的条子：{w.page.told[1:]}")
    # 收件口不收的（别的机型）：原话转回去
    del w.page.told[:]
    status, answer = w.ask("POST", "files", query={"name": "other.gcode", "reason": "x"}, raw=b"; printer_model = Something Else\nG28\n")
    if status != 400 or "not for the Anycubic Kobra S1" not in answer.get("detail", "") or w.farm.rows[-1]["ok"]:
        errs.append(f"[上传] 别的机型的 G-code：应当 400 并把收件口的话转回去：{status} {answer}")
    if w.page.told != ["print-bot", None]:
        errs.append(f"[收回条子] 被收件口拒掉的那一次：留过条子，就要再去收回一次（与网页上 Send 没送成时一样）：{w.page.told}")
    w.page.down.add("inbox")
    del w.page.told[:]
    status, answer = w.ask("POST", "files", query={"name": "a.gcode", "reason": "x"}, raw=GCODE)
    if status != 502 or answer.get("outcome") != "not_sent":
        errs.append(f"[上传] 收件口连不上：应当 502 并说明什么都没存：{status} {answer}")
    if w.page.told != ["print-bot", None] or w.page.note is not None:
        errs.append(f"[收回条子] 文件没送到收件口：条子还在桌上，要收回，不然它会落到下一个人的文件上：{w.page.told} 桌上：{w.page.note}")
    w.page.down.clear()
    w.page.silent.add("inbox")
    before = len(w.page.sent("UPLOAD", ""))
    del w.page.told[:]
    status, answer = w.ask("POST", "files", query={"name": "a.gcode", "reason": "x"}, raw=GCODE)
    if status != 502 or answer.get("outcome") != "unknown" or len(w.page.sent("UPLOAD", "")) != before + 1:
        errs.append(f"[上传] 发出去没等到回答：应当 502、说明不知道存没存、不重发：{status} {answer}")
    if w.page.told != ["print-bot", None]:
        errs.append(f"[收回条子] 发出去没等到回答：不知道条子被取走没有，也要去收回一次：{w.page.told}")
    w.page.silent.clear()
    # 条子留不上（「打印」页不收）：文件照送，只是没有人名；回答里也不许凭空写上名字
    w.page.deaf = True
    del w.page.told[:]
    before = len(w.page.uploads)
    status, answer = w.ask("POST", "files", query={"name": "quiet.gcode", "reason": "x"}, raw=GCODE)
    if status != 200 or answer.get("sent_by") is not None or len(w.page.uploads) != before + 1 or w.page.uploads[-1]["by"] is not None or w.page.told != ["print-bot"]:
        errs.append(f"[条子] 条子留不上：文件照送（200），文件上没有人名：{status} {answer} {w.page.told}")
    for deaf, want in ((True, None), (False, "print-bot")):  # 存好之后问不到清单：回答是自己拼的
        w.page.deaf = deaf
        w.page.down.add("/api/history")
        status, answer = w.ask("POST", "files", query={"name": "alone.gcode", "reason": "x"}, raw=GCODE)
        if status != 200 or answer.get("sent_by") != want:
            errs.append(f"[谁送的] 存好之后问不到清单时，回答里的 sent_by 应当是 {want}（条子{'没' if deaf else ''}留上）：{status} {answer}")
        w.page.down.clear()
    w.close()

    # 没人给 tell 的（只有测试里会这样）：照样能上传，只是没有人名
    w = World(mod)
    w.api = mod.Api(w.house, w.farm, w.env, **{k: v for k, v in w.more.items() if k != "tell"})
    status, answer = w.ask("POST", "files", query={"name": "plain.gcode", "reason": "x"}, raw=GCODE)
    if status != 200 or answer.get("sent_by") is not None or w.page.told:
        errs.append(f"[条子] 没有 tell 时上传应当照常（200），没有人名：{status} {answer}")
    w.close()

    # 大小：先看报的大小，再边收边数
    w = World(mod, PRINTFARM_MAX_UPLOAD_MB="1")
    big = GCODE + b"G1 X1\n" * 200000
    for case, headers in (("报了大小", {"content-length": str(len(big))}), ("没报大小", {}), ("报小了", {"content-length": "10"})):
        status, _ = w.ask("POST", "files", query={"name": "big.gcode", "reason": "x"}, raw=big, headers=headers, piece=65536)
        if status != 413 or w.page.uploads or list(w.tmp.glob("loft-api-*")) or w.page.told:
            errs.append(f"[太大] 超过上限的上传（{case}）应当 413、不交给收件口、不留临时文件、不留条子：{status} {w.page.told}")
    w.close()
    errs += crowd_errors(mod)

    # 删除
    w = World(mod)
    if w.ask("DELETE", "delete", params={"file": B}, query={"reason": "wrong part"}) != (200, {"ok": True, "message": "Deleted bracket_v2.gcode."}):
        errs.append("[删除] 删一个在清单里的文件应当成功")
    if w.page.changes() != [("DELETE", f"/api/jobs/{B}")] or B in w.page.jobs:
        errs.append(f"[删除] 应当恰好给「打印」页发一个 DELETE：{w.page.changes()}")
    row = w.farm.rows[-1]
    if (row["action"], row["target"], row["reason"], row["ok"]) != ("file.delete", "bracket_v2.gcode", "wrong part", True):
        errs.append(f"[删除] 活动里那一行不对：{row}")
    del w.page.calls[:]
    for file, want in ((B, 404), (STL, 404), ("20261226-999999-ffffff", 404)):
        if w.ask("DELETE", "delete", params={"file": file}, query={"reason": "x"})[0] != want or w.page.changes():
            errs.append(f"[删除] 清单里没有 {file}（或它不是送来的 G-code）：应当 {want}，不发 DELETE")
    # 编号的形状：不是那个样子的，一个请求都不往「打印」页发
    del w.page.calls[:]
    tricks = ("..", "../settings", f"{A}/../../settings", f"{A}/..", f"{A}%2F..", f"{A}?printer=d1", f"{A}#", A.upper(), A[:-1], A + "0", " " + A,
              A + "\n", "20261226-063047-05a9aG", "", "x")
    for file in tricks:
        got = (w.ask("DELETE", "delete", params={"file": file}, query={"reason": "x"})[0], w.write("print", file=file, body={"printer": "right-kobra-s1"})[0])
        if got != (400, 400) or w.page.calls:
            errs.append(f"[编号] 文件编号 {file!r} 应当 400，而且什么都不往「打印」页发：{got} {w.page.calls}")
            del w.page.calls[:]
    w.page.silent.add(f"/api/jobs/{A}")
    status, answer = w.ask("DELETE", "delete", params={"file": A}, query={"reason": "x"})
    if status != 502 or answer.get("outcome") != "unknown" or len(w.page.changes()) != 1:
        errs.append(f"[删除] DELETE 发出去没等到回答：应当 502、说明不知道删没删、不重发：{status} {answer}")
    w.close()
    return errs


def print_errors(mod):
    """开打。"""
    errs = []

    def world(start="ok", free=(ONE, TWO)):
        w = World(mod)
        for pid in free:
            w.free(pid)
        w.page.start = start
        return w

    def start(w, pid=ONE, file=A, **how):
        return w.write("print", file=file, body={"printer": w.mgr.store.get(pid).name if pid in (ONE, TWO) else pid}, **how)

    # 成：点名发给要的那一台（ONE 在「打印」页那边排第二，不点名就会落到右边那台），只发一次，归在这个程序名下
    w, noted = world(), []
    w.page.on_start = lambda: noted.append(w.farm.running.get(ONE))
    got = start(w, ONE, reason="bracket for the camera")
    if noted != ["print-bot"]:
        errs.append(f"[先记后发] 「开始」到「打印」页的那一刻，「这一次是谁开的」应当已经记下（打印机一报出任务站点就去认领，晚了就认不到）：{noted}")
    if got != (200, {"ok": True, "message": "Started clip_set1_v6.gcode on Left Kobra S1."}):
        errs.append(f"[哪一台] 两台都空着，在 ONE 上开打应当成功：{got}")
    if w.page.started != [(THEIR[ONE], A)]:
        errs.append(f"[哪一台] 「开始」应当恰好发一次、发给 ONE（{THEIR[ONE]}）：{w.page.started}")
    if w.page.changes() != [("POST", f"/api/printer/bed-clear?printer={THEIR[ONE]}"), ("POST", f"/api/jobs/{A}/print?printer={THEIR[ONE]}")]:
        errs.append(f"[哪一台] 发给「打印」页的应当是：先对 ONE 说床面已清，再开打，各一次，地址里都点着 ONE：{w.page.changes()}")
    if (waits := [s for method, path, s in w.page.waits if path.endswith("/print")]) != [600.0]:
        errs.append(f"[等多久] 等「打印」页答复开打，应当肯等 600 秒（它要先把文件传给打印机）：{waits}")
    if w.farm.running.get(ONE) != "print-bot" or w.farm.running.get(TWO) or w.farm.cleared:
        errs.append(f"[算在谁名下] 从 API 开的这一次应当记在这个程序名下（set_running），开成了就不该收回：{w.farm.running} {w.farm.cleared}")
    row = w.farm.rows[-1]
    if (row["action"], row["printer"], row["target"], row["reason"], row["ok"]) != ("print.start", "left-kobra-s1", "clip_set1_v6.gcode", "bracket for the camera", True):
        errs.append(f"[哪一台] 活动里那一行不对：{row}")
    # 刚发过：PrintFloor 还没看到打印机动起来，再来一次不能再发
    got = start(w, ONE, file=B)
    if got[0] != 409 or "This one was not sent" not in got[1].get("detail", "") or len(w.page.started) != 1 or len(w.page.starts()) != 1:
        errs.append(f"[刚发过] 刚给这台发过「开始」，90 秒内再来应当 409、说明这一次没发：{got} {w.page.started}")
    if start(w, TWO, file=B)[0] != 200 or w.page.started[-1] != (THEIR[TWO], B):
        errs.append("[刚发过] 另一台不受影响")
    w.now[0] += 91
    if start(w, ONE, file=B)[0] != 200:
        errs.append("[刚发过] 过了 90 秒（状态仍是空闲）应当可以再发")
    w.close()

    # 90 秒跟着这台打印机，也跟着它的地址：删掉再照原来的地址加回来（编号是新的），刚开过就换了地址（编号没变），都接着挡
    def added_again(w):
        old = w.mgr.store.get(ONE)
        w.mgr.cfgs[w.mgr.cfgs.index(old)] = types.SimpleNamespace(**{**vars(old), "id": "added-again"})
        w.mgr.drivers["added-again"] = w.mgr.drivers.pop(ONE)

    def moved(w):
        w.mgr.store.get(ONE).host = w.page.printers[1]["ip"] = "192.0.2.77"
    for case, change in (("删掉又照原来的地址加回来", added_again), ("换了地址", moved)):
        w = world()
        start(w, ONE)
        change(w)
        w.now[0] += 89
        got = start(w, "left-kobra-s1", file=B)
        if got[0] != 409 or "This one was not sent" not in got[1].get("detail", "") or len(w.page.starts()) != 1:
            errs.append(f"[同一台] 刚开过的那台{case}，90 秒内再来：应当 409、不发：{got} {w.page.starts()}")
        w.now[0] += 2
        if start(w, "left-kobra-s1", file=B)[0] != 200:
            errs.append(f"[同一台] 刚开过的那台{case}：过了 90 秒应当可以再开")
        w.close()

    # 点名写了两处（地址里、内容里），路上丢了哪一处都还是那一台。右边那台刚有人在「打印」页上说过床面已清：这时发错台就真的开错了
    for lost, what in (("address", "地址里的 ?printer="), ("type", "Content-Type（内容因此没人读）")):
        w = world()
        w.page.bed_clear[THEIR[TWO]], w.page.loses = True, lost
        got = start(w, ONE)
        if got[0] != 200 or w.page.started != [(THEIR[ONE], A)]:
            errs.append(f"[两处点名] 路上丢了{what}，「开始」仍应当到 ONE（{THEIR[ONE]}）：{got} {w.page.started}")
        w.close()

    # 「打印」页要先把文件传给打印机，回话可能在几分钟之后。90 秒从答复调用方的那一刻算：拿到「不知道」马上重试的，不许再发一次
    # 最后一栏：那一次的「开始」到了打印机没有（传文件时断了、打印机不收文件的没到，可这边分不出来，一样当不知道）
    for mode, takes, waited, want, came in (("cut", 95, 95, "unknown", True), ("silent", 0, 600, "unknown", True), ("unanswered", 95, 95, "unknown", True), ("no_reply", 95, 95, "unknown", True),
                                            ("gone", 95, 95, "unknown", False), ("rejected", 95, 95, "unknown", False), ("ok", 95, 95, None, True)):
        w = world(mode)
        w.page.takes, before, only = takes, w.now[0], [(THEIR[ONE], A)] if came else []
        status, answer = start(w, ONE)
        if (status, answer.get("outcome"), w.now[0] - before) != (502 if want else 200, want, waited):
            errs.append(f"[从答复算] {mode}，{takes} 秒：应当在 {waited} 秒后答 {502 if want else 200} {want}：{status} {answer} {w.now[0] - before}")
        w.page.start, w.page.takes = "ok", 0
        for later in (0, 89):  # 马上重试；答复之后第 89 秒再试
            w.now[0] += later
            got = start(w, ONE, file=B)
            if got[0] != 409 or w.page.started != only or len(w.page.starts()) != 1:
                errs.append(f"[从答复算] {mode}，等了 {waited} 秒才答复；答复之后 {later} 秒再来，应当 409，到「打印」页的开打仍是一次：{got} {w.page.started}")
                break
        w.now[0] += 2
        if start(w, ONE, file=B)[0] != 200:
            errs.append(f"[从答复算] {mode}：答复之后过了 90 秒（状态仍是空闲），应当可以再发")
        w.close()

    # 上一次的文件还在往打印机传：这里看不出来（状态仍是空闲、can.start 仍为真，README 里照实写着），由「打印」页当场拒绝；打印机只收到一次
    def still_flying(case, w, file):
        """这时从 API 再开一次 file：应当 409、说清楚这一次没开，等传完了打印机只收到先前那一次。"""
        view = w.ask("GET", "printer", params={"printer": ONE})[1]
        if (view.get("state"), view.get("can", {}).get("start"), w.page.started) != ("idle", True, []):
            errs.append(f"[还在传] {case}：这一段里状态应当仍是空闲、can.start 仍为真（与说明一致）：{view.get('state')} {view.get('can')} {w.page.started}")
        status, answer = start(w, ONE, file=file)
        w.now[0] += 2000
        said = answer.get("detail", "")
        if status != 409 or "Another start is still on its way" not in said or "Nothing was started" not in said or w.farm.rows[-1]["detail"] or len(w.page.started) != 1:
            errs.append(f"[还在传] {case}：应当 409，说明上一次还在路上、这一次没开；打印机恰好收到一次「开始」：{status} {answer} {w.farm.rows[-1]} {w.page.started}")
        return w.page.started
    w = world()
    w.page.takes = 240
    w.page.web(THEIR[ONE], B)
    w.now[0] += 30
    if (got := still_flying("有人在网页上开了，文件还在传", w, A)) != [(THEIR[ONE], B)]:
        errs.append(f"[还在传] 打印机收到的应当是网页上开的那一次：{got}")
    w.close()
    w = world()
    w.page.takes, before = 1050, w.now[0]
    status, answer = start(w, ONE)
    if (status, answer.get("outcome"), w.now[0] - before, w.farm.rows[-1]["detail"]) != (502, "unknown", 600, "outcome unknown"):
        errs.append(f"[从答复算] 文件要传 1050 秒：应当在 600 秒后答 502 unknown，活动里写明不知道：{status} {answer} {w.now[0] - before} {w.farm.rows[-1]}")
    w.now[0] += 91
    if (got := still_flying("上一次 600 秒后答了「不知道」，又过了 90 秒，文件还在传", w, B)) != [(THEIR[ONE], A)]:
        errs.append(f"[还在传] 打印机收到的应当是先前那一次：{got}")
    w.close()
    # 网页上刚开过，打印机收下了却还报着空闲：这一段也由「打印」页挡（API 自己的 90 秒只记 API 开过的）；过了就能开
    w = world()
    w.page.web(THEIR[ONE], B)
    w.now[0] += HOLD - 1
    status, answer = start(w, ONE)
    if status != 409 or "less than 90 s ago" not in answer.get("detail", "") or "Nothing was started" not in answer["detail"] or w.page.started != [(THEIR[ONE], B)] \
            or w.farm.running.get(ONE) == "print-bot" or "outcome" in answer:
        errs.append(f"[还在传] 网页上开过才 {HOLD - 1} 秒：应当 409、说明这一次没开、不记成它开的：{status} {answer} {w.page.started} {w.farm.running}")
    w.now[0] += 2
    if start(w, ONE)[0] != 200 or w.page.started != [(THEIR[ONE], B), (THEIR[ONE], A)]:
        errs.append(f"[还在传] 网页上开过 {HOLD + 1} 秒、打印机仍报空闲：应当可以开（被挡的那一次不算开过）：{w.page.started}")
    w.close()

    # 不许开打的几种：一个会改东西的请求都不发给「打印」页
    def refused(case, tag, prepare, said, shown=False):
        w = world()
        prepare(w)
        status, answer = start(w, ONE)
        if status != 409 or said not in answer.get("detail", "") or w.page.changes() or w.farm.running.get(ONE) == "print-bot":
            errs.append(f"[{tag}] {case}：应当 409「{said}」，什么都不发：{status} {answer} {w.page.changes()}")
        if w.ask("GET", "printer", params={"printer": ONE})[1].get("can", {}).get("start") is not shown:
            errs.append(f"[{tag}] {case}：can.start 应当为 {shown}")
        if (w.farm.rows[-1]["action"], w.farm.rows[-1]["ok"]) != ("print.start", False):
            errs.append(f"[被拒的也要记] {case}：这一次应当记成不成功")
        w.close()
    refused("板上的零件没拿走", "板上", lambda w: w.mgr.settings["loft_plate"].update({ONE: {"job": "x", "result": "finished", "since": 1.0}}), "not been confirmed empty")
    refused("板上那条没有结果", "板上", lambda w: w.mgr.settings["loft_plate"].update({ONE: {"job": "x", "result": None, "since": 1.0}}), "not been confirmed empty")
    refused("正在打", "在忙", lambda w: w.mgr.drivers[ONE].st.update(state="printing"), "printing now")
    refused("暂停着", "在忙", lambda w: w.mgr.drivers[ONE].st.update(state="paused"), "paused now")
    refused("在屏幕上做校准", "校准", lambda w: w.mgr.drivers[ONE].st.update(busy_with="Calibrating / busy"), "calibrating or busy")
    refused("任务里的调平", "校准", lambda w: setattr(w.mgr.drivers[ONE]._state, "sub_state", "leveling"), "calibrating or busy")
    refused("在忙，而驱动没有面板可问", "校准", lambda w: (setattr(w.mgr.drivers[ONE], "can_panel", False), w.mgr.drivers[ONE].st.update(busy_with="Calibrating / busy")), "calibrating or busy")
    refused("掉线", "掉线", lambda w: w.mgr.drivers[ONE].st.update(connection="offline"), "offline")
    refused("还在连", "掉线", lambda w: w.mgr.drivers[ONE].st.update(connection="connecting"), "offline")
    refused("状态未知", "在忙", lambda w: w.mgr.drivers[ONE].st.update(state="error"), "not known")
    # 这两种 PrintFloor 这边看不出来（can.start 仍为真），到开打时问了「打印」页才知道
    refused("「打印」页那边没有这台", "哪一台", lambda w: w.page.printers.pop(1), "does not have this printer", shown=True)
    refused("「打印」页那边有两台同地址的", "哪一台", lambda w: w.page.printers.append({"id": "d42", "name": "copy", "ip": HOST[ONE]}), "does not have this printer", shown=True)
    refused("「打印」页给的编号不像编号（它要放进地址里）", "哪一台", lambda w: w.page.printers[1].update(id=f"{THEIR[TWO]}&x="), "does not have this printer", shown=True)

    # 床面确认那一步等的那一会儿里，别处开了打：再看一眼，不发
    w = world()
    w.page.on_bed_clear = lambda: w.mgr.drivers[ONE].st.update(state="preparing")
    status, answer = start(w, ONE)
    if status != 409 or "preparing now" not in answer.get("detail", "") or w.page.starts() or w.farm.running.get(ONE) == "print-bot":
        errs.append(f"[再看一眼] 床面确认之后、发「开始」之前状态变了：应当 409、不发、不记成他开的：{status} {answer} {w.page.starts()}")
    w.close()

    w = world()
    for file, body, want in ((B.replace("d", "e"), {"printer": "left-kobra-s1"}, 404), (STL, {"printer": "left-kobra-s1"}, 404), (A, {"printer": "nope"}, 404),
                             (A, {}, 400), (A, {"printer": 5}, 400), (A, {"printer": ""}, 400)):
        status, _ = w.write("print", file=file, body=body)
        if status != want or w.page.changes():
            errs.append(f"[哪一台] 开打 {file} {body}：应当 {want}，什么都不发：{status} {w.page.changes()}")
    w.close()

    # 发出去以后没等到回答 / 等到的是「打印机没回话」/「打印」页说半路出了岔子（打印机明确不收文件的也是这样答）：不知道开没开。
    # 不重发，回 502，规矩只说一句：不要再发。不许叫人「先看状态、没开再发」：文件还在传的时候状态就是空闲
    for mode, came in (("silent", 1), ("unanswered", 1), ("no_reply", 1), ("gone", 0), ("rejected", 0)):
        w = world(mode)
        status, answer = start(w, ONE)
        said = answer.get("detail", "")
        if status != 502 or answer.get("outcome") != "unknown" or any(x not in said for x in ("not known whether the print started", "Do not send the start again", "idle does not mean that it failed")):
            errs.append(f"[不知道] 「开始」发出去以后（{mode}）：应当 502，说明不知道开没开、不要再发、状态是空闲也不等于没开：{status} {answer}")
        if w.farm.rows[-1]["detail"] != "outcome unknown":
            errs.append(f"[活动里分得出] （{mode}）不知道开没开的那一行，说明里应当写着 outcome unknown：{w.farm.rows[-1]}")
        if len(w.page.starts()) != 1 or len(w.page.started) != came:
            errs.append(f"[只发一次] 「开始」发出去以后（{mode}）不许重发：发了 {len(w.page.starts())} 次")
        if w.farm.rows[-1]["ok"] or w.farm.running.get(ONE) != "print-bot" or w.farm.cleared:
            errs.append(f"[不知道] （{mode}）这一次应当记成不成功；万一真开了，要算在这个程序名下，所以不许收回：{w.farm.rows[-1]} {w.farm.running} {w.farm.cleared}")
        if start(w, ONE)[0] != 409 or len(w.page.starts()) != 1:
            errs.append(f"[只发一次] （{mode}）结果不明之后马上再来，应当 409、不发")
        w.close()
    # 发出去以后这边自己出了岔子（不是没连上、也不是没回话）：一样是不知道，90 秒内也不许再发
    w = world()
    w.page.on_start = lambda: 1 / 0
    status, answer = start(w, ONE)
    w.page.on_start = None
    if "Do not send the start again" not in answer.get("detail", ""):
        errs.append(f"[不知道] 发「开始」的半路出了意料之外的岔子：也应当说不要再发：{answer}")
    if status != 502 or answer.get("outcome") != "unknown" or start(w, ONE)[0] != 409 or len(w.page.starts()) != 1:
        errs.append(f"[从答复算] 发「开始」的半路出了意料之外的岔子：应当 502 不知道，马上再来 409、不再发：{status} {answer} {w.page.starts()}")
    w.close()
    # 回了 200，但没有明明白白的 ok: true：不算开成，照「不知道」办
    for odd in (b'{"ok": false}', b"{}", b"[]", b"", b"<html>", b'{"ok": "true"}', b'{"ok": 1}', b"true"):
        w = world("odd")
        w.page.odd = odd
        status, answer = start(w, ONE)
        if status != 502 or answer.get("outcome") != "unknown" or w.farm.rows[-1]["ok"] or w.farm.cleared or start(w, ONE)[0] != 409 or len(w.page.starts()) != 1:
            errs.append(f"[不算开成] 「打印」页回 200、内容是 {odd!r}：应当 502 不知道、记成不成功、不收回意向、马上再来 409：{status} {answer}")
        w.close()
    # 确定没开的：连不上（没发出去）、打印机或「打印」页当场拒绝。说明没开，可以马上再试
    for mode, want, down in (("ok", 502, "/print"), ("not_ready", 409, None), ("http", 409, None), ("was_busy", 409, None), ("no_answer", 409, None), ("moved", 409, None),
                             ("refused", 409, None), ("ok", 502, "/api/printer/bed-clear"),
                             ("ok", 502, "/api/history"), ("ok", 502, "/api/settings")):
        w = world(mode)
        if down:
            w.page.down.add(down)
        status, answer = start(w, ONE)
        if status != want or w.page.started or (want == 502 and answer.get("outcome") != "not_sent") or "Nothing was" not in answer.get("detail", ""):
            errs.append(f"[没开] {mode} / 连不上 {down}：应当 {want}，并说明什么都没开：{status} {answer}")
        if mode in REFUSALS and answer.get("detail") != REFUSALS[mode]:
            errs.append(f"[没开] {mode}：应当说清出了什么事、接下来先做什么：{answer}")
        if w.farm.rows[-1]["ok"] or w.farm.rows[-1]["detail"]:
            errs.append(f"[活动里分得出] {mode} / 连不上 {down}：确定没开的那一行应当是不成功，而且不写 outcome unknown：{w.farm.rows[-1]}")
        if len(w.page.starts()) > 1:
            errs.append(f"[只发一次] {mode} / 连不上 {down}：不许重发")
        if down not in (None, "/print") and (w.farm.running.get(ONE) == "print-bot" or w.farm.cleared):
            errs.append(f"[没开] 连不上 {down}：还没走到发「开始」那一步，不该记成他开的，也没有东西要收回：{w.farm.cleared}")
        if down in (None, "/print") and (w.farm.cleared != [(ONE, "print-bot")] or w.farm.running.get(ONE)):
            errs.append(f"[收回意向] {mode} / 连不上 {down}：确定没开成，「是谁开的」那一笔应当收回（clear_running，这一台、这个程序），"
                        f"不然十分钟内有人在打印机上开打会算到它头上：{w.farm.cleared} {w.farm.running}")
        w.page.down.clear()
        w.page.start = "ok"
        if start(w, ONE)[0] != 200:
            errs.append(f"[没开] {mode} / 连不上 {down}：确定没开的，修好之后应当可以马上再试")
        w.close()
    # 开打的请求到的那一刻，文件没了（4xx，收回）/「打印」页说它没有这台了（503：没开，可以再试；但它答的是 5xx，意向留着）
    for case, gone, want, cleared in (("文件刚被删了", lambda w: w.page.jobs.pop(A), 404, [(ONE, "print-bot")]),
                                      ("「打印」页刚丢了这台", lambda w: w.page.bed_clear.pop(THEIR[ONE]), 409, [])):
        w = world()
        w.page.on_start = lambda w=w, gone=gone: gone(w)
        status, answer = start(w, ONE)
        if status != want or w.page.started or (want == 409 and "Nothing was started" not in answer.get("detail", "")):
            errs.append(f"[没开] {case}：应当 {want}，并说明什么都没开：{status} {answer}")
        if w.farm.cleared != cleared or (w.farm.running.get(ONE) == "print-bot") is bool(cleared):
            errs.append(f"[收回意向] {case}：「打印」页答 4xx 的收回、答 5xx 的不收回（与网页那边同一条线）：{w.farm.cleared} {w.farm.running}")
        w.page.on_start = None
        w.page.jobs.setdefault(A, entry(A, "2026-12-26 06:00", "clip_set1_v6.gcode", "4h 10m 0s", "70.00"))
        w.page.bed_clear.setdefault(THEIR[ONE], False)
        if start(w, ONE)[0] != 200:
            errs.append(f"[没开] {case}：确定没开的，之后应当可以马上再试")
        w.close()
    w = world()
    w.page.silent.add("/api/printer/bed-clear")
    status, answer = start(w, ONE)
    if status != 502 or answer.get("outcome") != "not_sent" or w.page.starts():
        errs.append(f"[没开] 床面确认那一步没等到回答：还没有东西发给打印机，应当说明没开：{status} {answer}")
    w.close()
    for code in (400, 403, 409, 503):  # 「打印」页答了话，但没收床面确认：到此为止，「开始」一次都不许发
        w = world()
        w.page.no_bed = code
        status, answer = start(w, ONE)
        if status != 502 or answer.get("outcome") != "not_sent" or w.page.starts() or w.farm.running.get(ONE) == "print-bot":
            errs.append(f"[床面没认] 「打印」页对床面确认回 {code}：应当 502 说明没开、不发「开始」、不记成他开的：{status} {answer} {w.page.starts()}")
        w.page.no_bed = None
        if start(w, ONE)[0] != 200:
            errs.append(f"[床面没认] 回 {code} 的那一次什么都没开，之后应当可以马上再试")
        w.close()

    # 两个请求同时要在同一台上开打（同一个程序的、两个程序各一个的；中间那台被删掉又照原来的地址加回来的）：只办一个，另一个马上被拒
    for part, second_key, again in (("/api/history", TOKEN, None), ("/print", TOKEN, None), ("/api/history", TOKEN_2, None), ("/print", TOKEN_2, None), ("/print", TOKEN, added_again)):
        w = world()
        gate = w.page.hold[part] = threading.Event()

        async def both():
            first = asyncio.create_task(w.go("POST", "print", params={"file": A}, body={"printer": "left-kobra-s1", "reason": "one"}))
            while not w.page.reached.get(part, threading.Event()).is_set() and not first.done():  # 没走到那一步就结束了的，不等
                await asyncio.sleep(0.005)
            w.page.hold.clear()  # 只卡住第一个
            if again:
                again(w)
            try:
                second = await asyncio.wait_for(w.go("POST", "print", params={"file": B}, body={"printer": "left-kobra-s1", "reason": "two"}, key=second_key), 1.0)
            except asyncio.TimeoutError:
                second = ("没有马上回答", {})
            gate.set()
            return await first, second
        first, second = asyncio.run(both())
        if first[0] != 200 or second[0] != 409 or len(w.page.started) != 1 or len(w.page.starts()) != 1:
            errs.append(f"[并发{'，删了又加' if again else '' if second_key == TOKEN else '，两个程序'}] 第一个卡在 {part} 时第二个到了：应当第一个成、第二个马上 409、只发一次「开始」："
                        f"{first[0]} {second[0]} {w.page.started} {w.page.starts()}")
        w.close()
    for lead in range(4):  # 两个请求一起到，第二个晚 0–3 拍：核「有没有人占着」和占上之间不能让出去，让一拍两个就都过了
        w = world()

        async def together():
            async def after(steps, *args, **more):
                for _ in range(steps):
                    await asyncio.sleep(0)
                return await w.go(*args, **more)
            return await asyncio.gather(*(after(steps, "POST", "print", params={"file": file}, body={"printer": "left-kobra-s1", "reason": "at once"}) for steps, file in ((0, A), (lead, B))))
        both_said = asyncio.run(together())
        if sorted(status for status, _ in both_said) != [200, 409] or len(w.page.starts()) != 1:
            errs.append(f"[同时到] 两个开打的请求一起到（第二个晚 {lead} 拍）：应当一个成、一个 409、只发一次「开始」：{both_said} {w.page.starts()}")
        w.close()
    return errs


def door_errors(mod):
    """「打印」页的门（print_page.py 的 Door）：这里去问那一页的每一种请求都带门钥匙，交给收件口的不带；手里没有钥匙时不装作成功。"""
    errs, w, theirs = [], World(mod), {"x-loft-gate": "from-the-caller"}  # 调用方自己带来的那个头不许传过去
    w.free(ONE)
    w.ask("GET", "files", headers=theirs)  # 清单：/api/history、/api/targets、/api/senders，再逐个问大小（HEAD）
    w.ask("POST", "files", query={"name": "door.gcode", "reason": "door check"}, raw=GCODE, headers={"content-length": str(len(GCODE)), **theirs})
    w.write("print", file=A, body={"printer": w.mgr.store.get(ONE).name}, headers=theirs)  # 床面确认，再开打
    w.ask("DELETE", "delete", params={"file": B}, query={"reason": "door check"}, headers=theirs)

    def kind(method, path):
        path = path.split("?")[0]
        if path.startswith("/api/jobs/"):
            path = "/api/jobs/…" + ("/" + path.split("/")[4] if path.count("/") > 3 else "")
        return method, path
    seen = {kind(m, p) for m, p, _ in w.page.knocks}
    want = {("GET", "/api/history"), ("GET", "/api/targets"), ("GET", "/api/senders"), ("HEAD", "/api/jobs/…/file"), ("GET", "/api/settings"),
            ("POST", "/api/printer/bed-clear"), ("POST", "/api/jobs/…/print"), ("DELETE", "/api/jobs/…")}
    if w.page.barred:
        errs.append(f"[门钥匙] 到「打印」页的请求没带对门钥匙（那一页会回 403）：{sorted({kind(m, p) for m, p in w.page.barred})}")
    elif seen != want:
        errs.append(f"[门钥匙] 这条检查应当把到「打印」页的每一种请求都走到（清单、大小、哪台对哪台、床面确认、开打、删除），实际走到的不一样：{sorted(seen ^ want)}")
    if w.page.spilled or len(w.page.uploads) != 1:
        errs.append(f"[门钥匙] 门钥匙只给「打印」页；交给收件口的那一个请求不带：带了 {len(w.page.spilled)} 次，上传了 {len(w.page.uploads)} 次")
    if DOOR in w.everything():
        errs.append("[门钥匙] 门钥匙出现在回答或日志里")
    w.close()
    # 办不成的时候说的话里也不许有它：每一种请求连不上、不回话，各走一遍（钥匙不对的在下面）
    listing, printing = ("GET", "files", {}), ("POST", "print", {"params": {"file": A}, "body": {"printer": ONE, "reason": "door check"}})
    for path, (method, name, how) in {
            "/api/history": listing, "/api/targets": listing, "/file": listing, "/api/settings": printing, "/api/printer/bed-clear": printing,
            "/print": printing, f"/api/jobs/{B}": ("DELETE", "delete", {"params": {"file": B}, "query": {"reason": "door check"}}),
            "inbox": ("POST", "files", {"query": {"name": "door.gcode", "reason": "door check"}, "raw": GCODE})}.items():
        for case in ("down", "silent"):
            w = World(mod)
            w.free(ONE)
            getattr(w.page, case).add(path)
            w.ask(method, name, **how)
            if DOOR in w.everything():
                errs.append(f"[门钥匙] 到「打印」页的 {path} 办不成（{case}）时，门钥匙出现在回答或日志里")
            w.close()
    # 没有钥匙（没配上）：那一页一律 403。读不到就说读不到，开打的一步都不发
    for case, door in (("没有门钥匙", ""), ("门钥匙不对", DOOR[:-1] + "x")):
        w = World(mod, door=door)
        w.free(ONE)
        status, answer = w.ask("GET", "files")
        if status != 502 or set(answer) != {"detail"}:
            errs.append(f"[门钥匙] {case}：文件清单应当答 502，不是装作没有文件：{status} {answer}")
        status, answer = w.write("print", file=A, body={"printer": w.mgr.store.get(ONE).name})
        if status != 502 or w.page.started or w.farm.running.get(ONE) == "print-bot":
            errs.append(f"[门钥匙] {case}：开打应当答 502，什么都没发给打印机、也不记在这个程序名下：{status} {answer} {w.page.started}")
        if door and door in w.everything():
            errs.append(f"[门钥匙] {case}：手里那一把出现在回答或日志里")
        w.close()
    return errs


def leak_errors(mod):
    """把每个地址都调一遍，成的、被拒的、令牌不对的都调：回答与日志里不许有埋的那几样。"""
    errs, w = [], World(mod)
    w.free(TWO)
    w.mgr.feeds[ONE].coming = [(True, b"\xff\xd8FRESH")]
    w.mgr.drivers[ONE].st["errors"] = [{"code": "11407", "message": f"{what} (reported by {where})"}
                                      for what, where in (("Filament runout", HOST[ONE]), ("Bed not level", SERIAL[ONE]), ("No picture", CAMERA))]
    w.page.jobs[A]["model"] = f"from-{HOST[TWO]}.gcode"
    calls = [
        ("GET", "me", {}), ("GET", "printers", {}), ("GET", "printer", {"params": {"printer": ONE}}), ("GET", "printer", {"params": {"printer": HOST[ONE]}}),
        ("GET", "camera", {"params": {"printer": ONE}}), ("GET", "camera", {"params": {"printer": TWO}}), ("GET", "files", {}),
        ("GET", "jobs", {}), ("GET", "jobs", {"query": {"printer": SERIAL[ONE]}}), ("GET", "photo", {"params": {"job": "8"}}),
        ("GET", "photo", {"params": {"job": CODE[ONE]}}), ("GET", "activity", {}), ("GET", "activity", {"query": {"since": HOST[ONE]}}),
        ("POST", "files", {"query": {"name": "ok.gcode", "reason": "sweep"}, "raw": GCODE}),
        ("POST", "files", {"query": {"name": f"{HOST[ONE]}/x.gcode", "reason": "sweep"}, "raw": GCODE}),
        ("DELETE", "delete", {"params": {"file": B}, "query": {"reason": "sweep"}}), ("DELETE", "delete", {"params": {"file": SERIAL[TWO]}, "query": {"reason": "sweep"}}),
        ("POST", "print", {"params": {"file": A}, "body": {"printer": TWO, "reason": "sweep"}}),
        ("POST", "print", {"params": {"file": A}, "body": {"printer": ONE, "reason": "sweep"}}),
        *[("POST", name, {"params": {"printer": ONE}, "body": {"reason": "sweep", "level": 1, "heater": "bed", "target": 60, "fan": "part", "percent": 30, "on": True}})
          for name in ("pause", "resume", "stop", "speed", "temperature", "fan", "light", "plate")],
        *[("POST", name, {"params": {"printer": SERIAL[ONE]}, "body": {"reason": CODE[ONE]}}) for name in ("pause", "light", "plate")],
        ("POST", "light", {"params": {"printer": ONE}, "body": {"on": True}}), ("GET", "printers", {"key": TOKEN[:-1]}), ("GET", "printers", {"key": None}),
        ("GET", "me", {"headers": {"x-printfarm-actor": "x" * 99}}),
    ]
    for method, name, how in calls:
        w.ask(method, name, **how)
    w.mgr.drivers[ONE].st["state"] = "paused"
    w.ask("POST", "resume", params={"printer": ONE}, body={"reason": "sweep"})
    names = {name for _, _, name in mod.PATHS}
    if {name for name, _, _ in w.seen} != names or {name for name, status, _ in w.seen if status == 200} != names:
        errs.append(f"[泄露] 这一遍没有把每个地址都调到并且至少调成一次：没调成的有 {sorted(names - {n for n, s, _ in w.seen if s == 200})}")
    said = w.everything()
    for secret in FORBIDDEN:
        if secret in said:
            where = next(line for line in said.splitlines() if secret in line)
            errs.append(f"[泄露] 回答或日志里出现了不许出站的东西（{FORBIDDEN.index(secret)} 号）：{where.replace(secret, '<埋的值>')[:200]}")
    if "[hidden]" not in said:
        errs.append("[泄露] 上游给的话里带着地址时（故障码的说明、文件名），应当涂掉再给；这一遍里没看到涂过的痕迹")
    w.close()
    return errs


@contextlib.contextmanager
def modules(**fakes):
    """临时换上假模块。"""
    saved = {k: sys.modules.get(k) for k in fakes}
    sys.modules.update(fakes)
    try:
        yield
    finally:
        for k, v in saved.items():
            sys.modules.pop(k, None) if v is None else sys.modules.__setitem__(k, v)


# 没有的地址；对得上地址、对不上方法的。每一个都要：带了令牌才说 404 / 405，没带一律 401，什么时候都没有 Location、没有容器网络里的主机名
NOWHERE = ["nope", "nope/deeper", "me/nope", "printers/left-kobra-s1/nope", "printers/left-kobra-s1/cameraXjpg", f"files/{A}/nope", "jobs/8", "ME", "v2/me",
           "me/", "nope/", "printers/left-kobra-s1/", f"files/{A}/print/", "me//", ""]
NOT_THIS_WAY = [("PUT", "me", "GET, HEAD"), ("TRACE", "me", "GET, HEAD"), ("GET", f"files/{A}/print", "POST"), ("HEAD", f"files/{A}/print", "POST"),
                ("DELETE", "files", "GET, POST, HEAD"), ("POST", "jobs/8/photo.jpg", "GET, HEAD"), ("POST", "printers", "GET, HEAD")]


def strays():
    """[(方法, 地址, 带令牌时应当答什么, Allow)…]"""
    odd = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "PROPFIND")
    return ([(method, f"/api/v1/{rest}", 404, None) for n, rest in enumerate(NOWHERE) for method in (odd if n < 2 or rest == "nope/" else ("GET", "POST"))]
            + [("GET", "/api/v1", 404, None)] + [(method, f"/api/v1/{rest}", 405, allow) for method, rest, allow in NOT_THIS_WAY])


def stray_error(method, path, want, allow, key, got):
    """一次这样的请求答得对不对。got =（状态码，头，内容），头的名字是小写的。"""
    status, head, data = got
    need = want if key else 401
    said = {404: "Not Found", 405: "Method Not Allowed", 401: "Missing or wrong X-PrintFarm-Key."}[need]
    right = (status == need and data == (b"" if method == "HEAD" else json.dumps({"detail": said}).encode())
             and set(head) == {"content-type", "content-length", "cache-control", *(["allow"] if need == 405 else [])} and head.get("allow") == (allow if need == 405 else None))
    return None if right else f"[没有的地址] {method} {path}（{'带了' if key else '没带'}令牌）：应当答 {need} 与一句话，没有 Location：{status} {head} {data[:80]!r}"


def pick(table, method, path):
    """上游的路由（starlette 的 Router.app）怎么挑：按挂上的先后找地址和方法都对的第一个；只有地址对的答 405；都没有就给末尾加上或去掉斜杠
    再找一遍，找得到就答 307，Location 里是它看到的主机名。没写方法的：是函数就只收 GET，不是函数就什么都收。
    返回处理它的那一个，或者路由自己答的状态码。同一批请求在 real_starlette 里用真的路由再走一遍，这里照得对不对由它核。"""
    def find(path):
        near = None
        for methods, where, answer in table:
            if not re.fullmatch(re.sub(r"\{\w+(:path)?\}", lambda m: ".*" if m[1] else "[^/]+", where.replace(".", r"\.")), path):
                continue
            takes = methods or (["GET"] if inspect.isfunction(answer) else None)
            if takes is None or method in takes or method == "HEAD" and "GET" in takes:
                return answer
            near = 405
        return near
    return find(path) or (307 if find(path.rstrip("/") if path.endswith("/") else path + "/") else 404)


def route_errors(mod):
    """routes()：交给 launcher.py 去挂的那张表，以及把回答发出去的那一小段（ASGI）。"""
    errs, w = [], World(mod)
    house = {**vars(w.house), "unrelated": object()}  # launcher.py 给的是它的 globals()：一个 dict，里面还有很多别的
    with modules(farm=types.SimpleNamespace(**{n: getattr(w.farm, n) for n in ("record", "events", "owner", "set_owner", "running_by", "set_running", "clear_running", "PASS_HEADER")})):
        table = mod.routes(house, None, w.env, **w.more)  # farm 不给：它应当自己 import farm
    paths = [path for _, path, _ in table]
    want = {("GET", "/api/v1/me"), ("GET", "/api/v1/printers"), ("GET", "/api/v1/printers/{printer}"), ("GET", "/api/v1/printers/{printer}/camera.jpg"),
            ("GET", "/api/v1/files"), ("POST", "/api/v1/files"), ("DELETE", "/api/v1/files/{file}"), ("POST", "/api/v1/files/{file}/print"),
            ("GET", "/api/v1/jobs"), ("GET", "/api/v1/jobs/{job}/photo.jpg"), ("GET", "/api/v1/activity"),
            *(("POST", f"/api/v1/printers/{{printer}}/{x}") for x in ("pause", "resume", "stop", "speed", "temperature", "fan", "light", "plate-cleared")),
            ("什么方法都接", "/api/v1/{rest:path}"), ("什么方法都接", "/api/v1")}  # 别的一切：见 strays()
    have = {(m, path) for methods, path, _ in table for m in methods or ["什么方法都接"]}
    if have != want or len(set(paths)) != len(paths):
        errs.append(f"[地址] 挂出去的地址与说明不一致，或同一个地址出现了两次：{sorted(have ^ want)}")
    by_path = {path: answer for _, path, answer in table}

    async def lost():
        """没有的地址、方法不对的：由路由挑中的那一个来答。返回第一处不对的。"""
        for method, path, status, allow in strays():
            for key in (TOKEN, None):
                answer, out = pick(table, method, path), []
                if isinstance(answer, int) or inspect.isfunction(answer):
                    return f"[没有的地址] {method} {path} 没有轮到自己的回答，由上游的路由答 {answer}（307 的话，Location 里是容器网络里的主机名）"
                head = [(b"Host", b"site"), *([(b"X-PrintFarm-Key", key.encode())] if key else [])]
                await answer({"type": "http", "method": method, "path": path, "headers": head}, None, lambda message, out=out: out.append(message) or asyncio.sleep(0))
                wrong = stray_error(method, path, status, allow, key, (out[0]["status"], {k.decode(): v.decode() for k, v in out[0]["headers"]}, out[1]["body"]))
                if wrong or w.page.calls or w.farm.rows:
                    return wrong or f"[没有的地址] {method} {path} 应当什么都不做、也不记：{w.page.calls} {w.farm.rows}"
        # 上面没带令牌的有几十个，也算猜令牌的：照样越来越慢
        return None if w.slept[-1:] == [mod.Brake.MOST] else f"[没有的地址] 不带令牌去试地址，应当越试越慢：{w.slept[-3:]}"
    try:
        errs += [e for e in [asyncio.run(lost())] if e]
    except Exception as e:  # noqa: BLE001 - 这条检查自己不能崩
        errs.append(f"[崩溃] 没有的地址：{type(e).__name__}: {e}")

    def call(method, path, params=None, query=None, headers=None, body=b""):
        """照上游路由的做法走一遍：处理函数(request) → 一个回答，再让它自己发出去。返回（状态码，头，内容）。"""
        async def stream():
            yield body
        head = {"X-PrintFarm-Key": TOKEN, **(headers or {})}  # 真的 starlette 给的名字是小写的；这里故意给大写，核它自己会不会转
        request = types.SimpleNamespace(method=method, path_params=params or {}, query_params=query or {}, stream=stream,
                                        headers=types.SimpleNamespace(items=lambda: list(head.items())),
                                        app=types.SimpleNamespace(state=types.SimpleNamespace(mgr=w.mgr)))
        out = []

        async def go():
            reply = await by_path[path](request)
            await reply({"type": "http", "method": method}, None, lambda message: out.append(message) or asyncio.sleep(0))
        try:
            asyncio.run(go())
            return out[0]["status"], {k.decode(): v.decode() for k, v in out[0]["headers"]}, out[1]["body"]
        except Exception as e:  # noqa: BLE001 - 这条检查自己不能崩
            return type(e).__name__, {}, b"{}"
    quiet = lambda kind, data: {"content-type": kind, "content-length": str(len(data)), "cache-control": "no-store"}  # noqa: E731
    status, head, data = call("GET", "/api/v1/me")
    if (status, json.loads(data), head) != (200, {"name": "print-bot", "kind": "service"}, quiet("application/json", data)):
        errs.append(f"[地址] /me 经 routes() 回的不是一份不许缓存的 JSON：{status} {head} {data!r}")
    status, head, data = call("HEAD", "/api/v1/me")
    if (status, data) != (200, b"") or int(head.get("content-length") or 0) < 10:
        errs.append(f"[HEAD] 上游的路由给每个 GET 地址都配了 HEAD，它应当与 GET 一样回答，只是不带内容：{status} {head} {data!r}")
    status, head, data = call("GET", "/api/v1/me", headers={"X-PrintFarm-Key": "wrong"})
    if (status, set(json.loads(data))) != (401, {"detail"}):
        errs.append("[地址] 令牌不对时经 routes() 回的不是 401 与一句话")
    status, head, data = call("HEAD", "/api/v1/me", headers={"X-PrintFarm-Key": ""})
    if (status, data) != (401, b""):
        errs.append(f"[HEAD 也要令牌] 经 routes() 的 HEAD 没带令牌，应当 401、不带内容：{status} {data!r}")
    status, head, data = call("GET", "/api/v1/printers/{printer}", {"printer": "left-kobra-s1"})
    if status != 200 or "°" in data.decode() or differ(json.loads(data), PRINTER_LEFT):
        errs.append("[地址] 一台打印机经 routes() 回的内容与直接问的不一样")
    w.mgr.feeds[ONE].coming = [(True, b"\xff\xd8FRESH")]
    status, head, data = call("GET", "/api/v1/printers/{printer}/camera.jpg", {"printer": "left-kobra-s1"})
    if (status, data, head) != (200, b"\xff\xd8FRESH", quiet("image/jpeg", data)):
        errs.append(f"[地址] 摄像头那一帧应当是一张不许缓存的 JPEG：{status} {head} {data!r}")
    status, head, data = call("GET", "/api/v1/jobs/{job}/photo.jpg", {"job": "8"})
    if (status, data, head.get("content-type"), head.get("cache-control")) != (200, b"\xff\xd88.jpg", "image/jpeg", "private, max-age=86400"):
        errs.append(f"[地址] 结束时的照片应当是磁盘上那一张，只许调用方自己缓存：{status} {head} {data!r}")
    status, head, data = call("GET", "/api/v1/jobs/{job}/photo.jpg", {"job": "9"})
    if (status, head.get("content-type"), set(json.loads(data))) != (404, "application/json", {"detail"}):
        errs.append(f"[地址] 没有的照片应当 404 与一句话：{status} {head}")
    status, _, data = call("POST", "/api/v1/printers/{printer}/light", {"printer": "left-kobra-s1"}, body='{"on": false, "reason": "关灯 via routes"}'.encode())
    if status != 200 or w.mgr.drivers[ONE].sent != [("light", "control", {"type": 2, "status": 0, "brightness": 0})] or w.farm.rows[-1]["reason"] != "关灯 via routes":
        errs.append(f"[地址] 经 routes() 关灯：应当发给打印机并记进账本（说明它自己 import 了 farm）：{status} {w.mgr.drivers[ONE].sent}")
    status, _, data = call("GET", "/api/v1/activity")
    if status != 200 or "关灯 via routes" not in data.decode():
        errs.append("[地址] 回答里的中文应当原样发出（UTF-8），不转成 \\u 的写法")
    status, _, _ = call("POST", "/api/v1/files", query={"name": "r.gcode", "reason": "via routes"}, body=GCODE)
    if status != 200 or not w.page.uploads or w.page.uploads[-1]["bytes"] != GCODE:
        errs.append(f"[地址] 经 routes() 上传：内容应当原样到收件口：{status}")
    if w.page.told != ["print-bot"]:
        errs.append(f"[地址] 经 routes() 上传：launcher.py 给的 tell 应当原样交到 Api 手里（留条子用）：{w.page.told}")
    w.close()
    return errs


# ---------------------------------------------------------------- 真的 Wire：对着本机回环上的一个小服务发
class Listener(http.server.ThreadingHTTPServer):
    """数一数有人连过来几次。连接是一个线程按先后收的：后来的那次已经收到了，先来的就都数过了。"""
    links = 0

    def process_request(self, request, client_address):
        Listener.links += 1
        super().process_request(request, client_address)

    def handle_error(self, request, client_address):  # 改坏的那几份不等回话就断了线，缺省的做法会把整段报错印出来
        pass


class Echo(http.server.BaseHTTPRequestHandler):
    """收件口那样的脾气：不报大小的不收（handover.py 回 411）。收到的东西照实说回去。seen 是收到的每一个请求。"""
    protocol_version = "HTTP/1.1"
    seen = []

    def log_message(self, *_):
        pass

    def answer(self, status, data, **headers):
        self.send_response(status)
        for key, value in {"Content-Length": str(len(data)), **{k.replace("_", "-"): v for k, v in headers.items()}}.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def handle_one(self):
        size = self.headers.get("Content-Length") or ""
        Echo.seen.append((self.command, self.path))
        if self.path == "/silent":  # 收了，不回话，线也不断
            time.sleep(1.5)
            return
        if self.path == "/cut":  # 收了，一个字没回就把线断了
            self.rfile.read(int(size or 0))
            self.close_connection = True
            return
        if self.path == "/slow":  # 慢一点才回话
            time.sleep(0.15)
        if self.path == "/moved":
            return self.answer(302, b"", Location="/elsewhere")
        if self.path == "/big":
            return self.answer(200, b"x" * 5000)
        if self.command == "HEAD":
            return self.answer(200, b"", Content_Length="4199000")
        if self.command in ("POST", "DELETE") and not size.isdigit():
            return self.answer(411, json.dumps({"error": "The upload must state its size."}).encode(), Connection="close")
        body = self.rfile.read(int(size or 0))
        self.answer(201 if self.command == "POST" else 200, json.dumps({
            "method": self.command, "path": self.path, "type": self.headers.get("Content-Type"), "key": self.headers.get("x-api-key"),
            "length": len(body), "sha": hashlib.sha256(body).hexdigest(), "body": body.decode("utf-8", "replace")[:4000]}).encode())

    do_GET = do_POST = do_DELETE = do_HEAD = handle_one


def wire_errors(mod, base):
    """api_v1.Wire 发出去的字节，和它怎么分「没连上」与「没等到回答」。"""
    errs, wire = [], mod.Wire()
    try:
        status, headers, data = wire.call("GET", f"{base}/api/history?x=1")
        if status != 200 or json.loads(data)["path"] != "/api/history?x=1" or "content-length" not in headers:
            errs.append("[线] GET 没有原样到达，或没有把头的名字转成小写")
        if wire.call("HEAD", f"{base}/api/jobs/x/file")[:2][1].get("content-length") != "4199000":
            errs.append("[线] HEAD 读不到 Content-Length（文件大小靠它）")
        if wire.call("GET", f"{base}/moved")[0] != 302 or ("GET", "/elsewhere") in Echo.seen:
            errs.append("[线] 不许跟着跳转走")
        try:  # 连上要快，回话可以慢：两个时限各管各的（开打等 600 秒，连接只等 5 秒）
            slow = wire.call("GET", f"{base}/slow", connect_s=0.05, read_s=30.0)[0]
        except (mod.NoAnswer, mod.NotSent) as e:
            slow = f"{type(e).__name__}（{e}）"
        if slow != 200:
            errs.append(f"[真的线等多久] 连上以后应当等满 read_s，不是只等连接的那几秒：{slow}")
        status, _, data = wire.call("POST", f"{base}/api/jobs/x/print", {"Content-Type": "application/json"}, b'{"printer": "d1"}')
        got = json.loads(data)
        if (status, got["type"], got["body"]) != (201, "application/json", '{"printer": "d1"}'):
            errs.append(f"[线] POST 的内容没有原样到达：{got}")
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "spool"
            path.write_bytes(GCODE * 3000)
            try:
                status, _, data = wire.upload(f"{base}/api/files/local", path, "支架 (v2).gcode", {"x-api-key": "right-kobra-s1"})
            except (mod.NoAnswer, mod.NotSent) as e:  # 不报大小的，对方不等发完就回绝并断开
                status, data = f"没发完就断了（{e}）", b"{}"
        got = json.loads(data) if status == 201 else {}
        if status != 201:
            errs.append(f"[报出总大小] 上传必须报出总大小（handover.py 对不报的回 411）：收件口回了 {status}")
        else:
            mark = got["type"].partition("boundary=")[2]
            head, _, rest = got["body"].partition("\r\n\r\n")
            if not got["type"].startswith("multipart/form-data; boundary=") or f'name="file"; filename="支架 (v2).gcode"' not in head or not head.startswith(f"--{mark}\r\n"):
                errs.append(f"[线] 上传不是收件口要的 multipart（字段名 file，带文件名）：{head!r}")
            want = (f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="支架 (v2).gcode"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
                    + GCODE * 3000 + f"\r\n--{mark}--\r\n".encode())
            if (got["length"], got["sha"]) != (len(want), hashlib.sha256(want).hexdigest()):
                errs.append("[线] 上传的字节与磁盘上的文件不一致，或报的大小不对")
            if got["key"] != "right-kobra-s1":
                errs.append("[线] 上传时「给哪台」那个头没有带到")
        try:
            wire.call("GET", f"{base}/big", most=1000)
            errs.append("[线] 回答超过上限应当算没等到回答")
        except mod.NoAnswer:
            pass
        with socket.socket() as closed:
            closed.bind(("127.0.0.1", 0))
            port = closed.getsockname()[1]
        try:
            wire.call("POST", f"http://127.0.0.1:{port}/api/jobs/x/print", connect_s=1.0)
            errs.append("[没连上] 连不上的端口应当报 NotSent")
        except mod.NotSent as e:
            if "127.0.0.1" in str(e) or str(port) in str(e):
                errs.append("[没连上] 报错里不该带着对方的地址")
        except mod.NoAnswer:
            errs.append("[没连上] 根本没连上，却说成了「发出去了没等到回答」：开打会被说成结果不明")
        # 没等到回答的那一次：对方那头收到的恰好是一个请求。开打靠它（发了两次 = 打印机动两次），所以数的是对方收到了几个，不看这边怎么说
        for path, wait in (("/silent", 0.3), ("/cut", 10.0)):  # 断线的那种马上就有结果，等得长只是免得机器忙的时候先超时了
            links, seen = Listener.links, len(Echo.seen)
            try:
                wire.call("POST", f"{base}{path}", {"Content-Type": "application/json"}, b"{}", read_s=wait)
                errs.append(f"[没等到] 对方收了请求不回话（{path}），应当报 NoAnswer")
            except mod.NoAnswer:
                pass
            except mod.NotSent:
                errs.append(f"[没等到] 请求已经到了对方、只是没回话（{path}），却说成了「没发出去」：开打会被说成确定没开")
            # 再补发的那一个可能还在路上：自己再问一次，等到连过来的每一次都读出了请求（补发的在它前面连上），再数
            last = http.client.HTTPConnection("127.0.0.1", int(base.rsplit(":", 1)[1]), timeout=300)
            last.request("GET", "/last")
            last.getresponse().read()
            last.close()
            until = time.monotonic() + 5
            while len(Echo.seen) - seen < Listener.links - links and time.monotonic() < until:
                time.sleep(0.005)
            got = [request for request in Echo.seen[seen:] if request != ("GET", "/last")]
            if got != [("POST", path)]:
                errs.append(f"[真的线只发一次] 对方收了请求不回话（{path}）：它应当恰好收到一个请求，实际收到 {got}")
    except Exception as e:  # noqa: BLE001
        errs.append(f"[崩溃] wire: {type(e).__name__}: {e}")
    return errs


def real_starlette(mod):
    """装了真的 starlette 与 httpx 时，把整条路走一遍：真的路由、真的请求对象、真的应答。返回（走没走，[不对的地方]）。"""
    try:
        from starlette.applications import Starlette
        from starlette.testclient import TestClient
    except Exception:  # noqa: BLE001 - 没装：上面用假的两个类核过了
        return False, []
    errs, w = [], World(mod)
    try:
        app = Starlette()
        app.state.mgr = w.mgr
        for methods, path, answer in mod.routes(w.house, w.farm, w.env, **w.more):
            app.router.add_route(path, answer, methods=methods)  # launcher.py 就是这样挂
        with TestClient(app) as http:
            key = {"X-PrintFarm-Key": TOKEN}
            if http.get("/api/v1/me").status_code != 401 or http.get("/api/v1/me", headers=key).json() != {"name": "print-bot", "kind": "service"}:
                errs.append("/me：没带令牌应当 401，带了应当说出名字")
            if http.head("/api/v1/me", headers=key).status_code != 200:
                errs.append("/me：HEAD 应当 200")
            for method, path, status, allow in strays():
                for given in (key, {}):
                    got = http.request(method, path, headers=given, follow_redirects=False)
                    errs += [e for e in [stray_error(method, path, status, allow, bool(given), (got.status_code, dict(got.headers), got.content))] if e]
            if w.page.calls or w.farm.rows:
                errs.append(f"没有的地址、不对的方法：应当什么都不做、也不记：{w.page.calls} {w.farm.rows}")
            # 对照：只挂表里那 18 个、末尾带斜杠的另写一条，真的路由答的正是 307。上面那几十个没有红，不是因为测不出来
            old = Starlette()
            for methods, path, answer in mod.routes(w.house, w.farm, w.env, **w.more)[:-2]:
                old.router.add_route(path, answer, methods=methods)
            old.router.add_route("/api/v1/{rest:path}/", lambda request: None, methods=["GET"])
            got = TestClient(old, base_url="http://api-only").get("/api/v1/nope", headers=key, follow_redirects=False)
            if (got.status_code, got.headers.get("location")) != (307, "http://api-only/api/v1/nope/"):
                errs.append(f"真的路由不再这样跳转了，pick() 要照着改：{got.status_code} {dict(got.headers)}")
            got = http.get("/api/v1/printers/Left%20Kobra%20S1", headers=key)
            if got.status_code != 200 or differ(got.json(), PRINTER_LEFT) or got.headers["content-type"] != "application/json":
                errs.append(f"/printers/<名字>：{got.status_code} {differ(got.json(), PRINTER_LEFT)}")
            got = http.get("/api/v1/jobs/8/photo.jpg", headers=key)
            if got.status_code != 200 or got.content != b"\xff\xd88.jpg" or got.headers["content-type"] != "image/jpeg":
                errs.append("/jobs/8/photo.jpg 没有把磁盘上那一张发出来")
            if http.get("/api/v1/jobs/..%2Foutside/photo.jpg", headers=key).status_code != 404:
                errs.append("/jobs/..%2Foutside/photo.jpg 应当 404")
            got = http.post("/api/v1/files", params={"name": "真.gcode", "reason": "real starlette"}, content=GCODE, headers={**key, "x-loft-user": "administrator"})
            if got.status_code != 200 or w.page.uploads[-1]["bytes"] != GCODE or w.page.uploads[-1]["by"] != "print-bot" or "x-loft-user" in w.page.uploads[-1]["headers"]:
                errs.append(f"上传：{got.status_code} {got.text[:200]}")
            got = http.request("DELETE", f"/api/v1/files/{B}", params={"reason": "real starlette"}, headers=key)
            if got.status_code != 200 or B in w.page.jobs:
                errs.append(f"删除：{got.status_code} {got.text[:200]}")
            got = http.post("/api/v1/printers/left-kobra-s1/speed", json={"level": 3, "reason": "real starlette"}, headers=key)
            if got.status_code != 200 or w.mgr.drivers[ONE].sent[-1] != ("print", "update", {"taskid": "t9", "settings": {"print_speed_mode": 3}}):
                errs.append(f"调速度：{got.status_code} {got.text[:200]}")
            if http.get(f"/api/v1/files/{A}%2F..%2F..%2Fsettings/print", headers=key).status_code not in (404, 405):
                errs.append("带 %2F 的文件编号不该落到别的地址上")
    except Exception as e:  # noqa: BLE001
        errs.append(f"崩溃：{type(e).__name__}: {e}")
    w.close()
    return True, errs


# ---------------------------------------------------------------- 汇总与故障注入
def module(source):
    mod = types.ModuleType("api_v1")
    exec(compile(source, "api_v1.py", "exec"), mod.__dict__)
    return mod


def check(source, base):
    """一份 api_v1.py 的源码 → 所有与期望不符的行为。"""
    try:
        mod = module(source)
    except Exception as e:  # noqa: BLE001
        return [f"[崩溃] 这份源码执行不起来：{type(e).__name__}: {e}"]
    errs = []
    for part in (gate_errors, read_errors, write_errors, file_errors, print_errors, door_errors, leak_errors, route_errors):
        try:
            errs += part(mod)
        except Exception as e:  # noqa: BLE001 - 检查自己跑不完也是一条错，但它不能算「抓到了」
            errs.append(f"[崩溃] {part.__name__}: {type(e).__name__}: {e}")
    return errs + wire_errors(mod, base)


#   (原文, 改成, 应当由哪一条检查报出来)。每处原文在 api_v1.py 里恰好出现一次。
CASES = [
    ("        if status >= 400:\n            with contextlib.suppress(Exception):  # 认不出就留空，照样记", "        if status >= 600:\n            with contextlib.suppress(Exception):  # 认不出就留空，照样记", "被拒的写清对象"),
    ("            named = plain(ask.query.get(\"name\") or \"\", 126) if name == \"files\" else None", "            named = plain(ask.query.get(\"name\") or \"\", 126) if name else None", "被拒的写清对象"),
    ("            ref = {\"files\": ask.query.get(\"for_printer\"), \"print\": ask.body.get(\"printer\")}.get(name, ask.params.get(\"printer\"))",
     "            ref = ask.query.get(\"for_printer\") or ask.body.get(\"printer\") or ask.params.get(\"printer\")", "被拒的写清对象"),
    ("            deed.target = file if FILE_ID.fullmatch(file) else named or None", "            deed.target = file or named or None", "被拒的写清对象"),
    # 令牌
    ("        name = self.who(headers)\n", '        name = self.who(headers) or "anyone"\n', "令牌"),
    ("            if hmac.compare_digest(given, want):", '            if hmac.compare_digest(given, want) or headers.get("x-printfarm-key") == name:', "令牌"),
    ("            if hmac.compare_digest(given, want):", "            if True:", "令牌"),
    ("            if hmac.compare_digest(given, want):", "            if hmac.compare_digest(given[:2], want[:2]):", "令牌"),
    ([("hashlib.sha256((headers.get(\"x-printfarm-key\") or \"\").encode(", "hashlib.sha256((headers.get(\"x-printfarm-key\") or \"\").lower().encode("),
      ("hashlib.sha256(token.encode()).digest()", "hashlib.sha256(token.lower().encode()).digest()")], None, "令牌"),
    ("            bad.append(n)  # system", "            bad.append(item)  # system", "写错的那一项"),
    ("        return found\n", '        return found if self.keys else "open"\n', "没配令牌"),
    ("            log.warning(\"API v1: PRINTFARM_API_KEYS has no usable key", "            log.debug(\"API v1: PRINTFARM_API_KEYS has no usable key", "没配令牌"),
    ("len(token) < TOKEN_MIN or", "len(token) < 1 or", "短令牌"),
    ('or name == "system" or', "or", "短令牌"),
    ("        return min(self.MOST, self.STEP * max(0, len(self.fails) - self.FREE))", "        return 0", "越来越慢"),
    ("        while self.fails and now - self.fails[0] > 60:", "        while False:", "越来越慢"),
    ("        name = self.who(headers)\n", "        name = self.who(headers)\n        await self.sleep(self.brake.STEP * len(self.brake.fails))\n", "令牌对的"),
    ("        name = self.who(headers)\n", '        name = headers.get("x-loft-user") or headers.get("x-auth-request-email") or self.who(headers)\n', "身份头"),
    ("        return name, actor\n", '        return headers.get("x-loft-user") or name, actor\n', "身份头"),
    ("len(actor) > 80 or", "len(actor) > 8000 or", "标签"),
    ("            who, actor = await self.enter(ask.headers)\n", '            who, actor = ("anyone", None) if method == "HEAD" else await self.enter(ask.headers)\n', "HEAD 也要令牌"),
    ("        name = self.who(headers)\n", '        name = self.who(headers) or self.who({"x-printfarm-key": (headers.get("authorization") or "").removeprefix("Bearer ")})\n', "令牌只看一个头"),
    ("            who, actor = await self.enter(ask.headers)\n",
     '            who, actor = await self.enter({**ask.headers, "x-printfarm-key": ask.headers.get("x-printfarm-key") or ask.query.get("key")})\n', "令牌只看一个头"),
    ("        name = self.who(headers)\n", '        name = self.who(headers) or ("system" if headers.get("x-loft-system") else None)\n', "身份头"),
    ("            raise Problem(401, \"Missing or wrong X-PrintFarm-Key.\")\n",
     "            log.warning(\"API v1: wrong key %s\", headers.get(\"x-printfarm-key\"))\n            raise Problem(401, \"Missing or wrong X-PrintFarm-Key.\")\n", "猜的令牌"),
    ("            raise Problem(401, \"Missing or wrong X-PrintFarm-Key.\")\n",
     "            raise Problem(401, f\"Wrong X-PrintFarm-Key: {headers.get('x-printfarm-key')}.\")\n", "猜的令牌"),
    # 标签（X-PrintFarm-Actor）写什么都不改变「这是谁」：开打、条子、活动
    ("            await self.soft(self.farm.set_running, cfg.id, who)\n", '            await self.soft(self.farm.set_running, cfg.id, ask.headers.get("x-printfarm-actor") or who)\n', "标签不是身份"),
    ("            named, taken = await self.note(who), False\n", '            named, taken = await self.note(ask.headers.get("x-printfarm-actor") or who), False\n', "标签不是身份"),
    ("self.farm.record(who, \"api\",", "self.farm.record(actor or who, \"api\",", "标签不是身份"),
    # 两个名字配了同一把令牌：都不算数，说一声，只说名字
    ("        del keys[name]\n", "        pass\n", "同一把令牌"),
    ("    for name in (name for names in same for name in names):", "    for name in (name for names in same for name in names[1:]):", "同一把令牌"),
    ("        for names in same:  # 只说名字", "        for names in []:  # 只说名字", "同一把令牌"),
    ("                        \" and \".join(names))", "                        \" and \".join(names) + str(env.get(\"PRINTFARM_API_KEYS\")))", "同一把令牌"),
    (" or len(token) < TOKEN_MIN or name in keys:", " or len(token) < TOKEN_MIN:", "短令牌"),
    # 同时等着的有上限，等完把位子还回去
    ("            if wait and self.brake.waiting < Brake.ROOM:", "            if wait:", "等着的人数"),
    ("                    self.brake.waiting -= 1\n", "                    pass\n", "还位子"),
    # 不外泄
    ('            "id": cfg.id, "slug": slug(cfg.name), "name": cfg.name,', '            "id": cfg.id, "slug": slug(cfg.name), "name": cfg.name, "host": cfg.host,', "不该出站"),
    ("        return {\n            \"id\": cfg.id,", "        return {**view,\n            \"id\": cfg.id,", "形状"),
    ('                         "name": row.get("file_name") or row.get("job"),', '                         "name": row.get("file_name") or row.get("job"), "key": row.get("usage_key"),', "不该出站"),
    ('                        value = value.replace(secret, "[hidden]")', "                        pass", "泄露"),
    ("*(cfg.secrets or {}).values(), ", "", "泄露"),
    ("for v in (cfg.host, cfg.serial,", "for v in (cfg.serial,", "泄露"),
    ("for v in (cfg.host, cfg.serial,", "for v in (cfg.host,", "泄露"),
    (", (cfg.settings or {}).get(\"camera_url\")) if v)", ") if v)", "泄露"),
    ("could not be written to the activity log (%s)\", deed.action, who, type(e).__name__)", "could not be written to the activity log (%s)\", deed.action, who, e)", "日志"),
    ('            log.error("API v1: %s failed (%s)", deed.action, type(e).__name__)', '            log.error("API v1: %s failed (%s)", deed.action, e)', "日志"),
    ('            log.info("API v1: no camera picture (%s)", type(e).__name__)', '            log.info("API v1: no camera picture (%s)", e)', "日志"),
    ('                    log.error("API v1: reading %s failed (%s)", name, type(e).__name__)', '                    log.error("API v1: reading %s failed (%s)", name, e)', "日志"),
    ('            log.error("API v1: %s failed unexpectedly (%s)", name, type(e).__name__)', '            log.error("API v1: %s failed unexpectedly (%s)", name, e)', "日志"),
    ("                except Exception as e:  # noqa: BLE001 - 只看不改的请求出了岔子：什么都没动\n", "                except ZeroDivisionError as e:\n", "日志"),
    # 只看不改
    ("        return None if not note or state in ACTIVE else", "        return None if not note else", "形状"),
    ('        if st.get("connection") != "online":\n            return "offline"', '        if False:\n            return "offline"', "形状"),
    ('        if st.get("connection") != "online":\n            return "offline"', '        if st.get("connection") == "offline":\n            return "offline"', "掉线"),
    ("            while got := await feed.next_frame(feed.seq, until - self.tick()):", "            while got := await feed.next_frame(0, until - self.tick()):", "旧画面"),
    ("                if taps is None or taps[cfg.id].whole:", "                if True:", "旧画面"),
    ("[self.house.manager.usage_key(cfg)] if cfg else None, None,", "None, None,", "按打印机"),
    ('                and str(r.get("model") or "").lower().endswith(".gcode")]', "                and True]", "只算 G-code"),
    ("        if not re.fullmatch(r\"\\d{1,4}\", text) or not 1 <= int(text) <= most:", "        if not re.fullmatch(r\"\\d{1,4}\", text):", "limit"),
    ("        if not re.fullmatch(r\"\\d{1,12}\", job) or not path.is_file():", "        if not path.is_file():", "照片"),
    ([('        path = pathlib.Path(self.house.SHOTS) / f"{job}.jpg"', '        path = pathlib.Path(self.house.SHOTS) / f"{job}{\'-top\' if view == \'top\' else \'\'}.jpg"'),
      ('        if view == "top":\n            raise Problem(404,', '        if False:\n            raise Problem(404,')], None, "俯视图"),  # 原先的做法：两处一起改
    ('        if view == "top":\n            raise Problem(404,', '        if False:\n            raise Problem(404,', "俯视图"),
    ('        if view not in ("camera", "top"):', "        if False:", "照片"),
    ('        reading = method in ("GET", "HEAD")', '        reading = method == "GET"', "HEAD"),
    ('"body": b"" if scope.get("method") == "HEAD" else self.body})', '"body": self.body})', "HEAD"),
    ("    if isinstance(house, dict):\n        house = types.SimpleNamespace(**house)\n", "", "地址"),
    ("            return Reply(status, json.dumps(body, ensure_ascii=False).encode())", "            return Reply(200, json.dumps(body, ensure_ascii=False).encode())", "地址"),
    ('(b"cache-control", self.cache.encode()),\n', "\n", "地址"),
    # 没有的地址：跳转又回来（只接末尾带斜杠的；少了 /api/v1 本身）；只接几种方法；压根不接；不看令牌就答；
    # 令牌那个头认不出来；方法不对的也说没有；没有的也说方法不对；地址里的点当成任意字；少了 Allow
    ('for path in ("/api/v1/{rest:path}", "/api/v1")]', 'for path in ("/api/v1/{rest:path}/", "/api/v1")]', "没有的地址"),
    ('        (None, path, Elsewhere(api)) for path in', '        (["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"], path, Elsewhere(api)) for path in', "没有的地址"),
    ('for path in ("/api/v1/{rest:path}", "/api/v1")]', 'for path in ("/api/v1/{rest:path}",)]', "没有的地址"),
    (' + [\n        (None, path, Elsewhere(api)) for path in ("/api/v1/{rest:path}", "/api/v1")]', "", "地址"),
    ("            await self.api.enter({k.decode(\"latin-1\").lower(): v.decode(\"latin-1\") for k, v in scope[\"headers\"]})\n", "", "没有的地址"),
    ("k.decode(\"latin-1\").lower(): v", "k.decode(\"latin-1\"): v", "没有的地址"),
    ('            raise Problem(405, "Method Not Allowed") if takes else Problem(404, "Not Found")', '            raise Problem(404, "Not Found")', "没有的地址"),
    ('if path.fullmatch(scope["path"])), None)', 'if path.fullmatch(scope["path"])), ["GET"])', "没有的地址"),
    ('"[^/]+", re.escape(path))', '"[^/]+", re.escape(path).replace(r"\\.", "."))', "没有的地址"),
    ("allow=allow)(scope, receive, send)", ")(scope, receive, send)", "没有的地址"),
    # 会改东西的
    ("            if not reason or len(reason) > 200 or not reason.isprintable():", "            if False:", "说明"),
    ("                if raw is None:\n                    raise Problem(413,", "                if raw is None and False:\n                    raise Problem(413,", "说明"),
    ("            if not reason or len(reason) > 200 or", "            if not reason or len(reason) > 2000 or", "说明"),
    ("actor=actor, ok=status < 400))", "actor=actor, ok=True))", "ok"),
    ("        try:\n            await asyncio.to_thread(lambda: self.farm.record(", "        try:\n            status < 400 and await asyncio.to_thread(lambda: self.farm.record(", "被拒的也要记"),
    ("            done = await mgr.control(cfg.id, action)", '            done = await mgr.control(cfg.id, "stop")', "按钮"),
    ("        mgr.broadcast_printers()\n", "", "按钮"),
    ("        why = drv.panel_blocked()\n        if why:", "        why = drv.panel_blocked()\n        if False:", "拒绝"),
    ('        if drv is None or not getattr(drv, "can_panel", False):\n            raise', "        if drv is None:\n            raise", "拒绝"),
    ("        if said != DONE:", "        if False:", "没回话"),
    ("        if type(value) is not int:", "        if not isinstance(value, (int, str)):", "拒绝"),
    ('            if not isinstance(ask.body.get("on"), bool):', "            if False:", "拒绝"),
    ("        if not isinstance(value, str) or (known and value not in known):", "        if not isinstance(value, str):", "拒绝"),
    ("        self.house.note_plate(mgr, cfg.id)\n", "", "板上"),
    # 文件
    ('        if not FILE_ID.fullmatch(text or ""):', "        if False:", "编号"),
    ('        if not FILE_ID.fullmatch(text or ""):', '        if not FILE_ID.match(text or ""):', "编号"),
    ('FILE_ID = re.compile(r"\\d{8}-\\d{6}-[0-9a-f]{6}")', 'FILE_ID = re.compile(r"[^/]+")', "编号"),
    ("        if not FILE_NAME.fullmatch(name):", "        if False:", "文件名"),
    ('FILE_NAME = re.compile(r"[\\w\\-. ()+]{1,120}\\.gcode", re.I)', 'FILE_NAME = re.compile(r".{1,120}\\.gcode", re.I)', "文件名"),
    # 是谁送的：一张条子，上传之前留、没被收下就收回；不再放在给收件口的头里
    ("        send = {}  # 交给收件口的头只有", '        send = {"x-loft-user": who}  # 交给收件口的头只有', "条子"),
    ("            named, taken = await self.note(who), False\n", "            named, taken = False, False\n", "条子"),
    ("            named, taken = await self.note(who), False\n", '            named, taken = await self.note(ask.headers.get("x-loft-user") or who), False\n', "条子"),
    ([("            named, taken = await self.note(who), False\n", "            named, taken = False, False\n"),
      ("                taken = status == 201\n", "                taken = status == 201\n                named = await self.note(who)\n")], None, "条子"),
    ("                if not taken:  # 没被收下", "                if True:  # 没被收下", "条子"),
    ("            await self.tell(name)\n        except Exception as e:  # noqa: BLE001", "            await self.tell(name)\n        except ZeroDivisionError as e:", "条子"),
    ("                if not taken:  # 没被收下", "                if False:  # 没被收下", "收回条子"),
    ("            finally:\n                if not taken:  # 没被收下", "            except NotSent:\n                raise\n            else:\n                if not taken:  # 没被收下", "收回条子"),
    ("                taken = status == 201\n", "                taken = True\n", "收回条子"),
    ('"sent_by": who if named else None, "for_printer": deed.printer,', '"sent_by": who, "for_printer": deed.printer,', "谁送的"),
    ('            deed.printer = send["x-api-key"] = slug(self.find(mgr, ask.query["for_printer"]).name)',
     '            deed.printer = send["x-api-key"] = ask.headers.get("x-api-key") or slug(self.find(mgr, ask.query["for_printer"]).name)', "谁送的"),
    ("                        if size > self.most:", "                        if False:", "太大"),
    ("        if told.isdigit() and int(told) > self.most:", "        if False:", "太大"),
    # 同时上传最多两个；办完、断了都把位子还回去，临时文件删掉
    ("        if self.uploading >= 2:", "        if False:", "同时上传"),
    ("        if self.uploading >= 2:", "        if self.uploading >= 3:", "同时上传"),
    ("        if self.uploading >= 2:", "        if self.uploading >= 1:", "同时上传"),
    ("            self.uploading -= 1\n", "            self.uploading -= 0\n", "同时上传"),
    ("            self.uploading -= 1\n", "            self.uploading -= 1 if size else 0\n", "同时上传"),
    ("                os.unlink(path)\n", "                pass\n", "同时上传"),
    ("            raise Problem(409, \"Two uploads are already running. Try again when one of them is done.\")\n",
     "            while self.uploading >= 2:\n                await asyncio.sleep(0.01)\n", "同时上传"),  # 排队等，而不是当场说
    ('                 "sent_by": note(senders, r["job"]),', '                 "sent_by": self.farm.owner("file", r["job"]) or note(senders, r["job"]),', "谁送的"),
    ("        self.sizes[file_id] = size\n", '        self.sizes[file_id] = size\n        await self.soft(self.farm.set_owner, "file", file_id, who)\n', "谁送的"),
    ("        if file is None:\n            raise Problem(404, \"No such file.\")\n        deed.target = file[\"name\"] or file_id\n        status, _, _ = await self.page_call(\"DELETE\"",
     "        file = file or {\"name\": None}\n        deed.target = file[\"name\"] or file_id\n        status, _, _ = await self.page_call(\"DELETE\"", "删除"),
    # 开打
    ("        if plate:\n", "        if False:\n", "板上"),
    ('        if st.get("busy_with") or (info or {}).get("calibrating"):', "        if False:", "校准"),
    ('        if st.get("busy_with") or (info or {}).get("calibrating"):', '        if st.get("busy_with"):', "校准"),
    ('        if st.get("busy_with") or (info or {}).get("calibrating"):', '        if (info or {}).get("calibrating"):', "校准"),
    ('        if state != "idle":\n', "        if False:\n", "在忙"),
    ('        if state == "offline":\n            return "The printer is offline."\n        if state != "idle":',
     '        if state not in ("idle", "offline"):', "掉线"),
    ("            if refused:\n                raise Problem(409, refused)\n", "", "板上"),
    ("            if changed:\n                raise Problem(409, changed)\n", "", "再看一眼"),
    # 点名写两处：少写一处，平时照样发对，路上再丢另一处就到了第一台；两处都没写，直接发错
    ("json.dumps({\"printer\": their}).encode(), read_s=self.start_wait)", "json.dumps({}).encode(), read_s=self.start_wait)", "两处点名"),
    ('/print?printer={their}", {"Content-Type": "application/json"},', '/print?printer={their}", {},', "两处点名"),
    ('/print?printer={their}", {"Content-Type": "application/json"},', '/print", {"Content-Type": "application/json"},', "两处点名"),
    ('/print?printer={their}", {"Content-Type": "application/json"},', '/print", {},', "哪一台"),
    ("        if len(ids) != 1 or not PRINT_ID.fullmatch(ids[0]):", "        if len(ids) != 1:", "哪一台"),
    ('f"/api/printer/bed-clear?printer={their}", read_s=10.0)', 'f"/api/printer/bed-clear", read_s=10.0)', "哪一台"),
    ("if p.get(\"ip\") and str(p.get(\"ip\")) == str(cfg.host)]", "if p.get(\"ip\")][:1]", "哪一台"),
    ("        if len(ids) != 1 or not PRINT_ID.fullmatch(ids[0]):", "        if not ids or not PRINT_ID.fullmatch(ids[0]):", "哪一台"),
    ("                except NoAnswer:\n                    raise Problem(502, SENT_UNKNOWN, \"unknown\") from None",
     "                except NoAnswer:\n                    status, _, data = await asyncio.to_thread(self.knock, \"POST\", f\"/api/jobs/{file_id}/print?printer={their}\")", "只发一次"),
    ("                raise Problem(502, SENT_UNKNOWN, \"unknown\") from None", "                raise Problem(409, \"Nothing was started.\") from None", "不知道"),
    ('    "upload_rejected_http": "The printer did not take the file.",\n', '    "upload_rejected_http": "The printer did not take the file.", "no_reply": "The printer did not answer.",\n', "不知道"),
    ('    "start_rejected": "The printer refused the start.",\n', "", "没开"),
    ("so somebody may have used it. ", "", "没开"),
    ("Check that it is on and connected, then try again. The file will be sent again.", "", "没开"),
    ('                           "Ask whoever looks after the printers before trying again.",\n', '                           "",\n', "没开"),
    ('    "upload_rejected_http": "The printer did not take the file.",\n', "", "没开"),
    ('    "busy_while_sending": ', '    "busy_while_sendin": ', "没开"),  # 认不出这几个代码，就把确定没开的说成了不知道
    ('    "silent_before_start": ', '    "silent_before_star": ', "没开"),
    ('    "moved_while_sending": ', '    "moved_while_sendin": ', "没开"),
    ("whether the print started. Do not send the start again. \"\n", "whether the print started. Read the printer's state, then send it again. \"\n", "不知道"),
    ("so idle does not mean that \"\n                \"it failed. ", "\"\n                \"idle means that it failed. ", "不知道"),
    ('"Do not send the start again." if name == "print" else ', "", "不知道"),
    # 上一次的文件还在往打印机传：「打印」页当场拒绝的那一句，要认得出是「确定没开」
    ('    "start_on_its_way": "Another start is still on its way to this printer.",\n', "", "还在传"),
    ('    "start_just_sent": "A start was sent to this printer less than 90 s ago. Wait, then try again.",\n', "", "还在传"),
    ('"Another start is still on its way to this printer."', '"The printer is busy."', "还在传"),
    ('"A start was sent to this printer less than 90 s ago. Wait, then try again."', '"The printer is busy."', "还在传"),
    ("s after that. This one was not sent.\")", "s after that. Read the printer's state before trying again.\")", "刚发过"),
    # 活动里：不知道办没办成的，与没办成的分得出
    ("            deed.detail = f\"{deed.detail}; {UNSURE}\" if deed.detail else UNSURE\n", "            pass\n", "活动里分得出"),
    ("            deed.detail = f\"{deed.detail}; {UNSURE}\" if deed.detail else UNSURE\n", "            deed.detail = UNSURE\n", "活动里分得出"),
    ("        if answer.get(\"outcome\") == \"unknown\":\n            deed.detail", "        if status >= 400:\n            deed.detail", "活动里分得出"),
    ("            if status == 409 and code in NOT_STARTED or status in (400, 404, 503):", "            if status in (400, 404, 409, 502, 503):", "不知道"),
    ("            if since < self.gap:", "            if False:", "刚发过"),
    ("                except NotSent:\n                    reached = False\n                    await self.soft(self.farm.clear_running, cfg.id, who)\n                    raise Problem(502, \"The print page could not be reached. Nothing was started.\", \"not_sent\") from None",
     "                except NotSent:\n                    raise Problem(502, SENT_UNKNOWN, \"unknown\") from None", "没开"),
    ("                except NotSent:\n                    reached = False\n", "                except NotSent:\n", "没开"),
    ("                    reached = False\n                    if status < 500:", "                    if status < 500:", "没开"),
    # 90 秒从答复的那一刻算。原先的写法：发出去之前就记下那一刻，答复时不再动它
    ([("            reached = True  # 从这里起", "            reached, sent = True, self.tick()  # 从这里起"),
      ("self.started.update(dict.fromkeys(mine, self.tick()))", "self.started.update(dict.fromkeys(mine, sent))")], None, "从答复算"),
    ("                if reached:\n", "                if False:\n", "从答复算"),
    ("                if reached:\n", "                if reached and status == 200:\n", "从答复算"),  # 「打印」页答了话、但说不清开没开的，不记
    # 只在答了话、或确实没等到回答时才记：意料之外的岔子漏过去
    ([("            reached = True  # 从这里起", "            reached = False  # 从这里起"),
      ("                except NoAnswer:\n                    raise Problem(502, SENT_UNKNOWN", "                except NoAnswer:\n                    reached = True\n                    raise Problem(502, SENT_UNKNOWN"),
      ("                try:\n                    said = json.loads(data)\n", "                reached = True\n                try:\n                    said = json.loads(data)\n")], None, "从答复算"),
    # 床面确认没被收下的，到此为止；回了 200 而没有明明白白说 ok 的，不算开成
    ("            if status != 200:  # 这一步只是让", "            if status is None:  # 这一步只是让", "床面没认"),
    ("            if status != 200:  # 这一步只是让", "            if False:  # 这一步只是让", "没开"),
    ('                if status == 200 and said.get("ok") is True:\n', "                if status == 200:\n", "不算开成"),
    ('                if status == 200 and said.get("ok") is True:\n', '                if status == 200 and said.get("ok"):\n', "不算开成"),
    ('                if status == 200 and said.get("ok") is True:\n', '                if status == 200 and said.get("ok", True) is True:\n', "不算开成"),
    # 肯等多久：等短了，打印机还在收文件，这边就说「不知道」了
    ('env.get("PRINTFARM_START_WAIT_S") or 600)', 'env.get("PRINTFARM_START_WAIT_S") or 20)', "等多久"),
    ("json.dumps({\"printer\": their}).encode(), read_s=self.start_wait)", "json.dumps({\"printer\": their}).encode())", "等多久"),
    ("INBOX_WAIT_S = 180.0", "INBOX_WAIT_S = 20.0", "等多久"),
    ("path, name, send,\n                                                          read_s=INBOX_WAIT_S)", "path, name, send, read_s=20.0)", "等多久"),
    # 确定没开成的把「是谁开的」收回；不知道开没开的、「打印」页答 5xx 的不收回
    ("                    await self.soft(self.farm.clear_running, cfg.id, who)\n                    raise Problem(502, \"The print page could not be reached.",
     "                    raise Problem(502, \"The print page could not be reached.", "收回意向"),
    ("                    await self.soft(self.farm.clear_running, cfg.id, who)\n                    raise Problem(502, \"The print page could not be reached.",
     "                    await self.soft(self.farm.clear_running, deed.printer, who)\n                    raise Problem(502, \"The print page could not be reached.", "收回意向"),
    ("                    if status < 500:  # 收回的线与网页那边", "                    if False:  # 收回的线与网页那边", "收回意向"),
    ("                    if status < 500:  # 收回的线与网页那边", "                    if True:  # 收回的线与网页那边", "收回意向"),
    ("                        await self.soft(self.farm.clear_running, cfg.id, who)\n                    if status == 404:",
     "                        await self.soft(self.farm.clear_running, cfg.id, \"system\")\n                    if status == 404:", "收回意向"),
    ("                except NoAnswer:\n                    raise Problem(502, SENT_UNKNOWN, \"unknown\") from None",
     "                except NoAnswer:\n                    await self.soft(self.farm.clear_running, cfg.id, who)\n                    raise Problem(502, SENT_UNKNOWN, \"unknown\") from None", "不知道"),
    ("\n                raise Problem(502, SENT_UNKNOWN, \"unknown\")\n",
     "\n                await self.soft(self.farm.clear_running, cfg.id, who)\n                raise Problem(502, SENT_UNKNOWN, \"unknown\")\n", "不知道"),
    ("        if mine & self.starting:\n", "        if False:\n", "并发"),
    ("        self.starting |= mine\n", "", "并发"),
    ("        self.starting |= mine\n", "        await asyncio.sleep(0)\n        self.starting |= mine\n", "同时到"),  # 核完让出去一拍才占上
    ("            self.starting -= mine\n", "            pass\n", "刚发过"),  # 办完了不放开：过了 90 秒也开不了
    ("mine = {cfg.id, str(cfg.host)}", "mine = {(who, cfg.id), (who, str(cfg.host))}", "并发，两个程序"),  # 占着的要按打印机，不按程序
    ("mine = {cfg.id, str(cfg.host)}", "mine = {cfg.id}", "同一台"),  # 只认编号：删掉又加回来的那台不认得
    ("mine = {cfg.id, str(cfg.host)}", "mine = {cfg.id}", "并发，删了又加"),
    ("mine = {cfg.id, str(cfg.host)}", "mine = {str(cfg.host)}", "同一台"),  # 只认地址：换了地址的那台不认得
    ("self.started.update(dict.fromkeys(mine, self.tick()))", "self.started[cfg.id] = self.tick()", "同一台"),
    ("            await self.soft(self.farm.set_running, cfg.id, who)\n", "", "算在谁名下"),
    # 等「打印」页回了话才记是谁开的：两处一起改
    ([("            await self.soft(self.farm.set_running, cfg.id, who)\n", ""),
      ('                if status == 200 and said.get("ok") is True:\n', '                if status == 200 and said.get("ok") is True:\n                    await self.soft(self.farm.set_running, cfg.id, who)\n')],
     None, "先记后发"),
    # 「打印」页的门钥匙：每一种请求都带，收件口不带
    ("{**(headers or {}), self.farm.PASS_HEADER: self.door}, body, **how)", "headers, body, **how)", "门钥匙"),
    ("        self.tell, self.door = tell, door or \"\"\n", "        self.tell, self.door = tell, \"\"\n", "门钥匙"),
    ("            return await asyncio.to_thread(self.knock, method, path, **how)", "            return await asyncio.to_thread(self.wire.call, method, self.page + path, **how)", "门钥匙"),
    ('                status, headers, _ = self.knock("HEAD", f"/api/jobs/{file_id}/file", read_s=5.0)',
     '                status, headers, _ = self.wire.call("HEAD", f"{self.page}/api/jobs/{file_id}/file", read_s=5.0)', "门钥匙"),
    ('asyncio.to_thread(self.knock, "POST", f"/api/printer/bed-clear?printer={their}", read_s=10.0)',
     'asyncio.to_thread(self.wire.call, "POST", f"{self.page}/api/printer/bed-clear?printer={their}", read_s=10.0)', "门钥匙"),
    ('                        self.knock, "POST", f"/api/jobs/{file_id}/print?printer={their}", {"Content-Type": "application/json"},',
     '                        self.wire.call, "POST", f"{self.page}/api/jobs/{file_id}/print?printer={their}", {"Content-Type": "application/json"},', "门钥匙"),
    ('self.wire.upload, f"{self.inbox}/api/files/local", path, name, send,',
     'self.wire.upload, f"{self.inbox}/api/files/local", path, name, {**send, self.farm.PASS_HEADER: self.door},', "门钥匙"),
    ('            raise Problem(502, "The print page could not be reached.") from None', '            raise Problem(502, f"The print page could not be reached (key {self.door}).") from None', "门钥匙"),
    ('            raise Problem(502, "The print page did not answer.") from None\n\n    async def page_json',
     '            log.warning("API v1: no answer, key %s", self.door)\n            raise Problem(502, "The print page did not answer.") from None\n\n    async def page_json', "门钥匙"),
    # 开打与收文件的钥匙从调用方的头里拿
    ("        name = self.who(headers)\n", '        name, self.door = self.who(headers), headers.get("x-loft-gate") or self.door\n', "门钥匙"),
    # 真的那条线：没等到回答就换一条连接再发一遍（不管哪种没等到；只在对方断了线的时候；整个函数再来一次）
    ("            except (OSError, http.client.HTTPException) as e:\n",
     "            except (OSError, http.client.HTTPException):\n                link.close()\n                link.timeout = read_s\n                try:\n"
     "                    link.request(method, to.path or \"/\", body=body, headers=headers or {})\n                    link.getresponse()\n"
     "                except (OSError, http.client.HTTPException):\n                    pass\n                raise NoAnswer(\"resent\") from None\n"
     "            except ZeroDivisionError as e:\n", "真的线只发一次"),
    ("            except (OSError, http.client.HTTPException) as e:\n",
     "            except http.client.RemoteDisconnected:\n                if \"again\" in (headers or {}):\n                    raise NoAnswer(\"resent\") from None\n"
     "                return self.call(method, url, {**(headers or {}), \"again\": \"1\"}, body, connect_s, read_s, most)\n"
     "            except (OSError, http.client.HTTPException) as e:\n", "真的线只发一次"),
    ("            except (OSError, http.client.HTTPException) as e:\n",
     "            except TimeoutError:\n                if \"again\" in (headers or {}):\n                    raise NoAnswer(\"resent\") from None\n"
     "                return self.call(method, url, {**(headers or {}), \"again\": \"1\"}, body, connect_s, read_s, most)\n"
     "            except (OSError, http.client.HTTPException) as e:\n", "真的线只发一次"),
    # 到「打印」页那个容器的线
    ('                                           "Content-Length": str(len(head) + os.path.getsize(path) + len(tail))},', "                                           },", "报出总大小"),
    ("            link.sock.settimeout(read_s)\n", "", "真的线等多久"),  # 连接的 5 秒一直用到底：开打 5 秒没回话就说「不知道」
    ("                raise NotSent(type(e).__name__) from None", "                raise NoAnswer(type(e).__name__) from None", "没连上"),
    ("                raise NoAnswer(type(e).__name__) from None", "                raise NotSent(type(e).__name__) from None", "没等到"),
    ("        to = urllib.parse.urlsplit(url)\n        link = http.client.HTTPConnection(to.hostname, to.port or 80, timeout=connect_s)\n        try:\n            try:\n                link.connect()\n            except OSError as e:\n                raise NotSent(type(e).__name__) from None",
     "        to = urllib.parse.urlsplit(url)\n        link = http.client.HTTPConnection(to.hostname, to.port or 80, timeout=connect_s)\n        try:\n            try:\n                link.connect()\n            except OSError as e:\n                raise NotSent(str(e) + url) from None", "没连上"),
]


def broken(source, base, case):
    """把 api_v1.py 改坏一处再查一遍。抓到了返回空的，没抓到返回一句话。"""
    old, new, tag = case
    edits = old if isinstance(old, list) else [(old, new)]  # 一处故障可以由几处改动组成
    old, new = edits[0]
    for a, b in edits:
        source = source.replace(a, b)
    try:
        compile(source, "api_v1.py", "exec")
    except SyntaxError as e:
        return f"{old[:70]!r}：改出来的是语法错误，不算数：{e}"
    found = check(source, base)
    if not any(f"[{tag}]" in e for e in found):
        return f"（应由「{tag}」报出）没有被抓到：{old[:70]!r} → {new[:70]!r}；报出来的是 {[e[:60] for e in found][:4]}"
    return ""


def main() -> int:
    if sys.argv[1:] not in ([], ["--all"], ["--quick"]):
        sys.exit("test_api_v1.py [--quick | --all]")
    os.environ["TZ"] = "UTC0"  # 「打印」页那个容器的钟，compose.yaml 里定的是 UTC；用 POSIX 的写法，没有时区库也一样
    time.tzset()
    source = SOURCE.read_text(encoding="utf-8")
    server = Listener(("127.0.0.1", 0), Echo)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        errs = check(source, base)
        ran, more = real_starlette(module(source))
        errs += [f"[真的 starlette] {e}" for e in more]
        errs += [f"故障注入：原文在 api_v1.py 里应当恰好出现一次，出现了 {source.count(a)} 次：{a[:70]!r}"
                 for old, new, _ in CASES for a, _ in (old if isinstance(old, list) else [(old, new)]) if source.count(a) != 1]
        if errs:
            print("\n".join(f"✗ {e}" for e in errs))
            return 1
        step = {"--all": 1, "--quick": 0}.get("".join(sys.argv[1:]), 4)
        mine = CASES[datetime.date.today().toordinal() % step::step] if step else []  # 不是全跑的时候，每天轮一批
        with concurrent.futures.ProcessPoolExecutor(int(os.environ.get("TEST_WORKERS") or min(6, (os.cpu_count() or 2) + 1))) as pool:
            missed = [m for m in pool.map(functools.partial(broken, source, base), mine) if m]
        if missed:
            print("\n".join(f"✗ 改坏了却没抓到：{m}" for m in missed))
            return 1
    finally:
        server.shutdown()
    print(f"OK api_v1.py: {len(module(source).PATHS)} addresses; {len(mine)} of {len(CASES)} deliberate faults tried, all caught; "
          f"with the real starlette and httpx: {'yes' if ran else 'not installed here, skipped'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
