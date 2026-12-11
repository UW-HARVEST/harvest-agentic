# Completion gate of the translation

The translation is complete only when all of these are true:
1. `cargo build --release` is green for the default features and for every
   configuration (see `inputs/prompts/cargo_features.md`).
2. The exported symbols match the C build. Compare the `nm -D` output of each
   C shared library with the Rust library, and of each C executable that
   exports symbols of the C code with `driver`. Compare the symbol names: the
   symbol versions (`@@NODE`) of the C build are not part of the requirement.
3. There are no stubs (see "No stubs" in
   `inputs/prompts/translate/translation_rules.md`).
4. The smoke tests pass: one simple input for each main feature of the
   program, at most ten (the most central ones). Each test runs the C build
   and the Rust build as a user runs the program, with its run-time files and
   environment variables. For an executable, compare stdout, stderr, the exit
   status and the written files. For a library, compare the results of calls
   from a small C program. A test passes only when the results are the same
   and the C side reports no error. A test whose C side produces no output
   proves nothing: when the program runs tests or scripts, run it in the way
   that makes it report each result. When the project has both, test both.
5. Every subtask line of `PLAN.md` is `[x]`, also each line for an unfinished
   item or a reduced translation (see "No reduced translations" in
   `inputs/prompts/translate/translation_rules.md`). No such item is left as a
   note or a limitation.
