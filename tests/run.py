#!/usr/bin/env python3
"""Runs all tests.

  python3 tests/run.py            everything, plus a part of the deliberate faults (a few minutes)
  python3 tests/run.py --quick    everything, without the deliberate faults
  python3 tests/run.py --all      everything, with every deliberate fault

TEST_WORKERS=4 python3 tests/run.py    at most this many at a time (up to 6 without it)

A deliberate fault: the test breaks one line of our code in memory and expects a check to complain. That shows that the check works.
Needs Python 3.12 or newer, node, git, a Chromium (the one that Playwright installs, or LOFT_CHROME=/path/to/chrome) and the Liberation Sans font.
The README shows, under "Tests", how to get them. The first run fetches the source of two upstream apps from GitHub (fetch_upstream.py).
No printer, no Docker. Nothing outside this folder is changed.
"""
import os
import pathlib
import shutil
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
TESTS = ("test_setup.py", "test_farm.py", "test_api_v1.py", "test_pages.py")


def main(args: list) -> int:
    if args not in ([], ["--quick"], ["--all"]):
        print(__doc__)
        return 2
    if sys.version_info < (3, 12):
        print("Python 3.12 or newer is needed.")
        return 2
    if missing := [tool for tool in ("node", "git") if not shutil.which(tool)]:
        print(f"not found: {', '.join(missing)}")
        return 2
    sys.path.insert(0, str(HERE))
    from test_pages import no_browser  # noqa: PLC0415 - after the checks above, because it needs a new Python itself
    if lacks := no_browser():
        print(lacks)
        return 2
    failed = []
    for name in TESTS:
        started = time.monotonic()
        print(f"== {name}", flush=True)
        done = subprocess.run([sys.executable, str(HERE / name), *args],
                              env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"})
        print(f"   {'passed' if not done.returncode else 'FAILED'} in {time.monotonic() - started:.0f} s\n", flush=True)
        failed += [name] if done.returncode else []
    print(f"FAILED: {', '.join(failed)}" if failed else "All tests passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
