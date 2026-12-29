"""「切片」页（PancakeSlicer）的 Send 把切好的 G-code 送到这里，变成「打印」页里的一个待打印文件。

PancakeSlicer 不会控制原厂固件的 Kobra S1，它只认 OctoPrint 之类的打印主机。这里照 OctoPrint 的接口收文件，
写成「打印」页自己的任务目录。★ 只收文件，从不启动打印：选料盘、确认热床清空、开始打印都在「打印」页上由人来点。

  GET  /api/version  /api/job  /api/printer  /api/settings   PancakeSlicer 测连接、看状态时问的
  POST /api/files/local                                       收一个 G-code（multipart：print、file）

/api/job 的 state 回空串：PancakeSlicer 读成「忙」，页面上的 Print 按钮就是灰的，只剩 Upload only。
万一还是收到 print=true，回 409 并说明去哪里点。
它不对外开端口，连得进来的只有 PancakeSlicer 和站点两个容器（compose.yaml 的 slicing 那张网），所以不核 API key；
它里面写的是「切片」页上选的哪台打印机（setup.py 填的），「打印」页照着先选好那一台。
"""
import contextlib
import json
import os
import pathlib
import re
import secrets
import shutil
import time

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

JOBS = pathlib.Path(os.environ.get("DATA_DIR", "/data")) / "jobs"
MAX_BYTES = int(os.environ.get("MAX_UPLOAD_MB", "200")) * 1024 * 1024
ROOM = 1 << 30  # 磁盘至少还要剩这么多（字节）
MODEL = "Anycubic Kobra S1"
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")  # 账号名或程序名
NOZZLE = "0.4"  # 只支持 0.4 的喷嘴


class Refused(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def comments(path):
    """G-code 开头与结尾的注释。切片软件把用料与时间写在这两处，配置块在结尾，可能很长。"""
    size = path.stat().st_size
    with path.open("rb") as f:
        head = f.read(200_000)
        f.seek(max(len(head), size - 600_000))
        return (head + b"\n" + f.read()).decode("utf-8", "replace")


def value(text, key):
    m = re.search(rf"^;\s*{key}\s*[=:]\s*(.+?)\s*$", text, re.M)
    return m.group(1).strip('"') if m else ""


def parts(text, key, sep):
    return [x.strip().strip('"') for x in value(text, key).split(sep)] if value(text, key) else []


def curved(path, text):
    """是不是曲面层。原厂机头的外形没有量过，喷嘴一边挤出一边往下走时，机头可能刮到已经打好的部分。
    先看配置，再看每一步动作：只给某一个零件打开曲面时，配置里看不出来。
    平的 G-code 只在不挤出时下降；花瓶模式与斜接缝边挤出边上升，不算。"""
    if value(text, "nonplanar_mode") not in ("", "off") or value(text, "zaa_enabled") == "1":
        return True
    height = 0.0
    with path.open("rb") as f:
        for line in f:
            z = HEIGHT.match(line)
            if z:
                now = float(z.group(1))
                if now < height - 0.01 and PRINTS.match(line):
                    return True
                height = now
    return False


HEIGHT = re.compile(rb"G[0-3] [^;]*?Z(-?\d*\.?\d+)")
PRINTS = re.compile(rb"G[1-3] (?=[^;]*[XY])[^;]*E\.?\d")  # 横着走并且在挤出（E 是正的）


def describe(path):
    """从 G-code 里读出「打印」页要的那些数。可能撞机或打坏的拒收：别的机型、别的喷嘴、曲面层。"""
    text = comments(path)
    printer = value(text, "printer_model")
    if printer != MODEL:
        raise Refused(415, f"This G-code is for {printer or 'an unknown printer'}, not for the {MODEL}. "
                           f"Choose the {MODEL} in the slicer and slice again.")
    nozzles = set(parts(text, "nozzle_diameter", ","))
    if nozzles != {NOZZLE}:
        raise Refused(415, f"This G-code is for a {', '.join(sorted(nozzles)) or 'unknown'} mm nozzle, but the printers have {NOZZLE} mm. "
                           f"Choose the {NOZZLE} mm nozzle in the slicer and slice again.")
    if curved(path, text):
        raise Refused(415, "This G-code has curved layers, and the print head could hit the model. "
                           "In the slicer set Slicing method to Flat layers (also for single objects) and slice again.")
    grams = [float(x) if re.fullmatch(r"[\d.]+", x) else 0.0 for x in parts(text, r"filament used \[g\]", ",")]
    kinds, colors = parts(text, "filament_type", ";"), parts(text, "filament_colour", ";")
    pick = lambda xs, i, other: xs[i] if i < len(xs) and xs[i] else other  # noqa: E731
    filaments = [{"index": i, "type": pick(kinds, i, "PLA"), "color": pick(colors, i, "#808080")[:7], "grams": f"{g:.2f}"}
                 for i, g in enumerate(grams) if g > 0]
    if not filaments:
        raise Refused(415, "This G-code uses no filament.")
    values = {"print_time": value(text, r"estimated printing time \(normal mode\)"),
              "filament_g": f"{sum(grams):.2f}",
              "layers": value(text, "total layer number") or value(text, "total layers count"),
              "color_changes": value(text, "total filament change")}
    return {"quality": value(text, "print_settings_id"), "material": pick(parts(text, "filament_settings_id", ";"), filaments[0]["index"], ""),
            "values": {k: v for k, v in values.items() if v}, "filaments": filaments}


def project():
    """这个文件出自哪个切片项目：页面在按下 Send 时先写好（print_page.py 的 /api/projects），用一次就删。放久了的不算。"""
    note = JOBS.parent / "next-project.txt"
    with contextlib.suppress(OSError):
        fresh, name = time.time() - note.stat().st_mtime < 900, note.read_text(encoding="utf-8")
        note.unlink()
        return name if fresh else None
    return None


def sender():
    """这个文件是谁送来的：PrintFloor 在转发 Send 之前写好（print_page.py 的 /api/sender），用一次就删。放久了的不算。"""
    note = JOBS.parent / "next-sender.txt"
    with contextlib.suppress(OSError):
        fresh, name = time.time() - note.stat().st_mtime < 300, note.read_text(encoding="utf-8").strip()
        note.unlink()
        return name if fresh and NAME.fullmatch(name) else None
    return None


def store(source, name, target=None, by=None):
    """建任务目录。job.json 最后写：「打印」页见到它才当这个任务存在。送来的文件一直留着，由人在「打印」页上删。"""
    came_from = project()
    stem = re.sub(r"[^\w\-. ()+]", "_", pathlib.PurePath(name or "").name).strip(". ") or "model"
    stem = re.sub(r"\.(gcode|gco|g)$", "", stem, flags=re.I)[:80] or "model"
    job = JOBS / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    job.mkdir(parents=True)
    try:
        gcode = job / "plate_1.gcode"
        with gcode.open("wb") as out:
            shutil.copyfileobj(source, out, 1 << 20)
        info = {"job": job.name, "time": time.strftime("%Y-%m-%d %H:%M"), "model": f"{stem}.gcode",
                "scale": 100, "rotation": 0, "copies": 1, "duration_s": 0, **describe(gcode), "file": f"{stem}.gcode",
                "printed": [], "scaled_down": None, "supports": "", "cleaned": None, "colors": None, "project": came_from, "target": target, "sent_by": by}
        if info["file"] != gcode.name:
            os.link(gcode, job / info["file"])  # 「打印」页的下载按这个名字找
        tmp = job / "job.json.tmp"
        tmp.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        tmp.replace(job / "job.json")
    except BaseException:
        shutil.rmtree(job, ignore_errors=True)
        raise
    return info


def answer(code, message):
    return JSONResponse({"error": message}, code)


async def upload(request):
    # 是谁送的：一张留好的条子。这次上传就算下面被拒，条子也在这里用掉：它不能落到下一个人的文件上
    by = await run_in_threadpool(sender)
    size = request.headers.get("content-length") or ""
    if not size.isdigit():  # 不报大小的上传（chunked）没法先挡住
        return answer(411, "The upload must state its size.")
    if int(size) > MAX_BYTES:
        return answer(413, f"The file is larger than {MAX_BYTES >> 20} MB.")
    if shutil.disk_usage(JOBS.parent).free < int(size) * 2 + ROOM:
        return answer(507, "The disk is full. Delete old files on the Print tab, then send again.")
    form = await request.form()
    try:
        file = form.get("file")
        if not hasattr(file, "file"):
            return answer(400, "No file in the request.")
        if str(form.get("print", "")).lower() == "true":
            return answer(409, "The slicer page can't start a print. Use \"Upload only\", then start it on the Print tab.")
        key = request.headers.get("x-api-key") or ""
        info = await run_in_threadpool(store, file.file, file.filename, key if re.fullmatch(r"(?!none$)[a-z0-9]+(-[a-z0-9]+)*", key) else None, by)
    except Refused as e:
        return answer(e.code, e.message)
    finally:
        await form.close()
    print("handed over", info["job"], info["model"], info["values"].get("print_time", "?"), flush=True)
    return JSONResponse({"files": {"local": {"name": info["model"], "path": info["job"], "origin": "local"}}, "done": True}, 201)


def says(body):
    async def reply(_request):
        return JSONResponse(body)
    return reply


app = Starlette(routes=[
    Route("/api/version", says({"api": "0.1", "server": "1.10.0", "text": "OctoPrint 1.10.0 (hand-over to the Print tab)"})),
    Route("/api/job", says({"job": {"file": {"name": None}}, "progress": {"completion": None, "printTimeLeft": None}, "state": ""})),
    Route("/api/printer", says({"temperature": {}, "state": {"text": "", "flags": {}}})),
    Route("/api/settings", says({"webcam": {"streamUrl": "", "snapshotUrl": ""}})),
    Route("/api/files/local", upload, methods=["POST"]),
])

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8081, access_log=False)
