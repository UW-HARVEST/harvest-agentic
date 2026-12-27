"""CMake builds of the C reference: instrumented and plain, in the standard configuration."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import procs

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


GCC_FRONT = Path(__file__).resolve().parent / "gcc_front.py"


@dataclass
class CBuild:
    """One build of the C reference."""
    lib: Optional[Path]   # the shared library that the manifest declares
    bin: Optional[Path]   # the executable that the manifest declares
    linked: list          # other libraries of this build that lib and bin link dynamically
    gcc_front: bool       # the project refuses Clang (see gcc_front.py)
    uninstrumented: list  # [{"source", "clang_error"}]: files that only GCC compiles

    @property
    def objects(self) -> list:
        """Everything that makes up the program."""
        return [p for p in (self.lib, self.bin) if p is not None] + self.linked

    @property
    def test_lib(self) -> Optional[Path]:
        """The library for in-process tests: the declared one, else the only linked one."""
        if self.lib is None and len(self.linked) == 1:
            return self.linked[0]
        return self.lib


def build_env() -> dict:
    env = dict(os.environ)
    env["CMAKE_BUILD_PARALLEL_LEVEL"] = BUILD_JOBS
    # A compiler cache could return objects whose coverage mapping names other paths.
    env["CCACHE_DISABLE"] = "1"
    for name in ("CFLAGS", "CXXFLAGS", "LDFLAGS", "CPPFLAGS"):
        env.pop(name, None)
    return env


def front_env(build: Path, configure: bool) -> dict:
    """The environment for a build that uses gcc_front.py."""
    env = dict(build_env(), COVERAGE_CC_DIR=str(build / "gcc_front"))
    if configure:
        env["COVERAGE_CC_CONFIGURE"] = "1"
    return env


def run_logged(cmd: list, log: Path, cwd: Optional[Path] = None, env: Optional[dict] = None) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a") as f:
        f.write("$ " + " ".join(str(c) for c in cmd) + "\n")
        f.flush()
        rc, _ = procs.run(cmd, cwd=cwd, env=env or build_env(), stdout=f,
                          stderr=subprocess.STDOUT)
    if rc != 0:
        raise RuntimeError("command failed (exit %d), see %s: %s" % (rc, log, " ".join(map(str, cmd))))


def fresh_dir(build: Path, key: str) -> None:
    """Empty the build directory unless an earlier build in it had the same inputs."""
    stamp = build / ".coverage_key"
    if build.exists() and not (stamp.exists() and stamp.read_text() == key):
        shutil.rmtree(build)
    build.mkdir(parents=True, exist_ok=True)
    stamp.write_text(key)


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


def linked_libraries(artifact: Path, build: Path) -> list:
    """The shared libraries of this build that the dynamic linker loads for the artifact."""
    run = subprocess.run(["ldd", str(artifact)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, env=dict(build_env(), LC_ALL="C"))
    if run.returncode != 0 and "not a dynamic executable" not in run.stdout:
        raise RuntimeError("ldd %s failed:\n%s" % (artifact, run.stdout[-2000:]))
    if "not found" in run.stdout:
        raise RuntimeError("%s: a library is missing:\n%s" % (artifact, run.stdout[-2000:]))
    paths = [Path(m).resolve() for m in re.findall(r"=> (/.+) \(0x", run.stdout)]
    return [p for p in paths if p.is_relative_to(build.resolve())]


def build_reference(test_case: Path, build: Path, program: dict, log: Path,
                    profile_dir: Optional[Path], key: str) -> CBuild:
    """Build test_case with the standard configuration (as harvest-bench builds it).

    With profile_dir, the build is instrumented and its profiles go to profile_dir. A build
    directory that was made with another key is emptied first."""
    flags = []
    if profile_dir is not None:
        profile_dir.mkdir(parents=True, exist_ok=True)
        compile_flags = coverage_compile_flags(profile_dir)
        flags = ["-DCMAKE_C_FLAGS=" + compile_flags, "-DCMAKE_CXX_FLAGS=" + compile_flags]
        for kind in ("EXE", "SHARED", "MODULE"):
            flags.append("-DCMAKE_%s_LINKER_FLAGS=%s" % (kind, COVERAGE_LINK_FLAGS))

    def configure(cc, env):
        write_file_api_query(build)
        run_logged(["cmake", "-S", test_case, "-B", build, "-G", "Ninja",
                    "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_POLICY_VERSION_MINIMUM=3.10",
                    "-DCMAKE_C_COMPILER=%s" % cc, "-DCMAKE_CXX_COMPILER=" + CXX] + flags,
                   log, env=env)

    fresh_dir(build, key)
    front = build / "gcc_front"
    if not front.exists():
        try:
            configure(CC, None)
        except RuntimeError:
            shutil.rmtree(build)
            fresh_dir(build, key)
            configure(GCC_FRONT, front_env(build, configure=True))
            front.mkdir()
    env = front_env(build, configure=False) if front.exists() else None
    run_logged(["cmake", "--build", build, "--parallel", BUILD_JOBS], log, env=env)
    targets = read_targets(build)
    lib = bin_ = None
    if program.get("lib") is not None:
        lib = pick(targets, program["lib"].get("c_target"), "SHARED_LIBRARY")
    if program.get("bin") is not None:
        bin_ = pick(targets, program["bin"].get("c_target"), "EXECUTABLE")
    declared = {p.resolve() for p in (lib, bin_) if p is not None}
    linked = {p for a in declared for p in linked_libraries(a, build)} - declared
    records = [json.loads(f.read_text()) for f in sorted(front.glob("gcc_files/*.json"))]
    return CBuild(lib=lib, bin=bin_, linked=sorted(linked), gcc_front=front.exists(),
                  uninstrumented=sorted(records, key=lambda r: r["source"]))
