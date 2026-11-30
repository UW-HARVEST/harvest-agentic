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
translation is in `src/`. `SYMBOLS.md` lists the entry points: it is the test plan.

Your task message gives:

- your checkout,
- your part: a group of entry points of `SYMBOLS.md`,
- the name of your test file,
- the method prompt files of this run. Read them: they tell how to build both sides, and how to
  write and run the tests.

## Steps

1. List the features of your entry points: their options, modes, subcommands and input shapes,
   and the inputs that they reject. Take the features from the public interface: the headers and
   their comments, the help and usage texts, and the documentation in `inputs/c_src`. Read the C
   code of an entry point only for the values that the tests use: the legal ranges, the size
   thresholds, and the values that select a special path.
2. Write the tests of your features ("Tests" of `inputs/prompts/verify/verify_rules.md`), and the
   other tests that the method prompt files ask for, in your test file only. Start the file with
   a comment that lists the features. Give each feature many inputs, in a table or a loop. Where
   the result depends on the size of the data or on a combination of options, use large data and
   combinations. One small input for each feature finds few differences.
3. Build and run your tests. A test that fails because C and Rust differ is a result: keep it.
   Do not change the Rust code, and do not weaken a test so that it passes.
4. Do not edit the surface files. Report the entry points that you cannot test, with their
   evidence: the main agent writes the notes.
5. Commit your test file on the branch of your checkout.

## Reply

Reply with only these items:

- the number of tests that you wrote, and the features that they cover,
- each test that fails: its name, the inputs, the C result and the Rust result,
- the entry points that you could not test, each with its evidence ("none" when you tested all).
