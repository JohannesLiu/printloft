#!/usr/bin/env python3
"""「设备」「打印」两页的中文：词表 layer/loft-zh.js，和把它用上的 layer/loft-words.js。test_pages.py 引它，跟着那一份跑；单独跑也行。

  1. 不开浏览器（node，不到一秒）：词表自己写得对不对；上游的每一句、我们自己的服务端答的每一句，词表里有没有。
  2. 真的开浏览器：用上游的原文、做出来的数据，把两页各种状态逐个打开。看还剩哪些英文、有没有动到用户自己的东西、
     发出去的请求和英文界面里是不是一样、英文界面有没有变、有没有闪一下英文、字放不放得下。
  每一条都有改坏了会报错的例子，在最后的 CASES。

上游的原文由 fetch_upstream.py 取来（两个上游都是 MIT），和 compose.yaml 用的是同一个版本。换了上游的版本以后跑一遍，它会列出哪几句是新的：
补进 loft-zh.js；用不着翻译的写进 STAYS，带上理由。
"""
import ast
import base64
import concurrent.futures
import contextlib
import datetime
import functools
import html.parser
import http.server
import json
import os
import pathlib
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.parse

import fetch_upstream

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
WAIT_S = 300                                             # 起一个 node、一个浏览器最多等多久：只防真的卡死
OURS = ("layer/farm.py", "layer/launcher.py", "layer/print_page.py", "layer/pages.html", "layer/print-wide.css", "layer/print-wide.js", "layer/loft-share.js", "layer/loft-cam.js", "layer/loft-pages.css", "layer/loft-pages.js", "layer/loft-shape.js",
        "layer/loft-slicer.css", "layer/loft-words.js", "layer/loft-zh.js", "layer/loft.css", "layer/loft.js")      # 页面是拿这几个文件做出来的

# ---------------------------------------------------------------- 中文界面里照样是英文的，和为什么。词表里不写，写在这里
STAYS = {
    "要照抄的英文：地址的样子、切片页（英文）上按钮的名字": r"[a-z]+://[\w.:/-]*|LAN Mode Liveview|\.gcode|moonraker\.conf|trusted_clients|Send → Upload only|Apply for API Key|Open G-code|File(?= 菜单)|Authorization|Bearer|auto|de|en|-----BEGIN \.\.\.",
    "型号：和打印机上印的、上游给的一样": r"(?:Anycubic )?Kobra S1 0\.4 nozzle|Kobra S1 Print|X1(?: Carbon)?|A1(?: Mini)?|P1P|Centauri Carbon|U1|Klipper / Moonraker",
    "牌子、产品、协议的名字": r"Anycubic|Kobra(?: S1)?(?: Max)?|Rinkhals|Bambu(?: Lab)?|AMS(?: Lite)?|ACE(?: Pro)?|Elegoo|Canvas|Snapmaker|Klipper|Moonraker|Govee(?: Home)?|PrintFloor|PF PrintFloor|Slicer Next|Claude|ChatGPT|Cloudflare(?: Access)?"
                      r"|ntfy|Telegram|Discord|Pushover|Mercury One|Voron 2\.4|Raspberry Pi|GitHub|Windows|iOS|Danny Pomeroy|MCP|MQTT|MJPEG|JPEG|JSON|HTTP|HTTPS|LAN|USB|QR|Wi-Fi|WLAN|IP(?:v4)?|URL|API(?: key)?|CA|PEM|CSV|MIT|README|PF_PATHS|G-code|GCODE|STL|3MF|OBJ|STEP|SD|AI|App(?: ID)?|Docker|PyAV|Esc|Ctrl\+K|Ctrl|Sam",
    "耗材牌号、预设的名字：切片软件里就是这样写的，照着它才找得到": r"PLA(?: High Speed)?|PETG|ABS|ASA|TPU|(?:Anycubic|Generic) (?:PLA|PETG|ABS|ASA|TPU)(?: Silk| High Speed)?|0\.\d\dmm (?:Standard|High Quality)(?: @Anycubic Kobra S1 0\.4 nozzle)?|AHPL\w\w-\d+",
    "单位": r"kbit/s|fps|mm³?(?:/s)?|kg|°C|px|720p|MB|min(?=\))",
    "三种语言里都写成它自己的名字": r"Deutsch|English|Language",
    "给技术人员看的出错代号：翻了就对不上文档": r"TimeoutError|HTTP \d+|token|root|SSH",
}
KEPT = re.compile(r"(?<![A-Za-z])(?:" + "|".join(STAYS.values()) + r")(?![A-Za-z])")
WORD = re.compile(r"[A-Za-z]{2,}")
CHINESE, TABS = re.compile("[\u3400-\u9fff]"), re.compile("总览|切片|打印|控制|人员|设备")      # 几个页签的名字：跟着浏览器走，不跟这一页的语言


def english(text: str) -> str:
    """去掉该留的、用户自己的（做出来的数据里都以 Qz 开头）、颜色的编号，还剩的英文单词，和「3h 47m」这样写的时间；空的就是没有了。"""
    return " ".join(WORD.findall(KEPT.sub(" ", re.sub(r"Qz\w*(?:\.\w+)?|#[0-9A-Fa-f]{6}\b", " ", text))) + re.findall(r"(?<![\w.#-])\d[\d.]* ?[dhms](?!\w)", text))


# ---------------------------------------------------------------- 上游的原文
@functools.lru_cache(None)
def upstream() -> dict:
    pf, ks = fetch_upstream.where("pf"), fetch_upstream.where("ks")
    have = {f"pf/{f.name}": f.read_text(encoding="utf-8") for f in sorted((pf / "static").iterdir()) if f.suffix in (".html", ".js", ".css")}
    have |= {f"ks/{f.name}": f.read_text(encoding="utf-8") for f in sorted((ks / "static").iterdir()) if f.suffix in (".html", ".js", ".css", ".webmanifest")}
    return have | {"pf/server.json": json.dumps(server_says(pf), ensure_ascii=False)}


# ---------------------------------------------------------------- 从源码里把写给人看的句子找出来：⟦…⟧ 是里面的变量
def js_strings(src: str, i: int = 0, stop: str = "") -> tuple:
    """→ ([句子的各段：字，或者 (变量的原文, 里面又有的句子)], 停在哪)"""
    out, prev, depth = [], "", 0
    while i < len(src):
        c = src[i]
        if c.isspace():
            i += 1
        elif src.startswith("//", i):
            i = src.find("\n", i) if "\n" in src[i:] else len(src)
        elif src.startswith("/*", i):
            i = src.index("*/", i) + 2
        elif c in "'\"`":
            parts, buf, i = [], "", i + 1
            while src[i] != c:
                if src[i] == "\\":
                    m = re.compile(r"\\(?:u([0-9a-fA-F]{4})|(.))", re.S).match(src, i)
                    buf, i = buf + (chr(int(m[1], 16)) if m[1] else {"n": "\n"}.get(m[2], m[2])), m.end()
                elif c == "`" and src.startswith("${", i):
                    inner, end = js_strings(src, i + 2, "}")
                    parts, buf, i = [*parts, buf, (src[i + 2:end], inner)], "", end + 1
                else:
                    buf, i = buf + src[i], i + 1
            out.append([*parts, buf])
            i, prev = i + 1, '"'
        elif c == "/" and (prev == "" or prev in "(,=:[!&|?{};+-*%<>~^" or re.search(r"\b(?:return|typeof|case)\s*$", src[max(0, i - 12):i])):      # 正则，不是除号
            i, inside = i + 1, False
            while src[i] != "/" or inside:
                i, inside = i + (2 if src[i] == "\\" else 1), {"[": True, "]": False}.get(src[i], inside)
            i, prev = i + 1, '"'
        elif c == stop and not depth:
            return out, i
        else:
            depth += (c in "{(") - (c in "})")
            i, prev = i + 1, c
    return out, i


class Texts(html.parser.HTMLParser):
    """一段网页里写给人看的：元素之间的字，和 title、aria-label、placeholder、alt、data-title。"""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.buf, self.skip = [], "", 0

    def flush(self):
        self.out.append(self.buf)
        self.buf = ""

    def handle_starttag(self, tag, attrs):
        self.flush()
        self.out += [v for k, v in attrs if v and k in ("title", "aria-label", "placeholder", "alt", "data-title")]
        self.skip += tag in ("script", "style", "title")

    def handle_endtag(self, tag):
        self.flush()
        self.skip -= tag in ("script", "style", "title")

    def handle_data(self, data):
        self.buf += "" if self.skip else data


def in_html(text: str) -> list:
    p = Texts()
    p.feed(text)
    p.flush()
    return [t for s in p.out if WORD.search(re.sub("⟦.*?⟧", "", t := re.sub(r"\s+", " ", s).strip()))]


CODE = re.compile(r"""[\w./:#@=?&%,;*()\[\]+-]*                                  # 一个词，没有大写开头：编号、路径、类名、事件名
    |[a-z]+(?:[A-Z][a-z]*)+|use\ strict|Escape|Enter|Tab|Title|__\w+\$                         # driverName 这样的名字，按键的名字，接在编号后面的
    |/.*|\(m(?:in|ax)-width.*|:scope.*|--[\w-]+:.*|repeat\(.*|rgb\(.*|.*(?:!important|sans-serif|\dpx|deg)\b.*      # 地址、样式
    |[.#][\w-]+[ ,\[].*|(?:[a-z]+|\S+\ )?\[(?:hidden|href|role|open|name=|tabindex|type=|aria-|data-).*|[a-z]+\[(?:href|type=|data-).*|[a-z]+\ >\ .*|[a-z-]+=".*   # 选择器、写属性的一截
    |(?:[a-z-]+,?\ )+(?:big-thumb|in-overlay|pf-ask|renew|denser|primary|file|select|textarea)""", re.X | re.S)
SAID = re.compile(r"""(?<![\w-])(?:title|aria-label|placeholder|alt|data-title)=(["'])(.+?)\1""", re.S)      # 单独拼的一截属性：里面的字也是给人看的


def js_says(src: str) -> list:
    out = []

    def walk(strings):
        for parts in strings:
            safe = lambda e: re.sub(r"\s+", " ", e).translate(str.maketrans("<>\"&= ", "‹›”＆＝\xa0"))  # noqa: E731
            text = "".join(p if isinstance(p, str) else f"⟦{safe(p[0])}⟧" for p in parts)
            for p in parts:
                if not isinstance(p, str):
                    walk(p[1])
            bare = re.sub("⟦.*?⟧", " ", text).strip()
            if re.search(r"<[a-z/]", text):
                out.extend(in_html(text))
            elif SAID.search(text):
                out.extend(m[2] for m in SAID.finditer(text))
            elif WORD.search(bare) and not (re.fullmatch(CODE, bare) and not re.match(r"(?!Escape|Enter|Tab|Title)[A-Z][a-z]+(?:…|\.\.\.)?$", bare)):
                out.append(re.sub(r"\s+", " ", text).strip())
    walk(js_strings(src)[0])
    return out


def py_says(src: str) -> list:
    """服务端写给人看的：至少两个词的，或者大写开头的一个词。文件头、函数说明、写进日志的、SQL 都不算。"""
    tree, no = ast.parse(src), set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body and isinstance(n.body[0], ast.Expr):
            no.add(id(n.body[0].value))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) and n.func.value.id in ("log", "logger"):
            no |= {id(x) for x in ast.walk(n)}
        if isinstance(n, ast.JoinedStr):
            no |= {id(x) for x in n.values}
    out = []
    for n in ast.walk(tree):
        if id(n) in no:
            continue
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            text = n.value
        elif isinstance(n, ast.JoinedStr):
            text = "".join(v.value if isinstance(v, ast.Constant) else f"⟦{ast.unparse(v.value)}⟧" for v in n.values)
        else:
            continue
        bare = re.sub("⟦.*?⟧", "", text)
        if (re.search(r"[A-Za-z]{2,} [A-Za-z(\"']", bare) or re.match(r"[A-Z][a-z]+\.?$", bare)) and not re.search(r"SELECT|INSERT|UPDATE |CREATE|DELETE|PRAGMA|ALTER|WHERE|^\s*<|ORDER BY|BEGIN|NOT NULL|IS NULL| = \?|IN \(|'self'|'none'|frame-src", text):
            out.append(text)
    return out


def server_says(app: pathlib.Path) -> dict:
    return {str(f.relative_to(app)): said for f in sorted(app.rglob("*.py")) if (said := sorted(set(py_says(f.read_text(encoding="utf-8")))))}


# ---------------------------------------------------------------- 1. 不开浏览器的
NODE = r"""
const vm = require("vm"), input = JSON.parse(require("fs").readFileSync(0, "utf8"));
const page = (name) => {                                 // 一个空页面里的 loft-words.js；el 是「在某个地方」的替身
  const g = { navigator: { language: "zh-CN" }, localStorage: { getItem: () => null }, console, MutationObserver: class { observe() {} takeRecords() { return []; } disconnect() {} },
    document: { documentElement: { lang: "en", matches: () => false }, currentScript: { dataset: { for: name } }, addEventListener() {}, readyState: "complete", querySelectorAll: () => [] } };
  g.window = g;
  vm.createContext(g);
  vm.runInContext(input.zh, g); vm.runInContext(input.words, g);
  g.loftWords.wrap(() => {}, () => ["Qzx"]);
  return g;
};
const floor = page("floor"), W = floor.loftWords, out = {};
const places = [null, ...input.places.map((p) => ({ closest: (s) => (s === p ? {} : null) }))];
const words = /[A-Za-z]{2,}/, left = (s) => words.test(s.replace(/Qzx|⟦|⟧/g, " ").replace(/\{\w+\}/g, " left out ").replace(new RegExp(input.kept, "g"), " "));
const FILL = ["Qzx", "7", "1h 05m", "Idle", "nozzle", "s", ""];
out.said = input.sentences.map((t) => {                  // 变量换成几样常见的填法，有一种整句认得就算；认不全的留着看
  const parts = t.split(/⟦.*?⟧/s), n = parts.length - 1, total = Math.min(FILL.length ** n, 2401);
  let some = null;
  for (let c = 0; c < total; c++) {
    let x = parts[0], k = c;
    for (let i = 1; i <= n; i++) { x += FILL[k % FILL.length] + parts[i]; k = Math.floor(k / FILL.length); }
    for (const el of places) { const r = W.read(x, el); if (r !== null && !left(r)) return [true, r]; some ??= r; }
  }
  return [false, some];
});
out.again = input.values.map((v) => { const r = W.read(v); return r === null || r === v ? null : r; });
const dict = vm.runInContext(input.i18n.replace(/^export /gm, "").replace(/^import .*$/gm, "") + "\n;DICT", vm.createContext({ document: { documentElement: {}, querySelectorAll: () => [] }, localStorage: { getItem: () => null }, navigator: { language: "en" }, window: {} }));
const P = page("print").loftWords, given = new Proxy({}, { get: (_, k) => (k === "n" ? undefined : `⟦${String(k)}⟧`), has: () => true });
out.print = Object.entries({ ...dict.en, ...input.why }).map(([key, raw]) => {
  const en = typeof raw === "function" ? raw(new Proxy({}, { get: (_, k) => `⟦${String(k)}⟧` })) : raw.replace(/\{(\w+)\}/g, "⟦$1⟧");
  const zh = P.table(key, raw, Object.fromEntries((en.match(/⟦\w+⟧/g) || []).map((x) => [x.slice(1, -1), x])), typeof raw === "function" ? "⟦n⟧" : undefined);
  return [key, en, zh];
});
const busy = () => { const u = process.cpuUsage(); return (u.user + u.system) / 1000; };      // 算的是它自己用掉的，机器忙不忙都一样
out.slow = [["Zork (LAN Mode) · zork.", 6], ["Nothing is printing, zork.", 500]].map(([s, n]) => { const from = busy(); W.read(Array(n).fill(s).join(" "), places[1]); return [n, s, Math.round(busy() - from)]; });
process.stdout.write(JSON.stringify(out) + "\n", () => process.exit());
"""
DROPS = {"No reply to {what} within {seconds} s.": {"what"}}      # 中文里故意不说的：打印机协议里那条命令的内部名字（print/start）
LINE = re.compile(r'    ("(?:[^"\\]|\\.)+"): ("(?:[^"\\]|\\.)*"),(?: *//.*)?$')
SLOT = re.compile(r"\{(\w+)(?::(\w))?\}")

# 上游里有、我们的页面上用不着的：不翻，也不许默默放过。前一半是文件，后一半是理由
OTHERS = {"cloud/bambu.py drivers/bambu/ drivers/sdcp/ discovery/sdcp_scan.py transports/ftps.py transports/websocket.py": "拓竹、智能派的打印机答的话：这里没有这两种",
          "demo.py cli.py mcp.py __main__.py": "演示模式、命令行、给 AI 接的口子：不在这两页上",
          "updates.py": "装在 Windows 上的 PrintFloor 自己更新：这里是容器"}
UNSEEN = {
    "发到手机、邮箱里的，不在页面上": ["Not reachable for ⟦OFFLINE_GRACE_S // 60⟧ minutes while it was printing.", "Notifications for ⟦p['name']⟧ work.", "was cancelled", "⟦printer⟧: Print ended"],
    "写进日志的摄像头叫法": ["Anycubic camera", "Bambu X1 camera", "Bambu camera", "Centauri camera", "U1 camera (extended firmware)", "U1 camera (stock firmware)", "demo camera", "external camera", "external MJPEG stream", "external snapshots"],
    "和打印机、浏览器说话用的，不是给人看的": ["Ack", "Cmd", "Data", "Enable", "Allow", "From", "Id", "Topic", "PRIVATE KEY", "SET_HEATER_TEMPERATURE HEATER=⟦name.split(' ', 1)[-1]⟧ TARGET=⟦t⟧", "temperature_sensor cavity",
                                           "Auxiliaries/Model Pictures/", "Target", 'Bearer realm="pf-printfloor"', 'name="apple-mobile-web-app-title" content="PF PrintFloor"', "loc=⟦encodeURIComponent(loc)⟧&", "⟦base⟧.jpg?after=⟦seq⟧&wait=0"],
    "「切片」页自己的原话，loft.js 拿来认出那一句、换成别的": ["You can start the print right from your printer's screen."],
    "答给 AI 应用的": ["Parse error", "The AI connector is off. Turn it on in Settings.", "missing or wrong token", "too many wrong tokens, try again in a minute"],
    "程序写错了才有的": ["duplicate driver_key ⟦cls.driver_key⟧", "⟦cls.__name__⟧ has no driver_key", "cannot update ⟦sorted(bad)⟧"],
    "接在 Updated 后面，整句是「Updated {t:d} ago」": ["⟦m⟧m ago", "⟦Math.round(m / 60)⟧h ago"],
    "整句在词表里，源码里单独写的是其中一个词": ["Preview", "Hide", "Click"],
    "位置的名字：存着的数据，用户自己会改": ["Home"],
    "只在英文界面里用的": ["Overview", "Slicer"],
    "只有「人员」页自己会问，问法是写死的": ["since must be a time like 2026-12-26T00:00:00Z.", "limit must be a number."],
}


def table(source: str) -> tuple:
    """词表一行一条，照着读。→ ({哪一份: {英文: 中文}}, 写错的)"""
    parts, part, errs = {"both": {}, "print": {}, "floor": {}}, None, []
    for no, line in enumerate(source.splitlines(), 1):
        if m := re.fullmatch(r"  (both|print|floor): \{", line):
            part = m[1]
        elif m := LINE.fullmatch(line):
            key, zh = json.loads(m[1]), json.loads(m[2])
            if part is None or key in parts[part]:
                errs.append(f"第 {no} 行：{key!r} 写了两遍，后一遍把前一遍盖掉了" if part else f"第 {no} 行：不在 both、print、floor 哪一份里")
            else:
                parts[part][key] = zh
        elif line.strip() and not re.fullmatch(r"\s*//.*|window\.loftZh = \{|\};|  \},", line):
            errs.append(f"第 {no} 行：不是「\"英文\": \"中文\",」这个样子：{line.strip()[:80]}")
    return parts, errs


def table_errors(parts: dict) -> list:
    errs = []
    for part, rows in parts.items():
        for key, zh in rows.items():
            en, _, where = key.partition(" ⟨")
            slots, mine = SLOT.findall(en), [n for n, _ in SLOT.findall(zh)]
            if bad := [f"{{{n}:{k}}}" for n, k in slots if k and (k not in "nwadtul" or part == "print")] + [f"{{{n}:{k}}}" for n, k in SLOT.findall(zh) if k]:
                errs.append(f"{key!r}：占位的写法不认得 {bad}")
            if {n for n, _ in slots} - DROPS.get(en, set()) != set(mine):
                errs.append(f"{key!r}：英文里的占位和中文里的不一样：{zh!r}")
            if [n for n, _ in slots if n.isdigit()] != [n for n in mine if n.isdigit()]:
                errs.append(f"{key!r}：{{0}} {{1}} 是句子里的按钮、链接，中文里先后不能换：{zh!r}")
            if not zh.strip() or (left := english(SLOT.sub(" ", zh))):
                errs.append(f"{key!r}：中文是空的，或者里面还有英文：{zh!r}" + (f"（{left}）" if zh.strip() else ""))
            if where and not where.endswith("⟩"):
                errs.append(f"{key!r}：⟨…⟩ 没写完")
            if part != "both" and parts["both"].get(key) == zh:
                errs.append(f"{key!r}：both 里已经有一模一样的一条")
            if wrong := re.findall(r"耗丝|线材|丝材|喷头|热端|料卷|作业|仪表盘|控制面板|服务器端|后端|前端|接口|请求(?!头)|超时|异常|参数|字段|无效|非法", zh):
                errs.append(f"{key!r}：用词和站里别处不一样，或者是开发者的话：{wrong}")
    return errs


@functools.lru_cache(2)
def book_errors(ours: tuple) -> tuple:
    """词表写得对不对，和它盖没盖住上游的每一句、我们自己的服务端答的每一句。"""
    ours, up = dict(ours), upstream()
    parts, errs = table(ours["layer/loft-zh.js"])
    errs = [f"layer/loft-zh.js：{e}" for e in errs + table_errors(parts)]
    if errs:
        return tuple(errs)
    errs += [f"layer/loft-zh.js 的 {part} 里，{k!r} 的意思不能走样：应该是 {v!r}，现在是 {parts[part].get(k)!r}。真要换说法，check_words.py 的 MEANS 一起改" for part, rows in MEANS.items() for k, v in rows.items() if parts[part].get(k) != v]
    if new := [(part, k, v) for part, rows in parts.items() for k, v in rows.items() if k not in MEANS[part] and RISKY.search(said := k.partition(" ⟨")[0]) and len(said.split()) <= 6]:
        errs.append(f"layer/loft-zh.js 里这几句说的是停、删、清空、加热、断电一类的事，译反了会让人按错：看清楚译得对，再写进 check_words.py 的 MEANS：{new}")
    if odd := set(re.findall(r"""(["'])(.+?)\1""", re.search(r"const DATA = \[(.*?)\n  \]\.filter", ours["layer/loft-words.js"], re.S)[1])) ^ {("'" if '"' in s else '"', s) for s in sum(OWN.values(), [])}:
        errs.append(f"layer/loft-words.js 里写着用户自己东西的地方（DATA），和 check_words.py 的 OWN 对不上：{sorted(s for _, s in odd)}。每一处都要写明走哪条路看得出它管用")
    heard = [(f"上游的 {n[3:]}", s) for n in sorted(up) if n.startswith("pf/") and n.endswith((".js", ".html")) for s in (js_says(up[n]) if n.endswith(".js") else in_html(up[n]))]
    heard += [(f"上游服务端的 {n}", re.sub(r"\s+", " ", s)) for n, said in json.loads(up["pf/server.json"]).items() if not n.startswith(tuple(" ".join(OTHERS).split())) for s in said]
    heard += [(n, re.sub(r"\{([a-z]\w*)\}", r"⟦\1⟧", s)) for n in ("layer/loft.js", "layer/loft-cam.js") for s in js_says(ours[n])] + [(n, s) for n in ("layer/launcher.py", "layer/farm.py") for s in py_says(ours[n]) if s.endswith(".") and not CHINESE.search(s)]
    PLANTED = "Please feed the hamster first"                # 每次都塞一句谁也没见过的：找得出它，下面的「一句不少」才算数
    heard.append(("塞进去的", PLANTED))
    heard = [(n, s) for n, s in dict.fromkeys(heard) if english(re.sub("⟦.*?⟧", " ", s))]
    rows = {**parts["both"], **parts["floor"]}
    i18n = up["ks/i18n.js"]
    for n in ast.parse(ours["layer/print_page.py"]).body:      # 启动时要改掉的那几句，照改完的查：人看到的是改完的
        for e in n.value.elts if isinstance(n, ast.Assign) and n.targets[0].id == "EDITS" else ():
            if isinstance(e, ast.Tuple) and all(isinstance(x, ast.Constant) for x in e.elts) and e.elts[0].value == "i18n.js":
                i18n = i18n.replace(e.elts[1].value, e.elts[2].value)
    said = node({"zh": ours["layer/loft-zh.js"], "words": ours["layer/loft-words.js"], "sentences": [s for _, s in heard], "places": sorted({k.partition(" ⟨")[2][:-1] for k in rows if " ⟨" in k}),
                 "values": sorted({SLOT.sub("7", v) for v in rows.values()}), "i18n": i18n, "kept": KEPT.pattern,
                 "why": {f"err.{k}": v[0] for n in ast.parse(ours["layer/print_page.py"]).body if isinstance(n, ast.Assign) and n.targets[0].id == "WHY" for k, v in ast.literal_eval(n.value).items()}})
    if isinstance(said, str):
        return (*errs, said)
    spoken = "\n".join(SLOT.sub("\0", k.partition(" ⟨")[0]) for k in rows)
    new = []
    for (where, s), (ok, some) in zip(heard, said["said"]):
        pieces = [p.strip() for p in re.split("⟦.*?⟧", s) if english(p)]
        if not ok and not (("⟦" in s or " " in s) and all(re.search(rf"(?<!\w)(?=\w){re.escape(p)}(?!\w)|(?!\w){re.escape(p)}(?!\w)", spoken) for p in pieces)):      # 夹着按钮、链接的句子在源码里是一截一截的：每一截都在词表的哪一句里就算
            new.append((where, s, some))
    if (("塞进去的", PLANTED, None)) not in new:
        errs.append("塞进去的一句新英文没有被找出来：下面这些「都有」不能信")
    if extra := [x for x in new if x[0] != "塞进去的" and x[1] not in sum(UNSEEN.values(), [])]:
        errs.append(f"有 {len(extra)} 句词表里没有，中文界面里会显示英文。补进 layer/loft-zh.js；用不着翻的写进 check_words.py 的 STAYS、OTHERS 或 UNSEEN，带上理由：\n" + "\n".join(f"      {w}：{s!r}" + (f"（只认出一部分：{some!r}）" if some else "") for w, s, some in extra))
    if again := [r for r in said["again"] if r]:
        errs.append(f"layer/loft-words.js：已经是中文的又被换了一遍：{again[:5]}")
    if slow := [x for x in said["slow"] if x[2] > 1000]:
        errs.append(f"layer/loft-words.js：好几句连在一起的字认得太慢，认的时候整页不动：{slow}（[几句, 哪一句, 用了几毫秒]）")
    mine = {k.partition(" ⟨")[0] for part in ("both", "print") for k in parts[part]}      # print-wide.js 的字是一字不差地去词表里取的
    if new := sorted({s for s in js_says(ours["layer/print-wide.js"]) if english(re.sub(r"⟦.*?⟧|\{\w+\}", " ", s)) and not re.search(r"\bloft-|^label\[|^strong|^Slicer$", s)} - mine):
        errs.append(f"layer/print-wide.js 里有 {len(new)} 句词表里没有（要在 both 或 print 里，一字不差）：{new}")
    for key, en, zh in said["print"]:
        if zh is None and not english(re.sub("⟦.*?⟧", " ", en)):
            continue
        if zh is None or english(re.sub("⟦.*?⟧", " ", zh)) or set(re.findall("⟦(.*?)⟧", en)) - DROPS.get(re.sub("⟦(.*?)⟧", r"{\1}", en), set()) != set(re.findall("⟦(.*?)⟧", zh)):
            errs.append(f"「打印」页的 {key}：词表里没有、只换了一半，或者少了里面的数：{en!r} → {zh!r}")
    return tuple(errs)


def node(given: dict):
    try:
        r = subprocess.run(["node", "-e", NODE], input=json.dumps(given), capture_output=True, text=True, timeout=WAIT_S)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"node 没跑完：{e!r}"
    return json.loads(r.stdout) if r.returncode == 0 and r.stdout else f"词表、loft-words.js 跑不起来：{r.stderr.strip()[-400:]}"


# ---------------------------------------------------------------- 2. 真的开浏览器
# 每个框一页，按 STEPS 一步步点，每点一下就把页面上所有的字记下来，最后连同弹出来的确认框、发出去的请求一起交回来。
# 页面里的 fetch、EventSource、localStorage、时钟都是替身：没有一个字节到真的服务器、打印机去。
PRELUDE = r"""
(() => {
  const C = window.CASE, Real = Date, started = performance.now(), base = Real.parse("2026-12-26T09:46:00Z");      // 此刻写死：柏林 12-26 10:46
  const real = window.fetch.bind(window), sleep = (ms) => new Promise((r) => setTimeout(r, ms)), store = new Map(Object.entries(C.store || {}));
  const out = { said: [], sent: [], errs: [], texts: new Map(), vals: new Map(), cut: new Set(), flash: [], frames: 0, again: [], lost: [], wide: 0 };
  window.Date = class extends Real { constructor(...a) { super(...(a.length ? a : [base + performance.now() - started])); } static now() { return Math.round(base + performance.now() - started); } };
  Object.defineProperty(window, "localStorage", { value: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => void store.set(k, String(v)), removeItem: (k) => void store.delete(k) } });
  addEventListener("error", (e) => (e.target?.matches?.("script, link") ? out.lost.push(new URL(e.target.src || e.target.href).pathname) : e.message && out.errs.push(`${e.message} ${e.filename?.split("/").pop()}:${e.lineno}`)), true);
  addEventListener("unhandledrejection", (e) => out.errs.push(`没人接的错：${e.reason?.message || e.reason}`));
  let api = { ...C.api };
  window.use = (more) => { api = { ...api, ...more }; };
  const find = (how, path) => {
    for (const key of [`${how} ${path}`, `${how} ${path.split("?")[0]}`, ...(how === "GET" ? [path, path.split("?")[0]] : [])]) if (key in api) return api[key];
    const hit = Object.keys(api).findLast((k) => { const [, verb, p] = /^(?:(\S+) )?(.*)$/.exec(k); return k.includes("*") && (verb ? verb === how || verb === "*" && how !== "GET" : how === "GET") && new RegExp(`^${p.replace(/[.?]/g, "\\$&").replace(/\*/g, ".*")}$`).test(path); });
    return hit ? api[hit] : how === "GET" ? { __status: 404, body: { detail: "Not Found" } } : { __status: 403, body: { detail: "Read only." } };
  };
  window.fetch = async (url, o = {}) => {
    const u = new URL(url?.url || url, location.href), how = (o.method || "GET").toUpperCase(), path = u.pathname + u.search;
    if (how !== "GET") out.sent.push([how, path, o.body instanceof FormData ? [...o.body].map(([k, v]) => [k, v.name ?? v]) : o.body ?? null]);
    const a = find(how, path);
    await sleep(a?.__after ?? 4);
    if (o.signal?.aborted) throw new DOMException("aborted", "AbortError");
    if (a?.__down) throw new TypeError("Failed to fetch");
    if (a?.__picture) { const c = Object.assign(document.createElement("canvas"), { width: 64, height: 36 }), jpeg = atob(c.toDataURL("image/jpeg").split(",")[1]);
      return new Response(new Blob([Uint8Array.from(jpeg, (x) => x.charCodeAt(0))]), { headers: { "X-Frame-Age": a.__picture, "X-Frame-Seq": "7" } }); }
    const odd = a && typeof a === "object" && ("__status" in a || "body" in a);
    const text = JSON.stringify(odd ? a.body ?? null : a), r = new Response(text, { status: odd ? a.__status || 200 : 200, headers: { "content-type": "application/json" } });
    return Object.assign(r, { text: async () => text, json: async () => JSON.parse(text) });      // 浏览器自己读 Response 走的是真的时间，机器忙的时候赶不上快进的钟
  };
  Object.defineProperty(navigator, "locks", { value: undefined });       // 几个窗口合着取（loft-share.js）的那一套不在这里核：这里同时开着好多页，各有各的假数据，不能互相听见
  window.EventSource = class { constructor() { window.stream = this; setTimeout(() => { const all = find("GET", "/api/printers"); if (!Array.isArray(all)) { this.onerror?.(); return; } this.onopen?.(); this.tell({ type: "printers", printers: all, layout: find("GET", "/api/layout") }); }, 8); } tell(m) { this.onmessage?.({ data: JSON.stringify(m) }); } close() {} };
  window.tell = (m) => window.stream.tell(m);
  for (const kind of ["alert", "confirm", "prompt"]) window[kind] = (text) => { out.said.push(`${kind}: ${text}`); return kind === "prompt" ? (window.yes ? "20" : null) : window.yes ?? false; };
  window.open = (url) => { out.sent.push(["OPEN", String(url), null]); return null; };
  window.click = (sel, n = 0) => { const e = [...document.querySelectorAll(sel)].at(n); if (!e) throw new Error(`没有 ${sel}`); e.click(); };
  window.fill = (sel, v, n = 0) => { const e = [...document.querySelectorAll(sel)].at(n); if (!e) throw new Error(`没有 ${sel}`); if (e.type === "checkbox") e.checked = v; else e.value = v; for (const t of ["input", "change"]) e.dispatchEvent(new Event(t, { bubbles: true })); };
  // 时钟是快进的，解一张图、读一个文件走的却是真的时间：机器忙的时候，几十秒快进完了，图还没解出来。所以每一步都去问服务器一句，它过一小会儿才答，答之前时钟停着
  const breath = () => real("/breath").then((r) => r.text()).catch(() => {});
  if (!C.live) {                                         // 对话框的 close 事件、requestAnimationFrame 都是画一帧才来一次：快进的时候改成照快进的钟来
    const box = HTMLDialogElement.prototype, close = box.close, told = new Map();
    box.close = function (...a) { if (this.open) { told.set(this, (told.get(this) || 0) + 1); setTimeout(() => this.dispatchEvent(new Event("close"))); } return close.apply(this, a); };
    addEventListener("close", (e) => { const n = told.get(e.target); if (e.isTrusted && n) { told.set(e.target, n - 1); e.stopImmediatePropagation(); } }, true);      // 浏览器自己发的那一次晚到，不要了
    window.requestAnimationFrame = (f) => setTimeout(() => f(performance.now()), 16);
    window.cancelAnimationFrame = clearTimeout;
  }
  window.until = async (sel) => { for (let i = 0; i < 200 && !document.querySelector(sel); i++) { await breath(); await sleep(50); } if (!document.querySelector(sel)) throw new Error(`等不到 ${sel}`); };      // 上游自己去取、取到才画的：机器忙的时候会晚
  window.shut = async () => { for (const d of document.querySelectorAll("dialog[open]")) d.close(); await sleep(20); };
  window.unfold = (sel) => { for (const d of document.querySelectorAll(`${sel} details`)) d.open = true; };
  window.sleep = sleep;

  const note = (k, where) => out.texts.set(`${k}\n${where}`, [k, where]);      // 字和它在哪儿一起记：同一句话在三个地方，就是三条
  const pen = CanvasRenderingContext2D.prototype, draw = pen.fillText;
  pen.fillText = function (text, ...rest) { const t = String(text).trim().replace(/\s+/g, " "); if (t) { note(`@画面｜${t}`, "canvas"); window.drawn = (window.drawn || 0) + 1; } return draw.call(this, text, ...rest); };
  window.picture = async () => { window.drawn = 0; for (let i = 0; i < 100 && !window.drawn; i++) { await breath(); await sleep(250); } if (!window.drawn) throw new Error("摄像头的画面没有出来"); for (let i = 0; i < 5; i++) { await breath(); await sleep(500); } };
  const NO = /^(script|style|svg|title|head|noscript)$/, ATTRS = ["title", "aria-label", "placeholder", "alt", "data-title"];
  const path = (e) => { const p = []; for (let i = 0; e && i < 3; i++, e = e.parentElement) p.unshift(e.localName + (e.id ? `#${e.id}` : "") + (typeof e.className === "string" && e.className ? "." + e.className.trim().split(/\s+/).slice(0, 2).join(".") : "")); return p.join(" > "); };
  const Walker = document.createTreeWalker.bind(document);
  let count = 0, walked = 0, whole = 0;                  // 照真的时间走的那一趟（C.live）：改了几处网页、扫了多少个元素、有没有从头扫整页
  document.createTreeWalker = (top, what, f) => { if (top === document || top === document.documentElement || top === document.body) whole++; return Walker(top, what, f && { acceptNode: (e) => { walked++; return f.acceptNode(e); } }); };
  if (C.live) {
    new MutationObserver((r) => { count += r.length; }).observe(document, { subtree: true, childList: true, characterData: true, attributes: true });
    const look = () => {                                 // 每一帧画出来之前看一眼：眼睛看得见的字里有没有还没换的
      out.frames++;
      every((e, a, v) => { if (!a && e.checkVisibility({ visibilityProperty: true })) { const t = v.trim().replace(/\s+/g, " "); if (!out.flash.some((x) => x[0] === t)) out.flash.push([t, path(e), out.frames]); } });
      requestAnimationFrame(look);
    };
    requestAnimationFrame(look);
  }
  window.again = async (n, change) => {                  // 服务器把同样的东西又送来 n 遍：每一遍改了几处、扫了几个元素、花了几毫秒
    const got = [];
    for (let i = 0; i < n; i++) {
      count = walked = whole = 0;
      const at = performance.now();
      change(i);
      await null;
      const ms = performance.now() - at;
      await new Promise((r) => requestAnimationFrame(() => setTimeout(r)));
      got.push([count, walked, whole, Math.round(ms * 100) / 100]);
    }
    out.again.push(got);
  };
  const every = (see) => { const w = Walker(document.documentElement, 1, { acceptNode: (e) => (NO.test(e.localName) ? 2 : 1) });
    for (let e = w.currentNode; e; e = w.nextNode()) { for (const a of ATTRS) { const v = e.getAttribute(a); if (v?.trim()) see(e, a, v); } for (const n of e.childNodes) if (n.nodeType === 3 && n.data.trim()) see(e, "", n.data); } };
  const measure = () => {                                // 一样东西放不下：字被裁掉、伸出按钮、整页变宽
    out.wide = Math.max(out.wide, document.documentElement.scrollWidth - innerWidth);
    for (const e of (document.querySelector("dialog[open]") || document.body).querySelectorAll("*")) {
      const s = getComputedStyle(e), r = e.getBoundingClientRect();
      if (r.width <= 1 || r.height <= 1 || s.visibility === "hidden" || e.closest("svg, .sr-only") || ![...e.childNodes].some((n) => n.nodeType === 3 && n.data.trim())) continue;
      if (e.clientWidth && e.scrollWidth > e.clientWidth + 1 && !/visible|auto|scroll/.test(s.overflowX)) out.cut.add(`${path(e)}｜${e.textContent.trim().slice(0, 40)}`);
      const box = e.closest("button, .btn, .pill, .badge, .chip, .ring"); if (!box) continue;
      const range = document.createRange(); range.selectNodeContents(e); const a = range.getBoundingClientRect(), b = box.getBoundingClientRect();
      if (a.right > b.right + 1 || a.left < b.left - 1 || a.bottom > b.bottom + 2) out.cut.add(`${path(e)}｜伸出去了：${e.textContent.trim().slice(0, 40)}`);
    }
  };
  const vals = () => { for (const e of document.querySelectorAll("option, button[value], input:not([type=file]), select, textarea")) out.vals.set(`${path(e)}＝${e.value}＝${e.checked ?? ""}`, 1); };
  window.snap = () => { vals(); every((e, a, v) => note(`${a ? "@" + a : ""}｜${v.trim().replace(/\s+/g, " ")}`, path(e))); if (C.measure) measure(); };
  window.out = out;
  addEventListener("load", async () => {
    (0, eval)(C.help.replace(/^const /gm, "var "));
    await sleep(700); snap();
    for (const step of C.do) {
      const [js, ms] = Array.isArray(step) ? step : [step, 160];
      try { await Promise.race([(0, eval)(`(async () => { ${js} })()`), sleep(40000).then(() => { throw new Error("等了 40 秒还没走完"); })]); } catch (e) { out.errs.push(`${js.slice(0, 90)} → ${e.message}`); }
      await sleep(ms); await breath(); snap();
    }
    const got = { ...out, texts: [...out.texts.values()], vals: [...out.vals.keys()], cut: [...out.cut] };
    if (C.live) real("/told", { method: "POST", body: JSON.stringify(got) }); else parent.postMessage({ n: C.n, got }, "*");
  });
})();
"""
TOGETHER = 6                                             # 一个浏览器里同时开着的框：一个框是一整页，占二十几 MB。走完一个、关掉，再开下一个
OUTER = """<!doctype html><pre></pre><script>const all = {}, wait = %s, N = wait.length, next = () => { if (wait.length) document.body.insertAdjacentHTML("beforeend", wait.shift()); return document.body.offsetWidth; };      // 量一下：框里的程序一跑起来就问窗口多宽，那时大小要已经定了
addEventListener("message", (e) => { if (!e.data.got) return; all[e.data.n] = e.data.got; for (const f of document.querySelectorAll("iframe")) if (f.contentWindow === e.source) setTimeout(() => { f.remove(); window.gc?.(); next(); });
if (Object.keys(all).length === N) document.querySelector("pre").textContent = btoa(unescape(encodeURIComponent(JSON.stringify(all)))); }); addEventListener("DOMContentLoaded", () => { for (let i = 0; i < %d; i++) next(); });</script>"""
THREE_JS = """const any = new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => 1 : k === "then" ? undefined : k === "domElement" ? document.createElement("canvas") : any), set: () => true, apply: () => any, construct: () => any });
"""


def build(files: dict) -> dict:
    """拿启动时真的会跑的那几段（launcher.py 的 add_page_files、print_page.py 的 patch）改上游的原文，改出来的两页就是真的站上的样子。→ {地址: 字节}"""
    up = upstream()
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        tmp = pathlib.Path(tmp)
        for folder in ("pf", "ks", "loft", "out"):
            (tmp / folder / "fonts").mkdir(parents=True)
        for font in ("inter", "inter-tight"):            # 只问在不在；字体文件不放进来，浏览器退回系统的
            (tmp / f"pf/fonts/{font}-latin-wght-normal.woff2").write_bytes(b"")
        for name, text in up.items():
            if name.startswith(("pf/", "ks/")):
                (tmp / name).write_text(text, encoding="utf-8")
        for name in OURS:
            (tmp / "loft" / name.partition("/")[2]).write_text(files[name], encoding="utf-8")
        made = types.SimpleNamespace(_page=lambda status, title, text: (status, [(b"content-type", b"text/html"), (b"content-length", b"0")], f'<!doctype html><meta charset=utf-8><title>{title}</title><body style="padding:40px"><h2>{title}</h2><p>{text}</p>'.encode()))      # 照抄上游 shell.py 的 _page
        fake = {"HERE": tmp / "loft", "tempfile": types.SimpleNamespace(gettempdir=lambda: str(tmp / "out")), "web": types.SimpleNamespace(STATIC=tmp / "pf", RevalidatedStatic=None), "GZipMiddleware": None, "JSONResponse": None, "HTMLResponse": None, "ROUTES": {}, "shell": made}
        ns = dict(fake)
        for part in ast.parse(files["layer/launcher.py"]).body:
            called = {getattr(part, "name", ""), *(getattr(t, "id", "") for t in getattr(part, "targets", []))}
            if isinstance(part, ast.Import) or called & {"names", "missing", "add_page_files", "add_down_page"} or any(x.isupper() for x in called):
                with contextlib.suppress(Exception):     # 别的常量用得着整个上游的程序，这里没有；真少了要紧的，下面两句会报
                    exec(compile(ast.Module([part], []), "launcher.py", "exec"), ns)
        ns.update(fake)
        ns["add_page_files"]()
        ns["add_down_page"]()
        status, heads, down = made._page(502, "打印 isn't answering", "PrintFloor couldn't reach 打印 at its address. Check that it's running, then reload.")
        assert dict(heads)[b"content-length"] == str(len(down)).encode(), "没在运行的那一页：改长了，头里的长度没跟着改"
        pk = {"__name__": "print_page", "__file__": str(tmp / "loft/print_page.py")}
        exec(compile(files["layer/print_page.py"], "print_page.py", "exec"), pk)
        pk["patch"](tmp / "ks")
        site = {f"/static/{f.name}": f.read_bytes() for f in (tmp / "out/static").iterdir() if f.is_file()} | {f"/print/static/{f.name}": f.read_bytes() for f in (tmp / "ks").iterdir() if f.is_file()}
        site |= {"/floor": site["/static/index.html"], "/print": site["/print/static/index.html"], "/down": down}
    three = "".join(f"export const {n} = any;\n" for n in sorted(set(re.findall(r"THREE\.(\w+)", up["ks/app.js"])) | {"STLLoader", "ThreeMFLoader", "OrbitControls", "unzipSync", "strFromU8"}))
    return site | {"/print/static/vendor/": (THREE_JS + three).encode()}


KIND = {"js": "text/javascript", "css": "text/css", "html": "text/html; charset=utf-8"}


class Site(http.server.ThreadingHTTPServer):
    """只在 127.0.0.1 上、只答浏览器要的那几个文件。slow：把网页分几截慢慢给，三维库晚到。"""
    daemon_threads, slow, request_queue_size = True, False, 256      # 二十几个框一起来要文件

    def handle_error(self, *_):
        pass


class Answer(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        site, path = self.server.site, urllib.parse.urlsplit(self.path).path
        if path == "/breath":                            # 网页里的 breath()：过一小会儿再答
            time.sleep(.01)
        body = b"." if path == "/breath" else site.get(path) or (site["/print/static/vendor/"] if path.startswith("/print/static/vendor/") and "mpegts" not in path else b"" if "mpegts" in path else None)
        self.send_response(200 if body is not None else 404)
        self.send_header("content-type", KIND.get("html" if path.startswith("/c/") or "." not in path else path.rsplit(".", 1)[-1], "application/octet-stream"))
        self.send_header("cache-control", "no-store")
        self.send_header("content-length", str(len(body or b"")))
        self.end_headers()
        if self.server.slow and "/vendor/" in path:
            time.sleep(.6)
        cuts = [0, *(m.end() for m in re.finditer(rb"</(?:header|section|dialog)>\n", body or b"")), len(body or b"")] if self.server.slow and path.startswith("/c/") else [0, len(body or b"")]
        for a, b in zip(cuts, cuts[1:]):
            self.wfile.write(body[a:b])
            if len(cuts) > 2:
                self.wfile.flush()
                time.sleep(.04)

    def do_POST(self):
        self.server.told.put(json.loads(self.rfile.read(int(self.headers["content-length"]))))
        self.send_response(204)
        self.send_header("content-length", "0")
        self.end_headers()

    def log_message(self, *_):
        pass


@contextlib.contextmanager
def serving(site: dict, slow: bool = False):
    srv = Site(("127.0.0.1", 0), Answer)
    srv.site, srv.slow, srv.told = dict(site), slow, queue.Queue()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


def flags(chrome: str, tmp: str, lang: str, touch: bool = False) -> tuple:
    """和 test_pages.py 里开浏览器的写法一样：临时的东西写明放 /tmp，不放内存盘；时区写死。→ (命令, 环境)"""
    hands = ",".join(f"{who}PointerType{s}={2 if touch else 4},{who}HoverType{s}={1 if touch else 2}" for who, s in (("primary", ""), ("available", "s")))
    return ([chrome, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage", "--no-first-run", "--mute-audio", f"--user-data-dir={tmp}/profile", "--window-size=3440,1440", f"--blink-settings={hands}"],
            {**os.environ, "TZ": "Europe/Berlin", "LANGUAGE": lang.replace("-", "_")})      # LANGUAGE：网页里的语言、日期的写法都跟着它


def framed(site: dict, case: dict) -> bytes:
    head = f"<script>window.CASE = {json.dumps(case, ensure_ascii=False)};</script><script>{PRELUDE}</script>".replace("</script>", "\0").replace("</", "<\\/").replace("\0", "</script>")
    return re.sub("<head>|<meta charset=utf-8>", lambda m: m[0] + head, site["/" + case["page"]].decode(), count=1).encode()


def surely(run):
    """这台机器的网络地址一变（别的容器起停也算），浏览器会把正在取的文件全丢掉（ERR_NETWORK_CHANGED）。站上明明有的文件没取到，不是页面的错：重走，最多三遍。"""
    @functools.wraps(run)
    def runs(site, *a):
        for _ in range(3):
            got = run(site, *a)
            if not any(path in site for g in (got if isinstance(got, list) else [got]) if isinstance(g, dict) for path in g["lost"]):
                break
        return got
    return runs


@surely
def visit(site: dict, chrome: str, cases: list) -> list:
    """开一个浏览器，把这几个框一起走完。同一批的语言、手指还是鼠标要一样。框藏着：照样排版、照样量得出大小，只是不画 —— 二十几个框一起画，机器忙的时候几分钟也走不完。→ 每个框交回来的；没走完就是一句话"""
    with serving(site) as srv, tempfile.TemporaryDirectory(dir="/tmp", ignore_cleanup_errors=True) as tmp:
        for n, case in enumerate(cases):
            srv.site[f"/c/{n}"] = framed(site, {**case, "n": n})
        frames = [f'<iframe src="/c/{n}{c.get("at", "#floor" if c["page"] == "floor" else "")}" style="position:absolute;inset:0;visibility:hidden;border:0;width:{c["w"]}px;height:{c["h"]}px"></iframe>' for n, c in enumerate(cases)]
        srv.site["/c/outer"] = (OUTER % (json.dumps(frames).replace("</", "<\\/"), TOGETHER)).encode()
        cmd, env = flags(chrome, tmp, cases[0]["lang"], cases[0]["w"] < 900)
        try:
            r = subprocess.run([*cmd, "--js-flags=--expose-gc", f"--virtual-time-budget={240000 * (1 + len(cases) // TOGETHER)}", "--dump-dom", f"http://127.0.0.1:{srv.server_address[1]}/c/outer"], capture_output=True, text=True, timeout=WAIT_S, env=env)
        except subprocess.TimeoutExpired:
            return [f"浏览器 {WAIT_S} 秒还没走完，像是卡死了，这一次没有结论：再跑一遍，还这样就看那台机器"] * len(cases)
    got = re.search(r"<pre>([\w+/=]+)</pre>", r.stdout)
    got = json.loads(base64.b64decode(got[1]).decode().replace(f":{srv.server_address[1]}", "")) if got else {}      # 端口每次不一样
    return [got.get(str(n), f"浏览器没走完「{c['name']}」：rc={r.returncode} {r.stderr[-300:]}") for n, c in enumerate(cases)]


@surely
def live(site: dict, chrome: str, one: dict):
    """照真的时间开一页（不快进）：网页分几截慢慢给，三维库晚到。→ 交回来的，或者一句话"""
    with serving(site, slow=True) as srv, tempfile.TemporaryDirectory(dir="/tmp", ignore_cleanup_errors=True) as tmp:
        srv.site["/c/0"] = framed(site, {**one, "n": 0, "live": True})
        cmd, env = flags(chrome, tmp, one["lang"])
        with subprocess.Popen([*cmd, "--remote-debugging-port=0", f"http://127.0.0.1:{srv.server_address[1]}/c/0#{one['page'] if one['page'] == 'floor' else ''}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, start_new_session=True) as run:
            try:
                return srv.told.get(timeout=WAIT_S)
            except queue.Empty:
                return f"浏览器 {WAIT_S} 秒还没走完，像是卡死了，这一次没有结论：再跑一遍，还这样就看那台机器"
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(run.pid, signal.SIGKILL)


# 做出来的数据。用户自己写的东西（名字、文件、人、标签、位置）一律以 Qz 开头：页面上除了它们、STAYS 里的，不该再有英文
def when(hours: float) -> str:
    return (datetime.datetime(2026, 12, 26, 9, 46, tzinfo=datetime.timezone.utc) + datetime.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


JOBS = {"printing": (52, 5400), "paused": (40, 7200), "preparing": (0, None), "finished": (100, 0), "failed": (31, None), "cancelled": (12, None)}
FIELDS = [{"key": "host", "label": "IP address", "kind": "text", "required": True, "default": None, "help": "Turn on LAN Mode on the printer first: Settings > Network > LAN Mode, then restart it"}]
TRAY = {"source": "ams", "active": False, "sub_type": None, "brand": None, "extra_colors": [], "remaining_pct": None, "rfid": None}


def printer(n: int, state: str = "idle", conn: str = "online", more: dict = None, **status) -> dict:  # noqa: RUF013
    pct, left = JOBS.get(state, (None, None))
    job = {"name": f"Qzjob{n}" if state in JOBS else None, "file_name": f"Qzjob{n}.gcode" if state in JOBS else None, "progress_pct": pct, "elapsed_s": 6100 if pct else None, "remaining_s": left, "eta": when(left / 3600) if left else None, "layer": 12 if pct else None,
           "total_layers": 125 if pct else None, "plate": 1 if n == 1 else None, "plate_count": 2 if n == 1 else None, "thumbnail_url": f"/static/{n}.svg" if n == 1 else None, "thumbnail_source": "printer" if n == 1 else None, "sub_state": None, "task_id": None, "transferring": False, "transfer_pct": None}
    ace = [{"id": "ace0", "kind": "ACE", "humidity_pct": 38, "humidity_level": None, "temperature": 23.0, "slots": [{**TRAY, "index": i, "present": i < 3, "active": i == 1, "material": ("PLA", "PETG", None, None)[i], "color_hex": ("#EFF0F1", "#212721", None, None)[i]} for i in range(4)]},
           {"id": "ext", "kind": "Ext", "humidity_pct": None, "humidity_level": None, "temperature": None, "slots": [{**TRAY, "index": 0, "source": "external", "present": True, "material": "PLA", "color_hex": "#EFF0F1", "remaining_pct": 40}]}]
    st = {"printer_id": f"p{n}", "connection": conn, "connection_detail": None, "state": state, "job": job, "temps": [{"key": "nozzle", "label": "Nozzle", "current": 218.0, "target": 220.0}, {"key": "bed", "label": "Bed", "current": 60.0, "target": 60.0}, {"key": "chamber", "label": "Chamber", "current": 31.0, "target": None}],
          "fans": [{"key": "part", "label": "Part", "percent": 60}, {"key": "aux", "label": "Aux", "percent": 0}], "filament": ace if n in (1, 2) else [], "errors": [], "reason": None, "firmware": "2.7.2.7", "device_name": "Anycubic Kobra S1", "lifetime_print_s": None, "lifetime_jobs": None, "updated_at": when(0),
          "link": None, "screen_url": None, "dev_mode": None, "last_seen_at": when(-3 if conn == "offline" else 0), "booted_at": when(-22) if n == 3 else None, "report_seq": None, "unhomed": None, "busy_with": None, "update_available": None, **status}
    return {"id": f"p{n}", "name": f"Qzprinter{n}", "driver": "anycubic.kobra_s1", "host": f"192.0.2.{n}", "serial": None, "settings": {}, "sort_order": n, "created_at": when(-99), "secrets_set": {}, "maker": "Anycubic", "model": "Kobra S1 (LAN Mode)", "family": "anycubic", "fields": FIELDS,
            "tags": ["Qztag1"] if n < 3 else [], "follow_name": False, "reported_name": "Anycubic Kobra S1", "location": "l1" if n < 5 else "l2", "camera": {"kind": "builtin", "url": "", "url_kind": "auto"}, "status": st, "power": None,
            "control": {"supported": True, "blocked": None, "panel": True, "panel_blocked": None}, "autocycle": None, "plate": {"job": f"Qzjob{n}", "result": state, "since": 1798268400} if state in ("finished", "failed") else None, "by": None, **(more or {})}


def plug(on, **more) -> dict:
    return {"name": "Qzplug1", "device": "g1", "on": on, "online": True, "from_printer": False, "checked_at": when(-1), "on_wait_s": 0, **more}


def cycle(phase, **more) -> dict:
    return {"power": plug(True), "autocycle": {"enabled": True, "time": "06:00", "idle_min": 30, "phase": phase, "at": when(.2), "until": when(20), "last_cycle": when(-30), "why": None, "note": None, **more}}


PRINTERS = [printer(1, "printing", more=cycle("waiting", why="printing")), printer(2, "paused", errors=[{"code": "10105", "message": None}], more={"power": plug(None, online=False)}), printer(3, "finished", more=cycle("countdown")), printer(4, "failed", reason="Stopped by the printer: 10105", more=cycle("paused")),
            printer(5, "cancelled", more=cycle("failed", note="plug did not turn back on")), printer(6, more=cycle("scheduled")), printer(7, "preparing", update_available="2.7.3.0"), printer(8, "unknown", "offline", connection_detail="192.0.2.8:9883 timed out"), printer(9, "unknown", "connecting"),
            printer(10, "unknown", "auth_error"), printer(11, "unknown", "busy"), printer(12, "unknown", "error", connection_detail="can't reach the printer; check that it is switched on and that its address is right"), printer(13, busy_with="Calibrating: bed leveling", more=cycle("cycling")), printer(14, "error", errors=[{"code": "10105", "message": None}])]
ODD = printer(15, "failed", reason="Stopped by the printer: 10105", screen_url="/screen", more={"maker": "", "model": "Qzmodel1", "location": None})      # 没有厂家、位置、进度、层数：写着它的地方就只剩名字
ODD["status"]["job"].update(progress_pct=None, layer=None)
NOWHERE = {"dashboard": {"name": "Qzboard1", "banner": True, "tz": None}, "locations": {"items": [], "default": None}}
MADE = [{"driver": "anycubic.kobra_s1", "model": "Kobra S1 (LAN Mode)", "family": "anycubic", "available": True, "fields": FIELDS}, {"driver": "anycubic.rinkhals", "model": "Kobra with Rinkhals", "family": "klipper", "available": True, "fields": FIELDS}]
KLIPPER = [{"driver": "klipper.generic", "model": "Klipper / Moonraker", "family": "klipper", "available": True, "fields": [*FIELDS, {"key": "port", "label": "Moonraker port", "kind": "int", "required": False, "default": 7125, "help": None}, {"key": "api_key", "label": "Moonraker API key", "kind": "secret", "required": False, "default": None, "help": None}]}]
CATALOG = [{"maker": "Anycubic", "models": MADE}, {"maker": "Bambu Lab", "models": [{"driver": "bambu.a1", "model": "A1", "family": "bambu", "available": True, "fields": [*FIELDS, {"key": "access_code", "label": "LAN access code", "kind": "secret", "required": True, "default": None, "help": None}]}]}, {"maker": "Klipper (generic)", "models": KLIPPER}]
RAN = lambda n, how, **more: {"id": n, "usage_key": f"printer:p{n}", "printer_id": f"p{n}", "printer_name": f"Qzprinter{n}", "job": f"Qzjob{n}", "file_name": f"Qzjob{n}.gcode", "started_at": when(-9 * n), "ended_at": when(-7 * n), "result": how, "print_seconds": 7200.0, "filament": ["PLA #E67E22"], "source": "dashboard", **more}  # noqa: E731
PAST = [RAN(1, "running"), RAN(2, "finished", source="printer"), RAN(3, "failed"), RAN(4, "cancelled"), RAN(5, "unknown", job=None)]
USED = {"audit": {"basis": "finished", "last_reset_at": when(-400), "flagged": True, "printer_seconds": 360000, "printer_jobs": 40, "dashboard_seconds": 180000, "dashboard_jobs": 12, "checked_at": when(-1)}, "key": "printer:p1", "baseline_seconds": 3600.0, "baseline_jobs": 1, "baseline_source": "manual",
        "tracking_since": when(-400), "first_job_at": when(-399), "tracked_seconds": 90000.0, "tracked_jobs": 12, "finished": 9, "failed": 2, "success_rate": 82, "avg_job_seconds": 1500, "avg_jobs": 11, "total_seconds": 93600.0, "total_jobs": 13, "edits": [], "recent": PAST, "linkable": [{"key": "k1", "last_name": "Qzold1", "total_seconds": 7200, "jobs": 3}]}
CALM = {**USED, "audit": {**USED["audit"], "flagged": False, "basis": "all", "last_reset_at": None}, "baseline_source": None, "success_rate": None, "avg_job_seconds": None, "recent": [], "linkable": []}
RIGHTS = {"events": ["finished", "paused", "failed", "offline", "started"], "titles": {"started": "Started", "finished": "Finished", "paused": "Paused", "failed": "Failed", "offline": "Offline mid-print"}, "defaults": {"finished": True, "paused": True, "failed": True, "offline": True, "started": False}, "link": "https://example.com",
          "people": [{"id": "n1", "name": "Qzperson1", "urls": [{"id": "u1", "label": "ntfy"}], "all": {"started": True}, "printers": {"p1": {"paused": False}}}, {"id": "n2", "name": "Qzperson2", "urls": [], "all": {}, "printers": {}}], "recent": [{"ok": True, "at": when(-2), "title": "Qzprinter1: Finished", "error": None}, {"ok": False, "at": when(-3), "title": "Qzprinter2: Print ended", "error": "timed out"}]}
PLUGS = {"linked": True, "error": None, "usage": {"sent_today": 7, "remaining": 9990, "daily_limit": 10000, "polling": False, "limited_until": None}, "suggestions": {"p8": "g3"}, "plugs": [{"sku": "H5083", "device": d, "name": f"Qzplug{d[1]}", "on": on, "online": live, "printer_id": pid} for d, on, live, pid in (("g1", True, True, "p1"), ("g2", False, True, None), ("g3", None, False, None))]}
PANEL = {"family": "anycubic", "state": "printing", "dev_mode": None, "light": "on", "speeds": {"1": "Silent", "2": "Standard", "3": "Sport"}, "speed": 2, "upload_types": [".gcode"], "heaters": [{"key": "nozzle", "label": "Nozzle", "target": 220}, {"key": "bed", "label": "Bed", "target": 60}], "fans": [{"key": "part", "label": "Part", "percent": 60}, {"key": "aux", "label": "Aux", "percent": 0}],
         "slots": [{"label": "1", "ams_id": 0, "tray_id": 0, "material": "PLA", "color": "#EFF0F1"}, {"label": "2", "ams_id": 0, "tray_id": 1, "material": None, "color": None}, {"label": "Ext", "ams_id": 255, "tray_id": 254, "material": None, "color": None}], "materials": ["PLA", "PETG", "ABS"], "files": True, "blocked": None}
FILES = [{"name": "Qzfile1.gcode", "folder": "", "path": "/gc/Qzfile1.gcode"}, {"name": "Qzfile2.gcode", "folder": "Qzfolder1", "path": "/gc/Qzfolder1/Qzfile2.gcode"}]
PLATES = {"path": "/gc/Qzfile1.gcode", "plates": [{"plate": 1, "filaments": [{"id": 1, "type": "PLA", "color": "#ffffff"}, {"id": 2, "type": "PETG", "color": "#000000"}]}, {"plate": 2, "filaments": []}], "default": {"1": {"1": 0}}}
LAN_OFF = "LAN Mode is off on the printer: turn it on (Settings > Network > LAN Mode), then restart the printer. While LAN Mode is on, the Anycubic app and cloud can't reach it."
FOUND = {"started": True, "done": True, "checked": 254, "total": 254, "cancelled": False, "error": None, "found": [{"driver": "anycubic.kobra_s1", "name": "Qzfound1", "model": "Kobra S1 (LAN Mode)", "host": "192.0.2.50", "serial": None, "firmware": "2.7.2.7", "note": None, "lan_mode": True, "added_id": None},
                                                                                                                {"driver": "anycubic.kobra_s1", "name": None, "model": "Kobra S1 (LAN Mode)", "host": "192.0.2.51", "serial": None, "firmware": None, "note": LAN_OFF, "lan_mode": False, "added_id": "p1"}]}
no = lambda text, status=400: {"__status": status, "body": {"detail": text}}  # noqa: E731
FLOOR = {"/api/printers": PRINTERS, "/api/layout": {"dashboard": {"name": "Qzboard1", "banner": True, "tz": None}, "locations": {"items": [{"id": "l1", "name": "Qzplace1"}, {"id": "l2", "name": "Qzplace2"}], "default": "l1"}}, "/api/tags": [{"name": "Qztag1", "printers": ["p1", "p2"]}, {"name": "Qztag2", "printers": []}],
         "/api/shell/apps": [{"key": k, "name": n} for k, n in (("overview", "总览"), ("floor", "PrintFloor"), ("slicer", "切片"), ("print", "打印"), ("control", "控制"), ("people", "人员"))], "/api/catalog": CATALOG, "/api/history?*": PAST, "/api/printers/*/usage": USED, "/api/printers/p2/usage": CALM,
         "/api/history/summary": {"fleet": {"total_seconds": 936000, "total_jobs": 1230, "success_rate": 91}, "printers": [{"printer_id": p["id"], "name": p["name"], "total_seconds": 93600, "total_jobs": 13, "success_rate": 82 if i else None, "audit_flagged": i == 1} for i, p in enumerate(PRINTERS[:3])]},
         "/api/bambu-account": {"linked": False, "email": None, "state": None, "pending_step": None}, "/api/govee*": PLUGS, "/api/notify": RIGHTS, "/api/connector": {"enabled": False, "hint": None, "created_at": None, "last_used_at": None},
         "/api/update": {"enabled": False, "current": "0.31.0", "available": False, "version": None, "notes_url": None, "parts": [], "installed": {}, "checked_at": None, "error": "", "installing": False}, "/api/about": {"name": "PF PrintFloor", "version": "0.31.0", "repo": "https://example.com/pf", "license": "MIT", "copyright": "© 2026 Danny Pomeroy"},
         "/api/printers/*/power": {"power": None, "log": [{"at": when(-5), "action": "on", "ok": True, "note": None}, {"at": when(-6), "action": "off", "ok": False, "note": "timed out"}]}, "/api/printers/*/panel": PANEL, "/api/printers/*/files": FILES, "/api/printers/*/files/plates*": PLATES, "/api/printers/*/camera": {"running": False, "error": "no reply to the camera request"},
         "/api/printers/*/camera.jpg*": no("camera did not send a picture yet", 503), "POST /api/printers/*/control": {"message": "Sent. The printer confirmed."}, "POST /api/printers/*/panel": {"message": "Done."}, "POST /api/printers/*/start": {"message": "Sent. Watch the printer: it should start in a moment."}, "POST /api/printers/*/plate": {}, "PATCH /api/printers/*": {}, "DELETE /api/printers/*": {},
         "PUT /api/printers/*": {}, "* /api/printers/*/usage*": USED, "POST /api/printers": {}, "PUT /api/dashboard": {"name": "Qzboard1", "banner": True}, "PUT /api/locations": {"items": [{"id": "l1", "name": "Qzplace1"}], "default": "l1"}, "PUT /api/tags": {"name": "Qztag3", "printers": []}, "POST /api/tags/retag": {}, "* /api/notify/*": RIGHTS}
BY = {p["id"]: i for i, p in enumerate(PRINTERS)}
MAKER = 'openAdd(); await sleep(300); fill("#addMaker", %s); await sleep(30);'
PNL = 'await shut(); panel.id = "p1"; panel.info = panel.files = panel.pick = null; panel.notes = {}; panel.drafts = {}; panel.saved = {}; document.querySelector("#panelDlg").showModal(); pnlLoad();'

# 「打印」页的
KS_TEMP = {"curr_hotbed_temp": 44, "curr_nozzle_temp": 180, "target_hotbed_temp": 60, "target_nozzle_temp": 220}
KS_SLOT = lambda i, **more: {"index": i, "sku": "AHPLBW-107", "type": "PLA", "color": [239, 240, 241], "edit_status": 0, "status": 5, "color_group": [[239, 240, 241, 255]], "icon_type": 0, "consumables_percent": 100, "unit": 0, **more}  # noqa: E731
KS_ACE = [{"id": 0, "status": 1, "temp": 45, "humidity": 20, "loaded_slot": 1, "drying_status": {"status": 1, "target_temp": 45, "duration": 360, "remain_time": 125}, "drying_plan": {"temp": 45, "materials": ["PLA"]}, "slots": [KS_SLOT(i) for i in range(4)]},
          {"id": 1, "status": 1, "temp": 25, "humidity": 40, "loaded_slot": -1, "drying_status": {"status": 0}, "drying_plan": {"temp": 45, "materials": []}, "slots": []}]


def kobra(state: str = "free", more: dict = None, **info) -> dict:  # noqa: RUF013
    busy = {"state": state, "progress": 53, "remain_time": 83, "curr_layer": 12, "total_layers": 125, "filename": "Qzfile1.gcode"} if state in ("printing", "paused", "preheating", "downloading") else None
    return {"configured": True, "id": "k1", "name": "Qzkobra1", "light": {"on": True, "brightness": 100}, "connected": True, "error": None, "age_s": .5, "bed_clear": False, "print": {}, "temperature": {**KS_TEMP, "curr_chamber_temp": 31, "target_chamber_temp": 0},
            "info": {"printerName": "Anycubic Kobra S1", "urls": {}, "project": busy, "last_project": None, "model": "Anycubic Kobra S1", "ip": "192.0.2.41", "version": "2.7.2.7", "state": state, "temp": KS_TEMP, "print_speed_mode": 2, "fan_speed_pct": 60, "aux_fan_speed_pct": 30, "box_fan_level": 0,
                     "features": dict.fromkeys(("auto_leveling_support", "vibration_compensation_support", "flow_calibration_support", "drying_first_support", "camera_timelapse_support"), True), **info},
            "ace": {"multi_color_box": KS_ACE}, "ace_flat": {"slots": KS_ACE[0]["slots"], "units": KS_ACE}, **(more or {})}


def card(n: int, **more) -> dict:
    return {"id": f"k{n}", "name": f"Qzkobra{n}", "connected": True, "age_s": .5, "state": "free", "progress": None, "remaining_min": None, "file": "", "nozzle": [22, 0], "bed": [19, 0], "loaded": None, "slots": [], "units": [], **more}


SPOOL = lambda i, **more: {"slot": i, "unit": 0, "material": "PLA", "color": "#eff0f1", "sku": "AHPLBW-107", "occupied": True, "weight_g": 1000.0, "used_g": 27.8, "remaining_g": 972.2, "price_per_kg": None, "remaining_pct": 97, "since": "2026-12-26", **more}  # noqa: E731
BOOK = lambda i, **more: {"id": f"b{i}", "time": "2026-12-26 08:47", "file": f"Qzfile{i}.gcode", "grams": 27.8, "grams_per_slot": {}, "source": "app", "open": False, "ignored": None, "job": "20261226-000000-aaaaaa", "print_min": 98, "state": "finished", "materials": {}, "price_per_kg": {}, "printer": "Qzkobra1", "printer_id": "k1", "cost": None, **more}  # noqa: E731
MADE_JOB = lambda c, **more: {"job": f"20261226-000000-{c * 6}", "time": "2026-12-26 09:00", "model": f"Qzmodel{c}.stl", "quality": "0.20mm Standard @Anycubic Kobra S1 0.4 nozzle", "material": "Anycubic PLA", "scale": 100, "rotation": 0, "copies": 1, "values": {"print_time": "3h 47m 8s", "filament_g": "54.87", "layers": "125"},  # noqa: E731
                              "filaments": [{"index": 0, "type": "PLA", "color": "#F2754E", "grams": "54.87"}], "printed": ["2026-12-26 09:28"], "printed_on": ["Qzkobra1"], "scaled_down": None, "supports": "", "colors": None, "bookings": [], "kind": "job", **more}
SMALLER = {"from": 100, "to": 80, "size_mm": [300, 200, 100], "build_volume_mm": [250, 250, 250]}
JOBS_MADE = [MADE_JOB("a", bookings=[BOOK(1)]), MADE_JOB("b", scaled_down=SMALLER, colors=[{"slot": 0, "color": "#ffffff"}, {"slot": 1, "color": "#000000"}], filaments=[{"index": 0, "type": "PLA", "color": "#F2754E", "grams": "54.87"}, {"index": 1, "type": "PETG", "color": "#000000", "grams": "5"}], supports="tree", copies=3, rotation=90, scale=80),
             MADE_JOB("c", bookings=[BOOK(2, open=True)]), MADE_JOB("d", bookings=[BOOK(3, ignored=True)]), MADE_JOB("e", bookings=[BOOK(4, grams_per_slot={"0": 20, "1": 34.9}, cost=1.2, time="")]), MADE_JOB("f", printed=["2026-12-26 16:28", "2026-12-26 17:28"], time=""),
             {"kind": "print", "time": "2026-12-26 19:47", "model": "", "bookings": [BOOK(5)], "job_removed": True}, {"kind": "print", "time": "2026-12-26 19:47", "model": "Qzfile6.gcode", "bookings": [BOOK(6, printer="", source="external")]},
             *(MADE_JOB(c, model=f"20261226-010101-Qzpart{c}.gcode", printed=["2026-12-26 09:28"] if c == "2" else []) for c in "1234567890z")]      # 从「切片」页送来的
SHAPE = {"total": 125, "size": [30, 20, 25], "layers": [{"n": 1, "z": .2, "loops": [[0, [0, 0, 300, 0, 0, 200, -300, 0]]]}, {"n": 125, "z": 25, "loops": [[0, [0, 0, 300, 0, 0, 200, -300, 0]]]}]}
SET = {"printers": [{"id": "k1", "name": "Qzkobra1", "ip": "192.0.2.41"}, {"id": "k2", "name": "Qzkobra2", "ip": "192.0.2.42"}], "poll_printing_s": 10, "poll_idle_s": 10, "keep_jobs": 30, "default_quality": "0.20mm Standard", "default_material": "Anycubic PLA", "visible_qualities": ["0.20mm Standard"], "visible_materials": ["Anycubic PLA", "Anycubic PETG"],
       "language": "auto", "drying_temp_pla": 45, "drying_temp_petg": 55, "drying_temp_other": 45, "drying_hours": 6, "auto_dry_humidity": 0, "auto_dry_lock_h": 12, "price_per_kg": 0.0, "currency": "€"}
NOZZLE = "Anycubic Kobra S1 0.4 nozzle"
TOTAL = {"prints": 12, "grams": 400, "hours": 33.5, "cancelled": 2, "cost": 9.5, "materials": {"PLA": 300, "?": 100}}
PRINT = {"/print/api/options": {"nozzle": NOZZLE, "slicer": "2.0.0.7", "version": "2.3.0", "source": "https://example.com/ks", "quality": [{"id": f"{n} @{NOZZLE}.json", "name": n} for n in ("0.20mm High Quality", "0.20mm Standard")], "material": [{"id": f"{n} @{NOZZLE}.json", "name": n} for n in ("Anycubic PLA", "Anycubic PETG")], "has_printer": True, "printers": SET["printers"], "settings": SET},
         "/print/api/presets": {"Qzpreset1": {"quality": f"0.20mm Standard @{NOZZLE}.json", "material": f"Anycubic PLA @{NOZZLE}.json"}}, "/print/api/printers": [card(1, slots=KS_ACE[0]["slots"], units=[{"id": 0, "drying": True}]), card(2, connected=False)], "/print/api/printer/status*": kobra(), "/print/api/history": JOBS_MADE,
         "/print/api/stats": {"costs": True, "since": "2026-11-02", "total": TOTAL, "months": [{"month": "2026-12", **TOTAL}]}, "/print/api/settings": {"values": SET, "defaults": SET}, "/print/api/version": {"version": "2.3.0"}, "/print/api/projects": {f"20261226-000000-{'1' * 6}": "Qzproject1"}, "/print/api/meant": {f"20261226-000000-{'1' * 6}": "k2"}, "/api/printers": [printer(41, "finished"), printer(42, "failed")], "/print/api/senders": {"20261226-000000-aaaaaa": "Qzperson1"},
         "/print/api/spools*": {"configured": True, "slots": [SPOOL(0, remaining_g=20, remaining_pct=2, price_per_kg=20), SPOOL(1, occupied=False), SPOOL(2), SPOOL(3, material="")], "last_booking": BOOK(1), "bookings": [BOOK(7, open=True), BOOK(8, time="")], "open_count": 1, "current_job": None},
         "POST /print/api/printer/light/*": {}, "POST /print/api/printer/speed/*": {}, "POST /print/api/printer/command/*": {}, "POST /print/api/printer/bed-clear*": {}, "* /print/api/history/*": {}, "* /print/api/presets": {}, "* /print/api/spools*": {}}


def oops(code: str, status: int = 400, field: str = "", /, **params) -> dict:
    return {"__status": status, "body": {"error": {"code": code, "params": params, "message": f"Qzcode {code}", **({"field": field} if field else {})}}}


TOPICS = [("general", "常用", "General"), ("printers", "打印机", "Printers"), ("people", "提醒", "Alerts"), ("connections", "外部连接", "Connections")]      # 设置里的分类：照看得见的名字去找，要找得到、点得到
# 「设备」页摆得齐不齐：紧凑的卡片里，小按钮在名字下面排成一行，名字不截断；在打的那台，进度描着边（白的耗材和底色差不多，不描边就像没开始打）
NEAT = """window.neat = (view) => {
  const c = document.querySelector('.card[data-id="p1"]'), box = (e) => e.getBoundingClientRect(), css = (sel, k) => getComputedStyle(c.querySelector(sel))[k];
  if (view === "compact") {
    const h = c.querySelector(".card-name h3"), all = [...c.querySelectorAll(".icon-stack > *")].filter((e) => e.getClientRects().length);
    h.firstChild.data = "Qzprinter1 Qzprinter2 Qzprinter3";
    const last = box(h).bottom, off = [all.length > 1 && ![...document.querySelectorAll(".card.compact .icon-ph")].some((e) => e.getClientRects().length), new Set(all.map((e) => Math.round(box(e).top))).size === 1, h.scrollWidth <= h.clientWidth, all.every((e) => box(e).top >= last)];
    if (off.includes(false)) throw new Error("紧凑的卡片没摆齐（有几个按钮、没有空位，在一行，名字不截断，按钮在名字下面）：" + off);
  }
  if (!(view === "list" || view === "lanes" ? /inset/.test(css(".bar i", "boxShadow")) : /drop-shadow/.test(css(".ring .arc", "filter")))) throw new Error("在打的那台，进度没有描边");
};"""
# 每一页怎么点。一行一个框：从头走到尾，每一步之后都把字记下来。[要做的, 等多久]
STEPS = {
    "floor": {
        "几种排法": ['click("#filtersBtn")', 'for (const e of document.querySelectorAll("#filtersPop input")) e.click()', 'for (const e of document.querySelectorAll("#filtersPop input:checked")) e.click(); click("#filtersBtn")',
                 'click("#groupBtn")', *(f'setGroupPop(true); click("#groupPop button, #groupPop input", {i})' for i in range(5)), *(f'click("[data-view={v}]"); neat("{v}")' for v in ("compact", "list", "lanes", "full")), 'click("#sortSeg [data-sort]", 1)', 'setWall(true)', 'click("#fitBtn")', 'setWall(false)'],
        "详情": [*(f'await shut(); openDetails("p{n}")' for n in range(1, 15)), 'unfold("#detailsDlg"); click("#removeBtn, [data-remove]")', 'await shut(); openDetails("p1")', 'click("[data-usage=edit]")', 'fill("[data-usage-form] [name=jobs]", 5); click("[data-usage-form] [type=submit]")', 'unfold("#detailsDlg")', 'click("[data-usage=accept]")',
               'openWhy("p2")', 'await shut(); openWhy("p4")', 'await shut(); openThumb("p1")', 'await shut(); openCamera("p1")', '', ['await shut(); openCamera("p8")', 900], 'await shut(); use({ "/api/printers/*/camera.h264": { __status: 415, body: { detail: "Qzno" } }, "/api/printers/*/camera.jpg*": { __picture: ".4" } }); openCamera("p1"); await picture()', 'use({ "/api/printers/*/camera.jpg*": { __picture: "77" } }); await picture()'],
        "停、暂停、继续": ['openDetails("p1"); await sleep(60); click("#ctlSec [data-ctl=stop]")', 'click("#stopYes")', 'click("#ctlSec [data-ctl=pause]")', 'await shut(); openDetails("p2"); await sleep(60); click("#ctlSec [data-ctl=resume]")', 'use({ "POST /api/printers/*/control": { __status: 409, body: { detail: "Nothing is printing." } } }); click("#ctlSec [data-ctl=resume]")',
                     'await shut(); click("[data-loft-taken]")', 'use({ "POST /api/printers/*/plate": { __status: 400, body: { detail: "no such printer" } } }); click("[data-loft-taken]", 1)'],
        "电源": ['openPower("p1")', 'click("[data-power=off]")', 'use({ "POST /api/printers/p1/power": { needs_confirm: true, type: "Qzprinter1", reason: "It is printing. Cutting power ends the print and it can\'t be resumed." } }); click("[data-power=off]")', 'fill("[data-power-type]", "Qzprinter1"); use({ "POST /api/printers/p1/power": { unconfirmed: true } }); click("[data-power-agree]")', ['', 500],
               'fill("[data-cycle-form] [name=time]", "05:30"); click("[data-cycle-form] [type=submit]")', 'await shut(); openPower("p2")', 'use({ "POST /api/printers/p2/power": { wait_s: 12 } }); click("[data-power=on]")', 'await shut(); click("#plugsBtn")', 'fill("[data-assign-plug]", "p1", 1)', 'fill("[data-assign-plug]", "p5", 1); fill("[data-cycle-plug]", true, 1)', 'click("[data-assign-save]")',
               'click("[data-govee-unlink]")', 'use({ "/api/govee*": { linked: false, error: null, plugs: [] }, "PUT /api/govee": { __status: 400, body: { detail: "Govee rejected that API key. Check it and paste it again." } } }); await shut(); click("#plugsBtn")', 'fill("#goveeForm [name=key]", "x"); click("#goveeForm [type=submit]")'],
        "打印记录": ['openHistory("")', 'fill("[data-hist=result]", "failed")', 'use({ "/api/history?*": [], "/api/history/summary": { fleet: { total_seconds: 0, total_jobs: 0, success_rate: null }, printers: [] } }); fill("[data-hist=printer]", "p2")'],
        "添加": ['openAdd()', 'click("#addSubmit")', 'fill("#addFields input", "192.0.2.9"); fill("#addName", "Qznew1"); use({ "POST /api/printers": { __status: 400, body: { detail: "LAN Mode is off on the printer: turn it on (Settings > Network > LAN Mode), then restart the printer. While LAN Mode is on, the Anycubic app and cloud can\'t reach it." } } }); click("#addSubmit")', 'use({ "POST /api/printers": {} }); click("#addSubmit")',
               *(f'await shut(); {MAKER % json.dumps(m)} for (const b of document.querySelectorAll("#addHow button, #addHow input")) {{ b.click(); await sleep(60); snap(); }}' for m in ("Anycubic", "Bambu Lab", "Klipper (generic)"))],
        "找打印机": [f'{MAKER % json.dumps("Anycubic")} net.phase = "idle"; renderNetworkPicker(); document.querySelector("#addNetwork").hidden = false', 'net.phase = "running"; net.snap = { checked: 40, total: 254, found: [] }; renderNetworkPicker()', f'net.phase = "done"; net.snap = {json.dumps(FOUND)}; renderNetworkPicker()', 'net.snap = { ...net.snap, found: [], cancelled: true }; renderNetworkPicker()',
                 'net.snap = { error: "timed out", found: [] }; renderNetworkPicker()', 'use({ "/api/anycubic/cloud": { configured: false, set: {} } }); renderCloudPicker()', 'use({ "PUT /api/anycubic/cloud": { __status: 400, body: { detail: "Read only." } } }); click("[data-ac=save]")',
                 'use({ "/api/anycubic/cloud": { configured: true, email: "Qzmail1", set: { token: true } }, "/api/anycubic/cloud/printers": [{ key: "1", name: "Qzcloud1", model: "Kobra S1", added_id: null }, { key: "2", name: "Qzcloud2", model: "Kobra S1", added_id: "p1" }] }); renderCloudPicker()', 'click("[data-ac=edit]")', 'use({ "/api/anycubic/cloud/printers": [] }); renderCloudPicker()', 'use({ "/api/anycubic/cloud/printers": { __status: 502, body: { detail: "the Anycubic cloud didn\'t list printers (timed out)" } } }); renderCloudPicker()'],
        "账号": ['click("#accountBtn")', 'click("#accountBody [data-go]")', 'fill("#accountBody [name=email]", "Qzmail1"); fill("#accountBody [name=password]", "x"); use({ "POST /api/bambu-account/login": { step: "email_code" } }); click("#accountBody [data-go]")', 'renderAccount("tfa")', 'state.account = { linked: true, email: "Qzmail1", state: "expired" }; renderAccount()', 'state.account = { linked: true, email: "Qzmail1", state: "linked" }; renderAccount()',
               'use({ "/api/bambu-account": { linked: true, email: "Qzmail1", state: "linked" }, "/api/bambu-account/printers": [{ serial: "1", name: "Qzcloud1", model: "A1", supported: true, added_id: null, host: null, online: false }, { serial: "2", name: "Qzcloud2", model: "A1", supported: true, added_id: "p1", host: "192.0.2.9" }, { serial: "3", name: "Qzcloud3", model: "X9", supported: false }] }); await shut(); openAdd(); await sleep(60); await loadAccount(); await renderAccountPicker()'],
        "设置": [["click('#settingsBtn')", 400], *(f"click('#setNav .set-topic', {i})" for i in range(4)), *(f'fill("#setQ", document.documentElement.lang === "zh-CN" ? "{zh}" : "{en}"); click("#setNav [data-topic={t}]"); fill("#setQ", "")' for t, zh, en in TOPICS), 'await seek("#aboutBtn")', 'await seek("#layoutBtn")', 'for (const b of document.querySelectorAll("#layoutDlg [data-del]")) { b.click(); break; }', 'fill("#layName", "Qzboard2"); fill("#layoutDlg li input", "Qzplace3"); click("#laySave, #layoutDlg [type=submit], #layoutDlg .btn.primary")',
               'await seek("#tagsBtn")', 'fill("#tagsBody li[data-tag] > input", "Qztag9"); click("#tagsBody [data-rename]")', 'click("[data-deltag]")', 'click("[data-tagprinters]")', 'await seek("#accountBtn")', 'await shut(); pfFind.start(); pfFind.open(); fill("#findQ", "Kobra"); await sleep(400)', 'fill("#findQ", "Qzz"); await sleep(400)'],
        "提醒": ['click("#notifyBtn")', 'click("[data-ntoggle]")', 'click("[data-ntoggle]", 1)', 'use({ "POST /api/notify/people/*/test": { ok: true } }); click("[data-ntest]")', 'use({ "POST /api/notify/people/*/test": { ok: false, error: "timed out" } }); click("[data-ntest]")', 'fill("[data-naddurl] [name=url]", "ntfy://Qztopic1"); click("[data-naddurl] [type=submit]")', 'click("[data-nlink] [type=submit]")', 'click("[data-nlink-here]")', 'click("[data-ncell]")', 'click("[data-nrow]")', 'click("[data-ndelete]")', 'click("[data-ndelete]")',
               'use({ "POST /api/notify/people": { __status: 400, body: { detail: "an address starts with the service, e.g. ntfy:// or tgram://" } } }); fill("[data-naddperson] [name=name]", "Qzperson3"); click("[data-naddperson] [type=submit]")'],
        "AI 助手": ['click("#connectorBtn")', 'use({ "POST /api/connector": { enabled: true, token: "Qzfake1", hint: "ab12", created_at: 1798268400, last_used_at: null } }); click("[data-conn=on]")', 'unfold("#connectorDlg"); click("[data-copy]")', 'await shut(); use({ "/api/connector": { enabled: true, hint: "Qzhint1", created_at: 1798268400, last_used_at: 1798268400 } }); click("#connectorBtn")', 'click("[data-conn=rotate]")', 'click("[data-conn=off]")', 'use({ "DELETE /api/connector": {} }); click("[data-conn=off]")',
                  'await shut(); use({ "/api/update": { enabled: true, current: "0.31.0", available: true, version: "0.32.0", notes_url: "https://example.com", parts: [{ name: "PrintFloor", version: "0.32.0" }], installed: {}, checked_at: 1798268400, error: "", installing: false } }); click("#updateBtn")'],
        "控制窗口": [PNL, 'use({ "/api/printers/*/panel": READY }); ' + PNL, 'click("[data-pa=files]")', 'click("[data-file]")', 'click("[data-pa=start]")', 'click("#stopYes")', f'{PNL} await sleep(60); for (const e of document.querySelectorAll("#panelBody input[data-draft]")) {{ e.value = 77; e.dispatchEvent(new Event("input", {{ bubbles: true }})); }}', 'click("[data-pa=temp]"); click("[data-pa=fan]")', 'click("#panelDlg [data-close]")',
                 f'{PNL} await sleep(60); slotOpen(0)', 'click("[data-m=PETG]"); click("#slotSave")', 'slotOpen(2); click("[data-m=PLA]"); click("#slotDlg [data-close]")', 'use({ "POST /api/printers/*/panel": { __status: 400, body: { detail: "Nothing is printing: from here you can only turn the heating off (0)." } } }); await shut(); ' + PNL, 'fill("#panelBody input", 77); click("[data-pa=temp]")',
                 'use({ "/api/printers/*/files": [] }); ' + PNL + ' await sleep(60); click("[data-pa=files]")', 'use({ "/api/printers/*/panel": { blocked: LAN_OFF } }); ' + PNL, 'use({ "/api/printers/*/panel": { __status: 404, body: { detail: "printer not running" } } }); ' + PNL],
        # 名字旁边一个别的字也没有的地方：这时最容易被当成页面上的字
        "光有名字": ['use({ "/api/printers": [ODD], "/api/layout": NOWHERE }); tell({ type: "printers", printers: [ODD], layout: NOWHERE })', *(f'click("[data-view={v}]")' for v in ("compact", "list", "full")), 'openDetails("p15")', 'await shut(); openWhy("p15")', 'await shut(); openScreen("p15")',
                 'use({ "/api/printers/*/panel": READY, "/api/printers/*/files": [{ name: "Qzfile3", folder: "Qzfolder2", path: "/gc/Qzfile3" }], "/api/printers/*/files/plates*": { path: "/gc/Qzfile3", plates: [{ plate: 1, filaments: [] }], default: {} } }); ' + PNL.replace('"p1"', '"p15"'), 'click("[data-pa=files]")', 'click("[data-file]")',
                 'use({ "/api/files/browse*": { loc: "d1", loc_name: "Qzdrive1", path: "Qzfolder3", entries: [{ kind: "folder", name: "Qzfolder4", shown: "Qzfolder5" }, { kind: "gcode", name: "Qzfile4" }] } }); await shut(); openBrowse("panelPick", "print")',
                 'await shut(); setWall(true); click("#fitBtn"); click("#fitPick")', 'await shut(); click("#fitExit"); setWall(false)', ["click('#settingsBtn')", 400], "click('#setNav .set-topic', 1)"],
        "一台都没有": ['tell({ type: "printers", printers: [], layout: null })', 'window.stream.onerror()', ['', 6000], 'use({ "/api/printers": { __down: true } }); dispatchEvent(new Event("online"))'],
    },
    "print": {
        "开头": ['use({ "/print/api/printer/status*": RUN.printing }); await sleep(10600)', 'use({ "/print/api/printer/status*": RUN.paused }); await sleep(10600)', 'use({ "/print/api/printer/status*": RUN.preheating }); await sleep(10600)', 'use({ "/print/api/printer/status*": RUN.downloading }); await sleep(10600)', 'use({ "/print/api/printer/status*": RUN.busy }); await sleep(10600)',
               'use({ "/print/api/printer/status*": RUN.finished }); await sleep(10600)', 'use({ "/print/api/printer/status*": RUN.old }); await sleep(10600)', 'use({ "/print/api/printer/status*": RUN.off }); await sleep(10600)', 'use({ "/print/api/printer/status*": RUN.cloud }); await sleep(10600)', 'use({ "/print/api/printer/status*": { __status: 500, body: {} } }); await sleep(21000)',
               'use({ "/print/api/printer/status*": RUN.free, "/print/api/printers": CARDS[0] }); await sleep(11000)', 'use({ "/print/api/printers": CARDS[1] }); await sleep(11000)', 'use({ "/print/api/printers": CARDS[2] }); await sleep(11000)', 'use({ "/print/api/printers": CARDS[3] }); await sleep(11000)'],
        "一台都没有": ['use({ "/print/api/settings": { values: { ...SET, printers: [] }, defaults: SET }, "/print/api/printers": [], "/api/printers": [], "/print/api/printer/status*": { configured: false }, "/print/api/spools*": { configured: false, slots: [], bookings: [], open_count: 0 } }); await sleep(11000)'],
        "摄像头": ['use({ "/api/printers/*/camera.h264": { __status: 415, body: { detail: "Qzno" } }, "/api/printers/*/camera.jpg*": { __picture: ".4" } }); await picture()', 'use({ "/api/printers/*/camera.jpg*": { __picture: "77" } }); await picture()'],
        "停、暂停、灯、速度": ['use({ "/print/api/printer/status*": RUN.printing }); await sleep(10600)', 'click("#p-stop")', 'window.yes = true; click("#p-stop")', 'click("#p-pause")', 'use({ "* /print/api/printer/command/*": OOPS.printer_no_answer }); click("#p-pause")', 'click("#p-light")', 'click("#p-speed button")', 'use({ "* /print/api/printer/speed/*": OOPS.no_reply }); click("#p-speed button", 2)',
                       'use({ "/print/api/printer/status*": RUN.paused }); await sleep(10600)', 'click("#p-resume")', 'click("#f-camera summary")', 'click("#ace-dry button")', 'use({ "* /print/api/printer/ace/*": OOPS.drying_rejected }); click("#ace-dry button")'],
        "料盘": ['for (const d of document.querySelectorAll("details")) if (d.id !== "f-camera") d.open = true', 'await until("#spools button"); for (const b of document.querySelectorAll("#spools button")) b.click()', 'use({ "* /print/api/spools*": OOPS.weight_range }); await until("#spools button"); for (const b of document.querySelectorAll("#spools button")) b.click()', 'use({ "/print/api/spools*": { configured: true, slots: [], bookings: [] } }); loftPrint.printerSwitch("k2"); await sleep(600)'],
        "切片": ['pick("Qzpart1.xyz")', 'pick("Qzpart1.stl")', 'fill("#scale", 80); fill("#copies", 3); click("#rotation .choice", 1); click("#supports .choice", 1)', 'use({ "* /print/api/slice": OOPS.slicer_busy }); click("#slice")', 'use({ "* /print/api/slice": { __status: 500, body: {} } }); click("#slice")', 'use({ "* /print/api/slice": BIG }); click("#slice")',
               'use({ "* /print/api/slice": { ...JOB, duration_s: 12.5, scaled_down: BIG.body.too_large } }); click("#slice")', 'window.yes = true; click("#preset-save"); window.yes = false', 'fill("#preset", "Qzpreset1"); click("#preset-delete")', 'use({ "* /print/api/presets": OOPS.preset_name_missing }); window.yes = true; click("#preset-save")'],
        "打印记录": ['click("#h-open")', 'click("[data-role=view]")', 'click("[data-role=remove]")', 'window.yes = true; click("[data-role=remove]")', 'use({ "* /print/api/history/*": OOPS.invalid_request, "* /print/api/jobs/*": OOPS.invalid_request }); click("[data-role=remove]")', 'click("#history button", 3)', 'use({ "/print/api/history": [] }); await loftPrint.historyLoad()'],
        "开打": [['click("#h-open")', 400], ['click("[data-role=reprint]")', 400], 'document.querySelector("#f-calib").open = true; click("#pd-leveling"); click("#pd-vibration")', 'click("#pd-bed"); click("#pd-start")', 'window.yes = true; use({ "* /print/api/jobs/*": OOPS.start_rejected }); click("#pd-start")', 'use({ "* /print/api/jobs/*": { ok: true, drying: { ok: true, status: "on", units: [{ unit: 1, temp: 45 }, { unit: 2, temp: 55 }], minutes: 360 } } }); if (!document.querySelector("#pd-bed").checked) click("#pd-bed"); click("#pd-start")',
               'use({ "* /print/api/jobs/*": { ok: true, drying: { ok: false, error: OOPS.no_ace.body.error } } }); click("[data-role=reprint]", 1); await sleep(300); click("#pd-bed"); for (const s of document.querySelectorAll(".ace-select")) { s.value = ""; s.dispatchEvent(new Event("change")); }', 'for (const s of document.querySelectorAll(".ace-select")) { s.selectedIndex = 1; s.dispatchEvent(new Event("change")); } click("#pd-start")', 'use({ "/print/api/printer/status*": RUN.off }); await sleep(10600)'],
        "送来的文件": [["", 1500], 'click(".loft-files > button")', 'click(".loft-files > button")', 'click(".loft-files .buttons button", 1)', 'click("dialog[open] .loft-title button"); use({ "/print/api/jobs/*/shape": SHAPE }); click(".loft-files .buttons button", 1)',
                  'await shut(); click(".loft-files .buttons button", 2)', 'click(".loft-files .buttons button", 6)', 'click(".loft-files .buttons button", 3)', 'window.yes = true; use({ "DELETE /print/api/jobs/*": OOPS.invalid_request }); click(".loft-files .buttons button", 3)', 'use({ "DELETE /print/api/jobs/*": {} }); click(".loft-files .buttons button", 3)',
                  ['click(".loft-files .buttons button", 0)', 400], ['use({ "/print/api/history": [{ ...MADE[8], job: "20261226-020202-222222" }, ...MADE] })', 5200], 'use({ "/print/api/history": [] }); await sleep(5200)'],
        "统计": [['click("#st-open")', 400], 'use({ "/print/api/stats": { costs: false, total: {}, months: [] } }); location.hash = ""; await sleep(200); click("#st-open")'],
        "设置": [['click("#s-open")', 400], 'for (const d of document.querySelectorAll("#settings details")) d.open = true; click("#s-printer-add")', 'use({ "* /print/api/settings/test": { model: "", model_id: 20025, supported: false, lan_mode: false } }); click("#s-printers button")', 'click("#s-printers button", 1)', 'use({ "* /print/api/settings/test": OOPS.printer_no_answer }); click("#s-printers button")', 'use({ "* /print/api/settings": OOPS.out_of_range }); click("#s-save")', 'use({ "* /print/api/settings": OOPS.invalid_ip }); click("#s-save")', 'use({ "* /print/api/settings": { values: SET } }); click("#s-save")',
               'use({ "/print/api/settings": { __status: 500, body: {} } }); click("#s-open")'],
        "一台都没有": ['use({ "/print/api/printers": [], "/print/api/printer/status*": { configured: false } }); await sleep(12000)'],
    },
    "down": {"「打印」没在运行": ['const p = document.createElement("p"); p.textContent = "Idle"; document.body.append(p); document.dispatchEvent(new Event("DOMContentLoaded"))', 'document.querySelector("p").firstChild.data = "Paused"']},      # 后一步：网页的最后一截刚到，还没来得及看，就说收完了
}
RUN = {s: kobra(s) for s in ("printing", "paused", "preheating", "downloading", "busy", "finished", "free")} | {"old": kobra(more={"age_s": 99}), "off": kobra(more={"connected": False, "error": {"code": "exception", "params": {"type": "TimeoutError"}, "message": "TimeoutError"}}), "cloud": kobra(more={"connected": False, "error": {"code": "cloud_mode", "params": {}, "message": "Qzcode"}})}
CARDS = [[card(1, state="printing", progress=53, remaining_min=83, file="Qzfile1.gcode"), card(2, state="paused", progress=53, remaining_min=1500, file="Qzfile2.gcode")], [card(1, state="finished"), card(2, nozzle=[30, 220])], [card(1, connected=None, state="zork"), card(2, state="busy")], [card(1, state="downloading"), card(2, connected=False)]]
OOPS = {"printer_no_answer": oops("printer_no_answer", 502, type="TimeoutError"), "no_reply": oops("no_reply", 504, what="print/start", seconds=5), "drying_rejected": oops("drying_rejected", 502, unit=1, code=5), "weight_range": oops("weight_range"), "slicer_busy": oops("slicer_busy", 409), "preset_name_missing": oops("preset_name_missing"), "invalid_request": oops("invalid_request", 404),
        "start_rejected": oops("start_rejected", 502, code=11), "no_ace": oops("no_ace"), "out_of_range": oops("out_of_range", 400, "poll_idle_s", min=10, max=600), "invalid_ip": oops("invalid_ip", 400, "printers-0-ip")}
BIG = {"__status": 400, "body": {"error": {"code": "too_large", "params": {}, "message": "Qzcode"}, "too_large": SMALLER}}
HELP = {"down": "", "print": f"const RUN = {json.dumps(RUN)}, CARDS = {json.dumps(CARDS)}, OOPS = {json.dumps(OOPS)}, BIG = {json.dumps(BIG)}, JOB = {json.dumps(JOBS_MADE[0])}, MADE = {json.dumps(JOBS_MADE)}, SHAPE = {json.dumps(SHAPE)}, SET = {json.dumps(SET)}, pick = (name) => {{ const d = new DataTransfer(), i = document.querySelector('#file'); d.items.add(new File(['solid c'], name)); i.files = d.files; i.dispatchEvent(new Event('change', {{ bubbles: true }})); }};", "floor": f"const LAN_OFF = {json.dumps(LAN_OFF)}, READY = {json.dumps({**PANEL, 'state': 'idle'})}, ODD = {json.dumps(ODD)}, NOWHERE = {json.dumps(NOWHERE)};\n" + "const seek = async (sel) => { await shut(); for (const b of document.querySelectorAll('#setNav .set-topic')) { b.click(); if (document.querySelector(sel)) break; } click(sel); };\n" + NEAT}
SIZE = (1440, 900)


def case(page: str, name: str, lang: str = "zh-CN", size: tuple = SIZE, **more) -> dict:
    return {"page": page, "name": name, "lang": lang, "w": size[0], "h": size[1], "api": {"floor": FLOOR, "print": PRINT, "down": {}}[page], "help": HELP[page], "do": STEPS[page][name], **more}


LIVE = {"floor": [["", 300], "await again(8, () => tell({ type: 'printers', printers: C0, layout: L0 }))", "await again(8, (i) => tell({ type: 'status', id: 'p1', status: { ...C0[0].status, job: { ...C0[0].status.job, progress_pct: 53 + i } } }))", 'openDetails("p1")', ["await again(8, () => tell({ type: 'printers', printers: C0, layout: L0 }))", 300],
                  'await shut(); openDetails("p2")', "await shut(); openAdd()", 'await shut(); click("#settingsBtn")', ["", 300]],
        "print": [["", 1200], "await loftPrint.historyLoad()", 'click("#h-open")', ['click("[data-role=reprint]")', 300], 'location.hash = ""; await sleep(100); click("#st-open")', ["", 300]]}


def live_case(page: str, lang: str) -> dict:
    return {**case(page, next(iter(STEPS[page])), lang), "name": "照真的时间开", "do": LIVE[page], "help": HELP[page] + f"\nconst C0 = {json.dumps(PRINTERS)}, L0 = {json.dumps(FLOOR['/api/layout'])};"}


# 意思一点不能走样的几句：停、开、删、移除、断电。英文是什么，中文就得正好是右边这句（出现在页面上，或者弹出来的框里）
EXACT = {
    ("floor", "几种排法"): ["连不上打印机，看看它开机没有、地址对不对"],
    ("print", "开头"): ["正在收文件", "没有连上 – 连不上打印机，看看它开机没有、地址对不对"],
    ("print", "一台都没有"): ["还没有连上打印机。"],
    ("floor", "停、暂停、继续"): ["停止打印吗？", "停止 Qzprinter1 上正在打的「Qzjob1」吗？停止后不能接着打。", "停止打印", "接着打印", "暂停", "继续"],
    ("floor", "控制窗口"): ["开始打印吗？", "在 Qzprinter1 上开始打印「Qzfile1.gcode」的第 1 盘吗？请先看清楚打印板是空的。", "开始打印"],
    ("floor", "电源"): ["再点一次就断电", "紧急停止：切断 Qzprinter1 的电源吗？", "正在打印。断电这次打印就结束，不能接着打。", "我明白，断电"],
    ("floor", "详情"): ["移除 Qzprinter14", "再点一次，移除 Qzprinter14"],
    ("floor", "提醒"): ["移除 Qzperson1", "再点一次，移除 Qzperson1"],
    ("floor", "AI 助手"): ["关掉并删掉 token 吗？"],
    ("print", "停、暂停、灯、速度"): ["停止打印", "暂停", "继续", "真的要停止「Qzkobra1」上的这次打印吗？"],
    ("print", "料盘"): ["ACE 1 · 料槽 1：装上了新的、满的料盘吗？已用量会清零。"],
    ("print", "切片"): ["模型比打印板大（100 % 时是 300 × 200 × 100 mm，最大能打 250 × 250 × 250 mm）。 缩小到 80 % 再切片吗？"],
    ("print", "打印记录"): ["删除这个任务吗？", "打印于 2026-12-26 09:47 · 28 g · Qzkobra1"],      # 后一句：时刻换成了看页面的人那里的（print-wide.js 的 dress 认的是这一行的样子）
    ("print", "开打"): ["重新打印", "打印板是空的，也是干净的。", "开始打印", "现在在「Qzkobra1」上开始打印吗？", "Qzkobra1 已经开始打印。 ACE 烘干没有打开：打印机没有报 ACE。"],
    ("print", "送来的文件"): ["删除「20261226-010101-Qzpart1.gcode」吗？文件删了就找不回来。切片页里的项目还在。", "请移走完成品", "请清空打印板"],
    ("down", "「打印」没在运行"): ["「打印」没有回应", "连不上「打印」这一页。请看看它有没有在运行，再重新载入。", "空闲", "已暂停"],
}
# 译反了会让人按错的词：停、暂停、继续、删、移除、清空、加热、断电、哪个部件、打印板空没空、还能不能再按一次。词表里的译法就得是右边这句，改说法时两处一起改；
# 词表里新来了短的、说这些事的（RISKY），也要写进来
RISKY = re.compile(r"\b(?:(?:paus|resum|stop|cancel|delet|remov|clear|reset|unlink|reprint|heat|dry|empt)\w*|cut|start(?= (?:(?:a|the) )?print)|print again|turn\w* o(?:n|ff)|powered|power cycle)\b", re.I)
MEANS = {
    "both": {
        # 停、暂停、接着打；取消、删除、移除、清空
        "Pause": "暂停", "Resume": "继续", "Paused": "已暂停", "Cancel": "取消", "Delete": "删除", "Save": "保存", "Remove the finished part": "请移走完成品", "Clear the print bed": "请清空打印板", "Printing": "打印中", "Finished": "已完成", "Busy": "忙",
        # 哪一个部件：220 度是给喷嘴的，不是给热床的
        "Nozzle": "喷嘴", "Bed": "热床", "Light": "灯光", "Silent": "静音", "Standard": "标准", "Sport": "运动",
    },
    "print": {
        # 停、开打、删、重新打印
        "Cancel ⟨printer.stop⟩": "停止打印", "Really cancel the print?": "真的要停止这次打印吗？", "Really cancel the print (\"{printer}\")?": "真的要停止「{printer}」上的这次打印吗？", "Cancelled": "已停止", "Start print": "开始打印", "Start the print now?": "现在开始打印吗？",
        "Start the print on \"{printer}\" now?": "现在在「{printer}」上开始打印吗？", "Uploading and starting …": "正在上传并开始打印…", "Print started.": "已经开始打印。", "Print started on {printer}.": "{printer} 已经开始打印。", "Print start failed ({type}).": "没能开始打印（{type}）。",
        "The printer rejected the start (code {code}).": "打印机没有接受开始打印（代码 {code}）。", "Reprint": "重新打印", "Print again …": "再打一次…", "Pause motion": "停下动画", "Resume motion": "继续动画", "Remove": "删除", "Remove the job?": "删除这个任务吗？",
        "from the app, job removed": "从这里打的，任务已删除", "Delete \"{model}\"? The file can't be brought back. The project in the slicer stays.": "删除「{model}」吗？文件删了就找不回来。切片页里的项目还在。", "Deleting…": "正在删除…",
        "\"{model}\" was not deleted: {why}": "「{model}」没有删掉：{why}", "Remove ⟨settings.remove⟩": "移除", "Remove printer {n}": "移除打印机 {n}", "Printer {n} removed. Takes effect after \"Save\".": "打印机 {n} 已移除，点「保存」以后才生效。",
        # 打印板是不是空的；发出去了没有，能不能再按一次
        "The print bed is empty and clean.": "打印板是空的，也是干净的。", "Please confirm first that the print bed is clear.": "请先确认打印板是空的。",
        "The start was sent, but the printer did not answer. It may be printing already. Do not press “Start print” again; go and look at the printer first.": "开始打印的命令已经发出，但打印机没有回话，可能已经在打印了。不要再按「开始打印」，先去看看打印机。",
        "Nothing was started. While the file was being sent, the printer was busy or lost its connection, so someone may have used it. Check that nothing is printing and the bed is empty, then try again.": "没有开始打印。传文件的时候，打印机忙过，或者断过线，可能有人用过它。请先看清楚它没有在打印、打印板是空的，再试一次。",
        "Nothing was started. The file was sent, but then the printer did not answer. Check that it is on and connected, then try again. The file will be sent again.": "没有开始打印。文件传过去了，但打印机随后没有回话。请看看它开着没有、连上没有，再试一次。文件会重新传一遍。",
        "Nothing was started. The address of the printer you chose was changed, or the printer was removed, while the file was being sent. Ask whoever looks after the printers before you try again.": "没有开始打印。传文件的时候，所选打印机的地址被改了，或者这台打印机被移除了。请先问管打印机的人，再试一次。",
        # 加热、烘干、灯；归零
        "heating": "加热中", "Heating up": "加热中", "off": "关", "Off ⟨supports.off⟩": "不加", "Light switched on.": "灯开了。", "Light switched off.": "灯关了。", "{slot}: new, full spool loaded? Consumption is reset to 0.": "{slot}：装上了新的、满的料盘吗？已用量会清零。",
        "empty": "空", "Slot empty or unknown.": "料槽是空的，或者没有这个料槽。", "Stop drying": "停止烘干", "Dry ({h} h)": "烘干（{h} 小时）", "Drying": "烘干", "drying": "正在烘干", "ACE drying": "ACE 烘干", "drying, {time} left": "正在烘干，还剩 {time}",
        "drying at {temp}, {time} left": "正在用 {temp} 烘干，还剩 {time}", "drying: ACE {list}": "正在烘干：ACE {list}", "Automatic drying from humidity": "湿度到多少自动烘干", "Lock after drying": "烘干后多久不再自动开", "Lock after drying (h)": "烘干后多久不再自动开（小时）",
        "Drying temperature PLA": "PLA 的烘干温度", "Drying temperature PETG": "PETG 的烘干温度", "Drying temperature other materials": "其它材料的烘干温度", "Drying duration without a print": "没在打印时烘多久", "Drying of ACE {unit} stopped.": "ACE {unit} 已停止烘干。",
        "Drying not switched: {msg}": "烘干没有开关成功：{msg}", "ACE drying not switched on: {msg}": "ACE 烘干没有打开：{msg}", "ACE {unit} rejected drying (code {code}).": "ACE {unit} 没有接受烘干（代码 {code}）。", "0 (off) or 20 to 90.": "填 0（不用）或者 20 到 90。",
    },
    "floor": {
        # 停、暂停、接着打
        "Stop": "停止", "Stop ⟨[data-ctl=stop]⟩": "停止打印", "Stop print": "停止打印", "Stop print?": "停止打印吗？", "Keep printing": "接着打印", "Stop the print on {printer} ({job})? It can't be resumed afterwards.": "停止 {printer} 上正在打的「{job}」吗？停止后不能接着打。",
        "Stop the print on {printer}? It can't be resumed afterwards.": "停止 {printer} 上的打印吗？停止后不能接着打。", "Sending pause…": "正在发送：暂停…", "Sending resume…": "正在发送：继续…", "Sending stop…": "正在发送：停止打印…", "The print is already paused.": "已经暂停了。",
        "The print isn't paused.": "现在没有暂停。", "Nothing is printing.": "现在没有在打印。", "Search stopped: found {n:n} {what:u}. {0}": "已停下：找到 {n} 台 {what}。{0}", "Paused: {why:u}": "已暂停：{why}", "paused": "已暂停", "Cancelled": "已停止",
        "Cancelled: {step:u}": "已停止：{step}", "cancelled": "已停止", "Idle": "空闲", "idle": "空闲", "Offline": "离线", "Failed": "失败", "failed": "失败", "Why {printer} is paused": "{printer} 为什么暂停了", "Why it's paused": "为什么暂停了",
        "Stopped by the printer: {why:u}": "打印机自己停了：{why}", "Only works while the printer is printing (it's {state:u} now).": "打印机正在打印时才能这样做（现在是{state}）。", "Only works while the printer is paused (it's {state:u} now).": "打印机暂停时才能这样做（现在是{state}）。",
        "Only works while the printer is printing or paused (it's {state:u} now).": "打印机正在打印或暂停时才能这样做（现在是{state}）。",
        # 开打；打印板是不是空的；发出去了没有
        "Start print": "开始打印", "Start print?": "开始打印吗？", "Start a print": "开始一次打印", "Done, it's clear": "已取走", "Started.": "已经开始。", "Sent. The printer didn't answer; watch its status.": "已经发出，但打印机没有回话，请看着它的状态。",
        "Sent. The printer confirmed.": "已经发出，打印机确认了。", "Sent. The printer accepted it.": "已经发出，打印机接受了。", "Sent. Watch the printer: it should start in a moment.": "已经发出。请看着打印机，马上就会开始。",
        "Start {file} on {printer}? Make sure the plate is clear.": "在 {printer} 上开始打印「{file}」吗？请先看清楚打印板是空的。", "Start {file} (plate {n:n}) on {printer}? Make sure the plate is clear.": "在 {printer} 上开始打印「{file}」的第 {n} 盘吗？请先看清楚打印板是空的。",
        "Start {file} on the printer? Make sure the plate is clear.": "在打印机上开始打印「{file}」吗？请先看清楚打印板是空的。", "Start {file} (plate {n:n}) on the printer? Make sure the plate is clear.": "在打印机上开始打印「{file}」的第 {n} 盘吗？请先看清楚打印板是空的。",
        # 加热、风扇、灯
        "Chamber": "仓内", "Heatbreak": "喉管风扇", "0 turns a heater off.": "填 0 就关掉加热。", "Nothing is printing: from here you can only turn the heating off (0).": "现在没有在打印：在这里只能关掉加热（填 0）。", "nozzle still hot": "喷嘴还是热的", "unknown heater": "没有这个加热部件",
        "Set": "设定", "Part": "模型风扇", "Aux": "辅助风扇", "Light on": "灯已打开", "Light off": "灯已关上", "On": "开", "Off": "关", "Empty": "空",
        # 断电、通电
        "Turn off": "断电", "Turning off…": "正在断电…", "Click again to turn off": "再点一次就断电", "I understand, turn it off": "我明白，断电", "Turn on": "通电", "Turning on…": "正在通电…", "Turn on in {n:n} s": "{n} 秒后可以通电",
        "Emergency stop: cut power to {printer}?": "紧急停止：切断 {printer} 的电源吗？", "emergency stop: {why:u}": "紧急停止：{why}", "Powered off": "已断电", "Powered off at the plug.": "插座断电了。", "Plug is on": "插座开着", "Plug is off": "插座关着", "plug is off": "插座关着",
        "on ⟨.power-log⟩": "通电", "off ⟨.power-log⟩": "断电", "failed ⟨.power-log⟩": "没有成功", "Power cycle": "断电重启", "Power cycle once a day": "每天断电重启一次", "Daily power cycle": "每天断电重启", "Automatic power cycle": "自动断电重启",
        "automatic power cycle": "自动断电重启", "Automatic power cycle is due": "该自动断电重启了", "Automatic power cycle skipped until {t}": "自动断电重启先跳过，到 {t} 为止", "Reboot paused": "断电重启已跳过", "Pause: skip today's power cycle": "今天跳过断电重启",
        "Resume automatic power cycle": "恢复自动断电重启", "It is printing. Cutting power ends the print and it can't be resumed.": "正在打印。断电这次打印就结束，不能接着打。",
        "It is paused mid-print. Cutting power ends the print and it can't be resumed.": "打到一半暂停着。断电这次打印就结束，不能接着打。", "It is installing a firmware update. Cutting power now can leave the printer unable to start.": "正在更新固件。现在断电，打印机可能再也开不了机。",
        "It is busy ({what:u}). Cutting power stops that.": "正忙（{what}）。断电会把它停下来。", "The nozzle is still hot ({n:n}°C). Without power the hotend fan stops, which can clog it.": "喷嘴还是热的（{n} °C）。断电后散热风扇会停，喷嘴可能会堵。",
        # 移除、删除、清除、取消关联
        "Remove": "移除", "Remove {name}": "移除 {name}", "Click again to remove {name}": "再点一次，移除 {name}", "Remove ⟨[data-nremove]⟩": "删除",
        "Stops watching this printer and removes its card. Nothing on the printer changes.": "不再看这台打印机，并拿掉它的卡片。打印机上什么都不变。", "Remove tag {tag}": "去掉标签 {tag}", "Remove it": "删掉登录", "Remove the cloud login": "删掉云端登录",
        "Remove this filter ⟨[data-unfilter]⟩": "去掉这个筛选", "Rename or remove printer tags": "给标签改名，或者删掉标签", "Clear all": "全部清除", "Clear filters": "清除筛选", "Reset": "恢复", "Reset order": "恢复原来的顺序", "Click again": "再点一次", "Keep editing": "接着改",
        "Unlink Govee": "取消关联 Govee", "Click again to unlink": "再点一次，取消关联", "Unlink account": "取消关联", "Turn off ⟨[data-conn]⟩": "关掉", "Turn on ⟨[data-conn]⟩": "打开",
        "Old one stops working. Make a new one?": "旧的会失效。换一个新的吗？",
    },
}
MEANS["floor"].update([("Turn off and delete the token?", "关掉并删掉 token 吗？")])      # 单写：句子里有 token，写进上面那张表，查凭据的程序会当成密码
STRANGE = "Please feed the hamster first"                     # 一句谁也没见过的英文：词表里没有的，要原样显示出来


def pages_errors(got: dict, lang: str) -> list:
    """每一步都点得到、走得完，页面没有崩。"""
    errs = []
    for (page, name), g in got.items():
        if isinstance(g, str):
            errs.append(f"「{page}」{name}（{lang}）：{g}")
        else:
            errs += [f"「{page}」{name}（{lang}）：这一步没走成，后面看到的不能信：{e}" for e in g["errs"] if " → " in e]
            errs += [f"「{page}」{name}（{lang}）：没取到 {sorted(set(g['lost']))}，后面看到的不能信"] * bool(set(g["lost"]))
            errs += [f"「{page}」{name}（{lang}）：做出来的数据写错了，上游没有这个出错代码：{t}" for t in {*(k for k, _ in g["texts"]), *g["said"]} if "Qzcode" in t]
    return errs


def said_all(g: dict) -> list:
    return [(k.partition("｜")[2], f"{where} {k.partition('｜')[0]}".strip()) for k, where in g["texts"]] + [(" ".join(s.partition(": ")[2].split()), f"弹出来的 {s.partition(': ')[0]}") for s in g["said"]]


def walk(site: dict, chrome: str, lang: str, size: tuple = SIZE, measure: bool = False, names: dict = None, only: dict = None) -> dict:  # noqa: RUF013
    """两页的每一条路都走一遍 → {(页, 名字): 交回来的}。names：{页: {做出来的名字（Qz…）: 换成什么}}，换了再走。"""
    cases = [case(page, name, lang, size, measure=measure) for page in STEPS for name in (only or STEPS).get(page, ())]
    if names:
        cases = [json.loads(re.sub(r"Qz\w+", lambda m, own=names[c["page"]]: own[m[0]], json.dumps(c, ensure_ascii=False))) | {"name": c["name"]} for c in cases]
    return dict(zip([(c["page"], c["name"]) for c in cases], visit(site, chrome, cases)))


def left_errors(zh: dict) -> list:
    """中文界面里还剩的英文。"""
    left = {}
    for (page, name), g in zh.items():
        for text, where in said_all(g):
            if words := english(text):
                left.setdefault((page, text), f"      「{page}」{name}：{text!r}（{words}）在 {where}")
    return [f"中文界面里还有 {len(left)} 句英文。补进 layer/loft-zh.js；用不着翻的写进 check_words.py 的 STAYS，带上理由：\n" + "\n".join(left.values())] if left else []


def same_errors(zh: dict, en: dict) -> list:
    """换的只是看得见的字：两种界面里点同样的东西，发出去的请求、每个框和选项交出去的值，一个字不差；英文界面里没有中文。"""
    errs = []
    for key, a in zh.items():
        b, at = en[key], f"「{key[0]}」{key[1]}"
        if a["sent"] != b["sent"]:
            n = next((i for i, (x, y) in enumerate(zip(a["sent"], b["sent"])) if x != y), min(len(a["sent"]), len(b["sent"])))
            errs.append(f"{at}：中文界面里发出去的请求和英文界面里的不一样，第 {n + 1} 个：{a['sent'][n:n + 1]} 对 {b['sent'][n:n + 1]}")
        if set(a["vals"]) != set(b["vals"]):
            errs.append(f"{at}：框、选项、按钮交出去的值变了，不能跟着翻译变：{sorted(set(a['vals']) ^ set(b['vals']))[:4]}")
        if len(a["errs"]) != len(b["errs"]):
            errs.append(f"{at}：中文界面里多出来的（或者少了的）错：{a['errs']} 对 {b['errs']}")
        if len(a["said"]) != len(b["said"]):
            errs.append(f"{at}：弹出来的框不一样多：{a['said']} 对 {b['said']}")
        if odd := [t for t, _ in said_all(b) if CHINESE.search(TABS.sub("", t))]:
            errs.append(f"{at}：英文界面里出来了中文：{odd[:4]}")
    return errs


def exact_errors(zh: dict) -> list:
    errs = []
    for (page, name), g in zh.items():
        seen = {t for t, _ in said_all(g)}
        errs += [f"「{page}」{name}：这一句的意思不能走样，页面上没有找到：{w!r}" for w in EXACT.get((page, name), ()) if w not in seen]
    return errs


def size_errors(zh: dict, en: dict, size: tuple) -> list:
    """同一个地方，英文放得下的，中文也要放得下：整页不变宽，字不被裁掉、不伸到按钮外面。"""
    errs = []
    for key, a in zh.items():
        b, at = en[key], f"「{key[0]}」{key[1]} {size[0]}×{size[1]}"
        if a["wide"] > max(0, b["wide"]):
            errs.append(f"{at}：中文界面里整页比窗口宽 {a['wide']}px，要左右拉才看得全")
        old = {c.partition("｜")[0] for c in b["cut"]}
        if new := [c for c in a["cut"] if c.partition("｜")[0] not in old]:
            errs.append(f"{at}：这几处的字放不下，英文的放得下：{new[:4]}")
    return errs


def renamed(source: str) -> dict:
    """{页: {做出来的名字: 词表里的一个词}}。只挑这一页认得的词：挑到只有另一页才有的，名字就算被当成页面上的字，也翻不出来，等于没查。"""
    rows, names = table(source)[0], {}
    for page in STEPS:
        tokens = sorted(set(re.findall(r"Qz\w+", json.dumps([case(page, n) for n in STEPS[page]]))))
        words = sorted({k for part in (page, "both") for k in rows.get(part, ()) if re.fullmatch(r"[A-Z][a-z]{2,}", k)} - {"Kobra", "External"})      # 「External camera」本来就是一句话
        assert len(tokens) <= len(words), f"「{page}」词表里单个的词不够用：要 {len(tokens)} 个，有 {len(words)} 个"
        names[page] = dict(zip(tokens, words, strict=False))
    return names


def data_errors(site: dict, chrome: str, zh: dict, source: str, only: dict = None) -> list:  # noqa: RUF013
    """用户的东西一个字不翻：把所有名字换成词表里有的词（打印机叫 Idle、文件叫 Delete），带着名字的每一句都得还在原来的地方，名字还是 Idle、Delete。"""
    names = renamed(source)
    again = walk(site, chrome, ZH, names=names, only=only)
    if errs := [f"换了名字：{e}" for e in pages_errors(again, ZH)]:
        return errs
    for key, g in again.items():
        seen = set(said_all(g))
        if gone := [(t, new, w) for t, w in said_all(zh[key]) if "Qz" in t and "@画面" not in w and (new := re.sub(r"Qz\w+", lambda m, own=names[key[0]]: own[m[0]], t), w) not in seen]:
            errs.append(f"「{key[0]}」{key[1]}：用户自己起的名字被当成页面上的字翻译了，或者整句认歪了：" + "；".join(f"在 {w} 应该是 {new!r}（名字没换的时候是 {t!r}）" for t, new, w in gone[:4]))
    return errs


def walk_errors(site: dict, chrome: str, source: str, only: dict = None) -> list:  # noqa: RUF013
    zh = walk(site, chrome, ZH, measure=True, only=only)
    en = walk(site, chrome, EN, measure=True, only=only)
    return (pages_errors(zh, ZH) + pages_errors(en, EN)) or left_errors(zh) + exact_errors(zh) + same_errors(zh, en) + size_errors(zh, en, SIZE) or data_errors(site, chrome, zh, source, only)


def kept_errors(site: dict, chrome: str, source: str, only: dict) -> list:
    zh = walk(site, chrome, ZH, only=only)
    return pages_errors(zh, ZH) or data_errors(site, chrome, zh, source, only)


def fit_errors(site: dict, chrome: str, size: tuple, only: dict = None) -> list:  # noqa: RUF013
    zh, en = (walk(site, chrome, lang, size, True, only=only) for lang in (ZH, EN))
    return (pages_errors(zh, ZH) + pages_errors(en, EN)) or size_errors(zh, en, size)


def live_errors(site: dict, chrome: str, page: str) -> list:
    """照真的时间开：网页一段段地到、每几秒刷新一次的时候，没有哪一帧让人看见英文；刷新不扫整页，也不比英文界面多改几处。"""
    zh, en = (live(site, chrome, live_case(page, lang)) for lang in (ZH, EN))
    at = f"「{page}」照真的时间开"
    for g in (zh, en):
        if isinstance(g, str):
            return [f"{at}：{g}"]
    errs = [f"{at}：这一步没走成：{e}" for g in (zh, en) for e in g["errs"]]
    if zh["frames"] < 30 or len(zh["flash"]) < 50:
        errs.append(f"{at}：只看到 {zh['frames']} 帧、{len(zh['flash'])} 句，不能说没有闪过英文")
    if seen := [(t, w, n) for t, w, n in zh["flash"] if english(t)]:
        errs.append(f"{at}：有 {len(seen)} 句英文在中文界面里闪了一下（一共看了 {zh['frames']} 帧）：" + "；".join(f"第 {n} 帧 {t!r} 在 {w}" for t, w, n in seen[:4]))
    least = lambda g: [[min(row[i] for row in rows) for i in range(3)] for rows in g["again"]]  # noqa: E731
    if page == "floor":
        (all_zh, one_zh, open_zh), (all_en, one_en, open_en) = least(zh), least(en)
        for what, a, b in (("同样的清单又送来一遍", all_zh, all_en), ("一台的进度变了", one_zh, one_en), ("开着详情，同样的清单又送来一遍", open_zh, open_en)):
            if a[0] > b[0] + 4:                          # 多出来的是上游每次都直接重写的那一个按钮（顶上那一行的「更多」）
                errs.append(f"{at}：{what}，英文界面里改 {b[0]} 处网页，中文界面里改 {a[0]} 处：没变的字也在反复重写")
            if a[2]:
                errs.append(f"{at}：{what}，从头到尾扫了 {a[2]} 遍整页")
        if one_zh[1] * 5 > all_zh[1]:
            errs.append(f"{at}：只有一台的进度变了，却看了 {one_zh[1]} 个元素（全部重画一遍是 {all_zh[1]} 个）")
    return errs


def switch_errors(site: dict, chrome: str, *_) -> list:
    """「打印」页的设置里能当场换语言：选英文，中文一个不剩；再选回跟着浏览器，英文一个不剩。认不得的句子照样显示。我们的两个文件没取到，页面是英文的，别的照常。"""
    pick = lambda lang, ms: ['use({ "* /print/api/settings": { values: { ...SET, language: "%s" } } }); click("#s-open"); await sleep(300); fill("#s-language", "%s"); click("#s-save"); await sleep(%d); click("#s-open"); await sleep(300); click("#s-cancel"); location.hash = ""; await sleep(200); out.texts.clear()' % (lang, lang, ms), 200]  # noqa: E731,UP031
    odd = 'use({ "POST /api/printers/*/control": { __status: 409, body: { detail: "%s" } } }); openDetails("p2"); await sleep(60); click("#ctlSec [data-ctl=resume]")' % STRANGE  # noqa: UP031
    more = 'pick("Qzpart1.stl"); await sleep(200); use({ "* /print/api/slice": { __status: 400, body: { error: { code: "hamster", params: {}, message: "%s" } } } }); click("#slice")' % STRANGE  # noqa: UP031
    cases = [{**case("print", "开头"), "name": "换成英文", "do": [["", 1500], pick("en", 6000)]}, {**case("print", "开头"), "name": "换成英文再换回来", "do": [["", 1500], pick("en", 6000), pick("auto", 6000)]},
             {**case("floor", "停、暂停、继续"), "name": "没见过的句子", "do": [odd]}, {**case("print", "切片"), "name": "没见过的句子", "do": [more]}]
    got, errs = visit(site, chrome, cases), []
    if bad := [f"「{c['page']}」{c['name']}：{g if isinstance(g, str) else g['errs']}" for c, g in zip(cases, got) if isinstance(g, str) or g["errs"]]:
        return bad
    en, zh, *strange = got
    if odd := [t for t, _ in said_all(en) if CHINESE.search(TABS.sub("", t))]:
        errs.append(f"「打印」页的语言选了英文，还剩中文：{odd[:4]}")
    if odd := [t for t, _ in said_all(zh) if english(t)]:
        errs.append(f"「打印」页的语言选回跟着浏览器，还剩英文：{odd[:4]}")
    for c, g in zip(cases[2:], strange):
        if not any(STRANGE in t for t, _ in said_all(g)):
            errs.append(f"「{c['page']}」：服务器答了一句词表里没有的英文，页面上没有原样显示出来，人就不知道出了什么事")
    bare = {k: v for k, v in site.items() if not k.endswith(("/loft-zh.js", "/loft-words.js"))}
    zh, en = (walk(s, chrome, lang, only=BARE) for s, lang in ((bare, ZH), (site, EN)))
    for g in zh.values():                                # 就是要它们取不到
        if isinstance(g, dict):
            g["lost"] = [n for n in g["lost"] if not n.endswith(("/loft-zh.js", "/loft-words.js"))]
    if bad := pages_errors(zh, ZH) + pages_errors(en, EN):
        return [f"词表没取到的时候：{e}" for e in bad]
    for key, a in zh.items():
        b = en[key]
        if a["sent"] != b["sent"] or len(a["errs"]) != len(b["errs"]):
            errs.append(f"词表没取到的时候，「{key[0]}」{key[1]}：和平时不一样：{a['sent']} {a['errs']} 对 {b['sent']} {b['errs']}")
        if lost := sorted({t for t, _ in said_all(b)} - {t for t, _ in said_all(a)} - {t for t, _ in said_all(b) if re.search(r"\d:\d\d|\d{4}|Overview|Slicer|Print$|People|Control", t)}):
            errs.append(f"词表没取到的时候，「{key[0]}」{key[1]}：少了 {len(lost)} 句：{lost[:4]}")
    return errs


ZH, EN = "zh-CN", "en-US"
SIZES = ((1920, 1080), (2560, 1080), (3440, 1440), (390, 844))
BARE = {"floor": ["几种排法", "停、暂停、继续"], "print": ["送来的文件"], "down": []}
WHOLE = [("book",), ("walk",), *(("fit", size) for size in SIZES), ("live", "floor"), ("live", "print"), ("switch",)]      # 整套分成这几段
PARTS = {"walk": walk_errors, "kept": kept_errors, "live": live_errors, "fit": fit_errors, "switch": switch_errors}


def words_errors(files: dict, chrome: str, part: tuple = None) -> list:  # noqa: RUF013
    """全部报错。part（故障注入用）：只跑这一段：("book",)、("walk", {页: [名字]})、("kept", {页: [名字]})、("fit", 大小, {页: [名字]})、("live", 页)、("switch",)。"""
    errs = list(book_errors(tuple((n, files[n]) for n in OURS))) if part in (None, ("book",)) else []
    if part == ("book",):
        return errs
    try:
        site = build(files)
    except (Exception, SystemExit) as e:  # noqa: BLE001  改坏得连页面都做不出来，也算没过
        return [*errs, f"两页做不出来：{e!r}"]
    source = files["layer/loft-zh.js"]
    run = lambda one: (PARTS[one[0]](site, chrome, source, *one[1:]) if one[0] in ("walk", "kept") else PARTS[one[0]](site, chrome, *one[1:]))  # noqa: E731
    if part:
        return run(part)
    with concurrent.futures.ThreadPoolExecutor(3) as pool:      # 一段一个浏览器，时间都花在等它们；一个占三百多 MB
        return errs + sum(pool.map(run, WHOLE[1:]), [])


# 改坏一处，说好的那一段就得报错：(哪一段, 文件, 原文, 改成)。test_pages.py 和它自己的那些一起跑
# loft-words.js 里写着用户自己东西的每一处（DATA）→ 走哪条路看得出它管用。一处一处去掉，走那条路都得报错
OWN = {
    "几种排法": [".card-name h3", ".lc-printer b", ".ln-main h3", "article.card", ".job-name:not(.none, .conn-note)", ".ln-job:not(.none)", "div.lc-job:not(.none)", "div.lc-location",
        '.loc-head[data-lane-head]:not([data-lane-head^="status:"]) .loc-name', ".lane-row:not(:has(.lane-dot)) > span", "label:has(> [data-loc]) > span", "label:has(> [data-group]) > span",
        '[data-unfilter]:not([data-unfilter^="status:"])', "#addLoc option", "figcaption b", "#dashName"],
    "详情": [".job-row b", ".tag-pill", ":is([data-plug-pick], [data-assign-plug], [data-hist=printer]) > option:not([value=''])", "#locSelect option", "#detailsTitle", "#thumbTitle", "#thumbSub", "#camTitle"],
    "提醒": [".nperson-head b", "th[scope=row]"],
    "电源": [".usage-table td:first-child", ".power-warn .field b"],
    "设置": [".tag-printers label", "#setPrinters .set-row b", ".find-words b"],
    "账号": ["#accountBody .kv dd"],
    "找打印机": [".pick-list b"],
    "控制窗口": ["#slotSub", ".pnl-files small"],
    "光有名字": [".card-name p", ".lc-printer small", ".det-problem > .muted", ".fit-pick label", "#detailsSub", "#screenTitle", "#whyJob", "#panelSub", "#fbCrumbs *", ".fb-name", ".fb-item", ".pnl-file b", ".pnl-files span",
        "#setPrinters .set-row small"],
}
FLOOR_, PRINT_ = (lambda *names, page=page: ("walk", {page: list(names)}) for page in ("floor", "print"))
BOOK_, DOWN_, SWITCH_ = ("book",), ("walk", {"down": ["「打印」没在运行"]}), ("switch",)
ZH_, WORDS_, WIDE_ = "layer/loft-zh.js", "layer/loft-words.js", "layer/print-wide.js"
CASES = [
    # 词表自己
    (BOOK_, ZH_, '    "Time left": "剩余时间",\n', ''),                                             # 上游有这一句，词表里没有
    (BOOK_, ZH_, '    "Time left": "剩余时间",\n', '    "Time left": "剩余时间",\n    "Time left": "还剩",\n'),
    (BOOK_, ZH_, '    "Time left": "剩余时间",\n', '    "Time left": "剩余 time",\n'),
    (BOOK_, ZH_, '    "Time left": "剩余时间",\n', '    "Time left": "",\n'),
    (BOOK_, ZH_, '    "Time left": "剩余时间",\n', '    Time left: "剩余时间",\n'),
    (BOOK_, ZH_, '还剩 {time} · 预计完成 {at}', '还剩 {time}'),       # 少说了一个数
    (BOOK_, ZH_, '"Nozzle": "喷嘴"', '"Nozzle": "喷头"'),                                       # 和站里别处叫法不一样
    (BOOK_, ZH_, "打印机记的是 {0}，这里记的是 {1}。{2}", "这里记的是 {1}，打印机记的是 {0}。{2}"),      # 句子里的按钮、链接换了先后
    (BOOK_, ZH_, '"Ready to print": ', '"Ready to print ": '),                                    # 我们自己的字对不上
    (BOOK_, "layer/launcher.py", "The printer is calibrating or busy. Wait until it's done.", "The printer is calibrating or busy. Please wait."),
    (BOOK_, "layer/print_page.py", "The file was sent, but then the printer did not answer.", "The file was sent, then the printer went quiet."),
    (BOOK_, "layer/print_page.py", "'stats.unknownMaterial': 'unknown',", "'stats.unknownMaterial': 'nobody can tell',"),      # 启动时改的那几句，改完的也要在词表里
    (BOOK_, "layer/loft.js", '"had an error"', '"had a small hiccup"'),
    (BOOK_, WIDE_, '"Reading the file…"', '"Reading this file…"'),
    (BOOK_, WORDS_, "      if (!bad) return { text: fill(rule.to, got), loose };", "      if (!bad) return { text: fill(rule.to, {}), loose };"),
    # 中文界面里还剩英文
    (FLOOR_("停、暂停、继续"), WORDS_, "text === undefined ? text : read(String(text)) ?? text", "text"),        # 弹出来的框
    (FLOOR_("几种排法"), WORDS_, "attributes: true, attributeFilter: ATTRS });", "});"),                            # 悬停的说明换了内容
    (FLOOR_("几种排法"), WORDS_, "else { word(r.target); for (const n of r.addedNodes) if (n.nodeType === 1) whole(n); }", "else word(r.target);"),
    (DOWN_, WORDS_, 'if (r.type === "attributes")', 'if (r.type === "characterData") continue; else if (r.type === "attributes")'),      # 直接改了那段字的
    (FLOOR_("详情"), WORDS_, "    if (m && !(h && m === \"0\")) out.push(d || h ? `${m} 分` : s ? `${m} 分` : `${m} 分钟`);", "    if (m && !(h && m === \"0\")) out.push(`${m} m`);"),
    (FLOOR_("详情"), "layer/loft.js", "inZh(window.pillText(st, true, p))", "window.pillText(st, true, p)"),            # 画在摄像头画面上的字
    (FLOOR_("详情"), "layer/loft.js", 'live: words.say("LIVE")', 'live: "LIVE"'),
    (PRINT_("摄像头"), WIDE_, 'live: words.say("LIVE")', 'live: "LIVE"'),
    (PRINT_("开头"), "layer/print_page.py", "if (/^zh/i.test(navigator.language) && window.loftWords) return 'zh';", ""),
    (PRINT_("打印记录"), "layer/print_page.py", "  if (active === 'zh') return 'zh-CN';\\n", ""),                       # 日期
    (PRINT_("统计"), "layer/print_page.py", "const zh = active === 'zh' ?", "const zh = active === 'xx' ?"),
    (PRINT_("打印记录"), "layer/print_page.py", "(window.loftWords?.time(v.print_time || '') ?? (v.print_time || ''))", "(v.print_time || '')"),
    (PRINT_("送来的文件"), WIDE_, "v.print_time && words.time(v.print_time)", "v.print_time"),
    (DOWN_, "layer/launcher.py", 'data-for="floor"></script>\' for n in WORDS).encode()', 'data-for="print"></script>\' for n in WORDS).encode()'),
    (DOWN_, "layer/launcher.py", 'str(len(body)).encode() if k == b"content-length" else v', "v"),                    # 头里的长度没跟着改：浏览器只收一半
    (DOWN_, WORDS_, "seen(watch.takeRecords())", "seen([])"),                                                        # 网页的最后一截没看就丢了
    (FLOOR_("几种排法"), ZH_, '"{model} (LAN Mode) ⟨.card-name p, ', '"{model} (LAN Mode) ⟨'),                         # 卡片上的型号
    # 意思走样
    (FLOOR_("停、暂停、继续"), ZH_, "吗？停止后不能接着打。", "吗？停止后可以接着打。"),
    (FLOOR_("控制窗口"), ZH_, "盘吗？请先看清楚打印板是空的。", "盘吗？"),
    (FLOOR_("电源"), ZH_, "断电这次打印就结束，不能接着打。", "断电后会接着打。"),
    (PRINT_("打印记录"), ZH_, "删除这个任务吗？", "移走这个任务吗？"),
    (PRINT_("开头"), ZH_, '"Receiving the file": "正在收文件"', '"Receiving the file": "正在下载"'),
    (FLOOR_("几种排法"), ZH_, '"can\'t reach the printer; check that it is switched on and that its address is right": "连不上打印机，看看它开机没有、地址对不对"', '"can\'t reach the printer; check that it is switched on and that its address is right": "打印机坏了"'),
    (PRINT_("送来的文件"), ZH_, "文件删了就找不回来。", ""),
    (PRINT_("打印记录"), WIDE_, "/^\\S+ ([^·]+) · /", "/^Printed ([^·]+) · /"),                                        # 认时刻的那一条只认得英文
    # 译成了相反的、别的意思：照着按就按错了
    *((BOOK_, ZH_, f'"{en}": "{zh}"', f'"{en}": "{odd}"') for en, zh, odd in (
        ("Pause", "暂停", "继续"), ("Resume", "继续", "暂停"), ("Stop print", "停止打印", "接着打印"), ("Keep printing", "接着打印", "停止打印"), ("The print bed is empty and clean.", "打印板是空的，也是干净的。", "打印板上有东西。"),
        ("Cancel ⟨printer.stop⟩", "停止打印", "暂停"), ("Cancel", "取消", "确定"), ("Delete", "删除", "保存"), ("Remove ⟨settings.remove⟩", "移除", "添加"), ("Clear the print bed", "请清空打印板", "打印板已清空"), ("Done, it's clear", "已取走", "还没取走"), ("Clear all", "全部清除", "全部选中"),
        ("Nozzle", "喷嘴", "热床"), ("Bed", "热床", "喷嘴"), ("0 turns a heater off.", "填 0 就关掉加热。", "填 0 就开始加热。"), ("Stop drying", "停止烘干", "开始烘干"), ("Light switched off.", "灯关了。", "灯开了。"), ("Turn off", "断电", "通电"), ("Turn on", "通电", "断电"),
        ("{slot}: new, full spool loaded? Consumption is reset to 0.", "{slot}：装上了新的、满的料盘吗？已用量会清零。", "{slot}：装上了新的、满的料盘吗？已用量不变。"), ("The print is already paused.", "已经暂停了。", "已经在打印了。"), ("Pause: skip today's power cycle", "今天跳过断电重启", "现在就断电重启"),
        ("Offline", "离线", "空闲"), ("empty", "空", "满"), ("The printer rejected the start (code {code}).", "打印机没有接受开始打印（代码 {code}）。", "打印机接受了开始打印（代码 {code}）。"))),
    (BOOK_, ZH_, "可能已经在打印了。不要再按「开始打印」，先去看看打印机。", "没有在打印。请再按一次「开始打印」。"),
    (BOOK_, ZH_, '    "Time left": "剩余时间",\n', '    "Time left": "剩余时间",\n    "Stop now": "接着打",\n'),                       # 新来的一句，没人看过译得对不对
    (BOOK_, ZH_, '    "Time left": "剩余时间",\n', '    "Time left": "剩余时间",\n    "Pause ⟨#ctlSec⟩": "继续",\n'),               # 只在一个地方译反
    # 发出去的、交出去的跟着翻译变了；翻了用户自己的东西；英文界面变了
    (FLOOR_("添加"), WORDS_, """ if (el.localName === "option" && !el.hasAttribute("value")) el.value = el.value; """, "") ,
    (FLOOR_("详情"), "layer/loft.js", """words.on() ? ' translate="no"' : "";""", '"";'),
    *((("kept", {"floor": [name]}), WORDS_, f"'{s}'" if '"' in s else f'"{s}"', '"x-none"') for name, own in OWN.items() for s in own),
    (BOOK_, WORDS_, '"figcaption b",', '"figcaption b", "figcaption i",'),                                                    # 多了一处，没写走哪条路看得出它管用
    (("kept", {"floor": ["详情"]}), ZH_, '"Done ⟨.sheet-head button⟩"', '"Done ⟨.sheet-head⟩"'),                             # 窗口的标题是打印机的名字，可能就叫 Done
    (FLOOR_("几种排法"), "layer/loft.css", '.card.compact .card-head { flex-wrap: wrap; }\n', ''),                                # 按钮又去挤名字
    (FLOOR_("几种排法"), "layer/loft.css", '.card.compact .icon-stack > * { grid-row: 1; }\n', ''),                              # 按钮一高一低
    (FLOOR_("几种排法"), "layer/loft.css", '.card.compact .icon-stack > .icon-ph { display: none; }\n', ''),
    (FLOOR_("几种排法"), "layer/loft.css", '.card.compact .card-name h3 { white-space: normal; }\n', ''),
    (FLOOR_("几种排法"), "layer/loft.css", '[data-state="paused"]) .ring .arc {', '[data-state="paused"]) .ring .edge {'),            # 白的耗材，进度又看不出来
    (FLOOR_("几种排法"), "layer/loft.css", '[data-state="paused"]) .bar > * {', '[data-state="paused"]) .bar + b {'),
    (FLOOR_("光有名字"), ZH_, """"Drives ⟨#fbCrumbs [data-go-loc='']⟩": """, '"Drives": '),
    (FLOOR_("设置"), "layer/loft.js", '["connections", "Connections"]', '["links", "Connections"]'),                             # 设置里按中文的分类名找不到
    (FLOOR_("设置"), "layer/loft.js", "  if (words.on()) for (const [topic, name] of", "  if (!words.on()) for (const [topic, name] of"),
    # 一长串句子连在一起：要当场认完
    (BOOK_, WORDS_, "if (local) here.set(text, said); else {", "if (!local) {"),
    (BOOK_, WORDS_, "Math.min(parts.length, i + MOST)", "parts.length"),
    (FLOOR_("几种排法"), "layer/loft.js", ">Done, it's clear</button>", ">已取走</button>"),
    (PRINT_("开头"), WIDE_, 'words.put(make("h2"), "Ready to print")', 'words.put(make("h2"), "等着打的文件")'),
    # 语言当场换；没见过的句子；词表没取到
    (SWITCH_, WORDS_, '}).observe(html, { attributes: true, attributeFilter: ["lang"] });', "});"),
    (SWITCH_, WORDS_, "    return second?.text ?? null;\n", '    return second?.text ?? "";\n'),
    (SWITCH_, WIDE_, "const words = window.loftWords || {", "const words = window.loftWords || 0 && {"),
    (SWITCH_, "layer/loft.js", "const words = window.loftWords || {", "const words = window.loftWords || 0 && {"),
    # 放不下
    (FLOOR_("几种排法"), ZH_, '⟨.lc-time⟩": "{t} · {eta}"', '⟨.lc-time⟩": "大概还要再等 {t} · {eta} 才打完"'),
    (("fit", (390, 844), {"floor": ["几种排法"]}), "layer/loft.css", ".card.row .lc-time:lang(zh)", "body:lang(zh) { min-width: 500px; }\n.card.row .lc-time:lang(zh)"),
    (("fit", (2560, 1080), {"floor": ["几种排法"]}), ZH_, '⟨.lc-time⟩": "{t} · {eta}"', '⟨.lc-time⟩": "大概还要再等 {t} · {eta} 才打完"'),
    # 照真的时间开
    (("live", "floor"), "layer/launcher.py", """data-for="floor"></script>\\n' for n in FIRST + WORDS)""", """data-for="floor" defer></script>\\n' for n in FIRST + WORDS)"""),
    (("live", "print"), WORDS_, "    first.observe(document, { subtree: true, childList: true });\n", ""),
    (("live", "floor"), WORDS_, "if (from.nodeType === 11 && on()", "if (from.nodeType === 11 && !on()"),                # 重画的那一份先写成英文再改
    (("live", "floor"), WORDS_, "    const half = open(), done", "    tree(document.documentElement);\n    const half = open(), done"),
]


def caught(files: dict, chrome: str, case: tuple) -> list:
    part, name, old, new = case
    assert files[name].count(old) >= 1, f"故障注入锚点不存在：{name}: {old!r}"
    return words_errors({**files, name: files[name].replace(old, new, 1)}, chrome, part=part)


def main() -> int:
    import test_pages  # noqa: PLC0415  找浏览器的办法和它一样
    if not (chrome := test_pages.find_chrome()):
        print("no Chromium: only the word list was checked, not the pages")
    errs = words_errors({n: (ROOT / n).read_text(encoding="utf-8") for n in OURS}, chrome, None if chrome else ("book",))
    print("\n".join("✗ " + e for e in errs) or "OK 两页的中文")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
