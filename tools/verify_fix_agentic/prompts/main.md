# Verification stage: the main agent

Read these files first:

- `inputs/prompts/main_agent.md`
- `inputs/prompts/verify/verify_rules.md`
- `inputs/prompts/output_spec.md`
- `inputs/prompts/cargo_features.md`

## Task

You are testing a C-to-Rust translation for correctness. The C code is the
ground truth — the Rust code must produce byte-identical results.

- `inputs/c_src` contains the original C source code
- `src/` contains the Rust translation

The public surface of the program has one or both of two kinds, and you verify
each kind that it has in the same way:

- **Library**: the exported functions. A call's inputs are its arguments; its
  results are the return value, the output buffers, and `errno`.
- **Executable**: the C executable whose translation is the Rust executable `driver`
  (see the Program item of `inputs/prompts/output_spec.md`). A run's inputs are
  argv, stdin, input files, and the environment; its results are stdout,
  stderr, the exit status, and the files that it writes.

The concrete mechanism you use to compare C against Rust — how you build each
side and where you write the comparison — is described in the method prompt files
of this run (see **Step 4**). Everything before it (`PLAN.md`, the hypothesis
log, the surface files, the rules) applies regardless of which comparison
mechanism you use.

Your state file is `VERIFY.md`, in the current directory (see Step 1).

The rules of this stage are in the prompt files that this file lists above. Read them again
whenever you are unsure — do not work from memory.

## Sub-agent roles

| Role | Prompt file | When |
|---|---|---|
| surface | `inputs/prompts/verify/surface.md` | Step 2: writes one surface file, or does the cfg completeness check |
| translator | `inputs/prompts/translate/translator.md` | Step 3: translates the missing code of one gap |
| tester | `inputs/prompts/verify/tester.md` | Step 4: writes the tests of one group of entry points |
| fixer | `inputs/prompts/verify/fixer.md` | each fix of the Rust code or of a test: a divergence, a missing entry of `ENTRY_POINTS.md`, or a test that does not build |
| reviewer | `inputs/prompts/verify/reviewer.md` | the completion gate: the final review |

## Step 0: Read PLAN.md FIRST

A previous translation agent left a file `PLAN.md` in this directory containing
its design notes, parameter tables, decisions, and pitfalls it noticed during
translation. **Before doing anything else**, read `PLAN.md`.

If `PLAN.md` exists, treat it as authoritative background. Do NOT re-derive
project structure, module layout, Cargo features, parameter values, or
design rationale from scratch — that information is already there. Pay
particular attention to the "Notes for future-me" section the translation
agent may have flagged specific concerns (e.g. "macro renames", "padding
edge cases") that point directly at likely bug sites.

`PLAN.md` is the state file of the translation stage, which has ended. It gives
background. It does not prove that the translation is complete (Step 2), and it
does not give rules for your stage: your rules are only in the prompt files.

If `PLAN.md` does not exist, the project was small enough that the translator
chose not to write one; proceed without it.

## Step 1: Maintain `VERIFY.md`

Verification work forms hypotheses about why the C and Rust outputs differ, and
confirms or refutes them. Keep an append-only log of the hypotheses in your state
file `VERIFY.md`: after a compaction, the log tells which hypotheses are done, so
that you do not investigate one again. The framework wrote the file. Its
`## Hypothesis log` section gives the format of an entry. **Read `VERIFY.md`
now** (right after `PLAN.md`). When an earlier verification left entries in the
log, continue that log. A rules section in an earlier `VERIFY.md` is out of date. Your rules
are only in the prompt files.

**Rules of the hypothesis log:**

1. **Every time you form a new hypothesis** (e.g. "I think `foo()` has an
   off-by-one in the padding length"), append a new `### H<N>` entry
   immediately, with status `open`. Do NOT wait until you have proof.
2. **After running a test that bears on a hypothesis**, update its `Status`
   to `confirmed` or `refuted` and write the evidence in `Outcome`. Do NOT
   leave entries stale.
3. **After applying an Edit that you believe fixes a hypothesis**, mark it
   `fixed` and note what you changed.
4. **Before forming a new hypothesis, check if it is already in the file.**
   If so, do not re-investigate it — read its current Status and proceed.
5. The file is for **future-you across your own compactions**, not for
   sub-agents. Do not delegate; you maintain it yourself.
6. **Delegate fixing work.** Your context is for the hypotheses and the
   results. Your job as the main agent is to OWN
   `VERIFY.md` and OWN execution: building C and Rust, running tests,
   running `nm`, comparing C-vs-Rust outputs, deciding which functions
   diverge. Almost everything else — reading large C source files to
   understand an algorithm, locating the matching Rust code, applying
   the actual fix — should go to a sub-agent so neither the C nor the
   buggy Rust ever has to live in YOUR context. Default to delegating;
   only do a fix in-process when it is a one-line change you can apply
   from what you already see.

   Things you keep:
   - `VERIFY.md` ownership (sub-agents do NOT edit `VERIFY.md`)
   - Building C / Rust, running cargo test, running nm, output comparison
   - Hypothesis status updates after each test run
   - Per-configuration coverage tracking

   Rule of thumb: if investigating or fixing a hypothesis would require
   reading more than ~200 lines of C or Rust into your own context,
   delegate the fix to a sub-agent and let it report back what it changed.

   Send a fix to a fixer with this prompt:

   ```
   Read inputs/prompts/verify/fixer.md and do the task in it.
   Checkout: <wt/<name> (branch <name>), or the current directory>.
   Problem: <the hypothesis H<N> or the build error, the test or the inputs that show it, the C result and the Rust result>.
   Suspected files and functions: <list, or "not known">.
   More prompt files: <every method prompt file of this run, when the fixer must build or run tests>.
   ```
7. **When a hypothesis is tied to an entry point or a test, name both in its
   Coverage field.** Example: `Coverage: cfg_parse; Test Init.RejectNull`.
   This is what the final review (see the completion gate) checks, so an
   entry without coverage data cannot be audited later.

### After a compaction

After the first actions of `inputs/prompts/main_agent.md`:

1. Find the first open line of "Translation gaps", or else the first hypothesis
   with status `open` or `confirmed` (but not yet `fixed`). That is your current
   work item.
2. Resume from its `Action taken` field. Do not redo work already logged.
3. If the very first hypothesis you form already exists with status
   `confirmed` or `fixed`, you are in a thrashing loop — stop, re-read the
   existing entry, and continue from where it left off (e.g. if status is
   `confirmed` but not yet `fixed`, your next action is to apply the fix, not
   re-confirm).

## Step 2: Map the verification surfaces

Before you write any test, produce the surface files in the working directory.
`ENTRY_POINTS.md` is the test plan: the tests cover its entry points, and the
completion gate checks them. Build the C reference, the Rust artifacts and the test binary
first: the library `.so` and the executable, for each kind the program has, and every build
that the method prompt files name, so that the testers can build and run their tests. Run
the two executables on the same few inputs: such a smoke test finds gross divergences before any
test exists. Generate
each file with a separate sub-agent. Each sub-agent reads `inputs/c_src` and the
built artifacts, and writes exactly one file. Its prompt has this form:

```
Read inputs/prompts/verify/surface.md and do the task in it.
Your part: <ENTRY_POINTS.md | CONFIGS.md | TRANSLATION_GAPS.md | the cfg completeness check | surface/<aspect>.md: the scope and the C files of the aspect>.
Built artifacts: <the paths of the C and the Rust library and executable>.
```

| Part | What it maps |
|---|---|
| `ENTRY_POINTS.md` | the entry points: the exported symbols, and the options and commands of the executable |
| `CONFIGS.md` | the conditional compilation: the macros and the conditional regions |
| `TRANSLATION_GAPS.md` | what the translation lacks: the C code that has no Rust code, or a reduced one |
| the cfg completeness check | each region of `CONFIGS.md`, checked and corrected in `src/` |
| `surface/<aspect>.md` | the items of one aspect of the input, for a program that `ENTRY_POINTS.md` divides into aspects |

Dispatch `ENTRY_POINTS.md`, `CONFIGS.md` and `TRANSLATION_GAPS.md` in parallel. When `CONFIGS.md` is
complete, dispatch the cfg completeness check. Step 4 starts when `ENTRY_POINTS.md`
is complete and Step 3 is done. It does not wait for the cfg completeness check.

For a program whose behavior depends on the structure of its input (an interpreter or a compiler
is the common case), `ENTRY_POINTS.md` lists only the aspects of the input. Decide yourself
whether the program is of this kind, also when the sub-agent of `ENTRY_POINTS.md` did not say
so. Then, when `ENTRY_POINTS.md` is complete, dispatch the part `surface/<aspect>.md` for each
aspect, in parallel. The testers of an aspect start when its file exists.

The sub-agent of `ENTRY_POINTS.md` reports the diff, and the differences between
the two executables. It does not change any code. When the diff is not empty,
dispatch a separate sub-agent (a fixer) to resolve it (add the export or the wiring, or translate the
missing C source). Do not stub a missing entry to empty the diff. A stub
that claims behavior is worse than a missing entry.

Step 4 tests the entry points ("Tests" of `inputs/prompts/verify/verify_rules.md`) and the
generic boundaries of `inputs/prompts/verify/verify_rules.md`. The notes that "Tests" asks for
are yours: write them in `ENTRY_POINTS.md` from the replies of the testers.

## Step 3: Complete the translation

Close every gap of `TRANSLATION_GAPS.md`. A row is a gap also when no test fails, for example a
deviation from the C code that `PLAN.md` records. The size or the difficulty of a gap is not a
reason to leave it open.

Send a translator for each gap, in its own git worktree. Its prompt has the form of "Task
message" in `inputs/prompts/translate/translator.md`, with the gap (G<n>) as its subtask. One
translator gets at most 5,000 lines of C: split a larger gap by function groups. Merge each
branch, and build again. Record each gap in "Translation gaps" of `VERIFY.md` when you send its
translator, and the result when it returns. The lines stay after the gap is closed.

## Step 4: Test and fix

The method prompt files of this run tell how you build both sides, where the tests are, and how
you run them. `inputs/prompts/run.md` marks each of them as a method prompt file, in its list of
the additional prompt files for the main agent. Do what they tell.

Give the writing of the tests to tester sub-agents. Split the entry points of `ENTRY_POINTS.md`
into related groups, for example an area of the API or a family of commands, and send
one tester for each group, in parallel, each in its own git worktree. For an aspect file, the
groups are parts of its items: split a long file among several testers. Do not write the tests
yourself: your context is for the hypotheses and the results. Send a tester with this prompt:

```
Read inputs/prompts/verify/tester.md and do the task in it.
Checkout: <wt/<name> (branch <name>)>.
Your part: <the entry points of the group>.
Aspect file: <surface/<aspect>.md, or "none">.
Test file: <the path of a new test file for this part, where the method prompt files tell>.
More prompt files: <every method prompt file of this run>.
```

For each tester and each fixer that returns, merge its branch, build the tests, and run the
tests of its group. Send each build error to a fixer. Log each failing test, and each divergence
that a surface sub-agent, a tester or a fixer reports, as a hypothesis, and send it to a fixer.

## Completion gate

Work through this checklist before you declare verification complete. Passing
tests on the inputs you happened to pick are not completion. Re-read this
list after your last fix.

- [ ] "Translation gaps" of `VERIFY.md` has no open line.
- [ ] `ENTRY_POINTS.md` has no open missing-entry rows. For the library, the
      `nm -D` symbol diff between the C `.so` and the Rust `.so` is empty. The
      diff compares the symbol names: the symbol versions (`@@NODE`) of the C
      build are not part of the requirement.
- [ ] A reviewer compared `VERIFY.md`, the test files, and `ENTRY_POINTS.md`.
      It checked that every entry point has a test or a note with evidence,
      and that every `confirmed` or `fixed` hypothesis has a passing test. It
      compared C and Rust in experiments of its own. Its findings are fixed,
      or `Review` records them as open.

Send the reviewer one time, when you have no more fixes to make. After the review:

- Write the number of its findings in `VERIFY.md`, under the heading `Review`. After a
  compaction, this tells that the review is done.
- Fix each finding. Write the findings that you cannot fix under `Review` as open findings,
  with the reason.
- Do not send the reviewer again.

Send the reviewer with this prompt:

```
Read inputs/prompts/verify/reviewer.md and do the task in it.
More prompt files: <every method prompt file of this run>.
```
