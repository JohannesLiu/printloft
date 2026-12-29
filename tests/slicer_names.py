#!/usr/bin/env python3
"""Does the Slicer tab still use the names that our style sheet (layer/loft-slicer.css) and layer/loft.js build on?

  python3 tests/slicer_names.py http://127.0.0.1:8765            look at a running site; exit 3 = a name is gone
  python3 tests/slicer_names.py http://127.0.0.1:8765 --write    and note the names in slicer_names.json for test_pages.py

Run it after changing the PancakeSlicer version in compose.yaml. That page is built in another container, so the site cannot check it at
start the way it checks the pages of PrintFloor and kobra-s1-print. Starting from the page, every script and style sheet is fetched,
including those that are only loaded when needed.
"""
import http.client
import json
import pathlib
import re
import sys
import time
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
NOTED = HERE / "slicer_names.json"
TEXTS = ('id="root"', "Open G-code", "/api/drafts", "onPick", "Uploaded to $", " (ready to start)`", "You can start the print right from your printer's screen.")  # loft.js looks for these on that page


def wanted(launcher: str, theme: str, script: str) -> tuple:
    """(the names we use, the variables among them that we set). names() is the one from launcher.py itself."""
    ns = {"re": re}
    exec(launcher[launcher.index("def names("):launcher.index("def missing(")], ns)
    found = [a or b for _, a, _, b in re.findall(r"""(?:page|now)\.querySelector(?:All)?\((["'])(.+?)\1\)|named\((["'])(.+?)\3""", script)]
    return ns["names"](theme + "".join(s + " {}\n" for s in found))


def digest() -> str:
    """The PancakeSlicer image that compose.yaml names."""
    return re.search(r"pancakeslicer:\S+@(sha256:[0-9a-f]{64})", (HERE.parent / "compose.yaml").read_text(encoding="utf-8"))[1]


def fetch(site: str) -> dict:
    def get(at):
        for wait in (3, 0):
            try:
                text, why = urllib.request.urlopen(site + at, timeout=60).read().decode(), "empty, or not what it should be"
            except (OSError, ValueError, http.client.HTTPException) as e:
                text, why = "", e
            if text.strip() and text.lstrip().startswith("<") == (at == "/slicer/"):
                return text
            time.sleep(wait)
        sys.exit(f"cannot get {at}: {why}")
    files, todo = {}, ["/slicer/"]
    while todo:
        at = todo.pop()
        files[at] = get(at)
        todo += {urllib.parse.urljoin(at, f) for f in re.findall(r"""["'`]([\w./-]*-[\w-]{8,}\.(?:js|css))["'`]""", files[at])} - {*files, *todo}
    return files


def gone(files: dict, names, sets) -> list:
    css, js = ("\n".join(text for at, text in files.items() if at.endswith(kind)) for kind in (".css", ".js"))

    def there(n):
        word = r"(?<![\w-])" + re.escape(n.lstrip(".#")) + r"(?![\w-])"
        quoted = re.search(r"""["'`]""" + word + r"""["'`]""", js)
        if n[0] == ".":
            return re.search(r"\." + word, css) and (quoted or n != ".orca-parity")
        if n[0] == "-":
            return quoted or re.search(r"var\(" + word if n in sets else word + r"\s*:", css + js)
        if n[0] != "[":
            return quoted or re.search("<" + word, files["/slicer/"])
        key, value = re.match(r"""\[([\w-]+)[*~|^$]?=?["']?([^"'\]]*)""", n).groups()
        if key == "src":  # the address of an icon is put together from parts: /images/ + dark/ + name
            return all(part in js for part in re.findall(r"/?[\w-]+/|\.\w+", value))
        return re.search(key + r"""["'`]?[=:]["'`]?""" + (re.escape(value) + r"(?![\w-])" if value else ""), css + js)
    return sorted(n for n in names if not there(n)) + [t for t in TEXTS if t not in files["/slicer/"] + js]


def main() -> int:
    if len(sys.argv) not in (2, 3) or sys.argv[2:] not in ([], ["--write"]):
        sys.exit(__doc__)
    layer = HERE.parent / "layer"
    names, sets = wanted(*((layer / n).read_text(encoding="utf-8") for n in ("launcher.py", "loft-slicer.css", "loft.js")))
    files = fetch(sys.argv[1].rstrip("/"))
    lost = gone(files, names, sets)
    print(f"{len(names)} names, looked for in {len(files) - 1} files:", f"GONE {lost}" if lost else "all there")
    if sys.argv[2:] and not lost:
        NOTED.write_text(json.dumps({"image": digest(), "names": sorted(names)}, indent=1) + "\n", encoding="utf-8")
        print("written to", NOTED.name)
    return 3 if lost else 0


if __name__ == "__main__":
    sys.exit(main())
