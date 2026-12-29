"""「打印」页（上游 mZ738/kobra-s1-print v2.3.0，不改它的源码）的启动脚本：改一份页面文件的副本，再照常跑起来。

  1. 页面挪到 /print/ 下：上游写死的是 /api/… 与 /static/…，不改就会打到 PrintFloor 自己的地址上。
  2. 「校准中」状态：上游把「忙但没有任务」画成打印中，还给出 Pause / Cancel。
  3. 加 print-wide.js / print-wide.css：宽屏分栏、摄像头画面、从「切片」页送来的文件（看、再改、删）。
  4. 送来的文件一直留着，由人来删（上游只留最近 30 个任务）；另加几个地址：零件的样子、文件对应哪个切片项目、是给哪台打印机切的、
     是谁送来的（名字由 PrintFloor 那一侧认出来：网页上是登录的人，/api/v1/ 是令牌的程序名；放在 x-loft-user 头里）。
  5. 门（Door）：这个容器没有登录，谁连得上谁就能开打。compose.yaml 里它不对外开端口，但站点那个容器里会往外发请求的
     不只是认人那一层（上游的通知、打印机驱动都会按人填的地址发），所以再加一道：只认带着门钥匙的请求。钥匙只有
     认人那一层（farm.Gate）和给程序用的 /api/v1/（api_v1.py）会加，别的请求一律 403；健康检查用的两个只读地址除外。
  6. 一台打印机同时只办一次开打（one_start）：上游先传文件、传完才发「开始」，传的那几分钟里再按一次它照收，打印机就会收到两次。
     「开始」发出去之后的 90 秒里也不再收：打印机可能收下了却不吭声，还报着空闲。看见它开始打了、又停下来了，就不用等满 90 秒。
     传文件的那一会儿里打印机忙过、断过线、换了地址，或者临发之前问它不答，「开始」就不发。发出去以后等打印机回话最多 60 秒（上游只等 10 秒）。
  7. 每次开打都打开打印机自带的 AI 检测（上游写死为关）。
  8. 打印机重启以后这一页会自己重新登录（log_in_again）：上游只登录一次，打印机换了连接用的账号它就一直连不上。

本文件在 compose.yaml 里挂到容器的 /loft。每处改动都核处数，对不上就起不来：说明上游换了版本，要重新看一遍。
"""
import contextvars
import hashlib
import hmac
import inspect
import json
import math
import os
import pathlib
import re
import shutil
import sys
import threading
import time
import types

HERE = pathlib.Path(__file__).resolve().parent
EXTRA = ("print-wide.css", "loft-share.js", "loft-cam.js", "loft-shape.js", "print-wide.js")
WORDS = ("loft-zh.js", "loft-words.js")  # 中文界面：词表，和用它的那一小段。排在页面最前面，网页一边收一边就换好
OVER = ("finished", "stoped", "stopped", "failed", "cancelled")  # 打印机说一个任务到头了：last_project.state。stoped 是它自己的拼法；别的几个没见过，写上不碍事
STEPS = ("auto_leveling", "leveling", "z_offset_calibrating", "frequency_sweeping")
PASS_HEADER = b"x-loft-gate"  # 与 farm.py 的 PASS_HEADER 是同一个名字
OPEN = ("/health", "/api/options")  # compose.yaml 的健康检查用的两个地址：只读，不带钥匙也答
HOLD_S = float(os.environ.get("PRINTFARM_START_GAP_S") or 90)  # 「开始」发出去之后，这么久不再开同一台；与 api_v1.py 的那 90 秒是同一个数
LOST_S = 45  # 和打印机的连接断着超过这么久，就重新登录
ACE_S = 60  # 连上打印机多久还没有报过料槽，就算它没有 ACE
ANSWER_S = 60  # 「开始」发出去之后等打印机回话的时间。上游只等 10 秒：见过一台真机过了 10 秒还没回话，其实已经在打
# 随「开始」一起发的 AI 检测开关。上游发的是 {"status": 0}（关）。这个写法在一台真机（Kobra S1）上读回来确实开了；别的机器没有试过
AI = {"status": 3, "type": 2, "count": 60, "notice_type": [0, 1], "sensitivity_level": [1, 1]}
WHY = {  # 我们自己加的错误代码 → 页面上的英文、德文（那一页只有这两种）。头两个是文件也没传；接着三个是文件传了、「开始」没发。api_v1.py 的 NOT_STARTED 也列着
    "start_on_its_way": ("Nothing was started. Another start is still on its way to this printer: its file is being sent. Wait until that one is done.",
                         "Es wurde nichts gestartet. Ein anderer Start ist noch unterwegs zu diesem Drucker: Die Datei wird gerade übertragen. Bitte warten, bis das erledigt ist."),
    "start_just_sent": ("Nothing was started. A start was sent to this printer a moment ago. Wait {s} s, then try again.",
                        "Es wurde nichts gestartet. An diesen Drucker wurde gerade erst ein Start gesendet. Bitte noch {s} s warten, dann neu versuchen."),
    "busy_while_sending": ("Nothing was started. While the file was being sent, the printer was busy or lost its connection, so someone may have used it. Check that nothing is printing and the bed is empty, then try again.",
                           "Es wurde nichts gestartet. Während der Übertragung war der Drucker beschäftigt oder nicht verbunden; vielleicht hat ihn jemand benutzt. Bitte prüfen, dass gerade nichts gedruckt wird und das Druckbett leer ist, dann neu versuchen."),
    "silent_before_start": ("Nothing was started. The file was sent, but then the printer did not answer. Check that it is on and connected, then try again. The file will be sent again.",
                            "Es wurde nichts gestartet. Die Datei wurde übertragen, aber der Drucker hat danach nicht geantwortet. Bitte prüfen, ob er an und verbunden ist, dann neu versuchen. Die Datei wird dabei noch einmal übertragen."),
    "moved_while_sending": ("Nothing was started. The address of the printer you chose was changed, or the printer was removed, while the file was being sent. Ask whoever looks after the printers before you try again.",
                            "Es wurde nichts gestartet. Während der Übertragung wurde die Adresse des gewählten Druckers geändert oder der Drucker entfernt. Bitte erst bei der Person nachfragen, die die Drucker betreut, dann neu versuchen."),
    # 这一个正相反：「开始」发出去了，没等到回话，不知道开没开。它不许进 NOT_STARTED
    "start_unanswered": ("The start was sent, but the printer did not answer. It may be printing already. Do not press “Start print” again; go and look at the printer first.",
                         "Der Start wurde gesendet, aber der Drucker hat nicht geantwortet. Vielleicht druckt er schon. Bitte nicht noch einmal auf „Druck starten“ drücken, sondern zuerst am Drucker nachsehen."),
    # 这一个和开打无关：上游把程序里的错误名（URLError）写在「Not connected」后面，换成该看什么。改写在 EDITS 里
    "unreachable": ("Can't reach the printer. Check that it is switched on and that its address is right.",
                    "Der Drucker ist nicht erreichbar. Bitte prüfen, ob er eingeschaltet ist und die Adresse stimmt."),
}

EDITS = [  # (文件, 原文, 改成, 处数)
    ("app.js", "'/api/", "'/print/api/", 17),
    ("app.js", "`/api/", "`/print/api/", 13),
    ("index.html", '"/static/', '"/print/static/', 6),
    ("manifest.webmanifest", '"/static/', '"/print/static/', 1),
    ("manifest.webmanifest", '"start_url": "/"', '"start_url": "/print/"', 1),
    # 校准中
    ("app.js", "busy: ['busy', 'printing'] };",
     "busy: ['busy', 'calibrating'], " + ", ".join(f"{s}: ['calibrating', 'calibrating']" for s in STEPS) + " };", 1),
    ("app.js", "const CARD_CLASS = { ", "const CARD_CLASS = { calibrating: 'calibrating', receiving: 'printing', ", 1),
    ("app.js", "  if (z === 'printing' || z === 'busy') return 'printing';",
     "  if (STATE[z]?.[1] === 'calibrating') return 'calibrating';\n  if (z === 'downloading') return 'receiving';\n  if (STATE[z]?.[0] === 'printing') return 'printing';", 1),
    # 打印中每次更新，打印机的状态词是 updated（实测）；上游不认识，写成 Ready
    ("app.js", "const STATE = { printing: ['printing', 'printing'],", "const STATE = { printing: ['printing', 'printing'], updated: ['printing', 'printing'],", 1),
    ("app.js", "buttonsShow(active, raw);", "buttonsShow(active && !!info.project, raw);", 1),
    ("app.js", "controlsShow(z, active, info);", "controlsShow(z, active && !!info.project, info);", 1),
    ("i18n.js", "'state.busy': 'Busy',", "'state.busy': 'Calibrating / busy', 'state.calibrating': 'Calibrating', "
                                          "'card.calibrating': 'Calibrating / busy',", 1),
    ("i18n.js", "'state.busy': 'Beschäftigt',", "'state.busy': 'Kalibriert / beschäftigt', 'state.calibrating': 'Kalibriert', "
                                                 "'card.calibrating': 'Kalibriert / beschäftigt',", 1),
    # 打印机正在收文件：上游不认识 downloading，照原样写出来
    ("app.js", "preheating: ['preheating', 'printing'],", "preheating: ['preheating', 'printing'], downloading: ['receiving', 'printing'],", 1),
    ("i18n.js", "'state.preheating': 'Heating up',", "'state.preheating': 'Heating up', 'state.receiving': 'Receiving the file', 'card.receiving': 'Receiving the file',", 1),
    ("i18n.js", "'state.preheating': 'Heizt auf',", "'state.preheating': 'Heizt auf', 'state.receiving': 'Empfängt die Datei', 'card.receiving': 'Empfängt die Datei',", 1),
    # 连不上打印机：exception 只带着程序里的错误名。网络上的那几种换成 WHY 的 unreachable，别的照旧
    ("i18n.js", "  const key = 'err.' + err.code;", "  const key = 'err.' + (err.code === 'exception' && /^(URLError|OSError|gaierror|SSL\\w*|RemoteDisconnected|timeout|\\w*Timeout\\w*|Connection\\w+)$/.test(err.params?.type) ? 'unreachable' : err.code);", 1),
    # WHY 里的那几句：页面照错误代码找话，找不到才用随错误一起来的那句
    *(("i18n.js", old, old + "".join(f" {json.dumps('err.' + code)}: {json.dumps(text[n], ensure_ascii=False)}," for code, text in WHY.items()), 1) for n, old in enumerate((
        "'err.printer_not_ready': 'Printer is not ready (not connected, report too old or busy).',",
        "'err.printer_not_ready': 'Drucker ist nicht bereit (nicht verbunden, Bericht zu alt oder beschäftigt).',"))),
    # 中文界面（layer/loft-words.js）：上游只有德文、英文，浏览器是中文的一律当英文。让它认得中文，每写一句都先问我们的词表，词表里没有的还是英文
    ("i18n.js", "function detect() {\n", "function detect() {\n  if (/^zh/i.test(navigator.language) && window.loftWords) return 'zh';\n", 1),
    ("i18n.js", "  if (active === 'de') return 'de-DE';\n", "  if (active === 'de') return 'de-DE';\n  if (active === 'zh') return 'zh-CN';\n", 1),
    ("i18n.js", "document.documentElement.lang = active;", "document.documentElement.lang = active === 'zh' ? 'zh-CN' : active;", 1),
    ("i18n.js", "  if (typeof s === 'function') return s({ ...p, n: params.n });\n",
     "  const zh = active === 'zh' ? window.loftWords.table(key, s, p, params.n) : null;\n  if (zh !== null) return zh;\n"
     "  if (typeof s === 'function') return s({ ...p, n: params.n });\n", 1),
    ("app.js", "v.print_time || ''", "(window.loftWords?.time(v.print_time || '') ?? (v.print_time || ''))", 2),
    ("app.js", "v.print_time || '–'", "(window.loftWords?.time(v.print_time || '') ?? v.print_time) || '–'", 1),
    # 说不出用的是哪种料的那些克数，「Statistics」里照样写一行。上游只在 2.3.0 以前记的账里见得到，所以写着「before 2.3.0」；没有 ACE 的打印机现在也会有（no_ace）
    ("i18n.js", "'stats.unknownMaterial': 'unknown (before 2.3.0)',", "'stats.unknownMaterial': 'unknown',", 1),
    ("i18n.js", "'stats.unknownMaterial': 'unbekannt (vor 2.3.0)',", "'stats.unknownMaterial': 'unbekannt',", 1),
    # 从「切片」页送来的只有 G-code，没有模型可看
    ("app.js", "z.dataset.role = 'view';", "z.dataset.role = 'view'; z.hidden = /\\.gcode$/i.test(j.model || '');", 1),
]
USED = ("async function api(path, opt = {})", "function printDialog(j, keep = false)", "async function historyLoad()", "async function printerSwitch(id)",
        "let printerList =", "let allState = {};", "$('printer-card').dataset.for = forId",  # window.loftPrint 交给 print-wide.js 的，和它盯着的「现在看的是哪台」
        # 按下 Start print 之后 print-wide.js 取消「床面已清空」那个勾，靠的是这几行：每走一步都写 pd-status；按钮照那个勾定能不能按
        "function pdCheck() { $('pd-start').disabled = !(printerReady && $('pd-bed').checked && curJob); }", "$('pd-bed').onchange = pdCheck;",
        "$('pd-start').disabled = true; $('pd-status').textContent = t('pd.starting');", "catch (e) { $('pd-status').textContent = t('common.error', { msg: e.message }); pdCheck(); }",
        "'pd.start': 'Start print',", "'pd.start': 'Druck starten',")  # WHY 的 start_unanswered 里点名的那个按钮
# print-wide.css 点到的名字里，上游的页面上本来就没有的（loft 开头的不用列）：我们自己加的；data-theme 由 PrintFloor 的标签栏写（launcher.py 的 USED 里核）
OURS = {"canvas", "output", ".framed", ".calibrating", "--page-x", '[data-theme="light"]', '[data-theme="dark"]'}


# names、missing 两个函数和 launcher.py 里的一字不差（两个容器，各读各的）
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


def patch(static):
    """就地修改 static 里的页面文件，并放进自己的几个文件。"""
    # 先拿没动过的原文核一遍：print-wide.css 点到的名字、print-wide.js 找的元素，和它给自己的元素用的上游类（样子由上游的样式表给）
    page, styles = ("\n".join(f.read_text(encoding="utf-8") for f in sorted(static.iterdir()) if f.suffix in kinds) for kinds in ((".html", ".js"), (".css",)))
    js = (HERE / "print-wide.js").read_text(encoding="utf-8")
    found = "".join(f"{sel} {{}}\n" for sel in re.findall(r'\.(?:querySelector|closest)\("([^"]+)"\)', js))
    dressed = {c for cls in re.findall(r'make\("\w+", (?:\w+ \? "" : )?"([^"]+)"', js) for c in cls.split() if not c.startswith("loft-")}
    gone = [u for u in USED if u not in page] + missing((HERE / "print-wide.css").read_text(encoding="utf-8") + found, page, styles, OURS)
    gone += sorted(f".{c} (style.css)" for c in dressed if not re.search(rf"\.{c}(?![\w-])", styles))
    assert dressed and not gone, f"upstream changed what print-wide.css and print-wide.js build on: {gone}"
    for name, old, new, want in EDITS:
        f = static / name
        text = f.read_text(encoding="utf-8")
        assert text.count(old) == want, f"upstream changed {name}: {old!r} x{text.count(old)}, expected x{want}"
        f.write_text(text.replace(old, new), encoding="utf-8")
    app = static / "app.js"  # 它是模块，里面的函数外面看不见
    app.write_text(app.read_text(encoding="utf-8") + "\nwindow.loftPrint = { api, printDialog, historyLoad, printerSwitch, printers: () => printerList, states: () => allState };\n", encoding="utf-8")
    for name in EXTRA + WORDS:
        shutil.copy(HERE / name, static / name)
    ver = hashlib.sha256(b"".join((static / n).read_bytes() for n in ("app.js", "i18n.js", *EXTRA, *WORDS))).hexdigest()[:10]
    index = static / "index.html"
    page = index.read_text(encoding="utf-8")
    used = set(re.findall(r'(?:\$|section)\("([\w-]+)"\)', (static / "print-wide.js").read_text(encoding="utf-8")))
    gone = sorted(i for i in used if f'id="{i}"' not in page)
    assert used and not gone, f"upstream changed what print-wide.js builds on: {gone}"
    for anchor, extra in (("</head>", f'<link rel="stylesheet" href="/print/static/print-wide.css?v={ver}">\n' + "".join(f'<script src="/print/static/{n}?v={ver}" data-for="print"></script>\n' for n in WORDS)),
                          ("</body>", "".join(f'<script src="/print/static/{n}?v={ver}"></script>\n' for n in EXTRA[1:-1]) +
                                      f'<script type="module" src="/print/static/print-wide.js?v={ver}"></script>\n')):
        assert page.count(anchor) == 1, f"upstream changed index.html: {anchor}"
        page = page.replace(anchor, extra + anchor)
    index.write_text(page, encoding="utf-8")


def sent(job):
    """这个任务目录是不是从「切片」页送来的：它们的「模型」就是 G-code，这一页自己切的是 STL / 3MF。"""
    try:
        return json.loads((job / "job.json").read_text(encoding="utf-8"))["model"].lower().endswith(".gcode")
    except (OSError, ValueError, KeyError, AttributeError):
        return False


def keep_sent(upstream):
    """上游每切一次就把旧任务删到只剩 keep_jobs 个。送来的文件不归它管。"""
    assert callable(upstream._cleanup), "upstream changed how it deletes old jobs"

    def cleanup():
        own = sorted((p for p in upstream.JOBS.iterdir() if p.is_dir() and not sent(p)), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in own[upstream._settings()["keep_jobs"]:]:
            shutil.rmtree(old, ignore_errors=True)
    upstream._cleanup = cleanup


def no_ace(upstream):
    """没有 ACE 的打印机，打完的用料也算数。上游只认料槽：说不出从哪个槽来的，就挂着「slot unclear」等人归，这一台却没有槽可归。
      · 记的时候直接写成不用归的，用量照样进统计；价钱按设置里的默认价算（上游只给有料槽的算钱）。
      · 用的是什么料：从这一页开打的，照那个文件切片时选的（job.json 的 filaments），和这笔账记在一起，以后删了文件也还在。
        上游按料槽记料名，这里没有槽，槽名写成空的。别处开打的、一个文件里选了几种料的，说不出是哪种，统计里算在「unknown」那一行。
      · 从来没报过料槽才算没有 ACE。头 ACE_S 秒先不记：有 ACE 的，它的报告比「上一个任务」来得晚。
    「打印」页上的「ACE 里的耗材」那几块由 print-wide.js 第 7 节收起来。"""
    shelf, whole, cost, stats = upstream.Spools, upstream.Spools._book, upstream._cost, upstream._stats
    lines = {whole: ['self.d["last"] = {', '"open": not per_slot,', '"job": (run or {}).get("job")', "**self._slot_facts(per_slot)}", '[self.d["last"]])'],
             shelf.update: ["self.slots = ", 'self.d["slots"][slot] = k', "self._book(last_project, project)"], shelf.all_bookings: ["for f in BOOKING_FIELDS}"],
             cost: ['(b.get("grams_per_slot") or {}).items()', 'e.get("price_per_kg")'],
             stats: ['if b.get("ignored"):', "_cost(b, e)", 'for slot, g in per_slot.items():', 'name = mats.get(str(slot)) or "?"', 'months.setdefault(t[:7] or "?",', '"total": tidy(total)']}
    gone = [line for f, want in lines.items() for line in want if line not in inspect.getsource(f)]
    gone += [] if "materials" in inspect.getmodule(shelf).BOOKING_FIELDS else ["BOOKING_FIELDS"]
    assert not gone, f"upstream changed how it counts filament: {gone}"

    def sliced_for(job):
        """这个任务的文件是给哪种料切的；不止一种、没有这个任务、读不出来，就是空的。"""
        try:
            kinds = {f["type"] for f in upstream._job(upstream.JOBS / job)["filaments"]} if job else set()
        except (OSError, ValueError, KeyError, TypeError):
            return ""
        return kinds.pop() if len(kinds) == 1 else ""

    def book(self, last, project=None):
        bare, before = not self.slots and not self.d["slots"], self.d["last"]
        if bare and time.monotonic() - self.__dict__.setdefault("loft_since", time.monotonic()) < ACE_S:
            return False
        done = whole(self, last, project)
        if bare and self.d["last"] is not before:
            self.d["last"].update(open=False, materials={"": sliced_for(self.d["last"]["job"])})
        return done

    def slotless(b):
        return not (b.get("grams_per_slot") or b.get("open") or b.get("ignored"))

    def price(b, e=None):
        if not slotless(b):
            return cost(b, e)
        kg = (e or upstream._settings()).get("price_per_kg") or 0
        return round(float(b.get("grams") or 0) / 1000 * float(kg), 2) if kg else None

    def counted():
        """上游的统计，加上没有料槽的那些用料。月份的写法和上游一样。"""
        found = stats()
        months = {m["month"]: m for m in found["months"]}
        for pid in list(upstream.PRINTERS):
            for b in upstream._spools_for(pid).all_bookings():
                name, grams = (b.get("materials") or {}).get("") or "?", float(b.get("grams") or 0)
                for x in (months.get((b.get("time") or "")[:7] or "?"), found["total"]) if slotless(b) else ():
                    if x:  # 刚好在这中间记下的头一笔，那个月还没有
                        x["materials"][name] = round(x["materials"].get(name, 0) + grams, 1)
        return found

    shelf._book, upstream._cost, upstream._stats = book, price, counted


def one_start(upstream):
    """一台打印机同时只办一次开打，不管是谁按的（网页、程序、另一个人）。上游的 print_file 先传文件（大的几分钟）再发「开始」，
    传的时候打印机还报空闲，所以它自己那句「空闲才开」挡不住第二次。
      · 从进 print_file 占到它返回：「开始」发出去了、有了回音，或者出了错。已经有人占着就当场拒绝，不排队。
      · 占的是这台打印机，也是它的地址：从设置里删掉、照原来的地址再加回来，编号一样也是一台「新」的，机器却还是那一台。
      · 「开始」发出去、有了结果以后，再过 HOLD_S 秒才许开下一次：打印机收下了也可能不回话，还接着报一阵空闲（见过 45 秒）。
        没发出去的、打印机明确拒绝的不算，可以马上再开。只记一个到几时为止，不占着线程等；只在内存里，这个进程重启就忘了。
        不用等满的只有一种：先看见它在打我们这个文件，后来它报空闲，并且说上一个任务就是这个文件、已经到头（last_project，
        打完了或者被停掉了）。那一次「开始」它确实收到过、也办完了，不会再冒出来。少看见哪一样，都照旧等满。
      · 传文件的那一会儿里有下面哪一样，「开始」就不发，答的是确定没开（WHY 里的那几个代码，409）：
          打印机忙过，哪怕传完时又空了（有人在机器屏幕上开过，板上可能留着东西）。只看得到它报上来的：上游每 10 秒左右问一次，
          两次之间忙了一下又空了的看不出来；
          和它的连接断过，哪怕又连上了（断着的那一会儿它忙没忙过，没人看见）。地址改走又改回来的也算这一种；
          它的地址改了，或者它被删了（「开始」会发给另一台机器）；
          临发之前再问它一次，10 秒没答（上游等别的回话也是 10 秒）：不拿旧报告当数。
      · 「开始」发出去之后等它回话，最多 ANSWER_S 秒：
          答「好」：开了。答「不」：确定没开，照上游的代码 start_rejected 报（上游自己报这个错时会先崩掉，页面上只剩一句 TypeError）。
          一直没答：看它这段时间里报上来的状态。写着正在办的就是我们这个文件的，算开了，和答「好」一样记进「打过」；只说在忙的
          不算，可能是有人在机器屏幕上开的，也可能只是收下了命令：报 start_unanswered，不知道开没开。
      · 发的时候把 AI 检测打开（AI）。
      · 料盒的预订（上游的 spools.reserve）改在占着的时候才记、才清：上游是还没轮到就先记、被拒了就清空，
        会把正在传的那一次的预订抹掉。被拒的那一次现在什么都不碰。
    占着时来的那一次说清楚是哪一种：上一次还在路上（start_on_its_way），还是刚发过、还要等几秒（start_just_sent）。都是 409。"""
    printer, shelf, refuse = upstream.Printer, upstream.Spools, upstream.PrinterError
    lines = {"print_file": ['self._send_and_wait("print", "start", data, timeout=10)', '"filename": name,', '"task_settings": {', '"ai_settings": {"status": 0}}}',
                            'code = (answer or {}).get("code") or ((answer or {}).get("data") or {}).get("code")', "if code not in (200, None):"],
             "_on_message": ["self.reports[typ] = d", "self.on_report()"],
             "_send_and_wait": ["def _send_and_wait(self, typ, action, data, timeout=10):", "self.send(typ, action, data)", ".wait(timeout)", 'raise PrinterError("no_reply",'],
             "connect": ["c = mqtt.Client(", "self._mqtt, self.info, self.access = c, info, access"],
             "send": [], "is_idle": [], "set_ip": ["with self._lock:", "self.ip = ", "old, self._mqtt = self._mqtt, None"]}
    gone = [name for name, want in lines.items() if not callable(getattr(printer, name, None)) or not all(line in inspect.getsource(getattr(printer, name)) for line in want)]
    gone += ["send() takes _lock itself"] if "send" not in gone and "_lock" in inspect.getsource(printer.send) else []  # 下面发「开始」时已经拿着它
    job = inspect.getsource(upstream.print_job)
    gone += [f"{what} x{n}" for what, n, want in (('"print", "start"', inspect.getsource(inspect.getmodule(printer)).count('"print", "start"'), 1),
                                                  ("printer.print_file,", job.count("printer.print_file,"), 1),
                                                  ("spools.reserve(shares, …) before it", job.partition("printer.print_file,")[0].count("spools.reserve(shares, "), 1),
                                                  ("spools.reserve({}) after it", job.partition("printer.print_file,")[2].count("spools.reserve({})"), 2),
                                                  ("return _printer_error(e)", job.count("return _printer_error(e)"), 1),
                                                  (".reserve(", inspect.getsource(upstream).count(".reserve("), 3)) if n != want]
    assert not gone, f"upstream changed how it starts a print: {gone}"
    whole, ask, say, book, answered_with = printer.print_file, printer._send_and_wait, printer.send, shelf.reserve, upstream._printer_error
    booking = contextvars.ContextVar("loft_booking", default=None)  # 这一个请求要记的预订；线程池会把它带进 print_file
    held, guard = {}, threading.Lock()  # 占着的 {这台打印机，和它的地址: 到几时为止}；还没办完的是无穷远

    def reserve(self, shares, job=None):
        if job is not None:  # 开打之前的那一次：先留着，轮到它了才记。清空的那两次不用做：print_file 里已经清过了
            booking.set((self, shares, job))

    def print_file(self, *args, **more):
        start = types.SimpleNamespace(ip=self.ip, line=line(self), sent=False, busy=False, file=None, ours=False, over=False)
        mine = [k for k in (self, start.ip) if k]
        with guard:
            for k in [k for k, until in held.items() if until <= time.monotonic()]:
                del held[k]
            until = max(held.get(k, 0) for k in mine)
            if until == math.inf:
                stop("start_on_its_way")
            if until:
                left = max(1, math.ceil(until - time.monotonic()))
                no = refuse("start_just_sent", WHY["start_just_sent"][0].replace("{s}", str(left)))
                no.params = {"s": left}
                raise no
            held.update(dict.fromkeys(mine, math.inf))
        keep, booked, report = 0, booking.get(), getattr(self.on_report, "loft_report", self.on_report)  # 上一次开打留下的 heard 可能还挂着：要它里面那个

        def heard():  # 上游每收到一份报告都叫它。不另包 _on_message：这个进程一起来就连上的那几台，用的是包之前的那一个
            start.busy = start.busy or not self.is_idle()
            if start.sent and self.ip == start.ip:
                if not self.is_idle() and start.file and doing(self) == start.file:
                    start.ours = True
                elif start.ours and self.is_idle() and ended(self) == start.file and not start.over:
                    start.over = True
                    with guard:  # 还在 print_file 里的（无穷远）不动，它自己出来时会看 over
                        for k in [k for k in mine if held.get(k, math.inf) != math.inf]:
                            del held[k]
            if report:
                report()
        heard.loft_report = report
        try:
            self.loft_start, self.on_report = start, heard
            if booked:
                book(*booked)
            try:
                answer = whole(self, *args, **more)
            except BaseException:
                keep = HOLD_S if start.sent else 0
                if booked:
                    book(booked[0], {})
                raise
            keep = HOLD_S
            return answer
        finally:
            with guard:  # 从有了结果的这一刻算起，不从进来的那一刻算：中间传文件可能就用了几分钟
                held.update(dict.fromkeys(mine, time.monotonic() + (0 if start.over else keep)))
            if not start.sent:  # 发出去了的接着听：要等的那 90 秒里，它可能打完了，也可能被停掉
                self.on_report = report

    def stop(code):
        raise refuse(code, WHY[code][0])

    def line(self):
        """这一刻和打印机的那条连接。断了再连上的不是同一条：上游重连会换一个 client；paho 自己重连，client 还是那个，socket 换了。"""
        wire = self._mqtt
        return wire, wire and wire.socket()

    def same(self):
        """还是这一次开头的那个地址、那条连接，不是就不发。先看地址：改地址也会把连接断掉。"""
        if self.ip != self.loft_start.ip:
            stop("moved_while_sending")
        if line(self) != self.loft_start.line:
            stop("busy_while_sending")

    def doing(self):
        """最近一份状态报告里，打印机正在办的是哪个文件：info 的 data.project.filename。它会带上目录（/useremain/a.gcode），只要最后一段。"""
        job = ((self.reports.get("info") or {}).get("data") or {}).get("project")
        name = job.get("filename") if isinstance(job, dict) else None
        return name.rpartition("/")[2] if isinstance(name, str) else None

    def ended(self):
        """最近一份状态报告里，打印机说刚到头的是哪个文件：info 的 data.last_project。没说、或者说的不是到头，就是 None。"""
        last = ((self.reports.get("info") or {}).get("data") or {}).get("last_project")
        name = last.get("filename") if isinstance(last, dict) and last.get("state") in OVER else None
        return name.rpartition("/")[2] if isinstance(name, str) else None

    def send_and_wait(self, typ, action, *args, **more):
        if (typ, action) != ("print", "start"):
            return ask(self, typ, action, *args, **more)
        start, before, until = self.loft_start, self.reports.get("info"), time.monotonic() + 10
        data = {**args[0], "task_settings": {**args[0]["task_settings"], "ai_settings": AI}}

        def answered():  # 不是问之前的那一份了。不比内容：空闲的打印机每次报的可能一字不差
            return self.reports.get("info") is not before
        same(self)
        self.send("info", "query")
        while not answered() and time.monotonic() < until:
            time.sleep(0.1)
        same(self)  # 换地址会把报告清空，所以先看这个
        if not answered():
            stop("silent_before_start")
        if start.busy or not self.is_idle():
            stop("busy_while_sending")
        # 发之前那份报告里就写着这个名字的（同一个文件停掉以后，空闲的打印机还会留着它），后面再看到这个名字说明不了什么
        start.file = data["filename"] if doing(self) != data["filename"] else None
        try:
            answer = ask(self, typ, action, data, timeout=ANSWER_S) or {}
        except refuse as e:
            if e.code != "no_reply":
                raise
            if not start.ours:
                stop("start_unanswered")
            return {}  # 上游当它答了「好」
        code = answer.get("code") or (answer.get("data") or {}).get("code")
        if code not in (200, None):  # 答的是「不」：这一次确定没开
            start.sent = False
            no = refuse("start_rejected", f"The printer rejected the start (code {code}).")
            no.params = {"code": str(code)}  # 上游那句 PrinterError(code, …, code=…) 自己会先抛 TypeError，所以不等它来报
            raise no
        return answer

    def send(self, typ, action, *args, **more):
        if (typ, action) != ("print", "start"):
            return say(self, typ, action, *args, **more)
        start = self.loft_start
        with self._lock:  # 上游换地址（set_ip）也要拿这把锁：拿到了再核，从核完到发出去，中间换不了
            same(self)
            start.sent = True  # 从这里起当它发出去了，出了什么错都一样
            try:
                return say(self, typ, action, *args, **more)
            except refuse as e:
                start.sent = e.code != "not_connected"  # 只有这一种确定没发：没连着打印机
                raise

    def printer_error(e, status=409):
        """上游把打印机的错一律答成 409。farm.py 见到 4xx 就当确定没开成，把「是谁开的」收回；不知道开没开的那一种要答 5xx，人名才留得住。"""
        return answered_with(e, 502 if e.code == "start_unanswered" else status)
    shelf.reserve, printer.print_file, printer._send_and_wait, printer.send, upstream._printer_error = reserve, print_file, send_and_wait, send, printer_error


def log_in_again(upstream, lost=LOST_S, every=5):
    """连接断着超过 lost 秒的，扔掉它：上游自己的循环见到没有连接，会重新登录一次（见文件头第 8 条）。
    正在开打的那一台不用躲开：连接断过，one_start 本来就不发「开始」。返回看一遍的那个函数，测试直接叫它。"""
    printer = upstream.Printer
    loop = inspect.getsource(printer.start)
    assert all(line in loop for line in ("if not self._mqtt:", "self.login(ip)", "self._wake.wait(")), "upstream changed how it logs in to a printer"
    hang_up, since = inspect.getmodule(printer)._disconnect, {}  # since：{断着的那条连接: 头一次看见它断着的时刻}

    def look():
        now, down = time.monotonic(), {}
        for p in list(upstream.PRINTERS.values()):
            wire = p._mqtt
            if wire is None or wire.is_connected():
                continue
            down[wire] = since.get(wire, now)
            if now - down[wire] < lost:
                continue
            with p._lock:
                mine = p._mqtt is wire  # 就在这会儿换了地址或自己重新登录了的，不碰
                if mine:
                    p._mqtt = None
            if mine:
                hang_up(wire)
                p._wake.set()
        since.clear()
        since.update(down)

    def watch():
        while True:
            time.sleep(every)
            try:
                look()
            except Exception as e:  # 看不成就下一轮再看，不能把线程弄没了
                print(f"log_in_again: {type(e).__name__}", flush=True)
    if every:
        threading.Thread(target=watch, daemon=True).start()
    return look


# 和 launcher.py 里的一字不差（两个容器，各读各的）
def short(name):
    """打印机的短名：切片页的发送口令、API 里的 slug 都是这个写法（Left Kobra S1 → left-kobra-s1）。"""
    return re.sub(r"\W+", "-", (name or "").lower()).strip("-")


def add_routes(upstream):
    from gcode_shape import cached
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route
    assert isinstance(getattr(upstream, "PRINTERS", None), dict), "upstream changed how it keeps its printers"

    async def shape(request):
        job = upstream._jobdir(request)
        if not job:
            return Response(status_code=404)
        body = await run_in_threadpool(cached, job / upstream._job(job)["file"], job)
        return Response(body, media_type="application/json", headers={"Content-Encoding": "gzip", "Cache-Control": "private, max-age=86400"})

    def noted(what):
        have = {job.name: json.loads((job / "job.json").read_text(encoding="utf-8")).get(what) for job in upstream.JOBS.iterdir() if sent(job)}
        return {k: v for k, v in have.items() if v}

    async def projects(request):
        """GET：哪个文件出自哪个切片项目。POST：「切片」页马上要送一个文件过来，它出自这个项目（收件口 handover.py 来取）。"""
        if request.method == "POST":
            project = (await request.json()).get("project")
            if not (isinstance(project, str) and re.fullmatch(r"[\w-]{1,80}", project)):
                return JSONResponse({"error": "bad project"}, 400)
            new = upstream.JOBS.parent / "next-project.tmp"
            new.write_text(project, encoding="utf-8")
            os.replace(new, new.with_suffix(".txt"))
            return JSONResponse({"ok": True})
        return JSONResponse(noted("project"))

    async def targets(_request):
        return JSONResponse(noted("target"))

    async def meant(_request):
        """哪个文件是给哪台切的，答的是那台在这一页上的编号：短名只在这里对，页面上不另写一套算法。对不上、对上不止一台的不列。"""
        have = [(short(p.name), pid) for pid, p in upstream.PRINTERS.items()]
        found = {job: [pid for name, pid in have if name == target] for job, target in noted("target").items()}
        return JSONResponse({job: pids[0] for job, pids in found.items() if len(pids) == 1})

    async def sender(request):
        """接下来送到的那个文件是谁的：PrintFloor 在转发 Send 之前来说一声（收件口 handover.py 来取）。
        那一次没送成，它再来 DELETE 把条子收回。"""
        if request.method == "DELETE":
            (upstream.JOBS.parent / "next-sender.txt").unlink(missing_ok=True)
            return JSONResponse({"ok": True})
        name = request.headers.get("x-loft-user") or ""
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", name):
            return JSONResponse({"error": "no sender"}, 400)
        new = upstream.JOBS.parent / "next-sender.tmp"
        new.write_text(name, encoding="utf-8")
        os.replace(new, new.with_suffix(".txt"))
        return JSONResponse({"ok": True})

    async def senders(_request):
        return JSONResponse(noted("sent_by"))

    upstream.app.router.routes[:0] = [Route("/api/jobs/{job}/shape", shape), Route("/api/projects", projects, methods=["GET", "POST"]),
                                        Route("/api/targets", targets), Route("/api/meant", meant), Route("/api/sender", sender, methods=["POST", "DELETE"]),
                                        Route("/api/senders", senders)]


class Door:
    """只认带着门钥匙的请求（见文件头第 5 条）。钥匙用过就拿掉，不往上游传。"""

    def __init__(self, app, key):
        assert len(key) >= 32, "LOFT_GATE_KEY is missing or too short"
        self.app, self.key = app, key.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":  # PrintFloor 不转这一类（上游 shell.py 直接关掉），所以没有一条是从认人那一层来的
            await receive()
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        given = [v for k, v in scope.get("headers", []) if k.lower() == PASS_HEADER]
        if len(given) == 1 and hmac.compare_digest(given[0], self.key):
            keep = [(k, v) for k, v in scope["headers"] if k.lower() != PASS_HEADER]
        elif scope["method"] in ("GET", "HEAD") and scope["path"] in OPEN:
            keep = [(k, v) for k, v in scope.get("headers", []) if k.lower() not in (PASS_HEADER, b"x-loft-user")]
        else:
            body = b'{"detail":"Only through the site."}'
            await send({"type": "http.response.start", "status": 403,
                        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
            return await send({"type": "http.response.body", "body": body})
        return await self.app({**scope, "headers": keep}, receive, send)


def gate_key():
    """门钥匙。compose.yaml 里由 keys 那一步生成，用 LOFT_GATE_KEY_FILE 指过来；也可以直接给 LOFT_GATE_KEY（和 launcher.py 里读的是同一把）。"""
    given, place = os.environ.get("LOFT_GATE_KEY", "").strip(), os.environ.get("LOFT_GATE_KEY_FILE", "")
    return given or (pathlib.Path(place).read_text(encoding="ascii").strip() if place else "")


def main():
    sys.path[:0] = ["/app", str(HERE)]
    import main as upstream
    import uvicorn
    from paho.mqtt.client import Client
    from starlette.middleware.gzip import GZipMiddleware
    from starlette.routing import Mount
    from starlette.staticfiles import StaticFiles

    target = pathlib.Path("/tmp/static")
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(upstream.STATIC, target)
    patch(target)
    upstream.STATIC = target
    mounts = [r for r in upstream.app.routes if isinstance(r, Mount) and r.name == "static"]
    assert len(mounts) == 1, "upstream changed how it serves /static"
    # 预览用的三维库有 1.5 MB：压缩后再发。只管页面文件，不碰摄像头与下载。
    mounts[0].app = GZipMiddleware(StaticFiles(directory=target), minimum_size=1000)
    assert callable(getattr(Client, "socket", None)), "paho changed: one_start tells a new connection from the old one by its socket"
    assert callable(getattr(Client, "is_connected", None)), "paho changed: log_in_again asks it whether the connection is up"
    keep_sent(upstream)
    one_start(upstream)
    no_ace(upstream)
    add_routes(upstream)
    log_in_again(upstream)
    uvicorn.run(Door(upstream.app, gate_key()), host="0.0.0.0", port=8080)


if __name__ == "__main__":
    main()
