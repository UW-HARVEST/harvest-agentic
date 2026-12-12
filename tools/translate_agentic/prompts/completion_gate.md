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
   program, at most ten (the most central ones). Together, the tests run the
   C build and the Rust build in each way that users run the program: the
   forms of its command line and of its input, with its run-time files and
   environment variables. For an executable, compare stdout, stderr, the exit
   status and the written files. For a library, compare the results of calls
   from a small C program. When the project has both, test both. A test
   passes only when the results are the same, and the C side produces output
   and reports no error.
5. Every subtask line of `PLAN.md` is `[x]`, also each line for an unfinished
   item or a reduced translation (see "No reduced translations" in
   `inputs/prompts/translate/translation_rules.md`). No such item is left as a
   note or a limitation.
