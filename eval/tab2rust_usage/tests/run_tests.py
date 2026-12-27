#!/usr/bin/env python3
"""Test of tab2rust_usage.py on the small C program in tests/fixture.

    python3 eval/tab2rust_usage/tests/run_tests.py

It makes a run directory with a small translation: one file from "tab2rust translate", so a changed
comment form of the tool fails here, and one file with the special cases."""
import csv
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "fixture"
sys.path.insert(0, str(HERE.parent))

import code_lines  # noqa: E402
import scan  # noqa: E402

SPECIAL_CASES = """\
// tables.c:numbers: C `const unsigned char [32]` at tables.c:7, 32 values.
pub static AGAIN: [u8; 32] = [1, 2, 3];
// gone: C `const int [40]` at tables.c:900, 40 values.
pub static GONE: [i32; 40] = [0; 40];
// functions: C `int (* const[30])(void)` at tables.c:35, 30 values.
pub static FUNCTIONS: [fn() -> i32; 30] = [zero; 30];
// included: C `const int [32]` at tables.c:19 (written by hand).
"""


class Usage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="tab2rust_usage_")
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.source = FIXTURE / "demo" / "test_case"

    def translation(self, name, compiled):
        """A run directory whose program directory has another name than the test directory."""
        run = self.temp / name / "renamed"
        shutil.copytree(self.source, run / ".harvest" / "c_src")
        (run / ".harvest" / "source_files.tsv").write_text("\n".join(["file\tlayer", *compiled]) + "\n")
        (run / "src").mkdir()
        return run

    def usage(self, *runs):
        return subprocess.run([sys.executable, HERE.parent / "tab2rust_usage.py", "--tests", FIXTURE, "--work",
                               self.temp / "work", "--out", self.temp / "out", *(r.parent for r in runs)],
                              capture_output=True, text=True)

    def test_usage(self):
        scan.scan(self.source, scan.tree_digest(self.source), self.temp / "tool", 2)
        run = self.translation("out_renamed_m_tv", ["src/tables.rs\tinternal", "src/special.rs\tinternal"])
        translate = [sys.executable, scan.TAB2RUST, "translate", "--src", self.temp / "tool" / "source",
                     "--binary", self.temp / "tool" / "build" / "libdemo.so", "--no-check"]
        subprocess.run([*translate, "--symbol", "numbers", "--symbol", "states", "--symbol", "included",
                        "--symbol", "extra", "--symbol", "tables.c:small",
                        "--symbol", "parser.y:small", "--out", run / "src" / "tables.rs"],
                       check=True, capture_output=True)
        subprocess.run([*translate, "--symbol", "untouched", "--out", run / "src" / "unused.rs"],
                       check=True, capture_output=True)
        (run / "src" / "special.rs").write_text(SPECIAL_CASES)
        empty = self.translation("out_renamed_n_tv", [])

        p = self.usage(run, empty)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("1 comments of tab2rust match no array", p.stdout)
        result = json.loads((self.temp / "out" / "summary.json").read_text())
        demo = result["programs"]["demo"]
        # numbers 6, included 7 + 4 in body.h, untouched 4, states 5, small 1, extra 0 (cloc does not count extra.inc)
        self.assertEqual(demo["translatable"], {"tables": 6, "c_lines": 27})
        self.assertEqual(demo["candidates_not_translatable"], {"tables": 1, "c_lines": 5})
        self.assertEqual(demo["not_in_the_build"], {"tables": 1, "c_lines": 3})
        self.assertEqual(demo["candidates_repeated_code"], {"regions": 1, "c_lines": 102})  # all of tables.h
        self.assertEqual(demo["translatable_in_files_not_counted_as_c"], 1)
        got = demo["runs"]["out_renamed_m_tv"]
        self.assertEqual(got["translated"], {"tables": 5, "c_lines": 23})
        self.assertEqual(got["other_translated"], {"tables": 2, "c_lines": 6})  # small in tables.c, functions
        self.assertEqual(got["element_count"], {"equal": 7, "different": 1, "not checked": 2})
        self.assertEqual(demo["runs"]["out_renamed_n_tv"]["translated"], {"tables": 0, "c_lines": 0})
        self.assertEqual(result["totals"]["configurations"],
                         {"out_*_m_tv": {"runs": 1, "tables": 5, "c_lines": 23},
                          "out_*_n_tv": {"runs": 1, "tables": 0, "c_lines": 0}})

        with open(self.temp / "out" / "comments.csv", newline="") as f:
            rows = [(r["key"], r["result"], r["rule"]) for r in csv.DictReader(f)]
        self.assertCountEqual(rows, [
            ("numbers", "translatable", "key"), ("included", "translatable", "key"),
            ("extra", "translatable", "key"), ("tables.c:small", "small", "key"),
            ("parser.y:small", "translatable", "key"),
            ("states", "translatable", "name"),  # its comment names parser.y
            ("tables.c:numbers", "translatable", "line"),
            ("untouched", "not compiled", "key"),
            ("functions", "not translatable", "key"),
            ("gone", "no match", ""),
            ("// included: C `const int [32]` at tables.c:19 (written by hand).", "not a tab2rust comment", "")])

        with open(run / ".harvest" / "c_src" / "tables.c", "a") as f:
            f.write("int changed;\n")
        p = self.usage(run)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("no program in", p.stderr)

    def test_code_lines(self):
        """The special cases of cloc. CodeLines itself compares the text with the output of cloc."""
        text = ("int a; // comment\n"          # 1
                "\n"
                "/* comment */ int b;\n"       # 3
                "int c; /* comment\n"          # 4, and line 5 joins it
                "comment */ int d;\n"
                "#define E \\\n"               # 6
                "\n"                           # 7: an empty line after a backslash is code
                "  // comment\n"
                'char *f = "http://x";\n')     # 9
        (self.temp / "tree").mkdir()
        for name in ("a.c", "same.c"):
            (self.temp / "tree" / name).write_text(text)
        (self.temp / "tree" / "b.txt").write_text("text\n")
        code = code_lines.CodeLines(self.temp / "tree")
        self.assertEqual(code.total, 6)
        counted = code.counted_file("a.c")  # cloc counts one of the two equal files
        self.assertEqual(code.counted_file("same.c"), counted)
        self.assertEqual(code.lines(counted), {1, 3, 4, 6, 7, 9})
        self.assertIsNone(code.counted_file("b.txt"))


if __name__ == "__main__":
    unittest.main()
