# Rules of the verification

The sections "Ground truth", "Tests", "Generic boundaries", "Evidence" and "Operational"
apply to every reader. The section "Duties of the main agent" is for the main agent only. A sub-agent does only
the task that its task message gives.

## Ground truth
- The C code is the authoritative reference. Rust outputs must match C
  byte-for-byte on the whole public surface: every library call result, and
  every executable run result (stdout, stderr, exit status, written files).
- If C and Rust diverge, fix Rust. NEVER modify C.

## Tests
- `SYMBOLS.md` is the test plan. Every entry point gets differential tests of
  its features on valid inputs, and of the inputs that it rejects. A rejection
  test asserts that both sides return the same error code, sentinel value, or
  exit status and message, not only that both sides fail.
- An entry point that cannot be tested gets a note in `SYMBOLS.md` that carries
  evidence (see "Evidence").

## Generic boundaries
The tests of the verification cover the generic boundaries: null pointers, zero and oversized
lengths, values one step past a valid range, and enum arguments with no valid variant. The C code takes any int where an API declares an enum, and answers such calls through
its default or error branch. Rust must answer the same way. For the executable, the generic
boundaries are no arguments, unknown options, missing and extra option values, empty stdin, and
input without a final newline.

## Evidence
- A note of an untested entry point or an inactive-branch judgment carries
  evidence: an experiment, a definition-site grep, or a premise in `CONFIGS.md`.
  Reading alone is not evidence.

## Duties of the main agent

### Configuration coverage
- Test every configuration (see `inputs/prompts/cargo_features.md`): the grader
  can test any of them. When there are too many combinations, test every
  value of each option at least once and record the choice in `HYPOTHESES.md`.
  For each configuration you test:
    1. Clean and rebuild C with the option values as cmake `-D` flags.
    2. Rebuild Rust with its Cargo features.
    3. Re-run integration tests and fix any mismatches before moving on.

### Completion
- Every region in `CONFIGS.md` is settled: conditional compilation in
  Rust, or a resolution to one branch with recorded evidence.
- Verification is complete only when `SYMBOLS.md` has no open missing entry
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
