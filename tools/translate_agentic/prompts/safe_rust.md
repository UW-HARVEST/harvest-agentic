# Safe Rust inside the crate

Inside the crate, remove unsafe operations with the forms below. Use a form where its
conditions are true and the function does not keep or free the pointer. Where a condition is
false, or the C code does not show it, keep the raw pointer.

- A pointer to one value (a struct, a number, a pointer): make one reference after the null
  checks of the C code, and then use only the reference, also as an argument.
  `let s = unsafe { &mut *p };` (`&*p` when the function only reads)
  Conditions: aligned for `T`; initialized; nothing else reaches the value while you use the
  reference (no second pointer into it, no callback). After a call that gets the value, a
  pointer into it that you made before the call is not valid: make it again.
- A buffer that arrives as a pointer and its length: make one slice in the same way, and use
  an index in place of a pointer that moves.
  `let b: &[u8] = if n == 0 { &[] } else { unsafe { core::slice::from_raw_parts(p, n) } };`
  Conditions: each access is inside `0..n`; no other pointer of the function writes into the
  buffer; for `&mut [T]`, the memory is initialized. Read a value of several bytes with one
  check: `u32::from_le_bytes(b[i..i + 4].try_into().unwrap())`.
- Arithmetic on a raw pointer: `p.wrapping_add(n)`, `p.wrapping_sub(n)` and
  `p.wrapping_offset(n)`, not `add`, `sub` and `offset`.
- A function that is not exported and that has no unsafe operation left in its body is a plain
  `fn`, not an `unsafe fn`. A function that dereferences a pointer parameter stays `unsafe fn`.
- `fill` and `copy_from_slice` on arrays; a literal for `mem::zeroed()`; `static` for a
  global that the C code never writes; a function for a macro; `i32`, `u32`, `usize` for
  `c_int`, `c_uint`, `size_t` outside exported signatures and `#[repr(C)]` types.
- Other simple changes inside one function that remove unsafe operations are welcome too.

## Signatures

An exported function, and a function in the line "Called before merge" of your task, keep the
C prototype with raw pointers. You shape the other functions of your subtask: a reference can
be the parameter in place of the pointer, and a slice when the callers hold the buffer and
its length. When your call cannot meet the conditions of such a function, change that
parameter of the function to a raw pointer, and tell it in your reply.

## The plan (main agent only)

The contract that you give to the translators fixes the names, the modules, and the types that
C can see. The translator of a subtask shapes its functions, also the ones that other subtasks
call. Do not write in a task message that functions are `unsafe fn` or take raw pointers.

- A function that is not exported and that another subtask calls before it is merged has the
  C prototype with raw pointers. Name these functions in the line "Called before merge" of
  its task message.
- For a dependency that is merged, give its Rust file in the task message.

## Machine fixes for casts (main agent only, Step 4)

When all builds are green, apply these fixes one time, build again, and commit. If a build
fails after the fixes, undo them (`git checkout -- src`).

    cargo clippy --fix --allow-dirty --allow-staged --release -- -A clippy::all -A warnings \
      --force-warn clippy::ptr_as_ptr --force-warn clippy::cast_lossless \
      --force-warn clippy::borrow_as_ptr --force-warn clippy::ptr_cast_constness \
      --force-warn clippy::unnecessary_cast

Correct behavior comes first: when you are not sure that a form keeps the behavior of the C
code, keep the raw pointer.
