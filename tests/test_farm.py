#!/usr/bin/env python3
"""layer/farm.py 的测试：认人、哪些请求算操作、活动与归属的存取、包在最外面的那一层。

    python3 tests/test_farm.py

只用标准库、离线。farm.py 真的跑：SQLite 落在临时目录，里面那层「站点」是个假的 ASGI 应用。
末尾把 farm.py 逐处改坏（CASES），每一处都必须有检查转红；改坏后连语法都不对的不算抓到。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
import pathlib
import re
import sqlite3
import sys
import urllib.parse
import tempfile
import types

import no_fsync  # noqa: F401  临时库不等落盘，见它的文件头

ROOT = pathlib.Path(__file__).resolve().parent.parent
ADMIN = "administrators, EXAMPLE\\printer-admins"


def RULES(farm):  # noqa: N802
    """测试里用的认人规则：站在登录网关后面，三个用户组算管理员，邮箱只认一个域。"""
    return farm.Rules(admins=frozenset({"administrators", "example\\printer-admins", "printer-admins"}), mail="example.com")


def load(source):
    mod = types.ModuleType("farm")
    exec(compile(source, "farm.py", "exec"), mod.__dict__)
    return mod


class Site:
    """最里面的假站点：记下它收到了什么，照吩咐回状态码。"""

    def __init__(self, status=200):
        self.status, self.got, self.peek, self.raw = status, [], None, []

    async def __call__(self, scope, receive, send):
        body = b""
        if scope["type"] == "http":
            while True:
                part = await receive()
                body += part.get("body", b"")
                if not part.get("more_body"):
                    break
        self.raw.append([(k.decode().lower(), v.decode()) for k, v in scope["headers"]])
        heads = {}
        for k, v in scope["headers"]:
            heads.setdefault(k.decode(), v.decode())  # 同名的头，上游读到的是第一个
        self.got.append({"path": scope["path"], "method": scope.get("method"), "headers": heads, "body": body, "who": scope.get("loft.person"),
                         "peek": self.peek() if self.peek else None})
        if isinstance(self.status, Exception):
            raise self.status
        await send({"type": "http.response.start", "status": self.status, "headers": []})
        await send({"type": "http.response.body", "body": b"inner"})


def caller(loop):
    def call(gate, method, path, headers=None, body=b"", client="10.0.0.9", query="", raw=None, kind="http", server="10.0.0.5"):
        """过一遍最外层，返回 (状态码, 内容)。内容是 JSON 就解开。请求内容分两段送，像真的那样。"""
        out, parts = [], [{"type": "http.request", "body": body[:5], "more_body": True}, {"type": "http.request", "body": body[5:]}]

        async def receive():
            return parts.pop(0) if parts else {"type": "http.disconnect"}

        async def send(message):
            out.append(message)
        scope = {"type": kind, "method": method, "path": path, "raw_path": (raw or urllib.parse.quote(path)).encode(), "query_string": query.encode(),
                 "client": (client, 5), "server": (server, 8765), "headers": [(k.encode(), v.encode()) for k, v in (headers.items() if isinstance(headers, dict) else headers or [])]}
        if kind != "http":
            del scope["method"]  # WebSocket 的请求没有方法
        try:
            loop.run_until_complete(gate(scope, receive, send))
        except RuntimeError as e:
            return 599, str(e)
        data = b"".join(m.get("body", b"") for m in out[1:])
        try:
            return out[0]["status"], json.loads(data)
        except ValueError:
            return out[0]["status"], data
    return call


def check(source: str) -> list:
    farm = load(source)
    errs = []
    say = errs.append
    P, D = farm.Person, farm.Deed

    # ---- 认人
    for headers, client, want in (
            ({"x-auth-request-email": "sam", "x-auth-request-groups": ADMIN}, "10.0.0.9", P("sam", ("administrators", "example\\printer-admins"), True)),
            ({"x-auth-request-email": "EXAMPLE\\Ann-Lee", "x-auth-request-groups": "staff"}, "10.0.0.9", P("ann-lee", ("staff",), False)),
            ({"x-auth-request-email": "sam@example.com", "x-auth-request-groups": "printer-admins"}, "10.0.0.9", P("sam", ("printer-admins",), True)),
            ({"x-auth-request-email": "ann@elsewhere"}, "10.0.0.9", None),  # 别的域的同名账号不是我们的人
            ({"x-auth-request-email": "ann b"}, "10.0.0.9", None),
            ({"x-auth-request-email": "ann\n@example.com"}, "10.0.0.9", None),  # 名字必须从头到尾都合格，末尾多一个换行也不行
            ({"x-auth-request-email": "../x"}, "127.0.0.1", None),  # 带了登录结果却认不出：不能退回成本机
            ({"x-auth-request-email": "system", "x-auth-request-groups": ADMIN}, "10.0.0.9", None),  # 没有人能叫这个名字
            ({"x-auth-request-email": "ann", "x-auth-request-groups": "printer-adminss, xprinter-admins"}, "10.0.0.9", P("ann", ("printer-adminss", "xprinter-admins"), False)),
            ({}, "10.0.0.9", None),
            ({}, None, None),
            # 本机连来的（setup 那一步、站点自己转发的那一跳、站点被人指使着发给自己的请求）：
            # 没有经过网关，带什么登录头都不认；只有拿得出启动钥匙的算 system
            ({}, "127.0.0.1", None),
            ({}, "::1", None),
            ({"x-loft-system": "k3y"}, "127.0.0.1", P("system", (), True)),
            ({"x-loft-system": "k3y"}, "::1", P("system", (), True)),
            ({"x-loft-system": "k3y "}, "127.0.0.1", None),
            ({"x-loft-system": "k"}, "127.0.0.1", None),
            ({"x-loft-system": ""}, "127.0.0.1", None),
            ({"x-loft-system": "k3y"}, "10.0.0.9", None),  # 钥匙只对本机来的管用
            ({"x-auth-request-email": "ann", "x-auth-request-groups": ADMIN}, "127.0.0.1", None),
            ({"x-auth-request-email": "ann", "x-auth-request-groups": ADMIN, "x-forwarded-for": "10.0.0.9"}, "::1", None),  # 自称是外面转来的也一样
            ({"x-auth-request-email": "ann", "x-auth-request-groups": ADMIN, "x-loft-system": "k3y"}, "127.0.0.1", P("system", (), True)),
            ({"x-auth-request-user": "ann", "x-loft-user": "ann"}, "10.0.0.9", None)):  # 别的头一律不认
        got = farm.person(headers, client, "k3y", rules=RULES(farm))
        if got != want:
            say(f"认人：{headers} 从 {client} 来，应当是 {want}，得到 {got}")
    # 站点连自己的容器地址：对端不是回环而是这个地址（实测连得上）。那同样没经过网关
    ann = {"x-auth-request-email": "ann", "x-auth-request-groups": ADMIN}
    for headers, client, own, want in ((ann, "10.0.0.5", "10.0.0.5", None), ({**ann, "x-loft-system": "k3y"}, "10.0.0.5", "10.0.0.5", P("system", (), True)),
                                       ({"x-loft-system": "wrong"}, "10.0.0.5", "10.0.0.5", None),
                                       (ann, "10.0.0.9", "10.0.0.5", P("ann", ("administrators", "example\\printer-admins"), True)),
                                       (ann, "10.0.0.9", None, P("ann", ("administrators", "example\\printer-admins"), True)),
                                       (ann, None, None, P("ann", ("administrators", "example\\printer-admins"), True)),
                                       ({"x-loft-system": "k3y"}, "10.0.0.9", "10.0.0.5", None)):
        got = farm.person(headers, client, "k3y", own, RULES(farm))
        if got != want:
            say(f"认人：{sorted(headers)} 从 {client} 连到 {own}，应当是 {want}，得到 {got}")
    if not farm.near("127.0.0.1") or not farm.near("::1", "10.0.0.5") or not farm.near("10.0.0.5", "10.0.0.5") or farm.near("10.0.0.9", "10.0.0.5") \
            or farm.near(None) or farm.near(None, None) or farm.near("", ""):
        say("站点自己 = 回环，或者对端就是连到的这个地址；地址读不出来（None、空）不算")
    if farm.person({}, "127.0.0.1") or farm.person({"x-loft-system": ""}, "127.0.0.1", "") or farm.person({"x-loft-system": "k3y"}, "127.0.0.1"):
        say("没配启动钥匙时，本机来的谁都不算 system（空钥匙对上空的头不算数）")
    errs += configured(farm)
    for path, raw, want in (("/api/printers", b"", False), ("/print/api/jobs/a.b/print", b"", False), ("/a/../b", b"", True), ("/a/./b", b"", True),
                            ("/a/..", b"", True), ("/a\\b", b"", True), ("/a/b", b"/a%2Fb", True), ("/a/b", b"/a/%2e%2e/b", True), ("/a/b", b"/a%5cb", True),
                            ("/a/b.c/..d", b"/a/b.c/..d", False),
                            # 本层读的（解码后的）与转发出去后对面读的不是同一个地址的写法
                            ("/print/api/sender#x", b"/print/api/sender#x", True), ("/print/api/sender\n", b"/print/api/sender%0A", True),
                            ("/print/api/sender\r", b"/print/api/sender%0d", True), ("/print/api/x\x00", b"/print/api/x%00", True),
                            ("/print/api/x\x7f", b"/print/api/x%7F", True), ("/print/api/printers", b"/%70rint/api/printers", True),
                            ("/print//api/sender", b"/print//api/sender", True), ("/a/b", b"/a/b\xe6", True), ("/a b", b"/a b", True),
                            ("/a/b", b'/a/b"', True), ("/a/b", b"/a/b<", True), ("/a b", b"", True), ("/a#b", b"", True),
                            # 第一段里任何位置的 %（不只是开头的、不只是 %7x）
                            ("/print/api/printers", b"/pr%69nt/api/printers", True), ("/slicer/api/x", b"/sl%69cer/api/x", True),
                            ("/print/api/printers", b"/prin%54/api/printers", True),
                            # 应用名连写两遍：对面自己还会再切掉一个前缀（见 farm.doubled），按解码后的整段比
                            ("/slicer/slicer/api/jobs/81/send", b"/slicer/slicer/api/jobs/81/send", True),
                            ("/slicer/slicer/api/jobs/81/send", b"/slicer/%73licer/api/jobs/81/send", True),
                            ("/slicer/slicer/api/x", b"/slicer/slicer%2Fapi/x", True), ("/slicer/slicer", b"/slicer/slicer", True),
                            ("/slicer/slicer/", b"/slicer/slicer/", True), ("/slicer/slicer/slicer/api/x", b"/slicer/slicer/slicer/api/x", True),
                            ("/print/print/api/printers", b"/print/print/api/printers", True), ("/a/a", b"", True), ("/a/a/b", b"", True),
                            # 名字只是出现在后面、只是开头相同、大小写不同的，都是正常的地址
                            ("/slicer/api/jobs/slicer/send", b"/slicer/api/jobs/slicer/send", False),
                            ("/print/api/jobs/print/print", b"/print/api/jobs/print/print", False),
                            ("/slicer/slicer-x.js", b"/slicer/slicer-x.js", False), ("/slicer/slice", b"/slicer/slice", False),
                            ("/slicer/Slicer/api/x", b"/slicer/Slicer/api/x", False), ("/slicer", b"/slicer", False),
                            ("/slicer/", b"/slicer/", False), ("/a/b/b", b"/a/b/b", False),
                            # 正常的写法不拦：结尾的斜杠、编了码的空格和汉字、名字里的 pchar
                            ("/print/", b"/print/", False), ("/", b"/", False), ("/slicer/api/x/a b", b"/slicer/api/x/a%20b", False),
                            ("/print/api/jobs/\u6587/print", b"/print/api/jobs/%E6%96%87/print", False),
                            ("/api/x/a(1)~b!$&'*+,;=:@c", b"/api/x/a(1)~b!$&'*+,;=:@c", False), ("/a/b", b"", False)):
        if farm.crooked(path, raw) != want:
            say(f"地址 {path!r} {raw!r}：{'该拒' if want else '不该拒'}")
    if not farm.crooked("/a", b"/a", b"x=1#y") or not farm.twisted("/a", b"/a", b"#") or farm.crooked("/a", b"/a", b"x=1&y=%23"):
        say("查询串里字面的 # 也要拒（httpx 把它和它后面的丢掉）；编了码的 %23 不拦")
    # 只对「切片」页的只读请求放过的两样（编了码的斜杠、连着的两个斜杠），twisted 不管；别的它都管
    if farm.twisted("/s/a/b", b"/s/a%2Fb") or farm.twisted("/a//b", b"/a//b") or not farm.twisted("/s/a/b#c", b"/s/a%2Fb#c") \
            or not farm.twisted("/s/a/b\n", b"/s/a%2Fb%0A") or not farm.twisted("/slicer/x", b"/%73licer/x") or not farm.twisted("/a/../b", b"/a/../b"):
        say("twisted：编了码的斜杠、连着的斜杠归 crooked 管；#、控制符、第一段带 %、. / .. 段它自己就要拒")
    # 应用名连写两遍归 twisted 管，不归 crooked：「切片」页只读的请求不过 crooked，可它读到的同样不是本层以为的那个地址
    if not farm.twisted("/slicer/slicer/api/x", b"/slicer/slicer/api/x") or not farm.twisted("/slicer/slicer/api/x", b"/slicer/slicer%2Fapi/x") \
            or not farm.twisted("/print/x", b"/pr%69nt/x") or farm.twisted("/slicer/api/slicer/x", b"/slicer/api/slicer/x") \
            or farm.twisted("///x", b"///x") or farm.twisted("//", b"//") or not farm.crooked("///x", b"///x"):
        say("twisted：应用名连写两遍（解码后的整段相同）、第一段中间带 % 的，它自己就要拒；名字出现在后面的不算；"
            "开头连着的斜杠不是「连写的应用名」，照旧归 crooked 管")

    # ---- 哪些请求算操作
    for (method, path, query, body), want in (
            (("POST", "/api/printers/p1/control", "", {"action": "pause"}), D("print.pause", ("pf", "p1"), None, None)),
            (("POST", "/api/printers/p1/control", "", {"action": "resume"}), D("print.resume", ("pf", "p1"), None, None)),
            (("POST", "/api/printers/p1/control", "", {"action": "stop"}), D("print.stop", ("pf", "p1"), None, None)),
            (("POST", "/api/printers/p1/control", "", {"action": "dance"}), D("other", ("pf", "p1"), None, "dance")),
            (("POST", "/api/printers/p1/panel", "", {"action": "speed", "level": 3}), D("speed.set", ("pf", "p1"), None, "Sport")),
            (("POST", "/api/printers/p1/panel", "", {"action": "temp", "heater": "nozzle", "target": 215}), D("temperature.set", ("pf", "p1"), None, "nozzle 215 °C")),
            (("POST", "/api/printers/p1/panel", "", {"action": "fan", "fan": "part", "percent": 80}), D("fan.set", ("pf", "p1"), None, "part 80%")),
            (("POST", "/api/printers/p1/panel", "", {"action": "light", "on": True}), D("light.set", ("pf", "p1"), None, "on")),
            (("POST", "/api/printers/p1/panel", "", {"action": "light", "on": "yes"}), D("light.set", ("pf", "p1"), None, "off")),
            (("POST", "/api/printers/p1/panel", "", None), D("other", ("pf", "p1"), None, "None")),
            (("POST", "/api/printers/p1/plate", "", None), D("plate.cleared", ("pf", "p1"), None, None)),
            (("POST", "/api/printers/p1/start", "", None), D("print.start", ("pf", "p1"), None, None)),
            (("POST", "/print/api/jobs/20261226-044931-abc003/print", "", {"printer": "b"}), D("print.start", ("print", "b"), "20261226-044931-abc003", None)),
            (("POST", "/print/api/jobs/j1/print", "printer=a", None), D("print.start", ("print", "a"), "j1", None)),
            (("POST", "/print/api/jobs/j1/print", "", None), D("print.start", ("print", ""), "j1", None)),
            # 开打那一条：请求内容里的 printer 优先于地址上的（上游 print_job）；别的操作只看地址上的（上游 _choose）
            (("POST", "/print/api/jobs/j1/print", "printer=a", {"printer": "b"}), D("print.start", ("print", "b"), "j1", None)),
            (("POST", "/print/api/jobs/j1/print", "printer=a", {"printer": ""}), D("print.start", ("print", "a"), "j1", None)),
            (("POST", "/print/api/jobs/j1/print", "printer=a&printer=b", None), D("print.start", ("print", "b"), "j1", None)),
            (("POST", "/print/api/jobs/j1/print", "printer=a&printer=", None), D("print.start", ("print", ""), "j1", None)),
            (("POST", "/print/api/jobs/j1/print", "", {"printer": ["a"]}), D("print.start", ("print", ""), "j1", None)),
            (("POST", "/print/api/printer/speed/1", "printer=a", {"printer": "b"}), D("speed.set", ("print", "a"), None, "Silent")),
            (("POST", "/print/api/printer/command/cancel", "", {"printer": "b"}), D("print.stop", ("print", ""), None, None)),
            (("POST", "/api/printers/p1/control", "", {"action": ["stop"]}), D("other", ("pf", "p1"), None, "['stop']")),
            (("POST", "/api/printers/p1/control", "", {"action": {"stop": 1}}), D("other", ("pf", "p1"), None, "{'stop': 1}")),
            (("POST", "/api/printers/p1/panel", "", {"action": ["speed"]}), D("other", ("pf", "p1"), None, "['speed']")),
            (("POST", "/api/printers/p1/panel", "", {"action": "speed", "level": [3]}), D("speed.set", ("pf", "p1"), None, "[3]")),
            (("POST", "/api/printers/p1/panel", "", {"action": "speed", "level": True}), D("speed.set", ("pf", "p1"), None, "True")),
            (("DELETE", "/print/api/jobs/j1", "", None), D("file.delete", None, "j1", None)),
            (("GET", "/print/api/jobs/j1", "", None), D("other", None, None, "GET /print/api/jobs/j1")),
            (("POST", "/print/api/slice", "", None), D("file.upload", None, None, None)),
            (("POST", "/print/api/printer/command/cancel", "printer=a", None), D("print.stop", ("print", "a"), None, None)),
            (("POST", "/print/api/printer/command/home", "", None), D("other", ("print", ""), None, "home")),
            (("POST", "/print/api/printer/speed/1", "printer=a", None), D("speed.set", ("print", "a"), None, "Silent")),
            (("POST", "/print/api/printer/light/on", "", None), D("light.set", ("print", ""), None, "on")),
            (("POST", "/print/api/printer/bed-clear", "", None), D("plate.cleared", ("print", ""), None, None)),
            (("POST", "/slicer/api/jobs/77/send", "", None), D("file.send", None, "77", None)),
            # PancakeSlicer 的同一个动作有几种写法（它自己的 apiPath()）：哪一种都得认成送文件
            (("POST", "/slicer/api/v1/jobs/77/send", "", None), D("file.send", None, "77", None)),
            (("POST", "/slicer/api/v1/slices/77/send", "", None), D("file.send", None, "77", None)),
            (("POST", "/slicer/api/printer-connections/c1/files", "", None), D("file.send", None, None, None)),
            (("POST", "/slicer/api/v1/printer-connections/c1/files", "", None), D("file.send", None, None, None)),
            (("PUT", "/slicer/api/printer-connections/c1", "", None), D("settings.change", None, None, "PUT /slicer/api/printer-connections/c1")),
            (("DELETE", "/slicer/api/v1/printer-connections/c1", "", None), D("settings.change", None, None, "DELETE /slicer/api/printer-connections/c1")),
            (("POST", "/slicer/api/printer-connections/c1/print", "", None), D("other", None, None, "POST /slicer/api/printer-connections/c1/print")),
            (("POST", "/slicer/api/printer-connections/test", "", None), None),
            (("POST", "/slicer/api/printer-connections/discover", "", None), None),
            (("POST", "/slicer/api/printer-connections", "", None), None),
            (("POST", "/slicer/api/preferences", "", None), None),
            (("POST", "/slicer/api/v1/preferences", "", None), None),
            (("POST", "/slicer/api/v1/files", "", None), None),
            (("POST", "/slicer/api/v1/sessions", "", None), None),
            (("POST", "/slicer/api/v1/slices", "", None), None),
            (("PUT", "/slicer/api/drafts/1", "", None), None),
            (("POST", "/print/api/settings", "", None), D("settings.change", None, None, "POST /print/api/settings")),
            (("PATCH", "/api/printers/p1", "", None), D("settings.change", ("pf", "p1"), None, "PATCH /api/printers/p1")),
            (("DELETE", "/api/printers/p1", "", None), D("settings.change", ("pf", "p1"), None, "DELETE /api/printers/p1")),
            (("POST", "/api/notify/test", "", None), D("settings.change", None, None, "POST /api/notify/test")),
            (("POST", "/mcp", "", None), D("other", None, None, "POST /mcp")),
            # 结尾多一个换行就不是这条规则了（规则用 \\Z 收尾，$ 会放过它；这种地址本来也进不来，见 twisted）
            (("POST", "/print/api/printer/bed-clear\n", "", None), D("other", None, None, "POST /print/api/printer/bed-clear\n")),
            (("POST", "/print/api/jobs/j1/print\n", "", None), D("other", None, None, "POST /print/api/jobs/j1/print\n"))):
        got = farm.deed(method, path, query, body)
        if got != want:
            say(f"{method} {path} ?{query} {body}：应当算 {want}，得到 {got}")
    if farm.deed("POST", "/print/api/jobs/j1/print", "printer=a", {"printer": "b"}, False) != D("print.start", ("print", "a"), "j1", None):
        say("开打的请求没标明内容是 JSON：上游不读里面的 printer，我们也不能按它记")

    loop = asyncio.new_event_loop()
    try:
        with tempfile.TemporaryDirectory(dir="/dev/shm" if os.path.isdir("/dev/shm") else None) as tmp:
            errs += stored(farm, pathlib.Path(tmp)) + gated(farm, pathlib.Path(tmp), caller(loop))
    finally:
        loop.close()
    return errs


def configured(farm):
    """从环境变量读怎么认人（read_rules），和没有登录（open）时怎么认。"""
    errs = []
    say = errs.append
    P, R = farm.Person, farm.Rules
    for env, want in (
            ({}, R(True, "owner", admins=frozenset())), ({"LOFT_AUTH": "", "LOFT_OWNER": " "}, R(True, "owner", admins=frozenset())),
            ({"LOFT_AUTH": " Open ", "LOFT_OWNER": "Kim"}, R(True, "kim", admins=frozenset())),
            ({"LOFT_AUTH": "proxy"}, R(False, "", "x-auth-request-email", "x-auth-request-groups", frozenset(), "")),
            ({"LOFT_AUTH": "proxy", "LOFT_AUTH_USER_HEADER": "Remote-User", "LOFT_AUTH_GROUPS_HEADER": "Remote-Groups", "LOFT_ADMIN_GROUPS": "Makers, EXAMPLE\\Admins ,", "LOFT_MAIL_DOMAIN": "@Example.com"},
             R(False, "", "remote-user", "remote-groups", frozenset({"makers", "example\\admins"}), "example.com")),
            *(({"LOFT_AUTH": "proxy", **bad}, None) for bad in ({"LOFT_AUTH_USER_HEADER": "two words"}, {"LOFT_AUTH_USER_HEADER": "x-loft-user"}, {"LOFT_AUTH_GROUPS_HEADER": "x-loft-gate"}, {"LOFT_AUTH_USER_HEADER": "X-Loft-System"})),
            ({"LOFT_AUTH": "none"}, None), ({"LOFT_AUTH": "openn"}, None), ({"LOFT_OWNER": "system"}, None), ({"LOFT_OWNER": "a b"}, None)):
        try:
            got = farm.read_rules(env)
        except SystemExit as e:
            got = None if e.code and isinstance(e.code, str) else e
        if got != want:
            say(f"认人的规则：{env} 应当读成 {want or '写错了，不起来'}，得到 {got}")
    # 没有登录：外面来的都是同一个人、都是管理员，自称是谁都不算；本机来的照旧不算
    rules = R(True, "owner", admins=frozenset())
    for headers, client, want in (({}, "10.0.0.9", P("owner", (), True)), ({"x-auth-request-email": "ann", "x-auth-request-groups": "x"}, "10.0.0.9", P("owner", (), True)),
                                  ({}, "127.0.0.1", None), ({}, "10.0.0.5", None), ({"x-loft-system": "k3y"}, "127.0.0.1", P("system", (), True)), ({"x-loft-system": "k3y"}, "10.0.0.9", P("owner", (), True))):
        got = farm.person(headers, client, "k3y", "10.0.0.5", rules)
        if got != want:
            say(f"没有登录时认人：{headers} 从 {client} 来，应当是 {want}，得到 {got}")
    # 网关用的头可以换；没写哪些组是管理员，过了网关的就都是；没写邮箱域，邮箱形式的一律不认
    rules = R(False, "", "remote-user", "remote-groups", frozenset(), "")
    for headers, want in (({"remote-user": "Ann", "remote-groups": "b,a"}, P("ann", ("a", "b"), True)), ({"x-auth-request-email": "ann"}, None), ({"remote-user": "ann@example.com"}, None), ({"remote-user": "ann@"}, None)):
        got = farm.person(headers, "10.0.0.9", "k3y", "10.0.0.5", rules)
        if got != want:
            say(f"网关换了别的头：{headers} 应当是 {want}，得到 {got}")
    return errs


def stored(farm, tmp):
    """活动、人、归属的存取。"""
    errs = []
    say = errs.append
    P = farm.Person
    now = [1_800_000_000.0]  # 2027-01-15T08:00:00Z
    book = farm.Book(tmp / "farm.db", clock=lambda: now[0])
    # ---- 活动
    book.record("ann", "web", "print.start", printer="left", target="cup.gcode")
    now[0] += 10
    book.record("bob", "api", "speed.set", printer="right", detail="Sport", reason="why", actor="agent-7", ok=False)
    now[0] += 10
    book.record("ann", "web", "print.stop", printer="left")
    got = book.events()
    if [e["action"] for e in got] != ["print.stop", "speed.set", "print.start"] or got[1] != {
            "at": "2027-01-15T08:00:10Z", "by": "bob", "via": "api", "actor": "agent-7", "action": "speed.set", "printer": "right",
            "target": None, "detail": "Sport", "reason": "why", "ok": False} or got[0]["ok"] is not True:
        say(f"活动要新的在前，每一项原样读回：{got}")
    for how, want in (({"by": "ann"}, 2), ({"printer": "right"}, 1), ({"by": "ann", "printer": "right"}, 0), ({"limit": 1}, 1), ({"limit": 0}, 1),
                      ({"limit": 99999}, 3), ({"since": now[0] - 15}, 2), ({"since": now[0] + 1}, 0), ({"by": "x' OR '1'='1"}, 0)):
        if len(book.events(**how)) != want:
            say(f"活动按 {how} 查应当有 {want} 条，得到 {len(book.events(**how))}")
    if (farm.moment("2027-01-15T08:00:10Z"), farm.moment("2027-01-15T08:00:10"), farm.moment("2027-01-15T16:00:10+08:00"), farm.moment("yesterday"),
            farm.moment(None)) != (now[0] - 10, now[0] - 10, now[0] - 10, None, None):
        say("API 里的时刻换算不对（没写时区的按 UTC；读不懂的当没给，不能当成 0，也不能出错）")
    # ---- 人
    ann, late = P("ann", ("printer-admins",), True), P("ann", ("staff",), False)
    came = now[0]
    book.record("ann", "web", "sign-in")  # 进站不算一次操作
    first = [book.seen(ann), book.seen(ann)]
    now[0] += 30
    book.seen(late)
    if first != [True, False] or book.people()[0]["last_seen"] != farm.stamp(came) or book.people()[0]["admin"] is not True:
        say(f"人：第一次来算进站；一分钟内再来不重复记：{first} {book.people()}")
    now[0] += 3600
    again = book.seen(late)
    now[0] += farm.AWAY_S
    back = book.seen(late)
    people = book.people()
    if again or not back or people != [{"name": "ann", "first_seen": farm.stamp(came), "last_seen": farm.stamp(now[0]), "groups": ["staff"],
                                        "admin": False, "actions": 2, "prints": 0}]:
        say(f"人：隔了很久再来才又算一次进站；组与管理员身份以最近一次为准：{again} {back} {people}")
    # ---- 归属
    if book.owner("job", 1) is not None:
        say("没记过的打印不能有主")
    book.set_owner("job", 1, "ann")
    book.set_owner("job", 1, "bob")
    book.set_owner("file", 1, "cat")
    book.set_owner("file", 7, "dan")
    if (book.owner("job", "1"), book.owner("file", 1), book.owner("job", 7), book.owners("job")) != ("bob", "cat", None, {"1": "bob"}):
        say("归属按种类分开记，重记以后一次为准")
    book.set_owner("file", 9, "ann")
    if book.people()[0]["prints"] != 0 or [book.set_owner("job", 2, "ann"), book.people()[0]["prints"]][1] != 1:
        say("人名下的打印次数只数打印记录，不数文件")
    book.set_running("p1", "ann")
    if book.running_by("p1") != "ann" or book.live():
        say("刚按下开打：这台打印机名下应当有意向，但还不算在打")
    now[0] += farm.INTENT_S + 1
    if book.running_by("p1") is not None or book.started("p1") is not None or book.live():
        say("意向放久了不算：打印机后来才开始的那一次不是他的")
    book.set_running("left-kobra-s1", "ann")
    now[0] += 30
    book.set_running("p1", "bob")
    if book.started("p1", "left-kobra-s1", None, "") != "bob" or book.live() != {"p1": "bob"} or book.running_by("left-kobra-s1"):
        say("认领要取这台打印机名下最近的那一笔意向，别的叫法下的意向一并清掉")
    now[0] += 5 * 3600
    if book.running_by("p1") != "bob":
        say("打印开始以后，不管打多久都算他的")
    book.set_running("p1", "eve")
    if book.live() != {"p1": "bob"} or book.running_by("p1") != "bob":
        say("打印途中有人又按了一次：不能把正在打的这一次改到她名下")
    book.clear_running("p1", "bob")
    book.clear_running("p1", "ann")
    if book.live() != {"p1": "bob"} or book.running_by("p1") != "bob":
        say("收回意向只动没被认领的那一笔：正在打的这一次不能被收掉，别人的意向也不能")
    book.clear_running("p1", "eve")
    with book.open() as db:
        if db.execute("SELECT COUNT(*) FROM running WHERE key = 'p1'").fetchone()[0] != 1:
            say("收回意向：她自己那一笔要真的删掉")
    book.set_running("k9", "bob")
    book.clear_running("k9", "ann")
    if book.running_by("k9") != "bob" or [book.clear_running("k9", "bob"), book.running_by("k9")][1] is not None:
        say("收回意向只收自己的：别人按下的那一笔还在；自己的收得掉")
    # 文件还在往打印机传（几分钟）的时候又有人按，那一次会被拒绝、收回：先前那一笔要放回去，不然这一次打印就没有人名了
    book.set_running("p7", "ann")
    for names, back in ((("bob",), "bob"), (("bob", "eve"), "bob eve"), (("bob", "eve"), "eve bob"), (("bob", "ann", "eve"), "ann eve bob"), (("ann",), "ann")):
        for name in names:
            now[0] += 5
            book.set_running("p7", name)
        for name in back.split():
            book.clear_running("p7", name)
        if book.running_by("p7") != "ann":
            say(f"ann 开着，{names} 又按、先后被拒（{back}）：这台名下应当还是 ann，不是 {book.running_by('p7')}")
    book.set_running("p7", "bob")
    book.clear_running("p7", "ann")
    if book.running_by("p7") != "bob":
        say("先按的那一次自己没开成：收回的是她那一笔，后来按的那一位还在")
    book.set_running("p7", "eve")
    book.clear_running("p7", "eve")
    if book.running_by("p7") != "bob":
        say("已经收回的那一笔不能再被放回来")
    book.set_running("p7", "cat")
    book.set_running("p7", "eve")
    book.clear_running("p7", "eve")
    if book.running_by("p7") != "cat" or [book.clear_running("p7", "cat"), book.running_by("p7")][1] != "bob":
        say("没被拒的有好几笔时，放回去的是最近的那一笔")
    again = farm.Book(tmp / "farm.db", clock=lambda: now[0])  # 站点在他的文件还在传的时候重启了，这一层什么都不记得，只剩库里那一行
    again.set_running("p7", "eve")
    again.clear_running("p7", "eve")
    if again.running_by("p7") != "bob" or again.started("p7") != "bob" or again.live().get("p7") != "bob":
        say("站点重启以后有人又按、被拒：重启之前按的那一笔一样要放回去，打印机报出任务时认到他名下")
    again.set_running("p7", "eve")
    again.clear_running("p7", "eve")
    if again.ended("p7") != "bob" or again.running_by("p7") is not None or again.started("p7") is not None:
        say("已经认领、打完了的那一笔，不能因为后来有人被拒又冒出来，算到下一次打印头上")
    book.set_running("p8", "ann")
    now[0] += farm.INTENT_S - 1
    book.set_running("p8", "bob")
    book.clear_running("p8", "bob")
    if book.running_by("p8") != "ann" or [now.__setitem__(0, now[0] + 2), book.running_by("p8")][1] is not None:
        say("放回去的那一笔照她按下的那一刻算时间，不从头算起")
    book.set_running("p8", "bob")
    if [len(x) for k, x in book.asked.items() if k == "p8"] != [1]:
        say("过了时候的那几笔要丢掉，不能越积越多")
    book.clear_running("p8", "bob")
    book.set_running("p1", "eve")  # 打印途中她又按了一次，这一笔一直没被认领
    if book.ended("p1", 5) != "bob" or book.owner("job", 5) != "bob" or book.live():
        say("打印结束要记到打印记录上，这台打印机随即不再算在打")
    if book.ended("p1", 6) is not None or book.owner("job", 6) is not None:
        say("只按过、没开始的那一笔意向不算一次打印：结束时不能记给她")
    book.set_running("p5", "bob")
    book.started("p5")
    now[0] += 60
    if book.started("p5") is not None or book.live():
        say("上一次的结束没收到（站点重启过），打印机又自己开始了一次：没人按过，不能沿用上一次的人名")
    book.set_running("p2", "ann")
    book.started("p2")
    if book.ended("p2") != "ann" or "None" in book.owners("job"):
        say("结束时没有打印记录的编号：只结算，不记")
    keep, trim = farm.KEEP, farm.TRIM
    farm.KEEP, farm.TRIM = 30, 20
    for _ in range(100):
        book.record("zed", "web", "other")
    farm.KEEP, farm.TRIM = keep, trim
    with book.open() as db:
        left = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    if not 30 <= left <= 50:
        say(f"活动只留最近的若干条：103 条里留了 {left} 条")
    return errs


def gated(farm, tmp, call):
    """包在最外面的那一层。"""
    errs = []
    say = errs.append
    P = farm.Person
    now, asked, told, deaf = [1_800_000_000.0], [], [], {"eve"}

    async def resolve(kind, ref):
        asked.append((kind, ref))
        if ref == "boom":
            raise OSError("down")
        if kind == "file" and any(g["method"] == "DELETE" and g["path"] == f"/print/api/jobs/{ref}" for g in site.got):
            return None  # 删掉以后就问不到它叫什么了
        return {"pf": {"p1": "left-kobra-s1"}, "print": {"": "right-kobra-s1", "a": "left-kobra-s1"}, "file": {"j1": "cup.gcode", "j2": "lid.gcode"}}.get(kind, {}).get(ref)

    async def tell(name):
        told.append(name)
        if name in deaf:
            raise OSError("down")
    book = farm.Book(tmp / "gate.db", clock=lambda: now[0])
    site = Site()
    gate = farm.Gate(site, book, resolve=resolve, tell=tell, api_host="api.farm.test", manage="https://gateway.test/access", key="k3y", door="d00r", rules=RULES(farm))
    me = {"x-auth-request-email": "ann", "x-auth-request-groups": "printer-admins", "host": "printers.test"}
    staff = {"x-auth-request-email": "bob", "x-auth-request-groups": "staff", "host": "printers.test"}
    js = {"content-type": "application/json"}
    last = lambda: book.events(limit=1)[0]  # noqa: E731

    if call(gate, "GET", "/api/printers", {"host": "printers.test", "x-loft-user": "ann"}) != (200, b"inner") or site.got[-1]["who"] is not None \
            or "x-loft-user" in site.got[-1]["headers"]:
        say("没登录的人只看不改，要照常放行；他自己写的 x-loft-user 不能往里传")
    if call(gate, "POST", "/api/printers/p1/control", {"host": "printers.test", "x-loft-user": "ann", **js}, b'{"action":"stop"}')[0] != 401 or len(site.got) != 1:
        say("没登录的人不许改东西（自己写一个 x-loft-user 头不算登录），请求不能到站点")
    for method, path in (("PUT", "/slicer/api/printer-connections/c1"), ("DELETE", "/print/api/jobs/j1"), ("PATCH", "/api/printers/p1"),
                         ("POST", "/slicer/api/jobs/77/send"), ("POST", "/slicer/api/preferences")):
        if call(gate, method, path, {"host": "printers.test", "x-loft-user": "ann"})[0] != 401 or len(site.got) != 1:
            say(f"没登录的人不许改东西：{method} {path} 也要 401，不能到站点")
    if book.events() or told:
        say("被挡在门外的请求不记活动（没有人名可记），也不去告诉「打印」页")
    for odd, client, want in (({"x-auth-request-email": "ann b"}, "10.0.0.9", 403), ({"x-auth-request-email": "ann b"}, "127.0.0.1", 401),
                              ({"x-auth-request-email": "ann"}, "127.0.0.1", 401), ({"x-auth-request-groups": "printer-admins"}, "10.0.0.9", 401)):
        if call(gate, "POST", "/api/printers/p1/plate", {**odd, "host": "printers.test"}, client=client)[0] != want or len(site.got) != 1 or book.events():
            say(f"进不来的写请求（{odd} 从 {client}）要回 {want}：过了登录却读不出账号名的回 403（别让人再去登录），其余 401；都不能到站点、不记活动")
    status, _ = call(gate, "POST", "/api/printers/p1/panel", {**me, **js, "x-loft-user": "eve", "x-loft-system": "k3y"}, b'{"action": "speed", "level": 3}')
    inner = site.got[-1]
    if status != 200 or inner["body"] != b'{"action": "speed", "level": 3}' or inner["headers"].get("x-loft-user") != "ann" \
            or "x-loft-system" in inner["headers"] or inner["who"] != P("ann", ("printer-admins",), True):
        say(f"登录的人改东西：请求内容要原样到站点，往里传的名字是认出来的那个，不是请求自己带的：{status} {inner}")
    if {k: last()[k] for k in ("by", "via", "action", "printer", "detail", "ok")} != {
            "by": "ann", "via": "web", "action": "speed.set", "printer": "left-kobra-s1", "detail": "Sport", "ok": True}:
        say(f"改速度没有记成一行活动：{last()}")
    if book.running_by("left-kobra-s1") or book.running_by("p1"):
        say("只有开打才留下「谁按的」，别的操作不留")
    if [e["action"] for e in book.events()] != ["speed.set", "sign-in"]:
        say(f"第一次来要记一次进站，之后不重复记：{[e['action'] for e in book.events()]}")
    call(gate, "POST", "/print/api/printer/speed/1", me, query="printer=a")
    if (last()["action"], last()["printer"], last()["detail"]) != ("speed.set", "left-kobra-s1", "Silent"):
        say(f"打印机写在地址的 ?printer= 里时也要认出来：{last()}")
    site.status = 409
    call(gate, "POST", "/api/printers/p1/control", {**me, **js}, b'{"action":"pause"}')
    if (last()["action"], last()["ok"]) != ("print.pause", False):
        say(f"站点拒绝的操作也要记，记成没成：{last()}")
    site.status = 403
    for more, want in (({"sec-fetch-site": "cross-site"}, "other-site"), ({"sec-fetch-site": "same-site"}, "other-site"), ({"origin": "http://evil.test"}, "other-site"), ({"origin": "null"}, "other-site"),
                       ({"sec-fetch-site": "same-origin", "origin": "http://evil.test"}, "print.pause"), ({"origin": "http://printers.test"}, "print.pause"), ({}, "print.pause")):
        call(gate, "POST", "/api/printers/p1/control", {**me, **js, **more}, b'{"action":"pause"}')
        if (last()["action"], last()["by"], last()["ok"], last()["printer"]) != (want, "ann", False, None if want == "other-site" else "left-kobra-s1"):
            say(f"别的网站借浏览器发来、被挡下的，写明是别的网站发来的，不写成这个人按了暂停：{more} {last()}")
    call(gate, "POST", "/slicer/api/preferences", {**me, "sec-fetch-site": "cross-site"})
    if last()["action"] != "other-site":
        say("别的网站发来的，不管要改什么都记一行")
    site.status = 409
    call(gate, "POST", "/api/printers/p1/control", {**me, **js, "sec-fetch-site": "cross-site"}, b'{"action":"pause"}')
    if last()["action"] != "print.pause":
        say(f"没有挡下（不是 403）的，照实写是什么操作：{last()}")
    site.status = RuntimeError("upstream broke")
    if call(gate, "POST", "/api/printers/p1/plate", me)[0] != 599 or (last()["action"], last()["ok"]) != ("plate.cleared", False):
        say("站点出错：错误要原样往外抛，这一次也要记成没成")
    site.status = 200
    site.peek = lambda: (book.running_by("left-kobra-s1"), book.running_by("a"))
    call(gate, "POST", "/print/api/jobs/j1/print", {**me, **js, "x-loft-user": "eve"}, b'{"printer": "a"}', query="printer=zz")
    if site.got[-1]["peek"] != ("ann", "ann") or site.got[-1]["body"] != b'{"printer": "a"}':
        say(f"开打：「谁按的」要在请求交给上游之前记好（打印机报出任务比上游的答复早），请求内容原样交过去：{site.got[-1]}")
    site.peek = None
    if (last()["action"], last()["printer"], last()["target"]) != ("print.start", "left-kobra-s1", "cup.gcode") \
            or book.running_by("left-kobra-s1") != "ann" or book.running_by("a") != "ann":
        say(f"网页上开打：记下文件名和打印机（请求内容里点的那台），并留下「谁按的」等打印机认领；名字是登录的那个人：{last()}")
    if book.running_by("left-kobra-s1") == "eve" or book.running_by("zz"):
        say("开打的人不能是请求自己带的 x-loft-user；地址上点的那台没被用到，不能留下意向")
    site.status = 409
    call(gate, "POST", "/print/api/jobs/j1/print", {**staff, **js}, b'{"printer": ""}')
    if book.running_by("right-kobra-s1") is not None or (last()["by"], last()["printer"], last()["ok"]) != ("bob", "right-kobra-s1", False):
        say(f"没点名打印机 = 「打印」页的第一台，也要换成名字；没开成的那一次不能留下「谁按的」：{last()}")
    for status in (502, RuntimeError("upstream broke")):
        site.status = status
        call(gate, "POST", "/print/api/jobs/j1/print", {**staff, **js}, b'{"printer": ""}')
        if book.running_by("right-kobra-s1") != "bob" or last()["ok"] is not False:
            say(f"上游出错、没答复（{status}）：打印机也许已经开始了，「谁按的」先留着：{last()}")
        book.clear_running("right-kobra-s1", "bob")
    site.status = 200
    site.peek = lambda: book.started("p1", "left-kobra-s1")  # 打印机抢在上游答复之前报出了任务
    call(gate, "POST", "/api/printers/p1/start", staff)
    if site.got[-1]["peek"] != "bob" or book.live() != {"p1": "bob"} or book.running_by("left-kobra-s1") != "bob" and book.running_by("p1") != "bob":
        say(f"打印机在上游答复之前就报出任务：这一次也要认到按下的人名下：{site.got[-1]['peek']} {book.live()}")
    site.peek = None
    with book.open() as db:
        if db.execute("SELECT COUNT(*) FROM running WHERE live = 0 AND who = 'bob'").fetchone()[0]:
            say("认领之后不能再留下一笔没人认的意向（下一个在打印机上直接开的任务会被算到他头上）")
    book.ended("p1")
    site.status = 200
    call(gate, "POST", "/print/api/jobs/j1/print", {**me, **js}, b'{"printer": "a"}')
    site.status = 409
    call(gate, "POST", "/print/api/jobs/j2/print", {**staff, **js}, b'{"printer": "a"}')
    if [(e["by"], e["target"], e["ok"]) for e in book.events(limit=2)] != [("bob", "lid.gcode", False), ("ann", "cup.gcode", True)] \
            or book.running_by("left-kobra-s1") != "ann" or book.running_by("a") != "ann" or book.started("p1", "left-kobra-s1") != "ann":
        say(f"ann 开了、打印机还没动起来，bob 又按、被拒：活动里各记各的，这一次打印仍要认到 ann 名下：{book.events(limit=2)} {book.live()}")
    site.status = 200
    book.ended("p1")
    book.clear_running("a", "ann")
    big = b'{"pad": "' + b"x" * (farm.BODY + 9) + b'", "printer": "a"}'
    for key in ("left-kobra-s1", "right-kobra-s1", "a", ""):  # 前面几段留下的「谁按的」先清掉，下面才看得出这一次有没有新留
        for name in ("ann", "bob"):
            book.clear_running(key, name)
    call(gate, "POST", "/print/api/jobs/j1/print", {**me, **js}, big)
    if site.got[-1]["body"] != big or (last()["action"], last()["printer"], last()["target"]) != ("print.start", None, "cup.gcode") \
            or "too long" not in (last()["detail"] or "") or any(book.running_by(k) for k in ("left-kobra-s1", "right-kobra-s1", "a", "")):
        say(f"开打的请求内容太长、读不全：照样完整交给上游，但是哪一台不猜（不记成第一台），也不留「谁按的」：{last()}")
    call(gate, "POST", "/print/api/jobs/j1/print", me, big, query="printer=a")
    if (last()["action"], last()["printer"], last()["detail"]) != ("print.start", "left-kobra-s1", None) or book.running_by("left-kobra-s1") != "ann":
        say(f"没标明内容是 JSON 的开打，上游只看地址上的 ?printer=：内容再长，哪一台也是清楚的：{last()}")
    book.clear_running("left-kobra-s1", "ann")
    book.clear_running("a", "ann")
    call(gate, "POST", "/api/printers/p1/start", {**me, **js}, b'{"pad": "' + b"x" * (farm.BODY + 9) + b'"}')
    if (last()["action"], last()["printer"]) != ("print.start", "left-kobra-s1") or book.running_by("p1") != "ann":
        say(f"是哪一台写在地址上的，内容再长也认得出：{last()}")
    book.clear_running("p1", "ann")
    book.clear_running("left-kobra-s1", "ann")
    call(gate, "POST", "/print/api/jobs/zz/print", {**me, **js}, b'{"printer": "boom"}')
    if (last()["printer"], last()["target"], last()["ok"]) != (None, "zz", True):
        say(f"换不成名字（问不到、没有这个编号）时操作照常，名字留空、文件留编号：{last()}")
    call(gate, "POST", "/slicer/api/jobs/77/send", {**staff, "x-loft-user": "eve"})
    if told != ["bob"] or last()["action"] != "file.send" or site.got[-1]["path"] != "/slicer/api/jobs/77/send":
        say(f"从切片页送文件：放行之前先告诉「打印」页是谁送的（登录的那个人，不是请求自己带的名字）：{told} {last()}")
    call(gate, "POST", "/slicer/api/jobs/78/send", {"x-auth-request-email": "eve", "host": "printers.test"})
    if site.got[-1]["path"] != "/slicer/api/jobs/78/send" or last()["by"] != "eve":
        say("告诉不到「打印」页时，文件照送")
    count = len(book.events())
    call(gate, "POST", "/slicer/api/preferences", {**me, **js}, b"{}")
    call(gate, "GET", "/api/printers", me)
    if len(book.events()) != count or told != ["bob", "eve"]:
        say("切片页的自动保存和只看不改的请求不记活动，也不去告诉「打印」页")
    for path in ("/slicer/api/v1/slices/79/send", "/slicer/api/v1/jobs/79/send", "/slicer/api/printer-connections/c1/files"):
        del told[:]
        call(gate, "POST", path, staff)
        if told != ["bob"] or (last()["action"], last()["by"]) != ("file.send", "bob") or site.got[-1]["path"] != path:
            say(f"送文件的另外几种写法也要认：{path} {told} {last()}")
    for status in (409, 302, 500, RuntimeError("upstream broke")):
        del told[:]
        site.status = status
        call(gate, "POST", "/slicer/api/jobs/80/send", staff)
        if told != ["bob", None] or (last()["action"], last()["ok"]) != ("file.send", status == 302):
            say(f"Send 没被接受（{status}）：留给它的那张条子要收回，不能落到下一个人的文件上：{told} {last()}")
    deaf.add(None)
    del told[:]
    site.status = 409
    if call(gate, "POST", "/slicer/api/jobs/80/send", staff)[0] != 409 or told != ["bob", None]:
        say("条子收不回（「打印」页不通）时，这一次请求的结果照原样回")
    deaf.discard(None)
    site.status = 200
    del told[:]
    call(gate, "POST", "/slicer/api/jobs/81/send", staff)
    if told != ["bob"]:
        say(f"Send 成了：条子留给收件口用，不能收回：{told}")
    before = len(site.got)
    for method in ("POST", "DELETE", "GET"):
        if call(gate, method, "/print/api/sender", {**me, "x-loft-user": "eve"})[0] != 404 or len(site.got) != before:
            say(f"「打印」页收条子的那个地址只给本层从里面叫，浏览器来的 {method} 一律 404")
        if call(gate, method, "/print/api/sender/", me)[0] != 404 or call(gate, method, "/print/api/sender/x", me)[0] != 404 or len(site.got) != before:
            say(f"收条子的那个地址后面再接东西（{method}）也不给：对面会不会把它当成同一个地址，不由我们说了算")
    # 本层认的地址与对面真正执行的地址必须是同一个。httpx 0.29.0 把 # 和它后面的丢掉
    # （/api/sender#x 发出去是 /api/sender，查询串里的也一样）、%0A 原样发、// 原样发；对面 starlette 0.31.1 的路由对结尾多一个换行的
    # 地址照样算对上。所以这些写法一律当场 400：不转发、不留条子、不记成别的操作。
    def landed(raw):
        """上游 shell.py 的 _forward（切掉 /应用名）+ httpx（丢掉 # 之后的）+ 对面解码：对面的路由最后看到的地址。
        「切片」那一边自己还认一个前缀（compose.yaml 的 ORCA_WEB_BASE_PATH=/slicer；PancakeSlicer http.go 的 underBasePath，
        里面是 Go 的 http.StripPrefix）：解码后的地址以 /slicer/ 开头、原样的地址也以 /slicer/ 开头，就再切掉一个，只切一次；
        解码后对得上、原样的对不上（%73licer、slicer%2F），或者正好就是 /slicer，它什么也不执行——返回 None。
        读数取自用它自己的路由源码搭的对面：/slicer/slicer/api/jobs/81/send 执行了 POST /api/jobs/{id}/send；
        三个连写的只切一次、落在没有这条路由的 /slicer/api/…；/slicer/%73licer/… 是 404；/slicer/slicer%2Fapi/… 是 307、什么也不执行。
        （后两种本层照样拒：按解码后的地址比，不去赌对面哪一版怎么解码。）"""
        app = raw.split("/")[1]
        sent = raw[len("/" + app):].split("#")[0]
        there = urllib.parse.unquote(sent)
        if app == "slicer" and (there == "/slicer" or there.startswith("/slicer/")):
            return there[len("/slicer"):] if sent.startswith("/slicer/") else None
        return there
    rows = lambda: len(book.events(100000))  # noqa: E731
    # 应用名连写两遍：对面执行的是不连写的那个操作，本层按连写的地址认不出来。先证实模型里对面真的会执行（不然下面的 400 就只是多拦了一种
    # 无害的写法），再要求本层一律当场 400。
    for raw, runs in (("/slicer/slicer/api/jobs/81/send", "/api/jobs/81/send"), ("/slicer/slicer/api/v1/slices/81/send", "/api/v1/slices/81/send"),
                      ("/slicer/slicer/api/printer-connections/p1/control", "/api/printer-connections/p1/control"),
                      ("/slicer/slicer%2Fapi/jobs/81/send", None), ("/slicer/slicer/api/printer-connections/p1/co%6Etrol", "/api/printer-connections/p1/control"),
                      ("/slicer/slicer/slicer/api/jobs/81/send", "/slicer/api/jobs/81/send"), ("/slicer/%73licer/api/jobs/81/send", None),
                      ("/slicer/slicer", None), ("/slicer/Slicer/api/jobs/81/send", "/Slicer/api/jobs/81/send"),
                      ("/slicer/api/jobs/slicer/send", "/api/jobs/slicer/send"), ("/print/print/api/jobs/J1/print", "/print/api/jobs/J1/print")):
        if landed(raw) != runs:
            say(f"测试里对面的模型：{raw} 该落在 {runs!r}，算出来是 {landed(raw)!r}")
    for method, raw, query in (("POST", "/print/api/sender#x", ""), ("POST", "/print/api/sender%0A", ""), ("DELETE", "/print/api/sender#x", ""),
                               ("DELETE", "/print/api/sender%0a", ""), ("POST", "/slicer/api/jobs/81/send#x", ""),
                               ("POST", "/print/api/jobs/J1/print#x", ""), ("POST", "/print/api/printer/command/stop#x", ""),
                               ("POST", "/print/api/printer/command/stop%0A", ""), ("GET", "/%70rint/api/printers", ""),
                               ("POST", "/%70rint/api/jobs/J1/print", ""), ("POST", "/print//api/jobs/J1/print", ""),
                               ("POST", "/print/api/printer/bed-clear", "printer=a#b"), ("GET", "/print/api/printers", "#"),
                               ("GET", "/slicer/api/catalog/filaments/PLA%2FX#y", ""), ("GET", "/%73licer/api/catalog/filaments/PLA%2FX", ""),
                               ("GET", "/slicer/api/catalog/filaments/PLA%2FX%0A", ""), ("POST", "/print/api/jobs/J1/print%0D", ""),
                               ("POST", "/print/api/jobs/J1/print%00", ""), ("GET", "/api/printers#x", ""),
                               # 第一段中间带 %（切歪之后连要去的主机名都变了）
                               ("POST", "/pr%69nt/api/jobs/J1/print", ""), ("GET", "/pr%69nt/api/printers", ""), ("POST", "/sl%69cer/api/jobs/81/send", ""),
                               # 应用名连写两遍：送文件、开打、控制、改删打印机连接，只读的也一样
                               ("POST", "/slicer/slicer/api/jobs/81/send", ""), ("POST", "/slicer/slicer/api/v1/slices/81/send", ""),
                               ("POST", "/slicer/slicer/api/v1/jobs/81/send", ""),
                               ("POST", "/slicer/slicer/api/printer-connections/p1/files", "name=a.gcode&start=1"),
                               ("POST", "/slicer/slicer/api/printer-connections/p1/control", ""), ("PUT", "/slicer/slicer/api/printer-connections/p1", ""),
                               ("DELETE", "/slicer/slicer/api/printer-connections/p1", ""),
                               ("POST", "/slicer/slicer/api/printer-connections/p1/co%6Etrol", ""), ("POST", "/slicer/%73licer/api/jobs/81/send", ""),
                               ("POST", "/slicer/slicer", ""), ("POST", "/slicer/slicer/", ""), ("POST", "/slicer/slicer/slicer/api/jobs/81/send", ""),
                               ("GET", "/slicer/slicer/api/jobs/81", ""), ("GET", "/slicer/slicer/api/catalog/filaments/PLA%2FX", ""),
                               ("GET", "/slicer/slicer%2Fapi/catalog/filaments/PLA", ""), ("HEAD", "/slicer/slicer/api/jobs/81", ""),
                               ("POST", "/print/print/api/jobs/J1/print", ""), ("GET", "/print/print/api/printers", "")):
        before, count = len(site.got), rows()
        del told[:]
        got = call(gate, method, urllib.parse.unquote(raw), {**staff, **js}, b'{"printer": "a"}', raw=raw, query=query)
        if got[0] != 400 or len(site.got) != before or told or rows() != count:
            say(f"{method} {raw}{'?' + query if query else ''}：本层读到的地址与对面会执行的（{landed(raw)!r}）不是同一个，要当场 400、"
                f"不转发、不留条子、不记：{got[0]} 转发了 {len(site.got) - before} 次 条子 {told} 多记了 {rows() - count} 行")
    # 对照：正常的写法照常转发，而且对面看到的就是本层认的那一个
    for method, raw in (("GET", "/print/api/printers"), ("GET", "/print/api/jobs/a%20b"), ("GET", "/slicer/api/catalog/filaments/PLA%2FX"),
                        ("GET", "/print/api/jobs/%E6%96%87"), ("GET", "/print/"), ("GET", "/slicer/"), ("GET", "/slicer/api/jobs/slicer"),
                        ("GET", "/print/api/jobs/print/print"), ("GET", "/slicer/slicer-x.js"), ("GET", "/slicer/Slicer/api/jobs/81")):
        before, path = len(site.got), urllib.parse.unquote(raw)
        if call(gate, method, path, staff, raw=raw)[0] != 200 or len(site.got) != before + 1 or landed(raw) != path[len("/" + path.split("/")[1]):]:
            say(f"{method} {raw} 是正常的写法：要照常转发，对面看到的地址（{landed(raw)!r}）就是本层认的那一个")
    # 任务编号正好叫 slicer 的那一份照常送、照常记、照常留条子：只有紧跟在应用名后面的那一段才算连写
    del told[:]
    if call(gate, "POST", "/slicer/api/jobs/slicer/send", staff)[0] != 200 or told != ["bob"] or (last()["action"], last()["by"]) != ("file.send", "bob"):
        say(f"POST /slicer/api/jobs/slicer/send 是正常的写法：要转发、记成 bob 送文件、条子留给 bob：{told} {last()}")
    # 方法名不是全大写字母的：上游转发前会把它改成大写，对面照做；本层按大写的名字认，认成「不是只看不改、也不是哪种操作」
    for method in ("post", "Post", "pOST", "delete", "get", "put", "P0ST", "POST ", "GET\n", ""):
        for path in ("/slicer/api/jobs/81/send", "/print/api/jobs/J1/print", "/api/printers/p1/control", "/api/v1/printers"):
            before, count = len(site.got), rows()
            del told[:]
            got = call(gate, method, path, {**staff, **js}, b'{"action":"stop"}')
            if got[0] != 400 or len(site.got) != before or told or rows() != count:
                say(f"方法名 {method!r}（{path}）不是全大写字母：要当场 400、不转发、不留条子、不记：{got[0]} 转发了 {len(site.got) - before} 次 "
                    f"条子 {told} 多记了 {rows() - count} 行")
    # 带两个 Content-Type：本层读到后一个、上游读前一个，同一份内容两边认成两种操作（开打的是哪一台会记错）
    for kinds in (("application/json", "text/plain"), ("text/plain", "application/json"), ("application/json", "application/json"),
                  ("application/json", "text/plain", "application/json"), ("text/plain",) * 4):
        for method, path, query in (("POST", "/print/api/jobs/J1/print", "printer=a"), ("POST", "/api/printers/p1/panel", ""), ("GET", "/api/printers", "")):
            before, count = len(site.got), rows()
            del told[:]
            heads = [*staff.items(), *(("Content-Type" if n % 2 else "content-type", kind) for n, kind in enumerate(kinds))]
            got = call(gate, method, path, heads, b'{"printer": "b"}', query=query)
            if got[0] != 400 or len(site.got) != before or told or rows() != count:
                say(f"{method} {path} 带不止一个 Content-Type（{kinds}）：要当场 400、不转发、不留条子、不记：{got[0]} 转发了 {len(site.got) - before} 次")
    before = len(site.got)
    if call(gate, "POST", "/api/printers/p1/control", [*me.items(), ("Content-Type", "application/json"), ("content-length", "17")], b'{"action":"stop"}')[0] != 200 \
            or len(site.got) != before + 1 or last()["action"] != "print.stop":
        say(f"只带一个 Content-Type（写法是 Content-Type）的请求照常：{last()}")
    padded = b'{"action": "temp", "heater": "bed", "target": 60, "pad": "' + b"x" * 20000 + b'"}'
    call(gate, "POST", "/api/printers/p1/panel", {**me, **js}, padded)
    if (last()["action"], last()["detail"]) != ("temperature.set", "bed 60 °C") or site.got[-1]["body"] != padded:
        say(f"请求里垫了两万字节的废话，上游照样照做：我们也要认出是改温度：{last()}")
    long = b'{"action": "temp", "pad": "' + b"x" * (farm.BODY + 9) + b'"}'
    call(gate, "POST", "/api/printers/p1/panel", {**me, **js}, long)
    if (last()["action"], last()["by"], last()["printer"]) != ("other", "ann", "left-kobra-s1") or site.got[-1]["body"] != long:
        say(f"请求内容再长也要完整到站点；我们自己只看前一段，看不全就记成 other（人和打印机照记）：{last()}")
    call(gate, "POST", "/api/printers/p1/control", me, b'{"action":"stop"}')
    if last()["action"] != "print.stop":
        say(f"没写 Content-Type 的请求，上游照样读内容：我们也要认出是停止：{last()}")
    call(gate, "POST", "/api/printers/p1/control", {**me, **js}, '{"action":"pause"}'.encode("utf-16"))
    if last()["action"] != "print.pause":
        say(f"内容是 UTF-16 的，上游照样读得懂：我们也要认出是暂停：{last()}")
    call(gate, "POST", "/api/printers/p1/control", {**me, **js}, b'{"action":["stop"]}')
    if (last()["action"], last()["by"], last()["detail"]) != ("other", "ann", "['stop']"):
        say(f"action 写成列表：不能出错，照样留一行：{last()}")
    call(gate, "POST", "/print/api/jobs/j2/print", me, b'{"printer": "a"}')
    if (last()["action"], last()["printer"], last()["target"]) != ("print.start", "right-kobra-s1", "lid.gcode"):
        say(f"开打的请求没标明是 JSON：上游不读里面的 printer，打的是它的第一台；记下的也得是第一台：{last()}")
    real = farm.deed
    farm.deed = lambda m, path, q="", b=None, t=True: real(m, path, q, b, t) if b is None else 1 / 0
    try:
        status, _ = call(gate, "POST", "/api/printers/p1/control", {**me, **js}, b'{"action":"stop"}')
    finally:
        farm.deed = real
    if status != 200 or (last()["action"], last()["by"], last()["detail"]) != ("other", "ann", "POST /api/printers/p1/control"):
        say(f"认不出是什么操作（我们自己出了错）：请求照常，也要留一行「有人改了东西」：{status} {last()}")
    pair = [("x-auth-request-email", "eve"), ("x-auth-request-email", "ann"), ("x-auth-request-groups", "printer-admins"), ("host", "printers.test")]
    call(gate, "POST", "/api/printers/p1/plate", pair)
    if last()["by"] != "ann" or site.got[-1]["headers"].get("x-loft-user") != "ann":
        say(f"同名的登录头来了两个：认后一个（入口写的那个盖在后面），并且只往里传这一个名字：{last()}")
    # 本机来的：拿得出启动钥匙的是 setup 那一步（system）；其余的（站点自己转发的那一跳、被人指使着发给自己的请求）只能看
    local = {"host": "127.0.0.1:8765", "x-loft-system": "k3y"}
    call(gate, "POST", "/api/printers/p1/plate", local, client="127.0.0.1")
    if (last()["by"], last()["action"]) != ("system", "plate.cleared") or "system" in [p["name"] for p in book.people()] or "x-loft-system" in site.got[-1]["headers"]:
        say("本机来的、带启动钥匙的请求算 system：能操作、记活动，但不算一个人；钥匙不往里传")
    call(gate, "POST", "/print/api/jobs/j1/print", {**me, **js}, b'{"printer": "a"}')
    call(gate, "POST", "/print/api/jobs/j1/print", {**local, **js}, b'{"printer": "a"}', client="127.0.0.1")
    if (last()["by"], last()["action"]) != ("system", "print.start") or book.running_by("left-kobra-s1") != "ann":
        say("本机来的开打不算在任何人名下，也不能顶掉别人刚按下的那一笔")
    count, before = len(book.events()), len(site.got)
    for forged in ({"host": "127.0.0.1:8765"}, {**me, "host": "127.0.0.1:8765"}, {**me, "x-forwarded-for": "10.0.0.9"}, {**me, "x-loft-system": "wrong"},
                   {**me, "x-loft-user": "ann", "x-auth-request-user": "ann"}):
        for client in ("127.0.0.1", "::1"):
            if call(gate, "POST", "/api/printers/p1/control", {**forged, **js}, b'{"action": "stop"}', client=client)[0] != 401:
                say(f"本机来的请求带着自称的登录头（{sorted(forged)}）不能改东西：站点会被人指使着给自己发请求")
    if len(book.events()) != count or len(site.got) != before or "ann" != book.people()[0]["name"] and False:
        say("本机来的冒名请求不能到站点，也不能在活动里留下别人的名字")
    if call(gate, "GET", "/api/printers", {**me, "host": "127.0.0.1:8765"}, client="127.0.0.1") != (200, b"inner") or site.got[-1]["who"] is not None \
            or call(gate, "GET", "/api/loft/me", {**me, "host": "127.0.0.1:8765"}, client="127.0.0.1")[0] != 401:
        say("本机来的、没有钥匙的请求只能看，而且不算任何人")
    # 站点连自己的容器地址发来的：对端就是它连到的这个地址。带什么登录头都不认，和回环一样
    count, before = len(book.events()), len(site.got)
    for forged in (me, {**me, "x-forwarded-for": "10.0.0.9"}, {**me, "x-loft-system": "wrong"}):
        if call(gate, "POST", "/api/printers/p1/control", {**forged, **js}, b'{"action": "stop"}', client="10.0.0.5")[0] != 401:
            say(f"站点连自己的地址发来的请求带着自称的登录头（{sorted(forged)}）不能改东西")
    if len(book.events()) != count or len(site.got) != before:
        say("站点连自己的地址发来的冒名请求不能到站点，也不能留下活动")
    if call(gate, "POST", "/api/printers/p1/plate", {"x-loft-system": "k3y"}, client="10.0.0.5")[0] != 200 or last()["by"] != "system":
        say("站点连自己的地址、带启动钥匙的，同样算 system")
    if call(gate, "POST", "/api/printers/p1/plate", {**me, **js}, b"{}", client="10.0.0.9", server="10.0.0.5")[0] != 200 or last()["by"] != "ann":
        say("入口连来的（对端不是这个容器自己的地址）照常认登录头")
    # 门钥匙：转给「打印」页的每个请求都带上，别处不带；请求自己带来的一律不认
    def passed(path, method="GET", headers=me, **more):
        call(gate, method, path, headers, **more)
        return [v for k, v in site.raw[-1] if k == "x-loft-gate"]
    if passed("/print/api/printers") != ["d00r"] or passed("/print/") != ["d00r"] or passed("/print/api/jobs/j1/print", "POST", {**me, **js}, body=b'{"printer": "a"}') != ["d00r"]:
        say("转给「打印」页的请求（看的、改的）都要带上门钥匙")
    if passed("/print/api/printers", headers={"host": "127.0.0.1:8765", "x-loft-system": "k3y"}, client="127.0.0.1") != ["d00r"]:
        say("setup 那一步经站点看「打印」页，也要带上门钥匙")
    if passed("/print/api/printers", headers={"host": "127.0.0.1:8765"}, client="127.0.0.1") != ["d00r"] or site.got[-1]["who"] is not None:
        say("没认出是谁的请求照样能看「打印」页（在容器里看页面）：只读的也要带上门钥匙。它们改不了东西，那在前面就拦了")
    if passed("/print/api/printers", headers={**me, "x-loft-gate": "evil"}) != ["d00r"] or passed("/print/api/printers", headers=[*me.items(), ("X-Loft-Gate", "evil"), ("x-loft-gate", "evil2")]) != ["d00r"]:
        say("请求自己带来的门钥匙要拿掉，只留这一层加的那一个")
    for path in ("/api/printers", "/slicer/api/projects", "/printx/api", "/overview/", "/print"):
        if passed(path, headers={**me, "x-loft-gate": "evil"}):
            say(f"不是转给「打印」页的请求（{path}）不带门钥匙，请求自己带来的也要拿掉")
    call(gate, "GET", "/api/v1/printers", {"host": "api.farm.test", "x-loft-gate": "evil"})
    if [v for k, v in site.raw[-1] if k == "x-loft-gate"]:
        say("给程序的那条路不带门钥匙")
    call(gate, "GET", "/print/ws", {**me, "x-loft-gate": "evil"}, kind="websocket")
    if [v for k, v in site.raw[-1] if k == "x-loft-gate"]:
        say("不是网页请求的（WebSocket）不带门钥匙，自己带来的也要拿掉")
    # 没有登录：外面来的都算 owner，看得到人员页，也改得了东西；本机来的还是只能看
    alone = farm.Book(tmp / "open.db", clock=lambda: now[0])
    free = farm.Gate(site, alone, key="k3y", rules=farm.Rules(True, "owner", admins=frozenset()))
    if call(free, "GET", "/api/loft/me") != (200, {"name": "owner", "admin": True, "groups": [], "open": True}) or call(free, "GET", "/api/loft/people")[1].get("gate") != {"groups": [], "manage": "", "open": True}:
        say(f"没有登录：我是 owner、是管理员，并且说明没有登录：{call(free, 'GET', '/api/loft/me')}")
    if call(free, "POST", "/api/printers/p1/plate")[0] != 200 or site.got[-1]["who"] != farm.Person("owner", (), True) or alone.events()[0]["by"] != "owner" \
            or call(free, "POST", "/api/printers/p1/plate", client="127.0.0.1")[0] != 401 or call(free, "POST", "/api/printers/p1/plate", client="10.0.0.5")[0] != 401:
        say("没有登录：外面来的改得了东西，记在 owner 名下；站点自己发给自己的照样改不了")
    # 网关换了别的头：给程序的那条路，新旧两种都要拿掉
    other = farm.Gate(site, book, rules=farm.Rules(False, "", "remote-user", "remote-groups", frozenset(), ""))
    call(other, "GET", "/api/v1/printers", {"remote-user": "ann", "remote-groups": "x", "x-auth-request-email": "ann", "x-auth-request-user": "ann", "x-auth-request-groups": "x", "accept": "a"})
    if [k for k, _ in site.raw[-1]] != ["accept"]:
        say(f"给程序的那条路不带任何登录头，不管网关用的是哪一种：{site.raw[-1]}")
    bare = farm.Gate(site, book, key="k3y", rules=RULES(farm))
    call(bare, "GET", "/print/api/printers", {**me, "x-loft-gate": "evil"})
    if [v for k, v in site.raw[-1] if k == "x-loft-gate"]:
        say("没配门钥匙时什么都不带（空的头会被「打印」页当成不对），请求自己带来的照样拿掉")
    # 地址不规矩
    for path, raw in (("/overview/../../api/loft/activity", None), ("/print/./api/x", None), ("/api/printers", "/api/%2e%2e/printers")):
        before = len(site.got)
        if call(gate, "GET", path, me, raw=raw)[0] != 400 or len(site.got) != before:
            say(f"地址 {path} {raw or ''} 要当场拒绝，不能到站点")
    # 「切片」页按名字取耗材：名字里的斜杠编成 %2F（真有这样的耗材）。只看不改的放行，别的照旧拒绝
    slashed = ("/slicer/api/catalog/filaments/Bambu Support For PA/PET", "/slicer/api/catalog/filaments/Bambu%20Support%20For%20PA%2FPET")
    before = len(site.got)
    if call(gate, "GET", slashed[0], me, raw=slashed[1]) != (200, b"inner") or call(gate, "HEAD", slashed[0], me, raw=slashed[1].replace("%2F", "%2f"))[0] != 200 \
            or [g["path"] for g in site.got[before:]] != [slashed[0]] * 2:
        say("「切片」页取名字里带斜杠的耗材（地址里是 %2F）要照常交给上游")
    before = len(site.got)
    for method, path, raw, host in (("POST", *slashed, "printers.test"), ("PUT", *slashed, "printers.test"), ("GET", *slashed, "api.farm.test"),
                                    ("GET", "/print/api/jobs/a/b", "/print/api/jobs/a%2Fb", "printers.test"),
                                    ("GET", "/api/printers/a/b", "/api/printers/a%2Fb", "printers.test"),
                                    ("GET", "/slicer/api/x/../y", "/slicer/api/x%2F..%2Fy", "printers.test"),
                                    ("GET", "/slicer/api/x/./y", "/slicer/api/x%2F%2e%2Fy", "printers.test"),
                                    ("GET", "/slicer/api/x/y\\z", "/slicer/api/x%2Fy%5Cz", "printers.test")):
        if call(gate, method, path, {**me, "host": host}, raw=raw)[0] != 400 or len(site.got) != before:
            say(f"编了码的斜杠只对「切片」页只看不改的请求放行：{method} {raw}（经 {host}）要当场拒绝")
    # 自己的几个只读地址
    before = len(site.got)
    if call(gate, "GET", "/api/loft/me", me) != (200, {"name": "ann", "admin": True, "groups": ["printer-admins"], "open": False}):
        say("/api/loft/me 不对")
    if call(gate, "GET", "/api/loft/me", {"host": "printers.test"})[0] != 401 or call(gate, "POST", "/api/loft/me", me)[0] != 405:
        say("/api/loft/* 没登录要 401，只读")
    for odd, client, want in (({}, "10.0.0.9", "nameless"), ({"x-auth-request-email": "ann b"}, "10.0.0.9", "nameless"), ({"x-auth-request-email": "ann"}, "127.0.0.1", None)):
        if (got := call(gate, "GET", "/api/loft/people", {**odd, "host": "printers.test"}, client=client))[0] != 401 or got[1].get("why") != want:
            say(f"网关没有送来可用的名字（{odd} 从 {client}）：回答里要说明是没有名字，不是没登录：{got}")
    for path in ("/api/loft/activity", "/api/loft/people"):
        if call(gate, "GET", path, staff)[0] != 403 or call(gate, "GET", path, me)[0] != 200:
            say(f"{path} 只给管理员")
    got = call(gate, "GET", "/api/loft/activity", me, query="by=bob&limit=50")[1]["events"]
    if not got or {e["by"] for e in got} != {"bob"}:
        say(f"活动按人查不对：{got}")
    if call(gate, "GET", "/api/loft/activity", me, query="limit=many")[0] != 400 or call(gate, "GET", "/api/loft/activity", me, query="since=soon")[0] != 400:
        say("活动的查询条件写错了要 400")
    people = call(gate, "GET", "/api/loft/people", me)[1]
    if {p["name"] for p in people["people"]} != {"ann", "bob", "eve"} or people["gate"] != {"groups": sorted(RULES(farm).admins), "manage": "https://gateway.test/access", "open": False}:
        say(f"人员清单要列出来过的人、谁能进（哪些组）、去哪里改：{people}")
    book.set_owner("job", 3, "ann")
    book.set_running("p9", "bob")
    book.started("p9")
    if call(gate, "GET", "/api/loft/owners", staff) != (200, {"jobs": {"3": "ann"}, "running": {"p9": "bob"}}):
        say("/api/loft/owners 不对")
    for path in ("/api/loft/me", "/api/loft/owners", "/api/loft/activity", "/api/loft/people", "/api/loft/nothing"):
        if call(gate, "GET", path, {"host": "printers.test", "x-loft-user": "ann"})[0] != 401:
            say(f"{path} 没登录要 401（谁在打什么也不给没登录的人看）")
    if call(gate, "GET", "/api/loft/nothing", me)[0] != 404 or len(site.got) != before:
        say("/api/loft/ 下没有的地址要 404；这一组地址都不到站点")
    call(gate, "DELETE", "/print/api/jobs/j1", me)
    if (last()["action"], last()["target"], last()["ok"]) != ("file.delete", "cup.gcode", True) or site.got[-1]["method"] != "DELETE":
        say(f"删文件：文件名要在删之前问好（删完只剩编号）：{last()}")
    call(gate, "PUT", "/slicer/api/printer-connections/c1", staff)
    if (last()["action"], last()["by"]) != ("settings.change", "bob"):
        say(f"改切片页连到哪台打印机，算改设置，要记：{last()}")
    for method, path in (("POST", "/api/printers/p1/plug/power"), ("DELETE", "/api/printers/p1"), ("PATCH", "/api/printers/p1")):
        call(gate, method, path, staff)
        if (last()["action"], last()["printer"], last()["detail"]) != ("settings.change", "left-kobra-s1", f"{method} {path}"):
            say(f"某一台打印机名下别的写操作（插座、删除、改名…）要归到那一台，按打印机筛得出来：{last()}")
    call(gate, "POST", "/api/printers", staff)
    if (last()["action"], last()["printer"]) != ("settings.change", None):
        say(f"新加一台打印机：还没有名字可归：{last()}")
    count = len(book.events())
    for status, rows in ((404, 0), (405, 0), (500, 1), (200, 2)):
        site.status = status
        call(gate, "POST", "/nothing/here", staff)
        if len(book.events()) != count + rows:
            say(f"认不出的写请求：站点说没有这个地址（404 / 405）就是什么也没改，不记；别的结果（{status}）照记一行")
    site.status = 404
    call(gate, "POST", "/api/printers/p1/control", {**staff, **js}, b'{"action": "stop"}')
    if (last()["action"], last()["ok"]) != ("print.stop", False) or len(book.events()) != count + 3:
        say(f"认得出的操作就算站点回 404 也要记（没成）：{last()}")
    site.status = 200
    # 给程序的那条路：只认令牌（在里面那层），登录头一律不认、也不往里传
    forged = {"x-auth-request-email": "ann", "x-auth-request-groups": "printer-admins", "x-auth-request-user": "ann", "x-loft-user": "ann", "x-printfarm-key": "k",
              "x-loft-system": "k3y"}
    count = len(book.events())
    for host in ("printers.test", "api.farm.test", "API.farm.test:443"):
        status, _ = call(gate, "POST", "/api/v1/printers/left/stop", {**forged, "host": host}, b"{}")
        inner = site.got[-1]
        if status != 200 or inner["who"] is not None or inner["headers"].get("x-printfarm-key") != "k" \
                or {"x-auth-request-email", "x-auth-request-groups", "x-auth-request-user", "x-loft-user", "x-loft-system"} & set(inner["headers"]):
            say(f"/api/v1/ 下不认登录头（经 {host}）：要原样交给里面按令牌判，且不带任何人名：{status} {inner}")
    if len(book.events()) != count:
        say("/api/v1/ 的活动由里面那层自己记，这一层不记")
    before = len(site.got)
    for host in ("api.farm.test", "API.farm.test:443"):
        for path in ("/api/printers", "/api/loft/activity", "/", "/api/v1"):
            if call(gate, "GET", path, {**forged, "host": host})[0] != 404:
                say(f"从给程序的入口（{host}）来的请求只许走 /api/v1/：{path} 要 404")
    if call(gate, "POST", "/api/printers/p1/plate", {**forged, "host": "api.farm.test"})[0] != 404 or len(site.got) != before:
        say("从给程序的入口来、带着伪造登录头的请求不能到站点")
    for host in ("printers.test", "api.farm.test"):
        if call(gate, "POST", "/api/v1/../printers/p1/plate", {**forged, "host": host})[0] != 400 \
                or call(gate, "GET", "/api/v1/x", {**forged, "host": host}, raw="/api/v1/%2E%2e/loft/people")[0] != 400 or len(site.got) != before:
            say(f"/api/v1/ 下不规矩的地址同样当场拒绝（经 {host}）")
    if call(farm.Gate(site, book, api_host="API.Farm.Test", rules=RULES(farm)), "GET", "/api/printers", {**forged, "host": "api.farm.test"})[0] != 404:
        say("给程序的入口的名字不分大小写：配置里写成大写也得认出来")
    if call(farm.Gate(site, book, rules=RULES(farm)), "GET", "/api/printers", {})[0] != 200:
        say("没配给程序的入口时，空的 Host 不能被当成它")
    if call(gate, "GET", "/ws", {**me, "x-loft-user": "eve", "x-loft-system": "k3y"}, kind="websocket") != (200, b"inner") or site.got[-1]["path"] != "/ws" \
            or {"x-loft-user", "x-loft-system"} & set(site.got[-1]["headers"]):
        say("不是网页请求的（WebSocket）要放行，但自称的身份不能带进去")

    class Full(farm.Book):  # 盘满了、库坏了
        def record(self, *a, **kw):
            raise sqlite3.OperationalError("disk is full")
    if call(farm.Gate(site, Full(tmp / "full.db", clock=lambda: now[0]), rules=RULES(farm)), "POST", "/api/printers/p1/plate", me)[0] != 200:
        say("活动记不上不能把操作本身变成失败")

    class Blind(farm.Book):  # 连「来过」都记不上
        def seen(self, who):
            raise sqlite3.OperationalError("attempt to write a readonly database")
    blind = farm.Gate(site, Blind(tmp / "blind.db", clock=lambda: now[0]), rules=RULES(farm))
    if call(blind, "GET", "/api/printers", me) != (200, b"inner") or call(blind, "POST", "/api/printers/p1/plate", me)[0] != 200:
        say("记不上「来过」不能把请求变成失败（只看不改的也一样）")
    # 库坏了：挪到一边另起一份；库只是打不开：不动它，照原样报错
    kept, real, bad, good = farm.BOOK, farm.Book, tmp / "bad.db", tmp / "good.db"
    bad.write_bytes(b"not a database " * 400)
    real(good).record("ann", "web", "other")
    try:
        try:
            opened = farm.open_book(bad, clock=lambda: 1_800_000_000.0)
            opened.record("ann", "web", "other")
            aside = tmp / "bad.db.broken-1800000000"
            if not aside.exists() or not aside.read_bytes().startswith(b"not a database") or len(opened.events()) != 1 or farm.BOOK is not opened:
                say("坏了的库要改名留着、另起一份能用的")
        except sqlite3.Error as e:
            say(f"坏了的库不能让整个站起不来：{e!r}")

        for name, make in (("old.db", "CREATE TABLE running (key TEXT PRIMARY KEY, who TEXT NOT NULL, at REAL NOT NULL)"), ("next.db", "PRAGMA user_version = 7")):
            with sqlite3.connect(tmp / name) as db:
                db.execute(make)
                db.execute("CREATE TABLE IF NOT EXISTS keepsake (x)")
            try:
                opened = farm.open_book(tmp / name, clock=lambda: 1_800_000_000.0)
                opened.set_running("p1", "ann")
                with sqlite3.connect(tmp / f"{name}.broken-1800000000") as db:
                    kept_old = db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'keepsake'").fetchone()[0]
                with opened.open() as db:
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                if opened.running_by("p1") != "ann" or opened.live() != {} or not kept_old or version != farm.SHAPE:
                    say(f"表是别的版本的样子（{name}）：旧文件要原样留着，另起一份这一版的")
            except (sqlite3.Error, OSError) as e:
                say(f"表是别的版本的样子（{name}）不能让整个站起不来，也不能留到以后每次读写都出错：{e!r}")
        again = real(tmp / "old.db")  # 这一版自己建的库，再打开一次不能被当成别的样子
        if again.running_by("p1") != "ann" or {f.name.split(".broken-")[1].split("-")[0] for f in tmp.glob("old.db.broken-*")} != {"1800000000"}:
            say("这一版自己建的库再打开要照常用")

        class Locked(real):
            def __init__(self, *a, **kw):
                raise sqlite3.OperationalError("database is locked")
        farm.Book = Locked
        try:
            farm.open_book(good)
            say("打不开的库（被占着、盘不可写）要照原样报错")
        except sqlite3.OperationalError:
            pass
        if not good.exists() or list(tmp.glob("good.db.broken-*")) or len(real(good).events()) != 1:
            say("打不开不等于坏了：好好的库不能被挪走")
    finally:
        farm.Book, farm.BOOK = real, kept
    return errs


CASES = [
    ('raw = (headers.get(rules.user) or "")', 'raw = (headers.get(rules.user) or headers.get("x-loft-user") or "")'),
    # 本机连来的：登录头一律不认，只有启动钥匙算数
    ("    if near(client, own):\n        given", "    if False:\n        given"),
    ("    if near(client, own):\n        given", "    if client in LOOPBACK:\n        given"),
    ("return client in LOOPBACK or bool(own) and client == own", "return client in LOOPBACK"),
    ("return client in LOOPBACK or bool(own) and client == own", "return client in LOOPBACK or client == own"),
    ("return client in LOOPBACK or bool(own) and client == own", "return bool(own) and client == own"),
    ("return client in LOOPBACK or bool(own) and client == own", "return client in LOOPBACK or bool(own)"),
    ("if key and hmac.compare_digest(given.encode(), key.encode()) else None", "if hmac.compare_digest(given.encode(), key.encode()) else None"),
    ("key and hmac.compare_digest(given.encode(), key.encode())", "key and given"),
    ("key and hmac.compare_digest(given.encode(), key.encode())", "key"),
    ("key and hmac.compare_digest(given.encode(), key.encode())", "key and given.startswith(key)"),
    ("key and hmac.compare_digest(given.encode(), key.encode())", "key and key.startswith(given)"),
    ("        return Person(SYSTEM, (), True) if key and", "        return Person(SYSTEM, (), False) if key and"),
    (r'    name = raw.rsplit("\\", 1)[-1]' + "\n", "    name = raw\n"),
    ("        if not rules.mail or domain != rules.mail:\n            return None\n", ""),
    ("    if not SAM.fullmatch(name) or name == SYSTEM:\n        return None\n", "    if not SAM.fullmatch(name):\n        return None\n"),
    ("    if not SAM.fullmatch(name) or name == SYSTEM:\n        return None\n", "    if name == SYSTEM:\n        return None\n"),
    ("if not SAM.fullmatch(name) or name == SYSTEM:", "if not SAM.match(name) or name == SYSTEM:"),
    ("return Person(name, groups, not rules.admins or bool(rules.admins.intersection(groups)))", "return Person(name, groups, not rules.admins or any(a in g for a in rules.admins for g in groups))"),
    ("return Person(name, groups, not rules.admins or bool(rules.admins.intersection(groups)))", "return Person(name, groups, True)"),
    ("not rules.admins or bool(", "bool("),
    ("if not rules.mail or domain != rules.mail:", "if domain != rules.mail:"),
    ("if not rules.mail or domain != rules.mail:", "if rules.mail and domain != rules.mail:"),
    # 从环境变量读的认人规则
    ('if how != "proxy":', "if False:"),
    ('if how == "open":', 'if how != "proxy":'),
    ('if not SAM.fullmatch(owner) or owner == SYSTEM:', "if not SAM.fullmatch(owner):"),
    ('if not SAM.fullmatch(owner) or owner == SYSTEM:', "if owner == SYSTEM:"),
    ('h not in (KEY_HEADER, PASS_HEADER, "x-loft-user")', 'h not in (KEY_HEADER, PASS_HEADER)'),
    ('h not in (KEY_HEADER, PASS_HEADER, "x-loft-user")', 'h not in (KEY_HEADER, "x-loft-user")'),
    ('h not in (KEY_HEADER, PASS_HEADER, "x-loft-user")', 'h not in (PASS_HEADER, "x-loft-user")'),
    ('get("LOFT_ADMIN_GROUPS").split(",") if g.strip()', 'get("LOFT_ADMIN_GROUPS").split(",")'),
    ('frozenset(g.strip().lower() for g in', "frozenset(g.strip() for g in"),
    ('.lower().lstrip("@"))', ".lower())"),
    ("    if rules.open:\n        return Person(rules.owner, (), True)\n", ""),
    ("        return Person(rules.owner, (), True)\n", "        return Person(headers.get(rules.user) or rules.owner, (), True)\n"),
    (r'return ("\\" in path or "." in parts or ".." in parts or', r'return ("\\" in path or ".." in parts or'),
    (r'return ("\\" in path or "." in parts or ".." in parts or', r'return ("\\" in path or "." in parts or'),
    (r'return ("\\" in path or "." in parts or ".." in parts or', 'return ("." in parts or ".." in parts or'),
    ('bool(re.search(rb"%(2e|2f|5c)", raw or b"", re.I))', 'bool(re.search(rb"%(2e|2f|5c)", raw or b""))'),
    (' or bool(re.search(rb"%(2e|2f|5c)", raw or b"", re.I))', ""),
    ('STOPS = {"pause": "print.pause", "resume": "print.resume", "stop": "print.stop", "cancel": "print.stop"}', 'STOPS = {"pause": "print.pause", "resume": "print.resume", "stop": "print.stop"}'),
    ('return path.startswith("/slicer/") and (not path.startswith(LINKS + "/") or', 'return path.startswith("/nothing/") and (not path.startswith(LINKS + "/") or'),
    ('return path.startswith("/slicer/") and (not path.startswith(LINKS + "/") or path[len(LINKS):] in ("/test", "/discover"))', 'return path.startswith("/slicer/")'),
    ('path[len(LINKS):] in ("/test", "/discover"))', 'path[len(LINKS):] in ("/test",))'),
    ('    if not path.startswith(SLICER + "v1/"):\n        return path\n', "    if True:\n        return path\n"),
    ('{"slices": "jobs", "files": "blobs", "sessions": "access"}.get(resource, resource)', "resource"),
    ('    ("POST", r"^/slicer/api/printer-connections/[^/]+/files\\Z", "file.send", None),\n', ""),
    ('    ("PUT", r"^/slicer/api/printer-connections/[^/]+\\Z", "settings.change", None),\n', ""),
    ('    ("DELETE", r"^/slicer/api/printer-connections/[^/]+\\Z", "settings.change", None),\n', ""),
    ('    path = same(path)\n', ""),
    ("asked = dict(urllib.parse.parse_qsl(query, keep_blank_values=True))", "asked = dict(urllib.parse.parse_qsl(query))"),
    ("return value if isinstance(value, (str, int)) and not isinstance(value, bool) else None", "return value"),
    ('READS = frozenset({"GET", "HEAD", "OPTIONS"})', 'READS = frozenset({"GET", "HEAD", "OPTIONS", "DELETE"})'),
    ('READS = frozenset({"GET", "HEAD", "OPTIONS"})', 'READS = frozenset({"GET", "HEAD", "OPTIONS", "PUT"})'),
    ("BODY = 65536", "BODY = 8192"),
    ('found = pattern.match(path) if want in (None, method) else None', "found = pattern.match(path)"),
    ('"light": lambda: "on" if body.get("on") is True else "off"', '"light": lambda: "on" if body.get("on") else "off"'),
    ('chosen = str(word_of(body.get("printer")) or "") or chosen', 'chosen = chosen or str(word_of(body.get("printer")) or "")'),
    ('chosen = str(word_of(body.get("printer")) or "") or chosen', 'chosen = str(word_of(body.get("printer")) or "")'),
    ('if got.get("file") and action == "print.start" and typed:', 'if got.get("file") and action == "print.start":'),
    ('if got.get("file") and action == "print.start" and typed:', "if typed:"),
    ('        chosen = asked.get("printer") or ""\n', '        chosen = ""\n'),
    ('return None if quiet(path) else Deed("other"', 'return None if True else Deed("other"'),
    ("    except sqlite3.OperationalError:\n        raise\n    except sqlite3.DatabaseError:", "    except sqlite3.DatabaseError:"),
    ("    except sqlite3.DatabaseError:\n        aside", "    except KeyError:\n        aside"),
    ('            with contextlib.suppress(OSError):\n                pathlib.Path(f"{path}{tail}").rename(f"{aside}{tail}")\n', "            pass\n"),
    ('    with contextlib.suppress(ValueError, TypeError, AttributeError):\n        at = dt', '    with contextlib.suppress(ValueError):\n        at = dt'),
    ("return (at if at.tzinfo else at.replace(tzinfo=dt.timezone.utc)).timestamp()", "return at.astimezone().timestamp() + 1"),
    ('(self.clock(), who, via, actor, action, printer, target, detail, reason, int(bool(ok)))', '(self.clock(), who, via, actor, action, printer, target, detail, reason, 1)'),
    ('" ORDER BY id DESC LIMIT ?"', '" ORDER BY id LIMIT ?"'),
    ("(*args, max(1, min(int(limit), 500)))", "(*args, int(limit))"),
    ('            where.append("at >= ?")\n            args.append(since)\n', "            pass\n"),
    ('                db.execute("DELETE FROM events WHERE id <= ?", (row - KEEP,))\n', "                pass\n"),
    ("        if now - self.last.get(who.name, 0) < 60:\n            return False\n", ""),
    ("return before is None or now - before[0] >= AWAY_S", "return before is None"),
    ("return before is None or now - before[0] >= AWAY_S", "return True"),
    ('" last = excluded.last, groups = excluded.groups, admin = excluded.admin"', '" last = excluded.last"'),
    ("did = dict(db.execute(\"SELECT who, COUNT(*) FROM events WHERE action != 'sign-in' GROUP BY who\").fetchall())", 'did = dict(db.execute("SELECT who, COUNT(*) FROM events GROUP BY who").fetchall())'),
    ("jobs = dict(db.execute(\"SELECT who, COUNT(*) FROM owners WHERE kind = 'job' GROUP BY who\").fetchall())", 'jobs = dict(db.execute("SELECT who, COUNT(*) FROM owners GROUP BY who").fetchall())'),
    ('db.execute("INSERT OR REPLACE INTO owners (kind, key, who, at) VALUES (?,?,?,?)", (kind, str(key), who, self.clock()))', 'db.execute("INSERT OR IGNORE INTO owners (kind, key, who, at) VALUES (?,?,?,?)", (kind, str(key), who, self.clock()))'),
    ('row = db.execute("SELECT who FROM owners WHERE kind = ? AND key = ?", (kind, str(key))).fetchone()', 'row = db.execute("SELECT who FROM owners WHERE key = ?", (str(key),)).fetchone()'),
    ('db.execute("INSERT OR REPLACE INTO running (key, who, at, live) VALUES (?,?,?,0)", (str(key), who, self.clock()))', 'db.execute("INSERT OR REPLACE INTO running (key, who, at, live) VALUES (?,?,?,1)", (str(key), who, self.clock()))'),
    ("PRIMARY KEY (key, live));", "PRIMARY KEY (key));"),
    ('WHERE key = ? ORDER BY live DESC", (str(key),)).fetchall()', 'WHERE key = ? ORDER BY live", (str(key),)).fetchall()'),
    ("return next((who for who, at, live in rows if live or self.clock() - at < INTENT_S), None)", "return next((who for who, at, live in rows), None)"),
    ("return next((who for who, at, live in rows if live or self.clock() - at < INTENT_S), None)", "return next((who for who, at, live in rows if self.clock() - at < INTENT_S), None)"),
    ("AND live = 0 AND at > ? ORDER BY at DESC LIMIT 1", "AND live = 0 AND at > ? ORDER BY at LIMIT 1"),
    ("AND live = 0 AND at > ? ORDER BY at DESC LIMIT 1", "AND at > ? ORDER BY at DESC LIMIT 1"),
    ("(*keys, self.clock() - INTENT_S)).fetchone()", "(*keys, 0)).fetchone()"),
    ('            db.execute(f"DELETE FROM running WHERE key IN ({marks})", keys)\n', ""),
    ("            if row and job is not None:\n", "            if row:\n"),
    ('row = db.execute("SELECT who FROM running WHERE key = ? AND live = 1", (str(key),)).fetchone()', 'row = db.execute("SELECT who FROM running WHERE key = ?", (str(key),)).fetchone()'),
    ('            db.execute("DELETE FROM running WHERE key = ? AND live = 1", (str(key),))\n', ""),
    ('return dict(db.execute("SELECT key, who FROM running WHERE live = 1").fetchall())', 'return dict(db.execute("SELECT key, who FROM running").fetchall())'),
    ('if not self.resolve or not (ref or kind == "print"):', "if not self.resolve or not ref:"),
    ('        except Exception:  # noqa: BLE001 - 换不成名字就留空，操作本身照常\n            log.exception("could not name %s %r", kind, ref)\n            return None', "        except KeyError:\n            return None"),
    ('        except Exception:  # noqa: BLE001 - 记不上不能把操作本身变成失败\n            log.exception("activity: could not save")', "        except KeyError:\n            pass"),
    ('        if scope["type"] != "http":\n', "        if False:\n"),
    ('        if crooked(path, raw, asked) and not named:\n            return await answer(400, {"detail": "Bad address."})\n', ""),
    ('if crooked(path, raw, asked) and not named:', 'if crooked(path, raw, asked):'),
    ('named = method in READS and not outside and path.startswith("/slicer/") and not twisted(path, raw, asked)', 'named = not outside and path.startswith("/slicer/") and not twisted(path, raw, asked)'),
    ('named = method in READS and not outside and path.startswith("/slicer/") and not twisted(path, raw, asked)', 'named = method in READS and path.startswith("/slicer/") and not twisted(path, raw, asked)'),
    ('named = method in READS and not outside and path.startswith("/slicer/") and not twisted(path, raw, asked)', "named = method in READS and not outside and not twisted(path, raw, asked)"),
    ('named = method in READS and not outside and path.startswith("/slicer/") and not twisted(path, raw, asked)', 'named = method in READS and not outside and path.startswith("/slicer/")'),
    # 本层读的地址与对面执行的地址不一致的那几种写法：每一样检查各拆一次
    ('named = method in READS and not outside and path.startswith("/slicer/") and not twisted(path, raw, asked)', 'named = method in READS and not outside and path.startswith("/slicer/") and not twisted(path)'),
    ('if crooked(path, raw, asked) and not named:', 'if crooked(path, raw) and not named:'),
    ('if crooked(path, raw, asked) and not named:', 'if crooked(path) and not named:'),
    ('raw, asked = scope.get("raw_path") or b"", scope.get("query_string") or b""', 'raw, asked = b"", scope.get("query_string") or b""'),
    (' or not PLAIN.fullmatch(raw) or b"#" in (query or b"")', ' or b"#" in (query or b"")'),
    (' or not PLAIN.fullmatch(raw) or b"#" in (query or b"")', ' or not PLAIN.match(raw) or b"#" in (query or b"")'),
    (' or not PLAIN.fullmatch(raw) or b"#" in (query or b"")', ' or not PLAIN.fullmatch(raw)'),
    ("""PLAIN = re.compile(rb"[A-Za-z0-9._~!$&'()*+,;=:@/%-]*")""", """PLAIN = re.compile(rb"[A-Za-z0-9._~!$&'()*+,;=:@/%#-]*")"""),
    ("""PLAIN = re.compile(rb"[A-Za-z0-9._~!$&'()*+,;=:@/%-]*")""", """PLAIN = re.compile(rb"[^#]*")"""),
    ('            or any(ord(c) < 32 or ord(c) == 127 for c in path) or b"%" in', '            or b"%" in'),
    ('            or any(ord(c) < 32 or ord(c) == 127 for c in path) or b"%" in', '            or any(ord(c) < 10 or ord(c) == 127 for c in path) or b"%" in'),
    (' or b"%" in raw.lstrip(b"/").split(b"/")[0]\n', '\n'),
    (' or b"%" in raw.lstrip(b"/").split(b"/")[0]\n', ' or b"%" in raw.split(b"/")[0]\n'),
    (' or b"%" in raw.lstrip(b"/").split(b"/")[0]\n', ' or b"%7" in raw.lstrip(b"/").split(b"/")[0]\n'),
    (' or b"%" in raw.lstrip(b"/").split(b"/")[0]\n', ' or raw.lstrip(b"/").startswith(b"%")\n'),
    # 应用名连写两遍（doubled）：拿掉、改成比原样的地址、改成只比开头、只对会改东西的请求管、放过只读的
    ('            or doubled(path))\n', '            )\n'),
    ('    return len(parts) > 2 and parts[1] != "" and parts[1] == parts[2]\n', '    return False\n'),
    ('    return len(parts) > 2 and parts[1] != "" and parts[1] == parts[2]\n', '    return len(parts) > 3 and parts[1] != "" and parts[1] == parts[2]\n'),
    ('    return len(parts) > 2 and parts[1] != "" and parts[1] == parts[2]\n', '    return len(parts) > 2 and parts[1] == parts[2]\n'),
    ('    return len(parts) > 2 and parts[1] != "" and parts[1] == parts[2]\n', '    return len(parts) > 2 and parts[1] != "" and parts[2].startswith(parts[1])\n'),
    ('    return len(parts) > 2 and parts[1] != "" and parts[1] == parts[2]\n', '    return len(parts) > 2 and parts[1] != "" and parts[1].startswith(parts[2])\n'),
    ('    return len(parts) > 2 and parts[1] != "" and parts[1] == parts[2]\n',
     '    return len(parts) > 2 and parts[1] != "" and parts[1].lower() == parts[2].lower()\n'),
    ('    return len(parts) > 2 and parts[1] != "" and parts[1] == parts[2]\n', '    return len(parts) > 2 and parts[1] == "slicer" == parts[2]\n'),
    ('    return len(parts) > 2 and parts[1] != "" and parts[1] == parts[2]\n', '    return len(parts) > 2 and parts[1] != "" and parts[1] in parts[2:]\n'),
    ('            or doubled(path))\n', '            or doubled(raw.decode("latin-1")))\n'),
    ('path.startswith("/slicer/") and not twisted(path, raw, asked)\n', 'path.startswith("/slicer/") and (not twisted(path, raw, asked) or doubled(path))\n'),
    ('        if crooked(path, raw, asked) and not named:\n', '        if crooked(path, raw, asked) and not named and not (method in READS and doubled(path)):\n'),
    # 方法名、两个 Content-Type
    ('        if not METHOD.fullmatch(method) or sum(', '        if sum('),
    ('        if not METHOD.fullmatch(method) or sum(', '        if not METHOD.match(method) or sum('),
    ('METHOD = re.compile(r"[A-Z]+")', 'METHOD = re.compile(r"[A-Za-z]+")'),
    ('METHOD = re.compile(r"[A-Z]+")', 'METHOD = re.compile(r"[A-Z]*")'),
    ('METHOD = re.compile(r"[A-Z]+")', 'METHOD = re.compile(r"[A-Z0-9]+")'),
    (' or sum(k.lower() == b"content-type" for k, _ in scope.get("headers", [])) > 1:', ':'),
    (' or sum(k.lower() == b"content-type" for k, _ in scope.get("headers", [])) > 1:',
     ' or sum(k == b"content-type" for k, _ in scope.get("headers", [])) > 1:'),
    (' or sum(k.lower() == b"content-type" for k, _ in scope.get("headers", [])) > 1:',
     ' or sum(k.lower() == b"content-type" for k, _ in scope.get("headers", [])) > 2:'),
    (' or sum(k.lower() == b"content-type" for k, _ in scope.get("headers", [])) > 1:',
     ' or sum(k.lower() == b"content-type" for k, _ in scope.get("headers", [])) == 2:'),
    (' or sum(k.lower() == b"content-type" for k, _ in scope.get("headers", [])) > 1:',
     ' or sum(k.lower() == b"content-type" for k, _ in scope.get("headers", [])) in (2, 3):'),
    (' or sum(k.lower() == b"content-type" for k, _ in scope.get("headers", [])) > 1:',
     ' or len({v for k, v in scope.get("headers", []) if k.lower() == b"content-type"}) > 1:'),
    ('            return await answer(400, {"detail": "Bad request."})\n', '            pass\n'),
    (' or "" in path.split("/")[1:-1]\n', '\n'),
    ('    parts, raw = path.split("/"), raw or path.encode("utf-8")\n', '    parts = path.split("/")\n'),
    ('("POST", r"^/print/api/printer/bed-clear\\Z", "plate.cleared", "print"),', '("POST", r"^/print/api/printer/bed-clear$", "plate.cleared", "print"),'),
    ('("POST", r"^/print/api/jobs/(?P<file>[^/]+)/print\\Z", "print.start", "print"),', '("POST", r"^/print/api/jobs/(?P<file>[^/]+)/print$", "print.start", "print"),'),
    ('if path == "/print/api/sender" or path.startswith("/print/api/sender/"):', 'if path == "/print/api/sender":'),
    ('        if outside and not path.startswith(API):\n            return await answer(404, {"detail": "Not found."})\n', ""),
    ("outside = bool(self.api_host) and headers.get", "outside = headers.get"),
    ('headers.get("host", "").split(":")[0].lower() == self.api_host', 'headers.get("host", "") == self.api_host'),
    ("        machine = outside or path.startswith(API)\n", "        machine = outside\n"),
    ('who = None if machine else person(headers, client, self.key, own, self.rules)', 'who = person(headers, client, self.key, own, self.rules)'),
    ('who = None if machine else person(headers, client, self.key, own, self.rules)', "who = None if machine else person(headers, None, self.key, own, self.rules)"),
    ('who = None if machine else person(headers, client, self.key, own, self.rules)', 'who = None if machine else person(headers, client, rules=self.rules)'),
    ('who = None if machine else person(headers, client, self.key, own, self.rules)', 'who = None if machine else person(headers, client, self.key, rules=self.rules)'),
    ('who = None if machine else person(headers, client, self.key, own, self.rules)', 'who = None if machine else person(headers, client, self.key, own)'),
    ('client, own = (scope.get("client") or (None,))[0], (scope.get("server") or (None,))[0]', 'client, own = (scope.get("client") or (None,))[0], None'),
    ('client, own = (scope.get("client") or (None,))[0], (scope.get("server") or (None,))[0]', 'client, own = (scope.get("client") or (None,))[0], (scope.get("client") or (None,))[0]'),
    ('drop = {b"x-loft-user", KEY_HEADER.encode(), PASS_HEADER.encode()} | (', "drop = {KEY_HEADER.encode(), PASS_HEADER.encode()} | ("),
    # 门钥匙：只加在转给「打印」页的请求上，请求自己带来的不认
    ('drop = {b"x-loft-user", KEY_HEADER.encode(), PASS_HEADER.encode()} | (', 'drop = {b"x-loft-user", KEY_HEADER.encode()} | ('),
    ('if self.door and path.startswith("/print/") else [])}', 'if self.door else [])}'),
    ('if self.door and path.startswith("/print/") else [])}', 'if self.door and path.startswith("/print") else [])}'),
    ('if self.door and path.startswith("/print/") else [])}', 'if path.startswith("/print/") else [])}'),
    ('if self.door and path.startswith("/print/") else [])}', 'if self.door and method in READS and path.startswith("/print/") else [])}'),
    ('if self.door and path.startswith("/print/") else [])}', 'if self.door and who and path.startswith("/print/") else [])}'),
    ("+ ([(PASS_HEADER.encode(), self.door.encode())] if", "+ ([(PASS_HEADER.encode(), self.key.encode())] if"),
    ('if k.lower() not in (b"x-loft-user", KEY_HEADER.encode(), PASS_HEADER.encode())]}', 'if k.lower() not in (b"x-loft-user", KEY_HEADER.encode())]}'),
    ("        self.door = door  # 「打印」页的门钥匙\n", '        self.door = ""\n'),
    ('drop = {b"x-loft-user", KEY_HEADER.encode(), PASS_HEADER.encode()} | (', 'drop = {b"x-loft-user", PASS_HEADER.encode()} | ('),
    ('{h.encode() for h in (*GATEWAY, self.rules.user, self.rules.groups)} if machine else set())', "set())"),
    ("(*GATEWAY, self.rules.user, self.rules.groups)", "(self.rules.user, self.rules.groups)"),
    ("(*GATEWAY, self.rules.user, self.rules.groups)", "GATEWAY"),
    ('                 + ([(b"x-loft-user", who.name.encode())] if who else [])\n', "\n"),
    ("        if machine:\n            return await self.app(scope, receive, send)\n", ""),
    ("if who and who.name != SYSTEM and await self.came(who):", "if who and await self.came(who):"),
    ('        try:\n            return await asyncio.to_thread(self.book.seen, who)\n        except Exception:  # noqa: BLE001 - 记不上「来过」同样不能把请求变成失败\n'
     '            log.exception("activity: could not note the visit")\n            return False', "        return await asyncio.to_thread(self.book.seen, who)"),
    ('        if path == "/print/api/sender" or path.startswith("/print/api/sender/"):  # 只给本层从里面叫（launcher.py 的 tell），不给浏览器\n            return await answer(404, {"detail": "Not found."})\n', ""),
    ('if k.lower() not in (b"x-loft-user", KEY_HEADER.encode(), PASS_HEADER.encode())]}', "if k.lower() not in ()]}"),
    ('if k.lower() not in (b"x-loft-user", KEY_HEADER.encode(), PASS_HEADER.encode())]}', 'if k.lower() not in (b"x-loft-user", PASS_HEADER.encode())]}'),
    ('if k.lower() not in (b"x-loft-user", KEY_HEADER.encode(), PASS_HEADER.encode())]}', "if k.lower() not in (KEY_HEADER.encode(), PASS_HEADER.encode())]}"),
    ("api_host.lower(), manage", "api_host, manage"),
    ('headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}',
     'headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in reversed(scope.get("headers", []))}'),
    ("        if who is None:\n            if not local and", '        if who is None and method == "POST":\n            if not local and'),
    ('if not local and headers.get(self.rules.user):', 'if headers.get(self.rules.user):'),
    ('if not local and headers.get(self.rules.user):', "if not local:"),
    ('if not local and headers.get(self.rules.user):', "if False:"),
    ("local = near(client, own)", "local = False"),
    ("local = near(client, own)", "local = client in LOOPBACK"),
    ('return await answer(403, {"detail": "You are signed in, but', 'return await answer(401, {"detail": "You are signed in, but'),
    ("        if who is None:  # why", '        if who is None and path != "/api/loft/owners":  # why'),
    ('({} if local else {"why": "nameless"})', "{}"),
    ('({} if local else {"why": "nameless"})', '{"why": "nameless"}'),
    ("if status[0] == 403 and elsewhere(headers):", "if elsewhere(headers):"),
    ("if status[0] == 403 and elsewhere(headers):", "if False:"),
    ("if status[0] == 403 and elsewhere(headers):", "if status[0] == 403:"),
    ('return came not in ("same-origin", "none")', 'return came == "cross-site"'),
    ('    if came := headers.get("sec-fetch-site"):\n        return came not in ("same-origin", "none")\n', ""),
    ('            await self.note(self.book.record, who.name, "web", "sign-in")\n', "            pass\n"),
    ('        if path.startswith("/api/loft/"):\n', '        if path.startswith("/api/loft/") and method != "GET":\n'),
    ('            return await answer(401, {"detail": "Sign in first."})\n        seen, status', "        seen, status"),
    ("        if method in READS:\n            return await self.app(scope, receive, send)\n", ""),
    ('seen.extend(message.get("body", b"")[:max(0, BODY - len(seen))])\n            return message',
     'seen.extend(message.get("body", b"")[:max(0, BODY - len(seen))])\n            return {**message, "body": b""}'),
    ('size[0] += len(message.get("body", b""))', "pass"),
    ('told = bool(quick and quick.action in SENDS and path.startswith("/slicer/") and self.tell)', "told = False"),
    ('told = bool(quick and quick.action in SENDS and path.startswith("/slicer/") and self.tell)', 'told = bool(path.startswith("/slicer/") and self.tell)'),
    ("await self.tell(who.name)", 'await self.tell(headers.get("x-loft-user") or who.name)'),
    ("            if told and not 200 <= status[0] < 300:\n                await self.hush()\n", ""),
    ("if told and not 200 <= status[0] < 300:", "if told:"),
    ("if told and not 200 <= status[0] < 300:", "if told and not 200 <= status[0] < 400:"),
    ("if told and not 200 <= status[0] < 300:", "if told and status[0] >= 300:"),
    ("        with contextlib.suppress(Exception):\n            await self.tell(None)", "        await self.tell(None)"),
    ('gone = await self.named("file", quick.target) if quick and quick.action == "file.delete" and quick.target else None', "gone = None"),
    ('            except Exception:  # noqa: BLE001 - 认不出是什么操作，也要留一行：有人改了东西\n                log.exception("activity: could not read %s %s", method, path)\n'
     '                return Deed("other", None, None, f"{method} {path}"[:120])', "            except KeyError:\n                return None"),
    ('headers.get("content-type", "").startswith("application/json")', "True"),
    ("await self.note(self.book.set_running, key, who.name)", 'await self.note(self.book.set_running, key, headers.get("x-loft-user") or who.name)'),
    ('            except Exception:  # noqa: BLE001 - 告诉不到，文件照送，只是没有人名\n                log.exception("could not tell the print page who is sending")', "            except KeyError:\n                pass"),
    ("        try:\n            await self.app(scope, hear, say)\n        finally:", "        await self.app(scope, hear, say)\n        if True:"),
    ("body = json.loads(bytes(raw)) if raw else None", "body = None"),
    ("body = json.loads(bytes(raw)) if raw else None", 'body = json.loads(bytes(raw)) if raw and "json" in headers.get("content-type", "") else None'),
    ("body = json.loads(bytes(raw)) if raw else None", "body = json.loads(bytes(raw).decode()) if raw else None"),
    ("got = deed(method, path, query, body, typed)", 'got = deed(method, path, "", body, typed)'),
    ("            done = read(seen, size[0] <= BODY)\n", '            done = read(b"", size[0] <= BODY)\n'),
    ("            done = read(seen, size[0] <= BODY)\n", "            done = read(seen, True)\n"),
    # 内容太长、读不全的开打：是哪一台不猜
    ('got = got._replace(where=None, detail="request too long to read which printer")', "pass"),
    ('if got and not whole and typed and got.action == "print.start" and got.where and got.where[0] == "print":',
     'if got and not whole and typed and got.action == "print.start" and got.where:'),
    ('if got and not whole and typed and got.action == "print.start" and got.where and got.where[0] == "print":',
     'if got and not whole and got.action == "print.start" and got.where and got.where[0] == "print":'),
    ('[:BODY], not more and got <= BODY)', "[:BODY], True)"),
    # 没有这个地址的不记；认得出的操作照记
    ('if done and not (done.action == "other" and status[0] in (404, 405)):', "if done:"),
    ('if done and not (done.action == "other" and status[0] in (404, 405)):', "if done and not (status[0] in (404, 405)):"),
    ('if done and not (done.action == "other" and status[0] in (404, 405)):', 'if done and not (done.action == "other" and status[0] in (404, 405, 500)):'),
    ('if done and not (done.action == "other" and status[0] in (404, 405)):', 'if done and not (done.action == "other" and status[0] in (404,)):'),
    ('if done and not (done.action == "other" and status[0] in (404, 405)):', 'if done and not (done.action == "other" and status[0] in (405,)):'),
    # 某一台名下别的写操作归到那一台
    ('    (None, r"^/api/printers/(?P<pf>[^/]+)(/|\\Z)", "settings.change", "pf"),\n', ""),
    ('(None, r"^/api/printers/(?P<pf>[^/]+)(/|\\Z)", "settings.change", "pf"),', '(None, r"^/api/printers/(?P<pf>[^/]+)/", "settings.change", "pf"),'),
    ('(None, r"^/api/printers/(?P<pf>[^/]+)(/|\\Z)", "settings.change", "pf"),', '("POST", r"^/api/printers/(?P<pf>[^/]+)(/|\\Z)", "settings.change", "pf"),'),
    # 表是别的版本的样子：当库坏了，挪到一边另起
    ('raise sqlite3.DatabaseError(f"tables of another shape: {e}") from None', "raise"),
    ('raise sqlite3.DatabaseError(f"tables of another shape: {e}") from None', "pass"),
    ("            if version not in (0, SHAPE):\n", "            if False:\n"),
    ("            if version not in (0, SHAPE):\n", "            if version not in (SHAPE,):\n"),
    ('            db.execute(f"PRAGMA user_version = {SHAPE}")\n', ""),
    ("            ok = 200 <= status[0] < 400\n", "            ok = True\n"),
    ("place = await self.named(*done.where) if done.where else None", "place = None"),
    ('target = (gone or await self.named("file", done.target) or done.target) if done.target else None', 'target = (gone or await self.named("file", done.target)) if done.target else None'),
    ('printer=place, target=target, detail=done.detail, ok=ok)', 'printer=place, target=target, detail=done.detail)'),
    ('if quick and quick.action == "print.start" and who.name != SYSTEM:', 'if quick and quick.action == "print.start":'),
    ('if quick and quick.action == "print.start" and who.name != SYSTEM:', "if False:"),
    ('mine = {await self.named(*first.where), first.where[1]} - {None, ""}', 'mine = {await self.named(*first.where)} - {None, ""}'),
    ('mine = {await self.named(*first.where), first.where[1]} - {None, ""}', 'mine = {first.where[1]} - {None, ""}'),
    ("            for key in mine:\n                await self.note(self.book.set_running, key, who.name)\n        try:\n            await self.app(scope, hear, say)",
     "        try:\n            await self.app(scope, hear, say)\n            for key in mine:\n                await self.note(self.book.set_running, key, who.name)"),
    ("message = early.pop(0) if early else await receive()", "message = await receive()"),
    ("            if 400 <= status[0] < 500:  # 明确没开成", "            if False:  # 明确没开成"),
    ("            if 400 <= status[0] < 500:  # 明确没开成", "            if not 200 <= status[0] < 400:  # 明确没开成"),
    ("                    await self.note(self.book.clear_running, key, who.name)\n", "                    pass\n"),
    ('db.execute("DELETE FROM running WHERE key = ? AND live = 0 AND who = ?", (str(key), who))', 'db.execute("DELETE FROM running WHERE key = ? AND who = ?", (str(key), who))'),
    ('db.execute("DELETE FROM running WHERE key = ? AND live = 0 AND who = ?", (str(key), who))', 'db.execute("DELETE FROM running WHERE key = ? AND live = 0", (str(key),))'),
    ('db.execute("DELETE FROM running WHERE key = ? AND live = 0 AND who = ?", (str(key), who))', "pass"),
    # 被拒的那一次收回时，先前那一笔要放回去（少了第一处，就会「把别人的抹掉」）
    ("                if asked:\n                    db.execute(\"INSERT OR REPLACE INTO running (key, who, at, live) VALUES (?,?,?,0)\", (str(key), *asked[-1]))\n", ""),
    ("(str(key), *asked[-1]))", "(str(key), *asked[0]))"),
    ("(str(key), *asked[-1]))", "(str(key), asked[-1][0], self.clock()))"),
    ("                asked.remove(mine[-1])\n", ""),
    ("mine = [x for x in asked if x[0] == who]", "mine = asked[:]"),
    ('self.asked.get(str(key)) or db.execute("SELECT who, at FROM running WHERE key = ? AND live = 0", (str(key),)).fetchall()', "self.asked.get(str(key), [])"),
    ('"SELECT who, at FROM running WHERE key = ? AND live = 0", (str(key),)', '"SELECT who, at FROM running WHERE key = ?", (str(key),)'),
    ("[x for x in before if self.clock() - x[1] < INTENT_S]", "list(before)"),
    ("                self.asked.pop(k, None)\n", "                pass\n"),
    ('        if method not in ("GET", "HEAD"):\n            return 405, {"detail": "Read only."}\n', ""),
    ("        if who is None:  # why", "        if False:  # why"),
    ('if path in ("/api/loft/activity", "/api/loft/people") and not who.admin:', 'if path in ("/api/loft/activity",) and not who.admin:'),
    ('if path in ("/api/loft/activity", "/api/loft/people") and not who.admin:', 'if path in ("/api/loft/people",) and not who.admin:'),
    ('asked.get("by"), asked.get("printer"), since)', 'None, asked.get("printer"), since)'),
    ('"gate": {"groups": sorted(self.rules.admins), ', '"gate": {"groups": [], '),
    ('"open": self.rules.open}}', '"open": False}}'),
    ('        return 404, {"detail": "Not found."}\n', '        return 200, {}\n'),
]


def broken(case):
    source, (old, new) = case
    changed = source.replace(old, new, 1)
    try:
        compile(changed, "farm.py", "exec")
    except SyntaxError:
        return "syntax"
    try:
        return bool(check(changed))
    except Exception:  # noqa: BLE001 - 改坏后跑崩了也算抓到
        return True


def main() -> int:
    if sys.argv[1:] not in ([], ["--all"], ["--quick"]):
        sys.exit("test_farm.py [--quick | --all]")
    logging.disable(logging.CRITICAL)  # 被测的那一层会把它接住的错误写进日志；这里只看结果
    source = (ROOT / "layer" / "farm.py").read_text(encoding="utf-8")
    errs = check(source)
    if errs:
        print("\n".join("✗ " + e for e in errs))
        return 1
    missing = [old for old, _ in CASES if old not in source]
    if missing:
        print("\n".join(f"✗ 故障注入锚点不存在：{m!r}" for m in missing))
        return 1
    cases = [] if sys.argv[1:] == ["--quick"] else CASES
    with concurrent.futures.ProcessPoolExecutor(3) as pool:
        results = list(pool.map(broken, ((source, c) for c in cases), chunksize=4))
    missed = [f"{old!r} → {new!r}" + ("（改坏后语法不对，不算）" if r == "syntax" else "") for (old, new), r in zip(cases, results) if r is not True]
    if missed:
        print("\n".join("✗ 改坏了却没抓到：" + m for m in missed))
        return 1
    print(f"OK farm.py; {len(cases)} of {len(CASES)} deliberate faults tried, all caught")
    return 0


if __name__ == "__main__":
    sys.exit(main())
