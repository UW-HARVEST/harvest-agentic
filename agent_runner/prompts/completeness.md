# Missing code in a translation

A translation can build and pass tests while code of the C source is missing from it. What
counts as missing: "No stubs" and "No reduced translations" of
`inputs/prompts/translate/translation_rules.md`. Find it in this way:

1. Count the code lines of both sides with `cloc`: all of the C source against `src/`, then each
   module or directory, then each large C file against its Rust files (`cloc --by-file` gives
   the lines of each file). Count only the C code that the build compiles in one of its
   configurations: code for another platform, or for an option that stays off, does not count.
2. Rust code with 80% or more of the C lines is normal. Below 80%, look at the pair. At 60% or
   below, missing code is likely: read both sides, and list the C functions and branches that
   have no Rust code. A translation can be shorter for a good reason, for example a family of
   macros or of generated variants that became one generic function. Then record the reason.
3. For a pair that is too short, take the string literals of the C file (messages, format
   strings), and search for each one in the Rust code. A string that the Rust code does not have
   marks a path that is not translated.
4. Read the plan and the reports of the translation (`PLAN.md`, `scout/`) for each statement
   that something is unfinished, simplified, approximate, deferred or a limitation.
