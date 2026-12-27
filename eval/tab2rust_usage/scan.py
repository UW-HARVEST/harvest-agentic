"""The data tables of a C program: a debug build and the report of "tab2rust detect"."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TAB2RUST = Path(__file__).resolve().parents[2] / "agent_skills" / "tab2rust" / "scripts" / "tab2rust.py"
MIN_ITEMS = 30  # the smallest table that tab2rust reports by default


class ScanError(Exception):
    pass


def tree_digest(tree: Path) -> str:
    """The digest of the relative paths and the contents of all files of a source tree."""
    h = hashlib.sha256()
    for path in sorted(p for p in tree.rglob("*") if p.is_file()):
        h.update(str(path.relative_to(tree)).encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def scan(source: Path, source_digest: str, work: Path, jobs: int) -> dict:
    """{version, tables, all, repetitive, compiled} of the C program in the directory source.

    tables: the arrays that tab2rust reports by default (MIN_ITEMS or more items in the C text).
    all: the arrays of any size. The comments in a translation can also name small arrays.
    compiled: the source files that the compiler read in the build.
    The build and the reports are in work. A second call with equal inputs reuses the result."""
    programs = [Path(__file__), *sorted(TAB2RUST.parent.rglob("*.py"))]
    key = hashlib.sha256("\0".join([source_digest, *(p.read_text() for p in programs)]).encode())
    cache = work / "scan.json"
    if cache.exists():
        cached = json.loads(cache.read_text())
        if cached.pop("inputs") == key.hexdigest():
            return cached

    for name in ("source", "build", "tmp"):
        shutil.rmtree(work / name, ignore_errors=True)
    (work / "tmp").mkdir(parents=True)
    shutil.copytree(source, work / "source")  # the build cannot change the benchmark
    printed = _tab2rust(work, "build", str(work / "source"), "--out", str(work / "build"), "--jobs", str(jobs))
    binaries = re.findall(r"^  (/.+)$", printed, re.M)
    if not binaries or re.search(r"^  \.\.\. \d+ more", printed, re.M):
        raise ScanError(f"cannot read the list of binaries from the output of tab2rust build:\n{printed}")
    reports = {}
    for name, min_items in (("tables", MIN_ITEMS), ("all", 1)):
        path = work / f"detect-{name}.json"
        _tab2rust(work, "detect", str(work / "source"), *(x for b in binaries for x in ("--binary", b)),
                  "--min", str(min_items), "--show", "0", "--rep-show", "0", "--json", str(path))
        reports[name] = json.loads(path.read_text())
    result = {"version": "tab2rust " + reports["tables"]["version"],
              "tables": reports["tables"]["findings"], "all": reports["all"]["findings"],
              "repetitive": reports["tables"]["repetitive"],
              "compiled": sorted(_compiled(work / "source", work / "build"))}
    cache.write_text(json.dumps({"inputs": key.hexdigest(), **result}))
    return result


def _compiled(source: Path, build: Path) -> set[str]:
    """The files under source in the dependency files (*.d) that the compiler wrote."""
    found = set()
    for path in build.rglob("*.d"):
        for name in re.findall(r"(?:\\ |\S)+", path.read_text(errors="replace")):
            name = os.path.normpath(os.path.join(build, name.replace("\\ ", " ").rstrip(":")))
            if name.startswith(f"{source}{os.sep}"):
                found.add(os.path.relpath(name, source))
    if not found:
        raise ScanError(f"no dependency file in {build} names a source file")
    return found


def _tab2rust(work: Path, *args: str) -> str:
    env = dict(os.environ, TMPDIR=str(work / "tmp"), PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([sys.executable, str(TAB2RUST), *args], cwd=work, env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, errors="replace")
    (work / f"{args[0]}.log").write_text(p.stdout + p.stderr)
    if p.returncode != 0:
        raise ScanError(f"tab2rust {args[0]} failed, see {work / (args[0] + '.log')}:\n{(p.stdout + p.stderr)[-1500:]}")
    return p.stdout
