#!/usr/bin/env python3
"""Fetches the source of the two upstream apps whose pages we change, at the versions compose.yaml uses, into tests/.cache.

The tests compare our layer with the real upstream pages. We do not ship copies of them; git checks that what arrives is that very commit.
Needs git and, the first time, a connection to GitHub (about 3 MB).
"""
import io
import os
import pathlib
import shutil
import subprocess
import tarfile

HERE = pathlib.Path(__file__).resolve().parent
CACHE = HERE / ".cache"
# (name, repository, commit, the folder we need, what compose.yaml must say for this commit to be the right one)
SOURCES = (
    ("pf", "https://github.com/pomeroyfamily/pf-printfloor", "48ebb1f4c30893d0777efe355f515a4e8d9b4341", "app", "pf-printfloor:0.31.0@"),   # tag v0.31.0
    ("ks", "https://github.com/mZ738/kobra-s1-print", "d4dd466fabaf51fe99b03c26b5c07d7e5eb64bad", "app", "kobra-s1-print.git#d4dd466fabaf51fe99b03c26b5c07d7e5eb64bad"),
)


def fetch() -> pathlib.Path:
    compose = (HERE.parent / "compose.yaml").read_text(encoding="utf-8")
    for name, url, commit, folder, says in SOURCES:
        if says not in compose:
            raise SystemExit(f"compose.yaml no longer uses {says!r}: put the matching commit into tests/fetch_upstream.py")
        place = CACHE / f"{name}-{commit[:12]}"
        if place.is_dir():
            continue
        work = CACHE / f"{name}.{os.getpid()}"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        run = lambda *args: subprocess.run(["git", "-C", str(work), *args], check=True, capture_output=True).stdout  # noqa: B023, E731
        try:
            run("init", "-q")
            run("fetch", "-q", "--depth", "1", url, commit)
            with tarfile.open(fileobj=io.BytesIO(run("archive", "--format=tar", commit, folder))) as tar:
                tar.extractall(work / "out", filter="data")
            (work / "out" / folder).rename(place)
        except subprocess.CalledProcessError as e:
            raise SystemExit(f"cannot fetch {url}: {' '.join(e.stderr.decode(errors='replace').split())[:300]}") from None
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return CACHE


def where(name: str) -> pathlib.Path:
    """The app folder of one of the two, fetched when it is not there yet."""
    fetch()
    return CACHE / f"{name}-{next(c for n, _, c, _, _ in SOURCES if n == name)[:12]}"


if __name__ == "__main__":
    print(fetch())
