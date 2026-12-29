"""A pretend Kobra S1, so that you can try the site without a printer, and so that the tests have something to talk to.

It speaks the parts of the printer's LAN protocol that the site uses: the login on port 18910, reports and commands over MQTT with
TLS on port 9883, file upload, and a camera stream on port 18088. Nothing is heated and nothing moves. It follows what the two
upstream projects expect; it is not a recording of a real printer, so passing here does not prove that a real one behaves the same.

  FAKE_NAME     what the printer calls itself        (Kobra S1)
  FAKE_SLOTS    spool slots of its ACE, 0 = no ACE   (0)
  FAKE_SPEED    how many times faster than real      (60: one minute of printing takes one second)

Needs the packages "cryptography" and "av"; both are in the PrintFloor image. Without "av" it runs without a camera.
"""
import base64
import contextlib
import datetime
import hashlib
import http.server
import json
import math
import os
import re
import secrets
import socket
import socketserver
import ssl
import struct
import tempfile
import threading
import time
import urllib.parse

INFO_PORT, MQTT_PORT, CAMERA_PORT = 18910, 9883, 18088
MODEL = "20025"
TOPIC = "anycubic/anycubicCloud/v1"
SPOOLS = [("PLA", [226, 88, 34]), ("PLA", [245, 245, 240]), ("PLA", [38, 92, 168]), ("PETG", [40, 40, 44])]
PREPARE = ((4, "downloading", 3), (6, "preheating", 5), (9, "auto_leveling", 6))  # print_status, state, real seconds


def seconds_in(text):
    """'1h 2m 3s' -> 3723."""
    return sum(int(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit] for n, unit in re.findall(r"(\d+)\s*([dhms])", text))


def read_gcode(data):
    """Print time, layers and metres of filament, from the comments a slicer writes."""
    text = data[:200_000].decode("utf-8", "replace") + "\n" + data[-600_000:].decode("utf-8", "replace")

    def value(key):
        got = re.search(rf"(?m)^;\s*{key}\s*[=:]\s*(.+?)\s*$", text)
        return got[1] if got else ""
    layers, used = value("total layer number") or value("total layers count"), re.findall(r"[\d.]+", value(r"filament used \[mm\]"))
    return {"seconds": seconds_in(value(r"estimated printing time \(normal mode\)")) or 1800, "layers": int(layers) if layers.isdigit() else 100,
            "mm": sum(float(x) for x in used) or 3000.0}


class Machine:
    """What the printer is doing. Time runs FAKE_SPEED times faster while it prints."""

    def __init__(self, name, slots, speed):
        self.name, self.speed, self.lock = name, speed, threading.RLock()
        self.token, self.user, self.password = secrets.token_hex(16), secrets.token_hex(6), secrets.token_hex(12)
        self.device, self.serial = hashlib.md5(b"device " + name.encode()).hexdigest(), "FAKE" + hashlib.md5(name.encode()).hexdigest()[:10].upper()
        self.files, self.job, self.last, self.left_on = {}, None, None, 0.0
        self.light, self.mode, self.fans, self.targets, self.temps = 1, 2, {"part": 0, "aux": 0}, {"nozzle": 0, "bed": 0}, {"nozzle": 24.0, "bed": 23.0}
        self.boxes = [{"id": n // 4, "slots": min(4, slots - n), "drying": None} for n in range(0, slots, 4)]
        self.loaded, self.told, self.ticked = 0 if slots else -1, "free", time.monotonic()

    def step(self):
        """Move on to now."""
        with self.lock:
            now = time.monotonic()
            gone, self.ticked = now - self.ticked, now
            for k in self.temps:
                goal = self.targets[k] or 23.0
                self.temps[k] += (goal - self.temps[k]) * (1 - math.exp(-gone / 2))
            for box in self.boxes:
                if box["drying"] and now >= box["drying"]["until"]:
                    box["drying"] = None
            job = self.job
            if not job or job["paused"]:
                return
            job["real"] += gone
            if job["real"] < sum(s for _, _, s in PREPARE):
                return
            self.fans["part"] = self.fans["part"] or 80
            job["done"] += gone * self.speed * {1: 0.6, 2: 1.0, 3: 1.4}[self.mode]
            if job["done"] >= job["seconds"]:
                self.end("finished")

    def phase(self):
        at = self.job["real"]
        for number, word, takes in PREPARE:
            if at < takes:
                return number, word
            at -= takes
        return 1, "printing"

    def start(self, data):
        name = str(data.get("filename") or "")
        with self.lock:
            if self.job or name not in self.files:
                return 10112 if self.job else 10113
            self.job = {"filename": name, "taskid": str(data.get("taskid") or "1"), "real": 0.0, "done": 0.0, "paused": False, **self.files[name]}
            picked = (data.get("ams_settings") or {}).get("ams_box_mapping") or []
            if picked and self.boxes:
                self.loaded = int(picked[0].get("ams_index") or 0)
            self.targets, self.mode = {"nozzle": 220, "bed": 60}, 2
            return 200

    def end(self, word):
        with self.lock:
            self.last, self.left_on = {**self.project(), "state": word, "print_status": 2}, self.share()
            self.job, self.targets, self.fans = None, {"nozzle": 0, "bed": 0}, {"part": 0, "aux": 0}

    def share(self):
        """How much of the part stands on the plate. It stays there after the end, until the next print starts."""
        return min(self.job["done"] / self.job["seconds"], 1.0) if self.job else self.left_on

    def project(self):
        job, (number, word), share = self.job, self.phase(), self.share()
        ready = number == 1
        return {"taskid": job["taskid"], "filename": job["filename"], "progress": int(share * 100), "curr_layer": max(1, int(share * job["layers"])) if ready else 0,
                "total_layers": job["layers"] if ready else 0, "print_time": int(job["done"] / 60), "remain_time": math.ceil((job["seconds"] - job["done"]) / 60) if ready else 0,
                "supplies_usage": round(job["mm"] * share), "print_status": number, "pause": int(job["paused"]), "state": "paused" if job["paused"] else word,
                "print_speed_mode": self.mode}

    def temp(self):
        return {"curr_nozzle_temp": round(self.temps["nozzle"]), "target_nozzle_temp": self.targets["nozzle"], "curr_hotbed_temp": round(self.temps["bed"]),
                "target_hotbed_temp": self.targets["bed"], "curr_chamber_temp": 0, "target_chamber_temp": 0}

    def ace(self):
        now = time.monotonic()
        return [{"id": box["id"], "model_id": 40001, "status": 1, "temp": 27, "humidity": 31, "loaded_slot": self.loaded - box["id"] * 4 if self.loaded // 4 == box["id"] else -1,
                 "drying_status": {"status": int(bool(box["drying"])), **({"target_temp": box["drying"]["temp"], "remain_time": max(1, math.ceil((box["drying"]["until"] - now) / 60))}
                                                                          if box["drying"] else {"target_temp": 0, "remain_time": 0})},
                 "slots": [{"index": n, "type": SPOOLS[n % 4][0], "sku": "", "color": SPOOLS[n % 4][1], "status": 5, "edit_status": 1} for n in range(box["slots"])]}
                for box in self.boxes]

    def info(self, host):
        project = self.project() if self.job else None
        return {"printerName": self.name, "model": "Anycubic Kobra S1", "modelId": MODEL, "version": "2.7.2.7", "state": "busy" if project else "free", "project": project,
                "last_project": self.last, "temp": self.temp(), "fan_speed_pct": self.fans["part"], "aux_fan_speed_pct": self.fans["aux"], "box_fan_level": 0,
                "print_speed_mode": self.mode, "features": {"camera_timelapse_support": False},
                "urls": {"rtspUrl": f"http://{host}:{CAMERA_PORT}/flv", "fileUploadurl": f"http://{host}:{INFO_PORT}/gcode_upload"}}

    def handle(self, kind, action, data, host):
        """One message -> (code, state, data) of the answer."""
        self.step()
        data = data if isinstance(data, dict) else {}
        with self.lock:
            if kind == "info":
                return 200, "done", self.info(host)
            if kind == "tempature":
                if action == "set":
                    for key, name in (("nozzle", "target_nozzle_temp"), ("bed", "target_hotbed_temp")):
                        self.targets[key] = int(data.get(name) or 0)
                return 200, "done", self.temp()
            if kind == "fan":
                self.fans["part"], self.fans["aux"] = (int(data.get(k, old)) for k, old in (("fan_speed_pct", self.fans["part"]), ("aux_fan_speed_pct", self.fans["aux"])))
                return 200, "done", {"fan_speed_pct": self.fans["part"], "aux_fan_speed_pct": self.fans["aux"], "box_fan_level": 0}
            if kind == "light":
                if action == "control":
                    self.light = int(bool(data.get("status")))
                one = {"type": 2, "status": self.light, "brightness": 100 * self.light}
                return 200, "done", one if action == "control" else {"lights": [one]}
            if kind == "multiColorBox":
                for want in data.get("multi_color_box") or [] if action == "setDry" else []:
                    dry = want.get("drying_status") or {}
                    for box in self.boxes:
                        if box["id"] == want.get("id"):
                            box["drying"] = {"temp": dry.get("target_temp"), "until": time.monotonic() + 60 * int(dry.get("duration") or 0)} if dry.get("status") else None
                return 200, "done", {"multi_color_box": self.ace()}
            if kind == "print" and action == "start":
                code = self.start(data)
                return code, "done" if code == 200 else "failed", {"taskid": str(data.get("taskid") or "")}
            if kind == "print" and action in ("pause", "resume", "stop"):
                if not self.job:
                    return 10114, "failed", {}
                if action == "stop":
                    self.end("stoped")  # the printer's own spelling
                else:
                    self.job["paused"] = action == "pause"
                return 200, "done", {}
            if kind == "print" and action == "update":
                mode = (data.get("settings") or {}).get("print_speed_mode")
                self.mode = mode if mode in (1, 2, 3) else self.mode
                return 200, "done", {}
            return 200, "done", {}


# ---------------------------------------------------------------- port 18910: login and upload
def locked(plain, token, iv):
    """AES-128-CBC with PKCS7, the way the printer hands out its broker login."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    pad = padding.PKCS7(128).padder()
    box = Cipher(algorithms.AES(token[16:32].encode()), modes.CBC(iv[:16].encode())).encryptor()
    return base64.b64encode(box.update(pad.update(plain) + pad.finalize()) + box.finalize()).decode()


class Http(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def say(self, body, status=200):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        me, host = self.server.machine, self.connection.getsockname()[0]
        if self.path != "/info":
            return self.say({"code": 404}, 404)
        self.say({"ctrlType": "lan", "modelId": MODEL, "modelName": "Anycubic Kobra S1", "deviceName": me.name, "cn": me.serial, "token": me.token,
                  "ctrlInfoUrl": f"http://{host}:{INFO_PORT}/ctrl", "fileUploadurl": f"http://{host}:{INFO_PORT}/gcode_upload"})

    def do_POST(self):  # noqa: N802
        me, (path, _, query) = self.server.machine, self.path.partition("?")
        size = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(size)
        if path == "/ctrl":
            ask = dict(urllib.parse.parse_qsl(query))
            want = hashlib.md5((hashlib.md5(me.token[:16].encode()).hexdigest() + ask.get("ts", "") + ask.get("nonce", "")).encode()).hexdigest()
            if ask.get("sign") != want:
                return self.say({"code": 403, "message": "bad sign"})
            iv, login = secrets.token_hex(16), {"broker": f"mqtts://{self.connection.getsockname()[0]}:{MQTT_PORT}", "username": me.user, "password": me.password, "deviceId": me.device}
            return self.say({"code": 200, "data": {"info": locked(json.dumps(login).encode(), me.token, iv), "token": iv}})
        if path == "/gcode_upload":
            mark = re.search(r"boundary=([^\s;]+)", self.headers.get("Content-Type") or "")
            for part in body.split(b"--" + mark[1].encode()) if mark else []:
                head, _, data = part.partition(b"\r\n\r\n")
                name = re.search(rb'name="gcode"; filename="([^"]+)"', head)
                if name:
                    me.files[name[1].decode("utf-8", "replace")] = read_gcode(data[:-2])
                    return self.say({"code": 200})
            return self.say({"code": 400})
        self.say({"code": 404}, 404)


# ---------------------------------------------------------------- port 9883: a very small MQTT 3.1.1 broker
def packet(kind, body=b""):
    size, head = len(body), bytes([kind])
    while True:
        size, low = size >> 7, size & 127
        head += bytes([low | (128 if size else 0)])
        if not size:
            return head + body


def text(raw, at=0):
    size = struct.unpack_from(">H", raw, at)[0]
    return raw[at + 2:at + 2 + size], at + 2 + size


class Mqtt(socketserver.StreamRequestHandler):
    def setup(self):
        self.request.settimeout(180)
        self.request = self.server.tls.wrap_socket(self.request, server_side=True)
        super().setup()

    def one(self):
        head, size, shift = self.rfile.read(1), 0, 0
        while head:
            got = self.rfile.read(1)
            if not got:
                break
            size, shift = size | (got[0] & 127) << shift, shift + 7
            if got[0] < 128:
                return head[0], self.rfile.read(size)
        raise ConnectionError("closed")

    def send(self, raw):
        with self.turn:
            self.request.sendall(raw)

    def handle(self):
        me, self.turn, host = self.server.machine, threading.Lock(), self.request.getsockname()[0]
        with contextlib.suppress(OSError, ConnectionError, ValueError, struct.error, IndexError):
            _, body = self.one()
            _, at = text(body)
            flags, at = body[at + 1], at + 4
            _, at = text(body, at)
            if flags & 4:  # a last will: topic and message
                _, at = text(body, at)
                _, at = text(body, at)
            user, at = text(body, at)
            password, at = text(body, at)
            fine = (user.decode(), password.decode()) == (me.user, me.password)
            self.send(packet(0x20, bytes([0, 0 if fine else 5])))
            while fine:
                kind, body = self.one()
                if kind >> 4 == 8:
                    self.server.clients.add(self)
                    self.send(packet(0x90, body[:2] + b"\0"))
                elif kind >> 4 == 12:
                    self.send(packet(0xD0))
                elif kind >> 4 == 14:
                    break
                elif kind >> 4 == 3:
                    topic, at = text(body)
                    if kind & 6:
                        self.send(packet(0x40, body[at:at + 2]))
                        at += 2
                    self.answer(topic.decode(), json.loads(body[at:]), host)

    def answer(self, topic, said, host):
        me, kind = self.server.machine, topic.rsplit("/", 1)[-1]
        if not topic.startswith(f"{TOPIC}/web/printer/{MODEL}/{me.device}/"):
            return
        code, state, data = me.handle(kind, said.get("action"), said.get("data"), host)
        self.server.tell(kind, {"type": kind, "action": said.get("action"), "msgid": said.get("msgid"), "timestamp": int(time.time() * 1000), "code": code,
                                "msg": "done" if code == 200 else "refused", "state": state, "data": data})
        if kind == "print":
            self.server.tell("info", {"type": "info", "action": "report", "msgid": secrets.token_hex(8), "timestamp": int(time.time() * 1000), "code": 200, "state": "done",
                                      "data": me.handle("info", "query", None, host)[2]})

    def finish(self):
        self.server.clients.discard(self)
        with contextlib.suppress(OSError):
            super().finish()


class Broker(socketserver.ThreadingTCPServer):
    allow_reuse_address = daemon_threads = True

    def __init__(self, machine):
        super().__init__(("", MQTT_PORT), Mqtt)
        self.machine, self.clients, self.tls = machine, set(), tls()

    def handle_error(self, *_):
        pass

    def tell(self, kind, said):
        topic = f"{TOPIC}/printer/public/{MODEL}/{self.machine.device}/{kind}/report".encode()
        raw = packet(0x30, struct.pack(">H", len(topic)) + topic + json.dumps(said).encode())
        for client in list(self.clients):
            with contextlib.suppress(OSError):
                client.send(raw)


def tls():
    """A self-signed certificate made at start, like the printer's own."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key, name = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "fake-printer")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=3650)).sign(key, hashes.SHA256()))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.NamedTemporaryFile(suffix=".pem") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()) + cert.public_bytes(serialization.Encoding.PEM))
        f.flush()
        ctx.load_cert_chain(f.name)
    return ctx


# ---------------------------------------------------------------- port 18088: the camera, a drawn picture
WIDE, HIGH, RATE = 640, 360, 10
VASE = [46, 52, 57, 60, 61, 60, 57, 52, 46, 40, 35, 32, 31, 32, 35, 39, 43, 46]  # half its width, from the plate up


def picture(share, busy, light, at):
    """One frame as three planes (Y, U, V): the chamber, the plate, the part so far and the print head."""
    dim = 1.0 if light else 0.35
    luma, blue, red = (bytearray([v]) * n for v, n in ((int(44 * dim) + 12, WIDE * HIGH), (130, WIDE * HIGH // 4), (126, WIDE * HIGH // 4)))

    def box(left, top, right, bottom, y, u=128, v=128):
        left, right, top, bottom = max(0, int(left)), min(WIDE, int(right)), max(0, int(top)), min(HIGH, int(bottom))
        for row in range(top, bottom):
            luma[row * WIDE + left:row * WIDE + right] = bytes([int(y * dim)]) * max(0, right - left)
        for row in range(top // 2, bottom // 2):
            a, b = row * WIDE // 2 + left // 2, row * WIDE // 2 + right // 2
            blue[a:b], red[a:b] = bytes([u]) * max(0, b - a), bytes([v]) * max(0, b - a)
    for row in range(240, 330, 2):  # the plate, seen from the front
        lean = (330 - row) * 0.6
        box(90 + lean, row, 550 - lean, row + 2, 96 if row % 18 else 118, 124, 134)
    tall, base = 170, 296
    top = base - int(tall * share)
    for row in range(top, base, 2):
        half = VASE[min(len(VASE) - 1, (base - row) * len(VASE) // tall)]
        box(320 - half, row, 320 + half, row + 2, 150 if row % 6 else 132, 84, 190)
    x = 320 + (math.sin(at * 2.2) * 38 if busy else -190)
    y = min(top, base) - 6 if busy else 60
    box(0, y - 44, WIDE, y - 36, 170)
    box(x - 26, y - 62, x + 26, y - 14, 206)
    box(x - 5, y - 14, x + 5, y, 190, 118, 142)
    return bytes(luma), bytes(blue), bytes(red)


class Camera(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):  # noqa: N802
        try:
            import av
        except ImportError:
            return self.send_error(503)
        if self.path != "/flv":
            return self.send_error(404)
        me = self.server.machine
        self.send_response(200)
        self.send_header("Content-Type", "video/x-flv")
        self.end_headers()
        with contextlib.suppress(OSError, av.error.FFmpegError), av.open(_Out(self.wfile), "w", format="flv", options={"flvflags": "no_duration_filesize"}) as out:
            stream = out.add_stream("libx264", rate=RATE, options={"preset": "veryfast", "tune": "zerolatency", "profile": "baseline", "g": str(RATE), "crf": "24"})
            stream.codec_context.width, stream.codec_context.height, stream.codec_context.pix_fmt = WIDE, HIGH, "yuv420p"
            began = time.monotonic()
            for n in range(RATE * 3600):
                me.step()
                planes = picture(me.share(), bool(me.job) and not me.job["paused"] and me.phase()[0] == 1, me.light, n / RATE)
                frame = av.VideoFrame(WIDE, HIGH, "yuv420p")
                for plane, raw in zip(frame.planes, planes):
                    line, pitch = WIDE if len(raw) == WIDE * HIGH else WIDE // 2, plane.line_size
                    plane.update(raw if pitch == line else b"".join(raw[a:a + line].ljust(pitch, b"\0") for a in range(0, len(raw), line)))
                frame.pts = n
                for pack in stream.encode(frame):
                    out.mux(pack)
                time.sleep(max(0, began + (n + 1) / RATE - time.monotonic()))


class _Out:
    """Only write: the stream cannot be rewound."""

    def __init__(self, sink):
        self.sink = sink

    def write(self, data):
        self.sink.write(data)
        self.sink.flush()
        return len(data)


class Web(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, *_):
        pass


def serve(name="Kobra S1", slots=0, speed=60.0):
    """Starts all three ports in the background and returns the machine."""
    machine = Machine(name, slots, speed)
    servers = [Web(("", INFO_PORT), Http), Web(("", CAMERA_PORT), Camera), Broker(machine)]
    for server in servers:
        server.machine = machine
        threading.Thread(target=server.serve_forever, daemon=True).start()
    return machine


if __name__ == "__main__":
    serve(os.environ.get("FAKE_NAME") or "Kobra S1", int(os.environ.get("FAKE_SLOTS") or 0), float(os.environ.get("FAKE_SPEED") or 60))
    print(f"fake printer on {socket.gethostname()}: ports {INFO_PORT}, {MQTT_PORT}, {CAMERA_PORT}", flush=True)
    threading.Event().wait()
