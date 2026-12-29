#!/usr/bin/env python3
"""layer/ 里的程序和页面，行为对不对。真的执行，上游换成替身；页面在 node 里跑，样子在真的 Chromium 里量。

  1. 启动脚本 launcher.py：绕过了上游两处摄像头缺陷、认得出「校准中」、把自己的文件加进首页、通知只发到认得的那几种服务、第二个摄像头、打印记录里的用时；
  2. 「打印」页 print_page.py：门（不带钥匙的一律 403）、一台打印机同时只办一次开打、断了会重新登录；
  3. 收件口 handover.py：只存文件。叫它「直接打印」会被拒，别的机型的 G-code 不收，拒收时不留垃圾；
  4. 各页的样子和文字：总览、控制、人员、打印、切片页上盖的那层样式，大屏、手机上放不放得下；
  5. 我们的样式和脚本用到的上游名字，上游真的有；
  6. 「设备」「打印」两页的中文没有漏翻的句子，也不影响发给打印机的内容（check_words.py，跟着这一份跑）。

自带故障注入（CASES）：把源码改坏一处，对应的断言必须报错。只用标准库，另要 node 和一个 Chromium：没有就说缺什么、不往下跑。
  python3 tests/test_pages.py              全部断言，加上抽出来的一部分故障注入（几分钟之内）
  python3 tests/test_pages.py --all        全部故障注入
"""
import ast
import asyncio
import base64
import collections
import concurrent.futures
import contextlib
import ctypes
import datetime
import functools
import gzip
import html
import http.server
import io
import importlib.util
import itertools
import json
import linecache
import logging
import multiprocessing
import os
import pathlib
import re
import runpy
import shutil
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request

import check_words
import fetch_upstream
import no_fsync  # noqa: F401  临时库不等落盘，见它的文件头
import slicer_names

ROOT = pathlib.Path(__file__).resolve().parent.parent
HANG_S = 300  # 起一个 node / bash 最多等多久：只防真的卡死。平时一两秒，机器忙的时候 30 秒不够
MAIL_TO = "sam@example.com"
MAIL_A, MAIL_B = f"mailto://{MAIL_TO}", "mailtos://kim@example.com"  # 两条各自都是「单独一个邮件地址」
DOOR = "d" * 40  # 测试里「打印」页的门钥匙
HOOK = "json://print.test/api/sender?+X-Loft-User=bob"  # 通用 webhook：带着自己写的头往「打印」页发
TWO = [MAIL_A + "/x" + gap + HOOK for gap in " ,;\t"]  # 一条里藏着第二个地址：上游的检查放过这四条，Apprise 发的时候拆成两个
# 另外几种能发的：ntfy（公共的、自己家的服务器）、Telegram、Discord、Pushover。编号、令牌都是凑够长度的假的
NTFY, NTFY_HOME = "ntfy://my-long-random-topic", "ntfys://kim:pw@ntfy.example/my-long-random-topic"
OTHERS = [NTFY, NTFY_HOME, "NTFY://my-long-random-topic", "ntfy://192.0.2.9:8080/my-long-random-topic", "tgram://123456789:" + "A" * 35 + "/987654321", "discord://" + "1" * 18 + "/" + "a" * 68, "pover://" + "u" * 30 + "@" + "t" * 30]
HIDDEN = [f"{NTFY} {HOOK}", "ntfy://192.0.2.9/my-long-random-topic,json://print.test/x", f"{OTHERS[4]};json://print.test/x", f"{OTHERS[5]} form://c"]  # 后面藏着一个 webhook
BOOM = MAIL_A + "/boom"  # 不是实测：替身读到它就出错，看「读不出会发到哪里」时发不发
INCOMPLETE = "that address isn't complete for this service - check it against the guide"
_E, _J, _F = "NotifyEmail", "NotifyJSON", "NotifyForm"
# Apprise 2.4.0 对这些地址的实测（在 PrintFloor 0.31.0 的镜像里、新进程里导入，没有我们的补丁）：
# 地址 → (Apprise.instantiate 得到的类名, Apprise().add 之后里面各项的类名)。发信库的替身只答这张表；用到表里没有的地址，先去量。
APPRISE_READ = {
    MAIL_A: (_E, [_E]), MAIL_B: (_E, [_E]), f" {MAIL_A} ": (_E, [_E]), MAIL_A + "/x": (_E, [_E]),
    f"{MAIL_A}?to={MAIL_TO},kim@example.com": (_E, [_E]),  # 逗号后面没有 "://"：还是一个地址（一封信两个收件人）
    **{url: (_E, [_E, _J]) for url in TWO},
    MAIL_A + "/x\n" + HOOK: (None, [_E, _J]), MAIL_A + " " + HOOK: (None, [_E, _J]),  # 这两条上游自己也不收；可以前存下的照样会被拆开
    MAIL_A + "/x  ,  jsons://a/b form://c": (_E, [_E, _J, _F]), f"{MAIL_A} {MAIL_B}": (None, [_E, _E]),
    f"MAILTO://{MAIL_TO}/x JSON://a/b": (_E, [_E, _J]),
    "json://127.0.0.1:8765/api/printers/p1/control": (_J, [_J]), "json://print.test/api/sender": (_J, [_J]), "jsons://h/x": (_J, [_J]),
    "FORMS://h/y": (_F, [_F]), "ntfy://h/t": ("NotifyNtfy", ["NotifyNtfy"]), "apprise://h/y": ("NotifyAppriseAPI", ["NotifyAppriseAPI"]),
    **{url: (kind, [kind]) for url, kind in zip(OTHERS, ["NotifyNtfy"] * 4 + ["NotifyTelegram", "NotifyDiscord", "NotifyPushover"], strict=True)},
    HIDDEN[0]: ("NotifyNtfy", ["NotifyNtfy", _J]), HIDDEN[1]: ("NotifyNtfy", ["NotifyNtfy", _J]), HIDDEN[2]: ("NotifyTelegram", ["NotifyTelegram", _J]), HIDDEN[3]: ("NotifyDiscord", ["NotifyDiscord", _F]),
    "gotify://h/" + "t" * 15: ("NotifyGotify", ["NotifyGotify"]), "tgram://nonsense": (None, []),
    "nonsense": (None, []), "mailto://x": (None, []), BOOM: (_E, OSError),
}
# 上游 notify.check_url（没打补丁、42 种服务都许）在同一处对其中几条的原话：None = 收下。上游检查的替身要与它一字不差。
UPSTREAM_SAID = {
    MAIL_A: None, **{url: None for url in TWO}, MAIL_A + "/x  ,  jsons://a/b form://c": None, "ntfy://h/t": None, **{url: None for url in (*OTHERS, *HIDDEN)}, "tgram://nonsense": INCOMPLETE,
    MAIL_A + "/x\n" + HOOK: INCOMPLETE, f"{MAIL_A} {MAIL_B}": INCOMPLETE, "mailto://x": INCOMPLETE,
    "nonsense": "an address starts with the service, e.g. ntfy:// or tgram://", "": "enter an address",
}


COMPOSE = (ROOT / "compose.yaml").read_text(encoding="utf-8")
APPS = re.search(r'(?m)^ +PF_APPS: "(.*)"$', COMPOSE).group(1)
# 装了 Rinkhals 的那台（Left）的 Moonraker 自己答的两句：照真的回答的形状写的
MOON_INFO = '{"result": {"config_file": "rinkhals_gklib.cfg", "cpu_info": "1 core ARMv7 Processor rev 5 (v7l)", "device_type": "Anycubic Kobra S1", "group_id": 0, "hostname": "", "klipper_path": "", "log_file": "/tmp/gklib.log", "print_size": "250*250*250mm", "process_id": 1000, "python_path": "", "software_version": "", "state": "ready", "state_message": "Printer is ready", "user_id": 0}}'
MOON_SERVER = '{"result": {"klippy_connected": true, "klippy_state": "ready", "components": ["secrets", "template", "klippy_connection", "jsonrpc", "internal_transport", "application", "websockets", "database", "dbus_manager", "file_manager", "authorization", "klippy_apis", "shell_command", "machine", "data_store", "proc_stats", "job_state", "job_queue", "history", "http_client", "announcements", "webcam", "extensions", "power", "kobra", "mmu_ace", "memory_manager", "octoprint_compat"], "failed_components": [], "registered_directories": ["config", "logs", "gcodes", "config_examples", "docs"], "warnings": [], "websocket_count": 0, "moonraker_version": "v0.9.3-86-g3c1f318", "missing_klippy_requirements": [], "api_version": [1, 5, 0], "api_version_string": "1.5.0"}}'
JUNK = ("rinkhals", 7, True, ["p1"], {"p1": "rinkhals"}, {"p1": None}, {"p1": ["layer", "host"]})  # 我们记在上游设置表里的东西，认不出来的几种样子
MAX_JPEG = 8_000_000


# 下面两个函数逐字抄自上游 v0.31.0 的 app/cameras.py：launcher.py 第 10 节直接用它们
def _opener_for(url: str):
    """urllib opener that handles user:pass@ in the URL (basic/digest)."""
    p = urllib.parse.urlsplit(url)
    if not p.username:
        return urllib.request.build_opener(), url
    clean = urllib.parse.urlunsplit(p._replace(netloc=p.hostname + (f":{p.port}" if p.port else "")))
    pm = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    pm.add_password(None, clean, urllib.parse.unquote(p.username), urllib.parse.unquote(p.password or ""))
    return urllib.request.build_opener(urllib.request.HTTPBasicAuthHandler(pm),
                                       urllib.request.HTTPDigestAuthHandler(pm)), clean


def _read_mjpeg(resp, emit, stop: threading.Event) -> None:
    buf = b""
    while not stop.is_set():
        chunk = resp.read(65536)
        if not chunk:
            raise ConnectionError("camera stream ended")
        buf += chunk
        while True:
            a = buf.find(b"\xff\xd8")
            if a < 0:
                buf = buf[-1:]
                break
            b = buf.find(b"\xff\xd9", a + 2)
            if b < 0:
                buf = buf[a:]
                if len(buf) > MAX_JPEG:
                    buf = b""
                break
            emit(buf[a:b + 2])
            buf = buf[b + 2:]


SECOND_URL = "http://cam.test:8080/stream?token=PLANTED-SECOND"  # 跑 launcher.py 时配给 p1 的另一个摄像头：这个地址不许出现在任何回答和日志里
API_DOOR, API_KEYS = "api-door.test", "wall-bot=PLANTED-FAKE-TOKEN-not-a-real-one"  # 跑 launcher.py 时给它的环境：入口的名字、一把假令牌


def down(status: int, title: str, text: str) -> tuple:
    """上游 app/shell.py 的 _page，原样：别的页没在运行时，它现做的那一页。"""
    body = (f"<!doctype html><meta charset=utf-8><title>{html.escape(title)}</title>"
            "<body style=\"font:15px system-ui,sans-serif;padding:40px;color:#889\">"
            f"<h2 style=\"font-weight:600\">{html.escape(title, quote=False)}</h2><p>{html.escape(text, quote=False)}</p>").encode()
    return status, [(b"content-type", b"text/html; charset=utf-8"), (b"content-length", str(len(body)).encode()),
                    (b"cache-control", b"no-store")], body


# 上游 v0.31.0 的 app/history.py：observe 到 _close 五个函数逐字照抄（launcher.py 第 11 节包着它们）；时钟换成 CLOCK，表只留用到的列
HISTORY_PY = '''import json, sqlite3, threading
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from app.models import ConnState, JobState
PrinterConfig = PrinterStatus = object
ACTIVE = {JobState.PRINTING, JobState.PREPARING, JobState.PAUSED}
RUNNING = {JobState.PRINTING, JobState.PREPARING}          # paused time doesn't count as print time
END = {JobState.FINISHED: "finished", JobState.FAILED: "failed", JobState.ERROR: "failed",
       JobState.CANCELLED: "cancelled"}
MAX_GAP_S = 120          # longer gaps between updates (offline, dashboard down) aren't counted
FLUSH_S = 60


def _now() -> datetime:
    return datetime.fromtimestamp(CLOCK[0], timezone.utc)


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def usage_key(cfg: PrinterConfig) -> str:
    return f"printer:{cfg.id}"


class _Open:
    def __init__(self, row_id: int, sig: str, seconds: float):
        self.row_id, self.sig, self.seconds = row_id, sig, seconds
        self.last: Optional[datetime] = None
        self.flushed = _now()
        self.filament: list[str] = []


class History:
    def __init__(self, db):
        self.db, self.lock, self.open = db, threading.Lock(), {}

    def _ensure_usage(self, key):
        pass

    def observe(self, cfg: PrinterConfig, st: PrinterStatus) -> list[dict[str, Any]]:
        """Feed every status update. Returns events: job_started / job_ended (for notifications)."""
        if st.connection != ConnState.ONLINE:
            return []                                          # keep the job open; gap isn't counted
        key, now, events = usage_key(cfg), _now(), []
        self._ensure_usage(key)
        job = st.job
        sig = (job.file_name or job.name or "").strip()
        cur = self.open.get(cfg.id)
        if not cur and st.state in END and sig:                # it ended while the dashboard wasn't running
            cur = self._resume(cfg, key, sig, within=timedelta(days=4))
            if cur:
                self.open[cfg.id] = cur

        if st.state in ACTIVE and sig:
            if cur and cur.sig != sig:                         # a different job started: close the old one
                events.append(self._close(cfg, cur, "unknown", None))
                cur = None
            if not cur:
                cur = self._resume(cfg, key, sig) or self._start(cfg, key, sig, job, now)
                if cur.last is None and not getattr(cur, "resumed", False):
                    events.append({"type": "job_started", "printer_id": cfg.id, "printer": cfg.name,
                                   "job": job.name or sig})
                self.open[cfg.id] = cur
            if cur.last is not None and st.state in RUNNING and not st.job.transferring:   # download time is not print time
                cur.seconds += min(max((now - cur.last).total_seconds(), 0), MAX_GAP_S)
            cur.last = now
            for u in st.filament:
                for s in u.slots:
                    if s.active and s.present:
                        tag = " ".join(x for x in (s.material, s.color_hex) if x)
                        if tag and tag not in cur.filament:
                            cur.filament.append(tag)
            if (now - cur.flushed).total_seconds() >= FLUSH_S:
                self._flush(cur)
        elif cur:
            result = END.get(st.state, "unknown")              # idle/unknown without an end state
            ev = self._close(cfg, cur, result, job.elapsed_s if sig == cur.sig else None)
            if st.reason and result in ("failed", "cancelled"):
                ev["reason"] = st.reason
            events.append(ev)
        return [e for e in events if e]

    def _start(self, cfg, key, sig, job, now) -> _Open:
        started = now - timedelta(seconds=job.elapsed_s) if job.elapsed_s else now
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO jobs (usage_key, printer_id, printer_name, job_name, file_name, started_at, print_seconds, "
                "external_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (key, cfg.id, cfg.name, job.name, job.file_name, _iso(started), float(job.elapsed_s or 0), job.task_id))
            self.db.commit()
        return _Open(cur.lastrowid, sig, float(job.elapsed_s or 0))

    def _resume(self, cfg, key, sig, within: Optional[timedelta] = None) -> Optional[_Open]:
        """Dashboard restarted mid-print: continue the open row for the same job."""
        with self.lock:
            r = self.db.execute("SELECT id, print_seconds, filament FROM jobs WHERE usage_key = ? AND ended_at IS NULL "
                                "AND COALESCE(file_name, job_name) = ? AND started_at >= ? ORDER BY id DESC LIMIT 1",
                                (key, sig, _iso(_now() - within) if within else "")).fetchone()
        if not r:
            return None
        o = _Open(r[0], sig, float(r[1]))
        o.filament = json.loads(r[2] or "[]")
        o.resumed = True                                       # type: ignore[attr-defined]
        return o

    def _flush(self, cur: _Open) -> None:
        with self.lock:
            self.db.execute("UPDATE jobs SET print_seconds = ?, filament = ? WHERE id = ?",
                            (cur.seconds, json.dumps(cur.filament), cur.row_id))
            self.db.commit()
        cur.flushed = _now()

    def _close(self, cfg, cur: _Open, result: str, printer_elapsed: Optional[int]) -> dict[str, Any]:
        secs = max(cur.seconds, float(printer_elapsed or 0))   # printer's own elapsed is exact when reported
        with self.lock:
            self.db.execute("UPDATE jobs SET ended_at = ?, result = ?, print_seconds = ?, filament = ? WHERE id = ?",
                            (_iso(_now()), result, secs, json.dumps(cur.filament), cur.row_id))
            row = self.db.execute("SELECT job_name, file_name FROM jobs WHERE id = ?", (cur.row_id,)).fetchone()
            self.db.commit()
        self.open.pop(cfg.id, None)
        return {"type": "job_ended", "printer_id": cfg.id, "printer": cfg.name, "result": result,
                "job": row[0] or row[1], "print_seconds": secs, "job_id": cur.row_id, "file_name": row[1]}
'''
JOBS_TABLE = ("CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, usage_key TEXT, printer_id TEXT, printer_name TEXT, job_name TEXT, file_name TEXT, "
              "started_at TEXT, ended_at TEXT, result TEXT, print_seconds REAL, filament TEXT NOT NULL DEFAULT '[]', external_id TEXT)")


def load() -> dict:
    return {f"layer/{p.name}": p.read_text(encoding="utf-8") for p in sorted((ROOT / "layer").iterdir()) if p.is_file()}


def once(look):
    """同样的几份文件只查一遍。只记没改坏的：改坏的有一千多条，每一条都是新的，记下来用不上，内存只涨不落。"""
    known = {}

    @functools.wraps(look)
    def run(*args):
        if args in known:
            return known[args]
        got = look(*args)
        if not CLEAN:
            known[args] = got
        return got
    return run


def needed(look):
    """没改坏的那一遍，记下它看了哪几份文件；改坏的那一份它不看，结论就还是那时候的（没有错），不用再查。"""
    seen = set()

    class Watched(collections.UserDict):
        def __getitem__(self, name):
            seen.add(name)
            return self.data[name]

    @functools.wraps(look)
    def run(files):
        if not CLEAN:
            return look(Watched(files))
        return look(files) if any(files[n] != CLEAN[n] for n in seen) else []
    return run


def code(text: str) -> str:
    """去掉整行注释：注释里提到的写法不算数。"""
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))


@contextlib.contextmanager
def modules(**fakes):
    """临时换上假模块（键里的 __ 代表点），顺带还原 sys.path 与 runpy。"""
    fakes = {k.replace("__", "."): v for k, v in fakes.items()}
    saved, path, run = {k: sys.modules.get(k) for k in fakes}, list(sys.path), runpy.run_module
    sys.modules.update(fakes)
    try:
        yield
    finally:
        sys.path[:], runpy.run_module = path, run
        for k, v in saved.items():
            sys.modules.pop(k, None) if v is None else sys.modules.__setitem__(k, v)


def unpack(files: dict, where: pathlib.Path) -> pathlib.Path:
    where.mkdir(parents=True)
    for n, text in files.items():
        (where / n.removeprefix("layer/")).write_text(text, encoding="utf-8")
    return where


def first_library() -> dict:
    """setup/setup.py 第一次写进「切片」页的那份设置：两台打印机，左边一个料槽，右边四个。"""
    ran = runpy.run_path(str(ROOT / "setup/setup.py"))
    made = json.loads((ROOT / "setup/slicer.json").read_text(encoding="utf-8"))
    rows = ran["read_printers"]("Left Kobra S1=10.0.0.1, Right Kobra S1=10.0.0.2 slots=4")
    return {**{k: made[k] for k in ("schema", "processes", "filaments", "calibrations")}, "printers": [ran["slicer_printer"](p, made) for p in rows]}


@needed
def launcher_errors(files: dict) -> list:
    """执行 layer/launcher.py，上游的几个模块换成假的；返回与期望不符的行为。"""
    served = []  # 上游起服务器时给 uvicorn.run 的参数
    class Bad(Exception):
        pass

    class Refused(Exception):
        pass

    class Unreachable(Exception):  # 上游的 errors.PrinterUnreachable
        pass

    class Response:
        def __init__(self, body, status=200, headers=None, media_type=None):
            self.body, self.status, self.headers, self.media_type = body, status, headers or {}, media_type

    class Raw:  # 假的 PyAV 包：good=False 时解码报错。每 10 个包一个关键帧，和打印机一样
        def __init__(self, good, n):
            self.good, self.is_keyframe, self.data = good, n % 10 == 0, nal(n)[:None if good != "short" else -1]
            self.size = len(self.data)

        def __bytes__(self):
            return self.data

        def decode(self):
            if not self.good:
                raise Bad
            return ["frame"]

    class Container:
        def __init__(self, goods):
            self.goods, self.closed = goods, False
            self.streams = types.SimpleNamespace(video=[types.SimpleNamespace(codec_context=types.SimpleNamespace(extradata=b"head"))])

        def demux(self, _stream):
            return iter([Raw(g, n) for n, g in enumerate(self.goods)])

        def close(self):
            self.closed = True

    class AnycubicFlv:
        goods, opened, driver = (), {}, "anycubic.kobra_s1"  # driver：测试里同一个对象既当打印机、又当它的源
        cfg = types.SimpleNamespace(id="p1")

        def _open(self, av):
            return av.open("flv", options={"rw_timeout": "9"})

    def av_open(_url, options=None):
        AnycubicFlv.opened = options
        return Container(AnycubicFlv.goods)

    class PrinterConfig:  # 上游 store.PrinterConfig 里用到的那几样，只收写明名字的
        def __init__(self, *, id, name, driver, host, settings):  # noqa: A002
            self.id, self.name, self.driver, self.host, self.settings = id, name, driver, host, settings

    class MjpegUrl:
        def __init__(self, cfg, url):
            self.cfg, self.url = cfg, url

    def source_for(cfg):  # 上游的：登记过的打印机才归它管。camera.h264 用的原样还回去
        return cfg

    class Feed:  # 上游 cameras.Feed 的规矩：有人看才开源，开着就不再开；出错时旧的那一张还留着，下一张到了才清掉 error。等的时间缩成 1/10。
        #          stop() 只打个招呼、清掉手上的：那条线程读完手上这一口才走，走之前还会再交一张（测试里就是 stop() 之后再 push 一次）
        opened = []
        running = property(lambda self: self.on)

        def __init__(self, cfg):
            self.cfg, self.seq, self.frame, self.error, self.viewers, self.on, self.waits = cfg, 0, None, None, 0, False, []

        def ensure_running(self):
            if not self.on:
                self.on, self.error = True, None
                source = cams.source_for(self.cfg)
                Feed.opened.append((type(source).__name__, source.url))

        def add_viewer(self):
            self.viewers += 1
            self.ensure_running()

        def remove_viewer(self):
            self.viewers = max(0, self.viewers - 1)

        def push(self, img):
            self.frame, self.seq, self.error = img, self.seq + 1, None

        def stop(self):
            self.frame, self.seq, self.on = None, 0, False

        def _fail(self, why):  # 上游的原样：只记下这一句（它还叫醒等着的人，这里用不着）
            self.error = why

        async def next_frame(self, after, timeout):
            self.waits.append(timeout)
            until = time.monotonic() + timeout / 10
            while self.seq <= after:
                if time.monotonic() > until:
                    return None
                await asyncio.sleep(0.001)
            return self.seq, self.frame

    class Cameras:  # 上游 cameras.Cameras：一个编号一路；同一个编号换了一份配置，就把原来那一路停掉重开
        def __init__(self):
            self.feeds = {}

        def feed(self, cfg):
            same = lambda f: (f.cfg.driver, f.cfg.host, f.cfg.settings) == (cfg.driver, cfg.host, cfg.settings)  # noqa: E731
            if cfg.id not in self.feeds or not same(self.feeds[cfg.id]):
                self.feeds[cfg.id] = Feed(cfg)
            return self.feeds[cfg.id]

        def forget(self, pid):
            if pid in self.feeds:
                self.feeds.pop(pid).stop()

    class State:  # 上游 parse.State 里启动脚本用到的那几样
        def __init__(self):
            self.status_word, self.project, self.error, self.job_state, self.task_id = "free", None, None, "IDLE", None
            self.sub_state = None
            self.temp, self.lights, self.info = {}, {}, {}

        def merge(self, msg, kind):
            if kind == "info":
                self.status_word, self.project = msg["data"]["state"], msg["data"].get("project")
            if "job_state" in msg:
                self.job_state = msg["job_state"]
            if "error" in msg:
                self.error = msg["error"]
            return True

        def status(self, _printer_id):
            state = self.project.get("state", "PRINTING") if self.project else "IDLE" if self.status_word == "free" else "UNKNOWN"
            layers = (self.project or {}).get("layers", 0)
            return types.SimpleNamespace(state=state, busy_with=None, job=types.SimpleNamespace(layer=0, total_layers=layers, remaining_s=0, eta="now", elapsed_s=13080, sub_state=self.sub_state))

    class Printer:  # 上游的 AnycubicPrinter：命令发出去之前都记在 sent 里
        can_panel, _cloud, breaks, config = False, False, None, types.SimpleNamespace(id="p1")

        async def _session(self):  # 上游：一直连着才不返回；连不上、断了就抛出来，它把那句话写到页面上，过一会儿再试
            raise self.breaks

        def __init__(self, state="PRINTING", busy_with=None, project=None, answer=None, step=None, temp=None):
            self._state, self.sent, self.answer = State(), [], answer
            self._state.sub_state = step
            self._state.project, self._state.task_id = project, "t9"
            self._state.temp = {"target_nozzle_temp": 215, "target_hotbed_temp": "60"} if temp is None else temp
            self._state.lights = {2: {"status": 1}}
            heat = [types.SimpleNamespace(key=k, current=20.0, target=0.0) for k in ("nozzle", "bed", "chamber")]
            self.status = types.SimpleNamespace(state=state, busy_with=busy_with, temps=heat,
                                                fans=[types.SimpleNamespace(key=k, label=k, percent=5) for k in ("part", "aux", "box")])

        def control_blocked(self):
            return "blocked"

        async def _command(self, *message):
            self.sent.append(message)
            if self.answer is Refused:
                self._state.error = "refused"
                raise Refused("no")
            return self.answer

        def _publish_msg(self, kind, action):
            self.sent.append((kind, action))

    class Manager:  # 上游的 manager.Manager：设置表、任务消息、给页面的内容
        def __init__(self):
            self.saved, self.passed, self.told, self.notifier, self.drivers, self.frames, self.leased, self.filmed = {}, 0, 0, Notifier(), {}, [], [], []
            self.status = {}  # 打印机编号 → 它报的状态
            self.cameras = types.SimpleNamespace(feed=lambda p: self.filmed.append(p) or types.SimpleNamespace(seq=7, lease=lambda: self.leased.append(1), next_frame=self.next_frame))
            self.store = types.SimpleNamespace(get={"p1": 1, "p2": 1}.get, get_app_setting=lambda k: json.loads(self.saved.get(k, "null")),
                                               set_app_setting=lambda k, v: self.saved.update({k: json.dumps(v)}))

        async def start(self, drivers=True):
            await asyncio.sleep(0.003)  # 上游在这里读库、连上每一台
            self.started = drivers

        def on_job_event(self, ev):
            self.passed += 1
            if self.notifier.mail:
                self.notifier._enqueue(*self.notifier.mail, "finished", ev["printer_id"])

        def printer_view(self, cfg, locs=None):
            return {"id": cfg.id, "locs": locs}

        def broadcast_printers(self):
            self.told += 1

        async def next_frame(self, after, _left):
            assert after == 7 and self.leased, "要在占住摄像头之后、等比现在新的一帧"
            if self.frames[0] is None:
                return self.frames.pop(0)
            whole, picture = self.frames.pop(0)
            ran["TAPS"]["p1"].whole = whole
            return 8, picture

    class Notifier:  # 上游的 notify.Notifier：排队与发信
        def __init__(self):
            self.queued, self.plain, self.mail = [], [], None

        def _enqueue(self, *what):
            self.queued.append(what)

        async def send_now(self, title, body, urls):
            self.plain += [(title, body, [u]) for u in urls]
            return True, None

    class Apprise:  # 假的发信库：记下附件的内容；一条地址里有哪几种服务，照 APPRISE_READ 的实测答
        sent, answer, unknown = [], True, []

        def __init__(self):
            self.urls, self.kinds = [], []

        @staticmethod
        def read(url, which):
            if url not in APPRISE_READ:
                Apprise.unknown.append(url)
                raise LookupError(f"not measured: {url!r}")
            got = APPRISE_READ[url][which]
            if got is OSError:
                raise OSError
            return got

        @staticmethod
        def instantiate(url):
            kind = Apprise.read(url, 0)
            return kind and type(kind, (), {"topics": ["t"]})()

        def add(self, url):
            self.kinds += Apprise.read(url, 1)
            self.urls.append(url)

        def __iter__(self):
            return (type(kind, (), {})() for kind in self.kinds)

        def notify(self, title, body, attach):
            Apprise.sent.append((title, body, self.urls, [pathlib.Path(f).read_bytes() for f in attach], [re.sub(r"^\d{8}-\d{6}", "", pathlib.Path(f).name) for f in attach]))
            answer = Apprise.answer if self.urls == [MAIL_A] else True  # 只有这个地址出问题
            if answer in ("slow", "late"):
                time.sleep({"slow": 0.5, "late": 0.15}[answer])
            if answer == "breaks":
                raise OSError
            return answer is True

    module = lambda name, **kw: types.SimpleNamespace(__name__=name, **kw)  # noqa: E731
    nal = lambda n: struct.pack(">IB", 1, n)  # noqa: E731  一个包：4 字节长度 + 内容
    cams = module("app.cameras", LEASE_S=8.0, FRAME_TIMEOUT_S=12.0, AnycubicFlv=AnycubicFlv, source_for=source_for, PrinterConfig=PrinterConfig, MjpegUrl=MjpegUrl, Feed=Feed, Cameras=Cameras,
                  _opener_for=_opener_for, _read_mjpeg=_read_mjpeg)
    parse = module("app.drivers.anycubic.parse", State=State, TEXT_STATE={"printing": "PRINTING", "finished": "FINISHED", "stoped": "CANCELLED"}, _int=lambda v: None if v is None else int(v))
    anycubic = module("app.drivers.anycubic", parse=parse, AnycubicPrinter=Printer, LIGHT_TYPE=2)
    av = module("av", error=types.SimpleNamespace(InvalidDataError=Bad), open=av_open)
    job_state = types.SimpleNamespace(**{s: s for s in ("IDLE", "UNKNOWN", "PRINTING", "PREPARING", "PAUSED", "FINISHED", "CANCELLED", "FAILED", "ERROR")})
    conn_state = types.SimpleNamespace(ONLINE="online", OFFLINE="offline")
    ran, seen, job = {}, [], {"task_id": 1}

    def decoded(goods):
        AnycubicFlv.goods = goods
        n, stream = 0, AnycubicFlv()._open(av)
        try:
            for packet in stream.demux(None):
                n += len(packet.decode())
        except Bad:
            return n, "重连"
        stream.close()
        return n, "没断" if stream.closed else "close 没传到底层"

    def kinds(data):
        """把发给浏览器的一串字节拆成 [(类型, 内容)]。"""
        out = []
        while data:
            size, kind, _at = struct.unpack(">IBd", data[:13])
            out.append((kind, data[13:13 + size]))
            data = data[13 + size:]
        return out

    async def video():
        """实时视频：从最近的关键帧看起、慢了就跳、坏包之后等关键帧、走了就不算人数。"""
        tap, key = ran["TAPS"]["p1"], [(0, b"head"), (1, nal(10))]
        decoded([True] * 13)
        late = tap.join()
        if kinds(await late.take(1)) != [*key, (2, nal(11)), (2, nal(12))]:
            seen.append("新来的人没有从最近一个关键帧看起")
        if AnycubicFlv.opened.get("rw_timeout") != "9" or int(AnycubicFlv.opened.get("analyzeduration", 5e6)) > 1e6:
            seen.append(f"打开视频流的参数不对（首帧要等很久）：{AnycubicFlv.opened}")
        for bad in (False, "short"):  # 解码报错的；还没报错、但内容缺了一截的
            decoded([True] * 3 + [bad] + [True] * 8)
            await asyncio.sleep(0)
            if kinds(await late.take(1)) != [(0, b"head"), (1, nal(0)), (2, nal(1)), (2, nal(2)), *key[1:], (2, nal(11))]:
                seen.append(f"坏包（{bad}）之后没有等到下一个关键帧：画面会花")
        ran["LATE_S"], wait = -1, ran["LATE_S"]  # 当成已经积压很久
        for n, kind in enumerate((1, 2, 2, 1, 2)):
            late.give(kind, ran["message"](kind, bytes([n])))
        ran["LATE_S"] = wait
        if kinds(await late.take(1)) not in ([], [(1, b"\3")]):
            seen.append("积压的时候没有整段丢掉、从关键帧接着看")
        tap.at -= 99
        if kinds(await tap.join().take(1)) != key[:1]:
            seen.append("流早就停了，还拿旧画面给新来的人")
        if await late.take(0.001) != b"":
            seen.append("没有新画面时应当返回空，好发心跳")

        tap.viewers.clear()
        feed = types.SimpleNamespace(error="camera off", n=0, lease=lambda: None)
        feed.add_viewer, feed.remove_viewer = (lambda: setattr(feed, "n", feed.n + 1)), (lambda: setattr(feed, "n", feed.n - 1))
        printer = AnycubicFlv()
        mgr = types.SimpleNamespace(store={"p1": printer, "p2": types.SimpleNamespace(driver="bambu.x1c")}, cameras=types.SimpleNamespace(feed=lambda _p: feed))
        ask = lambda pid: types.SimpleNamespace(path_params={"pid": pid}, app=types.SimpleNamespace(state=types.SimpleNamespace(mgr=mgr)))  # noqa: E731
        view = web.create_app().router["/api/printers/{pid}/camera.h264"]
        if [(await view(ask(p))).status for p in ("p1", "p2", "p3")] != [200, 415, 404]:
            seen.append("H.264 地址：有就给，别的摄像头 415（页面才会退回 JPEG），没有这台 404")
        body = (await view(ask("p1"))).body
        first, second = kinds(await anext(body)), kinds(await anext(body))
        if first != [(3, b"")] or second[:1] != key[:1] or (feed.n, len(tap.viewers)) != (1, 1):
            seen.append(f"H.264 地址发的内容不对：{first} {second}")
        await body.aclose()
        if (feed.n, len(tap.viewers)) != (0, 0):
            seen.append("人走了还算在看：摄像头会一直开着")

    def shown(*said):
        s = State()
        for kind, word, project in said:
            s.merge({"state": word, "data": {"state": word, "project": project}}, kind)
        st = s.status("x")
        return st.state, st.busy_with

    def told_early():
        s = State()
        s.status_word = None
        return [s.merge({"data": {"state": "free"}}, kind) for kind in ("tempature", "info", "tempature")]

    def errors_kept(*said):
        s = State()
        for msg in said:
            s.merge({"data": {"state": "busy", "project": job}, **msg}, "info" if "job_state" not in msg else "print")
        return s.error

    def time_left(**project):
        s = State()
        s.merge({"data": {"state": "busy", "project": project}}, "info")
        return tuple(v for k, v in vars(s.status("x").job).items() if k != "sub_state")

    async def panel():
        """实时控制：每种操作发给打印机的报文，和该拒绝的情形。"""
        on, idle, busy = {"project": job}, {"state": "IDLE"}, {"state": "IDLE", "busy_with": "Calibrating / busy"}
        paused, no = {**on, "state": "PAUSED"}, "拒绝"
        new, half = {**on, "temp": {}}, {**on, "temp": {"target_nozzle_temp": 215}}    # 刚重连上：温度还没报，或只报了一半
        level, zero = {**on, "state": "PREPARING", "step": "leveling"}, {**on, "state": "PREPARING", "step": "z_offset_calibrating"}
        hidden = {"project": {**job, "state": "z_offset_calibrating"}}    # 步骤名只写在任务里，上游说成「打印中」
        both = {"target_nozzle_temp": 215, "target_hotbed_temp": 60}
        for printer, action, args, want in (
                (on, "speed", {"level": 3}, ("print", "update", {"taskid": "t9", "settings": {"print_speed_mode": 3}})),
                (on, "speed", {"level": 4}, no), (on, "speed", {"level": True}, no), (on, "speed", {}, no), (idle, "speed", {"level": 1}, no),
                (on, "temp", {"heater": "nozzle", "target": 220}, ("tempature", "set", {**both, "type": 0, "target_nozzle_temp": 220})),
                (paused, "temp", {"heater": "bed", "target": 0}, ("tempature", "set", {**both, "type": 1, "target_hotbed_temp": 0})),
                (on, "temp", {"heater": "nozzle", "target": 169}, no), (on, "temp", {"heater": "nozzle", "target": 301}, no),
                (on, "temp", {"heater": "bed", "target": 111}, no), (on, "temp", {"heater": "bed", "target": "60"}, no),
                (on, "temp", {"heater": "chamber", "target": 40}, no), (idle, "temp", {"heater": "nozzle", "target": 200}, no),
                (idle, "temp", {"heater": "nozzle", "target": 0}, ("tempature", "set", {**both, "type": 0, "target_nozzle_temp": 0})),
                (busy, "temp", {"heater": "nozzle", "target": 0}, no), (busy, "fan", {"fan": "part", "percent": 0}, no),
                (on, "fan", {"fan": "part", "percent": 100}, ("fan", "setSpeed", {"fan_speed_pct": 100})),
                (idle, "fan", {"fan": "aux", "percent": 0}, ("fan", "setSpeed", {"aux_fan_speed_pct": 0})),
                (new, "temp", {"heater": "bed", "target": 5}, no), (half, "temp", {"heater": "nozzle", "target": 230}, no),
                (level, "temp", {"heater": "nozzle", "target": 230}, no), (zero, "speed", {"level": 3}, no),
                (hidden, "temp", {"heater": "nozzle", "target": 230}, no),
                (on, "fan", {"fan": "part", "percent": 101}, no), (on, "fan", {"fan": "box", "percent": 10}, no), (on, "print", {}, no),
                (busy, "light", {"on": True}, ("light", "control", {"type": 2, "status": 1, "brightness": 100})),
                (on, "light", {}, ("light", "control", {"type": 2, "status": 0, "brightness": 0}))):
            p = Printer(**printer)
            try:
                await p.panel_do(action, args)
                got = p.sent[0]
            except Refused:
                got = no if not p.sent else p.sent
            if got != want:
                seen.append(f"控制 {action} {args}（{printer}）：期望 {want}，得到 {got}")
        if [time_left(**p) for p in ({"state": "PREPARING"}, {"state": "PREPARING", "layers": 9}, {"state": "PRINTING"})] != [(None,) * 5, (0, 9, 0, "now", 13080), (0, 0, 0, "now", 13080)]:
            seen.append("准备中、层数还没算出来时，不能说「剩 0 分钟、0/0 层」，也不能拿上一个任务的用时当这一个的；算出来之后要照实说")
        p = Printer(project=job, answer={"code": 200})
        if await p.panel_do("speed", {"level": 1}) != "Done." or ("fan", "query") not in p.sent:
            seen.append("打印机确认之后没有说 Done.，或没有马上再问一次读数")
        ran["AGAIN_S"], p = 0.001, Printer(project=job, answer={"code": 200})
        await p.panel_do("speed", {"level": 1})
        before = p.sent.count(("info", "query"))
        await asyncio.sleep(0.05)
        if (before, p.sent.count(("info", "query"))) != (1, 2):
            seen.append("改完之后，要马上问一次、隔一会儿再问一次：打印机第一次回的可能还是旧的速度")
        fast = [Printer(**x) for x in (on, idle)]
        for p in fast:
            p._state.info = {"print_speed_mode": 3}
        if [p.panel_info()["speed"] for p in fast] != [3, None]:
            seen.append("空闲的打印机没有「现在的速度」：报的是上次的设置，不要给页面")
        if (await Printer(project=job).panel_do("speed", {"level": 1})) == "Done.":
            seen.append("打印机没有回应，却说做完了")
        p = Printer(project=job, answer=Refused)
        p._state.error = "old"
        with contextlib.suppress(Refused):
            await p.panel_do("speed", {"level": 1})
            seen.append("打印机拒绝了，页面却看不出来")
        if p._state.error != "old":
            seen.append("一次被拒的操作变成了打印机故障")
        info = Printer(project=job).panel_info()
        if (info["calibrating"], Printer(**level).panel_info()["calibrating"]) != (False, True):
            seen.append("任务开头的调平没有告诉页面，按钮不会变灰")
        if not Printer.can_panel or Printer().panel_blocked() != "blocked" or info["light"] is not True or info["start"] is not False \
                or [(h["key"], h["min"], h["max"]) for h in info["heaters"]] != [("nozzle", 170, 300), ("bed", 0, 110)] \
                or [f["key"] for f in info["fans"]] != ["part", "aux"]:
            seen.append(f"控制面板给页面的内容不对：{info}")

    class App:  # 上游的 FastAPI app：只记下加了哪些地址、外面包了哪几层
        def __init__(self):
            self.router, self.layers, self.state = Router(), [], types.SimpleNamespace(mgr=None)

        def add_middleware(self, layer, **how):
            self.layers.append((layer, how))

    class Http:  # 「打印」页：两台打印机（它自己的编号）、一个送来的文件；late：后来又送来的
        asked, late = [], []

        def __init__(self, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def request(self, method, url, headers=None):
            Http.asked.append((method, url, headers))
            data = {"printers": [{"id": "b", "name": "Right Kobra S1"}, {"id": "a", "name": "Left Kobra S1"}],
                    "history": [{"kind": "print"}, {"job": "j1", "model": "cup.gcode"}, *Http.late], "sender": {"ok": True}}[url.rsplit("/", 1)[-1]]
            return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)

    class Wire:  # api_v1.py 到「打印」页那个容器的线：收件口收下或不收，别的一概连不上（asked 记下去问的是哪里、带了什么头）。
        sent, answer, asked = [], 201, []  # upload 记下那一刻最后一次对「打印」页说的话

        def call(self, method, url, headers=None, *_a, **_k):
            Wire.asked.append((method, url, dict(headers or {})))
            raise api_mod.NotSent("no print page in this test")

        def upload(self, url, _path, name, headers=None, read_s=180.0):
            Wire.sent.append((url, name, dict(headers or {}), Http.asked[-1] if Http.asked else None))
            if Wire.answer != 201:
                return Wire.answer, {}, b'{"error": "This G-code is for another printer."}'
            return 201, {}, json.dumps({"files": {"local": {"name": name, "path": "20261226-120000-abc123", "origin": "local"}}, "done": True}).encode()

    async def programs():
        """给程序用的 /api/v1/（api_v1.py，它自己的行为在 test_api_v1.py 里测）：每个地址都挂上了、方法对；认的是令牌；
        从它那里上传的文件，「是谁送的」留的是网页 Send 的那一张条子（上传之前留、没被收下就收回），不放在给收件口的头里；
        它自己去问「打印」页的请求带着门钥匙（那一页只认带它的），交给收件口的不带；
        活动记在认人那一层的同一本账上；从给程序的入口来的请求只许走这组地址（入口的名字取自环境）。"""
        app = web.create_app()
        want = {path: methods for methods, path, _ in api_mod.PATHS}
        if {path: app.router.get((path, "methods")) for path in want} != want or len(want) < 18 or not all(callable(app.router.get(path)) for path in want):
            return seen.append("给程序用的 /api/v1/ 没有照 api_v1.py 的地址表挂全，或方法不对")
        rest = ["/api/v1/{rest:path}", "/api/v1"]  # 别的一切：没有的地址、不对的方法。挂在最后，什么方法都接（methods=None）
        if not all(callable(app.router.get(path)) and app.router[path, "methods"] is None for path in rest) or [p for p in app.router if isinstance(p, str)][-2:] != rest:
            seen.append("/api/v1/ 下面没有的地址没有自己的回答：上游的路由会答 307，把容器网络里的主机名和 http:// 写在 Location 里")
        if not made or sorted(made[-1].keys) != [API_KEYS.partition("=")[0]]:
            seen.append(f"/api/v1/ 认的令牌要正好是 PRINTFARM_API_KEYS 里配的那些，不多不少：{sorted(made[-1].keys) if made else '没造出来'}")
        gate = [how for layer, how in app.layers if layer is farm_mod.Gate][0]
        if gate.get("api_host") != API_DOOR:
            seen.append(f"给程序的入口叫什么（LOFT_API_HOST）没有交给认人那一层：从那条入口来的请求就不只限于 /api/v1/ 了：{gate.get('api_host')!r}")
        app.state.mgr = types.SimpleNamespace(store=types.SimpleNamespace(list=lambda: [], get=lambda _id: None))
        token, door, link = API_KEYS.partition("=")[2], "http://print.test/api/sender", "http://print.test:8081/api/files/local"

        async def upload(name, **headers):
            async def stream():
                yield b"; printer_model = Anycubic Kobra S1\nG28\n"
            head = {"content-length": "40", "x-loft-user": "eve", "x-auth-request-email": "eve", **headers}
            request = types.SimpleNamespace(method="POST", path_params={}, query_params={"name": name, "reason": "launcher test"}, stream=stream,
                                            headers=types.SimpleNamespace(items=lambda: list(head.items())), app=app)
            out = []

            async def send(message):
                out.append(message)
            await (await app.router["/api/v1/files"](request))({"type": "http", "method": "POST"}, None, send)
            return out[0]["status"], json.loads(out[1]["body"])
        before = len(Http.asked), len(Wire.sent)
        status, _ = await upload("nokey.gcode")
        if status != 401 or (len(Http.asked), len(Wire.sent)) != before:
            seen.append(f"/api/v1/ 没带令牌：要 401，登录头和自称的名字不算数，什么都不往「打印」页发：{status}")
        status, answer = await upload("wall.gcode", **{"x-printfarm-key": token})
        note = ("POST", door, {"x-loft-user": "wall-bot", "x-loft-gate": DOOR})  # 条子是留在「打印」页上的：也要带门钥匙
        if status != 200 or answer.get("sent_by") != "wall-bot" or Wire.sent[-1:] != [(link, "wall.gcode", {}, note)] or Http.asked[-1] != note:
            seen.append(f"从 /api/v1/ 上传：要先在「打印」页留条子（令牌的程序名），再把文件交给收件口，头里不带人名；收下了条子不收回：{status} {Wire.sent[-1:]} {Http.asked[-1]}")
        row = gate["book"].events(1)[0]
        if (row["by"], row["via"], row["action"], row["target"], row["reason"], row["ok"]) != ("wall-bot", "api", "file.upload", "wall.gcode", "launcher test", True):
            seen.append(f"从 /api/v1/ 做的事要记在认人那一层的同一本账上，记的是程序名：{row}")
        Wire.answer = 415
        status, _ = await upload("other.gcode", **{"x-printfarm-key": token})
        if status != 400 or Wire.sent[-1][3] != note or Http.asked[-1] != ("DELETE", door, {"x-loft-gate": DOOR}) or gate["book"].events(1)[0]["ok"]:
            seen.append(f"从 /api/v1/ 上传被收件口拒了：留过的条子要收回，活动里记成没成：{status} {Http.asked[-1]}")
        Wire.answer = 201
        # 它自己去问「打印」页（这里是文件清单；假的线一概连不上，所以答 502）：带的是 launcher.py 从 LOFT_GATE_KEY 读到的那把门钥匙
        Wire.asked.clear()

        async def listing():
            request = types.SimpleNamespace(method="GET", path_params={}, query_params={}, stream=None, app=app,
                                            headers=types.SimpleNamespace(items=lambda: [("x-printfarm-key", token), ("x-loft-gate", "from-outside")]))
            out = []

            async def send(message):
                out.append(message)
            await (await app.router["/api/v1/files"](request))({"type": "http", "method": "GET"}, None, send)
            return out[0]["status"]
        status = await listing()
        if status != 502 or Wire.asked != [("GET", "http://print.test/api/history", {"x-loft-gate": DOOR})]:
            seen.append(f"/api/v1/ 自己去问「打印」页时要带门钥匙（LOFT_GATE_KEY 那一把，不是调用方带来的头），否则那一页一律回 403：{status} "
                        f"{[(m, u, sorted(h)) for m, u, h in Wire.asked]}")
        if any("x-loft-gate" in {k.lower() for k in head} for _, _, head, _ in Wire.sent):
            seen.append("门钥匙只给「打印」页，交给收件口的请求不带")

    async def owners():
        """谁开的这一次：有人在网页上按了开打，打印机报出任务时记在他名下，结束时写到打印记录上；在打印机上直接开的没有人名。"""
        app = web.create_app()
        gates = [how for layer, how in app.layers if layer is farm_mod.Gate]
        if len(gates) != 1 or app.layers[-1][0] is not farm_mod.Gate:
            return seen.append("认人的那一层要加一次，并且排在最外面")
        book, resolve, tell = (gates[0][k] for k in ("book", "resolve", "tell"))
        mgr, before = manager.Manager(), 0
        by = lambda pid="p1": mgr.printer_view(types.SimpleNamespace(id=pid, host="127.0.0.1")).get("by")  # noqa: E731
        start = lambda pid, name: mgr.on_job_event({"type": "job_started", "printer_id": pid, "printer": name, "job": "cup"})  # noqa: E731
        end = lambda pid, job: mgr.on_job_event({"type": "job_ended", "printer_id": pid, "printer": "x", "job": "cup", "result": "finished", "job_id": job})  # noqa: E731
        book.set_running("p1", "ann")
        start("p1", "P One")
        if by() != "ann" or by("p2"):
            seen.append(f"按了开打的人没有显示在这台打印机上（别的打印机不能跟着变）：{by()} {by('p2')}")
        end("p1", 7)
        if by() or book.owner("job", 7) != "ann":
            seen.append("打印结束后，这一次要记在开打的人名下，打印机上不再显示他")
        book.set_running("p-two", "bob")  # 「打印」页那边只知道打印机的名字
        start("p2", "P Two")
        if by("p2") != "bob":
            seen.append("按名字记下的开打，没有认领到对应的打印机上")
        end("p2", 8)
        start("p2", "P Two")  # 没有人按过：在打印机屏幕上开的
        end("p2", 9)
        if book.owner("job", 8) != "bob" or book.owner("job", 9) is not None:
            seen.append("在打印机上直接开的打印不能算在上一个人名下")
        before, book.started = mgr.passed, lambda *_: 1 / 0
        start("p1", "P One")
        if mgr.passed != before + 1:
            seen.append("记不上人名时，任务的消息也要照常交给上游")
        app.state.mgr = types.SimpleNamespace(store=types.SimpleNamespace(get={"p1": types.SimpleNamespace(name="Left Kobra S1")}.get))
        asked = (("pf", "p1"), ("pf", "p9"), ("print", "a"), ("print", ""), ("print", "zz"), ("file", "j1"), ("file", "j2"), ("x", "1"))
        names = [await resolve(kind, ref) for kind, ref in asked]
        if names != ["left-kobra-s1", None, "left-kobra-s1", "right-kobra-s1", None, "cup.gcode", None, None]:
            seen.append(f"编号换成名字不对（「打印」页没点名时是它的第一台）：{names}")
        if (n := [a[1] for a in Http.asked].count("http://print.test/api/printers")) != 2:
            seen.append(f"「打印」页的打印机清单一分钟问一次就够，只有找不到（上面的 zz）才再问一次：问了 {n} 次")
        Http.late.append({"job": "j3", "model": "plate.gcode"})
        if (name := await resolve("file", "j3")) != "plate.gcode":
            seen.append(f"刚送来就开打的文件，活动里也要写名字，不是编号：{name}")
        await tell("ann")
        if Http.asked[-1] != ("POST", "http://print.test/api/sender", {"x-loft-user": "ann", "x-loft-gate": DOOR}):
            seen.append(f"没有把送文件的人告诉「打印」页：{Http.asked[-1]}")
        await tell(None)
        if Http.asked[-1] != ("DELETE", "http://print.test/api/sender", {"x-loft-gate": DOOR}):
            seen.append(f"那一次没送成，要让「打印」页把条子收回：{Http.asked[-1]}")
        if gates[0].get("door") != DOOR or [h for _m, _u, h in Http.asked if (h or {}).get("x-loft-gate") != DOOR]:
            seen.append("门钥匙要交给认人那一层，站点自己问「打印」页的每一个请求也要带：不带的会被那道门挡掉")
        await asyncio.sleep(0.05)  # 任务结束时拍照的那几个 task 让它们收尾

    async def guards():
        """本机来的请求不认登录头，只认启动钥匙：钥匙每次启动换一把、只有本进程读得到；提醒只许发到认得的那五种服务（上游还许通用 webhook，
        登录的人能指使站点带着任意的头往任意地址发请求，连站点自己和「打印」页在内）。"""
        app = web.create_app()
        gate = [how for layer, how in app.layers if layer is farm_mod.Gate][0]
        kept, key = tmp / "loft-system.key", gate.get("key") or ""
        mode = lambda: stat.S_IMODE(kept.stat().st_mode)  # noqa: E731
        if not re.fullmatch(r"[0-9a-f]{64}", key) or kept.read_text(encoding="ascii") != key or mode() != 0o600:
            seen.append("启动钥匙要是随机的 64 位十六进制，交给认人那一层，并写进只有本进程读得到的文件（0600）")
        again = ran["system_key"]()
        if again == key or kept.read_text(encoding="ascii") != again or mode() != 0o600:
            seen.append("启动钥匙每次启动换一把，上一次的文件要换掉")
        kept.unlink()
        kept.symlink_to(tmp / "elsewhere")  # 那个位置上先有了一个链接：不能顺着它把钥匙写到别处
        third = ran["system_key"]()
        if kept.is_symlink() or (tmp / "elsewhere").exists() or kept.read_text(encoding="ascii") != third:
            seen.append("启动钥匙不能顺着已有的链接写到别处")
        if set(notify.ALLOWED_SCHEMES) != {"mailto", "mailtos", "ntfy", "ntfys", "tgram", "discord", "pover"}:
            seen.append(f"提醒只许发到这几种服务，README 里也是这么写的；页面上填别的要被上游的检查拒绝：{sorted(notify.ALLOWED_SCHEMES)}")
        whole = MAIL_A + "/x  ,  jsons://a/b form://c"
        said = {u: notify.check_url(u) for u in (MAIL_A, MAIL_B, f" {MAIL_A} ", MAIL_A + "/x", f"{MAIL_A}?to={MAIL_TO},kim@example.com", *OTHERS)}
        if any(said.values()):
            seen.append(f"单独一个地址要能存（一封信两个收件人也只是一个地址）：{said}")
        said = {u: notify.check_url(u) for u in (*TWO, whole, f"MAILTO://{MAIL_TO}/x JSON://a/b", *HIDDEN)}
        if set(said.values()) != {"enter one address here, nothing after it"}:
            seen.append(f"一条里藏着第二个地址（上游的检查放过，Apprise 会拆开各发各的）：存的时候就要拒绝：{said}")
        said = {u: notify.check_url(u) for u in ("", "nonsense", "json://print.test/api/sender", "gotify://h/" + "t" * 15, "tgram://nonsense", "mailto://x", f"{MAIL_A} {MAIL_B}")}
        if said != {"": "enter an address", "nonsense": UPSTREAM_SAID["nonsense"], "json://print.test/api/sender": '"json://" isn\'t a supported service',
                    "gotify://h/" + "t" * 15: '"gotify://" isn\'t a supported service', "tgram://nonsense": INCOMPLETE, "mailto://x": INCOMPLETE, f"{MAIL_A} {MAIL_B}": INCOMPLETE}:
            seen.append(f"上游自己拒绝的地址，原话照传：{said}")
        box = manager.Manager().notifier
        stored = ["json://127.0.0.1:8765/api/printers/p1/control", MAIL_A, "FORMS://h/y", "apprise://h/y", *OTHERS, "nonsense", *TWO, *HIDDEN, MAIL_A + "/x\n" + HOOK,
                  MAIL_A + " " + HOOK, whole, f"{MAIL_A} {MAIL_B}"]
        got = await box.send_now("t", "b", stored)
        if got != (True, None) or box.plain != [("t", "b", [url]) for url in (MAIL_A, *OTHERS)]:
            seen.append(f"以前存下的别的地址、藏着第二个地址的，发的时候整条不发；许发的那几种照发：{got} {box.plain}")
        box.plain.clear()
        if await box.send_now("t", "b", ["jsons://h/x", "apprise://h/y", TWO[0]]) != (False, "this site doesn't send to an address of this kind") or box.plain:
            seen.append(f"一个能发的地址都没有：要说明原因，什么也不发：{box.plain}")
        if await box.send_now("t", "b", [BOOM, MAIL_B]) != (True, None) or box.plain != [("t", "b", [MAIL_B])]:
            seen.append(f"读不出一个地址会发到哪里（发信库出错）时，那一条不发，别的照发：{box.plain}")
        box.plain.clear()
        letter = ran["Letter"]("cup")
        letter.pictures = [(".jpg", b"good")]
        Apprise.answer, Apprise.sent = True, []
        got = await box.send_now("t", letter, ["json://print.test/api/sender", MAIL_B, TWO[1]])
        if got != (True, None) or [sent[2] for sent in Apprise.sent] != [[MAIL_B]] or box.plain:
            seen.append(f"带照片的那条发信路也只发邮件：{got} {Apprise.sent} {box.plain}")
        Apprise.sent = []
        if await box.send_now("t", letter, ["json://print.test/api/sender", TWO[2]]) != (False, "this site doesn't send to an address of this kind") or Apprise.sent or box.plain:
            seen.append("带照片的信没有能发的地址：什么也不发")

    async def no_door():
        """门钥匙没挂上或太短：站照样起来（看打印机、总览都不靠它），只是不拿它当钥匙用；「打印」页那边会一律拒绝。"""
        layers, methods = list(ran["LAYERS"]), (manager.Manager.on_job_event, manager.Manager.printer_view)
        os.environ["LOFT_GATE_KEY"] = "d" * 31
        mark = len(said)
        try:
            ran["add_farm"]()
            app = App()
            ran["LAYERS"][-1](app)
            how = app.layers[-1][1]
            await how["tell"]("ann")
            if how["door"] != "" or Http.asked[-1] != ("POST", "http://print.test/api/sender", {"x-loft-user": "ann"}):
                seen.append(f"门钥匙不够 32 位就不是钥匙：不交给认人那一层，也不往外带：{how['door']!r} {Http.asked[-1]}")
            want = {path: methods for methods, path, _ in api_mod.PATHS}
            if {path: app.router.get((path, "methods")) for path in want} != want:
                seen.append("门钥匙不够长时 /api/v1/ 也要照常挂上：看状态、看活动、控制打印机都不靠门钥匙")
            if not any("LOFT_GATE_KEY is missing" in line for line in said[mark:]):
                seen.append(f"门钥匙不够长时要在日志里说一声（「打印」页为什么一律拒绝，装的人靠这一句知道）：{said[mark:]}")
        except Exception as e:  # noqa: BLE001
            seen.append(f"没有门钥匙不能让整个站起不来：{e!r}")
        finally:
            os.environ["LOFT_GATE_KEY"] = DOOR
            ran["LAYERS"][:] = layers
            manager.Manager.on_job_event, manager.Manager.printer_view = methods

    def no_keys():
        """没配令牌（环境变量里没有，或是空的）：站照样起来，/api/v1/ 一把令牌都不认——没有哪一把「默认的」能进。"""
        layers, methods = list(ran["LAYERS"]), (manager.Manager.on_job_event, manager.Manager.printer_view)
        for unset in (None, "", " , "):
            os.environ.pop("PRINTFARM_API_KEYS", None) if unset is None else os.environ.__setitem__("PRINTFARM_API_KEYS", unset)
            try:
                ran["add_farm"]()
                app = App()
                ran["LAYERS"][-1](app)
                api = made[-1]
                guesses = ("", "0" * 32, "default", "changeme" * 4, API_KEYS.partition("=")[2])
                if api.keys or any(api.who({"x-printfarm-key": g}) is not None for g in guesses):
                    seen.append(f"没配令牌（PRINTFARM_API_KEYS={unset!r}）时 /api/v1/ 一把都不许认：{sorted(api.keys)}")
            except Exception as e:  # noqa: BLE001
                seen.append(f"没配令牌（PRINTFARM_API_KEYS={unset!r}）不能让整个站起不来：{e!r}")
            finally:
                os.environ["PRINTFARM_API_KEYS"] = API_KEYS
                ran["LAYERS"][:] = layers
                manager.Manager.on_job_event, manager.Manager.printer_view = methods

    def fallback():
        """记账的库在数据盘上打不开（盘满、只读、目录没了）：站照样起来，先记在临时盘上。"""
        layers, methods = list(ran["LAYERS"]), (manager.Manager.on_job_event, manager.Manager.printer_view)
        (tmp / "not-a-folder").write_text("x", encoding="utf-8")
        os.environ["PRINTER_DASH_DATA"] = str(tmp / "not-a-folder")
        try:
            ran["add_farm"]()
            app = App()
            ran["LAYERS"][-1](app)
            book = app.layers[-1][1]["book"]
            book.record("ann", "web", "other")
            if pathlib.Path(book.path).parent != tmp or len(book.events()) != 1 or len(ran["LAYERS"]) != len(layers) + 1:
                seen.append(f"记账的库在数据盘上打不开时，要改放到临时盘上接着记：{book.path}")
        except Exception as e:  # noqa: BLE001
            seen.append(f"记账的库在数据盘上打不开（盘满、只读），不能让整个站起不来：{e!r}")
        finally:
            os.environ["PRINTER_DASH_DATA"] = str(tmp / "data")
            ran["LAYERS"][:] = layers
            manager.Manager.on_job_event, manager.Manager.printer_view = methods

    async def plates():
        """打印板没清：任务开打、结束各记一笔，有人点「已取走」就划掉；重启不丢，页面马上知道。"""
        mgr = manager.Manager()
        view = lambda pid="p1": mgr.printer_view(types.SimpleNamespace(id=pid, host="127.0.0.1"), {"loc": 1})  # noqa: E731
        route = web.create_app().router
        ask = lambda pid: route["/api/printers/{pid}/plate"](types.SimpleNamespace(path_params={"pid": pid}, app=types.SimpleNamespace(state=types.SimpleNamespace(mgr=mgr))))  # noqa: E731
        end = lambda pid, result: mgr.on_job_event({"type": "job_ended", "printer_id": pid, "job": "cup", "result": result})  # noqa: E731
        if view() != {"id": "p1", "locs": {"loc": 1}, "plate": None, "by": None, "layer": None, "klippy": None, "second": "Side"}:
            seen.append(f"没有任务结束过，就不能说板上有东西；上游给页面的内容也不能丢：{view()}")
        for result in ("finished", "cancelled", "unknown"):
            end("p1", result)
            left = view()["plate"] or {}
            if (left.get("job"), left.get("result"), time.time() - left.get("since", 0) < 60) != ("cup", result, True):
                seen.append(f"任务结束（{result}）之后没有记下板上还有东西：{left}")
        end("p2", "failed")
        if mgr.passed != 4 or mgr.told != 4:
            seen.append("任务结束的消息没有照常交给上游（提醒邮件靠它），或没有马上告诉页面")
        if (await ask("p3")).status != 404 or (await ask("p1")).status != 200 or view()["plate"] or not view("p2")["plate"] or mgr.told != 5:
            seen.append("点「已取走」：只划掉这一台，并告诉页面；没有这台打印机要 404")
        await ask("p1")
        mgr.on_job_event({"type": "job_started", "printer_id": "p2", "job": "next"})
        left = view("p2")["plate"]
        if (left["job"], left["result"], mgr.told) != ("next", None, 6):
            seen.append(f"开打时就要记下来（结束时本服务可能正在重启），不能还是上一个任务的结果；没有变化就不要打扰页面：{left}")
        for junk in JUNK:  # 记的东西认不出来：当没记过。/api/printers 要是因此报错，健康检查也跟着红，整个站就下线了
            mgr.store.set_app_setting("loft_plate", junk)
            try:
                got = view()["plate"], (await ask("p1")).status
                end("p1", "finished")
                got = *got, (view()["plate"] or {}).get("job")
            except (AttributeError, TypeError, ValueError) as e:
                got = repr(e)
            if got != (None, 200, "cup"):
                seen.append(f"loft_plate 里记的东西认不出来，要当没记过，之后照常能记：{junk!r} 得到 {got}")
        mgr.store.set_app_setting = None
        with contextlib.redirect_stderr(io.StringIO()):
            end("p1", "finished")
        if route["/api/printers/{pid}/plate", "methods"] != ["POST"] or route["/loft/{page}/{rest:path}", "methods"] != ["GET"]:
            seen.append("「已取走」只能是 POST（上游只挡跨站的 POST），看的地址只能是 GET")

    async def layers():
        """原厂，还是原厂 + Rinkhals：真的去连本机上假扮的 Moonraker，每一种答法看它怎么认、问了几句。"""
        if (ran["MOONRAKER"], ran["ASK_S"], ran["ROUND_S"]) != (7125, 3, 300):
            seen.append(f"问 Moonraker：7125 端口，一句最多等 3 秒，约 5 分钟一遍（问得勤会干扰正在打的任务）：{ran['MOONRAKER'], ran['ASK_S'], ran['ROUND_S']}")
        heard, busy, say, info, server, lines = [], [0, 0], {}, "/printer/info", "/server/info", len(said)
        kept_as = lambda layer, host="127.0.0.1": {"layer": layer, "host": host}  # noqa: E731  记的样子：哪一种，问的是哪个地址

        def answer(body, status="200 OK", size=None):
            return f"HTTP/1.1 {status}\r\nContent-Type: application/json; charset=UTF-8\r\nContent-Length: {len(body) if size is None else size}\r\n\r\n{body}".encode()

        async def moonraker(reader, writer):
            busy[0] += 1
            busy[1] = max(busy)
            with contextlib.suppress(OSError, asyncio.IncompleteReadError):
                head = (await reader.readuntil(b"\r\n\r\n")).decode()
                heard.append((re.search(r"(?im)^host: (.*?):\d+\r$", head)[1], *head.split()[:2]))
                if re.search(r"(?im)^(upgrade|connection: *(keep-alive|upgrade))", head):
                    seen.append(f"问 Moonraker 只问一句就挂，不开 websocket、不占着连接：{head}")
                await asyncio.sleep(0.002)  # 两句话要是一起问，这里就看得见
                data = say.get(head.split()[1], answer('{"error": {}}', "404 Not Found"))
                if data == "silent":
                    await reader.read()
                if data == "reset":  # 问完了，连接被重置：不是「没有装」
                    writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                    writer.transport.abort()
                for piece in [data] if isinstance(data, bytes) else [] if isinstance(data, str) else [bytes([b]) for b in data[1]]:
                    writer.write(piece)
                    await writer.drain()
                    if not isinstance(data, bytes):
                        await asyncio.sleep(0.004)
            busy[0] -= 1
            writer.close()

        door = await asyncio.start_server(moonraker, "127.0.0.1", 0)
        port, one = door.sockets[0].getsockname()[1], types.SimpleNamespace(id="p1", host="127.0.0.1")
        with socket.socket() as s:  # 一个没有人听的端口：连过去当场被拒
            s.bind(("127.0.0.1", 0))
            nobody = s.getsockname()[1]
        ready, down, sorry = answer(MOON_SERVER), lambda state: answer(MOON_SERVER.replace('"klippy_state": "ready"', f'"klippy_state": {state}')), answer('{"error": {"code": 503}}', "503 Service Unavailable")
        rinkhals, kept = answer(MOON_INFO), ("rinkhals", "stock", None)
        odd = [sorry, b"", b"SSH-2.0-dropbear\r\n\r\n", answer("<html>"), answer("[]"), answer('{"result": ["rinkhals_x"]}'), answer('{"result": {}}'), answer('{"result": {"config_file": null}}'),
               answer(MOON_INFO.replace("rinkhals_gklib", "printer")), answer(MOON_INFO, "404 Not Found"), answer(MOON_INFO, size=9999), answer(MOON_INFO + " " * (1 << 20)),
               rinkhals.replace(b"Content-Length", b"X-Length"), rinkhals.replace(b"\r\n\r\n", b"\r\nX-Pad: " + b"x" * 200000 + b"\r\n\r\n", 1)]
        cases = [(was, rinkhals, ready, "rinkhals", None, 2) for was in kept]
        cases += [(was, None, None, "stock", None, 0) for was in kept]                                  # 连接被拒
        cases += [(was, OSError(113, "No route to host"), None, was, None, 0) for was in kept]          # 打印机关着
        cases += [(was, ConnectionResetError(104, "Connection reset by peer"), None, was, None, 0) for was in kept] + [(was, "reset", ready, was, None, 1) for was in kept]    # 被重置：不是被拒
        cases += [(was, what, ready, was, None, 2 if was == "rinkhals" else 1) for was in kept for what in odd]
        cases += [(was, "silent", ready, was, None, 1) for was in kept]
        cases += [("stock", ("drip", rinkhals), ready, "stock", None, 1), ("rinkhals", rinkhals, "silent", "rinkhals", None, 2)]
        cases += [("rinkhals", rinkhals, down(f'"{state}"'), "rinkhals", state, 2) for state in ("startup", "shutdown", "error", "disconnected")]
        cases += [("rinkhals", sorry, down('"disconnected"'), "rinkhals", "disconnected", 2),          # Klippy 没连上时，Moonraker 在第一句上报错
                  ("rinkhals", rinkhals, down("7"), "rinkhals", None, 2), ("rinkhals", rinkhals, sorry, "rinkhals", None, 2), (None, rinkhals, down('"odd <b>"'), "rinkhals", "other", 2)]
        connect, limits, lines_out = asyncio.open_connection, (ran["MOONRAKER"], ran["ASK_S"], ran["ROUND_S"]), []

        async def opened(*a, **k):  # 照常去连，另外记下每一条连接
            pair = await connect(*a, **k)
            lines_out.append(pair[1])
            return pair

        async def look(mgr):  # 时限要是没了，这里也不跟着一直等：没问完就当没问成，后面的核对会转红
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(ran["look"](mgr, one), 3)
        try:
            for was, first, second, layer, klippy, asked in cases:
                mgr, wrote, began = manager.Manager(), [], time.monotonic()
                start = {k: kept_as(v) for k, v in (("p1", was), ("p2", "rinkhals")) if v}
                mgr.store.set_app_setting("loft_layer", start)
                write, mgr.store.set_app_setting = mgr.store.set_app_setting, lambda k, v, mgr=mgr: wrote.append(v) or mgr.saved.update({k: json.dumps(v)})  # noqa: F841
                ran["KLIPPY"].clear()
                heard.clear()
                say.update({info: first, server: second})
                ran["MOONRAKER"], ran["ASK_S"] = nobody if first is None else port, 0.05 if "silent" in (first, second) or isinstance(first, tuple) else 3

                async def refuse(*_a, first=first, **_k):
                    raise first
                asyncio.open_connection = refuse if isinstance(first, OSError) else opened
                view = lambda pid: (lambda v: (v["layer"], v["klippy"]))(mgr.printer_view(types.SimpleNamespace(id=pid, host="127.0.0.1")))  # noqa: B023, E731
                what = f"原来是 {was}，第一句答 {str(first)[:90]}，第二句答 {str(second)[:40]}"
                with contextlib.suppress(asyncio.TimeoutError):
                    for _ in range(2):  # 第二遍答得一样：不再写库，也不惊动开着的页面
                        try:
                            await asyncio.wait_for(ran["look"](mgr, one), 3)
                        except (ValueError, OSError, EOFError, AttributeError, TypeError) as e:
                            seen.append(f"答得再怪也不该报错：{what}；{e!r}")
                changed = int((layer, klippy) != (was, None))
                if (view("p1"), view("p2")) != ((layer, klippy), ("rinkhals", None)):
                    seen.append(f"固件认错了：{what}；应为 {layer} / {klippy}，得到 {view('p1')}（另一台 {view('p2')}）")
                if (len(wrote), mgr.told) != (int(layer != was), changed):
                    seen.append(f"变了才写、才告诉页面，各一次：{what}；写了 {len(wrote)} 次，告诉了 {mgr.told} 次")
                if [h[1:] for h in heard] != [("GET", info), ("GET", server)][:asked] * 2:
                    seen.append(f"问 Moonraker 的只许是这两句 GET，先问是不是 Rinkhals，是才问第二句：{what}；问了 {heard}")
                if any(not writer.is_closing() for writer in lines_out):
                    seen.append(f"问完就挂：不管答成什么样，连接都要由我们关掉，不能留着占打印机的：{what}")
                lines_out.clear()
                if time.monotonic() - began > 2.5:
                    seen.append(f"没答完就算了：时限是从连接到读完一共的时间，不能对方慢慢吐、这里就一直等：{what}")

            # 没就绪之后又好了、或者这一次没问成：不能还挂着上一次的那句话，页面要马上知道
            asyncio.open_connection = connect
            ran["MOONRAKER"], ran["ASK_S"] = port, 0.05
            shows = lambda mgr, cfg=one: (lambda v: (v["layer"], v["klippy"]))(mgr.printer_view(cfg))  # noqa: E731
            for what, first, second in (("恢复了", rinkhals, ready), ("第二句答错了", rinkhals, sorry), ("第二句没答", rinkhals, "silent"), ("第一句就没答", "silent", ready), ("被重置", "reset", ready)):
                mgr = manager.Manager()
                mgr.store.set_app_setting("loft_layer", {"p1": kept_as("rinkhals")})
                ran["KLIPPY"].clear()
                say.update({info: rinkhals, server: down('"error"')})
                await look(mgr)
                before, told = shows(mgr), mgr.told
                say.update({info: first, server: second})
                await look(mgr)
                if before != ("rinkhals", "error") or shows(mgr) != ("rinkhals", None) or mgr.told != told + 1:
                    seen.append(f"「没有就绪」只算最近一次问到的：上一次报 error，这一次{what}，应当马上不说了：{before} → {shows(mgr)}，告诉了页面 {mgr.told - told} 次")

            # 打印机换了地址：原来那句说的是别的机器，当作还不知道；没问到就什么也不写，问到了连新地址一起记
            mgr, moved = manager.Manager(), types.SimpleNamespace(id="p1", host="10.9.9.9")
            mgr.store.set_app_setting("loft_layer", {"p1": kept_as("rinkhals", "10.9.9.9"), "p2": kept_as("stock")})
            ran["KLIPPY"]["p1"] = "error"
            if shows(mgr, moved) != ("rinkhals", "error") or shows(mgr) != (None, None):
                seen.append(f"记的那句话只对当时问的那个地址算数：原地址 {shows(mgr, moved)}，换了地址 {shows(mgr)}")
            say.update({info: "silent"})
            await look(mgr)
            if shows(mgr) != (None, None):
                seen.append(f"换了地址又没问到：还是不知道，不能沿用旧地址的：{shows(mgr)}")
            ran["MOONRAKER"] = nobody
            await look(mgr)
            if mgr.store.get_app_setting("loft_layer") != {"p1": kept_as("stock"), "p2": kept_as("stock")}:
                seen.append(f"换了地址，问到了：连新地址一起记，别的打印机不动：{mgr.store.get_app_setting('loft_layer')}")
            for junk in (*JUNK, {"p1": {}}, {"p1": kept_as("other")}, {"p1": kept_as(["rinkhals"])}, {"p1": {"layer": "rinkhals"}}, {"p1": {"host": "127.0.0.1"}}):  # 记的东西认不出来：当作不知道，照样问、照样改记对的
                mgr.store.set_app_setting("loft_layer", junk)
                try:
                    got = shows(mgr)
                    await look(mgr)
                    got = *got, shows(mgr)[0]
                except (AttributeError, TypeError, ValueError, LookupError) as e:
                    got = repr(e)
                if got != (None, None, "stock"):
                    seen.append(f"loft_layer 里记的东西认不出来，要当作不知道（/api/printers 不能因此报错），问到了再记对：{junk!r} 得到 {got}")

            # 站点起来以后自己一遍一遍问：一台一台、一句一句；有一台出了怪事，别的照问。上游自己起来之前不问
            mgr, early = manager.Manager(), []
            mgr.store.list = lambda: early.append(getattr(mgr, "started", "还没起来")) or [types.SimpleNamespace(id="p0"), one, types.SimpleNamespace(id="p2", host="localhost")]
            say.update({info: rinkhals, server: ready})
            ran["MOONRAKER"], ran["ASK_S"], ran["ROUND_S"] = port, 3, 300
            heard.clear()
            busy[1] = 0
            each = [(host, "GET", path) for host in ("127.0.0.1", "localhost") for path in (info, server)]
            for rounds, gap in ((1, 300), (3, 0.01)):
                ran["ROUND_S"] = gap
                await mgr.start(False)
                for _ in range(1500):
                    if len(heard) >= 4 * rounds:
                        break
                    await asyncio.sleep(0.002)
                await asyncio.sleep(0.03 if rounds == 1 else 0)
                mgr.loft_watch.cancel()
                if heard[:4 * rounds] != each * rounds or (rounds == 1 and len(heard) != 4) or busy[1] != 1 or mgr.started is not False:
                    seen.append(f"启动时问一遍，之后隔 ROUND_S 再问；同一时刻只有一句在问，一台出错不耽误别的，上游的 start 照常：{heard} 同时 {busy[1]} 句，{getattr(mgr, 'started', '没有调用上游的 start')}")
                heard.clear()
            if set(early) != {False}:
                seen.append(f"上游的 start 走完了才开始问：它还没读完库的时候，打印机清单不一定对：{early}")
            await asyncio.sleep(0.01)

            # 打印机清单读不出来（库正忙）：这一遍算了，歇一轮再来。不能从此不问，也不能不歇气地转
            for what, breaks in (("只有第一次读不出来", 1), ("一直读不出来", 10 ** 6)):
                mgr, tries = manager.Manager(), []

                def shaky(tries=tries, breaks=breaks):
                    tries.append(1)
                    if len(tries) > 50:
                        raise asyncio.CancelledError  # 不歇气地转：别让测试跟着卡死
                    if len(tries) <= breaks:
                        raise RuntimeError("database is locked")
                    return [one]
                mgr.store.list = shaky
                heard.clear()
                ran["ROUND_S"] = 0.02
                await mgr.start(False)
                for _ in range(200 if breaks == 1 else 30):
                    if len(heard) >= 2:
                        break
                    await asyncio.sleep(0.004)
                over = mgr.loft_watch.done()
                mgr.loft_watch.cancel()
                await asyncio.wait([mgr.loft_watch])
                if over or (breaks == 1 and len(heard) < 2) or not 2 <= len(tries) <= 20:
                    seen.append(f"打印机清单{what}：歇一轮再来，不能从此不问，也不能不歇气地转：读了 {len(tries)} 次清单，问了 {len(heard)} 句，{'已经不问了' if over else '还在问'}")

            # 去打印机自己那一页的地址：经过真的认人那一层来要。只给管理员；页面数据里谁也看不到
            app = web.create_app()
            route, how = app.router["/api/printers/{pid}/console"], app.layers[-1][1]
            mgr = manager.Manager()
            mgr.store.get, mgr.store.list = {pid: types.SimpleNamespace(id=pid, host="127.0.0.1") for pid in ("p1", "p2", "p3", "p4")}.get, lambda: [one, one]
            mgr.store.set_app_setting("loft_layer", {"p1": kept_as("rinkhals"), "p2": kept_as("stock"), "p4": kept_as("rinkhals", "10.9.9.9")})

            async def ask(pid, email, groups):
                got = []

                async def inside(scope, _receive, _send):
                    got.append(await route(types.SimpleNamespace(scope=scope, path_params={"pid": pid}, app=types.SimpleNamespace(state=types.SimpleNamespace(mgr=mgr)))))
                heads = [(b"x-auth-request-email", email), (b"x-auth-request-groups", groups)] if email else []
                await farm_mod.Gate(inside, **how)({"type": "http", "method": "GET", "path": f"/api/printers/{pid}/console", "query_string": b"", "headers": heads,
                                                    "client": ("10.0.0.9", 5), "server": ("10.0.0.1", 8765)}, None, None)
                return got[0].status, got[0].body, got[0].headers.get("Cache-Control")
            admin, staff = (b"ann", b"example\\printer-admins"), (b"bob", b"example\\staff")
            if await ask("p1", *admin) != (200, {"url": "http://127.0.0.1/"}, "no-store"):
                seen.append(f"管理员要得到 Rinkhals 那台自己那一页的地址，不许被缓存：{await ask('p1', *admin)}")
            for who, pid, want in ((staff, "p1", 403), ((None, None), "p1", 403), (staff, "p2", 403), (admin, "p2", 404), (admin, "p3", 404), (admin, "p4", 404), (admin, "p9", 404)):
                status, body, _ = await ask(pid, *who)
                if status != want or "127.0.0.1" in json.dumps(body) or "http" in json.dumps(body):
                    seen.append(f"去打印机自己那一页的地址只给管理员，而且只有装了 Rinkhals 的才有：{who} 要 {pid}，应为 {want}，得到 {status} {body}")
            shown = json.dumps([mgr.printer_view(p) for p in mgr.store.list()])
            if re.search(r"http|console|mainsail|url", shown, re.I):
                seen.append(f"页面数据是发给每一个人的，里面不能有这个链接：{shown}")
            if [line for line in said[lines:] if re.search(r"127\.0\.0\.1|10\.9\.9\.9|localhost", line)] or not any("firmware of p1: stock" in line for line in said[lines:]):
                seen.append(f"变了要在日志里写一句是哪一台、变成了什么，用编号，不写它的地址：{sorted(set(said[lines:]))[:5]}")
        finally:
            asyncio.open_connection = connect
            ran["MOONRAKER"], ran["ASK_S"], ran["ROUND_S"] = limits
            door.close()

    async def inks():
        """「切片」页料槽的颜色：对着一个假的 PancakeSlicer（整份收，版本号对得上才收）跑，看颜色抄得对不对、别的动没动。"""
        library = first_library()
        left, right = (p["name"] for p in library["printers"])
        printers = [types.SimpleNamespace(id="p1", name=left), types.SimpleNamespace(id="p2", name=right), types.SimpleNamespace(id="p3", name="还没连上")]
        slot = lambda one: types.SimpleNamespace(present=one is not None, color_hex=one) if not isinstance(one, tuple) else types.SimpleNamespace(present=one[0], color_hex=one[1])  # noqa: E731
        box = lambda *units: types.SimpleNamespace(filament=[types.SimpleNamespace(slots=[slot(one) for one in unit]) for unit in units])  # noqa: E731
        white, black, blue, grey, red, green = "#EFF0F1", "#212721", "#23A3C7", "#75787B", "#D02020", "#00AA00"
        four, none = (white, black, blue, grey), (None,) * 4
        db, wrote, seen_ids, between, wrong, urlopen_was = {}, [], {}, [], [], urllib.request.urlopen

        def urlopen(req, timeout=None):
            sent = json.loads(req.data) if req.data else None
            if (req.full_url, req.get_method(), dict(req.header_items()).get("Host")) != ("http://slicer.test/slicer/api/library", "PUT" if sent else "GET", "site.test"):
                wrong.append(f"问错了地方，或者 Host 不对（它会回 421）：{req.get_method()} {req.full_url} {req.header_items()}")
            if threading.current_thread() is threading.main_thread() or not timeout:
                wrong.append("要在别的线程里问，还要有时限：它答得慢的时候，整个网站不能跟着停住")
            if sent:
                now = db["library"]
                wrote.append(sent["operationId"])
                if sent["operationId"] in seen_ids:  # 它把同一个号当成重发的那一次：照上次的答，不再写
                    return contextlib.closing(io.BytesIO(json.dumps({"document": seen_ids[sent["operationId"]]}).encode()))
                filed = lambda doc: [p for p in doc["printers"] if p.get("archived")]  # noqa: E731
                if {sent["expectedRevision"], sent["document"]["revision"]} != {now["revision"]} or filed(sent["document"]) != filed(now):
                    raise urllib.error.HTTPError(req.full_url, 409, "Conflict", {}, io.BytesIO(b"{}"))
                db["library"] = seen_ids[sent["operationId"]] = {**sent["document"], "revision": now["revision"] + 1}
            out = json.dumps({"document": db["library"]}).encode()
            if not sent and between:
                between.pop()()
            return contextlib.closing(io.BytesIO(out))

        def colours(name=right):
            return [s.get("colour") for p in db["library"]["printers"] if p["name"] == name and not p.get("archived") for s in p["slots"]]

        def others():
            """整份设置，去掉右边那台料槽的颜色和版本号。"""
            doc = json.loads(json.dumps({**db["library"], "revision": 0}))
            for p in doc["printers"]:
                if p["name"] == right and not p.get("archived"):
                    for s in p["slots"]:
                        s.pop("colour", None)
            return doc

        def pick(n, colour):
            """有人在「切片」页上给右边的第 n 个槽挑了颜色，存下来。"""
            next(p for p in db["library"]["printers"] if p["name"] == right)["slots"][n]["colour"] = colour
            db["library"]["revision"] += 1

        def fresh(**more):
            db["library"] = json.loads(json.dumps({**library, "revision": 7, **more}))
            wrote.clear()
            return manager.Manager()

        async def turn(mgr, *units, what, want, writes):
            """料盒报这些颜色，走一轮：右边那台四个槽应该是 want，写了 writes 次，别的一个字不变。"""
            mgr.status = {"p1": types.SimpleNamespace(filament=[]), "p2": box(*units) if units else None}
            wrote.clear()
            before = others()
            try:
                await ran["copy_inks"](mgr, printers)
            except Exception as e:  # noqa: BLE001
                seen.append(f"「切片」页料槽的颜色，{what}：不该报错：{e!r}")
            if (colours(), len(wrote)) != (list(want), writes):
                seen.append(f"「切片」页料槽的颜色，{what}：应当是 {want}、写 {writes} 次，得到 {colours()}、写了 {len(wrote)} 次")
            if others() != before:
                seen.append(f"「切片」页料槽的颜色，{what}：别的设置（连同左边那台）一个字都不许动")
        urllib.request.urlopen = urlopen
        try:
            mgr = fresh()
            await turn(mgr, what="打印机还没报过状态", want=none, writes=0)
            await turn(mgr, none, what="料盒是空的", want=none, writes=0)
            await turn(mgr, four, what="头一次抄", want=four, writes=1)
            await turn(mgr, four, what="没有变化", want=four, writes=0)
            await turn(mgr, what="打印机关了", want=four, writes=0)
            await turn(mgr, (white, None, blue, (True, None)), what="一个槽空了、一个没报颜色：留着上次的", want=four, writes=0)
            await turn(mgr, (white, (False, green), blue, grey), what="空的槽还带着颜色：不算", want=four, writes=0)
            await turn(mgr, (white, red, blue, grey), what="拿走一卷，过一会儿换上另一种颜色", want=(white, red, blue, grey), writes=1)
            pick(0, green)
            await turn(mgr, (white, red, blue, grey), what="有人自己挑过颜色：换料之前留着", want=(green, red, blue, grey), writes=0)
            again = manager.Manager()  # 站点重启：记的还在
            again.saved = mgr.saved
            await turn(again, (white, red, blue, grey), what="站点重启以后，人挑的颜色还留着", want=(green, red, blue, grey), writes=0)
            await turn(again, (black, red, blue, grey), what="那个槽换了料：跟着料盒", want=(black, red, blue, grey), writes=1)
            between.append(lambda: (db["library"]["filaments"].pop(), db["library"].update(revision=db["library"]["revision"] + 1)))
            kept = len(db["library"]["filaments"]) - 1
            again.status = {"p2": box((black, red, blue, white))}
            wrote.clear()
            await ran["copy_inks"](again, printers)
            if (colours(), len(wrote), len(db["library"]["filaments"])) != ([black, red, blue, grey], 1, kept):
                seen.append(f"从读到写之间有人存过别的设置（409）：这一次作罢，不覆盖他存的，也不马上重来：{colours()}，写了 {len(wrote)} 次")
            await turn(again, (black, red, blue, white), what="上一次作罢了，这一轮补上", want=(black, red, blue, white), writes=1)

            mgr = fresh()
            pick(3, green)
            await turn(mgr, four, what="头一次抄之前就有人挑过颜色", want=(white, black, blue, green), writes=1)
            for junk in (*JUNK, {"p2": {"inks": 5}}, {"p2": {"inks": None}}, {"p2": {}}, {"p2": {"inks": [white]}}):
                mgr.store.set_app_setting("loft_inks", junk)
                await turn(mgr, four, what=f"记的东西认不出来（{junk!r}），当没看到过", want=(white, black, blue, green), writes=0)

            old = {**json.loads(json.dumps(library["printers"][1])), "id": "profile:old", "archived": True}
            await turn(fresh(printers=[old, *library["printers"]]), four, what="收起来的打印机不动（动了整份都不收）", want=four, writes=1)
            await turn(fresh(), four[:2], four[2:], what="两个料盒接着排", want=four, writes=1)
            mgr = fresh()
            await turn(mgr, (*four, red), what="料盒的槽比「切片」页上的多", want=four, writes=1)
            apps = os.environ["PF_APPS"]
            os.environ["PF_APPS"] = apps.replace("slicer|", "other|")
            try:
                await turn(fresh(), four, what="网站上没有「切片」页", want=none, writes=0)
            finally:
                os.environ["PF_APPS"] = apps

            # 站点自己一轮一轮地抄；「切片」页没起来：在日志里说一声，下一轮再来，别的照旧
            mgr, look, mark, down = fresh(), ran["look"], len(said), [1, 1]
            mgr.store.list, mgr.status, rounds = lambda: printers, {"p2": box(four)}, ran["ROUND_S"]

            def shaky(req, timeout=None):
                if down:
                    down.pop()
                    raise urllib.error.URLError("refused")
                return urlopen(req, timeout)

            async def nothing(*_a):
                pass
            urllib.request.urlopen, ran["look"], ran["ROUND_S"] = shaky, nothing, 0.005
            await mgr.start(False)
            for _ in range(1500):
                if colours() == list(four):
                    break
                await asyncio.sleep(0.004)
            mgr.loft_watch.cancel()
            await asyncio.wait([mgr.loft_watch])
            ran["look"], ran["ROUND_S"] = look, rounds
            if colours() != list(four) or down or len(wrote) != 1:
                seen.append(f"站点要自己一轮一轮地把颜色抄给「切片」页，它没起来就下一轮再来：{colours()}，写了 {len(wrote)} 次，还剩 {len(down)} 次没试")
            if not any("copying the spool colours" in line for line in said[mark:]):
                seen.append(f"颜色没抄成要在日志里说一声：{said[mark:][:3]}")
            seen.extend(f"「切片」页料槽的颜色：{line}" for line in sorted(set(wrong)))
        finally:
            urllib.request.urlopen = urlopen_was

    async def seconds():
        """另外装的摄像头：几个人看只开一次源，走了就不算人；源地址不出现在任何回答里；它坏了，打印机自己的那一路不受影响。"""
        mgr, said_all, route = manager.Manager(), [], web.create_app().router
        mgr.cameras, mgr.store.get, Feed.opened = Cameras(), {pid: types.SimpleNamespace(id=pid, name=pid, host="127.0.0.1") for pid in ("p1", "p2")}.get, []
        own = mgr.cameras.feed(PrinterConfig(id="p1", name="P1", driver="anycubic.kobra_s1", host="h", settings={}))
        own.push(b"own")

        async def ask(pid="p1", after=None):
            r = await route["/api/printers/{pid}/second.jpg"](types.SimpleNamespace(path_params={"pid": pid}, query_params={} if after is None else {"after": after, "wait": "1.5"},
                                                                                  app=types.SimpleNamespace(state=types.SimpleNamespace(mgr=mgr))))
            said_all.append((r.body, r.headers, r.media_type))
            return r.status, r.body, r.headers.get("X-Frame-Seq")
        latest = lambda: next((f for k, f in mgr.cameras.feeds.items() if k != "p1"), None)  # noqa: E731

        async def during(act, *asks):
            jobs = [asyncio.ensure_future(ask(*a)) for a in asks]
            await asyncio.sleep(0.004)
            act()
            return await asyncio.gather(*jobs)
        waiting = (503, {"detail": "camera did not send a picture yet"}, None)      # 和上游 camera.jpg 的一样：loft-cam.js 靠这一句认「再等等」
        if (told := await ask()) != waiting:
            seen.append(f"另外装的摄像头还没有第一张：说还没有（503），页面过一会儿再来问：{told}")
        feed = latest()
        if feed is None or feed.waits != [1]:
            return seen.append(f"另外装的摄像头要有自己的编号（和打印机那一路分开），头一张最多等 1 秒就回话：{list(mgr.cameras.feeds)} {feed and feed.waits}")
        left = asyncio.ensure_future(ask())
        await asyncio.sleep(0.004)
        left.cancel()
        await asyncio.wait([left])
        if feed.viewers:
            seen.append("看的人半路走了也要减掉，不然摄像头一直开着")
        got = await during(lambda: (feed.viewers == 2 or seen.append(f"在等画面的人要算在看：{feed.viewers}"), feed.push(b"one")), (), ())
        if got != [(200, b"one", "1")] * 2 or Feed.opened != [("Side", SECOND_URL)] or feed.viewers:
            seen.append(f"两个人一起看，源只开一次，画面都拿得到，走了就不算人（不然摄像头一直开着）：{got} 开了 {len(Feed.opened)} 次，还有 {feed.viewers} 人")
        if said_all[-1][2] != "image/jpeg" or said_all[-1][1].get("Cache-Control") != "no-store":
            seen.append(f"另外装的摄像头给的是 JPEG，不许缓存：{said_all[-1][1:]}")
        if await ask(after="1") != (204, b"", None) or feed.waits[-1] != 0:
            seen.append("没有更新的画面：204，马上就回话，不占着连接等")
        if (told := await ask(after="50")) != (200, b"one", "1"):
            seen.append(f"流重开过、编号从头算了：不能拿旧编号干等，手上有的就给：{told}")
        feed.push(b"two")
        if (told := await ask(after="1")) != (200, b"two", "2"):
            seen.append(f"有更新的画面就给：{told}")
        feed.error = f"URLError: <urlopen error {SECOND_URL}>"
        if await ask(after="1") != (503, {"detail": ""}, None) or await ask() != (503, {"detail": ""}, None):
            seen.append("源断了：不拿断之前的那一张当现在的画面，也不说原因（上游记的原因里可能有地址）")
        feed.push(b"three")
        if await ask(after="2") != (200, b"three", "3"):
            seen.append("源又好了：画面照常给")
        for age in (0, 7.3):  # 每一张都写明已经到了几秒：页面靠它才不会把旧的说成现在的
            shot = ran["Shot"](b"dated")
            shot.came = time.monotonic() - age
            feed.push(shot)
            await ask()
            told = said_all[-1][1].get("X-Frame-Age", "没有写")
            if not re.fullmatch(r"\d+\.\d", told) or not age - 0.1 <= float(told) <= age + 1.5 or said_all[-1][0] != b"dated" or type(said_all[-1][0]) is not bytes:
                seen.append(f"另外装的摄像头的画面要写明已经到了几秒（X-Frame-Age）：到了 {age} 秒的写成 {told}")
        if [(await ask(*a))[0] for a in (("p2",), ("gone",), ("p9",), ("p1", "x"), ("p1", "-1"), ("p1", "9" * 13), ("p1", "9" * 4000))] != [404] * 7:
            seen.append("没有配的、打印机已经不在的、编号写得不对的，一律 404")
        # 没人看，源关掉了；那条线程走之前还会再交一张。下一个来看的人，不管这一张在他来之前还是来之后交出来，都不能把它当成现在的画面
        feed.stop()
        feed.push(b"left over")
        got = await during(lambda: feed.push(b"even later"), (), ("p1", "50"))
        if got != [waiting] * 2 or latest() is feed or feed.viewers:
            seen.append(f"源停过又有人来看：上一次留下的画面不能给出去（开打前要靠它看板上空不空）：{got}")
        got = await during(lambda: (feed.push(b"last one"), latest().push(b"fresh")), ())
        if got != [(200, b"fresh", "1")] or Feed.opened != [("Side", SECOND_URL)] * 2:
            seen.append(f"源停过又有人来看：等新的一张，来了就给；源只再开一次：{got} 一共开了 {len(Feed.opened)} 次")
        if mgr.cameras.feeds["p1"] is not own or (own.seq, own.frame, own.error) != (1, b"own", None):
            seen.append("另外装的摄像头不管好坏，打印机自己的那一路都不能被它停掉、换掉")
        views = [mgr.printer_view(types.SimpleNamespace(id=pid, name=name, host="127.0.0.1")) for pid, name in (("p1", "P1"), ("p2", "P2"), ("p7", "Far Kobra S1"))]
        if [v["second"] for v in views] != ["Side", None, "Side"]:
            seen.append(f"页面数据里只有另外那个摄像头的名字，没配的是空的；配的时候写编号、写短名（far-kobra-s1）都行：{views}")
        if re.search("cam.test|PLANTED", repr((said_all, views))):
            seen.append("另外装的摄像头的源地址出现在发给浏览器的内容里了")

        good = lambda url, label="L": {"label": label, "url": url}  # noqa: E731
        mark, who = len(said), "u:PLANTED"  # 拆开写：整条写出来，扫描口令的工具会误报
        for text, want in (("", {}), (" \n", {}), ("nonsense " + SECOND_URL, {}), ("[]", {}), ("null", {}), (json.dumps({"a": SECOND_URL, "b": good(SECOND_URL)}), {"b": SECOND_URL}),
                           (json.dumps({"a": {"url": SECOND_URL}, "b": {"label": "L"}, "c": good(SECOND_URL, " "), "d": good(" http://cam.test/x "), "e": good("https://cam.test")}), {"d": "http://cam.test/x", "e": "https://cam.test"}),
                           (json.dumps({n: good(u) for n, u in enumerate(("ftp://cam.test/", "http://", "http:///x", "http://cam.test/a b", "http://cam.test/#x", "file:///etc/passwd", "cam.test/x", "",
                                                                                     f"http://{who}/x@cam.test/", f"http://{who}?x@cam.test/", "http://u:p@:80/", "http://cam.test:0/", "http://[cam.test/", "http://cam.test/\u4fa7", "http://cam.test/\u200bx"))}), {}),
                           (json.dumps({"a": good("http://u:%2F@cam.test:81/x?a=b&c"), "b": good("http://[::1]:80/")}), {"a": "http://u:%2F@cam.test:81/x?a=b&c", "b": "http://[::1]:80/"})):
            try:
                got = {pid: cfg.settings["camera_url"] for pid, cfg in ran["second_cameras"](text).items()}
            except Exception as e:  # noqa: BLE001
                got = repr(e)
            if got != want:
                seen.append(f"LOFT_SECOND_CAMERAS 写错的那一条不算、别的照用，整段读不懂就一个也没有，站照常起来：{text[:60]!r} 应为 {want}，得到 {got}")
        lines = said[mark:]
        if any(re.search("cam.test|PLANTED", line) for line in lines) or not any("cannot be read" in line for line in lines) or not any("entry for a " in line for line in lines):
            seen.append(f"LOFT_SECOND_CAMERAS 写错了要在日志里说是哪一台，但不写出地址：{lines}")

    async def reasons():
        """连不上、没有画面的时候页面上写的那句话：程序里的报错换成该看什么，原来那句写进日志；上游自己说得清楚的照旧。"""
        async def why(e, box=None):
            box = box or Printer()
            box.breaks = e
            try:
                await box._session()
            except Exception as got:  # noqa: BLE001
                return type(got), str(got)
            return None
        raw, other = "no answer on port 18910 ([Errno 113] No route to host)", "the printer's control address didn't answer (timed out)"
        plain, mark, box = "can't reach the printer; check that it is switched on and that its address is right", len(said), Printer()
        got = [await why(Unreachable(text), box) for text in (raw, raw, other, other, raw)]
        if got != [(Unreachable, plain)] * 5 or said[mark:] != [f"printer p1: {text}" for text in (raw, other, raw)]:
            seen.append(f"连不上打印机：页面上要写该看什么，原来那句写进日志、同一个原因只记一遍（它每隔几秒就再试一次）：{got} {said[mark:]}")
        mark = len(said)
        kept = [Unreachable("connection lost: Unspecified error"), Unreachable("no data for 40s"), Refused("the printer's IP address isn't set")]
        got = [await why(e) for e in kept]
        far = Printer()
        far._cloud = True
        got.append(await why(Unreachable("Anycubic cloud: HTTP 502"), far))
        if got != [*((type(e), str(e)) for e in kept), (Unreachable, "Anycubic cloud: HTTP 502")] or said[mark:]:
            seen.append(f"连上过又断了的、别的原因、走 Anycubic 云的，上游那句说得清楚，照旧：{got} {said[mark:]}")
        feed, notes = Feed(None), []
        for text in ("URLError: <urlopen error [Errno 113] No route to host>", "HTTPError: HTTP Error 502: Bad Gateway", "the printer's camera port (18088) is closed", "the printer isn't connected right now"):
            feed._fail(text)
            notes.append(feed.error)
        if notes != ["the camera isn't answering"] * 2 + ["the printer's camera port (18088) is closed", "the printer isn't connected right now"]:
            seen.append(f"没有画面的原因：「类型: 原话」换成一句看得懂的，写给人看的照旧：{notes}")

    clock = [0.0]

    def durations():
        """打印记录里的用时。一步 = 持续几分钟、状态、哪一份、打印机报的已用分钟（flows = 跟着往前走）；它每分钟报一次，所以开始时刻最多早一分钟。
        旁边一直有另一台闲着：看到它没在打，说明不了这一台的事。"""
        def told(*steps, bare=False):
            for n, f in (plain if bare else ours).items():
                setattr(history.History, n, f)
            hist = history.History(sqlite3.connect(":memory:"))
            hist.db.execute(JOBS_TABLE)
            zero = clock[0] = clock[0] + 60
            for lasts, state, name, said, *flows in steps:
                if state == "本站重启":  # 内存里的都没了，表还在
                    hist, lasts, clock[0] = history.History(hist.db), 0, clock[0] + 60 * lasts
                for k in range(lasts):
                    used = said if said is None else 60 * (said + k * bool(flows))
                    job = types.SimpleNamespace(name=name, file_name=name, elapsed_s=used, task_id="t", transferring=False)
                    hist.observe(types.SimpleNamespace(id="p2", name="Right"), types.SimpleNamespace(connection="online", state="IDLE", reason=None, filament=[],
                                                                                                     job=types.SimpleNamespace(name=None, file_name=None, elapsed_s=None, task_id=None, transferring=False)))
                    hist.observe(types.SimpleNamespace(id="p1", name="Left"), types.SimpleNamespace(
                        connection="offline" if state == "连不上" else "online", state="IDLE" if state == "连不上" else state, job=job, reason=None, filament=[]))
                    if job.elapsed_s != used:
                        seen.append("记用时的时候改了页面也在用的那一份状态")
                    clock[0] += 60
            for n, f in ours.items():
                setattr(history.History, n, f)
            began = lambda t: round((datetime.datetime.fromisoformat(t).timestamp() - zero) / 60)  # noqa: E731
            return [(began(at), round(spent / 60)) for at, spent in hist.db.execute("SELECT started_at, print_seconds FROM jobs ORDER BY id")]

        ours = {n: vars(history.History)[n] for n in plain}
        idle, warm, run = (5, "IDLE", None, None), lambda name: (4, "PREPARING", name, 218), lambda name: (60, "PRINTING", name, 0, True)
        for what, steps, want, broken in (  # broken：上游原样会记错的。那一栏要是也记对了，这几条就什么都没测到
                ("闲着，接到新的一份", (idle, warm("b"), run("b"), (1, "FINISHED", "b", 60)), [(4, 64)], True),
                ("刚打完，同一份再打一遍", ((3, "FINISHED", "a", 218), warm("a"), run("a"), (1, "FINISHED", "a", 60)), [(2, 64)], True),
                ("一份接一份，中间没闲过", (idle, run("a"), warm("b"), run("b"), (1, "FINISHED", "b", 60)), [(5, 59), (64, 64)], True),
                ("还在加热就取消了", (idle, (2, "PREPARING", "b", 218), (1, "CANCELLED", "b", 218)), [(4, 3)], True),
                ("断线期间开打，报的是上一个的", (idle, (120, "连不上", None, None), (10, "PREPARING", "b", 218), (1, "FINISHED", "b", 9)), [(4, 130)], True),
                ("断线期间开打，报的是对的", (idle, (120, "连不上", None, None), (10, "PRINTING", "b", 90, True), (1, "FINISHED", "b", 100)), [(35, 100)], False),
                ("打到一半断过线", (idle, (30, "PRINTING", "b", 0, True), (100, "连不上", None, None), (10, "PRINTING", "b", 130, True), (1, "FINISHED", "b", 140)), [(5, 140)], False),
                ("本站在打印途中才启动", ((10, "PRINTING", "b", 100, True), (1, "FINISHED", "b", 110)), [(-100, 110)], False),
                ("途中启动，先只知道在忙", ((1, "PRINTING", "", None), (10, "PRINTING", "b", 101, True), (1, "FINISHED", "b", 111)), [(-100, 111)], False),
                ("途中启动，先什么都不知道", ((1, "UNKNOWN", None, None), (10, "PRINTING", "b", 101, True), (1, "FINISHED", "b", 111)), [(-100, 111)], False),
                ("打印途中本站重启", (idle, (30, "PRINTING", "b", 0, True), (3, "本站重启", None, None), (27, "PRINTING", "b", 33, True), (1, "FINISHED", "b", 60)), [(5, 60)], False)):
            if (got := told(*steps)) != want:
                seen.append(f"打印记录的（开始在第几分钟，用时几分钟）不对：{what}，期望 {want}，得到 {got}")
            if (told(*steps, bare=True) == want) is broken:
                seen.append(f"上游原样跑「{what}」的结果和我们以为的不一样，这一条测不出东西：{told(*steps, bare=True)}")
        try:
            history.History._start = lambda self, cfg, sig: None
            ran["add_durations"]()
            seen.append("上游改了记打印记录的写法也照样启动")
        except AssertionError:
            pass
        finally:
            for n, f in ours.items():
                setattr(history.History, n, f)

    def sides():
        """真的去连本机上假扮的源：一到就给，知道是什么时候开始收的；说「去别处取」的不跟；上一条没断开，不开第二条。"""
        doors, over = [], threading.Event()  # over：这一段验完了。被改坏的那份代码可能停不下来，假的源就得自己停：不然它在这个进程里一直收、一直存，内存攒到 4 GB 被杀
        head, half = b"HTTP/1.0 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=f\r\n\r\n--f\r\n\r\n", b"\xff\xd8" + b"p" * 900
        until = lambda ready: any(ready() or time.sleep(0.002) for _ in range(5000))  # noqa: E731

        def source(play):
            door = socket.create_server(("127.0.0.1", 0))
            doors.append(door)
            talk = types.SimpleNamespace(opened=0, now=0, most=0, go=threading.Event(), url=f"http://127.0.0.1:{door.getsockname()[1]}/PLANTED-SECOND")

            def one(c):
                with contextlib.suppress(OSError), c:
                    c.settimeout(5)
                    c.recv(4096)
                    play(c, talk)
                    c.recv(1)  # 等对方关掉
                talk.now -= 1

            def listen():
                with contextlib.suppress(OSError):
                    while True:
                        c, _ = door.accept()
                        talk.opened += 1
                        for _ in range(200):  # 刚关掉的那条，给它一点时间数下来；真的还连着的，等多久也还在
                            if not talk.now:
                                break
                            time.sleep(0.002)
                        talk.now += 1
                        talk.most = max(talk.most, talk.now)
                        threading.Thread(target=one, args=(c,), daemon=True).start()
            threading.Thread(target=listen, daemon=True).start()
            return talk

        def film(c, talk):  # 发半张，歇一下，再发完；然后不出声，叫它再发才一张接一张地发
            c.sendall(head + half)
            time.sleep(0.06)
            c.sendall(b"\xff\xd9\r\n")
            while not (talk.go.wait(0.05) or over.is_set()):  # 没叫它就一直不出声，不自己限时：不然机器一慢，它就提前开口了
                pass
            while not over.is_set():
                c.sendall(b"--f\r\n\r\n" + half + b"\xff\xd9\r\n")
                time.sleep(0.002)

        def watch(name, url):
            it = types.SimpleNamespace(stop=threading.Event(), got=[], error=None)

            def go():
                try:
                    cams.source_for(ran["second_camera"](name, "L", url)).run(lambda img: it.got.append((img, time.monotonic())), it.stop)
                except Exception as e:  # noqa: BLE001 - 上游也是这样接住的，写进日志
                    it.error = e
            it.thread = threading.Thread(target=go, daemon=True)
            it.thread.start()
            return it
        try:
            cam, other = source(film), source(film)
            a = watch("a", cam.url)
            if not until(lambda: a.got or a.error) or not a.got or a.got[0][0] != half + b"\xff\xd9":
                seen.append(f"另外装的摄像头：收齐一张就给，不等攒够 64 KB：{a.got and len(a.got[0][0])} {a.error!r}")
            elif not 0.04 < a.got[0][1] - getattr(a.got[0][0], "came", 0) < 2:
                seen.append("画面的时间从开始收的那一刻算：源慢的时候一张要收好几秒，按收齐算就把旧的说新了")
            a.stop.set()  # 没人看了。线程还卡在读上，连接没断
            b, left, c = watch("a", cam.url), watch("a", cam.url), watch("c", other.url)
            if not until(lambda: c.got) or cam.opened != 1:
                seen.append(f"上一条连接没断开，同一个源不开第二条；别的摄像头不用等它：源开了 {cam.opened} 条，另一个摄像头拿到 {len(c.got)} 张")
            left.stop.set()  # 排队的时候人又走了
            cam.go.set()
            got = until(lambda: len(b.got) > 2) and b.got[-1][0].came > b.got[0][1]  # 每一张各记各的时间，不是都从第一张算起
            for it in (b, c):
                it.stop.set()
            other.go.set()
            if not got or not until(lambda: not any(it.thread.is_alive() for it in (a, b, left))) or (cam.opened, cam.most) != (2, 1) or left.got:
                seen.append(f"上一条断开了，等着的才连过去；等的时候人已经走了的，就不连了：开过 {cam.opened} 条，同时最多 {cam.most} 条，{b.error!r}")
            away = source(film)
            away.go.set()
            for code in (301, 302, 303, 307, 308):
                sent = source(lambda c, _talk, code=code: c.sendall(f"HTTP/1.0 {code} Moved\r\nLocation: {away.url}\r\nContent-Length: 0\r\n\r\n".encode()))
                it = watch(f"r{code}", sent.url)
                it.thread.join(10)
                if it.got or not it.error or away.opened or "PLANTED" in str(it.error) or "127.0.0.1" in str(it.error):
                    seen.append(f"源说「去别处取」（{code}）：不跟，当作没有画面，原因里不写地址：拿到 {len(it.got)} 张，{it.error!r}")
                it.stop.set()
        finally:
            over.set()
            for door in doors:
                with contextlib.suppress(OSError):
                    door.shutdown(socket.SHUT_RDWR)
                door.close()

    def sockets():
        """没有配另外的摄像头：和没有这回事一样。上游改了我们用到的那几样：不启动。"""
        methods, kept, taking = {k: vars(manager.Manager)[k] for k in ("start", "printer_view")}, dict(ran["SECOND"]), cams.source_for
        try:
            for unset in (None, ""):
                ran["SECOND"].clear()
                os.environ.pop("LOFT_SECOND_CAMERAS", None) if unset is None else os.environ.__setitem__("LOFT_SECOND_CAMERAS", unset)
                ran["add_second"]()
                if ran["SECOND"] or manager.Manager().printer_view(types.SimpleNamespace(id="p1", name="P1", host="127.0.0.1"))["second"] is not None:
                    seen.append(f"没有配 LOFT_SECOND_CAMERAS（{unset!r}）：一个也没有")
            opens = lambda self: cams.source_for(self.cfg)  # noqa: E731
            uses = ("running", "add_viewer", "remove_viewer", "next_frame")
            for where, name, new, add in ((manager, "PrinterStore", type("PrinterStore", (), {}), "add_layer"),
                                          *((cams, "Cameras", type("Cameras", (), {one: 1}), "add_second") for one in ("feed", "forget")),
                                          *((cams, "Feed", type("Feed", (), {"ensure_running": opens, **{n: 1 for n in uses if n != gone}}), "add_second") for gone in uses),
                                          (cams, "Feed", type("Feed", (), {"ensure_running": lambda self: self.cfg, **dict.fromkeys(uses, 1)}), "add_second"),     # 不再经过 source_for
                                          (cams, "_opener_for", None, "add_second"), (cams, "_read_mjpeg", None, "add_second"),
                                          (cams, "_opener_for", lambda url: (_opener_for(url)[0], url), "add_second"), (cams, "_opener_for", lambda url: (None, _opener_for(url)[1]), "add_second"),
                                          (cams, "_read_mjpeg", lambda resp, emit, _stop: emit(resp.read(65536)), "add_second")):
                was = getattr(where, name)
                setattr(where, name, new) if new else delattr(where, name)
                try:
                    ran[add]()
                    seen.append(f"上游改了 {name}，{add} 还照样启动")
                except AssertionError as e:
                    if not str(e).startswith("upstream changed"):
                        seen.append(f"上游改了 {name}：不启动时要说是上游改了：{e}")
                finally:
                    setattr(where, name, was)
        finally:
            ran["SECOND"].update(kept)
            cams.source_for = taking
            for k, v in methods.items():
                setattr(manager.Manager, k, v)

    async def letters():
        """任务结束时拍一张：存下来给「总览」点开看，邮件附上；拍不到、附件发不出，信也照发；别的提醒不动。"""
        if not 100 <= ran["KEEP"] <= 5000:
            seen.append(f"照片留 {ran['KEEP']} 次：太少看不到以前的，太多会把盘占满")
        ran["SHOTS"], ran["KEEP"] = tmp / "photos", 2
        ran["SHOTS"].mkdir()
        for left in ("3-top.jpg", "7-top.jpg", "7.jpg"):  # 以前存下的：俯视图不再有页面用，下一次存照片时删掉
            (ran["SHOTS"] / left).write_bytes(b"old")
        mgr = manager.Manager()
        mgr.drivers["p1"] = types.SimpleNamespace(_state=types.SimpleNamespace(loft_last={"curr_layer": 25, "total_layers": 25}))
        box, put, good = mgr.notifier, ("P1: Finished", "cup", [MAIL_A]), (".jpg", b"good")
        box.mail = put
        clean = [(False, b"torn"), (True, b"good")]  # 花的那一帧不能要
        for job, frames, pictures, said, kept in ((8, clean, [good], "Layer 25/25\nCamera picture taken 2", ["7.jpg", "8.jpg"]),  # 每次只有一张
                                                  (9, clean, [good], "Camera picture taken 2", ["8.jpg", "9.jpg"]),  # 只留最近的，旧的删掉
                                                  (10, clean, [good], "Camera picture taken 2", ["10.jpg", "9.jpg"]),
                                                  (11, [None], [], "No camera picture", ["10.jpg", "9.jpg"]),  # 等不到
                                                  (12, [], [], "No camera picture", ["10.jpg", "9.jpg"])):  # 取的时候出错
            box.queued.clear()
            mgr.frames[:] = frames
            mgr.on_job_event({"type": "job_ended", "printer_id": "p1", "job": "cup", "result": "finished", "job_id": job})
            for _ in range(100):
                await asyncio.sleep(0.002)
                if box.queued:
                    break
            title, body, urls, *rest = box.queued[0] if box.queued else ("", "", "")
            if (title, urls, rest, getattr(body, "pictures", 0)) != (put[0], put[2], ["finished", "p1"], pictures) or not body.startswith("cup\n") or said not in body or "Second picture" in body or "above" in body:
                seen.append(f"任务结束的邮件不对：应附 {pictures}、写明 {said!r}，得到 {box.queued}")
            if (await ran["photos"](None)).body != kept:
                seen.append(f"照片没存对：应有 {kept}，得到 {(await ran['photos'](None)).body}")
            if set(mgr.filmed) != {1}:  # 1 = 这台打印机自己的登记（上面 store.get 给的）；p1 另外配了一个摄像头，照片不能拍它的
                seen.append(f"任务结束时拍的要是打印机自己的摄像头：{mgr.filmed}")
            for shot in ran["SHOTS"].iterdir():  # 文件时间靠不住：新旧倒过来，也要删对
                os.utime(shot, (2e9 - 1000 * job,) * 2)
        view = lambda name: ran["photo"](types.SimpleNamespace(path_params={"name": name}))  # noqa: E731
        (tmp / "secret.jpg").write_bytes(b"")
        (ran["SHOTS"] / "13-top.jpg").write_bytes(b"old")
        if (await view("9.jpg")).body.read_bytes() != b"good" or [(await view(n)).status for n in ("12.jpg", "../secret.jpg", "9.jpg/", "13-top.jpg")] != [404] * 4:
            seen.append("照片按编号给；没有的、别处的文件、以前的俯视图一律 404")
        if [ran["ROUTES"].get(f"/api/photos{x}") for x in ("", "/{name}")] != [ran["photos"], ran["photo"]]:
            seen.append("照片没有地址，页面取不到")
        for event in ("paused", "finished"):  # 不是任务结束时发的：离线、暂停、开打
            box.queued.clear()
            box._enqueue(*put, event, "p1")
            if event == "finished":
                mgr.on_job_event({"type": "job_started", "printer_id": "p1", "job": "cup"})
            if box.queued != [(*put, "paused", "p1")] and box.queued != [(*put, "finished", "p1")] * 2:
                seen.append(f"别的提醒（{event}）不该等摄像头：{box.queued}")
        letter = ran["Letter"]("cup")
        letter.pictures = [good]
        two = [*put[2], MAIL_B]
        for answer, want, again in ((True, True, 0), (False, True, 1), ("breaks", True, 1), ("slow", False, 0), ("late", False, 0)):  # late：没到我们的时限，它自己先等够了
            Apprise.answer, Apprise.sent = answer, []
            box.plain.clear()
            ok, why = await box.send_now(put[0], letter, two)
            if (ok, why is None, [u for *_, u in box.plain]) != (want, want, [put[2]] * again) or sorted(Apprise.sent) != [(put[0], "cup", [u], [b"good"], [".jpg"]) for u in two]:
                seen.append(f"带附件发信（{answer}）：发不出去要改发文字，等不到回音不能再发一封（会重）；得到 {ok} {box.plain} {Apprise.sent}")
        box.plain.clear()
        await box.send_now(*put)
        if box.plain != [put]:
            seen.append("没有截图的提醒没有照原样发")

    def ending(last, name="cup.gcode"):
        s = State()
        s.merge({"data": {"state": "busy", "project": {"filename": "cup.gcode"}}}, "info")
        s.merge({"data": {"state": "free", "project": None, "last_project": last and {"filename": name, "state": last}}}, "info")
        first = s.job_state
        s.merge({"data": {"state": "free", "project": None, "last_project": {"filename": "cup.gcode", "state": "finished"}}}, "info")
        return first, bool(s.loft_last), s.job_state

    async def pages():
        view = web.create_app().router["/loft/{page}/{rest:path}"]
        get = lambda page, rest="": view(types.SimpleNamespace(path_params={"page": page, "rest": rest}))  # noqa: E731
        for page, wall in (("overview", True), ("control", False), ("people", False)):
            r = await get(page)
            who = r.headers.get("Content-Security-Policy", "").partition("frame-ancestors ")[2].split()
            if f'data-page="{page}"' not in r.body or "{ver}" in r.body or who != ["'self'"] + ["https://wall.test"] * wall:
                seen.append(f"{page} 页不对，或许可嵌它的站不对（能操作打印机的页只许本站嵌）：{who}")
                continue
            for name in re.findall(r'"/static/([\w.-]+)\?v=', r.body):
                if not (web.STATIC / name).is_file():
                    seen.append(f"{page} 页引用了没有的文件 {name}")
        if not re.match(r"\d", (await get("overview", "api/version")).body["version"]) or [(await get(*a)).status for a in (("x",), ("control", "x"))] != [404, 404]:
            seen.append("页面版本要以数字开头（上游的标签栏这样认），别的地址要 404")

    def run_module(name, run_name=None):  # 上游从这里开始跑：此刻之前没改好的都不算数
        seen.append((name, run_name))
        if not 0 < web.FRAME_TIMEOUT_S <= 2:  # 上游只在 camera.jpg 里用它（upstream_errors 核）
            seen.append(f"浏览器取图的地址不能占着连接等头一张（最多 2 秒就回话）：{web.FRAME_TIMEOUT_S}")
        for m in (cams, mcp):  # web 与 mcp 各抄了一份
            if not cams.LEASE_S > m.FRAME_TIMEOUT_S >= 20:
                seen.append(f"{m.__name__} 时序没改好：LEASE_S 要大于 FRAME_TIMEOUT_S，后者至少 20 秒（首帧实测 8–14 秒）")
        for goods, want in (([True] * 40 + [False] + [True] * 9, (49, "没断")),
                            ([True, False] * 30, (30, "没断")),
                            ([True] + [False] * 200, (1, "重连"))):
            if decoded(goods) != want:
                seen.append(f"坏包处理不对：期望 {want}，得到 {decoded(goods)}")
        for said, want in (((("info", "free", None),), ("IDLE", None)),
                           ((("info", "busy", None),), ("IDLE", "Calibrating / busy")),
                           ((("info", "busy", None), ("print", "auto_leveling", None)), ("IDLE", "Calibrating: bed leveling")),
                           ((("info", "busy", None), ("print", "auto_leveling", None), ("info", "free", None)), ("IDLE", None)),
                           ((("info", "busy", job),), ("PRINTING", None)),
                           ((("print", "auto_leveling", None), ("info", "busy", job)), ("PRINTING", None))):
            if shown(*said) != want:
                seen.append(f"校准中认得不对：{said} 期望 {want}，得到 {shown(*said)}")
        if told_early() != [False, True, True]:
            seen.append(f"刚连上、还没收到 info 就发布状态：打到一半的任务会被当成结束，发错邮件：{told_early()}")
        old = {"error": "jam", "data": {"state": "free"}}
        for said, want in (((old, {}), None), (({}, {"error": "jam"}, {}), "jam"), ((old, {"error": "new"}), "new"),
                           (({}, {"job_state": "PAUSED", "error": "jam"}, {"job_state": "PRINTING"}), None),
                           (({}, {"job_state": "PAUSED", "error": "jam"}, {"job_state": "PAUSED"}), "jam")):
            if errors_kept(*said) != want:
                seen.append(f"旧报错该清的没清、不该清的清了：{said} 期望 {want}，得到 {errors_kept(*said)}")
        s, steps = State(), []
        for s.sub_state in ("downloading", "preheating", None):
            steps.append(s.status("p").job.sub_state)
        if steps != ["receiving the file", "preheating", None]:
            seen.append(f"打印机报 downloading 是在收我们送去的文件，页面上别写成下载；别的几步照上游的写：{steps}")
        if parse.TEXT_STATE.get("auto_leveling") != "PREPARING" or parse.TEXT_STATE["printing"] != "PRINTING":
            seen.append("任务里的调平没有算成准备中")
        asyncio.run(video())
        asyncio.run(panel())
        asyncio.run(plates())
        asyncio.run(layers())
        asyncio.run(inks())
        asyncio.run(seconds())
        asyncio.run(reasons())
        sides()
        durations()
        sockets()
        asyncio.run(letters())
        asyncio.run(owners())
        asyncio.run(programs())
        asyncio.run(guards())
        asyncio.run(no_door())
        no_keys()
        fallback()
        if Apprise.unknown:
            seen.append(f"发信库的替身被问到了没量过的地址，先在真的 Apprise 上量了补进 APPRISE_READ：{Apprise.unknown}")
        # 上游就是这样起服务器的（app/__main__.py）：它没说信不信转发头，uvicorn 默认信本机发来的
        sys.modules["uvicorn"].run("the app", host="0.0.0.0", port=8765, log_level="warning", timeout_graceful_shutdown=2)
        sys.modules["uvicorn"].run("the app", proxy_headers=True)
        if served != [(("the app",), {"host": "0.0.0.0", "port": 8765, "log_level": "warning", "timeout_graceful_shutdown": 2, "proxy_headers": False}),
                      (("the app",), {"proxy_headers": False})]:
            seen.append(f"服务器不能相信请求自带的 X-Forwarded-For（站点里自己发给自己的请求会被当成外面来的）；别的启动参数照原样：{served}")
        got = [ending("finished"), ending("stoped"), ending("printing"), ending(None), ending("finished", "old.gcode")]
        if got != [("FINISHED", True, "IDLE"), ("CANCELLED", True, "IDLE"), ("IDLE", True, "IDLE"), ("IDLE", False, "IDLE"), ("IDLE", False, "IDLE")]:
            seen.append(f"任务怎么结束的要照 last_project 说，只报一次；别的文件的不算：{got}")
        page = (web.STATIC / "index.html").read_text(encoding="utf-8")
        lost = [n for n in ("loft.css", "loft-share.js", "loft-cam.js", "loft.js", "loft-zh.js", "loft-words.js") if f"/static/{n}?v=" not in page or not (web.STATIC / n).is_file()]
        if web.RevalidatedStatic(directory="x") != ("gzip", ("static", "x")):
            seen.append("首页文件没有压缩：网络慢时打开会很慢")
        if lost or not page.index("loft-share.js") < page.index("</head>") < page.index("loft-cam.js") < page.index("loft.js"):  # 上游的脚本在正文末尾：分连接的那一份要排在它们前面
            seen.append(f"首页没有带上自己的文件，或先后不对：{lost}")
        plain, (status, heads, body) = down(502, "切片 isn't answering", "Check that it's running."), sys.modules["app.shell"]._page(502, "切片 isn't answering", "Check that it's running.")
        scripts = re.findall(rb'<script src="/static/([\w-]+\.js)" data-for="floor"></script>', body)
        if scripts != [b"loft-zh.js", b"loft-words.js"] or re.sub(rb"<script.*?</script>", b"", body) != plain[2] or [status, *heads] != [502, *((k, str(len(body)).encode() if k == b"content-length" else v) for k, v in plain[1])]:
            seen.append(f"「切片」「打印」没在运行时上游那一页：只多出词表的两个文件，别的原样，头里的长度跟着改：{status} {heads} {body}")
        asyncio.run(pages())

    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        loft = unpack(files, tmp / "loft")
        (tmp / "upstream").mkdir()
        (tmp / "upstream/index.html").write_text('<html data-look="b"><head></head><body></body>', encoding="utf-8")
        shared = ":root[data-look=\"b\"] { --xs-shadow: none }\n:root[data-look=\"b\"][data-theme=\"dark\"] { --other: black }"
        (tmp / "upstream/pf-ui.css").write_text(shared, encoding="utf-8")
        used = re.search(r"^USED = (\(.*?\))  #", files["layer/launcher.py"], re.S | re.M)
        used = ast.literal_eval(used.group(1)) if used else ("",)
        colors = sorted(set(re.findall(r"var\((--[\w-]+)\)", files["layer/loft-pages.css"])) - {"--xs-shadow"})  # 这一个只有 pf-ui.css 里有
        theme = lambda names: ".top { position: fixed }\n:root, [data-theme] {\n" + "".join(f"  {c}: red;\n" for c in names) + "}\n"  # noqa: E731
        (tmp / "upstream/app.js").write_text("\n".join(used), encoding="utf-8")
        (tmp / "upstream/theme.css").write_text(theme(colors), encoding="utf-8")
        (tmp / "upstream/fonts").mkdir()
        for name, text in PF.items():                     # 再接上从真的上游抄来的那几行（loft.css、loft.js 用到的名字）
            with (tmp / "upstream" / name).open("a", encoding="utf-8") as f:
                f.write("\n" + text)
        web = module("app.web", STATIC=tmp / "upstream", RevalidatedStatic=lambda directory: ("static", directory), FRAME_TIMEOUT_S=12.0,
                     create_app=App)
        farm_mod = types.ModuleType("farm")  # 真的 farm.py（只用标准库）；它自己的行为在 test_farm.py 里测
        exec(compile(files["layer/farm.py"], "farm.py", "exec"), farm_mod.__dict__)
        api_mod = types.ModuleType("api_v1")  # 真的 api_v1.py（只用标准库）；到「打印」页那个容器的线换成假的
        exec(compile(files["layer/api_v1.py"], "api_v1.py", "exec"), api_mod.__dict__)
        api_mod.Wire, api_mod.log.propagate = Wire, False
        made = []  # 站点造出来的每一个 Api（launcher.py 每挂一次 /api/v1/ 就造一个）：它认哪些令牌，直接问它

        class Api(api_mod.Api):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                made.append(self)
        api_mod.Api = Api
        env = {k: os.environ.get(k) for k in ("PRINTER_DASH_DATA", "PF_APPS", "LOFT_SYSTEM_KEY", "LOFT_GATE_KEY", "LOFT_API_HOST", "PRINTFARM_API_KEYS",
                                              "PRINTFARM_SPOOL_DIR", "LOFT_SECOND_CAMERAS", "PRINTER_DASH_ALLOWED_HOSTS", "LOFT_AUTH", "LOFT_ADMIN_GROUPS", "LOFT_WALL_ORIGIN")}
        (tmp / "data").mkdir()
        os.environ.update(PRINTER_DASH_DATA=str(tmp / "data"), PF_APPS="overview|总览|http://127.0.0.1:8765/loft/overview;floor;slicer|切片|http://slicer.test;print|打印|http://print.test", PRINTER_DASH_ALLOWED_HOSTS="site.test, other.test",
                          LOFT_SYSTEM_KEY=str(tmp / "loft-system.key"), LOFT_GATE_KEY=f" {DOOR}\n", LOFT_API_HOST=API_DOOR, PRINTFARM_API_KEYS=API_KEYS,
                          LOFT_AUTH="proxy", LOFT_ADMIN_GROUPS="printer-admins, EXAMPLE\\printer-admins", LOFT_WALL_ORIGIN="https://wall.test",
                          PRINTFARM_SPOOL_DIR=str(tmp), LOFT_SECOND_CAMERAS=json.dumps({pid: {"label": "Side", "url": SECOND_URL} for pid in ("p1", "gone", "far-kobra-s1")}))
        mcp, manager = module("app.mcp", FRAME_TIMEOUT_S=12.0), module("app.manager", Manager=Manager, PrinterStore=type("PrinterStore", (), {"list": None}))
        schemes = {  # 上游 app/notify.py 的 ALLOWED_SCHEMES，原样
            "ntfy", "ntfys", "tgram", "discord", "mailto", "mailtos", "pover", "bark", "barks", "gotify", "gotifys",
            "pbul", "slack", "msteams", "matrix", "matrixs", "signal", "signals", "pushed", "join", "line", "rocket",
            "rockets", "mmost", "mmosts", "json", "jsons", "form", "forms", "ifttt", "simplepush", "spush", "zulip",
            "whatsapp", "apprise", "apprises", "hassio", "hassios", "lametric", "lametrics", "pushplus", "wxteams"}
        def check_url(url):  # 上游 app/notify.py 的 check_url，原样；它每次都现读模块里的 ALLOWED_SCHEMES
            url = (url or "").strip()
            if not url:
                return "enter an address"
            if len(url) > 1000:
                return "that address is too long"
            sch = notify.scheme_of(url)
            if sch not in notify.ALLOWED_SCHEMES:
                return f'"{sch}://" isn\'t a supported service' if sch else "an address starts with the service, e.g. ntfy:// or tgram://"
            try:
                obj = Apprise.instantiate(url)
                if obj is None or (sch in ("ntfy", "ntfys") and not getattr(obj, "topics", None)):
                    return INCOMPLETE
            except Exception:  # noqa: BLE001
                return "that address couldn't be read"
            return None

        notify = module("app.notify", Notifier=Notifier, SEND_TIMEOUT_S=0.3, ALLOWED_SCHEMES=schemes, check_url=check_url,
                        scheme_of=lambda url: url.split("://", 1)[0].lower() if "://" in url else "")
        differs = {u: check_url(u) for u, want in UPSTREAM_SAID.items() if check_url(u) != want}  # 先标定替身，再用它
        uvicorn = module("uvicorn", run=lambda *a, **k: served.append((a, k)))
        gzip = module("starlette.middleware.gzip", GZipMiddleware=lambda app, minimum_size: ("gzip", app))
        old, tempfile.tempdir = tempfile.tempdir, str(tmp)
        history, shell = module("app.history", CLOCK=clock), module("app.shell", _page=down)
        with modules(app__models=module("app.models", JobState=job_state, ConnState=conn_state)):
            exec(HISTORY_PY, vars(history))
        plain = {n: vars(history.History)[n] for n in ("observe", "_start", "_close")}  # 没包过的上游原样，用来先看出毛病
        fakes = {"av": av, "app": module("app", cameras=cams, history=history, manager=manager, mcp=mcp, notify=notify, shell=shell, web=web), "app__cameras": cams, "app__shell": shell, "app__history": history, "app__manager": manager, "app__notify": notify,
                 "apprise": module("apprise", Apprise=Apprise), "app__mcp": mcp, "app__web": web,
                 "farm": farm_mod, "api_v1": api_mod, "httpx": module("httpx", AsyncClient=Http), "uvicorn": uvicorn,
                 "app__drivers": module("app.drivers", anycubic=anycubic), "app__drivers__anycubic": anycubic,
                 "app__drivers__anycubic__parse": parse, "app__models": module("app.models", JobState=job_state, ConnState=conn_state),
                 "app__errors": module("app.errors", ControlRefused=Refused, PrinterUnreachable=Unreachable), "starlette": module("starlette"),
                 "starlette__middleware": module("starlette.middleware"), "starlette__middleware__gzip": gzip,
                 "starlette__responses": module("starlette.responses", FileResponse=Response, HTMLResponse=Response, JSONResponse=Response, Response=Response, StreamingResponse=Response)}
        said = []  # 这一趟里站点、认人那一层、/api/v1/ 写进日志的每一句话：钥匙和令牌一个字都不许出现在里面

        class Heard(logging.Handler):
            def emit(self, record):
                try:
                    said.append(record.getMessage())
                except Exception:  # noqa: BLE001 - 拼不出来的那一句也原样留着
                    said.append(f"{record.msg!r} {record.args!r}")
        ears, loud = Heard(), [(lg, lg.level) for lg in (logging.getLogger("loft"), api_mod.log)]
        for lg, _ in loud:
            lg.addHandler(ears)
            lg.setLevel(logging.DEBUG)
        try:
            with modules(**fakes):
                runpy.run_module = run_module
                ran.update(__name__="__main__", __file__=str(loft / "launcher.py"))
                exec(compile(files["layer/launcher.py"], "launcher.py", "exec"), ran)
                if ".top" in (web.STATIC / "loft-theme.css").read_text(encoding="utf-8"):
                    seen.append("上游的整份样式表混进了自己的两个页面")
                for name, text in (("app.js", "\n".join(used[1:])), ("theme.css", theme(colors[1:])), ("pf-ui.css", shared.splitlines()[0])):
                    whole = (tmp / "upstream" / name).read_text(encoding="utf-8")
                    (tmp / "upstream" / name).write_text(text + "\n" + PF[name], encoding="utf-8")
                    web.STATIC = tmp / "upstream"
                    with contextlib.suppress(AssertionError):
                        ran["add_page_files"]()
                        seen.append(f"上游改了我们用到的 {name} 也照样启动")
                    (tmp / "upstream" / name).write_text(whole, encoding="utf-8")
            spilled = sorted({what for what, text in (("门钥匙", "d" * 31), ("给程序的令牌", API_KEYS.partition("=")[2]), ("另外装的摄像头的地址", "PLANTED-SECOND")) for line in said if text in line})
            if spilled or not said:
                seen.append(f"日志里出现了{'、'.join(spilled)}：这些都不许写进日志（看得到日志的人比该拿钥匙的人多）" if spilled
                            else "这一趟一句日志都没收到：收日志的那只耳朵没接上，「日志里没有钥匙」就不算查过")
        except (Exception, SystemExit) as e:  # noqa: BLE001 - 崩了或自己退出都要报；放过 SystemExit 会让整份测试静默变绿
            return [f"启动脚本报错：{e!r}"]
        finally:
            for lg, level in loud:
                lg.removeHandler(ears)
                lg.setLevel(level)
            tempfile.tempdir = old
            for k, v in env.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    if differs:
        return [f"上游检查的替身与实测对不上，邮件那几条结论都不可信：{differs}"]
    if seen[:1] != [("app", "__main__")]:
        return ["启动脚本没有把上游 app 跑起来"]
    return seen[1:]


PLAYER_JS = r"""
// 在 node 里原样跑 loft-cam.js：视频、解码器、画布都是假的。每一段话 = 一次连接送来的包：k 关键帧、d 普通帧、x 坏包。z 开头：第一条处理晚了；w 开头：解码器交回来的编号是乱的（WebKit 见过）
// 时钟也是假的，跳着走：机器再忙，几件事的先后也不变
// path：另外装的那个摄像头，头三次说没有画面。film：只有 JPEG 的一段，at 是每一张到服务端的时间（秒，页面在 0 打开；负的 = 打开之前就在了）
const [source, talk, path, film] = JSON.parse(require("fs").readFileSync(0, "utf8")), labels = [], T0 = 1.8e12;
let now = 1.8e12, timers = [], last = 0;
globalThis.setTimeout = (f, ms = 0) => { timers.push({ at: now + Math.max(1, ms), f, id: ++last }); return last; };
globalThis.setInterval = (f, ms) => { const id = ++last, go = () => { timers.push({ at: now + ms, f: go, id }); f(); }; timers.push({ at: now + ms, f: go, id }); return id; };
globalThis.clearTimeout = globalThis.clearInterval = (id) => { timers = timers.filter((x) => x.id !== id); };
Date.now = () => now;
performance.now = () => now - 1.8e12;
const settle = async () => { for (let i = 0; i < 6; i++) await new Promise((r) => setImmediate(r)); };
let line = "", video = 0, stills = 0, shown = 0, said = [], delays = [], asked = new Set();
// 画布上写的每个字，底下都要先垫好半透明的黑底：画面是白的、是花的，都看得清。bare：没垫到的；paper：最后一次画的全部字和用的字体
const bare = [], paper = [];
const pen = { drawImage() { this.box = null; paper.length = 0; }, fillRect(x, y, w, h) { if (+(/^rgb\(0 0 0 \/ (\d+)%\)$/.exec(this.fillStyle) || [])[1] >= 70) this.box = [x, y, x + w, y + h];
  if (Math.abs(((w / +/ ([\d.]+)px /.exec(this.font)[1]) % 1) - 0.4) > 0.01) bare.push("(the width of the box follows every digit)"); }, fillText(t, x, y) {
  const size = +/ ([\d.]+)px /.exec(this.font)[1], b = this.box;
  if (!b || x < b[0] || y < b[1] || x + this.measureText(t).width > b[2] || y + size > b[3]) bare.push(t);
  paper.push([t, this.font.replace(/^.*?px /, "")]);
  const d = /(-?[\d.]+) s delay/.exec(t);
  if (d) delays.push(+d[1]);
  if (/LIVE|PICTURE/.test(t)) labels.push([(now - T0) / 1000, line ? (now - Date.parse(line.replace(" ", "T"))) / 1000 : null, /LIVE/.test(t) ? "LIVE" : +(/ FOR (\d+) s$/.exec(t) || [])[1] || t]);   // 过了几秒、第一行的时间是几秒前（没写就是 null）、第二行
  else if (!film?.big) line = t === "●" ? line : t.trim();
}, measureText(t) { return { width: t.length * 0.6 * / ([\d.]+)px /.exec(this.font)[1] }; } };
const canvas = () => ({ width: 16, height: 9, getContext() { return Object.assign(Object.create(pen), { canvas: this }); }, getClientRects: () => [1], getBoundingClientRect: () => ({ width: 160, height: 90 }), classList: { contains: () => !!film?.big } });
globalThis.window = globalThis;
Object.defineProperty(globalThis, "navigator", { value: {}, configurable: true });       // 这里只有一个窗口；几个窗口合着取的，浏览器里核（share_errors）
globalThis.document = { visibilityState: "visible", createElement: canvas };
globalThis.EncodedVideoChunk = class { constructor(o) { Object.assign(this, o); } };
globalThis.VideoDecoder = class {
  static isConfigSupported = async () => ({ supported: true });
  constructor(on) { this.on = on; this.state = "configured"; this.fresh = true; }
  configure() {}
  close() { if (this.state === "closed") throw new Error("closed twice"); this.state = "closed"; }
  decode(c) {
    if (this.state === "closed") throw new Error("decode after close");
    if (this.fresh && c.type !== "key") throw new Error("a key frame is required");
    this.fresh = false;
    setTimeout(() => {
      if (this.state === "closed") return;
      if (c.data[0] === 120) { this.state = "closed"; return this.on.error(new Error("Decoding error.")); }
      shown += 1;
      this.on.output({ timestamp: /w/.test(talk) ? -c.timestamp * 7 : c.timestamp, displayWidth: 16, displayHeight: 9, close() {} });
    });
  }
};
if (film) {
  if (!path) delete globalThis.VideoDecoder;           // 不会解 H.264 的浏览器
  for (const [i, s] of (film.hide || []).entries()) setTimeout(() => { document.visibilityState = i ? "visible" : "hidden"; }, s * 1000);
}
globalThis.createImageBitmap = async () => ({ width: 16, height: 9, close() {} });
let held = 0;                                          // 取一张图时，最久的一次占着连接多少秒
const still = async (after, wait) => {                 // 上游和 launcher.py 的约定：有比 after 新的就给最新的一张，没有就等 wait 秒；一张都还没有的，等 1 秒再答 503
  const from = now, at = () => (now - T0) / 1000, seq = () => film.at.filter((t) => t <= at()).length;
  const no = (detail) => ({ ok: false, status: 503, json: async () => ({ detail }) });
  if (at() >= (film.dead ?? Infinity)) return no("gone");
  for (let i = (after && seq() ? wait : 1) * 10; i > 0 && seq() <= after; i--) await new Promise((r) => setTimeout(r, 100));
  held = Math.max(held, (now - from) / 1000);
  if (!seq()) return no("camera did not send a picture yet");
  if (seq() <= after) return { ok: true, status: 204 };
  const got = { "X-Frame-Seq": String(seq()), ...(film.ages && { "X-Frame-Age": (at() - film.at[seq() - 1]).toFixed(1) }) };
  return { ok: true, status: 200, headers: { get: (k) => got[k] ?? null }, blob: async () => ({ size: 9000 }) };
};
const message = (kind, data) => { const m = new Uint8Array(13 + data.length), v = new DataView(m.buffer); v.setUint32(0, data.length); v.setUint8(4, kind); v.setFloat64(5, Date.now()); m.set(data, 13); return m; };
globalThis.fetch = async (url, { signal } = {}) => {
  asked.add(url.replace(/\?.*/, ""));
  if (film) return still(+/after=(\d+)/.exec(url)[1], +(/wait=([\d.]+)/.exec(url) || [, 1.5])[1]);
  if (/\.jpg/.test(url)) { stills += 1; return path && stills <= 3 ? { ok: false, status: 503, json: async () => ({ detail: "why" }) } : { ok: true, status: 204 }; }
  const words = video++ ? "" : talk;
  const first = message(3, []);                     // 页面刚打开时很忙：第一条过了 0.7 秒才轮到处理
  if (/z/.test(talk)) new DataView(first.buffer).setFloat64(5, Date.now() - 700);
  return { ok: true, status: 200, body: new ReadableStream({
    async start(c) {
      signal?.addEventListener("abort", () => { try { c.error(new Error("aborted")); } catch { /* 已经关了 */ } });
      c.enqueue(first);
      c.enqueue(message(0, new Uint8Array([1, 100, 0, 31, 255])));
      for (const w of words.replace(/[zw]/, "")) { c.enqueue(message(w === "k" || w === "K" ? 1 : 2, new Uint8Array([w === "K" ? 120 : w.charCodeAt(0)]))); await new Promise((r) => setTimeout(r, 12)); }
    } }) };
};
(0, eval)(source);
const box = canvas();
window.loftCam("p", { path: path ?? undefined, views: () => [box], info: () => (film?.big ? { name: "P1", lines: film.big } : {}), say: (x) => /No picture/.test(x) && said.push(x) });
(async () => {
  const end = now + (film ? film.until * 1000 : path ? 9000 : 900);
  for (await settle(); ; await settle()) {
    const next = timers.filter((x) => x.at <= end).sort((a, b) => a.at - b.at || a.id - b.id)[0];
    if (!next) break;
    timers = timers.filter((x) => x !== next);
    now = next.at;
    next.f();
  }
  // 写完了再退出：stdout 接的是管道，console.log 之后马上 process.exit() 会把还没写出去的那一截丢掉（机器忙、管道小时就会发生）
  if (bare.length) said.push(`nothing dark behind: ${bare[0]}`);
  process.stdout.write(JSON.stringify(film?.big ? [paper, bare] : [video, stills > 0, shown, said, delays.length >= shown && delays.every((d) => d >= 0.25 && d < 1.5), [...asked], ...(film ? [held, labels] : [])]) + "\n", () => process.exit());
})();
"""


def big_picture(got) -> list:
    """画面上写的字一样也不能少（机名、时间、LIVE、每秒几张、几行高、码率，放大时还有任务那两行），用界面的字体，底下都垫着黑底。"""
    if isinstance(got, str):
        return [f"放大的画面没有画出来：{got}"]
    paper, bare = got
    text = [t for t, _ in paper]
    want = (r"P1  \d{4}-\d\d-\d\d \d\d:\d\d:\d\d", "●", r" LIVE  \d+ fps  9p  \d+ kbit/s", "5 %  3/90  Time left 2 h", r"Nozzle 220 / 220 °C")
    errs = [] if len(text) == len(want) and all(re.fullmatch(w, t) for w, t in zip(want, text)) else [f"放大的画面上写的字，应为 {want}，读到 {text}"]
    errs += [f"画面上的字底下没有垫黑底：{bare[:3]}"] if bare else []
    return errs + ([] if all(f.startswith("Inter,") for _, f in paper) else [f"画面上的字要用界面的字体（Inter），读到 {paper[0][1]}"])


@once
def player_errors(source: str) -> tuple:
    """layer/loft-cam.js：坏包只跳过那一小段，不断线；真的解不了才退回 JPEG。（K = 坏掉的关键帧）"""
    def play(talk):
        r = subprocess.run(["node", "-e", PLAYER_JS], input=json.dumps([source, *(talk.split("/") if isinstance(talk, str) else talk)]), capture_output=True, text=True, timeout=HANG_S)
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout else r.stderr[-300:]

    def labels(what, path, film, kinds):
        """有人靠画面看板上空不空：写着 LIVE 的必须真是刚到的；写停了几秒的，数要对；说不准的不写时间。"""
        got = play(["", path, film])
        if isinstance(got, str) or not got[-1]:
            return f"{what}：没有画出来：{got}"
        runs, wrong = [], []
        for now, lag, kind in got[-1]:
            name = "OLD" if isinstance(kind, int) else kind
            runs += [name] if runs[-1:] != [name] else []
            age = now - max(t for t in film["at"] if t <= now)  # 服务端手上最新的那一张，其实多久了；页面上的最多再晚一轮
            if kind == "LIVE" and not (age < 7 and lag is not None and -0.5 < lag < 7) or name == "OLD" and not (abs(kind - age) < 2.5 and lag is not None and abs(lag - kind) < 1.5) or name not in ("LIVE", "OLD") and lag is not None:
                wrong.append((round(now, 1), lag, kind, f"其实是 {age:.1f} 秒前的"))
        back = [now for now, *_ in got[-1] if now >= film["hide"][1]] if "hide" in film else []
        late = "hide" in film and not (back and back[0] < film["hide"][1] + 0.35)
        bad = [*([f"画面上先后写的应为 {kinds}，读到 {runs}"] if runs != kinds else []), *([f"画面上写得不对的（第几秒、说晚了几秒、写的什么）：{wrong[:3]}"] if wrong else []),
               *([f"页面第 {film['hide'][1]} 秒才又看得见，画面上的字要在 0.35 秒之内改过来（看不见的时候要断开，看得见了重新连）：读到第 {back[0]:.1f} 秒" if back else "页面藏起来又打开之后，画面上的字再也没有改过"] if late else [])]
        if bad:
            return f"{what}：{'；'.join(bad)}"
        if got[-2] > 1.1:
            return f"{what}：取一张图占着连接等了 {got[-2]} 秒：浏览器一共只有 6 条连接，几个窗口都这样等，「停止打印」就排不上了"
        if got[3] and "dead" not in film:
            return f"{what}：摄像头只是还没出图，不能写成取不到画面：{got[3]}"
    old, wait = "OLD", "WAITING FOR A NEW PICTURE"
    films = (("打印机自己的，只有一张很久以前的", None, {"at": [-600], "until": 25}, [wait]),
             ("打印机自己的，先给了一张很久以前的，3 秒后来了新的", None, {"at": [-600, *range(3, 13)], "until": 12}, [wait, "LIVE"]),
             ("打印机自己的，5 秒后不来了：编号从头算、又给了一遍的，还是那一张", None, {"at": [*range(6)], "until": 40}, [wait, "LIVE", old]),
             ("打印机自己的，头一张等了 14 秒", None, {"at": [*range(14, 25)], "until": 24}, [wait, "LIVE"]),
             ("另外装的，头一张等了 14 秒", "second", {"at": [*range(14, 25)], "ages": True, "until": 24}, ["LIVE"]),
             ("另外装的，第一张就是 12 秒前的", "second", {"at": [-12], "ages": True, "until": 20}, [old]),
             ("另外装的，2 秒时来了一张，之后不来了", "second", {"at": [2], "ages": True, "until": 40}, ["LIVE", old]),
             ("另外装的，看了 5 秒去看别的，一分钟后回来，源已经断了", "second", {"at": [*range(6)], "ages": True, "hide": [5.5, 65.4], "dead": 6, "until": 80}, ["LIVE", old]))
    own = "/api/printers/p/camera"
    want = {"kddxddkd": [1, False, 5, [], True],        # 前三帧、坏包、跳过两帧、关键帧起又两帧
            "zkddkd": [1, False, 5, [], True],        # 第一条消息处理晚了：延迟不能算成负的（留了 0.3 秒余量，应当在 0.3 上下）
            "wkddkd": [1, False, 5, [], True],        # 解码器交回来的编号对不上：时间照自己记的算
            "kxddkxddkxdkd": [1, False, 5, [], True],   # 每段都坏一个，中间都有画面：不能算「解不了」
            "KddKddKddkd": [1, True, 0, [], True]}      # 连着三次一帧也没有：退回 JPEG
    want = {talk: [*w, [f"{own}.h264", *([f"{own}.jpg"] if w[1] else [])]] for talk, w in want.items()}
    # 另外装的那个摄像头：浏览器会解 H.264 也只去取它的 JPEG；没有画面时只写页面给的那句话，后面不接原因
    want["/second"] = [0, True, 0, ["No picture"] * 2, True, ["/api/printers/p/second.jpg"]]
    pool = concurrent.futures.ThreadPoolExecutor(len(want) + len(films) + 2)
    big = pool.submit(play, ["", "second", {"at": [*range(1, 10)], "ages": True, "until": 9.5, "big": ["5 %  3/90  Time left 2 h", "Nozzle 220 / 220 °C"]}])
    dated = [pool.submit(labels, *film) for film in films]
    gone = pool.submit(play, ["", None, {"at": [], "dead": 0, "until": 9}])
    got = dict(zip(want, pool.map(play, want)))
    return (*(f"「{talk}」应为 {want[talk]}，读到 {got[talk]}" for talk in want if got[talk] != want[talk]), *filter(None, (job.result() for job in dated)),
            *big_picture(big.result()), *(() if gone.result()[3:4] == [["No picture: gone"] * 2] else (f"打印机自己的那一路取不到画面时，后面要接着写原因：读到 {gone.result()}",)))


SHARE_WINDOW = r"""<!doctype html><canvas id="p1" width="64" height="36"></canvas><canvas id="p2" width="64" height="36"></canvas>
<script>
window.shown = { p1: 0, p2: 0 }; window.heard = []; window.errs = [];
addEventListener("error", (e) => errs.push(e.message));
window.VideoDecoder = class {                          // 有的 Chromium 不带 H.264：解码是假的，别的都是真的
  static isConfigSupported = async () => ({ supported: true });
  constructor(on) { this.on = on; }
  configure() {} close() {}
  decode(c) { setTimeout(() => this.on.output(Object.assign(document.createElement("canvas"), { width: 16, height: 9, timestamp: c.timestamp, displayWidth: 16, displayHeight: 9, close() {} }))); }
};
window.EncodedVideoChunk = class { constructor(o) { Object.assign(this, o); } };
</script>
<script>/*SHARE*/</script><script>/*CAM*/</script>
<script>
for (const id of ["p1", "p2"]) {
  const c = document.getElementById(id), pen = c.getContext("2d"), draw = pen.drawImage;
  pen.drawImage = function (...a) { shown[id] += 1; return draw.apply(this, a); };
  loftCam(id, { views: () => [c], info: () => ({ name: id }), say() {} });
}
const es = new EventSource("/api/events");
es.onmessage = (m) => heard.push(JSON.parse(m.data));
window.press = async () => { const t = performance.now(); try { await fetch("/stop", { method: "POST", signal: AbortSignal.timeout(6000) }); } catch { /* 没发出去 */ } return Math.round(performance.now() - t); };
</script>"""
SHARE_OUTER = r"""<!doctype html><body><script>
const sleep = (ms) => new Promise((r) => setTimeout(r, ms)), live = async () => (await fetch("/live")).json();
const open = () => new Promise((r) => { const f = document.createElement("iframe"); f.src = "/window"; f.onload = () => r(f); document.body.append(f); });
const until = async (true_, ms = 12000) => { for (const end = performance.now() + ms; performance.now() < end; await sleep(50)) if (await true_()) return true; return false; };
const moved = async (frames) => {                      // 每个窗口的两路画面、状态，都在动
  const from = frames.map((f) => ({ ...f.contentWindow.shown, heard: f.contentWindow.heard.length }));
  return until(() => frames.every((f, i) => { const w = f.contentWindow; return w.shown.p1 > from[i].p1 + 2 && w.shown.p2 > from[i].p2 + 2 && w.heard.length > from[i].heard + 1; }));
};
const see = (frames, state) => frames.forEach(({ contentDocument: d }) => { Object.defineProperty(d, "visibilityState", { value: state, configurable: true }); d.dispatchEvent(new Event("visibilitychange")); });
(async () => {
  const got = {}, all = [await open()];
  await moved(all);                                    // 第一个窗口已经在取了，再开两个
  all.push(await open(), await open());
  got.three = await moved(all);
  got.press = await Promise.all(all.map((f) => f.contentWindow.press()));
  await live();                                        // 到这里为止，一样只许有一条；后面换窗口的那一下，旧的那条断得慢一点不算
  all.push(await open());                              // 半路来的：视频的关键帧早就过去了，那份清单也早就发过了
  got.late = await moved(all.slice(3));
  const first = all[3].contentWindow.heard[0];
  got.first = [first?.type, first?.printers?.[0].status.n > 0, first?.printers?.[1].status];
  got.errs = all.flatMap((f) => f.contentWindow.errs);
  all.shift().remove();                                // 正在取的那个窗口关了
  await sleep(300);
  got.next = await moved(all);
  got.after = await until(async () => Object.values(await live()).every((n) => n === 1), 3000);
  see(all, "hidden");
  got.hidden = await until(async () => Object.values(await live()).every((n) => n === 0), 6000);
  see(all, "visible");
  got.back = await moved(all);
  await fetch("/done", { method: "POST", body: JSON.stringify(got) });
})();
</script>"""


@functools.lru_cache(None)
def share_errors(share: str, cam: str) -> tuple:
    """layer/loft-share.js：一个浏览器里开几个窗口，长连接合着只开一份。真的 Chromium、真的连接（浏览器对一个网站最多 6 条），一个框当一个窗口。
    每个窗口有两路画面、一路状态：各开各的话，三个窗口要 9 条，「停止打印」就排不上了。"""
    if not (chrome := find_chrome()):
        return ()  # main 里已经说过了
    over, lock, now, box, twice = threading.Event(), threading.Lock(), collections.Counter(), {}, []
    window = SHARE_WINDOW.replace("/*SHARE*/", share).replace("/*CAM*/", cam)

    class Site(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def say(self, text, kind="text/html; charset=utf-8"):
            body = text.encode()
            self.send_response(200)
            for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def flow(self, kind, parts):
            """一条不断的连接：一份一份地送，对面断了、测完了就停。"""
            with lock:
                now[self.path] += 1
                if now[self.path] > 1 and not box:     # 三个窗口都开着、谁也没关：不用再量了（连接占满以后，页面连量到的数都发不回来）
                    twice.append(self.path)
                    over.set()
            try:
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                for part in parts:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
                    if over.wait(0.1):
                        break
            except OSError:
                pass
            finally:
                with lock:
                    now[self.path] -= 1
                self.close_connection = True

        def do_GET(self):  # noqa: N802
            pack = lambda what, data: struct.pack(">IBd", len(data), what, time.time() * 1000) + data  # noqa: E731
            if self.path == "/live":
                with lock:
                    box.setdefault("counted", True)
                    return self.say(json.dumps(now), "application/json")
            if self.path.endswith(".h264"):  # 关键帧只在开头有一个
                return self.flow("application/octet-stream", itertools.chain([pack(0, bytes([1, 100, 0, 31, 255])), pack(1, b"k")], (pack(2, b"d") for _ in itertools.count())))
            if self.path == "/api/events":
                line = lambda one: f"data: {json.dumps(one)}\n\n".encode()  # noqa: E731
                return self.flow("text/event-stream", itertools.chain([line({"type": "printers", "printers": [{"id": "p1", "status": {"n": 0}}, {"id": "p2", "status": {"n": -1}}], "layout": None})],
                                                                      (line({"type": "status", "id": "p1", "status": {"n": n}}) for n in itertools.count(1))))
            return self.say({"/": SHARE_OUTER, "/window": window}.get(self.path, ""))

        def do_POST(self):  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.say("{}", "application/json")
            if self.path == "/done":
                box.update(json.loads(body))
                over.set()
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site) as server, tempfile.TemporaryDirectory(dir="/tmp", ignore_cleanup_errors=True) as tmp:
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        seen = subprocess.Popen([chrome, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage", "--no-first-run", f"--user-data-dir={tmp}/profile", "--remote-debugging-port=0",
                                 f"http://127.0.0.1:{server.server_port}/"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            over.wait(120)
        finally:
            over.set()
            seen.kill()
            seen.wait()
            server.shutdown()
    if twice:
        return tuple(f"layer/loft-share.js: 三个窗口一起看，{path} 只许开一条连接" for path in twice)
    if "three" not in box:
        return ("layer/loft-share.js: 浏览器两分钟还没量完，像是卡死了，这一次没有结论",)
    want = {"three": "三个窗口的画面和状态都要在动", "late": "后来开的窗口，画面和状态也要马上动起来（先补上关键帧和现状）", "next": "正在取的那个窗口关了，别的窗口要接着动",
            "after": "换了窗口去取，每样还是只有一条连接", "hidden": "窗口都藏起来了，画面和状态的连接都要断开", "back": "又露出来了，要接着动"}
    errs = [text for key, text in want.items() if box.get(key) is not True]
    errs += [f"三个窗口一起看的时候按「停止打印」，请求要马上发得出去：用了 {box['press']} 毫秒"] if max(box["press"]) > 2000 else []
    errs += [f"后来的窗口头一条状态要是一份现状（清单，加上后来变过的）：{box['first']}"] if box["first"] != ["printers", True, {"n": -1}] else []
    return tuple(f"layer/loft-share.js: {e}" for e in errs + box["errs"])


# 「控制」页一张打印机卡片里的几样（class），按先后。宽屏时画面放左边、其余的在右边一行一样：样式里写的行数要跟这里对得上
CARD_PARTS = ["head", "shot", "task", "row", "said", "row", "printer", "fans", "row"]


# 装了 Rinkhals、打印控制程序（Klippy）没就绪时页面上写的话：Moonraker 报的状态、中文、英文。「控制」页和设备页的详情两处要一字不差
#   没见过的状态（launcher.py 写成 other）只说没有准备好，它自己的字一个也不写出来
NOT_READY = (("startup", "上次检查时，打印机里负责打印的程序还在启动。过几分钟再看。", "At the last check, the printing software inside the printer was still starting. Look again in a few minutes."),
             *((state, f"上次检查时，打印机里负责打印的程序{cn}。先看打印机屏幕上有没有报错；过几分钟还这样，请管理员打开这台打印机自己的控制页看原因。",
                f"At the last check, the printing software inside the printer {en}. Look for an error on the printer's screen. If this is still here in a few minutes, "
                "an administrator can open the printer's own control page to see why.")
               for state, cn, en in (("shutdown", "已停止运行", "had stopped"), ("error", "出了错", "had an error"), ("disconnected", "联系不上", "couldn't be reached"),
                                     ("other", "没有准备好", "wasn't ready"), ("odd <b>", "没有准备好", "wasn't ready"))))
LAYERS_IN = {"zh-CN": {"stock": "原厂", "rinkhals": "原厂 + Rinkhals（加装的软件）"}, "en": {"stock": "Factory", "rinkhals": "Factory + Rinkhals (add-on software)"}}
NO_ONE = 'No printers yet. If you put one into .env and it isn\'t here, run "docker compose logs setup" on the computer this site runs on to see what is wrong.'
NO_SIDE = "No picture from this camera. It will reconnect by itself. You can switch back to \"Printer's camera\" for now."


WORDS_IN = r"""
// 中文界面的词表：原样跑 loft-zh.js、loft-words.js，在这里只借它答「这一句中文怎么说」。它在真的页面上怎么换，check_words.py 用浏览器核
const wordsOf = (scripts, lang, page) => {
  const g = { navigator: { language: lang }, localStorage: { getItem: () => null }, MutationObserver: class { observe() {} disconnect() {} takeRecords() { return []; } }, alert() {}, confirm() {}, prompt() {},
    document: { documentElement: { lang: "en", matches: () => false }, currentScript: { dataset: { for: page } }, readyState: "complete", addEventListener() {}, querySelectorAll: () => [] } };
  g.window = g;
  for (const text of scripts) require("vm").runInNewContext(text, g);
  return g.loftWords;
};
"""
PAGES_JS = WORDS_IN + r"""
// 在 node 里原样跑 loft-pages.js：页面元素、网络、时钟都是假的（时钟跳着走，几十秒的事一瞬间跑完）
const vm = require("vm"), [files, runs] = JSON.parse(require("fs").readFileSync(0, "utf8"));
for (const [name, text] of Object.entries(files)) new vm.Script(/wide/.test(name) ? `(async () => {${text}\n})` : text, { filename: name });   // 语法
class El {
  constructor(tag) { Object.assign(this, { tag, kids: [], className: "", style: { setProperty(k, v) { this[k] = v; } }, dataset: {}, attrs: {}, own: "", disabled: false, hidden: false, value: "", clientHeight: 99, clientWidth: 99, scrollHeight: 9 });
    const marks = this.marks = new Set(), past = this.past = new Set();      // past：什么时候加上过，拿掉了也还在。用 classList 加的名字另记，不动 className（下面按 className 找元素）
    this.classList = { toggle: (c, on) => { if (on ?? !marks.has(c)) { marks.add(c); past.add(c); } else { marks.delete(c); this.className = this.className.split(" ").filter((x) => x !== c).join(" "); } }, contains: (c) => marks.has(c) || this.className.split(" ").includes(c) }; }
  append(...k) { this.moved = (this.moved || 0) + 1; for (const e of k) { if (e instanceof El) { if (e.up?.kids.includes(e)) e.remove(); e.up = this; } this.kids.push(e); } }    // 已经挂在别处的，和浏览器里一样是挪过来
  replaceChildren(...k) { this.kids = []; this.own = ""; this.append(...k); }
  remove() { if (this.up) this.up.kids = this.up.kids.filter((k) => k !== this); this.focused = false; }     // 挪走的元素丢了键盘焦点，也和浏览器里一样
  focus() { this.focused = true; }
  get nextElementSibling() { const k = this.up?.kids || []; return k.slice(k.indexOf(this) + 1).find((e) => e instanceof El) ?? null; }
  setAttribute(k, v) { this.attrs[k] = v; }
  getClientRects() { return [1]; }
  reportValidity() { return true; }
  showModal() { this.open = true; } close() { this.open = false; }
  blur() {} addEventListener() {} scrollIntoView() {}
  get textContent() { return this.own + this.kids.map((k) => (k instanceof El ? k.textContent : k)).join(" "); }
  set textContent(v) { this.own = String(v); this.kids = []; }
  prepend() {} querySelector() { return this; } querySelectorAll() { return []; }
  getAttribute(k) { return this.attrs[k] ?? null; }
  after(e) { if (this.up?.kids.includes(this)) { e.up = this.up; this.up.kids.splice(this.up.kids.indexOf(this) + 1, 0, e); } }
  before(...k) {                                       // 没挂在页面上的元素：什么也不做
    if (!this.up?.kids.includes(this)) return;
    for (const e of k) { e.remove(); e.up = this.up; }
    this.up.kids.splice(this.up.kids.indexOf(this), 0, ...k);
  }
  closest(tag) { for (let e = this; e; e = e.up) if (e.tag === tag) return e; return this; }
  getContext() { return { clearRect: (...a) => { this.wiped = a.join(); } }; }                              // 擦掉了哪一块
  get firstChild() { return this.kids[0]; }
  get children() { return this.kids; }
}
const inside = (e) => e.kids.flatMap((k) => (k instanceof El ? [k, ...inside(k)] : []));
const shut = (e) => !!e && ((e.tag === "dialog" && !e.open) || shut(e.up));  // 在没打开的对话框里
const gone = (e) => !!e && (e.hidden || gone(e.up));  // 自己或外面哪一层收起来了
const sees = (badge) => {                             // 「打印」页上一台的状态，人看到的是哪一个：照 print-wide.css 的那三条（sample_errors 在浏览器里核它们）
  const mine = badge.nextElementSibling, ours = mine?.dataset.loftLeft && !mine.hidden && "loftIdle" in badge.dataset && !badge.hidden;
  return (ours ? mine : badge).textContent.trim();
};
const body2 = (all) => all.filter((e) => e.className === "list").at(-1).kids;   // 「打印」页的文件清单
function words(source) {                             // 词表：每个词中英各一句、都不空，英文那句里没有汉字和中文标点，花括号里要填的名字两边一样；脚本里用到的词都在表里
  const table = new Function(`return ${/const WORDS = (\{[\s\S]*?\n  \});/.exec(source)[1]}`)(), holes = (s) => [...s.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort().join();
  const bad = Object.entries(table).filter(([, w]) => !(Array.isArray(w) && w.length === 2 && w.every((s) => typeof s === "string" && s.trim()) && !/[\u2e80-\u9fff\uff00-\uffef]/.test(w[1]) && holes(w[0]) === holes(w[1]))).map(([k]) => k);
  const dark = new Function(`return ${/const DARK = (\{[\s\S]*?\n  \});/.exec(source)[1]}`)();      // 摄像头为什么没有画面：和别的几页（loft-zh.js）说得一字不差
  const other = ["floor", "print"].flatMap((page) => { const words = wordsOf([files["loft-zh.js"], files["loft-words.js"]], "zh-CN", page); return Object.keys(dark).filter((k) => words.say(k) !== dark[k]).map((k) => `${page}: ${k}`); });
  return [bad, [...new Set([...source.matchAll(/\bt\("(\w+)"/g)].map((m) => m[1]))].filter((k) => !table[k]), Object.keys(table).length > 80, other, Object.keys(dark).length];
}
async function run({ page, wall, steps, data, lang = "en", framed = false }) {
  if (page === "words") return words(files["loft-pages.js"]);
  let now = 1.8e12, ready, timers = [], n = 0;
  const all = [], posts = [], shapes = [], out = [], told = [], asked = [], cams = [], reads = [], peeks = [], dialogs = [];
  const cards = () => all.find((x) => x.className === "printers").kids.filter((c) => c.className === "card printer");      // 头一个是「还没有打印机」那句话，不是卡片
  let kept = null;
  const make = (tag) => { const e = new El(tag); all.push(e); return e; };
  const later = (f, ms = 0, again = 0) => { timers.push({ at: now + ms, f, again, id: ++n }); return n; };
  const body = make("body");
  body.dataset.page = page;
  class Clock extends Date { constructor(...a) { super(...(a.length ? a : [now])); } static now() { return now; } }
  const hang = (signal) => new Promise((_, no) => signal?.stops.push(() => no(new Error("timeout"))));
  const g = { console, URLSearchParams, encodeURIComponent, Date: Clock, JSON, confirm: (q) => { asked.push(q); return data.yes !== false; }, addEventListener() {}, scrollTo() {}, localStorage: { getItem: (k) => data.stored?.[k] ?? "", ...(page === "print" && { setItem: (k, v) => { (data.stored ??= {})[k] = v; } }) },
    navigator: { language: lang }, location: { search: wall ? "?wall=1" : "", hash: "" }, parent: wall ? { postMessage: (m) => told.push([m.loft, now - 1.8e12]) } : null,
    setTimeout: later, setInterval: (f, ms) => later(f, ms, ms), clearInterval: (id) => { timers = timers.filter((x) => x.id !== id); },
    AbortSignal: { timeout(ms) { const s = { stops: [] }; later(() => s.stops.forEach((f) => f()), ms); return s; } },
    innerHeight: 900, getComputedStyle: () => ({ overflow: "hidden", getPropertyValue: () => "" }), ResizeObserver: class { observe() {} }, loftCam: (_id, o) => { cams.push(o); later(() => o.say(data.dim || (o.path && data.dead) ? o.words.none : ""), 500); }, loftShape: (_c, shape) => shapes.push(shape.size[0]),
    document: { visibilityState: "visible", body, documentElement: make("html"), createElement: make, get activeElement() { return all.find((e) => e.focused) ?? null; }, addEventListener: (_n, f) => { ready = f; }, fonts: { addEventListener() {}, load: async () => [] } },
    fetch: async (url, how = {}) => {
      if (how.method === "POST") posts.push([url, JSON.parse(how.body || "null")]);
      if (how.method === "DELETE") posts.push([how.method, url]);
      if (/console/.test(url)) reads.push(url);
      if (/panel$/.test(url) && !how.method) peeks.push(url.split("/")[3]);
      const key = Object.keys(data).filter((k) => url.startsWith(k)).sort((a, b) => b.length - a.length)[0], it = data[how.method || key];
      if (it === "hang") return hang(how.signal);
      if (it?.slow) await new Promise((r) => later(r, it.slow));
      const [status, reply] = it?.status ? [it.status, it.body] : [200, it];
      return { ok: status < 400, status, headers: { get: () => "application/json" }, json: async () => structuredClone(reply) };
    } };
  g.window = g; g.top = framed ? { document: g.document } : g; g.parent ||= g;   // framed：嵌在标签栏的框里
  if (page === "print") g.loftWords = wordsOf([files["loft-zh.js"], files["loft-words.js"]], lang, "print");
  const page2 = make("iframe");                       // 「切片」页的那个框
  const fixed = {}, part = (id, tag, ...kids) => { const e = make(tag); e.id = id; e.append(...kids); return (fixed[id] = e); };
  if (page === "print") {                              // 上游「打印」页里要搬的那几个：顶栏，和放着记录、统计两个入口的那张卡片
    part("top", "header", part("title", "h1"), part("device", "select"), part("s-open", "button"));
    part("rest", "main", part("links", "section", part("h-open", "button"), part("st-open", "button")));
    part("dialog", "section", part("pd-bed", "input"), part("pd-start", "button"), part("pd-status", "p"));   // 开打的对话框
    for (const id of ["drop", "slot-choice", "slice"]) part(`step-${id}`, "section", part(id, "div"));          // 「快速切片」的三步
    // 选打印机的卡片，和现在看的那一台的状态。cards：[编号, 上游写状态用的类, 上游写的字, 下面那一行（打完了写的是文件名）]，次序是上游自己的
    part("overview", "section", ...(data.cards || []).map(([id, cls, text, info = ""]) => {
      const card = make("button"), badge = make("span"), under = make("span");
      Object.assign(badge, { className: `badge ${cls}`, own: text });
      under.own = info;
      card.dataset.id = id;
      card.querySelector = (what) => ({ ".badge": data.strange ? null : badge, ".p-info": under })[what] ?? null;
      card.append(badge);
      return card;
    }));
    for (const [id, tag] of [["p-file", "dd"], ["history", "ul"], ["history-status", "p"], ["announce", "p"]]) part(id, tag);
    part("printer-card", "section", part("p-state", "span")).dataset.for = data.cards?.at(-1)[0] || "";
    Object.assign(fixed["p-state"], { className: `badge ${data.cards?.at(-1)[1]}`, own: data.cards?.at(-1)[2] || "" });
  }
  const watched = [];                                  // 谁盯着哪个元素；「打印」页上由下面的 press 去叫
  class Watcher { constructor(f) { this.f = f; } observe(e, how) { watched.push([e, this.f, how]); } }
  const rouse = (e) => watched.filter(([x, , how]) => x === e && how.childList).forEach(([, f]) => f());      // e 里面的东西换过了，叫醒盯着它的
  // 「History」：写法照抄上游的 i18n.js（parse、fmtDateTime、fmtShortDateTime）和 app.js（usageRow、historyLoad）。时刻是照服务端给的字写的，没有换时区
  const TS = /^(\d{4})-(\d\d)-(\d\d)(?: (\d\d):(\d\d))?/, parse = (s) => { const m = TS.exec(s || ""); return m ? { m, d: new Date(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0)) } : null; };
  const upstreamSays = (s, how) => { const x = parse(s); return !x || !x.m[4] ? s : x.d.toLocaleString("en", how).replace(/\s(?=[AP]M$)/, "\u202f"); };      // 浏览器写的是窄空格，有的 node 不是
  const longTime = (s) => upstreamSays(s, { dateStyle: "medium", timeStyle: "short" }), shortTime = (s) => upstreamSays(s, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  const historyDraw = (list) => {
    fixed.history.replaceChildren(...list.map((j) => {
      const li = make("li"), strong = make("strong"), meta = make("span");
      li.dataset.id = j.job || j.bookings[0].id;
      strong.textContent = j.kind === "print" ? j.model.replace(/\.gcode$/i, "") : j.model;
      meta.textContent = j.kind === "print" ? " · not from the app" : ` ${j.time ? longTime(j.time) : "no date"} · 0.20mm Standard · PLA · 1h 0m`;
      const rows = (j.bookings || []).map((b) => {
        const row = make("div"), said = make("span"), pick = b.open ? make("div") : null;
        row.dataset.booking = b.id;
        said.textContent = `Printed ${shortTime(b.time || "")} · 55 g · Left Kobra S1`;
        pick?.setAttribute("aria-label", `Assign consumption of ${shortTime(b.time)}`);
        row.querySelector = (what) => ({ span: said, ".assign[aria-label]": pick })[what] ?? null;
        row.append(said, ...(pick ? [pick] : []));
        return row;
      });
      li.querySelector = (what) => ({ strong, "strong + .muted": meta })[what] ?? null;
      li.querySelectorAll = (what) => (what === ".usage[data-booking]" ? rows : []);
      li.append(strong, meta, ...rows);
      return li;
    }));
    rouse(fixed.history);
  };
  Object.assign(g.document, { getElementById: (id) => fixed[id] || make("section"), querySelector: () => page2 });
  Object.assign(g, { Event: class { constructor(type) { this.type = type; } }, MutationObserver: page === "print" ? Watcher : g.ResizeObserver, alert: (text) => told.push(text), pfShell: { open: (key) => told.push(key) }, loftSlicer: (...a) => told.push(a), loftPrint: { printDialog: (j) => { told.push(j.job); dialogs.push([j.job, j.model]); }, historyLoad() {},
    printers: () => [{ id: "p1", name: "Left Kobra S1" }, { id: "p2", name: "Right Kobra S1" }], printerSwitch: async (id) => { await null; told.push(id); }, states: () => data.states || {},
    api: async (url, how) => { const r = await g.fetch(url, how); if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); } } });
  if (page === "print") { vm.runInNewContext(`(async () => {${files["print-wide.js"]}\n})()`, g); ready = () => {}; } else vm.runInNewContext(files["loft-pages.js"], g);
  const settle = () => new Promise((r) => setImmediate(() => setImmediate(r)));
  const wait = async (ms) => {
    const end = now + ms;
    for (await settle(); ; await settle()) {
      const next = timers.sort((a, b) => a.at - b.at)[0];
      if (!next || next.at > end) break;
      timers.shift();
      now = Math.max(now, next.at);
      if (next.again) timers.push({ ...next, at: now + next.again });
      next.f();
    }
    now = end;
  };
  ready();
  for (const [what, arg, more] of steps) {
    if (what === "wait") await wait(arg);
    if (what === "set") Object.assign(data, arg);
    if (what === "type") { const e = all.find((x) => x.attrs["aria-label"] === arg); e.value = more; }
    if (what === "click") {                            // 某一行里的某个按钮
      const e = all.find((x) => x.tag === "button" && x.textContent === more && (!arg || (["steps", "buttons"].includes(x.up.className) ? x.up.up : x.up).textContent.startsWith(arg)));
      if (e.disabled || e.hidden) out.push("disabled"); else { e.onclick(); await settle(); }
    }
    if (what === "press") {                            // 开打：勾上床面，按 Start print。写 pd-status 的先后照上游 app.js 的 pd-start.onclick；arg 是一句句写出来的话，每句之后记下 [还勾着吗，按钮能按吗]
      const [bed, go, status] = ["pd-bed", "pd-start", "pd-status"].map((id) => fixed[id]), seen = [], check = () => { go.disabled = !bed.checked; };
      bed.dispatchEvent = (e) => { if (e.type === "change") check(); };   // 上游：$('pd-bed').onchange = pdCheck
      for (const text of [null, ...arg]) {
        if (!seen.length || more) { bed.checked = true; check(); }        // more：等的时候人又勾上了
        if (text !== null) {
          if (text.startsWith("Uploading")) go.disabled = true;
          status.textContent = text;
          if (text.startsWith("Error")) check();
          watched.filter(([e, , how]) => e === status && how.childList).forEach(([, f]) => f());  // 浏览器里要等上游那几行走完才叫
        }
        seen.push([bed.checked, !go.disabled]);
      }
      out.push(seen);
    }
    if (what === "slide") { const e = all.find((x) => x.attrs["aria-label"] === arg); e.value = more; e.onchange(); await settle(); }
    if (what === "min") out.push(all.find((x) => x.attrs["aria-label"] === arg).min);
    if (what === "sees") out.push(all.some((x) => x.tag === "button" && x.textContent === arg && !x.hidden));
    if (what === "pill") out.push(all.find((x) => x.className === "pill").textContent);
    if (what === "able") out.push(all.filter((x) => ["button", "input"].includes(x.tag) && !x.disabled && !x.hidden && !shut(x)).map((x) => x.textContent || x.attrs["aria-label"]).join(" "));
    // 「控制」页一张卡片一台：每台写着什么状态、哪几个能点；按某一台的某个按钮；卡片的次序，和上次问过以后有没有换过、挪过；问过谁「现在能调什么」
    if (what === "each") out.push(cards().map((c) => `${c.id} ${inside(c).find((x) => x.className === "pill").textContent}: ${inside(c).filter((x) => x.tag === "button" && x.up.className === "row" && !x.disabled && !x.hidden).slice(0, 3).map((x) => x.textContent).join(", ")}`));
    if (what === "at") { const e = inside(cards().find((c) => c.id === arg)).find((x) => x.tag === "button" && x.textContent === more); if (e.disabled || e.hidden) out.push("disabled"); else { e.onclick(); await settle(); } }
    if (what === "placed") { const m = all.find((x) => x.className === "printers"), now = cards(); out.push([now.map((c) => c.id).join(), ...(kept ? [now.length === kept.length && now.every((c, i) => c === kept[i]), m.moved > 0] : [])]); kept = now; m.moved = 0; }
    if (what === "peeks") out.push(peeks.splice(0).join(""));
    if (what === "field") out.push(all.find((x) => x.attrs["aria-label"] === arg).value);
    if (what === "said") out.push(all.find((x) => x.className.startsWith("said")).textContent);
    if (what === "empty") out.push([all.filter((x) => x.tag === "button" && !x.textContent && !gone(x)).map((x) => x.className),   // 看得见、却没有字的按钮；只有名字、后面什么也没有的一行
      all.filter((x) => x.className === "row" && x.kids.length < 2 && !gone(x)).length]);
    if (what === "points") out.push([[...new Set(all.filter((x) => x !== fixed.announce).map((x) => / the (\S+) tab\b|「([^」]+)」页/.exec(x.own)?.slice(1).find(Boolean)).filter(Boolean))].join(), fixed.announce.textContent]);      // 几句话里写着「去哪个页签」：各写成什么；和读屏软件听到的那句
    if (what === "labels") out.push(inside(all.find((x) => x.className === (arg || "facts"))).filter((x) => x.tag === "dt").map((x) => x.textContent));   // 总览卡片上一排数的名字
    if (what === "text") out.push((all.find((x) => x.className === "card list" && x.textContent.startsWith(arg)) || body).textContent.replace(/\s+/g, " "));
    if (what === "about") out.push(all.find((x) => x.className === "card printer").kids[0].kids.filter((e) => e.className.startsWith("muted")).slice(-2).map((e) => [e.className, gone(e) ? null : e.textContent]));     // 「控制」页标题那一行里的两样：固件、没就绪的那句话
    if (what === "ownlink") out.push(all.filter((x) => x.tag === "a" && !gone(x) && x.up?.kids.includes(x)).map((x) => [x.textContent, x.href, x.target, x.rel, x.up.textContent.replace(x.textContent, "").trim()]));
    if (what === "reads") out.push(reads.splice(0));
    // 每一路摄像头：是哪一路、现在画在几处看得见的地方、画面上的名字、说明各写着什么
    if (what === "cams") out.push(cams.map((o) => [o.path ?? null, o.views().filter((c) => c && !gone(c) && !shut(c)).length, o.info().name, o.views().filter(Boolean).map((c) => c.up.kids[c.up.kids.indexOf(c) + 1].textContent).join("/")]));
    if (what === "why") { const w = cams[0].words, why = w.why(arg); out.push(why ? w.because.replace("{why}", why) : w.none); }      // 照 loft-cam.js 的 dark 拼
    if (what === "nobody") { const e = all.find((x) => x.tag === "p" && x.className === "card"); out.push(gone(e) ? null : e.textContent); }      // 「还没有打印机」那一块
    if (what === "switch") out.push(all.filter((x) => x.up?.className === "views" && !gone(x) && !shut(x)).map((x) => [x.textContent, x.attrs["aria-pressed"] ?? null]));
    if (what === "dialogs") out.push(all.filter((x) => x.tag === "dialog" && x.up?.kids.includes(x)).map((x) => [!!x.open, x.textContent.replace(/\s+/g, " ").trim()]));
    if (what === "photo") { const d = all.find((x) => x.tag === "dialog"); out.push([!!d.open, inside(d).filter((x) => x.tag === "img").map((x) => x.src), d.textContent.replace(/\s+/g, " ")]); }
    if (what === "task") { const d = all.find((x) => x.className === "task"); out.push([d.textContent.replace(/\s+/g, " ").trim(), inside(d).find((x) => x.tag === "i").style.width]); }
    if (what === "posts") out.push(posts.splice(0));
    if (what === "shapes") out.push(shapes.at(-1) ?? null);
    if (what === "told") out.push(told.splice(0));
    if (what === "asked") out.push(asked.splice(0));
    if (what === "started") out.push(dialogs.splice(0));      // 打开了哪几个文件的开打对话框：[编号，交给它的名字]
    if (what === "wiped") { const c = all.find((x) => x.tag === "canvas" && x.up?.className === "loft-shot"); out.push(c.wiped ? c.wiped === [0, 0, c.width, c.height].join() : null); c.wiped = null; }      // 上次问过以后，摄像头那块画布擦过没有：null 没擦，true 整块擦了
    if (what === "rows") out.push(body2(all).map((li) => li.textContent.replace(/\s+/g, " ")));
    if (what === "frame") out.push(page2.src);
    if (what === "classes") out.push([...g.document.documentElement.marks].sort());
    if (what === "ever") out.push(g.document.documentElement.past.has(arg));      // 从打开到现在，有过这个名字没有
    if (what === "tone") out.push(all.find((x) => x.className === "card printer").style["--tone"] ?? null);
    if (what === "card") out.push(all.find((x) => x.className === "card printer").kids.map((k) => k.className));
    if (what === "stats") out.push(inside(all.find((x) => x.className === "top")).filter((x) => x.className === "stat").map((x) => [x.textContent.replace(/\s+/g, " "), x.style["--tone"] ?? null]));      // 顶上那一行的几个数，和各自的颜色
    if (what === "due") out.push(all.filter((x) => x.className === "pickup").map((x) => [x.up?.className, gone(x) ? null : x.textContent]));      // 「请移走完成品 / 已取走」那一条：在哪个框里，写着什么
    if (what === "blank") { const e = all.find((x) => x.className === "part"); out.push([gone(e), gone(e.kids[0]), gone(e.kids[1]) ? null : e.kids[1].textContent]); }     // 模型图那一格：[收起来了吗，图收起来了吗，写的什么]
    if (what === "facts") { const e = inside(all.find((x) => x.className === "facts")); out.push(Object.fromEntries(e.filter((x) => x.tag === "dt" && !gone(x)).map((x) => [x.textContent, x.nextElementSibling.textContent.replace(/\s+/g, " ").trim()]))); }
    if (what === "full") out.push([...new Set(all.filter((x) => x.title && !gone(x) && x.textContent.includes(arg)).map((x) => `${x.textContent} | ${x.title}`))]);      // 停上去看到的全名
    if (what === "resting") out.push(all.find((x) => x.className.startsWith("bar")).classList.contains("rest"));
    if (what === "columns") out.push(inside(all.find((x) => x.className === "loft-col loft-col-quick")).map((x) => x.id).filter((id) => ["drop", "slot-choice", "slice"].includes(id)));
    if (what === "badges") out.push([...fixed.overview.kids.map((c) => [c.dataset.id, sees(c.kids[0])]), sees(fixed["p-state"])]);      // 「打印」页上每一台显示的状态，最后一个是下面大的那一块
    if (what === "upstream") {                         // 上游每两秒重写一次状态：arg 哪一台，more [类, 字]；盯着 class 的会被叫醒
      for (const e of [fixed.overview.kids.find((c) => c.dataset.id === arg).kids[0], ...(fixed["printer-card"].dataset.for === arg ? [fixed["p-state"]] : [])]) {
        Object.assign(e, { className: `badge ${more[0]}`, own: more[1] });
        watched.filter(([x, , how]) => x === e && how.attributeFilter?.includes("class")).forEach(([, f]) => f());
      }
    }
    if (what === "look") { fixed["printer-card"].dataset.for = arg; watched.filter(([x]) => x === fixed["printer-card"]).forEach(([, f]) => f()); await settle(); }      // 换一台看
    if (what === "order") out.push(fixed.overview.kids.map((c) => c.dataset.id));
    if (what === "moved") { out.push(fixed.overview.moved > 0); fixed.overview.moved = 0; }     // 上次问过以后，有没有人动过那几张卡片（没事就不能动：真的浏览器里一动，盯着它的就又被叫醒一次）
    if (what === "redraw") {                           // 打印机的清单变了：上游把几张卡片整个重画，盯着的会被叫醒
      fixed.overview.kids = fixed.overview.kids.map((old) => { const card = make("button"), badge = make("span"); Object.assign(badge, { className: old.kids[0].className, own: old.kids[0].own }); card.dataset.id = old.dataset.id; card.querySelector = (what) => (what === ".badge" ? badge : null); card.append(badge); return card; });
      rouse(fixed.overview);
    }
    if (what === "history") historyDraw(arg);         // 上游把记录整个画一遍
    if (what === "assigned") { fixed["history-status"].textContent = `Consumption of ${shortTime(arg)} assigned to Slot 1.`; rouse(fixed["history-status"]); out.push(fixed["history-status"].textContent); }      // 一笔用料归好了，上游回的那句话
    if (what === "past") out.push(fixed.history.kids.map((li) => [li.kids[0].textContent, li.kids[0].title || "", li.kids[1].textContent, ...li.kids.slice(2).flatMap((row) => row.kids.map((e) => e.attrs["aria-label"] ?? e.textContent))]));
    if (what === "file") { const [e, box] = more === "card" ? [fixed.overview.kids[0].querySelector(".p-info"), fixed.overview] : [fixed["p-file"], fixed["p-file"]]; e.textContent = arg; rouse(box); }      // 上游每两秒把文件名写一遍：大的那一块，或者一张卡片上
    if (what === "eye") { const shot = all.find((x) => x.className === "loft-shot"); out.push(gone(shot) ? null : shot.kids[1].textContent); }      // 摄像头那一块：收起来了是 null，不然是画面下面的说明
    if (what === "small") out.push(inside(all.find((x) => x.className === "numbers")).filter((x) => x.tag === "dd").map((x) => inside(x).map((e) => e.textContent).join("|")));      // 大的那几个数里，写小一号的是哪些字
    if (what === "files") out.push([fixed["p-file"], fixed.overview.kids[0].querySelector(".p-info")].map((e) => [e.textContent, e.title || ""]));
    if (what === "stored") out.push(data.stored?.[arg] ?? null);
    if (what === "hide") g.document.visibilityState = arg ? "hidden" : "visible";
    if (what === "focus") fixed.overview.kids.find((c) => c.dataset.id === arg).focus();
    if (what === "focused") out.push(g.document.activeElement?.dataset.id ?? null);
    if (what === "blue") out.push(all.filter((x) => x.tag === "button" && /^Print( again)? …$/.test(x.textContent) && x.up?.up?.up).map((x) => [x.textContent, x.classList.contains("primary"), !x.disabled]));
    if (what === "sent") out.push(inside(all.filter((x) => x.className === "list").at(-1)).filter((x) => /Sent /.test(x.textContent) && x.className === "muted").map((x) => x.textContent));
    if (what === "top") out.push([fixed.top.kids.map((k) => k.id), fixed.rest.kids.map((k) => k.id)]);
  }
  return out;
}
Promise.all(runs.map((r) => run(r).catch((e) => [String(e.stack).slice(0, 300)]))).then((r) => process.stdout.write(JSON.stringify(r) + "\n", () => process.exit()));  // 写完了再退出，理由见 PLAYER_JS
"""


@once
def page_errors(*sources: str) -> tuple:
    """「总览」「控制」两页在浏览器里做的事：按钮什么时候能点、点了发什么、话怎么说；几份脚本的语法。"""
    status = {"connection": "online", "state": "printing", "busy_with": None, "fans": [{"key": "part", "percent": 50}], "errors": [], "filament": [],
              "temps": [{"key": "nozzle", "current": 220, "target": 220}, {"key": "bed", "current": 60, "target": 60}],
              "job": {"name": "a.gcode", "file_name": "a.gcode", "progress_pct": 5, "layer": 3, "total_layers": 90, "remaining_s": 7200, "elapsed_s": 600}}
    panel = {"light": True, "speed": 2, "speeds": {"1": "Silent", "2": "Standard", "3": "Sport"}, "blocked": None, "calibrating": False, "fans": [{"key": "part", "percent": 50}],
             "heaters": [{"key": "nozzle", "min": 170, "max": 300, "current": 220, "target": 220}, {"key": "bed", "min": 0, "max": 110, "current": 60, "target": 60}]}
    one = lambda **kw: [{"id": "p", "name": "P1", "host": "h", "status": {**status, **kw}}]  # noqa: E731
    left = lambda result, **kw: [{**p, "plate": {"job": "cup", "result": result, "since": 1}} for p in one(**kw)]  # noqa: E731  板上还留着上一个任务的零件
    want = lambda bed, **kw: {**panel, "heaters": [{**h, "target": t} for h, t in zip(panel["heaters"], (None if bed is None else 220, bed))], **kw}  # noqa: E731
    base = {"/api/printers": one(), "/api/printers/p/panel": panel, "POST": {"message": "Done."}}
    off, wait, able, taken = {"connection": "offline", "state": "unknown"}, ["wait", 3500], ["able"], ["sees", "Done, it's clear"]
    idle, nothing = one(state="idle", job=None), "Time left — Finishes — Elapsed — Layer — Filament —"
    rest = one(state="idle", job=dict.fromkeys(status["job"]), temps=[], fans=[])  # 闲着的，上游的 job 也在，里面都是空的
    leveling = one(state="preparing", job={**status["job"], "sub_state": "leveling"})  # 任务开头在调平：上游说成「准备中」
    off_hint, wait_hint = "Offline: check that the printer is on and still in LAN mode. This page recovers by itself.", "Waiting for the printer's status…"
    idle_hint = "For now you can only switch the light, set the fans or turn the heating off."
    facts = lambda used: ["Nozzle", "Bed", "Speed", "Light", used, "Part / aux fan", "Filament", "Part size", "Jobs so far", "Success rate"]  # noqa: E731  总览卡片下面那一排参数的名字：几张卡一格对一格，没有数的也占着位置；长的几样排在前两列，耗材占两格
    past = {"id": 1, "printer_id": "p", "printer_name": "P1", "job": "a.gcode", "file_name": "a.gcode", "result": "finished", "print_seconds": 60, "ended_at": "2026-01-02T03:04:00+00:00"}
    ctl = lambda steps, **data: {"page": "control", "steps": [["wait", 100], *steps], "data": {**base, **{k.replace("_", "/"): v for k, v in data.items()}}}  # noqa: E731
    everything = "Pause Stop print Light: On Silent Standard Sport Nozzle °C −5 +5 Set Bed °C −5 +5 Set Part fan"
    pair, four = [one()[0], {**one(job={**status["job"], "name": "b.gcode"})[0], "id": "q", "name": "Q1"}], "Pause, Stop print, Light: On"      # 两台
    both = {"_api_printers": pair, "_api_printers_q_panel": panel}
    zh_ctl = lambda steps, **data: {**ctl(steps, **data), "lang": "zh-CN"}  # noqa: E731
    states = [{}, {"state": "preparing"}, *({"state": "preparing", "job": {**status["job"], "sub_state": k}} for k in ("leveling", "z_offset_calibrating", "frequency_sweeping")), *({"state": k} for k in ("paused", "idle", "finished", "cancelled", "failed", "error", "unknown")), {"state": "idle", "busy_with": "Calibrating / busy"}, off]
    send = lambda body: [["/api/printers/p/panel", body]]  # noqa: E731

    def job(n, printed, name="a.gcode"):
        return {"kind": "job", "job": n, "model": name, "printed": printed, "values": {"print_time": "1h 0m"}, "filaments": [{"type": "PLA", "grams": 5, "index": 0, "color": "#fff"}]}
    shape = lambda size: {"size": [size, 1, 1], "layers": [1]}  # noqa: E731
    view = lambda steps, wall=False, **data: {"page": "overview", "wall": wall, "steps": steps, "data": {  # noqa: E731
        **base, "/api/history": [], "/api/history/summary": {"printers": []}, "/print/api/history": [job("new", []), job("old", [1]), job("b", [], "b.gcode"), job("c", [1], "c.gcode")],
        "/print/api/jobs/new": shape(7), "/print/api/jobs/old": shape(9), **data}}
    then = time.strftime("%m-%d %H:%M", time.localtime(1767323040))  # 2026-01-02 03:04 UTC
    known = lambda host="h", **kw: [{**one(firmware="2.7.2.7")[0], "host": host, **kw}]  # noqa: E731  固件号、固件是哪一种、另外装的摄像头
    console = ["/api/printers/p/console"]
    mainsail = lambda url: [["This printer's own control page (Mainsail, new tab)", url, "_blank", "noopener noreferrer", "It only opens from the network the printer is on, and this site doesn't record what is done there."]]  # noqa: E731
    runs = [
        ("打印中：都能点；+5 是在现在的目标上加", ctl([able, ["click", "Bed", "+5"], ["posts"], ["said"], ["click", "Speed", "Sport"], ["posts"]]),
         [everything, send({"action": "temp", "heater": "bed", "target": 65}), "The printer confirmed: Bed 65 °C", send({"action": "speed", "level": 3})]),
        ("打印机没回应：只能说已发送", ctl([["set", {"POST": {"message": "Sent. The printer didn't answer; watch its status."}}], ["click", "Speed", "Silent"], ["said"]]),
         ["Sent: Speed Silent. Watch the printer's status."]),
        ("服务端拒绝、网站坏了、一直不回：三种话不能混", ctl([["set", {"POST": {"status": 409, "body": {"detail": "no"}}}], ["click", "", "Pause"], ["said"], ["set", {"POST": {"status": 502, "body": {}}}],
         ["click", "", "Pause"], ["said"], ["set", {"POST": "hang"}], ["click", "", "Pause"], able, ["wait", 41000], ["said"], able]),
         ["Not done: no", "Not sure it arrived: Pause (HTTP 502). Check the printer's status before you try again.", "",
          "Not sure it arrived: Pause (can't reach the site; your sign-in may have expired, try reloading). Check the printer's status before you try again.", everything]),
        ("刚重连上、目标未知：不许调温度，也不显示成 0", ctl([able, ["field", "Bed °C"], ["click", "Bed", "+5"], ["posts"]], **{"_api_printers_p_panel": want(None)}),
         ["Pause Stop print Light: On Silent Standard Sport Part fan", "", "disabled", []]),
        ("目标是 0：只能填数，不能 ±5", ctl([able, ["type", "Bed °C", "60"], ["click", "Bed", "Set"], ["posts"]], **{"_api_printers_p_panel": want(0)}),
         [everything.replace("Bed °C −5 +5", "Bed °C"), send({"action": "temp", "heater": "bed", "target": 60})]),
        ("没有任务的校准：只剩灯，话也这么说", ctl([["wait", 1], able, ["said"]], **{"_api_printers": one(state="idle", busy_with="Calibrating / busy"), "_api_printers_p_panel": {**panel, "calibrating": True}}),
         ["Light: On", "Calibrating or busy: for now you can only switch the light. The rest has to wait until it's done."]),
        ("任务开头的校准（调平）：暂停、停止、灯照常能点，话不能说成只能开关灯；停止照样发得出去",
         ctl([["wait", 1], able, ["said"], ["click", "", "Stop print"], ["posts"]], **{"_api_printers": leveling, "_api_printers_p_panel": {**panel, "calibrating": True}}),
         ["Pause Stop print Light: On", "This print is calibrating: Pause, Stop print and the light work as usual. Speed, temperature and fans can be set once it's done.", [["/api/printers/p/control", {"action": "stop"}]]]),
        ("中文：两种校准各说各的", {**ctl([["said"], ["set", {"/api/printers": one(state="idle", busy_with="Calibrating / busy")}], wait, ["said"]], **{"_api_printers": leveling, "_api_printers_p_panel": {**panel, "calibrating": True}}), "lang": "zh-CN"},
         ["任务正在校准：暂停、停止打印和灯光照常能用；速度模式、温度、风扇要等校准完才能调。", "正在校准或忙碌：现在只能开关灯，别的要等它忙完。"]),
        ("按钮和命令对得上：停止要先问（问的是 Stop，不能是 Cancel：确认框自己就有一个 Cancel 按钮），−5 是减，风扇按拉到的数，灯是反过来", ctl([["set", {"yes": False}], ["click", "", "Stop print"], ["posts"], ["set", {"yes": True}], ["click", "", "Stop print"], ["posts"],
         ["asked"], ["click", "", "Pause"], ["posts"], ["click", "Bed", "−5"], ["posts"], ["slide", "Part fan", "30"], ["posts"], ["click", "", "Light: On"], ["posts"], ["min", "Nozzle °C"]]),
         [[], [["/api/printers/p/control", {"action": "stop"}]], ['Stop "a.gcode" on P1? It can\'t be continued afterwards.'] * 2, [["/api/printers/p/control", {"action": "pause"}]],
          send({"action": "temp", "heater": "bed", "target": 55}), send({"action": "fan", "fan": "part", "percent": 30}), send({"action": "light", "on": False}), 170]),
        ("板上的东西没取走：提示，点了「已取走」就不再提示", ctl([["pill"], ["set", {"/api/printers": one(state="idle", job=None)}], ["click", "", "Done, it's clear"], ["posts"], ["pill"], able, taken],
                                     **{"_api_printers": left("finished", state="idle", job=None)}),
         ["Remove the finished part", [["/api/printers/p/plate", None]], "Idle", "Light: On Off Off Part fan", False]),
        ("在打印、校准、离线、刚重连上还不知道状态的时候不提示", ctl([["pill"], taken, ["set", {"/api/printers": left("unknown", state="unknown")}], wait, ["pill"], taken, ["set", {"/api/printers": left("finished", state="idle", busy_with="Calibrating / busy")}], wait, ["pill"], taken, ["set", {"/api/printers": left("finished", **{**off, "state": "finished"})}], wait, ["pill"], taken],
                              **{"_api_printers": left("finished")}), ["Printing", False, "Unknown", False, "Calibrating / busy", False, "Offline", False]),
        ("控制：任务一栏写现在这一个；没在打印就说没有，不留上一个任务的名字和数", ctl([["task"], ["set", {"/api/printers": one(state="finished")}], wait, ["task"]]),
         [[f"a.gcode 5 % Time left 2 h 0 min Finishes {time.strftime('%H:%M', time.localtime(1.8e9 + 7200))} Elapsed 10 min Layer 3 / 90 Filament —", "5%"],
          ["Nothing is printing Time left — Finishes — Elapsed — Layer — Filament —", "0%"]]),
        ("总览：板上的东西进警报，也能点「已取走」", view([["wait", 1000], ["text", "Alarms"], ["pill"], able, ["set", {"/api/printers": one(state="finished")}], ["click", "", "Done, it's clear"], ["text", "Alarms"]],
                                        **{"/api/printers": left("cancelled", state="cancelled")}),
         ["Alarms P1: Clear the print bed", "Clear the print bed", "Done, it's clear b a", "Alarms No alarms"]),
        ("挂墙屏：只提示，不放按钮", view([["wait", 9000], ["text", "Alarms"], able], True, **{"/api/printers": left("finished", state="finished")}), ["Alarms P1: Remove the finished part", ""]),
        ("总览：从局域网直接开打过的，不再算等着打；送来之前同名的那次不算数；最近结果只列打完的 20 个", view([["wait", 1000], ["text", "Job queue"], ["text", "Recent"]], **{
            "/print/api/targets": {"n": "p1"}, "/print/api/history": [{**job("m", [], "m.gcode"), "time": "2026-12-25 22:30"}, {**job("n", [], "n.gcode"), "time": "2026-12-25 22:30"}],
            "/api/history?limit=200": [{"printer_id": "p", "printer_name": "P1", "job": "now", "file_name": None, "result": "running", "print_seconds": 60, "ended_at": None}] + [{"printer_id": "p", "printer_name": "P1", "job": n, "file_name": None, "result": "finished", "print_seconds": 60, "ended_at": f"2026-12-25T{at}:00+00:00"} for n, at in (*(("x", "23:00"),) * 30, ("m", "22:55"), ("n", "22:25"))]}),
         ["Job queue 1 · 1 h 0 min in total n P1 PLA 1 h 0 min", "Recent prints " + " ".join([f"x P1 Finished 1 min {time.strftime('%m-%d %H:%M', time.localtime(1766703600 + 31536000))}"] * 20)]),
        ("总览：旧文件又打了一次，零件图要跟着换", view([["wait", 6000], ["shapes"]], **{"/print/api/history": [job("new", ["2026-01-01 10:00"]), job("old", ["2026-01-01 09:00", "2026-01-02 09:00"])]}), [9]),
        ("总览：点最近结果看任务结束时的照片（只有摄像头那一张，以前存的俯视图不放）；没拍到的要说明白", view([["wait", 1000], ["text", "Recent"], ["click", "", "m"], ["photo"], ["click", "", "Close"], ["photo"], ["click", "", "n"], ["photo"]], **{"/api/photos": ["7-top.jpg", "7.jpg", "16.jpg"],
            "/api/history": [{"id": i, "printer_id": "p", "printer_name": "P1", "job": n, "file_name": None, "result": "finished", "print_seconds": 60, "ended_at": "2026-01-02T03:04:00+00:00"} for i, n in ((7, "m"), (6, "n"))]}),
         [f"Recent prints m Photo P1 Finished 1 min {then} n P1 Finished 1 min {then}",
          [True, ["/api/photos/7.jpg"], f"m P1 · Finished · {then} · 1 min Close Taken by the printer's camera when the job ended"],
          [False, ["/api/photos/7.jpg"], f"m P1 · Finished · {then} · 1 min Close Taken by the printer's camera when the job ended"],
          [True, [], f"n P1 · Finished · {then} · 1 min Close No picture of this one: it ended before pictures were taken here, or the camera gave none."]]),
        ("总览：点队列里的文件，在「切片」里打开；知道项目的打开项目", view([["wait", 1000], ["click", "", "b"], ["click", "", "a"], ["told"]], **{"/print/api/projects": {"new": "P 1"}}), [[["b", "b.gcode", None], ["new", "a.gcode", "P 1"]]]),
        ("挂墙屏上没有人点：清单里不放按钮", view([["wait", 9000], able, ["text", "Recent"]], True, **{"/api/photos": ["7.jpg"],
            "/api/history": [{"id": 7, "printer_id": "p", "printer_name": "P1", "job": "m", "file_name": None, "result": "finished", "print_seconds": 60, "ended_at": "2026-01-02T03:04:00+00:00"}]}), ["", f"Recent prints m P1 Finished 1 min {then}"]),
        ("没在打印：灯、风扇、关加热，话也只说这三样", ctl([able, ["said"]], **{"_api_printers": one(state="idle", job=None)}), ["Light: On Off Off Part fan", idle_hint]),
        ("掉线：全部变灰，说出为什么灰；灯上次是开是关还留着", ctl([["set", {"/api/printers": one(**off)}], wait, able, ["said"], ["empty"], ["sees", "Light: On"]]), ["", off_hint, [[], 0], True]),
        ("打开页面时就离线：不摆没有字的灯光按钮，也不留只有「速度模式」几个字的一行；连上之后都回来",
         ctl([able, ["said"], ["empty"], ["set", {"/api/printers": one()}], wait, able, ["empty"]], **{"_api_printers": one(**off)}), ["", off_hint, [[], 0], everything, [[], 0]]),
        ("连着、控制面板读不到（或这台没有速度档）：等着，同样不摆空按钮",
         ctl([["said"], ["empty"], ["set", {"/api/printers/p/panel": {**panel, "speeds": {}}}], wait, ["said"], ["empty"]], **{"_api_printers_p_panel": {"status": 502, "body": {}}}), [wait_hint, [[], 0], "", [[], 0]]),
        ("总览：任务的数、同名的两个文件不能认错", view([["wait", 6000], ["text", "Job queue"], ["shapes"]]), ["Job queue 2 · 2 h 0 min in total b PLA 1 h 0 min a PLA 1 h 0 min", 9]),
        ("总览：「打印」那边不回话，也照样有打印机的状态；没读到不能说成没有", view([["wait", 300], ["text", None], ["text", "Job queue"], ["wait", 7000], ["told"]], True, **{"/print/": "hang", "/print/api/history": "hang"}),
         ["Time left 2 h 0 min", "Job queue Loading…", [["ready", 6000]]]),
        ("总览：读到了、确实没有文件，就不能还写着正在读取", view([["wait", 300], ["text", "Job queue"], ["text", "Recent"]], **{"/print/api/history": []}),
         ["Job queue No files waiting", "Recent prints Nothing yet"]),
        ("挂墙屏：东西齐了就亮出来，不白等", view([["wait", 9000], ["told"]], True), [[["ready", 600]]]),
        ("控制：离线、刚连上还不知道状态：任务一栏空着，不能说成「没有任务」；按钮下面说为什么是灰的。没在打印时「没有任务」只说一遍",
         ctl([["set", {"/api/printers": one(**off)}], wait, ["task"], ["said"], ["set", {"/api/printers": one(state="unknown", job=None)}], wait, ["task"], ["said"], ["set", {"/api/printers": idle}], wait, ["task"], ["said"]]),
         [[f"— {nothing}", "0%"], off_hint, [f"— {nothing}", "0%"], wait_hint, [f"Nothing is printing {nothing}", "0%"], idle_hint]),
        ("控制：打开时有一台一直不回话，3 秒后别的那台照样能停；不回话的那台按钮是灰的，说在等它", ctl([["wait", 3000], ["placed"], able, ["said"], ["click", "", "Stop print"]],
         **{"_api_printers": [one()[0], {**one()[0], "id": "q", "name": "Q1"}], "_api_printers_p_panel": "hang", "_api_printers_q_panel": panel}), [["p,q"], everything, wait_hint, "disabled"]),
        ("控制：开着的时候有一台不回话了，另一台照常：命令发给点的那一台，打印机一答，按钮马上又能点；停止时问的是那一台的名字。不回话的那台，在做什么照新清单写，照样能停；掉过线再连上，要等它答了才能点",
         ctl([["set", {"/api/printers/p/panel": "hang", "POST": {"slow": 200, "status": 200, "body": {"message": "Done."}}}], wait, ["at", "q", "Pause"], ["each"], ["posts"], ["wait", 210], ["each"], ["at", "q", "Stop print"], ["asked"], ["posts"], ["wait", 300],
              ["set", {"/api/printers": [one(state="paused")[0], pair[1]]}], wait, ["each"], ["at", "p", "Stop print"], ["asked"], ["posts"], ["wait", 300], ["set", {"/api/printers": [one(**off)[0], pair[1]]}], wait, ["each"], ["set", {"/api/printers": pair}], wait, wait, ["each"]], **both),
         [[f"p Printing: {four}", "q Printing: "], [["/api/printers/q/control", {"action": "pause"}]], [f"p Printing: {four}", f"q Printing: {four}"], ['Stop "b.gcode" on Q1? It can\'t be continued afterwards.'], [["/api/printers/q/control", {"action": "stop"}]],
          ["p Paused: Resume, Stop print, Light: On", f"q Printing: {four}"], ['Stop "a.gcode" on P1? It can\'t be continued afterwards.'], [["/api/printers/p/control", {"action": "stop"}]], ["p Offline: ", f"q Printing: {four}"], ["p Printing: ", f"q Printing: {four}"]]),
        ("控制：有一台的读数一秒后才到：到了才一起放上来，一放上来就都能点", ctl([["wait", 800], ["placed"], ["wait", 200], ["placed"], ["each"]], **{**both, "_api_printers_q_panel": {"slow": 1000, "status": 200, "body": panel}}),
         [[""], ["p,q", False, True], [f"p Printing: {four}", f"q Printing: {four}"]]),
        ("控制：命令发出去以后，等这一台答了新的才能再点，不先摆旧的读数", ctl([["set", {"/api/printers/q/panel": {"slow": 500, "status": 200, "body": {**panel, "light": False}}}], ["at", "q", "Light: On"], ["wait", 300], ["each"], ["wait", 300], ["each"], ["posts"]], **both),
         [[f"p Printing: {four}", "q Printing: "], [f"p Printing: {four}", f"q Printing: {four[:-2]}Off"], [["/api/printers/q/panel", {"action": "light", "on": False}]]]),
        ("控制：不回话的那台，上一次问的还没答就不再问；另一台照旧三秒问一次。发过命令的那台马上重新问", ctl([["peeks"], ["set", {"/api/printers/p/panel": "hang"}], ["wait", 12000], ["peeks"], ["at", "p", "Pause"], ["peeks"]], **both), ["pq", "pqqqq", "pq"]),
        ("控制：先问的后答，不能盖掉后问的", ctl([["set", {"/api/printers/p/panel": {"slow": 4000, "status": 200, "body": {**panel, "light": False}}}], ["wait", 3000], ["set", {"/api/printers/p/panel": panel}], ["at", "p", "Pause"], *[["wait", 500], ["sees", "Light: Off"]] * 10], **both), [False] * 10),
        ("控制：卡片照清单的次序摆；放上来以后，刷新、清单换了次序、多了一台，原来的都不重做、不挪", ctl([["placed"], wait, wait, ["placed"], ["set", {"/api/printers": pair}], wait, ["placed"], ["set", {"/api/printers": [*pair, {**pair[0], "id": "r"}], "/api/printers/r/panel": panel}], wait, ["placed"]],
         **{**both, "_api_printers": pair[::-1]}), [["q,p"], ["q,p", True, False], ["q,p", True, False], ["q,p,r", False, True]]),
        ("中文：离线、刚连上各说各的", {**ctl([["said"], ["set", {"/api/printers": one(state="unknown", job=None)}], wait, ["said"]], **{"_api_printers": one(**off)}), "lang": "zh-CN"},
         ["离线：先看打印机开着没有、还在不在局域网模式。连上后这里会自己恢复。", "正在等打印机报状态…"]),
        ("控制：嵌在标签栏里（framed）才收掉自己的标题；卡片的颜色跟着状态走", {**ctl([["classes"], ["tone"], ["set", {"/api/printers": one(state="paused")}], wait, ["tone"], ["set", {"/api/printers": one(**off)}], wait, ["tone"],
                                                 ["set", {"/api/printers": one(state="unknown", job=None)}], wait, ["tone"]]), "framed": True},
         [["framed", "in-shell"], "var(--printing)", "var(--paused)", "var(--denied)", "var(--idle)"]),
        ("控制：单独打开不算 framed；卡片里除了画面有几样，宽屏的排法就按几行排", ctl([["classes"], ["card"]]), [["in-shell"], CARD_PARTS]),
        ("挂墙屏：既不是标签栏里的一页，也不算 framed", {**view([["wait", 1000], ["classes"]], True), "framed": True}, [["wall"]]),
        ("中文浏览器：控制页说中文，叫法跟打印机自带的软件走", {**ctl([["task"], ["said"], ["pill"], able], **{"_api_printers": [{**idle[0], "status": {**idle[0]["status"], "filament": [{"slots": [{"present": True, "color_hex": "#fff", "material": "PLA"}, {"present": False}]}]}}]}), "lang": "zh-CN"},
         [["当前没有打印任务 剩余时间 — 预计完成 — 已用时间 — 层数 — 耗材 PLA", "0%"], "现在只能开关灯、调风扇、关掉加热。", "空闲", "灯光：开 关 关 模型风扇"]),
        ("中文：控制页上每个按钮写的是什么、点了发的是什么，回的话说的也是它；译反一个，人就按错", zh_ctl([able, *[x for deed in (["click", "", "暂停"], ["click", "", "停止打印"], *(["click", "速度模式", k] for k in ("静音", "标准", "运动")), ["click", "喷嘴", "+5"], ["click", "热床", "−5"],
             ["slide", "模型风扇", "30"], ["slide", "辅助风扇", "0"], ["click", "", "灯光：开"]) for x in (deed, ["said"])], ["asked"], ["type", "热床 °C", "70"], ["click", "热床", "设定"], ["set", {"/api/printers": one(state="paused")}], wait, ["click", "", "继续"], ["said"], ["posts"]],
             **{"_api_printers_p_panel": {**panel, "fans": [*panel["fans"], {"key": "aux", "percent": 50}]}}),
         ["暂停 停止打印 灯光：开 静音 标准 运动 喷嘴 °C −5 +5 设定 热床 °C −5 +5 设定 模型风扇 辅助风扇", *(f"打印机已确认：{x}" for x in ("暂停", "停止打印", "速度模式 静音", "速度模式 标准", "速度模式 运动", "喷嘴 225 °C", "热床 55 °C", "模型风扇 30 %", "辅助风扇 0 %", "灯光 关")),
          ["停止 P1 上正在打的「a.gcode」？停止后不能接着打。"], "打印机已确认：继续",
          [["/api/printers/p/control", {"action": "pause"}], ["/api/printers/p/control", {"action": "stop"}], *(send(x)[0] for x in (*({"action": "speed", "level": n} for n in (1, 2, 3)), {"action": "temp", "heater": "nozzle", "target": 225}, {"action": "temp", "heater": "bed", "target": 55},
            {"action": "fan", "fan": "part", "percent": 30}, {"action": "fan", "fan": "aux", "percent": 0}, {"action": "light", "on": False}, {"action": "temp", "heater": "bed", "target": 70})), ["/api/printers/p/control", {"action": "resume"}]]]),
        ("中文：没在打印时，两个「关」关的是加热，板上取走了的点「已取走」", zh_ctl([["pill"], ["click", "喷嘴", "关"], ["said"], ["click", "热床", "关"], ["click", "", "已取走"], ["posts"]], **{"_api_printers": left("finished", state="idle", job=None)}),
         ["请移走完成品", "打印机已确认：喷嘴 0 °C", [*(send({"action": "temp", "heater": h, "target": 0})[0] for h in ("nozzle", "bed")), ["/api/printers/p/plate", None]]]),
        ("中文：发出去以后的几种话：在发、送到了没回应、没有执行、不知道送没送到，不能混", zh_ctl([x for how in ({"slow": 100, "status": 200, "body": {"message": "Sent. The printer didn't answer; watch its status."}}, {"slow": 100, "status": 409, "body": {"detail": "no"}}, {"slow": 100, "status": 502, "body": {}}, "hang")
             for x in (["set", {"POST": how}], ["click", "", "暂停"], ["said"], ["wait", 41000 if how == "hang" else 200], ["said"])]),
         [x for said in ("已发送：暂停。看打印机的状态有没有变。", "没有执行：no", *(f"不确定有没有送到：暂停（{why}）。先看打印机的状态，别急着再点一次。" for why in ("HTTP 502", "连不上网站，可能是登录过期了，刷新页面试试"))) for x in ("正在发送…", said)]),
        ("中文：每一种状态的叫法", zh_ctl([x for kw in states for x in (["set", {"/api/printers": one(**kw)}], wait, ["pill"])]),
         ["打印中", "准备中", "校准中：调平", "校准中：Z 偏移", "校准中：振动测试", "已暂停", "空闲", "已完成", "已停止", "失败", "故障", "未知", "校准中 / 忙碌", "离线"]),
        ("中文：总览的警报，每一种说的是什么", {**view([x for kw in ({"state": "paused"}, {"state": "error"}, off) for x in (["set", {"/api/printers": one(**kw)}], ["wait", 6000], ["text", "警报"])]), "lang": "zh-CN"},
         ["警报 P1：暂停中，等人处理", "警报 P1：打印机报故障", "警报 P1：离线，最后回应 —"]),
        ("中文：中途停了的，板上那句是「请清空打印板」", {**ctl([["pill"]], **{"_api_printers": left("cancelled", state="cancelled")}), "lang": "zh-CN"}, ["请清空打印板"]),
        ("总览：「预计消耗」打印中说的是这一个任务，空闲时说的是上一个，两个叫法不能一样；空闲时上面那一排的叫法",
         view([["wait", 6000], ["labels"], ["set", {"/api/printers": one(state="finished")}], ["wait", 6000], ["labels"], ["labels", "numbers"]], **{"/api/history": [past]}),
         [facts("Estimated use"), facts("Last job (estimate)"), ["Result", "Took", "Ended", "Total print time"]]),
        ("总览：在校准的不算在打，哪怕状态写的是暂停", view([["wait", 6000], ["labels", "numbers"]], **{"/api/printers": one(state="paused", busy_with="Calibrating / busy"), "/api/history": [past]}), [["Result", "Took", "Ended", "Total print time"]]),
        ("中文：总览上这两个叫法", {**view([["wait", 6000], ["labels"], ["set", {"/api/printers": one(state="finished")}], ["wait", 6000], ["labels"]], **{"/api/history": [past]}), "lang": "zh-CN"},
         [["喷嘴", "热床", "速度模式", "灯光", used, "模型 / 辅助风扇", "耗材", "零件尺寸", "打印次数", "成功率"] for used in ("预计消耗", "上次预计消耗")]),
        ("中文浏览器：总览三张清单的标题", {**view([["wait", 300], ["text", "警报"], ["text", "任务队列"], ["text", "最近打印记录"]], **{"/print/api/history": []}), "lang": "zh-CN"},
         ["警报 没有警报", "任务队列 没有等着打的文件", "最近打印记录 还没有记录"]),
        ("控制：固件号后面写明是哪一种；不知道就只写固件号；负责打印的程序没就绪，另起一行说怎么回事、怎么办，不写它自己报的字；离线时不说",
         ctl([["about"], *[x for more in ({"layer": "stock"}, {"layer": "rinkhals"}, *({"layer": "rinkhals", "klippy": k} for k, _, _ in NOT_READY))
                           for x in (["set", {"/api/printers": known(**more)}], wait, ["about"])], ["set", {"/api/printers": known(layer="rinkhals", klippy="error", status={**known()[0]["status"], "connection": "offline"})}], wait, ["about"],
              ["set", {"/api/printers": [{**known(layer="stock")[0], "status": {**status, "firmware": None}}]}], wait, ["about"]],
             **{"_api_printers": known(layer=None, klippy=None)}),
         [[["muted", x], ["muted line", y]] for x, y in (("Firmware 2.7.2.7", None), *((f"Firmware 2.7.2.7 · {LAYERS_IN['en'][k]}", None) for k in ("stock", "rinkhals")),
                                                         *((f"Firmware 2.7.2.7 · {LAYERS_IN['en']['rinkhals']}", en) for _, _, en in NOT_READY), (f"Firmware 2.7.2.7 · {LAYERS_IN['en']['rinkhals']}", None), ("Factory", None))]),
        ("中文：固件是哪一种", {**ctl([["about"], *[x for k, _, _ in NOT_READY for x in (["set", {"/api/printers": known(layer="rinkhals", klippy=k)}], wait, ["about"])]], **{"_api_printers": known(layer="stock")}), "lang": "zh-CN"},
         [[["muted", "固件 2.7.2.7 · 原厂"], ["muted line", None]], *([["muted", f"固件 2.7.2.7 · {LAYERS_IN['zh-CN']['rinkhals']}"], ["muted line", cn]] for _, cn, _ in NOT_READY)]),
        ("控制：装了 Rinkhals 的，管理员看得到去打印机自己那一页的链接（新标签页，不带来路），旁边说明两件事；要到了就不再要；不是 Rinkhals 了就收起来，又是了再要；换了地址也再要",
         ctl([["ownlink"], ["reads"], *[wait] * 3, ["reads"], ["set", {"/api/printers": known(layer="stock")}], wait, ["ownlink"], ["reads"], ["set", {"/api/printers": known(layer="rinkhals")}], wait, ["ownlink"], ["reads"],
              ["set", {"/api/printers": known(layer="rinkhals", host="h2"), "/api/printers/p/console": {"url": "http://h2/"}}], wait, ["ownlink"], ["reads"]],
             **{"_api_printers": known(layer="rinkhals"), "_api_printers_p_console": {"url": "http://h/"}}),
         [mainsail("http://h/"), console, [], [], [], mainsail("http://h/"), console, mainsail("http://h2/"), console]),
        ("中文：去打印机自己那一页的链接", {**ctl([["ownlink"]], **{"_api_printers": known(layer="rinkhals"), "_api_printers_p_console": {"url": "http://h/"}}), "lang": "zh-CN"},
         [[["这台打印机自己的控制页（Mainsail，新标签页）", "http://h/", "_blank", "noopener noreferrer", "只有和打印机在同一个网络里才打得开；在那边做的操作，本站没有记录。"]]]),
        ("控制：不是管理员的（服务端答 403）没有链接、也没有空着的一行，不再问；没问成的下一轮再问；不是 Rinkhals、还不知道的不问",
         ctl([["ownlink"], ["empty"], *[wait] * 2, ["reads"], ["set", {"/api/printers/p/console": {"status": 502, "body": {}}, "/api/printers": known(layer="rinkhals", host="h2")}], wait, ["ownlink"], ["set", {"/api/printers/p/console": {"url": "http://h2/"}}], wait, ["ownlink"], ["reads"],
              ["set", {"/api/printers": known(layer=None, klippy=None)}], wait, ["ownlink"], ["reads"]],
             **{"_api_printers": known(layer="rinkhals"), "_api_printers_p_console": {"status": 403, "body": {"detail": "Only administrators can see this."}}}),
         [[], [[], 0], console, [], mainsail("http://h2/"), console * 2, [], []]),
        ("控制：链接的回答来得晚，这时已经不是 Rinkhals 了：不摆出来", ctl([["set", {"/api/printers": known(layer="stock")}], ["wait", 9000], ["ownlink"], ["reads"]],
            **{"_api_printers": known(layer="rinkhals"), "_api_printers_p_console": {"slow": 5000, "url": "http://h/"}}), [[], console]),
        *((f"{'控制' if ask is ctl else '总览'}（{lang}）：一台打印机都没有，要说清楚去哪里看，不是一片空白；有了就收起来", {**ask([["wait", 1000], ["nobody"], ["set", {"/api/printers": one()}], ["wait", 6000], ["nobody"]], **{key: []}), "lang": lang}, [no_one, None])
          for ask, key in ((ctl, "_api_printers"), (view, "/api/printers")) for lang, no_one in (("en", NO_ONE), ("zh-CN", "还没有打印机。要是 .env 里写了却没有出来，在放本站的那台电脑上运行 docker compose logs setup，看哪里不对。"))),
        *((f"没有画面的原因（{lang}）：认得的照这一页的语言说，不认得的中文页上不夹英文", {**ctl([["wait", 1000], ["why", "the camera isn't answering"], ["why", "Something new"], ["why", ""]]), "lang": lang}, said)
          for lang, said in (("en", ["No picture: the camera isn't answering", "No picture: Something new", "No picture"]), ("zh-CN", ["没有画面：摄像头没有回应", "没有画面", "没有画面"]))),
        ("控制：没有另外装摄像头的，画面上什么也不多；也没有放大的窗口", ctl([["wait", 1000], ["cams"], ["switch"], ["dialogs"]]), [[[None, 1, "P1", ""]], [], []]),
        ("控制：另外装了摄像头的，先看打印机自己的；换过去之后只看另一个（没在看的不去取），再换回来",
         ctl([["wait", 1000], ["cams"], ["switch"], ["click", "", "Side view"], ["cams"], ["switch"], ["click", "", "Printer's camera"], ["cams"], ["switch"]], **{"_api_printers": known(second="Side view")}),
         [[[None, 1, "P1", ""], ["second", 0, "P1 · Side view", ""]], [["Printer's camera", "true"], ["Side view", "false"]],
          [[None, 0, "P1", ""], ["second", 1, "P1 · Side view", ""]], [["Printer's camera", "false"], ["Side view", "true"]],
          [[None, 1, "P1", ""], ["second", 0, "P1 · Side view", ""]], [["Printer's camera", "true"], ["Side view", "false"]]]),
        ("控制：另外那个摄像头坏了，只有它自己说没有画面，并说可以换回来", ctl([["wait", 1000], ["cams"]], **{"_api_printers": known(second="Side view"), "dead": True}), [[[None, 1, "P1", ""], ["second", 0, "P1 · Side view", NO_SIDE]]]),
        ("中文：另外那个摄像头坏了", {**ctl([["wait", 1000], ["cams"]], **{"_api_printers": known(second="侧面"), "dead": True}), "lang": "zh-CN"},
         [[[None, 1, "P1", ""], ["second", 0, "P1 · 侧面", "这个摄像头没有画面，会自动重连。可以先换回「打印机摄像头」。"]]]),
        ("总览：没有另外装摄像头的，和以前一样：没有「放大」，只有看照片的那个窗口", view([["wait", 1000], ["cams"], ["switch"], ["dialogs"]]), [[[None, 1, "P1", ""]], [], [[False, "Close"]]]),
        ("总览：另外装了摄像头的，卡片上还是打印机自己的，多一个「放大」；放大的画面里两个可以换着看；关掉就都不取了；它坏了不进警报",
         view([["wait", 1000], ["cams"], ["switch"], ["click", "", "Enlarge"], ["cams"], ["switch"], ["click", "Printer's camera", "Side view"], ["cams"], ["click", "P1", "Close"], ["cams"], ["wait", 40000], ["text", "Alarms"],
               ["set", {"/api/printers": []}], ["wait", 6000], ["dialogs"]], **{"/api/printers": known(second="Side view"), "dead": True}),
         [[[None, 1, "P1", "/"], ["second", 0, "P1 · Side view", NO_SIDE]], [["Enlarge", None]],
          [[None, 2, "P1", "/"], ["second", 0, "P1 · Side view", NO_SIDE]], [["Printer's camera", "true"], ["Side view", "false"], ["Enlarge", None]],
          [[None, 1, "P1", "/"], ["second", 1, "P1 · Side view", NO_SIDE]], [[None, 1, "P1", "/"], ["second", 0, "P1 · Side view", NO_SIDE]], "Alarms No alarms", [[False, "Close"]]]),
        ("总览：打印机自己的没有画面，卡片上和放大的画面上都要说", view([["wait", 1000], ["cams"]], **{"/api/printers": known(second="Side view"), "dim": True}),
         [[[None, 1, "P1", "No picture/No picture"], ["second", 0, "P1 · Side view", NO_SIDE]]]),
        ("挂墙屏：只有打印机自己的画面，没有「放大」，另外那个摄像头不去碰", view([["wait", 9000], ["cams"], ["switch"], ["dialogs"], able], True, **{"/api/printers": known(second="Side view")}), [[[None, 1, "P1", ""]], [], [[False, "Close"]], ""]),
        ("中文：换摄像头的按钮", {**ctl([["switch"]], **{"_api_printers": known(second="侧面")}), "lang": "zh-CN"}, [[["打印机摄像头", "true"], ["侧面", "false"]]]),
        ("中文：总览上的放大", {**view([["wait", 1000], ["switch"]], **{"/api/printers": known(second="侧面")}), "lang": "zh-CN"}, [[["放大", None]]]),
        ("顶上那一行的数：一台只算在一样里，等人取件的不算空闲；「打印中」「待取件」是 0 也写，别的有才写；橙色只给等人取件的，0 台的不带颜色",
         view([["wait", 300], ["stats"], *[x for more in (left("finished", state="finished"), [*one(state="idle"), *left("cancelled", state="idle"), *one(state="paused"), *one(state="preparing"), *one(state="error"), *one(**off)]) for x in (["set", {"/api/printers": more}], ["wait", 6000], ["stats"])]]),
         [[["All 1", None], ["Printing 1", "var(--printing)"], ["To pick up 0", None]], [["All 1", None], ["Printing 0", None], ["To pick up 1", "var(--paused)"]],
          [["All 6", None], ["Printing 1", "var(--printing)"], ["Paused 1", "var(--paused)"], ["To pick up 1", "var(--paused)"], ["Idle 1", None], ["Error 1", "var(--fail)"], ["Offline 1", "var(--denied)"]]]),
        ("顶上那一行的数：正在校准的（没有任务，打印机自己说忙着）不算空闲，板上有东西也不算待取件；打印任务里的调平算在打印里",
         view([["wait", 300], ["stats"]], **{"/api/printers": [*one(state="idle", busy_with="Calibrating / busy"), *left("finished", state="finished", busy_with="Calibrating / busy"), *leveling, *one(state="idle")]}),
         [[["All 4", None], ["Printing 1", "var(--printing)"], ["To pick up 0", None], ["Calibrating / busy 2", None], ["Idle 1", None]]]),
        ("中文：顶上那一行的数，「控制」页也是同一样写法", {**ctl([["stats"]], **{"_api_printers": left("finished", state="idle")}), "lang": "zh-CN"}, [[["全部 1", None], ["打印中 0", None], ["待取件 1", "var(--paused)"]]]),
        ("「已取走」那一条：在画面里（压在下沿），没有东西要取的时候收起来；「总览」「控制」一个样子", view([["wait", 300], ["due"], ["set", {"/api/printers": one(state="finished")}], ["wait", 6000], ["due"]], **{"/api/printers": left("finished", state="finished")}),
         [[["shot", "Remove the finished part Done, it's clear"]], [["shot", None]]]),
        ("控制：「已取走」那一条也在画面里", ctl([["due"]], **{"_api_printers": left("cancelled", state="idle")}), [[["shot", "Clear the print bed Done, it's clear"]]]),
        ("总览：模型图那一格一直在，没有图就说没有，不让几张卡排得不一样；正在打的文件不是从本站送来的，再说一句为什么",
         view([["wait", 300], ["blank"], ["wait", 6000], ["blank"], ["set", {"/api/printers": one(job={**status["job"], "name": "z", "file_name": "z.gcode"})}], ["wait", 6000], ["blank"], ["set", {"/api/printers": rest}], ["wait", 6000], ["blank"]],
              **{"/print/api/jobs/old": {"slow": 2000, **shape(9)}}),
         [[False, True, "Loading…"], [False, False, None], [False, True, "No model picture\nThis file wasn't sent from this site"], [False, True, "No model picture"]]),
        ("总览：记录还没读到，不知道上一个任务是哪个文件：先写正在读取，不说没有模型图", view([["wait", 6000], ["blank"]], **{"/api/printers": rest, "/api/history": {"status": 502, "body": {}}}), [[False, True, "Loading…"]]),
        ("总览：几卷料，挨着的是同一种才只写一次；总时长不到十小时的写到分", view([["wait", 6000], ["facts"]], **{
            "/api/printers": one(filament=[{"slots": [{"present": True, "color_hex": "#fff", "material": m} for m in ("PLA", "PLA", "PETG", "PLA")]}]), "/api/history/summary": {"printers": [{"printer_id": "p", "total_jobs": 3, "total_seconds": 9540, "success_rate": 1}]}}),
         [{"Nozzle": "220 / 220 °C", "Bed": "60 / 60 °C", "Speed": "Standard", "Light": "On", "Part / aux fan": "50 % / —", "Filament": "PLA PETG PLA", "Estimated use": "PLA 5 g", "Part size": "9 × 1 × 1 mm", "Jobs so far": "3 · 2 h 39 min in total", "Success rate": "100 %"}]),
        ("中文：没有模型图", {**view([["wait", 6000], ["blank"]], **{"/api/printers": one(job={**status["job"], "name": "z", "file_name": "z.gcode"})}), "lang": "zh-CN"}, [[False, True, "没有模型图\n这个文件不是从本站送来的"]]),
        *((f"大的那几个数（{lang}）：单位、是哪一天、「/ 总层数」小一号，要紧的数和没有数的不动", {**view([["wait", 6000], ["small"], *[x for left_ in (90000, 200000) for x in (["set", {"/api/printers": one(job={**status["job"], "remaining_s": left_})}], ["wait", 6000], ["small"])], ["set", {"/api/printers": one(job=dict.fromkeys(status["job"]))}], ["wait", 6000], ["small"]]), "lang": lang},
           [[f"{h}|{m}", "", spent, "/ 90"], [f"{h}|{m}", next_, spent, "/ 90"], [days, time.strftime("%m-%d", time.localtime(1.8e9 + 200000)), spent, "/ 90"], [""] * 4]) for lang, h, m, spent, days, next_ in (("en", "h", "min", "min", "d|h", "tomorrow"), ("zh-CN", "小时", "分", "分钟", "天|小时", "明天"))),
        ("总览：没有数的格子写「—」，不收起来；空闲时进度条的位置留着", view([["wait", 6000], ["facts"], ["resting"], ["set", {"/api/printers": rest}], ["wait", 6000], ["facts"], ["resting"]]),
         [{"Nozzle": "220 / 220 °C", "Bed": "60 / 60 °C", "Speed": "Standard", "Light": "On", "Part / aux fan": "50 % / —", "Filament": "—", "Estimated use": "PLA 5 g", "Part size": "9 × 1 × 1 mm", "Jobs so far": "—", "Success rate": "—"}, False,
          {"Nozzle": "—", "Bed": "—", "Speed": "Standard", "Light": "On", "Part / aux fan": "— / —", "Filament": "—", "Last job (estimate)": "—", "Part size": "—", "Jobs so far": "—", "Success rate": "—"}, True]),
        ("总览：文件名前面送来时加的日期数字不写，停上去看得到全名；打开的还是那个文件；别的数字开头的名字不动",
         view([["wait", 6000], ["text", "Job queue"], ["full", "cup"], ["full", "lid"], ["click", "", "lid"], ["told"], ["text", "Recent"]], **{"/print/api/history": [job("n1", [], "2026-lamp.gcode"), job("n2", [], "20261227-041624-lid.gcode")],
              "/api/printers": one(job={**status["job"], "name": "20261227-031624-cup v2", "file_name": "20261227-031624-cup v2.gcode"}), "/api/history": [{**past, "job": "20261226-235812-box"}]}),
         ["Job queue 2 · 2 h 0 min in total lid PLA 1 h 0 min 2026-lamp PLA 1 h 0 min", ["cup v2 | 20261227-031624-cup v2"], ["lid | 20261227-041624-lid\nOpen in the slicer"], [["n2", "20261227-041624-lid.gcode", None]], f"Recent prints box P1 Finished 1 min {then}"]),
        ("总览：名字只有那几个日期数字的，照原样写，不写成空的", view([["wait", 6000], ["text", "Job queue"]], **{"/print/api/history": [job("n1", [], "20261227-031624-.gcode")]}), ["Job queue 1 · 1 h 0 min in total 20261227-031624- PLA 1 h 0 min"]),
        ("总览：警报里、放大的照片上，名字也不写前面的日期数字，停上去看得到全名", view([["wait", 6000], ["text", "Alarms"], ["click", "", "box"], ["full", "box"]], **{
            "/api/printers": one(state="failed", job=dict.fromkeys(status["job"])), "/api/history": [{**past, "job": "20261226-235812-box", "result": "failed", "ended_at": "2027-01-15T07:00:00+00:00"}]}),
         ['Alarms P1: the printer reports an error P1: "box" failed', ["box | 20261226-235812-box", "Last job: box | 20261226-235812-box", 'P1: "box" failed | P1: "20261226-235812-box" failed', "box | 20261226-235812-box\nSee the picture taken at the end"]]),
        ("控制：任务名也不写前面的日期数字；停止打印时问的还是全名", ctl([["task"], ["full", "cup"], ["click", "", "Stop print"], ["asked"]], **{"_api_printers": one(job={**status["job"], "name": "20261227-031624-cup"})}),
         [[f"cup 5 % Time left 2 h 0 min Finishes {time.strftime('%H:%M', time.localtime(1.8e9 + 7200))} Elapsed 10 min Layer 3 / 90 Filament —", "5%"], ["cup | 20261227-031624-cup"], ['Stop "20261227-031624-cup" on P1? It can\'t be continued afterwards.']]),
        ("词表：每个词中英各一句、都不空，英文里没有中文，要填的名字两边一样；用到的词都在表里", {"page": "words"}, [[], [], True, [], 8]),
    ]
    row = "a PLA 1h 0m · PLA Sent t Print … View Edit in slicer Download Delete"
    again = row.replace("Sent t Print …", "Sent t · printed 1× (last 1) Print again …")
    files = [{**job("new", []), "time": "t"}, {**job("old", [1]), "time": "t"}, {**job("x", [], "x.3mf"), "time": "t"}]
    prt = lambda steps, **data: {"page": "print", "steps": [["wait", 100], *steps], "data": {  # noqa: E731
        "/api/printers": [], "/print/api/settings": {"values": {"printers": []}}, "/print/api/history": files, "/print/api/projects": {"new": "P 1"}, "/print/api/meant": {}, "DELETE": {}, **data}}
    dated = {"/print/api/history": [{**job(f"n{n}", [], f"20261227-0{n}1624-{name}.gcode"), "time": "t"} for n, name in enumerate(("cup", "lid"), 1)]}
    cup, lid = (row.replace("a PLA 1h", f"{name} 1h") for name in ("cup", "lid"))
    runs += [
        ("删：按的是哪一行，问的就是哪个文件（写全名：几个文件去掉日期编号就分不清了），发出去的就是哪个；说不删，就什么也不发", prt([["set", {"yes": False}], ["click", "lid", "Delete"], ["asked"], ["posts"], ["rows"],
                                                      ["set", {"yes": True}], ["click", "lid", "Delete"], ["asked"], ["posts"], ["rows"]], **dated),
         [[sure := 'Delete "20261227-021624-lid.gcode"? The file can\'t be brought back. The project in the slicer stays.'], [], [cup, lid], [sure], [["DELETE", "/print/api/jobs/n2"]], [cup]]),
        ("开打：按的是哪一行，对话框拿到的就是哪个文件，名字是全名", prt([["click", "lid", "Print …"], ["started"], ["click", "cup", "Print …"], ["started"]], **dated),
         [[["n2", "20261227-021624-lid.gcode"]], [["n1", "20261227-011624-cup.gcode"]]]),
        ("送来的文件：清单、开打、回去再改", prt([["rows"], ["click", "", "Print …"], ["click", "", "Edit in slicer"], ["told"], ["frame"]]),
         [[row.replace("a PLA 1h", "a 1h"), again.replace("a PLA 1h", "a 1h")], ["new", "slicer"], "/slicer/p/P%201"]),
        ("切片时选的是右边那台：写出来，开打时先选好它", prt([["rows"], ["click", "", "Print …"], ["told"], ["click", "", "Print again …"], ["told"]],
                                               **{"/print/api/meant": {"new": "p2", "old": "gone"}}),
         [[row.replace("a PLA 1h", "a 1h").replace("Sent t", "For Right Kobra S1 · Sent t"), again.replace("a PLA 1h", "a 1h")], ["p2", "new"], ["old"]]),
        ("删：马上从清单里消失，旧清单晚到也不再冒出来", prt([["set", {"/print/api/history": "hang"}], ["click", "", "Delete"], ["posts"], ["rows"], ["set", {"/print/api/history": files[:2] + [{**files[1], "job": "z"}]}],
                                                      ["wait", 6000], ["rows"], ["told"]]),
         [[["DELETE", "/print/api/jobs/new"]], [again.replace("a PLA 1h", "a 1h")], [again.replace("a PLA 1h", "a 1h")] * 2, []]),
        ("别的窗口已经删了：也算删掉", prt([["click", "", "Delete"], ["rows"], ["told"]], DELETE={"status": 404, "body": {}}), [[again.replace("a PLA 1h", "a 1h")], []]),
        ("没删成：说出来，还能再点", prt([["click", "", "Delete"], ["told"], ["click", "", "Delete"], ["posts"]], DELETE={"status": 502, "body": {}}),
         [['"a.gcode" was not deleted: HTTP 502'], [["DELETE", "/print/api/jobs/new"]] * 2]),
        ("「打印」页：记录、统计两个入口搬到顶栏、排在选打印机的前面，原来那张卡片拿掉；嵌在标签栏里才算 framed", {**prt([["classes"], ["top"]]), "framed": True},
         [["framed"], [["title", "h-open", "st-open", "device", "s-open"], []]]),
        ("「打印」页：单独打开不算 framed；一台打印机都没有时，只会一直写着 Loading … 的「ACE」那几块不放出来，哪怕以前那台有", prt([["wait", 6000], ["classes"]], stored={"printer": "p1", "loft-ace": '{"p1":true}'}), [[]]),
        *((f"「打印」页（{lang}）：话里说去哪个页签，写的就是这个人看到的那个名字", {**prt([["points"], ["set", {"/print/api/history": [{**files[0], "job": "z"}, *files]}], ["wait", 6000], ["points"]]), "lang": lang},
           [[tab, ""], [tab, told]]) for lang, tab, told in (("en", "Slicer", "New file from the Slicer tab."), ("zh-CN", "切片", "从「切片」页来了新文件。"))),
        ("开打：一按下去，床面那个勾就取消，按钮跟着按不了；没开成、不知道开没开的都一样，再开要重新勾", prt([["press", ["Uploading and starting …", "Error: The start was sent …"]]]), [[[True, True], [False, False], [False, False]]]),
        ("开打：等的时候人又勾上了，结果一出来还是取消；开成了的也一样", prt([["press", ["Uploading and starting …", "Error: Nothing was started. …", "Started."], True]]), [[[True, True], [False, False], [False, False], [False, False]]]),
        ("开打：还没按下去的时候（对话框刚打开，那句话是空的）不动那个勾", prt([["press", [""]]]), [[[True, True], [True, True]]]),
    ]
    # 「打印」页：两台，上游的编号 p1、p2，按 IP 和 /api/printers 里的对上；现在看的是最后那张卡片（p2）
    plate = lambda host, result, **kw: {**one(**{"state": "idle", "job": dict.fromkeys(status["job"]), **kw})[0], "id": host, "host": host, "plate": result and {"job": "cup", "result": result, "since": 1}}  # noqa: E731
    two = lambda steps, first=None, second=None, cards=(["p1", "ready", "Ready"], ["p2", "done", "Finished"]), **data: prt(steps, **{  # noqa: E731
        "cards": cards, "/print/api/settings": {"values": {"printers": [{"id": "p1", "ip": "h1"}, {"id": "p2", "ip": "h2"}]}},
        "/api/printers": [plate("h1", first), plate("h2", second)], **data})
    said, clear, badges, poll = "Remove the finished part", "Clear the print bed", ["badges"], ["wait", 6000]
    ace = lambda first, second: {"p1": first, "p2": second}  # noqa: E731  上游 /print/api/status 里每一台报的：连上没有、有哪几个 ACE
    none, some, away, second = {"connected": True, "units": []}, {"connected": True, "units": [{"id": 0}]}, {"connected": False}, ["wait", 1000]
    ips = lambda *all_: {"/print/api/settings": {"values": {"printers": [{"id": f"p{n}", "ip": ip} for n, ip in enumerate(all_, 1)]}}}  # noqa: E731
    seen = [{**plate("h1", "finished"), "camera": {"kind": "builtin"}}, {**plate("h2", None), "camera": {"kind": "builtin"}}]
    eyes = lambda *views: [[None, n, name, ""] for n, name in zip(views, ("Left Kobra S1", "Right Kobra S1"))]  # noqa: E731
    busy = lambda **kw: [plate("h1", "finished", **kw), plate("h2", None)]  # noqa: E731
    runs += [
        ("「打印」页：板上还有东西的不写 Ready，说的话和别的几页一样；下面大的那一块跟着现在看的那台", two([badges, ["look", "p1"], badges], "finished", "cancelled"),
         [[["p1", said], ["p2", clear], clear], [["p1", said], ["p2", clear], said]]),
        ("「打印」页：板上没有东西的，照上游写的", two([badges]), [[["p1", "Ready"], ["p2", "Finished"], "Finished"]]),
        ("中文：「打印」页上板上还有东西的", {**two([badges], "finished", "unknown"), "lang": "zh-CN"}, [[["p1", "请移走完成品"], ["p2", "请清空打印板"], "请清空打印板"]]),
        ("「打印」页：一开打就换成上游的 Printing，不等下一次去读；上游又写回 Ready 的，还是我们那句", two([["upstream", "p2", ["printing", "Printing"]], badges, ["upstream", "p2", ["ready", "Ready"]], badges], None, "finished"),
         [[["p1", "Ready"], ["p2", "Printing"], "Printing"], [["p1", "Ready"], ["p2", said], said]]),
        ("「打印」页：上游写着校准中的（类名是 print_page.py 的 STATE 里那个），不算闲着，照它写的", two([["upstream", "p2", ["calibrating", "Calibrating"]], badges], None, "finished"), [[["p1", "Ready"], ["p2", "Calibrating"], "Calibrating"]]),
        ("「打印」页：离线、关了电源、正忙、在打、状态不明的，不说要取件", two([x for more in (off, {"connection": "offline"}, {"power": {"on": False}}, {"busy_with": "Calibrating"}, {"state": "printing"}, {"state": "paused"}, {"state": "unknown"}, {})
            for x in (["set", {"/api/printers": [{**p, **({"power": more["power"]} if "power" in more else {})} for p in busy(**{k: v for k, v in more.items() if k != "power"})]}], poll, badges)], "finished"),
         [[["p1", "Ready"], ["p2", "Finished"], "Finished"]] * 7 + [[["p1", said], ["p2", "Finished"], "Finished"]]),
        ("「打印」页：取走了，下一次读到就写回 Ready", two([badges, ["set", {"/api/printers": [plate("h1", None), plate("h2", None)]}], poll, badges], "finished"),
         [[["p1", said], ["p2", "Finished"], "Finished"], [["p1", "Ready"], ["p2", "Finished"], "Finished"]]),
        ("「打印」页：偶尔一次没读到（回的是出错，哪怕带着一张空的单子），不变；连着三次没读到，就照上游写的", two([["set", {"/api/printers": {"status": 502, "body": []}}], ["wait", 5000], badges, ["wait", 5000], badges, ["wait", 6000], badges], "finished"),
         [[["p1", said], ["p2", "Finished"], "Finished"]] * 2 + [[["p1", "Ready"], ["p2", "Finished"], "Finished"]]),
        ("「打印」页：没读到两次、读到了、又没读到两次：不是连着三次，不变", two([["set", {"/api/printers": {"status": 502, "body": {}}}], ["wait", 10000], ["set", {"/api/printers": busy()}], ["wait", 5000], ["set", {"/api/printers": {"status": 502, "body": {}}}], ["wait", 10000], badges], "finished"),
         [[["p1", said], ["p2", "Finished"], "Finished"]]),
        ("「打印」页：上游改了版、认不出写状态的那个：不报错，照上游的样子，下面的清单照样有", two([badges, ["rows"]], "finished", "finished", strange=True),
         [[["p1", "Ready"], ["p2", "Finished"], said], [row.replace("a PLA 1h", "a 1h"), again.replace("a PLA 1h", "a 1h")]]),
        ("「打印」页：看不见的时候不问；一看见就问", two([["hide", True], ["set", {"/api/printers": [plate("h1", "finished"), plate("h2", None)]}], ["wait", 9000], badges, ["hide", False], ["wait", 1000], badges]),
         [[["p1", "Ready"], ["p2", "Finished"], "Finished"], [["p1", said], ["p2", "Finished"], "Finished"]]),
        ("「打印」页：蓝色的 Print 只给板上空着的那台；要送去的那台还等着人取件，就不是蓝的，但照样点得动", two([["blue"], ["click", "", "Print …"], ["told"], ["set", {"/api/printers": [plate("h1", None), plate("h2", None)]}], poll, ["blue"]], "finished", **{"/print/api/meant": {"new": "p1", "old": "p1"}}),
         [[["Print …", False, True], ["Print again …", False, True]], ["p1", "new"], [["Print …", True, True], ["Print again …", False, True]]]),
        ("「打印」页：没说给哪台切的，看现在看着的那台", two([["blue"], ["look", "p1"], ["blue"]], "finished"), [[["Print …", True, True], ["Print again …", False, True]], [["Print …", False, True], ["Print again …", False, True]]]),
        ("「打印」页：这里不放「已取走」（它只在「总览」「控制」「设备」上）", two([["sees", "Done, it's clear"]], "finished", "finished"), [False]),
        ("「打印」页：没有 ACE 的，从打开起「ACE」那几块一刻也不出现，五秒以后记住", two([["classes"], ["wait", 3000], ["stored", "loft-ace"], ["wait", 6000], ["classes"], ["ever", "loft-ace"], ["stored", "loft-ace"]], states=ace(some, none)), [[], '{"p1":true}', [], False, '{"p1":true,"p2":false}']),
        ("「打印」页：换到有 ACE 的那台马上放出来，换回来马上收，都不等下一秒", two([["look", "p1"], ["classes"], ["look", "p2"], ["classes"]], states=ace(some, none)), [["loft-ace"], []]),
        ("「打印」页：刚按了换一台、它的数还没到，就照要换去的那台", two([["look", "p2"], ["classes"], ["look", ""], ["classes"]], states=ace(none, some), stored={"printer": "p1", "loft-ace": '{"p1":false,"p2":true}'}), [["loft-ace"], []]),
        ("「打印」页：ACE 比打印机晚几秒才报上来的，一报上来就放出来，也记着", two([["wait", 3000], ["classes"], ["set", {"states": ace(some, some)}], second, ["classes"], ["wait", 9000], ["classes"], ["stored", "loft-ace"]], states=ace(some, none)), [[], ["loft-ace"], ["loft-ace"], '{"p1":true,"p2":true}']),
        ("「打印」页：没连上、又没见过它的，不知道有没有 ACE：放出来，那句「没连上？」是实情；一连上、没有报料槽，就先收着", two([second, ["classes"], ["wait", 9000], ["classes"], ["stored", "loft-ace"], ["set", {"states": ace(some, none)}], second, ["classes"]], states=ace(some, away)), [["loft-ace"], ["loft-ace"], '{"p1":true}', []]),
        ("「打印」页：上次记下没有 ACE 的，没连上也不放；后来装上了，再放出来，也改记成有", two([["classes"], ["set", {"states": ace(some, some)}], second, ["classes"], ["stored", "loft-ace"]], states=ace(some, away), stored={"loft-ace": '{"p2":false}'}),
         [[], ["loft-ace"], '{"p2":true,"p1":true}']),
        ("「打印」页：上次记下有 ACE 的，状态还没到就摆好，不会过一会儿才冒出来；后来拆掉了，五秒以后收，也改记成没有", two([["classes"], ["set", {"states": ace(some, none)}], ["wait", 3000], ["classes"], ["wait", 3000], ["classes"], ["stored", "loft-ace"]], stored={"loft-ace": '{"p2":true}'}),
         [["loft-ace"], ["loft-ace"], [], '{"p2":false,"p1":true}']),
        ("「打印」页：记下的读不懂，就当没记过", two([["look", "p1"], second, ["classes"]], states=ace(some, none), stored={"loft-ace": "p2"}), [["loft-ace"]]),
        ("「打印」页：几台的次序照别的几页；只挪位置，不去选哪一台；键盘停在哪张卡片上，挪完还在那张上",
         two([["order"], ["focus", "p2"], ["set", {"/api/printers": [plate("h2", None), plate("h1", None)]}], poll, ["order"], ["focused"], ["told"], ["moved"], poll, poll, ["moved"]], cards=(["p2", "ready", "Ready"], ["p1", "ready", "Ready"])), [["p1", "p2"], ["p2", "p1"], "p2", [], True, False]),
        ("「打印」页：上游把几张卡片整个重画，我们那句马上补上，不等下一次去读", two([badges, ["redraw"], badges], "finished"), [[["p1", said], ["p2", "Finished"], "Finished"]] * 2),
        ("「打印」页：有一台对不上的，不排，照上游的次序", two([["order"]], cards=(["p2", "ready", "Ready"], ["p3", "ready", "Ready"], ["p1", "ready", "Ready"])), [["p2", "p3", "p1"]]),
        ("「打印」页：快速切片先放模型，再选料、选设置，最后才是 Slice", prt([["columns"]]), [["drop", "slot-choice", "slice"]]),
        # 次序换过、又有一台等着取件：那句话跟着打印机走，不是跟着第几张卡片走
        *((f"「打印」页：挪过位置以后，「请移走」还在那一台上（别的几页先放 {show}，等着取件的是 {due}）", two([["order"], badges], cards=(["p2", "ready", "Ready"], ["p1", "ready", "Ready"]), **{
            "/api/printers": [plate(f"h{p[1]}", "finished" if p == due else None) for p in show]}), [show, [*([p, said if p == due else "Ready"] for p in show), said if due == "p1" else "Ready"]])
          for show in (["p1", "p2"], ["p2", "p1"]) for due in ("p1", "p2")),
        # 哪一台是哪个 IP，每次都重读：有人对调了两台的 IP、新加了一台，不用重新打开这一页
        ("「打印」页：开着的时候有人对调了两台的 IP，「请移走」跟着换到另一台，不留在错的那台；画面也换过去",
         two([badges, ["wait", 1000], ["cams"], ["set", ips("h2", "h1")], poll, ["order"], badges, ["cams"]], "finished", **{"/api/printers": seen}),
         [[["p1", said], ["p2", "Finished"], "Finished"], eyes(0, 1), ["p2", "p1"], [["p2", said], ["p1", "Ready"], said], [[None, 1, "Right Kobra S1", ""], [None, 0, "Left Kobra S1", ""]]]),
        ("「打印」页：开着的时候新加了一台（或者填上了 IP），下一次读到就有它的那句话、它的画面", two([badges, ["cams"], ["set", ips("h1", "h2")], poll, badges, ["cams"]], **{**ips("h1"), "/api/printers": [*seen[:1], {**seen[1], "plate": seen[0]["plate"]}]}),
         [[["p1", said], ["p2", "Finished"], "Finished"], eyes(0), [["p1", said], ["p2", said], said], eyes(0, 1)]),
        ("「打印」页：换一台看（或者两台对调了 IP），上一台的画面马上整块擦掉，不留在新的这台名下；还是那一台，就不擦（擦一下就闪一下）",
         two([["wait", 1000], ["wiped"], poll, ["wiped"], ["look", "p1"], ["wiped"], ["look", "p1"], ["wiped"], ["set", ips("h2", "h1")], poll, ["wiped"]], "finished", **{"/api/printers": seen}), [True, None, True, None, True]),
        ("「打印」页：文件名只在一处写了，也马上改短", two([["file", "20261227-031624-cup"], ["files"], ["file", "20261227-031624-lid", "card"], ["files"]]),
         [[["cup", "20261227-031624-cup"], ["", ""]], [["cup", "20261227-031624-cup"], ["lid", "20261227-031624-lid"]]]),
        ("「打印」页：现在看的那台没有摄像头，或者在 PrintFloor 里找不到它，画面那一块收起来；有了再出来", two([["wait", 1000], ["eye"], ["set", ips("h1", "h2")], poll, ["eye"], ["set", {"/api/printers": seen}], poll, ["wait", 1000], ["eye"]],
            **{**ips("h1"), "/api/printers": [seen[0], plate("h2", None)]}), [None, None, ""]),
        ("「打印」页：还没读到哪台有摄像头，画面那一块就先占着，换一台看也一样；不先收起来、再把下面的「暂停」「停止」往下推", two([["eye"], ["look", "p1"], ["eye"], ["wait", 3000], ["eye"]], **{"/api/printers": {"slow": 2000, "status": 200, "body": seen}}),
         ["Connecting to the camera…"] * 2 + [""]),
        ("「打印」页：一直读不到，画面那一块也不收", two([["look", "p1"], ["wait", 20000], ["eye"]], **{"/api/printers": {"status": 502, "body": {}}}), ["Connecting to the camera…"]),
        *((f"「打印」页：{path} 一直不回音，每次等 8 秒就算没读到；连着三次，就照上游写的；又回音了，再写上", two([["set", {path: "hang"}], ["wait", 20000], badges, ["wait", 14000], badges, ["set", {path: back}], ["wait", 14000], badges], "finished"),
           [[["p1", said], ["p2", "Finished"], "Finished"], [["p1", "Ready"], ["p2", "Finished"], "Finished"], [["p1", said], ["p2", "Finished"], "Finished"]])
          for path, back in (("/api/printers", busy()), *ips("h1", "h2").items())),
        ("「打印」页：文件名开头的日期编号不写，停上去看得到全名；上游再写一遍也一样；换成没有编号的，提示不留着上一个的",
         two([x for name in ("20261227-031624-cup v2", "20261227-031624-cup v2", "2026-lamp", "20261227-031624- · ACE") for x in (["file", name], ["file", name, "card"], ["files"])]),
         [[["cup v2", "20261227-031624-cup v2"]] * 2] * 2 + [[["2026-lamp", ""]] * 2, [["20261227-031624- · ACE", ""]] * 2]),
    ]
    names = ("loft-cam.js", "loft.js", "loft-pages.js", "loft-shape.js", "print-wide.js", "loft-zh.js", "loft-words.js")
    r = subprocess.run(["node", "-e", PAGES_JS], input=json.dumps([dict(zip(names, sources)), [r for _, r, _ in runs]]), capture_output=True, text=True, timeout=HANG_S)
    if r.returncode or not r.stdout:
        return (f"脚本跑不起来：{r.stderr[:300]}",)
    fits = lambda g, w: g == w or isinstance(w, str) and w.startswith("Time left") and isinstance(g, str) and w in g  # noqa: E731
    errs = [f"{what}：应为 {w}，读到 {g}" for (what, _, w), g in zip(runs, json.loads(r.stdout))
            if len(g) != len(w) or not all(map(fits, g, w))]
    # 「打印」页上的时间：服务端写的是 UTC、不带时区，页面上换成看的人那里的。钟在别处的电脑上各跑一遍；认不出的写法照原样
    dated = prt([["sent"]], **{"/print/api/history": [{**job("a", ["2026-12-27 16:16", "2026-07-02 03:05"]), "time": "2026-12-27 12:59"}, {**job("b", []), "time": "2026-12-27 13:00"},
                                                      {**job("c", []), "time": "27 Dec, 16:16"}, {**job("d", []), "time": "2026-13-40 16:16"}]})
    # 「History」里每一条、每一笔用料的时间，归用料时读给看不见屏幕的人听的那句，归好以后回的那句话：都跟着换。上游先画好了、我们还没读到的，读到了再补上；没有时刻的照原样
    full = "20261227-031624-cup.gcode"
    entries = [{**job("a", [], full), "time": "2026-12-27 16:16", "bookings": [{"id": "t:1", "time": "2026-12-27 20:21", "open": True}, {"id": "t:2", "time": "2026-07-02 03:05"}]},
               {"kind": "print", "job": None, "model": full, "time": "2026-12-27 12:41", "bookings": [{"id": "t:3", "time": "2026-12-27 12:41"}]}, {**job("n", [], "lamp.gcode"), "time": "", "bookings": [{"id": "t:4", "time": ""}]}]
    late = {**job("b", [], "late.gcode"), "time": "2026-12-27 13:00"}
    told = prt([["history", entries], ["past"], ["assigned", "2026-12-27 20:21"], ["history", [late]], ["past"], ["set", {"/print/api/history": [late, *entries]}], ["wait", 6000], ["past"]], **{"/print/api/history": entries})
    says = lambda sent, one_, two_, three, late_: [[  # noqa: E731
        ["cup.gcode", full, f" {sent} · 0.20mm Standard · PLA · 1h 0m", f"Printed {one_} · 55 g · Left Kobra S1", f"Assign consumption of {one_}", f"Printed {two_} · 55 g · Left Kobra S1"], ["cup", full[:-6], " · not from the app", f"Printed {three} · 55 g · Left Kobra S1"],
        ["lamp.gcode", "", " no date · 0.20mm Standard · PLA · 1h 0m", "Printed  · 55 g · Left Kobra S1"]], f"Consumption of {one_} assigned to Slot 1.",
        *([["late.gcode", "", f" {x} · 0.20mm Standard · PLA · 1h 0m"]] for x in ("Dec 27, 2026, 1:00\u202fPM", late_))]
    for zone, want, past_ in (("America/Denver", ["2026-12-27 05:59 · printed 2× (last 2026-07-01 21:05)", "2026-12-27 06:00"], says("2026-12-27 09:16", "2026-12-27 13:21", "2026-07-01 21:05", "2026-12-27 05:41", "2026-12-27 06:00")),
                              ("Asia/Tokyo", ["2026-12-27 21:59 · printed 2× (last 2026-07-02 12:05)", "2026-12-27 22:00"], says("2026-12-28 01:16", "2026-12-28 05:21", "2026-07-02 12:05", "2026-12-27 21:41", "2026-12-27 22:00"))):
        r = subprocess.run(["node", "-e", PAGES_JS], input=json.dumps([dict(zip(names, sources)), [dated, told]]), capture_output=True, text=True, timeout=HANG_S, env={**os.environ, "TZ": zone})
        want = [f"Sent {w}" for w in (*want, "27 Dec, 16:16", "2026-13-40 16:16")]
        got = json.loads(r.stdout) if not r.returncode and r.stdout else [r.stderr[:300]] * 2
        if got[0] != [want]:
            errs.append(f"「打印」页在 {zone} 看：时间应为 {want}，读到 {got[0]}")
        if got[1] != past_:
            errs.append(f"「打印」页的「History」在 {zone} 看：应为 {past_}，读到 {got[1]}")
    return tuple(errs)


PEOPLE_STEPS = r"""
    if (what === "asks") out.push([...new Set(gets.filter((u) => u.includes(arg)))]);   // 读过哪些地址
    if (what === "block") { const e = inside(body).find((x) => x.className.startsWith("card") && x.textContent.startsWith(arg)); out.push(!e || gone(e) ? null : e.textContent.replace(/\s+/g, " ").trim()); }
    if (what === "holds") { const page = JSON.stringify([g.document.title, ...inside(body).map((e) => [e.own, e.kids.filter((k) => !(k instanceof El)), e.title, e.alt, e.value, e.src, e.href, e.attrs, e.dataset]), cams.map((o) => [o.info(), o.words])]); out.push(arg.filter((s) => page.includes(s))); }
    if (what === "count") out.push(inside(body).filter((x) => x.tag === arg && !gone(x)).length);
    if (what === "paras") out.push(inside(inside(body).find((x) => x.className.startsWith("card") && x.textContent.startsWith(arg))).filter((x) => x.tag === "p").map((x) => x.textContent));   // 这一块里分成几段
    if (what === "links") out.push(inside(body).filter((x) => x.tag === "a").map((x) => [x.textContent, x.href, x.target, x.rel]));
    if (what === "options") out.push(all.find((x) => x.attrs["aria-label"] === arg).kids.map((o) => [o.value, o.textContent]));
    if (what === "pressed") out.push(all.find((x) => x.tag === "button" && x.textContent === arg).attrs["aria-pressed"]);
    if (what === "sum") out.push(inside(body).find((x) => x.className === "top").kids.slice(1, 3).map((x) => x.textContent.replace(/\s+/g, " ")));
    if (what === "tools") { const e = inside(inside(body).find((x) => x.className === "top")).find((x) => x.className === "row"); out.push(!e || gone(e) ? null : e.textContent.replace(/\s+/g, " ").trim()); }      // 顶上那一行里的筛选
    if (what === "tips") out.push([...new Set(inside(body).filter((x) => x.title && !gone(x) && (!arg || x.textContent === arg)).map((x) => `${x.tag} ${x.textContent}: ${x.title}`))]);   // 悬停提示：写在哪个元素上，说什么
    if (what === "times") out.push(inside(body).filter((x) => !gone(x) && x.textContent.includes(arg) && !x.kids.some((k) => k instanceof El && k.textContent.includes(arg))).length);   // 这句话写了几处
"""
# 「人员」页上两段最容易写错的话：不是管理员的人看到的「本站会记下什么」，和活动上面那一句。都要对得上 farm.py 真做的事；下面 CASES 里拿它们换回旧话
RECORD = ("你在这里送文件、开始或停止打印、改设置时，会记下你的名字和时间；来访和最近打开本站的时间也会记。一起记下的还有涉及的文件、打印机和设置，以及你所在的用户组。\n在网页上，这些记录只有管理员能看；"
          "维护本站的人接入的自动程序，也能读到来访和操作。文件是谁送的、打印是谁开始的，总览上会写出来，能进本站的人都看得到。",
          "When you send a file, start or stop a print, or change a setting here, your name and the time are recorded. So are your visits and the last time you had this site open. The file, printer or setting involved "
          "and the groups your account is in are recorded too.\nOn this website, only administrators can see these records; automated programs set up by the people who run this site can also read visits and actions. "
          "The overview shows who sent each file and who started each print, and everyone who can enter this site can see that.")
LISTED = ("这里列的是来访，和开始、停止打印、改设置这类操作。光看页面不会列在这里，但会更新「最近来过」的时间。「已受理」只表示网站收下了，不等于打印机已经办成。",
          "This lists visits, and actions such as starting or stopping a print or changing a setting. Just viewing a page isn't listed, but it does update that person's \"Last visit\" time. "
          "\"Accepted\" only means the website took the request, not that the printer did it.")


def people_js() -> str:
    """PAGES_JS 加上「人员」页要用的几步：记下读过的地址，回得慢的应答，看页面上任何一处写着什么（摄像头画面上叠的字也算；dark 的时候一直没有画面）。"""
    js = PAGES_JS
    for old, new in (("  const all = [], ", "  const gets = [], all = [], "), ('o.say(data.dim || (o.path && data.dead) ? o.words.none : "")', 'o.say(data.dark ? o.words.none : "")'),
                     ("    fetch: async (url, how = {}) => {\n", "    fetch: async (url, how = {}) => {\n      gets.push(url);\n"),
                     ("framed = false })", "framed = false, nosy = false })"), ('vm.runInNewContext(files["loft-pages.js"], g);', 'vm.runInNewContext(files[nosy ? "nosy.js" : "loft-pages.js"], g);'),
                     ('    if (what === "wait") await wait(arg);\n', '    if (what === "wait") await wait(arg);' + PEOPLE_STEPS)):
        assert js.count(old) == 1, old
        js = js.replace(old, new)
    return js


@once
def people_errors(pages: str, css: str, farm: str, api: str, launcher: str) -> tuple:
    """总览上的人名、「只看我的」，和「人员」页：墙上一个人名也没有；筛得对；只给管理员的不给别人；每个操作、每个用户组都说得出叫法；
    打印机的短名，页面算的和 launcher.py 记进活动的是同一个。"""
    ann, bo, evil = "Ann Example", "Bo Example", "<img src=x onerror=alert(1)>"
    rule = re.search(r"(?m)^def short\(name\):\n(?:    .*\n)+", launcher)
    if not rule:
        return ("layer/launcher.py: 找不到 short()，没法核对打印机的短名",)
    names = {"re": re}
    exec(rule.group(0), names)  # noqa: S102  launcher.py 里算短名的那一段，原样拿来
    slug = names["short"]
    at = lambda s: time.strftime("%Y-%m-%d %H:%M", time.localtime(s))  # noqa: E731  页面上写的是看页面的人那里的时间
    utc = lambda s: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(s))  # noqa: E731  服务端给的写法
    one, two, three = 1798247100, 1798263300, 1798254000
    then = at(1767323040)[5:]
    status = {"connection": "online", "state": "printing", "busy_with": None, "fans": [], "errors": [], "filament": [], "temps": [],
              "job": {"name": "run", "file_name": "run.gcode", "progress_pct": 5, "layer": 3, "total_layers": 90, "remaining_s": 7200, "elapsed_s": 600}}
    printers = [{"id": "p", "name": "Left Kobra S1", "host": "h", "by": ann, "status": status}, {"id": "q", "name": "Right Kobra S1", "host": "h", "by": bo, "status": {**status, "state": "finished"}}]
    sent = [{"kind": "job", "job": n, "model": f"{n}.gcode", "sent_by": who, "printed": [], "values": {"print_time": "1h 0m"}, "filaments": []} for n, who in (("f1", ann), ("f2", bo), ("f3", None))]
    past = [{"id": i, "printer_id": "x", "printer_name": "Left Kobra S1", "job": f"j{i}", "by": ann, "file_name": None, "result": "finished", "print_seconds": 60, "ended_at": utc(1767323040)} for i in range(1, 26)]
    me = {"name": ann, "admin": True, "groups": ["printer-admins", "example\\printer-admins", "example\\staff", "testers", "owners", "odd-group", "odder-group"]}
    base = {"/api/printers": printers, "/api/printers/p/panel": {"speeds": {}}, "/api/printers/q/panel": {"speeds": {}}, "/api/history": past[:3], "/api/history/summary": {"printers": []}, "/print/api/history": sent,
            "/print/api/targets": {}, "/print/api/projects": {}, "/api/photos": [], "/api/loft/me": me, "/api/loft/owners": {"jobs": {"1": ann, "2": bo}, "running": {"p": ann}}, "/print/api/senders": {"f1": ann, "f2": bo}}
    view = lambda steps, wall=False, **data: {"page": "overview", "wall": wall, "steps": [["wait", 1000], *steps], "data": {**base, **data}}  # noqa: E731
    lists, tidy = [["text", "Job queue"], ["text", "Recent"]], lambda run: {**run, "lang": "zh-CN"}  # noqa: E731
    row = lambda i, who="": f"j{i} Left {who}Finished 1 min {then}"  # noqa: E731
    everyone = ["Job queue 3 · 3 h 0 min in total f3 1 h 0 min f2 Sent by Bo Example 1 h 0 min f1 Sent by Ann Example 1 h 0 min",
                f"Recent prints {row(1, 'Ann Example ')} {row(2, 'Bo Example ')} {row(3)}"]
    cells = lambda used: ["Nozzle", "Bed", "Speed", "Light", used, "Part / aux fan", "Filament", "Part size", "Jobs so far", "Success rate"]  # noqa: E731  总览卡片下面那几格
    others = {"/api/loft/owners": {"jobs": {"1": bo}, "running": {}}, "/print/api/senders": {"f2": bo}}
    broken = {"status": 502, "body": {}}
    # 墙上每一种警报各来一台，都是有人开的，画面也都没有：警报那几句、摄像头画面上叠的字，也不许带出人名
    crowd = {"/api/printers": [*printers, *({"id": n, "name": n, "host": "h", "by": ann, "camera": {"kind": "h264"}, "status": {**status, **st}, **more} for n, st, more in (
        ("R1", {"state": "paused"}, {}), ("R2", {"connection": "offline", "last_seen_at": utc(1767323040)}, {}), ("R3", {"errors": [{"code": "7", "message": "jam"}]}, {}), ("R4", {"state": "error"}, {}),
        ("R5", {"state": "idle"}, {"plate": {"job": "cup", "result": "finished", "since": 1}})))], "dark": True}
    heard = {"en": ["R1: paused, needs someone", "R2: offline", "R3: 7 jam", "R4: the printer reports an error", "R5: Remove the finished part", "R1: no camera picture"],
             "zh-CN": ["R1：暂停中，等人处理", "R2：离线", "R3：7 jam", "R4：打印机报故障", "R5：请移走完成品", "R1：摄像头没有画面"]}
    runs = [
        *((f"挂墙屏（{lang}）：数据里到处是人名，墙上一个也没有，也没有「只看我的」；记人的几个地址读都不读", {**view([["wait", 40000], ["holds", ["Example", "Started by", "Sent by", "开始打印的人", " 送来", "由 ", "Mine only", "只看我的"]], ["asks", "/api/loft"], ["asks", "/senders"], ["holds", ["f1", "j1", *heard[lang]]]], True, **crowd), "lang": lang},
           [[], [], [], ["f1", "j1", *heard[lang]]]) for lang in ("en", "zh-CN")),
        ("挂墙屏：就算哪天又去读了那几个地址，写到墙上的那一步也还拦着", {**view([["asks", "/api/loft"], ["asks", "/senders"], ["holds", ["Example", "Started by", "Sent by", "Mine only"]]], True), "nosy": True},
         [["/api/loft/me", "/api/loft/owners"], ["/print/api/senders"], []]),
        ("总览：不是管理员的，人名和「只看我的」照样看得到，和「本站会记下什么」那一段说的一致", view([*lists, ["sees", "Mine only"], ["holds", ["Ann Example"]], ["click", "", "Mine only"], *lists], **{"/api/loft/me": {"name": bo, "admin": False, "groups": []}}),
         [*everyone, True, ["Ann Example"], "Job queue Mine only · 1 · 1 h 0 min in total f2 Sent by Bo Example 1 h 0 min", f"Recent prints Mine only {row(2, 'Bo Example ')}"]),
        ("总览：谁送来的、谁开打的，知道才写；正在打的那台写在参数里，没在打的不写", view([*lists, ["labels"], ["holds", ["Ann Example", "Started by"]], ["set", {"/api/printers": [{**printers[0], "status": {**status, "state": "finished"}}]}], ["wait", 6000], ["labels"]]),
         [*everyone, [*cells("Estimated use"), "Started by"], [ann, "Started by"], cells("Last job (estimate)")]),
        ("总览：不知道是谁开打的，就没有「开始打印的人」这一格", view([["labels"]], **{"/api/printers": [{**printers[0], "by": None}]}), [cells("Estimated use")]),
        ("总览：中文的人名", tidy(view([["text", "任务队列"], ["text", "最近打印记录"], ["labels"]])),
         ["任务队列 3 个 · 共 3 小时 0 分 f3 1 小时 0 分 f2 Bo Example 送来 1 小时 0 分 f1 Ann Example 送来 1 小时 0 分", f"最近打印记录 j1 Left Ann Example 已完成 1 分钟 {then} j2 Left Bo Example 已完成 1 分钟 {then} j3 Left 已完成 1 分钟 {then}",
          ["喷嘴", "热床", "速度模式", "灯光", "预计消耗", "模型 / 辅助风扇", "耗材", "零件尺寸", "打印次数", "成功率", "开始打印的人"]]),
        ("「只看我的」：只留自己的，标题旁写着正在筛；再点一下都回来", view([["pressed", "Mine only"], ["click", "", "Mine only"], ["pressed", "Mine only"], *lists, ["click", "", "Mine only"], ["pressed", "Mine only"], *lists]),
         ["false", "true", "Job queue Mine only · 1 · 1 h 0 min in total f1 Sent by Ann Example 1 h 0 min", f"Recent prints Mine only {row(1, 'Ann Example ')}", "false", *everyone]),
        ("「只看我的」：先筛再取最近 20 个，排在第 25 的那一次也要在", view([["click", "", "Mine only"], ["text", "Recent"]], **{"/api/history": past, "/api/loft/owners": {"jobs": {"25": ann}, "running": {}}}), [f"Recent prints Mine only {row(25, 'Ann Example ')}"]),
        ("「只看我的」：一个也没有时，说的是没有自己的，不是没有", view([["click", "", "Mine only"], *lists], **others),
         ["Job queue Mine only No waiting files with your name on them", "Recent prints Mine only No recent prints with your name on them"]),
        ("「只看我的」（中文）：同上", tidy(view([["click", "", "只看我的"], ["text", "任务队列"], ["text", "最近打印记录"]], **others)),
         ["任务队列 只看我的 等着打的文件里没有标着你名字的", "最近打印记录 只看我的 最近的打印里没有标着你名字的"]),
        *((f"总览（{lang}）：最近打印记录里人只写名字，停在这一条上说全：是谁开始的、点了看什么；不知道是谁的不说。任务队列也一样", {**view([["tips", "j1"], ["tips", "j3"], ["tips", "f1"], ["tips", "f3"]]), "lang": lang},
           [[f"button j1: j1\n{by}\n{see}"], [f"button j3: j3\n{see}"], [f"button f1: f1\n{sent_by}\n{go}"], [f"button f3: f3\n{go}"]])
          for lang, by, see, sent_by, go in (("en", "Started by Ann Example", "See the picture taken at the end", "Sent by Ann Example", "Open in the slicer"), ("zh-CN", "由 Ann Example 开始", "看打完时的照片", "Ann Example 送来", "在「切片」里打开"))),
        *((f"「只看我的」（{lang}）：悬停时说筛的是什么", {**view([["tips", word]]), "lang": lang}, [[f"button {word}: {tip}"]]) for lang, word, tip in
          (("en", "Mine only", "Show only files I sent and prints I started"), ("zh-CN", "只看我的", "只看我送来的文件和我开始的打印"))),
        *((f"「只看我的」：{path} 还没读到就不给按钮（不然「没有你的」是假话），读到了再出来", view([["sees", "Mine only"], ["set", {path: base[path]}], ["wait", 31000], ["sees", "Mine only"]], **{path: broken}), [False, True])
          for path in ("/api/loft/me", "/api/loft/owners", "/print/api/senders", "/api/history", "/print/api/history")),
        *((f"总览（{lang}）：两张清单还没回音写正在读取，没读到写没读到，都不能说成没有", {**view([["text", one_], ["text", other], ["wait", 20000], ["text", one_], ["text", other]], **{"/api/history": "hang", "/print/api/history": "hang"}), "lang": lang},
           [f"{one_} {waits}", f"{other} {waits}", f"{one_} {fails}", f"{other} {fails}"]) for lang, one_, other, waits, fails in (
            ("en", "Job queue", "Recent prints", "Loading…", "Couldn't load; it will retry"), ("zh-CN", "任务队列", "最近打印记录", "正在读取…", "没读到，会自动再试"))),
        *((f"总览：{path} 没读到时说「会自动再试」，就真的会：再读到了，清单自己出来", view([["text", title], ["set", {path: base[path]}], ["wait", 31000], ["text", title]], **{path: broken}), [f"{title} Couldn't load; it will retry", full])
          for path, title, full in (("/print/api/history", "Job queue", everyone[0]), ("/api/history", "Recent prints", everyone[1]))),
        ("总览：队列里写着是给哪台切的，名字里带括号的那台也认得出", view([["text", "Job queue"]], **{"/api/printers": [{**printers[1], "name": "Right (S1)"}], "/print/api/targets": {"f1": slug("Right (S1)")}, "/print/api/history": sent[:1]}),
         ["Job queue 1 · 1 h 0 min in total f1 Right (S1) Sent by Ann Example 1 h 0 min"]),
    ]

    events = [{"at": utc(two), "by": ann, "via": "web", "actor": None, "action": "print.start", "printer": "left-kobra-s1", "target": "cup.gcode", "detail": None, "reason": None, "ok": True},
              {"at": utc(three), "by": "bot", "via": "api", "actor": bo, "action": "print.stop", "printer": "old-one", "target": None, "detail": None, "reason": "spaghetti", "ok": False},
              {"at": utc(one), "by": "system", "via": "web", "actor": None, "action": "settings.change", "printer": None, "target": None, "detail": "POST /api/notify/rules", "reason": None, "ok": True}]
    folk = [{"name": ann, "admin": True, "groups": ["printer-admins", "example\\printer-admins", "owners", "team-dev"], "first_seen": utc(one), "last_seen": utc(two), "actions": 1240, "prints": 3},
            {"name": evil, "admin": False, "groups": ["guests", "odd-group"], "first_seen": utc(one), "last_seen": utc(three), "actions": 77, "prints": 0}]
    manage = "https://gateway.test/access"
    seen = lambda people=folk, link=manage, groups=("printer-admins", "example\\printer-admins"), open=False: {"people": people, "gate": {"groups": list(groups), "manage": link, "open": open}}  # noqa: E731
    site = {**base, "/api/loft/people": seen(), "/api/loft/activity": {"events": events}}
    page = lambda steps, **data: {"page": "people", "steps": [["wait", 1000], *steps], "data": {**site, **data}}  # noqa: E731
    refused = {"status": 403, "body": {"detail": "Only administrators can see this."}}
    locked = {"/api/loft/people": refused, "/api/loft/activity": refused, "/api/loft/me": {"name": bo, "admin": False, "groups": []}}
    cards, tables = [["block", w] for w in ("Signed", "Who can", "People who", "Recent")], [["count", "table"], ["count", "select"], ["count", "a"]]
    mine = "Signed in as Ann Example Administrator Your groups printer-admins staff testers owners odd-group odder-group"
    gate = ("Who can enter this site Everyone the sign-in gateway lets through can enter, start and stop prints, and change settings. Accounts in one of these groups are also administrators, who can see everyone's records: printer-admins "
            "Who can sign in, and who is in which group, is managed at the sign-in gateway. It can't be changed here.")
    link_, link_zh = "Manage who can enter (new tab)", "去管理谁能进（新标签页）"
    free = "Everyone the sign-in gateway lets through can enter, and counts as an administrator. Who can sign in, and who is in which group, is managed at the sign-in gateway. It can't be changed here."
    unlocked = ("This site has no sign-in: anyone who can open this address can do everything, including starting and stopping prints. All of it is recorded under the one name shown here, so you can't tell people apart. "
                "Use it only on your own computer or home network, and never put it on the internet. To tell people apart, put a sign-in gateway in front (see the README).")
    unlocked_zh = ("本站没有登录：能打开这个网址的人，什么都能做，包括开始和停止打印。操作都记在下面这个名字上，分不出是谁。 "
                   "所以只在自己的电脑或自己的局域网里用，不要放到公网上。要分清是谁，在前面加一个登录网关（见 README）。")
    lost, short = "Couldn't load this. It will retry shortly. If it keeps failing, reload the page: your sign-in may have expired.", "Couldn't load"  # 页顶一整句，各块一个短词
    heads, bysite = f"Recent activity {LISTED[1]}", "This site (automatic)"
    who, where = [["", "Everyone"], [ann, ann], [evil, evil], ["bot", "bot"], ["system", bysite]], [["", "All printers"], ["left-kobra-s1", "Left Kobra S1"], ["right-kobra-s1", "Right Kobra S1"], ["old-one", "old-one"]]
    cols = "When Who Printer What Result"
    table = (f"{cols} {at(two)} Ann Example Left Kobra S1 Start a print cup.gcode Accepted {at(three)} bot automated program the program says this was for Bo Example old-one Stop print Reason: spaghetti Not done "
             f"{at(one)} {bysite} — Change settings alerts Accepted")
    pick = f"Who Everyone Ann Example {evil} bot {bysite} Printer All printers Left Kobra S1 Right Kobra S1 old-one"
    act = lambda **e: {"/api/loft/people": seen([]), "/api/loft/activity": {"events": [{**events[2], "by": ann, **e}]}}  # noqa: E731  只有这一条活动
    plain = f"{heads} {cols} {at(one)} Ann Example —"
    asked = lambda *more: ["/api/loft/activity?limit=100" + m for m in more]  # noqa: E731
    odd = ("Left Kobra S1", "右边 Kobra (S1)", "Été_2 -- №5!", "３号机", "-Kobra-", "ΟΔΟΣ")
    calls = (("print.start", None, "开始打印", "Start a print"), ("print.pause", None, "暂停", "Pause"), ("print.resume", None, "继续", "Resume"), ("print.stop", None, "停止打印", "Stop print"),
             ("speed.set", None, "设速度模式", "Set the speed"), ("temperature.set", None, "设温度", "Set a temperature"), ("fan.set", None, "调风扇", "Set a fan"), ("light.set", None, "开关灯", "Switch the light"),
             ("light.set", "on", "开灯", "Light on"), ("light.set", "off", "关灯", "Light off"), ("plate.cleared", None, "点了「已取走」", "Mark the bed as clear"), ("file.send", None, "送文件", "Send a file"),
             ("file.upload", None, "上传文件", "Upload a file"), ("file.delete", None, "删除文件", "Delete a file"), ("ace.drying", None, "烘干耗材", "Dry the filament"), ("ace.drying", "start", "开始烘干耗材", "Start drying the filament"),
             ("ace.drying", "stop", "停止烘干耗材", "Stop drying the filament"), ("spool.change", None, "改耗材记录", "Change the filament records"), ("sign-in", None, "进站", "Visit"), ("other", None, "其它操作", "Something else"), ("other-site", None, "别的网站发来的请求", "A request from another website"),
             ("print.start", "request too long to read which printer", "开始打印 没认出是哪台打印机", "Start a print couldn't tell which printer"), ("settings.change", "PUT /api/x", "改设置 其它设置", "Change settings other settings"),
             ("settings.change", "PUT /api/notify", "改设置 提醒", "Change settings alerts"), ("settings.change", "PUT /api/printers", "改设置 打印机的登记与设置", "Change settings printer registration and settings"),
             ("settings.change", "PUT /print/api/x", "改设置 「打印」页", "Change settings the print page"), ("settings.change", "PUT /slicer/api/x", "改设置 「切片」页把文件送到哪里", "Change settings where the slicer sends files"))
    try:
        rules = {"__name__": "farm_for_people"}
        exec(compile(farm, "farm.py", "exec"), rules)  # noqa: S102  只有定义，不碰磁盘和网络
        deeds = {a for _, _, a, _ in rules["RULES"]} - {"control", "panel", "command"} | set(rules["PANEL"].values()) | set(rules["STOPS"].values()) \
            | set(re.findall(r'"([a-z]+\.[a-z]+)"', re.search(r"^ACTIONS = \{(.*?)\}", api, re.M | re.S).group(1))) | set(re.findall(r'"(sign-in)"', farm))
        unsure = re.search(r'^UNSURE = "([^"]+)"', api, re.M).group(1)      # 不知道办没办成时，后端注在内容末尾的那句
    except Exception as e:  # noqa: BLE001  后端改得读不出来了：别的测试会说清楚，这里只说这一条没查成
        return (f"layer/loft-pages.js: 读不出后端记哪些操作，没法核对叫法：{e!r}",)
    if len(deeds) < 15 or "sign-in" not in deeds:
        return (f"layer/loft-pages.js: 后端记的操作读得不全，没法核对叫法：{sorted(deeds)}",)
    runs += [
        ("人员：我是谁、谁能进、来过的人、最近的活动", page([["sum"], *cards, ["tools"], ["posts"]]),
         [["Visitors 2 Administrators 1", ""], mine, f"{gate} {link_}",
          "People who have been here \"Administrator\" and \"Administrator groups\" are as of each person's last visit and may have changed since. Name Administrator Administrator groups First visit on record Last visit Prints started here "
          f"Ann Example Yes printer-admins {at(one)} {at(two)} 3 {evil} No — {at(one)} {at(three)} 0", f"{heads} {table}", pick, []]),
        ("人员（中文）：四块都说中文", tidy(page([["sum"], *(["block", w] for w in ("当前登录", "谁能进", "来过的人", "最近的活动")), ["tools"]])),
         [["来过的人 2 管理员 1", ""], "当前登录 Ann Example 管理员 你的用户组 printer-admins staff testers owners odd-group odder-group",
          f"谁能进本站 过了登录网关的人都能进，也都能开始、停止打印和改设置。在下面任何一个用户组里的，还算管理员，看得到所有人的记录： printer-admins 谁能登录、谁在哪个组里，都在登录网关那边管，这一页改不了。 {link_zh}",
          f"来过的人 「管理员」和「管理员用户组」是每个人上次来时的情况，之后可能变了。 名字 管理员 管理员用户组 最早的记录 最近来过 从本站开始的打印 Ann Example 是 printer-admins {at(one)} {at(two)} 3 {evil} 否 — {at(one)} {at(three)} 0",
          f"最近的活动 {LISTED[0]} 时间 谁 打印机 做了什么 结果 "
          f"{at(two)} Ann Example Left Kobra S1 开始打印 cup.gcode 已受理 {at(three)} bot 自动程序 程序说是替 Bo Example 办的 old-one 停止打印 理由：spaghetti 没有执行 {at(one)} 本站（自动） — 改设置 提醒 已受理",
          pick.replace("Who Everyone", "谁 所有人").replace("Printer All printers", "打印机 所有打印机").replace(bysite, "本站（自动）")]),
        ("人员：同一个用户组带不带域名只写一次；别人的组只列决定谁是管理员的，别的一个也不露；操作了多少次不写", page([["count", "code"], ["times", "printer-admins"], ["holds", ["example", "owners", "team-dev", "guests", "odd-group", "1240", "77"]]],
          **{"/api/loft/me": {**me, "groups": []}}), [2, 2, []]),
        *((f"人员（{lang}）：要解释的栏和「没有执行」，悬停时说清楚；没办成的不加粗", {**page([["tips"]]), "lang": lang}, [tips]) for lang, tips in (
            ("en", ["th Administrator groups: Only the groups that decide who is an administrator", "th Prints started here: Prints this person started from this site that have ended, including any that failed or were stopped",
                    "td printer-admins: Only the groups that decide who is an administrator", "td 3: Prints this person started from this site that have ended, including any that failed or were stopped",
                    "td —: Only the groups that decide who is an administrator", "td 0: Prints this person started from this site that have ended, including any that failed or were stopped",
                    "span Not done: It was refused, or never sent."]),
            ("zh-CN", ["th 管理员用户组: 只列决定谁是管理员的用户组", "th 从本站开始的打印: 这个人从本站开始的打印，数的是已经结束的，没打成的也算", "td printer-admins: 只列决定谁是管理员的用户组", "td 3: 这个人从本站开始的打印，数的是已经结束的，没打成的也算",
                       "td —: 只列决定谁是管理员的用户组", "td 0: 这个人从本站开始的打印，数的是已经结束的，没打成的也算", "span 没有执行: 被拒绝了，或者没有发出去。"]))),
        *((f"人员（{lang}）：程序发的指令不知道办没办成（{action} {detail}）：写在结果那一栏，不把后端注的那句英文写出来，也不耽误认出是什么操作",
           {**page([["block", first], ["holds", ["outcome", unsure]], ["tips", result]], **act(via="api", action=action, detail=f"{detail}; {unsure}" if detail else unsure, ok=False)), "lang": lang}, [f"{top} {said} {result}", [], [f"span {result}: {tip}"]])
          for lang, first, top, result, tip, deeds_ in (
            ("en", "Recent", f"{plain[:-2]} automated program —", "Not known if it was done", "No clear answer came back: it may or may not have been done.",
             (("print.start", None, "Start a print"), ("light.set", "on", "Light on"), ("temperature.set", "nozzle 210", "Set a temperature Nozzle 210"))),
            ("zh-CN", "最近的活动", f"最近的活动 {LISTED[0]} 时间 谁 打印机 做了什么 结果 {at(one)} Ann Example 自动程序 —", "不确定有没有办成", "没有得到明确的答复：可能办成了，也可能没有。",
             (("print.start", None, "开始打印"), ("light.set", "on", "开灯"), ("temperature.set", "nozzle 210", "设温度 喷嘴 210")))) for action, detail, said in deeds_),
        *((f"人员（{lang}）：网页上点的没成，服务端只记了没成，分不出是被拒绝还是没等到答复：不能写成「没有执行」", {**page([["block", first], ["tips", result]], **act(action="print.start", detail=None, ok=False)), "lang": lang}, [f"{top} {result}", [f"span {result}: {tip}"]])
          for lang, first, top, result, tip in (
            ("en", "Recent", f"{plain} Start a print", "Not known if it was done", "It may have been refused, or no answer came back."),
            ("zh-CN", "最近的活动", f"最近的活动 {LISTED[0]} 时间 谁 打印机 做了什么 结果 {at(one)} Ann Example — 开始打印", "不确定有没有办成", "可能被拒绝了，也可能没等到答复。"))),
        *((f"人员（{lang}）：程序发的指令办成了，写「已受理」", {**page([["block", first], ["count", "td span"]], **act(via="api", action="light.set", detail="on", ok=True)), "lang": lang}, [f"{top} {said}", 0])
          for lang, first, top, said in (
            ("en", "Recent", f"{plain[:-2]} automated program —", "Light on Accepted"),
            ("zh-CN", "最近的活动", f"最近的活动 {LISTED[0]} 时间 谁 打印机 做了什么 结果 {at(one)} Ann Example 自动程序 —", "开灯 已受理"))),
        *((f"人员：网页上点的没成，带着说明的也一样：不能写成「没有执行」（{action} {detail}）", page([["block", "Recent"], ["tips", "Not known if it was done"]], **act(action=action, detail=detail, ok=False)),
           [f"{plain} {said} Not known if it was done", ["span Not known if it was done: It may have been refused, or no answer came back."]])
          for action, detail, said in (("light.set", "on", "Light on"), ("temperature.set", "nozzle 210", "Set a temperature Nozzle 210"))),
        *((f"人员（{lang}）：别的网站借浏览器发来、被挡下的，写明不是这个人做的，也没有办成", {**page([["block", first], ["tips", result]], **act(action="other-site", detail=None, ok=False)), "lang": lang}, [f"{top} {result}", [f"span {result}: {tip}"]])
          for lang, first, top, result, tip in (
            ("en", "Recent", f"{plain} A request from another website", "Blocked", "A page of another website tried to use this browser to change something here. Nothing was changed."),
            ("zh-CN", "最近的活动", f"最近的活动 {LISTED[0]} 时间 谁 打印机 做了什么 结果 {at(one)} Ann Example — 别的网站发来的请求", "已挡下", "另一个网站的页面想借你的浏览器操作本站，没有让它办成。"))),
        ("人员：来访没有办没办成，结果那一栏是一道横线", page([["block", "Recent"]], **act(action="sign-in", detail=None)), [f"{plain} Visit —"]),
        ("人员：不是管理员，说清楚记了他什么、谁看得到；没有表、没有筛选、没有链接、没有别人的名字，也不说成没读到", page([["block", "Signed"], ["block", "What this"], *cards[1:], *tables, ["holds", [ann, evil, "cup.gcode", "printer-admins", manage, "Not an administrator"]], ["sum"], ["wait", 31000], ["sum"], ["tools"]], **locked),
         ["Signed in as Bo Example Your groups No groups were found for your account", "What this site records " + RECORD[1].replace("\n", " "), None, None, None, 0, 0, 0, [], ["", ""], ["", ""], None]),
        *((f"人员：两个只给管理员的地址，只有 {path} 不给看、另一个答了：照样当不是管理员，答了的那份也不露出来", page([["block", "What this"], *cards[1:], *tables, ["holds", [ann, evil, "cup.gcode", "printer-admins", manage]], ["sum"]], **{path: refused, "/api/loft/me": locked["/api/loft/me"]}),
           ["What this site records " + RECORD[1].replace("\n", " "), None, None, None, 0, 0, 0, [], ["", ""]]) for path in ("/api/loft/people", "/api/loft/activity")),
        ("人员（中文）：不是管理员", tidy(page([["block", "当前登录"], ["block", "本站会记下什么"], ["block", "谁能进"], ["count", "table"]], **{**locked, "/api/loft/me": {"name": bo, "admin": False, "groups": ["staff"]}})),
         ["当前登录 Bo Example 你的用户组 staff", "本站会记下什么 " + RECORD[0].replace("\n", " "), None, 0]),
        *((f"人员（{lang}）：「本站会记下什么」分两段：先说记什么，再说谁看得到", {**page([["paras", title]], **locked), "lang": lang}, [text.split("\n")]) for lang, title, text in (("zh-CN", "本站会记下什么", RECORD[0]), ("en", "What this", RECORD[1]))),
        ("人员：开着页面时被移出管理员，已经读到的人名也收起来；又加回来了，都再出来", page([["set", {"/api/loft/people": refused, "/api/loft/activity": refused}], ["wait", 21000], ["holds", [evil, "cup.gcode", "printer-admins", manage]], ["block", "People who"], ["block", "Who can"], ["count", "table"],
          ["set", {"/api/loft/people": seen(), "/api/loft/activity": {"events": events}}], ["wait", 21000], ["block", "What this"], ["block", "Who can"], ["count", "table"]], **{"/api/loft/me": {**me, "groups": []}}), [[], None, None, 0, None, f"{gate} {link_}", 2]),
        ("人员：还没回音写正在读取，没读到写没读到，两句不能混", page([*cards, ["sum"], ["tools"]], **{k: "hang" for k in ("/api/loft/me", "/api/loft/people", "/api/loft/activity")}),
         ["Signed in as Loading…", "Who can enter this site Loading…", "People who have been here Loading…", f"{heads} Loading…", ["Loading…", ""], None]),
        ("人员：读不到：怎么办只在顶上写一次，不再另说停在几点；没读到的那几块各写一句「没读到」", page([*cards, ["count", "table"], ["sum"], ["times", "reload the page"], ["wait", 60000], ["sum"], ["tools"]], **{k: broken for k in ("/api/loft/me", "/api/loft/people", "/api/loft/activity", "/api/printers")}),
         [f"Signed in as {short}", f"Who can enter this site {short}", f"People who have been here {short}", f"{heads} {short}", 0, [lost, ""], 1, [lost, ""], None]),
        *((f"人员：只有 {path} 没读到，顶上也要说怎么办；读到了就不说了", page([["sum"], ["set", {path: site[path]}], ["wait", 21000], ["sum"]], **{path: broken}), [[lost, ""], ["Visitors 2 Administrators 1", ""]]) for path in ("/api/loft/me", "/api/loft/people", "/api/loft/activity")),
        ("人员（中文）：读不到", tidy(page([["sum"], ["block", "来过的人"], ["times", "刷新页面"]], **{"/api/loft/people": broken})), [["没读到，过一会儿会自动再试。一直这样的话，刷新页面：登录可能过期了。", ""], "来过的人 没读到", 1]),
        *((f"人员（{lang}）：过了登录网关，但网关没有送来可用的名字：说该去查什么，不说登录过期", {**page([["sum"], ["times", old]], **{k: {"status": 401, "body": {"detail": "Sign in first.", "why": "nameless"}} for k in ("/api/loft/me", "/api/loft/people", "/api/loft/activity")}), "lang": lang}, [[said, ""], 0])
          for lang, old, said in (("en", "expired", "The sign-in gateway didn't tell this site who you are. See \"Sign-in with a gateway\" in the README: check the headers it sends, and MAIL_DOMAIN."),
                                  ("zh-CN", "过期", "登录网关没有告诉本站你是谁。请看 README「前面放一个登录网关」一节，检查网关送来的请求头和 MAIL_DOMAIN。"))),
        ("人员：读到过、后来断了：表还在，上面说停在什么时候", page([["set", {"/api/loft/people": broken}], ["wait", 60000], ["count", "table"], ["sum"]]), [2, ["Visitors 2 Administrators 1", f"No new data since {time.strftime('%H:%M:%S', time.localtime(1.8e9))}"]]),
        ("人员：谁也没来过、什么也没发生", page([["block", "People who"], ["block", "Recent"], ["tools"], ["count", "table"]], **{"/api/loft/people": seen([]), "/api/loft/activity": {"events": []}}),
         ["People who have been here No visits yet", f"{heads} No activity yet", "Who Everyone Printer All printers Left Kobra S1 Right Kobra S1", 0]),
        ("人员（中文）：谁也没来过", tidy(page([["block", "来过的人"]], **{"/api/loft/people": seen([])})), ["来过的人 还没有来访记录"]),
        ("人员：按人、按打印机筛是重新去问服务端；一条也没有时说的是没有符合的；能选的人和打印机，活动里见过的也算",
         page([["options", "Who"], ["options", "Printer"], ["slide", "Who", evil], ["asks", "/activity"], ["set", {"/api/loft/activity": {"events": []}}], ["slide", "Who", ann], ["slide", "Printer", "left-kobra-s1"], ["asks", "/activity"], ["block", "Recent"], ["tools"], ["options", "Who"]]),
         [who, where, asked("", "&by=%3Cimg+src%3Dx+onerror%3Dalert%281%29%3E"), asked("", "&by=%3Cimg+src%3Dx+onerror%3Dalert%281%29%3E", "&by=Ann+Example", "&by=Ann+Example&printer=left-kobra-s1"),
          f"{heads} No activity matches this filter", pick, who]),
        ("人员：筛「本站（自动）」，问服务端时用的是它记的名字", page([["slide", "Who", "system"], ["asks", "/activity"]]), [asked("", "&by=system")]),
        ("人员：换了筛选，先前那一批回得晚，不能盖掉新的", page([["set", {"/api/loft/activity": {"slow": 5000, "status": 200, "body": {"events": events}}}], ["slide", "Who", "bot"], ["set", {"/api/loft/activity": {"events": events[1:2]}}], ["slide", "Who", ann], ["wait", 9000], ["holds", ["cup.gcode", "spaghetti"]]]),
         [["spaghetti"]]),
        ("人员：顶上写着这是哪一页；满 100 条，说明只列了最近的", page([["holds", ["People and access", "Only the latest 100 are listed"]], ["set", {"/api/loft/activity": {"events": events[:1] * 99}}], ["wait", 21000], ["holds", ["Only the latest"]]], **{"/api/loft/activity": {"events": events[:1] * 100}}), [["People and access", "Only the latest 100 are listed"], []]),
        ("人员：看谁是管理员的链接用服务端给的地址，在新标签页打开", page([["links"]]), [[[link_, manage, "_blank", "noopener"]]]),
        *((f"人员：{link!r} 不是网址，不做成链接", page([["links"], ["block", "Who can"]], **{"/api/loft/people": seen(link=link)}), [[], gate]) for link in ("javascript:alert(1)//https://x", "", None)),
        ("人员：外面来的字只当文字：名字里写了标签，不会变成图片", page([["count", "img"], ["holds", [evil]]]), [0, [evil]]),
        ("人员：没有写哪些用户组是管理员：说清楚过了网关的都算管理员", page([["block", "Who can"]], **{"/api/loft/people": seen([], groups=())}), [f"Who can enter this site {free} {link_}"]),
        ("人员：没有登录：说清楚谁都能开打、分不出是谁、不要放到公网上；不列用户组，也没有去网关那边的链接", page([["block", "Signed"], ["block", "Who can"], ["count", "code"], ["count", "a"]],
          **{"/api/loft/me": {"name": "owner", "admin": True, "groups": [], "open": True}, "/api/loft/people": seen([], groups=(), open=True)}), ["Signed in as owner Administrator", f"Who can enter this site {unlocked}", 0, 0]),
        ("人员（中文）：没有登录", tidy(page([["block", "当前登录"], ["block", "谁能进"]], **{"/api/loft/me": {"name": "owner", "admin": True, "groups": [], "open": True}, "/api/loft/people": seen([], groups=(), open=True)})),
         ["当前登录 owner 管理员", f"谁能进本站 {unlocked_zh}"]),
        *((f"人员（{lang}）：后端记的每一种操作都有叫法，不写成「其它操作」，也不露出程序里的名字", {**page([["holds", [*sorted(deeds - {"sign-in"}), "Something else", "其它操作"]]], **{"/api/loft/activity": {"events": [{**events[0], "action": a, "target": None} for a in sorted(deeds)]}}), "lang": lang}, [[]]) for lang in ("en", "zh-CN")),
        *((f"人员：{action} {detail}：认不出的操作只说「其它操作」，认不出改的是哪一块就说「其它设置」；网站内部的地址不写出来", page([["block", "Recent"]], **act(action=action, detail=detail)), [f"{plain} {said} Accepted"]) for action, detail, said in (
            ("new.thing", "PUT /api/x", "Something else"), ("other", "POST /api/x/y", "Something else"), ("other", "wiggle", "Something else"), ("settings.change", "PUT /api/x", "Change settings other settings"),
            ("temperature.set", "nozzle 210", "Set a temperature Nozzle 210"), ("print.start", "request too long to read which printer", "Start a print couldn't tell which printer"))),
        *((f"人员（{lang}）：每一种操作、每一块设置的叫法；说反了（开灯和关灯、暂停和继续）、说成别的都不行", {**page([["block", title]], **{"/api/loft/people": seen([]), "/api/printers": [], "/api/loft/activity": {"events": [
            {**events[0], "action": c[0], "detail": c[1], "target": None, "printer": None} for c in calls]}}), "lang": lang},
           [f"{top} " + " ".join(f"{at(two)} Ann Example — {c[i]} {'—' if c[0] == 'sign-in' else ok}" for c in calls)]) for lang, i, title, top, ok in (
            ("zh-CN", 2, "最近的活动", f"最近的活动 {LISTED[0]} 时间 谁 打印机 做了什么 结果", "已受理"), ("en", 3, "Recent", f"{heads} {cols}", "Accepted"))),
        ("人员（中文）：空着的几块、只列了一部分，怎么说", tidy(page([["holds", ["人员与权限", "没有读到你的用户组", "只列出最近的 100 条"]], ["set", {"/api/loft/activity": {"events": []}}], ["wait", 21000], ["holds", ["还没有活动记录"]], ["slide", "谁", ann], ["holds", ["没有符合这个条件的活动"]]],
          **{"/api/loft/me": {**me, "groups": []}, "/api/loft/activity": {"events": events[:1] * 100}})), [["人员与权限", "没有读到你的用户组", "只列出最近的 100 条"], ["还没有活动记录"], ["没有符合这个条件的活动"]]),
        ("人员：筛打印机用的短名，和活动里记的（launcher.py 的 short()）一字不差：中文、重音字母、结尾的括号、下划线、连着的符号；一个字母也没有的名字没有短名，不占「所有打印机」那一项",
         page([["options", "Printer"]], **{"/api/printers": [{**printers[0], "name": n} for n in (*odd, "(!)")], "/api/loft/activity": {"events": []}}), [[["", "All printers"], *([slug(n), n] for n in odd)]]),
    ]
    r = subprocess.run(["node", "-e", people_js()], input=json.dumps([{"loft-pages.js": pages, "nosy.js": pages.replace("...(wall ? [] : [", "...(false ? [] : [", 1)}, [r for _, r, _ in runs]]), capture_output=True, text=True, timeout=HANG_S)
    if r.returncode or not r.stdout:
        return (f"layer/loft-pages.js: 脚本跑不起来：{r.stderr[:300]}",)
    errs = [f"layer/loft-pages.js: {what}：应为 {w}，读到 {g}" for (what, _, w), g in zip(runs, json.loads(r.stdout)) if g != w]
    raw = re.findall(r"innerHTML|outerHTML|insertAdjacentHTML|setHTML|srcdoc|document\.write|createContextualFragment|DOMParser", pages)
    if raw:
        errs.append(f"layer/loft-pages.js: 文字一律走 textContent：任务名、人名都是外面来的，写成标签就会被执行。读到 {raw[0]}")
    return (*errs, *(f"layer/loft-pages.css: {e}" for e in people_look(css_rules(css))))


def people_look(rules: list) -> list:
    errs, has = [], lambda want, **d: [m for m, sel, got in rules if want in css_list(sel) and all(got.get(k.replace("_", "-")) == v for k, v in d.items())]  # noqa: E731
    mouse, finger = ([i for i, (m, sel, d) in enumerate(rules) if m == media and "select" in css_list(sel) and "min-height" in d] for media in ("", "(pointer: coarse)"))
    if [rules[i][2]["min-height"] for i in mouse] != ["var(--ctl-h)"] or [rules[i][2]["min-height"] for i in finger] != ["44px"] or finger[0] < mouse[0]:
        errs.append("「人员」页的两个筛选框：用鼠标时和别的按钮一样高（var(--ctl-h)），手指点的屏幕上 44px；后一条要排在后面才压得过")
    if not all(ms and all("max-width" in m for m in ms) for ms in (has("td", display="grid"), has("td::before", content="attr(data-label)"))):
        errs.append("手机上「人员」页的表要收成一块一块，每个值前面写出它是哪一栏（data-label）。只收了一半，就看不出哪个数是什么")
    if not all(ms and all("max-width" in m for m in ms) for ms in (has("thead", position="absolute", width="1px", height="1px", overflow="hidden", clip_path="inset(50%)", white_space="nowrap"),)) or has("thead", display="none"):
        errs.append("手机上「人员」页的表头要收成看不见的一个点（不占地方，读屏软件照样读），嵌在标签栏里、单独打开都一样：每个值前面已经写着栏名。少了哪一样，都会占掉一行，或者把页面撑宽")
    if not all(has(want, overflow_wrap="anywhere") for want in (".me b", "td", ".did span", "code")) or not has("td:last-child", overflow_wrap="normal"):
        errs.append("「人员」页：人名、「替谁办的」、打印机名、文件名、用户组的名字再长也要能断行，不能把页面撑宽（只写 td b 的话，360 宽、80 个字的「替谁办的」横着多出 450px）；"
                    "最后一栏只有短词，不许断：不然别的栏一长，「Accepted」就从中间断开")
    cols = [(m, sel, d["grid-template-columns"]) for m, sel, d in rules if sel in ("td", ".body", '[data-page="people"] .printers') and "grid-template-columns" in d]
    if {("", ".body"), ("", '[data-page="people"] .printers'), ("(max-width: 899px)", "td")} - {(m, sel) for m, sel, _ in cols} \
            or [1 for *_, v in cols if not re.search(r"(^| )minmax\(0, 1fr\)$|^repeat\(2, minmax\(0, 1fr\)\)$", v)]:
        errs.append(f"「人员」页放内容的那几列都要写明 minmax(0, 1fr)：写成 max-content 之类，列宽就跟着最长的那个名字走，手机上横着滚：{cols}")
    if [d[k] for _, sel, d in rules if "table" in css_list(sel) for k in ("width", "min-width") if k in d] != ["100%"]:
        errs.append("「人员」页的表和卡片一样宽（width: 100%），不能写死宽度：写死 1400px，窄一点的窗口就要横着滚")
    if not has(".row > .row", min_width="0", max_width="100%") or not has("select", min_width="0", max_width="100%"):
        errs.append("「人员」页的筛选框：最长的一项（程序名可以有 64 个字）不能把手机上的页面撑宽。框和框外面那一层都要许它缩（min-width: 0、max-width: 100%），少一处就缩不了")
    wraps = [(sel, d["flex-wrap"], m) for m, sel, d in rules if ".list li" in sel and "flex-wrap" in d]
    if wraps != [(".in-shell .list li", "wrap", ""), ('.in-shell [data-page="overview"] .list li', "nowrap", "(min-width: 2400px) and (min-aspect-ratio: 21 / 10)")]:
        errs.append(f"总览的清单写了人名，一行放不下时要能换行，任务名才不会被挤没（只有带鱼屏那一栏够宽，写明不换行）；挂墙屏没有人名，那边不许换行（放得下几行是数过的）：{wraps}")
    leaks = [(sel, k, d[k]) for _, sel, d in rules for part in css_list(sel) if part.startswith((".list li", ".wall .list li")) for k in ("flex", "flex-basis", "min-width", "max-width", "overflow-wrap") if d.get(k, "0") not in ("0", "1", "none")]
    if leaks or not has(".in-shell .list li > :is(b, .open)", flex_basis="9rem") or not has(".in-shell .list li > span", max_width="100%", overflow_wrap="anywhere"):
        errs.append(f"总览清单里给人名留的宽度（任务名起步 9rem，后面几项最宽 100%）只写给有人名的那一边（.in-shell）；漏到挂墙屏上，任务名就被撑开、后面几项被顶出去：{leaks}")
    return errs


TABS_EN = {"overview": "Overview", "floor": "Printers", "slicer": "Slicer", "print": "Print", "control": "Control", "people": "People"}  # 页签在英文界面里的名字；PF_APPS 里多一个页，这里和 loft.js 都要多一个
HOME_JS = WORDS_IN + r"""
// 在 node 里原样跑 loft.js：上游首页、「切片」页的那个框、网络、时钟都是假的
const vm = require("vm"), [source, scripts, runs] = JSON.parse(require("fs").readFileSync(0, "utf8"));
async function run({ steps, address = {}, data = {} }) {
  const loftWords = wordsOf(scripts, data.lang || "en", "floor"), seen = (html) => html.split(/(<[^>]*>|[|=])/).map((t) => loftWords.read(t) ?? t).join("");      // 人看到的字：写成英文的，词表在画出来之前换掉
  let now = 1.8e12, timers = [], n = 0, page = null, picked = null, library = {}, reads = 0, notices = data.notices || 0, loading = 0, clicked;
  const told = [], opened = [], out = [], mine = data.apps || [];                                                  // mine：PF_APPS 里的 [地址, 名字]
  let gap = "", chips = [], notes = [];                // 上游量出来的滚动条那一条宽；「切片」页上写着料槽号的几个色块；它送完文件之后的那几句话
  const later = (f, ms = 0, again = 0) => { timers.push({ at: now + ms, f, again, id: ++n }); return n; };
  const blank = () => ({ style: {}, setAttribute() {}, addEventListener() {}, after() {}, remove() {} });
  class Clock extends Date { static now() { return now; } }
  // 上游的标签栏：Floor 那个页签写在网页里；手机上用的下拉框是它读完页签清单才填的
  let scheme = "light";
  //   和浏览器一样：写字（哪怕写的是同一个字）、写提示都算一次改动，盯着的人会被叫醒；回调里再改，就再叫醒一轮
  const seg = { ...blank(), kids: [] }, pick = { ...blank(), kids: [] }, frames = { ...blank(), kids: [] }, watchers = [], woken = new Set();
  const boxes = { "#modeSeg": seg, "#modePick": pick, "#appsHost": frames };                                  // 页签、手机上的下拉框、装着别的页的框
  class Watcher { constructor(f) { this.f = f; } observe(e, how = {}) { watchers.push({ f: this.f, e, how }); } }
  const changed = (e, deep, kind = "childList") => { for (const w of watchers) if (w.e === e && w.how[kind] && (!deep || w.how.subtree)) woken.add(w); };   // deep：变的是里面某个元素，要 subtree 才看得到
  const deliver = () => {
    for (let round = 0; woken.size; round++) {
      if (round >= 20) throw new Error("MutationObserver 的回调自己触发自己，停不下来：浏览器里这一页会卡死");
      const now = [...woken];
      woken.clear();
      for (const w of now) w.f([]);
    }
  };
  const label = (box, text, more) => {                 // 标签栏里的一个元素：字和提示都是写了就算改动
    let own = text, tip = more.title || "";
    return Object.defineProperties(more, { textContent: { get: () => own, set(v) { own = String(v); changed(box, true); } }, title: { get: () => tip, set(v) { tip = String(v); changed(box, true, "attributes"); } } });
  };
  const floor = label(seg, "Floor", { dataset: { mode: "floor" }, title: "PrintFloor" });
  seg.kids.push(floor);
  const every = (what) => what.split(",").flatMap((one) => { const [box, rest] = one.trim().split(" "), only = /="(.*)"/.exec(rest)?.[1]; return (boxes[box]?.kids || []).filter((e) => !only || (e.dataset.mode || e.value) === only); });
  const slicer = (path) => {                           // 「切片」页：1.5 秒时把草稿清单读完；它的 File 菜单按回车才打开
    const born = now, base = { click() { told.push("file chooser"); } }, input = Object.create(base), ended = data.stuck ? 0 : 1500;
    let menu = false;
    const it = { veils: [], input }, notice = notices-- > 0;
    const button = (textContent, act) => ({ textContent, click: () => act({}), dispatchEvent: act });
    const choose = () => { const box = Object.create(input); box.dispatchEvent = (e) => opened.push([e.type, box.files[0].name, box.files[0].text]); later(() => box.click(), 200); };
    const part = (value) => ({ memoizedProps: { label: "Printer", onPick() {}, value } }), other = { memoizedProps: { label: "Printer", value: "send dialog" } };
    it.sheets = [];
    it.printer = { dataset: {} };
    it.doc = { URL: `https://x${path}`, body: {}, head: { append: (e) => it.sheets.push([e.rel, e.href]) },
      // 组件树：容器上挂的那一份是旧的，现在的在 stateNode.current 里
      getElementById: (id) => (id === "root" && picked ? { __reactContainer$1: { ...part("p-old"), stateNode: { current: { memoizedProps: null, child: { memoizedProps: "text", sibling: { ...other, child: part(picked) } } } } } } : null), documentElement: { dataset: {}, append: (v) => it.veils.push(v), style: { sets: [], getPropertyValue: (k) => it.doc.documentElement.style[k] || "", setProperty(k, v) { this[k] = v; this.sets.push([k, v]); } } }, createElement: () => { const e = { ...blank(), remove() { it.veils = it.veils.filter((v) => v !== e); } }; return e; },
      querySelector: (what) => (what === 'button[aria-label="Printer"] .pk-name' ? (data.bare ? null : it.printer) : notice ? { click() { told.push("reload"); later(() => { page = slicer(path); }, 600); } } : null),
      querySelectorAll: (what) => (what === "[data-ink]" ? chips : what === '.send-dialog [role="status"] :is(h3, p)' ? notes : what === "button" ? [button("Filament", () => {}), button("File", (e) => { menu = e.type === "keydown" && e.key === "Enter"; })] : menu ? [button("Open project", () => {}), button("Open G-code…", choose)] : []) };
    it.win = { document: it.doc, location: { href: it.doc.URL, pathname: path }, fetch: async (what) => told.push(["sent", what]), HTMLInputElement: { prototype: input },
      DataTransfer: class { constructor() { this.files = []; this.items = { add: (f) => this.files.push(f) }; } }, Event: class { constructor(type) { this.type = type; } }, KeyboardEvent: class { constructor(type, o) { Object.assign(this, o, { type }); } },
      performance: { setResourceTimingBufferSize() {}, now: () => now - born, getEntriesByType: () => [{ name: "https://x/slicer/api/drafts", startTime: 1000, responseEnd: now - born >= ended ? ended : 0 }] } };
    return it;
  };
  const frame = { get contentDocument() { return page?.doc; }, get contentWindow() { return page?.win; }, set src(v) { page = slicer(v); } };
  const g = { loftWords, console, URL, encodeURIComponent, JSON, Date: Clock, navigator: { language: data.lang || "en" }, location: { hash: "", search: "", ...address }, history: { replaceState: (_a, _b, to) => told.push(to) },
    performance: { getEntriesByType: () => [{ type: address.type || "navigate" }] }, setInterval: (f, ms) => later(f, ms, ms), setTimeout: later, alert: (text) => told.push(text), CSS: { escape: String },
    AbortController: class { constructor() { this.signal = { stops: [], aborted: false }; } abort() { this.signal.aborted = true; this.signal.stops.forEach((f) => f()); } },
    AbortSignal: { any: (all) => ({ stops: { push: (f) => all.forEach((s) => s.stops.push(f)) } }), timeout(ms) { const s = { stops: [] }; later(() => s.stops.forEach((f) => f()), ms); return s; } },
    File: class { constructor(parts, name) { Object.assign(this, { name, text: parts.join("") }); } },
    fetch: async (url, how = {}) => {
      if (how.method) return told.push([how.method, url, how.body]);
      if (url === "/slicer/api/library") { reads += 1; if (!library) throw new Error("down"); return { json: async () => ({ document: { printers: Object.entries(library).map(([id, name]) => ({ id, name })) } }) }; }
      const [ms, status] = data[url.split("/").at(-2)];
      loading += 1;
      await new Promise((yes, no) => { how.signal?.stops.push(() => no(new Error("timeout"))); if (ms) later(yes, ms); }).finally(() => { loading -= 1; });
      return { ok: status === 200, status, blob: async () => `G ${url}` };
    },
    document: { documentElement: { style: { getPropertyValue: (k) => (k === "--sbw" ? gap : "") } }, currentScript: { src: "https://x/static/loft.js?v=1" }, createElement: blank, addEventListener: (what, f) => { if (what === "click") clicked = f; }, querySelector: (what) => (/slicer/.test(what) ? frame : null), querySelectorAll: every },
    MutationObserver: Watcher, $: (what) => boxes[what] || spot(what), esc: (v) => String(v).replace(/</g, "&lt;"), ACTIVE: new Set(["printing", "preparing", "paused"]), state: { printers: [] }, wall: { loops: new Map() }, api: async (...a) => told.push(a), pfShell: { open: (key) => { told.push(key); page ||= slicer("/slicer/"); }, apps: () => mine.map(([key, name]) => ({ key, name, full: name })) },
    pillText: () => "Idle", pillEl: () => "", ringEl: () => "ring", thumbEl() {}, openCamera() {}, startTile() {}, openPanel() {}, setCamFull() {}, camFullNow() {}, renderAll() {}, kv: (rows) => rows.map(([k, v]) => `${k}=${v ?? ""}`).join("|"), getComputedStyle: () => ({ colorScheme: scheme }) };
  // 写着任务名的几个地方，写法照抄上游 app.js（cardHTML、laneHTML、rowHTML、jobRow、openThumb、openWhy、renderDetails）
  const spots = {}, spot = (what) => (spots[what] ||= { ...blank(), title: "", textContent: "" }), named = (p) => p.status.job.name, one = (id) => g.state.printers.find((x) => x.id === id);
  if (!data.bare) Object.assign(g, {
    cardHTML: (p) => `<p class="job-name ">${g.esc(named(p))}</p>`, laneHTML: (p) => `<p class="ln-job">${g.esc(named(p))}</p>`,
    rowHTML: (p) => `<div class="lc lc-job" title="${g.esc(named(p))}">${g.esc(named(p))}</div>`, jobRow: (j, withPrinter) => `<span><b>${g.esc(j.job || "Unnamed job")}</b><br>${withPrinter ? j.printer_name : ""}</span>`,
    openThumb: (id) => { g.$("#thumbSub").textContent = named(one(id)) || "Current job"; }, openWhy: (id) => { g.$("#whyJob").textContent = `${named(one(id))} · 43%`; },
    renderDetails: () => { const p = one(g.state.detailsId); if (!p.same) g.$(".det-problem .muted").textContent = `${named(p)} · stopped at layer 3 of 90`; } });
  if (!data.bare) g.fmtTemp = (t) => { const cur = Math.round(t.current); return t.current == null ? "" : t.target ? `${cur}°<span class="tgt">/${Math.round(t.target)}°</span>` : `${cur}°`; };      // 照抄上游
  g.window = g;
  vm.runInNewContext(source, g);
  deliver();                                           // 脚本自己改的那一下，也会叫醒它自己
  const settle = () => new Promise((r) => setImmediate(() => setImmediate(r)));
  for (const [what, ...arg] of steps) {
    if (what === "wait") {
      const end = now + arg[0];
      for (await settle(); ; await settle()) {
        const next = timers.sort((a, b) => a.at - b.at || a.id - b.id)[0];
        if (!next || next.at > end) break;
        timers.shift();
        now = next.at;
        if (next.again) timers.push({ ...next, at: now + next.again });
        next.f();
      }
      now = end;
    }
    if (what === "open") g.loftSlicer(...arg);
    if (what === "go") page = slicer(arg[0]);
    if (what === "send") await page.win.fetch(...arg);
    if (what === "pick") picked = arg[0];
    if (what === "library") library = arg[0];
    if (what === "button") out.push(page.printer.dataset.loft || null);
    if (what === "reads") { out.push(reads); reads = 0; }
    if (what === "sheets") out.push(page.sheets);
    if (what === "look") out.push(page.doc.documentElement.dataset.loftTheme || null);
    if (what === "scheme") scheme = arg[0];           // 本站换了亮暗
    if (what === "gap") gap = arg[0];
    if (what === "room") out.push(page.doc.documentElement.style.sets.splice(0));
    if (what === "chips") chips = arg[0].map((c) => ({ style: { backgroundColor: c }, dataset: { ink: "light" } }));
    if (what === "notes") notes = arg[0].map((data) => ({ firstChild: data === null ? null : { data } }));
    if (what === "noted") out.push(notes.map((e) => e.firstChild?.data ?? null));
    if (what === "paint") chips[arg[0]].style.backgroundColor = arg[1];
    if (what === "inks") out.push(chips.map((e) => e.dataset.loftInk ?? null));
    if (what === "temps") out.push(arg[0].map(([current, target]) => g.fmtTemp({ current, target })));
    if (what === "tab") { floor.textContent = "Floor"; floor.title = "PrintFloor"; seg.kids = [floor, ...mine.map(([k, name]) => label(seg, name, { dataset: { mode: `app:${k}` } }))]; changed(seg, false); deliver(); }      // 上游（又）把页签上的字和提示写了一遍
    if (what === "again") { floor.textContent = "Floor"; floor.title = "PrintFloor"; deliver(); }      // 页签还是那几个，只把其中一个的字和提示重写了一遍：要盯到里面去才看得到
    if (what === "picker") { pick.kids = [["floor", "Floor"], ...mine.map(([k, name]) => [`app:${k}`, name])].map(([value, name]) => label(pick, name, { value, dataset: {} })); changed(pick, false); deliver(); }
    if (what === "frame") { frames.kids.push(label(frames, "", { dataset: { app: arg[0] }, title: mine.find(([k]) => k === arg[0])[1] })); changed(frames, false); deliver(); }      // 第一次点开一页，上游才放进来一个框，名字写在 title 里
    if (what === "tabs") out.push([seg, pick, frames].map((box) => box.kids.map((e) => [e.textContent, e.title])));
    if (what === "apps") out.push(g.pfShell.apps());
    if (what === "veil") out.push(page.veils.map((v) => v.textContent));
    if (what === "told") out.push(told.splice(0));
    if (what === "loading") out.push(loading);
    if (what === "opened") out.push(opened.splice(0));
    if (what === "restored") out.push(!Object.hasOwn(page.input, "click"));
    if (what === "card") { const p = { id: "p", ...arg[0] }; g.state.printers = [p]; out.push([g.pillText(p.status, true, p), g.ringEl(p.status).replace(/<[^>]*>/g, "|")].map(seen)); }
    if (what === "details") { Object.assign(g.state, { printers: [{ id: "q", status: {}, layer: "stock" }, { id: "p", status: { connection: "online" }, ...arg[0] }], detailsId: arg[0] ? "p" : null }); out.push(seen(g.kv(arg[1] || [["Address", "h"], ["Firmware", "2.7.2.7"], ["Fan", undefined]]))); }
    if (what === "names") {                            // 一个任务名，设备页上每一处写成什么样
      const p = { id: "p", printer_name: "P1", job: arg[0], status: { connection: "online", job: { name: arg[0] } } }, tip = (e) => [e.textContent, e.title];
      Object.assign(g.state, { printers: [p], detailsId: "p" });
      g.openThumb("p"); g.openWhy("p"); g.renderDetails(); p.same = true; g.renderDetails();      // 上游重画详情时，字没变就不重写
      out.push([g.cardHTML(p), g.laneHTML(p), g.rowHTML(p), g.jobRow(p, true), g.kv([["Job", g.esc(arg[0])], ["File", g.esc(arg[0])]]), tip(spot("#thumbSub")), tip(spot("#whyJob")), tip(spot(".det-problem .muted"))]);
    }
    if (what === "taken") { const b = { dataset: { loftTaken: "p" } }; await clicked({ target: { closest: () => b } }); }
  }
  return out;
}
Promise.all(runs.map((r) => run(r).catch((e) => [String(e.stack).slice(0, 300)]))).then((r) => process.stdout.write(JSON.stringify(r) + "\n", () => process.exit()));  // 写完了再退出，理由见 PLAYER_JS
"""


@once
def home_errors(source: str, *scripts: str) -> tuple:
    """layer/loft.js：先到哪一页、「切片」页的遮罩、从别的页打开文件、首页卡片上的提醒。"""
    status = {"connection": "online", "state": "idle", "busy_with": None}
    card = lambda result="finished", power=None, **kw: ["card", {"status": {**status, **kw}, "plate": result and {"result": result}, "power": power}]  # noqa: E731
    tabs = [a.split("|")[:2] for a in APPS.split(";") if "|" in a]
    start, ready, both = ["Starting the slicer…"], [["open", "p0", "", "P-1"], ["wait", 6000], ["told"]], [["veil"], ["opened"], ["told"]]
    firmware = lambda more: f"Address=h|Firmware=2.7.2.7{more}|Fan="  # noqa: E731
    firmware_cn = lambda more: f"地址=h|固件=2.7.2.7{more}|Fan="  # noqa: E731
    opening, went = lambda name: [f"Opening {name}…"], ["slicer"]  # noqa: E731
    got = lambda name: [["change", name, f"G /print/api/jobs/{name[0]}/file"]]  # noqa: E731
    runs = [
        *((f"打开网站先到总览（{a}）", {"steps": [["told"]], "address": a}, [to]) for a, to in (({}, ["#overview"]), ({"type": "reload"}, []), ({"hash": "#print"}, []), ({"search": "?x"}, []))),
        ("「切片」启动时盖住，准备好了才放开", {"steps": [["open", "p", "", "P-1"], ["wait", 300], ["veil"], ["wait", 3400], ["veil"], ["wait", 1000], *both]}, [start, start, [], [], ["#overview", *went]]),
        ("一直没准备好，一分钟后也放开", {"steps": [["open", "p", "", "P-1"], ["wait", 59000], ["veil"], ["wait", 2000], ["veil"]], "data": {"stuck": True}}, [start, []]),
        ("「切片」页的亮暗跟着本站走：本站换了它也换，换一页也还是", {"steps": [*ready, ["look"], ["scheme", "dark"], ["wait", 300], ["look"], ["go", "/slicer/"], ["wait", 900], ["look"], ["scheme", "light"], ["wait", 300], ["look"]]},
         [["#overview", *went], "light", "dark", "dark", "light"]),
        *((f"页签的名字（{lang}）：改的是字本身，鼠标停上去的提示也改；上游再写一遍、手机上的下拉框后填上、点开一页多出一个框，都跟着改（本来没有提示的，不给它加；框里不写字）；别处来要名字，给的也是这几个",
           {"steps": [["tabs"], ["tab"], ["tabs"], ["again"], ["tabs"], ["picker"], ["tabs"], ["frame", "slicer"], ["tabs"], ["apps"]], "data": {"lang": lang, "apps": tabs}},
           [[[floor], [], []], [row, [], []], [row, [], []], [row, picks, []], [row, picks, [["", called["slicer"]]]], [{"key": k, "name": called[k], "full": called[k]} for k, _ in tabs]])
          for lang, called in (("en", TABS_EN), ("zh-CN", {"floor": "设备", **dict(tabs)}))
          for floor in [[called["floor"]] * 2] for row in [[floor, *([called[k], ""] for k, _ in tabs)]] for picks in [[[t, ""] for t, _ in row]]),
        ("「切片」页每次载入都盖上我们的样式", {"steps": [*ready, ["sheets"], ["go", "/slicer/"], ["wait", 900], ["sheets"]]}, [["#overview", *went], [["stylesheet", "/static/loft-slicer.css?v=1"]], [["stylesheet", "/static/loft-slicer.css?v=1"]]]),
        ("「切片」页第二行右边让出的那一条，照上游给顶栏让的宽：变了才再写一次，换一页也有", {"steps": [["gap", "15px"], *ready, ["wait", 900], ["room"], ["gap", "0px"], ["wait", 900], ["room"], ["go", "/slicer/"], ["wait", 900], ["room"]]},
         [["#overview", *went], [["--loft-sbw", "15px"]], [["--loft-sbw", "0px"]], [["--loft-sbw", "0px"]]]),
        ("料槽号：底色偏亮的（橙、黄、白、浅灰）用黑字，深的照上游；颜色换了跟着换；认不出来的颜色不动", {"steps": [["chips", [f"rgb({c})" for c in ("242, 117, 78", "250, 204, 21", "255, 255, 255", "128, 128, 128", "26, 26, 26", "29, 78, 216", "200, 30, 40")] + ["", "red"]], *ready, ["inks"],
                    ["paint", 0, "rgb(20, 20, 20)"], ["paint", 4, "rgb(255, 255, 255)"], ["wait", 300], ["inks"]]},
         [["#overview", *went], ["dark", "dark", "dark", "dark", None, None, None, None, None], [None, "dark", "dark", "dark", "dark", None, None, None, None]]),
        *((f"「切片」页送完文件之后（{lang}）：它写的是可以开始了、到打印机屏幕上开始，其实文件在「打印」页，换成实情；别的话不动",
           {"steps": [*ready, ["notes", ["Uploaded to Left (ready to start) (ready to start)", "You can start the print right from your printer's screen.", "Upload canceled", "Uploaded to Left", None]], ["wait", 300], ["noted"], ["wait", 900], ["noted"]], "data": {"lang": lang}},
           [["#overview", *went], *[[title, text, "Upload canceled", "Uploaded to Left", None]] * 2])
          for lang, title, text in (("en", "Now on the Print tab, for Left (ready to start)", "Nothing is printing yet. Open the Print tab and press “Print …” to start it."),
                                    ("zh-CN", "已送到「打印」页，给 Left (ready to start)", "还没有开始打印。到「打印」页点「打印…」才开始。"))),
        ("设备页的温度写成「220/220 °C」「33 °C」，和别的几页一样；没有温度的还是空的", {"steps": [["temps", [[219.6, 220], [33.2, 0], [None, 0]]]]}, [['220<span class="tgt">/220 °C</span>', "33 °C", ""]]),
        ("打印机按钮上写出选的是哪一台：换了就跟着换，名字被人改了也跟上，读不到就还是上游的字",
         {"steps": [["library", {"a": "Left", "b": "Right"}], *ready, ["button"], ["pick", "a"], ["wait", 600], ["button"], ["pick", "b"], ["wait", 300], ["button"], ["reads"], ["wait", 20000], ["reads"], ["library", {"a": "Left", "b": "R 2"}], ["wait", 20000],
                    ["button"], ["pick", "new"], ["wait", 300], ["button"], ["library", None], ["wait", 4000], ["library", {"new": "Third"}], ["wait", 4000], ["button"], ["pick", None], ["wait", 300], ["button"]]},
         [["#overview", *went], None, "Left", "Right", 1, 0, "R 2", None, "Third", "Third"]),
        ("打印机按钮还没画出来（它在读清单）：不出错，遮罩照样放开", {"steps": [["pick", "a"], ["open", "p", "", "P-1"], ["wait", 300], ["veil"], ["wait", 5000], ["veil"]], "data": {"bare": True}}, [start, []]),
        ("误报浏览器太旧：替人点重新载入，最多两次", {"steps": [["open", "p", "", "P-1"], ["wait", 9000], ["veil"], ["told"]], "data": {"notices": 9}}, [[], ["#overview", *went, "reload", "reload"]]),
        ("第一次点文件就碰上误报：重新载入之后照样打开", {"steps": [["open", "a", "a.gcode"], ["wait", 9000], *both], "data": {"notices": 1, "a": [900, 200]}}, [[], got("a.gcode"), ["#overview", *went, "reload"]]),
        ("启动时连点两个：打开后点的", {"steps": [["open", "a", "a.gcode"], ["wait", 500], ["open", "b", "b.gcode"], ["wait", 9000], *both], "data": {"a": [100, 200], "b": [100, 200]}}, [[], got("b.gcode"), ["#overview", *went * 2]]),
        ("「切片」还没打开过就点了文件：等它准备好再放进去", {"steps": [["open", "a", "a.gcode"], ["wait", 3000], *both, ["wait", 5000], *both, ["restored"]], "data": {"a": [900, 200]}},
         [start, [], ["#overview", *went], [], got("a.gcode"), [], True]),
        ("读文件时盖住；又点了一个，先点的不再下载、也不能把后点的遮罩拿掉", {"steps": [*ready, ["open", "a", "a.gcode"], ["wait", 500], ["veil"], ["open", "b", "b.gcode"], ["wait", 300], ["loading"], ["wait", 1700], *both, ["wait", 5000], *both], "data": {"a": [900, 200], "b": [4000, 200]}},
         [["#overview", *went], opening("a.gcode"), 1, opening("b.gcode"), [], went * 2, [], got("b.gcode"), []]),
        ("读文件时又点了一个项目：文件不能放进那个项目", {"steps": [*ready, ["open", "a", "a.gcode"], ["wait", 500], ["open", "b", "b", "P-2"], ["wait", 3000], *both, ["wait", 5000], *both], "data": {"a": [1500, 200]}},
         [["#overview", *went], start, [], went * 2, [], [], []]),
        ("读文件时「切片」页自己换了一页：新一页启动时照样盖住", {"steps": [*ready, ["open", "a", "a.gcode"], ["wait", 500], ["go", "/slicer/"], ["wait", 1500], *both, ["wait", 5000], *both], "data": {"a": [900, 200]}},
         [["#overview", *went], start, [], went, [], [], []]),
        ("文件一直读不下来：三分钟后放开并说出来", {"steps": [*ready, ["open", "a", "a.gcode"], ["wait", 179000], ["veil"], ["wait", 3000], *both], "data": {"a": [0, 200]}}, [["#overview", *went], opening("a.gcode"), [], [], [*went, "a.gcode: timeout"]]),
        ("文件已经删了", {"steps": [*ready, ["open", "a", "a.gcode"], ["wait", 2000], *both], "data": {"a": [100, 404]}}, [["#overview", *went], [], [], [*went, "a.gcode: HTTP 404"]]),
        ("中文浏览器说中文", {"steps": [*ready, ["open", "a", "a.gcode"], ["wait", 500], ["veil"], card(), card("cancelled")], "data": {"a": [900, 200], "lang": "zh-CN"}},
         [["#overview", *went], ["正在打开 a.gcode…"], ["请移走完成品", "ring||请移走完成品||已取走||"], ["请清空打印板", "ring||请清空打印板||已取走||"]]),
        ("送去打印时记下出自哪个项目", {"steps": [*ready, ["send", "/slicer/api/jobs/9/send", {"method": "POST"}], ["send", "/slicer/api/jobs/9", {"method": "POST"}], ["told"]]},
         [["#overview", *went], [["POST", "/print/api/projects", '{"project":"P-1"}'], ["sent", "/slicer/api/jobs/9/send"], ["sent", "/slicer/api/jobs/9"]]]),
        ("板上有东西：提示，能点「已取走」", {"steps": [card(), card("cancelled"), card(None), ["told"], ["taken"], ["told"]]},
         [["Remove the finished part", "ring||Remove the finished part||Done, it's clear||"], ["Clear the print bed", "ring||Clear the print bed||Done, it's clear||"], ["Idle", "ring"], ["#overview"], [["POST", "/api/printers/p/plate"]]]),
        ("在打印、还不知道状态、忙着、离线、断电：不提示", {"steps": [card(state="printing"), card(state="unknown"), card(busy_with="calibrating / busy"), card(connection="offline"), card(power={"on": False})]},
         [["Idle", "ring"], ["Idle", "ring"], ["Calibrating / busy", "ring"], ["Idle", "ring"], ["Idle", "ring"]]),
        ("设备页的详情：固件号后面写明是哪一种，别的行不动；还不知道就和以前一样；没就绪的另起一行说，离线时不说；没有打开详情时（别处也用这个函数）不加",
         {"steps": [["details", {"layer": None, "klippy": None}], ["details", {"layer": "rinkhals"}], *(["details", {"layer": "rinkhals", "klippy": k}] for k, _, _ in NOT_READY), ["details", {"layer": "rinkhals", "klippy": "error", "status": {"connection": "offline"}}], ["details", {"layer": "stock"}],
                    ["details", {"layer": "stock"}, [["Firmware", ""]]], ["details", None]]},
         [firmware(""), firmware(" · Factory + Rinkhals (add-on software)"), *(firmware(f" · Factory + Rinkhals (add-on software)<br>{en}") for _, _, en in NOT_READY),
          firmware(" · Factory + Rinkhals (add-on software)"), firmware(" · Factory"), "Firmware=Factory", firmware("")]),
        ("中文：设备页的详情", {"steps": [["details", {"layer": "stock"}], *(["details", {"layer": "rinkhals", "klippy": k}] for k, _, _ in NOT_READY)], "data": {"lang": "zh-CN"}},
         [firmware_cn(" · 原厂"), *(firmware_cn(f" · 原厂 + Rinkhals（加装的软件）<br>{cn}") for _, cn, _ in NOT_READY)]),
        ("设备页：任务名开头的日期编号不写，停上去看得到全名；详情里 File 那一行是文件本来的名字；换成没有编号的，提示也不留着上一个的；只有编号的、别的数字开头的照原样；名字里的 < 照样转义",
         {"steps": [["names", n] for n in ("20261227-031624-cup v2", "2026-lamp", "20261227-031624-", "20261227-031624-a<b")]},
         [[f'<p class="job-name "{tip}>{to}</p>', f'<p class="ln-job"{tip}>{to}</p>', f'<div class="lc lc-job" title="{full}">{to}</div>', f"<span><b{tip}>{to}</b><br>P1</span>", f"Job=<span{tip}>{to}</span>|File={full}",
           [new, old if new != old else ""], [f"{new} · 43%", f"{old} · 43%" if new != old else ""], [f"{new} · stopped at layer 3 of 90", f"{old} · stopped at layer 3 of 90" if new != old else ""]]
          for old, new in (("20261227-031624-cup v2", "cup v2"), ("2026-lamp", "2026-lamp"), ("20261227-031624-", "20261227-031624-"), ("20261227-031624-a<b", "a<b"))
          for full, to in ((old.replace("<", "&lt;"), new.replace("<", "&lt;")),) for tip in (f' title="{full}"' if new != old else "",)]),
        ("任务里的调平也写成校准", {"steps": [card(state="preparing", job={"sub_state": "leveling"})]}, [["Calibrating: bed leveling", "ring"]]),
    ]
    r = subprocess.run(["node", "-e", HOME_JS], input=json.dumps([source, scripts, [r for _, r, _ in runs]]), capture_output=True, text=True, timeout=HANG_S)
    if r.returncode or not r.stdout:
        return (f"脚本跑不起来：{r.stderr[:300]}",)
    return tuple(f"{what}：应为 {w}，读到 {g}" for (what, _, w), g in zip(runs, json.loads(r.stdout)) if g != w)


class Router(dict):
    """只记下加了哪些地址。"""
    def add_route(self, path, answer, methods=None):
        self[path] = answer
        self[path, "methods"] = methods


KS_WORDS_JS = r"""
// 改过的真的那一页：连不上打印机时说什么、打印机在收文件时说什么。i18n.js 整份拿来跑，app.js 只取认状态的那三段
import { readFileSync, copyFileSync } from "node:fs";
const at = process.argv.at(-1), app = readFileSync(`${at}/app.js`, "utf8"), out = [];
Object.assign(globalThis, { document: { documentElement: {}, querySelectorAll: () => [] } });
copyFileSync(`${at}/i18n.js`, `${at}/i18n.mjs`);
const { t, errorText, setLanguage } = await import(`${at}/i18n.mjs`);
const { STATE, CARD_CLASS, pictureState } = new Function(`${/^const STATE = [\s\S]*?;$/m.exec(app)[0]}\n${/^const CARD_CLASS = .*$/m.exec(app)[0]}\n${/^function pictureState[\s\S]*?^}$/m.exec(app)[0]}\nreturn { STATE, CARD_CLASS, pictureState };`)();
for (const [lang, away, taking, heating] of [["en", "Can't reach the printer. Check that it is switched on and that its address is right.", "Receiving the file", "Heating up"],
  ["de", "Der Drucker ist nicht erreichbar. Bitte prüfen, ob er eingeschaltet ist und die Adresse stimmt.", "Empfängt die Datei", "Heizt auf"]]) {
  setLanguage(lang);
  for (const type of ["URLError", "OSError", "gaierror", "SSLError", "RemoteDisconnected", "timeout", "TimeoutError", "ConnectionRefusedError"])
    out.push([`（${lang}）连不上打印机（${type}），不写程序里的错误名，写该看什么`, away, errorText({ code: "exception", params: { type }, message: "x" })]);
  for (const type of ["KeyError", "JSONDecodeError", undefined]) out.push([`（${lang}）别的报错（${type}）和网络无关，照上游的写`, t("err.exception", { type }), errorText({ code: "exception", params: { type } })]);
  out.push([`（${lang}）别的错误代码照旧`, t("err.printer_not_ready"), errorText({ code: "printer_not_ready" })]);
  for (const [state, said] of [["downloading", taking], ["preheating", heating]]) out.push([`（${lang}）打印机报 ${state} 时的状态`, said, t(`state.${STATE[state]?.[0]}`)]);
  out.push([`（${lang}）打印机在收文件时，卡片上写的`, taking, t(`card.${pictureState({ connected: true, state: "downloading" })}`)]);
}
out.push(["打印机在收文件：算在打，颜色和在打的一样", ["printing", CARD_CLASS.printing], [STATE.downloading?.[1], CARD_CLASS[pictureState({ connected: true, state: "downloading" })]]]);
process.stdout.write(JSON.stringify(out));
"""


def print_page_errors(files: dict) -> list:
    """按补丁写的处数造一份假页面，过一遍启动时的那次修改，看结果。"""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        loft, static = unpack(files, tmp / "loft"), tmp / "static"
        try:
            start = {"__name__": "start", "__file__": str(loft / "print_page.py")}
            exec(compile(files["layer/print_page.py"], "print_page.py", "exec"), start)
            ids = set(re.findall(r'(?:\$|section)\("([\w-]+)"\)', files.get("layer/print-wide.js", "")))
            pages = {"index.html": "<head></head><body>" + "".join(f'<p id="{i}"></p>' for i in sorted(ids)) + "</body>\n"}
            for name, old, _new, n in start["EDITS"]:
                pages[name] = pages.get(name, "") + (old + "\n") * n
            for name, text in KS.items():                 # 再接上从真的那一页抄来的那几行（print-wide.css、print-wide.js 用到的名字）
                pages[name] = pages.get(name, "") + text

            def patched(extra=""):
                static.mkdir(exist_ok=True)
                for name, text in pages.items():
                    (static / name).write_text(text + (extra if name == "app.js" else ""), encoding="utf-8")
                start["patch"](static)

            patched()
            left = sorted(n for n in pages if re.search(r"""["'`]/(?:api|static)/""", (static / n).read_text(encoding="utf-8")))
            index = (static / "index.html").read_text(encoding="utf-8")
            if left or "/print/static/print-wide.js" not in index or not (static / "print-wide.js").is_file():
                return [f"layer/print_page.py: 页面没有全部挪到 /print/ 下，或没带上自己的文件：{left}"]
            words = (static / "i18n.js").read_text(encoding="utf-8")  # 「开始」没发的那几句：上游的页面照错误代码找话，它有英文、德文两张表
            for code_, said in start["WHY"].items():      # unreachable 和开打无关，它的话由下面那一趟在真的页面脚本上看
                for text, near in zip(said, ("'Printer is not ready ", "'Drucker ist nicht bereit "), strict=True):  # 它们各接在上游那张表的这一行后面
                    if not any(near in row and f'"err.{code_}": {json.dumps(text, ensure_ascii=False)},' in row for row in words.splitlines()):
                        return [f"layer/print_page.py: {code_} 那一句，页面的英文、德文两张表里都要有，而且英文进英文那张、德文进德文那张：{text}"]
                if code_ != "unreachable" and not said[0].startswith(("Nothing was started. ", "The start was sent, ")) or code_ != "unreachable" and not said[1].startswith(("Es wurde nichts gestartet. ", "Der Start wurde gesendet, ")):
                    return [f"layer/print_page.py: {code_} 那一句，先写英文、再写德文，头一句说清「开始」发了没有：{said}"]
            for said, parts in zip(start["WHY"]["start_unanswered"], (("The start was sent", "may be printing", "Do not press “Start print” again", "look at the printer"),
                                                                       ("Der Start wurde gesendet", "Vielleicht druckt er schon", "nicht noch einmal auf „Druck starten“ drücken", "am Drucker nachsehen"))):
                if lost := [part for part in parts if part not in said]:
                    return [f"layer/print_page.py: 没等到回话的那一句，英文、德文都要写明：发出去了、可能在打、别再按、去看机器。少了 {lost}：{said}"]
            real = tmp / "real"  # 再改一遍真的那一份（取自 fetch_upstream.py 里写的那个版本）：处数对不上当场报错，地址要全部挪走
            shutil.copytree(fetch_upstream.where("ks") / "static", real)
            start["patch"](real)
            left = sorted(f"{f.name}: {at}" for f in real.iterdir() if f.suffix in (".html", ".js", ".css", ".webmanifest") and f.name not in (*start["EXTRA"], *start["WORDS"])
                          for at in re.findall(r"""["'`](/(?:api|static)/[^"'`]*)""", f.read_text(encoding="utf-8")))
            if left:
                return [f"layer/print_page.py: 真的那一份页面里还有没挪到 /print/ 下的地址：{left}"]
            r = subprocess.run(["node", "--input-type=module", "-e", KS_WORDS_JS, str(real)], capture_output=True, text=True, timeout=HANG_S)
            if r.returncode or not r.stdout:
                return [f"layer/print_page.py: 改过的页面脚本跑不起来：{r.stderr[-400:]}"]
            for what, want, got in json.loads(r.stdout):
                if want != got:
                    return [f"layer/print_page.py: 「打印」页{what}：应为 {want}，读到 {got}"]
            whole = pages["index.html"]
            for extra, index in (("busy: ['busy', 'printing'] };\n", whole), ("", whole.replace('id="printer-card"', 'id="other"'))):
                pages["index.html"] = index
                try:
                    patched(extra)
                except AssertionError:
                    continue
                return ["layer/print_page.py: 上游页面变了也照样启动"]
            return []
        except (Exception, SystemExit) as e:  # noqa: BLE001
            return [f"layer/print_page.py: 改不动那一页：{e!r}"]


def door_errors(files: dict) -> list:
    """「打印」页的那道门（layer/print_page.py 的 Door）：不带门钥匙的请求一律 403，探针用的两个只读地址除外。真的跑。"""
    errs, reached = [], []
    page = {"__name__": "print_page", "__file__": str(ROOT / "layer/print_page.py")}
    exec(compile(files["layer/print_page.py"], "print_page.py", "exec"), page)
    key, name = DOOR.encode(), (b"x-loft-user", b"ann")

    async def inner(scope, receive, send):
        reached.append(scope)

    def ask(method="GET", path="/api/printers", heads=(), kind="http"):
        """（状态码或关闭码, 里面那个应用收到的头——没轮到它就是 None）"""
        out, reached[:] = [], []

        async def receive():
            return {"type": "websocket.connect"}

        async def send(message):
            out.append(message)
        asyncio.run(door({"type": kind, "method": method, "path": path, "headers": list(heads)}, receive, send))
        said = [m.get("status", m.get("code")) for m in out if m["type"] in ("http.response.start", "websocket.close")]
        return (said[0] if said else None), (sorted(reached[0]["headers"]) if reached else None)
    try:
        door = page["Door"](inner, DOOR)
        shut = {what: ask(*how) for what, how in {
            "读": ("GET",), "写": ("POST", "/api/sender", [name]), "开打": ("POST", "/api/jobs/j1/print"), "错的钥匙": ("GET", "/api/printers", [(b"x-loft-gate", b"e" * 40)]),
            "空钥匙": ("GET", "/api/printers", [(b"x-loft-gate", b"")]), "钥匙的前半截": ("GET", "/api/printers", [(b"x-loft-gate", key[:20])]),
            "钥匙后面多一截": ("GET", "/api/printers", [(b"x-loft-gate", key + b"x")]), "两把钥匙（一对一错）": ("GET", "/api/printers", [(b"x-loft-gate", key), (b"x-loft-gate", b"e" * 40)]),
            "探针地址用来写": ("POST", "/health"), "像探针的地址": ("GET", "/healthz"), "探针地址的下一级": ("GET", "/api/options/x"), "探针地址加斜杠": ("GET", "/health/")}.items()}
        for what, (status, heads) in shut.items():
            if (status, heads) != (403, None):
                errs.append(f"没带对钥匙的请求{'被放进来了' if heads is not None else f'回的是 {status}'}（{what}）：应当回 403，轮不到里面的应用")
        through = [ask("POST", "/api/sender", [(b"x-loft-gate", key), name]), ask("GET", "/api/printers", [(b"X-Loft-Gate", key), name]), ask("DELETE", "/api/sender", [(b"x-loft-gate", key)])]
        if through != [(None, [name]), (None, [name]), (None, [])]:
            errs.append(f"带着门钥匙的照常进，站点带来的人名留着，钥匙拿掉、不往上游传：{through}")
        probes = [ask(m, at, [name, (b"x-loft-gate", b"e" * 40), (b"accept", b"*/*")]) for m in ("GET", "HEAD") for at in ("/health", "/api/options")]
        if probes != [(None, [(b"accept", b"*/*")])] * 4:
            errs.append(f"探针用的两个只读地址不带钥匙也答；这样进来的请求自称是谁不算数：{probes}")
        if ask(kind="websocket", heads=[(b"x-loft-gate", key)]) != (1008, None):
            errs.append("websocket 一律关掉：站点不转这一类，所以没有一条是从认人那一层来的")
        if ask(kind="lifespan")[1] != []:
            errs.append("启动、停止的通知（lifespan）要照常交给里面的应用")
        for short in ("", "d" * 31):
            try:
                page["Door"](inner, short)
            except AssertionError:
                continue
            errs.append(f"门钥匙没有或不够 32 位时不能起来（起来了就是一道谁都能开的门）：{short!r}")

        class Mount:
            name, app = "static", None
        served, steps, upstream = [], [], types.SimpleNamespace(STATIC="upstream-static", app=types.SimpleNamespace(routes=[Mount()]))
        page.update(shutil=types.SimpleNamespace(rmtree=lambda *a, **k: None, copytree=lambda *a, **k: None), patch=lambda target: None,
                    **{name: lambda up, name=name: steps.append((name, up is upstream)) for name in ("keep_sent", "one_start", "no_ace", "add_routes", "log_in_again")})
        # 这几步各有各的测试（keep_sent 与 add_routes 在 kept_errors，one_start 在 one_start_errors，no_ace 在 no_ace_errors，log_in_again 在 log_in_again_errors），这里只看起服务器之前都做了、最后交给 uvicorn 的是什么
        saved, client = os.environ.get("LOFT_GATE_KEY"), types.SimpleNamespace(Client=type("Client", (), {"socket": lambda self: None, "is_connected": lambda self: True}))
        try:
            with modules(main=upstream, uvicorn=types.SimpleNamespace(run=lambda app, **how: served.append((app, how))), starlette=types.SimpleNamespace(),
                         paho=types.SimpleNamespace(), paho__mqtt=types.SimpleNamespace(), paho__mqtt__client=client,
                         starlette__middleware=types.SimpleNamespace(), starlette__middleware__gzip=types.SimpleNamespace(GZipMiddleware=lambda app, minimum_size: app),
                         starlette__routing=types.SimpleNamespace(Mount=Mount), starlette__staticfiles=types.SimpleNamespace(StaticFiles=lambda directory: directory)):
                os.environ["LOFT_GATE_KEY"] = f" {DOOR}\n"
                page["main"]()
                if sorted(steps) != [("add_routes", True), ("keep_sent", True), ("log_in_again", True), ("no_ace", True), ("one_start", True)]:
                    errs.append(f"「打印」页起服务器之前，这几处补充要各装一次、装在上游的 main 上（少了 one_start，同一台打印机会收到两次「开始」）：{steps}")
                for lost, user in (("socket", "one_start"), ("is_connected", "log_in_again")):  # paho 换了大版本，少了一样：认不出连接断过没有，不能照样起来
                    client.Client = type("Client", (), {n: lambda self: None for n in {"socket", "is_connected"} - {lost}})
                    with contextlib.suppress(AssertionError):
                        page["main"]()
                        errs.append(f"paho 没有 Client.{lost}() 了，也照样启动：{user} 靠它认连接断过没有")
                client.Client = type("Client", (), {"socket": lambda self: None, "is_connected": lambda self: True})
                del served[1:]
                os.environ.pop("LOFT_GATE_KEY")
                with contextlib.suppress(AssertionError):
                    page["main"]()
        finally:
            os.environ.pop("LOFT_GATE_KEY", None) if saved is None else os.environ.__setitem__("LOFT_GATE_KEY", saved)
        if len(served) != 1 or type(served[0][0]) is not page["Door"] or served[0][0].app is not upstream.app or served[0][0].key != key \
                or served[0][1] != {"host": "0.0.0.0", "port": 8080}:
            errs.append(f"「打印」页起服务器时，交给 uvicorn 的最外面一层要是那道门、拿的是环境变量里的钥匙；没有钥匙就不起来：{served}")
        # compose.yaml 的健康检查打的地址，必须正好是门开着的那几个：打到门关着的地址，容器永远不健康；门多开一个，就多一个不带钥匙能进的地址
        service = (ROOT / "compose.yaml").read_text(encoding="utf-8").partition("\n  print:\n")[2].partition("\n  handover:\n")[0]
        probed = sorted(set(re.findall(r"http://127\.0\.0\.1:8080(/[\w/.-]*)", service)))
        if not probed or not set(probed) <= set(page["OPEN"]):
            errs.append(f"compose.yaml 里「打印」页的健康检查打的地址要在门开着的那几个里（OPEN = {page['OPEN']}）：{probed}")
    except (Exception, SystemExit) as e:  # noqa: BLE001
        errs.append(f"那道门跑不起来：{e!r}")
    return [f"layer/print_page.py: {e}" for e in errs]


# 上游 printer.py 与 main.py 里开打的那一段，照 v2.3.0 的样子缩写的：名字、先后、print_page.py 认的那几句原文都一样；打印机和传文件是假的。
# 真的那两个文件与 print_page.py 合着跑过（连的是真的 paho 1.6.1，镜像里的那一版），不在这一份测试里
STARTING = '''import asyncio
import threading


class PrinterError(RuntimeError):
    def __init__(self, code, message, **params):
        super().__init__(message)
        self.code, self.params = code, params


class mqtt:
    class Client:  # paho 的那个类：断了自己重连，对象还是同一个，socket 换一个
        def __init__(self):
            self.again()

        def again(self):
            self.sock = object()

        def socket(self):
            return self.sock


class Printer:
    _mqtt = None

    def __init__(self, ip, answers=True):
        self._lock, self.reports, self.on_report, self.fresh = threading.Lock(), {"info": {"data": {"state": "free"}}}, None, True
        self.set_ip(ip, self.reports)
        self.now, self.job, self.answers, self.naps = "free", None, answers, 0  # 打印机真正的样子、它说正在办的任务；问它的时候答不答
        self.after, self.then = 0, []  # 「开始」发出去以后：第几秒才回话；这中间它自己报上来的（第几秒，报什么或者出什么事）
        self.waits, self.asked = [], None  # 每一次等回话肯等几秒；随「开始」发给打印机的内容
        self.got, self.uploads, self.breaks = [], 0, None  # 打印机收到的每一条；传过几次文件；传文件时出什么错
        self.says = "yes"  # 打印机对「开始」怎么答：yes 开；no 明确拒绝；mute 收下了不回话；gone 这一刻没连着，发不出去；crash、late 发的时候出了别的错
        self.at = {}  # 走到哪一步时顺手做什么：query 问它的时候，last 就要发「开始」了，start 正在发
        self.file, self.reply = threading.Event(), threading.Event()  # 文件传完了没有；「开始」有回音了没有
        self.file.set(), self.reply.set()

    def connect(self, ip, info=None, access=None):
        c = mqtt.Client()
        self._mqtt, self.info, self.access = c, info, access

    def set_ip(self, ip, reports=None):
        with self._lock:
            old, self._mqtt = self._mqtt, None
            self.ip = ip
            self.reports = reports or {}
        self.connect(ip)  # 上游是另一个线程过一会儿来连

    def _on_message(self, typ, d):
        self.reports[typ] = d
        if self.on_report:
            self.on_report()

    def is_idle(self):
        return self.fresh and self.reports.get("info", {}).get("data", {}).get("state") == "free"

    def send(self, typ, action, data=None):
        if self.says == "gone" and action == "start":
            raise PrinterError("not_connected", "Not connected.")
        self.got.append(f"{typ}/{action}")
        self.naps = 0
        self.asked = data if action == "start" else self.asked
        self.at.get(action, str)()
        if self.says in ("crash", "late") and action == "start":
            raise ValueError("the wire broke") if self.says == "crash" else PrinterError("late", "It went out, then something broke.")

    def wait(self, seconds):
        self.reply.wait(20)
        for at, what in self.then:
            if at <= seconds:
                what() if callable(what) else self._on_message("info", what)
        return self.says != "mute" and self.after <= seconds

    def _send_and_wait(self, typ, action, data, timeout=10):
        self.at.get("last", str)()
        self.send(typ, action, data)
        self.waits.append((f"{typ}/{action}", timeout))
        if not self.wait(timeout):
            raise PrinterError("no_reply", f"No reply to {typ}/{action} within {timeout} s.")
        return {"code": 10112} if self.says == "no" else {"data": {"code": 10112}} if self.says == "deep no" else {"code": 200}

    def print_file(self, path, name="part.gcode"):
        if not self.is_idle():
            raise PrinterError("printer_not_ready", "upstream says no")
        self.uploads += 1
        self.file.wait(20)
        if self.breaks:
            raise self.breaks
        data = {"taskid": "123456789", "filename": name,
                "task_settings": {"auto_leveling": 0, "ai_settings": {"status": 0}}}
        answer = self._send_and_wait("print", "start", data, timeout=10)
        code = (answer or {}).get("code") or ((answer or {}).get("data") or {}).get("code")
        if code not in (200, None):
            raise TypeError("upstream trips over its own words here")
        return answer

    def pause(self):
        return self._send_and_wait("print", "pause", {})


class Spools:
    pending = None

    def reserve(self, shares, job=None):
        self.pending = shares, job


statuses = []


def _printer_error(e, status=409):
    statuses.append((status, e.params))
    return e.code, str(e)


async def print_job(printer, spools, shares, job):
    spools.reserve(shares, job)
    try:
        said = await asyncio.to_thread(printer.print_file, job)
    except PrinterError as e:
        spools.reserve({})
        return _printer_error(e)
    except Exception as e:
        spools.reserve({})
        return type(e).__name__, str(e)
    return "ok", str(said)
'''


def one_start_errors(files: dict) -> list:
    """一台打印机同时只办一次开打（layer/print_page.py 的 one_start）：真的把它装到上游那一段的缩写上，用两个线程去开。"""
    errs, clock, printers, names = [], [1000.0], [], []
    page = {"__name__": "print_page", "__file__": str(ROOT / "layer/print_page.py")}

    def nap(seconds):
        """它等打印机答话的时候：假时钟往前走；打印机要过两小会儿才答。"""
        clock[0] += seconds
        for p in printers:
            p.naps = p.naps + 1 if p.answers and p.got[-1:] == ["info/query"] else 0
            if p.naps == 2:
                p._on_message("info", {"data": {"state": p.now, "project": p.job}})

    def load_as(name, text):
        """inspect 要读得到源码，所以写成真的文件再 import。"""
        path = tmp / f"{name}.py"
        path.write_text(text, encoding="utf-8")
        spec = importlib.util.spec_from_file_location(name, path)
        sys.modules[name] = mod = importlib.util.module_from_spec(spec)
        names.append(name)
        spec.loader.exec_module(mod)
        return mod

    def new(ip=None, **how):
        printers.append(up.Printer(ip or f"192.0.2.{len(printers) + 1}", **how))  # 每台一个地址；给了 ip 的，就是照那个地址再加进来的一台
        printers[-1].spools = up.Spools()
        return printers[-1]

    def begin(p, job="a"):
        """另起一个线程，走上游的 print_job 开打（先记料盒预订，再到线程池里 print_file）。said 是结果：("ok", …) 或（错误代码，那句话）。"""
        def work():
            box.said = asyncio.run(up.print_job(p, p.spools, {"1": 2.0}, job))
        box = types.SimpleNamespace(said=(None, "还没有结果"), thread=threading.Thread(target=work, daemon=True))
        box.thread.start()
        return box

    def done(box, seconds=2.0):
        box.thread.join(seconds)
        return box.said

    def until(true, box):  # box 那一次已经有结果了（当场被拒）就不用再等：它不会走到那一步了
        stop = time.monotonic() + 5
        while not true() and box.thread.is_alive() and time.monotonic() < stop:
            time.sleep(0.002)

    def twice(p, there):
        """第一次走到 there 那一步时再开一次。返回（第一次的结果，第二次在第一次还没完时的结果）。"""
        first = begin(p)
        until(there, first)
        second = begin(p)
        said = done(second)
        p.file.set(), p.reply.set()
        done(second, 10)
        return done(first, 10), said

    def meanwhile(what, **how):
        """开一次；文件传到一半时做一件事，再让它传完。返回（那台，结果，传完以后过了几秒才有结果）。"""
        p = new(**how)
        p.file.clear()
        box = begin(p)
        until(lambda: p.uploads, box)
        what(p)
        before = clock[0]
        p.file.set()
        return p, done(box, 10), clock[0] - before

    def off(p, said, code):
        """「开始」没发的那几种，每一种都要：说得出是哪一种、话里写明没开；打印机没收到「开始」；自己的料盒预订清掉；修好了马上可以再开。"""
        bad = [] if said == (code, page["WHY"][code][0]) and said[1].startswith("Nothing was started. ") else [f"应当报 {code}：{said}"]
        bad += ["「开始」发出去了"] if "print/start" in p.got else []
        bad += [f"料盒预订没清：{p.spools.pending}"] if p.spools.pending != ({}, None) else []
        p.at, p.now, p.fresh, p.answers = {}, "free", True, True
        p.connect(p.ip)
        p._on_message("info", {"data": {"state": "free"}})
        return bad + ([] if (again := done(begin(p, "z")))[0] == "ok" else [f"马上再开没开成：{again}"])
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        try:
            exec(compile(files["layer/print_page.py"], "print_page.py", "exec"), page)
            page["time"] = types.SimpleNamespace(monotonic=lambda: clock[0], sleep=nap)
            up = load_as("loft_upstream_like", STARTING)
            page["one_start"](up)

            p = new()
            p.file.clear()
            first, second = twice(p, lambda: p.uploads)
            if first[0] != "ok" or second[0] != "start_on_its_way" or p.uploads != 1 or p.got.count("print/start") != 1:
                errs.append(f"上一次还在往打印机传文件时又来一次：应当马上拒绝（start_on_its_way，不排队），打印机恰好收到一次「开始」：{first} {second} {p.got}")
            p = new()
            p.reply.clear()
            first, second = twice(p, lambda: "print/start" in p.got)
            if first[0] != "ok" or second != ("start_on_its_way", page["WHY"]["start_on_its_way"][0]) or p.got.count("print/start") != 1:
                errs.append(f"「开始」已经发出、打印机还没回音时又来一次：一样马上拒绝：{first} {second} {p.got}")
            p, q = new(), new()
            p.file.clear()
            first = begin(p)
            until(lambda: p.uploads, first)
            other = done(begin(q))
            p.file.set()
            if other[0] != "ok" or done(first, 10)[0] != "ok":
                errs.append(f"一台在传文件，另一台应当照常能开：{other} {first.said}")
            p = new()
            p.breaks = OSError("printer went away")
            broken, p.breaks = done(begin(p)), None
            again = done(begin(p))[0]
            if broken[0] != "OSError" or again != "ok":
                errs.append(f"上一次没传成、「开始」没发出去，马上就可以再开；上游自己报的错照原样出来：{broken} {again}")

            # 「开始」发出去以后再挡 90 秒：开成了、没等到回话、发的时候出了别的错都算；明确拒绝的、没发出去的不算
            for says, want, held in (("yes", "ok", True), ("mute", "start_unanswered", True), ("crash", "ValueError", True), ("late", "late", True), ("no", "start_rejected", False),
                                     ("deep no", "start_rejected", False), ("gone", "not_connected", False)):
                p = new()
                p.says = says
                first, p.says, before = done(begin(p)), "yes", clock[0]
                second, waited = done(begin(p, "b")), clock[0] - before
                if first[0] != want or not held and second[0] != "ok":
                    errs.append(f"打印机答「{says}」，这一次确定没开：应当报 {want}，马上就可以再开：{first} {second}")
                if held:
                    clock[0] = before + 89.5
                    late, other = done(begin(p, "c")), done(begin(new()))
                    if first[0] != want or [second, late] != [("start_just_sent", page["WHY"]["start_just_sent"][0].replace("{s}", s)) for s in ("90", "1")] or up.statuses[-1] != (409, {"s": 1}) \
                            or p.uploads != 1 or waited:
                        errs.append(f"「开始」发出去以后（{says}），90 秒内再来应当当场拒绝（start_just_sent，写明还要等几秒），不传文件、不等：{first} {second} {late}，"
                                    f"传了 {p.uploads} 次，等了 {waited:.0f} 秒")
                    if other[0] != "ok":
                        errs.append(f"一台刚开过，另一台应当照常能开：{other}")
                    clock[0] = before + 90.5
                    if (after := done(begin(p, "d")))[0] != "ok" or p.got.count("print/start") != 2:
                        errs.append(f"「开始」发出去 90 秒以后（{says}）应当可以再开（中间被挡的不重新计时）：{after} {p.got}")
            p = new()
            p.says = "mute"
            done(begin(p))
            clock[0] += 91
            p.says, p.breaks = "yes", OSError("printer went away")
            broken, p.breaks = done(begin(p)), None
            if broken[0] != "OSError" or done(begin(p))[0] != "ok":
                errs.append("发没发出去只看这一次的：更早有一次没等到回话，不能让后来这次没传成的也挡 90 秒")
            # 「开始」发出去以后等多久、没等到怎么算。照一台真机器的读数：0.4 秒后它报在忙，10 秒过了还没回话，其实已经在打。
            # 只有报上来正在办的就是我们这个文件的才算开了；只说在忙、办的是别的文件、发之前就写着这个名字、人空闲着、换了一台机器的，都是不知道
            told = lambda state, file=None: {"data": {"state": state, "project": file and {"filename": file, "state": "printing"}}}  # noqa: E731
            ours, stale = "/useremain/part.gcode", {"filename": "/useremain/part.gcode", "state": "paused"}
            for case, says, after, then, left, want in (
                    ("59 秒后答「好」", "yes", 59, [(0.4, told("busy"))], None, "ok"),
                    ("11 秒后答「好」", "yes", 11, [(0.4, told("busy"))], None, "ok"),
                    ("11 秒后答「不」", "no", 11, [(0.4, told("busy"))], None, "start_rejected"),
                    ("报了我们的文件，又答「不」", "no", 30, [(20, told("busy", ours))], None, "start_rejected"),
                    ("一直没答，只说在忙", "mute", 0, [(0.4, told("busy")), (50, told("printing"))], None, "start_unanswered"),
                    ("一直没答，什么也没报", "mute", 0, [], None, "start_unanswered"),
                    ("一直没答，办的是别的文件", "mute", 0, [(0.4, told("busy")), (20, told("printing", "/useremain/spart.gcode"))], None, "start_unanswered"),
                    ("一直没答，名字是我们的、打印机空着", "mute", 0, [(20, told("free", ours))], None, "start_unanswered"),
                    ("一直没答，发之前那份报告里就写着这个名字", "mute", 0, [(0.4, told("busy", ours))], stale, "start_unanswered"),
                    ("一直没答，中间换了地址，那台报着同名的文件", "mute", 0, [(5, lambda: p.set_ip("198.51.100.8")), (20, told("busy", ours))], None, "start_unanswered"),
                    ("一直没答，报的就是我们的文件", "mute", 0, [(0.4, told("busy")), (20, told("busy", ours)), (50, told("busy"))], None, "ok"),
                    ("一直没答，报的就是我们的文件，不带目录", "mute", 0, [(20, told("printing", "part.gcode"))], None, "ok")):
                p = new()
                p.says, p.after, p.then, p.job = says, after, then, left
                said, before = done(begin(p)), clock[0]
                status, params = up.statuses[-1] if want != "ok" else (200, {})
                if said[0] != want or p.got.count("print/start") != 1 or p.uploads != 1 or p.waits != [("print/start", 60)]:
                    errs.append(f"「开始」发出去以后（{case}）：应当是 {want}，「开始」恰好一次，肯等 60 秒：{said} {p.got} {p.waits}")
                if want == "start_unanswered" and (status != 502 or said[1] != page["WHY"][want][0] or "started" in said[1] or "It may be printing already. Do not press" not in said[1]):
                    errs.append(f"不知道开没开的（{case}），页面上要写明发出去了、可能在打、不要再按，答的是 5xx（4xx 会被当成确定没开，人名就收回了）：{status} {said}")
                if want == "start_rejected" and (status != 409 or said[1] != "The printer rejected the start (code 10112)." or params != {"code": "10112"}):
                    errs.append(f"打印机答「不」的（{case}）要说出来是它拒绝的、代码是多少（页面上那句要填 code）：{status} {params} {said}")
                p.says, p.after, p.then, p.job = "yes", 0, [], None
                p._on_message("info", {"data": {"state": "free"}})
                clock[0] = before + 89
                soon = done(begin(p, "b"))[0]
                if soon != ("ok" if want == "start_rejected" else "start_just_sent"):
                    errs.append(f"「开始」发出去以后（{case}），89 秒时再来：确定没开的可以，开了的、不知道的不行：{soon}")
            for code in set(page["WHY"]) - {"unreachable"}:  # 这一个和开打无关
                if (f'    "{code}": ' in files["layer/api_v1.py"]) is (code == "start_unanswered"):
                    errs.append(f"{code}：没发出去的那几种 api_v1.py 的 NOT_STARTED 里都要有；发出去了没回话的不许有")
            # AI 检测：上游写死为关，发出去的要是开的，别的设置原样
            p = new()
            done(begin(p))
            if p.asked != {"taskid": "123456789", "filename": "part.gcode", "task_settings": {"auto_leveling": 0, "ai_settings": {
                    "status": 3, "type": 2, "count": 60, "notice_type": [0, 1], "sensitivity_level": [1, 1]}}}:
                errs.append(f"开打时要把 AI 检测打开（我们试过的一台读回来确实开了的写法），别的照上游的发：{p.asked}")

            if page["HOLD_S"] != 90 or 'float(env.get("PRINTFARM_START_GAP_S") or 90)' not in files["layer/api_v1.py"] or any("PRINTFARM_START_GAP_S" in t for n, t in files.items() if n.endswith(".yaml")):
                errs.append("「打印」页自己的那 90 秒要与 api_v1.py 的相同：两处的缺省都是 90，哪个清单也不单独改它")
            line = re.search(r"(?m)^HOLD_S = .*$", files["layer/print_page.py"]).group(0)
            if (told := eval(line.removeprefix("HOLD_S = "), {"os": types.SimpleNamespace(environ={"PRINTFARM_START_GAP_S": "7"})})) != 7:  # noqa: S307 - 我们自己的一行源码
                errs.append(f"环境变量 PRINTFARM_START_GAP_S 要管用（api_v1.py 读的也是这个名字）：设成 7，读出来是 {told}")
            # 从有了结果的那一刻算起，不从进来的那一刻算：文件传了 5 分钟的那一次，传完时进来已经不止 90 秒了
            p, first, _ = meanwhile(lambda _: clock.__setitem__(0, clock[0] + 300))
            before = clock[0]
            soon = done(begin(p, "b"))
            clock[0] = before + 89
            late = done(begin(p, "c"))
            clock[0] = before + 90.5
            if first[0] != "ok" or [soon[0], late[0]] != ["start_just_sent"] * 2 or p.got.count("print/start") != 1 or done(begin(p, "d"))[0] != "ok":
                errs.append(f"传文件用了 300 秒的那一次，90 秒要从它有了结果时算起，不从进来时算：{first} {soon} {late} {p.got}")

            # 不用等满 90 秒的只有一种：看见它在打我们这个文件，后来空闲了、说上一个任务就是这个文件而且到头了。少看见哪一样都照旧等
            def tell(p, state, now=None, last=None):
                p._on_message("info", {"data": {"state": state, "project": now and {"filename": now, "state": "printing"}, "last_project": last and dict(zip(("filename", "state"), last))}})
            other = "/useremain/spart.gcode"
            for case, seen, want in (
                    ("打完了", [("busy", ours), ("free", None, (ours, "finished"))], "ok"), ("被停掉了", [("printing", ours), ("busy", ours), ("free", None, (ours, "stoped"))], "ok"),
                    ("没看见它在打", [("busy",), ("free", None, (ours, "stoped"))], "start_just_sent"), ("到头的是别的文件", [("busy", ours), ("free", None, (other, "finished"))], "start_just_sent"),
                    ("空闲了，没说谁到头", [("busy", ours), ("free",)], "start_just_sent"), ("空闲了，上一个任务没到头", [("busy", ours), ("free", None, (ours, "printing"))], "start_just_sent"),
                    ("到头了，人还在忙", [("busy", ours), ("busy", None, (ours, "finished"))], "start_just_sent")):
                p, twin = new(), None
                first, before = done(begin(p)), clock[0]
                for one in seen:
                    tell(p, *one)
                clock[0] = before + 20
                twin = new(p.ip)
                soon = [done(begin(twin))[0], done(begin(p))[0] if want != "ok" else "ok"]
                if first[0] != "ok" or soon != [want] * 2:
                    errs.append(f"「开始」发出去以后 20 秒（{case}），再开应当是 {want}：{first} {soon}")
            p = new()
            p.after, p.then = 30, [(5, lambda: tell(p, "busy", ours)), (20, lambda: tell(p, "free", None, (ours, "stoped")))]
            first = done(begin(p))
            p.after, p.then = 0, []
            if first[0] != "ok" or (soon := done(begin(p, "b")))[0] != "ok":
                errs.append(f"还在等回话的时候就看见它停掉了：有了结果马上可以再开：{first} {soon}")
            p = new()
            done(begin(p))
            tell(p, "busy", ours)
            p.set_ip("198.51.100.9", {"info": {"data": {"state": "free"}}})
            tell(p, "free", None, (ours, "finished"))
            if (soon := done(begin(p)))[0] != "start_just_sent":
                errs.append(f"换了地址以后报上来的不是那台机器说的，不算数：{soon}")

            # 占的是这台打印机，也是它的地址：删掉、照原来的地址再加回来，在上游那里是新的一台，机器还是那一台
            p = new()
            p.file.clear()
            first = begin(p)
            until(lambda: p.uploads, first)
            again = new(p.ip)
            flying = done(begin(again))
            p.file.set()
            done(first, 10)
            before = clock[0]
            clock[0] = before + 89
            soon = done(begin(again))
            clock[0] = before + 90.5
            later = done(begin(again))
            if first.said[0] != "ok" or [flying[0], soon[0], later[0]] != ["start_on_its_way", "start_just_sent", "ok"] \
                    or again.uploads != 1:
                errs.append(f"删掉再照原来的地址加回来的那一台：先前那一次还在传、开了不到 90 秒，都应当挡住，90 秒以后放开：{first.said} {flying} {soon} {later}")
            p = new()
            done(begin(p))
            p.set_ip("198.51.100.1", {"info": {"data": {"state": "free"}}})
            if (said := done(begin(p)))[0] != "start_just_sent":
                errs.append(f"刚开过就改了地址的那一台，按编号也要接着挡：{said}")
            # 「开始」发出去以后、等回话的时候改了地址：那 90 秒记在收了「开始」的那个地址上，不记在有了结果时的那个地址上（那是另一台机器）
            p = new()
            sent_to, p.says, p.then = p.ip, "mute", [(5, lambda: p.set_ip("198.51.100.7", {"info": {"data": {"state": "free"}}}))]
            first, before, again = done(begin(p)), clock[0], new(sent_to)
            soon, other = done(begin(again)), done(begin(new("198.51.100.7")))
            clock[0] = before + 89
            late = done(begin(again))
            clock[0] = before + 90.5
            later = done(begin(again))
            if first[0] != "start_unanswered" or p.ip != "198.51.100.7" or [x[0] for x in (soon, late, later, other)] != ["start_just_sent"] * 2 + ["ok"] * 2:
                errs.append(f"等回话的时候改了地址：收了「开始」的那个地址要接着挡 90 秒、到时放开，新的那个地址是另一台机器，不挡：{first} {soon} {late} {later} {other}")

            # 料盒预订：被拒的那一次什么都不碰，先前那一次的要原样留着；它自己没开成的照旧清掉
            mine, none = ({"1": 2.0}, "a"), ({}, None)
            p = new()
            p.file.clear()
            first = begin(p, "a")
            until(lambda: p.uploads, first)
            seen = [p.spools.pending]  # 正在传；第二个人被拒；开成了；90 秒内又有人被拒
            refused = [done(begin(p, "b"))[0]]
            seen.append(p.spools.pending)
            p.file.set()
            done(first)
            seen.append(p.spools.pending)
            refused.append(done(begin(p, "c"))[0])
            seen.append(p.spools.pending)
            if first.said[0] != "ok" or refused != ["start_on_its_way", "start_just_sent"] or seen != [mine] * 4:
                errs.append(f"别人的开打被拒，不能动先前那一次的料盒预订（正在传、有人被拒、开成了、又有人被拒）：{seen} {first.said} {refused}")
            p = new()
            p.file.clear()
            first = begin(p, "a")
            until(lambda: p.uploads, first)
            done(begin(p, "b"))
            p.breaks = OSError("printer went away")
            p.file.set()
            done(first)
            left, p.breaks = p.spools.pending, None
            if left != none or done(begin(p, "c"))[0] != "ok" or p.spools.pending != ({"1": 2.0}, "c"):
                errs.append(f"自己没开成的那一次，它的料盒预订要照旧清掉；下一次的照常记：{left} {p.spools.pending}")

            p, before = new(), clock[0]
            if done(begin(p))[0] != "ok" or p.got != ["info/query", "print/start"] or not 0 < clock[0] - before < 1:
                errs.append(f"「开始」临发之前要再问一次打印机，等到它答（答了就不多等）：{p.got}，等了 {clock[0] - before:.1f} 秒")

            # 传文件的那一会儿里打印机忙过：传完时还在忙；忙过、传完时又空了（板上可能留着东西）；临发前才忙起来，而且没人告诉我们
            def busy(p, *then):
                for state in ("printing", *then):
                    p.now = state
                    p._on_message("info", {"data": {"state": state}})

            def unheard(p):
                p.now, p.at = "printing", {"query": lambda: setattr(p, "on_report", None)}
            for case, what in (("传完时还在忙", busy), ("忙过，传完时又空了", lambda p: busy(p, "free")), ("临发前问出来它在忙", lambda p: setattr(p, "now", "printing")),
                               ("临发前问出来它在忙，收报告的那一下没接上", unheard)):
                p, said, _ = meanwhile(what)
                errs += [f"传文件的那一会儿里打印机忙过（{case}）：{bad}" for bad in off(p, said, "busy_while_sending")]
            # 临发之前问了、它不答：不拿旧报告当数，哪怕那份还新、写着空闲
            p, said, waited = meanwhile(lambda p: None, answers=False)
            if p.got != ["info/query"] or not 10 <= waited < 11:
                errs.append(f"问一次，最多等 10 秒：{p.got}，等了 {waited:.1f} 秒")
            errs += [f"临发之前问了、10 秒没答：{bad}" for bad in off(p, said, "silent_before_start")]
            # 传文件的时候换了地址，或者它被删了（上游把地址清空）：传完就看得出来，不用再问；问的那一会儿里换的；最后一刻换的
            moves = {"传文件的时候": lambda p: p.set_ip("198.51.100.2"), "传文件的时候它被删了": lambda p: p.set_ip(""),
                     "问它的那一会儿里": lambda p: p.at.update(query=lambda: p.set_ip("198.51.100.3")), "就要发「开始」了": lambda p: p.at.update(last=lambda: p.set_ip("198.51.100.4"))}
            for case, what in moves.items():
                p, said, waited = meanwhile(what, answers="问" not in case)
                if case.startswith("传文件") and (p.got or waited):
                    errs.append(f"传完时地址已经不是原来的了（{case}）：不该再去问新的那台：{p.got}，等了 {waited:.1f} 秒")
                errs += [f"地址改了（{case}）：{bad}" for bad in off(p, said, "moved_while_sending")]

            # 传文件的时候和打印机的连接断过，又连上了也算：断着的那一会儿它忙没忙过，没人看见。地址改走又改回来的，连接也断过
            def away(p):
                back, p_free = p.ip, {"info": {"data": {"state": "free"}}}
                p.set_ip("198.51.100.5"), p.set_ip(back, p_free)
            for case, what in {"上游重新连的": lambda p: p.connect(p.ip), "paho 自己重新连的": lambda p: p._mqtt.again(), "还没连上": lambda p: setattr(p, "_mqtt", None),
                               "paho 还没连上": lambda p: setattr(p._mqtt, "sock", None), "地址改走又改回来": away,
                               "问它的那一会儿里": lambda p: p.at.update(query=lambda: p._mqtt.again()), "就要发「开始」了": lambda p: p.at.update(last=lambda: p._mqtt.again())}.items():
                p, said, waited = meanwhile(what)
                if case not in ("问它的那一会儿里", "就要发「开始」了") and (p.got or waited):
                    errs.append(f"传完时连接已经不是原来的那条（{case}）：不用再问它：{p.got}，等了 {waited:.1f} 秒")
                errs += [f"传文件的时候连接断过（{case}）：{bad}" for bad in off(p, said, "busy_while_sending")]

            # 换地址的（或者断线的）那一下抢先拿到了锁：等轮到我们，已经变了。所以要拿到锁再核，不能核完了再去拿
            class Queue:
                def __init__(self, p, what):
                    self.lock, self.before = p._lock, what

                def __enter__(self):
                    what, self.before = self.before, None
                    if what:
                        what()
                    return self.lock.__enter__()

                def __exit__(self, *why):
                    return self.lock.__exit__(*why)
            for case, what, want in (("换地址", lambda p: p.set_ip("198.51.100.6"), "moved_while_sending"), ("断线", lambda p: p._mqtt.again(), "busy_while_sending")):
                p, said, _ = meanwhile(lambda p, what=what: p.at.update(last=lambda: setattr(p, "_lock", Queue(p, lambda: what(p)))))
                errs += [f"{case}的那一下抢先拿到了锁：{bad}" for bad in off(p, said, want)]
            # 发「开始」的那一下拿着上游换地址用的锁：从核完到发出去，中间换不了
            p, locked = new(), []
            p.at = {"start": lambda: locked.append(p._lock.locked())}
            if done(begin(p))[0] != "ok" or locked != [True] or p._lock.locked():
                errs.append(f"核地址和发「开始」要在同一把锁里，发完放开：{locked}")
            # 上游自己收报告时要做的事（料盒记账）照做，开完了还回原样
            own, count = lambda: count.append(1), []
            p = new()
            p.on_report = own
            p.file.clear()
            first = begin(p)
            until(lambda: p.uploads, first)
            p._on_message("info", {"data": {"state": "free"}})
            p.file.set()
            if done(first, 10)[0] != "ok" or len(count) != 2 or getattr(p.on_report, "loft_report", None) is not own:
                errs.append(f"传文件时收到的报告，上游自己那一份也要照样叫到（一份在传的时候，一份是临发前问来的），开完了接着叫：叫了 {len(count)} 次，{p.on_report}")
            p.says, p.breaks = "yes", OSError("printer went away")
            clock[0] += 91
            done(begin(p))
            p._on_message("info", {"data": {"state": "free"}})
            if p.on_report is not own or len(count) != 3:
                errs.append(f"「开始」没发出去的那一次，开完还回原样；一份报告只叫上游自己那一份一次，不越包越多：叫了 {len(count)} 次，{p.on_report}")
            p = new()
            done(begin(p))
            p.got.clear()
            before = clock[0]
            p.waits.clear()
            p.pause()
            p.says = "mute"
            try:
                p.pause()
                said = None
            except up.PrinterError as e:
                said = e.code, str(e)
            if p.got != ["print/pause"] * 2 or clock[0] != before or p.waits != [("print/pause", 10)] * 2 or said != ("no_reply", "No reply to print/pause within 10 s."):
                errs.append(f"只有「开始」要先问一次、多等一会儿，暂停这些照原样发、照旧等 10 秒、没答时照旧是上游的话：{p.got} {p.waits} {said}")

            # 上游改了名字、改了那几句原文，或者多了一处发「开始」的：起不来，不能装作还守着
            for n, (old, text) in enumerate((("def print_file(", "def print_it("), ("printer.print_file,", "printer.print_it,"), ("def _send_and_wait(", "def _ask("),
                                             ('self._send_and_wait("print", "start",', 'self._send_and_wait("print", action="start", data='), ("def is_idle(", "def idle("),
                                             ("def send(", "def publish("), ("self.reports[typ] = d", "self.latest[typ] = d"),
                                             ("            self.on_report()\n", "            self.on_report(typ)\n"), ("        self.send(typ, action, data)\n", "        self.publish(typ, action, data)\n"),
                                             ("def set_ip(", "def move("), ("        with self._lock:\n            old, self._mqtt", "        with self._moving:\n            old, self._mqtt"),
                                             ("            self.ip = ip\n", "            self.address = ip\n"), ("            old, self._mqtt = self._mqtt, None\n", ""),
                                             ("    def connect(self, ip,", "    def link(self, ip,"), ("        c = mqtt.Client()\n", "        c = mqtt.Wire()\n"),
                                             ("        self._mqtt, self.info, self.access = c, info, access\n", "        self._wire, self.info, self.access = c, info, access\n"),
                                             ("        self.naps = 0\n", "        with self._lock:\n            self.naps = 0\n"),
                                             ("    def pause(self):\n", '    def again(self):\n        return self.send("print", "start")\n\n    def pause(self):\n'),
                                             ("        said = await asyncio.to_thread(printer.print_file, job)\n", "        said = await asyncio.to_thread(printer.print_file, job) or await asyncio.to_thread(printer.print_file, job)\n"),
                                             ("spools.reserve(shares, job)", "spools.hold(shares, job)"),
                                             ("    spools.reserve(shares, job)\n    try:\n        said = await asyncio.to_thread(printer.print_file, job)\n",
                                              "    try:\n        said = await asyncio.to_thread(printer.print_file, job)\n        spools.reserve(shares, job)\n"),
                                             ("        spools.reserve({})\n        return _printer_error(e)", "        spools.reserve(shares)\n        return _printer_error(e)"),
                                             ("        return _printer_error(e)\n", "        return e.code, str(e)\n"),
                                             ('"print", "start", data, timeout=10)', '"print", "start", data, timeout=30)'), ('"ai_settings": {"status": 0}', '"ai_settings": {"status": 1}'),
                                             ('"filename": name,', '"file": name,'), ('"task_settings": {"auto', '"settings": {"auto'),
                                             ("    def _send_and_wait(self, typ, action, data, timeout=10):\n", "    def _send_and_wait(self, typ, action, data, seconds=10, timeout=10):\n"),
                                             ("        if not self.wait(timeout):\n", "        if not self.wait(10):\n"), ('raise PrinterError("no_reply",', 'raise PrinterError("no_answer",'),
                                             ('        code = (answer or {}).get("code") or ((', '        code = (answer or {}).get("result") or (('), ("        if code not in (200, None):\n", "        if code != 0:\n"),
                                             ("    pending = None\n", "    pending = None\n\n    def clear(self):\n        self.reserve({})\n"))):
                assert STARTING.count(old) == 1, old
                changed = load_as(f"loft_upstream_changed_{n}", STARTING.replace(old, text))
                try:
                    page["one_start"](changed)
                except Exception as e:  # noqa: BLE001 - 半路撞上别的错不算：要的是它自己认出来、说清楚
                    if isinstance(e, AssertionError) and "upstream changed how it starts a print" in str(e):
                        continue
                errs.append(f"上游开打的那一段变了（{old.strip()} → {text.strip()[:60]}）也照样启动")
        except (Exception, SystemExit) as e:  # noqa: BLE001
            errs.append(f"「同时只办一次」那一段跑不起来：{e!r}")
        finally:
            for p in printers:
                p.file.set(), p.reply.set()
            for name in names:
                sys.modules.pop(name, None)
    return [f"layer/print_page.py: {e}" for e in errs]


def no_ace_errors(files: dict) -> list:
    """没有 ACE 的打印机打完，用料照样算数、算钱，不挂着等人归槽（layer/print_page.py 的 no_ace）。用的是什么料也要统计得到。装在真的上游上：spools.py 整份，main.py 里算钱、算统计、读任务的那几个函数。"""
    errs, clock, names, ks = [], [1000.0], [], fetch_upstream.where("ks")
    page = {"__name__": "print_page", "__file__": str(ROOT / "layer/print_page.py")}
    main = (ks / "main.py").read_text(encoding="utf-8")
    parts = [ast.get_source_segment(main, f) for f in ast.parse(main).body if isinstance(f, ast.FunctionDef) and f.name in ("_cost", "_print_min", "_stats", "_job")]
    main = "import json\nfrom pathlib import Path\nfrom ks_spools import Spools\nJOBS = Path('jobs')\nSET = {'price_per_kg': 20.0, 'currency': 'EUR'}\nPRINTERS, SHELVES = {}, {}\n_spools_for = SHELVES.get\ndef _settings():\n    return SET\n" + "\n\n".join(parts) + "\n"
    spools = (ks / "spools.py").read_text(encoding="utf-8")
    slots = [{"index": i, "type": "PLA", "color": [9 * i, 9, 9], "sku": "S"} for i in range(4)]
    last = lambda n, **kw: {"filename": f"part{n}.gcode", "task_id": n, "state": "finished", "supplies_usage": 7600, "print_time": 60, **kw}  # noqa: E731  打完的任务；7600 mm 约 22.7 g

    def load_as(name, text):  # inspect 要读得到源码，所以写成真的文件再 import
        path = tmp / f"{name}.py"
        path.write_text(text, encoding="utf-8")
        spec = importlib.util.spec_from_file_location(name, path)
        sys.modules[name] = mod = importlib.util.module_from_spec(spec)
        names.append(name)
        spec.loader.exec_module(mod)
        return mod

    def new():
        up.PRINTERS, up.SHELVES = {"k1": None}, {"k1": up.Spools(tmp / f"{len(list(tmp.iterdir()))}.json")}
        up._spools_for = up.SHELVES.get
        return up.SHELVES["k1"]

    def booked(shelf):
        return [(b["file"], b["open"], b["grams"], sorted(b["grams_per_slot"]), up._cost(b)) for b in shelf.all_bookings()]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        try:
            exec(compile(files["layer/print_page.py"], "print_page.py", "exec"), page)
            page["time"] = types.SimpleNamespace(monotonic=lambda: clock[0])
            load_as("ks_spools", spools)
            up = load_as("ks_main", main)
            bare = new()
            bare.update([], None, None, last(1))
            if booked(bare) != [("part1.gcode", True, 22.7, [], None)]:
                return [f"layer/print_page.py: 上游自己已经会算没有料槽的打印机了（或者这份测试写错了），no_ace 该重新看：{booked(bare)}"]
            page["no_ace"](up)
            bare, seen = new(), []
            for clock[0] in (1000.0, 1059.0, 1061.0, 1062.0):
                bare.update([], None, None, last(1))
                seen.append(booked(bare))
            if seen != [[], [], *[[("part1.gcode", False, 22.7, [], .45)]] * 2]:
                errs.append(f"没有 ACE 的：连上 60 秒还没报过料槽就记，只记一次，不等人归槽，按默认价算钱：{seen}")
            bare.update([], None, None, last(2, state="stoped"))
            total = up._stats()["total"]
            if [total[k] for k in ("prints", "grams", "cancelled", "cost")] != [2, 45.4, 1, .9]:
                errs.append(f"没有 ACE 的，统计里的次数、用料、钱都要有：{total}")
            up.SET["price_per_kg"] = 0
            if booked(bare)[0][-1] is not None:
                errs.append(f"没有填价钱的，不能算出一个钱数来：{booked(bare)}")
            up.SET["price_per_kg"] = 20.0
            # 用的是什么料：从这一页开打的，照文件切片时选的算，文件后来删了也还在；别处开打的、几种料的、任务读不出来的，算在不知道的那一行，一克都不能少
            up.JOBS = tmp / "jobs"
            for job, kinds in (("j1", ["PETG"]), ("j2", ["PLA", "PLA"]), ("j3", ["PLA", "PETG"]), ("j4", []), ("j5", None)):
                (up.JOBS / job).mkdir(parents=True)
                (up.JOBS / job / "job.json").write_text("{" if kinds is None else json.dumps({"filaments": [{"index": i, "type": k, "color": "#111111", "grams": "9.5"} for i, k in enumerate(kinds)]}), encoding="utf-8")
            bare = new()
            bare.update([], None, None, None)
            for n, job in enumerate(("j1", "j2", "j3", "j4", "j5", "gone", None), 11):
                clock[0] += 61
                if job:
                    bare.reserve({}, job)
                bare.update([], None, None, last(n - 1) if n > 11 else None)
                bare.update([], None, last(n, state="printing", supplies_usage=100), last(n - 1) if n > 11 else None)
                bare.update([], None, None, last(n))
            for job in up.JOBS.iterdir():
                shutil.rmtree(job)
            got, again = up._stats(), up.Spools(bare.path)
            for where, x in (("总数", got["total"]), ("按月的", got["months"][0])):
                if x["materials"] != {"PETG": 22.7, "PLA": 22.7, "?": 113.5} or x["prints"] != 7:
                    errs.append(f"没有 ACE 的，统计里{where}也要按料分：{x}")
            if [b["materials"] for b in again.all_bookings()][-2:] != [{"": "PLA"}, {"": "PETG"}] or any(b["open"] or b["grams_per_slot"] for b in again.all_bookings()):
                errs.append(f"用的是什么料要存下来，也不能写成有料槽：{again.all_bookings()}")
            bare.d["bookings"][0]["ignored"] = True
            if up._stats()["total"]["materials"] != {"PLA": 22.7, "?": 113.5}:
                errs.append(f"人点了「不算」的，不按料算：{up._stats()['total']}")
            full = new()  # 有 ACE 的，和原来一样：料槽比「上一个任务」晚到，先不记；说不出是哪个槽的，照旧等人归
            full.update([], None, None, last(1))
            clock[0] += 10
            full.update(slots, None, None, last(1))
            seen = booked(full)
            full.reserve({"2": 22.7}, "j2")
            full.update(slots, 2, last(2, state="printing"), last(1))
            full.update(slots, 2, None, last(2))
            if seen != [("part1.gcode", True, 22.7, [], None)] or booked(full) != [("part2.gcode", False, 22.7, ["2"], .45), *seen]:
                errs.append(f"有 ACE 的要和原来一样：不知道哪个槽的挂着等人归、先不算钱，知道的记到槽上：{seen} {booked(full)}")
            if up._stats()["total"]["materials"] != {"PLA": 22.7}:
                errs.append(f"有 ACE 的，按料分的还是上游算的那一份，不能多算一遍，等人归的也先不算：{up._stats()['total']}")
            again = up.Spools(full.path)  # 重启过：料槽还没报上来，可是记过，就不是没有 ACE
            again.update([], None, None, last(3))
            if booked(again)[0] != ("part3.gcode", True, 22.7, [], None):
                errs.append(f"有过 ACE 的，重启以后头一份报告里没有料槽，也不能当成没有 ACE：{booked(again)}")
            again.assign(again.all_bookings()[0]["id"], None)
            if booked(again)[0][1:] != (False, 22.7, [], None):
                errs.append(f"人点了「不算」的，不能又算出钱来：{booked(again)}")
            for old in ('self.d["last"] = {', '"open": not per_slot,', '[self.d["last"]])', "self.slots = [dict", 'self.d["slots"][slot] = k', "self._book(last_project, project)", '(b.get("grams_per_slot") or {}).items()', 'e.get("price_per_kg")', 'if b.get("ignored"):', "_cost(b, e)",
                        '"job": (run or {}).get("job")', "**self._slot_facts(per_slot)}", "for f in BOOKING_FIELDS}", '"state", "materials", ', "for slot, g in per_slot.items():", 'name = mats.get(str(slot)) or "?"', 'months.setdefault(t[:7] or "?",', '"total": tidy(total)'):
                new_text = [t.replace(old, '"state", ' if "materials" in old else old[:-1] + " " + old[-1]) for t in (spools, main)]
                if new_text == [spools, main]:
                    errs.append(f"这份测试写错了，上游里没有这一段：{old}")
                    continue
                page_again = dict(page)
                load_as("ks_spools", new_text[0].replace("self.slots = [dic t", "self.slots  = [dict"))
                with contextlib.suppress(AssertionError):
                    page_again["no_ace"](load_as("ks_main", new_text[1]))
                    errs.append(f"上游改了 {old!r}，不能照样起来：用料会一声不吭地算错")
        except (Exception, SystemExit) as e:  # noqa: BLE001
            errs.append(f"没有 ACE 的打印机记用料的那一段跑不起来：{e!r}")
        finally:
            for name in names:
                sys.modules.pop(name, None)
    return [f"layer/print_page.py: {e}" for e in errs]


def log_in_again_errors(files: dict) -> list:
    """连接断着超过 45 秒的那台重新登录；连着的、刚断的、断了又自己连上的、就在这会儿换了地址的都不碰。时钟和连接是假的，挑人的那一段是真的。"""
    page = {"__name__": "print_page", "__file__": str(ROOT / "layer/print_page.py")}
    exec(compile(files["layer/print_page.py"], "print_page.py", "exec"), page)
    clock, hung = [1000.0], []

    class Wire:
        up = True

        def is_connected(self):
            return self.up

    class Printer:
        def __init__(self):
            self._mqtt, self._lock, self._wake = Wire(), threading.Lock(), threading.Event()

        def start(self):
            while True:
                if not self._mqtt:
                    self.login(ip)  # noqa: F821
                self._wake.wait(10)
    home = types.ModuleType("printer_of_the_test")
    home._disconnect, home.inspect = hung.append, None
    a, b, c, off = Printer(), Printer(), Printer(), Printer()
    off._mqtt = None
    upstream, errs = types.SimpleNamespace(Printer=Printer, PRINTERS={"a": a, "b": b, "c": c, "off": off}), []
    real = page["inspect"]
    page["inspect"] = types.SimpleNamespace(getsource=real.getsource, getmodule=lambda _: home)
    page["time"] = types.SimpleNamespace(monotonic=lambda: clock[0], sleep=time.sleep)
    try:
        look, wires = page["log_in_again"](upstream, every=0), (a._mqtt, b._mqtt, c._mqtt)
        a._mqtt.up = c._mqtt.up = False
        for at, note in ((1000, "刚断"), (1040, "断了 40 秒")):
            clock[0] = at
            look()
            if hung or a._mqtt is not wires[0]:
                errs.append(f"{note}就把连接扔了")
        c._mqtt.up = True
        look()
        c._mqtt.up, clock[0] = False, 1046
        look()
        if hung != [wires[0]] or a._mqtt is not None or not a._wake.is_set():
            errs.append(f"断了 46 秒的那台，要扔掉旧连接（只扔它的）、叫醒上游的循环去重新登录：{len(hung)} {a._mqtt} {a._wake.is_set()}")
        if b._mqtt is not wires[1] or c._mqtt is not wires[2] or b._wake.is_set() or c._wake.is_set():
            errs.append("连着的那台、中间自己连上过又断的那台，不该碰")
        a._mqtt = Wire()
        clock[0] = 1200
        look()
        if a._mqtt is None or hung != [wires[0], wires[2]]:
            errs.append(f"重新登录好了的那台又被扔了一次，或者一直没连上的那台没有扔：{len(hung)}")

        class Moving(threading.Event):  # 拿锁的那一刻，别人刚好换了地址
            def __enter__(self):
                b._mqtt = fresh

            def __exit__(self, *_):
                return False
        fresh, b._lock = Wire(), Moving()
        b._mqtt.up = False
        look()
        clock[0] = 1300
        look()
        if b._mqtt is not fresh or len(hung) != 2:
            errs.append("就在这会儿换了连接的那台，新连接不该被扔掉")

        class Other(Printer):
            def start(self):
                pass
        upstream.Printer = Other
        with contextlib.suppress(AssertionError):
            page["log_in_again"](upstream, every=0)
            errs.append("上游换了登录的写法，也照样启动")
    except (Exception, SystemExit) as e:  # noqa: BLE001
        errs.append(f"跑不起来：{e!r}")
    return [f"layer/print_page.py: 重新登录：{e}" for e in errs]


def kept_errors(files: dict) -> list:
    """「打印」页后端的几处补充：送来的文件不自动删；零件的样子；文件对应哪个切片项目。真的跑，starlette 换成假的。"""
    class Response:
        def __init__(self, body=b"", status_code=200, media_type=None, headers=None):
            self.body, self.status, self.headers = body, status_code, headers or {}

    async def threadpool(fn, *args):
        return fn(*args)

    square = lambda z, s: f";LAYER_CHANGE\n;Z:{z}\n;TYPE:Inner wall\nG1 X50 Y50 E9\n;TYPE:Outer wall\nG1 X0 Y0 F9000\n" + "".join(  # noqa: E731
        f"G1 X{x} Y{y} E.5\n" for x, y in ((s / 2, 0), (s, 0), (s, s), (0, s), (0, 0))) + "G1 X70 Y70\n"
    errs, routes = [], {}
    with tempfile.TemporaryDirectory() as tmp:
        jobs = pathlib.Path(tmp) / "jobs"

        def job(name, model, age, text="", **more):
            (jobs / name).mkdir(parents=True)
            (jobs / name / "job.json").write_text(json.dumps({"model": model, "file": "a.gcode", **more}), encoding="utf-8")
            (jobs / name / "a.gcode").write_text(text, encoding="utf-8")
            os.utime(jobs / name, (age, age))

        job("sent-old", "x.gcode", 1, "T1\nM83\n" + square(0.2, 20) + square(0.4, 20) + square(0.6, 10), project="p-1", target="left-kobra-s1", sent_by="ann")
        job("sent-new", "y.GCODE", 2)
        for n in range(3):
            job(f"own-{n}", "z.stl", 10 + n)
        upstream = types.SimpleNamespace(
            PRINTERS={f"d{n}": types.SimpleNamespace(name=name) for n, name in enumerate(("Left Kobra S1", "Left Kobra S1 (2)", "右边 Kobra S1", "Twin", "twin"), 1)},
            JOBS=jobs, _cleanup=lambda: None, _settings=lambda: {"keep_jobs": 2}, _jobdir=lambda r: r.path_params["job"] and jobs / r.path_params["job"],
            _job=lambda d: json.loads((d / "job.json").read_text(encoding="utf-8")), app=types.SimpleNamespace(router=types.SimpleNamespace(routes=["rest"])))
        allowed = {}

        def ask(path, **kw):  # 像路由那样先看方法：没登记的方法到不了处理函数
            request = types.SimpleNamespace(**{"method": "GET", "path_params": {}, **kw})
            if request.method not in allowed[path]:
                return types.SimpleNamespace(status=405, body=None, headers={})
            return asyncio.run(routes[path](request))
        try:
            shaped = types.ModuleType("gcode_shape")
            exec(compile(files["layer/gcode_shape.py"], "gcode_shape.py", "exec"), shaped.__dict__)
            with modules(gcode_shape=shaped, starlette=types.SimpleNamespace(), starlette__concurrency=types.SimpleNamespace(run_in_threadpool=threadpool),
                         starlette__responses=types.SimpleNamespace(JSONResponse=Response, Response=Response),
                         starlette__routing=types.SimpleNamespace(Route=lambda path, fn, methods=None: (
                             routes.update({path: fn}), allowed.update({path: methods or ["GET"]})))):
                page = {"__name__": "print_page", "__file__": str(ROOT / "layer/print_page.py")}
                exec(compile(files["layer/print_page.py"], "print_page.py", "exec"), page)
                page["keep_sent"](upstream)
                page["add_routes"](upstream)
                if upstream.app.router.routes[-1:] != ["rest"] or len(upstream.app.router.routes) < 3:
                    errs.append("另加的地址要排在上游的前面，否则轮不到")
                takes = {path: sorted(methods) for path, methods in allowed.items()}
                if takes != {"/api/jobs/{job}/shape": ["GET"], "/api/projects": ["GET", "POST"], "/api/targets": ["GET"], "/api/meant": ["GET"], "/api/sender": ["DELETE", "POST"], "/api/senders": ["GET"]}:
                    errs.append(f"另加的地址各收哪几种请求：只读的只收 GET，能写的只有 projects 和 sender：{takes}")
                upstream._cleanup()
                if sorted(p.name for p in jobs.iterdir()) != ["own-1", "own-2", "sent-new", "sent-old"]:
                    errs.append(f"该删的是本页自己切的旧任务，送来的都留着：{sorted(p.name for p in jobs.iterdir())}")
                for _ in range(2):  # 第二次读的是存好的那份
                    r = ask("/api/jobs/{job}/shape", path_params={"job": "sent-old"})
                    got = json.loads(gzip.decompress(r.body))
                    want = [[1, [0, 0, 200, 0, 0, 200, -200, 0, 0, -200]]]
                    if r.headers.get("Content-Encoding") != "gzip" or (got.get("total"), got.get("size")) != (3, [20.0, 20.0, 0.6]) \
                            or [x["n"] for x in got["layers"]] != [1, 2, 3] or got["layers"][1]["loops"] != want or got["layers"][2]["z"] != 0.6:
                        errs.append(f"零件的轮廓不对（要外墙、相对挤出、颜色号对、直线合并）：{got}")
                    (jobs / "sent-old/a.gcode").write_text("", encoding="utf-8")
                if "error" not in json.loads(gzip.decompress(ask("/api/jobs/{job}/shape", path_params={"job": "sent-new"}).body)):
                    errs.append("读不出零件的文件没有说明原因")
                if ask("/api/jobs/{job}/shape", path_params={"job": None}).status != 404:
                    errs.append("没有这个任务时应回 404")
                if ask("/api/projects").body != {"sent-old": "p-1"}:
                    errs.append("文件对应的切片项目不对")
                if ask("/api/targets").body != {"sent-old": "left-kobra-s1"}:
                    errs.append("文件是给哪台打印机切的，不对")
                # 同一件事，答成那台在这一页上的编号：名字里有括号、有中文的也对得上；同一个短名有两台、那台已经不在了的不列
                for n, target in enumerate(("left-kobra-s1-2", "右边-kobra-s1", "twin", "sold")):
                    job(f"meant-{n}", "m.gcode", 3, target=target)
                if (got := ask("/api/meant").body) != {"sent-old": "d1", "meant-0": "d2", "meant-1": "d3"}:
                    errs.append(f"文件是给哪台打印机切的，对到这一页自己的编号上，不对：{got}")
                try:
                    page["add_routes"](types.SimpleNamespace(**{k: v for k, v in vars(upstream).items() if k != "PRINTERS"}))
                    errs.append("上游不再用 PRINTERS 记打印机了，也照样启动")
                except AssertionError:
                    pass
                for project, want in (("p_2-x", 200), ("../x", 400), (None, 400)):
                    async def body(project=project):
                        return {"project": project}
                    if ask("/api/projects", method="POST", json=body).status != want:
                        errs.append(f"切片项目 {project!r} 应回 {want}")
                if (jobs.parent / "next-project.txt").read_text(encoding="utf-8") != "p_2-x":
                    errs.append("切片项目没有留给收件口")
                if ask("/api/senders").body != {"sent-old": "ann"}:
                    errs.append("文件是谁送来的，不对")
                for name, want in (("bob.li", 200), ("Bob", 400), ("../x", 400), ("", 400), (None, 400)):
                    if ask("/api/sender", method="POST", headers={} if name is None else {"x-loft-user": name}).status != want:
                        errs.append(f"送文件的人 {name!r} 应回 {want}")
                if (jobs.parent / "next-sender.txt").read_text(encoding="utf-8") != "bob.li":
                    errs.append("送文件的人没有留给收件口（不合格的名字不能盖掉它）")
                gone = [ask("/api/sender", method="DELETE").status, (jobs.parent / "next-sender.txt").exists(), ask("/api/sender", method="DELETE").status]
                if gone != [200, False, 200] or (jobs.parent / "next-project.txt").read_text(encoding="utf-8") != "p_2-x":
                    errs.append(f"那一次没送成：条子要能收回（已经没有了也不算错），别的条子不动：{gone}")
        except (Exception, SystemExit) as e:  # noqa: BLE001
            errs.append(f"跑不起来：{e!r}")
    return [f"layer/print_page.py / gcode_shape.py: {e}" for e in errs]


def handover_errors(files: dict) -> list:
    """执行 layer/handover.py（starlette 换成假的），真的往里送文件。"""
    class Response:
        def __init__(self, body, code=200):
            self.body, self.code = body, code

    class Form(dict):
        async def close(self):
            pass

    async def threadpool(fn, *args):
        return fn(*args)

    def good(moves="G1 X1\n", **changed):
        d = {"printer_model": "Anycubic Kobra S1", "filament_type": "PLA;PETG", "filament_colour": "#FFFFFF;#000000",
             "filament used [g]": "3.50, 1.25", "estimated printing time (normal mode)": "8m 31s", "nozzle_diameter": "0.4",
             "nonplanar_mode": "off", **changed}
        return (moves + "".join(f"; {k} = {v}\n" for k, v in d.items())).encode()

    # 平的：抬一下再落回来不挤出，斜接缝边挤出边上升，逐件打印从头落到底也不挤出
    flat = "G1 Z.2 F600\nG1 X1 Y1 E.5\nG1 Z.6\nG1 X9 Y9 F9000\nG1 Z.2\nG1 X2 Y2 Z.4 E.3\nG1 X3 Y3 Z9 E-.2\nG1 X4 Y4 Z.2\nG1 X5 Y5 E.5\n"
    dome = "G1 Z6\nG1 X1 Y1 Z6.4 E.1\nG1 X2 Y2 Z6.1 E.1\n"

    errs, routes = [], {}
    with tempfile.TemporaryDirectory() as tmp:
        jobs = pathlib.Path(tmp) / "jobs"

        def send(data, name="part.gcode", size=None, key=None, by=None, **fields):
            async def form():
                return Form(file=types.SimpleNamespace(file=io.BytesIO(data), filename=name), **fields)
            request = types.SimpleNamespace(headers={**({} if size == "?" else {"content-length": str(size or len(data))}), **({"x-api-key": key} if key else {}), **({"x-loft-user": by} if by else {})}, form=form)
            return asyncio.run(routes["/api/files/local"](request)).code

        old = os.environ.get("DATA_DIR")
        os.environ["DATA_DIR"] = tmp
        # 盘上还剩多少是假的：临时目录可能在只有 64 MB 的内存盘上，照真的量就样样都回「磁盘满了」
        usage, room, asked = shutil.disk_usage, types.SimpleNamespace(free=2 << 30), set()
        shutil.disk_usage = lambda path: (asked.add(str(path)), room)[1]
        try:
            with modules(starlette=types.SimpleNamespace(),
                         starlette__applications=types.SimpleNamespace(Starlette=lambda routes: None),
                         starlette__concurrency=types.SimpleNamespace(run_in_threadpool=threadpool),
                         starlette__responses=types.SimpleNamespace(JSONResponse=Response),
                         starlette__routing=types.SimpleNamespace(Route=lambda path, fn, methods=None: routes.update({path: fn}))), \
                    contextlib.redirect_stdout(io.StringIO()):
                exec(compile(files["layer/handover.py"], "handover.py", "exec"), {"__name__": "handover"})
                for want, what, args, fields in (
                        (409, "直接打印", (good(),), {"print": "true"}),
                        (415, "别的机型", (good(printer_model="Bambu Lab X1"),), {}),
                        (415, "不是 G-code", (b"solid cube",), {}),
                        (415, "别的喷嘴", (good(nozzle_diameter="0.6"),), {}),
                        (415, "整盘曲面层", (good(nonplanar_mode="nonplanar_top"),), {}),
                        (415, "顺着斜面走的顶层", (good(zaa_enabled="1"),), {}),
                        (415, "只有一个零件是曲面层", (good(flat + dome),), {}),
                        (411, "不报大小的上传", (good(), "a.gcode", "?"), {}),
                        (413, "超过上限的文件", (good(), "a.gcode", 201 << 20), {})):
                    got = send(*args, **fields)
                    if got != want:
                        errs.append(f"{what}应回 {want}，实际 {got}")
                if jobs.exists() and list(jobs.iterdir()):
                    errs.append("拒收之后还留着任务目录")
                if send(good(flat), "../../x y.gcode", print="false") != 201:
                    errs.append("正常的 G-code 收不下来")
                made = [p for p in pathlib.Path(tmp).rglob("*") if p.is_file()]
                info = json.loads(next(p for p in made if p.name == "job.json").read_text(encoding="utf-8"))
                if {p.parent.parent for p in made} != {jobs} or info["file"] not in {p.name for p in made}:
                    errs.append(f"文件没有落在自己的任务目录里：{made}")
                if [(f["index"], f["type"], f["grams"]) for f in info["filaments"]] != [(0, "PLA", "3.50"), (1, "PETG", "1.25")] \
                        or info["values"]["print_time"] != "8m 31s" or info["printed"]:
                    errs.append(f"任务信息不对：{info}")
                if asyncio.run(routes["/api/job"](None)).body["state"] != "":
                    errs.append("/api/job 的 state 不是空串：「切片」页会亮出 Print 按钮")
                note = jobs.parent / "next-project.txt"
                for text, age, want in ((None, 0, None), ("p-7", 0, "p-7"), (None, 0, None), ("p-8", 3600, None)):
                    if text:
                        note.write_text(text, encoding="utf-8")
                        os.utime(note, (time.time() - age,) * 2)
                    old_jobs = set(jobs.iterdir())
                    send(good())
                    new, = set(jobs.iterdir()) - old_jobs
                    if json.loads((new / "job.json").read_text(encoding="utf-8"))["project"] != want or note.exists():
                        errs.append(f"切片项目 {text!r}（{age} 秒前写的）应当记成 {want!r}，并且只用一次")
                for key, want in (("right-kobra-s1", "right-kobra-s1"), ("none", None), (None, None), ("../x", None)):
                    old_jobs = set(jobs.iterdir())
                    send(good(), key=key)
                    new, = set(jobs.iterdir()) - old_jobs
                    if json.loads((new / "job.json").read_text(encoding="utf-8")).get("target") != want:
                        errs.append(f"key 是 {key!r} 时，应当记成给 {want!r} 切的")
                note = jobs.parent / "next-sender.txt"
                for text, age, by, want in ((None, 0, None, None), ("ann", 0, None, "ann"), (None, 0, None, None), ("ann", 900, None, None),
                                            ("Ann B", 0, None, None), (None, 0, "eve", None), ("ann", 0, "eve", "ann"), (None, 0, "../x", None)):
                    if text:
                        note.write_text(text, encoding="utf-8")
                        os.utime(note, (time.time() - age,) * 2)
                    old_jobs = set(jobs.iterdir())
                    send(good(), by=by)
                    new, = set(jobs.iterdir()) - old_jobs
                    if json.loads((new / "job.json").read_text(encoding="utf-8")).get("sent_by") != want or note.exists():
                        errs.append(f"送文件的人 {text!r}（{age} 秒前写的，请求头 {by!r}）应当记成 {want!r}，并且只用一次")
                for want, what, args, fields in ((411, "不报大小", (good(), "a.gcode", "?"), {}), (413, "太大", (good(), "a.gcode", 1 << 40), {}),
                                                 (409, "直接打印", (good(),), {"print": "true"}), (415, "不是 G-code", (b"solid cube",), {})):
                    note.write_text("ann", encoding="utf-8")
                    old_jobs = set(jobs.iterdir())
                    code = send(*args, **fields)
                    if code != want or note.exists() or set(jobs.iterdir()) != old_jobs:
                        errs.append(f"被拒的上传（{what}，{code}）也要把留给它的那张条子用掉：不能落到下一个人的文件上")
                    send(good())
                    new, = set(jobs.iterdir()) - old_jobs
                    if json.loads((new / "job.json").read_text(encoding="utf-8")).get("sent_by") is not None:
                        errs.append(f"上一次上传被拒（{what}）之后送来的文件，不能记在上一个人名下")
                had = len(list(jobs.iterdir()))
                for _ in range(28):
                    send(good())
                if len(list(jobs.iterdir())) != had + 28 or had < 17:
                    errs.append(f"送来的文件被自动删掉了：{had + 28} 个剩 {len(list(jobs.iterdir()))} 个")
                room.free = 1 << 29
                if send(good()) != 507:
                    errs.append("磁盘快满了还照收")
                if asked != {tmp}:
                    errs.append(f"量的不是放文件的那块盘：{asked}")
        except (Exception, SystemExit) as e:  # noqa: BLE001
            errs.append(f"跑不起来：{e!r}")
        finally:
            shutil.disk_usage = usage
            os.environ.pop("DATA_DIR") if old is None else os.environ.__setitem__("DATA_DIR", old)
    return [f"layer/handover.py: {e}" for e in errs]


def css_rules(text: str, media: str = "") -> list:
    """样式表 → [(所在的 @media 条件, 选择器, {属性: 值})]。只认这几份样式表里有的写法；读不懂的地方跳过，不报错。"""
    text, out, i = re.sub(r"/\*.*?\*/", "", text, flags=re.S), [], 0
    while (j := text.find("{", i)) >= 0:
        head, depth, k = " ".join(text[i:j].split()), 1, j + 1
        while k < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[k], 0)
            k += 1
        body = text[j + 1:k - 1]
        if head.startswith("@media"):
            out += css_rules(body, head[6:].strip())
        elif not head.startswith("@"):
            out.append((media, head, {a.strip(): " ".join(b.split()) for a, _, b in (d.partition(":") for d in body.split(";")) if b.strip()}))
        i = k
    return out


def css_list(sel: str) -> list:
    """按最外层的逗号拆开。"""
    out, depth, at = [], 0, 0
    for i, c in enumerate(sel):
        depth += (c in "([") - (c in ")]")
        if c == "," and not depth:
            out.append(sel[at:i].strip())
            at = i + 1
    return [*out, sel[at:].strip()]


def css_weight(sel: str) -> tuple:
    """一个选择器的权重（id 数, class 数, 元素数）：:is() :not() :has() 取里面最重的，:where() 不算。两条规则打架时，重的赢；一样重看谁在后。"""
    a = b = c = i = 0
    piece = re.compile(r"::[\w-]+|:([\w-]+)\(|:[\w-]+|#[\w-]+|\.[\w-]+|\[|[A-Za-z][\w-]*")
    while i < len(sel):
        m = piece.match(sel, i)
        if not m:
            i += 1
            continue
        i = m.end()
        got = m.group()
        if got == "[" or got.endswith("("):               # 跳到对应的右括号
            depth, start = 1, i
            while i < len(sel) and depth:
                depth += (sel[i] in "([") - (sel[i] in ")]")
                i += 1
            if got == "[" or m.group(1) not in ("is", "not", "has", "where"):
                b += 1
            elif m.group(1) != "where":
                x, y, z = max(css_weight(part) for part in css_list(sel[start:i - 1]))
                a, b, c = a + x, b + y, c + z
        elif got.startswith("::") or got[0].isalpha():
            c += 1
        elif got[0] == "#":
            a += 1
        else:
            b += 1
    return a, b, c


def contrast(one: str, two: str) -> float:
    """两个 #rrggbb 的对比度（WCAG 的算法）：正文要 4.5，线条和大字要 3。"""
    def light(color):
        parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        return sum(k * (v / 12.92 if v <= .03928 else ((v + .055) / 1.055) ** 2.4) for k, v in zip((.2126, .7152, .0722), parts))
    hi, lo = sorted((light(one), light(two)), reverse=True)
    return (hi + .05) / (lo + .05)


@once
def look_errors(home: str, print_: str, pages: str, slicer: str) -> tuple:
    """几份样式表里靠数才看得出来的事：谁压得过上游、字在底色上看不看得清、几个宽度各用哪一套排法。量过的数见各条的说明。"""
    try:
        return tuple(f"layer/loft.css: {e}" for e in home_look(css_rules(home))) + tuple(f"layer/print-wide.css: {e}" for e in print_look(css_rules(print_))) \
            + tuple(f"layer/loft-pages.css: {e}" for e in pages_look(css_rules(pages))) + tuple(f"layer/loft-slicer.css: {e}" for e in slicer_look(css_rules(slicer)))
    except Exception as e:  # noqa: BLE001  样式表改得读不出来了，也算没过
        return (f"样式表读不出要查的东西：{e!r}",)


def home_look(rules: list) -> list:
    return ["Floor 页签的名字不能用样式盖（字号 0 再用 content 写一个）：读屏软件读成两个名字，手机上的下拉框里还是 Floor。loft.js 第 7 节改的是字本身"
            for _, sel, d in rules if '[data-mode="floor"]' in sel and ("content" in d or d.get("font-size") == "0")][:1]


def print_look(rules: list) -> list:
    errs, px = [], lambda text: [int(n) for n in re.findall(r"(\d+)px", text)]  # noqa: E731
    wide = lambda media: "min-width" in media and min(px(media)) >= 900  # noqa: E731
    find = lambda want, key: [(m, d) for m, sel, d in rules if want in css_list(sel) and key in d]  # noqa: E731
    stuck = [m for m, d in find("header", "position") if d["position"] == "sticky"]
    if [m for m in stuck if not wide(m)]:
        errs.append("顶上那一行只能在宽屏（900px 起）钉住：手机上它折成两三行，钉着就占掉半屏（390 宽时 115px）")
    for m in stuck:                                       # 钉着的时候，上游把开打那张卡片滚到最上面，标题会被它盖住（这一行高 61px）
        if not [1 for m2, d in find(":root", "scroll-padding-top") if m2 == m and px(d["scroll-padding-top"]) and px(d["scroll-padding-top"])[0] >= 70]:
            errs.append("顶上那一行钉着的时候，要给滚动留出它的高度（scroll-padding-top），不然滚上来的卡片标题被盖住")
    if not [1 for m, d in find("header", "flex-wrap") if "max-width" in m and d["flex-wrap"] == "wrap"] or not [1 for m, d in find("header .history-btn", "white-space") if d["white-space"] == "nowrap"]:
        errs.append("窄屏时顶上那一行要能折行，按钮里的字不能拆成几行（390 宽时横着滚、按钮 90px 高）")
    if not [1 for m, d in find("header #h-count", "display") if "max-width" in m and d["display"] == "none"]:
        errs.append("手机上「History」后面的条数要收起来，不然 390 宽放不进一行")
    if not [1 for _, d in find("body:has(#page-start[hidden]) header .history-btn", "display") if d["display"] == "none"]:
        errs.append("到了记录、统计页，顶上那两个入口要收起来（上游只藏原来那张卡片，按钮已经搬走了）")
    colors = {k: re.findall(r"#[0-9A-Fa-f]{6}", v) for _, sel, d in rules if sel == ":root:root" for k, v in d.items()}
    tint = lambda value, i: colors[re.fullmatch(r"var\((--[\w-]+)\)", value).group(1)][i]  # noqa: E731  i：0 浅色，1 深色
    for _, d in find(".primary:disabled", "color") or [("", {})]:
        if d.get("opacity") != "1" or min(contrast(tint(d["color"], i), tint(d["background"], i)) for i in (0, 1)) < 3:
            errs.append("还不能点的大按钮：不能整个调成半透明，字和底要有 3:1（上游的做法深色时只剩 2.4:1）")
    fine = [(sel, d) for m, sel, d in rules if m == "(pointer: fine)"]
    for want, up in (("#settings input:not([type=checkbox])", (1, 1, 1)), ("#settings select", (1, 0, 1)), ("#pd-printer-row select", (1, 0, 1)), ("#settings .check-row", (1, 1, 0))):
        if not [1 for sel, d in fine if "min-height" in d and want in sel and all(css_weight(one) > up for one in css_list(sel))]:
            errs.append(f"用鼠标时的 36px 没管到 {want}：上游给它另写了带 id 的 44px，要压得过，不然同一个框里一半 36 一半 44")
    if {d["min-height"] for _, d in fine if "min-height" in d} != {"36px"}:
        errs.append("用鼠标时按钮、输入框都是 36px，和其它几页一样")
    return errs


def pages_look(rules: list) -> list:
    errs, one = [], lambda want, key: [d[key] for _, sel, d in rules if sel == want and key in d]  # noqa: E731
    tall = {int(n) for m, _, _ in rules for n in re.findall(r"min-height: (\d+)px", m)}
    if len(tall) != 1 or not 700 <= min(tall) <= 720:
        errs.append(f"「一屏放得下」那几条要同一个高度起算，而且在 700 到 720 之间：读到 {sorted(tall)}。嵌在标签栏里的 1280×659 放不下（画面只剩 95px），1280×720 的挂墙屏又必须算进来")
    if not [1 for m, sel, d in rules if sel == '[data-page="overview"]' and "min-height" in m and (d.get("height"), d.get("overflow")) == ("100dvh", "hidden")]:
        errs.append("总览在够高的宽屏上（挂墙屏也是）要正好一屏：高度 100dvh、不出滚动条。改了排法要在三个尺寸上量过")
    size = [float(n) for v in one(".wall .pill", "font-size") for n in re.findall(r"^(\d*\.?\d+)rem$", v)]
    if not size or min(size) < 1 or one(".wall .printer > .head", "min-height") != ["0"]:
        errs.append("挂墙屏：状态那一格的字不能比正文小（720p 时 12px 起），卡片头不用给没有的按钮留高度")
    rows = [int(n) for m, sel, d in rules if sel == '[data-page="control"] .card.printer' and "min-width" in m for n in re.findall(r"^repeat\((\d+), min-content\) 1fr /", d.get("grid-template", ""))]
    if rows != [len(CARD_PARTS) - 1] or [v.split("/")[-1].strip() for v in one('[data-page="control"] .card.printer > .shot', "grid-area")] != ["-1"]:
        errs.append(f"「控制」页宽屏：右边一样一行、按内容高（卡片里除了画面有 {len(CARD_PARTS) - 1} 样），多出来的高度留在最后；画面从第一行占到最后一行。行数对不上，按钮之间会被画面的高度撑开")
    if [d.get("position") for _, sel, d in rules if sel == ".views"] != ["absolute"]:
        errs.append("画面上的按钮（换摄像头、放大）要叠在画面右下角，不占画面的地方：.views 要是 absolute")
    if [d.get("flex-basis") for _, sel, d in rules if sel == ".head > .line"] != ["100%"]:
        errs.append("「控制」页标题里没就绪的那句话是一整句，要自己占一行，不能和名字、固件号挤在一起")
    fit = {sel: css_weight(sel) for _, sel, d in rules if "aspect-ratio" in d and re.search(r"(^|\s)\.shot$", sel) and "control" not in sel}
    if fit.get("dialog.photo .shot", (0, 0, 0)) <= max([w for sel, w in fit.items() if sel != "dialog.photo .shot"], default=(9, 9, 9)):
        errs.append(f"总览放大的画面要保持 16:9：宽屏总览里卡片那条 aspect-ratio: auto 不能压过它，不然窗口里的画面没有高度：{fit}")
    if one("dialog.photo:has(.shot)", "width") != ["min(96vw, 140dvh)"]:
        errs.append("总览放大的画面按屏幕大小来（不是照片那条 72rem）：带鱼屏上卡片里的画面本来就有一千多像素宽，放大了不能更小")
    for link in (".body > a", ".row > a"):
        if [d.get("color") for m, sel, d in rules if not m and link in css_list(sel) and "color" in d] != ["var(--violet-ink)"] or not [1 for m, sel, d in rules if m == "(pointer: coarse)" and link in css_list(sel) and "padding" in d]:
            errs.append(f"{link}：链接用本站的链接色；手指点的屏幕上要撑高一点")
    if one(".task", "grid-template-columns") != ["minmax(0, 1fr)"]:
        errs.append("「控制」页任务一栏的那一列要写明 minmax(0, 1fr)：不写（或写成 max-content）列宽就跟着不换行的任务名走，名字一长，百分比、进度条、层数都被顶出卡片、"
                    f"进度条看着像打完了（360 宽、45 个字母的名字：这一列 472px，卡片里只有 302px）。读到 {one('.task', 'grid-template-columns')}")
    at = lambda want, touch: [i for i, (m, sel, d) in enumerate(rules) if m == ("(pointer: coarse)" if touch else "") and want in css_list(sel) and "min-height" in d]  # noqa: E731
    for want in ("button", 'input[type="number"]'):      # 两条一样重，后写的赢：手指那条要排在后面
        mouse, finger = at(want, False), at(want, True)
        if [rules[i][2]["min-height"] for i in mouse] != ["var(--ctl-h)"] or not finger or min(finger) < max(mouse) \
                or [1 for i in finger if not (m := re.fullmatch(r"(\d+)px", rules[i][2]["min-height"])) or int(m.group(1)) < 44]:
            errs.append(f"{want}：手指点的屏幕上（@media (pointer: coarse)）不能低于 44px，「控制」页是发指令的地方，上游触屏时只给 40px；"
                        "这一条要排在原来那条后面才压得过。用鼠标时仍是 var(--ctl-h)（36px），和其它几页一样")
    gone = [sel for _, sel, d in rules if d.get("outline", "x").split()[0] in ("none", "0") or d.get("outline-style") == "none" or d.get("outline-width") == "0"]
    if gone:
        errs.append(f"自己的两页不能把焦点框去掉（{gone[0]}）：用键盘的人靠它知道停在哪个按钮上。框用的是 pf-ui.css 那一条（2px），这里不用另写")
    faint = [float(d["opacity"]) for m, sel, d in rules if not m and sel == "button.danger:disabled" and "opacity" in d]
    mixed = lambda ink, ground, a: "#" + "".join(f"{round(int(ink[i:i + 2], 16) * a + int(ground[i:i + 2], 16) * (1 - a)):02x}" for i in (1, 3, 5))  # noqa: E731
    if len(faint) != 1 or min(contrast(mixed(ink, ground, faint[0]), ground) for ink, ground in (("#D7263D", "#FFFFFF"), ("#FF5A66", "#1A1A1F"))) < 3:
        errs.append(f"「停止打印」点不了的时候，字也要有 3:1（和别的按钮一样调到 .45 只有 2:1）：读到 {faint}")
    words = one(".part p", "color")
    if len(words) != 1 or contrast(words[0], "#17191C") < 4.5:
        errs.append(f"「没有模型图」那几个字：底一直是深的（--canvas-dark），亮暗两套都要有 4.5:1，不能用跟着亮暗变的颜色：{words}")
    return errs


def slicer_look(rules: list) -> list:
    errs = []
    blocks = {sel: d for _, sel, d in rules}
    dark, light = blocks.get(":root:root:root.orca-parity"), blocks.get(':root:root:root.orca-parity[data-loft-theme="light"]')
    if not dark or not light:
        return ['要有两套颜色：默认的深色，和 [data-loft-theme="light"] 的浅色。这个名字是 loft.js 写上去的（dataset.loftTheme），两边要对得上']
    if (dark.get("color-scheme"), light.get("color-scheme")) != ("dark", "light"):
        errs.append("亮暗两套都要写明 color-scheme（loft.js 把本站的亮暗写在 data-loft-theme 上）")
    lone = sorted(k for k in light if k not in dark) + sorted(k for k, v in dark.items() if k.startswith("--") and re.search(r"#|rgb", v) and k not in light)
    if lone:
        errs.append(f"亮暗两套里要有同样的几个变量，只写一边的那一边会漏出上游自己的颜色：{lone}")
    themes = {"深色": dark, "浅色": {**dark, **light}}
    value = lambda theme, v: value(theme, theme[m.group(1)]) if (m := re.fullmatch(r"var\((--[\w-]+)\)", v)) else v  # noqa: E731
    worst = lambda ink, *grounds: min(contrast(value(t, ink), value(t, t[g])) for t in themes.values() for g in grounds)  # noqa: E731  两套里最差的那个对比度
    rule = lambda *has: [(sel, d) for _, sel, d in rules if all(h in sel for h in has)]  # noqa: E731
    heavier = lambda found, up: bool(found) and all(css_weight(one) > up for sel, _ in found for one in css_list(sel))  # noqa: E731

    code = rule(".gcode-bench", ".gcode-group")
    inks = [d.get(k, "") for _, d in code for k in ("--gc-param", "--gc-number", "--gc-string", "--gc-placeholder", "--gc-control")]
    if not heavier(code, (0, 4, 0)) or len(inks) != 5 or min(worst(v, "--sunken", "--panel", "--selector-bg") for v in inks) < 4.5:
        errs.append("G-code 编辑框里的几种字色：上游只认它自己存的亮暗，对不上时浅底上是浅字（1.7:1）。两处（.gcode-bench、.gcode-group）都要照本站的来，压过上游的 (0,4,0)，每种字都有 4.5:1")
    axis = rule(".axis.z")
    if not heavier(axis, (0, 5, 0)) or not [1 for sel, d in axis if d.get("color") == "var(--loft-axis-z)"] or worst("var(--loft-axis-z)", "--panel") < 4.5:
        errs.append("坐标里的 Z：上游按它自己存的亮暗给颜色（深色那条是 0,5,0），对不上时只有 2.7:1；要照本站的来，有 4.5:1")
    turned = [sel for sel, d in rule("img[src*=") if d.get("filter", "").startswith("invert(1) hue-rotate(180deg)")]
    if not [1 for sel in turned for one in css_list(sel) if '[data-loft-theme="light"] img[src*="/images/dark/"]' in one] \
            or not [1 for sel in turned for one in css_list(sel) if ':not([data-loft-theme="light"]) img[src*="/images/"]' in one and ':not([src*="/images/dark/"]' in one]:
        errs.append("图标：上游按它自己存的亮暗挑深色用或浅色用的那一套图，和本站对不上的两种情况都要反相，不然浅底上是浅线（1.2:1）")
    if not [1 for sel, d in rule(".form-row", '[aria-label="Theme"]') if d.get("display") == "none"]:
        errs.append("Preferences 里的 Theme 那一行要收起来：亮暗跟着本站走，它选哪个都没有区别")

    plate = rule(".plate-choice", 'button[aria-pressed="true"]')
    for _, d in plate or [("", {})]:
        if not heavier(plate, (0, 3, 1)) or re.search(r"segment-active|loft-picked", d.get("background", "x-segment-active")) \
                or worst(d["border-color"], "--border-control") < 3 or min(contrast(value(t, d["color"]), value(t, d["background"])) for t in themes.values()) < 4.5:
            errs.append("画面上方选打印板的那一排：选中的要看得出来（边框和没选中的差 3:1 以上、字在底上 4.5:1），而且压得过上游鼠标移上去的那条 (0,3,1)")
    ring = rule(".seg.seg > button", ".page-tab", ":focus-visible")
    for _, d in ring or [("", {})]:
        if not heavier(ring, (0, 3, 1)) or not re.match(r"2px solid var\(--focus\)$", d.get("outline", "")) or not d.get("outline-offset", "").startswith("-") or worst("var(--focus)", "--loft-picked", "--loft-track") < 3 \
                or [sel for sel, _ in ring if ":not([data-input=pointer])" not in sel]:
            errs.append("分段条和页签的键盘焦点：要有 2px 的框，画在里面（外面那一圈会被旁边那一段盖住），和两种底色都有 3:1；用鼠标点的时候不画")
    going = [d.get("--slant-bg", "") for _, d in rule(".slant.slicing:disabled")]
    if len(going) != 1 or "var(--accent)" in going[0] or "var(--selection-fill)" not in going[0] or worst("var(--ink)", "--selection-fill", "--sunken") < 4.5:
        errs.append("切片进度：填色上压着字，不能用强调色（蓝底上的字不到 3:1），用浅一档的填色，字要有 4.5:1")
    off = rule(".rail-tile-swatch.is-empty", ".rail-tile .is-off", ".device-tile [data-tone=off]")
    if not off or min(worst(d.get("color", "var(--canvas)"), "--sunken", "--surface", "--panel") for _, d in off) < 4.5:
        errs.append("「没装料」「关着」这几处是说明文字，要有 4.5:1（上游用禁用的灰，浅色时 3:1 都不到）")
    if worst("var(--danger)", "--danger-tint") < 4.5:
        errs.append("红字压在浅红底上要有 4.5:1")
    bar = [(m, d["padding"]) for m, sel, d in rules if sel == ".orca-parity .compact-topbar" and "padding" in d]
    if bar != [("(min-width: 900px)", "0 calc(28px + var(--loft-sbw, 0px)) 0 28px")]:
        errs.append(f"第二行的左右边距要和别的几页一样：左 28px，右 28px 再加上别的页右边给滚动条留的那一条（--loft-sbw，loft.js 从顶栏抄来的）：读到 {bar}")
    shut = [(m, sel) for m, sel, d in rules if ".app-menu-button" in sel and d.get("display") == "none"]
    lines = [m for m, sel, d in rules if sel == ".orca-parity .app-menu-button::before" and "content" in d and "currentColor" in d.get("background", "")]
    if shut != [("", ".orca-parity .app-menu-button > img")] or lines != [""]:
        errs.append(f"最左边那个菜单：电脑、手机上都只把上游的彩色标志换成三条横线，按钮本身不能收起来（Edit、Calibration、Settings、Help 都只在里面）：收起来的 {shut}，三条横线在 {lines}")
    dark = [d.get("color", "") for sel, d in rule('[data-loft-ink="dark"]') if css_weight(sel) > (0, 2, 1)]
    if len(dark) != 1 or min(contrast(dark[0], c) for c in ("#FF6A13", "#FFFFFF", "#F5C400")) < 4.5:
        errs.append(f"橙色、黄色、白色的料，料槽号要是黑字，有 4.5:1（上游给橙色的是白字，2.8:1）：读到 {dark}")
    if [1 for _, sel, d in rules if "--section-radius" in d or re.search(r"\.chip\b", sel)]:
        errs.append("--section-radius 和 .chip 上游都没有：写了也不起作用，别再加回来")
    return errs


@needed
def slicer_errors(files: dict) -> list:
    errs = []
    look = re.sub(r"/\*.*?\*/", "", files["layer/loft-slicer.css"], flags=re.S)
    if not re.search(r"\.pk-name\[data-loft\]\s*\{[^}]*font-size:\s*0", look) or not re.search(r"\.pk-name\[data-loft\]::before\s*\{[^}]*content:\s*attr\(data-loft\)", look):
        errs.append("layer/loft-slicer.css: 打印机按钮上要盖掉上游写的机型、显示 data-loft 里的名字，不然 loft.js 写了名字也看不见")
    if '#modeSeg [data-mode="floor"] { order: 0; }' not in files["layer/loft.css"]:
        errs.append("layer/loft.css: 上游把首页的页签固定在第一个，不改回来「总览」排不到最前")
    return errs + print_page_errors(files) + door_errors(files) + one_start_errors(files) + no_ace_errors(files) + log_in_again_errors(files) + kept_errors(files) + handover_errors(files)


# ---------------------------------------------------------------- 上游的名字
#   我们的样式和脚本盖在上游的页面上，靠的是它的类名、编号、变量、函数名还是那几个。下面几段是从真的上游文件里抄来的原文，只留用得到的行，
#   一行也不要自己编：PF 是 PrintFloor 0.31.0；KS 是「打印」页 kobra-s1-print 2.3.0（两个都是 MIT，见 THIRD_PARTY_NOTICES.md）。
#   「切片」页是 AGPL 的，不抄它的原文，只在 slicer_names.json 里记它有哪些名字。以后多用了一个名字，测试会说少了它，去真的文件里抄一行补上。
PF = {
    "index.html": r"""<body>
    <div class="seg mode-seg" id="modeSeg" role="group" aria-label="App" hidden>
      <button type="button" data-mode="floor" aria-pressed="true">PrintFloor</button>
    <span class="mode-pick" id="modePickWrap" hidden><select id="modePick" aria-label="App"></select></span>
        <button type="button" data-view="full" aria-pressed="true">Full</button>
    <div class="set-pane" id="setPane">
      <div class="set-part set-card" data-topic="general" data-title="Name and appearance">
        <div class="set-row"><div><b>Locations</b><small>Rooms and places, and their order</small></div><button type="button" class="btn" id="layoutBtn" aria-label="Change locations">Change</button></div>
  <section class="grid" id="grid" aria-label="Printers"></section>
  <section class="apps" id="appsHost" aria-label="App" hidden></section>
  <section class="wall" id="wall" aria-label="Camera wall" hidden>
<dialog class="cam-dlg" id="camDlg" aria-labelledby="camTitle">
  <div class="sheet-head">
  <div class="cam-view"><button type="button" class="icon-btn cam-step" data-cam-step="-1" aria-label="Previous printer" title="Previous printer">‹</button>
<img id="camImg" alt="Live camera" hidden><iframe id="camFrame" title="Smooth camera video" hidden allow="autoplay"></iframe><p class="muted" id="camMsg">Connecting to the camera…</p></div>
""",
    "app.js": r"""const ACTIVE = new Set(["printing", "preparing", "paused"]);
  el.className = "card" + (compact ? " compact" : row ? " row" : lane ? " ln" : "");
  el.dataset.id = p.id;
  el.dataset.state = p.status?.state || "unknown";
    <div class="card-head">
      <div class="card-name"><h3>${esc(p.name)}${updDot(p)}</h3><p>${modelLine(p)}</p></div>
    <div class="media">${thumbEl(p)}${ringEl(st, color)}</div>
      <dl class="facts">
        <div class="fact"><dt>Done at</dt><dd>${showJob && ACTIVE.has(st.state) ? esc(fmtEta(job.eta)) : ""}</dd></div>
    <div class="lc lc-progress">${pct == null ? "" : `<span class="bar" aria-hidden="true"><i style="width:${Math.min(100, Math.max(0, pct)).toFixed(1)}%;${color ? ` background:${esc(color)}` : ""}"></i></span><b>${Math.round(pct)}%</b>`}</div>
    <div class="lc lc-time">${cyc || esc(time)}</div>
  return `<div class="ring" role="img" aria-label="${pct == null ? "No job progress" : `${Math.round(pct)} percent done`}">
      <circle class="arc" cx="50" cy="50" r="${r}" fill="none" stroke="${esc(stroke)}" stroke-width="11"
    <div class="ring-text"><b>${pct == null ? "" : Math.round(pct) + "%"}</b><small>${esc(sub)}</small></div>
  const ph = `<span class="icon-ph" aria-hidden="true"></span>`;
  return `<span class="icon-stack">${camBtn(p) || ph}${pwrBtn(p) || ph}${screenBtn(p)}${window.panelBtn ? window.panelBtn(p) : ""}</span>`;
        el.innerHTML = `<button type="button" class="cam-open" data-cam-open aria-label="Open ${esc(p.name)} camera"><img alt="${esc(p.name)} camera" hidden><span class="cam-msg">Connecting…</span></button><figcaption></figcaption>`;
  dlg.classList.toggle("full", on);
""",
    "panel.js": r"""  return `<option value="-1">Don't use</option>` + slots.map((s) =>
""",
    "shell.js": r"""    const f = document.createElement("iframe");
    f.className = "app-frame";
""",
    "app.css": r""":root {
  --surface: #FBFCFD;
  --ink: #18212B;
  --printing: #1D6FD1;
  --paused: #A86F00;
  --font: "Barlow", system-ui, "Segoe UI", Roboto, sans-serif;
}
  color: var(--state); background: color-mix(in srgb, var(--state) 13%, transparent);
.btn {
.pill {
.thumb {
.icon-stack { display: inline-grid; grid-template-rows: 36px 36px; grid-auto-flow: column; grid-auto-columns: 36px; gap: 4px; align-items: center; flex: none; }
.card.compact .card-head .icon-stack { margin-left: auto; flex: none; }
""",
    "theme.css": r""":root {
  --radius-row: 14px;
}
""",
    "pf-ui.css": r""":root:root:root[data-look="b"] :focus-visible { outline: 2px solid var(--violet); outline-offset: 2px; }
:root:root:root[data-look="b"]:is(.in-shell, :has(> body.in-shell)) .top:not([hidden]) { min-height: 0; padding: 12px var(--page-x);
  border: 0; border-bottom: 1px solid var(--line); border-radius: 0; background: var(--surface); box-shadow: none; backdrop-filter: none; }
""",
    "fonts/inter-latin-wght-normal.woff2": "", "fonts/inter-tight-latin-wght-normal.woff2": "",  # 只看在不在
}
PF_REST = {  # launcher_errors 自己另造了的那几样：页面的头尾、loft-pages.css 读的变量、USED 里的函数
    "index.html": r"""<html lang="en" data-look="b">
</head>
</body>
""",
    "theme.css": r""":root {
  --radius-pill: 999px;
  --canvas-dark: #17191C;
}
""",
    "pf-ui.css": r""":root:root:root[data-look="b"] { color-scheme: light;
  --bg: #F2F2F5; --surface: #FFFFFF; --surface-2: #F5F5F7; --ink: #1D1D1F; --muted: #6E6E73; --line: #E3E3E8; --track: #ECECF0;
  --violet: #0A66D6; --violet-soft: #E6F0FC; --violet-ink: #0A58BA; --on-violet: #FFFFFF;
  --printing: #0A66D6; --done: #1E9E5A; --paused: #C27A0A; --fail: #D7263D; --idle: #8E8E93; --denied: #8E8E93;
  --shadow-card: 0 1px 2px rgba(0,0,0,.05); --shadow-shell: 0 1px 2px rgba(0,0,0,.04), 0 12px 32px -18px rgba(0,0,0,.18);
  --shadow-primary: 0 1px 2px rgba(0,0,0,.1); --shadow-pop: 0 10px 30px -12px rgba(0,0,0,.25); --shadow-dialog: 0 30px 80px rgba(0,0,0,.45);
  --font-sans: "Inter", system-ui, "Segoe UI", sans-serif; --font: var(--font-sans); --font-num: "Inter Tight", "Inter", system-ui, sans-serif;
  --radius-card: 14px; --radius: 14px; --radius-shell: 18px; --radius-pop: 10px; --radius-row: 10px; --radius-btn: 8px; --radius-input: 8px;
  --ctl-h: 36px; --ctl-h-sm: 30px; --ctl-x: 14px; --ctl-fs: 14px; --field-fs: 14px; --page-x: 28px;
  --tab-ink: color-mix(in srgb, var(--muted) 72%, var(--ink)); --xs-shadow: 0 1px 2px rgba(0,0,0,.05); }
:root:root:root[data-look="b"][data-theme="dark"] { color-scheme: dark;
""",
    "app.js": r"""const $ = (s, el = document) => el.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g,
const state = { printers: [], catalog: [], account: null, detailsId: null, view: "full", overlayId: null,
function kv(rows) {
function renderDetails() {
  const p = state.printers.find((x) => x.id === state.detailsId);
        ["Firmware", `${esc(st.firmware)}${st.update_available ? ` <span class="upd-note">Update available: ${esc(st.update_available)}</span>` : ""}`],
function fmtDur(s) {
function fmtTemp(t) {
function thumbEl(p, big = false) {
function ringEl(st, color) {
function pillText(st, withStage = false, p = null) {
  morphChildren(target, tpl.content);
function morphChildren(oldParent, newParent) {
function pillEl(st, p) {
  if (!pillWhy(st, p)) return `<span class="pill" title="${esc(pillTitle(st, p))}">${esc(text)}</span>`;
function renderAll() {
async function api(method, url, body) {
function openCamera(id) {
  const dlg = $("#camDlg"), img = $("#camImg"), msg = $("#camMsg");
  $("#camFrame").removeAttribute("src"); $("#camDlg").dataset.for = "";
  if (viaCloud(p) && p.camera?.kind === "builtin") return "";
  const cb = e.target.closest("[data-camera]");
function camFullNow() { return $("#camDlg").classList.contains("full"); }
function setCamFull(on) {
var wall = { on: false, loops: new Map() };   // var: renderSummary may run before this line
function startTile(id) {
  const es = new EventSource("/api/events");
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
""",
    "panel.js": r"""async function openPanel(id) {
""",
    "shell.js": r"""    f.dataset.app = a.key;
      pick.replaceChildren(...[...seg.querySelectorAll("[data-mode]")].map((b) => new Option(b.textContent, b.dataset.mode)));
      if (t === "light" || t === "dark") root.dataset.theme = t; else delete root.dataset.theme;
  window.pfShell = {
    open(key, route) {
""",
}
# loft.js 用到的上游函数、变量和写法（launcher.py 的 USED 是手写的一份，这里再数一遍：那边删掉一条，这里就红）
PF_WORDS = """el esc state fmtDur fmtTemp thumbEl ringEl pillText pillEl title renderAll api openCamera camImg for builtin data-camera camFullNow setCamFull wall loops startTile ACTIVE
              openPanel app textContent theme pfShell open kv Firmware detailsId morphChildren"""
PF_DRESSED = ".btn .pill .thumb"  # loft.js 给自己的元素用的上游类，样子要由上游的样式表给
PF_PICKED = '#camDlg #camImg #camMsg #modeSeg #modePick #appsHost #wall .card .cam-msg [data-id=""] [data-mode] iframe img option span'  # loft.js 拿来找元素的
KS = {
    "index.html": r"""<body>
<header><h1 data-i18n="app.title">3D printing</h1><span id="device">Kobra S1</span><button type="button" id="s-open" class="head-btn" aria-haspopup="dialog"><svg aria-hidden="true" viewBox="0 0 24 24" width="20" height="20">
  <section id="overview" class="overview" data-i18n-aria-label="overview.label" hidden></section>
<main id="page-start">
  <section class="card">
    <h2 data-i18n="model.title">1. Model</h2>
        <button type="button" class="choice" role="radio" data-value="90" aria-checked="false">90°</button>
    <button id="slice" class="primary" disabled data-i18n="slice.button">Slice</button>
        <a id="download" class="btn" href="#" data-i18n="result.download">Download file</a>
    <div class="head-row"><h2 data-i18n="printer.title">Printer</h2><span id="p-state" class="badge" tabindex="-1" hidden><span class="dot" aria-hidden="true"></span><span id="p-state-text"></span></span></div>
    <div class="controls" id="p-controls" hidden>
    <details class="fold" id="f-camera"><summary data-i18n="camera.title">Camera</summary>
    <button type="button" id="h-open" class="history-btn"><span data-i18n="history.title">History</span> <span id="h-count" class="muted"></span><span aria-hidden="true" class="arrow">›</span></button>
    <h3 data-i18n="spools.title">ACE spools</h3>
    <ul id="spools-short" class="spools-short"></ul>
    <details class="fold" id="f-spools"><summary data-i18n="spools.manage">Manage spools</summary>
    <h3 data-i18n="options.color">Colour (ACE slot)</h3>
    <div id="slot-choice" class="buttons" role="radiogroup" data-i18n-aria-label="options.colorLabel"></div>
    <p class="note" data-i18n="pd.dryingNote"></p>
<main id="page-history" hidden>
  <div class="page-head"><button type="button" id="h-back" class="back"><span aria-hidden="true">‹</span> <span data-i18n="history.back">Back</span></button><h2 id="h-title" tabindex="-1" data-i18n="history.title">History</h2></div>
    <ul id="history" class="list"></ul>
<main id="page-stats" hidden>
    <p class="note" id="st-note"></p>
<footer id="footer"></footer>
    <div id="pd-printer-row" class="row" hidden><label for="pd-printer" data-i18n="printer.title">Printer</label><select id="pd-printer"></select></div>
    <label class="confirm"><input type="checkbox" id="pd-bed"> <span data-i18n="pd.bedClear">The print bed is empty and clean.</span></label>
    <div class="buttons">
<dialog id="settings" aria-labelledby="s-title">
    <fieldset>
      <legend data-i18n="settings.printers">Printers</legend>
      <input id="s-keep" type="number" min="5" max="200" step="1" inputmode="numeric" aria-describedby="s-keep-note">
      <h3 id="mc-title"></h3>
""",
    "app.js": r"""      const b = document.createElement('button'); b.type = 'button'; b.className = 'p-card'; b.dataset.id = d.id;
      b.innerHTML = '<span class="p-img"></span><span class="p-text"><strong class="p-name"></strong><span class="badge"><span class="dot" aria-hidden="true"></span><span class="p-label"></span></span>'
        + '<span class="p-info muted"></span></span><span class="p-arrow" aria-hidden="true">▾</span><span class="p-bar" aria-hidden="true" hidden><span></span></span>';
    const k = document.createElement('button'); k.type = 'button'; k.id = 'motion'; k.className = 'text-btn';
    const k = document.createElement('div'); k.className = 'buttons assign'; k.setAttribute('role', 'group'); k.setAttribute('aria-label', when ? t('history.assignFrom', { when }) : t('history.assignNoDate'));
    + `<rect x="80" y="${p(-15)}" width="26" height="12" rx="2" class="screen"/><rect x="82" y="${p(-13)}" width="9" height="2" rx="1" class="screen-status"/></svg>`;
  return `<svg class="pimg ${art}" viewBox="0 0 120 ${oy + 114}" aria-hidden="true" focusable="false"><defs>${defs}</defs>${ace}`
    const l = document.createElement('label'); l.className = 'check-row';
    const l = document.createElement('span'); l.className = 'mc-name';
  if (z.light) l.setAttribute('aria-pressed', z.light.on ? 'true' : 'false');
async function api(path, opt = {}) {
let printerList = [];
let allState = {};
async function printerSwitch(id) {
  $('printer-card').dataset.for = forId;
async function historyLoad() {
function printDialog(j, keep = false) {
function pdCheck() { $('pd-start').disabled = !(printerReady && $('pd-bed').checked && curJob); }
$('pd-bed').onchange = pdCheck;
  $('pd-start').disabled = true; $('pd-status').textContent = t('pd.starting');
  } catch (e) { $('pd-status').textContent = t('common.error', { msg: e.message }); pdCheck(); }
""",
    "i18n.js": r"""    'pd.start': 'Druck starten',
    'pd.start': 'Start print',
""",
    "style.css": r""".card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 1rem; }
  border-radius: 16px; background: var(--card); color: var(--text); box-shadow: var(--shadow); }
  border: 1px solid var(--field-border); background: var(--bg); color: var(--text); }
.muted { color: var(--muted); }
.note, footer { color: var(--muted); font-size: .875rem; }
.primary { background: var(--accent); color: var(--accent-text); border-color: var(--accent); font-weight: 600; }
.primary { background: var(--accent-fill, var(--accent)); border-color: var(--accent-fill, var(--accent)); }
.choice[aria-checked="true"] { background: var(--selected); border-color: var(--accent); font-weight: 600; }
.badge.done .dot, .badge.ready .dot { background: var(--ok); }
.warning { color: var(--red); }
.pimg .symbol { fill: var(--warn); }
.warn-text { color: var(--warn-text); font-weight: 600; }
details.fold.changed > summary .value { color: var(--accent-light, var(--accent)); font-weight: 600; }
.list { list-style: none; margin: 0; padding: 0; display: grid; gap: .5rem; }
.buttons { display: flex; flex-wrap: wrap; gap: .5rem; margin-bottom: .5rem; }
  .buttons .btn, .buttons .primary { flex: 1 1 100%; justify-content: center; }
.swatch { width: 22px; height: 22px; border-radius: 50%; border: 1px solid var(--border); display: inline-block; }
""",
}
KS_WORDS = "api printerList printerSwitch for historyLoad printDialog printerReady onchange starting catch Start starten"  # print_page.py 的 USED，同上
KS_DRESSED = ".btn .buttons .card .list .muted .note .primary .swatch"     # print-wide.js 给自己的元素用的上游类，样子要由 style.css 给



def picked(css: str, own=frozenset()) -> set:
    """一份样式表点到的上游名字：另数一遍，不用被测的那个 names()，它漏数了也要看得出来。"""
    found = set()
    for _, sel, d in css_rules(css):
        found |= set(re.findall(r"(?<![\w-])--[\w-]+", " ".join([*d, *d.values()])))
        found |= {x for x in re.findall(r"\[[^\]]*\]|:lang\(\w+\)|::?[\w-]+|[.#]?[A-Za-z][\w-]*", sel) if x[0] != ":"}
    return {x for x in found if "loft" not in x} - own


def renamed(name: str, text: str) -> str:
    """上游把一个名字改了：整个名字后面多一个 X（modeSeg → modeSegX），别的一个字不动。"""
    if name[0] != "[":
        bare = re.escape(name.lstrip(".#"))
        return re.sub(rf"(?<![\w-]){bare}(?![\w-])" if name[0] in ".#-" else rf"""(?<=[<"'`]){bare}(?![\w-])""", lambda m: m[0] + "X", text)
    key, value = re.match(r"""\[([\w-]+)[*~|^$]?=?["']?([^"'\]]*)""", name).groups()
    if key == "src":                                      # 图标的地址：改最后那一截（/images/、dark/、.svg）
        part = re.findall(r"/?[\w-]+/|\.\w+", value)[-1]
        return text.replace(part, part[:2] + "X" + part[2:])
    if value in ("", "true", "false"):
        return re.sub(rf"(?<![\w-])({key}|dataset\.{key.removeprefix('data-')})(?![\w-])", r"\1X", text)
    return re.sub(rf"""({key}["'`]?[=:]["'`]?|["'`]){re.escape(value)}(?![\w-])""", lambda m: m[0] + "X", text)


def rename_all(names, up: dict) -> dict:
    """样式表里只改变量：类名在样式表里还留着、页面上已经没有了，也要算少了。"""
    return {f: functools.reduce(lambda text, n: renamed(n, text), [n for n in sorted(names) if n.startswith("--") or not f.endswith(".css")], t) for f, t in up.items()}


def elsewhere(names, sets, page: str) -> tuple:
    """名字改了以后，原来那个词在别处碰巧还有：都不在它该在的位置上，不能算它还在。→ (放进脚本里的, 放进样式表里的)
    sets 是我们自己写值的变量：上游还写着它、可是已经不读它了，也算少了；我们只读的那些反过来。"""
    js, css = [], []
    for n in sorted(names):
        word = n.lstrip(".#")
        key, value = re.match(r"""\[?([\w-]*)[*~|^$]?=?["']?([^"'\]]*)""", n).groups()
        if n[0] in ".#":
            js.append(f'  look("{n}", "{word}", `<i class="old-{word}" title="{word}">`);')
        elif n[0] == "-":
            css.append(f".old {{ {n}: 0; }}" if n in sets else f".old {{ top: var({n}); }}")
        elif n[0] == "[" and value not in ("", "true", "false") and re.search(rf"(?<![\w-]){key}=[\"']", page):  # 页面上写死了几个值的，脚本里另有这个词也不算
            camel = re.sub(r"-(\w)", lambda m: m[1].upper(), key.removeprefix("data-"))
            js.append(f'  old.dataset.{camel} = now; look("{value}");')
    return "\n".join(js) + "\n", "\n".join(css) + "\n"


def written(css: str) -> set:
    """一份样式表自己写值的变量。"""
    return {k for _, _, d in css_rules(css) for k in d if k.startswith("--")}


def refusal(run, *args):
    """跑一次启动时的检查：照常启动给 None；不肯启动，给它说少了的那几个（说的不是这一句，或者是崩了，就给原话）。"""
    try:
        run(*args)
    except AssertionError as e:
        said = re.fullmatch(r"upstream changed what .+? build on: (\[.*\])", str(e), re.S)
        return ast.literal_eval(said.group(1)) if said else [str(e)]
    except (Exception, SystemExit) as e:  # noqa: BLE001
        return [f"崩了：{e!r}"]
    return None


def unsaid(words: str, said) -> list:
    """words 里，说出来的那几条都没提到的。以 . # - [ / 开头的是样式和选择器那边报的，不算。"""
    told = [x for x in said or [] if x[0] not in ".#-[/"]
    return [w for w in words.split() if not any(re.search(rf"(?<![\w-]){re.escape(w)}(?![\w-])", x) for x in told)]


def same_version(start, up: dict, loft: pathlib.Path, index: pathlib.Path) -> list:
    """词表的两个文件排在网页最前面、一前一后、不推迟；网址后面的版本号跟着内容走：改了一个字，人那边就要换新的。"""
    errs, tag = [], re.compile(r'<script src="[^"]*/(loft-(?:zh|words)\.js)\?v=(\w+)" data-for="(?:floor|print)"></script>')
    def tags():
        start(up)
        page = index.read_text(encoding="utf-8")
        return tag.findall(page.partition("</head>")[0])
    before = tags()
    if [n for n, _ in before] != ["loft-zh.js", "loft-words.js"]:
        return [f"词表的两个文件要写在 </head> 前面，先 loft-zh.js 再 loft-words.js，不能推迟：{before}"]
    for n, _ in before:
        text = (loft / n).read_text(encoding="utf-8")
        (loft / n).write_text(text + "// 改了一个字\n", encoding="utf-8")
        if {v for _, v in tags()} & {v for _, v in before}:
            errs.append(f"{n} 改了，网址后面的版本号没有变：浏览器会一直用旧的")
        (loft / n).write_text(text, encoding="utf-8")
    tags()
    return errs


@once
def home_names(ours: tuple) -> tuple:
    """launcher.py 的 add_page_files()，真的跑：上游是原样时照常启动；我们用到的名字、规则、字体改了一个，就不启动，还说得出是哪个。"""
    ours, errs = dict(ours), []
    up = {n: PF.get(n, "") + PF_REST.get(n, "") for n in {**PF, **PF_REST}}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        (tmp / "loft").mkdir()
        for n, text in ours.items():
            (tmp / "loft" / n[6:]).write_text(text, encoding="utf-8")
        ns = {}
        for node in ast.parse(ours["layer/launcher.py"]).body:  # 只取这三个函数、大写的常量和 import；整个文件在 launcher_errors 里跑
            called = {getattr(node, "name", ""), *(getattr(t, "id", "") for t in getattr(node, "targets", []))}
            if isinstance(node, ast.Import) or called & {"names", "missing", "add_page_files"} or any(x.isupper() for x in called):
                with contextlib.suppress(Exception):
                    exec(compile(ast.Module([node], []), "launcher.py", "exec"), ns)
        ns |= {"HERE": tmp / "loft", "tempfile": types.SimpleNamespace(gettempdir=lambda: str(tmp)), "GZipMiddleware": None, "JSONResponse": None, "HTMLResponse": None}

        def start(up):
            shutil.rmtree(tmp / "up", ignore_errors=True)
            for n, text in up.items():
                (tmp / "up" / n).parent.mkdir(parents=True, exist_ok=True)
                (tmp / "up" / n).write_text(text, encoding="utf-8")
            ns["web"] = types.SimpleNamespace(STATIC=tmp / "up", RevalidatedStatic=None)
            return refusal(ns["add_page_files"])

        if (said := start(up)) is not None:
            return (f"layer/launcher.py: 上游没有变也不肯启动：{said}。真的上游里有的话，去那里抄一行补进测试的 PF；没有的话，是我们的样式、脚本写错了名字",)
        if errs := same_version(start, up, tmp / "loft", tmp / "static/index.html"):
            return tuple(f"layer/launcher.py: {e}" for e in errs)
        # 三个文件各管各的：一次只留一个，不然少核了一个文件，会被另一个文件里同样的名字遮住
        sources = {"loft.css": picked(ours["layer/loft.css"], {"canvas"}), "loft.js": set(PF_PICKED.split()), "loft-pages.css": set(re.findall(r"var\((--[\w-]+)\)", ours["layer/loft-pages.css"]))}
        for one, names in sources.items():
            for n in sources:
                (tmp / "loft" / n).write_text(ours[f"layer/{n}"] if n == one else "", encoding="utf-8")
            gone, (js, css) = rename_all(names, up), elsewhere(names, written(ours[f"layer/{one}"]), up["index.html"] + up["app.js"])
            if lost := sorted(names - set(start({**gone, "app.js": gone["app.js"] + js, "app.css": gone["app.css"] + css}) or [])):
                errs.append(f"layer/launcher.py: {one} 用到的这几个名字，上游改了（原来那个词别处还有，不算）也照样启动，或者没说出来是它：{lost}")
        for n in sources:
            (tmp / "loft" / n).write_text(ours[f"layer/{n}"], encoding="utf-8")
        for n, spot in ((".icon-ph", 'class="icon-ph"'), ("#modeSeg", 'id="modeSeg"')):  # 只改元素上的那一处，别处的一个字不动
            moved = {f: text.replace(spot, spot[:-1] + 'X"') for f, text in up.items()}
            if (said := start({**moved, "app.js": moved["app.js"] + f'  look("{n}", "{n[1:]}");\n'})) != [n]:
                errs.append(f"layer/launcher.py: 上游的元素上没有 {n} 了、别处还有这个词，也要不启动，而且只说它：{said}")
        said = start({f: functools.reduce(lambda text, n: renamed(n, text), PF_DRESSED.split(), text) if f.endswith(".css") else text for f, text in up.items()}) or []
        if lost := [c for c in PF_DRESSED.split() if f"{c} (css)" not in said]:
            errs.append(f"layer/launcher.py: loft.js 自己的元素用上游的这几个类，它的样式表里没有了也照样启动，那几块就没有样子了：{lost}")
        if (said := start(rename_all({".icon-ph"}, up))) != [".icon-ph"]:
            errs.append(f"layer/launcher.py: 上游只改了 .icon-ph 一个名字，也要不启动，而且只说它：{said}")
        if lost := unsaid(PF_WORDS, start(rename_all([f".{w}" for w in PF_WORDS.split()], up))) \
                + sorted(set(re.findall(r"window\.(?!loft)(\w+) = ", ours["layer/loft.js"])) - set(PF_WORDS.split())):
            errs.append(f"layer/launcher.py: loft.js 用到的这几个上游函数、写法不在 USED 里，上游改了也照样启动：{lost}")
        bar, ring = "pf-ui.css: .in-shell .top", "pf-ui.css: :focus-visible"
        box = next(line for line in up["pf-ui.css"].splitlines() if " :focus-visible {" in line)
        for want, old, new in ((ring, "outline: 2px solid", "outline: 1px solid"), (ring, '"b"] :focus-visible', '"b"] .btn:focus-visible'), (ring, box, f"@media print {{ {box} }}"),
                               (bar, " background: var(--surface);", ""), (bar, "border: 0; border-bottom: 1px solid var(--line);", ""), (bar, " padding: 12px var(--page-x);", ""),
                               (bar, " .top:not([hidden])", " .bar:not([hidden])"), (bar, "in-shell", "embedded"), (".in-shell", "in-shell", "embedded")):
            said = start({**up, "pf-ui.css": up["pf-ui.css"].replace(old, new)})
            if old not in up["pf-ui.css"] or not [x for x in said or [] if x.startswith(want)]:
                errs.append(f"layer/launcher.py: 自己的两页靠 pf-ui.css 的这一条（{want}），它从 {old!r} 变成 {new!r} 也照样启动：{said}")
        for font in [n for n in up if n.startswith("fonts/")]:
            if f"/static/{font}" not in (start({n: text for n, text in up.items() if n != font}) or []):
                errs.append(f"layer/launcher.py: 上游没有 {font} 了也照样启动，几个页面的字体就变了")
    return tuple(errs)


@once
def print_names(ours: tuple) -> tuple:
    """print_page.py 的 patch()，真的跑：同上。它核的是没动过的原文，所以赶在改页面之前就要拦下。"""
    ours, errs = dict(ours), []
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        (tmp / "loft").mkdir()
        for n, text in ours.items():
            (tmp / "loft" / n[6:]).write_text(text, encoding="utf-8")
        ns = {"__name__": "start", "__file__": str(tmp / "loft/print_page.py")}
        exec(compile(ours["layer/print_page.py"], "print_page.py", "exec"), ns)
        up = {**KS, "index.html": KS["index.html"] + "</head></body>\n" + "".join(f'<p id="{i}"></p>\n' for i in sorted(set(re.findall(r'(?:\$|section)\("([\w-]+)"\)', ours["layer/print-wide.js"]))))}
        for name, old, _new, n in ns["EDITS"]:            # 它接着要改的那几处，照样放上
            up[name] = up.get(name, "") + (old + "\n") * n

        def start(up):
            shutil.rmtree(tmp / "up", ignore_errors=True)
            (tmp / "up").mkdir()
            for n, text in up.items():
                (tmp / "up" / n).write_text(text, encoding="utf-8")
            return refusal(ns["patch"], tmp / "up")

        if (said := start(up)) is not None:
            return (f"layer/print_page.py: 上游没有变也不肯启动：{said}。真的那一页里有的话，去那里抄一行补进测试的 KS；没有的话，是我们的样式、脚本写错了名字",)
        if errs := same_version(start, up, tmp / "loft", tmp / "up/index.html"):
            return tuple(f"layer/print_page.py: {e}" for e in errs)
        names = picked(ours["layer/print-wide.css"], {"canvas", "output", ".framed", ".calibrating", "--page-x", '[data-theme="light"]', '[data-theme="dark"]'}) | {"section", ".head-row"}
        gone, (js, css) = rename_all(names, up), elsewhere(names, written(ours["layer/print-wide.css"]), up["index.html"] + up["app.js"])
        if lost := sorted(names - set(start({**gone, "app.js": gone["app.js"] + js, "style.css": gone["style.css"] + css}) or [])):
            errs.append(f"layer/print_page.py: print-wide.css、print-wide.js 用到的这几个名字，上游改了（原来那个词别处还有，不算）也照样启动，或者没说出来是它：{lost}")
        if (said := start(rename_all({"#h-count"}, up))) != ["#h-count"]:
            errs.append(f"layer/print_page.py: 上游只改了 #h-count 一个名字，也要不启动，而且只说它：{said}")
        if lost := unsaid(KS_WORDS, start(rename_all([f".{w}" for w in KS_WORDS.split()], up))):
            errs.append(f"layer/print_page.py: print-wide.js 用到的这几个上游函数、写法不在 USED 里，上游改了也照样启动：{lost}")
        said = start({**up, "style.css": functools.reduce(lambda text, n: renamed(n, text), KS_DRESSED.split(), up["style.css"])}) or []
        if lost := [c for c in KS_DRESSED.split() if f"{c} (style.css)" not in said]:
            errs.append(f"layer/print_page.py: 我们自己的元素用上游的这几个类，它的样式表里没有了也照样启动，那几块就没有样子了：{lost}")
        (tmp / "loft/print-wide.js").write_text(ours["layer/print-wide.js"].replace('make("', 'build("'), encoding="utf-8")
        if start(up) is None:
            errs.append("layer/print_page.py: 从 print-wide.js 里一个上游类也没读出来（造元素的写法变了），等于没有核，也照样启动")
    return tuple(errs)


@once
def theme_names(launcher: str, css: str, js: str) -> tuple:
    """「切片」页在另一个容器里，启动时核不了它的名字：slicer_names.py 对着跑起来的站点核过一遍，把有的记在 slicer_names.json 里，这里对着那份记录看。"""
    noted, (names, _) = json.loads(slicer_names.NOTED.read_text(encoding="utf-8")), slicer_names.wanted(launcher, css, js)
    errs = [] if noted["image"] == slicer_names.digest() else ["compose.yaml 换了 PancakeSlicer 的镜像：把站点跑起来，再跑 python3 tests/slicer_names.py <网址> --write"]
    if missed := sorted((picked(css) | {"button", ".browser-notice", '[role="menuitem"]', '[aria-label="Printer"]', ".pk-name"}) - set(names)):
        errs.append(f"layer/launcher.py: names() 漏数了样式和脚本用到的这几个名字：{missed}")
    if new := sorted(set(names) - set(noted["names"])):
        errs.append(f"「切片」页：用到了还没对着真的那一页核过的名字 {new}。把站点跑起来，再跑 python3 tests/slicer_names.py <网址> --write")
    return tuple(errs)


@once
def small_look_errors(pages: str, slicer: str) -> tuple:
    """样式：挂墙屏的五处、「已取走」在触屏上的高度、三维画面读的颜色。"""
    try:
        rules, blocks = css_rules(pages), {sel: d for _, sel, d in css_rules(slicer)}
        return tuple(f"layer/loft-pages.css: {e}" for e in wall_look(rules) + touch_look(rules)) + tuple(f"layer/loft-slicer.css: {e}" for e in hex_look(blocks))
    except Exception as e:  # noqa: BLE001
        return (f"样式表读不出要查的东西：{e!r}",)


def wall_look(rules: list) -> list:
    """挂在墙上的屏幕没有人去滚、去点：一屏要放得下，标题、机名、状态都要看得见。"""
    errs = []
    one = lambda want, key: [d[key] for _, sel, d in rules if sel == want and key in d]  # noqa: E731
    if [sel for _, sel, d in rules for part in css_list(sel) if "clip-path" in d and not part.startswith(".framed ") and part != "thead"]:
        errs.append("标题只有嵌在标签栏里（.framed）才收起来：挂墙屏上没有标签栏，它是唯一的标题")
    if gone := [sel for _, sel, d in rules if d.get("display", "").startswith("none") and sel not in ("[hidden]", ".shot span:empty")]:
        errs.append(f"样式里不把东西藏起来（要藏的由 loft-pages.js 写 hidden）：{gone}。卡片头藏了，机名和状态就都没有了")
    pad = [[float(n) for n in re.findall(r"(\d*\.?\d+)rem", v)] for v in one(".wall body", "padding")]
    if len(pad) != 1 or max(pad[0][0], pad[0][2 if len(pad[0]) > 2 else 0]) > 1:
        errs.append(f"挂墙屏：上下留白各不超过 1rem，再多底下就空出一条（3rem 是 53px）：{pad}")
    size = [re.fullmatch(r"clamp\(12px, min\((\d*\.?\d+)vh, (\d*\.?\d+)vw\), (\d+)px\)", d["font-size"]) for _, sel, d in rules if sel.startswith("html.wall") and "font-size" in d]
    if len(size) != 1 or not size[0] or float(size[0][1]) > 1.7 or float(size[0][2]) > 1 or int(size[0][3]) > 32:
        errs.append("挂墙屏的字号跟着屏幕走，但不能超过 1.7vh / 1vw / 32px：排法全按 rem 算，再大一屏放不下，打印机卡片被裁掉（3vh 时 1204px 的内容只有 672px 的地方）")
    fixed = [(sel, d["grid-template-columns"]) for _, sel, d in rules if sel.split()[-1] == ".numbers" and ".task" not in sel and "auto-f" not in d.get("grid-template-columns", "auto-f")]
    if len(fixed) != 3 or [1 for _, v in fixed if len(re.findall("minmax\\(", v)) != len(re.findall(r"minmax\(min-content, ", v))]:
        errs.append(f"总览上大的数一个字也不截：写死几列的那几条（平常的宽屏一条，带鱼屏中英文各一条），每一列最窄都是 min-content，哪一格长就往旁边借：{fixed}")
    word = lambda key: {v for text in one(".wall .pill", key) for v in re.findall(r"--[\w-]+", text)}  # noqa: E731
    if not word("color") or not word("background") or word("color") & word("background"):
        errs.append(f"挂墙屏：状态那一格是实心的，字不能和底同一个颜色：字 {word('color')}，底 {word('background')}")
    return errs


def touch_look(rules: list) -> list:
    """给某一种按钮另写了高度的，触屏那一条也要给它另写：button.taken 比 button 重，只写 button 的 44px 压不过它。"""
    errs = []
    tall = [(i, m, part, d["min-height"]) for i, (m, sel, d) in enumerate(rules) for part in css_list(sel) if "min-height" in d and re.match(r"button(?![\w-])", part.split()[-1])]
    for i, _, part, _ in [x for x in tall if not x[1]]:
        if not [1 for j, m, other, v in tall if m == "(pointer: coarse)" and other == part and j > i and re.fullmatch(r"\d+px", v) and int(v[:-2]) >= 44]:
            errs.append(f"{part}：手指点的屏幕上也要有 44px，写在它自己那条后面（只写 button 的那条比它轻，压不过，「已取走」就只有 36px）")
    return errs if any(part == "button.taken" for _, _, part, _ in tall) else ["找不到「已取走」（button.taken）的高度"]


def hex_look(blocks: dict) -> list:
    """「切片」页的三维画面自己读这几个变量，只认 #rrggbb：写成 rgb()、var() 它就用回自己的深灰。"""
    read = ("--canvas", "--bed-plate", "--bed-texture", "--bed-grid", "--bed-outline", "--accent", "--line-strong", "--danger")
    bad = [f"{look or '深色'} {k}: {d.get(k)}" for look in ("", '[data-loft-theme="light"]') for d in [blocks.get(":root:root:root.orca-parity" + look, {})]
           for k in read if not re.fullmatch(r"#[0-9A-Fa-f]{6}", d.get(k, ""))]
    return [f"三维画面读的这几个颜色，亮暗两套都要写成六位的 #rrggbb：{bad}"] if bad else []


# 总览一屏看全：真的浏览器里排一遍。上面那些核的是样式表怎么写，这里核的是写出来的东西在四种屏上放不放得下、两张卡齐不齐。
# 上游 pf-ui.css、loft-theme.css 里管到这一页的那几条（浅色那一套）；字体换成量过宽度的 Liberation Sans，
# 放大到和 Inter 一样宽（Next.js 给 Inter 配备用字体也是这几个数）：中文用系统里的
SCREEN_UP = """
@font-face { font-family: Inter; src: local("Liberation Sans"); font-weight: 100 599; size-adjust: 107.4%; ascent-override: 90.2%; descent-override: 22.48%; line-gap-override: 0%; }
@font-face { font-family: Inter; src: local("Liberation Sans Bold"); font-weight: 600 900; size-adjust: 107.4%; ascent-override: 90.2%; descent-override: 22.48%; line-gap-override: 0%; }
:root { --radius-pill: 999px; --canvas-dark: #17191C; }
:root:root:root[data-look="b"] { --bg: #F2F2F5; --surface: #FFFFFF; --surface-2: #F5F5F7; --ink: #1D1D1F; --muted: #6E6E73; --line: #E3E3E8; --track: #ECECF0; --violet: #0A66D6; --violet-soft: #E6F0FC; --violet-ink: #0A58BA;
  --printing: #0A66D6; --done: #1E9E5A; --paused: #C27A0A; --fail: #D7263D; --idle: #8E8E93; --denied: #8E8E93; --font-sans: "Inter", system-ui, "Segoe UI", sans-serif; --font-num: "Inter Tight", "Inter", system-ui, sans-serif;
  --radius-card: 14px; --radius-row: 10px; --radius-btn: 8px; --radius-input: 8px; --ctl-h: 36px; --ctl-h-sm: 30px; --ctl-x: 14px; --ctl-fs: 14px; --page-x: 28px; }
:root:root:root[data-look="b"] :is(.panel, .card) { border-radius: var(--radius-card); border: 1px solid var(--line); }
:root:root:root[data-look="b"] .chip:not(button) { border-radius: 999px; font-size: 12px; font-weight: 500; }
:where(:root[data-look="b"]) { scrollbar-gutter: stable; }
:root:root:root[data-look="b"]:is(.in-shell, :has(> body.in-shell)) .top:not([hidden]) { min-height: 0; padding: 12px var(--page-x); border: 0; border-bottom: 1px solid var(--line); border-radius: 0; background: var(--surface); }
"""
# 页面里的假网站，和量尺寸的那一段。量完把结果告诉外面那一页，外面那一页都收齐了写进自己的 <pre>，浏览器最后把整页打印出来
SCREEN_JS = r"""
const [WHICH, LANG] = new URLSearchParams(location.hash.slice(1)).getAll("a"), DATA = { ...SITE.all, ...SITE[WHICH] };
Object.defineProperty(navigator, "language", { get: () => LANG });
Date.now = () => 1798278400000;
window.fetch = async (url) => { const it = DATA[url.split("?")[0]]; return { ok: !!it, status: it ? 200 : 404, headers: { get: () => "application/json" }, json: async () => structuredClone(it || {}) }; };
window.loftCam = (_id, o) => o.say(""); window.loftShape = () => {};
const measure = () => {
  const root = document.documentElement, one = innerWidth >= 1200 && document.body.dataset.page === "overview", bad = [], box = (e) => e.getBoundingClientRect(), round = (e) => { const r = box(e); return [r.x, r.y, r.width, r.height].map(Math.round); };
  const all = (sel, from = document) => [...from.querySelectorAll(sel)], own = (e) => `${e.tagName}.${e.className} ${e.textContent.slice(0, 40)}`, px = (sel) => parseFloat(getComputedStyle(document.querySelector(sel)).fontSize), title = document.querySelector("h1");
  const whole = innerWidth >= 1200 && document.body.dataset.page !== "people";      // 电脑上「总览」「控制」一屏放得下；「人员」是几张长表，照常往下滚
  if (root.scrollWidth > root.clientWidth || whole && Math.max(root.scrollHeight, document.body.scrollHeight) > innerHeight) bad.push(`要滚动：${root.scrollWidth}×${Math.max(root.scrollHeight, document.body.scrollHeight)}，屏幕 ${root.clientWidth}×${innerHeight}`);
  const unseen = (e) => !!e && (getComputedStyle(e).clipPath !== "none" || unseen(e.parentElement));      // 裁成看不见的，连它里头的：收起来的标题、手机上「人员」表的表头
  for (const e of all("*", document.body)) {
    const r = box(e), c = getComputedStyle(e), shut = (v) => v !== "visible";
    if (e.closest("dialog, option") || !e.getClientRects().length || c.visibility === "hidden" || unseen(e)) continue;
    if (r.left < -1 || r.right > innerWidth + 1 || one && (r.top < -1 || r.bottom > innerHeight + 1)) bad.push(`在屏幕外面：${own(e)}`);
    if (shut(c.overflowY) && e.scrollHeight > e.clientHeight + 1) bad.push(`高度不够，被裁掉：${own(e)} ${e.scrollHeight} > ${e.clientHeight}`);
    if (shut(c.overflowX) && e.scrollWidth > e.clientWidth + 1 && !e.matches(".job b, .list li > :is(b, .open), .task b") && !(e.matches(".list li > .who") && innerWidth < 3440 && e.clientWidth >= 60)) bad.push(`宽度不够，字被截掉：${own(e)} ${e.scrollWidth} > ${e.clientWidth}`);      // 只有文件名可以截短；2560 宽时最长的那种（有照片、已取消、十几个小时），文件名短到头了，人名再短一点
    if (e.matches("dl > div") && e.scrollWidth > e.clientWidth + 1) bad.push(`伸进了旁边那一格：${own(e)} ${e.scrollWidth} > ${e.clientWidth}`);
    const up = e.parentElement.closest(".card, .shot, .part, .list ul"), u = up && box(up);
    if (u && (r.left < u.left - 1 || r.top < u.top - 1 || r.right > u.right + 1 || r.bottom > u.bottom + 1)) bad.push(`伸到格子外面：${own(e)}`);
  }
  for (const e of all(".top > *")) if (e.getClientRects().length && !e.textContent && !e.childElementCount) bad.push(`顶上那一行里有一格是空的，白占一份间距：${own(e)}`);
  for (const h of all(".card.printer > .head")) {
    const a = box(h), name = box(h.querySelector("h2")), pill = box(h.querySelector(".pill"));
    if (Math.abs(name.left - a.left) > 1 || Math.abs(pill.right - a.right) > 1 || pill.top > name.bottom && name.width + pill.width + 12 <= a.width) bad.push(`名字在左、状态在右，放得下就在同一行：${round(h)} ${round(h.querySelector("h2"))} ${round(h.querySelector(".pill"))}`);
  }
  const clock = all(".top time").some((e) => e.getClientRects().length), rest = all(".card.printer .bar.rest").map((e) => getComputedStyle(e).visibility + (box(e).height > 4));
  const seen = (sel, from) => all(sel, from).filter((e) => e.getClientRects().length), bars = seen(".pickup");
  for (const bar of bars) {
    const a = box(bar), b = box(bar.parentElement), over = seen(".views button", bar.parentElement).filter((e) => box(e).bottom > a.top);
    if (Math.abs(a.bottom - b.bottom) > 1 || Math.abs(a.width - b.width) > 1 || over.length) bad.push(`「已取走」那一条要贴着画面下沿、和画面一样宽，画面上的按钮让到它上面：${round(bar)} 画面 ${round(bar.parentElement)}，压住了 ${over.map((e) => e.textContent)}`);
  }
  const across = (e) => [...e.children].sort((a, b) => box(a).left - box(b).left);
  const text = (e) => { const r = document.createRange(); r.selectNodeContents(e); return r.getBoundingClientRect(); };       // 字本身占的那一块，不是装它的格子
  const lines = all(".list li:has(> .dot)").map((e) => { const last = e.lastElementChild, a = text(last), b = box(e); return [last.textContent, +(b.height / parseFloat(getComputedStyle(e).lineHeight)).toFixed(1), a.left >= b.left && a.right <= b.right + 1 && last.scrollWidth <= last.clientWidth + 1]; });
  const place = (e, up) => { const a = round(e), b = round(up); return [a[0] - b[0], a[1] - b[1], a[2], a[3]]; };
  return { bad, fonts: [...document.fonts].map((f) => f.status).join(), text: document.body.innerText.replace(/\s+/g, " "), title: title.checkVisibility() && round(title)[2] > 1, bars: bars.length, clock, rest, top: round(document.querySelector(".top")), chip: round(document.querySelector(".stat")),
    steps: seen(".steps").map((e) => across(e).map((x) => x.textContent || "|").join(" ")), task: seen(".task .numbers").map((e) => across(e).map((x) => [x.dataset.k, Math.round(box(x).left - box(e).left)])),
    ...(one ? { px: [".facts dt", ".facts dd", ".numbers dd", ".top .stat"].map(px), rows: all(".list ul").map((ul) => ul.children.length), lines, gaps: all(".numbers").map((n) => [...n.children].slice(1).map((e, i) => Math.round(box(e).left - text(n.children[i].querySelector("dd")).right))),
      grid: all(".card.printer").map((c) => Object.fromEntries([".shot", ".part", ".job", ".numbers", ".facts"].map((s) => [s, place(c.querySelector(s), c)]).concat([["cells", all(".facts > *", c).map((e) => place(e, c))], ["heads", all(".numbers > *", c).map((e) => place(e, c))]]))) } : {}) };
};
addEventListener("load", () => setTimeout(() => parent.postMessage({ at: location.hash, got: measure() }, "*"), 1500));
"""


def screen_site() -> dict:
    """三种情形下网站的回答：都闲着（板上都有做好的）；一台在打，今天打完；两台都在打，一台明天、一台后天打完。数都往宽里写（一千多层、四卷四种料）：放得下它们，平常的也就放得下。"""
    ann = "Ann Example"
    slots = [{"present": True, "color_hex": c, "material": m} for c, m in (("#FF6A13", "PLA"), ("#FFFFFF", "PETG"), ("#1A1A1A", "TPU"), ("#0A66D6", "ASA"))]
    long = "20261227-031624-Stacking tray for small parts and a second_lid M3_8 self-tapping x4_plate(01)_PLA_12h45m"
    none = dict.fromkeys(("name", "file_name", "progress_pct", "elapsed_s", "remaining_s", "layer", "total_layers", "sub_state"))
    busy = lambda name, left: {**none, "name": name, "file_name": f"{name}.gcode", "progress_pct": 43, "elapsed_s": 38820, "remaining_s": left, "layer": 1054, "total_layers": 1225}  # noqa: E731
    def one(i, name, job, left=0):  # noqa: E306
        hot = 220 if job else 0
        return {"id": i, "name": name, "host": "192.168.1.50", "camera": {"kind": "h264"}, "by": ann, "plate": None if job else {"result": "finished"}, "second": "Top view", "status": {
            "connection": "online", "state": "printing" if job else "idle", "busy_with": None, "firmware": "2.7.2.7", "fans": [{"key": "part", "percent": 100}, {"key": "aux", "percent": 100}], "errors": [],
            "filament": [{"slots": slots}], "temps": [{"key": "nozzle", "current": hot or 27.4, "target": hot}, {"key": "bed", "current": 60, "target": 60 if job else 0}], "job": busy(job, left) if job else none}}
    files = [{"kind": "job", "job": f"f{i}", "model": f"{long if i % 2 else 'other'} {i}.gcode", "time": "2026-12-27 16:16", "printed": [], "values": {"print_time": "12h 45m"}, "filaments": [{"type": m, "grams": 112.4, "index": 0, "color": "#fff"} for m in (("PLA", "PETG", "TPU", "ASA") if i % 4 == 3 else ("PLA",))]} for i in range(30)]
    past = [{"id": i, "printer_id": "ab"[i % 2], "printer_name": ("Left Kobra S1", "Right Kobra S1")[i % 2], "job": f"{long} {i}", "file_name": f"{long if i % 2 else 'other'} {i}.gcode", "result": ("finished", "cancelled")[i % 2], "print_seconds": 45900, "ended_at": "2026-12-25T21:04:00+00:00"} for i in range(30)]
    panel = {"light": True, "speed": 2, "speeds": {"1": "Silent", "2": "Standard", "3": "Sport"}, "blocked": None, "calibrating": False, "fans": [{"key": "part", "percent": 100}, {"key": "aux", "percent": 100}],
             "heaters": [{"key": "nozzle", "min": 170, "max": 300, "current": 220, "target": 220}, {"key": "bed", "min": 0, "max": 110, "current": 60, "target": 60}]}
    who = [{"name": f"{ann} {i}", "admin": not i, "groups": ["printer-admins"], "first_seen": "2026-12-25T10:00:00Z", "last_seen": "2026-12-26T04:00:00Z", "prints": 12} for i in range(4)]
    acts = [{"at": "2026-12-26T04:00:00Z", "by": ann, "via": "web", "actor": None, "printer": "right-kobra-s1", "action": "print.start", "target": f"{long}.gcode", "detail": None, "reason": None, "ok": True} for _ in range(30)]
    two = lambda a, b: {"/api/printers": [one("a", "Left Kobra S1", *a), one("b", "Right Kobra S1", *b)]}  # noqa: E731
    return {"all": {"/api/printers/a/panel": panel, "/api/printers/b/panel": panel, "/print/api/history": files, "/api/history": past, "/print/api/projects": {}, "/print/api/targets": {f"f{i}": "right-kobra-s1" for i in range(30)}, "/api/photos": [f"{i}.jpg" for i in range(30)],
                    "/api/history/summary": {"printers": [{"printer_id": i, "printer_name": "", "total_jobs": 128, "total_seconds": 1234567, "success_rate": .97} for i in "ab"]}, "/api/loft/me": {"name": ann, "admin": True, "groups": []},
                    "/api/loft/owners": {"jobs": {str(i): ann for i in range(30)}, "running": {}}, "/print/api/senders": {f"f{i}": ann for i in range(30)}, "/api/loft/people": {"people": who, "gate": {"groups": ["printer-admins"], "manage": "https://x/"}}, "/api/loft/activity": {"events": acts}, **{f"/print/api/jobs/f{i}/shape": {"size": [245.4, 161.2, 125.3], "layers": [1]} for i in range(30)}},
            "idle": two(("",), ("",)), "one": two((f"{long} 1", 45710), ("",)), "both": two((f"{long} 1", 64000), ("other 2", 171000))}


def find_chrome() -> str:
    """Playwright 带的 Chromium：在 ~/.cache/ms-playwright（Playwright 的镜像里在 /ms-playwright），别的地方用 LOFT_CHROME 指。"""
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "/ms-playwright", "/ms-playwright", str(pathlib.Path.home() / ".cache/ms-playwright")]
    found = [p for kind, names in (("chromium_headless_shell", ("chrome-headless-shell", "headless_shell")), ("chromium", ("chrome",))) for r in roots for name in names for p in pathlib.Path(r).glob(f"{kind}-*/*/{name}")]
    return os.environ.get("LOFT_CHROME") or next((str(p) for p in found), "")


def no_browser() -> str:
    """浏览器用不了的话，说缺什么、怎么装；用得了是空的。run.py 一开头就问，免得跑了一分钟才知道。"""
    if not (chrome := find_chrome()):
        return "No Chromium was found. Install one as the README describes under \"Tests\", or set LOFT_CHROME=/path/to/chrome."
    try:
        done = subprocess.run([chrome, "--version"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"{chrome} does not start ({type(e).__name__}). Is that the right file?"
    if done.returncode:
        return f"{chrome} does not start: {(done.stderr.strip().splitlines() or ['no reason given'])[-1][:200]}\nMissing system libraries: python -m playwright install-deps chromium-headless-shell"
    if shutil.which("fc-match") and "Liberation Sans" not in subprocess.run(["fc-match", "Liberation Sans"], capture_output=True, text=True, timeout=60).stdout:
        return "The font Liberation Sans is missing (Debian and Ubuntu: apt install fonts-liberation fonts-noto-cjk)."
    return ""


SCREENS = ((1440, 900), (1920, 1080), (2560, 1080), (3440, 1440))
ENDS = {"idle": [], "one": ["23:28"], "both": ["{} 04:33", "12-28 10:16"]}      # 照 SCREEN_JS 里写死的此刻（柏林 12-26 10:46）：今天完、明天完、隔几天完
BROWSER_S = 300                                        # 开一次浏览器最多等多久：平时两三秒，只防真的卡死
BAR = 61                                               # 顶栏的高度：总览在标签栏里的时候，占的是它下面那一块


def browse(pages: dict, cases: list) -> list:
    """宽的当是用鼠标的电脑，窄的当是用手指的手机：样式里有 (pointer: fine)、(pointer: coarse) 两套，一个浏览器只能是一种，所以各开一个。
    一个浏览器里最多摆 20 张：八十多张一起摆要 600 多 MB，故障注入几个一起跑，4 GB 的容器就不够了，越跑越慢。"""
    hands = [w < 900 for _, w, _ in cases]
    mine = {touch: [c for c, t in zip(cases, hands) if t == touch] for touch in set(hands)}
    got = {touch: iter([g for n in range(0, len(all_), 20) for g in browse_one(pages, all_[n:n + 20], touch)]) for touch, all_ in mine.items()}
    got = [next(got[touch], None) for touch in hands]
    return got if not [g for g in got if not isinstance(g, dict)] else [next((g for g in got if isinstance(g, str)), "浏览器没量完")]


def browse_one(pages: dict, cases: list, touch: bool) -> list:
    """开一次浏览器：pages 是 {文件名: 网页}，cases 是 [(地址, 宽, 高)]，各在一个框里排一遍，每一页自己量好了 postMessage 出来。答的是按 cases 的次序量到的数；没量成就是一句话。"""
    if not (chrome := find_chrome()):
        return ["找不到浏览器，排出来是什么样没有核（不算通过）：playwright install chromium，或者用 LOFT_CHROME 指一个 Chromium"]
    frames = "".join(f'<iframe src="{at}&n={n}" style="position:absolute;inset:0;border:0;width:{w}px;height:{h}px"></iframe>' for n, (at, w, h) in enumerate(cases))
    outer = ("<!doctype html><pre></pre><script>const all = {}; addEventListener('message', (e) => { if (!e.data.at) return; const n = new URLSearchParams(e.data.at.slice(1)).get('n'); "
             "if (e.data.tall) { document.querySelectorAll('iframe')[n].style.height = e.data.tall + 'px'; return; } all[n] = e.data.got; "
             "document.querySelector('pre').textContent = btoa(unescape(encodeURIComponent(JSON.stringify(all)))); });</script>" + frames)
    with tempfile.TemporaryDirectory(dir="/tmp", ignore_cleanup_errors=True) as tmp:  # 写明 /tmp：浏览器自己的一大堆文件不放内存盘（容器里只有 64 MB）
        for name, text in {**pages, "index.html": outer}.items():
            (pathlib.Path(tmp) / name).write_text(text, encoding="utf-8")
        try:
            r = subprocess.run([chrome, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage", "--no-first-run", f"--user-data-dir={tmp}/profile", "--window-size=3440,1440", "--virtual-time-budget=6000",
                                "--blink-settings=" + ",".join(f"{who}PointerType{s}={2 if touch else 4},{who}HoverType{s}={1 if touch else 2}" for who, s in (("primary", ""), ("available", "s"))), "--dump-dom", f"file://{tmp}/index.html"],
                               capture_output=True, text=True, timeout=BROWSER_S, env={**os.environ, "TZ": "Europe/Berlin"})      # 写死时区：不然「今天完」「明天完」跟着跑测试的机器变
        except subprocess.TimeoutExpired:
            return [f"浏览器 {BROWSER_S} 秒还没量完，像是卡死了，这一次没有结论：再跑一遍，还这样就看那台机器"]
    got = re.search(r"<pre>([\w+/=]+)</pre>", r.stdout)
    got = json.loads(base64.b64decode(got.group(1))) if got else {}
    return [got[str(n)] for n in range(len(cases))] if len(got) == len(cases) else [f"浏览器没量完：{len(got)} / {len(cases)}，rc={r.returncode} {r.stderr[-300:]}"]


@once
def screen_reads(page: str, js: str, css: str) -> list:
    """每一种屏 × 每一种情形 × 挂墙屏 / 标签栏里 × 中英文，量出来的数。「控制」「人员」和手机也各排一遍。一共两三秒。"""
    page = re.sub(r"<(link rel=\"stylesheet\"|script)[^\n]*\n", "", page)
    site = json.dumps(screen_site(), ensure_ascii=False)
    page = page.replace("</head>", f"<style>{SCREEN_UP}</style>\n<style>{css}</style>\n<script>const SITE = {site};{SCREEN_JS}</script>\n<script>{js}</script>\n</head>")
    langs = ("en", "zh-CN")
    cases = [("overview", w, h - (0 if wall else BAR), wall, what, lang) for w, h in SCREENS for wall in (True, False) for what in ("idle", "one", "both") for lang in langs]
    cases += [(p, w, h - BAR, False, "one", lang) for w, h in (*SCREENS, (390, 844)) for p in ("overview", "control", "people") if p != "overview" or w < 1200 for lang in langs]
    cases += [(p, 390, 844 - BAR, False, "both", lang) for p in ("overview", "control") for lang in langs]
    cases += [("control", w, h - BAR, False, what, lang) for w, h, what in (*((*s, "both") for s in SCREENS), (1280, 1024, "one")) for lang in langs]
    got = browse({f"{p}.html": page.replace("{page}", p) for p in ("overview", "control", "people")}, [(f"{p}.html{'?wall=1' if wall else ''}#a={what}&a={lang}", w, h) for p, w, h, wall, what, lang in cases])
    return got if len(got) < len(cases) else [(*c, g) for c, g in zip(cases, got)]


@once
def screen_errors(page: str, js: str, css: str) -> tuple:
    """总览四种屏都要一屏看全，控制在电脑上也是：不出滚动条，没有哪样东西被裁掉、伸到格子外面；两张卡一格对一格；挂墙屏上没有人名。几页顶上那一行一样高。"""
    errs = []
    for read in screen_reads(page, js, css):
        if isinstance(read, str):
            return (read,)
        name, w, h, wall, what, lang, m = read
        bad = m["bad"][:3]
        if m["fonts"] != "loaded,loaded":
            return ("浏览器里没有 Liberation Sans，量出来的宽度不能作数（Debian、Ubuntu 上装 fonts-liberation）",)
        if m["title"] != wall:
            bad.append("大标题只有挂墙屏上有：在标签栏里，亮着的页签就是标题")
        if not wall and w >= 900 and (m["top"][3], m["chip"][0], m["chip"][1], m["chip"][3]) != (61, 28, 12, 36):
            bad.append(f"顶上那一行六页要一样：高 61，第一个数在 (28, 12)、高 36；读到 {m['top']} {m['chip']}")
        if name in ("overview", "control") and m["bars"] != (0 if wall else {"idle": 2, "one": 1, "both": 0}[what]):
            bad.append(f"板上还有东西的，画面下沿有「已取走」那一条；挂墙屏上没有人点，不放。读到 {m['bars']} 条")
        if m["clock"] != (w >= 560):
            bad.append("右上角的时间，手机上不写（它会单独占掉一行），别的都写")
        if name == "overview" and m["rest"] != ["hiddentrue"] * {"idle": 2, "one": 1, "both": 0}[what]:
            bad.append(f"没在打的那台，进度条看不见、位置留着：{m['rest']}")
        if name == "control" and (m["steps"] != ["−5 | +5"] * 4 or len(m["task"]) != 2 or m["task"][0] != m["task"][1]):
            bad.append(f"温度那一行，从左到右是 −5、数、+5；两台任务下面那排数一样多、一列对一列：{m['steps']} {m['task']}")
        if name != "people" and (lost := [want for e in ENDS[what] if (want := e.format("明天" if lang == "zh-CN" else "tomorrow")) not in m["text"]]):
            bad.append(f"「预计完成」应该写着 {lost}：没写，后面量的就不是今天完、明天完、隔几天完这三种")
        if wall and "Example" in m["text"]:
            bad.append("挂墙屏上写出了人名")
        if m.get("grid"):
            one, two = ([v for k, g in sorted(card.items()) for v in ([x for cell in g for x in cell] if k == "cells" else g if k != "heads" else ())] for card in m["grid"])
            short, (shot, part) = min(len(card["cells"]) for card in m["grid"]), (m["grid"][0][k] for k in (".shot", ".part"))
            if short < 10 or max(abs(x - y) for x, y in zip(one, two)) > 1:
                bad.append(f"两张卡要一格对一格（差 1px 以内），下面的数至少 10 格：{m['grid']}")
            if w / h < 2.1 and any(abs(a[0] - b[0]) > 1 for card in m["grid"] for a, b in zip(card["heads"], card["cells"][:len(card["heads"])], strict=True)):
                bad.append(f"大的数和它下面的数，四列要上下对齐（差 1px 以内）：{[[c[0] for c in card[k][:4]] for card in m['grid'] for k in ('heads', 'cells')]}")
            if shot[2] < 400 or abs(shot[3] / shot[2] - 9 / 16) > .01 or part[2] < 215:
                bad.append(f"画面要是完整的 16:9、至少 400 宽，模型图至少 215 宽：{shot} {part}")
            if min(m["rows"][1:]) < 3:
                bad.append(f"任务队列、最近打印记录各要放得下 3 行：{m['rows']}")
            if w / h >= 2.1:
                if not [x for x in m["lines"] if x[0] == "12-25 22:04"] or [x for x in m["lines"] if x[1] > 1.7 or not x[2]]:
                    bad.append(f"带鱼屏上，任务队列、最近打印记录一条只占一行，最后的用时、时间要完整看得见，写了人名、写着「有照片」的也是：{m['lines']}")
                if [g for g in m["gaps"] if min(g) < 10 or g[2] < 15]:
                    bad.append(f"带鱼屏上，四个大的数之间都要空开（至少 10px），「已用时间」和「层数」之间至少 15px，不然两个数连成一串：{m['gaps']}")
            big = (16, 20, 36) if h > 1200 else (12.9, 16, 29)      # 2560×1080 只有这么高，画面还要完整，字就到这么大
            if w >= 2400 and not wall and not (all(x >= y for x, y in zip(m["px"], big)) and m["px"][3] == 14):
                bad.append(f"很宽的屏上，标签、小的数、大的数至少 {big} px，顶上那一行不变：{m['px']}")
        errs += [f"{name} {w}×{h}{'（挂墙屏）' if wall else ''} {what} {lang}：{b}" for b in bad]
    return tuple(errs)


# 「控制」页打开的头几秒：卡片一放上来，「暂停」「停止打印」就不许再动，不然人正要点，点到的是空处。网络慢时，字体、链接、画面都可能比数据晚到：
# 让字体最晚、链接最晚、字体一直不来各走一遍；摄像头那一格把四种样子走一遍：正在连、没有画面、有画面、又断了；最后窗口矮 32 像素（浏览器顶上冒出一条提示），再矮 200（真的在改窗口大小，画面要跟着缩）
STILL_JS = r"""
const [LAST, LANG] = new URLSearchParams(location.hash.slice(1)).getAll("a"), wait = (ms) => new Promise((r) => setTimeout(r, ms));
const DATA = { ...SITE.all, "/api/printers": SITE.both["/api/printers"].map((p, i) => ({ ...p, layer: i ? "stock" : "rinkhals" })), "/api/printers/a/console": { url: "http://x/" } }, LATE = { "/api/printers": 100, "/api/printers/a/panel": 200, "/api/printers/b/panel": 500, "/api/printers/a/console": LAST === "link" ? 1100 : 300 };
Object.defineProperty(navigator, "language", { get: () => LANG });
Date.now = () => 1798278400000;
window.fetch = async (url) => { const at = url.split("?")[0], it = DATA[at]; await wait(LATE[at] || 0); return { ok: !!it, status: it ? 200 : 404, headers: { get: () => "application/json" }, json: async () => structuredClone(it || {}) }; };
document.fonts.load = async () => { if (LAST === "never") await new Promise(() => {}); await wait(LAST === "fonts" ? 1200 : 100); document.body.style.letterSpacing = ".12em"; return []; };      // 字体到了，字的宽窄就变了
window.loftShape = () => {};
window.loftCam = (_id, o) => { for (const [ms, text] of [[0, o.words.connecting], [1700, `${o.words.none}: ${"HTTP 502 ".repeat(40)}`], [2100, ""], [2500, o.words.none]]) setTimeout(() => o.say(text), ms); };
const seen = [], began = performance.now(), at = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top].map((n) => Math.round(n * 10) / 10); };
const look = () => [...document.querySelectorAll(".card.printer")].map((c) => ({ shot: Math.round(c.querySelector(".shot").getBoundingClientRect().height * 10) / 10, dead: [...c.querySelectorAll(".task + .row button")].filter((b) => b.disabled).length,
  buttons: [...c.querySelectorAll(".task + .row button")].filter((b) => b.getClientRects().length).slice(0, 2).map((b) => [b.textContent, ...at(b)]) }));
const note = (say) => { const now = look(); if (now.length && (say || JSON.stringify(now) !== JSON.stringify(seen.at(-1)?.now))) seen.push({ ms: Math.round(performance.now() - began), say, now }); };
addEventListener("load", async () => {
  const steady = setInterval(note, 20), tall = innerHeight;
  await wait(3200);
  for (const [say, less] of [["bar", 32], ["resized", 232]]) { parent.postMessage({ at: location.hash, tall: tall - less }, "*"); await wait(200); dispatchEvent(new Event("resize")); await wait(100); if (innerHeight === tall - less) note(say); }      // 快进的时钟里，浏览器自己那一下 resize 不一定来得及
  clearInterval(steady);
  parent.postMessage({ at: location.hash, got: { seen } }, "*");
});
"""


@once
def still_errors(page: str, js: str, css: str) -> tuple:
    """「控制」页：每台的「暂停」「停止打印」从放上来那一刻起，一个像素都不动；放上来就能点；画面那一格四种样子一样高。电脑和手机都量。"""
    page = re.sub(r"<(link rel=\"stylesheet\"|script)[^\n]*\n", "", page).replace("{page}", "control")
    page = page.replace("</head>", f"<style>{SCREEN_UP}</style>\n<style>{css}</style>\n<script>const SITE = {json.dumps(screen_site(), ensure_ascii=False)};{STILL_JS}</script>\n<script>{js}</script>\n</head>")
    cases = [(w, h - BAR, last, lang) for w, h in ((1440, 900), (1100, 1000), (390, 844)) for last in ("fonts", "link", "never") for lang in ("en", "zh-CN")]
    got = browse({"control.html": page}, [(f"control.html#a={last}&a={lang}", w, h) for w, h, last, lang in cases])
    if len(got) < len(cases):
        return tuple(got)
    errs = []
    for (w, h, last, lang), seen in zip(cases, (g["seen"] for g in got)):
        at, steady, then = f"control {w}×{h} {lang}，{ {'fonts': '字体', 'link': '链接'}.get(last, '字体一直没')}{'来' if last == 'never' else '最晚到'}：", list(itertools.takewhile(lambda x: not x.get("say"), seen)), {x["say"]: x["now"] for x in seen if x.get("say")}
        if not steady or len(then) != 2:
            errs.append(f"{at}没量成：{seen[:2]}")
            continue
        first = steady[0]["now"]
        if [[b[0] for b in c["buttons"]] for c in first] != [["Pause", "Stop print"] if lang == "en" else ["暂停", "停止打印"]] * 2 or any(c["dead"] for c in first):
            errs.append(f"{at}卡片放上来的时候，两台的「暂停」「停止打印」就都在、都能点：{first}")
        if moved := [x for x in steady if x["now"] != first]:
            errs.append(f"{at}画面、字体、链接先后到的时候，按钮和画面那一格一个像素都不能动。{steady[0]['ms']} 毫秒时 {first}，{moved[0]['ms']} 毫秒时 {moved[0]['now']}")
        if not 700 < steady[0]["ms"] < 2100:
            errs.append(f"{at}字体和链接等一等，但最多等 1.5 秒：{steady[0]['ms']} 毫秒时才（就）放上来")
        if then["bar"] != steady[-1]["now"]:
            errs.append(f"{at}窗口矮了 32 像素（浏览器冒出一条提示），按钮不能跟着动：{steady[-1]['now']} → {then['bar']}")
        if w > 700 and not all(b["shot"] < a["shot"] for a, b in zip(then["bar"], then["resized"])):
            errs.append(f"{at}窗口真的改矮了，画面要跟着缩：{then['bar']} → {then['resized']}")
    return tuple(errs)


# 「打印」「设备」两页是上游的，我们只加样式：摆几样要紧的东西，配上抄来的上游样式，看盖上我们的以后真的显示成什么样。print.css、floor.css 里的几条从真的那两份抄的
PRINT_UP = """
* { box-sizing: border-box; } body { margin: 0; font: 16px/1.5 system-ui; background: var(--bg); color: var(--text); }
main { max-width: 900px; margin: 0 auto; padding: 0 1rem 2rem; display: grid; gap: 1rem; } .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 1rem; }
.buttons { display: flex; flex-wrap: wrap; gap: .5rem; margin-bottom: .5rem; }
button, .btn { font: inherit; min-height: 44px; padding: .5rem 1rem; border-radius: 10px; border: 1px solid var(--border); background: var(--card); color: var(--text); text-decoration: none; display: inline-flex; align-items: center; }
.primary { font-weight: 600; } @media (max-width: 600px) { .card { padding: .75rem; } .primary { width: 100%; } .buttons .btn, .buttons .primary { flex: 1 1 100%; justify-content: center; } }
.list { list-style: none; margin: 0; padding: 0; display: grid; gap: .5rem; } .list li { border-radius: 10px; padding: .6rem .75rem; min-width: 0; } .list .buttons { margin: .4rem 0 0; } .list .buttons button, .list .buttons .btn { min-height: 44px; padding: .35rem .8rem; font-size: .9rem; }
.badge { display: inline-flex; align-items: center; gap: .4rem; padding: .2rem .7rem; border-radius: 999px; font-size: .875rem; font-weight: 600; background: var(--bg); border: 1px solid var(--border); }
.badge .dot { position: relative; width: .55rem; height: .55rem; border-radius: 50%; background: var(--muted); } .badge.done .dot, .badge.ready .dot { background: var(--ok); } [hidden] { display: none !important; }
.overview { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(320px, 100%), 1fr)); gap: .75rem; } .p-card { display: grid; grid-template-columns: auto 1fr auto; gap: .35rem .75rem; align-items: center; text-align: left; padding: .75rem; }
.p-img svg { display: block; width: 104px; height: 90px; } .p-text { display: grid; gap: .2rem; min-width: 0; justify-items: start; } .p-name { font-size: 1.05rem; } .p-info { font-size: .875rem; } .p-arrow { color: var(--muted); }
"""
FLOOR_UP = """
:root { --font: var(--font-sans); } :where(:root[data-look="b"] .btn) { display: inline-flex; align-items: center; justify-content: center; gap: 6px; }
:root:root:root[data-look="b"] .btn { min-height: var(--ctl-h); padding: 0 var(--ctl-x);
  border: 1px solid var(--line); border-radius: var(--radius-btn); background: var(--surface); color: var(--ink); box-shadow: var(--xs-shadow);
  font: 500 var(--ctl-fs)/1.25 var(--font); white-space: nowrap; text-decoration: none; cursor: pointer; }
* { box-sizing: border-box; } body { margin: 0; } dl { margin: 0; } .card { display: flex; flex-direction: column; gap: 12px; padding: 16px; } .grid { display: grid; gap: 14px; } .card-head { display: flex; gap: 8px; } .media { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.card-body { display: flex; flex-direction: column; gap: 10px; } .facts { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px 10px; } .fact dd { margin: 0; white-space: nowrap; } .fact dd:empty::after { content: "\\00a0"; } .app-frame { display: block; width: 100%; height: 100px; background: var(--bg); }
"""
SAMPLE_JS = r"""
const all = (sel, from = document) => [...from.querySelectorAll(sel)], seen = (e) => e.getClientRects().length > 0, box = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom].map(Math.round); }, css = (e, k) => getComputedStyle(e)[k];
const PRINT = () => ({ said: all(".pair").map((e) => all(".badge", e).filter(seen).map((x) => x.textContent)), dot: all(".pair .badge").filter(seen).map((e) => css(e.firstChild, "backgroundColor")), screen: all(".screen-status").map((e) => css(e, "fill")), warn: css(document.querySelector("#warn"), "color"),
  spare: all(".buttons").map((e) => e.clientWidth - [...e.children].reduce((n, b) => n + b.getBoundingClientRect().width, 0) - 4 * parseFloat(css(e, "columnGap")))[0], tops: all(".buttons > *").map((e) => box(e)[1]), over: all(".buttons > *").filter((e) => box(e)[2] > box(e.closest("li"))[2]).length, wide: document.documentElement.scrollWidth - document.documentElement.clientWidth, gone: ["#motion", "#s-open", "#s-open svg"].map((q) => seen(document.querySelector(q))),
  arrow: [box(document.querySelector(".p-arrow")), css(document.querySelector(".p-arrow"), "fontSize"), ["content", "width"].map((k) => getComputedStyle(document.querySelector(".p-arrow"), "::before")[k]).join()], room: box(document.querySelector(".overview")), cards: all(".overview")[0].children.length && all(".p-card", all(".overview")[0]).map(box), rows: [0, -1].map((n) => all(".p-text").at(n)).map((e) => { const r = document.createRange(); r.selectNodeContents(e.firstChild); return [Math.ceil(r.getBoundingClientRect().width), ...[...e.children].filter(seen).map(box)]; }),
  lap: all(".p-text").filter((e) => { const r = new Range(); r.selectNodeContents(e.querySelector(".p-name")); const [a, b] = [box(r), all(".badge", e).filter(seen).map(box)[0]]; return b && a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3]; }).map((e) => e.textContent),
  ace: [false, true, false].map((on) => { document.documentElement.classList.toggle("loft-ace", on); return all(".ace").filter(seen).length; }), aces: all(".ace").length });
const FLOOR = () => { const root = document.documentElement, look = (app) => { document.body.dataset.app = app; return [css(root, "backgroundColor"), css(document.body, "backgroundColor")]; };
  return { shown: all(".facts").map((dl) => all("dt", dl).filter(seen).map((e) => e.textContent)), cards: all(".two > .card").map((c) => [c, ...["media", "card-body"].map((n) => c.querySelector("." + n))].map(box)), alone: box(document.querySelector(".one > .card")), page: look(""), framed: look("control"), taken: css(document.querySelector(".loft-plate .btn"), "borderTopColor"), due: css(document.querySelector("#due"), "color"), small: all(".card.compact .btn").map((e) => { const [b, c, p] = [e, e.closest(".card"), e.parentElement].map(box); return [b[0] - c[0], c[2] - b[2], p[3] - b[3]]; }), strip: css(document.querySelector(".app-frame"), "backgroundImage") }; };
addEventListener("load", () => setTimeout(() => parent.postMessage({ at: location.hash, got: (document.querySelector(".facts") ? FLOOR : PRINT)() }, "*"), 300));
"""


@once
def sample_errors(print_css: str, floor_css: str) -> tuple:
    errs, clean = [], lambda css: re.sub(r"@font-face \{[^}]*\}", "", css)  # noqa: E731
    fonts, theme = re.match(r"(?s)\n(@font.*?)(:root \{.*)", SCREEN_UP.replace("107.4%", "100%")).groups()     # 这里不放大：五个按钮一共 362px，真的站上用 Inter 时量到的是 367px，所以下面要求还剩 5px
    badge = lambda cls, idle, word, left, more="": f'<span class="badge {cls}"{" data-loft-idle=1" if idle else ""}{more}><i class="dot"></i>{word}</span><span class="badge loft-left"{"" if left else " hidden"}><i class="dot"></i>{left if isinstance(left, str) else "请移走完成品"}</span>'  # noqa: E731
    card = lambda name, *how: (f'<button class="p-card"><span class="p-img"><svg class="pimg"><rect class="screen-status" width="9" height="9"/></svg></span><span class="p-text pair"><strong class="p-name">{name} Kobra S1</strong>{badge(*how)}'  # noqa: E731
                               '<span class="p-info muted">Nozzle 27 °C · Bed 25 °C</span></span><span class="p-arrow">▾</span></button>')
    ours = ["请移走完成品"]
    cards = [("Left", ("ready", True, "Ready", True), ours), ("Right", ("printing", False, "Printing", True), ["Printing"]), ("A", ("ready", True, "Ready", False), ["Ready"]), ("Left", ("done", True, "Done", "Remove the finished part"), ["Remove the finished part"]), ("C", ("offline", False, "Offline", True), ["Offline"]),
             ("D", ("ready", True, "Ready", True, " hidden"), []), ("E", ("ready", False, "Ready", True), ["Ready"]),
             ("Printer_at_the_very_back_of_the_garage", ("ready", True, "Ready", True), ours), ("Right", ("ready", True, "Ready", True), ours)]
    shown = [card(name, *how) for name, how, _ in cards]
    page = ('<!doctype html><html class="framed" data-theme="light"><meta charset="utf-8"><style>' + fonts + PRINT_UP + "</style><style>" + clean(print_css) + "</style><script>" + SAMPLE_JS + '</script><body><i id="warn" style="color:var(--warn)"></i>'
            '<header><h1>3D printing</h1><button id="s-open"><svg width="20" height="20"></svg>Settings</button></header><main id="page-start"><div class="loft-col loft-col-printer"><div class="overview">' + "".join(shown[:2]) + '</div><button id="motion">Pause motion</button><div class="overview">' + "".join(shown[2:-1]) + '</div><div class="overview" style="width:min(380px,100%)">' + shown[-1] + "</div></div>"
            '<div class="loft-col loft-col-files"><section class="card loft-files"><ul class="list"><li><div class="buttons"><button>Print again …</button><button>View</button><button>Edit in slicer</button><a class="btn">Download</a><button>Delete</button></div></li></ul></section></div><div class="loft-col loft-col-quick"><section class="card">'
            '<h2 class="ace" data-i18n="spools.title">x</h2><ul class="ace" id="spools-short"><li>x</li></ul><details class="ace" id="f-spools"><summary>x</summary></details><legend class="ace" data-i18n="options.color">x</legend><div class="ace" id="slot-choice">x</div><p class="ace" data-i18n="pd.dryingNote">x</p></section></div></main>')
    dl = lambda *values: '<dl class="facts">' + "".join(f'<div class="fact"><dt>{k}</dt><dd>{v}</dd></div>' for k, v in zip(("Done at", "Layer", "Elapsed", "Nozzle", "Bed"), values)) + "</dl>"  # noqa: E731
    floor = ('<!doctype html><html data-look="b"><meta charset="utf-8"><style>' + fonts + theme + FLOOR_UP + "</style><style>" + clean(floor_css) + "</style><script>" + SAMPLE_JS + '</script><body data-view="full" data-app=""><div class="grid two">'
             + "".join(f'<article class="card"><div class="card-head">x</div><div class="media"><p>a</p><p>b</p></div><div class="card-body">{one}</div></article>' for one in (dl("", "", "", "27", "25"), dl("", "3/40", "", "220", "60")))
             + '</div><div class="grid one"><article class="card"><div class="card-head">x</div></article></div>' + dl("16:20", "", "", "220", "60") + dl("", "", "1h 2m", "220", "60") + '<div class="loft-plate"><button class="btn">已取走</button></div><i id="due" style="color:var(--paused)"></i><iframe class="app-frame"></iframe>'
             # 「紧凑」的卡片：206 宽是 1600 的屏上量到的，169 是 390 的。英文最长，中文的一起看
             + "".join(f'<article class="card compact" style="width:{wide}px"><div class="loft-plate" role="status"><b>{said}</b><button class="btn">{done}</button></div></article>'
                       for wide in (206, 169) for said, done in (("Remove the finished part", "Done, it's clear"), ("Clear the print bed", "Done, it's clear"), ("请移走完成品", "已取走"))))
    sizes = (*SCREENS, (390, 844))
    prints = (*sizes, (1280, 900), (1200, 900))
    got = browse({"print.html": page, "floor.html": floor}, [(f"{p}.html#a={p}", w, h - BAR) for p, those in (("print", prints), ("floor", sizes)) for w, h in those])
    if len(got) != len(prints) + len(sizes):
        return tuple(got)
    for (w, h), m in zip(prints, got):
        bad = []
        if m["said"] != [want for *_, want in cards]:
            bad.append(f"打印板上还有东西、上游又写着闲着的，只显示我们那一句；上游写别的（在打、离线）时只显示它的。应为 {[want for *_, want in cards]}，读到 {m['said']}")
        elif (m["dot"][0], m["dot"][3], m["screen"][0], m["screen"][3]) != (m["warn"],) * 4 or m["screen"][1] == m["warn"] or m["dot"][2] == m["warn"]:
            bad.append(f"板上还有东西的，那个点和小图里的屏幕都是黄的，不是绿的；别的不是黄的：{m['dot']} {m['screen']}")
        if w >= 1200 and (len(set(m["tops"])) != 1 or m["spare"] < 5) or m["over"] or m["wide"] > 0:
            bad.append(f"文件的五个按钮，宽屏上要在一行；哪种屏都不能伸出去：{m['tops']}，还剩 {m['spare']}px，{m['over']} {m['wide']}")
        if m["ace"] != [0, m["aces"], 0]:
            bad.append(f"「ACE」的那几块平时都收着，知道有 ACE 了才都放出来：一共 {m['aces']} 块，看得见的 {m['ace']}")
        if m["gone"] != [False, True, False]:
            bad.append(f"Pause motion 收起来（像是让打印机停）；Settings 留着字、不要齿轮（紧上面就有一个）：读到 {m['gone']}")
        (left, top, right, bottom), size, arrow = m["arrow"]
        if (right - left, bottom - top, size, arrow) != (16, 16, "0px", '"",9px'):
            bad.append(f"展开的箭头要有 16px：{m['arrow']}")
        for n, row in enumerate(m["rows"]):
            long, name, state, info = row if len(row) == 4 else (0, *[[0] * 4] * 3)
            room = info[2] - info[0] >= long + 12 + state[2] - state[0]
            if not (0 < name[3] - name[1] < 40 and name[0] == info[0] and info[1] >= state[3] and (abs(state[2] - info[2]) <= 1 and name[2] <= state[0] and state[1] < name[3] if room else state[0] == name[0] and state[1] >= name[3])) or n and room:
                bad.append(f"卡片里名字在左、状态在右，下面一行是温度；一行放不下时（最后那张窄的一定放不下）名字也不折行，状态换到名字下面：{row}")
        if m["lap"]:
            bad.append(f"打印机的名字被状态压住了：{m['lap']}")
        if w >= 1200 and not (m["cards"][0][1] == m["cards"][1][1] and m["cards"][0][0] == m["room"][0] and abs(m["cards"][1][2] - m["room"][2]) <= 1) and m["room"][2] - m["room"][0] >= 660:
            bad.append(f"有几台就分几份，两台占满一行：{m['cards']} {m['room']}")
        errs += [f"layer/print-wide.css: 「打印」页 {w}×{h}：{b}" for b in bad]
    for (w, h), m in zip(sizes, got[len(prints):]):
        bad, every = [], ["Done at", "Layer", "Elapsed", "Nozzle", "Bed"]
        low, high = (370, 390) if w < 900 else (600, 760) if w < 2400 else (1400, 1400)
        if m["alone"][0] != 0 or not low <= m["alone"][2] <= high:
            bad.append(f"只有一台打印机时，卡片在电脑上最宽 760（很宽的屏 1400），手机上占满：应宽 {low} 到 {high}，读到 {m['alone']}")
        if m["shown"] != [every[3:], every, every, every]:
            bad.append(f"没有任务时 Done at、Layer、Elapsed 三格全空，收起来；有一格有数（不管是哪一格）就都留着：读到 {m['shown']}")
        if m["taken"] != m["due"]:
            bad.append(f"「已取走」的边是黄的，和「总览」「控制」一样；上游给按钮的是灰边：读到 {m['taken']}，应为 {m['due']}")
        if len(m["small"]) != 6 or min(min(x) for x in m["small"]) < 1:
            bad.append(f"「紧凑」的窄卡片里，「Done, it's clear」不能伸到卡片外面，那里会被切掉（左、右、下各还剩几个像素）：{m['small']}")
        (one, media, body), (two, *_) = m["cards"]
        if w >= 2400 and not (one[1] == two[1] and abs((one[2] - one[0]) - (two[2] - two[0])) <= 1 and two[2] >= w - 40 and media[1] == body[1] and media[2] <= body[0] and media[2] - media[0] > 1.5 * (body[2] - body[0])):
            bad.append(f"带鱼屏：两台各占一半，卡片里左边画面、右边数据：{m['cards']}")
        if w < 2400 and not body[1] >= media[3]:
            bad.append(f"不那么宽的屏，数据在画面下面：{m['cards']}")
        if w >= 900 and ({*m["page"], *m["framed"]} & {"rgb(255, 255, 255)"} or re.findall(r"rgb\([^)]*\)|\d+px", m["strip"]) != ["rgb(255, 255, 255)", "60px", "rgb(227, 227, 232)", "60px", "rgb(227, 227, 232)", "61px", "rgb(242, 242, 245)", "61px"]):
            bad.append(f"右边给滚动条留的那一条：别的页最上面 61px 和顶栏下面那一行一个颜色（右上角不缺一块），是框自己的底色；「设备」页认的是最外层的底色，只能是一种，和页面的底色一样，不能是顶栏的白（那是从上到下一条色带）：{m['page']} {m['framed']} {m['strip']}")
        errs += [f"layer/loft.css: 「设备」页 {w}×{h}：{b}" for b in bad]
    return tuple(errs)


def elsewhere_errors(farm: str) -> list:
    """「这是别的网站发来的」：farm.py 判的，要和上游 guard.py 挡下的一样。上游那一段拿真的来跑。"""
    guard, mine = ast.parse((fetch_upstream.where("pf") / "guard.py").read_text(encoding="utf-8")), {"urllib": urllib}
    exec(compile(ast.Module([n for n in ast.parse(farm).body if getattr(n, "name", "") == "elsewhere"], []), "farm.py", "exec"), mine)  # noqa: S102
    rule = next(n for n in ast.walk(guard) if getattr(n, "name", "") == "_cross_site")
    rule.decorator_list, theirs = [], {"urlsplit": urllib.parse.urlsplit}
    exec(compile(ast.Module([rule], []), "guard.py", "exec"), theirs)  # noqa: S102
    cases = [{"host": "a.test:8765", **{k: v for k, v in (("sec-fetch-site", came), ("origin", origin)) if v is not None}} for came in (None, "same-origin", "none", "same-site", "cross-site")
             for origin in (None, "", "null", "http://a.test:8765", "http://A.test:8765", "http://a.test", "https://b.test")]
    odd = [c for c in cases if bool(mine["elsewhere"](c)) != bool(theirs["_cross_site"](c))]
    return [f"layer/farm.py: elsewhere() 和上游 guard.py 的 _cross_site 判得不一样：{odd[:3]}"] if odd else []


@needed
def upstream_errors(files: dict) -> list:
    ours = lambda script: tuple((n, files[n]) for n in sorted(files) if n == script or n.startswith("layer/") and not n.endswith(".py"))  # noqa: E731
    both = [re.findall(r"(?ms)^def names\(.*?^    return sorted\(n for n[^\n]*\n", files[n]) for n in ("layer/launcher.py", "layer/print_page.py")]
    errs = [] if both[0] == both[1] and len(both[0]) == 1 else ["layer/launcher.py、layer/print_page.py: names、missing 两个函数要一字不差，改了一边要改另一边"]
    slugs = [re.findall(r"(?m)^def short\(.*\n(?: .*\n)+", files[n]) for n in ("layer/launcher.py", "layer/print_page.py")]
    errs += [] if slugs[0] == slugs[1] and len(slugs[0]) == 1 else [f"layer/launcher.py、layer/print_page.py: short 这个函数要一字不差（切的时候记下的短名，两边得算得一样）：{slugs}"]
    for run, args in ((home_names, [ours("layer/launcher.py")]), (print_names, [ours("layer/print_page.py")]), (elsewhere_errors, [files["layer/farm.py"]]), (small_look_errors, [files["layer/loft-pages.css"], files["layer/loft-slicer.css"]]),
                      (theme_names, [files[n] for n in ("layer/launcher.py", "layer/loft-slicer.css", "layer/loft.js")])):
        try:
            errs += run(*args)
        except (Exception, SystemExit) as e:  # noqa: BLE001  改坏得连这一段都跑不起来，也算没过；不能让整份测试跟着崩
            errs.append(f"{run.__name__}: 核上游名字的那一段跑不起来：{e!r}")
    return errs


def check(files: dict, first: bool = False) -> list:
    """全部报错；两页的中文不在里面，main 里另外查。first（故障注入用）：各段按省时间的次序跑，报出来就停 —— 那里只问「有没有」，不问有几条。"""
    errs = []
    for n in files:
        if n.endswith(".py"):
            try:
                compile(files[n], n, "exec")
            except SyntaxError as e:
                return [f"{n}: 语法错误 {e}"]
    of = lambda *names: [files[f"layer/{n}"] for n in names]  # noqa: E731
    parts = [
        lambda: [f"layer/loft-cam.js: {e}" for e in player_errors("\n".join(of("loft-share.js", "loft-cam.js")))],
        lambda: share_errors(*of("loft-share.js", "loft-cam.js")),
        lambda: look_errors(*of("loft.css", "print-wide.css", "loft-pages.css", "loft-slicer.css")),
        lambda: [f"layer/*.js: {e}" for e in page_errors(*of("loft-cam.js", "loft.js", "loft-pages.js", "loft-shape.js", "print-wide.js", "loft-zh.js", "loft-words.js"))],
        lambda: people_errors(*of("loft-pages.js", "loft-pages.css", "farm.py", "api_v1.py", "launcher.py")),
        lambda: [f"layer/loft.js: {e}" for e in home_errors(*of("loft.js", "loft-zh.js", "loft-words.js"))],
        lambda: slicer_errors(files),
        lambda: upstream_errors(files),
        lambda: [f"layer/loft-pages.css: {e}" for e in screen_errors(files["layer/pages.html"], *of("loft-pages.js", "loft-pages.css"))],
        lambda: [f"layer/loft-pages.js: {e}" for e in still_errors(files["layer/pages.html"], *of("loft-pages.js", "loft-pages.css"))],
        lambda: sample_errors(*of("print-wide.css", "loft.css")),
        lambda: [f"layer/launcher.py: {e}" for e in launcher_errors(files)],
    ]
    if first and files["layer/launcher.py"] != CLEAN.get("layer/launcher.py"):      # 改坏的就是它：先查最管它的那一段
        parts.insert(0, parts.pop())
    for part in parts:
        if first and errs:
            break
        errs += part()
    return errs


def two(name: str, *pairs) -> tuple:
    """要改两处才像样的一个故障：文件名、从第一处到最后一处的那一段原文、改过以后的那一段。"""
    text = (ROOT / name).read_text(encoding="utf-8")
    assert all(text.count(old) == 1 for old, _ in pairs), f"故障注入锚点不是恰好一处：{name}: {[old for old, _ in pairs]}"
    part = bad = text[min(text.index(old) for old, _ in pairs):max(text.index(old) + len(old) for old, _ in pairs)]
    for old, new in pairs:
        bad = bad.replace(old, new)
    return name, part, bad


CASES = [
    # 打印机重启以后重新登录（print_page.py 的 log_in_again）
    ("layer/print_page.py", "            if wire is None or wire.is_connected():", "            if wire is None:"),
    ("layer/print_page.py", "            if now - down[wire] < lost:", "            if False:"),
    ("layer/print_page.py", "            down[wire] = since.get(wire, now)", "            down[wire] = now"),
    ("layer/print_page.py", "        since.clear()\n", ""),
    ("layer/print_page.py", "                mine = p._mqtt is wire  #", "                mine = True  #"),
    ("layer/print_page.py", "                hang_up(wire)\n                p._wake.set()", "                hang_up(wire)"),
    ("layer/print_page.py", "                hang_up(wire)\n                p._wake.set()", "                p._wake.set()"),
    ("layer/print_page.py", "LOST_S = 45  #", "LOST_S = 4500  #"),
    ("layer/print_page.py", 'assert all(line in loop for line in ("if not self._mqtt:"', 'assert True or all(line in loop for line in ("if not self._mqtt:"'),
    ("layer/print_page.py", "    log_in_again(upstream)\n    uvicorn", "    uvicorn"),
    # 原厂，还是原厂 + Rinkhals（launcher.py 第 9 节）
    ("layer/launcher.py", "MOST = 7125, 3, 300, 1 << 20", "MOST = 7125, 3, 30, 1 << 20"),      # 问得太勤
    ("layer/launcher.py", "MOST = 7125, 3, 300, 1 << 20", "MOST = 7125, 30, 300, 1 << 20"),
    ("layer/launcher.py", "MOST = 7125, 3, 300, 1 << 20", "MOST = 80, 3, 300, 1 << 20"),
    ("layer/launcher.py", 'f"GET {path} HTTP/1.0', 'f"POST {path} HTTP/1.0'),
    ("layer/launcher.py", "Connection: close", "Connection: keep-alive"),
    ("layer/launcher.py", "said = await asyncio.wait_for(ask(), ASK_S)", "said = await ask()"),
    ("layer/launcher.py", "said = await asyncio.wait_for(ask(), ASK_S)", "said = await asyncio.wait_for(ask(), ASK_S * 50)"),
    ("layer/launcher.py", r"HTTP/1\.\d 200\b", r"HTTP/1\.\d \d+"),
    ("layer/launcher.py", " or int(size[1]) > MOST", ""),
    ("layer/launcher.py", "(asyncio.IncompleteReadError, asyncio.LimitOverrunError, LookupError, TypeError)", "(LookupError, TypeError)"),
    ("layer/launcher.py", "asyncio.LimitOverrunError, LookupError, TypeError)", "asyncio.LimitOverrunError)"),
    ("layer/launcher.py", "    if not isinstance(said, dict):", "    if False:"),
    ("layer/launcher.py", 'was = now = layer_of(mgr.store, cfg)', 'was, now = layer_of(mgr.store, cfg), None'),
    ("layer/launcher.py", '.startswith("rinkhals_")', '.startswith("")'),
    ("layer/launcher.py", '.startswith("rinkhals_")', '.startswith("rinkhals_gklib.cfg.")'),
    ("layer/launcher.py", "        with contextlib.suppress(ValueError):  # 打印控制程序", "        if True:  # 打印控制程序"),
    ("layer/launcher.py", '        if now == "rinkhals":\n            with', '        if True:\n            with'),
    ("layer/launcher.py", "with contextlib.suppress(OSError, ValueError, asyncio.TimeoutError):\n                klippy", "if True:\n                klippy"),
    ("layer/launcher.py", '    except ConnectionRefusedError:\n        now = "stock"', "    except ConnectionRefusedError:\n        pass"),
    ("layer/launcher.py", "    except (OSError, asyncio.TimeoutError):\n        pass\n    klippy", '    except (OSError, asyncio.TimeoutError):\n        now = "stock"\n    klippy'),   # 没等到就当成原厂
    ("layer/launcher.py", "    except (OSError, asyncio.TimeoutError):\n        pass\n    klippy", '    except asyncio.TimeoutError:\n        pass\n    except OSError:\n        now = "stock"\n    klippy'),
    ("layer/launcher.py", "with contextlib.suppress(ValueError):  # 打印控制程序", "with contextlib.suppress(ValueError):\n            now = None if now == 'rinkhals' else now  # 打印控制程序"),
    ("layer/launcher.py", 'None if klippy == "ready" or not', 'None if not'),
    ("layer/launcher.py", 'klippy if klippy in TROUBLE else "other"', 'klippy[:40]'),
    ("layer/launcher.py", 'TROUBLE = ("startup", ', 'TROUBLE = ('),
    ("layer/launcher.py", '"ready" or not isinstance(klippy, str) else', '"ready" else'),
    ("layer/launcher.py", "    if (now, klippy) == (was, KLIPPY.get(cfg.id)):", "    if False:"),
    ("layer/launcher.py", "    if (now, klippy) == (was, KLIPPY.get(cfg.id)):", "    if now == was:"),
    ("layer/launcher.py", "    if now != was:\n        log.info(", "    if True:\n        log.info("),
    ("layer/launcher.py", '{**noted(mgr.store, LAYER), cfg.id: {', '{cfg.id: {'),
    ("layer/launcher.py", 'one["layer"] if one.get("host") == cfg.host and one.get("layer")', 'one["layer"] if one.get("layer")'),
    ("layer/launcher.py", '"host": cfg.host}})', '"host": ""}})'),
    ("layer/launcher.py", 'and one.get("layer") in ("stock", "rinkhals") else None', 'else None'),
    ("layer/launcher.py", 'for pid, one in said.items() if isinstance(one, dict)} if isinstance(said, dict) else {}', 'for pid, one in said.items() if isinstance(one, dict)} if said else {}'),
    ("layer/launcher.py", 'for pid, one in said.items() if isinstance(one, dict)}', 'for pid, one in said.items()}'),
    ("layer/launcher.py", '"plate": noted(self.store, PLATE).get(cfg.id)}', '"plate": (self.store.get_app_setting(PLATE) or {}).get(cfg.id)}'),
    ("layer/launcher.py", '    plates = noted(mgr.store, PLATE)\n', '    plates = dict(mgr.store.get_app_setting(PLATE) or {})\n'),
    ("layer/launcher.py", "    mgr.broadcast_printers()\n\n\nasync def console", "\n\nasync def console"),
    ("layer/launcher.py", "        await start(self, *args, **kw)\n", ""),
    ("layer/launcher.py", "        await start(self, *args, **kw)\n", "        await start(self)\n"),
    ("layer/launcher.py", '''with logged("asking a printer's Moonraker"):''', "if True:"),
    ("layer/launcher.py", "await look(mgr, cfg)", "asyncio.ensure_future(look(mgr, cfg))"),            # 几台一起问
    ("layer/launcher.py", "await asyncio.sleep(ROUND_S)", "await asyncio.sleep(ROUND_S / 1e5)"),
    ("layer/launcher.py", "await asyncio.sleep(ROUND_S)", "return"),
    ("layer/launcher.py", "    if not who or not who.admin:", "    if not who:"),                       # 不是管理员的也拿得到链接
    ("layer/launcher.py", "    if not who or not who.admin:", "    if who and not who.admin:"),
    ("layer/launcher.py", ' or layer_of(mgr.store, cfg) != "rinkhals":', ':'),
    ("layer/launcher.py", '''{"url": f"http://{cfg.host}/"}, headers={"Cache-Control": "no-store"}''', '''{"url": f"http://{cfg.host}/"}'''),
    ("layer/launcher.py", '{"detail": "This printer has no page of its own."}', '{"detail": f"{cfg and cfg.host} has no page of its own."}'),
    ("layer/launcher.py", 'if layer == "rinkhals" else None}', 'if layer == "rinkhals" else None, "page": f"http://{cfg.host}/"}'),
    ("layer/launcher.py", 'if layer == "rinkhals" else None}', 'if layer == "rinkhals" else None, "console": True}'),
    ("layer/launcher.py", 'KLIPPY.get(cfg.id) if layer == "rinkhals" else None}', 'KLIPPY.get(cfg.id)}'),
    ("layer/launcher.py", 'assert hasattr(manager.PrinterStore, "list")', "assert True"),
    ("layer/launcher.py", '    add_farm()\n    add_layer()\n', '    add_farm()\n'),
    ("layer/launcher.py", '    except ConnectionRefusedError:\n        now = "stock"', '    except ConnectionError:\n        now = "stock"'),
    ("layer/launcher.py", '        finally:\n            writer.close()\n    said', '        finally:\n            pass\n    said'),
    ("layer/launcher.py", 'with logged("asking the printers\' Moonraker"):', 'if True:'),
    ("layer/launcher.py", '                    await copy_inks(mgr, printers)\n            await asyncio.sleep(ROUND_S)', '                    await copy_inks(mgr, printers)\n                await asyncio.sleep(ROUND_S)'),
    ("layer/launcher.py", '    KLIPPY[cfg.id] = klippy\n', '    if klippy:\n        KLIPPY[cfg.id] = klippy\n'),
    ("layer/launcher.py", '    klippy = None\n    try:', '    klippy = KLIPPY.get(cfg.id)\n    try:'),
    ("layer/launcher.py", 'slot["colour"] = ink', 'slot["color"] = ink'),
    ("layer/launcher.py", 'slot["colour"] = ink', 'slot.clear() or slot.update(colour=ink)'),
    ("layer/launcher.py", 'zip(printer["slots"], inks, last)', 'zip(printer["slots"][1:], inks, last)'),
    ("layer/launcher.py", 'zip(printer["slots"], inks, last)', 'zip(reversed(printer["slots"]), inks, last)'),
    ("layer/launcher.py", 'cfg.name: (cfg.id, inks) for cfg in printers if', 'other.name: (cfg.id, inks) for cfg in printers for other in printers if'),
    ("layer/launcher.py", 'if ink and (not slot.get("colour")', 'if (not slot.get("colour")'),
    ("layer/launcher.py", 'or old not in (None, ink)):', '):'),
    ("layer/launcher.py", 'or old not in (None, ink)):', 'or old != ink):'),
    ("layer/launcher.py", 'if ink and (not slot.get("colour") or old not in (None, ink)):', 'if ink:'),
    ("layer/launcher.py", '(not slot.get("colour") or old not in (None, ink))', 'old not in (None, ink)'),
    ("layer/launcher.py", '{"inks": [ink or old for ink, old in zip(inks, last)]}', '{"inks": inks}'),
    ("layer/launcher.py", '(last if isinstance(last, list) else [])', '(last or [])'),
    ("layer/launcher.py", 's.color_hex or None if s.present else None for', 's.color_hex for'),
    ("layer/launcher.py", 'for unit in (st.filament if st else []) for s in unit.slots]', 'for unit in (st.filament if st else [])[:1] for s in unit.slots]'),
    ("layer/launcher.py", '(st.filament if st else [])', 'st.filament'),
    ("layer/launcher.py", '    if new != have:\n', '    if True:\n'),
    ("layer/launcher.py", 'or printer.get("archived"):', 'or False:'),
    ("layer/launcher.py", '            if e.code != 409:\n                raise\n', '            raise\n'),
    ("layer/launcher.py", '            return  # 有人刚存过', '            pass  # 有人刚存过'),
    ("layer/launcher.py", '"expectedRevision": document["revision"]', '"expectedRevision": 7'),
    ("layer/launcher.py", 'f"loft-inks-{uuid.uuid4()}"', '"loft-inks"'),
    ("layer/launcher.py", '{"Host": host, "Content', '{"Content'),
    ("layer/launcher.py", '/slicer/api/library"', '/slicer/api/preferences"'),
    ("layer/launcher.py", 'if not now or not slicer_at():', 'if not now:'),
    ("layer/launcher.py", 'await asyncio.to_thread(slicer, new)', 'slicer(new)'),
    ("layer/launcher.py", 'await asyncio.to_thread(slicer), noted', 'slicer(), noted'),
    ("layer/launcher.py", 'urllib.request.urlopen(req, timeout=60) as r:\n        return json.loads(r.read())["document"]', 'urllib.request.urlopen(req) as r:\n        return json.loads(r.read())["document"]'),
    ("layer/launcher.py", '                    await copy_inks(mgr, printers)\n', '                    pass\n'),
    ("layer/launcher.py", '        mgr.store.set_app_setting(INKS, {**was, **seen})\n', '        pass\n'),
    ("layer/launcher.py", 'if not now or not slicer_at():\n        return\n', 'if not now:\n        await asyncio.to_thread(slicer, await asyncio.to_thread(slicer))\n'),
    ("layer/launcher.py", 'r"\\d{1,12}", after', 'r"\\d+", after'),
    ("layer/launcher.py", '        await start(self, *args, **kw)\n        self.loft_watch = asyncio.get_running_loop().create_task(watch(self))', '        self.loft_watch = asyncio.get_running_loop().create_task(watch(self))\n        await start(self, *args, **kw)'),
    ("layer/launcher.py", 'log.info("firmware of %s: %s", cfg.id, now)', 'log.info("firmware of %s: %s", cfg.host, now)'),
    ("layer/launcher.py", 'asyncio.open_connection(host, MOONRAKER)', 'asyncio.open_connection(host, MOONRAKER, limit=1 << 30)'),
    # 打印记录里的用时（launcher.py 第 11 节）
    ("layer/launcher.py", "    add_durations()\n", ""),
    ("layer/launcher.py", "            st.job.elapsed_s = None  # 这时", "            pass  # 这时"),
    ("layer/launcher.py", "        if name != sig and job.elapsed_s:", "        if job.elapsed_s:"),
    ("layer/launcher.py", 'vars(self).get("loft_without", {}).get(cfg.id, (sig, now))', 'next(iter(vars(self).get("loft_without", {}).values()), (sig, now))'),  # 拿另一台的来用
    ("layer/launcher.py", " and st.state != JobState.UNKNOWN", ""),
    ("layer/launcher.py", " and (name or not active):", ":"),
    ("layer/launcher.py", "        if st.connection == history.ConnState.ONLINE and", "        if"),
    ("layer/launcher.py", '(name if active else "", history._now())', "(name, history._now())"),
    ("layer/launcher.py", "            job = copy.copy(job)", "            job = job"),
    ("layer/launcher.py", "min(job.elapsed_s, max(int((now - at).total_seconds()), 0))", "job.elapsed_s"),
    ("layer/launcher.py", "min(job.elapsed_s, max(int((now - at).total_seconds()), 0))", "0"),
    ("layer/launcher.py", "min(printer_elapsed, (history._now()", "max(printer_elapsed, (history._now()"),
    ("layer/launcher.py", "            printer_elapsed = min(", "            printer_elapsed = 0 and min("),
    ("layer/launcher.py", "    assert [f.__code__", "    assert True or [f.__code__"),
    # 另外装的摄像头（launcher.py 第 10 节）
    ("layer/launcher.py", "    add_second()\n    add_durations()", "    add_durations()"),
    ("layer/launcher.py", 'id=f"{pid}/second"', "id=pid"),                                             # 和打印机自己的那一路混成一路
    ("layer/launcher.py", '    if not feed.running:  # 停过：换一份新的，旧线程走之前交的那一张就到不了这里（见本节开头）\n        mgr.cameras.forget(feed.cfg.id)\n        feed = mgr.cameras.feed(side)\n', ''),
    ("layer/launcher.py", '        mgr.cameras.forget(feed.cfg.id)\n        feed = mgr.cameras.feed(side)\n    after', '        feed.stop()\n    after'),
    ("layer/launcher.py", '        with self.turn:\n', '        if True:\n'),
    ("layer/launcher.py", 'self.turn = TURN[cfg.id]', 'self.turn = TURN[""]'),
    ("layer/launcher.py", '            if stop.is_set():  # 等的时候看的人已经走了\n                return\n', ''),
    ("layer/launcher.py", '            opener.add_handler(Stay())\n', ''),
    ("layer/launcher.py", 'handler_order = 400', 'handler_order = 600'),
    ("layer/launcher.py", ' = http_error_307 = http_error_308 =', ' = http_error_307 ='),
    ("layer/launcher.py", '"it points to another address; not followed"', 'headers["Location"]'),
    ("layer/launcher.py", 'data = r.read1(size)', 'data = r.read(size)'),
    ("layer/launcher.py", 'shot.came, began = began or time.monotonic(), None', 'shot.came, began = time.monotonic(), None'),
    ("layer/launcher.py", 'shot.came, began = began or time.monotonic(), None', 'shot.came = began or time.monotonic()'),
    ("layer/launcher.py", '            emit(shot)\n', '            emit(picture)\n'),
    ("layer/launcher.py", 'lambda cfg: Side(cfg, cfg.settings["camera_url"])', 'lambda cfg: cameras.MjpegUrl(cfg, cfg.settings["camera_url"])'),
    ("layer/launcher.py", ' if cfg.driver == "loft.second" else source_for(cfg)', ''),
    ("layer/launcher.py", '{"X-Frame-Age": f"{time.monotonic() - came:.1f}"}', '{}'),
    ("layer/launcher.py", 'f"{time.monotonic() - came:.1f}"', '"0.0"'),
    ("layer/launcher.py", 'Response(bytes(got[1]), 200', 'Response(got[1], 200'),
    ("layer/launcher.py", "    feed.add_viewer()\n    try:\n        got = await", "    try:\n        got = await"),
    ("layer/launcher.py", "        got = await feed.next_frame(after, 0 if feed.seq else FIRST_S)\n    finally:\n        feed.remove_viewer()",
     "        got = await feed.next_frame(after, 0 if feed.seq else FIRST_S)\n        feed.remove_viewer()\n    finally:\n        pass"),
    ("layer/launcher.py", "0 if feed.seq else FIRST_S", "1.5 if feed.seq else FIRST_S"),
    ("layer/launcher.py", "0 if feed.seq else FIRST_S", "0"),
    ("layer/launcher.py", "FIRST_S = 1 ", "FIRST_S = 10 "),
    ("layer/launcher.py", "(web, 1.0))", "(web, 25.0))"),       # 浏览器取图又占着连接等
    ("layer/launcher.py", "(mcp, 25.0)", "(mcp, 1.0)"),
    ("layer/launcher.py", "after = int(after) if int(after) <= feed.seq else 0", "after = int(after)"),
    ("layer/launcher.py", "    if feed.error or not feed.seq:", "    if not feed.seq:"),                 # 断了还拿旧的那一张当现在的
    ("layer/launcher.py", "    if feed.error or not feed.seq:", "    if feed.error:"),
    ("layer/launcher.py", '{"detail": "" if feed.error else NOT_YET}', '{"detail": feed.error or NOT_YET}'),       # 上游记的原因里有地址
    ("layer/launcher.py", '{"detail": "" if feed.error else NOT_YET}', '{"detail": ""}'),
    ("layer/launcher.py", "for n in FIRST + WORDS)),", "for n in WORDS)),"),
    ("layer/launcher.py", 'return Response(b"", 204, {"Cache-Control": "no-store"})', 'return Response(b"", 200, {"Cache-Control": "no-store"})'),
    ("layer/launcher.py", '"X-Frame-Seq": str(got[0]), **age}', '"X-Frame-Seq": "0", **age}'),
    ("layer/launcher.py", '"X-Frame-Seq": str(got[0]), **age}', '"X-Frame-Seq": str(got[0]), **age, "X-From": feed.cfg.settings["camera_url"]}'),
    ("layer/launcher.py", "    return cfg and (SECOND.get(cfg.id) or ", '    return (SECOND.get(getattr(cfg, "id", "gone")) or '),
    ("layer/launcher.py", 'or not re.fullmatch(r"\\d{1,12}", after):', "or not after:"),
    ("layer/launcher.py", '"second": side.name if', '"second": side.settings["camera_url"] if'),
    ("layer/launcher.py", "    SECOND.update(second_cameras(os.environ.get(\"LOFT_SECOND_CAMERAS\", \"\")))\n", ""),
    ("layer/launcher.py", "    except (ValueError, AttributeError):\n        log.error(\"LOFT_SECOND", "    except ValueError:\n        log.error(\"LOFT_SECOND"),
    ("layer/launcher.py", 'log.error("LOFT_SECOND_CAMERAS cannot be read: no second cameras")', 'log.error("LOFT_SECOND_CAMERAS cannot be read: %s", text)'),
    ("layer/launcher.py", 'needs a label and an http(s) url; skipped", pid)', 'needs a label and an http(s) url; skipped: %s", pid, pairs)'),
    ("layer/launcher.py", 'if not label or not usable(url)]', 'if not usable(url)]'),
    ("layer/launcher.py", 'not usable(url)]', 'not url.startswith("http")]'),
    ("layer/launcher.py", 're.fullmatch(r"https?://[!-\\"$-~]+", url)', 're.fullmatch(r"https?://[^\\s#]+", url)'),
    ("layer/launcher.py", 're.fullmatch(r"https?://[!-\\"$-~]+", url)', 're.fullmatch(r"https?://[!-~]+", url)'),
    ("layer/launcher.py", 'parts.hostname and (parts.port is None or parts.port)', 'parts.hostname'),
    ("layer/launcher.py", 'parts.hostname and (parts.port', '(parts.port'),
    ("layer/launcher.py", '(parts.port is None or parts.port)', '(parts.port is None or True)'),
    ("layer/launcher.py", '    with contextlib.suppress(ValueError):\n        parts', '    if True:\n        parts'),
    ("layer/launcher.py", 'all(hasattr(cameras, n) for n in ("_opener_for", "_read_mjpeg")) and ', ''),
    ("layer/launcher.py", ' and reads_alike() \\\n', ' \\\n'),
    ("layer/launcher.py", 'hasattr(opener, "add_handler") and ', ''),
    ("layer/launcher.py", 'url == "http://x/a" and ', ''),
    ("layer/launcher.py", ' and got == [b"\\xff\\xd8.\\xff\\xd9"]', ''),
    ("layer/launcher.py", 'for n in ("feed", "forget"))', 'for n in ("feed",))'),
    ("layer/launcher.py", 'for n in ("feed", "forget"))', 'for n in ("forget",))'),
    ("layer/launcher.py", ' \\\n        and "source_for" in cameras.Feed.ensure_running.__code__.co_names', ''),
    ("layer/launcher.py", 'for n in ("running", "add_viewer", "remove_viewer", "next_frame"))', 'for n in ("add_viewer", "remove_viewer", "next_frame"))'),
    ("layer/launcher.py", 'for n in ("running", "add_viewer", "remove_viewer", "next_frame"))', 'for n in ("running", "remove_viewer", "next_frame"))'),
    ("layer/launcher.py", 'for n in ("running", "add_viewer", "remove_viewer", "next_frame"))', 'for n in ("running", "add_viewer", "next_frame"))'),
    ("layer/launcher.py", 'for n in ("running", "add_viewer", "remove_viewer", "next_frame"))', 'for n in ("running", "add_viewer", "remove_viewer"))'),
    ("layer/launcher.py", "feed = mgr.cameras.feed(mgr.store.get(pid))", "feed = mgr.cameras.feed(SECOND.get(pid) or mgr.store.get(pid))"),     # 结束时的照片拍了另外那个
    # 播放器：另外装的那个摄像头
    ("layer/loft-cam.js", 'stills = path !== "camera" || !window.VideoDecoder', "stills = !window.VideoDecoder"),
    ("layer/loft-cam.js", "encodeURIComponent(id)}/${path}`", "encodeURIComponent(id)}/camera`"),
    ("layer/loft-cam.js", 'dark(path === "camera" && e.message);', 'dark(e.message);'),
    ("layer/loft-cam.js", 'const text = !dated ? [["#ff8a8a", words.waiting]] : old', 'const text = old'),
    ("layer/loft-cam.js", 'const time = dated ? ', 'const time = at ? '),
    ("layer/loft-cam.js", 'age !== null ? Date.now() - age * 1000 : seq', 'age !== null ? Date.now() : seq'),
    ("layer/loft-cam.js", ' : seq ? Date.now() : null;', ' : Date.now();'),
    ("layer/loft-cam.js", 'if (when !== null || seq !== had) {', 'if (true) {'),
    ("layer/loft-cam.js", '15000) { recent = [];', '15000) { at = 0; recent = [];'),
    ("layer/loft-cam.js", '        paint();                                       // 隔了', '        // 隔了'),
    ("layer/loft-cam.js", 'dark(path === "camera" && e.message);', 'dark();'),
    # 连不上打印机、没有画面、一台都没有时说的话
    ("layer/launcher.py", "    plain_reasons()\n", ""),
    ("layer/launcher.py", "raise PrinterUnreachable(UNREACHABLE) from None", "raise"),
    ("layer/launcher.py", 'if self._cloud or str(e)', 'if str(e)'),
    ("layer/launcher.py", 'startswith(("connection lost", "no data for"))', 'startswith("connection lost")'),
    ("layer/launcher.py", '                log.info("printer %s: %s", self.config.id, e)\n', ""),
    ("layer/launcher.py", "                self.loft_why = str(e)\n", ""),
    ("layer/launcher.py", 'NO_CAMERA if re.match(r"\\w+: ", why) else why', "why"),
    ("layer/launcher.py", 'NO_CAMERA if re.match(r"\\w+: ", why) else why', "NO_CAMERA"),
    ("layer/launcher.py", 'st.job.sub_state = "receiving the file"', "pass"),
    ("layer/loft-pages.js", '(zh ? DARK[text] : text)', "text"),
    ("layer/loft-pages.js", '(zh ? DARK[text] : text)', "(zh ? DARK[text] || text : text)"),
    ("layer/loft-pages.js", '"摄像头没有回应"', '"摄像头没回应"'),
    ("layer/loft-pages.js", ' nobody.hidden = list.length > 0;', ""),
    ("layer/loft-pages.js", 'nobody.hidden = list.length > 0;', "nobody.hidden = false;"),
    ("layer/print_page.py", "|\\\\w*Timeout\\\\w*|", "|"),
    ("layer/print_page.py", "(URLError|OSError|", "(URLError|\\\\w*Error|"),
    ("layer/print_page.py", " ? 'unreachable' : err.code);", " ? err.code : err.code);"),
    ("layer/print_page.py", "downloading: ['receiving', 'printing'],", "downloading: ['receiving', 'ready'],"),
    ("layer/print_page.py", "  if (z === 'downloading') return 'receiving';\\n", ""),
    ("layer/print_page.py", " receiving: 'printing', ", " "),
    ("layer/print_page.py", "'card.receiving': 'Empfängt die Datei',", "'card.receiving': 'Receiving the file',"),
    # 没有 ACE 的打印机
    ("layer/print-wide.js", "!nobody && (box", "(box"),
    ("layer/print-wide.js", "else if (s.connected && second)", "else if (second)"),
    ("layer/print-wide.js", "else if (s.connected && second)", "else if (s.connected)"),
    ("layer/print-wide.js", "{ box[id] = true; quiet.delete(id); }", "quiet.delete(id);"),
    ("layer/print-wide.js", "quiet.get(id) >= 5) box", "quiet.get(id) >= 1) box"),
    ("layer/print-wide.js", "quiet.get(id) >= 5) box", "quiet.get(id) >= 500) box"),
    ("layer/print-wide.js", "?? states[id || chosen]?.connected === false", "?? true"),                       # D：不知道有没有就先放出来，过几秒再收
    ("layer/print-wide.js", "?? states[id || chosen]?.connected === false", "?? states[id || chosen]?.connected"),
    ("layer/print-wide.js", "?? states[id || chosen]?.connected === false", "?? false"),
    ("layer/print-wide.js", 'let id = shown(); ', 'let id = ""; '),
    ("layer/print-wide.js", '  if (!id) try { id = localStorage.getItem("printer"); } catch { /* 存不了东西的窗口 */ }\n', ''),
    ("layer/print-wide.js", 'localStorage.setItem("loft-ace", JSON.stringify(box))', 'JSON.stringify(box)'),
    ("layer/print-wide.js", 'try { box = JSON.parse(localStorage.getItem("loft-ace")) || {}; } catch { /* 存不了东西的窗口 */ }\n', ''),
    ("layer/print-wide.js", 'try { box = JSON.parse(localStorage.getItem("loft-ace")) || {}; } catch { /* 存不了东西的窗口 */ }\n', 'box = JSON.parse(localStorage.getItem("loft-ace") || "{}");\n'),
    ("layer/print-wide.js", "  chosen = shown() || chosen;\n  aceShow();\n", "  chosen = shown() || chosen;\n"),
    ("layer/print-wide.css", ":root:not(.loft-ace) :is([data-i18n=\"spools.title\"], ", ":root:not(.loft-ace) :is("),
    ("layer/print-wide.css", ":root:not(.loft-ace) :is(", ".loft-no-ace :is("),
    ("layer/print_page.py", "    no_ace(upstream)\n", ""),
    ("layer/print_page.py", '            self.d["last"].update(open=False, ', "            self.d[\"last\"].update("),
    ("layer/print_page.py", ', materials={"": sliced_for(self.d["last"]["job"])})', ")"),                      # C：只标成不用归的，没记用的是什么料
    ("layer/print_page.py", 'kinds.pop() if len(kinds) == 1 else ""', 'min(kinds, default="")'),
    ("layer/print_page.py", 'if job else set()\n        except (OSError, ', 'if job else set()\n        except ('),
    ("layer/print_page.py", 'if job else set()\n        except (OSError, ValueError, ', 'if job else set()\n        except (OSError, '),
    ("layer/print_page.py", '(b.get("materials") or {}).get("") or "?"', '(b.get("materials") or {}).get("") or "PLA"'),
    ("layer/print_page.py", '(months.get((b.get("time") or "")[:7] or "?"), found["total"])', '(found["total"],)'),
    ("layer/print_page.py", '(months.get((b.get("time") or "")[:7] or "?"), found["total"])', '(months.get((b.get("time") or "")[:7] or "?"),)'),
    ("layer/print_page.py", 'found["total"]) if slotless(b) else ():', 'found["total"]):'),
    ("layer/print_page.py", 'round(x["materials"].get(name, 0) + grams, 1)', 'grams'),
    ("layer/print_page.py", ' upstream._stats = book, price, counted\n', ' _ = book, price, counted\n'),
    ("layer/print_page.py", "bare, before = not self.slots and not self.d[\"slots\"]", 'bare, before = not self.slots'),
    ("layer/print_page.py", "if bare and self.d[\"last\"] is not before:", 'if self.d["last"] is not before:'),
    ("layer/print_page.py", "if bare and time.monotonic() - self.__dict__", "if time.monotonic() - self.__dict__"),
    ("layer/print_page.py", "ACE_S = 60 ", "ACE_S = 0 "),
    ("layer/print_page.py", "ACE_S = 60 ", "ACE_S = 600 "),
    ("layer/print_page.py", 'not (b.get("grams_per_slot") or b.get("open") or b.get("ignored"))', 'not (b.get("grams_per_slot") or b.get("ignored"))'),
    ("layer/print_page.py", 'not (b.get("grams_per_slot") or b.get("open") or b.get("ignored"))', 'not (b.get("grams_per_slot") or b.get("open"))'),
    ("layer/print_page.py", 'if not slotless(b):', "if True:"),
    ("layer/print_page.py", "    shelf._book, upstream._cost, upstream._stats = book, price, counted\n", "    shelf._book, upstream._stats = book, counted\n"),
    ("layer/print_page.py", '    assert not gone, f"upstream changed how it counts filament: {gone}"\n', ""),
    # 设备页的详情：固件是哪一种
    ("layer/loft.js", 'kind && k === "Firmware"', 'kind'),
    ("layer/loft.js", '.join("<br>")', '.join(" · ")'),
    ("layer/loft.js", 'const p = printer(state.detailsId), kind', 'const p = state.printers[0], kind'),
    ("layer/loft-zh.js", '"{version} · Factory": "{version} · 原厂"', '"{version} · Factory": "{version} · 原厂固件"'),
    ("layer/loft.js", 'disconnected: "couldn\'t be reached"', 'disconnected: "disconnected"'),
    ("layer/loft.js", ' || p.status?.connection !== "online"', ''),
    ("layer/loft.js", " || WHY.other}", " || p.klippy}"),
    ("layer/loft.js", 'if (p.klippy === "startup") return', 'if (false) return'),
    # 「控制」「总览」：固件是哪一种、去打印机自己那一页的链接、另外装的摄像头
    ("layer/loft-pages.js", 'stock: ["原厂", "Factory"]', 'stock: ["原厂", "Factory firmware"]'),
    ("layer/loft-pages.js", '"k:error": ["出了错", "had an error"], ', ''),
    ("layer/loft-pages.js", 'sick = online(c.p) && klippy;', 'sick = klippy;'),
    ("layer/loft-pages.js", '        trouble.hidden = !sick;\n', ''),
    ("layer/loft-pages.js", 'why: t(WORDS[`k:${klippy}`] ? `k:${klippy}` : "k:other")', 'why: WORDS[`k:${klippy}`] ? t(`k:${klippy}`) : klippy'),
    ("layer/loft-pages.js", 't(path ? "noSide" : "noPicture")', 't("noPicture")'),
    ("layer/loft-pages.js", 'sick = online(c.p) && klippy;', 'sick = false;'),
    ("layer/loft-pages.js", 'layer && t(layer)].filter', 't(layer || "stock")].filter'),
    ("layer/loft-pages.js", 'c.p.layer === "rinkhals" ? c.p.host : ""', "c.p.host"),
    ("layer/loft-pages.js", "        if (host === asked) return;\n", ""),
    ("layer/loft-pages.js", "        own.hidden = true;\n        if (!host) return;", "        if (!host) return;"),
    ("layer/loft-pages.js", "own.hidden = asked !== host;", "own.hidden = false;"),
    ("layer/loft-pages.js", "if (!e.refused && asked === host) asked", "if (asked === host) asked"),          # 说了不给，还一遍遍地要
    ("layer/loft-pages.js", 'if (!e.refused && asked === host) asked = "";', ""),
    ("layer/loft-pages.js", 'rel: "noopener noreferrer" }), make("span"', 'rel: "noopener" }), make("span"'),
    ("layer/loft-pages.js", ', make("span", "muted", t("ownNote"))', ""),
    ("layer/loft-pages.js", "      if (p.second) both(shot, p);", "      both(shot, p);"),
    ("layer/loft-pages.js", "      if (p.second) both(shot, p);", ""),
    ("layer/loft-pages.js", "`${p.name} · ${p.second}` }), \"second\")", "`${p.name} · ${p.second}` }))"),      # 两个按钮，同一个画面
    ("layer/loft-pages.js", "`${p.name} · ${p.second}` }), \"second\")", "p.name }), \"second\")"),
    ("layer/loft-pages.js", "for (const e of parts) e.hidden = !on; ", ""),                                   # 没在看的也一直取
    ("layer/loft-pages.js", "\n    pick(true);\n", "\n    pick(false);\n"),
    ("layer/loft-pages.js", "for (const [, note] of spots) put(note, text);", "put(spots[0][1], text);"),
    ("layer/loft-pages.js", "      if (p.second && !wall) {", "      if (p.second) {"),                       # 上了挂墙屏
    ("layer/loft-pages.js", "      if (p.second && !wall) {", "      if (!wall) {"),
    ("layer/loft-pages.js", "        both(large, p);\n", ""),
    ("layer/loft-pages.js", " c.big?.remove();", ""),
    ("layer/loft-pages.css", ".views { position: absolute;", ".views { position: relative;"),
    ("layer/loft-pages.css", ".head > .line { flex-basis: 100%; }", ""),
    ("layer/loft-pages.css", "dialog.photo .shot {", ".photo .shot {"),
    ("layer/loft-pages.css", "dialog.photo:has(.shot) { width: min(96vw, 140dvh); }", ""),
    ("layer/loft-pages.css", ".body > a, .row > a { padding", ".body > a { padding"),
    # 网页带上词表的两个文件：漏了一个、先后反了、推迟了；改了一个字，网址后面的版本号要跟着变
    ("layer/launcher.py", 'WORDS = ("loft-zh.js", "loft-words.js")', 'WORDS = ("loft-words.js",)'),
    ("layer/launcher.py", 'WORDS = ("loft-zh.js", "loft-words.js")', 'WORDS = ("loft-words.js", "loft-zh.js")'),
    ("layer/launcher.py", "for n in (\"pages.html\", *HOME, *FIRST, *WORDS, *OWN)", "for n in (\"pages.html\", *HOME, *FIRST, *OWN)"),
    ("layer/launcher.py", "    for n in HOME + FIRST + WORDS + OWN:\n", "    for n in HOME + FIRST + OWN:\n"),
    ("layer/print_page.py", 'WORDS = ("loft-zh.js", "loft-words.js")', 'WORDS = ("loft-words.js", "loft-zh.js")'),
    ("layer/print_page.py", '"i18n.js", *EXTRA, *WORDS)', '"i18n.js", *EXTRA)'),
    ("layer/print_page.py", "    for name in EXTRA + WORDS:\n", "    for name in EXTRA:\n"),
    # 别的页没在运行时的那一页：没接上、连别的字也改了、头里的长度没跟着改
    ("layer/launcher.py", "    add_page_files()\n    add_down_page()\n", "    add_page_files()\n"),
    ("layer/launcher.py", 'tags + b"<title>", 1)', 'b"<title>", 1)'),
    ("layer/launcher.py", 'str(len(body)).encode() if k == b"content-length" else v', "v"),
    # 样式只写给中文的（:lang(zh)）：里面的 zh 不是上游的名字。两个文件里的 names() 一字不差，一起改
    ("layer/launcher.py + layer/print_page.py", r"|:lang\([^)]*\)", ""),
    ("layer/launcher.py", 'OURS = {', 'OURS = {".lc-time", '),
    # 没配令牌时不许有默认的；门钥匙不够长时 /api/v1/ 照挂；钥匙不进日志
    ("layer/launcher.py", "in api_v1.routes(globals(), tell=tell, door=door):",
     'in api_v1.routes(globals(), tell=tell, door=door, env={**os.environ, "PRINTFARM_API_KEYS": os.environ.get("PRINTFARM_API_KEYS") or "default=" + "0" * 32}):'),
    ("layer/launcher.py", "in api_v1.routes(globals(), tell=tell, door=door):", "in (api_v1.routes(globals(), tell=tell, door=door) if door else []):"),
    ("layer/launcher.py", 'log.error("LOFT_GATE_KEY is missing: the print page will refuse every request from this site")',
     'log.error("LOFT_GATE_KEY is missing (got %r): the print page will refuse every request from this site", door)'),
    ("layer/launcher.py", 'log.error("LOFT_GATE_KEY is missing: the print page will refuse every request from this site")\n', ""),
    ("layer/launcher.py", "    if len(door) < 32:  #", '    log.warning("door key %s", door)\n    if len(door) < 32:  #'),
    # 给程序的那组地址：没挂上、方法不对、少挂了、排错了
    ("layer/launcher.py", "        for methods, path, answer in api_v1.routes(globals(), tell=tell, door=door):\n            app.router.add_route(path, answer, methods=methods)\n", ""),
    ("layer/launcher.py", "app.router.add_route(path, answer, methods=methods)", 'app.router.add_route(path, answer, methods=["GET"])'),
    ("layer/launcher.py", "in api_v1.routes(globals(), tell=tell, door=door):", "in api_v1.routes(globals(), door=door):"),
    ("layer/launcher.py", "in api_v1.routes(globals(), tell=tell, door=door):", "in api_v1.routes(globals(), tell=None, door=door):"),
    ("layer/launcher.py", "in api_v1.routes(globals(), tell=tell, door=door):", "in api_v1.routes(globals(), tell=tell, door=door)[:17]:"),
    ("layer/launcher.py", "in api_v1.routes(globals(), tell=tell, door=door):", "in api_v1.routes(globals(), tell=tell, door=door)[:18]:"),  # 只少了接住「没有的地址」的那两条
    ("layer/launcher.py", "app.router.add_route(path, answer, methods=methods)", 'app.router.add_route(path, answer, methods=methods or ["GET", "POST"])'),
    ("layer/launcher.py", "in api_v1.routes(globals(), tell=tell, door=door):", "in reversed(api_v1.routes(globals(), tell=tell, door=door)):"),  # 接住一切的排到了前面
    # 门钥匙没交给 /api/v1/（它去问「打印」页就一律 403），或交错了一把（开机时的那把系统钥匙不该出这个容器）
    ("layer/launcher.py", "in api_v1.routes(globals(), tell=tell, door=door):", "in api_v1.routes(globals(), tell=tell):"),
    ("layer/launcher.py", "in api_v1.routes(globals(), tell=tell, door=door):", "in api_v1.routes(globals(), tell=tell, door=key):"),
    ("layer/launcher.py", 'api_host=os.environ.get("LOFT_API_HOST", "")', 'api_host=""'),
    ("layer/launcher.py", 'api_host=os.environ.get("LOFT_API_HOST", "")', 'api_host="api"'),
    ("layer/api_v1.py", "        send = {}  # 交给收件口的头只有", '        send = {"x-loft-user": who}  # 交给收件口的头只有'),
    ("layer/api_v1.py", "            named, taken = await self.note(who), False\n", "            named, taken = False, False\n"),
    ("layer/api_v1.py", "                if not taken:  # 没被收下", "                if False:  # 没被收下"),
    ("layer/api_v1.py", "        name = self.who(headers)\n", '        name = self.who(headers) or headers.get("x-loft-user")\n'),
    ("layer/launcher.py", "    cameras.LEASE_S = 35.0", "    cameras.LEASE_S = 8.0"),
    ("layer/launcher.py", "in ((cameras, 25.0), (mcp, 25.0), (web, 1.0)):", "in ((cameras, 25.0),):"),
    ("layer/launcher.py", "    assert not gone,", "    assert True,"),
    ("layer/print_page.py", "    assert used and not gone,", "    assert True,"),
    ("layer/launcher.py", "    fix_camera()\n", ""),
    ("layer/launcher.py", "    cameras.AnycubicFlv._open = ", "    _ = "),
    ("layer/launcher.py", "self.stream.bad >= 20", "self.stream.bad >= 1"),
    ("layer/launcher.py", "self.stream.bad >= 20", "self.stream.bad >= 999"),
    ("layer/launcher.py", "        self.stream.bad, data = 0, bytes", "        data = bytes"),
    ("layer/launcher.py", 'run_module("app", run_name="__main__")', 'run_module("app")'),
    ("layer/launcher.py", "    add_calibrating()\n", ""),
    ("layer/launcher.py", "    add_panel()\n", ""),
    ("layer/launcher.py", "    add_routes()\n", ""),
    # 实时视频
    ("layer/launcher.py", '"analyzeduration": "300000"', '"analyzeduration": "5000000"'),
    ("layer/launcher.py", "options={**(options or {}), ", "options={"),
    ("layer/launcher.py", "                self.recent = [(kind, data)]\n", "                self.recent.append((kind, data))\n"),
    ("layer/launcher.py", "            if time.monotonic() - self.at < 5:\n", "            if True:\n"),
    ("layer/launcher.py", "            self.stream.whole = self.stream.tap.whole = False\n", ""),
    ("layer/launcher.py", "                self.waiting, self.skipping = [], True\n            self", "                pass\n            self"),
    ("layer/launcher.py", "= complete(data) and (", "= ("),
    ("layer/loft-cam.js", "            decoder = null;\n            if", "            if"),
    # 画面是什么时候的，自己记着：照解码器交回来的编号算、认不出编号就不认了
    ("layer/loft-cam.js", "delay = when === null ? null : Date.now() - when;", "delay = Date.now() - f.timestamp / 1000;"),
    ("layer/loft-cam.js", "inside.splice(0, Math.max(n, 0) + 1).pop() || {}", "(n < 0 ? null : inside.splice(0, n + 1).pop()) || {}"),
    # 取一张图时占着连接等；还没有头一张的，写成取不到
    ("layer/loft-cam.js", "&wait=0`", "&wait=1.5`"),
    ("layer/loft-cam.js", "if (reason !== NOT_YET || Date.now() - asked > 25000) throw", "if (true) throw"),
    ("layer/loft-cam.js", "if (reason !== NOT_YET || Date.now() - asked > 25000) throw", "if (false) throw"),
    # 几个窗口合着取（loft-share.js）
    ("layer/loft-share.js", "if (!navigator.locks", "if (true || !navigator.locks"),
    ("layer/loft-share.js", 'if (url !== "/api/events") return', "if (true) return"),
    ("layer/loft-share.js", "ready = true; all.forEach(hear);", "ready = true;"),
    ("layer/loft-share.js", "if (mine) { if (join) room.postMessage({ to: join, all: kept }); return; }", "if (mine) return;"),
    ("layer/loft-share.js", "room.postMessage({ it }); ", ""),
    ("layer/loft-share.js", "if (shut || !shown()) return;", "if (shut) return;"),
    ("layer/loft-share.js", 'if (ev.type === "printers") return [text];', ""),
    ("layer/loft-share.js", "if (p) p.status = ev.status;", ""),
    ("layer/loft-cam.js", "return [...kept.filter((x) => x.kind === CONFIG), it];", "return [];"),
    ("layer/loft-cam.js", "if (++broken >= 3) end(", "end("),
    ("layer/loft-cam.js", "if (++broken >= 3) end(", "if (false) end("),
    ("layer/loft-cam.js", "      fails = broken = 0;\n", "      fails = 0;\n"),
    ("layer/loft-cam.js", "early = Math.min(early, lag);", "early = Math.min(early, early < 1e12 ? early : lag);"),
    ("layer/loft-cam.js", "due: stamp + Math.min(...lags) + CUSHION", "due: 0"),
    ("layer/loft-cam.js", "if (!decoder && kind === KEY) open();", "if (!decoder) open();"),
    ("layer/launcher.py", "            self.skipping = self.skipping and kind != KEY\n", "            self.skipping = False\n"),
    ("layer/launcher.py", "            tap.viewers.discard(viewer)\n", ""),
    ("layer/launcher.py", "            feed.remove_viewer()\n", ""),
    ("layer/launcher.py", "404 if source is None else 415", "404"),
    ("layer/launcher.py", '            yield message(NOTE, b"")', '            pass  # yield message(NOTE, b"")'),
    # 旧报错
    ("layer/launcher.py", "            self.error = None  # 上游", "            pass  # 上游"),
    ("layer/launcher.py", "        if self.error is error and (", "        if ("),
    ("layer/launcher.py", " or paused and self.job_state == JobState.PRINTING", ""),
    # 实时控制
    ("layer/launcher.py", 'args.get("level"), 1, 3', 'args.get("level"), 0, 9'),
    ("layer/launcher.py", "if type(value) is not int or", "if"),
    ("layer/launcher.py", "        if not working(printer):\n            raise ControlRefused(\"Nothing is printing.\")\n", ""),
    ("layer/launcher.py", '"target_nozzle_temp", 170, 300', '"target_nozzle_temp", 0, 300'),
    ("layer/launcher.py", '"target_nozzle_temp", 170, 300', '"target_nozzle_temp", 170, 400'),
    ("layer/launcher.py", '"target_hotbed_temp", 0, 110', '"target_hotbed_temp", 0, 200'),
    ("layer/launcher.py", "        if target and not working(printer):\n", "        if False:\n"),
    ("layer/launcher.py", '{"type": number, **now, key: target}', '{"type": number, key: target}'),
    ("layer/launcher.py", '"aux": "aux_fan_speed_pct"', '"aux": "fan_speed_pct"'),
    ("layer/launcher.py", "    if calibrating(printer):\n", "    if False:\n"),
    ("layer/launcher.py", ' or (state.project or {}).get("state") in JOB_STEPS', ""),
    ("layer/launcher.py", "    add_plate()\n", ""),
    ("layer/launcher.py", "    add_photos()\n", ""),
    ("layer/launcher.py", "            ended(self, job, msg)\n", "            pass\n"),
    ("layer/launcher.py", 'last if last.get("filename") == job.get("filename") else {}', "last"),
    ("layer/launcher.py", "result in (JobState.FINISHED, JobState.CANCELLED, JobState.FAILED)", "result"),
    ("layer/launcher.py", "        state.job_state = JobState.IDLE\n        return\n", "        return\n"),
    ("layer/launcher.py", 'if ev["type"] == "job_ended" else None', ""),
    ("layer/launcher.py", "            self.notifier.loft_shot = None  #", "            pass  #"),
    ("layer/launcher.py", "            letter.pictures = pictures\n", ""),
    ("layer/launcher.py", '[(".jpg", got[1])] if TAPS[pid].whole else []', '[(".jpg", got[1])]'),
    ("layer/launcher.py", '[(".jpg", got[1])] if TAPS[pid].whole else []', '[(".jpg", got[1]), ("-top.jpg", got[1])] if TAPS[pid].whole else []'),
    ("layer/launcher.py", '        await asyncio.to_thread(keep, ev["job_id"], pictures)\n', "        pass\n"),
    ("layer/launcher.py", "*plain[:-KEEP]]", "*plain[:0]]"),
    ("layer/launcher.py", '*SHOTS.glob("[0-9]*-top.jpg"), ', ""),
    ("layer/launcher.py", "if f.stem.isdigit()", "if f.stem"),
    ("layer/launcher.py", "key=lambda f: int(f.stem)", "key=lambda f: f.stat().st_mtime"),
    ("layer/launcher.py", "key=lambda f: int(f.stem)", "key=lambda f: f.name"),
    ("layer/launcher.py", "KEEP = 500 ", "KEEP = 500000 "),
    ("layer/launcher.py", "feed.next_frame(feed.seq,", "feed.next_frame(0,"),
    ("layer/launcher.py", "        feed.lease()\n        while", "        while"),
    ("layer/launcher.py", "changed and self.status_word is not None", "changed"),
    ("layer/launcher.py", "                box.add(url)\n", "                [box.add(u) for u in urls]\n"),
    ("layer/launcher.py", "could not be attached.)\", [url])", "could not be attached.)\", urls)"),
    ("layer/launcher.py", "        if time.monotonic() - begun > notify.SEND_TIMEOUT_S / 3:", "        if False:"),
    ("layer/launcher.py", "return not failed, failed[0] if failed else None", "return True, None"),
    ("layer/loft.js", "now.documentElement.dataset.loftTheme = look;", ";"),
    ("layer/loft-pages.js", 'busy ? plain(st.job.name || "—") : online(c.p) && st.state !== "unknown" ? t("noTask") : "—");', 'plain(st.job.name || "—"));'),
    ("layer/loft-pages.js", "running(busy ? st.job : {})", "running(st.job)"),
    ("layer/loft-pages.js", "bar.style.width = `${busy && st.job.progress_pct || 0}%`;", ""),
    ("layer/loft.js", "if (ready || Date.now() - since > 60000) lift();", ""),
    ("layer/loft.js", "ready || Date.now() - since > 60000", "ready"),
    ("layer/loft.js", "performance.now() - last > 2500", "true"),
    ("layer/loft.js", 'cover(now, words.say("Starting the slicer…"));', ""),
    ("layer/loft.js", "if (reloads++ < 2)", "if (true)"),
    ("layer/loft.js", '"#overview"', '"#floor"'),
    ("layer/loft.js", '?.type !== "reload"', '?.type !== ""'),
    ("layer/loft.js", "if (!veil && wanted && !reload) show(", "if (false) show("),
    ("layer/loft.js", "wanted && !reload", "wanted"),
    ("layer/loft.js", "wanted = project ? null : {", "wanted ||= project ? null : {"),
    ("layer/loft-pages.js", ".slice(0, 20)", ""),
    ("layer/loft-pages.js", "(history || []).filter((h) => h.ended_at && ", "(history || []).filter((h) => "),
    ("layer/loft.js", "{ delete input.click; }", "{}"),
    ("layer/loft.js", "[signal, AbortSignal.timeout(180000)]", "[signal]"),
    ("layer/loft.js", "[signal, AbortSignal.timeout(180000)]", "[AbortSignal.timeout(180000)]"),
    ("layer/loft.js", "    opening.abort();                                   // 前一个", "    // 前一个"),
    ("layer/loft.js", "    opening = new AbortController();\n", ""),
    ("layer/loft.js", "if (!signal.aborted) alert", "alert"),
    ("layer/loft.js", "    if (!since) lift();\n", ""),
    ("layer/loft.js", "    if (!signal.aborted) lift();\n", "    lift();\n"),
    ("layer/loft.js", "    if (!signal.aborted) lift();\n", ""),
    ("layer/loft.js", ' || st.state === "unknown"', ""),
    ("layer/loft.js", '"Remove the finished part"', '"Clear the print bed"'),
    ("layer/loft.js", "/plate`); }", "/plates`); }"),
    ("layer/loft.js", 'fetch("/print/api/projects"', 'fetch("/print/api/project"'),
    ("layer/loft.js", "      dress(now);\n", ""),
    ("layer/loft.js", "?.stateNode.current]", "]"),
    ("layer/loft.js", ' && has.onPick) return', ") return"),
    ("layer/loft.js", "todo.push(part.sibling, part.child)", "todo.push(part.child)"),
    ("layer/loft.js", "(machines[id] ? 30000 : 3000)", "3000"),
    ("layer/loft.js", "(machines[id] ? 30000 : 3000)", "3e9"),
    ("layer/loft.js", "    else delete text.dataset.loft;\n", ""),
    ("layer/loft.js", "text && chosen(page)", "chosen(page)"),
    ("layer/loft-slicer.css", "content: attr(data-loft)", 'content: ""'),
    ("layer/loft-slicer.css", ".pk-name[data-loft] { font-size: 0; }", ""),
    ("layer/loft-pages.js", "/api/history?limit=200", "/api/history?limit=20"),
    ("layer/loft-pages.js", "const file = `${h.id}.jpg`,", "const file = `${h.id}-top.jpg`,"),
    ("layer/launcher.py", "*plain[:-KEEP]]", "*plain[KEEP:]]"),
    ("layer/launcher.py", 'not re.fullmatch(r"\\d+\\.jpg", name) or ', ""),
    ("layer/launcher.py", 're.fullmatch(r"\\d+\\.jpg", name)', 're.fullmatch(r"\\d+(-top)?\\.jpg", name)'),
    ("layer/launcher.py", " or not (SHOTS / name).is_file()", ""),
    ("layer/launcher.py", 'ROUTES["/api/photos"], ROUTES["/api/photos/{name}"] = photos, photo', "pass"),
    ("layer/launcher.py", " not in colors + shared]", " not in shared]"),
    ("layer/launcher.py", "if look not in shared or", "if"),
    ("layer/loft-pages.js", "photos.includes(file)", "true"),
    ("layer/loft-pages.js", 'photos.includes(file) ? make("figure"', 'file ? make("figure"'),
    ("layer/loft-pages.js", "      photos = shots.value || photos;\n", ""),
    ("layer/loft-pages.js", "      projects = from.value || projects;\n", ""),
    ("layer/loft-pages.js", "shell(f.job, f.model, projects[f.job])", "shell(f.job, f.model)"),
    ("layer/loft-pages.js", "open: wall ? null : () => openInSlicer(f)", "open: () => openInSlicer(f)"),
    ("layer/loft-pages.js", "open: wall ? null : () => showPhoto(h)", "open: () => showPhoto(h)"),
    ("layer/loft-pages.js", 'button(t("close"), () => e.close())', 'button(t("close"), () => {})'),
    ("layer/loft.css", '#modeSeg [data-mode="floor"] { order: 0; }', ""),
    ("layer/launcher.py", "    except Exception as e:  # noqa: BLE001 - 没有摄像头", "    except OSError as e:  # noqa: BLE001 - 没有摄像头"),
    ("layer/launcher.py", '        return await send_now(self, title, f"{body}\\n(The', '        return False, (self, title, f"{body}\\n(The'),
    ("layer/launcher.py", "        on_job_event(self, ev)\n", ""),
    # 记「板上有东西」那一步不护着（原先这一处改出来的是语法错误，红得不算数）
    ("layer/launcher.py", '        try:\n            note_plate(self, ev["printer_id"], {"job": ev.get("job"), "result": ev.get("result"), "since": time.time()})\n'
                          '        except Exception:  # noqa: BLE001 - 上游紧接着还要处理下一个任务的开始，不能因为没记成就丢掉\n'
                          '            log.exception("bed reminder: could not save")\n',
     '        note_plate(self, ev["printer_id"], {"job": ev.get("job"), "result": ev.get("result"), "since": time.time()})\n'),
    ("layer/launcher.py", 'except Exception:  # noqa: BLE001 - 上游紧接着', 'except KeyError:  # noqa: BLE001 - 上游紧接着'),
    ("layer/launcher.py", "    mgr.broadcast_printers()\n", ""),
    ("layer/launcher.py", "    if plates.pop(pid, None) is None and left is None:\n        return\n", "    plates.pop(pid, None)\n"),
    ("layer/launcher.py", "{**plates, pid: left} if left else plates", "{pid: left} if left else {}"),
    ("layer/launcher.py", '"since": time.time()}', '"since": 0}'),
    ("layer/launcher.py", '    if mgr.store.get(pid) is None:\n        return JSONResponse({"detail": "no such printer"}, 404)\n    note', "    note"),
    ("layer/launcher.py", "{**printer_view(self, cfg, locs), ", "{**printer_view(self, cfg), "),
    ("layer/launcher.py", ".get(cfg.id)}\n\n    manager.", ' or None}\n\n    manager.'),
    ("layer/launcher.py", 'methods=["POST" if path.startswith("POST ") else "GET"]', 'methods=["GET", "POST"]'),
    ("layer/launcher.py", 'on = args.get("on") is True', "on = True"),
    ("layer/launcher.py", "        self._state.error = error  # 拒绝", "        pass  # 拒绝"),
    ("layer/launcher.py", '    return "Done." if answered else', '    return "Done." if True else'),
    ("layer/launcher.py", '            self._publish_msg(kind, "query")\n', "            pass\n"),
    ("layer/launcher.py", "        ask(self)\n", ""),
    ("layer/launcher.py", "        asyncio.get_running_loop().call_later(AGAIN_S, ask, self)\n", ""),
    ("layer/launcher.py", "parse._int(mode) if working(self) else None", "parse._int(mode)"),
    ("layer/launcher.py", "printer.can_panel, printer.panel_blocked = True, printer.control_blocked", "printer.can_panel, printer.panel_blocked = True, lambda self: None"),
    ("layer/launcher.py", " if f.key in FANS]", "]"),
    ("layer/launcher.py", " and not st.job.total_layers:", " and False:"),
    ("layer/launcher.py", " and not st.job.total_layers:", ":"),
    ("layer/launcher.py", "        if None in now.values():\n", "        if False:\n"),
    ("layer/launcher.py", " or state.sub_state in JOB_STEPS", ""),
    ("layer/launcher.py", 'JOB_STEPS = ("leveling", *STEPS)', 'JOB_STEPS = ("leveling",)'),
    ("layer/launcher.py", '"calibrating": calibrating(self)', '"calibrating": False'),
    # 两个页面的脚本：第一批是语法，后面每条都是按错按钮、说错话的那种错
    *((f"layer/{n}", a, "}{" + a) for n, a in (("loft.js", '"use strict"'), ("loft-pages.js", '"use strict"'), ("loft-shape.js", '"use strict"'), ("print-wide.js", "const $ ="))),
    ("layer/loft-pages.js", 'r.message === "Done." ? "done" : "sent"', '"done"'),
    ("layer/loft-pages.js", 'e.refused ? "refused" : "unsure"', '"refused"'),
    ("layer/loft-pages.js", "signal: AbortSignal.timeout(how ? 40000 : 15000), ", ""),
    ("layer/loft-pages.js", "        c.sending = false;\n", ""),
    ("layer/loft-pages.js", "every((h) => h.target != null)", "every(() => true)"),
    ("layer/loft-pages.js", 'h.target == null ? "" : Math.round(h.target)', "Math.round(h.target || 0)"),
    ("layer/loft-pages.js", "set.disabled || !h.target", "set.disabled"),
    ("layer/loft-pages.js", "free = able && !x.calibrating", "free = able"),
    ("layer/loft-pages.js", '{ action: "stop" }', '{ action: "pause" }'),
    ("layer/loft-pages.js", 'if (confirm(t("askStop", { p: c.p.name, job: c.p.status.job.name || "?" }))) send', "send"),
    ("layer/loft-pages.js", "by(-5)", "by(5)"),
    ("layer/loft-pages.js", "percent: Number(slide.value)", "percent: 100"),
    ("layer/loft-pages.js", "on: !c.panel.light", "on: c.panel.light"),
    ("layer/loft-pages.js", "field.min = busy ? h.min : 0", "field.min = 0"),
    ("layer/loft-pages.js", '["busy", "unknown", ...WORKING]', '["busy", "unknown"]'),
    ("layer/loft-pages.js", '["busy", "unknown", ...WORKING]', '["unknown", ...WORKING]'),
    ("layer/loft-pages.js", '["busy", "unknown", ...WORKING]', '["busy", ...WORKING]'),
    ("layer/loft-pages.js", "(online(p) && ![", "(!["),
    ("layer/loft-pages.js", 'if (st === "plate") return', "if (false) return"),
    ("layer/loft-pages.js", 'p.plate.result === "finished" ? "takeDone" : "takeLeft"', '"takeDone"'),
    ("layer/loft-pages.js", "${id}/plate`, { method: \"POST\" }", "${id}/plate`"),
    ("layer/loft-pages.js", "await then();", ""),
    ("layer/loft-pages.js", "c.taken.hidden = wall || !plateOf(p);", "c.taken.hidden = !plateOf(p);"),
    ("layer/loft-pages.js", "c.taken.hidden = wall || !plateOf(p);", ""),
    ("layer/loft-pages.js", "        taken.hidden = !plateOf(c.p);\n", ""),
    ("layer/loft-pages.js", "if (plateOf(p)) alarm(", "if (false) alarm("),
    ("layer/loft-pages.js", "f.printed?.at(-1)", "f.printed?.at(0)"),
    ("layer/loft-pages.js", " && Date.parse(h.ended_at) > utcTime(f.time)", ""),
    ("layer/loft-pages.js", "Date.parse(h.ended_at) > utcTime(f.time)", "false"),
    ("layer/loft-pages.js", ":00Z`", ":00+08:00`"),
    ("layer/loft-pages.js", ".map((f) => f.slide)]) e.disabled = true;", ".map((f) => f.slide)]) e.disabled = false;"),
    ("layer/loft-pages.js", "of [light, ...speed", "of [...speed"),
    ("layer/loft-pages.js", ".disabled = !free || !busy;\n          speed", ".disabled = !free;\n          speed"),
    ("layer/loft-pages.js", "() => by(5)", "() => by(50)"),
    ("layer/loft-pages.js", "level: Number(level)", "level"),
    ("layer/loft-pages.js", "all.sort((a, b) => (last(a) < last(b)) - (last(a) > last(b)))[0]", "all[0]"),
    ("layer/loft-pages.js", "!tried(f) && !now.includes(f)", "!now.includes(f)"),
    ("layer/loft-pages.js", 'none(files, "noQueue", "noQueueMine")', 't("noQueue")'),
    ("layer/loft-pages.js", "      slow().finally(", "      await slow().finally("),
    ("layer/loft-pages.js", "Date.now() - first < 6000 && (", "("),
    ("layer/loft-pages.js", "(!rest || ", "(false || "),
    ("layer/loft-pages.js", "[items, none, ul", "[items, ul"),
    ("layer/print-wide.js", " && !gone.has(j.job)", ""),
    ("layer/print-wide.js", "      li.remove();\n      filesLoad()", "      filesLoad()"),
    ("layer/print-wide.js", ' && failed !== "HTTP 404"', ""),
    ("layer/print-wide.js", "        alert(words.say(", "        void (words.say("),
    ("layer/print-wide.js", 'Object.assign(remove, { disabled: false, textContent: words.say("Delete") });', ""),
    ("layer/print-wide.js", '{ method: "DELETE" }', "{}"),
    ("layer/print-wide.js", "edit(projects[j.job])", "edit()"),
    ("layer/print-wide.js", "printDialog(j)", "printDialog({})"),
    ("layer/print-wide.js", "printDialog(j)", "printDialog({ ...j, model: plain(j.model) })"),
    ("layer/print-wide.js", "`/print/api/jobs/${j.job}`, { method", "`/print/api/jobs/${jobs[0].job}`, { method"),      # 总是删第一个：删了找不回来
    ("layer/print-wide.js", "{ model: j.model }))) return;", "{ model: plain(j.model) }))) return;"),
    ("layer/print-wide.js", "{ model: j.model }))) return;", "{ model: jobs[0].model }))) return;"),
    ("layer/print-wide.js", 'if (!confirm(words.say("Delete', 'if (confirm(words.say("Delete'),
    ("layer/print-wide.js", '  canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);\n', ""),
    ("layer/print-wide.js", 'canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);', 'canvas.getContext("2d").clearRect(0, 0, canvas.width, 1);'),
    ("layer/print-wide.js", "  if (id === current) return;\n", ""),
    ("layer/print-wide.js", 'badge.classList.contains("ready") || badge.classList.contains("done")', '!badge.classList.contains("printing")'),
    ("layer/print-wide.js", 'badge.classList.contains("ready") || badge.classList.contains("done")', '["ready", "done", "calibrating"].some((c) => badge.classList.contains(c))'),
    ("layer/loft-pages.js", 'pause: ["暂停", "Pause"], resume: ["继续", "Resume"]', 'pause: ["继续", "Pause"], resume: ["暂停", "Resume"]'),   # 中文译反了，英文照旧
    ("layer/loft-pages.js", 'stop: ["停止打印",', 'stop: ["接着打印",'),
    ("layer/loft-pages.js", '停止 {p} 上正在打的「{job}」？停止后不能接着打。', '继续 {p} 上正在打的「{job}」？'),
    ("layer/loft-pages.js", 'Silent: ["静音", "Silent"], Standard: ["标准", "Standard"], Sport: ["运动", "Sport"]', 'Silent: ["运动", "Silent"], Standard: ["标准", "Standard"], Sport: ["静音", "Sport"]'),
    ("layer/loft-pages.js", 'on: ["开", "On"], off: ["关", "Off"]', 'on: ["关", "On"], off: ["开", "Off"]'),
    ("layer/loft-pages.js", 'part: ["模型风扇", "Part fan"], aux: ["辅助风扇", "Aux fan"]', 'part: ["辅助风扇", "Part fan"], aux: ["模型风扇", "Aux fan"]'),
    ("layer/loft-pages.js", 'nozzle: ["喷嘴", "Nozzle"], bed: ["热床", "Bed"]', 'nozzle: ["热床", "Nozzle"], bed: ["喷嘴", "Bed"]'),
    ("layer/loft-pages.js", 'set: ["设定", "Set"]', 'set: ["关", "Set"]'),
    ("layer/loft-pages.js", 'taken: ["已取走",', 'taken: ["没取走",'),
    ("layer/loft-pages.js", 'done: ["打印机已确认：{what}",', 'done: ["已发送：{what}",'),
    ("layer/loft-pages.js", 'sent: ["已发送：{what}。看打印机的状态有没有变。",', 'sent: ["打印机已确认：{what}",'),
    ("layer/loft-pages.js", 'refused: ["没有执行：{why}",', 'refused: ["已执行：{why}",'),
    ("layer/loft-pages.js", '先看打印机的状态，别急着再点一次。",', '再点一次。",'),
    ("layer/loft-pages.js", 'sending: ["正在发送…",', 'sending: ["已发送",'),
    ("layer/loft-pages.js", 'paused: ["已暂停", "Paused"]', 'paused: ["打印中", "Paused"]'),
    ("layer/loft-pages.js", 'cancelled: ["已停止", "Cancelled"]', 'cancelled: ["已完成", "Cancelled"]'),
    ("layer/loft-pages.js", 'aPaused: ["{p}：暂停中，等人处理",', 'aPaused: ["{p}：打印中，不用管",'),
    ("layer/loft-pages.js", "online(p) && !p.status.busy_with && WORKING", "online(p) && WORKING"),
    ("layer/print-wide.js", "if (printer) await window", "if (printer) window"),
    ("layer/print-wide.js", "printerSwitch(printer.id)", "printerSwitch(printer.name)"),
    ("layer/print-wide.js", 'words.say("For {printer}", { printer: printer.name })', '""'),
    ("layer/print-wide.js", "p.id === meant[j.job]", "p.name === meant[j.job]"),
    ("layer/print-wide.js", '["history", "projects", "meant"]', '["history", "projects", "targets"]'),
    # 「床面已清空」的勾：没取消；取消了、按钮还能按；一打开对话框就取消；盯错了地方
    ("layer/print-wide.js", "  bed.checked = false;\n", ""),
    ("layer/print-wide.js", '  bed.dispatchEvent(new Event("change"));', '  void new Event("change");'),
    ("layer/print-wide.js", 'if (!bed.checked || !$("pd-status").textContent) return;', "if (!bed.checked) return;"),
    ("layer/print-wide.js", '}).observe($("pd-status"), { childList: true });', '}).observe($("pd-start"), { childList: true });'),
    ("layer/loft-pages.js", "...madeFor(f), ", ""),
    ("layer/loft-pages.js", "      targets = to.value || targets;\n", ""),
    ("layer/print_page.py", 'noted("target")', 'noted("project")'),
    # 自己的两个页面
    ("layer/launcher.py", 'if WALL and name == "overview" else ""', 'if WALL else ""'),
    ("layer/launcher.py", 'if WALL and name == "overview" else ""', 'if False else ""'),
    ("layer/launcher.py", 'f"1-{ver}"', 'f"v{ver}"'),
    ("layer/launcher.py", 'name not in ("overview", "control", "people") or ', ""),
    ("layer/launcher.py", '    gone += [c for c in set(', '    [c for c in set('),
    ("layer/pages.html", "/static/loft-shape.js", "/static/loft-shapes.js"),
    ("layer/launcher.py", "    if state.project is not None or state.status_word", "    if state.status_word"),
    ("layer/launcher.py", "            self.loft_step = None\n        note", "            pass\n        note"),
    ("layer/launcher.py", "            st.state = JobState.IDLE\n", "            pass\n"),
    ("layer/launcher.py", "        parse.TEXT_STATE.setdefault(word, JobState.PREPARING)", "        pass"),
    ("layer/launcher.py", "    add_page_files()\n", ""),
    ("layer/launcher.py", "    web.STATIC = target\n", ""),
    ("layer/launcher.py", "GZipMiddleware(plain(**kw), minimum_size=1000)", "plain(**kw)"),
    ("layer/launcher.py", "    fix_camera()\n", "    fix_camera(\n"),  # 有意的：一份编译不过的 launcher.py 也要红
    ("layer/launcher.py", 'runpy.run_module("app", run_name="__main__")', 'raise SystemExit(runpy.run_module("app", run_name="__main__"))'),
    # 「打印」页与收件口
    ("layer/print_page.py", '"`/print/api/", 13)', '"`/print/api/", 12)'),
    ("layer/print_page.py", '    ("manifest.webmanifest", \'"/static/\', \'"/print/static/\', 1),\n', ""),
    ("layer/print_page.py", "        assert text.count(old) == want,", "        assert text.count(old) >= want,"),
    ("layer/print_page.py", '"loft-shape.js", "print-wide.js")', '"loft-shape.js")'),
    ("layer/handover.py", '== "true":', '== "yes":'),
    ("layer/handover.py", "    if printer != MODEL:", "    if not printer:"),
    ("layer/handover.py", "> MAX_BYTES:", "> MAX_BYTES * 2:"),
    ("layer/handover.py", "        shutil.rmtree(job, ignore_errors=True)\n", "        pass\n"),
    ("layer/handover.py", '"state": ""})', '"state": "Operational"})'),
    ("layer/handover.py", "< 900", "< 9000"),
    ("layer/handover.py", "        note.unlink()\n", ""),
    ("layer/handover.py", '"project": came_from,', '"project": None,'),
    ("layer/handover.py", " * 2 + ROOM", " * 2"),
    ("layer/handover.py", "shutil.disk_usage(JOBS.parent)", 'shutil.disk_usage("/")'),
    ("layer/handover.py", '"target": target, "sent_by": by}', '"target": None, "sent_by": by}'),
    ("layer/handover.py", ' if re.fullmatch(r"(?!none$)[a-z0-9]+(-[a-z0-9]+)*", key) else None', ""),
    ("layer/print_page.py", " and not sent(p)", ""),
    ("layer/print_page.py", '["keep_jobs"]:]', '["keep_jobs"] + 1:]'),
    ("layer/print_page.py", 'routes[:0] = [Route', 'routes += [Route'),
    ("layer/print_page.py", r're.fullmatch(r"[\w-]{1,80}", project)', 'project'),
    ("layer/print_page.py", "return {k: v for k, v in have.items() if v}", "return JSONResponse(have)"),
    ("layer/gcode_shape.py", 'WALLS = (b"Outer wall", ', 'WALLS = (b"Inner wall", '),
    ("layer/gcode_shape.py", 'absolute = raw.startswith(b"M82")', "absolute = True"),
    ("layer/gcode_shape.py", 'tool = int(re.match(rb"T(\\d+)", raw).group(1))', "tool = 0"),
    ("layer/gcode_shape.py", "        if at is not None:\n", "        if False:\n"),
    ("layer/gcode_shape.py", "            if away > far:\n", "            if True:\n"),
    ("layer/gcode_shape.py", "        raise ValueError(\"no outer walls in this file\")\n", "        layers = [{\"n\": 1, \"z\": 0, \"loops\": [(0, [(0, 0)])]}]\n"),
    ("layer/handover.py", "    if nozzles != {NOZZLE}:", "    if not nozzles:"),
    ("layer/handover.py", 'value(text, "nonplanar_mode") not in ("", "off") or ', ""),
    ("layer/handover.py", ' or value(text, "zaa_enabled") == "1"', ""),
    ("layer/handover.py", "                    return True\n", "                    pass\n"),
    ("layer/handover.py", " and PRINTS.match(line)", ""),
    ("layer/handover.py", "    if not size.isdigit():", "    if False:"),
    ("layer/handover.py", '"index": i,', '"index": 0,'),
    # 「切片」页
    # 谁在用（farm.py 自己的行为另有 test_farm.py）
    ("layer/launcher.py", "        for layer in LAYERS:\n            layer(app)\n", ""),
    ("layer/launcher.py", "live[pid] = book.started(pid, short(ev.get(\"printer\")))", "live[pid] = book.started(pid)"),
    ("layer/launcher.py", "                live.pop(pid, None)\n", ""),
    ("layer/launcher.py", "book.ended(pid, ev.get(\"job_id\"))", "book.ended(pid)"),
    ("layer/launcher.py", "noqa: BLE001 - 记不上人名不能耽误上游处理这个任务\n            log.exception(\"could not note who started this print\")\n        passed(self, ev)",
     "noqa: BLE001\n            raise\n        passed(self, ev)"),
    ("layer/launcher.py", '{**shown(self, cfg, locs), "by": live.get(cfg.id)}', '{**shown(self, cfg, locs), "by": next(iter(live.values()), None)}'),
    ("layer/launcher.py", "return short(names.get(ref) if ref else next(iter(names.values()), None)) or None", "return short(names.get(ref)) or None"),
    ("layer/launcher.py", "        if time.monotonic() - at > 60 or ref and ref not in have:\n", "        if True:\n"),
    ("layer/launcher.py", " or ref and ref not in have:", ":"),
    ("layer/launcher.py", '"headers": {"x-loft-user": name}}', '"headers": {}}'),
    ("layer/launcher.py", 'return re.sub(r"\\W+", "-", (name or "").lower()).strip("-")', 'return (name or "").lower()'),
    ("layer/print_page.py", 'name = request.headers.get("x-loft-user") or ""', 'name = request.query_params.get("by") or ""'),
    ("layer/print_page.py", '        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", name):\n            return JSONResponse({"error": "no sender"}, 400)\n', ""),
    ("layer/print_page.py", 'return JSONResponse(noted("sent_by"))', 'return JSONResponse(noted("project"))'),
    ("layer/handover.py", "< 300, note.read_text", "< 3000, note.read_text"),
    ("layer/handover.py", "        note.unlink()\n        return name if fresh and NAME.fullmatch(name) else None", "        return name if fresh and NAME.fullmatch(name) else None"),
    ("layer/handover.py", "return name if fresh and NAME.fullmatch(name) else None", "return name if fresh else None"),
    ("layer/handover.py", "    by = await run_in_threadpool(sender)\n", '    by = request.headers.get("x-loft-user") or await run_in_threadpool(sender)\n'),
    ("layer/handover.py", "    by = await run_in_threadpool(sender)\n", '    by = await run_in_threadpool(sender) or request.headers.get("x-loft-user")\n'),
    ("layer/handover.py", "    by = await run_in_threadpool(sender)\n    size = request.headers.get(\"content-length\") or \"\"\n"
     "    if not size.isdigit():  # 不报大小的上传（chunked）没法先挡住\n        return answer(411, \"The upload must state its size.\")\n",
     "    size = request.headers.get(\"content-length\") or \"\"\n"
     "    if not size.isdigit():  # 不报大小的上传（chunked）没法先挡住\n        return answer(411, \"The upload must state its size.\")\n"
     "    by = await run_in_threadpool(sender)\n"),
    # 本机来的请求只认启动钥匙；服务器不信转发头；提醒只发邮件；记账的库打不开也要起得来
    # 门钥匙：空的不建、太短的不认
    # 第 ⑦ 步要真的去读、去写、去探，不是写死一个数
    # 冒名的请求少带一样（自称从外面来的 X-Forwarded-For、管理员的组、读得出来的账号名）
    # 「切片」在 PF_APPS 里的名字和它自己认的前缀不再是同一个（认人那一层靠这一点拦应用名连写两遍的地址）
    # 探针地址与门开着的地址要对得上
    ("layer/launcher.py", "    key = secrets.token_hex(32)\n", '    key = "0" * 64\n'),
    ("layer/launcher.py", "    key = secrets.token_hex(32)\n", "    key = secrets.token_hex(8)\n"),
    ("layer/launcher.py", "    SYSTEM_KEY.unlink(missing_ok=True)\n", ""),
    ("layer/launcher.py", "os.open(SYSTEM_KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)", "os.open(SYSTEM_KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)"),
    ("layer/launcher.py", "    SYSTEM_KEY.unlink(missing_ok=True)\n    with os.fdopen(os.open(SYSTEM_KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), \"w\") as f:\n",
     '    with os.fdopen(os.open(SYSTEM_KEY, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:\n'),
    ("layer/launcher.py", "tell=tell, key=key, door=door,", "tell=tell, door=door,"),
    ("layer/launcher.py", "tell=tell, key=key, door=door,", 'tell=tell, key="", door=door,'),
    ("layer/launcher.py", "tell=tell, key=key, door=door,", "tell=tell, key=key,"),
    ("layer/launcher.py", "tell=tell, key=key, door=door,", "tell=tell, key=key, door=key,"),
    ("layer/launcher.py", 'given, place = os.environ.get("LOFT_GATE_KEY", "").strip(), ', 'given, place = os.environ.get("LOFT_GATE_KEY", ""), '),
    ("layer/launcher.py", "    if len(door) < 32:", "    if len(door) < 31:"),
    ("layer/launcher.py", '        log.error("LOFT_GATE_KEY is missing: the print page will refuse every request from this site")\n        door = ""\n',
     '        log.error("LOFT_GATE_KEY is missing: the print page will refuse every request from this site")\n'),
    ("layer/launcher.py", '        if door:\n            how["headers"] = {**how.get("headers", {}), farm.PASS_HEADER: door}\n', ""),
    ("layer/launcher.py", 'how["headers"] = {**how.get("headers", {}), farm.PASS_HEADER: door}', 'how["headers"] = {farm.PASS_HEADER: door}'),
    ("layer/launcher.py", '        if door:\n            how["headers"]', '        if True:\n            how["headers"]'),
    ("layer/launcher.py", 'return run(*args, **{**more, "proxy_headers": False})', "return run(*args, **more)"),
    ("layer/launcher.py", 'return run(*args, **{**more, "proxy_headers": False})', 'return run(*args, **{"proxy_headers": False, **more})'),
    ("layer/launcher.py", 'return run(*args, **{**more, "proxy_headers": False})', 'return run(**{**more, "proxy_headers": False})'),
    ("layer/launcher.py", "    add_routes()\n    real_peer()\n", "    add_routes()\n"),
    ("layer/launcher.py", "    notify.ALLOWED_SCHEMES = frozenset(SERVICES)\n", ""),
    ("layer/launcher.py", 'SERVICES = {"mailto"', 'SERVICES = {"json": "NotifyJSON", "mailto"'),
    ("layer/launcher.py", "fine = [u for u in urls if await asyncio.to_thread(known, u)]", "fine = list(urls)"),
    # 只看最前面的 scheme。藏在邮件地址后面的 webhook 就是从这里出去的
    ("layer/launcher.py", "fine = [u for u in urls if await asyncio.to_thread(known, u)]", "fine = [u for u in urls if notify.scheme_of(u) in SERVICES]"),
    ("layer/launcher.py", "fine = [u for u in urls if await asyncio.to_thread(known, u)]", "fine = [u for u in urls if one_address(u)]"),
    ("layer/launcher.py", "return sends_to(url) == [SERVICES.get(notify.scheme_of(url.strip()))]", "return SERVICES.get(notify.scheme_of(url.strip())) in sends_to(url)"),
    ("layer/launcher.py", "return sends_to(url) == [SERVICES.get(notify.scheme_of(url.strip()))]", "return set(sends_to(url)) == {SERVICES.get(notify.scheme_of(url.strip()))}"),
    ("layer/launcher.py", "return sends_to(url) == [SERVICES.get(notify.scheme_of(url.strip()))]", "return sends_to(url)[:1] == [SERVICES.get(notify.scheme_of(url.strip()))]"),
    ("layer/launcher.py", '            log.exception("notifications: could not tell where an address would send to")\n            return False\n',
     '            log.exception("notifications: could not tell where an address would send to")\n            return True\n'),
    ("layer/launcher.py", 'return why if why or one_address(url) else "enter one address here, nothing after it"', "return why"),
    ("layer/launcher.py", 'return why if why or one_address(url) else "enter one address here, nothing after it"',
     'return None if one_address(url) else "enter one address here, nothing after it"'),
    ("layer/launcher.py", 'in SERVICES and url.count("://") == 1', 'in SERVICES and url.count("://") >= 1'),
    ("layer/launcher.py", "    url = (url or \"\").strip()\n    return notify.scheme_of(url) in SERVICES", "    return notify.scheme_of(url) in SERVICES"),
    ("layer/launcher.py", "SERVICES.get(notify.scheme_of(url.strip()))", "SERVICES.get(url.partition(':')[0])"),
    ("layer/launcher.py", '"pover": "NotifyPushover"}', '"pover": "NotifyPushover", "gotify": "NotifyGotify"}'),
    ("layer/launcher.py", "    notify.check_url, notify.Notifier.send_now = loft_check_url, loft_send_now\n", "    notify.Notifier.send_now = loft_send_now\n"),
    ("layer/launcher.py", "    notify.check_url, notify.Notifier.send_now = loft_check_url, loft_send_now\n", "    notify.check_url = loft_check_url\n"),
    # 一台打印机同时只办一次开打：没装上、不记得谁占着、排队等、几台共用一把、「开始」发出之前就放开、出了错不放开；只认编号、只认地址
    ("layer/print_page.py", "    one_start(upstream)\n    no_ace(upstream)\n", "    no_ace(upstream)\n"),
    ("layer/print_page.py", "        mine = [k for k in (self, start.ip) if k]\n", "        mine, held = [self, start.ip], {}\n"),
    ("layer/print_page.py", "            if until == math.inf:\n", "            while until == math.inf:\n                guard.release()\n                time.sleep(1)\n                guard.acquire()\n"
                                                                    "                until = max(held.get(k, 0) for k in mine)\n            if until == math.inf:\n"),
    ("layer/print_page.py", "        mine = [k for k in (self, start.ip) if k]\n", '        mine = ["any"]\n'),
    ("layer/print_page.py", "            answer = ask(self, typ, action, data, timeout=ANSWER_S) or {}\n", "            held.clear()\n            answer = ask(self, typ, action, data, timeout=ANSWER_S) or {}\n"),
    ("layer/print_page.py", "keep = HOLD_S if start.sent else 0", "keep = HOLD_S if start.sent else math.inf"),
    ("layer/print_page.py", "        mine = [k for k in (self, start.ip) if k]\n", "        mine = [self]\n"),
    ("layer/print_page.py", "        mine = [k for k in (self, start.ip) if k]\n", "        mine = [start.ip]\n"),
    # 「开始」发出去以后的那 90 秒：开成了的不挡、没等到回话的不挡、压根不看；挡了就再也不放（两种各一次）；太短、太长、环境变量的名字读错；排着队等；被拒一次又从头计时；从进来的那一刻算
    ("layer/print_page.py", "            keep = HOLD_S\n            return answer\n", "            return answer\n"),
    ("layer/print_page.py", "keep = HOLD_S if start.sent else 0", "keep = 0"),
    ("layer/print_page.py", "            if until:\n", "            if False:\n"),
    ("layer/print_page.py", "            keep = HOLD_S\n            return answer\n", "            keep = math.inf\n            return answer\n"),
    ("layer/print_page.py", "keep = HOLD_S if start.sent else 0", "keep = math.inf if start.sent else 0"),
    ("layer/print_page.py", 'HOLD_S = float(os.environ.get("PRINTFARM_START_GAP_S") or 90)', 'HOLD_S = float(os.environ.get("PRINTFARM_START_GAP_S") or 60)'),
    ("layer/print_page.py", 'HOLD_S = float(os.environ.get("PRINTFARM_START_GAP_S") or 90)', 'HOLD_S = float(os.environ.get("PRINTFARM_START_GAP_S") or 900)'),
    ("layer/print_page.py", 'HOLD_S = float(os.environ.get("PRINTFARM_START_GAP_S") or 90)', 'HOLD_S = float(os.environ.get("PRINTFARM_STARTGAP_S") or 90)'),
    ("layer/api_v1.py", 'float(env.get("PRINTFARM_START_GAP_S") or 90)', 'float(env.get("PRINTFARM_START_GAP_S") or 60)'),
    ("layer/print_page.py", "                left = max(1, math.ceil(until - time.monotonic()))\n", "                time.sleep(max(0, until - time.monotonic()))\n                left = 0\n"),
    # 说还要等几秒：不写、不给页面、写成 0
    ("layer/print_page.py", '.replace("{s}", str(left))', ""),
    ("layer/print_page.py", "                no.params = {\"s\": left}\n", ""),
    ("layer/print_page.py", "max(1, math.ceil(until - time.monotonic()))", "int(until - time.monotonic())"),
    # 提前放开：从不、没看见在打也放、不看是哪个文件、不看到没到头、还在忙也放、换了机器也放、只放编号不放地址、等回话时看见的不算、发完就不听了
    ("layer/print_page.py", "                            del held[k]\n            if report:", "                            pass\n            if report:"),
    ("layer/print_page.py", "elif start.ours and self.is_idle() and ended(self) == start.file and", "elif self.is_idle() and ended(self) == start.file and"),
    ("layer/print_page.py", "ended(self) == start.file and", "ended(self) and"),
    ("layer/print_page.py", " and ended(self) == start.file and", " and"),
    ("layer/print_page.py", ' and last.get("state") in OVER else', " else"),
    ("layer/print_page.py", "start.ours and self.is_idle() and ended", "start.ours and ended"),
    ("layer/print_page.py", "            if start.sent and self.ip == start.ip:\n", "            if start.sent:\n"),
    ("layer/print_page.py", "for k in [k for k in mine if held.get(k, math.inf) != math.inf]:", "for k in [k for k in mine[:1] if held.get(k, math.inf) != math.inf]:"),
    ("layer/print_page.py", "(0 if start.over else keep)", "keep"),
    ("layer/print_page.py", "            if not start.sent:  # 发出去了的接着听", "            if True:  # 发出去了的接着听"),
    ("layer/print_page.py", 'getattr(self.on_report, "loft_report", self.on_report)', "self.on_report"),
    ("layer/print_page.py", "            if until:\n", "            if until:\n                held.update(dict.fromkeys(mine, time.monotonic() + HOLD_S))\n"),
    two("layer/print_page.py", ("        start = types.SimpleNamespace(ip=self.ip, ", "        start = types.SimpleNamespace(came=time.monotonic(), ip=self.ip, "),
        ("dict.fromkeys(mine, time.monotonic() + (0 if start.over else keep))", "dict.fromkeys(mine, start.came + (0 if start.over else keep))")),
    # 确定没开的不挡：出了什么错都挡、打印机明确拒绝也挡、没连着也挡；没等到回话的当成没发；发的时候出了别的错当成没发；把更早那一次发出去的算到这一次头上
    ("layer/print_page.py", "keep = HOLD_S if start.sent else 0", "keep = HOLD_S"),
    ("layer/print_page.py", "            start.sent = False\n            no = refuse(", "            no = refuse("),
    ("layer/print_page.py", 'start.sent = e.code != "not_connected"', "start.sent = True"),
    ("layer/print_page.py", 'start.sent = e.code != "not_connected"', "start.sent = False"),
    ("layer/print_page.py", "            start.sent = True  # 从这里起当它发出去了，出了什么错都一样\n            try:\n                return say(self, typ, action, *args, **more)\n",
     "            try:\n                said = say(self, typ, action, *args, **more)\n                start.sent = True\n                return said\n"),
    ("layer/print_page.py", "line=line(self), sent=False, ", 'line=line(self), sent=getattr(getattr(self, "loft_start", None), "sent", False), '),
    # 料盒预订：照上游的老样子（还没轮到就记、被拒了就清）；只有清的那一半照旧、只有记的那一半照旧；90 秒内被拒的也记；自己没开成的不清；不记；传完了才记
    ("layer/print_page.py", "    shelf.reserve, printer.print_file, printer._send_and_wait, printer.send, upstream._printer_error = reserve, print_file, send_and_wait, send, printer_error\n",
     "    printer.print_file, printer._send_and_wait, printer.send, upstream._printer_error = print_file, send_and_wait, send, printer_error\n"),
    ("layer/print_page.py", "        if job is not None:  #", "        if job is None:\n            book(self, shares)\n        if job is not None:  #"),
    ("layer/print_page.py", "            booking.set((self, shares, job))\n", "            booking.set((self, shares, job))\n            book(self, shares, job)\n"),
    ("layer/print_page.py", "            if until:\n", "            if booking.get():\n                book(*booking.get())\n            if until:\n"),
    ("layer/print_page.py", "                if booked:\n                    book(booked[0], {})\n", ""),
    ("layer/print_page.py", "            if booked:\n                book(*booked)\n            try:\n", "            try:\n"),
    ("layer/print_page.py", "            if booked:\n                book(*booked)\n            try:\n                answer = whole(self, *args, **more)\n",
     "            try:\n                answer = whole(self, *args, **more)\n                if booked:\n                    book(*booked)\n"),
    # 传文件的时候打印机忙过：只看最后那一眼、只看记下的、都不看、后来又空了就忘了、没装上；上游自己那一份不叫了、开完不还回去；话说错了一种语言
    ("layer/print_page.py", "        if start.busy or not self.is_idle():\n", "        if not self.is_idle():\n"),
    ("layer/print_page.py", "        if start.busy or not self.is_idle():\n", "        if start.busy:\n"),
    ("layer/print_page.py", "        if start.busy or not self.is_idle():\n", "        if False:\n"),
    ("layer/print_page.py", "            start.busy = start.busy or not self.is_idle()\n", "            start.busy = not self.is_idle()\n"),
    ("layer/print_page.py", "            self.loft_start, self.on_report = start, heard\n", "            self.loft_start = start\n"),
    ("layer/print_page.py", "            if report:\n                report()\n", ""),
    ("layer/print_page.py", "                self.on_report = report\n", "                pass\n"),
    ("layer/print_page.py", "raise refuse(code, WHY[code][0])", "raise refuse(code, WHY[code][1])"),
    # 「开始」临发之前再问一次打印机：不问、不等它答、等得太久、太短、内容一样的新报告不当回答；没答照旧报告发；别的动作也问
    ("layer/print_page.py", '        self.send("info", "query")\n', ""),
    ("layer/print_page.py", "while not answered() and time.monotonic() < until:", "while False:"),
    ("layer/print_page.py", "time.monotonic() + 10\n", "time.monotonic() + 60\n"),
    ("layer/print_page.py", "time.monotonic() + 10\n", "time.monotonic() + 5\n"),
    ("layer/print_page.py", 'self.reports.get("info") is not before', 'self.reports.get("info") != before'),
    ("layer/print_page.py", '        if not answered():\n            stop("silent_before_start")\n', ""),
    ("layer/print_page.py", '        if (typ, action) != ("print", "start"):\n            return ask(', '        if typ != "print":\n            return ask('),
    # 「开始」发出去以后等回话：回到上游的 10 秒（两种写法）、不到 59 秒
    ("layer/print_page.py", "ANSWER_S = 60  #", "ANSWER_S = 10  #"),
    ("layer/print_page.py", "ask(self, typ, action, data, timeout=ANSWER_S)", "ask(self, typ, action, data, **more)"),
    ("layer/print_page.py", "ANSWER_S = 60  #", "ANSWER_S = 45  #"),
    # 没等到：说在忙就算开了；名字是谁的都算；只看名字的结尾；带着目录就认不出来；空闲的也算；先前就写着的也算；换了一台机器的也算；报了我们的文件也不算
    ("layer/print_page.py", "            if not start.ours:\n", "            if not start.busy:\n"),
    ("layer/print_page.py", "start.file and doing(self) == start.file:", "doing(self):"),
    ("layer/print_page.py", "start.file and doing(self) == start.file:", 'start.file and (doing(self) or "").endswith(start.file):'),
    ("layer/print_page.py", 'return name.rpartition("/")[2] if isinstance(name, str) else None', "return name"),
    ("layer/print_page.py", "if not self.is_idle() and start.file and doing", "if start.file and doing"),
    ("layer/print_page.py", 'start.file = data["filename"] if doing(self) != data["filename"] else None', 'start.file = data["filename"]'),
    ("layer/print_page.py", "            if not start.ours:\n", "            if True:\n"),
    # 不知道开没开的，页面上又写回上游那句（两种写法）、写成没开；答成 4xx；当成确定没开，程序那边也跟着说没开
    ("layer/print_page.py", '            if not start.ours:\n                stop("start_unanswered")\n', "            if not start.ours:\n                raise\n"),
    ("layer/print_page.py", '"start_unanswered": ("The start was sent, but the printer did not answer. It may be printing already. Do not press “Start print” again; go and look at the printer first.",',
     '"start_unanswered": ("No reply to print/start within 60 s.",'),
    ("layer/print_page.py", '"start_unanswered": ("The start was sent, but the printer did not answer. ', '"start_unanswered": ("Nothing was started. '),
    ("layer/print_page.py", 'answered_with(e, 502 if e.code == "start_unanswered" else status)', "answered_with(e, status)"),
    ("layer/print_page.py", 'answered_with(e, 502 if e.code == "start_unanswered" else status)', "answered_with(e, 502)"),
    ("layer/api_v1.py", '    "start_rejected": "The printer refused the start.",\n', '    "start_rejected": "The printer refused the start.",\n    "start_unanswered": "The printer did not answer.",\n'),
    # 打印机答「不」：当成答了「好」，由着上游去崩；只看外面那一层的代码；页面上那句要填的代码丢了
    ("layer/print_page.py", "        if code not in (200, None):  # 答的是「不」", "        if False:  # 答的是「不」"),
    ("layer/print_page.py", '        code = answer.get("code") or (answer.get("data") or {}).get("code")\n', '        code = answer.get("code")\n'),
    ("layer/print_page.py", '            no.params = {"code": str(code)}', "            no.params = {}"),
    # AI 检测：照上游的关着；写成别的开法；顺手把别的设置丢了
    ("layer/print_page.py", '"ai_settings": AI}}', '"ai_settings": {"status": 0}}}'),
    ("layer/print_page.py", 'AI = {"status": 3, "type": 2,', 'AI = {"status": 1, "type": 2,'),
    ("layer/print_page.py", '"task_settings": {**args[0]["task_settings"], "ai_settings": AI}}', '"task_settings": {"ai_settings": AI}}'),
    # 传文件的时候换了地址：传完时不看（多问一次新的那台）、问完不看、临发时不看、看和发不在一把锁里
    ("layer/print_page.py", '        same(self)\n        self.send("info", "query")\n', '        self.send("info", "query")\n'),
    ("layer/print_page.py", "        same(self)  # 换地址会把报告清空，所以先看这个\n", ""),
    ("layer/print_page.py", "            same(self)\n            start.sent = True", "            start.sent = True"),
    ("layer/print_page.py", "        with self._lock:  # 上游换地址", "        if True:  # 上游换地址"),
    # 先核、再去拿锁：等锁的那一下换了地址就看不见了
    ("layer/print_page.py", "        with self._lock:  # 上游换地址（set_ip）也要拿这把锁：拿到了再核，从核完到发出去，中间换不了\n            same(self)\n", "        same(self)\n        with self._lock:\n"),
    ("layer/print_page.py", '        if self.ip != self.loft_start.ip:\n            stop("moved_while_sending")\n', ""),
    # 传文件的时候连接断过：不看、只认 client（paho 自己重连的看不出来）、先看连接再看地址（换了地址的说成在忙）
    ("layer/print_page.py", '        if line(self) != self.loft_start.line:\n            stop("busy_while_sending")\n', ""),
    ("layer/print_page.py", "        return wire, wire and wire.socket()\n", "        return wire\n"),
    ("layer/print_page.py", '        if self.ip != self.loft_start.ip:\n            stop("moved_while_sending")\n        if line(self) != self.loft_start.line:\n            stop("busy_while_sending")\n',
     '        if line(self) != self.loft_start.line:\n            stop("busy_while_sending")\n        if self.ip != self.loft_start.ip:\n            stop("moved_while_sending")\n'),
    ("layer/print_page.py", '    assert callable(getattr(Client, "socket", None)), "paho changed: one_start tells a new connection from the old one by its socket"\n', ""),
    # 等回话的时候换了地址：那 90 秒记到新地址上去了，收了「开始」的那个地址一直占着，或者马上就放开
    ("layer/print_page.py", "held.update(dict.fromkeys(mine, time.monotonic() + (0 if start.over else keep)))", "held.update(dict.fromkeys([k for k in (self, self.ip) if k], time.monotonic() + keep))"),
    ("layer/print_page.py", "                held.update(dict.fromkeys(mine, time.monotonic() + (0 if start.over else keep)))\n",
     "                for k in mine:\n                    del held[k]\n                held.update(dict.fromkeys([k for k in (self, self.ip) if k], time.monotonic() + keep))\n"),
    # 上游改了名字、改了那几句原文，照样启动
    ("layer/print_page.py", '    assert not gone, f"upstream changed how it starts a print: {gone}"\n', ""),
    ("layer/print_page.py", " or not all(line in inspect.getsource(getattr(printer, name)) for line in want)]", "]"),
    ("layer/print_page.py", '["self.reports[typ] = d", "self.on_report()"]', '["self.on_report()"]'),
    ("layer/print_page.py", '["self.reports[typ] = d", "self.on_report()"]', '["self.reports[typ] = d"]'),
    ("layer/print_page.py", ' "self.send(typ, action, data)", ".wait(timeout)",', ' ".wait(timeout)",'),
    ("layer/print_page.py", ' "self.send(typ, action, data)", ".wait(timeout)",', ' "self.send(typ, action, data)",'),
    ("layer/print_page.py", '["def _send_and_wait(self, typ, action, data, timeout=10):", ', "["),
    ("layer/print_page.py", """, 'raise PrinterError("no_reply",']""", "]"),
    ("layer/print_page.py", """'self._send_and_wait("print", "start", data, timeout=10)'""", """'self._send_and_wait("print", "start",'"""),
    ("layer/print_page.py", """ '"filename": name,', '"task_settings": {', """, """ '"task_settings": {', """),
    ("layer/print_page.py", """ '"filename": name,', '"task_settings": {', """, """ '"filename": name,', """),
    ("layer/print_page.py", """ '"ai_settings": {"status": 0}}}',""", ""),
    ("layer/print_page.py", """'code = (answer or {}).get("code") or ((answer or {}).get("data") or {}).get("code")', """, ""),
    ("layer/print_page.py", ', "if code not in (200, None):"]', "]"),
    ("layer/print_page.py", 'job.count("return _printer_error(e)")', "1"),
    ("layer/print_page.py", ', "set_ip": ["with self._lock:", "self.ip = ", "old, self._mqtt = self._mqtt, None"]}', "}"),
    ("layer/print_page.py", '"set_ip": ["with self._lock:", "self.ip = ", ', '"set_ip": ["self.ip = ", '),
    ("layer/print_page.py", '"set_ip": ["with self._lock:", "self.ip = ", ', '"set_ip": ["with self._lock:", '),
    ("layer/print_page.py", ', "old, self._mqtt = self._mqtt, None"]', "]"),
    ("layer/print_page.py", '             "connect": ["c = mqtt.Client(", "self._mqtt, self.info, self.access = c, info, access"],\n', ""),
    ("layer/print_page.py", '"connect": ["c = mqtt.Client(", ', '"connect": ['),
    ("layer/print_page.py", '"connect": ["c = mqtt.Client(", "self._mqtt, self.info, self.access = c, info, access"]', '"connect": ["c = mqtt.Client("]'),
    ("layer/print_page.py", 'if "send" not in gone and "_lock" in inspect.getsource(printer.send) else []', "if False else []"),
    ("layer/print_page.py", '    assert isinstance(getattr(upstream, "PRINTERS", None), dict), "upstream changed how it keeps its printers"\n', ""),
    # 文件是给哪台切的，由服务端对名字：对不上也列、同名的随便挑一台、短名算得和 launcher.py 不一样；没开成的那几句少了一种语言
    ("layer/print_page.py", "if name == target]", "if name]"),
    ("layer/print_page.py", "if len(pids) == 1})", "if pids})"),
    ("layer/print_page.py", 'return re.sub(r"\\W+", "-", (name or "").lower()).strip("-")', 'return re.sub(r"\\W+", "-", (name or "").lower())'),
    ("layer/print_page.py", 'return re.sub(r"\\W+", "-", (name or "").lower()).strip("-")', 'return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")'),
    ("layer/print_page.py", "for code, text in WHY.items()), 1) for n, old in enumerate((", "for code, text in WHY.items() if not n), 1) for n, old in enumerate(("),
    # 英文、德文放反了：两张表放反、两句话写反；只读的地址也收 POST
    ("layer/print_page.py", "json.dumps(text[n], ensure_ascii=False)", "json.dumps(text[1 - n], ensure_ascii=False)"),
    ("layer/print_page.py", "EDITS = [  # (文件, 原文, 改成, 处数)\n", "WHY = {code: text[::-1] for code, text in WHY.items()}\nEDITS = [  # (文件, 原文, 改成, 处数)\n"),
    ("layer/print_page.py", 'Route("/api/meant", meant)', 'Route("/api/meant", meant, methods=["GET", "POST"])'),
    ("layer/print_page.py", 'Route("/api/senders", senders)', 'Route("/api/senders", senders, methods=["GET", "POST"])'),
    ("layer/print_page.py", """inspect.getsource(inspect.getmodule(printer)).count('"print", "start"')""", "1"),
    ("layer/print_page.py", 'job.count("printer.print_file,")', "1"),
    ("layer/print_page.py", 'job.partition("printer.print_file,")[0].count("spools.reserve(shares, ")', "1"),
    ("layer/print_page.py", 'job.partition("printer.print_file,")[2].count("spools.reserve({})")', "2"),
    ("layer/print_page.py", 'inspect.getsource(upstream).count(".reserve(")', "3"),
    ("layer/print_page.py", "uvicorn.run(Door(upstream.app, gate_key()), host=", "uvicorn.run(upstream.app, host="),
    ("layer/print_page.py", 'given, place = os.environ.get("LOFT_GATE_KEY", "").strip(), ', 'given, place = os.environ.get("LOFT_GATE_KEY", ""), '),
    ("layer/print_page.py", '        assert len(key) >= 32, "LOFT_GATE_KEY is missing or too short"\n', ""),
    ("layer/print_page.py", "        assert len(key) >= 32,", "        assert len(key) >= 31,"),
    ("layer/print_page.py", "if len(given) == 1 and hmac.compare_digest(given[0], self.key):", "if given and hmac.compare_digest(given[0], self.key):"),
    ("layer/print_page.py", "if len(given) == 1 and hmac.compare_digest(given[0], self.key):", "if len(given) == 1 and self.key.startswith(given[0]):"),
    ("layer/print_page.py", "if len(given) == 1 and hmac.compare_digest(given[0], self.key):", "if len(given) == 1 and given[0].startswith(self.key):"),
    ("layer/print_page.py", "if len(given) == 1 and hmac.compare_digest(given[0], self.key):", "if len(given) == 1:"),
    ("layer/print_page.py", 'elif scope["method"] in ("GET", "HEAD") and scope["path"] in OPEN:', 'elif scope["path"] in OPEN:'),
    ("layer/print_page.py", 'elif scope["method"] in ("GET", "HEAD") and scope["path"] in OPEN:', 'elif scope["method"] in ("GET", "HEAD") and scope["path"].startswith(OPEN):'),
    ("layer/print_page.py", 'elif scope["method"] in ("GET", "HEAD") and scope["path"] in OPEN:', 'elif scope["method"] in ("GET", "HEAD"):'),
    ("layer/print_page.py", 'OPEN = ("/health", "/api/options")', 'OPEN = ("/health", "/api/options", "/api/printers")'),
    ("layer/print_page.py", '            keep = [(k, v) for k, v in scope["headers"] if k.lower() != PASS_HEADER]\n', '            keep = list(scope["headers"])\n'),
    ("layer/print_page.py", 'if k.lower() not in (PASS_HEADER, b"x-loft-user")]', "if k.lower() != PASS_HEADER]"),
    ("layer/print_page.py", 'if k.lower() not in (PASS_HEADER, b"x-loft-user")]', 'if k.lower() != b"x-loft-user"]'),
    ("layer/print_page.py", '            return await send({"type": "websocket.close", "code": 1008})\n', "            return await self.app(scope, receive, send)\n"),
    ("layer/print_page.py", '        if scope["type"] != "http":\n            return await self.app(scope, receive, send)\n', '        if scope["type"] != "http":\n            return None\n'),
    ("layer/print_page.py", 'PASS_HEADER = b"x-loft-gate"', 'PASS_HEADER = b"x-loft-door"'),
    ("layer/farm.py", 'PASS_HEADER = "x-loft-gate"', 'PASS_HEADER = "x-loft-door"'),
    ("layer/launcher.py", '        if not fine:\n            return False, "this site doesn\'t send to an address of this kind"\n', ""),
    ("layer/launcher.py", "return await send_now(self, title, body, fine)", "return await send_now(self, title, body, urls)"),
    ("layer/launcher.py", "    add_photos()\n    known_services()", "    known_services()\n    add_photos()"),
    ("layer/launcher.py", "    except Exception:  # noqa: BLE001 - 记账的库打不开", "    except ZeroDivisionError:  # noqa: BLE001 - 记账的库打不开"),
    ("layer/launcher.py", '        book = farm.open_book(pathlib.Path(tempfile.gettempdir()) / "loft-farm.db")\n', "        raise\n"),
    ("layer/launcher.py", 'book = farm.open_book(pathlib.Path(tempfile.gettempdir()) / "loft-farm.db")', 'book = farm.open_book(data / "loft-farm.db")'),
    ("layer/launcher.py", 'if name else {"method": "DELETE"}))', 'if name else {"method": "POST"}))'),
    ("layer/print_page.py", '            (upstream.JOBS.parent / "next-sender.txt").unlink(missing_ok=True)\n', ""),
    ("layer/print_page.py", '(upstream.JOBS.parent / "next-sender.txt").unlink(missing_ok=True)', '(upstream.JOBS.parent / "next-sender.txt").unlink()'),
    ("layer/print_page.py", 'Route("/api/sender", sender, methods=["POST", "DELETE"])', 'Route("/api/sender", sender, methods=["POST"])'),
    ("layer/handover.py", '"target": target, "sent_by": by}', '"target": target, "sent_by": None}'),
    # 五个页面的样子。先是脚本：没有任务和不知道有没有任务要分开、页签的名字、亮暗、几个开关用的 class
    ("layer/loft-pages.js", ' && st.state !== "unknown" ? t("noTask")', ' ? t("noTask")'),
    ("layer/loft-pages.js", 'online(c.p) && st.state !== "unknown" ? t("noTask") : "—"', 't("noTask")'),
    ("layer/loft-pages.js", '!x || st.state === "unknown" ? "waitHint"', '!x ? "waitHint"'),
    ("layer/loft-pages.js", 'root.classList.toggle("framed", !wall && window.top !== window);', 'root.classList.toggle("framed", !wall);'),
    ("layer/loft-pages.js", 'root.classList.toggle("framed", !wall && window.top !== window);', 'root.classList.toggle("framed", window.top !== window);'),
    ("layer/loft-pages.js", 'root.classList.toggle("in-shell", !wall);', 'root.classList.toggle("in-shell", true);'),
    ("layer/loft-pages.js", 'root.classList.toggle("wall", wall);', ""),
    ("layer/loft-pages.js", 'TONE[state] || "--idle"', '"--idle"'),
    ("layer/loft-pages.js", 'noJob: ["还没有任务", "No job yet"]', 'noJob: ["", "No job yet"]'),
    ("layer/loft-pages.js", 'more: ["还有 {n} 个", "{n} more"]', 'more: ["还有 {m} 个", "{n} more"]'),
    ("layer/loft-pages.js", 'noRecent: ["还没有记录", "Nothing yet"], ', ""),
    ("layer/loft-pages.js", 'recent: ["最近打印记录", "Recent prints"]', 'recent: ["最近结果", "Recent prints"]'),
    ("layer/loft-pages.js", "said, speeds, heaters, fans, own);", 'said, speeds, heaters, fans, own, make("div", "more"));'),
    # 按钮下面那一行：离线、刚连上要说为什么是灰的；两种校准各说各的（任务开头的校准仍可暂停、停止）；没在打印只说能做的三样
    ("layer/loft-pages.js", '!online(c.p) ? "offHint" : ', ""),
    ("layer/loft-pages.js", 'put(said, online(c.p) && x?.blocked || (why && t(why)));', 'put(said, online(c.p) ? x?.blocked || (why && t(why)) : "");'),
    ("layer/loft-pages.js", '"waitHint" : x.calibrating', '"" : x.calibrating'),
    ("layer/loft-pages.js", '(busy ? "calibHint" : "busyHint")', '"busyHint"'),
    ("layer/loft-pages.js", '(busy ? "calibHint" : "busyHint")', '"calibHint"'),
    ("layer/loft-pages.js", 'busy ? "" : "idleHint";', '"";'),
    ("layer/loft-pages.js", 'busy ? "" : "idleHint";', '"idleHint";'),
    # 打开页面时就离线：不摆没有字的按钮、只有名字的一行；掉线之后灯上次的状态还留着
    ("layer/loft-pages.js", "light.hidden = !x && !light.textContent;", "light.hidden = false;"),
    ("layer/loft-pages.js", "light.hidden = !x && !light.textContent;", "light.hidden = !x;"),
    ("layer/loft-pages.js", "speeds.hidden = !speed.size && !Object.keys(x?.speeds || {}).length;", "speeds.hidden = false;"),
    ("layer/loft-pages.js", "speeds.hidden = !speed.size && !Object.keys(x?.speeds || {}).length;", "speeds.hidden = !x;"),
    # 叫法：停止不能问成 Cancel；灯光后面的冒号英文用半角；预计消耗分这一个任务和上一个；中英成对
    ("layer/loft-pages.js", '"Stop \\"{job}\\" on {p}?', '"Cancel \\"{job}\\" on {p}?'),
    ("layer/loft-pages.js", 'stop: ["停止打印", "Stop print"]', 'stop: ["停止打印", "Cancel print"]'),
    ("layer/loft-pages.js", 'lightIs: ["灯光：{state}", "Light: {state}"]', 'lightIs: ["灯光：{state}", "Light：{state}"]'),
    ("layer/loft-pages.js", '[busy ? "used" : "usedLast",', '["used",'),
    ("layer/loft-pages.js", '[busy ? "used" : "usedLast",', '["usedLast",'),
    ("layer/loft-pages.js", 'usedLast: ["上次预计消耗", "Last job (estimate)"]', 'usedLast: ["预计消耗", "Last job (estimate)"]'),
    ("layer/loft-pages.js", 'used: ["预计消耗", "Estimated use"]', 'used: ["预计消耗", "This job uses"]'),
    ("layer/loft-pages.js", 'recent: ["最近打印记录", "Recent prints"]', 'recent: ["最近打印记录", "Recent results"]'),
    ("layer/loft-pages.js", 'total: ["总打印时长", "Total print time"]', 'total: ["总打印时长", "Total"]'),
    ("layer/loft-pages.js", 'left: ["剩余时间", "Time left"]', 'left: ["剩余", "Time left"]'),
    ("layer/loft-pages.js", 'takeLeft: ["请清空打印板", "Clear the print bed"]', 'takeLeft: ["板上有异物，请移走", "Clear the print bed"]'),
    ("layer/loft-zh.js", '"Clear the print bed": "请清空打印板"', '"Clear the print bed": "板上有异物，请移走"'),
    ("layer/print-wide.js", '$("device").before($("h-open"), $("st-open"));\n', ""),
    ("layer/print-wide.js", "links.remove();\n", ""),
    ("layer/print-wide.js", 'classList.toggle("framed", window.top !== window);', 'classList.toggle("framed", true);'),
    ("layer/loft.js", ", #modePick option, #appsHost iframe", ", #appsHost iframe"),
    ("layer/loft.js", ", #modePick option, #appsHost iframe", ", #modePick option"),
    ("layer/loft.js", 'for (const e of [$("#modeSeg"), $("#modePick"), $("#appsHost")])', 'for (const e of [$("#modeSeg"), $("#appsHost")])'),
    ("layer/loft.js", 'for (const e of [$("#modeSeg"), $("#modePick"), $("#appsHost")])', 'for (const e of [$("#modePick"), $("#appsHost")])'),
    ("layer/loft.js", 'for (const e of [$("#modeSeg"), $("#modePick"), $("#appsHost")])', 'for (const e of [$("#modeSeg"), $("#modePick")])'),
    ("layer/loft.js", "{ childList: true, characterData: true, subtree: true }", "{ childList: true, characterData: true }"),
    ("layer/loft.js", "  rename();\n", ""),
    ("layer/loft.js", "e.textContent = name;", "e.title = name;"),
    ("layer/loft.js", "if (name && e.textContent && e.textContent !== name) e.textContent = name;", "if (name && e.textContent) e.textContent = name;"),   # 不比较就写：自己叫醒自己，页面卡死
    ("layer/loft.js", "if (name && e.textContent && e.textContent !== name)", "if (name && e.textContent !== name)"),       # 往装着页的框里也写字
    ("layer/loft.js", "      if (name && e.title && e.title !== name) e.title = name;\n", ""),
    ("layer/loft.js", "if (name && e.title && e.title !== name)", "if (name && e.title !== name)"),
    # 页签的名字跟着浏览器的语言：英文界面里六个都是英文，中文照 PF_APPS 写的；别处来要名字的也一样
    ("layer/loft.js", 'const TABS = zh ? { floor: "设备" } : {', 'const TABS = !zh ? { floor: "设备" } : {'),
    ("layer/loft.js", 'const TABS = zh ? { floor: "设备" } : { overview: "Overview", ', 'const TABS = zh ? { floor: "设备" } : { '),
    ("layer/loft.js", 'const TABS = zh ? { floor: "设备" } : {', "const TABS = {"),
    ("layer/loft.js", 'people: "People" };', 'people: "人员" };'),
    ("layer/loft.js", 'const TABS = zh ? { floor: "设备" }', 'const TABS = zh ? { floor: "Floor" }'),
    ("layer/loft.js", "name: TABS[a.key], full: TABS[a.key]", "name: TABS[a.key]"),
    ("layer/loft.js", "name: TABS[a.key], full: TABS[a.key]", "full: TABS[a.key]"),
    ("layer/print-wide.js", 'const slicerTab = /^zh/i.test(navigator.language) ? "切片" : "Slicer";', 'const slicerTab = "切片";'),
    ("layer/print-wide.js", 'const slicerTab = /^zh/i.test(navigator.language) ? "切片" : "Slicer";', 'const slicerTab = "Slicer";'),
    ("layer/print-wide.js", 'words.say("New file from the {tab} tab.", { tab: slicerTab })', 'words.say("New file from the {tab} tab.", { tab: "切片" })'),
    # 带鱼屏上清单一条一行、时间完整；人名只写名字，整句停上去看；四个大的数中间空得匀
    ("layer/loft-pages.css", '.in-shell [data-page="overview"] .list li { flex-wrap: nowrap; gap: .5rem; }', ""),
    ("layer/loft-pages.css", "@media (min-width: 2400px) and (min-aspect-ratio: 21 / 10) {     /* 带鱼屏右边那一栏够宽", "@media (min-width: 1200px) {     /* 带鱼屏右边那一栏够宽"),
    ("layer/loft-pages.css", '.in-shell [data-page="overview"] .list li > :is(b, .open) { flex: 1 1 0; min-width: 4rem; }', '.in-shell [data-page="overview"] .list li > :is(b, .open) { flex: 1 0 26rem; }'),
    ("layer/loft-pages.css", '.list li:has(> .dot) > span { white-space: nowrap; }', '.list li:has(> .dot) > span { flex: 0 1 auto; }'),
    ("layer/loft-pages.css", '.list li:has(> .dot) > span { white-space: nowrap; }', '.list li:has(> .dot) > span { flex: 0 1 3rem; white-space: nowrap; overflow: hidden; }'),
    ("layer/loft-pages.js", "({ who: owners[h.id] })", 't("startedBy", { who: owners[h.id] })'),
    ("layer/loft-pages.js", 'hint: [...named("sentBy", senders?.[f.job]), t("inSlicer")].join("\\n")', 'hint: t("inSlicer")'),
    ("layer/loft-pages.js", '...named("sentBy", senders?.[f.job]).map((who) => ({ who }))', '...named("sentBy", senders?.[f.job])'),
    ("layer/loft-pages.js", 'hint: [...named("startedBy", owners?.[h.id]), t("seePhoto")].join("\\n")', 'hint: t("seePhoto")'),
    ("layer/loft-pages.css", "minmax(min-content, 1.12fr) minmax(min-content, 1.36fr) minmax(min-content, 1.12fr) minmax(min-content, 1fr)", "minmax(0, 1.12fr) minmax(0, 1.36fr) minmax(0, 1.12fr) minmax(0, 1fr)"),
    ("layer/loft-pages.css", "minmax(min-content, 1.12fr) minmax(min-content, 1.36fr) minmax(min-content, 1.12fr) minmax(min-content, 1fr)", "repeat(2, minmax(min-content, 1.1fr)) repeat(2, minmax(min-content, .9fr))"),
    ("layer/loft-pages.css", "minmax(min-content, 1.28fr) minmax(min-content, 1.12fr) minmax(min-content, 1.28fr) minmax(min-content, 1fr)", "repeat(2, minmax(min-content, 1.1fr)) repeat(2, minmax(min-content, .9fr))"),
    ("layer/loft.js", "const look = getComputedStyle(document.documentElement).colorScheme;", 'const look = "light";'),
    # 总览上的人名与「人员」页：墙上一个人名也不许有；「只看我的」筛得对、说得准；只给管理员的不给别人；链接、文字、叫法；手机上的表
    ("layer/loft-pages.js", "(wall ? null : who)", "who"),
    ("layer/loft-pages.js", "(shown(who) ? [t(key, { who })] : [])", "(who ? [t(key, { who })] : [])"),
    ("layer/loft-pages.js", "busy && shown(p.by) ?", "busy && p.by ?"),
    ("layer/loft-pages.js", "busy && shown(p.by) ?", "shown(p.by) ?"),
    # 人名不只会从清单和参数里漏出去：暂停、离线、故障几种警报，摄像头画面上叠的字，也都不许有
    ("layer/loft-pages.js", 'alarm("paused", "aPaused", p)', 'alarm("paused", "aPaused", { ...p, name: `${p.name} ${p.by}` })'),
    ("layer/loft-pages.js", 'alarm("failed", "aOffline", p, {', 'alarm("failed", "aOffline", { ...p, name: `${p.name} ${p.by}` }, {'),
    ("layer/loft-pages.js", 'alarm("failed", "aState", p)', 'alarm("failed", "aState", { ...p, name: `${p.name} ${p.by}` })'),
    ("layer/loft-pages.js", 'alarm("paused", "aCamera", p)', 'alarm("paused", "aCamera", { ...p, name: `${p.name} ${p.by}` })'),
    ("layer/loft-pages.js", "({ name: cards.get(p.id)?.p.name || p.name })", "({ name: `${p.name} ${p.by}` })"),
    ("layer/loft-pages.js", "({ name: cards.get(p.id)?.p.name || p.name })", "({ name: p.name, lines: [`${p.by}`] })"),
    ("layer/loft-pages.js", "if (!wall) top.tool(only);", "top.tool(only);"),
    ("layer/loft-pages.js", '...(wall ? [] : ["/api/loft/me"', '...(false ? [] : ["/api/loft/me"'),
    ("layer/loft-pages.js", "!mine || who === me.name", "!mine || who !== me.name"),
    ("layer/loft-pages.js", "!mine || who === me.name", "!mine || !!who"),
    ("layer/loft-pages.js", " && ours(senders?.[f.job])", ""),
    ("layer/loft-pages.js", " && ours(owners?.[h.id])).slice(0, 20)", ").slice(0, 20).filter((h) => ours(owners?.[h.id]))"),
    ("layer/loft-pages.js", 'named("sentBy", ', 'named("startedBy", '),
    ("layer/loft-pages.js", '...named("startedBy", owners?.[h.id]), ', ""),
    ("layer/loft-pages.js", '"noQueue", "noQueueMine")', '"noQueue", "noQueue")'),
    ("layer/loft-pages.js", '"noRecent", "noRecentMine")', '"noRecent", "noRecent")'),
    ("layer/loft-pages.js", "only.hidden = !me || !owners || !senders || !files || !history;", "only.hidden = !owners || !senders || !files || !history;"),
    ("layer/loft-pages.js", "only.hidden = !me || !owners || !senders || !files || !history;", "only.hidden = !me || !senders || !files || !history;"),
    ("layer/loft-pages.js", "only.hidden = !me || !owners || !senders || !files || !history;", "only.hidden = !me || !owners || !files || !history;"),
    ("layer/loft-pages.js", "only.hidden = !me || !owners || !senders || !files || !history;", "only.hidden = !me || !owners || !senders || !history;"),
    ("layer/loft-pages.js", "only.hidden = !me || !owners || !senders || !files || !history;", "only.hidden = !me || !owners || !senders || !files;"),
    # 清单没读到，不能说成没有，也不能一直说正在读取
    ("layer/loft-pages.js", 't(list ? (mine ? own : word) : rest ? "listLost" : "loading")', "t(mine ? own : word)"),
    ("layer/loft-pages.js", 't(list ? (mine ? own : word) : rest ? "listLost" : "loading")', 't(list ? (mine ? own : word) : "loading")'),
    ("layer/loft-pages.js", 't(list ? (mine ? own : word) : rest ? "listLost" : "loading")', 't(list ? (mine ? own : word) : "listLost")'),
    ("layer/loft-pages.js", 'rest ? "listLost" : "loading"', 'rest ? "notRead" : "loading"'),
    ("layer/loft-pages.js", 'listLost: ["没读到，会自动再试", ', 'listLost: ["没读到", '),
    ("layer/loft-pages.js", "every(30000, async () => { if (first) await slow(); });", ""),        # 说了会再试，却不再试
    # 打印机的短名，两边算得不一样，筛这台就什么也筛不出来
    ("layer/loft-pages.js", 'replace(/[^\\p{L}\\p{N}_]+/gu, "-").replace(/^-|-$/g, "")', 'replace(/\\W+/g, "-")'),
    ("layer/loft-pages.js", 'replace(/[^\\p{L}\\p{N}_]+/gu, "-").replace(/^-|-$/g, "")', 'replace(/\\W+/g, "-").replace(/^-|-$/g, "")'),
    ("layer/loft-pages.js", 'replace(/[^\\p{L}\\p{N}_]+/gu, "-").replace(/^-|-$/g, "")', 'replace(/[^\\p{L}\\p{N}_]+/gu, "-")'),
    ("layer/loft-pages.js", 'replace(/[^\\p{L}\\p{N}_]+/gu, "-")', 'replace(/[^\\p{L}\\p{N}]+/gu, "-")'),
    ("layer/loft-pages.js", "if (slug(x.name)) where.known.set(", "where.known.set("),
    ("layer/loft-pages.js", "slug(p.name) === targets[f.job]", 'p.name.toLowerCase().replace(/\\W+/g, "-") === targets[f.job]'),
    ("layer/launcher.py", 're.sub(r"\\W+", "-", (name or "").lower()).strip("-")', 're.sub(r"\\W+", "_", (name or "").lower()).strip("_")'),
    ("layer/launcher.py", 're.sub(r"\\W+", "-", (name or "").lower()).strip("-")', 're.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")'),
    ("layer/loft-pages.js", 'only.setAttribute("aria-pressed", String(mine)); draw();', "draw();"),
    ("layer/loft-pages.js", '[mine && t("mineOnly"), waiting', "[waiting"),
    ("layer/loft-pages.js", "{ overview, control, people }", "{ overview, control }"),
    ("layer/loft-pages.js", "      seen.e.hidden = acts.e.hidden = locked;\n", ""),
    ("layer/loft-pages.js", 'locked ? t("recordWhat").split("\\n").map(p) : ', ""),
    ("layer/loft-pages.js", 't("recordWhat").split("\\n").map(p)', '[p(t("recordWhat"))]'),
    ("layer/loft-pages.js", "以及你所在的用户组。\\n在网页上，", "以及你所在的用户组。在网页上，"),
    ("layer/loft-pages.js", "are recorded too.\\nOn this website,", "are recorded too. On this website,"),
    ("layer/loft-pages.js", '      put(gate.e.firstChild, t(locked ? "recordCard" : "gateCard"));', "      "),
    ("layer/loft-pages.js", "r.reason?.status === 403", "false"),
    ("layer/loft-pages.js", "r.reason?.status === 403", "r.reason?.status >= 400"),
    ("layer/loft-pages.js", "        have.seen = have.acts = undefined;\n", ""),
    ("layer/loft-pages.js", "        who.known = new Map([...who.known].slice(0, 1));\n", ""),
    ("layer/loft-pages.js", '/^https?:\\/\\//i.test(all.gate.manage || "")', "all.gate.manage"),
    ("layer/loft-pages.js", '/^https?:\\/\\//i.test(all.gate.manage || "")', '/https?:/i.test(all.gate.manage || "")'),
    ("layer/loft-pages.js", 'href: all.gate.manage, target: "_blank", rel: "noopener"', 'href: all.gate.manage, rel: "noopener"'),
    ("layer/loft-pages.js", 'href: all.gate.manage, target: "_blank", rel: "noopener"', 'href: all.gate.manage, target: "_blank"'),
    ("layer/loft-pages.js", "href: all.gate.manage,", 'href: "https://elsewhere.test/",'),
    ("layer/loft-pages.js", 'make("b", "", x.name)', 'Object.assign(make("b", "", x.name), { innerHTML: x.name })'),
    ("layer/loft-pages.js", 'make("b", "", x.name)', '(((e) => (e.setHTMLUnsafe?.(x.name), e))(make("b", "", x.name)))'),
    ("layer/loft-pages.js", 'make("b", "", x.name)', '(x.frame ? Object.assign(make("iframe"), { srcdoc: x.name }) : make("b", "", x.name))'),
    ("layer/loft-pages.js", 't(it === null ? "notRead" : "loading")', 't("loading")'),
    ("layer/loft-pages.js", 't(it === null ? "notRead" : "loading")', 't("notRead")'),
    ("layer/loft-pages.js", 't(it === null ? "notRead" : "loading")', 't(it === null ? "loadFail" : "loading")'),        # 那一整句又每块各写一遍
    ("layer/loft-pages.js", 'top.say(lost ? t(got.some((r) => r.reason?.why === "nameless") ? "nameless" : "loadFail") : ', "top.say("),
    ("layer/loft-pages.js", 'got.some((r) => r.reason?.why === "nameless") ? "nameless" : "loadFail"', '"loadFail"'),
    ("layer/loft-pages.js", 'e.action === "other-site" ? failed("blocked") : ', ""),
    ("layer/farm.py", 'return came not in ("same-origin", "none")', 'return came != "same-origin"'),
    ("layer/farm.py", ".netloc.lower() !=", ".netloc !="),
    ("layer/loft-pages.js", "[have.me, have.seen, have.acts].includes(null)", "[have.seen, have.acts].includes(null)"),
    ("layer/loft-pages.js", "[have.me, have.seen, have.acts].includes(null)", "[have.me, have.seen].includes(null)"),
    ("layer/loft-pages.js", "lost || got.slice(0, 3)", "got.slice(0, 3)"),
    ("layer/loft-pages.js", "[me, me === null]", "[me]"),
    ("layer/loft-pages.js", "[list, list === null, ", "[list, "),
    ("layer/loft-pages.js", "      if (my !== turn) return; ", "      "),
    ("layer/loft-pages.js", '["by", who.box.value], ', ""),
    ("layer/loft-pages.js", ', ["printer", where.box.value]]', "]"),
    ("layer/loft-pages.js", 't(who.box.value || where.box.value ? "noMatch" : "noActs")', 't("noActs")'),
    ("layer/loft-pages.js", "        if (!who.known.has(e.by)) who.known.set(e.by, nameOf(e.by));\n", ""),
    ("layer/loft-pages.js", "who.known.set(e.by, nameOf(e.by))", "who.known.set(e.by, e.by)"),
    ("layer/loft-pages.js", '(by === "system" ? t("bySite") : by)', "by"),
    ("layer/loft-pages.js", "        if (e.printer && !where.known.has(e.printer)) where.known.set(e.printer, e.printer);\n", ""),
    ("layer/loft-pages.js", "...(list.length < MOST ? [] : [small(", "...([small("),
    ("layer/loft-pages.js", 'e.ok ? t("accepted") : e.action', "true ? t(\"accepted\") : e.action"),
    ("layer/loft-pages.js", 'e.action === "sign-in" ? "—" : ', ""),
    ("layer/loft-pages.js", "{ title: t(`${why}Tip`) }", "{}"),
    ("layer/loft-pages.js", "got.slice(1, 3).some(no)", "got.slice(1, 3).every(no)"),        # 只有一个地址不给看时，另一个答了的那份就露出来了
    ("layer/loft-pages.js", "got.slice(1, 3).some(no)", "got.slice(1, 2).some(no)"),
    ("layer/loft-pages.js", "got.slice(1, 3).some(no)", "got.slice(2, 3).some(no)"),
    # 「没有执行」只给证得出没办的：程序发的、又没注着不知道。网页上点的、注着不知道的，都不能这么写；证得出的也不能写成不确定；悬停提示跟着走
    ("layer/loft-pages.js", ': e.ok ? t("accepted") :', ': e.ok && e.via !== "api" ? t("accepted") :'),
    ("layer/loft-pages.js", 'e.via === "api" ? failed("notDone")', 'e.via === "api" || e.detail ? failed("notDone")'),
    ("layer/loft-pages.js", 'e.via === "api" ? failed("notDone")', 'e.via ? failed("notDone")'),
    ("layer/loft-pages.js", 'e.via === "api" ? failed("notDone")', 'e.via === "web" ? failed("notDone")'),
    ("layer/loft-pages.js", 'e.via === "api" ? failed("notDone")', 'false ? failed("notDone")'),
    ("layer/loft-pages.js", 'failed("unsureDone", "byHand")', 'failed("unsureDone")'),
    ("layer/loft-pages.js", 'failed("unsureDone", "byHand")', 'failed("notDone", "byHand")'),
    ("layer/loft-pages.js", 'notDoneTip: ["被拒绝了，或者没有发出去。", "It was refused, or never sent."]', 'notDoneTip: ["可能被拒绝了，也可能没等到答复。", "It may have been refused, or no answer came back."]'),
    # 程序发的指令不知道办没办成：后端注的那句英文不写出来，也不能说成「被拒绝」；两边认的是同一句
    ("layer/loft-pages.js", '(e.detail || "").replace(UNSURE, "")', '(e.detail || "")'),
    ("layer/loft-pages.js", "/(^|; )outcome unknown$/", "/^outcome unknown$/"),
    ("layer/loft-pages.js", "/(^|; )outcome unknown$/", "/; outcome unknown$/"),
    ("layer/loft-pages.js", 'UNSURE.test(e.detail || "") ? failed("unsureDone") : ', ""),
    ("layer/loft-pages.js", 'unsureDone: ["不确定有没有办成", "Not known if it was done"]', 'unsureDone: ["没有执行", "Not done"]'),
    ("layer/api_v1.py", 'UNSURE = "outcome unknown"', 'UNSURE = "outcome not known"'),
    ("layer/loft-pages.js", 'e.via === "api" && t("byProgram"), ', ""),
    ("layer/loft-pages.js", 'id.split("\\\\").pop()', "id"),
    # 改掉的旧话，原样放回去都要红。头几条最要紧：说「看看不记」；把没办成说得像是这个人的错（还加粗）；
    # 对不是管理员的人说活动只给管理员看，却不说记了他什么
    ("layer/loft-pages.js", LISTED[0], "开打、停止、改设置这类操作和进站都会记下来；只是看看，或者「切片」页自己存盘，不记。"),
    ("layer/loft-pages.js", LISTED[1].replace('"', '\\"'), "Actions such as starting or stopping a print or changing a setting are recorded, and so are visits. Just looking isn't, nor is the slicer saving by itself."),
    ("layer/loft-pages.js", 'notDone: ["没有执行", "Not done"]', 'notDone: ["没办成，或不确定", "Not done, or not certain"]'),
    ("layer/loft-pages.js", 'Object.assign(make("span", "", t(how))', 'Object.assign(make("b", "", t(how))'),
    ("layer/loft-pages.js", 'recordCard: ["本站会记下什么", "What this site records"]', 'recordCard: ["谁能进本站", "Who can enter this site"]'),
    ("layer/loft-pages.js", RECORD[0].replace("\n", "\\n"), "谁能进本站、来过的人和活动记录，只给管理员看。"),
    ("layer/loft-pages.js", RECORD[1].replace("\n", "\\n"), "Who can enter, who has been here and the activity record are shown to administrators only."),
    ("layer/loft-pages.js", 'startedBy: ["由 {who} 开始", ', 'startedBy: ["{who} 开打", '),
    # 改掉的旧话。头两条：来访、涉及的东西和用户组不说；自动程序读得到什么、是谁接的不说
    ("layer/loft-pages.js", "来访和最近打开本站的时间也会记。一起记下的还有涉及的文件、打印机和设置，以及你所在的用户组。\\n", "你最近打开本站的时间也会记。\\n"),
    ("layer/loft-pages.js", "automated programs set up by the people who run this site can also read visits and actions.", "automated programs connected to this site can also read who did what."),
    ("layer/loft-pages.js", 'colGroups: ["管理员用户组", "Administrator groups"]', 'colGroups: ["用户组", "Groups"]'),
    ("layer/loft-pages.js", '"\\"Administrator\\" and \\"Administrator groups\\" are', '"Administrator and Groups are'),
    ("layer/loft-pages.js", 'colPrints: ["从本站开始的打印", "Prints started here"]', 'colPrints: ["打印", "Prints"]'),
    # 改掉的旧话：两种没成的读起来是一回事；「已受理」读起来像打印机已经做了
    ("layer/loft-pages.js", 'notDone: ["没有执行", "Not done"]', 'notDone: ["未确认办成", "Not confirmed"]'),
    ("layer/loft-pages.js", '"Not known if it was done"', '"Not sure it was done"'),
    ("layer/loft-pages.js", "「已受理」只表示网站收下了，不等于打印机已经办成。", ""),
    ("layer/loft-pages.js", ' \\"Accepted\\" only means the website took the request, not that the printer did it.', ""),
    ("layer/loft-pages.js", 'bySite: ["本站（自动）", "This site (automatic)"]', 'bySite: ["网站自动执行", "Done automatically by the site"]'),
    # 叫法：英文那一栏里混进中文；开和关说反
    ("layer/loft-pages.js", '"Light on"]', '"开灯"]'),
    ("layer/loft-pages.js", 'connecting: ["正在连摄像头…", "Connecting to the camera…"]', 'connecting: ["正在连摄像头…", "正在连摄像头…"]'),        # 没有哪条检查写着这一句的英文，只有「英文里不许有中文」抓得到
    ("layer/loft-pages.js", '"print.pause": ["暂停", "Pause"], "print.resume": ["继续", "Resume"]', '"print.pause": ["暂停", "Resume"], "print.resume": ["继续", "Pause"]'),
    ("layer/loft-pages.js", '"light.set on": ["开灯", "Light on"], "light.set off": ["关灯", "Light off"]', '"light.set on": ["关灯", "Light off"], "light.set off": ["开灯", "Light on"]'),
    ("layer/loft-pages.js", '"Light on"], "light.set off": ["关灯", "Light off"]', '"Light off"], "light.set off": ["关灯", "Light on"]'),
    ("layer/loft-pages.js", '...(me.admin ? [make("span", "pill", t("isAdmin"))] : [])', 'make("span", "pill", me.admin ? t("isAdmin") : "Not an administrator")'),
    ("layer/loft-pages.js", 't(area || "otherSettings")', '(area ? t(area) : `internal address ${e.detail}`)'),
    ("layer/loft-pages.js", 'WORDS[both] || !known ? "" : path', 'WORDS[both] ? "" : path'),
    ("layer/loft-pages.js", 'WORDS[e.action] && e.action !== "other"', "WORDS[e.action]"),
    # 登录系统里的组名同一个只写一次；别人的组只列决定谁是管理员的；人员表里不写操作了多少次；要解释的栏悬停时说
    ("layer/loft-pages.js", "x.groups.filter((g) => all.gate.groups.includes(g))", "x.groups"),
    ("layer/loft-pages.js", '[...new Set(ids.map((id) => id.split("\\\\").pop()))]', 'ids.map((id) => id.split("\\\\").pop())'),
    ("layer/loft-pages.js", "at(x.last_seen), x.prints]", "at(x.last_seen), x.actions]"),
    ("layer/loft-pages.js", "if (WORDS[`${h}Tip`]) e.title = t(`${h}Tip`); ", ""),
    ("layer/loft-pages.js", "every(20000, load)", "every(60000, load)"),
    ("layer/loft-pages.js", "every((r) => r.value || no(r))", "every(() => true)"),
    ("layer/loft-pages.js", "every((r) => r.value || no(r))", "every((r) => r.value)"),
    ("layer/loft-pages.js", '"file.delete": ["删除文件", "Delete a file"],', ""),
    ("layer/loft-pages.js", 'sentBy: ["{who} 送来", "Sent by {who}"]', 'sentBy: ["{who} 送来", "Sent by {name}"]'),
    ("layer/farm.py", '"spool.change", "print"', '"spool.edit", "print"'),
    ("layer/launcher.py", 'name not in ("overview", "control", "people") or ', 'name not in ("overview", "control") or '),
    ("layer/launcher.py", 'if WALL and name == "overview" else ""', 'if WALL and name != "control" else ""'),
    ("layer/loft-pages.css", "@media (pointer: coarse) { select { min-height: 44px; }", "@media (pointer: coarse) { select { min-height: 40px; }"),
    ("layer/loft-pages.css", "select { min-width: 0; min-height: var(--ctl-h);", "select { min-width: 0; min-height: 44px;"),
    ("layer/loft-pages.css", "select { min-width: 0; min-height", "select { min-height"),
    ("layer/loft-pages.css", ".row > .row { min-width: 0; max-width: 100%; }", ""),
    ("layer/loft-pages.css", ".row > .row { min-width: 0; max-width: 100%; }", ".row > .row { max-width: 100%; }"),
    # 手机上的表头：收起来要用看不见的一个点，不能用 display: none（读屏软件也读不到了）；少一样就占掉一行，或者把页面撑宽
    ("layer/loft-pages.css", "  thead { position: absolute; width: 1px;", "  thead { width: 1px;"),
    ("layer/loft-pages.css", "clip-path: inset(50%); white-space: nowrap; }", "white-space: nowrap; }"),
    ("layer/loft-pages.css", "clip-path: inset(50%); white-space: nowrap; }", "clip-path: inset(50%); }"),
    ("layer/loft-pages.css", "  thead { position: absolute;", "  thead { display: none; position: absolute;"),
    ("layer/loft-pages.css", "  thead { position: absolute;", "  .framed thead { position: absolute;"),      # G：单独打开时表头挤成一团
    ("layer/loft-pages.css", "td::before { content: attr(data-label);", 'td::before { content: "";'),
    ("layer/loft-pages.css", ".me b, td, .did span, code { overflow-wrap: anywhere; }", ".me b, td, code { overflow-wrap: anywhere; }"),
    ("layer/loft-pages.css", ".me b, td, .did span, code { overflow-wrap: anywhere; }", ".me b, td b, .did span, code { overflow-wrap: anywhere; }"),
    ("layer/loft-pages.css", "td:last-child { overflow-wrap: normal; }", ""),
    ("layer/loft-pages.css", "grid-template-columns: 8.2rem minmax(0, 1fr);", "grid-template-columns: 8.2rem max-content;"),
    ("layer/loft-pages.css", '[data-page="people"] .printers { grid-template-columns: minmax(0, 1fr); }', '[data-page="people"] .printers { grid-template-columns: max-content; }'),
    ("layer/loft-pages.css", '[data-page="people"] .printers { grid-template-columns: minmax(0, 1fr); }', ""),
    ("layer/loft-pages.css", ".body { display: grid; grid-template-columns: minmax(0, 1fr);", ".body { display: grid;"),
    ("layer/loft-pages.css", "table { width: 100%;", "table { width: 1400px;"),
    ("layer/loft-pages.css", ".in-shell .list li > :is(b, .open) { flex-basis: 9rem; }", ".list li > :is(b, .open) { flex: 1 0 40rem; }"),
    ("layer/loft-pages.css", ".in-shell .list li > :is(b, .open) { flex-basis: 9rem; }", ".list li > :is(b, .open) { flex-basis: 9rem; }"),
    ("layer/loft-pages.css", ".in-shell .list li > span { max-width: 100%;", ".list li > span { max-width: 100%;"),
    ("layer/loft-pages.css", ".in-shell .list li { flex-wrap: wrap;", ".list li { flex-wrap: wrap;"),
    # 样式：页签不能用样式改名；「打印」页顶上那一行、还不能点的按钮、用鼠标时的大小
    ("layer/loft.css", '#modeSeg [data-mode="floor"] { order: 0; }', '#modeSeg [data-mode="floor"] { order: 0; }\n#modeSeg [data-mode="floor"]::after { content: "设备"; }'),
    ("layer/loft.css", '#modeSeg [data-mode="floor"] { order: 0; }', '#modeSeg [data-mode="floor"] { order: 0; font-size: 0; }\n#modeSeg [data-mode="floor"] { order: 0; }'),
    ("layer/print-wide.css", "header { align-items: center; gap: 8px;", "header { position: sticky; top: 0; align-items: center; gap: 8px;"),
    ("layer/print-wide.css", "@media (min-width: 900px) {                          /* 宽屏才钉在顶上", "@media (min-width: 600px) {                          /* 宽屏才钉在顶上"),
    ("layer/print-wide.css", "  header { flex-wrap: wrap; }\n", ""),
    ("layer/print-wide.css", "header .history-btn { white-space: nowrap; }", "header .history-btn { white-space: normal; }"),
    ("layer/print-wide.css", "@media (max-width: 559px) { header #h-count { display: none; } }", ""),
    ("layer/print-wide.css", "body:has(#page-start[hidden]) header .history-btn { display: none; }", "body:has(#page-start[hidden]) header .history-btn { }"),
    ("layer/print-wide.css", ".primary:disabled { opacity: 1;", ".primary:disabled { opacity: .5;"),
    ("layer/print-wide.css", "background: var(--border); color: var(--muted); }", "background: var(--border); color: var(--field-border); }"),
    ("layer/print-wide.css", "  :root:root :is(#settings input:not([type=checkbox]), #settings select, #pd-printer-row select) { min-height: 36px; padding-block: 0; }\n", ""),
    ("layer/print-wide.css", "  :root:root #settings .check-row { min-height: 36px; }", "  #settings .check-row { min-height: 36px; }"),
    ("layer/print-wide.css", ".mc-name, .check-row) { min-height: 36px; }", ".mc-name, .check-row) { min-height: 44px; }"),
    ("layer/print-wide.css", "scroll-padding-top: 84px", "scroll-padding-top: 0"),
    # 样式：总览、挂墙屏、「控制」页宽屏
    ("layer/loft-pages.css", "(min-height: 700px)", "(min-height: 620px)"),
    ("layer/loft-pages.css", '[data-page="overview"] { height: 100dvh; overflow: hidden; }', '[data-page="overview"] { }'),
    ("layer/loft-pages.css", "repeat(8, min-content) 1fr /", "repeat(7, min-content) 1fr /"),
    ("layer/loft-pages.css", "grid-area: 1 / 1 / -1;", "grid-area: 1 / 1 / span 7;"),
    ("layer/loft-pages.css", "color: var(--surface); font-size: 1rem; font-weight: 700;", "color: var(--surface); font-size: .93rem; font-weight: 700;"),
    ("layer/loft-pages.css", ".wall .printer > .head { min-height: 0; }", ".wall .printer > .head { }"),
    # 样式：任务一栏的列宽不能跟着任务名走；手指点的按钮不低于 44px、用鼠标的不变；焦点框不能去掉
    ("layer/loft-pages.css", ".task { display: grid; grid-template-columns: minmax(0, 1fr); gap: .6rem;", ".task { display: grid; gap: .6rem;"),
    ("layer/loft-pages.css", ".task { display: grid; grid-template-columns: minmax(0, 1fr); gap: .6rem;", ".task { display: grid; grid-template-columns: max-content; gap: .6rem;"),
    ("layer/loft-pages.css", '@media (pointer: coarse) { button, input[type="number"] { min-height: 44px; } }', ""),
    ("layer/loft-pages.css", 'button, input[type="number"] { min-height: 44px; }', 'button, input[type="number"] { min-height: 40px; }'),
    ("layer/loft-pages.css", '@media (pointer: coarse) { button, input[type="number"] {', "@media (pointer: coarse) { button {"),
    ("layer/loft-pages.css", '@media (pointer: coarse) { button, input[type="number"] {', '@media (pointer: coarse) { input[type="number"] {'),
    ("layer/loft-pages.css", 'input[type="number"] { width: 6rem; min-height: var(--ctl-h);', 'input[type="number"] { width: 6rem; min-height: 44px;'),
    ("layer/loft-pages.css", "button.danger { color: var(--fail); }", 'button.danger { color: var(--fail); }\n:root:root:root[data-look="b"] button:focus-visible { outline: none; }'),
    # 样式：「切片」页。亮暗跟着本站走，上游只认它自己那一份的几处要压过去；选中的、键盘走到的要看得出来
    ("layer/loft-slicer.css", "  color-scheme: light;\n", ""),
    ("layer/loft-slicer.css", ':root:root:root.orca-parity[data-loft-theme="light"] {', ':root:root:root.orca-parity[data-theme="light"] {'),
    ("layer/loft-slicer.css", " --icon-filter: grayscale(1) brightness(1.15);", ""),
    ("layer/loft-slicer.css", "--r-1: 6px;", "--section-radius: 8px; --r-1: 6px;"),
    ("layer/loft-slicer.css", ".orca-parity :is(.dropdown, .side-btn,", ".orca-parity :is(.chip, .dropdown, .side-btn,"),
    ("layer/loft-slicer.css", "--loft-gc-param: #1D6FA5;", "--loft-gc-param: #8FC6F0;"),
    ("layer/loft-slicer.css", ":root:root:root.orca-parity :is(.gcode-bench, .gcode-group) {", ".orca-parity :is(.gcode-bench, .gcode-group) {"),
    ("layer/loft-slicer.css", ":is(.gcode-bench, .gcode-group) {", ".gcode-bench {"),
    ("layer/loft-slicer.css", ":root:root:root.orca-parity .axis.z { color: var(--loft-axis-z); }", ":root.orca-parity .axis.z { color: var(--loft-axis-z); }"),
    ("layer/loft-slicer.css", "--loft-axis-z: #3B6FD0;", "--loft-axis-z: #6F9CF0;"),
    ("layer/loft-slicer.css", "{ filter: invert(1) hue-rotate(180deg) var(--loft-icon, grayscale(0)); }", "{ filter: var(--loft-icon, grayscale(0)); }"),
    ("layer/loft-slicer.css", ':root:root:root.orca-parity[data-loft-theme="light"] img[src*="/images/dark/"]:not(.canvas-tools img:not(.canvas-section-panel img)),\n', ""),
    ("layer/loft-slicer.css", ':root:root:root.orca-parity:not([data-loft-theme="light"]) img[src*="/images/"][src*=".svg"]', ':root:root:root.orca-parity[data-loft-theme="dark"] img[src*="/images/"][src*=".svg"]'),
    ("layer/loft-slicer.css", '.orca-parity .form-row:has([aria-label="Theme"]) { display: none; }', ""),
    ("layer/loft-slicer.css", '.plate-choice.plate-choice button[aria-pressed="true"]', '.plate-choice button[aria-pressed="true"]'),
    ("layer/loft-slicer.css", "border-color: var(--accent); background: var(--selection-fill); color: var(--accent-text);", "background: var(--segment-active);"),
    ("layer/loft-slicer.css", "border-color: var(--accent); background: var(--selection-fill)", "border-color: var(--line-strong); background: var(--selection-fill)"),
    ("layer/loft-slicer.css", "outline: 2px solid var(--focus); outline-offset: -2px;", "outline: 2px solid var(--focus); outline-offset: 1px;"),
    ("layer/loft-slicer.css", ".orca-parity:not([data-input=pointer]) :is(.seg.seg > button, .page-tab):focus-visible { outline: 2px solid var(--focus); outline-offset: -2px; }", ""),
    ("layer/loft-slicer.css", "linear-gradient(90deg, var(--selection-fill) var(--p, 0%)", "linear-gradient(90deg, var(--accent) var(--p, 0%)"),
    ("layer/loft-slicer.css", ".device-tile [data-tone=off]) { color: var(--ink-3); }", ".device-tile [data-tone=off]) { color: var(--ink-disabled); }"),
    ("layer/loft-slicer.css", "--danger: #C21F33;", "--danger: #D7263D;"),
    # 上游的名字。首页：launcher.py 少核了一样（样式点到的、脚本里找的、USED 里的一条、规则、字体），或者核得松了
    ("layer/launcher.py", 'missing(text["loft.css"] + picked, page + code,', "missing(picked, page + code,"),
    ("layer/launcher.py", 'missing(text["loft.css"] + picked, page + code,', 'missing(text["loft.css"], page + code,'),
    ("layer/launcher.py", 'code = "".join(p.read_text(encoding="utf-8") for p in web.STATIC.glob("*.js"))', 'code = "".join(p.read_text(encoding="utf-8") for p in target.glob("*.js"))'),
    ("layer/launcher.py", 'OURS = {"canvas", ', 'OURS = {"canvas", ".icon-stack", '),
    ("layer/launcher.py", """word = rf"(?<![\\w-]){re.escape(n.lstrip('.#'))}(?![\\w-])\"""", """word = rf"(?<![\\w-]){re.escape(n.lstrip('.#'))}\""""),
    ("layer/launcher.py", 'return re.search(rf"var\\({word}" if n in sets else rf"{word}\\s*:", styles + page)', "return True"),
    ("layer/launcher.py", '"async function api(method, url, body)", "function ringEl(", ', '"async function api(method, url, body)", '),
    ("layer/launcher.py", '"function kv(rows)", ', ""),
    ("layer/launcher.py", ''''"Firmware", `${esc(st.firmware)}',\n''', '"\\n",'),
    ("layer/launcher.py", ',\n        "x.id === state.detailsId", ', ",\n        "),
    ("layer/launcher.py", ', "function morphChildren(oldParent, newParent)", "morphChildren(target, tpl.content)",\n', ",\n"),      # 重画那几块之前先换成中文，靠的是这个函数
    ("layer/launcher.py", '"window.pfShell = {", ', ""),
    ("layer/launcher.py", '"function setCamFull(on)", ', ""),
    ("layer/launcher.py", """re.findall(r'root\\.classList\\.toggle\\("([\\w-]+)"', text["loft-pages.js"])""", "[]"),
    ("layer/launcher.py", 'for p in ("background", "border", "padding"))', 'for p in ("background", "padding"))'),
    ("layer/launcher.py", 'for p in ("background", "border", "padding"))', 'for p in ("border", "padding"))'),
    ("layer/launcher.py", 'for p in ("background", "border", "padding"))', 'for p in ("background", "border"))'),
    ("layer/launcher.py", 'outline:\\s*2px solid\\b', "outline:"),
    ("layer/launcher.py", 'head.endswith(" :focus-visible")', 'head.endswith(":focus-visible")'),
    ("layer/launcher.py", ' | {"fonts/inter-tight-latin-wght-normal.woff2"}', ""),
    ("layer/launcher.py", 'for f in re.findall(r"/static/([\\w./-]+)", t)}', 'for f in re.findall(r"/static/([\\w./-]+js)", t)}'),
    ("layer/launcher.py", 'OURS = {"canvas", ', 'OURS = {"canvas", "--paused", '),
    ("layer/launcher.py", r'|(?:tile|card)\([\w.]+, "(.+?)"\)', "|(NEVER)"),
    ("layer/launcher.py", "for c in dressed if not re.search(", "for c in () if not re.search("),
    ("layer/launcher.py", r"""re.findall(r'class="([^"$]*)', text["loft.js"])""", r"""re.findall(r'class="([^"$]*)"', text["loft.js"])[:1]"""),
    # missing() 核得松了（两份一起改，不然先被「一字不差」拦下）：名字还在页面上、却不在它该在的位置上，也算它在
    ("layer/launcher.py + layer/print_page.py", """        if n[0] == ".":\n            return re.search(""", """        if n[0] == ".":\n            return re.search(word, page) or re.search("""),
    ("layer/launcher.py + layer/print_page.py", """        if n[0] == "#":\n            return re.search(""", """        if n[0] == "#":\n            return re.search(word, page) or re.search("""),
    ("layer/launcher.py + layer/print_page.py", "return not written and re.search", "return re.search"),
    ("layer/launcher.py + layer/print_page.py", 'rf"var\\({word}" if n in sets else rf"{word}\\s*:"', 'rf"var\\({word}|{word}\\s*:" if n in sets else rf"{word}\\s*:"'),
    ("layer/launcher.py + layer/print_page.py", 'rf"var\\({word}" if n in sets else rf"{word}\\s*:"', 'rf"var\\({word}" if n in sets else rf"var\\({word}|{word}\\s*:"'),
    ("layer/launcher.py + layer/print_page.py", 'word = rf"(?<![\\w-]){re.escape(', 'word = rf"{re.escape('),
    ("layer/loft.css", ".icon-stack > .icon-ph { display: none; }", ".icon-stack > .icon-gap { display: none; }"),
    ("layer/loft.js", '[$("#modeSeg"), $("#modePick"), $("#appsHost")]', '[$("#modeSeg"), $("#modeList"), $("#appsHost")]'),
    ("layer/loft.js", '[$("#modeSeg"), $("#modePick"), $("#appsHost")]', '[$("#modeSeg"), $("#modePick"), $("#appHost")]'),
    ("layer/loft-pages.js", 'root.classList.toggle("in-shell", !wall);', 'root.classList.toggle("inside-shell", !wall);'),
    # 「打印」页：同上
    ("layer/print_page.py", 'missing((HERE / "print-wide.css").read_text(encoding="utf-8") + found, page,', "missing(found, page,"),
    ("layer/print_page.py", '.read_text(encoding="utf-8") + found, page,', '.read_text(encoding="utf-8"), page,'),
    ("layer/print_page.py", 'OURS = {"canvas", ', 'OURS = {"canvas", ".history-btn", '),
    ("layer/print_page.py", "[u for u in USED if u not in page] + missing(", "missing("),
    ("layer/print_page.py", '"let printerList =", ', ""),
    ("layer/print_page.py", "for c in dressed if not re.search(", "for c in () if not re.search("),
    ("layer/print_page.py", "assert dressed and not gone", "assert not gone"),
    ("layer/print_page.py", "比的是整个名字，而且要在它该在的位置上", "比的是名字"),
    ("layer/print-wide.css", ".p-card", ".printer-tile"),
    # 「切片」页：样式点到的名字，上游没有
    ("layer/loft-slicer.css", ".orca-parity .fr-add kbd", ".orca-parity .fr-more kbd"),
    ("layer/loft-slicer.css", "--group-fill: #1F1F25;", "--group-back: #1F1F25;"),
    # 样式：挂墙屏的五处、「已取走」在触屏上的高度、三维画面只认 #rrggbb
    ("layer/loft-pages.css", ".framed .top h1 {", ".top h1 {"),
    ("layer/loft-pages.css", ".wall body { padding: .8rem 1rem; gap: .8rem; }", ".wall body { padding: .8rem 1rem 3rem; gap: .8rem; }"),
    ("layer/loft-pages.css", "clamp(12px, min(1.65vh, .95vw), 32px)", "clamp(12px, min(3vh, 2vw), 48px)"),
    ("layer/loft-pages.css", "background: var(--tone, var(--idle)); color: var(--surface);", "background: var(--tone, var(--idle)); color: var(--tone, var(--idle));"),
    ("layer/loft-pages.css", ".printer > .head { min-height: var(--ctl-h-sm); }", ".printer > .head { min-height: var(--ctl-h-sm); display: none; }"),
    ("layer/loft-pages.css", "@media (pointer: coarse) { button.taken { min-height: 44px; } }", ""),
    ("layer/loft-pages.css", "@media (pointer: coarse) { button.taken { min-height: 44px; } }", "@media (pointer: coarse) { button.taken { min-height: 40px; } }"),
    ("layer/loft-slicer.css", "--bed-grid: #4A4A54;", "--bed-grid: rgb(74 74 84);"),
    ("layer/loft-slicer.css", "--canvas: #0E0E11; --sunken: #141418;", "--canvas: var(--loft-track); --sunken: #141418;"),
    # 六页一个样子。「打印」页：板上还有东西时不写 Ready，说法、来源和别的几页一样
    ("layer/print-wide.js", 'if (!p?.plate || st?.connection', 'if (st?.connection'),
    ("layer/print-wide.js", 'st?.connection !== "online" || p.power', 'p.power'),
    ("layer/print-wide.js", ' || p.power?.on === false', ''),
    ("layer/print-wide.js", '["printing", "preparing", "paused", "unknown"].includes(st.state)', '["printing", "preparing", "paused"].includes(st.state)'),
    ("layer/print-wide.js", '["printing", "preparing", "paused", "unknown"].includes(st.state)', '["preparing", "paused", "unknown"].includes(st.state)'),
    ("layer/print-wide.js", ' || st.busy_with) return "";', ') return "";'),
    ("layer/print-wide.js", 'p.plate.result === "finished" ? "Remove', 'p.plate.result !== "finished" ? "Remove'),
    ("layer/print-wide.js", '"Remove the finished part" : "Clear', '"Remove the part" : "Clear'),
    ("layer/print-wide.js", "  text &&= words.say(text);\n", ""),
    ("layer/print-wide.js", 'const on = badge.classList.contains("ready") || badge.classList.contains("done");', 'const on = true;'),
    ("layer/print-wide.js", 'badge.classList.contains("ready") || badge.classList.contains("done")', 'badge.classList.contains("ready")'),
    ("layer/print-wide.js", 'badge.dataset.loftIdle = "1"; else delete badge.dataset.loftIdle;', 'badge.dataset.loftIdle = "1";'),
    ("layer/print-wide.js", '  if (!badge) return;\n', ''),
    ("layer/print-wide.js", '    new MutationObserver(() => idle(badge)).observe(badge, { attributes: true, attributeFilter: ["class"] });\n', ''),
    ("layer/print-wide.js", '    badge.after(mine);\n    idle(badge);\n', '    badge.after(mine);\n'),
    ("layer/print-wide.js", '  mine.hidden = !text;\n', ''),
    ("layer/print-wide.js", '  say($("p-state"), left.get(chosen) || "");\n', ''),
    ("layer/print-wide.js", 'say(card.querySelector(".badge"), left.get(card.dataset.id) || "")', 'say(card.querySelector(".badge"), "")'),
    ("layer/print-wide.js", 'classList.toggle("primary", !left.has(id || chosen))', 'classList.toggle("primary", true)'),
    ("layer/print-wide.js", '!left.has(id || chosen)', '!left.has(chosen)'),
    ("layer/print-wide.js", '    if (!printed) starts.push([start, printer?.id]);\n', ''),
    ("layer/print-wide.js", 'new MutationObserver(() => { cameraSwitch(); mark(); })', 'new MutationObserver(cameraSwitch)'),
    ("layer/print-wide.js", 'floor.find((p) => p.host === ip)', 'floor.find((p) => p.host !== ip)'),
    ("layer/print-wide.js", '  left.clear();\n  order', '  order'),
    ("layer/print-wide.js", 'if (++missed >= 3) left.clear();', 'left.clear();'),
    ("layer/print-wide.js", 'if (++missed >= 3) left.clear();', ''),
    ("layer/print-wide.js", 'await leftLoad(); missed = 0;', 'await leftLoad();'),
    ("layer/print-wide.js", '  if (!r.ok) throw new Error(`HTTP ${r.status}`);\n  nobody', '  nobody'),
    ("layer/print-wide.js", 'if (visible() && Date.now() - asked >= 5000) {', 'if (Date.now() - asked >= 5000) {'),
    ("layer/print-wide.js", 'Date.now() - asked >= 5000', 'Date.now() - asked >= 60000'),
    ("layer/print-wide.css", '.loft-left, .badge[data-loft-idle]:not([hidden]):has(+ .loft-left:not([hidden])) { display: none; }', '.loft-left { display: none; }'),
    ("layer/print-wide.css", '.badge[data-loft-idle]:not([hidden]) + .loft-left:not([hidden]) { display: inline-flex; }', '.loft-left:not([hidden]) { display: inline-flex; }'),
    ("layer/print-wide.css", '.badge[data-loft-idle]:not([hidden]) + .loft-left', '.badge[data-loft-idle] + .loft-left'),
    ("layer/print-wide.css", '.badge[data-loft-idle]:not([hidden]):has(+ .loft-left:not([hidden]))', '.badge[data-loft-idle]:not([hidden]):has(+ .loft-left)'),
    ("layer/print-wide.css", '.loft-left .dot { background: var(--warn); }\n', ''),
    ("layer/print-wide.css", '.p-card:has([data-loft-idle] + .loft-left:not([hidden])) .pimg', '.p-card .pimg'),
    # 几台打印机的次序照 /api/printers；默认选中哪台不动。对不上就不排；键盘停着的那张还停着
    ("layer/print-wide.js", '  sort();\n', ''),
    ("layer/print-wide.js", 'place(a) - place(b)', 'place(b) - place(a)'),
    ("layer/print-wide.js", '  if (cards.some((card) => place(card) < 0)) return;   // 有一台对不上（刚添的、这一页另有的），就不排\n', ''),
    ("layer/print-wide.js", '  if (want.every((card, i) => card === cards[i])) return;\n', ''),
    ("layer/print-wide.js", '  on?.focus({ preventScroll: true });\n', ''),
    ("layer/print-wide.js", 'new MutationObserver(mark).observe($("overview"), { childList: true });', ''),
    # 时间换成看页面的人那里的；不是认得的写法照原样
    ("layer/print-wide.js", '`${text.replace(" ", "T")}:00Z`', '`${text.replace(" ", "T")}:00`'),
    ("layer/print-wide.js", '`${text.replace(" ", "T")}:00Z`', '`${text.replace(" ", "T")}:00+08:00`'),
    ("layer/print-wide.js", '  if (Number.isNaN(Number(at))) return text;\n', ''),
    ("layer/print-wide.js", "{ when: when(j.time) }", "{ when: j.time }"),
    ("layer/print-wide.js", "when: when(j.printed.at(-1)) }", "when: j.printed.at(-1) }"),
    ("layer/print-wide.js", 'two(at.getMonth() + 1)', 'two(at.getMonth())'),
    # 先选设置再按 Slice；五个按钮一行；Pause motion、第二个齿轮收起来；名字在左、状态在右
    ("layer/print-wide.js", 'column("model", section("drop")), column("settings", section("slot-choice"), section("slice"))', 'column("model", section("drop"), section("slice")), column("settings", section("slot-choice"))'),
    ("layer/print-wide.js", 'section("slot-choice"), section("slice"))', 'section("slice"), section("slot-choice"))'),
    ("layer/print-wide.css", 'flex-wrap: wrap; gap: 5px; }', 'flex-wrap: wrap; }'),
    ("layer/print-wide.css", 'padding-inline: 8px; white-space: nowrap;', 'white-space: nowrap;'),
    ("layer/print-wide.css", 'grid-template-columns: 1.1fr minmax(448px, 1fr) 1fr;', 'grid-template-columns: 1.15fr 1fr 1fr;'),
    ("layer/print-wide.css", 'grid-template-columns: 1.25fr minmax(448px, 1fr) 2fr;', 'grid-template-columns: 1.25fr 1fr 2fr;'),
    ("layer/print-wide.css", '#motion { display: none; }', ''),
    ("layer/print-wide.css", '.framed #s-open svg { display: none; }', ''),
    ("layer/print-wide.css", '.framed #s-open svg { display: none; }', '.framed #s-open { display: none; }'),
    ("layer/print-wide.css", 'width: 16px; height: 16px; font-size: 0; }', 'font-size: 0; }'),
    ("layer/print-wide.css", '.p-arrow::before { content: "";', '.p-arrow::before {'),
    ("layer/print-wide.css", '.p-text { display: flex; flex-wrap: wrap;', '.p-text { display: flex;'),
    ("layer/print-wide.css", '.p-name { flex: 1 0 auto; max-width: 100%; overflow-wrap: anywhere; }', '.p-name { flex: 1 1 0; }'),            # 状态一长，名字又被挤成三行
    ("layer/print-wide.css", '.p-name { flex: 1 0 auto; max-width: 100%; overflow-wrap: anywhere; }', ''),                             # 状态跟在名字后面，不靠右
    ("layer/print-wide.css", '.p-info { flex: 1 0 100%; }', ''),
    ("layer/print-wide.css", 'max-width: 100%; overflow-wrap: anywhere; }', 'max-width: 100%; }'),                 # 名字里没有空格又很长的，伸到卡片外面
    ("layer/print-wide.css", '.overview { grid-template-columns: repeat(auto-fit,', '.overview { grid-template-columns: repeat(auto-fill,'),
    # 摄像头画面上的字：垫一块半透明的黑底，字体和界面一样；写的内容一样不少
    ("layer/loft-cam.js", '      g.fillRect(0, 0, (Math.ceil(long / size) + 1.4) * size, size * (0.75 + rows.length * 1.45));', ''),
    ("layer/loft-cam.js", '"rgb(0 0 0 / 75%)"', '"rgb(0 0 0 / 20%)"'),
    ("layer/loft-cam.js", '(Math.ceil(long / size) + 1.4) * size', '(Math.ceil(long / size) - 2) * size'),
    ("layer/loft-cam.js", 'size * (0.75 + rows.length * 1.45)', 'size * 2.2'),
    ("layer/loft-cam.js", '(Math.ceil(long / size) + 1.4) * size', 'long + 1.4 * size'),
    ("layer/loft-cam.js", 'px Inter, system-ui', 'px ui-monospace, system-ui'),
    ("layer/loft-cam.js", '...(big ? lines.map((l) => [["#fff", l]]) : [])', ''),
    ("layer/loft-cam.js", '[["#ff8a8a", "●"], ["#fff",', '[["#fff",'),
    # 「总览」「控制」「人员」顶上那一行：一排小标签
    ("layer/loft-pages.js", 'plate: "pickup", ', ''),
    ("layer/loft-pages.js", 'preparing: "printing", ', ''),
    ("layer/loft-pages.js", '["all", "printing", "pickup"].includes(k)', '["all", "printing"].includes(k)'),
    ("layer/loft-pages.js", '.filter(([k, v]) => v || ["all", "printing", "pickup"].includes(k))', ''),
    ("layer/loft-pages.js", 'pickup: ["待取件", "To pick up"]', 'pickup: ["To pick up", "To pick up"]'),
    ("layer/loft-pages.js", 'if (n && SHADE[k]) tone(e, SHADE[k]);', 'if (SHADE[k]) tone(e, SHADE[k]);'),
    ("layer/loft-pages.js", 'pickup: "plate", failed: "failed"', 'pickup: "idle", failed: "failed"'),
    ("layer/loft-pages.js", '      time.hidden = !wall && window.innerWidth < 560;                          // 手机上不写：它会单独占掉一行，手机自己就有时间\n', ''),
    ("layer/loft-pages.js", '      stale.hidden = !stale.textContent;\n', ''),
    ("layer/loft-pages.css", '.stat { display: inline-flex; align-items: center; gap: .4em; min-height: var(--ctl-h);', '.stat { display: inline-flex; align-items: center; gap: .4em;'),
    ("layer/loft-pages.css", '[data-page="people"] .top > .muted:not(:empty) {', '[data-page="people"] .top > span:not(:empty) {'),
    # 「人员」：两个筛选放进顶上那一行；没读到、看不到活动的人没有
    ("layer/loft-pages.js", '    top.tool(filters);\n', '    acts.body.append(filters);\n'),
    ("layer/loft-pages.js", 'filters.hidden = locked || !have.seen && !have.acts;', 'filters.hidden = locked;'),
    ("layer/loft-pages.js", '["admins", have.seen.people.filter((x) => x.admin).length]', '["admins", have.seen.people.length]'),
    # 「已取走」压在画面下沿；挂墙屏上不放
    ("layer/loft-pages.js", 'bar.hidden = !plateOf(p); if', 'if'),
    ("layer/loft-pages.js", 'if (!bar.hidden) put(bar.firstChild, wordOf(p));', ''),
    ("layer/loft-pages.js", '      if (!wall) shot.append(due);', '      shot.append(due);'),
    ("layer/loft-pages.js", '        pickup(c.due, p);\n', ''),
    ("layer/loft-pages.js", '        pickup(due, c.p);\n', ''),
    ("layer/loft-pages.css", '.pickup { position: absolute; inset: auto 0 0;', '.pickup { position: absolute; inset: 0 0 auto;'),
    ("layer/loft-pages.css", '.shot:has(> .pickup:not([hidden])) > .views { bottom: calc(var(--ctl-h-sm) + 12px + .6rem); }', ''),
    ("layer/loft-pages.css", '@media (pointer: coarse) { .shot:has(> .pickup:not([hidden])) > .views { bottom: calc(44px + 12px + .6rem); } }', ''),
    # 两张卡一格对一格：没有的写「—」，模型图、进度条的位置都留着
    ("layer/loft-pages.js", 'put(c.blank, !files || !history', 'put(c.blank, !files'),
    ("layer/loft-pages.js", 'file && shapes.get(file.job) === null ? t("loading")', 'false ? t("loading")'),
    ("layer/loft-pages.js", '[t("noShape"), busy && !file && t("noPart")]', '[t("noShape")]'),
    ("layer/loft-pages.js", '[t("noShape"), busy && !file && t("noPart")]', '[t("noShape"), !file && t("noPart")]'),
    ("layer/loft-pages.js", '        c.blank.hidden = Boolean(shape);\n', ''),
    ("layer/loft-pages.js", 'c.barBox.classList.toggle("rest", !busy);', 'c.barBox.hidden = !busy;'),
    ("layer/loft-pages.css", '.bar.rest { visibility: hidden; }', ''),
    ("layer/loft-pages.js", '`${fan("part")} / ${fan("aux")}`], ["filament", slots.length ? slots : "—"],', '`${fan("part")} / ${fan("aux")}`], ...(slots.length ? [["filament", slots]] : []),'),
    ("layer/loft-pages.js", '["size", shape ? `${shape.size.map((n) => Math.round(n)).join(" × ")} mm` : "—"]', '...(shape ? [["size", `${shape.size.map((n) => Math.round(n)).join(" × ")} mm`]] : [])'),
    ("layer/loft-pages.js", '["jobs", !sum.total_jobs ? "—" : busy', '["jobs", !sum.total_jobs ? "" : busy'),
    ("layer/loft-pages.js", 's.material === v[i + 1]?.material && i + 1 < v.length ? []', 'i + 1 < v.length ? []'),
    ("layer/loft-pages.js", 's.material === v[i + 1]?.material && i + 1 < v.length ? []', 'false ? []'),
    ("layer/loft-pages.js", 'const brief = (s) => (s >= 36000 ?', 'const brief = (s) => (s >= 0 ?'),
    ("layer/loft-pages.js", 't: brief(sum.total_seconds)', 't: long(sum.total_seconds)'),
    # 名字不带开头的日期编号，停上去看得到全名；认文件、发命令、问「停止…？」还是全名；时长写「2 小时 39 分」
    ("layer/loft-pages.js", r'String(name).replace(/^\d{8}-\d{6}-(?=\S)/, "")', 'String(name)'),
    ("layer/loft-pages.js", r'/^\d{8}-\d{6}-(?=\S)/', r'/^\d{8}-\d{6}-/'),
    ("layer/loft-pages.js", r'/^\d{8}-\d{6}-(?=\S)/', r'/^\d+-/'),
    ("layer/loft-pages.js", 'if (e.title !== name) e.title = name;', ''),
    ("layer/loft-pages.js", '        first.title = full;', '        first.title = name;'),
    ("layer/loft-pages.js", 'title: `${full}\\n${hint}`', 'title: `${name}\\n${hint}`'),
    ("layer/loft-pages.js", 'cells: [plain(h.job), ...', 'cells: [h.job, ...'),
    ("layer/loft-pages.js", 'cells: [plain(stem(f.model)), ...', 'cells: [stem(f.model), ...'),
    ("layer/loft-pages.js", 'job: more.name }) });', 'job: more.job }) });'),
    ("layer/loft-pages.js", '      title(viewName, h.job);', '      put(viewName, h.job);'),
    ("layer/loft-pages.js", 'seconds(f.values?.print_time) ? long(seconds(f.values.print_time)) : ""', 'f.values?.print_time || ""'),
    ("layer/loft-pages.js", 'title(job, busy ? st.job.name || "" : "", busy ? plain(st.job.name || "—")', 'title(job, busy ? st.job.name || "" : "", busy ? st.job.name || "—"'),
    ("layer/loft-pages.js", 'make("article", "card printer", make("div", "head", name, where, pill)', 'make("article", "card printer", make("div", "head", pill, name, where)'),
    ("layer/loft-pages.css", '  [data-page="control"] .printer > .head > .muted:not(.line) { order: 1; flex-basis: 100%; }', ''),
    ("layer/loft-pages.js", 'make("div", "head", name, about, pill, trouble)', 'make("div", "head", pill, name, about, trouble)'),
    # 浏览器里排一遍：四种屏一屏看全、什么都不裁，几页顶上那一行一样高，手机上不挤
    ("layer/loft-pages.css", '[data-page="overview"] .lists { flex: 0 0 23%; }', '[data-page="overview"] .lists { flex: 0 0 40%; }'),
    ("layer/loft-pages.css", '[data-page="overview"] .lists { flex: 0 0 23%; }', '[data-page="overview"] .lists { flex: 0 0 8%; }'),
    ("layer/loft-pages.css", 'font-size: clamp(12px, min(1.7vh, .95vw), 14px)', 'font-size: 16px'),
    ("layer/loft-pages.css", '.facts { grid-template-columns: repeat(2, minmax(0, 1.1fr)) repeat(2, minmax(0, .9fr)); align-content: start; }', '.facts { grid-template-columns: repeat(4, minmax(0, 1fr)); align-content: start; }'),
    ("layer/loft-pages.css", '.numbers { grid-template-columns: repeat(2, minmax(min-content, 1.1fr)) repeat(2, minmax(min-content, .9fr)); }', '.numbers { grid-template-columns: repeat(2, minmax(0, 1.1fr)) repeat(2, minmax(0, .9fr)); }'),
    ("layer/loft-pages.css", '.numbers { grid-template-columns: repeat(2, minmax(min-content, 1.1fr)) repeat(2, minmax(min-content, .9fr)); }', '.numbers { grid-template-columns: repeat(4, minmax(min-content, 1fr)); }'),
    ("layer/loft-pages.css", '  [data-page="overview"] .facts { grid-template-columns: repeat(2, minmax(0, 1.4fr)) repeat(2, minmax(0, .85fr)); }', ''),
    ("layer/loft-pages.css", '.part { flex: 0 0 34.6%;', '.part { flex: 0 0 45%;'),
    ("layer/loft-pages.css", '.shot { flex: 1 1 0; aspect-ratio: 16 / 9; }', '.shot { flex: 1 1 0; aspect-ratio: 4 / 3; }'),
    ("layer/loft-pages.css", 'grid-template: auto minmax(0, max-content) auto auto auto minmax(min-content, 1fr)', 'grid-template: auto max-content auto auto auto 0'),
    ("layer/loft-pages.css", '.in-shell [data-page="overview"] .numbers dd { font-size: 1.9rem; }', ''),
    ("layer/loft-pages.css", '.in-shell [data-page="overview"] .facts dd { font-size: 1.06rem; }', ''),
    ("layer/loft-pages.css", '.in-shell [data-page="overview"] .top { font-size: 14px; }', '.in-shell [data-page="overview"] .top { font-size: 1rem; line-height: 3; }'),
    ("layer/loft-pages.css", 'clamp(14px, min(1.6vh, .6vw), 19px)', 'clamp(14px, min(1.6vh, .6vw), 15px)'),
    ("layer/loft-pages.css", '@media (max-width: 1199px) { .facts dd { white-space: normal; } }', ''),
    ("layer/loft-pages.css", ' .numbers dd { font-size: 1.35rem; } }', ' }'),
    ("layer/loft-pages.css", '.wall .stat { min-height: 2.2em; font-size: 1rem; }', '.wall .stat { min-height: 6em; font-size: 2.6rem; }'),
    ("layer/loft-pages.js", '...(busy && shown(p.by) ? [["by", p.by]] : [])', '...(busy && p.by ? [["by", p.by]] : [])'),
    ("layer/loft-pages.css", 'button.danger:disabled { opacity: .7; }', ''),
    ("layer/loft-pages.css", 'white-space: pre-line; color: #A1A1AA; }', 'white-space: pre-line; color: #6E6E73; }'),
    # 「设备」页：空着的三格收起来；带鱼屏两台各占一半；右上角不缺一块；温度的写法
    ("layer/loft.css", ':has(> .fact:nth-child(2) > dd:empty)', ''),
    ("layer/loft.css", '> .fact:is(:nth-child(1), :nth-child(2), :nth-child(3)) { display: none; }', '> .fact { display: none; }'),
    ("layer/loft.css", 'repeat(auto-fit, minmax(900px, 1fr))', 'repeat(auto-fill, minmax(700px, 1fr))'),
    ("layer/loft.css", '> .media { grid-area: 2 / 1 / 4 / 2; align-self: start; }', '> .media { grid-column: 1 / -1; }'),
    ("layer/loft.css", 'var(--surface) 60px, var(--line) 60px 61px, var(--bg) 61px', 'var(--bg) 60px, var(--line) 60px 61px, var(--bg) 61px'),
    ("layer/loft.js", '.replace("°", " °C")', ''),
    ("layer/loft.js", '.replace(/°(?=.*°)/g, "")', ''),
    # 「切片」页：第二行右边和别的几页对齐；菜单换图标但不收起来；料槽号的黑字白字
    ("layer/loft.js", '    if (now.documentElement.style.getPropertyValue("--loft-sbw") !== room) now.documentElement.style.setProperty("--loft-sbw", room);\n', ''),
    ("layer/loft.js", '    ink(now);\n', ''),
    ("layer/loft.js", '** 2 > 1.05 * 0.0603', '** 2 > 10.5 * 0.0603'),
    ("layer/loft.js", 'else delete e.dataset.loftInk; }', '}'),
    # 「切片」页送完文件之后的那两句
    ("layer/loft.js", "    sent(now);\n", ""),
    ("layer/loft.js", "if (name) now.data = ", "if (false) now.data = "),
    ("layer/loft.js", "else if (now?.data === ", "else if (false && now?.data === "),
    ("layer/loft.js", 'words.say("Now on the Print tab, for {name}", { name })', '"Now on the Print tab"'),
    ("layer/loft-slicer.css", 'padding: 0 calc(28px + var(--loft-sbw, 0px)) 0 28px;', 'padding: 0 28px;'),
    ("layer/loft-slicer.css", '.orca-parity .app-menu-button > img { display: none; }', '.orca-parity .app-menu-button { display: none; }'),
    ("layer/loft-slicer.css", '.orca-parity .app-menu-button::before { content: ""; width: 16px;', '.orca-parity .app-menu-button::before { width: 16px;'),
    ("layer/loft-slicer.css", '.orca-parity [data-loft-ink="dark"][data-loft-ink] { color: #1a1a1a; }', '.orca-parity [data-loft-ink="dark"] { color: #1a1a1a; }'),
    ("layer/loft-slicer.css", '[data-loft-ink="dark"][data-loft-ink] { color: #1a1a1a; }', '[data-loft-ink="dark"][data-loft-ink] { color: #ffffff; }'),
    # 四个大数：隔几天才完、一千多层的，一行也放得下
    ("layer/loft-pages.js", '...(dl.className === "numbers" ? sized(v) : [v])', 'v'),
    ("layer/loft-pages.js", '|^\\d\\d-\\d\\d(?= )|', '|'),
    ("layer/loft-pages.js", '|\\/ .+$)/u', ')/u'),
    ("layer/loft-pages.css", '.numbers small { font-size: .62em; }', '.numbers small { font-size: 1em; }'),
    ("layer/loft-pages.css", '.task .numbers small { font-size: .8em; } ', '.task .numbers small { font-size: 1em; } '),
    ("layer/loft-pages.css", '@media (min-width: 1424px) and (max-width: 2399px) { ', '@media (min-width: 5400px) { '),
    ("layer/loft-pages.css", 'minmax(0, 1.2fr) minmax(0, 1fr) minmax(0, 1fr) minmax(0, 2.3fr); }', 'minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1fr) minmax(0, 2.5fr); }'),
    ("layer/loft-pages.css", '  .task .numbers > [data-k="filament"] { grid-column: auto; }\n', ''),
    ("layer/loft-pages.css", 'var(--tall, 100dvh) - 43.5rem', 'var(--tall, 100dvh) - 39rem'),
    # 「控制」「打印」页的按钮放上来以后自己挪位置
    ("layer/loft-pages.css", 'var(--tall, 100dvh) - 39rem', '100dvh - 39rem'),
    ("layer/loft-pages.css", 'var(--tall, 100dvh) - 43.5rem', '100dvh - 43.5rem'),
    ("layer/loft-pages.css", ".shot { flex: 1 1 0; aspect-ratio: 16 / 9; }\n.shot span { position: absolute; inset: 0; ", ".shot { flex: 1 1 0; }\n.shot span { "),
    ("layer/loft-pages.js", "Math.abs(innerHeight - tall) <= 100", "innerHeight === tall"),
    ("layer/loft-pages.js", "Math.abs(innerHeight - tall) <= 100", "tall"),
    ("layer/loft-pages.js", "      el.id = p.id;\n", "      el.id = p.id;\n      top.printers.append(el);\n"),
    ("layer/loft-pages.js", "Promise.all([fonts, link()])", "Promise.all([link()])"),
    ("layer/loft-pages.js", "Promise.all([fonts, link()])", "Promise.all([fonts, void link()])"),
    ("layer/loft-pages.js", "ready: soon(1500, ", "ready: soon(15000, "),
    ("layer/loft-pages.js", "Promise.all([soon(3000, () => asked.get(c)), c.ready])", "Promise.all([c.ready, void soon(3000, () => asked.get(c))])"),
    ("layer/loft-pages.js", "Promise.all([soon(3000, () => asked.get(c)), c.ready])", "Promise.all([asked.get(c), c.ready])"),
    # 「控制」页：一台不回话，不拖住另一台；卡片放上来以后不重做、不挪
    ("layer/loft-pages.js", "      await asked.get(mine);\n", "      await Promise.all(asked.values());\n"),
    ("layer/loft-pages.js", "      await asked.get(mine);\n", ""),
    ("layer/loft-pages.js", "if (c.asking && !again && online(c.p)) { c.show(); return c.asking; }", "if (c.asking && !again && online(c.p)) return c.asking;"),
    ("layer/loft-pages.js", "if (c.asking && !again && online(c.p)) { c.show(); return c.asking; }", "if (c.asking && !again) { c.show(); return c.asking; }"),
    ("layer/loft-pages.js", "if (c.asking && !again && online(c.p)) { c.show(); return c.asking; }", "if (c.asking && online(c.p)) { c.show(); return c.asking; }"),
    ("layer/loft-pages.js", "if (c.asking && !again && online(c.p)) { c.show(); return c.asking; }\n", "\n"),
    ("layer/loft-pages.js", "if (turn > c.heard) { c.heard = turn; c.panel = x; }", "c.panel = x;"),
    ("layer/loft-pages.js", "c.asking = null; c.show(); });", "c.asking = null; });"),
    ("layer/loft-pages.js", "for (const c of late) {", "for (const c of late.reverse()) {"),
    ("layer/loft-pages.js", "      await asked.get(mine);\n", "      await asked.get(mine);\n      top.printers.append(...[...cards.values()].map((c) => c.el));\n"),
    ("layer/loft-pages.js", "if (cards.has(p.id)) cards.get(p.id).p = p; else cards.set(p.id, build(p));", "cards.set(p.id, build(p));"),
    ("layer/loft-pages.js", "      await asked.get(mine);\n", "      await asked.get(mine);\n      top.printers.replaceChildren(...list.map((p) => cards.get(p.id).el));\n"),
    ("layer/loft-pages.js", 'confirm(t("askStop", { p: c.p.name,', 'confirm(t("askStop", { p: [...cards.values()][0].p.name,'),
    ("layer/loft-pages.js", "await get(`/api/printers/${p.id}/${path}`, { method", "await get(`/api/printers/${[...cards.keys()][0]}/${path}`, { method"),
    ("layer/print-wide.js", "  if (!eyes) return; ", "  eyes ??= new Map(); "),
    ("layer/loft-pages.css", '  .facts > [data-k="filament"] { grid-column: span 2; }', ''),
    ("layer/loft-pages.js", '    cell.dataset.k = k; ', '    '),
    ("layer/loft-pages.js", '["blow", `${fan("part")} / ${fan("aux")}`]', '["blow", `${fan("aux")} / ${fan("part")}`]'),
    # 「控制」页：温度那一行的次序；几台任务下面那排数一样多、一列对一列
    ("layer/loft-pages.js", 'button("−5", () => by(-5)), field, button("+5", () => by(5))', 'button("+5", () => by(5)), field, button("−5", () => by(-5))'),
    ("layer/loft-pages.js", 'make("span", "steps", ...bits.slice(0, 3))', 'make("span", "steps", ...bits.slice(0, 3).reverse())'),
    ("layer/loft-pages.css", '.steps { display: inline-flex; gap: .6rem; }', '.steps { display: inline-flex; flex-direction: row-reverse; gap: .6rem; }'),
    ("layer/loft-pages.js", '...running(busy ? st.job : {}), ["filament", slots.length ? slots : "—"]]', '...running(busy ? st.job : {}), ...(slots.length ? [["filament", slots]] : [])]'),
    ("layer/loft-pages.css", '.task .numbers { grid-template-columns: repeat(auto-fill, minmax(8rem, 1fr)); gap: .4rem .75rem; }', '.task .numbers { display: flex; flex-wrap: wrap; gap: .4rem 2rem; }'),
    ("layer/loft-pages.css", '.task .numbers > [data-k="filament"] { grid-column: span 2; }\n', ''),
    # 正在校准的不算空闲
    ("layer/loft-pages.js", ' busy: "busy",', ''),
    ("layer/loft-pages.js", '(p.status.busy_with ? "busy" : plateOf(p)', '(plateOf(p)'),
    ("layer/loft-pages.js", '.includes(p.status.busy_with ? "busy" : p.status.state) && p.plate', '.includes(p.status.state) && p.plate'),
    # 「打印」页：那句话跟着打印机走，不跟着位置走；IP 每次重读，8 秒没回音就算没读到；画面也跟着换
    ("layer/print-wide.js", 'for (const card of $("overview").children) if (card.dataset.id) say(card.querySelector(".badge"), left.get(card.dataset.id) || "");', '[...$("overview").children].forEach((card, i) => say(card.querySelector(".badge"), [...left.values()][i] || ""));'),
    ("layer/print-wide.js", 'say(card.querySelector(".badge"), left.get(card.dataset.id) || "");', 'say(card.querySelector(".badge"), left.get(window.loftPrint.printers()[[...$("overview").children].indexOf(card)]?.id) || "");'),
    ("layer/print-wide.js", '  sort();\n  for (const card of $("overview").children) if (card.dataset.id) say(card.querySelector(".badge"), left.get(card.dataset.id) || "");', '  const at = [...$("overview").children].map((card) => card.dataset.id);\n  sort();\n  [...$("overview").children].forEach((card, i) => say(card.querySelector(".badge"), left.get(at[i]) || ""));'),
    ("layer/print-wide.js", 'window.loftPrint.api("/print/api/settings", soon)', '(window.once ||= window.loftPrint.api("/print/api/settings", soon))'),
    ("layer/print-wide.js", 'window.loftPrint.api("/print/api/settings", soon)', 'window.loftPrint.api("/print/api/settings")'),
    ("layer/print-wide.js", 'fetch("/api/printers", soon)', 'fetch("/api/printers")'),
    ("layer/print-wide.js", '{ signal: AbortSignal.timeout(8000) }', '{ signal: AbortSignal.timeout(80000) }'),
    ("layer/print-wide.js", '  camerasMeet(mine.values.printers, floor);\n', '  if (!eyes.size) camerasMeet(mine.values.printers, floor);\n'),
    ("layer/print-wide.js", '    });\n  }\n  cameraSwitch();\n}', '    });\n  }\n}'),
    ("layer/print-wide.js", 'floor.find((f) => f.host === p.ip && f.camera?.kind)', 'floor.find((f) => f.host === p.ip)'),
    ("layer/print-wide.js", 'if (!id || cameras.has(id)) continue;', 'if (!id) continue;'),
    ("layer/print-wide.js", 'find((x) => eyes.get(x.id) === id)?.name', 'find((x) => x.id === p.id)?.name'),
    # 「打印」页：名字不写前面的日期编号；「History」里的时间换成看的人那里的
    ("layer/print-wide.js", '  short($("p-file"));\n', ''),
    ("layer/print-wide.js", '  for (const card of $("overview").children) short(card.querySelector(".p-info"));\n', ''),
    ("layer/print-wide.js", '    short(li.querySelector("strong"));\n', ''),
    ("layer/print-wide.js", 'Object.assign(e, { title: name, textContent: text });', 'e.textContent = text;'),
    ("layer/print-wide.js", '  else if (e.title && plain(e.title) !== name) e.title = "";', ''),
    ("layer/print-wide.js", 'else if (e.title && plain(e.title) !== name) e.title = "";', 'else e.title = "";'),
    ("layer/print-wide.js", '\\d{6}-(?=\\S)/', '\\d{6}-/'),
    ("layer/print-wide.js", '    if (meta && at) put(meta,', '    if (!at) put(meta,'),
    ("layer/print-wide.js", 'put(said, said.textContent.replace(was, () => when(mine)));', ''),
    ("layer/print-wide.js", '      if (pick) pick.setAttribute(', '      if (!pick) pick.setAttribute('),
    ("layer/print-wide.js", 'times.get(row.dataset.booking), [, was]', 'times.get(li.dataset.id), [, was]'),
    ("layer/print-wide.js", '[j.kind === "job" && [j.job, j.time], ...(j.bookings || []).map((b) => [b.id, b.time])]', '[j.kind === "job" && [j.job, j.time]]'),
    ("layer/print-wide.js", '[j.kind === "job" && [j.job, j.time], ...', '[...'),
    ("layer/print-wide.js", '  dress();\n  const key', '  const key'),
    ("layer/print-wide.js", '      wrote.set(was, when(mine));\n', ''),
    *(("layer/print-wide.js", watch, '') for watch in ('["history", { childList: true }], ', '["history-status", { childList: true }], ', '["p-file", { childList: true }], ', ', ["overview", { childList: true, subtree: true }]')),
    # 「设备」页：名字不写前面的日期编号；「已取走」的边；右边那一条和页面底色一样；只空一两格的不收
    *(("layer/loft.js", one, '') for one in ('["cardHTML", (p) => p.status?.job?.name], ', '["laneHTML", (p) => p.status?.job?.name], ', '["rowHTML", (p) => p.status?.job?.name], ', ', ["jobRow", (j) => j.job]', '["openThumb", "#thumbSub"], ', '["openWhy", "#whyJob"], ', ', ["renderDetails", ".det-problem .muted"]')),
    ("layer/loft.js", 'k === "Job" && v ?', 'v ?'),
    ("layer/loft.js", 'k === "Job" && v ?', '!v ?'),
    ("layer/loft.js", "named(`<span${theirs}>${v}</span>`, printer(state.detailsId)?.status?.job?.name)", "v"),      # 详情里 Job 那一行退回全名
    ("layer/loft.js", '''.includes(' title="') ? "" : ` title="${full}"`''', '''.includes(' title="') ? "" : ""'''),
    ("layer/loft.js", '''${s.slice(s.lastIndexOf("<")).includes(' title="') ? "" : ` title="${full}"`}''', '''${` title="${full}"`}'''),
    ("layer/loft.js", 'text = esc(plain(name)), parts', 'text = plain(name), parts'),
    ("layer/loft.js", 'Object.assign(e, { title: name, textContent: text });', 'e.textContent = text;'),
    ("layer/loft.js", '    else if (e.title && plain(e.title) !== name) e.title = "";\n', ''),
    ("layer/loft.js", 'else if (e.title && plain(e.title) !== name) e.title = "";', 'else e.title = "";'),
    ("layer/loft.js", '\\d{6}-(?=\\S)/', '\\d{6}-/'),
    ("layer/loft.css", ':root:root:root:root:root .loft-plate .btn { border-color', '.loft-plate .btn { border-color'),
    ("layer/loft.css", '.card.compact .loft-plate { flex-wrap: wrap; }', ''),                       # 英文的按钮伸到卡片外面被切掉
    ("layer/loft.css", '@media (min-width: 900px) { .app-frame {', '@media (min-width: 900px) { :root:root:root { background: var(--surface); } .app-frame {'),
    ("layer/loft.css", '.grid > .card:only-child { width: 100%; max-width: 760px; }', '.grid > .card:only-child { width: 100%; }'),
    ("layer/loft.css", '.grid > .card:only-child { width: 100%; max-width: 760px; }', '.grid > .card:only-child { max-width: 760px; justify-self: start; }'),
    ("layer/loft.css", '.grid > .card:only-child { max-width: 1400px; }', '.grid > .card:only-child { }'),
    ("layer/loft.css", ':has(> .fact:nth-child(1) > dd:empty)', ''),
    ("layer/loft.css", ':has(> .fact:nth-child(3) > dd:empty)', ''),
    # 「切片」页：手机上也换掉那个旧图标
    ("layer/loft-slicer.css", '.orca-parity .app-menu-button > img { display: none; }', '@media (min-width: 900px) { .orca-parity .app-menu-button > img { display: none; } }'),
    ("layer/loft-slicer.css", '.orca-parity .app-menu-button::before { content: ""; width: 16px; height: 12px; background: linear-gradient(currentColor 2px, transparent 2px) 0 0 / 100% 5px; }', '@media (min-width: 900px) { .orca-parity .app-menu-button::before { content: ""; width: 16px; height: 12px; background: linear-gradient(currentColor 2px, transparent 2px) 0 0 / 100% 5px; } }'),
]


PROBE = """import json, logging, sys
sys.path.insert(0, "/app")
import apprise
from app import notify  # 新进程里导入的是上游原样，没有 launcher.py 的补丁
logging.disable(logging.CRITICAL)
def read(url):
    one, box = (apprise.Apprise.instantiate(url.strip()) if url.strip() else None), apprise.Apprise()
    box.add(url)
    return [url, type(one).__name__ if one is not None else None, [type(x).__name__ for x in box], notify.check_url(url)]
print(json.dumps([apprise.__version__, [read(u) for u in json.loads(%r)]]))
"""


def apprise_table(argv: list) -> int:
    """发信库替身用的那张表（APPRISE_READ、UPSTREAM_SAID）与真库对一遍。发信库或上游换了版本之后跑：
    python3 tests/test_pages.py --apprise-probe | docker compose exec -T site python - | python3 tests/test_pages.py --apprise-compare"""
    measured = sorted((set(APPRISE_READ) | set(UPSTREAM_SAID)) - {BOOM})
    if argv == ["--apprise-probe"]:
        print(PROBE % json.dumps(measured))
        return 0
    version, rows = json.loads(sys.stdin.read())
    off = [row for row in rows if (row[1], row[2]) != tuple(APPRISE_READ.get(row[0], (row[1], row[2]))) or row[3] != UPSTREAM_SAID.get(row[0], row[3])]
    if off or sorted(row[0] for row in rows) != measured:
        print("\n".join(f"✗ 与表不符：{row}" for row in off) or "✗ 量回来的地址与表里的不是同一批")
        return 1
    print(f"OK Apprise {version}：{len(rows)} 条地址，真库的读数与表一致")
    return 0


WORKERS = int(os.environ.get("TEST_WORKERS") or min(6, (os.cpu_count() or 2) + 1))        # 改坏的几条同时查。每个要带一个浏览器或者几个 node，开多了内存不够，也不见得快
BIG = max(1, WORKERS // 2)                             # 其中查两页中文的（check_words.py，一个浏览器占两三百 MB）同时最多几条
CLEAN = {}                                             # 没改坏的原文。填上了就是在查改坏的（once）


def tidy(job):
    """查完一条，把用过的内存还给系统：每查一条都现编译几份程序，Python 留着它们的原文，C 库留着空出来的地方，查得越多占得越多。"""
    @functools.wraps(job)
    def run(arg):
        try:
            return job(arg)
        finally:
            linecache.clearcache()
            with contextlib.suppress(AttributeError, OSError):      # 只有 glibc 有
                ctypes.CDLL(None).malloc_trim(0)
    return run


@tidy
def injected(n: int) -> bool:
    """第 n 条改坏了，查得出来吗。"""
    name, old, new = CASES[n]
    return bool(check({**CLEAN, **{f: CLEAN[f].replace(old, new, 1) for f in name.split(" + ")}}, first=True))


@tidy
def reworded(n: int) -> bool:
    return bool(check_words.caught(CLEAN, find_chrome(), check_words.CASES[n]))


@tidy
def worded(n: int) -> list:
    """没改坏的，两页的中文查第 n 段。"""
    return check_words.words_errors(CLEAN, find_chrome(), check_words.WHOLE[n])


def shared_out(pool, small: list, big: list):
    """把活分给 pool 里的几个：小的、大的搭着做，大的同时不超过 BIG 条。做完一条交一条：((哪一种, 第几条), 结果)"""
    small, big, busy = collections.deque(small), collections.deque(big), {}
    while small or big or busy:
        while len(busy) < WORKERS and (row := big if big and sum(job[0] is not injected for job in busy.values()) < BIG else small):
            job = row.popleft()
            busy[pool.submit(*job)] = job
        for done in concurrent.futures.wait(busy, return_when=concurrent.futures.FIRST_COMPLETED)[0]:
            yield busy.pop(done), done.result()


def main() -> int:
    if sys.argv[1:] in (["--apprise-probe"], ["--apprise-compare"]):
        return apprise_table(sys.argv[1:])
    if sys.argv[1:] not in ([], ["--all"], ["--quick"]):
        sys.exit("test_pages.py [--quick | --all]")
    if lacks := no_browser():
        print(lacks)
        return 2
    files = load()
    errs = check(files)
    if errs:
        print("\n".join("✗ " + e for e in errs))
        return 1
    quick = sys.argv[1:] == ["--quick"]
    for name, old, _ in CASES:
        assert all(old in files[n] for n in name.split(" + ")), f"故障注入锚点不存在：{name}: {old!r}"
    step = 1 if sys.argv[1:] == ["--all"] else 12
    turn = datetime.date.today().toordinal() % step  # 不是全跑的时候，每天轮一批：十二天轮完一遍
    mine, words = ([], []) if quick else (range(turn, len(CASES), step), range(turn, len(check_words.CASES), step))
    missed = []
    CLEAN.update(files)
    with concurrent.futures.ProcessPoolExecutor(WORKERS, mp_context=multiprocessing.get_context("fork")) as pool:  # 分出去的几个一开始就有原文和没改坏时的结论，只告诉它们改哪一条
        small, big = [(injected, n) for n in mine], [*((worded, n) for n in range(len(check_words.WHOLE))), *((reworded, n) for n in words)]
        for (kind, n), said in shared_out(pool, small, big):
            if kind is worded and said:
                pool.shutdown(cancel_futures=True)
                print("\n".join("✗ " + e for e in said) + "\n（这是先查完的那一段。两页的中文全部查一遍：python3 tests/check_words.py）")
                return 1
            if kind is not worded and not said:
                part, name, old, new = ("", *CASES[n]) if kind is injected else check_words.CASES[n]
                missed.append(f"{name}: {old!r} → {new!r}" + (f"（{part}）" if part else ""))
    if missed:
        print("\n".join("✗ 改坏了却没抓到：" + m for m in missed))
        return 1
    if quick:
        print("OK pages (nothing was broken on purpose)")
        return 0
    print(f"OK pages; {len(mine) + len(words)} of {len(CASES) + len(check_words.CASES)} deliberate faults tried, all caught")
    return 0


if __name__ == "__main__":
    sys.exit(main())
