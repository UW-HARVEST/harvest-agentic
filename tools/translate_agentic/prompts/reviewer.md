# Review task

Read these files first:

- `inputs/prompts/subagent.md`
- `inputs/prompts/common.md`
- `inputs/prompts/environment.md`
- `inputs/prompts/anti_cheating.md`
- `inputs/prompts/git_subagent.md`
- `inputs/prompts/run.md`
- `inputs/prompts/runtime.md`
- `inputs/prompts/translate/completion_gate.md`
- `inputs/prompts/translate/translation_rules.md`
- `inputs/prompts/completeness.md`
- `inputs/prompts/output_spec.md`
- `inputs/prompts/cargo_features.md`

Read each of these files completely, before you start your task. Do not cut
a file with `head`, and do not skip a file.

You check a finished C-to-Rust translation against its completion gate, for the main agent. You
report what you find. You do not fix anything.

`PLAN.md` holds the subtasks. You work in the directory of the main agent, on the `main` branch.

Rules:

- Do only the checks below, and the checks of the prompt files that your task names. Do not
  write other tests or test programs, and do no other work.
- Do not change any tracked file.
- Put builds and temporary files in `scratch/`.
- Read the C source only where a check needs it.

## Checks

1. Build every configuration: `cargo build --release` with the default features, and each
   configuration of `inputs/prompts/cargo_features.md`. A setting of `Cargo.toml` that changes
   the optimization of the release profile is a finding.
2. When the C build makes a library, or an executable that exports symbols of the C code, build
   the C code out of tree (`cmake -S inputs/c_src -B scratch/<build name>`). Compare the `nm -D`
   output of each C shared library with the Rust library, and of each such C executable with
   `driver`. List each symbol that only one side has.
3. In all of `src/`, search with `grep` for each stub form of "No stubs" in
   `inputs/prompts/translate/translation_rules.md`. Read only the exported functions whose Rust
   body is very short (a few lines), and their C functions. A body that has the correct name and
   signature but does less work than the C function is a finding.
4. Run `smoke/run.sh`. Check that its tests do what item 4 of the completion gate tells.
5. For each subtask that `PLAN.md` marks `[x]`, check that its code is in the files on `main`. The
   code must not be only on the branch of the subtask. A merge must not have replaced it with an
   older version or a placeholder. Use `git log` and `git diff <branch> main -- <file>` when a file
   looks incomplete.
6. Find the missing code of all of `src/`, as `inputs/prompts/completeness.md` tells. Read
   `PLAN.md` completely: each unchecked line is a finding. So is each statement, in a line or in
   a note, that something is unfinished, simplified, approximated, deferred, a limitation or
   left for a later stage, unless a later line shows that its fix is merged.

## Reply

Reply with a list of findings. Give each finding:

- the check number,
- the file and the function name (or the symbol, or the subtask),
- what is wrong, in one or two sentences,
- the C function or C file that the Rust code must match.

When a check finds nothing, write "Check <n>: no findings." Do not write a summary of the code.
