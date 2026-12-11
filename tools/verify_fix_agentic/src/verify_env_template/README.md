# verify_env — differential verification environment

A ready-to-use GoogleTest environment for comparing the original C reference
against the translated Rust, for each kind of public surface the program has:

- **Library**: when the C build makes a shared library, the C reference
  (`inputs/c_src`) is compiled into the test binary; the translated Rust `.so`
  is loaded as a black box via `dlopen`. Without a shared library, the test
  binary has no C reference and the tests use no Rust library.
- **Executable**: the C executable and the Rust executable run as child
  processes on the same input.

## Files

- `CMakeLists.txt` — fetches a pinned GoogleTest, compiles the C reference into
  the test binary, links, and registers tests. Normally unedited.
- `import_c_build.py` — imports the build settings of the C project from its own
  CMake build: the sources of its library, their compile definitions, include
  directories and options, and the libraries it links. Select a configuration
  with `HARVEST_C_OPTIONS` (`-D` flags), for example
  `HARVEST_C_OPTIONS="-DOPT=OFF" ./verify_env/build.sh`.
- `verification_tests.cc` — the test file you write. Declare the C functions in
  the `extern "C"` block; resolve the Rust ones via `harvest::RustLib`. More test
  files go in `tests/*.cc` of this directory; the build picks them up.
- `harvest_diff.h` — differential-comparison helpers: buffer fill pattern and
  normalized observation struct for library calls; `Run` and `RunBoth` for
  executable runs.
- `rust_lib.h` — loads the translated `.so` (path from `RUST_LIB_PATH`) with
  `RTLD_LOCAL` and resolves symbols.
- `build.sh` — build in unit-test mode, into `build-test/`. A git worktree
  builds with the `CMakeLists.txt` of the main checkout (see `shared_build.sh`).
- `test_file.py` — build and run the tests of one test file: it compiles and
  links the file with the compile and link commands of the built unit-test
  build, and runs the program with `run_tests.sh`. It takes no lock and writes
  nothing into the build.
- `run_tests.sh` — run the test binary with memory and time limits. Use it for
  every test run.
- `build_coverage.sh` — build with the C reference compiled for coverage, into
  `build-coverage/` (see "Coverage of the C code").
- `coverage_report.py` — print which lines of the C code a coverage run
  executed: per source file, or per function of one file.
- `memory_scope.sh` — the memory cgroup launcher that the run scripts share.
  Do not run it directly.

## Build and run

Run these commands from the translated project directory. Skip the lines for
a kind of surface the program does not have.

```bash
# 1. Build the translated Rust (the .so and the `driver` executable):
cargo build --release
#    -> target/release/lib<crate>.so, target/release/driver

# 2. Build the C reference executable with the C project's own build: the C
#    executable whose translation is `driver`. Turn on the CMake option that
#    builds it if it is off by default:
cmake -S inputs/c_src -B verify_env/build-c-bin -DCMAKE_BUILD_TYPE=Release
cmake --build verify_env/build-c-bin -j2

# 3. Build the test binary:
./verify_env/build.sh

# 4. Run the tests, pointing the variables at the built artifacts:
RUST_LIB_PATH="$(pwd)/target/release/lib<crate>.so" \
C_BIN_PATH="$(pwd)/verify_env/build-c-bin/<executable>" \
RUST_BIN_PATH="$(pwd)/target/release/driver" \
  ./verify_env/run_tests.sh

# GoogleTest flags go after the script name:
RUST_LIB_PATH=... ./verify_env/run_tests.sh --gtest_filter='Suite.Case*'
```

The C and Rust libraries export the same public symbol names; that is why the C
side is linked statically and the Rust side is reached only through
`dlopen`/`dlsym`. A symbol the Rust `.so` fails to export shows up immediately
as a failed lookup.

`harvest::RunBoth(run)` runs both executables on the same `harvest::Run`
(argv, stdin, input files, environment variables) and returns both results:
exit status or signal, stdout, stderr, and the output files that you name. An
input file name can have directories (`dir/a.txt`). A test that uses `RunBoth`
fails when `C_BIN_PATH` or `RUST_BIN_PATH` does not name an executable file by
an absolute path.

The two runs use the same working directory and `HOME` paths, emptied before
each run, so paths in the output are the same. They also get the same
`argv[0]` and a fixed environment: `PATH`, `HOME`, `TMPDIR`, `LC_ALL=C`,
`TZ=UTC` and `MALLOC_PERTURB_`. `argv[0]` is the file name of the C
executable; `Run::argv0` sets another name, for a program that changes its
behavior by the name it is started under. `Run::env` adds variables to it or sets new
values. Stdin is a regular file with `Run::stdin_data`; `Run::stdin_pipe = true` makes
it a pipe that a second process feeds with the same data while the program runs, so a
read can return less than it asks for. `MALLOC_PERTURB_` makes the C library fill new and freed heap memory
with non-zero bytes, so a read of such memory does not see zeros by chance.

## Coverage of the C code

A coverage run shows which lines of the C code the tests executed. It uses
builds of the C code without optimization and with coverage instrumentation.
These builds only measure. The test results of a coverage run do not count:
unoptimized C can give other results than the normal build.

The main agent makes the coverage builds (steps 1 and 2), in the main
checkout. A tester does not build them: its coverage run (step 3) uses these
builds, also from a git worktree.

```bash
# 1. The test binary, with the C reference compiled for coverage. Build it
#    again before a run of all tests, when the test files changed:
./verify_env/build_coverage.sh

# 2. The C executable: step 2 above, with the same options, plus these:
cmake -S inputs/c_src -B verify_env/build-c-coverage \
  -DCMAKE_BUILD_TYPE=Coverage -DCMAKE_C_FLAGS="-O0 --coverage"
cmake --build verify_env/build-c-coverage -j2

# 3. Run the tests with COVERAGE_DATA, a directory for the data of this run,
#    and C_BIN_PATH at the coverage build of the C executable. One file:
COVERAGE_DATA=scratch/coverage/<name> \
C_BIN_PATH="<main checkout>/verify_env/build-c-coverage/<executable>" \
RUST_BIN_PATH=... RUST_LIB_PATH=... \
  ./verify_env/test_file.py verify_env/tests/<name>.cc
#    All tests:
COVERAGE_DATA=scratch/coverage/all C_BIN_PATH=... RUST_BIN_PATH=... \
  RUST_LIB_PATH=... ./verify_env/run_tests.sh

# 4. The tables: per source file, and per function of one source file:
./verify_env/coverage_report.py scratch/coverage/<name>
./verify_env/coverage_report.py scratch/coverage/<name> <source file>
```

- A coverage run first deletes the data that an earlier run left in its
  directory. Give parallel runs different directories.
- The C executable writes its data into its build directory. At the end of
  the run, the data moves into the directory of the run. Coverage runs with
  the same C executable wait for each other.
- A process that a signal ends (a crash, the timeout) writes no data.
- A line counts as executed when one of the builds executed it. A source file
  that no test executed has 0%.
- A function that only calls another function has high coverage also when
  that function has none. Read the rows of the functions that it calls too.

## Memory and time limits

A test with a defect can use all the memory of the machine. For example, a loop
that makes no progress can grow a buffer without end. `run_tests.sh` has
memory protection to stop this. It applies two memory limits, a file-size
limit and a time limit to each run:

| Setting | Default | Meaning |
|---------|---------|---------|
| `TEST_AS_LIMIT_MB` | `2048` | Address-space limit for each test process (`ulimit -v`), in MiB |
| `TEST_HARD_LIMIT_MB` | `3072` | cgroup memory limit for the run and its child processes, in MiB, with swap disabled |
| `TEST_FILE_LIMIT_MB` | `2048` | Largest file that a test process or its child processes can write (`ulimit -f`), in MiB |
| `TEST_TIMEOUT_SECONDS` | `600` | Time limit for the run |

When a test asks for more memory than the address-space limit, the allocation
fails. C code gets `NULL`, C++ code gets `std::bad_alloc`, and Rust stops with
"memory allocation of N bytes failed". GoogleTest then reports the name of the
test, and the machine stays usable. Treat this result as a test failure and
find its cause.

The cgroup limit is a second barrier. It also bounds child processes. Keep it
above the address-space limit so that the first limit fails first. When the
cgroup kills a process, systemd stops the whole run, and the runner exits with
status 137 or 143. When the time limit expires, the runner exits with status
124. In these cases the output can stop in the middle of a test. Run a smaller
`--gtest_filter` to find the test. Core dumps are disabled.

A process that writes a file past the file-size limit gets the signal
`SIGXFSZ` and stops. When this is the test binary, the run stops and the runner
exits with status 153. When it is a child process of `RunBoth`, the result of
that side has an error, and the test fails.

Each call gets its own limits. Parallel calls add up: three parallel runs can
use three times `TEST_HARD_LIMIT_MB`.

The defaults are correct for ordinary tests. If a test really needs more
memory or time, read `run_tests.sh` and override a setting for one run:

```bash
TEST_AS_LIMIT_MB=4096 TEST_HARD_LIMIT_MB=5120 \
  RUST_LIB_PATH="$(pwd)/target/release/lib<crate>.so" \
  ./verify_env/run_tests.sh --gtest_filter='Suite.LargeInput'
```

Record the change and its reason in `VERIFY.md`. Before you increase a
limit, make sure that the growth is not a defect in the test or in the Rust.
Do not run `build-test/verification_tests` directly, and do not remove the
limits to make a failure go away.

The cgroup limit requires Linux cgroup v2 with a working systemd user manager
(`systemd-run --user --scope` and memory-controller support). The runner
checks the applied `memory.max` and `memory.swap.max` inside the scope before
it starts the binary. If this check fails, the runner stops. It never runs the
binary without the cgroup limit. Inside a container or cgroup that already
limits memory, and only there, set `TEST_HARD_LIMIT_MB=0`. This prints a
warning and keeps the address-space limit and the time limit.
