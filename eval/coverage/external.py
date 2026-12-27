"""The external suite of harvest-bench, run by `harvest-bench run` on the instrumented C."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Optional

from cbuild import CBuild, build_env, run_logged
from common import TestResult

# Instrumented C is slower than the C that the time budgets were measured on.
BUDGET_FACTOR = 1000.0


def suite_copy(gtest_suite: Path, work: Path) -> Path:
    """A copy of the suite with time budgets raised; the runner builds next to it."""
    suite = work / "suite"
    if suite.exists():
        shutil.rmtree(suite)
    shutil.copytree(gtest_suite, suite, symlinks=True)
    manifest = json.loads((suite / "manifest.json").read_text())
    manifest["default_factor"] = BUDGET_FACTOR
    (suite / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return suite


def _status(verdict: dict) -> tuple:
    status = verdict["status"]
    if status == "passed":
        return "pass", ""
    if status == "skipped":
        return "skip", verdict.get("failure", "")
    cause = status.get("failed") if isinstance(status, dict) else status
    text = json.dumps(cause)
    kind = "fail"
    if "signal" in text:
        kind = "crash"
    elif "timed_out" in text:
        kind = "timeout"
    return kind, (text + " " + verdict.get("failure", ""))[:300]


def run(harvest_bench: Path, gtest_suite: Path, c: CBuild, work: Path,
        test_filter: Optional[str]) -> list:
    work.mkdir(parents=True, exist_ok=True)
    suite = suite_copy(gtest_suite, work)
    report = work / "report.json"
    if report.exists():
        report.unlink()
    cmd = [harvest_bench, "run", "--suite", suite, "--build-dir", work / "build",
           "--json", report]
    if c.lib is not None:
        cmd += ["--lib", c.lib]
    if c.bin is not None:
        cmd += ["--bin", c.bin]
    env = build_env()
    if test_filter:
        # The runner plans the tests that the suite binary lists, and GoogleTest applies
        # this variable to the list.
        env["GTEST_FILTER"] = test_filter
    try:
        run_logged(cmd, work / "harvest-bench.log", env=env)
    except RuntimeError as e:
        # harvest-bench exits nonzero when a test fails; the report still has the verdicts.
        if not report.exists():
            return [TestResult("<harvest-bench run>", "build-error", 0.0, str(e))]
    data = json.loads(report.read_text())
    data = data.get("run", data)
    results = []
    for v in data["verdicts"]:
        status, note = _status(v)
        results.append(TestResult(v["name"], status, float(v.get("time_secs") or 0.0), note))
    return results
