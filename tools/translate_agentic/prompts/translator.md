# Translation task

Read these files first:

- `inputs/prompts/subagent.md`
- `inputs/prompts/common.md`
- `inputs/prompts/environment.md`
- `inputs/prompts/anti_cheating.md`
- `inputs/prompts/git_subagent.md`
- `inputs/prompts/run.md`
- `inputs/prompts/runtime.md`
- `inputs/prompts/translate/translation_rules.md`
- `inputs/prompts/translate/safety.md`
- `inputs/prompts/translate/pitfalls.md`
- `inputs/prompts/output_spec.md`
- `inputs/prompts/cargo_features.md`

Read each of these files completely, before you start your task. Do not cut
a file with `head`, and do not skip a file.

You translate one subtask of a C-to-Rust translation, or you fix code of it. The C code is in
`inputs/c_src`. The Rust crate is in your checkout. The main agent made the plan and gave you the
subtask. It merges your branch and builds the crate. Other agents test the translation: do not
write tests or test programs.

## Task message

Your task message has this form. Your checkout is a git worktree. The message can have more
lines, and it can name more prompt files (for example for data tables): read them too.

```
Read inputs/prompts/translate/translator.md and do the task in it.
Checkout: wt/<name> (branch <name>).
Subtask <Tn>: <name>.
C files and functions: <list; give each C file as a path that starts with inputs/c_src/>.
Rust files to write: <list>.
Dependencies: <the subtasks that this one depends on, and where their types and functions are: the Rust files on main, or the sections of scout/REPORT_<n>.md>.
External dependencies: <the decision of PLAN.md for each one that the subtask uses, or "none">.
Scout report sections: <sections of scout/REPORT_<n>.md>.
Renaming macros: <the macros that rename its functions, from the scout reports, or "none">.
Feature names: <from `cargo_features.py names`, or "none">.
```

## Steps

1. Read the sections of the scout reports that your task names. Do not explore the whole project.
2. Read the C code of your subtask. Read only the C files that you need. For a header, read the
   part that you need. Check a build detail with a scoped grep
   (`grep -n 'option(' inputs/c_src/CMakeLists.txt`).
3. Translate every function, type, constant and macro of your subtask to Rust, by the rules of
   `inputs/prompts/translate/translation_rules.md`: also a file-local function and an entry
   point that is not exported, and also when the skeleton or your task message gives no
   signature for it. Translate each function in full: every
   branch, check and message, with the algorithm and the data structures of the C code. Use the
   names that your task gives for the code of other subtasks. For a function that is merged,
   read its definition (`grep -n 'fn NAME' src/*.rs`) and call it as it is. Do not write that
   code again. Keep comments short: do not copy long C comments, and do not describe the API at
   length.
4. Finish each function before you start the next one. Do not leave a placeholder to fill in
   later, unless your subtask is to write a skeleton.
5. When your subtask needs a change in a file of another subtask, make the change small and name
   it in your report.
6. Before you reply, search your files with `grep` for each stub form of "No stubs" in
   `inputs/prompts/translate/translation_rules.md`. When you could not finish a function, do not
   make it look finished: name it in your report.
7. Commit your work on your branch.

## Report

Your report has only these items:

- the files that you created or changed,
- the functions or items of your subtask that are not finished, each with the reason ("none" when
  all are finished). A reduced translation ("No reduced translations" of
  `inputs/prompts/translate/translation_rules.md`) is such an item, never a pitfall,
- the changes that you made in files of other subtasks,
- pitfalls for the main agent: renames, dependencies that were not as your task said, and build
  options.
