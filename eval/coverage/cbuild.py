"""CMake builds of the C reference: instrumented and plain, in the standard configuration."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Optional

CC = "clang"
CXX = "clang++"
BUILD_JOBS = "4"


def coverage_compile_flags(profile_dir: Path) -> str:
    """Clang source-based coverage in continuous mode with an online merge pool of 4 files.

    The profile path is fixed at compile time, so test processes need no environment
    variable. -fprofile-continuous adds the %c specifier itself.

    The processes of a pool, and the threads of a process, update the same mapped
    counters. Ordinary counters are incremented without atomics, and lost increments make
    derived region counts (count expressions) underflow, so lines that never ran look
    executed. Single-byte counters only record "executed": each region has its own byte,
    which is set and never incremented, so concurrent updates cannot be lost and no count
    is derived. Atomic increments (-fprofile-update=atomic) also avoid the problem but make
    instrumented code several times slower."""
    return ("-fprofile-instr-generate=%s/%%4m.profraw -fcoverage-mapping -fprofile-continuous"
            " -mllvm -enable-single-byte-coverage=true" % profile_dir)


COVERAGE_LINK_FLAGS = "-fprofile-instr-generate"


def build_env() -> dict:
    env = dict(os.environ)
    env["CMAKE_BUILD_PARALLEL_LEVEL"] = BUILD_JOBS
    # A compiler cache could return objects whose coverage mapping names other paths.
    env["CCACHE_DISABLE"] = "1"
    for name in ("CFLAGS", "CXXFLAGS", "LDFLAGS", "CPPFLAGS"):
        env.pop(name, None)
    return env


def run_logged(cmd: list, log: Path, cwd: Optional[Path] = None, env: Optional[dict] = None) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a") as f:
        f.write("$ " + " ".join(str(c) for c in cmd) + "\n")
        f.flush()
        rc = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env or build_env(),
                            stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL).returncode
    if rc != 0:
        raise RuntimeError("command failed (exit %d), see %s: %s" % (rc, log, " ".join(map(str, cmd))))


def write_file_api_query(build: Path) -> None:
    query = build / ".cmake" / "api" / "v1" / "query"
    query.mkdir(parents=True, exist_ok=True)
    (query / "codemodel-v2").touch()


def read_targets(build: Path) -> dict:
    """{target name: (type, absolute artifact path or None)} from the CMake file API reply."""
    reply = build / ".cmake" / "api" / "v1" / "reply"
    index = sorted(reply.glob("index-*.json"))
    if not index:
        raise RuntimeError("CMake wrote no file-API reply in %s" % reply)
    objects = json.loads(index[-1].read_text())["objects"]
    codemodel = [o for o in objects if o["kind"] == "codemodel"][0]
    model = json.loads((reply / codemodel["jsonFile"]).read_text())
    out = {}
    for t in model["configurations"][0]["targets"]:
        target = json.loads((reply / t["jsonFile"]).read_text())
        artifact = None
        if target.get("artifacts"):
            p = Path(target["artifacts"][0]["path"])
            artifact = p if p.is_absolute() else build / p
        out[target["name"]] = (target["type"], artifact)
    return out


def pick(targets: dict, wanted: Optional[str], kind: str) -> Path:
    """The declared target, or without a declared name the only target of the wanted kind."""
    names = [n for n, (t, _) in targets.items() if (n == wanted if wanted else t == kind)]
    if len(names) != 1:
        raise RuntimeError("cannot pick the %s target %r from %s" % (kind, wanted, sorted(targets)))
    t, artifact = targets[names[0]]
    if t != kind or artifact is None:
        raise RuntimeError("target %s is a %s without the expected %s artifact" % (names[0], t, kind))
    return artifact


def build_reference(test_case: Path, build: Path, program: dict, log: Path,
                    profile_dir: Optional[Path]) -> tuple:
    """Build test_case with the standard configuration (as harvest-bench builds it).

    With profile_dir, the build is instrumented and its profiles go to profile_dir.
    Returns (lib path or None, exe path or None)."""
    build.mkdir(parents=True, exist_ok=True)
    write_file_api_query(build)
    cmd = ["cmake", "-S", test_case, "-B", build, "-G", "Ninja",
           "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_POLICY_VERSION_MINIMUM=3.10",
           "-DCMAKE_C_COMPILER=" + CC, "-DCMAKE_CXX_COMPILER=" + CXX]
    if profile_dir is not None:
        profile_dir.mkdir(parents=True, exist_ok=True)
        flags = coverage_compile_flags(profile_dir)
        cmd += ["-DCMAKE_C_FLAGS=" + flags, "-DCMAKE_CXX_FLAGS=" + flags]
        for kind in ("EXE", "SHARED", "MODULE"):
            cmd.append("-DCMAKE_%s_LINKER_FLAGS=%s" % (kind, COVERAGE_LINK_FLAGS))
    run_logged(cmd, log)
    run_logged(["cmake", "--build", build, "--parallel", BUILD_JOBS], log)
    targets = read_targets(build)
    lib = bin_ = None
    if program.get("lib") is not None:
        lib = pick(targets, program["lib"].get("c_target"), "SHARED_LIBRARY")
    if program.get("bin") is not None:
        bin_ = pick(targets, program["bin"].get("c_target"), "EXECUTABLE")
    return lib, bin_
