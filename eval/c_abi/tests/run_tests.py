#!/usr/bin/env python3
"""Measures a small C library and a translation with planted differences (fixture/): each difference must be
reported, and nothing else. Then checks when abi.json is written into the run directory."""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXPECTED = {
    "missing symbol": {"bad_missing"},
    "signature": {"bad_count", "bad_narrow", "bad_float_size", "bad_float_kind", "bad_bool_parameter",
                  "bad_bool_result", "bad_sign", "bad_no_result", "bad_fixed", "bad_va_list", "bad_assembly_type",
                  "bad_struct_size", "bad_struct_order", "bad_struct_result", "bad_struct_kind", "bad_struct_register",
                  "bad_struct_union"},
    "variable size": {"bad_table_size"},
    "read-only variable": {"bad_read_only"},
}
NOT_COMPARED = ["assembly_not_variadic"]
COUNTS = {"exported_symbols": 38, "functions": 33, "signatures_compared": 31, "signatures_not_compared": 1,
          "functions_without_debug_information": 3, "variables": 5, "writable_variables": 4}


def main() -> None:
    with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
        tmp = Path(tmp)
        run = tmp / "out_test_planted_model"
        shutil.copytree(HERE / "fixture" / "translation", run / "planted")
        shutil.copytree(HERE / "fixture" / "planted" / "test_case", run / "planted" / ".harvest" / "c_src")

        def measure(*options: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, HERE.parent / "c_abi.py", run, "--tests", HERE / "fixture",
                                   "--work", tmp / "work", *options], text=True, capture_output=True)

        # Differences are results, not errors.
        done = measure()
        assert done.returncode == 0, done.stderr
        result = json.loads((tmp / "work" / "results" / f"{run.name}.json").read_text())
        found = {}
        for x in result["exceptions"]:
            found.setdefault(x["property"], set()).add(x["name"])
        assert found == EXPECTED, (found, EXPECTED)
        assert [x["name"] for x in result["signatures_not_compared"]] == NOT_COMPARED
        wrong = {k: (result["counts"][k], n) for k, n in COUNTS.items() if result["counts"][k] != n}
        assert not wrong, wrong
        assert result["configuration"] == "out_test_*_model" and not (run / "abi.json").exists()

        assert measure("--write-runs").returncode == 0
        assert json.loads((run / "abi.json").read_text()) == result
        (run / "abi.json").write_text("{}\n")
        done = measure("--write-runs")
        assert done.returncode == 1 and "--overwrite" in done.stderr
        assert (run / "abi.json").read_text() == "{}\n"
        assert measure("--write-runs", "--overwrite").returncode == 0
        assert json.loads((run / "abi.json").read_text()) == result
    print("ok")


if __name__ == "__main__":
    main()
