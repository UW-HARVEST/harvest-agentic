# Rules of the verification

The sections "Ground truth", "Tests", "Generic boundaries", "Failures that are not divergences",
"Evidence" and "Operational" apply to every reader. The section "Duties of the main agent" is for
the main agent only. A sub-agent does only the task that its task message gives.

## Ground truth
- The C code is the authoritative reference. Rust outputs must match C
  byte-for-byte on the whole public surface: every library call result, and
  every executable run result (stdout, stderr, exit status, written files).
- If C and Rust diverge, fix Rust. NEVER modify C.
- Rust that takes more than 5 times the time of C on the same large input is a divergence too.
- The C reference of a test is the C build that the test calls. Whether C crashes, hangs or
  returns on an input is judged only by that build, never by another build of the C code.

## Tests
- The goal of the tests is coverage of the C code: together, the tests execute the C code
  broadly.
- `ENTRY_POINTS.md` is the test plan. Every entry point gets differential tests: first its
  ordinary use, as its documentation and its header describe it, at the size that a user gives
  it, then its other features, the boundaries and tiny buffers, and the inputs that it rejects.
  This is a necessary condition of the goal, not the goal: an untested entry point has no
  coverage. A rejection test asserts that both sides return the same error code, sentinel
  value, or exit status and message, not only that both sides fail.
- Where a result depends on the size of the data, one table-driven test steps the size by
  factors of ten, from the smallest input to the largest that the time limit of a test allows,
  with the cheapest options at the largest sizes.
- Where the behavior depends on the structure of the input, as for an interpreter or a
  compiler, the aspect files `surface/<aspect>.md` list the items of the input. Every item gets
  a test.
- Coverage finds gaps. It has no target value. First, no whole feature that has a name (a
  command, a module, a group of functions) stays without coverage. This is worth far more than
  finer tests of a few features. Then look into coverage that is clearly lower than that of
  similar files, entry points or tests of the same program.
- Tests of error branches and rare combinations are good. Only one thing is forbidden: when no
  gap is clear and no such case clearly needs a test, do not dig for such cases to raise the
  coverage.
- An entry point that cannot be tested, or a gap that tests cannot close, gets a note in
  `ENTRY_POINTS.md` that carries evidence (see "Evidence"). Code that this build cannot reach is
  such a gap.

## Generic boundaries
The tests of the verification cover the generic boundaries: null pointers, zero and oversized
lengths, the extreme and special values that the API contract allows, values one step past a
valid range, and enum arguments with no valid variant. Where the API does not restrict a
parameter, its extreme values are those of its type. The C code takes any int where an API
declares an enum, and answers such calls through its default or error branch. Rust must answer
the same way. Where the API exposes state (a context, a stream, or a table that a later call or
an accessor shows), a test compares the state that a call leaves, not only its result. Where an
object lives across calls, tests also run a sequence on one object (create, configure, use, use
again, reset, use) and compare with C at each step, and use two inputs that are adjacent in one
buffer. For the executable, the generic boundaries are no arguments, unknown options, missing and
extra option values, empty stdin, input without a final newline, and stdin from a pipe.

## Failures that are not divergences
A test can fail when C and Rust do not differ:

- an input goes over a time, memory, stack or file-size limit,
- other work loads the machine,
- the C reference itself crashes, hangs or reports a memory error on the input,
- an instrumented build changes a result that the normal build does not change.

A failure is a divergence only when the C side completed (with success or with a normal error)
and the Rust side gave a different result, crashed, or did not end. Investigate and fix only these
failures. Do not look for the cause of a failure that is not a divergence, and do not send a
sub-agent to study it. Keep the input out of the test, and write the test and the failure in one
line in `VERIFY.md` (a sub-agent reports the line to the main agent).

## Evidence
- A note of an untested entry point, a coverage gap or an inactive-branch judgment
  carries evidence: an experiment, a definition-site grep, or a premise in
  `CONFIGS.md`. Reading alone is not evidence.

## Duties of the main agent

### Configuration coverage
- Test every configuration (see `inputs/prompts/cargo_features.md`): the grader
  can test any of them. When there are too many combinations, test every
  value of each option at least once and record the choice in `VERIFY.md`.
  For each configuration you test:
    1. Clean and rebuild C with the option values as cmake `-D` flags.
    2. Rebuild Rust with its Cargo features.
    3. Re-run integration tests and fix any mismatches before moving on.

### Completion
- Every region in `CONFIGS.md` is settled: conditional compilation in
  Rust, or a resolution to one branch with recorded evidence.
- Verification is complete only when `ENTRY_POINTS.md` has no open missing entry
  (for the library, the `nm -D` symbol diff is empty), the tests pass under
  every configuration you test, every
  `CONFIGS.md` region is settled, and the review rule of the completion
  gate in `inputs/prompts/verify/main.md` is met. Green tests on inputs you
  picked yourself are not completion.

## Operational
- The time limit of "Long commands" in `inputs/prompts/common.md` applies to
  every `cargo build`, `cargo test` and `cmake` command.
- If a single test takes too long, skip it and move on. Do not get stuck on
  one step.
