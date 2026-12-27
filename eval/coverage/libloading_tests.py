"""Runs the libloading integration tests of a run directory (tests/*.rs) against C builds.

The tests load a "C" and a "Rust" shared library (and executables) from the paths in
C_LIB_PATH, RUST_LIB_PATH, C_BIN_PATH and RUST_BIN_PATH. Here the C side is the instrumented
C build and the Rust side is the plain C build, so only C code runs.

- The tests are built once with `cargo test --release --no-run` (default features), into
  `<work>/target`. Only integration test targets (tests/*.rs) are run: unit tests in src/
  test the Rust code alone.
- Each test runs in its own process with `--exact <name> --test-threads=1`, under
  `setarch -R` and `strace`. Ignored tests are not run (as `cargo test --release`) and are
  reported as "skip".
- The audit lists, per test, the shared libraries the process opened and the programs it
  executed. `note` names every Rust or agent-built artifact, every missing artifact or file
  in the run directory, and a test that used none of the given C artifacts.
  The details of each test are in `<work>/audit.json`, its output in `<work>/logs/`.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Optional

import procs
from common import Artifacts, Options, TestResult, matches

DEFAULT_TOOLCHAIN = "1.99.0"
MAX_BUILD_JOBS = 4
BUILD_TIMEOUT_S = 3600

_SYSTEM_DIRS = ("/usr/", "/lib/", "/lib64/", "/etc/", "/nix/store/")
_SHARED_LIB = re.compile(r"\.so(\.[0-9.]+)?$")
_SYSCALL = re.compile(r'^(openat|open|execve)\((?:[^,]*, )?"((?:[^"\\]|\\.)*)".*\)\s+=\s+(-?\d+)')


def test_files(run_copy: Path) -> list:
    """The paths that make up the test set, for its hash."""
    return [run_copy / "tests", run_copy / "Cargo.toml"]


def _cargo_env(run_copy: Path, work: Path) -> dict:
    env = dict(os.environ)
    if (run_copy / "rust-toolchain.toml").exists() or (run_copy / "rust-toolchain").exists():
        # RUSTUP_TOOLCHAIN would override the crate's own toolchain file.
        env.pop("RUSTUP_TOOLCHAIN", None)
    else:
        env["RUSTUP_TOOLCHAIN"] = DEFAULT_TOOLCHAIN
    try:
        jobs = int(env.get("CARGO_BUILD_JOBS", MAX_BUILD_JOBS))
    except ValueError:
        jobs = MAX_BUILD_JOBS
    env["CARGO_BUILD_JOBS"] = str(max(1, min(jobs, MAX_BUILD_JOBS)))
    env["CARGO_TERM_COLOR"] = "never"
    # A target/ copied with the run holds test executables whose CARGO_MANIFEST_DIR is the
    # original run directory, and cargo would take them as fresh.
    env["CARGO_TARGET_DIR"] = str(work / "target")
    return env


def _build(run_copy: Path, work: Path) -> tuple[list[tuple[str, Path]], Optional[str]]:
    """Builds the test executables. Returns [(target name, executable)] and an error text."""
    run_copy, work = Path(run_copy).resolve(), Path(work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    log = work / "cargo_build.log"
    cmd = ["cargo", "test", "--release", "--no-run",
           "--message-format=json-render-diagnostics"]
    messages = work / "cargo_messages.json"
    with open(log, "wb") as err, open(messages, "wb") as out:
        rc, timed_out = procs.run(cmd, cwd=run_copy, env=_cargo_env(run_copy, work),
                                  stdout=out, stderr=err, timeout=BUILD_TIMEOUT_S)
    if timed_out:
        return [], f"cargo build timed out after {BUILD_TIMEOUT_S} s (see {log})"
    if rc != 0:
        tail = log.read_text(errors="replace").strip().splitlines()[-5:]
        return [], f"cargo exit {rc} (see {log}): " + " | ".join(tail)
    exes = []
    for line in messages.read_text(errors="replace").splitlines():
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if (msg.get("reason") == "compiler-artifact" and msg.get("executable")
                and msg.get("profile", {}).get("test")
                and "test" in msg.get("target", {}).get("kind", [])):
            exes.append((msg["target"]["name"], Path(msg["executable"])))
    return sorted(set(exes)), None


def build_only(run_copy: Path, work: Path) -> Optional[str]:
    """Builds the tests of `run_copy`. Returns None on success, else the error text."""
    return _build(run_copy, work)[1]


def _list(exe: Path, run_copy: Path, env: dict, ignored: bool) -> list[str]:
    cmd = [str(exe), "--list", "--format=terse"] + (["--ignored"] if ignored else [])
    out = subprocess.run(cmd, cwd=run_copy, env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, timeout=300).stdout.decode(errors="replace")
    return [line[:-len(": test")] for line in out.splitlines() if line.endswith(": test")]


def _given(artifacts: Artifacts) -> dict[str, str]:
    """Real path -> role of each given artifact."""
    roles = {"c_lib": artifacts.c_lib, "plain_lib": artifacts.plain_lib,
             "c_bin": artifacts.c_bin, "plain_bin": artifacts.plain_bin}
    return {os.path.realpath(p): role for role, p in roles.items() if p and Path(p).exists()}


def _test_env(artifacts: Artifacts) -> dict:
    env = dict(artifacts.env)
    for var, path in (("C_LIB_PATH", artifacts.c_lib), ("RUST_LIB_PATH", artifacts.plain_lib),
                      ("C_BIN_PATH", artifacts.c_bin), ("RUST_BIN_PATH", artifacts.plain_bin)):
        if path and Path(path).exists():
            env[var] = str(path)
    return env


def _trace(prefix: Path, exe: Path) -> list[tuple[str, str, int, bool]]:
    """(syscall, path, result, own) of every traced call in the per-process files of strace.
    `own` is true for the test process and its threads: a process that executed no other
    program."""
    exe_real = os.path.realpath(exe)
    calls = []
    for f in sorted(prefix.parent.glob(prefix.name + ".*")):
        found = []
        for line in f.read_text(errors="replace").splitlines():
            m = _SYSCALL.match(line)
            if m:
                path = m.group(2).encode().decode("unicode_escape", errors="replace")
                found.append((m.group(1), path, int(m.group(3))))
        programs = {os.path.realpath(path) for call, path, result in found
                    if call == "execve" and result == 0}
        own = programs <= {exe_real}
        calls.extend((call, path, result, own) for call, path, result in found)
        f.unlink()
    return calls


def _audit(calls, exe: Path, run_copy: Path, work: Path, artifacts: Artifacts,
           given: dict) -> dict:
    root = os.path.realpath(run_copy)
    agent_dirs = [os.path.join(root, "target") + os.sep, os.path.join(root, "scratch") + os.sep,
                  os.path.join(os.path.realpath(work), "target") + os.sep]
    lib_file = f"lib{artifacts.lib_name}.so" if artifacts.lib_name else None
    exe_real = os.path.realpath(exe)

    def artifact_named(path: str, kind: str) -> bool:
        name = os.path.basename(path)
        if kind == "lib" or _SHARED_LIB.search(name):
            return bool(lib_file) and (name == lib_file or name.startswith(lib_file + "."))
        return bool(artifacts.bin_name) and name == artifacts.bin_name

    def artifact_like(path: str, real: str, kind: str) -> bool:
        if any(real.startswith(d) or path.startswith(d) for d in agent_dirs):
            return True
        if real.startswith(_SYSTEM_DIRS):
            return False  # for example the system libzstd that a system tool links
        return artifact_named(path, kind)

    loaded, executed, foreign, missing = [], [], [], []
    for call, path, result, own in calls:
        kind = "exec" if call == "execve" else "lib"
        real = os.path.realpath(path)
        if result < 0:
            # Another program (cmake, a compiler) probes many files; only artifacts count.
            if (own and path.startswith(root + os.sep)) or artifact_named(path, kind):
                missing.append(path)
            continue
        if kind == "lib" and not _SHARED_LIB.search(os.path.basename(path)):
            continue
        if kind == "exec" and real == exe_real:
            continue
        (executed if kind == "exec" else loaded).append(path)
        if real not in given and artifact_like(path, real, kind):
            foreign.append(path)
    used = {given[os.path.realpath(p)] for p in loaded + executed
            if os.path.realpath(p) in given}
    return {
        "loaded": sorted(set(loaded)),
        "executed": sorted(set(executed)),
        "foreign": sorted(set(foreign)),
        "missing": sorted(set(missing)),
        "given_used": sorted(used),
    }


def _note(audit: dict, given: dict) -> str:
    parts = []
    if audit["foreign"]:
        parts.append("non-interface artifact: " + ", ".join(audit["foreign"]))
    if audit["missing"]:
        parts.append("missing: " + ", ".join(audit["missing"]))
    if not {"c_lib", "c_bin"} & set(audit["given_used"]):
        parts.append("no given C artifact used")
    others = [p for p in audit["executed"]
              if p not in audit["foreign"] and os.path.realpath(p) not in given]
    if others:
        parts.append("executed: " + ", ".join(sorted({os.path.basename(p) for p in others})))
    return "; ".join(parts)


def _status(returncode: int, out: str) -> str:
    if returncode < 0 or returncode > 128:
        return "crash"
    if re.search(r"test result: ok\. 1 passed", out):
        return "pass"
    if re.search(r"test result: \w+\. \d+ passed; [1-9]", out) or returncode == 101:
        return "fail"
    if returncode == 0:
        return "fail"  # zero tests matched: the name did not select the test
    return "crash"


def _run_one(exe: Path, test: str, run_copy: Path, env: dict, work: Path, log: Path,
             timeout_s: int) -> tuple[str, float, list]:
    prefix = work / "strace" / "trace"
    prefix.parent.mkdir(parents=True, exist_ok=True)
    for stale in prefix.parent.glob(prefix.name + ".*"):
        stale.unlink()
    cmd = [shutil.which("setarch") or "setarch", "-R",
           shutil.which("strace") or "strace", "-f", "-ff", "-qq", "--seccomp-bpf",
           "-s", "4096", "-e", "trace=open,openat,execve", "-o", str(prefix), "--",
           str(exe), "--exact", test, "--test-threads=1"]
    start = time.monotonic()
    with open(log, "wb") as out:
        rc, timed_out = procs.run(cmd, timeout=timeout_s, cwd=run_copy, env=env, stdout=out,
                                  stderr=subprocess.STDOUT)
    seconds = time.monotonic() - start
    status = "timeout" if timed_out else _status(rc, log.read_text(errors="replace"))
    return status, seconds, _trace(prefix, exe)


def run(run_copy: Path, artifacts: Artifacts, work: Path, options: Options) -> list[TestResult]:
    """Builds and runs every test of `run_copy`, one process each. Returns one result per
    test, or a single "build-error" result."""
    run_copy, work = Path(run_copy).resolve(), Path(work).resolve()
    exes, error = _build(run_copy, work)
    if error:
        return [TestResult("cargo test --no-run", "build-error", 0.0, error)]
    env = _test_env(artifacts)
    given = _given(artifacts)
    results, audits = [], {}
    for target, exe in exes:
        all_tests = _list(exe, run_copy, env, ignored=False)
        ignored = set(_list(exe, run_copy, env, ignored=True))
        logs = work / "logs" / target
        logs.mkdir(parents=True, exist_ok=True)
        for test in all_tests:
            name = f"{target}::{test}"
            if not matches(name, options.filter):
                continue
            if test in ignored:
                results.append(TestResult(name, "skip", 0.0, "ignored"))
                continue
            log = logs / (re.sub(r"[^\w.-]", "_", test) + ".log")
            status, seconds, calls = _run_one(exe, test, run_copy, env, work, log,
                                             options.timeout)
            audit = _audit(calls, exe, run_copy, work, artifacts, given)
            audits[name] = dict(audit, status=status, seconds=round(seconds, 3))
            results.append(TestResult(name, status, seconds, _note(audit, given)))
    (work / "audit.json").write_text(json.dumps(audits, indent=1) + "\n")
    shutil.rmtree(work / "strace", ignore_errors=True)
    return results
