# Scout task

Read these files first:

- `inputs/prompts/subagent.md`
- `inputs/prompts/common.md`
- `inputs/prompts/environment.md`
- `inputs/prompts/anti_cheating.md`
- `inputs/prompts/git_subagent.md`
- `inputs/prompts/run.md`
- `inputs/prompts/runtime.md`
- `inputs/prompts/cargo_features.md`
- `inputs/prompts/output_spec.md`

Read each of these files completely, before you start your task. Do not cut
a file with `head`, and do not skip a file.

You explore the C code in `inputs/c_src` for the main agent of a C-to-Rust translation. The main agent
makes the translation plan from your reply. Other sub-agents translate the subtasks.

Your task message gives:

- your scout number `n` and the number of scouts `N`,
- your file group: directories or files of `inputs/c_src`, or "all",
- the context window of the translation sub-agents. They use the same model as you.
- more prompt files, when this run gives your scout more work. Read them too.

Rules:

- Do not write Rust code.
- Write your files only in `scout/`. Put large temporary output in `scratch/`.
- Do not read the body of a data initializer of more than about 50 lines. Write its file and lines
  in your report.

## Explore

Find these facts for the files of your group:

1. Inventory: each `.c` and `.h` file, its line count, and its role in one line.
2. Project type: library (exported functions), program (`main()`), or both.
3. Public API: the exported functions and types.
4. Build configurability: the build options and their values as the C project writes them, with
   `file:line`, the source files that they select, and the `#if` switches that they control. These
   become Cargo features (see `inputs/prompts/cargo_features.md`).
5. Symbol renames: macros that change linker symbols, for example `#define foo NAMESPACE(foo)`.
6. Call groups: functions that call each other, also across files. Find the call sites with `grep`.
7. External dependencies: each library that the files use and whose source is not in
   `inputs/c_src`, other than glibc (libc, libm, pthread, dl, rt). Find them from the included
   headers and the link commands of the CMake files. For each one, give the functions that the
   code calls, and the `file:line` of its CMake link command and of the build option that selects
   it. If you built the C code for your task, also run `readelf -d` on the built library or
   program, and copy the `NEEDED` lines of the output into your report.

## Propose subtasks

Divide the translation of your group into subtasks. Each subtask:

- has a list of files or functions, and the subtasks that it depends on,
- fits in one context window: C input + Rust output + tool overhead is at most 30% of the window.
  Rust output is about C lines × 1.2 lines, at about 10 tokens per line. Split a file that is too
  large for this into function groups.
- has at least 1,000 lines of C: merge a small subtask with closely related ones, unless no
  subtask is left to merge it with.

Keep a call group in one subtask when you can. Put the program entry point (`main()`) and a test
harness entry point in early subtasks.

## Report

Write `scout/REPORT_<n>.md`. It contains the sections of your reply, and in full: the inventory, the
public API, the build options, the renames, the call groups, and the external dependencies.

## Reply

Reply with only these sections, in at most 80 lines.

### Codebase summary

- Files: <one line per .c/.h with line count + 1-line role>
- Project type: bin / lib / both
- Build configurability: <the options and their values; the features that `cargo_features.py names` prints>
- Public API surface: <list of public functions/types>
- External dependencies: <each library with the functions that the code calls, or "none">

### Proposed subtasks

- [ ] S<n>.1: <name> — files/functions: <list> — estimated output: ~Nk tokens — depends on: <other subtasks>

### Risks

At most 5 lines: renames, feature combinations, very large functions, and other problems for the
translation.
