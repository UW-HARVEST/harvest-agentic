# Translation Plan

This file is the working state of the main agent of the translation stage. It holds state, not
rules. The main agent fills in the sections and keeps them up to date.

## Self-assessment
- Sub-agents: model ..., window ..., output token limit ...

## Codebase summary
- Files: <one line per .c/.h with line count + 1-line role>
- Project type: bin / lib / both
- Build configurability: <the options and their values; the features that `cargo_features.py names` prints>
- Public API surface: <the public headers, and the count of the exported functions>

## External dependencies
One line for each library that the C code uses and whose source is not in `inputs/c_src`, other
than glibc ("none" when there is none):

- <library> — functions used: <list> — decision: <Rust crate `name`, or link the C library> — reason: <why>

## Translation subtasks
All subtasks together cover all of the C source. One line for each subtask:

- [ ] T1: <name> — files/functions: <list> — Rust files: <list> — C lines: <N> — depends on: <other Tx>
- [ ] T2: ...
- [x] T3: ...   <!-- mark done when all of its items are done and merged into main -->
- [ ] T4: <name> — unfinished in <Tx>: <what is missing> — files/functions: <list> — C lines: <N> — depends on: <other Tx>

## Smoke tests
One line for each main feature of the completion gate:

- <feature> — input: <...> — run-time files and environment: <..., or "none"> — result: <C ran without error: yes/no; Rust: same as C, or the difference>

## Review findings
One line for each finding of a review. The lines stay after the fix:

- <check number>: <the finding> — fixed by: <Tx> — result: <fixed, or open with the reason>

## Notes for future-me (post-compaction)
- Decisions already made and why
- Cargo features chosen and what they gate
- Pitfalls noticed (e.g. macro renames, namespace prefixes)
- Where you stopped and what to do next
