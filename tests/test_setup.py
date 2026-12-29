#!/usr/bin/env python3
"""The parts around the layer: .env.example, compose.yaml, setup/ and demo/. Offline, standard library only.

    python3 tests/test_setup.py [--quick | --all]

setup.py really runs, against one small pretend server that answers for the three apps. Afterwards the files are broken on
purpose, one place at a time (CASES), and every fault has to be noticed; --quick leaves that out.
"""
from __future__ import annotations

import ast
import concurrent.futures
import contextlib
import copy
import http.server
import io
import json
import os
import pathlib
import re
import stat
import sys
import tempfile
import threading
import types
import urllib.parse

import fetch_upstream

ROOT = pathlib.Path(__file__).resolve().parent.parent
FILES = ("compose.yaml", ".env.example", "setup/setup.py", "setup/keys.py", "setup/slicer.json", "demo/compose.yaml", "demo/fake_printer.py", "layer/launcher.py", "layer/print_page.py", "layer/farm.py", "layer/api_v1.py")
PASSWORD = "pl&nted p@ss/word%"
KEY, GATE = "s" * 64, "g" * 64


def load() -> dict:
    return {name: (ROOT / name).read_text(encoding="utf-8") for name in FILES}


def run(text, name):
    mod = types.ModuleType(name)
    mod.__file__ = str(ROOT / "setup" / f"{name}.py")
    exec(compile(text, f"{name}.py", "exec"), mod.__dict__)  # noqa: S102
    return mod


class Apps(http.server.BaseHTTPRequestHandler):
    """Answers for the site, the Print tab and the slicer. Keeps what it is given, like the real ones."""
    state = None  # filled in by start()
    protocol_version = "HTTP/1.1"

    def log_message(self, *_a):
        pass

    def reply(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_any(self):
        s, path, method = self.state, urllib.parse.unquote(self.path), self.command
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
        if method != "GET":
            s.wrote.append((method, path, body))
        if s.broken and path.startswith(s.broken):
            return self.reply(500, {})
        if path.startswith("/slicer/api/"):
            if self.headers.get("Host") != s.host:
                return self.reply(421, {})
            rest = path[len("/slicer/api/"):]
            if rest in ("library", "preferences"):
                if method == "PUT":
                    if body["expectedRevision"] != s.docs[rest]["revision"] or rest == "library" and refused(body["document"]):
                        return self.reply(409 if body["expectedRevision"] != s.docs[rest]["revision"] else refused(body["document"]), {})
                    s.docs[rest] = {**body["document"], "revision": body["expectedRevision"] + 1}
                return self.reply(200, {"document": s.docs[rest], "revision": s.docs[rest]["revision"]})
            if rest == "printer-connections":
                return self.reply(200, {"connections": [{k: v for k, v in c.items() if k != "key"} for c in s.links.values()]})
            if rest.startswith("printer-connections/") and method == "PUT":
                s.links[rest.partition("/")[2]] = {"printer": rest.partition("/")[2], **body}
                return self.reply(200, {})
        elif path.startswith("/api/settings"):  # the Print tab
            if self.headers.get("X-Loft-Gate") != GATE:
                return self.reply(403, {})
            if method == "POST":
                s.print = [{"id": f"k{n}", **p} for n, p in enumerate(body["printers"])]
            return self.reply(200, {"values": {"printers": s.print}})
        elif self.headers.get("X-Loft-System") != KEY:
            return self.reply(401, {})
        elif path == "/api/printers":
            if method == "POST":
                s.site.append({"id": f"p{len(s.site)}", **body})
            return self.reply(200, s.site)
        elif path.startswith("/api/printers/") and method == "PATCH":
            next(p for p in s.site if p["id"] == path.rsplit("/", 1)[1]).update(body)
            return self.reply(200, {})
        elif path == "/api/notify":
            return self.reply(200, {"people": s.people})
        elif path == "/api/notify/link":
            s.link = body["link"]
            return self.reply(200, {})
        elif path == "/api/notify/people" and method == "POST":
            s.people.append({"id": f"m{len(s.people)}", **body})
            return self.reply(200, {})
        elif path.startswith("/api/notify/people/") and method == "PUT":
            next(p for p in s.people if p["id"] == path.rsplit("/", 1)[1]).update(body)
            return self.reply(200, {})
        return self.reply(404, {})
    do_GET = do_POST = do_PUT = do_PATCH = handle_any


def refused(library):
    """What PancakeSlicer 0.6.0 refuses, seen on the real one: 409 for a name that is there twice, 400 for a printer that points at a
    print profile or filament that is not in the library, or for an id that is there twice."""
    have = {k: {x["id"] for x in library[k]} for k in ("printers", "processes", "filaments")}
    points = [*(p["process"] in have["processes"] for p in library["printers"] if "process" in p),
              *(x["filament"] in have["filaments"] for p in library["printers"] for x in p["slots"] if "filament" in x)]
    if any(len({x["name"] for x in library[k]}) < len(library[k]) for k in have):
        return 409
    slots = [x["id"] for p in library["printers"] for x in p["slots"]]
    return 400 if not all(points) or len(set(slots)) < len(slots) or any(len(have[k]) < len(library[k]) for k in have) else None


def by_hand(s, name="Anycubic Kobra S1", chosen=("Everyday", "Strong", "Fine detail", "Draft"), filament="Generic PETG Basic", start="profile:starter-", own=None):
    """What the "Set up printer" window of the Slicer tab leaves behind: one printer, the print profiles that were ticked, one filament.
    As the real one writes it (PancakeSlicer 0.6.0): curved tops in every print profile except Draft. Then somebody set nine walls."""
    made = [{"id": start + x.lower().replace(" ", "-"), "name": x, "values": {"nonplanar_mode": "off" if x == "Draft" else "nonplanar_top", "wall_loops": "9"}} for x in chosen]
    if own:
        made.append({"id": "profile:5a1e", "name": "Mine", "values": {"nonplanar_mode": "nonplanar_top"}})
    s.docs["library"].update(
        printers=[{"id": "profile:d3e5", "model": "Anycubic Kobra S1", "name": name, "nozzles": [{"diameter": 0.4}], "process": "profile:5a1e" if own == "used" else made[0]["id"],
                   "revision": 2, "slots": [{"filament": "profile:194c", "id": "slot:70c2"}], "swap": "ams", "vendor": "Anycubic"}],
        processes=made, filaments=[{"id": "profile:194c", "name": filament, "product": "Generic PETG Basic"}])
    s.docs["preferences"].update({"orca.printer": "profile:d3e5", "orca.setup": "1"})
    return copy.deepcopy(s.docs["library"])


def fresh():
    return types.SimpleNamespace(site=[], print=[], people=[], links={}, wrote=[], link=None, broken="", host="localhost", docs={
        "library": {"revision": 3, "schema": 1, "printers": [], "processes": [], "filaments": [], "calibrations": [], "extra": "kept"},
        "preferences": {"revision": 5, "theme": "dark"}})


def setup_errors(text, slicer) -> list:
    """setup/setup.py: reading .env, and what it writes into the three apps."""
    errs, say = [], lambda what: errs.append(f"setup/setup.py: {what}")
    mod = run(text, "setup")
    mod.time = types.SimpleNamespace(sleep=lambda _s: None)

    def tried(fn, *a):
        try:
            return fn(*a)
        except mod.Wrong as e:
            return f"wrong: {e}"
    one = lambda name, host, slots=1: {"name": name, "host": host, "slots": slots}  # noqa: E731
    for given, want in (
            ("Kobra=192.168.1.50", [one("Kobra", "192.168.1.50")]), (" Left Kobra S1 = 10.0.0.5 , Right = 10.0.0.6 slots=4 ,", [one("Left Kobra S1", "10.0.0.5"), one("Right", "10.0.0.6", 4)]),
            ("A=10.0.0.5;B-2=10.0.0.6 slots=8\nC.3=10.0.0.7", [one("A", "10.0.0.5"), one("B-2", "10.0.0.6", 8), one("C.3", "10.0.0.7")]),
            ("", "PRINTERS is empty"), (None, "PRINTERS is empty"), (" , ", "PRINTERS is empty"), ("192.168.1.50", "entry 1"), ("A=10.0.0.5, B=printer.local", "entry 2"),
            ("A=10.0.0.256", "not an address in your own network"), ("A=10.0.0.5 slots=0", "slots must be"), ("A=10.0.0.5 slots=17", "slots must be"), ("A=10.0.0.5 slot=4", "write it as"),
            *((f"{name}=10.0.0.5", "the name can only have English letters, digits, spaces, dots and dashes") for name in ("Küche", "Bob's Kobra", "左边", "-A", "A_b", "", "A" * 41)),
            *((f"A={ip}", "not an address in your own network. It has to look like 192.168.x.x") for ip in ("8.8.8.8", "127.0.0.1", "0.0.0.0", "169.254.1.1", "172.32.0.1", "10.0.0.05", "fd00::1")),
            ("A=172.31.255.9", [one("A", "172.31.255.9")]), ("A" * 40 + "=10.0.0.5", [one("A" * 40, "10.0.0.5")]),
            ("None=10.0.0.5", "cannot be called None"), ("A b=10.0.0.5, a-B=10.0.0.6", "its own name"), ("A=10.0.0.5, B=10.0.0.5", "its own name and its own address")):
        got = tried(mod.read_printers, given)
        if got != want and not (isinstance(want, str) and isinstance(got, str) and want in got):
            say(f"PRINTERS={given!r} should give {want!r}, got {got!r}")
    got = str(tried(mod.read_printers, "Küche=10.0.0.5, A=10.0.0.6, B=8.8.8.8 slots=99"))
    if [got.count(x) for x in ("entry 1 (Küche=10.0.0.5): the name", "entry 2", "entry 3 (B=8.8.8.8 slots=99): 8.8.8.8 is", "slots=99): slots must")] != [1, 0, 1, 1]:
        say(f"one message names everything that is wrong with PRINTERS: {got}")
    mail = {"SMTP_HOST": "smtp.example.com", "SMTP_USER": "kim@example.com", "SMTP_PASSWORD": PASSWORD, "MAIL_TO": "sam@example.com, ann@example.com"}
    login = f"kim%40example.com:{urllib.parse.quote(PASSWORD, safe='')}@smtp.example.com"
    sender = urllib.parse.quote("3D printers <kim@example.com>", safe="")
    for more, want in (
            ({}, [(x, f"mailtos://{login}:587?mode=starttls&from={sender}&to={urllib.parse.quote(x, safe='')}") for x in ("sam@example.com", "ann@example.com")]),
            ({"SMTP_SECURITY": "SSL", "SMTP_PORT": "", "MAIL_TO": "a@b"}, [("a@b", f"mailtos://{login}:465?mode=ssl&from={sender}&to=a%40b")]),
            ({"SMTP_SECURITY": "none", "SMTP_USER": "", "SMTP_PORT": "2525", "MAIL_FROM": "x@y", "MAIL_TO": "a@b"},
             [("a@b", f"mailto://smtp.example.com:2525?from={urllib.parse.quote('3D printers <x@y>', safe='')}&to=a%40b")]),
            ({"SMTP_HOST": " "}, []), ({"SMTP_SECURITY": "tls"}, "SMTP_SECURITY must be"), ({"SMTP_PORT": "25x"}, "a number"), ({"SMTP_HOST": "a/b"}, "a host name"), ({"MAIL_TO": ""}, "must be e-mail addresses"),
            ({"MAIL_TO": "sam"}, "must be e-mail addresses"), ({"SMTP_USER": "kim"}, "must be e-mail addresses"), ({"MAIL_TO": "a@b?x, c@d"}, [(x, None) for x in ("a@b?x", "c@d")])):
        got = tried(mod.read_mail, {**mail, **more})
        if want and isinstance(want, list) and want[0][1] is None:
            if [x for x, _ in got] != [x for x, _ in want] or "to=a%40b%3Fx" not in got[0][1]:
                say(f"an address with a ? in it must not change the rest of the URL: {got}")
        elif got != want and not (isinstance(want, str) and isinstance(got, str) and want in got):
            say(f"mail settings {more} should give {want!r}, got something else")
        if isinstance(got, str) and PASSWORD in got:
            say("the e-mail password is in an error message")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), type("Here", (Apps,), {}))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    mod.SITE, mod.PRINT, mod.PANCAKE = base, base, f"{base}/slicer/api"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            (tmp / "gate").write_text(GATE + "\n")
            (tmp / "system").write_text(KEY)
            (tmp / "slicer.json").write_text(slicer)

            def go(state, **env):
                server.RequestHandlerClass.state, state.wrote = state, []
                out = io.StringIO()
                try:
                    with contextlib.redirect_stdout(out):
                        mod.main({"PRINTERS": "Left Kobra S1=10.0.0.5, Right Kobra S1=10.0.0.6 slots=4", "SITE_URL": "http://10.0.0.2:8765", **mail, **env}, tmp, tmp / "gate", tmp / "system")
                    said = out.getvalue()
                except SystemExit as e:
                    said = f"stopped: {e}"
                if any(secret in said for secret in (PASSWORD, urllib.parse.quote(PASSWORD, safe=""), KEY, GATE)):
                    say("a password or key is printed")
                return said
            s = fresh()
            said = go(s)
            if [(p["name"], p["host"], p["driver"], p["settings"]) for p in s.site] != [("Left Kobra S1", "10.0.0.5", "anycubic.kobra_s1", {"camera_port": 18088}), ("Right Kobra S1", "10.0.0.6", "anycubic.kobra_s1", {"camera_port": 18088})]:
                say(f"the first run should register both printers on the site: {s.site} ({said.strip()})")
            if [(p["name"], p["ip"]) for p in s.print] != [("Left Kobra S1", "10.0.0.5"), ("Right Kobra S1", "10.0.0.6")]:
                say(f"the first run should register both printers on the Print tab: {s.print}")
            if s.link != "http://10.0.0.2:8765" or [p["name"] for p in s.people] != ["sam@example.com", "ann@example.com"]:
                say("the first run should write the address for e-mails and who gets them")
            lib = s.docs["library"]
            if [(p["name"], len(p["slots"])) for p in lib["printers"]] != [("Left Kobra S1", 1), ("Right Kobra S1", 4)] or not lib["processes"] or not lib["filaments"] or lib.get("extra") != "kept":
                say(f"the first run should fill the slicer: printers with their slots, profiles, filaments; and leave the rest alone: {[(p['name'], len(p['slots'])) for p in lib['printers']]}")
            if len({x["id"] for p in lib["printers"] for x in p["slots"]}) != 5 or s.docs["preferences"].get("theme") != "dark" or s.docs["preferences"].get("orca.printer") != lib["printers"][0]["id"]:
                say("every slot needs its own id, and the first printer is the chosen one")
            if {(c["printer"], c["key"], c["url"], c["name"], c["kind"]) for c in s.links.values()} != {(p["id"], mod.slug(p["name"]), mod.INBOX, p["name"], "octoprint") for p in lib["printers"]}:
                say(f"the slicer should send every printer's files to the inbox, with the printer's short name: {s.links}")
            again = go(s)
            if again.strip() != "setup: nothing to change" or [w[:2] for w in s.wrote if not w[1].startswith("/api/notify")]:
                say(f"a second run should change nothing: {again.strip()} {[w[:2] for w in s.wrote]}")
            if len(s.people) != 2:
                say("a second run must not add the same person again")

            # somebody renamed a printer, chose who gets which mail, set a colour, renamed a filament: all of it stays
            s.site[1]["name"], s.print[1]["name"], s.people[0]["all"] = "Big one", "Big one", {"finished": False}
            lib = s.docs["library"]
            lib["printers"][1]["name"], lib["printers"][1]["slots"][2]["colour"], lib["filaments"][0]["name"] = "Big one", "#123456", "Mine"
            before = copy.deepcopy((s.site, s.print, [p["all"] for p in s.people], {k: v for k, v in s.docs["library"].items() if k != "revision"}))
            go(s)
            if (s.site, s.print, [p["all"] for p in s.people], {k: v for k, v in s.docs["library"].items() if k != "revision"}) != before:
                say("what people changed on the pages must stay")
            # a new address, more slots, one more printer; the printer that is gone from .env stays until somebody deletes it
            go(s, PRINTERS="Left Kobra S1=10.0.0.9 slots=4, Third=10.0.0.7")
            if [p["host"] for p in s.site] != ["10.0.0.9", "10.0.0.6", "10.0.0.7"] or [p["ip"] for p in s.print] != ["10.0.0.9", "10.0.0.6", "10.0.0.7"]:
                say(f"a changed address should be followed, and nothing removed: {[p['host'] for p in s.site]} {[p['ip'] for p in s.print]}")
            slots = [(p["name"], len(p["slots"])) for p in s.docs["library"]["printers"]]
            if slots != [("Left Kobra S1", 4), ("Big one", 4), ("Third", 1)] or s.docs["library"]["printers"][1]["slots"][2].get("colour") != "#123456":
                say(f"more slots and new printers should be added, the rest left alone: {slots}")
            # somebody deleted presets that no printer uses any more: they do not come back, except the two that a new printer needs
            lib, gone = s.docs["library"], ("profile:loft-anycubic-pla-high-speed", "profile:loft-anycubic-tpu-95a", "profile:starter-everyday", "profile:starter-draft")
            for p in lib["printers"]:
                p.update(process="profile:starter-strong", slots=[{**x, "filament": "profile:loft-generic-pla"} for x in p["slots"]])
            for k in ("filaments", "processes"):
                lib[k] = [x for x in lib[k] if x["id"] not in gone]
            said = [go(s, PRINTERS=f"Left Kobra S1=10.0.0.9 slots=4{more}").strip() for more in ("", "", ", Fourth=10.0.0.7")]
            back = [x for x in gone if any(x == h["id"] for k in ("filaments", "processes") for h in s.docs["library"][k])]
            if said[1] != "setup: nothing to change" or back != [gone[0], gone[2]] or len(s.docs["library"]["printers"]) != 4:
                say(f"a preset that somebody deleted stays deleted until a new printer needs it: {said} {back}")

            # PRINTERS was wrong at first; meanwhile somebody made a printer in the slicer's own "Set up printer" window; then .env was put right
            template = json.loads(slicer)
            three, two = ["Anycubic Kobra S1", "Left Kobra S1", "Right Kobra S1"], ["Left Kobra S1", "Right Kobra S1"]
            for made, printers, presets in (
                    ({}, three, [4, 12]),                                                  # what the window makes by itself
                    ({"chosen": ("Strong",)}, three, [4, 12]),                             # the print profile our printers use was not ticked
                    ({"start": "profile:7c1d-"}, three, [4, 12]),                          # print profiles with our names under other ids
                    ({"filament": "Anycubic PLA High Speed"}, three, [4, 11]),             # a name the slicer takes only once
                    ({"own": "kept"}, three, [5, 12]),                                     # a print profile of somebody's own, which none of our printers uses
                    ({"name": "Left Kobra S1"}, two, [4, 12]),                             # our printer, made by hand
                    ({"name": "Left Kobra S1", "own": "used"}, two, [5, 12])):             # the same, with somebody's own print profile
                s = fresh()
                if not go(s, PRINTERS="Left Kobra S1=192.168.1.500, Right Kobra S1=10.0.0.6 slots=4").startswith("stopped: setup: PRINTERS, entry 1") or s.wrote:
                    say("a wrong PRINTERS stops the step before anything is written")
                before = by_hand(s, **made)
                first, second, lib = go(s), go(s), s.docs["library"]
                if first.startswith("stopped") or second.strip() != "setup: nothing to change":
                    say(f"wrong .env, a printer made on the Slicer tab ({made}), then a right .env: the step should get through, and find nothing to do the next time: {first.strip()} | {second.strip()}")
                    continue
                if [p["name"] for p in lib["printers"]] != printers or [len(lib[k]) for k in ("processes", "filaments")] != presets or len(s.links) != len(printers):
                    say(f"after a printer made on the Slicer tab ({made}) our printers and all presets should be added: {[p['name'] for p in lib['printers']]} {[len(lib[k]) for k in ('processes', 'filaments')]} {len(s.links)}")
                # curved tops, which the inbox refuses, are switched off once: where one of our printers points, and in the ready-made print profiles
                curved = lambda: [x["name"] for x in lib["processes"] if x["values"].get("nonplanar_mode") != "off"]  # noqa: B023, E731
                used = {p["name"]: next(x["name"] for x in lib["processes"] if x["id"] == p["process"]) for p in lib["printers"]}
                if curved() != (["Mine"] if made.get("own") == "kept" else []) or "flat layers instead of curved tops in " not in first:
                    say(f"what is sliced with the print profiles of our printers can be sent ({made}): curved tops are still on in {curved()}: {first.strip()}")
                if any(used[n] != ("Mine" if made.get("own") == "used" and n == "Left Kobra S1" else "Everyday") for n in two):
                    say(f"our printers use the Everyday that is in the library, or what somebody chose for them ({made}): {used}")
                for x in before["processes"]:
                    x["values"].update({} if x["name"] in curved() else {"nonplanar_mode": "off"})
                if any(x not in lib[k] for k in ("processes", "filaments") for x in before[k]) or any(lib["printers"][0][k] != v for k, v in before["printers"][0].items()) or s.docs["preferences"]["orca.printer"] != "profile:d3e5":
                    say(f"what somebody made on the Slicer tab ({made}) must stay as it is")
                if {c["printer"]: c["key"] for c in s.links.values()}.get("profile:d3e5") != ("left-kobra-s1" if "name" in made else "none"):
                    say(f"a printer made on the Slicer tab under a name from .env is that printer, any other one is none of ours: {made}")
                if any(p.get("machine") != template["printer"]["machine"] for p in lib["printers"] if p["name"] != "Anycubic Kobra S1"):
                    say(f"our printers need their purge line, also one made on the Slicer tab: {made}")
                for x in lib["processes"]:                             # switched on again on purpose: it stays on
                    x["values"]["nonplanar_mode"] = "nonplanar_top"
                if go(s).strip() != "setup: nothing to change" or len(curved()) != len(lib["processes"]):
                    say(f"curved tops that somebody switches on later stay on: {curved()}")
                if "name" in made:                                     # taken out on purpose: it does not come back
                    del lib["printers"][0]["machine"]
                    if go(s).strip() != "setup: nothing to change":
                        say("a purge line that somebody took out stays out")
            s = fresh()
            s.host = "printers.lan"
            if "HTTP 421" not in go(s) or go(fresh_host := fresh(), SLICER_HOST="localhost, other") == "" or fresh_host.links == {}:
                say("the slicer only answers to the names it knows: SLICER_HOST, the first one")
            for path, word in (("/api/printers", "site"), ("/api/settings", "Print tab"), ("/slicer/api/library", "Slicer tab"), ("/api/notify/people", "e-mail")):
                s = fresh()
                s.broken = path
                said = go(s)
                if not said.startswith("stopped: setup: ") or word not in said or "HTTP 500" not in said:
                    say(f"when {path} fails, the message should name the step and the status: {said}")
            if "nothing" in go(fresh(), SMTP_HOST="", SITE_URL="") or "SITE_URL must" not in go(fresh(), SITE_URL="printers.lan") or "PRINTERS is empty" not in go(fresh(), PRINTERS=""):
                say("wrong settings must stop the step with a sentence that names the setting")
            for wrong in ({"PRINTERS": "Left Kobra S1=10.0.0.5, Workshop=8.8.8.8"}, {"PRINTERS": "Left Kobra S1=10.0.0.5, Bob's=10.0.0.6"}, {"SMTP_SECURITY": "tls"}, {"SITE_URL": "printers.lan"}):
                s = fresh()
                if not go(s, **wrong).startswith("stopped: setup: ") or s.wrote:
                    say(f"{wrong}: the settings are checked before anything is written, not half-way: {[w[:2] for w in s.wrote]}")
            s = fresh()
            go(s, SMTP_HOST="", SITE_URL="")
            if [w for w in s.wrote if "notify" in w[1]]:
                say("no SMTP_HOST and no SITE_URL: leave the e-mail settings alone")
    finally:
        server.shutdown()
        server.server_close()
    # the inbox recognises a printer by the short name, and so does the API: one rule in both places
    short = next(n for n in ast.parse(load_layer()).body if isinstance(n, ast.FunctionDef) and n.name == "short")
    space = {"re": re}
    exec(compile(ast.Module([short], []), "launcher.py", "exec"), space)  # noqa: S102
    odd = ("Left Kobra S1", "Garage-2", "A.B", "x  y", "Printer 1.")
    if [mod.slug(n) for n in odd] != [space["short"](n) for n in odd]:
        say("slug() must follow the same rule as short() in layer/launcher.py")
    return errs


def load_layer():
    return (ROOT / "layer/launcher.py").read_text(encoding="utf-8")


def keys_errors(text) -> list:
    errs = []
    mod = run(text, "keys")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        keys, boot, owned = tmp / "keys", tmp / "boot", []
        keys.mkdir()
        boot.mkdir()

        def go():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                mod.main(keys, boot, lambda *a: owned.append(a))
            return out.getvalue()
        first, made = go(), (keys / "gate.key").read_text()
        second, kept = go(), (keys / "gate.key").read_text()
        if len(made) != 64 or made != kept or made in first + second:
            errs.append("setup/keys.py: the first run makes a key of 64 characters, later runs keep it, and it is never printed")
        if stat.S_IMODE((keys / "gate.key").stat().st_mode) != 0o444 or stat.S_IMODE(boot.stat().st_mode) != 0o700 or owned != [(boot, 568, 568)] * 2:
            errs.append(f"setup/keys.py: the key is readable to the two apps, the start-up folder belongs to the site alone: {owned}")
        (keys / "gate.key").chmod(0o644)
        (keys / "gate.key").write_text("short")
        go()
        if len((keys / "gate.key").read_text()) != 64 or [p.name for p in keys.iterdir()] != ["gate.key"]:
            errs.append("setup/keys.py: a key that is too short is replaced, and no other file is left behind")
    return errs


def gate_errors(files) -> list:
    """Both sides read the key from the file that keys.py wrote; the value in the environment wins."""
    errs = []
    with tempfile.TemporaryDirectory() as tmp:
        place = pathlib.Path(tmp, "gate.key")
        place.write_text(GATE + "\n")
        for name in ("layer/launcher.py", "layer/print_page.py"):
            fn = next(n for n in ast.parse(files[name]).body if isinstance(n, ast.FunctionDef) and n.name == "gate_key")
            env = {}
            space = {"os": types.SimpleNamespace(environ=env, devnull=os.devnull), "pathlib": pathlib, "contextlib": contextlib}
            exec(compile(ast.Module([fn], []), name, "exec"), space)  # noqa: S102
            got = []
            for more in ({}, {"LOFT_GATE_KEY_FILE": str(place)}, {"LOFT_GATE_KEY_FILE": str(place), "LOFT_GATE_KEY": " x "}):
                env.clear()
                env.update(more)
                got.append(space["gate_key"]())
            if got != ["", GATE, "x"]:
                errs.append(f"{name}: gate_key() should read LOFT_GATE_KEY, then the file LOFT_GATE_KEY_FILE names")
    return errs


def fake_errors(text) -> list:
    """demo/fake_printer.py: one print after the other, with the clock turned by hand. Login, upload, MQTT and camera are only seen when the demo runs."""
    errs, clock = [], [1000.0]
    mod = types.ModuleType("fake_printer")
    exec(compile(text, "fake_printer.py", "exec"), mod.__dict__)  # noqa: S102
    mod.time = types.SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0])
    m = mod.Machine("Left", 4, 60)
    m.files["a.gcode"] = mod.read_gcode(b"G1 X1\n; filament used [mm] = 1200.5, 300\n; estimated printing time (normal mode) = 1h 2m 0s\n; total layer number = 50\n")
    if m.files["a.gcode"] != {"seconds": 3720, "layers": 50, "mm": 1500.5}:
        errs.append(f"the pretend printer should read time, layers and filament from the file: {m.files['a.gcode']}")

    def ask(action, **data):
        return m.handle("print", action, data, "")[0]

    def now(later=0.0):
        """-> (state of the print or of the last one, its progress, how warm the nozzle should be)"""
        clock[0] += later
        info = m.handle("info", "query", None, "")[2]
        job = info["project"] or info["last_project"] or {}
        return info["state"], job.get("state"), job.get("progress"), info["temp"]["target_nozzle_temp"]
    seen = [ask("pause"), ask("start", filename="b.gcode"), now(), ask("start", filename="a.gcode"), ask("start", filename="a.gcode"),  # nothing runs; no such file; then a print, and no second one
            now(1), now(3), now(5), now(5.5), now(1), now(25),  # a minute of printing takes a second: 31 of 62 minutes
            ask("pause"), now(), now(500), ask("resume"), now(), now(6.2), ask("stop"), now(), ask("resume"),
            ask("start", filename="a.gcode"), now(13.5), now(62.5), now(1)]
    want = [10114, 10113, ("free", None, None, 0), 200, 10112,
            ("busy", "downloading", 0, 220), ("busy", "preheating", 0, 220), ("busy", "auto_leveling", 0, 220), ("busy", "printing", 8, 220), None, None,
            200, None, None, 200, None, None, 200, None, 10114,
            200, None, ("free", "finished", 100, 0), ("free", "finished", 100, 0)]
    for n, (got, should) in enumerate(zip(seen, want, strict=True)):
        if should is not None and got != should:
            errs.append(f"the pretend printer, step {n}: {got} instead of {should}")
    (half, paused, later, again, more, stopped) = (seen[n] for n in (10, 12, 13, 15, 16, 18))
    if half[1] != "printing" or not 45 <= half[2] <= 55 or paused != ("busy", "paused", half[2], 220) or later != paused or again != half or more[1] != "printing" or not half[2] + 8 <= more[2] <= half[2] + 12:
        errs.append(f"the pretend printer stands still while it is paused, and then goes on from there: {half} {paused} {later} {again} {more}")
    if stopped != ("free", "stoped", more[2], 0):
        errs.append(f"the pretend printer stops and lets the nozzle cool down: {stopped}")
    return errs


def service(text, name) -> str:
    """One service out of a compose file, as text."""
    found = re.search(rf"(?m)^  {re.escape(name)}:\n((?:    .*\n|\n)+)", text.partition("\nservices:\n")[2])
    return found.group(1) if found else ""


def compose_errors(files) -> list:
    """compose.yaml, .env.example and the layer agree with each other, and the careful defaults are still there."""
    errs, compose, example, demo = [], files["compose.yaml"], files[".env.example"], files["demo/compose.yaml"]
    live = "\n".join(line for line in compose.splitlines() if not line.lstrip().startswith("#"))
    used = set(re.findall(r"\$\{([A-Z_]+)", live)) - {"SITE_IMAGE", "PRINT_IMAGE", "PANCAKE_IMAGE"}
    given = dict(re.findall(r"(?m)^([A-Z_]+)=(.*)$", example))
    if used != set(given):
        errs.append(f".env.example and compose.yaml name different settings: {sorted(used ^ set(given))}")
    if given.get("BIND") != "127.0.0.1" or "${BIND:-127.0.0.1}:${PORT:-8765}:8765" not in live or live.count("ports:") != 1 or "ports:" not in service(live, "site"):
        errs.append("without a word from the owner the site listens on this computer only, and it is the only service with a port")
    if given.get("AUTH") != "open" or "LOFT_AUTH: ${AUTH:-open}" not in live or any(given.get(k) for k in ("SMTP_HOST", "SMTP_PASSWORD", "API_KEYS", "SECOND_CAMERAS", "WALL_ORIGIN", "API_ONLY_HOST", "SITE_URL", "ALLOWED_HOSTS")):
        errs.append(".env.example: everything optional starts empty")
    try:
        run(files["setup/setup.py"], "setup").read_printers(given.get("PRINTERS"))
    except Exception as e:  # noqa: BLE001
        errs.append(f".env.example: its own PRINTERS line is not accepted: {e}")
    reads = {name: set(re.findall(r'"((?:LOFT|PRINTFARM)_[A-Z_]+)"', "".join(files[f"layer/{f}.py"] for f in where))) for name, where in (("site", ("launcher", "farm", "api_v1")), ("print", ("print_page",)))}
    for name, known in reads.items():
        for var in re.findall(r"(?m)^      ((?:LOFT|PRINTFARM)_[A-Z_]+):", service(live, name)):
            if var not in known:
                errs.append(f"compose.yaml gives {name} the setting {var}, which nothing reads")
    fixed = {"LOFT_GATE_KEY", "PRINTFARM_SPOOL_DIR", "PRINTFARM_MAX_UPLOAD_MB", "PRINTFARM_START_WAIT_S", "PRINTFARM_START_GAP_S", "PRINTFARM_PRINT_URL"}  # their defaults are right here
    for var in reads["site"] - fixed:
        if f"      {var}: " not in service(live, "site"):
            errs.append(f"the site reads {var}, but compose.yaml does not pass it on")
    if not re.search(r"\n  slicing:\n    internal: true +#", live) or "networks: [slicing]\n" not in service(live, "pancake") or "networks: [slicing]\n" not in service(live, "handover") or "networks: [printing]\n" not in service(live, "print"):
        errs.append("compose.yaml: the slicer and the inbox have no way out (network slicing, internal); the Print tab is not reachable from them")
    if "LOFT_GATE_KEY_FILE: /keys/gate.key" not in service(live, "site") or "LOFT_GATE_KEY_FILE: /keys/gate.key" not in service(live, "print") or "/keys" in service(live, "pancake") + service(live, "handover"):
        errs.append("compose.yaml: the site and the Print tab share the key; the slicer and the inbox never see it")
    farm = files["layer/farm.py"]
    for var, header, place in (("KEY_HEADER", "X_Loft_System", "/boot/system.key"), ("PASS_HEADER", "X_Loft_Gate", "/keys/gate.key")):
        if f'{var} = "{header.lower().replace("_", "-")}"' not in farm or f'"{header}": key' not in files["setup/setup.py"] or f'pathlib.Path("{place}")' not in files["setup/setup.py"]:
            errs.append(f"setup/setup.py has to show the key from {place} in the header that layer/farm.py reads ({var})")
    if "LOFT_SYSTEM_KEY: /boot/system.key" not in service(live, "site") or "boot:/boot:ro" not in service(live, "setup") or any("boot:" in service(live, n) for n in ("print", "handover", "pancake")):
        errs.append("compose.yaml: the start-up key is written by the site and read by setup, nobody else")
    if "ORCA_WEB_PRINTER_NETWORK: handover " not in service(live, "pancake"):
        errs.append("compose.yaml: the inbox is the only 'printer' the slicer may talk to")
    if "TZ: UTC " not in service(live, "print"):
        errs.append("compose.yaml: the Print tab's clock has to stay UTC, the pages rely on it")
    for name in ("site", "print", "handover", "pancake"):
        if "*safe" not in service(live, name).split("\n")[0]:
            errs.append(f"compose.yaml: {name} lost the restrictions (read only, no capabilities)")
    if any(word not in live.partition("x-site-image")[0] for word in ("read_only: true", "cap_drop: [ALL]", "no-new-privileges:true")) or re.search(r"privileged: true|network_mode: host|/var/run/docker.sock", live):
        errs.append("compose.yaml: the restrictions are gone, or a container gets more rights than it needs")
    images = re.findall(r"(?m)^(?:x-site-image: &site-image |  image: |    image: )(\$\{(?:SITE|PANCAKE)_IMAGE:-[^}]+\})", live)
    if len(images) != 2 or not all(re.search(r":\d+\.\d+\.\d+@sha256:[0-9a-f]{64}\}$", i) for i in images) or images[0] not in demo:
        errs.append(f"the two published images are pinned by version and digest, and the demo uses the same one: {images}")
    commit = {name: commit for name, _, commit, *_ in fetch_upstream.SOURCES}["ks"]
    if f"kobra-s1-print.git#{commit}" not in live or f"-print:{commit[:7]}" not in live:
        errs.append("compose.yaml builds the Print tab from another commit than the one the tests read (tests/fetch_upstream.py)")
    made = json.loads(files["setup/slicer.json"])
    ids = [x["id"] for k in ("filaments", "processes") for x in made[k]]
    if len(ids) != len(set(ids)) or made["filament"] not in ids or made["printer"]["process"] not in ids:
        errs.append("setup/slicer.json: the printer's own profile and filament must be in the lists, every id once")
    if "slots=4" not in demo or not all(f"}}.5{n}" in demo for n in (0, 1)):
        errs.append("demo/compose.yaml: two pretend printers, one with four slots")
    return errs


def check(files) -> list:
    errs = []
    for part, args in ((setup_errors, (files["setup/setup.py"], files["setup/slicer.json"])), (keys_errors, (files["setup/keys.py"],)), (gate_errors, (files,)), (fake_errors, (files[F],)), (compose_errors, (files,))):
        try:
            errs += part(*args)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{part.__name__}: {type(e).__name__}: {e}")
    return errs


S, C, E, K, F = "setup/setup.py", "compose.yaml", ".env.example", "setup/keys.py", "demo/fake_printer.py"
CASES = [  # (file, text, what it is broken into)
    (S, "    return a.is_private and not (", "    return not ("),
    (S, "a.is_loopback or ", ""),
    (S, " or a.is_link_local", ""),
    (S, "[A-Za-z0-9 .-]{0,39}", "[A-Za-z0-9 .-]{0,40}"),
    (S, "[A-Za-z0-9 .-]{0,39}", "[\\w .-]{0,39}"),
    (S, "(got and not at_home(host), ", "(False, "),
    (S, "    if wrong:\n        raise Wrong(\"\\nsetup: \".join(wrong))\n", "    if wrong:\n        raise Wrong(wrong[0])\n"),
    (S, "        printers, mail = read_printers(env.get(\"PRINTERS\")), read_mail(env)\n", "        printers = read_printers(env.get(\"PRINTERS\"))\n        seed_site(printers, [], None, boot.read_text().strip())\n        mail = read_mail(env)\n"),
    (F, "self.job[\"paused\"] = action == \"pause\"", "self.job[\"paused\"] = False"),
    (F, "self.job[\"paused\"] = action == \"pause\"", "self.job[\"paused\"] = True"),
    (F, "            if not job or job[\"paused\"]:\n", "            if not job:\n"),
    (F, "self.end(\"stoped\")", "pass"),
    (F, "                self.end(\"finished\")\n", "                pass\n"),
    (F, "return 10112 if self.job else 10113", "return 10112"),
    (F, "self.job, self.targets, self.fans = None, {\"nozzle\": 0, \"bed\": 0}", "self.job, self.targets, self.fans = None, self.targets"),
    (F, "PREPARE = ((4, \"downloading\", 3)", "PREPARE = ((4, \"receiving\", 3)"),
    (F, "gone * self.speed", "gone"),
    (S, "not 1 <= int(slots) <= MAX_SLOTS", "int(slots) > MAX_SLOTS"),
    (S, "not 1 <= int(slots) <= MAX_SLOTS", "int(slots) < 1"),
    (S, "    if not found:\n        raise Wrong(\"PRINTERS is empty: put at least one printer into .env\")\n", ""),
    (S, "if \"none\" in (names", "if \"nothing\" in (names"),
    (S, "len(set(names)) < len(found) or ", ""),
    (S, " or len({p[\"host\"] for p in found}) < len(found)", ""),
    (S, "urllib.parse.quote(text, safe=\"\")", "text"),
    (S, "{quote(user)}:{quote(password)}@", "{quote(user)}@"),
    (S, "&to={quote(x)}", "&to={x}"),
    (S, "{\"starttls\": \"587\", \"ssl\": \"465\", \"none\": \"25\"}", "{\"starttls\": \"587\", \"ssl\": \"587\", \"none\": \"25\"}"),
    (S, "'mailto' if how == 'none' else 'mailtos'", "'mailtos'"),
    (S, "if how not in (\"starttls\", \"ssl\", \"none\"):", "if False:"),
    (S, "if not to or not all(", "if not all("),
    (S, "for x in [*to, sender]", "for x in to"),
    (S, "{method} {urllib.parse.urlsplit(url).path} was refused, HTTP {e.code}", "{method} was refused: {body}"),
    (S, "    return next((p for p in have if p[address] == want[\"host\"]), None) or ", "    return "),
    (S, " or next((p for p in have if slug(p[\"name\"]) == slug(want[\"name\"])), None)", ""),
    (S, "{\"camera_port\": CAMERA_PORT}", "{}"),
    (S, "        elif old[\"host\"] != p[\"host\"]:\n            call(", "        elif False:\n            call("),
    (S, "        elif old[\"ip\"] != p[\"host\"]:", "        elif False:"),
    (S, "    if link:\n        call(", "    if False:\n        call("),
    (S, "old.get(\"all\", {})", "{}"),
    (S, "    if say:\n        call(\"Print tab\", \"POST\"", "    if True:\n        call(\"Print tab\", \"POST\""),
    (S, "\"X_Loft_Gate\": key", "\"X_Loft_System\": key"),
    (S, "\"X_Loft_System\": key", "\"X_Loft_Gate\": key"),
    (S, "for n in range(1, p[\"slots\"] + 1)", "for n in range(1, 2)"),
    (S, "f\"slot:loft-{short}-{n}\"", "f\"slot:loft-{n}\""),
    (S, "    return {**have, **after}, ", "    return after, "),
    (S, "**prefs[\"document\"], ", ""),
    (S, "        first = not have[\"printers\"]\n", "        first = True\n"),
    (S, "*slots[len(old[\"slots\"]):]]", "*slots]"),
    (S, "            after[\"printers\"].append(", "            print("),
    (S, "    if after != have:", "    if True:"),
    (S, "                after[kind].append(x)\n", "                pass\n"),                                       # B：只加打印机，不加它用到的耗材和打印参数
    (S, "for kind in kinds:\n        for x in template[kind]:", "for kind in kinds[:1]:\n        for x in template[kind]:"),
    (S, "for kind in kinds:\n        for x in template[kind]:", "for kind in kinds[1:]:\n        for x in template[kind]:"),
    (S, "if not old and (first or x[\"id\"] in needed):", "if not old and x[\"id\"] in needed:"),
    (S, "if not old and (first or x[\"id\"] in needed):", "if not old and first:"),
    (S, "if not old and (first or x[\"id\"] in needed):", "if not old:"),
    (S, "if not old and (first or x[\"id\"] in needed):", "if first or x[\"id\"] in needed:"),
    (S, "by_id or [h for h in have[kind] if h[\"id\"] not in mine and same(h[\"name\"]) == same(x[\"name\"])]", "by_id"),
    (S, "place[x[\"id\"]] = (old or x)[\"id\"]", "place[x[\"id\"]] = x[\"id\"]"),
    (S, "{**p, \"process\": place[p[\"process\"]], \"slots\": slots}", "{**p, \"slots\": slots}"),
    (S, "\"values\": {**x[\"values\"], CURVED: \"off\"}", "\"values\": x[\"values\"]"),                                 # 向导的预设开着曲面顶层：切出来的文件发不出去
    (S, "\"values\": {**x[\"values\"], CURVED: \"off\"}", "\"values\": {CURVED: \"off\"}"),
    (S, "    if first:\n        ours = ", "    if True:\n        ours = "),
    (S, "if x[\"id\"] in ours and x.get(", "if x.get("),
    (S, " | {old.get(\"process\") for _, old in pairs if old}", ""),
    (S, "{place[x[\"id\"]] for x in template[\"processes\"]} | {", "{"),
    (S, "curved ones)\"] if flat else []", "curved ones)\"] if False else []"),
    (S, "{(old or p)[\"id\"]: p[\"name\"]", "{p[\"id\"]: p[\"name\"]"),
    (S, "{**more, **old, ", "{**old, "),
    (S, "{**more, **old, ", "{**old, **template[\"printer\"], "),
    (S, "if first and old.get(", "if old.get("),
    (S, "if (link.get(\"url\"), link.get(\"name\")) != (INBOX, name):", "if True:"),
    (S, "\"key\": slug(name) if p[\"id\"] in ours else \"none\"", "\"key\": \"none\""),
    (S, "head, run, say = {\"Host\": host}", "head, run, say = {}"),
    (S, "print(\"setup:\", \"; \".join(done)", "print(\"setup:\", mail, \"; \".join(done)"),
    (S, "print(\"setup:\", \"; \".join(done)", "print(\"setup:\", gate, \"; \".join(done)"),
    (S, "if link and not re.fullmatch(", "if False and not re.fullmatch("),
    (S, "re.sub(r\"\\W+\", \"-\", name.lower()).strip(\"-\")", "re.sub(r\"\\W\", \"-\", name.lower()).strip(\"-\")"),
    (S, "re.sub(r\"\\W+\", \"-\", name.lower()).strip(\"-\")", "re.sub(r\"\\W+\", \"-\", name.lower())"),
    (K, "    if len(have) < 32:\n", "    if True:\n"),
    (K, "    if len(have) < 32:\n", "    if not have:\n"),
    (K, "new.chmod(0o444)", "new.chmod(0o400)"),
    (K, "    chown(boot, SITE, SITE)\n", ""),
    (K, "boot.chmod(0o700)", "boot.chmod(0o755)"),
    (K, "print(\"keys: kept\"", "print(gate.read_text(), \"keys: kept\""),
    (K, "        new.replace(gate)\n", "        gate.write_text(new.read_text())\n"),
    ("layer/launcher.py", "pathlib.Path(place or os.devnull).read_text(encoding=\"ascii\").strip()", "pathlib.Path(place or os.devnull).read_text(encoding=\"ascii\")"),
    ("layer/print_page.py", "return given or (", "return given and ("),
    (C, "${BIND:-127.0.0.1}", "${BIND:-0.0.0.0}"),
    (C, "    networks: [slicing]\n    healthcheck:\n      test: [CMD, /usr/bin/node", "    ports: [\"6868:6868\"]\n    networks: [slicing]\n    healthcheck:\n      test: [CMD, /usr/bin/node"),
    (C, "    internal: true ", "    internal: false "),
    (C, "      LOFT_ADMIN_GROUPS: ${ADMIN_GROUPS:-}\n", ""),
    (C, "      LOFT_WALL_ORIGIN: ${WALL_ORIGIN:-}\n", ""),
    (C, "LOFT_MAIL_DOMAIN: ", "LOFT_MAIL_DOMAINS: "),
    (C, "${AUTH:-open}", "${AUTH:-proxy}"),
    (C, "      TZ: UTC   # the pages", "      TZ: ${TZ:-UTC}   # the pages"),
    ("layer/farm.py", 'KEY_HEADER = "x-loft-system"', 'KEY_HEADER = "x-loft-boot"'),
    (C, "LOFT_SYSTEM_KEY: /boot/system.key", "LOFT_SYSTEM_KEY: /tmp/system.key"),
    (C, "ORCA_WEB_PRINTER_NETWORK: handover ", "ORCA_WEB_PRINTER_NETWORK: print "),
    (C, "      - pancake-data:/data\n", "      - pancake-data:/data\n      - keys:/keys:ro\n"),
    (C, "  cap_drop: [ALL]\n  security_opt", "  security_opt"),
    (C, "  print:\n    <<: [*safe, *print-image]", "  print:\n    <<: [*print-image]"),
    (C, "@sha256:6e78", ":@sha256:6e78"),
    (C, "d4dd466fabaf51", "d4dd466fabaf52"),
    (C, "  read_only: true\n  cap_drop: [ALL]\n  security_opt", "  privileged: true\n  read_only: true\n  cap_drop: [ALL]\n  security_opt"),
    (E, "BIND=127.0.0.1", "BIND=0.0.0.0"),
    (E, "API_ONLY_HOST=\n", "API_HOST=\n"),
    (E, "PRINTERS=Left Kobra S1=192.168.1.50,", "PRINTERS=Left Kobra S1 192.168.1.50,"),
    (E, "API_KEYS=\n", "API_KEYS=script=changeme\n"),
    ("setup/slicer.json", "\"filament\": \"", "\"filament\": \"x"),
    ("demo/compose.yaml", "@sha256:70dac4", "@sha256:70dac5"),
]


def broken(case):
    name, old, new = case
    return bool(check({**load(), name: load()[name].replace(old, new, 1)}))


def main() -> int:
    if sys.argv[1:] not in ([], ["--all"], ["--quick"]):
        sys.exit("test_setup.py [--quick | --all]")
    files = load()
    errs = check(files) + [f"this deliberate fault has no place to go: {name}: {old!r}" for name, old, _ in CASES if old not in files[name]]
    if errs:
        print("\n".join(f"✗ {e}" for e in errs))
        return 1
    cases = [] if sys.argv[1:] == ["--quick"] else CASES
    with concurrent.futures.ProcessPoolExecutor(3) as pool:
        missed = [f"{name}: {old!r} -> {new!r}" for (name, old, new), seen in zip(cases, pool.map(broken, cases)) if not seen]
    if missed:
        print("\n".join(f"✗ broken on purpose, but nothing noticed: {m}" for m in missed))
        return 1
    print(f"OK setup, compose.yaml, .env.example; {len(cases)} of {len(CASES)} deliberate faults tried, all caught")
    return 0


if __name__ == "__main__":
    sys.exit(main())
