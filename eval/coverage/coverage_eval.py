#!/usr/bin/env python3
"""Line coverage of a harvest-bench C program reached by different test sets.

All test sets run against one instrumented C build of the program in its standard
configuration. Where a differential test would call the Rust translation, a plain C
build of the same configuration takes its place. See README.md."""
from __future__ import annotations

import argparse
import inspect
import json
import os
import re
import shutil
import signal
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cbuild  # noqa: E402
import external  # noqa: E402
import gtest_tests  # noqa: E402
import profiles  # noqa: E402
from common import Artifacts  # noqa: E402

COPY_EXCLUDE_TOP = {"target", "scratch", ".git", "inputs"}
COPY_EXCLUDE_VERIFY_ENV = re.compile(r"^(fuzz-artifacts|build-.*)$")


class Log:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(path, "a")

    def __call__(self, msg: str) -> None:
        line = time.strftime("%H:%M:%S ") + msg
        print(line, flush=True)
        self.f.write(line + "\n")
        self.f.flush()


def program_dir(run: Path, prog: str) -> Path:
    if (run / prog).is_dir():
        return run / prog
    for child in sorted(run.iterdir()):
        if child.is_dir() and ((child / "verify_env").is_dir() or (child / "Cargo.toml").exists()):
            return child
    raise SystemExit("no program directory in %s" % run)


def copy_run(src: Path, dest: Path, log) -> Path:
    """Copy the program directory once; later invocations reuse the copy."""
    stamp = dest / ".coverage_eval_copy"
    if stamp.exists():
        return dest

    def ignore(directory, names):
        d = Path(directory)
        if d == src:
            return [n for n in names if n in COPY_EXCLUDE_TOP]
        if d == src / "verify_env":
            return [n for n in names if COPY_EXCLUDE_VERIFY_ENV.match(n)]
        return []

    if dest.exists():
        shutil.rmtree(dest)
    log("copying %s to %s" % (src, dest))
    shutil.copytree(src, dest, symlinks=True, ignore=ignore)
    stamp.write_text(str(src) + "\n")
    return dest


def select_adapter(run_copy: Path):
    if (run_copy / "verify_env").is_dir():
        return "gtest", gtest_tests
    cargo = run_copy / "Cargo.toml"
    if list(run_copy.glob("tests/*.rs")) and cargo.exists():
        text = cargo.read_text()
        dev = text.split("[dev-dependencies]", 1)
        if len(dev) == 2 and re.search(r"^\s*libloading\b", dev[1].split("\n[", 1)[0], re.M):
            import libloading_tests
            return "libloading", libloading_tests
    raise SystemExit("%s: neither verify_env/ nor libloading tests in tests/*.rs" % run_copy)


class Universe:
    """Instrumented lines of the declared artifacts of the standard build, by path relative
    to test_case."""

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


def pct(a: int, b: int) -> str:
    return "%.1f%%" % (100.0 * a / b) if b else "-"


def write_report(work: Path, args, universe: Universe, sets: list, results: dict) -> None:
    total = sum(len(v) for v in universe.lines.values())
    names = [s["name"] for s in sets]
    md = ["# Line coverage", "",
          "Program: `%s`. Instrumented lines in the universe: %d in %d files."
          % (args.bench, total, len(universe.lines)), "",
          "| Test set | Kind | Executed lines | Instrumented lines | Line coverage | Tests "
          "| Wall time |", "|---|---|---|---|---|---|---|"]
    for s in sets:
        r = results[s["name"]][0]
        n = sum(len(v) for v in r["executed"].values())
        counts = Counter(t.status for t in r["tests"])
        outcome = ", ".join("%s %d" % (k, counts[k]) for k in sorted(counts))
        walls = "; ".join("%.0f s" % rr["seconds"] for rr in results[s["name"]])
        md.append("| %s | %s | %d | %d | %s | %s | %s |"
                  % (s["name"], s["kind"], n, total, pct(n, total), outcome, walls))
    md += ["", "Wall time is per repetition and includes building the test binaries "
           "(cached after the first build).", ""]
    if args.repeat > 1:
        md += ["## Repetitions", ""]
        for s in sets:
            same = all(rr["executed"] == results[s["name"]][0]["executed"]
                       for rr in results[s["name"]][1:])
            md.append("- %s: executed-line sets of %d repetitions are %s."
                      % (s["name"], args.repeat, "identical" if same else "NOT identical"))
        md.append("")
    md += ["## Per file", "", "| File | Instrumented | " + " | ".join(names) + " |",
           "|---|---|" + "---|" * len(names)]
    for rel in sorted(universe.lines):
        n = len(universe.lines[rel])
        cells = []
        for name in names:
            e = len(results[name][0]["executed"].get(rel, ()))
            cells.append("%d (%s)" % (e, pct(e, n)))
        md.append("| %s | %d | %s |" % (rel, n, " | ".join(cells)))
    md += ["", "## Tests that did not pass", ""]
    any_bad = False
    for s in sets:
        for rep, rr in enumerate(results[s["name"]], 1):
            bad = [t for t in rr["tests"] if t.status != "pass"]
            for t in bad[:200]:
                any_bad = True
                md.append("- %s (repetition %d): `%s` %s: %s" % (s["name"], rep, t.name,
                                                                t.status, t.note))
            if len(bad) > 200:
                md.append("- %s: %d more, see tests.json" % (s["name"], len(bad) - 200))
    if not any_bad:
        md.append("None.")
    md += ["", "## Audit notes", ""]
    audit = False
    for s in sets:
        for rep, rr in enumerate(results[s["name"]], 1):
            for key, values in sorted(rr["notes"].items()):
                audit = True
                md.append("- %s (repetition %d): %s: %s" % (s["name"], rep, key,
                                                           ", ".join(sorted(values)[:20])))
    for s in sets:
        for t in results[s["name"]][0]["tests"]:
            if t.status == "pass" and t.note:
                audit = True
                md.append("- %s: `%s`: %s" % (s["name"], t.name, t.note))
    if not audit:
        md.append("None.")
    md += ["", "## Builds other than the standard build", ""]
    other = False
    for s in sets:
        for d in results[s["name"]][0]["diffs"]:
            other = True
            nb = d["universe_files_not_in_build"]
            md.append("- %s, `%s`: %d universe files compiled; instrumented lines only in this "
                      "object: %d; universe lines of these files not instrumented in this "
                      "object: %d. "
                      "Universe files not compiled into this object: %d (%d lines)."
                      % (s["name"], d["object"], d["files"], d["only_in_build"],
                         d["only_in_universe"], nb["files"], nb["lines"]))
            md.append("  - source files not mapped to the universe: %d" % len(d["unmapped"]))
            for path, why in sorted(d["unmapped"].items()):
                md.append("  - not mapped: `%s`: %s" % (path, why))
    if not other:
        md.append("None.")
    (work / "report.md").write_text("\n".join(md) + "\n")

    lines = {"universe": {k: sorted(v) for k, v in sorted(universe.lines.items())},
             "sets": {}, "repetitions": {}}
    for s in sets:
        first = results[s["name"]][0]["executed"]
        lines["sets"][s["name"]] = {k: sorted(v) for k, v in sorted(first.items())}
        if args.repeat > 1:
            diff = {}
            for rep, rr in enumerate(results[s["name"]][1:], 2):
                for f in set(first) | set(rr["executed"]):
                    a, b = first.get(f, set()), rr["executed"].get(f, set())
                    if a != b:
                        diff.setdefault(str(rep), {})[f] = {
                            "only_first": sorted(a - b), "only_this": sorted(b - a)}
            lines["repetitions"][s["name"]] = {"identical": not diff, "differences": diff}
    (work / "lines.json").write_text(json.dumps(lines) + "\n")
    tests = {s["name"]: [[t.__dict__ for t in rr["tests"]] for rr in results[s["name"]]]
             for s in sets}
    (work / "tests.json").write_text(json.dumps(tests, indent=1) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bench", required=True, type=Path,
                    help="harvest-bench test directory, e.g. harvest-bench/tests/lz4")
    ap.add_argument("--work", type=Path,
                    help="work and output directory (default: /var/tmp/coverage_eval/<program>)")
    ap.add_argument("--external", action="store_true", help="measure the external suite")
    ap.add_argument("--repeat", type=int, default=1, help="run every test set N times")
    ap.add_argument("--jobs", type=int, default=3, help="test processes at once (max 4)")
    ap.add_argument("--timeout", type=int, default=1800,
                    help="safety cap in seconds for one test process")
    ap.add_argument("--harvest-bench", type=Path,
                    help="the harvest-bench runner binary (default: build it from the "
                    "repository that holds --bench into the work directory)")
    ap.add_argument("runs", nargs="*", type=Path, help="run output directories (out_*)")
    args = ap.parse_args()
    # SIGTERM ends the tool like Ctrl+C, so that adapters can stop their test processes.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    args.jobs = max(1, min(args.jobs, 4))
    bench = args.bench.resolve()
    work = (args.work or Path("/var/tmp/coverage_eval") / bench.name).resolve()
    work.mkdir(parents=True, exist_ok=True)
    # Every child process (builds, the runner, cargo, tests) keeps its temporary files in
    # the work directory: /tmp can be a small tmpfs.
    tmp = work / "tmp"
    tmp.mkdir(exist_ok=True)
    for name in ("TMPDIR", "TMP", "TEMP"):
        os.environ[name] = str(tmp)
    log = Log(work / "logs" / "coverage_eval.log")
    log("coverage_eval: %s" % " ".join(sys.argv[1:]))
    if not args.external and not args.runs:
        ap.error("nothing to measure: give --external or run directories")

    manifest = json.loads((bench / "gtest_suite" / "manifest.json").read_text())
    program = manifest.get("program") or {"lib": {}}
    test_case = bench / "test_case"

    t0 = time.monotonic()
    if args.external and args.harvest_bench is None:
        # Build the runner of the repository that holds --bench into the work directory, so
        # that it matches the suite's manifest format and nothing is written into harvest-bench.
        log("building the harvest-bench runner")
        target = work / "runner"
        cbuild.run_logged(["cargo", "build", "--release", "--locked", "--manifest-path",
                           bench.parents[1] / "Cargo.toml", "--target-dir", target],
                          work / "logs" / "build-runner.log", cwd=bench.parents[1])
        args.harvest_bench = target / "release" / "harvest-bench"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TZ": "UTC", "LC_ALL": "C",
           "LANG": "C", "TMPDIR": str(tmp), "TMP": str(tmp), "TEMP": str(tmp)}
    for name in ("HOME", "CARGO_HOME", "RUSTUP_HOME"):
        if name in os.environ:
            env[name] = os.environ[name]

    pool = work / "c" / "profiles"
    log("building the instrumented and the plain C reference")
    c_lib, c_bin = cbuild.build_reference(test_case, work / "c" / "cov", program,
                                          work / "logs" / "build-c-cov.log", pool)
    p_lib, p_bin = cbuild.build_reference(test_case, work / "c" / "plain", program,
                                          work / "logs" / "build-c-plain.log", None)
    log("C builds done in %.0f s" % (time.monotonic() - t0))
    lib_name = None
    if c_lib is not None:
        lib_name = re.sub(r"\.so.*$", "", c_lib.name)
        lib_name = lib_name[3:] if lib_name.startswith("lib") else lib_name
    artifacts = Artifacts(c_lib=c_lib, c_bin=c_bin, plain_lib=p_lib, plain_bin=p_bin,
                          lib_name=lib_name,
                          bin_name=(program.get("bin") or {}).get("name"), env=env)
    std_objects = [(o, test_case) for o in (c_lib, c_bin) if o is not None]

    empty = work / "c" / "empty.profdata"
    profiles.merge([], empty)
    uni = {}
    for obj, root in std_objects:
        for path, counts in profiles.export_lines(obj, empty).items():
            try:
                rel = str(Path(os.path.realpath(path)).relative_to(test_case.resolve()))
            except ValueError:
                continue
            uni.setdefault(rel, set()).update(counts)
    universe = Universe(test_case, uni)
    log("universe: %d instrumented lines in %d files"
        % (sum(len(v) for v in uni.values()), len(uni)))

    sets = []
    pools = [pool]
    if args.external:
        sets.append({"name": "external", "kind": "external suite", "objects": std_objects,
                     "run": lambda: external.run(args.harvest_bench, bench / "gtest_suite",
                                                 artifacts, work / "external")})
    for run in args.runs:
        run = run.resolve()
        src = program_dir(run, bench.name)
        set_dir = work / "runs" / run.name
        copy = copy_run(src, set_dir / src.name, log)
        kind, adapter = select_adapter(copy)
        objects = list(std_objects)
        if hasattr(adapter, "instrumented_objects"):
            for obj, obj_pool, root in adapter.instrumented_objects(copy, set_dir):
                objects.append((obj, root))
                pools.append(obj_pool)
        kwargs = {}
        if "jobs" in inspect.signature(adapter.run).parameters:
            kwargs["jobs"] = args.jobs

        def runner(adapter=adapter, copy=copy, set_dir=set_dir, kwargs=kwargs):
            return adapter.run(copy, artifacts, set_dir, args.timeout, **kwargs)
        sets.append({"name": run.name, "kind": kind, "objects": objects, "run": runner})

    results = {s["name"]: [] for s in sets}
    for rep in range(1, args.repeat + 1):
        for s in sets:
            log("test set %s, repetition %d: running" % (s["name"], rep))
            profiles.clear_pools(pools, log)
            start = time.monotonic()
            tests = s["run"]()
            seconds = time.monotonic() - start
            out = work / "sets" / s["name"] / ("rep%d" % rep)
            if out.exists():
                shutil.rmtree(out)
            raw = profiles.collect(pools, out / "raw")
            profiles.merge(raw, out / "merged.profdata")
            notes = {}
            executed, diffs = export_mapped(s["objects"], out / "merged.profdata", universe, notes)
            for raw_file in raw:
                raw_file.unlink()
            counts = Counter(t.status for t in tests)
            n = sum(len(v) for v in executed.values())
            log("test set %s, repetition %d: %.0f s, tests %s, executed %d lines; %s"
                % (s["name"], rep, seconds, dict(counts), n,
                   "; ".join("%s: %s" % (k, sorted(v)) for k, v in notes.items())))
            results[s["name"]].append({"tests": tests, "seconds": seconds,
                                       "executed": executed, "diffs": diffs, "notes": notes})
            write_report(work, args, universe, [x for x in sets if results[x["name"]]],
                         {k: v for k, v in results.items() if v})
    log("report: %s" % (work / "report.md"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
