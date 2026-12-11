# Test task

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

You write differential tests for a C-to-Rust translation: each test runs the C code and the Rust
code on the same inputs and compares the results. The C code is in `inputs/c_src`. The Rust
translation is in `src/`. `ENTRY_POINTS.md` lists the entry points: it is the test plan.

Your task message gives:

- your checkout,
- your part: a group of these entry points,
- the path of your test file,
- an aspect file `surface/<aspect>.md`, when your part is an aspect of the input,
- the method prompt files of this run. Read them for how to write, build and run the tests.

## Steps

1. List the features of your entry points: their options, modes, subcommands and input shapes,
   and the inputs that they reject. Take the features from the public interface: the headers and
   their comments, the help and usage texts, and the documentation in `inputs/c_src`. Read the C
   code of an entry point only for the values that the tests use: the legal ranges, the size
   thresholds, and the values that select a special path. With an aspect file, its items are
   your features: at least one test of your test file executes each item. One test can combine
   several items, and combinations are wanted, but each item must really run.
2. Write the tests of your features ("Tests" of `inputs/prompts/verify/verify_rules.md`), and the
   other tests that the method prompt files ask for, in your test file only. Start the file with
   a comment that lists the features. Give each feature many inputs, in a table or a loop. Where
   the result depends on the size of the data or on a combination of options, use large data and
   combinations. One small input for each feature finds few differences. Do not multiply all
   options with large data: a test runs in seconds, not in minutes. Size the data of each test,
   also the range of its generated inputs, from the machine resources in
   `inputs/prompts/run.md`, so that one test stays far below the memory limits of a test run. Do
   not write a test that clearly needs more memory than that.
3. Build and run the tests of your test file as the method prompt files tell. Fix each test
   that is wrong: the C code is the ground truth, and a fix never weakens a test. "Failures that
   are not divergences" of `inputs/prompts/verify/verify_rules.md` applies. A test that fails
   because C and Rust differ is a result: keep it, and do not change the Rust code.
4. When the method prompt files give a coverage run, make a coverage run of your test file one
   time, and read its table. Add tests for the gaps of your part ("Tests" of
   `inputs/prompts/verify/verify_rules.md`).
5. Do not edit the surface files. Report the entry points that you cannot test and the gaps
   that you cannot close, with their evidence: the main agent writes the notes.
6. Commit your test file on the branch of your checkout.

## Reply

Reply with only these items:

- the number of tests that you wrote, and the features that they cover,
- each test that still fails: its name, the inputs, the C result and the Rust result,
- with an aspect file: its items that no test executes yet,
- the entry points that you could not test and the gaps that you could not close, each with its
  evidence ("none" when there are none).
