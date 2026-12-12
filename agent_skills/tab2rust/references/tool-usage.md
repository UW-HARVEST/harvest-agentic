# tab2rust tool usage

`<SKILL_DIR>/scripts/tab2rust.py` is the command. `<SKILL_DIR>` is the directory
that contains SKILL.md. Write its absolute path in each command. The command works
from any working directory. It needs Python 3, `gcc`, `cmake`, `gdb`, and `readelf`.
It uses `rustc` to check its output.

## How it works (short)

1. `build` compiles the C code with debug information (`-g -O0`).
2. `gdb` reads the debug information of the binaries. It gets the type,
   the size, and the bytes of each array. The program does not run.
3. The tool converts these bytes to Rust literals.

The values are the values of the compiled program. The C text is only used
to check that the array is regular and to find line numbers.

## Commands

| Command | Use |
|---|---|
| `build SRC_DIR [--out DIR] [-DNAME=VALUE ...]` | Debug build of a CMake project, and static copies of the stack arrays. Prints the binaries. |
| `stack SRC_DIR --build DIR --binary BIN [--binary BIN ...]` | Static copies of the stack arrays for a debug build that `build` did not make. |
| `detect SRC_DIR --binary BIN [--binary BIN ...]` | Report of arrays and repetitive regions. Changes nothing. |
| `translate --src SRC_DIR --binary BIN ... --symbol KEY ... --out FILE.rs` | Writes Rust for the arrays. |
| `dump --binary BIN ... --symbol KEY [--flat] [--src SRC_DIR]` | Prints the compiled values. Use it to check your own translations. |
| `probe --build DIR --tu FILE.c [NAME ...] [--span FILE[:FIRST-LAST]] [--match REGEX] [--used-outside] [--rust FILE.rs]` | Gives the compiled values of macros and enum constants, as JSON or as Rust constants. |

### build

```
python3 <SKILL_DIR>/scripts/tab2rust.py build path/to/test_case --out work/c-build
```

- The directory must contain `CMakeLists.txt`.
- Without `--out`, the build directory is `tab2rust-build-<name>-<hash>` in the
  current working directory.
- The command prints the build directory and the binaries that have debug
  information (at most 30). Give each binary that your translation covers
  to `--binary` of `detect`, `translate`, and `dump`.
- If the project does not use CMake, see "A project without CMake" below.
- Use `-DNAME=VALUE` to set a CMake option, for example
  `-DSQLITE_TEST=OFF`. Repeat it for more options.
- After the build, the command makes a static copy of each array on the
  stack. It copies the `.c` file, puts `static` in front of the
  declaration, and compiles the copy with the flags of the build. The copies
  are in `<build dir>/tab2rust-stack/`. `detect`, `translate`, and `dump`
  find them from the binary path. The command prints how many arrays have a
  copy. An array in a header file gets no copy. If the copy of a file does
  not compile or link, only the arrays of that file lose their copies. The
  reason is in the report.

### A project without CMake

`build` is only for CMake projects. For another build system, do these steps.

1. Build the project yourself with the compiler flags `-g -O0`, for example
   `./configure CFLAGS="-g -O0" && make`. The result must be a linked
   program or shared library, not object files.
2. Give that file to `--binary` of `detect`, `translate`, and `dump`. Give
   the source directory of that build as the source directory. If the build
   writes its files into the source tree, that tree is the source directory.
   A copy of the sources in another directory does not work: the binary
   records the paths of its source files.
3. `probe` and `stack` need the compile database of that build: the file
   `compile_commands.json`, with the compiler command of each C file. Make
   it with a tool for your build system, for example `bear -- make`. You can
   also write it by hand. It is a JSON list with one object
   `{"directory": DIR, "file": FILE.c, "arguments": ["gcc", "-I...", "-D...", "-c", FILE.c]}`
   for each C file. Give the directory of this file, or the file, to `--build`.
4. Without static copies, all stack arrays are TAINTED. To make the copies, run:

   ```
   python3 <SKILL_DIR>/scripts/tab2rust.py stack path/to/source --build DIR --binary DIR/program
   ```

   DIR must have `compile_commands.json`. The copies go to
   `DIR/tab2rust-stack/`. `detect` and `translate` look for them in the
   directories above the binary, so each binary must be in DIR or below.
   If the binary is in another directory, copy it into DIR and give the
   copy to `--binary` of all commands.

### detect

```
python3 <SKILL_DIR>/scripts/tab2rust.py detect path/to/test_case --binary work/c-build/libfoo.so --binary work/c-build/foo
```

Options:

- `--binary BIN` (required, repeat for more binaries): the libraries and
  programs from `build`, or from your own debug build. Give each binary that
  your translation covers. A file that only another program of the build
  compiles is DEAD (`file not in the binary`) until you give that program
  too. An array is DEAD only if no binary has it. The
  first binary is the main one. A row of an array that the first binary
  does not have shows `only in BINARIES`.

- `--min N`: minimum text items for an array. Default 30. The items of an
  included body file count too. An array that is `not in text` uses its
  binary values.
- `--rep-threshold R`: minimum redundancy for a repetitive region. Default 0.70.
- `--rep-min-lines N`: minimum lines for a repetitive region. Default 15.
- `--rep-show N`: number of repetitive regions to print. Default 25. `0`
  prints none.
- `--exclude REGEX`: do not show arrays and regions in files whose relative
  path matches. For an array, the `.c` files that compile it (the `in`
  column) also count.
- `--only REGEX`: show only arrays and regions in files whose relative path
  matches. For an array, the `.c` files that compile it also count. Thus
  `--only 'src/foo\.c$'` also shows the tables of the headers and included
  files that `foo.c` compiles.
- `--show N`: rows to print for each class. Default 200. The largest
  arrays come first. `--json` has all rows.
- `--json FILE`: also write the full report as JSON.

The binaries must come from the same source directory. If no source file
of the binaries is under the source directory, the command stops with an
error. Then give the source directory of the build, or build again.

### translate

```
python3 <SKILL_DIR>/scripts/tab2rust.py translate --src path/to/test_case \
    --binary work/c-build/libfoo.so --symbol gear_table --symbol foo.c:lookup:table \
    --out src/tables.rs
```

- `--src DIR` (required): the C source directory. Use the same directory as
  for `detect`. `translate` uses the same rules as `detect`, so it gives the
  same class.
- `--binary BIN` (required, repeat): the same binaries as for `detect`.
- `--symbol KEY` (required, repeat for more arrays): copy KEY from the
  report.
- `--out FILE.rs` (required): the output file. The tool overwrites it.
- `--with-targets` (optional): also translate the arrays that the pointers
  of these arrays point to, and the arrays that those point to.
- `@FILE`: the lines of FILE are arguments, one on each line. Use it for a
  long list of `--symbol KEY` pairs.
- `--name KEY=RUST_NAME` (optional, repeat): the Rust name of one array.
- `--spec FILE.json` (optional): more choices. See "Spec file" below.
- `--no-check` (optional): do not compile the output with `rustc`.

Put all arrays that point to each other in one command, or add
`--with-targets`. Then the pointers between them become Rust references
automatically. The tool finds the target of a pointer from its address, so
two arrays with the same C name are never confused.

Each command reads the source directory and the binaries again. Group the
keys by C file or by output module, and run one command for each output
file. If an array of one file points to an array of another output file,
map the target in the spec `pointers`.

### dump and probe

These commands are for your own translators. See
`references/repetitive-structures.md`.

```
python3 <SKILL_DIR>/scripts/tab2rust.py dump --binary BIN --symbol KEY --flat
python3 <SKILL_DIR>/scripts/tab2rust.py probe --build BUILD_DIR --tu src/foo.c --span src/foo.h:100-300 --rust src/consts.rs
python3 <SKILL_DIR>/scripts/tab2rust.py probe --build BUILD_DIR --tu src/foo.c NAME1 NAME2
```

- `dump --flat` prints one value per line, in memory order. A pointer
  prints as `ptr:KEY+OFFSET` (the key of its target and a byte offset).
- Give `--src` to `dump`, as for `translate`: the source then gives the
  length of the strings and the target of a pointer at the end of an array
  (see the defaults below). Without `--src`, each string ends at its first
  NUL, and the command tells you so.
- `probe` compiles the names in the context of the file given to `--tu`.
  `--tu` must be a `.c` file of the build that includes the names, not a
  header.
- `--build` is the build directory from `build`. It can also be another
  directory with a `compile_commands.json`, or that file (see "A project
  without CMake").
- `--used-outside` keeps only the `--span` names that other code uses: a
  file of the spans uses the name outside all spans of the command, or the
  `--tu` file uses it. Use it for the macros that `#define` lines inside
  array initializers make (the note `defines`). Give one
  `--span FILE:FIRST-LAST` for each PURE array of the file, with the lines
  of its report row. The Rust tables from `translate` do not need the other
  macros. probe tells how many names it kept.
- `--span FILE:FIRST-LAST` takes the `#define` names and enum names from
  those lines. Do not add `--match` to get only the values: probe skips the
  names that are not values and tells why. `--span FILE` takes the names
  from the whole file. Then `--match REGEX` is necessary, for example
  `--match '^(CHAR|STR)_'`. `--match` also filters the names that you give
  as arguments. probe tells how many names `--match` did not select.
- A relative path in `--tu` and `--span` starts at the current directory.
- `--span` does not find the items of an X-macro list. Give these names as
  arguments.
- `probe` prints JSON. `--out FILE` writes the JSON to a file.
- `probe --rust FILE.rs` writes one `pub const` for each value, and does not
  print the JSON. It prints the count of each type, the first constant, and
  the last constant. Then `rustc` checks the file.
- `--int-type TYPE`: the Rust type of all integers. The default `c` gives
  the size and sign of the C type: `'A'` is `int` (`i32`),
  `((unsigned char)0x85)` is `u8`, `4000000000u` is `u32`. If a value does
  not fit TYPE, the command stops.
- `--str-type cstr|bytes|bytes_nul|str`: the Rust type of strings, as in the
  spec key `strings`. The default is `cstr`. `str` (`&str`) needs UTF-8
  strings. Otherwise the command stops with a message.
- `probe` skips some names and prints them on stderr, in three groups:

| Message | Cause |
|---|---|
| `skipped, not defined in this configuration` | The build does not define the name. Its `#define` is in an `#if` branch that is not compiled, or the `--tu` file does not include it. Do not copy it by hand from another `#if` branch. |
| `skipped, function-like macro` | The name needs arguments. |
| `skipped, not a constant expression` | The value is not a compile-time constant (for example a function name or a statement). |
| `skipped, an address, not a constant value` | The name is a char array or a pointer to one. Translate the array itself. |

## The detect report

The report has these parts.

1. A header with the source directory, the binary, and a count for each class.
2. `== PURE ==`. Arrays that the tool can translate. One line for each array:

   ```
   key | file:lines | items text/binary | C type | storage [| in FILES] [| notes: NOTES]
   ZSTD_ldm_gearTab | src/compress/zstd_ldm_geartab.h:17-104 | 256/256 | const U64 [256] | file | in src/compress/zstd_ldm.c
   _pcre2_OP_lengths_8 | src/pcre2_tables.c:67-67 | 1/173 | const uint8_t [173] | global | notes: macro items (OP_LENGTHS)
   ```

   - `key` is the value for `--symbol`. A key has one of these forms:
     `NAME`, `FILE:NAME` (when two files use the name),
     `FILE:FUNCTION:NAME` (an array inside a function), or
     `FILE:LINE:NAME` (when one function or file has the name two times).
     FILE gets its directories when two files have the same name. A header
     table can have other values in each compilation unit. Then the key
     ends with `@UNIT`, for example `tables.h:tab@a.c`.
   - `items text/binary`: items in the source text and scalar values in the
     binary. A struct row with 4 fields counts as 4 values. `-` means that
     the text scan did not find the initializer.
   - `storage`: `global` (file scope, other files can use it), `file` (file
     scope, `static`), or `function NAME` (inside a function). An array on
     the stack also shows `function NAME`. It has the note `stack copy` or
     the reason `stack`.
   - `in FILES`: the `.c` files that compile the array. The report shows it
     when the array is in a header or in another included file. A header
     table in several `.c` files is one array in the C build. Translate it
     one time. `in ?` means that the tool cannot find the `.c` file.
   - `only in BINARIES`: the first `--binary` does not have the array.
     These binaries have it.
   - `notes`: see the note table in SKILL.md. Each note has a short tag and
     sometimes a detail in parentheses.
3. `== TAINTED ==`. Arrays that the tool cannot translate. The lines have
   the same columns, and `why: REASONS` before the notes. The tool lists all
   reasons:

   | Reason | Cause |
   |---|---|
   | `stack (WHY)` | The array is on the stack (inside a function, not `static`), and it has no static copy. WHY is the cause: a compiler message such as `line 213: initializer element is not constant` (the initializer uses a variable), `not in a compiled .c file` (a header), `pointers into other files`, or `no static copies for this binary` (make them with `build` or `stack`). |
   | `type (WHAT)` | The C type has a union, a function pointer, a void pointer, a bit-field, or `long double`. |
   | `count (...)` | The text and the binary have different counts, and no note explains it. Read the source. |
   | `key (...)` | No key selects only this array. |

4. `== DEAD ==`. Arrays that no binary has. One short line each:

   ```
   name | file:lines | text items | reason [| notes: NOTES]
   DeBruijnClz | src/legacy/zstd_v02.c:297-297 | 32 | dead branch: #else (line 296) of #if defined(_MSC_VER) (line 291)
   ```

   | Reason | Cause |
   |---|---|
   | `whole file under DIRECTIVE (line N)` | No compilation unit of the binary has the file, and these `#if` branches have all code of the file. An include guard is not named. If there are two or more, one of them is false in this build. |
   | `file not in the binary (not compiled, or compiles to nothing)` | No compilation unit of the binary has the file, and no `#if` branch has all its code. |
   | `dead branch: DIRECTIVE (line N)` | The array is in this `#if` branch, and the binary has no code from this branch. It is the outermost such branch. |
   | `function not emitted: NAME` | The binary does not have the function (for example an unused `static inline` function). |
   | `cause not found` | The tool found no cause. |

   If one file has more than 10 DEAD arrays with the same reason, the
   report has one row for them all: the count, the first three names, the
   lines from the first array to the last one, and the largest item count.
   `--json` has each array.

5. `== REPETITIVE ==`. Regions of repeated code. One line for each region,
   then two sample lines (the first line and a middle line). The region line
   also shows the most common first token of a line, the number of lines
   that start with it, and their share, for example `#define: 180 lines (95%)`
   or `ITEM: 25 lines (74%)`. The number of lines is the count of items of the
   main pattern. Use it, and do not count the items in a sample.

An array or struct is in the report if its source text has 30 or more
items. This is also true for a stack array. The binary values do not
count. Thus a short initializer that zero fill or macros make large is not
in the report. An array that is `not in text` has no text items. It is in
the report if it has 30 or more binary values. A scalar variable is not in
the report. `translate` accepts all variables, also variables that are not
in the report.

### Redundancy

Redundancy is the share of repeated token patterns in a region. The tool
replaces each name with one symbol and each number with one symbol. Then it
counts how many 8-token sequences occur more than one time.

The detector shows more regions than necessary on purpose. You decide which
regions are worth a script.

| Redundancy | Meaning |
|---|---|
| below 0.70 | Normal code. Not reported. |
| 0.70 to 0.85 | Maybe repetitive. Look at the sample lines. |
| 0.85 and more | Strongly repetitive. A script can usually translate it. |

Function declaration lists and blocks of similar `if` statements can also
have a high redundancy. They are usually not worth a script.

## Defaults of translate

With no options, the tool makes all choices. The output compiles on its own.

| Item | Default |
|---|---|
| Rust name | The C name in UPPER_SNAKE_CASE. An array inside a function gets the function name as a prefix: `js_strtol` + `table` gives `JS_STRTOL_TABLE`. If two arrays of one command get the same name, each one gets the name of its C file as a prefix (`hash_sha256_cp.c` + `Krnd` gives `HASH_SHA256_CP_KRND`), or the name of the first `.c` file that compiles it (the copies of a header table with a key that ends with `@UNIT`: `tab@a.c` gives `A_TAB`), or its line as a suffix (`_L31`), or the file name and the line, or a number. |
| Item kind | `pub static` |
| Integer types | By size and sign: `u8`, `i16`, `u32`, `i64`, and so on. |
| `char` | `core::ffi::c_char`. A `char` array becomes `[u8; N]` with a byte string `*b"..."`. |
| `bool`, `float`, `double` | `bool`, `f32`, `f64`. The literal gives the exact same bits. It has the shortest digits. It has the plain form (`3600.0`) if that form is not more than 3 characters longer than the exponent form, else the exponent form (`4.6427e14`, `1.0e-300`). |
| enum | Its integer type. The value is the number. |
| struct | The tool writes a `#[repr(C)]` struct in the output file. It has the C name. The field names are the C field names in snake_case (`nextState` gives `next_state`). A field name that is a Rust keyword gets the prefix `r#`, for example `r#type`. An anonymous struct gets the name `<array>_row`, for example `a_xform_type_row` for `aXformType`. A struct can be only the type of a pointer target: no table of the command has this struct itself. Such a struct gets an opaque definition without the C fields, so that the file compiles. The summary shows it as `STRUCT NAME (opaque ...)`. To use your own struct, give `structs.NAME.rust`. |
| `char *` | `&'static core::ffi::CStr`, written as `c"..."`, for string literals. The binary does not show where a string ends after a NUL. If a string literal of the initializer (or of a macro that it uses) has a NUL inside, the tool takes the length of the literal of the initializer that fits, so the NUL is kept. A `&CStr` cannot hold such a string: the tool refuses the array. Then use `"strings": "bytes_nul"`. A pointer into a named array (also a `char` array) is a slice, as for other pointers. If one item is NULL, the type is `Option<...>`. |
| pointer into another array | A slice from the target element to the end of that array: `OTHER.as_slice()` for element 0, `OTHER.as_slice().split_at(i).1` for element `i`. An array of arrays is one flat array (`OTHER.as_flattened()`). An array in a struct gets its field path (`OTHER.arr.as_slice()`). Thus Rust can read the elements after it, as C can. A pointer to the end of an array is an empty slice. If the end of an array is also the start of the next variable or string, the text of the initializer item decides, with its macros: the end if it adds to the array (`A + N` or `&A[N]`), the next one if it names it. If the tool cannot match the items to the values one to one (`#if` lines, zero fill), all items decide. The pointer is to the next variable `B` if an item is the name `B` alone, and each item that names `A` is the name `A` alone. A `sizeof(A)` does not count. Else the tool refuses the table. A pointer to a single object (not into an array) is `&OTHER`, or `core::slice::from_ref(&OTHER)` if other items of the same field are slices. If one item is NULL, the type is `Option<...>`. Slice and string fields do not have the C layout. |
| Number format | Hexadecimal if the C source uses mostly hexadecimal. Else decimal. |
| Check | `rustc` compiles the output when the output has no `crate::` paths. It runs in the directory of the output file, so the toolchain of your crate (`rust-toolchain.toml`) applies. |

## Spec file

Use a spec file only for choices that the defaults do not give. All keys are
optional. Write the C name exactly as the report shows it (typedef names
are accepted). A `structs` key can also be the default Rust name of the
struct, or `KEY[]` (the element struct of the array KEY). Use these two
forms for an anonymous struct, because it has no C name.

```json
{
  "defaults": {"kind": "static", "vis": "pub(crate)", "radix": "auto"},
  "symbols": {
    "ZSTD_ldm_gearTab": {"name": "GEAR_TAB", "radix": "hex", "per_line": 4},
    "png_sRGB_table": {"export_name": "png_sRGB_table"}
  },
  "types": {"char": "u8"},
  "structs": {
    "ZSTD_seqSymbol": {"rust": "crate::decompress::SeqSymbol", "fields": {"baseValue": "base"}}
  },
  "enums": {"ZSTD_strategy": {"rust": "crate::Strategy", "variants": {"ZSTD_fast": "Fast"}}},
  "pointers": {"other_table": "crate::tables::OTHER_TABLE"},
  "strings": "cstr",
  "char_arrays": "bytes",
  "array_pointers": "slice"
}
```

| Key | Values | Effect |
|---|---|---|
| `defaults` | object | Options for all arrays (`kind`, `vis`, `radix`, `per_line`). |
| `symbols.KEY.name` | Rust identifier | Rust name of the array. Same as `--name`. |
| `symbols.KEY.kind` | `static`, `const` | Item kind. Use `static` for large tables. |
| `symbols.KEY.vis` | `pub`, `pub(crate)`, `""` | Visibility. |
| `symbols.KEY.radix` | `auto`, `hex`, `dec` | Number format. |
| `symbols.KEY.per_line` | integer | Numbers on one line. 0 means automatic. |
| `symbols.KEY.export_name` | C symbol name | Adds `#[unsafe(export_name = "...")]`. Use it when C code or a test links to the table by name. C needs the C layout, so the tool refuses a table whose pointer or string items are Rust slices or string references (a single `&OTHER` is a thin pointer and stays). |
| `types.CTYPE` | Rust scalar type | Replaces the default type of a C scalar type. The value keeps its bits. |
| `structs.CTYPE.rust` | Rust path | Use your own struct. The tool does not write a struct definition. CTYPE is a C type name, the default Rust name, or `KEY[]`. |
| `structs.CTYPE.fields` | object | C field name to Rust field name, for the fields that do not use the default (the C name in snake_case). |
| `structs.CTYPE.ctor` | function name | Writes `ctor(a, b, c)` instead of a struct literal. The function must be a `const fn`. |
| `structs.CTYPE.define` | `true`, `false` | Write the struct definition or not. Default: `false` if `rust` is set, else `true`. |
| `enums.CTYPE.rust` | Rust path | Writes `Path::VARIANT` instead of a number. |
| `enums.CTYPE.variants` | object | C enumerator name to Rust variant name. Default: the C name. |
| `pointers.KEY` | Rust path | Rust path of an array that is not in this command. KEY is its key or its C name. |
| `strings` | `cstr`, `bytes`, `bytes_nul`, `str` | Type of `char *` items: `&CStr` (default), `&[u8]` without or with the final NUL, or `&str`. With `str`, a string that is not UTF-8 stops the translation of its table with a message. |
| `char_arrays` | `bytes`, `numbers` | `char` arrays as a byte string, or as numbers. With `bytes`, a `char *` that points into a `char` array is a `u8` slice. |
| `array_pointers` | `slice`, `element` | A pointer into another array: a slice to the end of that array (default), or a reference to the one element (`&OTHER[i]`, type `&T`). A reference is one word, as in C, so `export_name` accepts the table. Rust code cannot read the elements after it through this reference. A pointer to the end of an array cannot be such a reference: the tool refuses the table. |

### Example: rename a struct and its fields

This spec writes the struct `SeqSymbol` into the output file. Without
`"define": true`, the tool expects `SeqSymbol` in your crate. The fields get
the default names (`next_state`, `nb_additional_bits`, `nb_bits`), except
`baseValue`, which becomes `base`.

```json
{
  "structs": {
    "ZSTD_seqSymbol": {"rust": "SeqSymbol", "define": true, "fields": {"baseValue": "base"}}
  },
  "symbols": {"OF_defaultDTable": {"name": "OF_DEFAULT_DTABLE"}}
}
```

```
python3 <SKILL_DIR>/scripts/tab2rust.py translate --src path/to/test_case --binary work/c-build/libzstd.so \
    --symbol OF_defaultDTable --spec spec.json --out src/seq_tables.rs
```

A field name that is a Rust keyword also gets the prefix `r#` in `fields`:
`{"type": "type"}` gives `r#type`.

### Example: rename an anonymous struct

sqlite `date.c` has this table:

```c
static const struct {
  u8 nName; char zName[7]; float rLimit; float rXform;
} aXformType[] = { { 6, "second", 4.6427e+14, 1.0 }, ... };
```

The struct has no C name. Its default Rust name is `a_xform_type_row`. Use
the key `aXformType[]` (or `a_xform_type_row`):

```json
{
  "structs": {
    "aXformType[]": {"rust": "XformType", "define": true}
  }
}
```

The output has `pub struct XformType` and items such as
`XformType { n_name: 6, z_name: *b"second\x00", r_limit: 4.6427e14, r_xform: 1.0 }`.
If a `structs` key matches no struct, `translate` prints a `NOTE`.

If your struct has different field types (for example an enum instead of an
integer), the `rustc` check of your crate shows the error. Then change your
struct or add a `types` entry.

## Output of translate

The command prints one entry for each array and does not print the Rust code:

```
wrote src/tables.rs (26912 bytes): 2 translated, 1 refused
  OK      ZSTD_ldm_gearTab -> ZSTD_LDM_GEAR_TAB: [u64; 256] (256 values, C const U64 [256])
          = [0xf5b8f72c5f77775c, 0x84935f266b7ac412, 0xb647ada9ca730ccc, ..., 0x2b4da14f2613d8f4]
  OK      pso_list -> PSO_LIST: [pso; 23] (92 values, C const pso [23])
          = [pso { name: c"UTF8)", length: 5, r#type: 0, value: 524288 }, pso { name: c"UTF)", length: 4, r#type: 0, value: 524288 }, pso { name: c"UCP)", length: 4, r#type: 0, value: 131072 }, ..., pso { name: c"BSR_UNICODE)", length: 12, r#type: 4, value: 1 }]
          notes: macro items (STRING_UTFn_RIGHTPAR)
  STRUCT  ZSTD_seqSymbol (defined in the output file)
  STRUCT  FILE (opaque in the output file: the tables only have pointers to it. ...)
  REFUSED blockCompressor: TAINTED: type (function pointer)
  NOTE    3 pointer targets are not in this command and not in spec "pointers". ...
  CHECK   rustc: the file compiles on its own
```

- The command prints at most 20 lines of each kind. If it cuts the output,
  it writes all lines to the details file and prints `details: FILE`.
- `OK`: the array is in the file. The line gives the Rust name and the Rust
  type. The next line gives the first values and the last value, as they
  are in the file. A struct element is complete. In an array of arrays or
  structs, the line shows the first and the last element. Arrays inside an
  element show their first three items and their last item. You do not
  need to open the file. A `notes` line gives
  the notes of the array. The output file has them as `// NOTE:` comments.
- `REFUSED`: the array is not in the file. The line gives the reason.
- `NOTE`: something that you must check. Pointer targets that are not in
  the command make one NOTE with their count. The details file lists them
  all (`MISSING KEY -> RUST_PATH`).
- The exit code is 1 if one array is refused or the `rustc` check fails.

## When the tool refuses

| Message | What to do |
|---|---|
| `TAINTED: stack (...)` | Translate the array by hand. The reason tells why the static copy failed. If the initializer uses a variable, the Rust code must compute it at run time too. |
| `TAINTED: type (union)` (or `bit-field`, `function pointer`, `void pointer`, `long double`) | Translate the array by hand. |
| `TAINTED: count (text N, binary M: no known cause)` | Read the source of the array. Translate it by hand. Use `dump --flat` to get the values. |
| `matched 0 variables (not in this binary: DEAD, or a wrong key)` | The key is wrong, or the array is not in this binary. Copy the key from the report. |
| `matched N variables. Choices: ...` | Two arrays have the same name. Use one of the printed keys. |
| `pointer ... does not point at a whole element` | Translate the array by hand. |
| `a char pointer field has string literals and pointers into arrays` | One Rust type cannot hold both. Translate the array by hand. |
| `a number holds an address` | The C code casts a pointer to a number. Translate the array by hand. |
| `the string ... has a NUL inside, so it cannot be a &CStr` | Use the spec `"strings": "bytes_nul"` (or `"bytes"`). |
| `the length of a string is not known` | The literals of the initializer have a NUL inside, and none or two of them fit the bytes. Translate the array by hand. |
| `a pointer is to the end of A or the start of B` | A ends where B starts, and the text of the initializer does not decide. The same for the end of a field array that is the start of the next field. Translate the array by hand. |
| `a pointer is to the end of A: it cannot be a reference to an element` | The spec has `"array_pointers": "element"`, and the table has a pointer to the end of an array. Translate the array by hand, or use slices. |
| `export_name needs the C layout` | The table has slices or string references. For pointers into arrays, add `"array_pointers": "element"` to the spec. Else translate it by hand. |
| `the values cannot be read (...)` or `tool error (...)` | The tool failed on this array only. Translate it by hand, and report the message. |
| `rustc FAILED` | Usually a `types` or `structs` choice that does not fit. Remove it or fix it. |
