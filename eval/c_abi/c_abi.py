#!/usr/bin/env python3
"""Does the Rust translation of a C program keep its C ABI? See README.md."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    import elftools
except ModuleNotFoundError:
    sys.exit("error: this tool needs the Python package pyelftools (see README.md)")

from builds import NOT_COPIED, build_c, build_rust, digest, version  # noqa: E402
from compare import compare  # noqa: E402
from objects import Object  # noqa: E402

TOOL = Path(__file__).resolve().parent
TESTS = TOOL.parents[1] / "harvest-bench" / "tests"
SCHEMA_VERSION = 1


class UsageError(Exception):
    pass


def program_dir(run: Path) -> Path:
    """The program directory of a run directory (out_*)."""
    found = [p for p in sorted(run.iterdir()) if (p / ".harvest" / "c_src").is_dir()]
    if len(found) != 1:
        raise UsageError(f"{run}: expected one program directory with .harvest/c_src, found {len(found)}")
    return found[0]


def configuration(program: Path) -> str:
    """The name of a run directory with "*" for the program: the runs of one row of totals."""
    return program.parent.name.replace(f"_{program.name}_", "_*_", 1)


def tool_state() -> dict:
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(TOOL), *args], check=True, stdout=subprocess.PIPE,
                              text=True).stdout.strip()
    return {"commit": git("rev-parse", "HEAD"), "uncommitted_changes": bool(git("status", "--porcelain", "--", ".")),
            "sha256": digest(TOOL, {"tests", "__pycache__", "README.md"}), "pyelftools": elftools.__version__,
            "rustc": version("rustc", "--version"), "gcc": version("gcc", "--version"),
            "objdump": version("objdump", "--version")}


def dump(result: dict) -> str:
    """JSON with one line for each exception, so that results are easy to compare."""
    rows = lambda v: "[\n" + ",\n".join("  " + json.dumps(x) for x in v) + "\n ]" if v else "[]"  # noqa: E731
    return "{\n" + ",\n".join(f" {json.dumps(k)}: {rows(v) if isinstance(v, list) else json.dumps(v)}"
                              for k, v in result.items()) + "\n}\n"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.part")
    part.write_text(text)
    os.replace(part, path)


def summarize(results: list) -> dict:
    """The sums for each configuration."""
    totals = {}
    for r in results:
        t = totals.setdefault(r["configuration"], {"runs": 0, "programs": [], "counts": {}})
        t["runs"] += 1
        t["programs"].append(r["program"])
        for k, n in r["counts"].items():
            t["counts"][k] = t["counts"].get(k, 0) + n
    return {"schema_version": SCHEMA_VERSION, "totals": totals,
            "runs": {r["run"]: {k: r[k] for k in ("program", "configuration", "counts")} for r in results}}


COLUMNS = {
    "Symbols": ("exported_symbols", "missing_symbols"),
    "Signatures": ("signatures_compared", "different_signatures"),
    "Variable sizes": ("variables", "different_variable_sizes"),
    "Writable variables": ("writable_variables", "read_only_variables")}


def markdown(results: list, summary: dict) -> str:
    """The table and the lists for a reader."""
    def row(name: str, counts: dict) -> str:
        cells = [f"{counts[n]:,} / {counts[x]:,}" for n, x in COLUMNS.values()]
        return "| " + " | ".join([name, *cells, f"{counts['signatures_not_compared']:,}"]) + " |"

    lines = ["Each cell: number of compared items / items that are different.", "",
             "| Run | " + " | ".join(COLUMNS) + " | Signatures not compared |", "|---" + "|---:" * (len(COLUMNS) + 1) + "|",
             *(row(r["run"], r["counts"]) for r in results),
             *(row(f"**{name}** ({t['runs']} runs)", t["counts"]) for name, t in summary["totals"].items()), ""]
    for r in results:
        groups = {}
        for x in r["exceptions"]:
            groups.setdefault((x["property"], x["difference"]), []).append(x["name"])
        for x in r["signatures_not_compared"]:
            groups.setdefault(("signature not compared", x["why"]), []).append(x["name"])
        lines += [f"- {r['run']}: {prop}: {what}: {', '.join(names)}" for (prop, what), names in groups.items()]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("runs", nargs="+", type=Path, help="run directories (out_*)")
    ap.add_argument("--tests", type=Path, default=TESTS,
                    help="directory with the test programs (default: harvest-bench/tests of this repository)")
    ap.add_argument("--work", type=Path, default=Path("/var/tmp/c-abi"),
                    help="directory for the builds, which a later call reuses (default: %(default)s)")
    ap.add_argument("--out", type=Path, help="directory for the results (default: results/ in the work directory)")
    ap.add_argument("--jobs", type=int, default=4, help="compiler processes (default: %(default)s)")
    ap.add_argument("--write-runs", action="store_true", help="also write abi.json into each run directory")
    ap.add_argument("--overwrite", action="store_true", help="let --write-runs replace a different result")
    a = ap.parse_args()
    os.environ["CMAKE_BUILD_PARALLEL_LEVEL"] = str(a.jobs)
    work = a.work.resolve()
    out = (a.out or work / "results").resolve()
    tool = tool_state()

    # The C source of a run selects its test program, so the names of the directories do not matter.
    tests = {digest(d / "test_case"): d for d in sorted(a.tests.resolve().iterdir()) if (d / "test_case").is_dir()}
    runs: dict[str, list[Path]] = {}
    for run in a.runs:
        program = program_dir(run.resolve())
        source = digest(program / ".harvest" / "c_src")
        if source not in tests:
            raise UsageError(f"{run}: no program in {a.tests} has the C source of this run (.harvest/c_src)")
        runs.setdefault(source, []).append(program)

    results, archived = [], {}  # archived: {file in the run directory: its text}
    for source, test_dir in tests.items():
        if source not in runs:
            continue
        c_file, library = build_c(test_dir, source, work / test_dir.name)
        c = Object(c_file)
        for program in runs[source]:
            start, translation = time.time(), digest(program, NOT_COPIED)
            rust = build_rust(program, translation, library, work / test_dir.name / program.parent.name, a.jobs)
            built = time.time()
            result = {
                "schema_version": SCHEMA_VERSION, "program": test_dir.name, "run": program.parent.name,
                "configuration": configuration(program), "compared": [c_file.name, rust.name], "tool": tool,
                "inputs": {"c_source_sha256": source, "translation_sha256": translation},
                **compare(c, Object(rust))}
            write(out / f"{result['run']}.json", dump(result))
            results.append(result)
            archived[program.parent / "abi.json"] = dump(result)
            print(f"{result['run']}: build {built - start:.0f} s, comparison {time.time() - built:.0f} s",
                  file=sys.stderr, flush=True)

    summary = summarize(results)
    write(out / "summary.json", json.dumps(summary, indent=1) + "\n")
    text = markdown(results, summary)
    write(out / "summary.md", text)
    print(text)

    if a.write_runs:
        other = [str(f) for f, new in archived.items() if f.exists() and f.read_text() != new]
        if other and not a.overwrite:
            raise UsageError("nothing written into the run directories: --overwrite is necessary to replace "
                             "a different result: " + ", ".join(other))
        for file, new in archived.items():
            write(file, new)


if __name__ == "__main__":
    try:
        main()
    except (UsageError, RuntimeError, ValueError) as e:
        sys.exit(f"error: {e}")
