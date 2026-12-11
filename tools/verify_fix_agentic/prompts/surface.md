# Surface task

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

The surface files map what the verification of a C-to-Rust translation covers.
`ENTRY_POINTS.md` lists the entry points: it is the test plan. `CONFIGS.md` maps the conditional
compilation. `TRANSLATION_GAPS.md` lists what the translation lacks. An aspect file
`surface/<aspect>.md` lists the items of one aspect of the input. The C code is in
`inputs/c_src`. The Rust translation is in `src/`.

Your task message gives:

- your part: one surface file, or the cfg completeness check,
- the paths of the built C and Rust artifacts (libraries and executables).

Do only your part. Its section below tells what to do. Read `inputs/c_src` and the built
artifacts. Write a surface file in the working directory. Change no code, unless your part is the
cfg completeness check.

## `ENTRY_POINTS.md`

The entry-point surface. For the library, run `nm -D` on
both `.so` files, list every public symbol of the C `.so`, and mark every
symbol the Rust `.so` does not export. Compare the symbol names: the symbol
versions (`@@NODE`) of the C build are not part of the requirement. For the
executable, list every option, subcommand, and in-program command from the C
argument parser and
help text, and mark every one the Rust executable does not accept. For
each missing entry, record which case holds: the implementation exists in
Rust but is not reachable (not exported, not wired to the parser), or the
C source was never translated. Report the diff. Do not change any code, and
do not stub a missing entry.

For the executable, also run the C executable and the Rust executable one time
on each option and on each command, with the same input, and compare the
results. Also compare what the program defines at startup and its input can
read: the predefined variables with their values, and the constants. List
each difference with its input and the two results.

The behavior of some programs depends on the structure of their input, not on
its bytes: an interpreter or a compiler is the common case. Generated data
does not reach their code. For such a program, do not list the features of
the input in this file. List only its broad aspects (for a language, for
example: its syntax and control flow, each family of built-in functions, its
object model, its error handling), each with its C files and one line of
scope. Say in your reply that aspect files are needed.

## An aspect file

Your task message gives one aspect of `ENTRY_POINTS.md`. Write
`surface/<aspect>.md`. List in full detail every item of the aspect that
needs a test: each construct, built-in function, command and option, and each
distinct branch of their behavior that the C code shows. Give the legal use
of each item: its forms, the kinds and the ranges of its arguments, and its
contract. Write no test inputs and no tests: the testers decide how to
combine the items.

## `TRANSLATION_GAPS.md`

The surface of what the translation lacks. Find the missing code of all of
`src/` as `inputs/prompts/completeness.md` tells: read that file completely
first. `PLAN.md`, the plan of the translation, is a strong lead: its
unchecked lines, its notes, and the deviations from the C code that it
records. So are the files in `scout/`. The line counts of every module, and
the reading of each module that is too short, are the systematic method.
Write one row for each gap:

| # | C file and functions | Rust location, or "none" | what is missing | evidence | C lines |
|---|----------------------|--------------------------|-----------------|----------|---------|

The evidence is a line of `PLAN.md`, the line counts, your reading of both
sides, or the strings that the Rust code does not have.

## `CONFIGS.md`

The conditional-compilation surface. Collect every
macro that `#if`, `#else` and other variants reference in `inputs/c_src`, deduplicated. Skip
macros used only in system headers. Classify each macro:

- feature: the user sets it at build time, with `-D` or a CMake option.
- sys: the environment fixes it. A direct flag comes from the toolchain
  or the operating system. An indirect flag comes from a measurement,
  such as pointer width or byte order.
- constant: an in-source unconditional `#define` fixes it.

| macro | class (feature / sys / constant) | evidence |
|-------|----------------------------------|----------|

List every conditional region with its nesting and its activation premise,
written as an expression over the macros:

| # | location | activation premise |
|---|----------|---------------------|

Every class and every premise names its evidence in the row: a
definition-site grep hit, or a compile probe that prints the macro value
under the project build flags. Example: a source has `#ifndef FOO_ALIGN`
and then `#define FOO_ALIGN 1`. The macro is defined with value 1 by
default, so an `#if FOO_ALIGN` region is active unless the user overrides
the macro at build time. Do not decide that a branch is inactive from
reading alone.

## The cfg completeness check

For each region of `CONFIGS.md`, confirm one of two
cases in `src/`: a matching conditional exists, or the region is resolved
to one branch with the resolution recorded in `CONFIGS.md`. A region
that is reachable under some legal build configuration must not be
dropped. When you find a dropped or mistranslated region, fix
`src/` and rebuild. The Cargo features of the build options are in
`inputs/prompts/cargo_features.md`.

## Reply

Reply with only these items:

- your part, and the file that you wrote or the files that you changed,
- for `ENTRY_POINTS.md`: the number of entry points, each missing entry and its case, each
  difference between the two executables, and whether aspect files are needed,
- for an aspect file: the number of items,
- for `TRANSLATION_GAPS.md`: the number of gaps and their total C lines, and each module that
  you checked with its ratio of Rust lines to C lines,
- for `CONFIGS.md`: the numbers of macros and of regions,
- for the cfg completeness check: each region that you corrected, and the result of the build,
- the entries or regions that you could not settle, each with the reason ("none" when all are
  settled).
