#!/usr/bin/env python3
"""Line coverage of harvest-bench C programs reached by different test sets.

All test sets of a program run against one instrumented C build of the program in its
standard configuration. Where a differential test would call the Rust translation, a plain C
build of the same configuration takes its place. See README.md."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import sys
import time
import traceback
from collections import Counter
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cbuild  # noqa: E402
import external  # noqa: E402
import fuzztest_source  # noqa: E402
import gtest_tests  # noqa: E402
import libloading_tests  # noqa: E402
import procs  # noqa: E402
import profiles  # noqa: E402
import report  # noqa: E402
import results  # noqa: E402
from common import Artifacts, Options  # noqa: E402

COPY_EXCLUDE_TOP = {"target", "scratch", ".git", "inputs"}
COPY_EXCLUDE_VERIFY_ENV = re.compile(r"^(fuzz-artifacts|build-.*|__pycache__)$")
EXTERNAL = "external"


class Log:
    def __init__(self, path: Path, name: str = ""):
        self.prefix = name + ": " if name else ""
        path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(path, "a")

    def __call__(self, msg: str) -> None:
        line = time.strftime("%H:%M:%S ") + self.prefix + msg
        self.f.write(line + "\n")
        self.f.flush()
        try:
            print(line, flush=True)
        except BrokenPipeError:
            pass  # the reader of the output is gone; the log file goes on


def program_dir(run: Path, prog: str) -> Path:
    if (run / prog).is_dir():
        return run / prog
    for child in sorted(run.iterdir()):
        if child.is_dir() and ((child / "verify_env").is_dir() or (child / "Cargo.toml").exists()):
            return child
    raise RuntimeError("no program directory in %s" % run)


def copy_filter(src: Path) -> Callable:
    """The filter (as for shutil.copytree) of what a copy of the program directory leaves out."""
    def ignore(directory, names):
        d = Path(directory)
        if d == src:
            return [n for n in names if n in COPY_EXCLUDE_TOP]
        if d == src / "verify_env":
            return [n for n in names if COPY_EXCLUDE_VERIFY_ENV.match(n)]
        return []
    return ignore


def copy_run(src: Path, dest: Path, content: str, log: Log) -> None:
    """Copy the program directory, unless the copy already has this content hash."""
    stamp = dest.with_name(dest.name + ".copied")
    if stamp.exists() and stamp.read_text() == content:
        return
    stamp.unlink(missing_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    log("copying %s to %s" % (src, dest))
    shutil.copytree(src, dest, symlinks=True, ignore=copy_filter(src))
    stamp.write_text(content)


def select_adapter(program: Path) -> tuple:
    """(kind of the test set, module that runs it) for the program directory of a run."""
    if (program / "verify_env").is_dir():
        return "harvest-verify", gtest_tests
    cargo = program / "Cargo.toml"
    if list(program.glob("tests/*.rs")) and cargo.exists():
        dev = cargo.read_text().split("[dev-dependencies]", 1)
        if len(dev) == 2 and re.search(r"^\s*libloading\b", dev[1].split("\n[", 1)[0], re.M):
            return "rust-libloading", libloading_tests
    raise RuntimeError("%s: neither verify_env/ nor libloading tests in tests/*.rs" % program)


class Universe:
    """Instrumented lines of the program's objects in the standard build, by path relative to
    test_case."""

    def __init__(self, test_case: Path, lines: dict):
        self.root = test_case.resolve()
        self.lines = lines  # {rel: set(lines)}

    def map(self, path: str, root: Path):
        """(universe rel path or None, reason) for a source file of an object built from root.

        Files of other source trees (a run's .harvest/c_src) map by their path relative to
        that tree."""
        real = Path(os.path.realpath(path))
        try:
            rel = str(real.relative_to(Path(os.path.realpath(root))))
        except ValueError:
            return None, "outside the source root"
        if rel in self.lines:
            return rel, ""
        if root.resolve() == self.root:
            return None, "outside the universe"
        return None, "no universe file at this path"


def export_mapped(objects: list, profdata: Path, universe: Universe, notes: dict):
    """Executed lines {rel: set} of all objects, and per non-standard object a line diff."""
    executed, diffs = {}, []
    for obj, root in objects:
        if not Path(obj).exists():
            notes.setdefault("missing objects", set()).add(str(obj))
            continue
        if not profiles.has_coverage(obj):
            notes.setdefault("objects without instrumented code", set()).add(str(obj))
            continue
        data = profiles.export_lines(obj, profdata)
        standard = Path(root).resolve() == universe.root
        diff = {"object": str(obj), "only_in_build": 0, "only_in_universe": 0,
                "unmapped": {}, "files": set()}
        for path, counts in data.items():
            rel, reason = universe.map(path, Path(root))
            if rel is None:
                if not standard and reason != "outside the source root":
                    diff["unmapped"][path] = "%s (%d lines)" % (reason, len(counts))
                continue
            hit = {n for n, c in counts.items() if c > 0} & universe.lines[rel]
            executed.setdefault(rel, set()).update(hit)
            if not standard:
                diff["files"].add(rel)
                inst = set(counts)
                diff["only_in_build"] += len(inst - universe.lines[rel])
                diff["only_in_universe"] += len(universe.lines[rel] - inst)
        if not standard:
            missing = sorted(set(universe.lines) - diff["files"])
            diff["universe_files_not_in_build"] = {
                "files": len(missing), "lines": sum(len(universe.lines[r]) for r in missing)}
            diff["files"] = len(diff["files"])
            diffs.append(diff)
    return executed, diffs


class Program:
    """One harvest-bench program: its C builds and the test sets to measure on them."""

    def __init__(self, bench: Path, work: Path, args, tool: dict):
        self.bench, self.args, self.tool = bench, args, tool
        self.name = bench.name
        self.root = work                    # shared by all programs
        self.work = work / self.name
        self.work.mkdir(parents=True, exist_ok=True)
        self.log = Log(work / "logs" / "coverage_eval.log", self.name)
        self.test_case = bench / "test_case"
        self.suite = bench / "gtest_suite"
        self.manifest = json.loads((self.suite / "manifest.json").read_text())
        self.options = Options(args.fuzz_iterations, args.timeout, args.jobs, args.filter)
        self.c_source = results.hash_files([self.test_case], self.test_case)
        self.bench_state = dict(results.git_state(bench), c_source_sha256=self.c_source)
        self.pool = self.work / "c" / "profiles"
        self.c: Optional[cbuild.CBuild] = None

    def build(self) -> None:
        """The C builds and the universe; only when a test set really has to be measured."""
        if self.c is not None:
            return
        start = time.monotonic()
        self.log("building the instrumented and the plain C reference")
        declared = self.manifest.get("program") or {"lib": {}}
        key = json.dumps([str(self.test_case), self.c_source, self.tool["sha256"],
                          self.tool["clang"]])
        logs = self.work / "logs"
        c = cbuild.build_reference(self.test_case, self.work / "c" / "cov", declared,
                                   logs / "build-c-cov.log", self.pool, key)
        plain = cbuild.build_reference(self.test_case, self.work / "c" / "plain", declared,
                                       logs / "build-c-plain.log", None, key)
        lib_name = None
        if c.test_lib is not None:
            lib_name = re.sub(r"\.so.*$", "", c.test_lib.name).removeprefix("lib")
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TZ": "UTC", "LC_ALL": "C",
               "LANG": "C", "TMPDIR": os.environ["TMPDIR"]}
        for name in ("HOME", "CARGO_HOME", "RUSTUP_HOME"):
            if name in os.environ:
                env[name] = os.environ[name]
        self.artifacts = Artifacts(
            c_lib=c.test_lib, c_bin=c.bin, plain_lib=plain.test_lib, plain_bin=plain.bin,
            lib_name=lib_name, bin_name=(declared.get("bin") or {}).get("name"), env=env,
            gcc_front=c.gcc_front)
        empty = self.work / "c" / "empty.profdata"
        profiles.merge([], empty)
        lines = {}
        for obj in c.objects:
            for path, counts in profiles.export_lines(obj, empty).items():
                try:
                    rel = Path(os.path.realpath(path)).relative_to(self.test_case.resolve())
                except ValueError:
                    continue
                lines.setdefault(str(rel), set()).update(counts)
        self.universe = Universe(self.test_case, lines)
        self.c = c
        self.log("C builds done in %.0f s; universe: %d instrumented lines in %d files; %s"
                 % (time.monotonic() - start, sum(map(len, lines.values())), len(lines),
                    ", ".join(p.name for p in c.objects)))
        for f in c.uninstrumented:
            self.log("not instrumented: %s: %s" % (f["source"], f["clang_error"]))

    def set_dir(self, name: str) -> Path:
        """The result directory of a test set. A trial with --filter has its own, so that it
        does not remove a complete result."""
        return self.work / ("trials" if self.options.filter else "sets") / name

    def key(self, tests: str, **more) -> dict:
        """Everything that a result depends on. An equal key means that it can be reused, also
        under another harvest-bench commit."""
        return {**more, "tests": tests, "c_source": self.c_source,
                "program": self.manifest.get("program"), "tool": self.tool["sha256"],
                "clang": self.tool["clang"], "fuzz_iterations": self.options.fuzz_iterations,
                "timeout": self.options.timeout, "filter": self.options.filter,
                "repeat": self.args.repeat}

    def external(self) -> dict:
        """The coverage.json of the external suite."""
        tests = results.hash_files([self.suite], self.suite)
        runner_hash = results.hash_runner(self.bench.parents[1])
        bench = dict(self.bench_state, suite_sha256=tests, runner_sha256=runner_hash)

        def prepare() -> tuple:
            runner = build_runner(self.bench, self.root)
            objects = [(o, self.test_case) for o in self.c.objects]
            return objects, [self.pool], lambda: external.run(
                runner, self.suite, self.c, self.work / "external", self.options.filter)
        return self.measure(EXTERNAL, "external-suite", None, tests, bench,
                            self.key(tests, runner=runner_hash), prepare)

    def run(self, run: Path) -> dict:
        """The coverage.json of the tests in a run directory."""
        src = program_dir(run, self.name)
        kind, adapter = select_adapter(src)
        ignore = copy_filter(src)
        tests = results.hash_files(adapter.test_files(src), src, ignore)
        content = results.hash_files([src], src, ignore)
        set_dir = self.work / "runs" / run.name
        copy = set_dir / src.name
        fuzztest = None
        if adapter is gtest_tests:
            fuzztest = fuzztest_source.version(src / "verify_env" / "CMakeLists.txt")[1]

        def prepare() -> tuple:
            copy_run(src, copy, content, self.log)
            objects = [(o, self.test_case) for o in self.c.objects]
            pools = [self.pool]
            if adapter is libloading_tests:
                return objects, pools, lambda: adapter.run(copy, self.artifacts, set_dir,
                                                           self.options)
            source = fuzztest_source.patched(copy / "verify_env" / "CMakeLists.txt",
                                             self.root / "fuzztest")
            for obj, obj_pool, root in adapter.instrumented_objects(copy, set_dir):
                objects.append((obj, root))
                pools.append(obj_pool)
            key = json.dumps([content, self.tool["sha256"], self.tool["clang"]])
            return objects, pools, lambda: adapter.run(
                copy, self.artifacts, set_dir, self.work / "t", self.options, source, key)
        return self.measure(run.name, kind, run.name, tests, self.bench_state,
                            self.key(tests, run=content), prepare, fuzztest)

    def measure(self, name: str, kind: str, run: Optional[str], tests_sha256: str, bench: dict,
                key: dict, prepare: Callable, fuzztest: Optional[str] = None) -> dict:
        """Measure one test set, or take the finished result with the same key."""
        out = self.set_dir(name)
        done = out / "key.json"
        if done.exists() and json.loads(done.read_text()) == key:
            self.log("test set %s: already measured" % name)
            return json.loads((out / "coverage.json").read_text())
        if out.exists():
            shutil.rmtree(out)
        self.build()
        objects, pools, run_tests = prepare()
        repetitions = [self.repetition(name, n, objects, pools, run_tests, out / ("rep%d" % n))
                       for n in range(1, self.args.repeat + 1)]
        first = repetitions[0]["executed"]
        differences = {}
        for n, rep in enumerate(repetitions[1:], 2):
            for f in sorted(set(first) | set(rep["executed"])):
                a, b = first.get(f, set()), rep["executed"].get(f, set())
                if a != b:
                    differences.setdefault("rep%d" % n, {})[f] = {
                        "only_first": sorted(a - b), "only_this": sorted(b - a)}
        data = results.coverage_json(
            program=self.name, kind=kind, run=run, bench=bench,
            tests_sha256=tests_sha256, tool=self.tool, options=self.options, fuzztest=fuzztest,
            universe=self.universe.lines, c=self.c, source_root=self.test_case,
            repetitions=repetitions)
        details = {"tests": [[t.__dict__ for t in rep["tests"]] for rep in repetitions],
                   "notes": ["%s: %s" % (k, ", ".join(sorted(v)[:20]))
                             for k, v in sorted(repetitions[0]["notes"].items())],
                   "diffs": repetitions[0]["diffs"], "repetition_differences": differences}
        lines = {"universe": {k: sorted(v) for k, v in sorted(self.universe.lines.items())},
                 "executed": {k: sorted(v) for k, v in sorted(first.items())}}
        results.write_atomically(out / "coverage.json", results.dump(data))
        results.write_atomically(out / "details.json", json.dumps(details, indent=1) + "\n")
        results.write_atomically(out / "lines.json", json.dumps(lines) + "\n")
        results.write_atomically(done, json.dumps(key) + "\n")  # last: the set is complete
        return data

    def repetition(self, name: str, number: int, objects: list, pools: list,
                   run_tests: Callable, out: Path) -> dict:
        self.check_unused(pools)
        profiles.clear_pools(pools, self.log)
        self.log("test set %s, repetition %d: running" % (name, number))
        start = time.monotonic()
        tests = run_tests()
        seconds = time.monotonic() - start
        self.check_unused(pools)
        for t in tests:
            if t.status == "build-error":
                raise RuntimeError("%s: %s" % (t.name, t.note))
        if not tests:
            raise RuntimeError("the test set has no test")
        raw = profiles.collect(pools, out / "raw")
        profiles.merge(raw, out / "merged.profdata")
        notes = {}
        executed, diffs = export_mapped(objects, out / "merged.profdata", self.universe, notes)
        shutil.rmtree(out / "raw")
        self.log("test set %s, repetition %d: %.0f s, tests %s, executed %d lines"
                 % (name, number, seconds, dict(Counter(t.status for t in tests)),
                    sum(map(len, executed.values()))))
        return {"tests": tests, "seconds": seconds, "executed": executed, "diffs": diffs,
                "notes": notes}

    def check_unused(self, pools: list) -> None:
        """A process that still writes profiles would change the result."""
        for pool in pools:
            users = procs.users_of(pool)
            if users:
                raise RuntimeError("processes %s still use the profiles in %s" % (users, pool))


def build_runner(bench: Path, work: Path) -> Path:
    """The runner of the harvest-bench repository that holds the program, so that it matches the
    suite's manifest format. It is built in the work directory."""
    repository = bench.parents[1]
    cbuild.run_logged(["cargo", "build", "--release", "--locked", "--manifest-path",
                       repository / "Cargo.toml", "--target-dir", work / "runner"],
                      work / "logs" / "build-runner.log", cwd=repository)
    return work / "runner" / "release" / "harvest-bench"


def assign_runs(benches: list, runs: list) -> dict:
    """{program name: [run directory]}. A run belongs to the --bench program that its program
    directory is named after; PROGRAM=RUN names the program explicitly."""
    names = {b.name for b in benches}
    assigned = {b.name: [] for b in benches}
    for text in runs:
        prefix, _, rest = text.partition("=")
        if rest and not Path(text).exists():
            matching, run = {prefix} & names, Path(rest)
        else:
            run = Path(text)
            matching = {n for n in names if (run / n).is_dir()}
            if not matching and len(names) == 1:
                matching = names
        if not run.is_dir():
            raise SystemExit("not a run directory: %s" % run)
        if len(matching) != 1:
            raise SystemExit("%s: no --bench for its program; give it as PROGRAM=RUN" % text)
        assigned[matching.pop()].append(run.resolve())
    return assigned


def measure_program(bench: Path, runs: list, work: Path, args, tool: dict) -> list:
    """Measure all test sets of one program. Returns summary rows. An error ends only the test
    set in which it occurs."""
    log = Log(work / "logs" / "coverage_eval.log", bench.name)
    jobs = [(EXTERNAL, None)] if args.external else []
    jobs += [(run.name, run) for run in runs]
    try:
        # Temporary files of every child process (builds, the runner, cargo, tests) stay in
        # the work directory: /tmp can be a small tmpfs.
        tmp = work / bench.name / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        os.environ.update(TMPDIR=str(tmp), TMP=str(tmp), TEMP=str(tmp))
        program = Program(bench, work, args, tool)
    except Exception as e:
        log("FAILED: %s\n%s" % (e, traceback.format_exc()))
        return [(bench.name, name, None, "FAILED: %s" % e) for name, _ in jobs]
    rows, finished = [], []
    for name, run in jobs:
        data, target = None, None
        try:
            if run is None:
                data = program.external()
                if args.external_out:
                    target = args.external_out / ("%s-%s.json" % (
                        bench.name, data["harvest_bench"]["commit"][:12]))
            else:
                data = program.run(run)
                if args.write_runs:
                    target = run / "coverage.json"
            set_dir = program.set_dir(name)
            finished.append({"name": name, "result": data,
                             "details": json.loads((set_dir / "details.json").read_text())})
            state = "measured"
            if target is not None:
                state = results.publish(set_dir / "coverage.json", target, args.overwrite)
                log(state)
        except procs.Stopping:
            raise
        except Exception as e:
            log("test set %s FAILED: %s\n%s" % (name, e, traceback.format_exc()))
            state = "FAILED: %s" % e
        rows.append((bench.name, name, data, state))
    if finished:
        report.program_report(program.work / "report.md", bench.name, finished)
        log("report: %s" % (program.work / "report.md"))
    return rows


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bench", required=True, type=Path, action="append",
                    help="harvest-bench test directory, e.g. harvest-bench/tests/lz4; repeat it "
                    "for more programs")
    ap.add_argument("--work", type=Path, default=Path("/var/tmp/coverage_eval"),
                    help="work and output directory (default: %(default)s)")
    ap.add_argument("--external", action="store_true",
                    help="measure the external suite of every --bench program")
    ap.add_argument("--write-runs", action="store_true",
                    help="write coverage.json into each measured run directory")
    ap.add_argument("--external-out", type=Path, metavar="DIR",
                    help="write the results of the external suites to "
                    "DIR/<program>-<harvest-bench commit>.json")
    ap.add_argument("--overwrite", action="store_true",
                    help="let --write-runs and --external-out replace a different result")
    ap.add_argument("--fuzz-iterations", type=int, default=1000,
                    help="inputs that each FUZZ_TEST runs (default: %(default)s)")
    ap.add_argument("--repeat", type=int, default=1, help="run every test set N times")
    ap.add_argument("--jobs", type=int, default=3, choices=range(1, 5),
                    help="test processes at once (default: %(default)s)")
    ap.add_argument("--timeout", type=int, default=1800,
                    help="safety cap in seconds for one test process (default: %(default)s)")
    ap.add_argument("--filter", metavar="PATTERN",
                    help="only the tests that a GoogleTest filter selects; for a trial")
    ap.add_argument("runs", nargs="*", metavar="[PROGRAM=]RUN",
                    help="run output directories (out_*)")
    args = ap.parse_args()
    if not args.external and not args.runs:
        ap.error("nothing to measure: give --external or run directories")
    if args.external_out and not args.external:
        ap.error("--external-out needs --external")
    if args.fuzz_iterations < 1 or args.repeat < 1:
        ap.error("--fuzz-iterations and --repeat must be positive")
    args.bench = [b.resolve() for b in args.bench]
    if len({b.name for b in args.bench}) != len(args.bench):
        ap.error("two --bench programs have the same name")
    return args


def main() -> int:
    args = parse_args()
    runs = assign_runs(args.bench, args.runs)
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    lock = open(work / ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("another coverage_eval.py uses %s" % work)
    log = Log(work / "logs" / "coverage_eval.log")
    log("coverage_eval: %s" % " ".join(sys.argv[1:]))
    procs.exit_on_sigterm()
    tool = results.tool_state()
    rows = []
    try:
        for bench in args.bench:
            if args.external or runs[bench.name]:
                rows += measure_program(bench, runs[bench.name], work, args, tool)
                log("summary so far:\n" + report.summary(work / "summary.md", rows))
    except BaseException:
        procs.stop_all()
        log("stopped; all test processes have ended. The same command continues.")
        raise
    failed = sum(state.startswith("FAILED") for _, _, _, state in rows)
    log("%d test sets, %d failed; summary: %s" % (len(rows), failed, work / "summary.md"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
