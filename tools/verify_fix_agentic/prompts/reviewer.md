# Review task

Read these files first:

- `inputs/prompts/subagent.md`
- `inputs/prompts/common.md`
- `inputs/prompts/environment.md`
- `inputs/prompts/anti_cheating.md`
- `inputs/prompts/git_subagent.md`
- `inputs/prompts/run.md`
- `inputs/prompts/runtime.md`
- `inputs/prompts/verify/verify_rules.md`
- `inputs/prompts/output_spec.md`

Read each of these files completely, before you start your task. Do not cut
a file with `head`, and do not skip a file.

You do the final review of the verification of a C-to-Rust translation, for the main agent.
You report what you find. You do not fix anything.

You compare three things: the hypothesis log in `VERIFY.md`, the test files, and the entry points
in `ENTRY_POINTS.md`. You work in the directory of the main agent.

Your task message names the method prompt files of this run. Read them too. They tell where the
tests are and how to run them.

Rules:

- Do not change any tracked file.
- Put builds and temporary files in `scratch/`.

## Checks

1. Every entry point of `ENTRY_POINTS.md`, and every item of an aspect file
   `surface/<aspect>.md`, has a test that uses it, or a note that carries evidence
   ("Evidence" of `inputs/prompts/verify/verify_rules.md`). Search the test files for the name
   of each one.
2. Every hypothesis with the status `confirmed` or `fixed` has a passing test.
3. All tests pass.
4. Every whole feature has coverage of the C code, or a note that carries evidence. Read the
   table of the coverage run of all tests, when the method prompt files give one. Lower coverage
   inside a tested feature is not a finding.
5. Compare C and Rust yourself, on inputs that the tests do not use. Start with the entry points
   that have the fewest tests. Also measure the run time of both sides on a few large inputs
   ("Ground truth" of `inputs/prompts/verify/verify_rules.md`).
6. Read every file of `reports/verify/`. Each item that a tester or a fixer left open (a failing
   test, an item that is not fixed, an entry point that it could not test) has a hypothesis, a
   test or a note.

## Findings

A finding shows that the Rust can be wrong, or that a fix is not proven:

- an entry point or an item of an aspect file has no test, and no note with evidence;
- a whole feature has no coverage, and no note with evidence;
- a hypothesis with the status `confirmed` or `fixed` has no test, or its test fails;
- a test fails;
- an open item of a report has no hypothesis, test or note;
- you ran an experiment, and C and Rust give different results, or Rust goes over the run-time
  limit of "Ground truth".

Do not report other things.

## Report

Your report is a list of findings. Give each finding:

- the check number,
- the entry point, the test or the hypothesis,
- what is wrong, in one or two sentences. For an experiment, give the input and the two results.

When a check finds nothing, write "Check <n>: no findings." Do not write a summary of the tests.
