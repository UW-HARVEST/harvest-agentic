#!/usr/bin/env python3
"""C lines of the data tables that tab2rust translated in finished translation runs. See README.md."""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import rust_tables  # noqa: E402
from code_lines import CodeLines, CodeLinesError  # noqa: E402
from scan import MIN_ITEMS, ScanError, scan, tree_digest  # noqa: E402

TESTS = Path(__file__).resolve().parents[2] / "harvest-bench" / "tests"
CLASSES = {"PURE": "translatable", "TAINTED": "not translatable", "DEAD": "not in the build"}


class UsageError(Exception):
    pass


class Program:
    """The tables of one C program, with their C code lines."""

    def __init__(self, test_dir: Path, source_digest: str, work: Path, jobs: int):
        self.name = test_dir.name
        work.mkdir(parents=True, exist_ok=True)
        found = scan(test_dir / "test_case", source_digest, work, jobs)
        self.tab2rust = found["version"]
        shutil.rmtree(work / "cloc", ignore_errors=True)
        self.code = CodeLines(Path(shutil.copytree(test_dir / "test_case", work / "cloc")))
        manifest = json.loads((test_dir / "gtest_suite" / "manifest.json").read_text())["c_code_lines"]
        if self.code.total != manifest:
            raise UsageError(f"{self.name}: cloc counts {self.code.total} C code lines, the manifest has {manifest}")

        self.compiled = set(found["compiled"])
        self.all = found["all"]
        for t in self.all:
            items = t["binary_items"] if t["text_items"] is None else t["text_items"]
            t["large"] = items >= MIN_ITEMS
            t["class"] = CLASSES[t["cls"]]
            t["spans"], t["not_counted"] = self._spans(t)
            t["code"] = {(f, n) for f, first, last in t["spans"] for n in self.code.lines(f) if first <= n <= last}
            t["runs"] = []
        self.tables = [t for t in self.all if t["large"]]
        identity = lambda t: (t["file"], *t["lines"], t["name"], t["key"] or "", t["cls"])  # noqa: E731
        if sorted(map(identity, self.tables)) != sorted(map(identity, found["tables"])):
            raise UsageError(f"{self.name}: the two scans of tab2rust do not have the same tables")

        # Each C line belongs to one group only: the first one of this order.
        self.groups, seen = {}, set()
        for name in CLASSES.values():
            tables = [t for t in self.tables if t["class"] == name]
            code = lines_of(tables) - seen
            seen |= code
            self.groups[name] = {"tables": len(tables), "c_lines": len(code)}
        repeated = set()
        for r in found["repetitive"]:
            file = self.code.counted_file(r["file"])
            if file:
                repeated |= {(file, n) for n in self.code.lines(file) if r["l0"] <= n <= r["l1"]}
        self.repeated = {"regions": len(found["repetitive"]), "c_lines": len(repeated - seen)}

    def _spans(self, table: dict) -> tuple[list, list]:
        """([(file, first line, last line)], [files that cloc does not count as C]) of a table: its
        declaration, and the files that its initializer includes. With #if, an initializer can name
        other files for other platforms: only the files that the build reads count."""
        wanted = [(table["file"], *table["lines"])]
        for note in table["notes"]:
            if note["tag"] == "body":
                names = note["text"].removeprefix("body in ").split(", ")
                wanted += [(n, 1, sys.maxsize) for n in names if n in self.compiled]
        spans, missing = [], []
        for file, first, last in wanted:
            # A file that the build generates has an absolute path. It is not C code of the program.
            counted = None if os.path.isabs(file) else self.code.counted_file(file)
            if counted:
                spans.append((counted, first, last))
            else:
                missing.append(file)
        return spans, missing

    def find(self, comment: dict) -> tuple[dict | None, str]:
        """(table, rule) that a comment of tab2rust names. The rules, in this order:
        key   the key and the file name are equal. The file name in the key also counts;
        line  the name and the file name are equal, and the line is inside the table;
        name  the name is equal, and only one table of the build has it.
        The comment has the file and the line of the debug information. The line can be some lines away
        from the text, and with #line the file is another one."""
        name = base_name(comment["key"])
        same_file = [t for t in self.all if os.path.basename(t["file"]) == comment["c_file"]]
        key_file = os.path.basename(comment["key"].partition(":")[0])  # the variable name if there is no ":"
        candidates = self.all if key_file == comment["c_file"] else same_file
        inside = lambda t: t["lines"][0] <= comment["c_line"] <= t["lines"][1]  # noqa: E731
        by_key = [t for t in candidates if t["key"] == comment["key"]]
        by_line = [t for t in same_file if inside(t) and name in (t["name"], base_name(t["key"]))]
        by_name = [t for t in self.all if t["key"] and base_name(t["key"]) == name]
        if by_key:
            return next((t for t in by_key if inside(t)), by_key[0]), "key"
        if by_line:
            return by_line[0], "line"
        if len(by_name) == 1:
            return by_name[0], "name"
        return None, ""

    def measure(self, run: Path) -> tuple[dict, list[dict]]:
        """(summary, comments) of one run."""
        comments, similar = rust_tables.read(run)
        by_id = {}
        for c in comments:
            table, c["rule"] = self.find(c)
            c["table"] = table["key"] or table["name"] if table else ""
            if not c["compiled"]:
                c["result"] = "not compiled"
            elif c["item"] == "missing":
                c["result"] = "no table after the comment"
            elif not table:
                c["result"] = "no match"
            else:
                c["result"] = table["class"] if table["large"] else "small"
                by_id[id(table)] = table
        used = list(by_id.values())
        for t in used:
            t["runs"].append(run.parent.name)
        large = [t for t in used if t["large"] and t["cls"] == "PURE"]
        rest = [t for t in used if not (t["large"] and t["cls"] == "PURE")]
        count = lambda key, value: sum(c[key] == value for c in comments)  # noqa: E731
        summary = {
            "translated": {"tables": len(large), "c_lines": len(lines_of(large))},
            "other_translated": {"tables": len(rest), "c_lines": len(lines_of(rest) - lines_of(large))},
            "comments": {"total": len(comments), "results": {r: count("result", r) for r in
                                                             sorted({c["result"] for c in comments})},
                         "rules": {r: count("rule", r) for r in ("key", "line", "name")},
                         "similar_not_used": len(similar)},
            "element_count": {r: count("item", r) for r in ("equal", "different", "not checked")},
        }
        listed = [dict(run=run.parent.name, program=self.name, **c) for c in comments]
        listed += [dict(run=run.parent.name, program=self.name, result="not a tab2rust comment", key=s["text"], **s)
                   for s in similar]
        return summary, listed


def base_name(key: str | None) -> str:
    """The variable name in a key of tab2rust: NAME, FILE:NAME, FILE:FUNCTION:NAME, each also with @UNIT."""
    return (key or "").partition("@")[0].rpartition(":")[2]


def lines_of(tables: list[dict]) -> set:
    return set().union(*(t["code"] for t in tables))


def program_dir(run: Path) -> Path:
    """The program directory of a run directory (out_*)."""
    found = [p for p in sorted(run.iterdir()) if (p / ".harvest" / "c_src").is_dir()]
    if len(found) != 1:
        raise UsageError(f"{run}: expected one program directory with .harvest/c_src, found {len(found)}")
    return found[0]


def configuration(run: Path) -> str:
    """The name of a run directory with "*" for the program: the runs of one row of totals."""
    return run.parent.name.replace(f"_{run.name}_", "_*_", 1)


def totals(programs: dict) -> dict:
    """Sums over the programs, and for each configuration the sums over its runs."""
    out = {"programs": len(programs), "c_code_lines": sum(p["c_code_lines"] for p in programs.values()),
           "configurations": {}}
    for part in ("translatable", "candidates_not_translatable", "candidates_repeated_code"):
        out[part] = {k: sum(p[part][k] for p in programs.values()) for k in next(iter(programs.values()))[part]}
    for p in programs.values():
        for r in p["runs"].values():
            c = out["configurations"].setdefault(r["configuration"], {"runs": 0, "tables": 0, "c_lines": 0})
            c["runs"] += 1
            c["tables"] += r["translated"]["tables"]
            c["c_lines"] += r["translated"]["c_lines"]
    return out


def markdown(result: dict) -> str:
    """The table for a reader: one row for each program, two columns for each configuration."""
    configurations = list(result["totals"]["configurations"])
    rows = [["program", "C lines", "translatable tables", "C lines", "share of C"]
            + [x for c in configurations for x in (f"translated: {c}", "C lines")]]
    cell = lambda x: [f"{x['tables']:,}", f"{x['c_lines']:,}"]  # noqa: E731
    share = lambda x: f"{100 * x['translatable']['c_lines'] / x['c_code_lines']:.1f}%"  # noqa: E731
    for name, p in result["programs"].items():
        by = {r["configuration"]: r["translated"] for r in p["runs"].values()}
        rows.append([name, f"{p['c_code_lines']:,}", *cell(p["translatable"]), share(p)]
                    + [x for c in configurations for x in (cell(by[c]) if c in by else ["-", "-"])])
    t = result["totals"]
    rows.append(["total", f"{t['c_code_lines']:,}", *cell(t["translatable"]), share(t)]
                + [x for c in t["configurations"].values() for x in cell(c)])
    rows.insert(1, ["---"] + ["---:"] * (len(rows[0]) - 1))
    return "\n".join("| " + " | ".join(r) + " |" for r in rows) + "\n"


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, columns, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("runs", nargs="+", type=Path, help="run directories (out_*)")
    ap.add_argument("--tests", type=Path, default=TESTS,
                    help="directory with the test programs (default: harvest-bench/tests of this repository)")
    ap.add_argument("--work", type=Path, default=Path("/var/tmp/tab2rust_usage"),
                    help="directory for the builds and the scans, which a later call reuses (default: %(default)s)")
    ap.add_argument("--out", type=Path, help="directory for the results (default: the work directory)")
    ap.add_argument("--jobs", type=int, default=4, help="compiler processes (default: %(default)s)")
    a = ap.parse_args()
    out, work = (a.out or a.work).resolve(), a.work.resolve()

    # The C source of a run selects its test program, so the names of the directories do not matter.
    digests = {tree_digest(d / "test_case"): d for d in sorted(a.tests.resolve().iterdir())
               if (d / "test_case").is_dir()}
    runs: dict[str, list[Path]] = {}
    for run in a.runs:
        run = program_dir(run.resolve())
        digest = tree_digest(run / ".harvest" / "c_src")
        if digest not in digests:
            raise UsageError(f"{run}: no program in {a.tests} has the C source of this run (.harvest/c_src)")
        runs.setdefault(digest, []).append(run)

    result: dict = {"tab2rust": None, "code_lines_counter": None, "min_items": MIN_ITEMS, "programs": {}}
    tables, comments = [], []
    for digest, test_dir in digests.items():
        if digest not in runs:
            continue
        start = time.time()
        program = Program(test_dir, digest, work / test_dir.name, a.jobs)
        entry = {"c_code_lines": program.code.total, "translatable": program.groups["translatable"],
                 "candidates_not_translatable": program.groups["not translatable"],
                 "candidates_repeated_code": program.repeated,
                 "not_in_the_build": program.groups["not in the build"],
                 "translatable_in_files_not_counted_as_c": sum(
                     t["cls"] == "PURE" and bool(t["not_counted"]) for t in program.tables),
                 "runs": {}}
        for run in runs[digest]:
            summary, listed = program.measure(run)
            entry["runs"][run.parent.name] = {"configuration": configuration(run), **summary}
            comments += listed
        result["programs"][program.name] = entry
        result["tab2rust"], result["code_lines_counter"] = program.tab2rust, program.code.version
        tables += [dict(program=program.name, key=t["key"] or t["name"], c_file=t["file"], first_line=t["lines"][0],
                        last_line=t["lines"][1], c_type=t["ctype"], result=t["class"], text_items=t["text_items"],
                        values=t["binary_items"], c_code_lines=len(t["code"]),
                        files_not_counted_as_c="; ".join(t["not_counted"]),
                        reasons="; ".join(x["text"] for x in t["reasons"]),
                        notes="; ".join(x["text"] for x in t["notes"]), translated_in="; ".join(t["runs"]))
                   for t in program.tables]
        print(f"{program.name}: {time.time() - start:.0f} s", file=sys.stderr, flush=True)

    result["totals"] = totals(result["programs"])
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(result, indent=1) + "\n")
    write_csv(out / "tables.csv", ["program", "key", "c_file", "first_line", "last_line", "c_type", "result",
                                   "text_items", "values", "c_code_lines", "files_not_counted_as_c", "reasons",
                                   "notes", "translated_in"], tables)
    write_csv(out / "comments.csv", ["run", "program", "rust_file", "rust_line", "key", "c_type", "c_file", "c_line",
                                     "values", "result", "table", "rule", "item"], comments)
    report = markdown(result)
    (out / "summary.md").write_text(report)
    print(report)
    unmatched = [c for c in comments if c["result"] == "no match"]
    print(f"{len(unmatched)} comments of tab2rust match no array of the C program. All comments: {out / 'comments.csv'}")
    for c in unmatched[:20]:
        print(f"  {c['run']}: {c['rust_file']}:{c['rust_line']}: {c['key']} at {c['c_file']}:{c['c_line']},"
              f" {c['values']} values")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (UsageError, ScanError, CodeLinesError) as e:
        sys.exit(f"error: {e}")
