"""Profile pools, merging, and per-line export with llvm-profdata and llvm-cov."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

PROFDATA = "llvm-profdata-21"
COV = "llvm-cov-21"
READELF = "llvm-readelf-21"


def clear_pools(pools: list, log) -> None:
    """Remove profiles that an earlier step left in the pool directories."""
    for pool in pools:
        left = sorted(Path(pool).glob("*.profraw"))
        if left:
            log("removing %d leftover profiles in %s" % (len(left), pool))
        for f in left:
            f.unlink()


def collect(pools: list, dest: Path) -> list:
    """Move the pool files into dest. Call only when no instrumented process runs."""
    dest.mkdir(parents=True, exist_ok=True)
    moved = []
    for i, pool in enumerate(pools):
        for f in sorted(Path(pool).glob("*.profraw")):
            target = dest / ("%d-%s" % (i, f.name))
            shutil.move(str(f), str(target))
            moved.append(target)
    return moved


def has_coverage(obj: Path) -> bool:
    """Whether an object contains instrumented code. A test binary has none when the C build
    makes no library that could be compiled into it."""
    run = subprocess.run([READELF, "-S", "-W", str(obj)], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    if run.returncode != 0:
        raise RuntimeError("llvm-readelf of %s failed:\n%s" % (obj, run.stderr[-4000:]))
    return "__llvm_covmap" in run.stdout


def merge(raw_files: list, out: Path) -> None:
    """Merge raw profiles into one indexed profile; with no input, write an empty profile."""
    out.parent.mkdir(parents=True, exist_ok=True)
    if raw_files:
        inputs = [str(f) for f in raw_files]
    else:
        empty = out.with_suffix(".proftext")
        empty.write_text("")
        inputs = [str(empty)]
    run = subprocess.run([PROFDATA, "merge", "-sparse", "-o", str(out)] + inputs,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if run.returncode != 0:
        raise RuntimeError("llvm-profdata merge failed:\n" + run.stdout[-4000:])


def export_lines(obj: Path, profdata: Path) -> dict:
    """{absolute source path: {line: count}} for the instrumented lines of one object.

    A line is instrumented when llvm-cov maps it (the lcov DA records)."""
    run = subprocess.run([COV, "export", "-format=lcov", "-skip-functions",
                          "-instr-profile=" + str(profdata), str(obj)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if run.returncode != 0:
        raise RuntimeError("llvm-cov export of %s failed:\n%s" % (obj, run.stderr[-4000:]))
    out = {}
    current = None
    for line in run.stdout.splitlines():
        if line.startswith("SF:"):
            current = out.setdefault(line[3:], {})
        elif line.startswith("DA:") and current is not None:
            fields = line[3:].split(",")
            n, count = int(fields[0]), int(fields[1])
            current[n] = current.get(n, 0) + count
        elif line == "end_of_record":
            current = None
    return out
