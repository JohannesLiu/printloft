"""网站 API v1：给程序用的一组地址，都在 /api/v1/ 下。

网页认的是人（farm.py），这里认的是令牌：网关上可以另开一条不过登录的路，只通到这组地址，所以门由本文件自己把。

  1. 认令牌：请求头 X-PrintFarm-Key，对着环境变量 PRINTFARM_API_KEYS（名字=令牌,名字=令牌）核。名字就是「这个程序是谁」，
     活动里记的是它；X-PrintFarm-Actor 只是附带的一句「替谁办的」，不给任何权限。没配令牌时一律 401。
     一把令牌只能是一个程序：两个名字配了同一把的，这几个名字都不算数（启动时说一声，只说名字）。
     调用方自己带来的身份头（X-Auth-Request-*、x-loft-user）这里从不读。令牌不对的越多回得越慢，令牌对的不受影响。
  2. 不外泄：回答只挑说明里列出的字段；发出去之前再对着每台打印机的地址、序列号、访问码、摄像头地址核一遍，
     带上了就涂掉并记一行日志。日志只写出错的类型，不写内容。
  3. 规矩只有一份：速度、温度、风扇、灯的范围与时机由 launcher.py 的 order() 定（经驱动上的 panel_do），暂停、继续、
     停止由上游的 Manager.control 定；它们拒绝时原话照转（409）。这里只看请求的形状对不对（400）。
  4. 开打只发一次：打印机在线、空闲、没在校准，并且板上没有没清的东西，才把「开始」发给「打印」页，发且只发一次。
     发出去以后没等到回答 = 不知道开没开：回 502 并说明不要再发，本站也不重发。答复调用方之后 90 秒内，同一台不再发第二次；
     这 90 秒从答复的那一刻算，不从发出去的那一刻算：「打印」页要先把文件传给打印机，回话可能在几分钟之后。
     文件还在路上时打印机仍报空闲，这里看不出来（网页上开的、上一次没等到回答的都是）：那一段由「打印」页自己挡，
     同一台同时只办一次，「开始」发出去之后再挡 90 秒（print_page.py 的 one_start），再来的它当场拒绝，这里答 409。
     传文件时打印机忙过、断过线、换了地址，临发前问它不答的，「打印」页就不发「开始」，这里也答 409，确定没开；打印机答「不」的也是。
     「开始」发出去以后，「打印」页等打印机回话最多 60 秒；没回话、可打印机报出正在打的就是这个文件的，它答开成了，这里照样是 200。
     占着的和那 90 秒，编号和地址都算：删掉再照原来的地址加回来的，编号是新的，机器还是那一台。
     ★「板上没有没清的东西」只是按打印记录推出来的（launcher.py 第 4 节），本站不看床面；「打印」页要的那句
     「床面已清空」是本站替调用方说的。调用方开打之前要自己取一帧摄像头画面看过。
  5. 每一次会改东西的请求记一行（farm.record），成没成、在这里被拒的都记；只看不改的不记，没进门的（401、X-PrintFarm-Actor 不合写法）也不记。
     「没办成」与「不知道办没办成」在账本里都是 ok = 0，后一种在 detail 里写明 outcome unknown（UNSURE）。

文件在「打印」页那个容器里（上游 kobra-s1-print 加 print_page.py，端口 8080；收文件的是 handover.py，端口 8081）：
  列表 GET /api/history（给哪台、谁送的另问 /api/targets、/api/senders，那边还没有就当没有）   大小 HEAD /api/jobs/<编号>/file
  删除 DELETE /api/jobs/<编号>
  上传 POST :8081/api/files/local。文件是谁送的由收件口记在文件上（job.json 的 sent_by），这里不另记。收件口不信请求头里自称的名字，
       只认事先留在「打印」页上的那张条子：上传之前先留（launcher.py 的 tell，网页上按 Send 用的是同一个），没被收下再收回
  开打 GET /api/settings（按地址找出「打印」页自己给这台打印机的编号）→ POST /api/printer/bed-clear?printer=<它的编号>
       → POST /api/jobs/<编号>/print?printer=<它的编号>，内容 {"printer": <它的编号>}，Content-Type 写 application/json。
       ★ 不点名的话「打印」页用它的第一台。它只在 Content-Type 是 JSON 时才读内容，否则看地址里的 ?printer=；
       所以两处都写：哪一处丢了，另一处还点着同一台。
       「这一次是谁开的」在发之前记（farm.set_running），没连上或被明确拒绝（4xx）再收回（farm.clear_running）；
       不知道开没开的、「打印」页答 5xx 的不收回。

逻辑都在 Api 里：收普通的值，回（状态码，内容）；最下面的 routes() 把它接到上游的 app 上。
只用标准库，不 import 上游和 starlette：到那个容器的请求用 http.client 在线程里发，回答自己按 ASGI 发。
"""
import asyncio
import calendar
import collections
import contextlib
import datetime as dt
import hashlib
import hmac
import http.client
import json
import logging
import os
import pathlib
import re
import tempfile
import time
import types
import urllib.parse
import uuid

log = logging.getLogger("loft.api")

PAGE = "http://print:8080"  # 「打印」页，与 compose.yaml 的 PF_APPS 里那一项相同
FILE_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")  # 文件编号，handover.py 起的；放进地址之前必须整个对上（上游 JOB_RE 同）
PRINT_ID = re.compile(r"d\d{1,12}")  # 「打印」页自己的打印机编号（上游 PRINTER_ID_RE）
FILE_NAME = re.compile(r"[\w\-. ()+]{1,120}\.gcode", re.I)  # 上传的文件名：handover.py 留下的那些字符，别的不收
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")  # 程序名，与 handover.py、farm.py 认的写法相同
TARGET = re.compile(r"(?!none$)[a-z0-9]+(-[a-z0-9]+)*")  # handover.py 肯记下的「给哪台切的」
TOKEN_MIN = 24  # 令牌至少这么长；短的不算数（openssl rand -hex 32 是 64 个字符）
ACTIVE = ("preparing", "printing", "paused")
DONE = "Done."  # launcher.py 的 panel_do：打印机回了话才是这一句，别的说法都是「发了，没回话」
SMALL = 64 * 1024  # 带 JSON 的请求最多这么大
INBOX_WAIT_S = 180.0  # 等收件口答复一个上传：它要把整个文件收完、核过机型与喷嘴、存好才回话（上限 200 MB）
SENT_UNKNOWN = ("The start was sent, but no confirmation came back: it is not known whether the print started. Do not send the start again. "
                "The file may still be on its way to the printer; until it has arrived the state stays idle, so idle does not mean that "
                "it failed. Wait for the state to change, or have somebody look at the printer.")
UNSURE = "outcome unknown"  # 活动里的 detail：发出去了，不知道办没办成
# 「打印」页拒绝开打时能答的 409 只有这几个：要么「开始」还没发给打印机，要么打印机答了「不」（start_rejected）。确定没开。
# 别的一律当不知道，包括：
#   start_unanswered（502，print_page.py 的 WHY）：「开始」发出去了，打印机 60 秒没回话；
#   print_start_failed（502）：打印机明确不收文件也落在这里。上游要报的是 upload_rejected，可它的 PrinterError(code, …, code=…)
#   自己先抛了 TypeError，所以那个代码从来到不了这边（拿真的上游代码跑出来的）。start_rejected 原来也一样，现在由 print_page.py 来报。
NOT_STARTED = {
    "bed_not_confirmed": "The print page did not take the bed confirmation.",
    "printer_not_ready": "The printer is not ready: it is busy, not connected, or its last report is too old.",
    "start_on_its_way": "Another start is still on its way to this printer.",
    "start_just_sent": "A start was sent to this printer less than 90 s ago. Wait, then try again.",
    "not_connected": "The print page has no connection to the printer.",
    "upload_rejected_http": "The printer did not take the file.",
    "start_rejected": "The printer refused the start.",
    # 下面三个是 print_page.py 自己加的（WHY）：文件传了，「开始」没发
    "busy_while_sending": "The printer was busy, or lost its connection, while the file was being sent to it, so somebody may have used it. "
                          "Have somebody check that nothing is printing and the bed is empty before trying again.",
    "silent_before_start": "The file was sent, but then the printer did not answer when asked whether it was ready. "
                           "Check that it is on and connected, then try again. The file will be sent again.",
    "moved_while_sending": "The address of the printer was changed, or the printer was removed, while the file was being sent to it. "
                           "Ask whoever looks after the printers before trying again.",
}


class Problem(Exception):
    """这个请求办不了：状态码与一句给人看的话。outcome 只在 502 上有：not_sent = 确定没做，unknown = 不知道做没做。"""

    def __init__(self, status, detail, outcome=None):
        super().__init__(detail)
        self.status, self.detail, self.outcome = status, detail, outcome

    def answer(self):
        return self.status, {"detail": self.detail, **({"outcome": self.outcome} if self.outcome else {})}


class NotSent(Exception):
    """没连上：对方什么都没收到。"""


class NoAnswer(Exception):
    """已经开始发了，没等到完整的回答：对方做没做不知道。"""


class Picture(bytes):
    """一张 JPEG。"""


def slug(name):
    """打印机的短名（Left Kobra S1 → left-kobra-s1）。与 launcher.py 的 short()、切片页的发送口令是同一个写法。"""
    return re.sub(r"\W+", "-", (name or "").lower()).strip("-")


def plain(text, most):
    """调用方给的字，要记进活动或说回去之前：只留看得见的字符，并截短。"""
    return "".join(c for c in str(text) if c.isprintable())[:most]


def stamp(at):
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def moment(text):
    """ISO-8601 的时刻 → 秒。没写时区的当 UTC。读不懂返回 None。"""
    with contextlib.suppress(ValueError, TypeError, AttributeError, OverflowError):
        at = dt.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
        return (at if at.tzinfo else at.replace(tzinfo=dt.timezone.utc)).timestamp()
    return None


def zulu(text):
    at = moment(text)
    return None if at is None else stamp(at)


def sent_at(file_id):
    """文件编号的前半段是收到它的时刻，按那个容器的钟写的，是 UTC（compose.yaml 里它的 TZ）。"""
    with contextlib.suppress(ValueError, OverflowError):
        return stamp(calendar.timegm(time.strptime(file_id[:15], "%Y%m%d-%H%M%S")))
    return None


def seconds(text):
    """切片软件写的时长（3h 52m 18s、1d 2h 3m 4s）→ 秒。"""
    found = re.findall(r"(\d+)\s*([dhms])", text or "")
    return sum(int(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit] for n, unit in found) if found else None


def keys_from(text):
    """PRINTFARM_API_KEYS → ({名字: 令牌的摘要}, [写得不对的是第几项], [配了同一把令牌的那几个名字, …])。
    这里只留摘要；原样的令牌还在进程的环境变量里，所以别处不许把环境变量写进日志或回答。
    一把令牌只能是一个程序：两个名字配了同一把的，带着它来的请求认不出是谁，所以这几个名字都不算数。"""
    keys, bad, shared = {}, [], collections.defaultdict(list)
    for n, item in enumerate((x.strip() for x in (text or "").split(",")), 1):
        if not item:
            continue
        name, _, token = (part.strip() for part in item.partition("="))
        if not NAME.fullmatch(name) or name == "system" or len(token) < TOKEN_MIN or name in keys:
            bad.append(n)  # system 是 farm.py 给本机来的请求用的名字
        else:
            keys[name] = hashlib.sha256(token.encode()).digest()
            shared[keys[name]].append(name)
    same = sorted(sorted(names) for names in shared.values() if len(names) > 1)
    for name in (name for names in same for name in names):  # 同一把令牌的几个名字：一个都不留
        del keys[name]
    return keys, bad, same


async def small(stream, most=SMALL):
    """把一个小请求的内容读完。超过 most 返回 None，不接着读。"""
    data = bytearray()
    async for chunk in stream():
        data.extend(chunk)
        if len(data) > most:
            return None
    return bytes(data)


class Brake:
    """令牌不对的请求越多，回得越慢：一分钟里头 FREE 次照常回，之后每多一次多等 STEP 秒，最多 MOST 秒。
    同时最多让 ROOM 个请求等着，再多的马上回。令牌对的请求不经过这里，所以别人怎么猜都拖不慢正常的调用方。"""
    FREE, STEP, MOST, ROOM = 3, 0.5, 5.0, 50

    def __init__(self, tick):
        self.tick, self.fails, self.waiting = tick, collections.deque(maxlen=1000), 0

    def wrong(self):
        now = self.tick()
        while self.fails and now - self.fails[0] > 60:
            self.fails.popleft()
        self.fails.append(now)
        return min(self.MOST, self.STEP * max(0, len(self.fails) - self.FREE))


class Wire:
    """到「打印」页那个容器的 HTTP 请求。发一次就是一次：不重试，不跟着跳转。"""

    def call(self, method, url, headers=None, body=None, connect_s=5.0, read_s=20.0, most=16 << 20):
        """返回（状态码，头，内容）。没连上 → NotSent；连上以后出的任何岔子 → NoAnswer。"""
        to = urllib.parse.urlsplit(url)
        link = http.client.HTTPConnection(to.hostname, to.port or 80, timeout=connect_s)
        try:
            try:
                link.connect()
            except OSError as e:
                raise NotSent(type(e).__name__) from None
            link.sock.settimeout(read_s)
            try:
                link.request(method, (to.path or "/") + (f"?{to.query}" if to.query else ""), body=body, headers=headers or {})
                got = link.getresponse()
                data = got.read(most + 1)
            except (OSError, http.client.HTTPException) as e:
                raise NoAnswer(type(e).__name__) from None
            if len(data) > most:
                raise NoAnswer("TooLong")
            return got.status, {k.lower(): v for k, v in got.getheaders()}, data
        finally:
            link.close()

    def upload(self, url, path, name, headers=None, read_s=INBOX_WAIT_S):
        """把磁盘上的一个文件按 multipart 的 file 字段发过去（handover.py 要求报出总大小，所以不能分块发）。"""
        mark = "loft" + uuid.uuid4().hex
        head = (f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                "Content-Type: application/octet-stream\r\n\r\n").encode()
        tail = f"\r\n--{mark}--\r\n".encode()

        def parts(source):
            yield head
            while chunk := source.read(1 << 20):
                yield chunk
            yield tail
        with open(path, "rb") as source:
            return self.call("POST", url, {**(headers or {}), "Content-Type": f"multipart/form-data; boundary={mark}",
                                           "Content-Length": str(len(head) + os.path.getsize(path) + len(tail))},
                             parts(source), read_s=read_s)


class Ask:
    """一个请求里用得着的东西，都是普通的值。stream() 给出内容的一段段字节。"""

    def __init__(self, params=None, query=None, headers=None, stream=None):
        self.params, self.query, self.headers, self.stream, self.body = params or {}, query or {}, headers or {}, stream, {}


class Deed:
    """这次要改的是什么，记活动用：动作、哪台打印机（短名）、对象、改成了什么。"""

    def __init__(self, action):
        self.action, self.printer, self.target, self.detail = action, None, None, None


#   (方法, 地址, 名字)。只看不改的由 Api.get_<名字> 回答；会改东西的由 Api.do_<名字> 去做，动作名与 farm.py 记网页操作时用的相同。
PATHS = [
    (["GET"], "/api/v1/me", "me"),
    (["GET"], "/api/v1/printers", "printers"),
    (["GET"], "/api/v1/printers/{printer}", "printer"),
    (["GET"], "/api/v1/printers/{printer}/camera.jpg", "camera"),
    (["GET", "POST"], "/api/v1/files", "files"),
    (["DELETE"], "/api/v1/files/{file}", "delete"),
    (["POST"], "/api/v1/files/{file}/print", "print"),
    (["GET"], "/api/v1/jobs", "jobs"),
    (["GET"], "/api/v1/jobs/{job}/photo.jpg", "photo"),
    (["GET"], "/api/v1/activity", "activity"),
    (["POST"], "/api/v1/printers/{printer}/pause", "pause"),
    (["POST"], "/api/v1/printers/{printer}/resume", "resume"),
    (["POST"], "/api/v1/printers/{printer}/stop", "stop"),
    (["POST"], "/api/v1/printers/{printer}/speed", "speed"),
    (["POST"], "/api/v1/printers/{printer}/temperature", "temperature"),
    (["POST"], "/api/v1/printers/{printer}/fan", "fan"),
    (["POST"], "/api/v1/printers/{printer}/light", "light"),
    (["POST"], "/api/v1/printers/{printer}/plate-cleared", "plate"),
]
ACTIONS = {"files": "file.upload", "delete": "file.delete", "print": "print.start", "pause": "print.pause", "resume": "print.resume",
           "stop": "print.stop", "speed": "speed.set", "temperature": "temperature.set", "fan": "fan.set", "light": "light.set",
           "plate": "plate.cleared"}


class Api:
    """house 是 launcher.py 这个模块（用它的 note_plate、SHOTS、TAPS，和它已经 import 好的上游的几样）；farm 是 farm.py。
    tell 是 launcher.py 交给认人那一层（farm.Gate）的同一个协程函数：tell(名字) 在「打印」页留一张「接下来送到的文件是谁的」
    条子，tell(None) 把它收回。没给的话上传照常，只是文件上没有人名。
    door 是「打印」页的门钥匙（launcher.py 从 LOFT_GATE_KEY 读的那一把）：那一页只认带着它的请求（print_page.py 的 Door），
    所以这里去问它的每一个请求都从 knock() 走。没给的话那一页一律回 403，这里答 502。"""

    def __init__(self, house, farm, env, wire=None, clock=time.time, tick=time.monotonic, sleep=asyncio.sleep, tell=None, door=""):
        self.house, self.farm, self.wire, self.clock, self.tick, self.sleep = house, farm, wire or Wire(), clock, tick, sleep
        self.tell, self.door = tell, door or ""
        self.keys, bad, same = keys_from(env.get("PRINTFARM_API_KEYS"))
        apps = {a.split("|")[0]: a.split("|")[-1] for a in env.get("PF_APPS", "").split(";") if a.count("|") == 2}
        self.page = (env.get("PRINTFARM_PRINT_URL") or apps.get("print") or PAGE).rstrip("/")
        self.inbox = (env.get("PRINTFARM_INBOX_URL") or f"http://{urllib.parse.urlsplit(self.page).hostname}:8081").rstrip("/")
        self.start_wait = float(env.get("PRINTFARM_START_WAIT_S") or 600)  # 「打印」页先把文件传给打印机再开打，大文件要几分钟
        self.gap = float(env.get("PRINTFARM_START_GAP_S") or 90)  # 答复过一次「开始」（开成了，或不知道开没开）之后，这么久之内不给同一台再发
        self.most = int(env.get("PRINTFARM_MAX_UPLOAD_MB") or 200) << 20  # 与 handover.py 的 MAX_UPLOAD_MB 相同
        self.spool = env.get("PRINTFARM_SPOOL_DIR") or tempfile.gettempdir()
        self.brake, self.starting, self.started, self.sizes, self.uploading = Brake(tick), set(), {}, {}, 0
        if bad:
            log.warning("PRINTFARM_API_KEYS: entry number %s ignored (want name=token; a program name, a token of %d+ characters)",
                        ", ".join(map(str, bad)), TOKEN_MIN)
        for names in same:  # 只说名字；令牌本身哪里都不写
            log.warning("PRINTFARM_API_KEYS: %s have the same token, so none of them is accepted (one token is one program)",
                        " and ".join(names))
        if self.keys:
            log.info("API v1: keys for %s", ", ".join(sorted(self.keys)))
        else:
            log.warning("API v1: PRINTFARM_API_KEYS has no usable key, so every /api/v1 call is answered 401")

    # ------------------------------------------------------------ 把门
    def who(self, headers):
        """令牌 → 程序名，对不上返回 None。比的是摘要，每一把都比完：花的时间不随「对了几位」「对的是第几把」变。"""
        given, found = hashlib.sha256((headers.get("x-printfarm-key") or "").encode("utf-8", "replace")).digest(), None
        for name, want in self.keys.items():
            if hmac.compare_digest(given, want):
                found = name
        return found

    async def enter(self, headers):
        """每个请求先过这里。返回（程序名，标签）；进不来就抛 Problem。"""
        name = self.who(headers)
        if name is None:
            wait = self.brake.wrong()
            if wait == Brake.STEP:
                log.warning("API v1: several calls with a missing or wrong key within a minute; answering them slowly now")
            if wait and self.brake.waiting < Brake.ROOM:
                self.brake.waiting += 1
                try:
                    await self.sleep(wait)
                finally:
                    self.brake.waiting -= 1
            raise Problem(401, "Missing or wrong X-PrintFarm-Key.")
        actor = headers.get("x-printfarm-actor") or ""
        with contextlib.suppress(UnicodeError):  # 头是按 latin-1 读进来的，写的人多半用 UTF-8
            actor = actor.encode("latin-1").decode("utf-8")
        actor = actor.strip() or None
        if actor and (len(actor) > 80 or not actor.isprintable()):
            raise Problem(400, "X-PrintFarm-Actor must be at most 80 printable characters.")
        return name, actor

    async def handle(self, mgr, method, name, ask):
        """一个请求从头到尾。返回（状态码，内容）：内容是能转成 JSON 的东西、一张 Picture，或磁盘上一张图的路径。"""
        reading = method in ("GET", "HEAD")  # 上游的路由给每个 GET 地址都配了 HEAD
        try:
            who, actor = await self.enter(ask.headers)
            if reading:
                try:
                    return 200, self.clean(mgr, await getattr(self, f"get_{name}")(mgr, who, ask))
                except Problem:
                    raise
                except Exception as e:  # noqa: BLE001 - 只看不改的请求出了岔子：什么都没动
                    log.error("API v1: reading %s failed (%s)", name, type(e).__name__)
                    return 502, {"detail": "The site could not answer this right now."}
            status, answer = await self.write(mgr, who, actor, name, ask)
            return status, self.clean(mgr, answer)
        except Problem as e:
            return e.answer()
        except Exception as e:  # noqa: BLE001 - 最后一道。漏给上游的话，它会把报错的原话写进日志，里面可能有打印机的地址
            log.error("API v1: %s failed unexpectedly (%s)", name, type(e).__name__)
            return 500, {"detail": "The site could not answer this." + ("" if reading else " It is not known whether anything was changed."),
                         **({} if reading else {"outcome": "unknown"})}

    def clean(self, mgr, answer):
        """发出去之前的最后一道：回答里不许有任何一台打印机的地址、序列号、访问码、摄像头地址。"""
        if isinstance(answer, (Picture, pathlib.Path)):
            return answer
        hide = set()
        for cfg in mgr.store.list():
            hide.update(str(v) for v in (cfg.host, cfg.serial, *(cfg.secrets or {}).values(), (cfg.settings or {}).get("camera_url")) if v)
        hide, found = sorted((s for s in hide if len(s) >= 6), key=len, reverse=True), []

        def walk(value):
            if isinstance(value, dict):
                return {walk(k): walk(v) for k, v in value.items()}
            if isinstance(value, list):
                return [walk(v) for v in value]
            if isinstance(value, str):
                for secret in hide:
                    if secret in value:
                        found.append(1)
                        value = value.replace(secret, "[hidden]")
            return value
        answer = walk(answer)
        if found:
            log.error("API v1: an answer carried a printer address, serial or access code; it was hidden before sending")
        return answer

    # ------------------------------------------------------------ 打印机
    def find(self, mgr, ref):
        """短名、编号或原名 → 这台打印机的配置。"""
        ref = (ref or "").strip()
        every = mgr.store.list()
        hits = [c for c in every if c.id == ref] or [c for c in every if slug(c.name) == ref.lower()] or [c for c in every if c.name == ref]
        if len(hits) > 1:
            raise Problem(409, "Two printers answer to that name. Use the printer's id.")
        if not ref or not hits:
            raise Problem(404, "No such printer.")
        return hits[0]

    @staticmethod
    def panel_of(drv):
        """launcher.py 给驱动装上的 panel_info()：灯、速度、风扇，以及是不是在打、是不是在校准。拿不到返回 None。"""
        if drv is None or not getattr(drv, "can_panel", False):
            return None
        try:
            return drv.panel_info()
        except Exception as e:  # noqa: BLE001 - 少几个字段，不耽误回答
            log.warning("API v1: panel info unavailable (%s)", type(e).__name__)
            return None

    @staticmethod
    def state_of(st):
        if st.get("connection") != "online":
            return "offline"
        raw = st.get("state")
        return raw if raw in ("idle", *ACTIVE) else "idle" if raw in ("finished", "cancelled", "failed") else "unknown"

    @staticmethod
    def left_on(view, state):
        """板上是不是还留着上一次打的东西：launcher.py 按任务记的那一条。正在打的时候不算。"""
        note = view.get("plate")
        return None if not note or state in ACTIVE else {"result": note.get("result") or "unknown"}

    @staticmethod
    def no_start(state, st, info, plate):
        """现在不能开打的原因；能开打返回 None。说明里的 can.start 与开打前的检查都用这一个函数。"""
        if state == "offline":
            return "The printer is offline."
        if state != "idle":
            return ("The printer's state is not known right now." if state == "unknown"
                    else f"The printer is {state} now. A print can only be started while it is idle.")
        if st.get("busy_with") or (info or {}).get("calibrating"):
            return "The printer is calibrating or busy. Wait until it's done."
        if plate:
            return ("The bed has not been confirmed empty since the last print. Take the part off, "
                    "then call plate-cleared for this printer.")
        return None

    def shape(self, mgr, cfg, by=None):
        """上游给页面的那份内容（Manager.printer_view，加上 launcher.py 的 plate）→ 说明里的 Printer。只挑列出的字段。"""
        view = mgr.printer_view(cfg)
        st, ctl, info = view.get("status") or {}, view.get("control") or {}, self.panel_of(mgr.drivers.get(cfg.id))
        state, job, temps = self.state_of(st), st.get("job") or {}, {t.get("key"): t for t in st.get("temps") or []}
        plate, online = self.left_on(view, state), st.get("connection") == "online"
        heat = lambda key: {"current": (temps.get(key) or {}).get("current"), "target": (temps.get(key) or {}).get("target")}  # noqa: E731
        may = lambda action: bool(online and ctl.get("supported") and not ctl.get("blocked")  # noqa: E731
                                  and st.get("state") in {getattr(s, "value", s) for s in mgr.CONTROL_STATES[action]})
        panel, busy = bool(online and ctl.get("panel") and info), bool(info and info.get("calibrating"))
        level = info.get("speed") if info else None
        return {
            "id": cfg.id, "slug": slug(cfg.name), "name": cfg.name,
            "model": " ".join(x for x in (view.get("maker"), re.sub(r"\s*\(.*\)$", "", view.get("model") or "")) if x),
            "online": online, "state": state, "busy_with": st.get("busy_with"),
            "job": {"name": job.get("file_name") or job.get("name"), "progress_pct": job.get("progress_pct"), "layer": job.get("layer"),
                    "total_layers": job.get("total_layers"), "elapsed_s": job.get("elapsed_s"), "remaining_s": job.get("remaining_s"),
                    "eta": zulu(job.get("eta")), "started_by": by} if state in ACTIVE else None,
            "nozzle": heat("nozzle"), "bed": heat("bed"),
            "speed": {"level": level, "label": (info.get("speeds") or {}).get(str(level))} if level else None,
            "light": info.get("light") if info else None,
            "fans": [{"key": f.get("key"), "label": f.get("label"), "percent": f.get("percent")} for f in (info or st).get("fans") or []],
            "errors": [{"code": e.get("code"), "message": e.get("message")} for e in st.get("errors") or []],
            "plate": plate,
            "can": {"start": self.no_start(state, st, info, plate) is None, "pause": may("pause"), "resume": may("resume"),
                    "stop": may("stop"), "speed": bool(panel and info.get("working") and not busy), "temperature": panel and not busy,
                    "fan": panel and not busy, "light": panel},
        }

    async def soft(self, work, *args):
        """问 farm.py 一件事。它出了岔子只少一个名字，不耽误回答。"""
        try:
            return await asyncio.to_thread(work, *args)
        except Exception as e:  # noqa: BLE001
            log.warning("API v1: the activity book did not answer (%s)", type(e).__name__)
            return None

    # ------------------------------------------------------------ 只看不改
    async def get_me(self, _mgr, who, _ask):
        return {"name": who, "kind": "service"}

    async def get_printers(self, mgr, _who, _ask):
        return {"printers": [self.shape(mgr, cfg, await self.soft(self.farm.running_by, cfg.id)) for cfg in mgr.store.list()]}

    async def get_printer(self, mgr, _who, ask):
        cfg = self.find(mgr, ask.params.get("printer"))
        return self.shape(mgr, cfg, await self.soft(self.farm.running_by, cfg.id))

    async def get_camera(self, mgr, _who, ask):
        """眼下的一帧。要的是新来的一帧，而且不能是花的（与 launcher.py 结束时拍照的取法相同），不拿存着的旧画面充数。"""
        cfg, cams = self.find(mgr, ask.params.get("printer")), self.house.cameras
        until, taps = self.tick() + cams.FRAME_TIMEOUT_S, getattr(self.house, "TAPS", None)
        try:
            feed = mgr.cameras.feed(cfg)
            feed.lease()
            while got := await feed.next_frame(feed.seq, until - self.tick()):
                if taps is None or taps[cfg.id].whole:
                    return Picture(got[1])
        except Exception as e:  # noqa: BLE001 - 没有摄像头、连不上：都是「没有画面」
            log.info("API v1: no camera picture (%s)", type(e).__name__)
        raise Problem(404, "The camera gave no picture.")

    async def get_files(self, _mgr, _who, _ask):
        return {"files": await self.listing()}

    async def get_jobs(self, mgr, _who, ask):
        limit, by = self.count(ask.query.get("limit"), 50, 200), plain(ask.query.get("by") or "", 64)
        cfg = self.find(mgr, ask.query["printer"]) if ask.query.get("printer") else None
        rows = mgr.history.jobs([self.house.manager.usage_key(cfg)] if cfg else None, None, 1000 if by else limit)
        names = {c.id: slug(c.name) for c in mgr.store.list()}

        def owners():
            return [self.farm.running_by(r["printer_id"]) if r.get("result") == "running" else self.farm.owner("job", r["id"]) for r in rows]
        people, jobs = await self.soft(owners) or [None] * len(rows), []
        for row, person in zip(rows, people):
            if by and person != by:
                continue
            took = row.get("print_seconds")
            jobs.append({"id": row["id"], "printer": names.get(row.get("printer_id")) or slug(row.get("printer_name")),
                         "name": row.get("file_name") or row.get("job"),
                         "state": "printing" if row.get("result") == "running" else row.get("result") or "unknown",
                         "started_at": zulu(row.get("started_at")), "ended_at": zulu(row.get("ended_at")),
                         "duration_s": None if took is None else int(took), "started_by": person,
                         "photo": (pathlib.Path(self.house.SHOTS) / f"{row['id']}.jpg").is_file()})
        return {"jobs": jobs[:limit]}

    async def get_photo(self, _mgr, _who, ask):
        """结束时拍的那一张。每次打印只留摄像头的原图（launcher.py 第 5 节）：以前另存的俯视图不再给，盘上还留着的也一样（404）。"""
        job, view = str(ask.params.get("job") or ""), ask.query.get("view") or "camera"
        if view not in ("camera", "top"):
            raise Problem(400, "view must be camera.")
        if view == "top":
            raise Problem(404, "There is no top view: only the camera picture is kept.")
        path = pathlib.Path(self.house.SHOTS) / f"{job}.jpg"
        if not re.fullmatch(r"\d{1,12}", job) or not path.is_file():
            raise Problem(404, "No such picture.")
        return path

    async def get_activity(self, mgr, _who, ask):
        limit, since, place = self.count(ask.query.get("limit"), 100, 500), None, ask.query.get("printer")
        if ask.query.get("since"):
            since = moment(ask.query["since"])
            if since is None:
                raise Problem(400, "since must be a time like 2026-12-26T00:00:00Z.")
        if place:  # 活动里记的是短名；已经删掉的打印机也要查得到，所以认不出时照原样查
            with contextlib.suppress(Problem):
                place = slug(self.find(mgr, place).name)
            place = plain(place, 80)
        try:
            events = await asyncio.to_thread(self.farm.events, limit, plain(ask.query.get("by") or "", 64) or None, place or None, since)
        except Exception as e:  # noqa: BLE001
            log.error("API v1: the activity book did not answer (%s)", type(e).__name__)
            raise Problem(502, "The activity log could not be read.") from None
        return {"events": events}

    @staticmethod
    def count(text, default, most):
        if text in (None, ""):
            return default
        if not re.fullmatch(r"\d{1,4}", text) or not 1 <= int(text) <= most:
            raise Problem(400, f"limit must be a number from 1 to {most}.")
        return int(text)

    # ------------------------------------------------------------ 「打印」页那边
    def knock(self, method, path, headers=None, body=None, **how):
        """到「打印」页（8080）的请求只从这里发：带上门钥匙。收件口（8081）不走这里，钥匙也不给它。"""
        return self.wire.call(method, self.page + path, {**(headers or {}), self.farm.PASS_HEADER: self.door}, body, **how)

    async def page_call(self, method, path, sent=None, **how):
        """问「打印」页一次。没连上、或只读的请求没等到回答 → 502；会改东西的请求（给了 sent 那句话）发出去以后
        没等到回答 → 502 并说明不知道做没做。"""
        try:
            return await asyncio.to_thread(self.knock, method, path, **how)
        except NotSent:
            raise Problem(502, "The print page could not be reached.") from None
        except NoAnswer:
            if sent:
                raise Problem(502, sent, "unknown") from None
            raise Problem(502, "The print page did not answer.") from None

    async def page_json(self, path, optional=False):
        """「打印」页的一个只读地址 → 它回的 JSON。optional：那边还没有这个地址（404）或没答上来，就当没有。"""
        try:
            status, _, data = await self.page_call("GET", path)
            if status == 200:
                return json.loads(data)
        except (Problem, ValueError):
            if not optional:
                raise Problem(502, "The print page did not answer.") from None
        if optional:
            return {}
        raise Problem(502, "The print page did not answer.")

    def size_of(self, file_id):
        """文件多大：「打印」页的清单里没有，问它下载那个地址的头。文件不会变，问到一次就记住。"""
        if file_id not in self.sizes:
            with contextlib.suppress(NotSent, NoAnswer, ValueError):
                status, headers, _ = self.knock("HEAD", f"/api/jobs/{file_id}/file", read_s=5.0)
                if status == 200:
                    self.sizes[file_id] = int(headers.get("content-length", ""))
        return self.sizes.get(file_id)

    async def listing(self, extras=True):
        """等着打的文件，新的在前。只算从「切片」页或这里送来的 G-code（print_page.py 的 sent()：名字以 .gcode 结尾）。"""
        rows = await self.page_json("/api/history")
        rows = [r for r in rows if isinstance(r, dict) and r.get("kind") == "job" and FILE_ID.fullmatch(str(r.get("job") or ""))
                and str(r.get("model") or "").lower().endswith(".gcode")] if isinstance(rows, list) else []
        rows.sort(key=lambda r: r["job"], reverse=True)
        ids = [r["job"] for r in rows]
        targets = await self.page_json("/api/targets", optional=True) if extras else {}
        senders = await self.page_json("/api/senders", optional=True) if extras else {}

        def more():
            until = self.tick() + 5  # 头一回要逐个问大小；问不完的这次先空着
            return {i: self.size_of(i) if i in self.sizes or self.tick() < until else None for i in ids}
        sizes = await asyncio.to_thread(more) if extras else {}
        for gone in set(self.sizes) - set(ids):
            del self.sizes[gone]
        note = lambda book, key: book.get(key) if isinstance(book, dict) and isinstance(book.get(key), str) else None  # noqa: E731
        return [{"id": r["job"], "name": r.get("model"), "sent_at": sent_at(r["job"]),
                 "sent_by": note(senders, r["job"]), "for_printer": note(targets, r["job"]),
                 "material": "+".join(dict.fromkeys(str(f.get("type")) for f in r.get("filaments") or [] if f.get("type"))) or None,
                 "estimate_s": seconds((r.get("values") or {}).get("print_time")), "size_bytes": sizes.get(r["job"])} for r in rows]

    @staticmethod
    def file_id(text):
        if not FILE_ID.fullmatch(text or ""):
            raise Problem(400, "That is not a file id. File ids look like 20261226-044931-abc003.")
        return text

    async def print_id(self, cfg):
        """「打印」页自己给这台打印机的编号。它按地址登记打印机（setup.py），名字可以在页面上改，所以按地址对。"""
        try:
            have = (await self.page_json("/api/settings"))["values"]["printers"]
            ids = [str(p.get("id")) for p in have if p.get("ip") and str(p.get("ip")) == str(cfg.host)]
        except (KeyError, TypeError, AttributeError):
            raise Problem(502, "The print page did not answer.") from None
        if len(ids) != 1 or not PRINT_ID.fullmatch(ids[0]):
            raise Problem(409, "The print page does not have this printer exactly once. Nothing was started.")
        return ids[0]

    # ------------------------------------------------------------ 会改东西的
    async def write(self, mgr, who, actor, name, ask):
        """先看清要做什么，再做，最后不管成没成都记一行。"""
        deed, reason = Deed(ACTIONS[name]), None
        try:
            if name != "files":  # 上传的内容就是文件本身，说明写在地址里
                raw = await small(ask.stream)
                if raw is None:
                    raise Problem(413, "The body is too large.")
                try:
                    ask.body = json.loads(raw) if raw.strip() else {}
                except (ValueError, TypeError):
                    ask.body = None
                if not isinstance(ask.body, dict):
                    ask.body = {}
                    raise Problem(400, "The body must be a JSON object.")
            reason = ask.body.get("reason", ask.query.get("reason"))
            reason = reason.strip() if isinstance(reason, str) else None
            if not reason or len(reason) > 200 or not reason.isprintable():
                reason = None
                raise Problem(400, "reason is required: 1 to 200 characters of plain text saying why this is being done.")
            status, answer = await getattr(self, f"do_{name}")(mgr, who, deed, ask)
        except Problem as e:
            if e.status == 502 and not e.outcome:  # 502 而没说做没做的，都出在动手之前的那几步只读的请求上
                e = Problem(502, f"{e.detail} Nothing was changed.", "not_sent")
            status, answer = e.answer()
        except Exception as e:  # noqa: BLE001 - 做到一半出的岔子：可能已经发出去了，照「不知道」说
            log.error("API v1: %s failed (%s)", deed.action, type(e).__name__)
            status, answer = 502, {"detail": "Something went wrong on the way; it is not known whether this was done. " + (
                "Do not send the start again." if name == "print" else "Read the state before trying again."), "outcome": "unknown"}
        if answer.get("outcome") == "unknown":
            deed.detail = f"{deed.detail}; {UNSURE}" if deed.detail else UNSURE
        if status >= 400:
            with contextlib.suppress(Exception):  # 认不出就留空，照样记
                self.aim(mgr, deed, name, ask)
        try:
            await asyncio.to_thread(lambda: self.farm.record(who, "api", deed.action, printer=deed.printer, target=deed.target,
                                                             detail=deed.detail, reason=reason, actor=actor, ok=status < 400))
        except Exception as e:  # noqa: BLE001 - 记不上不能把已经做了的事说成没做
            log.error("API v1: %s by %s could not be written to the activity log (%s)", deed.action, who, type(e).__name__)
        log.info("API v1: %s by %s on %s -> %s", deed.action, who, deed.printer or "-", status)
        return status, answer

    def aim(self, mgr, deed, name, ask):
        """被拒的那一行也要写清是冲着哪台、哪个文件来的：没走到认的那一步时（比如没写原因），照地址补上。认不出的留空。"""
        if deed.printer is None:
            ref = {"files": ask.query.get("for_printer"), "print": ask.body.get("printer")}.get(name, ask.params.get("printer"))
            with contextlib.suppress(Problem):
                deed.printer = slug(self.find(mgr, ref if isinstance(ref, str) else "").name)
        if deed.target is None:
            file = ask.params.get("file") or ""
            named = plain(ask.query.get("name") or "", 126) if name == "files" else None  # 只有上传的地址里有文件名
            deed.target = file if FILE_ID.fullmatch(file) else named or None

    async def control(self, mgr, deed, ask, action):
        """暂停、继续、停止：上游的 Manager.control，哪个状态能按哪个由它定。"""
        cfg = self.find(mgr, ask.params.get("printer"))
        deed.printer = slug(cfg.name)
        try:
            done = await mgr.control(cfg.id, action)
        except KeyError:
            raise Problem(409, "The printer is not connected right now.") from None
        except self.house.ControlRefused as e:
            raise Problem(409, str(e)) from None
        mgr.broadcast_printers()
        return 200, {"ok": True, "message": done.get("message") or "Sent."}

    async def do_pause(self, mgr, _who, deed, ask):
        return await self.control(mgr, deed, ask, "pause")

    async def do_resume(self, mgr, _who, deed, ask):
        return await self.control(mgr, deed, ask, "resume")

    async def do_stop(self, mgr, _who, deed, ask):
        return await self.control(mgr, deed, ask, "stop")

    async def panel(self, mgr, deed, ask, action, read):
        """速度、温度、风扇、灯：launcher.py 装在驱动上的 panel_do，范围与时机由它的 order() 定。
        read(现在的面板内容) 从请求里取出要发的那几项并写好「改成了什么」；请求的形状不对由它抛 400。"""
        cfg = self.find(mgr, ask.params.get("printer"))
        deed.printer, drv = slug(cfg.name), mgr.drivers.get(cfg.id)
        if drv is None or not getattr(drv, "can_panel", False):
            raise Problem(409, "The printer is not connected right now.")
        args = read(self.panel_of(drv) or {})
        why = drv.panel_blocked()
        if why:
            raise Problem(409, str(why))
        try:
            said = await drv.panel_do(action, args)
        except self.house.ControlRefused as e:
            raise Problem(409, str(e)) from None
        if said != DONE:  # 发出去了，打印机没回话
            raise Problem(502, f"{said} It is not known whether this was done.", "unknown")
        return 200, {"ok": True, "message": said}

    @staticmethod
    def whole(value, what):
        if type(value) is not int:
            raise Problem(400, f"{what} must be a whole number.")
        return value

    @staticmethod
    def one_of(value, known, what):
        """known 是打印机眼下报出来的那几个（panel_info）；它还什么都没报时不在这里拦，交给 order() 去说。"""
        if not isinstance(value, str) or (known and value not in known):
            raise Problem(400, f"{what} must be one of: {', '.join(known) or 'a name'}.")
        return value

    async def do_speed(self, mgr, _who, deed, ask):
        def read(info):
            level = self.whole(ask.body.get("level"), "level")
            deed.detail = (info.get("speeds") or {}).get(str(level), str(level))
            return {"level": level}
        return await self.panel(mgr, deed, ask, "speed", read)

    async def do_temperature(self, mgr, _who, deed, ask):
        def read(info):
            heater = self.one_of(ask.body.get("heater"), [h["key"] for h in info.get("heaters") or []], "heater")
            target = self.whole(ask.body.get("target"), "target")
            deed.detail = f"{heater} {target} °C"
            return {"heater": heater, "target": target}
        return await self.panel(mgr, deed, ask, "temp", read)

    async def do_fan(self, mgr, _who, deed, ask):
        def read(info):
            fan = self.one_of(ask.body.get("fan"), [f["key"] for f in info.get("fans") or []], "fan")
            percent = self.whole(ask.body.get("percent"), "percent")
            deed.detail = f"{fan} {percent}%"
            return {"fan": fan, "percent": percent}
        return await self.panel(mgr, deed, ask, "fan", read)

    async def do_light(self, mgr, _who, deed, ask):
        def read(_info):
            if not isinstance(ask.body.get("on"), bool):
                raise Problem(400, "on must be true or false.")
            deed.detail = "on" if ask.body["on"] else "off"
            return {"on": ask.body["on"]}
        return await self.panel(mgr, deed, ask, "light", read)

    async def do_plate(self, mgr, _who, deed, ask):
        """有人把打好的零件拿走了：与页面上点「已取走」是同一件事（launcher.py 的 plate_taken）。"""
        cfg = self.find(mgr, ask.params.get("printer"))
        deed.printer = slug(cfg.name)
        self.house.note_plate(mgr, cfg.id)
        return 200, {"ok": True, "message": "Done."}

    async def do_delete(self, _mgr, _who, deed, ask):
        deed.target = file_id = self.file_id(ask.params.get("file"))
        file = next((f for f in await self.listing(extras=False) if f["id"] == file_id), None)
        if file is None:
            raise Problem(404, "No such file.")
        deed.target = file["name"] or file_id
        status, _, _ = await self.page_call("DELETE", f"/api/jobs/{file_id}",
                                            sent="The delete was sent, but no answer came back. Read the file list to see whether it is gone.")
        if status == 404:
            raise Problem(404, "No such file.")
        if status != 200:
            raise Problem(502, "The print page answered with an error. Read the file list to see whether the file is gone.", "unknown")
        self.sizes.pop(file_id, None)
        return 200, {"ok": True, "message": f"Deleted {deed.target}."}

    async def note(self, name):
        """在「打印」页留一张条子：接下来送到收件口的那个文件是 name 的；name 为空 = 把条子收回。返回留没留成。
        留不上、收不回都不挡上传：留不上只是文件上没有人名，收不回的那张过几分钟自己作废（handover.py 的 sender()）。"""
        if not self.tell:
            return False
        try:
            await self.tell(name)
        except Exception as e:  # noqa: BLE001
            log.warning("API v1: the print page did not take the note about who is sending (%s)", type(e).__name__)
            return False
        return True

    async def do_files(self, mgr, who, deed, ask):
        """收一个 G-code：先落到本机的临时文件里（边收边数，超了就停），再整个交给收件口 handover.py。"""
        name = (ask.query.get("name") or "").strip()
        deed.target = plain(name, 126) or None
        if not FILE_NAME.fullmatch(name):
            raise Problem(400, "name must be a file name ending in .gcode (letters, digits, spaces and - _ . ( ) + only).")
        send = {}  # 交给收件口的头只有「给哪台切的」。是谁送的不在这里：收件口不信请求头里自称的名字，只认下面留的那张条子
        if ask.query.get("for_printer"):
            deed.printer = send["x-api-key"] = slug(self.find(mgr, ask.query["for_printer"]).name)
            if not TARGET.fullmatch(deed.printer):
                raise Problem(400, "for_printer cannot be noted for a printer with this name. Leave it out.")
        told = ask.headers.get("content-length") or ""
        if told.isdigit() and int(told) > self.most:
            raise Problem(413, f"The file is larger than {self.most >> 20} MB.")
        if self.uploading >= 2:
            raise Problem(409, "Two uploads are already running. Try again when one of them is done.")
        self.uploading, path, size, named = self.uploading + 1, None, 0, False
        try:
            handle, path = tempfile.mkstemp(prefix="loft-api-", suffix=".gcode", dir=self.spool)
            with os.fdopen(handle, "wb") as out:
                try:
                    async for chunk in ask.stream():
                        size += len(chunk)
                        if size > self.most:
                            raise Problem(413, f"The file is larger than {self.most >> 20} MB.")
                        await asyncio.to_thread(out.write, chunk)
                except (Problem, OSError):
                    raise
                except Exception as e:  # noqa: BLE001 - 调用方中途断了
                    log.info("API v1: an upload was cut off (%s)", type(e).__name__)
                    raise Problem(400, "The upload was cut off. Nothing was stored.") from None
            if not size:
                raise Problem(400, "The request has no file content.")
            # 这个文件是谁送的：令牌的名字，不是调用方带来的头。条子到这一步才留：前面被拒的（名字不对、太大、没内容）不该留下一张没人取的
            named, taken = await self.note(who), False
            try:
                status, _, data = await asyncio.to_thread(self.wire.upload, f"{self.inbox}/api/files/local", path, name, send,
                                                          read_s=INBOX_WAIT_S)
                taken = status == 201
            except NotSent:
                raise Problem(502, "The print page could not be reached. Nothing was stored.", "not_sent") from None
            except NoAnswer:
                raise Problem(502, "The file was sent, but no answer came back. Read the file list to see whether it arrived. "
                                   "Do not send it again before that.", "unknown") from None
            finally:
                if not taken:  # 没被收下（被拒、没送到、不知道送没送到）：把条子收回，别让它落到下一个人的文件上
                    await self.note(None)
        except OSError as e:  # 临时目录写不进去（满了、没有）：还什么都没交出去
            log.error("API v1: the upload could not be kept on disk (%s)", type(e).__name__)
            raise Problem(502, "This site could not take the upload right now. Nothing was stored.", "not_sent") from None
        finally:
            self.uploading -= 1
            with contextlib.suppress(OSError, TypeError):
                os.unlink(path)
        try:
            said = json.loads(data)
        except ValueError:
            said = {}
        said = said if isinstance(said, dict) else {}
        if status != 201:
            # 收件口的话是我们自己写的（handover.py）：不是这个机型、喷嘴不对、有曲面层、磁盘满了
            why = plain(said.get("error") or "", 300) or "The print page did not take the file."
            if status in (400, 415):
                raise Problem(400, why)
            if status in (409, 413, 507):
                raise Problem(409 if status == 507 else status, why)
            raise Problem(502, "The print page did not take the file; read the file list to make sure.", "unknown")
        file_id = str(((said.get("files") or {}).get("local") or {}).get("path") or "")
        if not FILE_ID.fullmatch(file_id):
            raise Problem(502, "The file was sent, but the answer could not be read. Read the file list to see whether it arrived.", "unknown")
        self.sizes[file_id] = size
        deed.target = str(((said.get("files") or {}).get("local") or {}).get("name") or name)
        with contextlib.suppress(Problem):  # 已经存好了：这时问不到清单，也不能把成功说成失败
            for file in await self.listing():
                if file["id"] == file_id:
                    return 200, file
        return 200, {"id": file_id, "name": deed.target, "sent_at": sent_at(file_id), "sent_by": who if named else None, "for_printer": deed.printer,
                     "material": None, "estimate_s": None, "size_bytes": size}

    async def do_print(self, mgr, who, deed, ask):
        """开打。同一台打印机同时只办一个开打的请求；从发「床面已清空」起只往前走一次，不重发。"""
        deed.target = file_id = self.file_id(ask.params.get("file"))
        if not isinstance(ask.body.get("printer"), str) or not ask.body["printer"].strip():
            raise Problem(400, "printer is required: the slug of the printer to print on.")
        cfg = self.find(mgr, ask.body["printer"])
        deed.printer = slug(cfg.name)
        mine = {cfg.id, str(cfg.host)}  # 占的是这一台，也是它的地址（见文件头第 4 条）
        if mine & self.starting:
            raise Problem(409, "Another start is already on its way to this printer.")
        self.starting |= mine
        try:
            file = next((f for f in await self.listing(extras=False) if f["id"] == file_id), None)
            if file is None:
                raise Problem(404, "No such file.")
            deed.target = file["name"] or file_id
            since = self.tick() - max(self.started.get(k, -1e9) for k in mine)  # started 记的是上一次答复的时刻，见本函数结尾
            if since < self.gap:
                raise Problem(409, f"This site answered the last start for this printer {int(since)} s ago and sends no other for "
                                   f"{int(self.gap)} s after that. This one was not sent.")
            their = await self.print_id(cfg)

            def not_now():
                """这一刻不能开打的原因（在线、空闲、没在校准、板上没有没清的东西）。不等任何东西。"""
                view, info = mgr.printer_view(cfg), self.panel_of(mgr.drivers.get(cfg.id))
                st = view.get("status") or {}
                return self.no_start(self.state_of(st), st, info, self.left_on(view, self.state_of(st)))
            refused = not_now()
            if refused:
                raise Problem(409, refused)
            # 「打印」页开打前要先听到一句「床面已清空」（网页上是勾选框，要人自己勾）。这里替调用方说这一句：依据只有上面核过的
            # 那条记录（按打印记录推的，不是看出来的），本站不看床面。调用方要自己先取一帧摄像头画面看过，说明里写着。
            try:
                status, _, _ = await asyncio.to_thread(self.knock, "POST", f"/api/printer/bed-clear?printer={their}", read_s=10.0)
            except (NotSent, NoAnswer):
                status = None
            if status != 200:  # 这一步只是让「打印」页记下一句话，还没有东西发给打印机
                raise Problem(502, "The print page did not take the bed confirmation. Nothing was started.", "not_sent")
            changed = not_now()  # 上一步等的那一会儿里可能有人在别处开了打：再看一眼
            if changed:
                raise Problem(409, changed)
            # 「这一次是谁开的」要在发出去之前记（farm.py 的意向）：打印机一报出任务，站点就去认领，等「打印」页回了话再记就晚了。
            # 明确没开成的（没连上、被当场拒绝）马上收回；不知道开没开的留着：万一真开了，要认得到人。
            await self.soft(self.farm.set_running, cfg.id, who)
            reached = True  # 从这里起「开始」可能已经到了打印机；只有下面确定没开成的那两处把它改回 False
            try:
                # 发给哪一台写两处：地址里的 ?printer= 和内容里的 printer。「打印」页只在 Content-Type 是 JSON 时才读内容，
                # 否则看地址，两处都没有就用它的第一台：所以哪一处丢了，另一处还点着同一台。
                try:
                    status, _, data = await asyncio.to_thread(
                        self.knock, "POST", f"/api/jobs/{file_id}/print?printer={their}", {"Content-Type": "application/json"},
                        json.dumps({"printer": their}).encode(), read_s=self.start_wait)
                except NotSent:
                    reached = False
                    await self.soft(self.farm.clear_running, cfg.id, who)
                    raise Problem(502, "The print page could not be reached. Nothing was started.", "not_sent") from None
                except NoAnswer:
                    raise Problem(502, SENT_UNKNOWN, "unknown") from None
                try:
                    said = json.loads(data)
                except ValueError:
                    said = {}
                said = said if isinstance(said, dict) else {}
                if status == 200 and said.get("ok") is True:
                    return 200, {"ok": True, "message": f"Started {deed.target} on {cfg.name}."}
                code = (said.get("error") or {}).get("code") if isinstance(said.get("error"), dict) else None
                if status == 409 and code in NOT_STARTED or status in (400, 404, 503):
                    reached = False
                    if status < 500:  # 收回的线与网页那边（farm.py 的 Gate）相同：答 4xx 的才收；答 5xx 的留着，十分钟后自己作废
                        await self.soft(self.farm.clear_running, cfg.id, who)
                    if status == 404:
                        raise Problem(404, "No such file.")
                    raise Problem(409, f"{NOT_STARTED.get(code, 'The print page refused the request.')} Nothing was started.")
                raise Problem(502, SENT_UNKNOWN, "unknown")
            finally:
                # 90 秒从答复的这一刻算起（开成了、不知道开没开、半路出了别的岔子都算），不从发出去的那一刻算：「打印」页要先把文件
                # 传给打印机，回话可能在几分钟之后（最多等 start_wait）。从发出去算的话，拿到「不知道」马上重试的那一次就又发出去了。
                # 等回话的那一段不靠它挡：这时还占着（starting）。
                if reached:
                    self.started.update(dict.fromkeys(mine, self.tick()))
        finally:
            self.starting -= mine


class Reply:
    """发回去的一个回答（ASGI）。上游的路由只要求处理函数交回一个能这样调用的东西，所以本文件不用 import starlette。"""

    def __init__(self, status, body, kind="application/json", cache="no-store", allow=""):
        self.status, self.body, self.kind, self.cache, self.allow = status, body, kind, cache, allow

    async def __call__(self, scope, _receive, send):
        await send({"type": "http.response.start", "status": self.status, "headers": [
            (b"content-type", self.kind.encode()), (b"content-length", str(len(self.body)).encode()), (b"cache-control", self.cache.encode()),
            *([(b"allow", self.allow.encode())] if self.allow else [])]})
        await send({"type": "http.response.body", "body": b"" if scope.get("method") == "HEAD" else self.body})


class Elsewhere:
    """这组地址下面别的一切，什么方法都接：没有这个地址、末尾多一个斜杠的 404，地址对而方法不对的 405。也先认令牌，没带对的一律 401：
    试不出哪些地址是有的。不接的话由上游的路由答：加上或去掉末尾的斜杠就对得上的，它答 307，Location 里是 http:// 和容器的名字。
    写成类而不是函数：上游的路由只把 GET 交给函数，类的实例才是什么方法都交。"""

    def __init__(self, api):
        self.api = api
        self.known = [(re.compile(re.sub(r"\\\{\w+\\\}", "[^/]+", re.escape(path))), methods) for methods, path, _ in PATHS]

    async def __call__(self, scope, receive, send):
        takes = next((methods for path, methods in self.known if path.fullmatch(scope["path"])), None)
        try:
            await self.api.enter({k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]})
            raise Problem(405, "Method Not Allowed") if takes else Problem(404, "Not Found")
        except Problem as e:
            status, answer = e.answer()
        allow = ", ".join(takes + ["HEAD"] * ("GET" in takes)) if status == 405 else ""
        await Reply(status, json.dumps(answer).encode(), allow=allow)(scope, receive, send)


def routes(house, farm=None, env=None, **more):
    """[(方法, 地址, 处理函数)…]，launcher.py 逐条挂上：app.router.add_route(地址, 处理函数, methods=方法)。
    house 传 launcher.py 的 globals()；more 里要给 tell 与 door（见 Api）。处理函数收上游（starlette）的 request，只用它的 path_params、
    query_params、headers、stream()、method 与 app.state.mgr。最后两条不是这样的处理函数，是直接收 ASGI 的（见 Elsewhere）。"""
    if isinstance(house, dict):
        house = types.SimpleNamespace(**house)
    if farm is None:
        import farm  # launcher.py 已经把 /loft 放进 sys.path
    api = Api(house, farm, os.environ if env is None else env, **more)

    def route(name):
        async def answer(request):
            ask = Ask(dict(request.path_params), dict(request.query_params), {k.lower(): v for k, v in request.headers.items()}, request.stream)
            status, body = await api.handle(request.app.state.mgr, request.method, name, ask)
            if isinstance(body, Picture):
                return Reply(status, bytes(body), "image/jpeg")
            if isinstance(body, pathlib.Path):  # 结束时拍的那一张：要令牌才看得到，只许调用方自己留着
                try:
                    return Reply(status, await asyncio.to_thread(body.read_bytes), "image/jpeg", "private, max-age=86400")
                except OSError:
                    status, body = 404, {"detail": "No such picture."}
            return Reply(status, json.dumps(body, ensure_ascii=False).encode())
        return answer

    # 方法写 None = 什么方法都接。这两条排在最后：上游的路由按先后挑，前面的都对不上才轮到它们
    return [(methods, path, route(name)) for methods, path, name in PATHS] + [
        (None, path, Elsewhere(api)) for path in ("/api/v1/{rest:path}", "/api/v1")]
