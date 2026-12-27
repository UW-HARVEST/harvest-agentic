"""Adapter for HARVEST verify tests: GoogleTest and FuzzTest files in verify_env/.

The C reference is compiled into the test binary (target c_under_test) and is the only C
code of the binary, so coverage flags given through CMAKE_C_FLAGS instrument only it. The
translated Rust enters only through RUST_LIB_PATH, C_BIN_PATH and RUST_BIN_PATH; these
point at the plain and instrumented C builds."""
from __future__ import annotations

import re
import shutil
import signal
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import fuzztest_source
import procs
import profiles
from cbuild import (BUILD_JOBS, CC, COVERAGE_LINK_FLAGS, CXX, GCC_FRONT, coverage_compile_flags,
                    fresh_dir, front_env, run_logged)
from common import Artifacts, Options, TestResult, matches

# FuzzTest in unit-test mode runs each FUZZ_TEST until the first of a number of iterations
# (see fuzztest_source.py) or FUZZTEST_FUZZ_FOR. With a fixed seed and a long time limit, the
# run is that fixed number of iterations.
PRNG_SEED = "AQIDBAUGBwgJCgsMDQ4PEA"
AS_LIMIT_BYTES = 2048 << 20  # the address-space limit of verify_env/run_tests.sh
LOG_LIMIT = 1 << 20


def test_files(run_copy: Path) -> list:
    """The paths that make up the test set, for its hash."""
    return [run_copy / "verify_env"]


def build_dir(work: Path) -> Path:
    return work / "gtest-build"


def profile_dir(work: Path) -> Path:
    return work / "gtest-profiles"


def instrumented_objects(run_copy: Path, work: Path) -> list:
    """[(object, profile pool directory, C source root of the object)]."""
    return [(build_dir(work) / "verification_tests", profile_dir(work),
             run_copy / ".harvest" / "c_src")]


def build(run_copy: Path, work: Path, log: Path, gcc_front: bool, fuzztest: Path,
          key: str) -> Path:
    env_dir = run_copy / "verify_env"
    c_src = run_copy / ".harvest" / "c_src"
    # Templates without HARVEST_C_SRC read the C source from ../inputs/c_src.
    inputs = run_copy / "inputs" / "c_src"
    if not inputs.exists():
        inputs.parent.mkdir(exist_ok=True)
        inputs.symlink_to(Path("..") / ".harvest" / "c_src")
    build = build_dir(work)
    fresh_dir(build, key)
    profile_dir(work).mkdir(parents=True, exist_ok=True)
    flags = coverage_compile_flags(profile_dir(work))
    cmd = ["cmake", "-S", env_dir, "-B", build, "-G", "Ninja",
           "-DCMAKE_BUILD_TYPE=RelWithDebInfo",
           "-DCMAKE_C_COMPILER=%s" % (GCC_FRONT if gcc_front else CC),
           "-DCMAKE_CXX_COMPILER=" + CXX,
           "-DFETCHCONTENT_SOURCE_DIR_FUZZTEST=%s" % fuzztest,
           "-DHARVEST_C_SRC=%s" % c_src, "-DHARVEST_TEST_DIR=%s" % env_dir,
           "-DHARVEST_C_OPTIONS=",
           "-DCMAKE_C_FLAGS=" + flags]
    binary = build / "verification_tests"

    def make(link_flags: str) -> None:
        run_logged(cmd + ["-DCMAKE_EXE_LINKER_FLAGS=" + link_flags], log,
                   env=front_env(build, configure=True) if gcc_front else None)
        run_logged(["cmake", "--build", build, "--parallel", BUILD_JOBS,
                    "--target", "verification_tests"], log,
                   env=front_env(build, configure=False) if gcc_front else None)

    make(COVERAGE_LINK_FLAGS)
    if not profiles.has_coverage(binary):
        # No C reference is compiled in, so nothing gives the profile runtime a file name, and
        # each process would write default.profraw into its working directory.
        make("")
    fuzztest_source.check_binary(binary)
    return binary


def list_tests(binary: Path, env: dict) -> list:
    """[(test name, "plain" or "fuzz")] in the order of the binary."""
    def output(flag: str) -> str:
        out = subprocess.run([str(binary), flag], env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, errors="replace",
                             stdin=subprocess.DEVNULL, timeout=600, cwd=binary.parent)
        if out.returncode != 0:
            raise RuntimeError("%s failed:\n%s" % (flag, out.stdout[-4000:]))
        return out.stdout

    fuzz = set(re.findall(r"^\[\*\] Fuzz test: (\S+)", output("--list_fuzz_tests"), re.M))
    names, suite = [], None
    for line in output("--gtest_list_tests").splitlines():
        if not line.strip():
            continue
        if not line.startswith(" "):
            suite = line.split("#")[0].strip()
            if not suite.endswith("."):
                suite = None  # not a suite line (framework output)
        elif suite is not None:
            names.append(suite + line.split("#")[0].strip())
    unknown = fuzz - set(names)
    if unknown:
        raise RuntimeError("fuzz tests that --gtest_list_tests does not list: %s" % sorted(unknown))
    return [(n, "fuzz" if n in fuzz else "plain") for n in names]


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


def run_one(binary: Path, name: str, env: dict, cwd: Path, tmp: Path, log: Path,
            timeout_s: int) -> TestResult:
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "home").mkdir(parents=True)
    env = dict(env, TMPDIR=str(tmp), HOME=str(tmp / "home"))
    start = time.monotonic()
    with open(log, "w+b") as f:
        rc, timed_out = procs.run(
            ["setarch", "-R", binary, "--gtest_filter=" + name], timeout=timeout_s,
            limit_as=AS_LIMIT_BYTES, cwd=cwd, env=env, stdout=f, stderr=subprocess.STDOUT)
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


def run(run_copy: Path, artifacts: Artifacts, work: Path, scratch: Path, options: Options,
        fuzztest: Path, key: str) -> list:
    """Build and run the tests. `scratch` holds the temporary directories of the tests; its path
    is short, because tests make Unix sockets there (at most 107 bytes)."""
    work.mkdir(parents=True, exist_ok=True)
    logs = work / "logs"
    logs.mkdir(exist_ok=True)
    try:
        binary = build(run_copy, work, logs / "build.log", artifacts.gcc_front, fuzztest, key)
    except RuntimeError as e:
        return [TestResult("<build>", "build-error", 0.0, str(e))]
    env = dict(artifacts.env, FUZZTEST_PRNG_SEED=PRNG_SEED, FUZZTEST_FUZZ_FOR="24h")
    env[fuzztest_source.ITERATIONS] = str(options.fuzz_iterations)
    if artifacts.plain_lib is not None:
        env["RUST_LIB_PATH"] = str(artifacts.plain_lib)
    if artifacts.c_bin is not None:
        env["C_BIN_PATH"] = str(artifacts.c_bin)
    if artifacts.plain_bin is not None:
        env["RUST_BIN_PATH"] = str(artifacts.plain_bin)
    # The number names the temporary directory and the log. It is the same in every run, and it
    # keeps two tests apart that have the same name (GoogleTest then runs both for each).
    tests = [(i, n, kind) for i, (n, kind) in enumerate(list_tests(binary, env))
             if matches(n, options.filter)]
    test_logs = logs / "tests"
    shutil.rmtree(test_logs, ignore_errors=True)
    test_logs.mkdir()

    def one(test: tuple) -> TestResult:
        number, name, kind = test
        log = test_logs / ("%d-%s.log" % (number, re.sub(r"[^A-Za-z0-9_.-]", "_", name)))
        result = run_one(binary, name, env, run_copy, scratch / str(number), log,
                         options.timeout)
        result.kind = kind
        return result

    pool = ThreadPoolExecutor(max_workers=options.jobs)
    try:
        return list(pool.map(one, tests))
    except BaseException as e:
        # Without this, the pool would still run every queued test.
        pool.shutdown(wait=False, cancel_futures=True)
        procs.stop_all()
        pool.shutdown(wait=True)
        if isinstance(e, Exception):
            procs.allow()  # an error of this test set only; the tool goes on
        raise
    finally:
        pool.shutdown(wait=True)
