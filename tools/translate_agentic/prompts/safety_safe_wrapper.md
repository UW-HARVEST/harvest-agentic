# Safe API wrappers in your subtask

This run translates to a safe boundary design. Your task names the design file
(`scout/safe_wrapper/DESIGN_<unit>.md`) and its sections for your subtask. Read these sections
first. `inputs/prompts/translate/safe_wrapper_designer.md` defines the terms of the design
(containers, views, trusted methods, S1 to S11). Read only the part that you need. The files of
`src/` hold the skeleton of the design: its signatures, with `todo!()` bodies.

The crate has these layers, as modules:

- `api`: the API wrappers, which are the C exports. Each one checks the arguments in the C order,
  converts them, calls one internal function, and writes back the results. Only `api` calls into
  `api`: the other layers never call an export.
- `wrap`: the wrapper layer. It holds the wrapper types and their methods, the conversion functions
  and the helpers.
- `internal`: the internal code, which is the translated algorithms. Its root file starts with
  `#![forbid(unsafe_code)]`.
- `cli`, when the C build makes an executable: the CLI code, which is the files that only an
  executable target has and that define no exported symbol. Its root file starts with
  `#![forbid(unsafe_code)]`.

Rules:

1. C is the only truth. Do what C does, also for input that you think is undefined behavior in C.
   Where C dereferences a NULL pointer, panic. Where C returns an error, return the same error.
2. In the internal code, keep the data that the design wraps in its wrapped form, and keep the C
   structure and control flow. Change only how the code accesses the data. Each direct operation
   of C on wrapped data (field read or write, pointer arithmetic, cast, memcpy, memset) becomes a
   call of a wrapper method.
3. Write `unsafe` only in `api` and `wrap`. Give each `unsafe` block a `// SAFETY:` comment with
   its basis: the C interface contract, or an invariant of the wrapper layer.
4. Implement the methods of `wrap` and the functions of `api` of your task as the design file and
   their doc comments describe. `src/wrap/rt/` holds the framework items. Use them, and never
   change them. For an exported function without a section in the design file, the skeleton is
   the design: its API wrapper and its internal function signature. The C code gives the order of
   the checks and the write semantics on failure (S8, S4).
5. Keep the signatures of the skeleton, also of the functions that other subtasks call, and the
   containers and views of the design.
   - A missing method: add it. In a `wrap` file of another subtask, write it with the public
     methods of the type only, not with its fields.
   - A signature of your subtask that cannot do what C does (for example a shared reference where
     C writes, a missing parameter): change it in place to the nearest form that works.
   - A container or a view that cannot do what C does: do not replace it. Finish the rest.

   Do not work around a signature, a container or a view: no `Cell` or `RefCell`, no copy of the
   data, no method that goes around a check.
6. In your report, list your design changes with their C lines: new functions and methods,
   changed signatures (old and new), containers and views that cannot do what C does, new `unsafe`
   code, and new heap allocations.
7. The design fixes only the interfaces: the exports, the wrapper types and their methods, and the
   functions that other files call. The functions and the types that only your files use are
   yours: write them in safe Rust, in the form that fits.

## CLI code

- CLI code calls `internal` and `wrap`. It never calls an export, and it never calls through an
  `extern` declaration.
- The skeleton has no CLI code: you shape it. For an item of another CLI subtask, read its merged
  Rust definition.
- The translation of the C `main` is a plain Rust function of `cli`, which `src/main.rs` calls.
- Its own data uses Rust types (`Vec`, `String`, `PathBuf`, struct values), not raw pointers and C
  strings. State that all of the CLI code shares (options, the display level) is a value that
  `main` owns and passes by reference, or atomics. Do not use `static mut`.
- Use `std` for files, directories, file metadata, time, the environment and the exit status.
- Your task names the `wrap` files of the CLI code. Write there what is not there yet:
  - one trusted method for each operation that `std` does not have (for example signals, process
    priority, terminal state, locale, a function that libc calls back),
  - one trusted function for messages. The text of a `printf` format comes from glibc: the
    function takes the format and a slice of typed arguments, checks each conversion against the
    type of its argument, and gets the text from glibc. Write each message with it. Do not call
    `printf` or `fprintf`.
