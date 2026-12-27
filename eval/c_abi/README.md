# C ABI of a translation

This tool checks whether existing C callers can use a finished Rust translation of a C program. It is for
the evaluation in the paper. It is not part of the translation pipeline, and nothing in the pipeline calls
it. It uses no model and no information that a person must write for a program.

## What it measures

A caller that was compiled with the original C headers relies on these facts:

| Property | Same means | Fields in `counts` |
|---|---|---|
| Names | The translation exports each symbol that the C program exports. | `exported_symbols`, `missing_symbols` |
| Signatures | The parameters and the result have the same number, size and kind (integer, floating point, pointer, structure). Integers of fewer than 4 bytes also have the same sign. A variadic function is variadic. | `signatures_compared`, `different_signatures` |
| Variable sizes | A variable has the same size. | `variables`, `different_variable_sizes` |
| Write access | A variable that is writable in C is writable in Rust. | `writable_variables`, `read_only_variables` |

`functions` is the number of exported C functions. The signatures of `signatures_not_compared` of them could
not be compared; the result lists these functions. They are not in `signatures_compared`.

## Method

1. **Build.** The tool builds the C program and a copy of the translation with debug information, without
   optimization. It compares the shared library that `gtest_suite/manifest.json` declares. If the manifest
   declares only an executable, it compares the only library of the same build that this executable links, or
   else the executable.
2. **Symbols.** The exported symbols are those of `harvest-bench exports`: the defined dynamic symbols
   without the names of the linker and of glibc. The sizes of variables, and whether they are writable, come
   from the symbol table and the sections. A section that is read-only after the start of the program (RELRO)
   counts as read-only.
3. **Signatures.** They come from the DWARF debug information of both files.

### Rules for signatures

- An integer and a pointer of 8 bytes are the same. A C `bool` is the same as each 1-byte integer, because its
  value is 0 or 1. A Rust type that contains only one field (a newtype, `Option<NonNull<T>>`, `Cell<T>`) is the
  same as this field.
- A structure that is passed by value must have the same size, use the same kind of registers, and have its
  fields at the same offsets. Rust can keep a field as raw storage (bytes, a union), and it can have other
  fields for a C union or for bit-fields.
- A C function that the debug information marks as never returning can have the Rust result type `!`.
- **Variadic functions.** The debug information of Rust describes the parameter of `f(...)` and of
  `f(ap: VaList)` in the same way, but a C caller of `f(...)` cannot call the second one. The machine code
  shows the difference: only a variadic function makes a `va_list`, with two constants that also give the
  number of fixed parameters.
- **Assembly.** Functions in assembly have no debug information (`functions_without_debug_information`). A
  variadic one that makes a `va_list` and calls one Rust function is compared through this function. The
  others are not compared.

### Limits

- Only x86-64 Linux.
- The tool does not compare: what a pointer points to, so also not the layout of structures behind pointers and
  the types of callbacks; the types inside a variable; alignment; the values of constants, enumerators and
  macros; library names and symbol versions.
- The tool shows nothing about behavior: who frees memory, whether buffers can overlap, what an error code means.

## Requirements

- Linux on x86-64, Python 3.11 or later, GCC, CMake, GNU binutils (`nm`, `objdump`), `ldd`.
- The Python package [pyelftools](https://github.com/eliben/pyelftools) 0.33:
  `python3 -m venv DIR && DIR/bin/pip install pyelftools==0.33`.
- Cargo with the toolchain of the evaluation (`RUSTUP_TOOLCHAIN=1.99.0`). Cargo uses the network only for crates
  that are not in its cache.
- `eval/coverage/cbuild.py` of this repository, which reads the targets of a CMake build.

## Usage

```bash
RUSTUP_TOOLCHAIN=1.99.0 DIR/bin/python eval/c_abi/c_abi.py --out results out_lz4_* out_zstd_*
```

The arguments are run directories. The tool finds the test program of a run by the content of its C source
(`.harvest/c_src`), so the names of the directories have no effect.

- `--tests DIR`: the directory with the test programs (default: `harvest-bench/tests` of this repository).
- `--work DIR`: the builds (default: `/var/tmp/c-abi`). A later call uses a build again if its inputs and the
  compiler did not change. The tool builds one program at a time.
- `--out DIR`: the results (default: `results/` in the work directory).
- `--jobs N`: compiler processes (default: 4).
- `--write-runs`: also write the result of each run into its run directory, as `abi.json`. Without this option the
  tool never writes into a run directory. If one of these files exists with a different result, the tool writes
  none of them, unless `--overwrite` allows it.

A difference between C and Rust is a result, not an error. The exit status is 1 only if the tool could not
measure all runs or could not write the results.

## Output

- `<run>.json`, one for each run: the `counts` above; `exceptions`, each with its property, name and difference;
  `signatures_not_compared`, each with its name and the cause; the hashes of the inputs and the versions of the
  tools.
- `summary.json`: the counts of each run, and `totals` for each configuration (the name of the run directory with
  `*` for the program).
- `summary.md`: a table with a row for each run, and all exceptions. It is also printed.

## Test

```bash
RUSTUP_TOOLCHAIN=1.99.0 DIR/bin/python eval/c_abi/tests/run_tests.py
```

The test measures a small C library and a translation with planted differences (`tests/fixture`). Each planted
difference must be reported, and the cases that are the same must not be reported. A translation by C2Rust is
another check: it keeps the C types, so the tool must report no difference.
