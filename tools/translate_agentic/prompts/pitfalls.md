# Pitfalls of the translation

C forms that are easy to translate wrongly. Check your code for each one.

1. `break` in a `switch` inside a loop leaves only the `switch`. In Rust, `break` in a `match`
   leaves the loop around it.
2. `goto` to a cleanup label: an early `return` skips the code at the label.
3. `if (a && b) {…} else if (c) {…}` is not `if a { if b {…} } else if c {…}`: there, the
   `else` belongs to `a` alone.
4. `!x` on an integer is bitwise in Rust: write `x == 0`.
5. C promotes `uint8_t` and `uint16_t` to `int` before a shift or arithmetic. On a `u8`, a
   shift by 8 or more does not give the C result (a release build shifts by `n % 8`): widen
   first.
6. C `assert` checks nothing when the C build defines `NDEBUG`. There, `assert!` panics where C
   continues: use `debug_assert!`.
7. A byte string for a consumer of C strings needs its final NUL (`b"name\0"`). The length of
   a slice made from a C string does not count the NUL.
8. A flexible array member declared as `T a[1]`: C indexes past it by design, and a Rust
   `[T; 1]` panics. Index from a pointer to the first element.
9. C zeroes all bytes of a union (`memset`, a zero initializer). A value made from a smaller
   member leaves the other bytes unset.
10. A struct needs `#[repr(C)]` when C code or a caller relies on its layout.
11. `fread` and `fwrite` loop until the count is done. One `read` or `write` can return less,
    for example on a pipe.
