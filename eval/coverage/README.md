# Line coverage of test sets on the C reference

This tool measures how many lines of a C program different test sets execute.
It is for the evaluation in the paper. It is not part of the translation
pipeline, and nothing in the pipeline calls it.

## Method

- A program is a harvest-bench test directory, for example
  `harvest-bench/tests/lz4`. The tool builds `test_case/` twice in the
  standard configuration (the one that harvest-bench uses to grade): once with
  Clang source-based coverage, once without.
- All test sets of a program run against the one instrumented build. Where a
  differential test calls the Rust translation, the tool gives it the plain C
  build. A translation defect therefore never stops a test, and the result does
  not depend on the translation. A test can still fail; what it executed counts.
  Usual causes are output that contains the path of the executable, undefined
  behavior of the C code, which the two builds can resolve differently, and
  output that contains the environment: the profile runtime sets the variable
  `__LLVM_PROFILE_RT_INIT_ONCE` in an instrumented process.
- Test sets:
  - the external suite `gtest_suite/` of harvest-bench (`--external`), run with
    `harvest-bench run` on the instrumented library and executable. In a copy of
    the suite, `default_factor` of `manifest.json` is 1000 (normally 10), because
    instrumented C is slower than the C the time budgets were measured on;
  - HARVEST verify tests (`verify_env/` in a run directory). The tool builds the
    test binary from the frozen `verify_env/CMakeLists.txt` of a copy of the
    run, with coverage flags on the C reference that is compiled into it. It
    runs each test, and each `FUZZ_TEST`, in its own process. A `FUZZ_TEST`
    runs 1,000 inputs (`--fuzz-iterations`) from a fixed seed; see "FuzzTest
    iterations". One that fails stops at that input. Saved fuzz corpora are not
    used;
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
  program's objects, including headers under `test_case/`. The objects are the
  artifacts that `gtest_suite/manifest.json` declares in its `program` block,
  and the other shared libraries of the same build that these link. Executed
  lines outside the universe are ignored. HARVEST verify tests compile the C
  reference from the run's copy of the source (`.harvest/c_src`); its files map
  to the universe by their path relative to that directory. The report gives
  the files that could not be mapped and the number of instrumented lines that
  differ from the universe.
- When the manifest declares only an executable, and the executable links one
  library of the same build, that library is also the one for in-process tests
  (`RUST_LIB_PATH`).
- Runs whose tests use C symbols that the standard build does not export
  fail on those tests; the report lists them with the missing symbols.
- A program that uses random numbers of the system (for example a hash seed
  from `/dev/urandom`) can execute a few lines in one run and not in another.
  `--repeat` shows whether this happens.

### FuzzTest iterations

FuzzTest has the number of iterations of its unit-test mode, 10,000, in its
source. The tool gets the FuzzTest version that the run's
`verify_env/CMakeLists.txt` names, applies `fuzztest-iterations.patch`, and
gives the result to CMake with `FETCHCONTENT_SOURCE_DIR_FUZZTEST`. No file of
the run changes. A patch that does not apply, a test binary without the patched
code, and a missing number are errors; the tool never falls back to 10,000.
For another FuzzTest version, make the same change in that version's
`fuzztest/internal/runtime.cc` and update the patch.

### Programs that refuse Clang

Coverage needs Clang. When CMake cannot configure a program with Clang, the tool
configures it with `gcc_front.py` as the C compiler. This program is GCC during
the configuration and Clang during the build. It compiles a file with GCC,
without coverage, when Clang cannot compile it; such files are in
`c_build.uninstrumented_files` of the result, and their lines are not in the
universe. `gcc_front.py` also describes two workarounds for Clang that it
applies; neither changes a source file.

## Requirements

- Linux, Python 3.11 or later (standard library only), CMake, Ninja, `strace`.
- Clang 21 (`clang`, `clang++`), `llvm-profdata-21`, `llvm-cov-21`,
  `llvm-readelf-21`.
- GCC, for the programs that refuse Clang.
- Cargo and the Rust toolchain of harvest-bench, to build its runner.
- Network access on the first build, to fetch GoogleTest and FuzzTest.

## Usage

```bash
python3 eval/coverage/coverage_eval.py \
  --bench harvest-bench/tests/zstd --bench harvest-bench/tests/lz4 \
  --external \
  out_zstd_62_cs55_tv_5 out_zstd_64_cs55_actor_tv out_lz4_85_cs55_tv
```

A run directory is an `out_*` folder. It belongs to the `--bench` program that
its program subdirectory is named after. Write `PROGRAM=RUN` when the names
differ.

Options:

- `--work DIR`: the work and output directory (default:
  `/var/tmp/coverage_eval`), with one subdirectory per program. All builds,
  copies, profiles, reports and temporary files are in it: the tool sets
  `TMPDIR`, `TMP` and `TEMP` for every process it starts, so nothing goes to
  `/tmp`. One invocation at a time can use a work directory. Keep the path
  short: tests make Unix sockets below it.
- `--external`: measure the external suite of every `--bench` program.
- `--write-runs`: write `coverage.json` into each measured run directory.
  Without this option the tool never writes into a run directory.
- `--external-out DIR`: write the results of the external suites to
  `DIR/<program>-<harvest-bench commit>.json`.
- `--overwrite`: let these two options replace a file with a different result.
- `--fuzz-iterations N`: inputs per `FUZZ_TEST` (default 1000).
- `--repeat N`: run every test set N times and report whether the sets of
  executed lines are identical. The first repetition gives the result.
- `--jobs N`: test processes at once (default 3, at most 4). The runner of the
  external suite runs one test process at a time.
- `--timeout S`: safety cap for one test process (default 1800).
- `--filter PATTERN`: only the tests that a GoogleTest filter selects. This is
  for trials; `--write-runs` and `--external-out` refuse such a result.

An error ends only the test set in which it occurs; the tool goes on with the
others and exits with status 1. The summary names the error.

### Stopping and continuing

Stop the tool with Ctrl+C or SIGTERM. It then ends all test processes and waits
until they have exited; the last log line says so. Every command runs under
`supervise.py`, which also ends processes that moved to a session of their own,
and which cleans up when the tool itself is killed.

The same command continues: a test set that is complete is not measured again,
and builds are reused. A result is reused only while its inputs are the same:
the C source, the manifest's `program` block, the tests (the run's files, or the
external suite and the sources of the runner), the tool, Clang, and the options.
The harvest-bench commit is not an input: after an unrelated commit, the result
is reused unchanged and keeps the commit that was measured, also in the file
name of `--external-out`.

## Output

In the work directory:

- `summary.md`: one line per test set, with its state.
- `<program>/report.md`: per test set the line coverage, executed and
  instrumented lines, test outcomes and wall time; a per-file table; the tests
  that did not pass; notes; and the line difference of builds other than the
  standard one.
- `<program>/sets/<test set>/`: the result of one test set (`external`, or the
  name of the run directory; `trials/` in place of `sets/` with `--filter`):
  - `coverage.json`: the result for the archive, see below;
  - `lines.json`: the instrumented lines and the executed lines, by file;
  - `details.json`: the outcome of every test in every repetition, and the lines
    that differ between repetitions;
  - `rep<N>/merged.profdata`: the merged profile.
- `logs/`, `<program>/logs/`, `<program>/runs/<run>/logs/`,
  `<program>/external/harvest-bench.log`: build and test logs.

### coverage.json

| Field | Content |
|---|---|
| `schema_version` | 1 |
| `program` | the harvest-bench program |
| `test_set` | `kind` (`external-suite`, `harvest-verify`, `rust-libloading`), `run` (null for the external suite), `sha256` of the test files |
| `coverage` | `executed_lines`, `instrumented_lines`, `percent`, of all tests together |
| `tests` | for `plain` and `fuzz` tests: the total and the number per outcome |
| `fuzz` | `iterations`, `prng_seed` and the FuzzTest version; null when the test set cannot have fuzz tests |
| `harvest_bench` | state when it was measured: `commit`, whether the program had `uncommitted_changes`, `c_source_sha256`; for the external suite also `suite_sha256` and `runner_sha256` |
| `tool` | `commit`, whether `eval/coverage` has `uncommitted_changes`, `sha256` of the tool's files, `clang` version |
| `c_build` | the measured `objects`, the `compiler`, and `uninstrumented_files` |
| `measurement` | wall time, options, repetitions and whether they are identical, end time |
| `not_passed` | name, kind, status, time and first failure of each test that did not pass |
| `files` | `executed` and `instrumented` lines of each source file |

The hash of a set of files is the SHA-256 of its sorted lines
`file <sha256> <path>` and `link <target> <path>`.

The tool writes a result to a run directory or to `--external-out` only when it
is complete and harvest-bench had no uncommitted changes in that program when it
was measured.

## Tests

`python3 eval/coverage/tests/test_reuse.py` checks when results are reused. It
builds nothing.
