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

The surface files `ENTRY_POINTS.md` and `CONFIGS.md` map what the verification of a C-to-Rust
translation covers. `ENTRY_POINTS.md` lists the entry points: it is the test plan. `CONFIGS.md`
maps the conditional compilation. The C code is in `inputs/c_src`. The Rust translation is in
`src/`.

Your task message gives:

- your part: one of the two files, or the cfg completeness check,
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
results. List each difference with its input and the two results.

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
- for `ENTRY_POINTS.md`: the number of entry points, each missing entry and its case, and each
  difference between the two executables,
- for `CONFIGS.md`: the numbers of macros and of regions,
- for the cfg completeness check: each region that you corrected, and the result of the build,
- the entries or regions that you could not settle, each with the reason ("none" when all are
  settled).
