#!/usr/bin/env python3
"""When a finished result is reused. Uses a small harvest-bench repository and builds nothing."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import coverage_eval  # noqa: E402

TOOL = {"sha256": "tool", "clang": "21"}


class ReuseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patch in (mock.patch.dict(os.environ),  # the tool sets TMPDIR
                      mock.patch.object(coverage_eval, "Log")):
            patch.start()
            self.addCleanup(patch.stop)
        root = Path(tmp.name)
        self.repo, self.work, self.run_dir = root / "bench", root / "work", root / "out_x"
        self.published = root / "published"
        self.bench = self.repo / "tests" / "prog"
        self.write("tests/prog/test_case/a.c", "int a;")
        self.write("tests/prog/gtest_suite/tests.cc", "test")
        self.write("tests/prog/gtest_suite/manifest.json", '{"program": {"lib": {}}}')
        self.write("runner/src/main.rs", "fn main() {}")
        self.write("Cargo.toml", "[workspace]")
        self.write("Cargo.lock", "")
        self.git("init", "-q")
        self.commit()
        tests = self.run_dir / "prog" / "tests"
        tests.mkdir(parents=True)
        (tests / "t.rs").write_text("test")
        (tests.parent / "Cargo.toml").write_text('[dev-dependencies]\nlibloading = "0.8"\n')

    def write(self, path: str, text: str) -> None:
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
             "-c", "commit.gpgsign=false"] + list(args),
            check=True, stdout=subprocess.PIPE, text=True).stdout.strip()

    def commit(self) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "change")
        return self.git("rev-parse", "HEAD")

    def args(self) -> argparse.Namespace:
        return argparse.Namespace(fuzz_iterations=1000, timeout=1800, jobs=3, filter=None,
                                  repeat=1, external=True, external_out=self.published,
                                  write_runs=False, overwrite=False)

    def keys(self) -> tuple:
        """The keys of (the external suite, the tests of the run)."""
        program = coverage_eval.Program(self.bench, self.work, self.args(), TOOL)
        found = []
        program.measure = lambda *args: found.append(args[5])
        program.external()
        program.run(self.run_dir)
        return tuple(found)

    def test_another_commit_changes_no_key(self):
        before = self.keys()
        self.write("README.md", "unrelated")
        self.write("runner/target/output", "a build product")
        self.assertEqual(before, self.keys())  # uncommitted
        self.commit()
        self.assertEqual(before, self.keys())

    def test_suite_and_runner_change_only_the_external_key(self):
        for path in ("tests/prog/gtest_suite/tests.cc", "runner/src/main.rs", "Cargo.lock"):
            with self.subTest(path):
                external, run = self.keys()
                self.write(path, "changed")
                self.assertNotEqual(external, self.keys()[0])
                self.assertEqual(run, self.keys()[1])

    def test_c_source_and_program_block_change_both_keys(self):
        for path, text in (("tests/prog/test_case/a.c", "int b;"),
                           ("tests/prog/gtest_suite/manifest.json", '{"program": {"bin": {}}}')):
            with self.subTest(path):
                external, run = self.keys()
                self.write(path, text)
                self.assertNotEqual(external, self.keys()[0])
                self.assertNotEqual(run, self.keys()[1])

    def test_run_files_change_only_the_run_key(self):
        external, run = self.keys()
        (self.run_dir / "prog" / "tests" / "t.rs").write_text("changed")
        self.assertEqual(external, self.keys()[0])
        self.assertNotEqual(run, self.keys()[1])

    def measured(self) -> Path:
        """Store a finished external result for the present state, as measure() does."""
        program = coverage_eval.Program(self.bench, self.work, self.args(), TOOL)
        out = program.set_dir(coverage_eval.EXTERNAL)

        def store(name, kind, run, tests, bench, key, prepare):
            out.mkdir(parents=True)
            (out / "coverage.json").write_text(json.dumps({"harvest_bench": bench}))
            (out / "details.json").write_text("{}")
            (out / "key.json").write_text(json.dumps(key))
        program.measure = store
        program.external()
        return out / "coverage.json"

    def publish(self) -> str:
        """The state of the external suite after a normal invocation that may not build."""
        with mock.patch.object(coverage_eval.Program, "build", side_effect=AssertionError), \
                mock.patch.object(coverage_eval.report, "program_report"):
            rows = coverage_eval.measure_program(self.bench, [], self.work, self.args(), TOOL)
        return rows[0][3]

    def test_reused_result_keeps_its_commit_and_file(self):
        first = self.git("rev-parse", "HEAD")
        text = self.measured().read_text()
        self.assertIn("written to", self.publish())
        self.write("README.md", "unrelated")
        self.assertNotEqual(first, self.commit())
        self.assertIn("already in", self.publish())
        files = list(self.published.iterdir())
        self.assertEqual([f.name for f in files], ["prog-%s.json" % first[:12]])
        self.assertEqual(files[0].read_text(), text)

    def test_uncommitted_changes_count_when_measured(self):
        self.write("tests/prog/notes.txt", "uncommitted")
        self.measured()
        self.commit()
        self.assertIn("uncommitted changes", self.publish())
        self.assertFalse(self.published.exists())


if __name__ == "__main__":
    unittest.main()
