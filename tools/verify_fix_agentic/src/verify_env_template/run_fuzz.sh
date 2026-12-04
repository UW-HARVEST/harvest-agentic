#!/usr/bin/env bash
# Run one property with the budgets below, in a directory of links to the
# caller's working directory (see README_fuzz.md).
set -euo pipefail

# Campaign defaults: edit here, or override in the environment for one run.
# Record budget increases and their reason in VERIFY.md.
FUZZ_RSS_LIMIT_MB="${FUZZ_RSS_LIMIT_MB:-2048}"       # Per-process soft RSS, MiB.
FUZZ_HARD_LIMIT_MB="${FUZZ_HARD_LIMIT_MB:-3072}"     # cgroup memory, MiB; no swap.
FUZZ_FILE_LIMIT_MB="${FUZZ_FILE_LIMIT_MB:-2048}"     # Largest file a campaign process can write (ulimit -f), MiB.
FUZZ_DURATION_SECONDS="${FUZZ_DURATION_SECONDS:-120}"
FUZZ_INPUT_TIMEOUT_SECONDS="${FUZZ_INPUT_TIMEOUT_SECONDS:-10}"
# The hard limit needs systemd-run --user/cgroup v2. Set it explicitly to 0
# only when an external container/cgroup already bounds the campaign.

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

fail() { echo "run_fuzz.sh: $*" >&2; exit 2; }
if [[ $# != 1 || ! $1 =~ ^[[:alnum:]_]+\.[[:alnum:]_]+$ ]]; then
  fail "usage: $0 Suite.Property (edit campaign defaults at the top of $0)"
fi
property="$1"
for name in FUZZ_RSS_LIMIT_MB FUZZ_FILE_LIMIT_MB FUZZ_DURATION_SECONDS FUZZ_INPUT_TIMEOUT_SECONDS; do
  value="${!name}"
  [[ $value =~ ^[1-9][0-9]{0,8}$ ]] || fail "$name must be a positive integer"
done
[[ $FUZZ_HARD_LIMIT_MB =~ ^(0|[1-9][0-9]{0,8})$ ]] ||
  fail "FUZZ_HARD_LIMIT_MB must be a nonnegative integer"
if (( FUZZ_HARD_LIMIT_MB > 0 && FUZZ_HARD_LIMIT_MB <= FUZZ_RSS_LIMIT_MB )); then
  fail "FUZZ_HARD_LIMIT_MB must exceed FUZZ_RSS_LIMIT_MB to allow reporting headroom"
fi
binary="$here/build-fuzz/verification_tests"
[[ -x $binary ]] || fail "build the fuzzing binary with $here/build_fuzz.sh first"
for tool in timeout tee mktemp; do
  command -v "$tool" >/dev/null || fail "required command is missing: $tool"
done

[[ -r $here/memory_scope.sh ]] || fail "missing $here/memory_scope.sh"
# shellcheck source=memory_scope.sh
source "$here/memory_scope.sh"
memory_scope_launcher "$FUZZ_HARD_LIMIT_MB" FUZZ_HARD_LIMIT_MB || exit 2

mkdir -p "$here/fuzz-artifacts"
artifacts="$(mktemp -d "$here/fuzz-artifacts/${property}.XXXXXX")"
mkdir -p "$artifacts/reproducers" "$artifacts/corpus" "$artifacts/cwd"
trap 'rm -rf "$artifacts/cwd"' EXIT
trap 'exit 143' TERM INT HUP
find "$PWD" -mindepth 1 -maxdepth 1 -exec ln -s -t "$artifacts/cwd" {} +
export FUZZTEST_REPRODUCERS_OUT_DIR="$artifacts/reproducers"
export FUZZTEST_TESTSUITE_OUT_DIR="$artifacts/corpus"
# An OOM report must not create a multi-gigabyte core dump.
ulimit -c 0
command=("${MEMORY_SCOPE[@]}" timeout --kill-after=5s
  "$((FUZZ_DURATION_SECONDS + 30))s" "$binary"
  "--fuzz=$property" "--fuzz_for=${FUZZ_DURATION_SECONDS}s"
  "--rss_limit_mb=$FUZZ_RSS_LIMIT_MB"
  "--time_limit_per_input=${FUZZ_INPUT_TIMEOUT_SECONDS}s")
{
  echo "Budgets: RSS=${FUZZ_RSS_LIMIT_MB}MiB, cgroup=${FUZZ_HARD_LIMIT_MB}MiB, file=${FUZZ_FILE_LIMIT_MB}MiB, duration=${FUZZ_DURATION_SECONDS}s, input=${FUZZ_INPUT_TIMEOUT_SECONDS}s"
  echo "Adjust defaults at the top of: $here/run_fuzz.sh"
  echo "Working directory: $artifacts/cwd (links to $PWD)"
  echo "Rust library: ${RUST_LIB_PATH:-none}"
  echo "Artifacts: $artifacts"
  # Keep the recorded invocation readable; the memory guard above is fixed
  # runner code, not a user-supplied campaign option.
  printf 'Campaign: '; printf '%q ' "$binary" "${command[@]: -4}"; printf '\n'
} | tee "$artifacts/run.log"

set +e
# The file-size limit applies to the campaign, not to the log that tee writes.
(cd "$artifacts/cwd" && ulimit -f "$((FUZZ_FILE_LIMIT_MB * 1024))" && "${command[@]}") 2>&1 |
  tee -a "$artifacts/run.log"
statuses=("${PIPESTATUS[@]}")
set -e
status="${statuses[0]}"
# A failed log write must not be reported as a successful campaign either.
if (( status == 0 && statuses[1] != 0 )); then status="${statuses[1]}"; fi
printf '%s\n' "$status" > "$artifacts/exit_status"
if (( status == 153 )); then
  echo "A campaign process wrote a file larger than FUZZ_FILE_LIMIT_MB=${FUZZ_FILE_LIMIT_MB} (signal SIGXFSZ)." >&2
fi
if (( status != 0 )); then
  echo "Campaign failed or incomplete (exit $status). Inspect $artifacts/run.log; do not count this as a pass." >&2
fi
exit "$status"
