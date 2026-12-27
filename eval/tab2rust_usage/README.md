# C lines that Tab2Rust translated

This tool measures how much C code of a program the tab2rust skill
(`agent_skills/tab2rust/`) translated in finished translation runs. It is for the
evaluation in the paper. It is not part of the translation pipeline, and nothing in the
pipeline calls it. It uses no model and no network.

## Method

tab2rust writes a comment before each table that it generates:

```rust
// BIG5_CAN_BE_TRAIL_TABLE: C `const char [256]` at big5.c:220, 256 values.
```

1. **Scan the C program.** `tab2rust.py build` makes a debug build, and `tab2rust.py detect`
   lists the arrays with 30 or more items in the C text, with their lines and their class.
2. **Read the translation.** The tool collects all comments of the form above in the Rust files.
3. **Match.** Each comment gives a variable name, a C file and a line. The tool finds the array
   in the scan with these rules, in this order:
   1. `key`: the key and the file name are equal. The file name can also be the one in the key
      (`parser.y:NAME`);
   2. `line`: the name and the file name are equal, and the line is inside the array;
   3. `name`: the name is equal, and only one array of the build has this name.

   The rules 2 and 3 are necessary because the file and the line in a comment come from the debug
   information. The line can be some lines away from the text, and a `#line` directive can give
   another file (`parser.y` for `parser.c`).
4. **Count the C lines** of the matched arrays. Each line counts one time.

The result is a **lower bound**. A table counts only if its comment is still in the translation.
Constants that `tab2rust.py probe` generated from macros and enums do not count.

### C lines

All line counts are cloc 2.06 counts with the selection of harvest-bench: the languages "C" and
"C/C++ Header", without `doc` directories. The total of a program must be equal to
`c_code_lines` in its `gtest_suite/manifest.json`. If it is not, the tool stops.

cloc also decides which lines of a file are code (`--strip-comments`). The tool finds their line
numbers, and stops if its text is not exactly the text of cloc.

The lines of an array are the code lines of its declaration, from the first line to the closing
`;`, with the preprocessor lines and the `#if` branches inside. If the initializer includes other
files (`#include "body.h"` inside the braces), the lines of these files count too, but only for
files that the compiler reads in this build. An array in a file that cloc does not count as C (for
example a `.inc` file, or a file that the build generates) has 0 lines.

### Translated, and only candidates

| Field in `summary.json` | Meaning |
|---|---|
| `translatable` | The arrays that tab2rust can translate (its class PURE). A property of the C program. |
| `runs.*.translated` | The part of `translatable` that tab2rust **did translate** in this run. |
| `candidates_not_translatable` | Arrays that tab2rust reports but cannot translate (its class TAINTED, for example arrays of function pointers). An agent translates them by hand or with its own script. |
| `candidates_repeated_code` | Regions of repeated code that tab2rust reports. The detector reports more than necessary on purpose. |

The two `candidates` fields do not say how the code was translated. A finished translation does not
show whether an agent used a script. Do not add them to `translated`.

No C line is in two of the groups `translatable`, `candidates_not_translatable`, `not_in_the_build`
and `candidates_repeated_code`. A line that fits two groups is in the first one.

## Requirements

- Linux, Python 3.11 or later (standard library only), cloc 2.06.
- The programs that tab2rust needs: GCC, CMake, GDB, readelf.

## Usage

```bash
python3 eval/tab2rust_usage/tab2rust_usage.py --out results out_lz4_* out_zstd_*
```

The arguments are run directories. The tool finds the test program of a run by the content of its
C source (`.harvest/c_src`), so the names of the directories have no effect.

- `--tests DIR`: the directory with the test programs (default: `harvest-bench/tests` of this
  repository).
- `--work DIR`: the builds and the scans (default: `/var/tmp/tab2rust_usage`). A later call uses a
  scan again if the C source and the tools did not change.
- `--out DIR`: the results (default: the work directory).
- `--jobs N`: compiler processes (default: 4).

The tool changes nothing in the run directories and in harvest-bench: it builds copies in the work
directory.

## Output

- `summary.json`: for each program and each run the fields above, and `totals`. The totals of runs
  are grouped by `configuration`: the name of the run directory with `*` for the program.
  Also for each run:
  - `other_translated`: arrays with fewer than 30 items, or of another class, that have a comment.
    They are not in `translated`.
  - `comments`: how many comments have each result and each rule.
  - `element_count`: a check of the Rust tables. For each table that is a plain array of numbers,
    the tool compares the number of elements in the Rust text with the number in the comment
    (`equal`, `different`). Tables of structs, strings and pointers are `not checked`.
- `summary.md`: one table with a row for each program. It is also printed.
- `tables.csv`: one row for each array with 30 or more items, with its place, class, C lines, and the
  runs that translated it with tab2rust.
- `comments.csv`: one row for each comment. No comment is dropped. `result` is one of:
  - `translatable`: counted in `translated`;
  - `small`, `not translatable`, `not in the build`: counted in `other_translated`;
  - `no match`: no array of the scan has this name and place. The tool also prints these. A comment
    with `1 values` is usually a scalar variable: `translate` accepts it, but it is not in the scan;
  - `not compiled`: the Rust file is not part of the translation (`.harvest/source_files.tsv`);
  - `no table after the comment`;
  - `not a tab2rust comment`: a comment that names a C position in almost the same form. An agent
    wrote or changed it. It has no effect on the counts.

## Test

```bash
python3 eval/tab2rust_usage/tests/run_tests.py
```

The test measures a small C program (`tests/fixture`) and a small translation. A part of the
translation comes from `tab2rust.py translate`, so the test fails if the tool changes its comments.
