#!/usr/bin/env bash
# Configure and build the verification test binary in fuzzing mode: Clang with
# coverage instrumentation, for a coverage-guided FUZZ_TEST campaign. Uses a separate build directory (build-fuzz) — never toggle the
# fuzzing flag inside an existing build dir.
#
# Then run a campaign, with the environment of the tests (see README.md):
#   ./run_fuzz.sh Suite.PropertyName
# Campaign budgets are configured at the top of run_fuzz.sh.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=shared_build.sh
source "$here/shared_build.sh"

CC=clang CXX=clang++ shared_build build-fuzz \
  -DCMAKE_BUILD_TYPE=RelWithDebInfo \
  -DFUZZTEST_FUZZING_MODE=ON -DHARVEST_C_OPTIONS="${HARVEST_C_OPTIONS:-}"

echo
echo "Built build-fuzz/verification_tests"
echo "Fuzz: ./run_fuzz.sh Suite.PropertyName"
echo "      with RUST_LIB_PATH, C_BIN_PATH and RUST_BIN_PATH as README.md shows"
echo "Budgets: edit the configuration block at the top of run_fuzz.sh"
