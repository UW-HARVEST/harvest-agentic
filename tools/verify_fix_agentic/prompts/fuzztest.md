# Property-based fuzzing with FuzzTest

This file adds to `inputs/prompts/verify/method_gtest.md`. Name it in the prompt of each tester,
fixer and reviewer. A tester writes the `FUZZ_TEST`s of its part. Only the main agent runs
campaigns, and the item that this file adds to the completion gate is its duty. A sub-agent does
only the part of this file that its task message gives.

`verify_env/` is also set up for FuzzTest,
a property-based, coverage-guided fuzzing layer that runs on top of GoogleTest.
It is an **additional** capability, but do not treat it as exotic. A handful of
fixed `TEST` cases only pins down the exact inputs you happened to pick, and
hand-chosen inputs systematically miss the regions where C and Rust diverge —
so wherever an API has an input *dimension* worth exploring, the default should
be a `FUZZ_TEST` over that dimension (alongside any fixed regression tests),
not a few static values.

Concretely, add a `FUZZ_TEST` covering each of these dimensions when the API
under test has them:

- **The primary input payload** — the main thing the API consumes, usually
  something like a byte stream, a string, an input program/document, or the raw
  numeric operands of a computation. Fuzz it as the corresponding value
  (`std::vector<uint8_t>`, `std::string`, a typed operand, ...); do not settle
  for a few hand-written literals.
- **Any scalar/string/enum parameter that changes behavior** — a level,
  mode/flag, size/count, offset, or path selector that steers the function down
  different code paths. Give the parameter a domain (below) so the fuzzer varies it and
  the coverage guidance can drive each branch.
- **Any other parameter that is fuzzable** — any additional inputs that the API consumes and that can vary in a meaningful way.
- **A sequence of operations on one object** — where an object lives across calls, a property
  over a generated list of operations (configure, use, reset, use again) on one object of each
  side, compared after each step.
- **The executable's argv, stdin, and input files** — build a `harvest::Run`
  from the property's parameters and compare `harvest::RunBoth`. The child
  processes give the fuzzer no coverage feedback, so this property generates
  around your seeds: give it good seeds and vocabulary domains (option names
  times values, commands times arguments), and vary argv as well as stdin.
  Keep two times `Run::timeout_secs` below the per-input time limit. Leave
  out an input only when it has side effects outside the working directory,
  has nondeterministic output, or makes the C run time out. Do not leave out
  inputs only because they can be slow: the C timeout already catches them.
  A Rust run that times out when the C run does not is a divergence. To
  reach library code that only the executable registers, escape arbitrary
  bytes into its input syntax (for example a quoted literal).

Pick the mechanism per area of the API. Broad valid-path areas belong in
`FUZZ_TEST` properties, because the fuzzer explores them far beyond what
hand-picked inputs reach. An error path also belongs in a property when its
triggers are cheap to express as a domain: derive invalid sizes, buffer
offsets, or enum values from fuzz input bytes and let the fuzzer sweep them
against the rejection contract. When a trigger is too specific for a domain,
write a fixed single-point `TEST` for it instead.

Choose a domain that covers the legal range (see the domain
guide below and, for anything not covered here, `verify_env/docs/`). Refer to the C documentation and implementation to determine the legal range of each parameter.

A property is an ordinary C++ function that asserts an invariant; you register it
with `FUZZ_TEST` and describe the legal inputs with domains. The same file can
hold both plain `TEST`s and `FUZZ_TEST`s:

```cpp
#include "fuzztest/fuzztest.h"
#include "gtest/gtest.h"

// Differential property: C and Rust must agree on every generated input.
// kModeMin, kModeMax and kMaxInputSize are placeholders, not real values.
// Take the bounds of `mode` from the C source of the API under test.
void ProcessEquivalent(int mode, const std::vector<uint8_t>& input) {
  EXPECT_EQ(RunC(mode, input), RunRust(mode, input));
}
FUZZ_TEST(ApiDifferential, ProcessEquivalent)
    .WithDomains(fuzztest::InRange(kModeMin, kModeMax),
                 fuzztest::VectorOf(fuzztest::Arbitrary<uint8_t>())
                     .WithMaxSize(kMaxInputSize));
```

Choosing domains — describe *what inputs are legal*, do not filter after the fact:

- Integers: `fuzztest::InRange(lo, hi)`; `fuzztest::Arbitrary<int>()` for the full range.
- Enums: `fuzztest::ElementOf<E>({E::kA, E::kB})` (never fuzz a raw int then cast).
- Buffers: fuzz a `std::vector<uint8_t>` and pass `.data()`/`.size()` — never fuzz
  a pointer and a length as independent parameters. Cap size with `.WithMaxSize(n)`
  so a single input does not get too slow.
- Strings: `fuzztest::Arbitrary<std::string>()`, `fuzztest::Utf8String()`, or
  `fuzztest::InRegexp("...")` for simple formats.
- Dependent parameters (the legal range of one parameter depends on the value
  of another): wrap them in a
  struct and build it with `fuzztest::StructOf` / `fuzztest::FlatMap`.
- Sizes: bound the input size, the output expansion and the work for each input, so that an
  input stays far below the time and memory limits of a campaign. Free the contexts of both
  sides on every iteration, also on the error paths.
- Avoid `fuzztest::Filter` over a low-acceptance predicate — most inputs get
  discarded and the campaign wastes its budget. Generate structured values directly.
- Seeds: a domain alone rarely produces the inputs that the code treats
  specially. Read the C code to find them: boundary values, size thresholds,
  extreme values, and input shapes that select a special path. Add these
  inputs as seeds with `.WithSeeds`. The fuzzer then mutates them and
  explores the branches near them.
- Reach: a coverage run of your test file also runs the short sample that each property gets
  in unit-test mode. When its table shows that a property does not reach the C code that it is
  for, adjust the domain and the seeds. A property that runs the executables has no other
  measure of its reach.

The above is a cheat-sheet, not the full story. The complete official FuzzTest
reference is vendored under `verify_env/docs/` for you to read on demand — go
there when you need a domain or macro this section does not cover:
`domains-reference.md` (every domain and combinator, with examples),
`fuzz-test-macro.md` (`FUZZ_TEST`, `.WithDomains`, `.WithSeeds`),
`flags-reference.md` (runtime flags), `use-cases.md` (differential-testing
patterns).

Two build modes (use separate build directories — do not toggle the flag in place):

- **Unit-test mode** (default build): plain `TEST`s run normally and each
  `FUZZ_TEST` runs briefly as a smoke check. Good for a fast compile-and-check.
  Run it with `verify_env/run_tests.sh`, like every other unit-test run.
- **Fuzzing mode**: an instrumented, coverage-guided campaign against one property.
  `verify_env/build_fuzz.sh` configures it (Clang + `-DFUZZTEST_FUZZING_MODE=ON`).
  Run a campaign with:

  ```
  ./verify_env/run_fuzz.sh ApiDifferential.ProcessEquivalent
  ```

  Run this from the project directory, with the variables of a test run
  (`verify_env/README.md`). `verify_env/README_fuzz.md` describes budgets,
  environment overrides, system prerequisites, and saved artifacts.

Running discipline of the main agent — a `FUZZ_TEST` is not exercised until you run a real
campaign:

- After the first coverage run of all tests (`inputs/prompts/verify/method_gtest.md`), when the
  tests of a group pass, build with `verify_env/build_fuzz.sh`, and run the campaigns
  of the properties of the groups whose tests pass with `verify_env/run_fuzz_all.py` (see its
  `--help`). Do not write your own loop of `run_fuzz.sh` calls.
- `run_fuzz_all.py` chooses how many campaigns run at once. Start it without `--jobs`. When
  that goes wrong (campaigns killed for memory, a very slow machine, or too few campaigns for
  the machine), set the number with `--jobs N` from the resources in `inputs/prompts/run.md` and
  in its output. Record N and the reason in `VERIFY.md`.
- Adjust budgets in the configuration block at the top of `run_fuzz.sh` or through its
  environment variables. Record the effective budgets, the changes and the reasons in
  `VERIFY.md`. Do not bypass resource limits to make an OOM disappear. Set
  `FUZZ_HARD_LIMIT_MB=0` only in the case that `verify_env/README_fuzz.md` gives: an outside
  container or cgroup already limits the memory.
- OOM, timeout, signal termination, or a failed launcher is an incomplete campaign (see
  "Failures that are not divergences" of `inputs/prompts/verify/verify_rules.md`). Keep the log
  and file reproducer under `verify_env/fuzz-artifacts/`. See `verify_env/README_fuzz.md` for execution details.
- A unit-test run (`verify_env/run_tests.sh`) only samples each
  `FUZZ_TEST` for about a second with no coverage feedback — a smoke check, not
  fuzzing. It will catch shallow divergences but never the ones that need a
  structured or rare-shaped input. Do not treat "the test binary passed" as
  "the property was fuzzed".
- Confirm that each campaign is real: the output must show `Total runs` climbing, and
  `Corpus size` and `Edges covered` too for a property that calls the library. For a property
  that runs the executables, the edges are those of the test binary, not of the program: do not
  judge the campaign by them.
- The standard duration of a campaign is the default of `run_fuzz.sh`.
- When a campaign finds a mismatch, retain the file reproducer (printed values can be
  truncated), log the mismatch as a hypothesis, and send it to a fixer. The fixer saves the
  printed reproducer as a fixed regression `TEST` when possible, fixes the Rust, and runs that
  test and all unit tests. Then run the campaign of that property again. Do not run all
  campaigns again after each fix.
- A new or changed `FUZZ_TEST` (its property, domains or seeds) needs a campaign of its own. A
  change that adds only a fixed `TEST` or a note does not need a campaign.

In fuzzing mode, the completion gate has one more item:

- [ ] Each `FUZZ_TEST` ran a fuzzing-mode campaign after its last change. The campaign passed,
      or `VERIFY.md` records its failure that is not a divergence.

For a property that calls the library, the coverage guidance comes from the C
reference in the test binary: the Rust library runs as a black box on every
input. A C reference of another configuration gives a flood of false failures:
build the fuzzing binary with the same `HARVEST_C_OPTIONS` as the configuration
that you test.

Fuzzing runs in-process, so a crash, an abort or a limit on either side ends the campaign. For a
campaign failure that is not a divergence ("Failures that are not divergences" of
`inputs/prompts/verify/verify_rules.md`), send a fixer to make the domain smaller, or to keep the
input out of the domain, and run the campaign again one time. When the campaign fails again in
such a way, stop the work on this property, and write the property and the failure in one line in
`VERIFY.md`.
