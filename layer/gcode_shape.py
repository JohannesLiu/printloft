"""从 G-code 里读出零件的样子：每层外墙的轮廓线，给「总览」和「打印」页画图用（浏览器里由 loft-shape.js 画）。

打印机的局域网协议不给缩略图，所以图只能从文件里来。只认 Orca 一系的注释（两个切片页出的都是）：
  ;LAYER_CHANGE   ;Z:<高度>   ;TYPE:Outer wall / Overhang wall
坐标以 0.1 毫米为单位取整，每条线只存起点与相邻两点的差：一个 4.7 MB 的文件压缩后是几十 KB。
"""
import gzip
import json
import os
import re
import tempfile
import threading
import zipfile

VERSION = 1
MOST_LAYERS, MOST_POINTS = 160, 40_000
WALLS = (b"Outer wall", b"Overhang wall")
NUMBERS = re.compile(rb"([XYE])(-?\d*\.?\d+)")
ONE = threading.Lock()  # 大文件要读好几秒，一次只读一个


def lines(path):
    """逐行读；.gcode.3mf 是 zip，里面第一个 .gcode 才是。"""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            name = next((n for n in sorted(z.namelist()) if n.endswith(".gcode")), None)
            if not name:
                raise ValueError("no G-code in this file")
            with z.open(name) as f:
                yield from f
    else:
        with open(path, "rb") as f:
            yield from f


def thin(points, off):
    """去掉离直线不到 off 的中间点（Douglas–Peucker）。"""
    keep, todo = {0, len(points) - 1}, [(0, len(points) - 1)]
    while todo:
        a, b = todo.pop()
        (ax, ay), (bx, by) = points[a], points[b]
        dx, dy = bx - ax, by - ay
        long, far, at = (dx * dx + dy * dy) ** 0.5, off, None
        for i in range(a + 1, b):
            x, y = points[i][0] - ax, points[i][1] - ay
            away = abs(x * dy - y * dx) / long if long else (x * x + y * y) ** 0.5
            if away > far:
                far, at = away, i
        if at is not None:
            keep.add(at)
            todo += [(a, at), (at, b)]
    return [points[i] for i in sorted(keep)]


def read(path):
    total = sum(1 for line in lines(path) if line.startswith(b";LAYER_CHANGE"))
    wanted = {round(1 + i * (total - 1) / (MOST_LAYERS - 1)) for i in range(MOST_LAYERS)} if total > MOST_LAYERS else set(range(1, total + 1))
    layers, layer, line, number, tool, wall, absolute, x, y, e = [], None, [], 0, 0, False, False, 0.0, 0.0, 0.0

    def end():
        nonlocal line
        if layer is not None and len(line) > 2:
            layer["loops"].append((tool, line))
        line = []

    for raw in lines(path):
        head = raw[:1]
        if head == b";":
            if raw.startswith(b";LAYER_CHANGE"):
                end()
                number, wall = number + 1, False
                layer = {"n": number, "z": 0.0, "loops": []} if number in wanted else None
                if layer:
                    layers.append(layer)
            elif raw.startswith(b";Z:") and layer:
                layer["z"] = float(raw[3:])
            elif raw.startswith(b";TYPE:"):
                end()
                wall = raw[6:].strip() in WALLS
        elif head == b"T" and raw[1:2].isdigit():
            end()
            tool = int(re.match(rb"T(\d+)", raw).group(1))
        elif raw.startswith((b"M82", b"M83")):
            absolute = raw.startswith(b"M82")
        elif raw.startswith(b"G92"):
            e = 0.0
        elif layer and raw[:3] in (b"G0 ", b"G1 ", b"G2 ", b"G3 "):
            now = {k: float(v) for k, v in NUMBERS.findall(raw.split(b";", 1)[0])}
            to = now.get(b"X", x), now.get(b"Y", y)
            amount = now.get(b"E", e if absolute else 0.0) - (e if absolute else 0.0)
            e = now.get(b"E", e)
            if wall and amount > 0 and to != (x, y):
                line = line or [(x, y)]
                line.append(to)
            elif to != (x, y):
                end()
            x, y = to
    end()
    return total, [one for one in layers if one["loops"]]


def shape(path):
    total, layers = read(path)
    if not layers:
        raise ValueError("no outer walls in this file")
    off = 0.06
    while True:
        thinned = [[(tool, thin(line, off)) for tool, line in one["loops"]] for one in layers]
        if off > 1 or sum(len(line) for loops in thinned for _, line in loops) <= MOST_POINTS:
            break
        off *= 2
    points = [p for loops in thinned for _, line in loops for p in line]
    low, high = [min(p[i] for p in points) for i in (0, 1)], [max(p[i] for p in points) for i in (0, 1)]

    def packed(line):
        whole = [(round((px - low[0]) * 10), round((py - low[1]) * 10)) for px, py in line]
        out = list(whole[0])
        for a, b in zip(whole, whole[1:]):
            if a != b:
                out += [b[0] - a[0], b[1] - a[1]]
        return out
    return {"version": VERSION, "total": total, "size": [round(high[0] - low[0], 1), round(high[1] - low[1], 1), layers[-1]["z"]],
            "layers": [{"n": one["n"], "z": one["z"], "loops": [[tool, packed(line)] for tool, line in loops]}
                       for one, loops in zip(layers, thinned)]}


def cached(path, folder):
    """压缩好的 JSON。第一次要读一遍文件，之后直接取存好的；读不出来的也记下，不反复读。"""
    saved = os.path.join(folder, f"shape-{VERSION}.json.gz")
    with ONE:
        if not os.path.exists(saved):
            try:
                body = shape(path)
            except (ValueError, StopIteration, zipfile.BadZipFile) as why:
                body = {"version": VERSION, "error": str(why) or "no G-code in this file"}
            fd, new = tempfile.mkstemp(dir=folder)
            with os.fdopen(fd, "wb") as out:
                out.write(gzip.compress(json.dumps(body, separators=(",", ":")).encode()))
            os.replace(new, saved)
        with open(saved, "rb") as f:
            return f.read()
