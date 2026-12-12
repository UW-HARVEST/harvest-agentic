# Exported symbols: the part of scout 1

This part covers all of `inputs/c_src`, not only the files of your file group.

1. Build the C code with the CMake defaults, in `scratch/sw-build/`. If the build fails, skip the
   rest of this part and give the error in your report.
2. Write `scout/safe_wrapper/EXPORTS.txt`. It has one part for each shared library and each
   executable that the build makes: a heading line `## <CMake target>: <file name>`, then the
   lines of `nm -D --defined-only <file>`, each symbol name without its version suffix
   (`@@NODE`). Leave out the symbols that the C library or the linker defines (for example
   `stdin@GLIBC_2.2.5`, `_end`, `_IO_stdin_used`, the name of a version node). An artifact with no
   symbol left has the heading line and the line "none".
3. In your report, add a section `### Exports` of at most 5 lines: each artifact with its counts of
   functions and data symbols, or the build error.
