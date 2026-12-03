# Verification method: libloading

Name this file in the prompt of each tester, fixer and reviewer. A tester uses this file to write
its tests and to run the tests of its file (`cargo test --test <name>`). A fixer and the reviewer
also use it to build both sides and to run all tests. The
section "The procedure of the main agent" holds the procedure and the duties of the main agent. A
sub-agent does only the part of that procedure that its task message gives. It does not edit
`HYPOTHESES.md`. The steps that this file names (Step 2) are the steps of the main agent in
`inputs/prompts/verify/main.md`.

You compare C against Rust from **inside a Rust integration test**: build the C
code as a shared library, `dlopen` it with the `libloading` crate, and call the
C and Rust implementations side by side on the same inputs.

Build the C code as a shared library first. Look at `inputs/c_src/CMakeLists.txt` to
understand the build system, then:

```
cmake -S inputs/c_src -B scratch/c-build \
  -DCMAKE_POSITION_INDEPENDENT_CODE=ON && \
cmake --build scratch/c-build
```

Find the resulting `.so` files in `scratch/c-build`.

The tests are Rust integration tests in `tests/`. For a function, a test loads the C `.so` with
`libloading`, calls the C and the Rust version on the same fixed inputs, and asserts that the
outputs match byte-for-byte. For the executable, a test runs the C executable (from the same CMake
build) and the Rust `driver` on the same argv, stdin and input files, each in a fresh working
directory at the same path, and compares stdout, stderr, exit status and written files
byte-for-byte. Also test the generic boundaries of `inputs/prompts/verify/verify_rules.md`.

## The procedure of the main agent

Then do the actual verification:

1. Add `libloading = "0.8"` to `[dev-dependencies]` in `Cargo.toml` (so the
   integration tests can dlopen the C shared library).
2. For each tester or fixer that returns, merge its branch, and run the tests of its group with
   `cargo test`. Every time a test fails, append a hypothesis to `HYPOTHESES.md`. Update the
   matching hypothesis to `fixed` when its test passes.
3. When the tests of every group pass, run all tests.
4. Keep going until every public entry point matches.
5. Re-run the comparison from `SYMBOLS.md` after your last change. The
   diff must be empty before you finish. When you resolve a missing entry,
   follow the Step 2 rule: add the export or the wiring if the implementation
   exists, or translate the missing C source. Never add a stub.
