"""The Markdown reports: one per program, and a summary over all programs."""
from __future__ import annotations

from pathlib import Path


def pct(a: int, b: int) -> str:
    return "%.1f%%" % (100.0 * a / b) if b else "-"


def outcome(counts: dict) -> str:
    rest = ", ".join("%s %d" % (k, n) for k, n in counts.items() if k != "total")
    return "%d (%s)" % (counts["total"], rest) if rest else "0"


def set_cells(data: dict) -> str:
    c = data["coverage"]
    return "%s | %d | %d | %s | %s | %.0f s" % (
        pct(c["executed_lines"], c["instrumented_lines"]), c["executed_lines"],
        c["instrumented_lines"], outcome(data["tests"]["plain"]), outcome(data["tests"]["fuzz"]),
        data["measurement"]["seconds"])


SET_HEADER = ("Line coverage | Executed lines | Instrumented lines | Plain tests | Fuzz tests "
              "| Wall time")


def program_report(path: Path, name: str, sets: list) -> None:
    """sets: [{"name", "result": coverage.json, "details": details.json}]."""
    results = [s["result"] for s in sets]
    md = ["# Line coverage: %s" % name, "", "| Test set | Kind | %s |" % SET_HEADER,
          "|" + "---|" * 8]
    for s in sets:
        md.append("| %s | %s | %s |" % (s["name"], s["result"]["test_set"]["kind"],
                                        set_cells(s["result"])))
    md += ["", "Wall time is that of the first repetition and includes building the tests.", ""]
    for s in sets:
        m = s["result"]["measurement"]
        if m["repetitions"] > 1:
            md += ["- %s: the executed lines of %d repetitions are %s." % (
                s["name"], m["repetitions"],
                "identical" if m["repetitions_identical"] else "NOT identical"), ""]
        if s["result"].get("test_filter"):
            md += ["- %s: PARTIAL, only the tests that match `%s`." % (
                s["name"], s["result"]["test_filter"]), ""]
    c_build = results[0]["c_build"]
    md += ["## C build", "", "Objects: %s. Compiler: %s." % (
        ", ".join("`%s`" % o for o in c_build["objects"]), c_build["compiler"]), ""]
    for f in c_build["uninstrumented_files"]:
        md.append("- not instrumented, because only GCC compiles it: `%s`: %s"
                  % (f["file"], f["reason"]))
    md += ["", "## Per file", "", "| File | Instrumented | "
           + " | ".join(s["name"] for s in sets) + " |", "|---|---|" + "---|" * len(sets)]
    for rel, first in results[0]["files"].items():
        n = first["instrumented"]
        cells = ["%d (%s)" % (r["files"][rel]["executed"], pct(r["files"][rel]["executed"], n))
                 for r in results]
        md.append("| %s | %d | %s |" % (rel, n, " | ".join(cells)))
    md += ["", "## Tests that did not pass", ""]
    before = len(md)
    for s in sets:
        bad = s["result"]["not_passed"]
        for t in bad[:200]:
            md.append("- %s: `%s` %s: %s" % (s["name"], t["name"], t["status"], t["note"]))
        if len(bad) > 200:
            md.append("- %s: %d more, see coverage.json" % (s["name"], len(bad) - 200))
    if len(md) == before:
        md.append("None.")
    md += ["", "## Audit notes", ""]
    before = len(md)
    for s in sets:
        md += ["- %s: %s" % (s["name"], note) for note in s["details"]["notes"]]
        md += ["- %s: `%s`: %s" % (s["name"], t["name"], t["note"])
               for t in s["details"]["tests"][0] if t["status"] == "pass" and t["note"]]
    if len(md) == before:
        md.append("None.")
    md += ["", "## Builds other than the standard build", ""]
    before = len(md)
    for s in sets:
        for d in s["details"]["diffs"]:
            nb = d["universe_files_not_in_build"]
            md.append("- %s, `%s`: %d universe files compiled; instrumented lines only in this "
                      "object: %d; universe lines of these files not instrumented in this "
                      "object: %d. Universe files not compiled into this object: %d (%d lines)."
                      % (s["name"], d["object"], d["files"], d["only_in_build"],
                         d["only_in_universe"], nb["files"], nb["lines"]))
            md.append("  - source files not mapped to the universe: %d" % len(d["unmapped"]))
            for source, why in sorted(d["unmapped"].items()):
                md.append("  - not mapped: `%s`: %s" % (source, why))
    if len(md) == before:
        md.append("None.")
    path.write_text("\n".join(md) + "\n")


def summary(path: Path, rows: list) -> str:
    """rows: [(program, test set, coverage.json or None, message)]."""
    md = ["| Program | Test set | %s | State |" % SET_HEADER, "|" + "---|" * 9]
    for program, name, data, message in rows:
        cells = set_cells(data) if data else " | ".join("-" * 6)
        md.append("| %s | %s | %s | %s |" % (program, name, cells, message.replace("|", "/")
                                             .replace("\n", " ")[:300]))
    text = "\n".join(md) + "\n"
    path.write_text("# Coverage summary\n\n" + text)
    return text
