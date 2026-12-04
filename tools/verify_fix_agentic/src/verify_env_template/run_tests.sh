#!/usr/bin/env bash
# Run the unit-test binary (build-test/verification_tests) with two memory
# limits and a time limit. Arguments go to the binary unchanged, for example:
#   ./verify_env/run_tests.sh --gtest_filter='Suite.*'
# The tests take the paths of the Rust library and of the executables from the
# environment (see README.md).
# TEST_BINARY runs another test program under the same limits (test_file.py
# sets it to the program of one test file).
# COVERAGE_DATA=<directory> makes a coverage run: the default binary is the one of
# build_coverage.sh, and the coverage data of the C code that runs goes into that
# directory. The run first deletes the coverage data of an earlier run there.
# Preserve the caller's working directory: some differential tests use
# project-relative paths.
set -euo pipefail

# Run defaults: edit here, or override in the environment for one run.
# Record limit increases and their reason in VERIFY.md.
TEST_AS_LIMIT_MB="${TEST_AS_LIMIT_MB:-2048}"       # Per-process address space (ulimit -v), MiB.
TEST_HARD_LIMIT_MB="${TEST_HARD_LIMIT_MB:-3072}"   # cgroup memory for the run, MiB; no swap.
TEST_FILE_LIMIT_MB="${TEST_FILE_LIMIT_MB:-2048}"   # Largest file a test process can write (ulimit -f), MiB.
TEST_TIMEOUT_SECONDS="${TEST_TIMEOUT_SECONDS:-600}"
# The hard limit needs systemd-run --user/cgroup v2. Set it explicitly to 0
# only when an external container/cgroup already bounds the run.

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

fail() { echo "run_tests.sh: $*" >&2; exit 2; }
for name in TEST_AS_LIMIT_MB TEST_FILE_LIMIT_MB TEST_TIMEOUT_SECONDS; do
  value="${!name}"
  [[ $value =~ ^[1-9][0-9]{0,8}$ ]] || fail "$name must be a positive integer"
done
[[ $TEST_HARD_LIMIT_MB =~ ^(0|[1-9][0-9]{0,8})$ ]] ||
  fail "TEST_HARD_LIMIT_MB must be a nonnegative integer"
if (( TEST_HARD_LIMIT_MB > 0 && TEST_HARD_LIMIT_MB <= TEST_AS_LIMIT_MB )); then
  fail "TEST_HARD_LIMIT_MB must exceed TEST_AS_LIMIT_MB so the per-process limit fails first"
fi
build=build-test build_script=build.sh
if [[ -n ${COVERAGE_DATA:-} ]]; then
  build=build-coverage build_script=build_coverage.sh
  mkdir -p "$COVERAGE_DATA"
  find "$COVERAGE_DATA" -name '*.gcda' -delete
  GCOV_PREFIX="$(cd "$COVERAGE_DATA" && pwd)"
  export GCOV_PREFIX
  # The C executable writes its data into its own build directory: an executable
  # can clear its environment before it exits. One coverage run at a time uses
  # that directory, and the data then moves into COVERAGE_DATA.
  c_build=/
  [[ ${C_BIN_PATH:-} == /* ]] && c_build="$(dirname "$C_BIN_PATH")"
  while [[ $c_build != / && ! -f $c_build/CMakeCache.txt ]]; do c_build="$(dirname "$c_build")"; done
fi
binary="${TEST_BINARY:-$here/$build/verification_tests}"
if [[ -n ${TEST_BINARY:-} ]]; then
  [[ -x $binary ]] || fail "TEST_BINARY is not an executable file: $binary"
else
  [[ -x $binary ]] || fail "build the test binary with $here/$build_script first"
fi
command -v timeout >/dev/null || fail "required command is missing: timeout"

[[ -r $here/memory_scope.sh ]] || fail "missing $here/memory_scope.sh"
# shellcheck source=memory_scope.sh
source "$here/memory_scope.sh"
memory_scope_launcher "$TEST_HARD_LIMIT_MB" TEST_HARD_LIMIT_MB || exit 2

# The address-space limit is set inside the scope, just before the binary
# starts, so systemd-run itself is not limited. A sanitizer build reserves
# terabytes of shadow address space and cannot run under this limit.
as_limit=(bash -c 'ulimit -v "$1"; shift; exec "$@"' harvest-address-limit
  "$((TEST_AS_LIMIT_MB * 1024))")
if LC_ALL=C grep -q -a -m 1 __asan_init "$binary"; then
  echo "WARNING: $binary uses AddressSanitizer; the address-space limit is skipped, the cgroup limit stays." >&2
  as_limit=()
fi

# An out-of-memory failure must not create a multi-gigabyte core dump.
ulimit -c 0
# A test that writes without end must not fill the disk.
ulimit -f "$((TEST_FILE_LIMIT_MB * 1024))"
if [[ -f ${c_build:-}/CMakeCache.txt ]]; then
  exec 8>"$c_build/.coverage.lock"
  if ! flock -n 8; then
    echo "Waiting for another coverage run with this C executable to end ..." >&2
    flock 8
  fi
  find "$c_build" -name '*.gcda' -delete
fi
set +e
"${MEMORY_SCOPE[@]}" "${as_limit[@]}" timeout --kill-after=5s \
  "${TEST_TIMEOUT_SECONDS}s" "$binary" "$@"
status=$?
set -e
if [[ -f ${c_build:-}/CMakeCache.txt ]]; then
  find "$c_build" -name '*.gcda' -print0 | while IFS= read -r -d '' data; do
    mkdir -p "$GCOV_PREFIX${data%/*}"
    mv "$data" "$GCOV_PREFIX$data"
  done
fi
case $status in
  124) echo "run_tests.sh: the run exceeded TEST_TIMEOUT_SECONDS=${TEST_TIMEOUT_SECONDS}." >&2 ;;
  153) echo "run_tests.sh: a process wrote a file larger than TEST_FILE_LIMIT_MB=${TEST_FILE_LIMIT_MB} (signal SIGXFSZ). Run a smaller --gtest_filter to find the test." >&2 ;;
  137|143) echo "run_tests.sh: the run was killed (exit $status). The memory cgroup (TEST_HARD_LIMIT_MB=${TEST_HARD_LIMIT_MB}) or the timeout can cause this. Run a smaller --gtest_filter to find the test." >&2 ;;
esac
exit "$status"
