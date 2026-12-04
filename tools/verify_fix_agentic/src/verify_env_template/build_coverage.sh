#!/usr/bin/env bash
# Configure and build the verification test binary with the C reference compiled
# without optimization and with coverage instrumentation, into build-coverage/.
# This build only measures which C code the tests execute. Its test results do
# not count: unoptimized C can differ from the normal build.
#
# Run the tests with COVERAGE_DATA set (see README.md):
#   COVERAGE_DATA=scratch/coverage/all ./verify_env/run_tests.sh
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=shared_build.sh
source "$here/shared_build.sh"

CC="${CC:-clang}" CXX="${CXX:-clang++}" shared_build build-coverage \
  -DCMAKE_BUILD_TYPE=RelWithDebInfo -DHARVEST_C_COVERAGE=ON \
  -DHARVEST_C_OPTIONS="${HARVEST_C_OPTIONS:-}"

echo
echo "Built build-coverage/verification_tests"
echo "Run:    COVERAGE_DATA=<directory> $here/run_tests.sh [GoogleTest flags]"
echo "Report: $here/coverage_report.py <directory>"
