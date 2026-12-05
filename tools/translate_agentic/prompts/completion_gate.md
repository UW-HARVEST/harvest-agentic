# Completion gate of the translation

The translation is complete only when all of these are true:
1. `cargo build --release` is green for the default features and for every
   configuration (see `inputs/prompts/cargo_features.md`).
2. The exported symbols match the C build. Compare the `nm -D` output of each
   C shared library with the Rust library, and of each C executable that
   exports symbols of the C code with `driver`.
3. There are no stubs (see "No stubs" in
   `inputs/prompts/translate/translation_rules.md`).
4. The smoke test passes: one quick check on one simple input. For an
   executable, run the Rust `driver` and its C executable once, and compare
   the output and the exit status. For a library, call one basic public
   function once in the Rust library and once in the C library (for example,
   from a small C program in `scratch/`), and compare the results. When the
   project has both, check the executable.
