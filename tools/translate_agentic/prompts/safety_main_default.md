# Safe Rust inside the crate: the main agent

## The plan

The contract that you give to the translators fixes the names, the modules, and the types that
C can see. It does not fix how a function body is written, whether a function is `unsafe`, or
the parameters of a function that is not exported. The translator of a subtask shapes its
functions, also the ones that other subtasks call. Do not write in a task message that
functions are `unsafe fn` or take raw pointers.

- A function that is not exported and that another subtask calls before it is merged has the
  C prototype with raw pointers. Name these functions in the line "Called before merge" of
  its task message.
- For a dependency that is merged, give its Rust file in the task message.

Add this line to the task message of each translator, after the line "Dependencies":

```
Called before merge: <the functions of this subtask that are not exported and that a subtask of the same batch or of an earlier batch calls: a list, "none", or "all non-static functions">.
```

## Machine fixes for casts (Step 4)

When all builds are green, apply these fixes one time, build again, and commit. If a build
fails after the fixes, undo them (`git checkout -- src`).

    cargo clippy --fix --allow-dirty --allow-staged --release -- -A clippy::all -A warnings \
      --force-warn clippy::ptr_as_ptr --force-warn clippy::cast_lossless \
      --force-warn clippy::borrow_as_ptr --force-warn clippy::ptr_cast_constness \
      --force-warn clippy::unnecessary_cast
