"""Writes the settings from .env into the three apps (service "setup" in compose.yaml). Runs once on every "docker compose up".

  site      the printers, the address used in e-mails, the e-mail account
  print     the printers (the Print tab keeps its own list)
  pancake   the printers with their spool slots, four print profiles, common filaments, and where "Send" goes

Safe to run again. It adds what is missing and follows a changed IP address. Names, presets and check marks that somebody
changed on the pages stay as they are, and nothing is ever removed: delete a printer on the pages. The one exception is in merge():
curved tops in print profiles that were there before this step first got through.
Error messages name the step and the HTTP status, never the request, which may hold the e-mail password.
"""
import ipaddress
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

SITE = "http://127.0.0.1:8765"
PRINT = "http://print:8080"
PANCAKE = "http://pancake:6868/slicer/api"
INBOX = "http://handover:8081"
CAMERA_PORT = 18088  # where a stock Kobra S1 serves its camera
MAX_SLOTS = 16  # four ACE units
CURVED = "nonplanar_mode"  # "Slicing method" in the slicer: off = flat layers, nonplanar_top = curved tops


class Wrong(Exception):
    """Something in .env that a person has to fix."""


def slug(name):
    """The short name used in addresses and in the API: Left Kobra S1 -> left-kobra-s1. Same rule as short() in the layer."""
    return re.sub(r"\W+", "-", name.lower()).strip("-")


def at_home(text):
    """Is this an address in a home network? The Print tab refuses every other one, so it is refused here, before anything is written."""
    try:
        a = ipaddress.IPv4Address(text)
    except ValueError:
        return False
    return a.is_private and not (a.is_loopback or a.is_unspecified or a.is_link_local)


def read_printers(text):
    """PRINTERS from .env -> [{"name", "host", "slots"}]. Looks at every entry, so that one message names all that has to be fixed."""
    found, wrong = [], []
    for n, item in enumerate((x.strip() for x in re.split(r"[,;\n]", text or "")), 1):
        if not item:
            continue
        name, host, slots = got.groups() if (got := re.fullmatch(r"([^=]*?)\s*=\s*([^\s=]+)(?:\s+slots=(\d+))?", item)) else (None, None, None)
        for bad, why in ((not got, "write it as  Name=192.168.1.50  or  Name=192.168.1.50 slots=4"),
                         (got and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .-]{0,39}", name),
                          "the name can only have English letters, digits, spaces, dots and dashes. It starts with a letter or a digit and has at most 40 characters"),
                         (got and not at_home(host), f"{host} is not an address in your own network. It has to look like 192.168.x.x, 10.x.x.x or 172.16.x.x"),
                         (slots and not 1 <= int(slots) <= MAX_SLOTS, f"slots must be between 1 and {MAX_SLOTS}")):
            if bad:
                wrong.append(f"PRINTERS, entry {n} ({item}): {why}")
        found.append({"name": name, "host": host, "slots": int(slots or 1)})
    if wrong:
        raise Wrong("\nsetup: ".join(wrong))
    if not found:
        raise Wrong("PRINTERS is empty: put at least one printer into .env")
    if "none" in (names := [slug(p["name"]) for p in found]):
        raise Wrong("PRINTERS: a printer cannot be called None")
    if len(set(names)) < len(found) or len({p["host"] for p in found}) < len(found):
        raise Wrong("PRINTERS: every printer needs its own name and its own address")
    return found


def read_mail(env):
    """The mail settings -> [(address, Apprise URL)], or [] when SMTP_HOST is empty."""
    get = lambda name: (env.get(name) or "").strip()  # noqa: E731
    quote = lambda text: urllib.parse.quote(text, safe="")  # noqa: E731
    host, user, password, sender = get("SMTP_HOST"), get("SMTP_USER"), env.get("SMTP_PASSWORD") or "", get("MAIL_FROM") or get("SMTP_USER")
    if not host:
        return []
    how = get("SMTP_SECURITY").lower() or "starttls"
    if how not in ("starttls", "ssl", "none"):
        raise Wrong("SMTP_SECURITY must be starttls, ssl or none")
    port = get("SMTP_PORT") or {"starttls": "587", "ssl": "465", "none": "25"}[how]
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host) or not re.fullmatch(r"\d{1,5}", port):
        raise Wrong("SMTP_HOST must be a host name and SMTP_PORT a number")
    address = r"[^\s@,;<>]+@[^\s@,;<>]+"
    to = [x.strip() for x in get("MAIL_TO").split(",") if x.strip()]
    if not to or not all(re.fullmatch(address, x) for x in [*to, sender]):
        raise Wrong("MAIL_FROM and MAIL_TO must be e-mail addresses (several in MAIL_TO: separated by commas)")
    login = f"{quote(user)}:{quote(password)}@" if user else ""
    mode = "" if how == "none" else f"mode={how}&"
    return [(x, f"{'mailto' if how == 'none' else 'mailtos'}://{login}{host}:{port}?{mode}from={quote(f'3D printers <{sender}>')}&to={quote(x)}") for x in to]


def call(what, method, url, body=None, **headers):
    """One request. Tries again for half a minute when nothing answers; stops the whole step on a refusal."""
    req = urllib.request.Request(url, None if body is None else json.dumps(body).encode(),
                                 {"Content-Type": "application/json", **{k.replace("_", "-"): v for k, v in headers.items()}}, method=method)
    for left in range(9, -1, -1):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raise SystemExit(f"setup: {what}: {method} {urllib.parse.urlsplit(url).path} was refused, HTTP {e.code}") from None
        except OSError as e:
            if not left:
                raise SystemExit(f"setup: {what}: no answer ({type(e).__name__})") from None
            time.sleep(3)


def match(want, have, address):
    """Which entry of an app's list is this printer: by address, or, when only the address in .env changed, by name."""
    return next((p for p in have if p[address] == want["host"]), None) or next((p for p in have if slug(p["name"]) == slug(want["name"])), None)


def seed_site(printers, mail, link, key):
    say, head = [], {"X_Loft_System": key}
    have = call("site", "GET", f"{SITE}/api/printers", **head)
    for p in printers:
        old = match(p, have, "host")
        if old is None:
            call("site", "POST", f"{SITE}/api/printers", {"name": p["name"], "driver": "anycubic.kobra_s1", "host": p["host"],
                                                         "settings": {"camera_port": CAMERA_PORT}}, **head)
            say.append(f"added {p['name']}")
        elif old["host"] != p["host"]:
            call("site", "PATCH", f"{SITE}/api/printers/{old['id']}", {"host": p["host"]}, **head)
            say.append(f"{old['name']} has a new address")
    if link:
        call("site", "PUT", f"{SITE}/api/notify/link", {"link": link}, **head)
    known = {x["name"]: x for x in call("site", "GET", f"{SITE}/api/notify", **head)["people"]} if mail else {}
    for address, url in mail:
        old = known.get(address, {})
        body = {"name": address, "urls": [{"url": url}], "all": old.get("all", {}), "printers": old.get("printers", {})}
        call("e-mail", "PUT" if old else "POST", f"{SITE}/api/notify/people" + (f"/{old['id']}" if old else ""), body, **head)
        say += [] if old else [f"e-mail to {address}"]
    return say


def seed_print(printers, key):
    head, say = {"X_Loft_Gate": key}, []
    have = call("Print tab", "GET", f"{PRINT}/api/settings", **head)["values"]["printers"]
    for p in printers:
        old = match(p, have, "ip")
        if old is None:
            have.append({"name": p["name"], "ip": p["host"]})
            say.append(f"Print tab: added {p['name']}")
        elif old["ip"] != p["host"]:
            old["ip"] = p["host"]
            say.append(f"Print tab: {old['name']} has a new address")
    if say:
        call("Print tab", "POST", f"{PRINT}/api/settings", {"printers": have}, **head)
    return say


def slicer_printer(p, template):
    """The slicer's entry for one printer."""
    short = slug(p["name"])
    return {"id": f"profile:loft-{short}", "name": p["name"], **template["printer"],
            "slots": [{"filament": template["filament"], "id": f"slot:loft-{short}-{n}"} for n in range(1, p["slots"] + 1)]}


def merge(have, printers, template):
    """The slicer's library with everything in it that our printers need -> (the library, {id in the slicer: name in .env}).

    The slicer refuses a library in which a printer points at a filament or a print profile that is not there, and one with a name
    twice. And the library may hold anything: somebody may have made printers and presets on the page while .env was still wrong.
    So each entry is looked up by its id, then by its name, and used as it is; only what is missing is added. The first time that
    is every preset of slicer.json, later only what a new printer or slot points at: a preset that somebody deleted stays deleted.

    One thing is changed, and only the first time: the slicer's "Set up printer" window makes its print profiles with curved tops,
    and handover.py refuses every file with curved layers. They become flat, otherwise nothing sliced with them could be sent.
    """
    new, kinds = [slicer_printer(p, template) for p in printers], ("processes", "filaments", "calibrations")
    mine = {x["id"] for x in [*new, *template["filaments"]]}  # ids that only this step gives
    first = not any(x["id"] in mine for x in [*have["printers"], *have["filaments"]])

    def entry(kind, x, same=str):
        by_id = [h for h in have[kind] if h["id"] == x["id"]]
        return next(iter(by_id or [h for h in have[kind] if h["id"] not in mine and same(h["name"]) == same(x["name"])]), None)
    pairs = [(p, entry("printers", p, slug)) for p in new]
    needed = {p["process"] for p, old in pairs if not old} | {template["filament"] for p, old in pairs if not old or len(old["slots"]) < len(p["slots"])}
    after, place = {k: list(have[k]) for k in ("printers", *kinds)}, {}  # place: id in slicer.json -> id in the library
    for kind in kinds:
        for x in template[kind]:
            old = entry(kind, x)
            if not old and (first or x["id"] in needed):
                after[kind].append(x)
            place[x["id"]] = (old or x)["id"]
    if first:
        ours = {place[x["id"]] for x in template["processes"]} | {old.get("process") for _, old in pairs if old}
        curved = [x for x in after["processes"] if x["id"] in ours and x.get("values", {}).get(CURVED, "off") != "off"]
        after["processes"] = [{**x, "values": {**x["values"], CURVED: "off"}} if x in curved else x for x in after["processes"]]
    for p, old in pairs:
        slots = [{**s, "filament": place[s["filament"]]} for s in p["slots"]]
        if not old:
            after["printers"].append({**p, "process": place[p["process"]], "slots": slots})
            continue
        # One made on the page has no purge line and no plate of ours yet. Only the first time: whoever takes them out later means it
        more = {k: template["printer"][k] for k in ("machine", "plate")} if first and old.get("model") == p["model"] else {}
        after["printers"][after["printers"].index(old)] = {**more, **old, "slots": [*old["slots"], *slots[len(old["slots"]):]]}
    return {**have, **after}, {(old or p)["id"]: p["name"] for p, old in pairs}


def seed_slicer(printers, template, host):
    head, run, say = {"Host": host}, f"loft-setup-{uuid.uuid4()}", []  # one id per run: a retry does not write twice
    have = call("Slicer tab", "GET", f"{PANCAKE}/library", **head)["document"]
    after, ours = merge(have, printers, template)
    if after != have:
        first = not have["printers"]
        call("Slicer tab", "PUT", f"{PANCAKE}/library", {"operationId": run, "expectedRevision": have["revision"], "document": {
            **after, **({"schema": template["schema"]} if first else {})}}, **head)
        if first:  # nobody has chosen a printer yet: the first one, and no "Set up printer" window
            prefs = call("Slicer tab", "GET", f"{PANCAKE}/preferences", **head)
            call("Slicer tab", "PUT", f"{PANCAKE}/preferences", {"operationId": run, "expectedRevision": prefs["revision"], "document": {
                **prefs["document"], "orca.printer": next(iter(ours)), "orca.vendor": "Anycubic", "orca.setup": "1"}}, **head)
        say.append("Slicer tab: first presets" if first else "Slicer tab: printers, slots or presets added")
        flat = [x["name"] for x in have["processes"] if x not in after["processes"]]
        say += [f"Slicer tab: flat layers instead of curved tops in {', '.join(flat)} (the Print tab refuses curved ones)"] if flat else []
    known = {c["printer"]: c for c in call("Slicer tab", "GET", f"{PANCAKE}/printer-connections", **head)["connections"]}
    for p in call("Slicer tab", "GET", f"{PANCAKE}/library", **head)["document"]["printers"]:
        # The "key" is no secret: it tells the inbox which printer the file was sliced for. It cannot be read back, so the name,
        # which is always written together with it, is compared instead. A printer added on the page belongs to no printer here.
        name, link = ours.get(p["id"], "Print tab"), known.get(p["id"], {})
        if (link.get("url"), link.get("name")) != (INBOX, name):
            call("Slicer tab", "PUT", f"{PANCAKE}/printer-connections/{urllib.parse.quote(p['id'], safe='')}",
                 {"kind": "octoprint", "name": name, "url": INBOX, "key": slug(name) if p["id"] in ours else "none"}, **head)
            say.append(f"Slicer tab: files for {p['name']} go to the Print tab")
    return say


def main(env=os.environ, here=pathlib.Path(__file__).resolve().parent, keys=pathlib.Path("/keys/gate.key"), boot=pathlib.Path("/boot/system.key")):
    try:
        printers, mail = read_printers(env.get("PRINTERS")), read_mail(env)
    except Wrong as e:
        raise SystemExit(f"setup: {e}") from None
    link = (env.get("SITE_URL") or "").strip()
    if link and not re.fullmatch(r"https?://[^\s/]+(/\S*)?", link):
        raise SystemExit("setup: SITE_URL must start with http:// or https://")
    gate, system = (place.read_text(encoding="ascii").strip() for place in (keys, boot))
    template = json.loads((here / "slicer.json").read_text(encoding="utf-8"))
    done = seed_site(printers, mail, link, system) + seed_print(printers, gate) + seed_slicer(
        printers, template, (env.get("SLICER_HOST") or "localhost").split(",")[0].strip() or "localhost")
    print("setup:", "; ".join(done) if done else "nothing to change")


if __name__ == "__main__":
    sys.exit(main())
