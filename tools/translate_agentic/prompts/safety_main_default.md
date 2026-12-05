# Safe Rust inside the crate: the main agent

## The plan

The contract that you give to the translators fixes the names, the modules, and the types that
C can see. It does not fix how a function body is written, whether a function is `unsafe`, or
the parameters of a function that is not exported. The translator of a subtask shapes its
functions, also the ones that other subtasks call. Do not write in a task message that
functions are `unsafe fn` or take raw pointers.

- The translator of a subtask reads the Rust definitions of its merged dependencies and calls
  them as they are. Give their Rust files in the line "Dependencies" of the task message.
- A function that is not exported has the C prototype with raw pointers only when a subtask
  before its own subtask calls it (Step 2). Name these functions in the line "Called before
  merge" of the task message.

Add this line to the task message of each translator, after the line "Dependencies":

```
Called before merge: <the functions of this subtask that are not exported and that an earlier subtask calls: a list, or "none">.
```

## Machine fixes for casts (Step 4)

When all builds are green, apply these fixes one time, build again, and commit. If a build
fails after the fixes, undo them (`git checkout -- src`).

    cargo clippy --fix --allow-dirty --allow-staged --release -- -A clippy::all -A warnings \
      --force-warn clippy::ptr_as_ptr --force-warn clippy::cast_lossless \
      --force-warn clippy::borrow_as_ptr --force-warn clippy::ptr_cast_constness \
      --force-warn clippy::unnecessary_cast
