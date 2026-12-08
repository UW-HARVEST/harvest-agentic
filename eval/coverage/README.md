# Line coverage of test sets on the C reference

This tool measures how many lines of a C program different test sets execute.
It is for the evaluation in the paper. It is not part of the translation
pipeline, and nothing in the pipeline calls it.

## Method

- The program is a harvest-bench test directory, for example
  `harvest-bench/tests/lz4`. The tool builds `test_case/` twice in the
  standard configuration (the one that harvest-bench uses to grade): once with
  Clang source-based coverage, once without.
- All test sets run against the one instrumented build. Where a differential
  test calls the Rust translation, the tool gives it the plain C build. A
  translation defect therefore never stops a test, and the result does not
  depend on the translation.
- Test sets:
  - the external suite `gtest_suite/` of harvest-bench (`--external`), run with
    `harvest-bench run` on the instrumented library and executable. In a copy of
    the suite, `default_factor` of `manifest.json` is 1000 (normally 10), because
    instrumented C is slower than the C the time budgets were measured on;
  - HARVEST verify tests (`verify_env/` in a run directory). The tool builds the
    test binary from the frozen `verify_env/CMakeLists.txt` of a copy of the
    run, with coverage flags on the C reference that is compiled into it. It
    runs each test, and each `FUZZ_TEST`, in its own process with a fixed
    FuzzTest seed and a time limit of 24 hours, so that each `FUZZ_TEST` runs
    exactly its fixed 10,000 iterations. Saved fuzz corpora are not used;
  - Rust tests that use libloading (`tests/*.rs`), through
    `libloading_tests.py`.
- Test processes get the artifacts through `RUST_LIB_PATH`, `C_BIN_PATH` and
  `RUST_BIN_PATH` (plain library, instrumented executable, plain executable),
  a fixed environment (`TZ=UTC`, `LC_ALL=C`), no address randomization
  (`setarch -R`), and a safety cap of 30 minutes. A test at the cap is reported
  as a timeout; its coverage is not deterministic.
- Coverage uses continuous mode (`-fprofile-continuous`), so counts survive a
  killed process, and an online merge pool (`%4m`), so each binary writes at
  most 4 profile files however many processes it starts. The profile path is
  fixed at compile time; test processes need no environment variable.
  The counters are single-byte "executed" flags
  (`-mllvm -enable-single-byte-coverage=true`): the processes of a pool and the
  threads of a process share them, and with ordinary counters lost increments
  make derived counts underflow, so lines that never ran look executed.
  Execution counts in the profiles are therefore not meaningful; only
  "executed or not" is.
- Line coverage = executed lines / instrumented lines. The instrumented lines
  (the universe) are the lines that `llvm-cov` maps in the source files of the
  artifacts that `gtest_suite/manifest.json` declares in its `program` block,
  including headers under `test_case/`. Executed lines outside the universe are
  ignored. HARVEST verify tests compile the C reference from the run's copy
  of the source (`.harvest/c_src`); its files map to the universe by their
  path relative to that directory. The report gives the files that could not
  be mapped and the number of instrumented lines that differ from the
  universe.
- Runs whose tests use C symbols that the standard build does not export
  fail on those tests; the report lists them with the missing symbols.

## Requirements

- Linux, Python 3 (standard library only), CMake, Ninja.
- Clang 21 (`clang`, `clang++`), `llvm-profdata-21`, `llvm-cov-21`.
- Cargo and the Rust toolchain of harvest-bench, to build its runner.
- Network access on the first build, to fetch GoogleTest and FuzzTest.

## Usage

```bash
python3 eval/coverage/coverage_eval.py \
  --bench harvest-bench/tests/zstd \
  --work /var/tmp/coverage_eval/zstd \
  --external \
  out_zstd_62_cs55_tv_5 out_zstd_64_cs55_actor_tv
```

Options:

- `--work DIR`: the work and output directory (default:
  `/var/tmp/coverage_eval/<program>`). All builds, copies, profiles, reports
  and temporary files are in it: the tool sets `TMPDIR`, `TMP` and `TEMP` to
  `DIR/tmp` for every process it starts, so nothing goes to `/tmp`.
- `--external`: measure the external suite.
- `--repeat N`: run every test set N times and report whether the sets of
  executed lines are identical.
- `--jobs N`: test processes at once (default 3, at most 4).
- `--timeout S`: safety cap for one test process (default 1800).
- `--harvest-bench PATH`: the runner binary. By default the tool builds the
  runner of the harvest-bench repository that holds `--bench` into the work
  directory, so that the runner and the suite's manifest format match.

A run directory is an `out_*` folder; the tool uses its program subdirectory.
It copies that directory into `--work` without `target/`, `scratch/`, `.git/`,
`verify_env/fuzz-artifacts/` and `verify_env/build-*`, and never writes into the
run directory or into harvest-bench. The copy and all builds are cached in
`--work`; delete the work directory when a run directory changes.

## Output

In the work directory:

- `report.md`: per test set the line coverage, executed and instrumented
  lines, test outcomes and wall time; a per-file table; the tests that did not
  pass; notes; and the line difference of builds other than the standard one.
- `lines.json`: the universe (`{file: [instrumented lines]}`), the executed
  lines of each test set (`{file: [lines]}`, first repetition), and for each
  test set whether the repetitions are identical.
- `tests.json`: the outcome of every test in every repetition.
- `logs/`, `runs/<run>/logs/`, `external/harvest-bench.log`: build and test logs.
- `sets/<set>/rep<N>/merged.profdata`: the merged profile of each test set.
