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
makes the translation plan from your report. Other sub-agents translate the subtasks.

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

1. Inventory: each `.c` and `.h` file, its line count, and its role in one line. Include each
   file with another extension that a `.c` file includes (for example `.inc`).
2. Project type and build targets: library (exported functions), program (`main()`), or both. Each
   library target and each executable target of the default CMake build, with its source files.
   Mark the files that only an executable target has.
3. Public API: the public headers, and the count of the exported functions.
4. Types: each struct, union, enum and typedef of the group that more than one file uses, or
   whose fields a public header shows. Give its name, its `file:line`, the files of
   `inputs/c_src` that use it, and whether a public header shows its fields.
5. Functions: for an exported function that another file of `inputs/c_src` calls, its name and
   the files that call it. For a function that is not exported, and that another file uses (also
   a `static` function, through an `#include` of its file) or that is stored as a function
   pointer: its name, its `file:line`, and the files that use it.
6. Uses from other groups: the types and the functions that the group uses and that another file
   group defines, each with the file that defines it.
7. Build configurability: the build options and their values as the C project writes them, with
   `file:line`, the source files that they select, and the `#if` switches that they control. These
   become Cargo features (see `inputs/prompts/cargo_features.md`).
8. Symbol renames: macros that change linker symbols, for example `#define foo NAMESPACE(foo)`.
9. Dependency order: the files of the group from the bottom up. Each one uses only types and
   functions of the ones before it and of other groups. Name each cycle.
10. External dependencies: each library that the files use and whose source is not in
    `inputs/c_src`, other than glibc (libc, libm, pthread, dl, rt). Find them from the included
    headers and the link commands of the CMake files. For each one, give the functions that the
    code calls, and the `file:line` of its CMake link command and of the build option that selects
    it. If you built the C code for your task, also run `readelf -d` on the built library or
    program, and copy the `NEEDED` lines of the output into your report.
11. Main features: at most 5 features of your group that a user uses most. For each one, one
    simple input from the help text, the documentation or the public headers, and the run-time
    files and environment variables that the program needs to run it.
12. Generated files: each file that a tool wrote. The signs are a comment at its top that names
    the tool, `#line` directives that name another file, or the tool and its input in
    `inputs/c_src`. Give the tool, its input files (or "not in `inputs/c_src`"), and what the file
    holds: tables, a lookup from keys to values, a list of registrations, or code. A tool can copy
    hand-written code from its input into the file. Give the count of these copied lines, from the
    `#line` directives or from the input file. Also give each group of about 10 or more structs of
    one type that hold function pointers, and each run of about 30 or more calls that differ only
    in their literal arguments, with file and lines.

## Propose subtasks

Divide the translation of your group into subtasks. List them in dependency order, the bottom
first. Each subtask:

- has a list of files or functions, the subtasks that it depends on, and the files of other
  groups that it uses,
- has at most 5,000 lines of C. Split a file that is too large for this into function groups.
  For a generated file, count only the hand-written lines that the tool copied from its input.
- has at least 1,000 lines of C: merge a small subtask with closely related ones, unless no
  subtask is left to merge it with.

Keep the files of a cycle in one subtask when you can.

## Report

Your report is `scout/REPORT_<n>.md`. It starts with only the sections below, in at most 80
lines. After them, it has one section for each item of "Explore", in full, with the name of the
item. Leave out the types and the functions that only one file uses.

### Codebase summary

- Files: <one line per .c/.h with line count + 1-line role>
- Project type: bin / lib / both
- Build configurability: <the options and their values; the features that `cargo_features.py names` prints>
- Public API surface: <the public headers, and the count of the exported functions>
- External dependencies: <each library with the functions that the code calls, or "none">
- Dependency order: <the files from the bottom up, and the cycles>
- Main features: <one per line: feature — input — run-time files and environment variables, or "none">
- Generated files: <one per line: file — tool — input — what it holds — copied hand-written lines, or "none">

### Proposed subtasks

- [ ] S<n>.1: <name> — files/functions: <list> — C lines: <N> — depends on: <other subtasks> — uses from other groups: <files, or "none">

### Risks

At most 5 lines: renames, feature combinations, very large functions, and other problems for the
translation.
