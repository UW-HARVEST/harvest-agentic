"""Hashes of the inputs, the coverage.json of a test set, and where it is written."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Callable, Optional

import cbuild
from gtest_tests import PRNG_SEED

SCHEMA_VERSION = 1
TOOL_DIR = Path(__file__).resolve().parent


def hash_files(roots: list, base: Path, ignore: Callable = lambda directory, names: []) -> str:
    """SHA-256 over the sorted relative paths and contents of files and symbolic links.
    `ignore` is a filter as for shutil.copytree."""
    lines = []

    def add(path: Path) -> None:
        rel = path.relative_to(base).as_posix()
        if path.is_symlink():
            lines.append("link %s %s" % (os.readlink(path), rel))
        elif path.is_file():
            with open(path, "rb") as f:
                lines.append("file %s %s" % (hashlib.file_digest(f, "sha256").hexdigest(), rel))

    for root in roots:
        if root.is_symlink() or not root.is_dir():
            add(root)
            continue
        for directory, dirs, files in os.walk(root):
            left_out = set(ignore(directory, dirs + files))
            for name in files + [d for d in dirs if (Path(directory) / d).is_symlink()]:
                if name not in left_out:
                    add(Path(directory) / name)
            dirs[:] = [d for d in dirs if d not in left_out]
    return hashlib.sha256("\n".join(sorted(lines)).encode()).hexdigest()


def hash_runner(repository: Path) -> str:
    """The hash of the sources of the harvest-bench runner, without its build directories."""
    return hash_files([repository / name for name in ("runner", "Cargo.toml", "Cargo.lock")],
                      repository, lambda directory, names: {"target", "build"} & set(names))


def git_state(directory: Path) -> dict:
    """The commit of the repository that holds the directory, and whether the directory has
    uncommitted changes."""
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(directory)] + list(args), check=True,
                              stdout=subprocess.PIPE, text=True).stdout.strip()
    return {"commit": git("rev-parse", "HEAD"),
            "uncommitted_changes": bool(git("status", "--porcelain", "--", "."))}


def tool_state() -> dict:
    clang = subprocess.run([cbuild.CC, "--version"], check=True, stdout=subprocess.PIPE,
                           text=True).stdout
    code = sorted(TOOL_DIR.glob("*.py")) + sorted(TOOL_DIR.glob("*.patch"))
    return dict(git_state(TOOL_DIR), sha256=hash_files(code, TOOL_DIR),
                clang=re.search(r"version (\S+)", clang).group(1))


def outcomes(tests: list, kind: str) -> dict:
    counts = Counter(t.status for t in tests if t.kind == kind)
    return {"total": sum(counts.values()), **{k: counts[k] for k in sorted(counts)}}


def coverage_json(*, program: str, kind: str, run: Optional[str], bench: dict, tests_sha256: str,
                  tool: dict, options, fuzztest: Optional[str], universe: dict, c: cbuild.CBuild,
                  source_root: Path, repetitions: list) -> dict:
    """The archived result of one test set. The first repetition gives the numbers."""
    first = repetitions[0]
    files = {rel: {"executed": len(first["executed"].get(rel, ())), "instrumented": len(lines)}
             for rel, lines in sorted(universe.items())}
    executed = sum(f["executed"] for f in files.values())
    total = sum(f["instrumented"] for f in files.values())
    tests = first["tests"]
    plain, fuzz = outcomes(tests, "plain"), outcomes(tests, "fuzz")
    result = {
        "schema_version": SCHEMA_VERSION,
        "program": program,
        "test_set": {"kind": kind, "run": run, "sha256": tests_sha256},
        "coverage": {"executed_lines": executed, "instrumented_lines": total,
                     "percent": round(100.0 * executed / total, 4) if total else None},
        "tests": {"plain": plain, "fuzz": fuzz},
        "fuzz": None,
        "harvest_bench": bench,
        "tool": tool,
        "c_build": {
            "objects": [p.name for p in c.objects],
            "compiler": "clang, configured as gcc" if c.gcc_front else "clang",
            "uninstrumented_files": [
                {"file": os.path.relpath(r["source"], source_root), "reason": r["clang_error"]}
                for r in c.uninstrumented]},
        "measurement": {
            "seconds": round(first["seconds"], 1),
            "jobs": options.jobs,
            "test_timeout_seconds": options.timeout,
            "repetitions": len(repetitions),
            "repetitions_identical": all(r["executed"] == first["executed"]
                                         for r in repetitions) if len(repetitions) > 1 else None,
            "finished_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
        "not_passed": [{"name": t.name, "kind": t.kind, "status": t.status,
                        "seconds": round(t.seconds, 1), "note": t.note}
                       for t in tests if t.status != "pass"],
        "files": files,
    }
    if fuzztest is not None:
        result["fuzz"] = {"iterations": options.fuzz_iterations, "prng_seed": PRNG_SEED,
                          "fuzztest": fuzztest}
    if options.filter:
        result["test_filter"] = options.filter
    return result


def dump(data: dict) -> str:
    """JSON with one line per file and per test, so that the result is easy to compare."""
    parts = []
    for key, value in data.items():
        if key == "files":
            rows = ["  %s: %s" % (json.dumps(k), json.dumps(v)) for k, v in value.items()]
            text = "{\n" + ",\n".join(rows) + "\n }" if rows else "{}"
        elif key == "not_passed" and value:
            text = "[\n" + ",\n".join("  " + json.dumps(v) for v in value) + "\n ]"
        else:
            text = json.dumps(value)
        parts.append(" %s: %s" % (json.dumps(key), text))
    return "{\n" + ",\n".join(parts) + "\n}\n"


def write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(".%s.part" % path.name)
    part.write_text(text)
    os.replace(part, path)


def publish(source: Path, target: Path, overwrite: bool) -> str:
    """Copy a finished coverage.json to its archived place. Returns what happened."""
    text = source.read_text()
    data = json.loads(text)
    if data.get("test_filter"):
        raise RuntimeError("not written to %s: --filter gives a partial result" % target)
    if data["harvest_bench"]["uncommitted_changes"]:
        raise RuntimeError("not written to %s: harvest-bench had uncommitted changes in this "
                           "program when it was measured, so the commit does not identify it; "
                           "to measure again, delete %s" % (target, source.parent))
    if target.exists():
        if target.read_text() == text:
            return "already in %s" % target
        if not overwrite:
            raise RuntimeError("%s exists with another result; use --overwrite" % target)
    write_atomically(target, text)
    return "written to %s" % target
