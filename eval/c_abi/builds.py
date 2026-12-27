"""Debug builds of the C program and of its translations, in the work directory."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "coverage"))
from cbuild import fresh_dir, linked_libraries, pick, read_targets, run_logged, write_file_api_query  # noqa: E402

# Not part of the translation: history, records of the framework, tests, and build directories.
NOT_COPIED = {".git", ".harvest", "verify_env", "target", "scratch"}


def digest(tree: Path, leave_out: set = frozenset()) -> str:
    """SHA-256 of the relative paths and the contents of all files, without some top-level directories."""
    h = hashlib.sha256()
    for path in sorted(p for p in tree.rglob("*") if p.relative_to(tree).parts[0] not in leave_out and p.is_file()):
        h.update(str(path.relative_to(tree)).encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def version(*command: str) -> str:
    return subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True).stdout.splitlines()[0]


def build_c(test_dir: Path, source_digest: str, work: Path) -> tuple[Path, bool]:
    """(the file that callers use, whether it is a library). It is the library that the manifest declares; else
    the only library of the same build that the declared executable links; else the executable."""
    build = work / "c"
    options = ["-DCMAKE_BUILD_TYPE=Debug", "-DCMAKE_C_FLAGS_DEBUG=-g -O0 -DNDEBUG", "-DCMAKE_C_COMPILER=gcc",
               "-DCMAKE_POLICY_VERSION_MINIMUM=3.10"]
    fresh_dir(build, json.dumps([source_digest, str(test_dir), options, version("gcc", "--version")]))
    write_file_api_query(build)
    run_logged(["cmake", "-S", test_dir / "test_case", "-B", build, *options], work / "c.log")
    run_logged(["cmake", "--build", build], work / "c.log")
    targets = read_targets(build)
    program = json.loads((test_dir / "gtest_suite" / "manifest.json").read_text()).get("program", {"lib": {}})
    if program.get("lib") is not None:
        return pick(targets, program["lib"].get("c_target"), "SHARED_LIBRARY"), True
    executable = pick(targets, program["bin"].get("c_target"), "EXECUTABLE")
    libraries = linked_libraries(executable, build)
    return (libraries[0], True) if len(libraries) == 1 else (executable, False)


def build_rust(program: Path, translation_digest: str, library: bool, work: Path, jobs: int) -> Path:
    """The shared library or the executable of a translation, from a copy of its files."""
    fresh_dir(work, json.dumps([translation_digest, version("rustc", "--version")]))
    copy, log = work / "copy", work / "cargo.log"
    if not copy.exists():
        left_out = lambda d, names: NOT_COPIED & set(names) if Path(d) == program else ()  # noqa: E731
        shutil.copytree(program, work / "copy.part", ignore=left_out, symlinks=True, dirs_exist_ok=True)
        os.replace(work / "copy.part", copy)
    env = dict(os.environ, CARGO_TARGET_DIR=str(work / "target"), CARGO_PROFILE_DEV_DEBUG="2", CARGO_INCREMENTAL="0")
    with open(log, "w") as f:
        run = subprocess.run(["cargo", "build", "--jobs", str(jobs), "--lib" if library else "--bins",
                              "--message-format=json-render-diagnostics"], cwd=copy, env=env, stdout=subprocess.PIPE, stderr=f, text=True)
    if run.returncode:
        raise RuntimeError(f"cargo build failed, see {log}")
    found = {}
    for message in map(json.loads, run.stdout.splitlines()):
        if message["reason"] == "compiler-artifact" and Path(message["manifest_path"]).parent == copy.resolve():
            kinds, name = message["target"]["kind"], message["target"]["name"]
            if library and "cdylib" in kinds:
                found[name] = next(Path(p) for p in message["filenames"] if p.endswith(".so"))
            elif not library and kinds == ["bin"]:
                found[name] = Path(message["executable"])
    if len(found) == 1:
        return next(iter(found.values()))
    if "driver" in found:  # the name that the framework gives to the executable of the program
        return found["driver"]
    raise RuntimeError(f"{program}: cannot choose the file to compare from {sorted(found)}")
