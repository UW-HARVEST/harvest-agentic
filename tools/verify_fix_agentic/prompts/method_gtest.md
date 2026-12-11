# Verification method: GoogleTest

Name this file in the prompt of each tester, fixer and reviewer. A tester uses this file to write
its tests and to build and run the tests of its file. A fixer and the reviewer also use it to
build both sides and to run all tests. The section "The procedure of the main agent" holds the procedure and the
duties of the main agent. A sub-agent does only the part of that procedure that its task message
gives. It does not edit `VERIFY.md`. The steps that this file names (Step 2) are the steps of
the main agent in `inputs/prompts/verify/main.md`.

You compare C against Rust from **inside a C++ GoogleTest binary**. A ready-to-use
test environment has been placed in `verify_env/`. Every test input runs both
sides and compares the observable result with GoogleTest assertions:

- **Library** (when the C build makes a shared library): the C reference is
  compiled into the test binary; the translated Rust `.so` is loaded and called
  through its C-ABI exports.
- **Executable**: the test binary runs the C executable and the Rust
  executable as child processes on the same argv, stdin, and input files.

`verify_env/` already handles the infrastructure so you can focus on behavior:

- `CMakeLists.txt` — fetches a pinned GoogleTest, compiles the C reference, links everything,
  and registers the tests. You normally do not edit it.
- `verification_tests.cc` and `tests/*.cc` — the test files you write and extend. Each tester
  writes its own file, `verify_env/tests/<name>.cc`: the build compiles only these files.
- `harvest_diff.h` — helpers for differential comparison. For library calls:
  `FilledBuffer` (0xA5 pre-fill to expose short/uninitialized writes),
  `FirstDifference`/`HexDump`/`Explain` (attach `<< harvest::Explain(c, rust)`
  to an `EXPECT_EQ` to get the first difference on failure), `WithErrno`, and
  an `Observation` struct to extend. For executable runs: `Run` (argv, argv[0],
  stdin from a file or a pipe, input files, environment variables, output files to read back) and `RunBoth`,
  which runs both executables on one `Run` in a fresh working directory with a
  fixed environment and returns both results for `EXPECT_EQ` and `Explain`.
- `rust_lib.h` — loads the translated Rust `.so` (path from `RUST_LIB_PATH`) with
  `dlopen(..., RTLD_LOCAL)` so its symbols never collide with the statically
  linked C reference of the same name, and resolves functions with `dlsym`.
  Never link the Rust `.so` into the test binary.
- `build.sh` — configures and builds the test binary. It uses the `CMakeLists.txt` of the main
  checkout, also in a git worktree: change `CMakeLists.txt` in the main checkout.
- `test_file.py <test file> [GoogleTest flags]` — builds the tests of one test file with the C
  reference and the test frameworks, and runs them with `run_tests.sh`. It takes no lock.
- `run_tests.sh` — runs the test binary with memory and time limits.
  GoogleTest flags such as `--gtest_filter` go after the script name.
- `build_coverage.sh` and `coverage_report.py` — measure the coverage of the C code: the C
  lines that a run of the tests executes (`README.md`, "Coverage of the C code"). The test
  results of a coverage run do not count.
- `README.md` — exact build/run commands and pointers.

Always run the tests through `verify_env/run_tests.sh` (`test_file.py` uses it too). Do not run
`build-test/verification_tests` directly. The script applies memory and time limits, so a test
with a defect cannot stop the machine. If a test fails
because of these limits, examine the test first. A loop that makes no progress
can use all memory. If the test really needs more, read `verify_env/README.md`
and `run_tests.sh` to understand the limits, and change a setting for that run.

Write fixed-input differential tests with GoogleTest:

```cpp
#include "gtest/gtest.h"

// A fixed-input differential test of a library call.
// kSomeMode is a placeholder for a mode value from the C source.
TEST(ApiDifferential, EmptyInput) {
  EXPECT_EQ(RunC(kSomeMode, {}), RunRust(kSomeMode, {}));
}

// A fixed-input differential test of an executable run.
TEST(CliDifferential, UnknownOption) {
  harvest::Run run;
  run.args = {"--no-such-option"};
  auto [c, rust] = harvest::RunBoth(run);
  EXPECT_EQ(rust, c) << harvest::Explain(c, rust);
}
```

Normalize before comparing: pointer/allocator addresses, struct padding,
uninitialized bytes, timestamps, and other nondeterministic fields are not
meaningful differences. Initialize output buffers to a fixed pattern (e.g.
`0xA5`) before each call so you can detect one side writing a different range.
Keep normalization rules narrow and explicit: a broad pattern can hide a real
difference. A fixture (`TEST_F`) is the natural place to hold a library context across an
`init -> configure -> call -> observe -> destroy` sequence, with a fresh context per test. Also
test the generic boundaries of `inputs/prompts/verify/verify_rules.md`. Library code that only the
executable registers is covered through the executable.

## The procedure of the main agent

Then do the actual verification:

1. Build the C reference and the Rust artifacts. `verify_env/README.md` has the
   exact commands; in short, `cargo build --release` for the Rust `.so` and
   executable, the C project's own CMake build for the C executable, and
   `verify_env/build.sh` for the test binary.

   The C reference of the test binary has the build settings of the C project's
   own CMake build (`verify_env/import_c_build.py`). Build it for a configuration
   with `HARVEST_C_OPTIONS="<-D flags>" ./verify_env/build.sh`. The C reference is
   your ground truth: when a symbol you expect is missing, or every test fails
   together, check the C reference before you change the Rust.

   Make the coverage builds too. Always run `verify_env/build_coverage.sh`: every
   coverage run uses its test binary, also when the program has no library. When
   the program has an executable, make the coverage build of the C executable as
   well.
2. For each tester or fixer that returns, merge its branch, rebuild the test binary, and run the
   tests of its group with `verify_env/run_tests.sh`. Every time a test fails, append a hypothesis
   to `VERIFY.md`. Update the matching hypothesis to `fixed` when its test passes.
3. When the first testers of every group are merged, make one coverage run of all tests, and
   read its table. Send testers for the files and the functions that have no coverage ("Tests"
   of `inputs/prompts/verify/verify_rules.md`).
4. When the tests of every group pass, run all tests. Then make the coverage run of all tests
   again, with its data in `scratch/coverage/all`: the reviewer reads its table.
5. Keep going until every public entry point matches.
6. Re-run the comparison from `ENTRY_POINTS.md` after your last change. The
   diff must be empty before you finish. When you resolve a missing entry,
   follow the Step 2 rule: add the export or the wiring if the implementation
   exists, or translate the missing C source. Never add a stub.
