"""打印农场的「谁」：谁在用这个站、谁提交了哪个文件、谁开的哪一次打印、谁动了哪台打印机。

上游 PrintFloor 没有账号（它的 guard.py 写明 "The dashboard has no login"），所以这一层是我们自己加的，只做四件事：

  1. 认人，两种办法，由 .env 里的 AUTH 选（见 read_rules）：
       open   没有登录：连得上的人都算同一个人（OWNER_NAME），什么都能做。只能放在自己的电脑、自己的局域网里。
       proxy  前面有一个登录网关（oauth2-proxy、Authelia、Authentik…）：每个请求先过它，它把登录结果放在请求头里带进来。
              本站不存口令、不建账号，也不管名单：谁能进、谁是管理员，都在网关那边改。
  2. 记活动：每一次会改变东西的操作（开打、暂停、停止、改速度温度风扇灯、删文件、改设置…）记一行：谁、什么时候、
     从网页还是从 API、对哪台打印机、结果成没成。只看不改的请求不记。
  3. 记归属：从网页开打的那一次归开打的人（打印机自己开始报任务时认领）；从「切片」页送来的文件归按 Send 的人
     （由「打印」页那边记在文件上，见 print_page.py / handover.py 的 sent_by）。在打印机屏幕上直接开打的没有人名。
  4. 给页面和 API 几个只读地址：/api/loft/me、/api/loft/owners；/api/loft/activity 与 /api/loft/people 只给管理员。

只用标准库，纯 ASGI，不依赖上游的任何名字：launcher.py 把它包在最外面，并把「打印机编号 → 名字」「告诉打印页是谁在送文件」
这两件要问别处的事作为函数传进来。数据放在数据盘上的一个 SQLite 文件里（loft-farm.db），和上游的库分开。
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hmac
import json
import logging
import pathlib
import re
import sqlite3
import threading
import time
import urllib.parse
from typing import NamedTuple

log = logging.getLogger("loft.farm")

SAM = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
SYSTEM = "system"  # 本机来的、拿得出启动钥匙的请求：setup 那一步（钥匙是只有它和站点读得到的一个文件，见 launcher.py）
KEY_HEADER = "x-loft-system"
LOOPBACK = frozenset({"127.0.0.1", "::1"})
PASS_HEADER = "x-loft-gate"  # 转给「打印」页的请求带着它（值是两边共有的门钥匙），那一边只认带对了的（print_page.py 的 Door）
READS = frozenset({"GET", "HEAD", "OPTIONS"})
METHOD = re.compile(r"[A-Z]+")  # 方法名只认全大写字母的（见 Gate）
API = "/api/v1/"  # 给程序用的那一组地址：只认令牌（api_v1.py），登录头在这里一律不看
GATEWAY = ("x-auth-request-user", "x-auth-request-email", "x-auth-request-groups")  # oauth2-proxy 的写法，也是缺省的写法
BODY = 65536  # 为了写清「改成了什么」，最多留这么多字节的请求内容来看（上游的控制请求只有几十字节）
INTENT_S = 600  # 按下开打到打印机自己报出任务，最多隔这么久还算同一次
AWAY_S = 8 * 3600  # 隔这么久再来，算一次新的进站
KEEP = 20000  # 活动最多留这么多行
TRIM = 500  # 每记这么多行清一次旧的
SHAPE = 1  # 库里表的样子的版本号（PRAGMA user_version）。改了表就加一，旧文件会被 open_book 挪开另起
COLUMNS = {"events": "id, at, who, via, actor, action, printer, target, detail, reason, ok", "people": "name, first, last, groups, admin",
           "owners": "kind, key, who, at", "running": "key, live, who, at"}


class Person(NamedTuple):
    name: str
    groups: tuple
    admin: bool


class Rules(NamedTuple):
    """怎么认人。open：没有登录，都算 owner；proxy：看网关写的那两个头。"""
    open: bool = False
    owner: str = ""
    user: str = "x-auth-request-email"      # 网关把账号名（或邮箱）写在哪个头里
    groups: str = "x-auth-request-groups"   # 用户组写在哪个头里，逗号隔开
    admins: frozenset = frozenset({"printer-admins"})  # 在其中任何一个组里就是管理员；空的 = 过了网关的都是
    mail: str = ""                          # 网关给的是邮箱时，只认这个域的


def read_rules(env):
    """从环境变量读。写错了就不起来：认人的规则不能靠猜。"""
    get = lambda name, default="": (env.get(name) or "").strip() or default  # noqa: E731
    how, owner = get("LOFT_AUTH", "open").lower(), get("LOFT_OWNER", "owner").lower()
    if how == "open":
        if not SAM.fullmatch(owner) or owner == SYSTEM:
            raise SystemExit(f"OWNER_NAME must be 1-64 letters, digits, dots, dashes or underscores, and not {SYSTEM!r}")
        return Rules(True, owner, admins=frozenset())
    if how != "proxy":
        raise SystemExit("AUTH must be 'open' (no sign-in) or 'proxy' (behind a sign-in gateway)")
    user, groups = (get(name, default).lower() for name, default in (("LOFT_AUTH_USER_HEADER", Rules().user), ("LOFT_AUTH_GROUPS_HEADER", Rules().groups)))
    if not all(re.fullmatch(r"[a-z0-9-]+", h) and h not in (KEY_HEADER, PASS_HEADER, "x-loft-user") for h in (user, groups)):
        raise SystemExit("AUTH_USER_HEADER and AUTH_GROUPS_HEADER must be the names of the headers your gateway sets")
    return Rules(False, "", user, groups, frozenset(g.strip().lower() for g in get("LOFT_ADMIN_GROUPS").split(",") if g.strip()), get("LOFT_MAIL_DOMAIN").lower().lstrip("@"))


def near(client, own=None):
    """连上来的那一头是不是站点自己：回环；或者对端地址就是它连到的这个地址 —— 容器里的程序连自己的容器地址时，
    对端不是 127.0.0.1 而是这个地址（实测连得上），那同样不是从外面来的。own 是这条连接在本机这一头的地址。"""
    return client in LOOPBACK or bool(own) and client == own


def person(headers, client=None, key="", own=None, rules=Rules()):  # noqa: B008 - NamedTuple，改不了
    """认人。认不出返回 None：调用方按「没登录」处理，不猜。

    headers 的键是小写。proxy：账号名可能带域前缀（EXAMPLE\\name）或邮箱后缀，去掉后必须是一个正常的账号名。open：都是 rules.owner。
    client 是真正连上来的那一头（launcher.py 不让服务器相信 X-Forwarded-For）。本机连来的请求没有经过网关，
    它带的登录头不是网关写的，一律不认，open 时也不算 owner：站点会被人指使着给自己发请求（上游的通知地址、转发），
    页面经上游转发再进来的那一跳也是本机来的。这些都只能看，不能改。
    本机来的只有一种算数：拿得出启动钥匙 key 的，算 system（setup 那一步读那个文件）。
    「本机」按 near 判：回环，或者连的是自己的地址（own）。
    """
    if near(client, own):
        given = headers.get(KEY_HEADER) or ""
        return Person(SYSTEM, (), True) if key and hmac.compare_digest(given.encode(), key.encode()) else None
    if rules.open:
        return Person(rules.owner, (), True)
    raw = (headers.get(rules.user) or "").strip().lower()
    if not raw:
        return None
    name = raw.rsplit("\\", 1)[-1]
    if "@" in name:
        name, _, domain = name.partition("@")
        if not rules.mail or domain != rules.mail:
            return None
    if not SAM.fullmatch(name) or name == SYSTEM:
        return None
    groups = tuple(sorted({g.strip().lower() for g in (headers.get(rules.groups) or "").split(",") if g.strip()}))
    return Person(name, groups, not rules.admins or bool(rules.admins.intersection(groups)))


def elsewhere(headers):
    """别的网站的页面借着这个人的浏览器发来的请求吗。挡不挡由上游的 guard.py 定，这里只管活动里怎么写，所以和它的 _cross_site 要判得一样（test_pages.py 拿两边比）。"""
    if came := headers.get("sec-fetch-site"):
        return came not in ("same-origin", "none")
    origin = headers.get("origin") or ""
    return bool(origin) and urllib.parse.urlsplit(origin).netloc.lower() != headers.get("host", "").lower()


PLAIN = re.compile(rb"[A-Za-z0-9._~!$&'()*+,;=:@/%-]*")  # 原样的地址里许出现的字节（RFC 3986 的 pchar 加斜杠）：没有 #、空白、引号、非 ASCII


def twisted(path, raw=b"", query=b""):
    """同一个请求，三处各读一遍地址：本层按解码后的 path 认是什么操作；上游转发用的是原样的 raw_path（shell.py 的 _forward 把它拼成
    一个网址交给 httpx）；对面的服务再解码一遍去找路由。三处可能读成不同地址的写法，什么请求都不放过：
      - . / .. 段、反斜杠：入口的 nginx 和 httpx 会先把它们理顺；
      - 原样的地址里有 PLAIN 以外的字节：字面的 # 会被 httpx 当成片段，它和它后面的东西到不了对面（查询串里的 # 也一样）；
      - 解码出来有控制符：对面的路由用 $ 收尾，结尾的换行它当没有；
      - 第一段（选哪个应用的那一段）带 %：上游按 path 的长度去切 raw_path 的前缀，会切歪，连要去的主机名都跟着变；
      - 第二段和第一段同名（见 doubled）：对面自己还会再切掉一个前缀。
    raw 没给（服务器没提供 raw_path）时照上游的做法，用 path 自己当原样的地址。"""
    parts, raw = path.split("/"), raw or path.encode("utf-8")
    return ("\\" in path or "." in parts or ".." in parts or not PLAIN.fullmatch(raw) or b"#" in (query or b"")
            or any(ord(c) < 32 or ord(c) == 127 for c in path) or b"%" in raw.lstrip(b"/").split(b"/")[0]
            or doubled(path))


def doubled(path):
    """应用名连写两遍的地址（/slicer/slicer/api/…）。「切片」那一边自己也认 /slicer 这个前缀（compose.yaml 的 ORCA_WEB_BASE_PATH，
    和 PF_APPS 里它的名字是同一个）：上游转发时切掉一个，它收到后再切掉一个，执行的是 /api/…——和不连写时是同一个操作。
    本层按没切过的地址认操作，认不出来：照样转发、照样执行，活动不记，「这份文件是谁的」那张条子也不留。
    按解码后的整段比（%73licer 解开也是 slicer；slicer-x.js、Slicer 不算）；只看不改的请求一样拒。正常用的时候没有这样的地址。"""
    parts = path.split("/")
    return len(parts) > 2 and parts[1] != "" and parts[1] == parts[2]


def crooked(path, raw=b"", query=b""):
    """twisted 之外再加两样：把斜杠、点编了码的（入口的 nginx 会先解开再选规则），和中间连着两个斜杠的。
    「切片」页按名字取耗材的只读请求会带 %2F，只对它们放过这两样（见 Gate）。"""
    return twisted(path, raw, query) or bool(re.search(rb"%(2e|2f|5c)", raw or b"", re.I)) or "" in path.split("/")[1:-1]


# ---------------------------------------------------------------- 哪些请求算一次操作
#   (方法, 地址, 动作, 打印机从哪里取)。动作名与 API 的说明一致。没列出的写请求：切片页的自动保存一类不记，其余记成 other。
#   收尾一律写 \Z 不写 $：$ 会放过结尾多出来的一个换行，\Z 不会。
SPEEDS = {1: "Silent", 2: "Standard", 3: "Sport"}
PANEL = {"speed": "speed.set", "temp": "temperature.set", "fan": "fan.set", "light": "light.set"}
STOPS = {"pause": "print.pause", "resume": "print.resume", "stop": "print.stop", "cancel": "print.stop"}
SLICER, LINKS = "/slicer/api/", "/slicer/api/printer-connections"
SENDS = frozenset({"file.send"})
RULES = [(m, re.compile(p), a, w) for m, p, a, w in (
    ("POST", r"^/api/printers/(?P<pf>[^/]+)/control\Z", "control", "pf"),
    ("POST", r"^/api/printers/(?P<pf>[^/]+)/panel\Z", "panel", "pf"),
    ("POST", r"^/api/printers/(?P<pf>[^/]+)/plate\Z", "plate.cleared", "pf"),
    ("POST", r"^/api/printers/(?P<pf>[^/]+)/start\Z", "print.start", "pf"),
    ("POST", r"^/api/printers/(?P<pf>[^/]+)/send\Z", "file.send", "pf"),
    ("POST", r"^/print/api/jobs/(?P<file>[^/]+)/print\Z", "print.start", "print"),
    ("DELETE", r"^/print/api/jobs/(?P<file>[^/]+)\Z", "file.delete", None),
    ("POST", r"^/print/api/slice\Z", "file.upload", None),
    ("POST", r"^/print/api/printer/command/(?P<word>[^/]+)\Z", "command", "print"),
    ("POST", r"^/print/api/printer/light/(?P<word>[^/]+)\Z", "light.set", "print"),
    ("POST", r"^/print/api/printer/speed/(?P<word>\d+)\Z", "speed.set", "print"),
    ("POST", r"^/print/api/printer/bed-clear\Z", "plate.cleared", "print"),
    ("POST", r"^/print/api/printer/ace/\d+/drying/(?P<word>[^/]+)\Z", "ace.drying", "print"),
    ("POST", r"^/print/api/spools/", "spool.change", "print"),
    ("POST", r"^/slicer/api/jobs/(?P<file>[^/]+)/send\Z", "file.send", None),
    ("POST", r"^/slicer/api/printer-connections/[^/]+/files\Z", "file.send", None),
    ("PUT", r"^/slicer/api/printer-connections/[^/]+\Z", "settings.change", None),
    ("DELETE", r"^/slicer/api/printer-connections/[^/]+\Z", "settings.change", None),
    (None, r"^/print/api/(settings|presets)\b", "settings.change", None),
    (None, r"^/api/printers/(?P<pf>[^/]+)(/|\Z)", "settings.change", "pf"),
    (None, r"^/api/(printers|notify|tags|locations|dashboard|connector|update|govee|bambu-account|anycubic|discover)\b", "settings.change", None),
)]


def same(path):
    """PancakeSlicer 的 /api/v1/x 就是 /api/x（它自己的 apiPath()：slices = jobs、files = blobs、sessions = access）。
    规则只写一种，这里先换成那一种，否则换个写法就绕过去了。"""
    if not path.startswith(SLICER + "v1/"):
        return path
    resource, slash, rest = path[len(SLICER) + 3:].partition("/")
    return SLICER + {"slices": "jobs", "files": "blobs", "sessions": "access"}.get(resource, resource) + slash + rest


def quiet(path):
    """PancakeSlicer 边用边存（preferences、drafts、resolve、session、切片任务、传模型…）：不记。
    它往打印机那头发的东西（printer-connections/…）不在此列；其中 test / discover 只是探一下，也不记。"""
    return path.startswith("/slicer/") and (not path.startswith(LINKS + "/") or path[len(LINKS):] in ("/test", "/discover"))


class Deed(NamedTuple):
    action: str
    where: tuple | None  # ("pf" | "print", 打印机编号)：编号换成名字要问别处，由调用方去问
    target: str | None
    detail: str | None


def word_of(value):
    """请求内容里拿来查表的值：只认字符串和数（列表、字典不能当键）。"""
    return value if isinstance(value, (str, int)) and not isinstance(value, bool) else None


def deed(method, path, query="", body=None, typed=True):
    """一次写请求算什么操作。None = 不记（切片页的自动保存）。typed：请求标明了内容是 JSON。"""
    path = same(path)
    asked = dict(urllib.parse.parse_qsl(query, keep_blank_values=True))  # 同名取最后一个、空的也算：和上游读法一样
    body = body if isinstance(body, dict) else {}
    for want, pattern, action, where in RULES:
        found = pattern.match(path) if want in (None, method) else None
        if not found:
            continue
        got, detail = found.groupdict(), None
        word = urllib.parse.unquote(got.get("word") or "")
        if action == "control":
            action = STOPS.get(word_of(body.get("action")), "other")
            detail = None if action != "other" else str(body.get("action"))[:60]
        elif action == "command":
            action, detail = STOPS.get(word, "other"), None if word in STOPS else word[:60]
        elif action == "panel":
            kind = word_of(body.get("action"))
            action = PANEL.get(kind, "other")
            detail = {"speed": lambda: SPEEDS.get(word_of(body.get("level")), str(body.get("level"))),
                      "temp": lambda: f"{body.get('heater')} {body.get('target')} °C",
                      "fan": lambda: f"{body.get('fan')} {body.get('percent')}%",
                      "light": lambda: "on" if body.get("on") is True else "off"}.get(kind, lambda: str(body.get("action")))()[:60]
        elif action == "speed.set":
            detail = SPEEDS.get(int(word), word)
        elif action in ("light.set", "ace.drying"):
            detail = word[:60]
        elif action == "settings.change":
            detail = f"{method} {path}"[:120]
        # 哪一台：「打印」页只有开打那一条看请求内容里的 printer（而且要标明是 JSON 才看），其余只看地址上的
        # ?printer=（上游 _choose / print_job）。照上游的读法取，不然记下的那台和真正被操作的那台可以不是同一台。
        chosen = asked.get("printer") or ""
        if got.get("file") and action == "print.start" and typed:
            chosen = str(word_of(body.get("printer")) or "") or chosen
        ref = (where, got.get("pf") or chosen) if where else None
        return Deed(action, ref, urllib.parse.unquote(got["file"]) if got.get("file") else None, detail)
    return None if quiet(path) else Deed("other", None, None, f"{method} {path}"[:120])


# ---------------------------------------------------------------- 存
def stamp(at):
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def moment(text):
    """API 里的时刻（ISO-8601）→ 秒。读不懂就当没给。"""
    with contextlib.suppress(ValueError, TypeError, AttributeError):
        at = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return (at if at.tzinfo else at.replace(tzinfo=dt.timezone.utc)).timestamp()
    return None


class Book:
    """活动、人、归属。每次用一个新连接：调用不多，换来不用管线程。"""

    def __init__(self, path, clock=time.time):
        self.path, self.clock, self.lock, self.last = str(path), clock, threading.Lock(), {}
        self.asked = {}  # 打印机 → 按过开打、还没被收回也没被认领的 [(谁, 几时)]，后按的在后
        with self.open() as db:
            # 先看是哪一版写的：别的版本的库一个字也不动（下面的建表、改日志方式都不做），原样交给 open_book 挪到一边
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, SHAPE):
                raise sqlite3.DatabaseError(f"tables of shape {version}, this code writes shape {SHAPE}")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(
                "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, at REAL NOT NULL, who TEXT NOT NULL, via TEXT NOT NULL,"
                " actor TEXT, action TEXT NOT NULL, printer TEXT, target TEXT, detail TEXT, reason TEXT, ok INTEGER NOT NULL);"
                "CREATE INDEX IF NOT EXISTS events_who ON events (who, id);"
                "CREATE TABLE IF NOT EXISTS people (name TEXT PRIMARY KEY, first REAL NOT NULL, last REAL NOT NULL, groups TEXT NOT NULL, admin INTEGER NOT NULL);"
                "CREATE TABLE IF NOT EXISTS owners (kind TEXT NOT NULL, key TEXT NOT NULL, who TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY (kind, key));"
                "CREATE TABLE IF NOT EXISTS running (key TEXT NOT NULL, live INTEGER NOT NULL, who TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY (key, live));")
            # CREATE … IF NOT EXISTS 遇到旧样子的表会原样留着，以后每次读写都出错。这里当场看清楚：不是这一版的样子就当库坏了
            try:
                for table, columns in COLUMNS.items():
                    db.execute(f"SELECT {columns} FROM {table} LIMIT 0")
            except sqlite3.OperationalError as e:
                raise sqlite3.DatabaseError(f"tables of another shape: {e}") from None
            db.execute(f"PRAGMA user_version = {SHAPE}")

    @contextlib.contextmanager
    def open(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def record(self, who, via, action, *, printer=None, target=None, detail=None, reason=None, actor=None, ok=True):
        with self.lock, self.open() as db:
            row = db.execute("INSERT INTO events (at, who, via, actor, action, printer, target, detail, reason, ok) VALUES (?,?,?,?,?,?,?,?,?,?)",
                             (self.clock(), who, via, actor, action, printer, target, detail, reason, int(bool(ok)))).lastrowid
            if row % TRIM == 0:
                db.execute("DELETE FROM events WHERE id <= ?", (row - KEEP,))

    def events(self, limit=100, by=None, printer=None, since=None):
        where, args = [], []
        for column, value in (("who", by), ("printer", printer)):
            if value:
                where.append(f"{column} = ?")
                args.append(value)
        if since is not None:
            where.append("at >= ?")
            args.append(since)
        with self.open() as db:
            rows = db.execute("SELECT at, who, via, actor, action, printer, target, detail, reason, ok FROM events"
                              + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT ?",
                              (*args, max(1, min(int(limit), 500)))).fetchall()
        return [{"at": stamp(at), "by": who, "via": via, "actor": actor, "action": action, "printer": place, "target": target,
                 "detail": detail, "reason": reason, "ok": bool(ok)} for at, who, via, actor, action, place, target, detail, reason, ok in rows]

    def seen(self, who):
        """有人来了。一分钟内只记一次；隔了很久再来返回 True（算一次进站）。"""
        now = self.clock()
        if now - self.last.get(who.name, 0) < 60:
            return False
        self.last[who.name] = now
        with self.lock, self.open() as db:
            before = db.execute("SELECT last FROM people WHERE name = ?", (who.name,)).fetchone()
            db.execute("INSERT INTO people (name, first, last, groups, admin) VALUES (?,?,?,?,?) ON CONFLICT (name) DO UPDATE SET"
                       " last = excluded.last, groups = excluded.groups, admin = excluded.admin",
                       (who.name, now, now, ",".join(who.groups), int(who.admin)))
        return before is None or now - before[0] >= AWAY_S

    def people(self):
        with self.open() as db:
            rows = db.execute("SELECT name, first, last, groups, admin FROM people ORDER BY last DESC").fetchall()
            did = dict(db.execute("SELECT who, COUNT(*) FROM events WHERE action != 'sign-in' GROUP BY who").fetchall())
            jobs = dict(db.execute("SELECT who, COUNT(*) FROM owners WHERE kind = 'job' GROUP BY who").fetchall())
        return [{"name": name, "first_seen": stamp(first), "last_seen": stamp(last), "groups": [g for g in groups.split(",") if g],
                 "admin": bool(admin), "actions": did.get(name, 0), "prints": jobs.get(name, 0)} for name, first, last, groups, admin in rows]

    def owner(self, kind, key):
        with self.open() as db:
            row = db.execute("SELECT who FROM owners WHERE kind = ? AND key = ?", (kind, str(key))).fetchone()
        return row[0] if row else None

    def set_owner(self, kind, key, who):
        with self.lock, self.open() as db:
            db.execute("INSERT OR REPLACE INTO owners (kind, key, who, at) VALUES (?,?,?,?)", (kind, str(key), who, self.clock()))

    def owners(self, kind):
        with self.open() as db:
            return dict(db.execute("SELECT key, who FROM owners WHERE kind = ?", (kind,)).fetchall())

    # 「谁开的这一次」分两步：有人按下开打时先记一笔意向（set_running）；打印机自己报出任务时认领（started），
    # 之后一直算他的，直到这次打印结束（ended）。意向只管 INTENT_S 秒：过了还没开始，就不是这一次。
    # 意向要在把开打的请求交给上游之前记：打印机一接到命令就报出任务，比上游的答复回来得早。被明确拒绝的再收回（clear_running）。
    # 意向（live=0）和正在打的这一次（live=1）各占一行：打印途中有人又按了一次，不能把正在打的这一次改到他名下。
    # 意向那一行写的是最后按的人。文件还在往打印机传的时候又有人按，那一次会被拒绝（print_page.py 的 one_start）：收回时要把
    # 他盖掉的那一笔放回去，不然先前那一次开成了也没有人名。所以每台按过的都记在 asked 里，被拒的才拿掉。
    def set_running(self, key, who):
        with self.lock, self.open() as db:
            # asked 只在内存里：站点重启过的话，库里那一行就是重启之前按的，接着算
            before = self.asked.get(str(key)) or db.execute("SELECT who, at FROM running WHERE key = ? AND live = 0", (str(key),)).fetchall()
            self.asked[str(key)] = [x for x in before if self.clock() - x[1] < INTENT_S] + [(who, self.clock())]
            db.execute("INSERT OR REPLACE INTO running (key, who, at, live) VALUES (?,?,?,0)", (str(key), who, self.clock()))

    def clear_running(self, key, who):
        """那一次开打被打印机拒绝了：把他刚按下的那一笔意向收回。只动他自己的、还没被认领的；他之前按过的人放回去。"""
        with self.lock, self.open() as db:
            db.execute("DELETE FROM running WHERE key = ? AND live = 0 AND who = ?", (str(key), who))
            asked = self.asked.get(str(key), [])
            mine = [x for x in asked if x[0] == who]
            if mine:
                asked.remove(mine[-1])
                if asked:
                    db.execute("INSERT OR REPLACE INTO running (key, who, at, live) VALUES (?,?,?,0)", (str(key), *asked[-1]))

    def running_by(self, key):
        with self.open() as db:
            rows = db.execute("SELECT who, at, live FROM running WHERE key = ? ORDER BY live DESC", (str(key),)).fetchall()
        return next((who for who, at, live in rows if live or self.clock() - at < INTENT_S), None)

    def started(self, key, *also):
        """打印机 key 开始了一次打印：从它名下（also 是它的别的叫法）最近的意向里认领。没人按过 = 在打印机上开的，没有人名。"""
        keys = [str(k) for k in (key, *also) if k]
        with self.lock, self.open() as db:
            marks = ",".join("?" * len(keys))
            row = db.execute(f"SELECT who FROM running WHERE key IN ({marks}) AND live = 0 AND at > ? ORDER BY at DESC LIMIT 1",
                             (*keys, self.clock() - INTENT_S)).fetchone()
            db.execute(f"DELETE FROM running WHERE key IN ({marks})", keys)
            for k in keys:  # 认领过了：再有人被拒，不能把这些旧的放回去算到下一次头上
                self.asked.pop(k, None)
            if row:
                db.execute("INSERT INTO running (key, who, at, live) VALUES (?,?,?,1)", (keys[0], row[0], self.clock()))
        return row[0] if row else None

    def ended(self, key, job=None):
        """这次打印结束了：算在谁名下就记到打印记录的编号上。"""
        with self.lock, self.open() as db:
            row = db.execute("SELECT who FROM running WHERE key = ? AND live = 1", (str(key),)).fetchone()
            db.execute("DELETE FROM running WHERE key = ? AND live = 1", (str(key),))
            if row and job is not None:
                db.execute("INSERT OR REPLACE INTO owners (kind, key, who, at) VALUES ('job',?,?,?)", (str(job), row[0], self.clock()))
        return row[0] if row else None

    def live(self):
        with self.open() as db:
            return dict(db.execute("SELECT key, who FROM running WHERE live = 1").fetchall())


BOOK = None  # launcher.py 启动时 open_book()；api_v1.py 用下面这几个同名函数


def open_book(path, clock=time.time):
    """打开记账的库。库坏了（不是一个库、内容损坏、表是别的版本的样子）就改个名字留着、另起一份：少一段历史，好过整个站起不来。
    打不开、被占着、盘不可写（OperationalError）不算坏：那时不能把好好的库挪走，照原样报错（launcher.py 会改放到 /tmp 先顶着）。"""
    global BOOK
    try:
        BOOK = Book(path, clock)
    except sqlite3.OperationalError:
        raise
    except sqlite3.DatabaseError:
        aside = f"{path}.broken-{int(clock())}"
        log.exception("activity: %s is unreadable, kept as %s and started a new one", path, aside)
        for tail in ("", "-wal", "-shm"):
            with contextlib.suppress(OSError):
                pathlib.Path(f"{path}{tail}").rename(f"{aside}{tail}")
        BOOK = Book(path, clock)
    return BOOK


def record(who, via, action, **more):
    BOOK.record(who, via, action, **more)


def events(limit=100, by=None, printer=None, since=None):
    return BOOK.events(limit, by, printer, since)


def owner(kind, key):
    return BOOK.owner(kind, key)


def set_owner(kind, key, who):
    BOOK.set_owner(kind, key, who)


def running_by(printer_id):
    return BOOK.running_by(printer_id)


def set_running(printer_id, who):
    BOOK.set_running(printer_id, who)


def clear_running(printer_id, who):
    BOOK.clear_running(printer_id, who)


# ---------------------------------------------------------------- 包在最外面的一层
def reply(status, data):
    body = json.dumps(data, ensure_ascii=False).encode()
    return [{"type": "http.response.start", "status": status,
             "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), (b"cache-control", b"no-store")]},
            {"type": "http.response.body", "body": body}]


class Gate:
    """每个请求先过这里：认人 → 没登录的不许改东西 → 放行 → 改了东西的记一行。

    resolve(kind, ref) 把别处的编号换成给人看的名字（"pf" / "print"：打印机编号 → 短名；"file"：文件编号 → 文件名），
    tell(name) 告诉「打印」页接下来送到的文件是谁的。两个都是协程函数，都可能失败：失败只少一个名字，不挡操作。
    api_host：网关上如果给程序另开了一条不过登录的路，让那条路把 Host 改成这个名字：从那里来的请求只许走 /api/v1/，登录头一律不认。
    rules：怎么认人（见 read_rules）。
    key：启动钥匙（见 person）。
    door：「打印」页的门钥匙。那个容器没有登录，它的写操作（开打、停止、记谁送的文件）全靠「只有这一层转过去的才算数」：
    转给它的请求由这里带上钥匙，那一边不带的一律拒绝。站点里别的会往外发请求的地方（上游的通知、打印机驱动）拿不到这把钥匙。
    """

    def __init__(self, app, book, resolve=None, tell=None, api_host="", manage="", key="", door="", rules=Rules()):  # noqa: B008
        self.rules = rules
        self.app, self.book, self.resolve, self.tell, self.api_host, self.manage = app, book, resolve, tell, api_host.lower(), manage
        self.key = key  # 启动钥匙：本机来的请求拿得出它才算 system
        self.door = door  # 「打印」页的门钥匙

    async def named(self, kind, ref):
        if not self.resolve or not (ref or kind == "print"):  # 「打印」页没点名 = 它自己的第一台，也要去问
            return None
        try:
            return await self.resolve(kind, ref)
        except Exception:  # noqa: BLE001 - 换不成名字就留空，操作本身照常
            log.exception("could not name %s %r", kind, ref)
            return None

    async def note(self, fn, *args, **more):
        try:
            await asyncio.to_thread(fn, *args, **more)
        except Exception:  # noqa: BLE001 - 记不上不能把操作本身变成失败
            log.exception("activity: could not save")

    async def came(self, who):
        try:
            return await asyncio.to_thread(self.book.seen, who)
        except Exception:  # noqa: BLE001 - 记不上「来过」同样不能把请求变成失败
            log.exception("activity: could not note the visit")
            return False

    async def hush(self):
        """这一次 Send 没被接受：把刚才那张「接下来的文件是谁的」条子收回，别让它落到别人的文件上。"""
        with contextlib.suppress(Exception):
            await self.tell(None)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            if scope["type"] == "websocket":  # 上游没有这类地址；有了也不许带着自称的身份进去
                scope = {**scope, "headers": [(k, v) for k, v in scope.get("headers", []) if k.lower() not in (b"x-loft-user", KEY_HEADER.encode(), PASS_HEADER.encode())]}
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        path, method = scope["path"], scope["method"]

        async def answer(status, data):
            for message in reply(status, data):
                await send(message)
        # 本层和后面会各读各的两种请求，什么都不做先拒掉：方法名不是全大写的（这里按大写的名字认「只看不改」和是什么操作，上游转发前
        # 会把它改成大写）；带两个 Content-Type 的（这里读到的是后一个，上游读的是前一个，同一份内容会被认成两种操作）。
        if not METHOD.fullmatch(method) or sum(k.lower() == b"content-type" for k, _ in scope.get("headers", [])) > 1:
            return await answer(400, {"detail": "Bad request."})
        outside = bool(self.api_host) and headers.get("host", "").split(":")[0].lower() == self.api_host
        # 「切片」页按名字取耗材，名字里的斜杠编成 %2F 放在地址里（上游目录里有 4 种这样的耗材）。只看不改的请求不靠地址认是什么操作，
        # 这一种放行；别的不规矩（见 twisted）、会改东西的请求、给程序的入口，照旧当场拒绝。
        raw, asked = scope.get("raw_path") or b"", scope.get("query_string") or b""
        named = method in READS and not outside and path.startswith("/slicer/") and not twisted(path, raw, asked)
        if crooked(path, raw, asked) and not named:
            return await answer(400, {"detail": "Bad address."})
        if outside and not path.startswith(API):
            return await answer(404, {"detail": "Not found."})
        machine = outside or path.startswith(API)
        client, own = (scope.get("client") or (None,))[0], (scope.get("server") or (None,))[0]
        local = near(client, own)
        who = None if machine else person(headers, client, self.key, own, self.rules)
        # 往里传的头：登录结果以外的身份一律换成我们认出来的，启动钥匙不往里传，门钥匙只认这里加的；给程序的那条路连登录头也拿掉
        drop = {b"x-loft-user", KEY_HEADER.encode(), PASS_HEADER.encode()} | (
            {h.encode() for h in (*GATEWAY, self.rules.user, self.rules.groups)} if machine else set())
        scope = {**scope, "loft.person": who, "headers": [(k, v) for k, v in scope.get("headers", []) if k.lower() not in drop]
                 + ([(b"x-loft-user", who.name.encode())] if who else [])
                 + ([(PASS_HEADER.encode(), self.door.encode())] if self.door and path.startswith("/print/") else [])}
        if machine:
            return await self.app(scope, receive, send)
        if who and who.name != SYSTEM and await self.came(who):
            await self.note(self.book.record, who.name, "web", "sign-in")
        if path == "/print/api/sender" or path.startswith("/print/api/sender/"):  # 只给本层从里面叫（launcher.py 的 tell），不给浏览器
            return await answer(404, {"detail": "Not found."})
        if path.startswith("/api/loft/"):
            return await answer(*await self.ours(method, path, scope.get("query_string", b"").decode("latin-1"), who, local))
        if method in READS:
            return await self.app(scope, receive, send)
        if who is None:
            if not local and headers.get(self.rules.user):  # 过了登录，但账号名读不出来：说清楚，别让人再去登录一遍
                return await answer(403, {"detail": "You are signed in, but this site could not read your account name. Nothing was changed."})
            return await answer(401, {"detail": "Sign in first."})
        seen, status, early, size = bytearray(), [0], [], [0]
        query, typed = scope.get("query_string", b"").decode("latin-1"), headers.get("content-type", "").startswith("application/json")

        async def hear():
            message = early.pop(0) if early else await receive()
            if message["type"] == "http.request":
                size[0] += len(message.get("body", b""))
                seen.extend(message.get("body", b"")[:max(0, BODY - len(seen))])
            return message

        def read(raw, whole):
            """按请求内容认这是什么操作。不看 Content-Type、编码让 json 自己认（UTF-8/16/32）：上游就是这么读的。
            whole：内容读全了。没读全（超过 BODY）时，「打印」页开打的是哪一台也许就写在没读到的那一段里：不猜，留空。"""
            body = None
            with contextlib.suppress(ValueError):
                body = json.loads(bytes(raw)) if raw else None
            try:
                got = deed(method, path, query, body, typed)
            except Exception:  # noqa: BLE001 - 认不出是什么操作，也要留一行：有人改了东西
                log.exception("activity: could not read %s %s", method, path)
                return Deed("other", None, None, f"{method} {path}"[:120])
            if got and not whole and typed and got.action == "print.start" and got.where and got.where[0] == "print":
                got = got._replace(where=None, detail="request too long to read which printer")
            return got

        async def say(message):
            if message["type"] == "http.response.start":
                status[0] = message["status"]
            await send(message)
        try:
            quick = deed(method, path)  # 先按地址认一遍：送文件要在放行之前告诉「打印」页是谁
        except Exception:  # noqa: BLE001 - 认不出就当不是送文件；操作照常，后面照样留一行
            log.exception("activity: could not read %s %s", method, path)
            quick = None
        told = bool(quick and quick.action in SENDS and path.startswith("/slicer/") and self.tell)
        if told:
            try:
                await self.tell(who.name)
            except Exception:  # noqa: BLE001 - 告诉不到，文件照送，只是没有人名
                log.exception("could not tell the print page who is sending")
        # 删文件：名字要在删之前问，删完就只剩编号了
        gone = await self.named("file", quick.target) if quick and quick.action == "file.delete" and quick.target else None
        # 开打：「谁按的」要在放行之前记下（见 Book 里的说明）。是哪一台写在请求内容里，所以先把内容读进来（很小），再原样交给上游。
        mine = set()
        if quick and quick.action == "print.start" and who.name != SYSTEM:
            got, more = 0, True
            while more and got <= BODY:
                early.append(await receive())
                more = early[-1]["type"] == "http.request" and early[-1].get("more_body", False)
                got += len(early[-1].get("body", b""))
            first = read(b"".join(m.get("body", b"") for m in early if m["type"] == "http.request")[:BODY], not more and got <= BODY)
            if first.action == "print.start" and first.where:
                mine = {await self.named(*first.where), first.where[1]} - {None, ""}
            for key in mine:
                await self.note(self.book.set_running, key, who.name)
        try:
            await self.app(scope, hear, say)
        finally:
            ok = 200 <= status[0] < 400
            if told and not 200 <= status[0] < 300:
                await self.hush()
            if 400 <= status[0] < 500:  # 明确没开成。上游出错、没答复的（5xx、异常）不收回：打印机也许已经开始了
                for key in mine:
                    await self.note(self.book.clear_running, key, who.name)
            done = read(seen, size[0] <= BODY)
            if status[0] == 403 and elsewhere(headers):  # 上游挡下了。不是这个人做的，别写成他办了一件不知道成没成的事
                await self.note(self.book.record, who.name, "web", "other-site", ok=False)
            elif done and not (done.action == "other" and status[0] in (404, 405)):  # 没有这个地址：什么也没改，不记
                place = await self.named(*done.where) if done.where else None
                target = (gone or await self.named("file", done.target) or done.target) if done.target else None
                await self.note(self.book.record, who.name, "web", done.action, printer=place, target=target, detail=done.detail, ok=ok)

    async def ours(self, method, path, query, who, local):
        """本层自己的几个只读地址。"""
        if method not in ("GET", "HEAD"):
            return 405, {"detail": "Read only."}
        if who is None:  # why：过了网关却没有名字，不是没登录。「人员」页照它写该去查什么
            return 401, {"detail": "Sign in first."} | ({} if local else {"why": "nameless"})
        asked = dict(urllib.parse.parse_qsl(query))
        if path == "/api/loft/me":
            return 200, {"name": who.name, "admin": who.admin, "groups": list(who.groups), "open": self.rules.open}
        if path == "/api/loft/owners":
            jobs, live = await asyncio.to_thread(self.book.owners, "job"), await asyncio.to_thread(self.book.live)
            return 200, {"jobs": jobs, "running": live}
        if path in ("/api/loft/activity", "/api/loft/people") and not who.admin:
            return 403, {"detail": "Only administrators can see this."}
        if path == "/api/loft/activity":
            try:
                limit = int(asked.get("limit") or 100)
            except ValueError:
                return 400, {"detail": "limit must be a number."}
            since = moment(asked["since"]) if asked.get("since") else None
            if asked.get("since") and since is None:
                return 400, {"detail": "since must be a time like 2026-12-26T00:00:00Z."}
            return 200, {"events": await asyncio.to_thread(self.book.events, limit, asked.get("by"), asked.get("printer"), since)}
        if path == "/api/loft/people":
            return 200, {"people": await asyncio.to_thread(self.book.people),
                         "gate": {"groups": sorted(self.rules.admins), "manage": self.manage, "open": self.rules.open}}
        return 404, {"detail": "Not found."}
