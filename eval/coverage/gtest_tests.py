"""Adapter for HARVEST verify tests: GoogleTest and FuzzTest files in verify_env/.

The C reference is compiled into the test binary (target c_under_test) and is the only C
code of the binary, so coverage flags given through CMAKE_C_FLAGS instrument only it. The
translated Rust enters only through RUST_LIB_PATH, C_BIN_PATH and RUST_BIN_PATH; these
point at the plain and instrumented C builds."""
from __future__ import annotations

import os
import re
import resource
import shutil
import signal
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cbuild import (BUILD_JOBS, CC, COVERAGE_LINK_FLAGS, CXX, coverage_compile_flags,
                    run_logged)
from common import Artifacts, TestResult

# FuzzTest in unit-test mode runs each FUZZ_TEST until the first of 10,000 iterations
# or FUZZTEST_FUZZ_FOR. With a fixed seed and a long time limit, the run is the fixed
# 10,000 iterations.
FUZZ_ENV = {"FUZZTEST_PRNG_SEED": "AQIDBAUGBwgJCgsMDQ4PEA", "FUZZTEST_FUZZ_FOR": "24h"}
AS_LIMIT_BYTES = 2048 << 20  # the address-space limit of verify_env/run_tests.sh
LOG_LIMIT = 1 << 20
_running = set()  # process groups of the tests that run now


def build_dir(work: Path) -> Path:
    return work / "gtest-build"


def profile_dir(work: Path) -> Path:
    return work / "gtest-profiles"


def instrumented_objects(run_copy: Path, work: Path) -> list:
    """[(object, profile pool directory, C source root of the object)]."""
    return [(build_dir(work) / "verification_tests", profile_dir(work),
             run_copy / ".harvest" / "c_src")]


def build(run_copy: Path, work: Path, log: Path) -> Path:
    env_dir = run_copy / "verify_env"
    c_src = run_copy / ".harvest" / "c_src"
    # Templates without HARVEST_C_SRC read the C source from ../inputs/c_src.
    inputs = run_copy / "inputs" / "c_src"
    if not inputs.exists():
        inputs.parent.mkdir(exist_ok=True)
        inputs.symlink_to(Path("..") / ".harvest" / "c_src")
    build = build_dir(work)
    profile_dir(work).mkdir(parents=True, exist_ok=True)
    flags = coverage_compile_flags(profile_dir(work))
    cmd = ["cmake", "-S", env_dir, "-B", build, "-G", "Ninja",
           "-DCMAKE_BUILD_TYPE=RelWithDebInfo",
           "-DCMAKE_C_COMPILER=" + CC, "-DCMAKE_CXX_COMPILER=" + CXX,
           "-DHARVEST_C_SRC=%s" % c_src, "-DHARVEST_TEST_DIR=%s" % env_dir,
           "-DHARVEST_C_OPTIONS=",
           "-DCMAKE_C_FLAGS=" + flags,
           "-DCMAKE_EXE_LINKER_FLAGS=" + COVERAGE_LINK_FLAGS]
    run_logged(cmd, log)
    run_logged(["cmake", "--build", build, "--parallel", BUILD_JOBS,
                "--target", "verification_tests"], log)
    return build / "verification_tests"


def list_tests(binary: Path, env: dict) -> list:
    out = subprocess.run([str(binary), "--gtest_list_tests"], env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, errors="replace",
                         stdin=subprocess.DEVNULL, timeout=600)
    if out.returncode != 0:
        raise RuntimeError("--gtest_list_tests failed:\n" + out.stdout[-4000:])
    names, suite = [], None
    for line in out.stdout.splitlines():
        if not line.strip():
            continue
        if not line.startswith(" "):
            suite = line.split("#")[0].strip()
            if not suite.endswith("."):
                suite = None  # not a suite line (framework output)
        elif suite is not None:
            names.append(suite + line.split("#")[0].strip())
    return names


def _limits():
    resource.setrlimit(resource.RLIMIT_AS, (AS_LIMIT_BYTES, AS_LIMIT_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _first_failure(text: str) -> str:
    """A short cause: the symbols the plain library lacks, else the first failure message."""
    missing = sorted(set(re.findall(r"symbol not found in Rust library: (\w+)", text)))
    if missing:
        return "undefined symbol in the plain C library: " + ", ".join(missing)
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if "Failure" in line or "error:" in line or "Check failed" in line:
            detail = " ".join(l.strip() for l in lines[i:i + 4] if l.strip())
            return detail[:300]
    return ""


def run_one(binary: Path, name: str, env: dict, cwd: Path, scratch: Path, logs: Path,
            timeout_s: int) -> TestResult:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    tmp = scratch / safe
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "home").mkdir(parents=True)
    env = dict(env, TMPDIR=str(tmp), HOME=str(tmp / "home"))
    log = logs / (safe + ".log")
    start = time.monotonic()
    timed_out = False
    with open(log, "w+b") as f:
        proc = subprocess.Popen(["setarch", "-R", str(binary), "--gtest_filter=" + name],
                                cwd=cwd, env=env, stdout=f, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True,
                                preexec_fn=_limits)
        _running.add(proc.pid)
        try:
            rc = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(proc.pid, signal.SIGKILL)
            rc = proc.wait()
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # children the test left behind
        except ProcessLookupError:
            pass
        _running.discard(proc.pid)
        seconds = time.monotonic() - start
        if f.tell() > LOG_LIMIT:
            f.truncate(LOG_LIMIT)
        f.seek(0)
        text = f.read().decode("utf-8", "replace")
    shutil.rmtree(tmp, ignore_errors=True)
    if timed_out:
        return TestResult(name, "timeout", seconds, "safety cap of %d s; result not deterministic"
                          % timeout_s)
    if rc < 0:
        return TestResult(name, "crash", seconds, "signal %s; %s" % (
            signal.Signals(-rc).name, _first_failure(text)))
    if "Running 0 tests" in text:
        note = "disabled test" if ".DISABLED_" in name or name.startswith("DISABLED_") \
            else "the filter selected no test"
        return TestResult(name, "skip", seconds, note)
    if rc == 0:
        if "[  SKIPPED ]" in text:
            return TestResult(name, "skip", seconds, _first_failure(text))
        return TestResult(name, "pass", seconds)
    return TestResult(name, "fail", seconds, "exit %d; %s" % (rc, _first_failure(text)))


def run(run_copy: Path, artifacts: Artifacts, work: Path, timeout_s: int,
        jobs: int = 3) -> list:
    work.mkdir(parents=True, exist_ok=True)
    logs = work / "logs"
    logs.mkdir(exist_ok=True)
    try:
        binary = build(run_copy, work, logs / "build.log")
    except RuntimeError as e:
        return [TestResult("<build>", "build-error", 0.0, str(e))]
    env = dict(artifacts.env)
    env.update(FUZZ_ENV)
    if artifacts.plain_lib is not None:
        env["RUST_LIB_PATH"] = str(artifacts.plain_lib)
    if artifacts.c_bin is not None:
        env["C_BIN_PATH"] = str(artifacts.c_bin)
    if artifacts.plain_bin is not None:
        env["RUST_BIN_PATH"] = str(artifacts.plain_bin)
    names = list_tests(binary, env)
    test_logs = logs / "tests"
    shutil.rmtree(test_logs, ignore_errors=True)
    test_logs.mkdir()
    scratch = work / "scratch"
    pool = ThreadPoolExecutor(max_workers=jobs)
    try:
        return list(pool.map(
            lambda n: run_one(binary, n, env, run_copy, scratch, test_logs, timeout_s), names))
    except BaseException:
        # Interrupted: stop the tests, which run in their own sessions.
        pool.shutdown(wait=False, cancel_futures=True)
        for pgid in list(_running):
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        raise
    finally:
        pool.shutdown(wait=True)
