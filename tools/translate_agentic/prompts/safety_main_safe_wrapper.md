# Safe API wrappers: the main agent

This run translates to a safe boundary design. `inputs/prompts/translate/safety.md` gives its
layers, which are the modules of the crate.

## The scouts

The prompt of scout 1 (step 0.2) also contains this line:
`Also read inputs/prompts/translate/safe_wrapper_scout.md.`

## The design step (0.5)

Safe API Wrapper Designers make the design from the scout reports and
`scout/safe_wrapper/EXPORTS.txt`. No designer gets CLI code (the files that only an executable
target has and that define no exported symbol). Of the files that only an executable target has,
only a file that defines an exported symbol goes to a unit.

- When one scout explored all of the code, send one designer, with the unit `all`.
- Otherwise, divide the design into units by the file groups and the dependency order of the scout
  reports, and record the units and their order in "Notes for future-me". First find which file
  groups really use the types of each other. Give each C file to one unit. Make each unit small enough for the limits of
  one designer (step 0.1): split a large file group into several units. Send at the same time only
  designers whose units do not use the types of each other (for example bundled libraries, leaf
  modules). Send a designer that builds on other units after their design files exist. When a
  unit needs an interface that no design file has yet, send the designer that makes it first, and
  keep the unit waiting. Send last
  the designer for the types and the interfaces that use the types of several groups (global
  state, the interfaces between modules).

Give each designer this prompt:

```
Read inputs/prompts/translate/safe_wrapper_designer.md and do the task in it.
Unit: <name>. Scope: <the C files, types and exported symbols of this unit, or "all">.
Scout report sections: <sections of scout/REPORT_<n>.md>.
Design files to build on: <scout/safe_wrapper/DESIGN_<unit>.md of earlier units and the types that this unit uses from each, or "none">.
Context window: <sub-agent window from 0.1>. Output token limit: <sub-agent output limit from 0.1>.
```

Each designer writes its design file `scout/safe_wrapper/DESIGN_<unit>.md` and its files of the
code skeleton `scout/safe_wrapper/skeleton/`, and reports its open interfaces: what it
assumed about other units, or needs from them. The skeleton has the file layout of "Files" in
`inputs/prompts/translate/safe_wrapper_designer.md`: files of `src/`, by C file. Do not give a
designer another layout. Decide the open interfaces of a unit before you send the designers that
build on it, and give them your decisions.

Then you own the design. You fix the skeleton and the bad signatures. Also send a designer for an
interface that the skeleton does not have.

## The plan and the design

- `cli` is in the `driver` target. When the package also has a library, `internal` and `wrap`
  are public modules of the library crate. `src/main.rs` holds the module declarations and a
  `main` that calls the translation of the C `main` in `cli`.
- After the design step, make the subtasks of `PLAN.md` again, from the scout proposals and the
  design together:
  - The first subtask copies the skeleton into `src/`, writes the module files (`mod.rs`,
    `lib.rs`, `main.rs`), also for `cli`, and makes `cargo build` pass with the `todo!()` bodies.
    It resolves the conflicts between the skeletons of the units (one item with two signatures
    or two types), and reports each one. For a C file `X.c` that the plan divides
    (0.4), it moves the items of the skeleton file into the files of the parts
    (`X_<part>.rs`), and `X.rs` re-exports them, so that the paths stay. `src/wrap/rt/` needs
    the `libc` crate, and
    `src/wrap/rt/mod.rs` is `inputs/safe_wrapper_rt/mod.rs` with only the lines of the files that
    the skeleton has.
  - Each other subtask depends only on the first subtask, because the skeleton fixes the
    signatures between subtasks. Thus, send all of them at the same time when it is merged
    (Step 3). The skeleton has no CLI code: a CLI subtask also depends on other CLI subtasks, by
    the dependency order of the scout reports (0.4). Keep the CLI code in one subtask when it
    fits the limit (0.4).
  - The subtask of a C file `X.c` writes `src/internal/X.rs` and `src/api/X.rs`, or
    `src/cli/X.rs` for a file of CLI code. A part of a divided file writes its `X_<part>.rs`
    files. The wrapper types of `wrap` are their own subtasks,
    and a C module that the design wraps whole (8.2) goes into them. One subtask owns each file
    of `src/wrap/`. The first CLI subtask owns the `wrap` files of the CLI code, for the
    operating system and for messages. Name these files in the task of each CLI subtask.
  - Each subtask lists its design sections: `— safe wrapper: <design file>: <names>`. Its
    sub-agent prompt also contains: `Read the sections <names> of <design file>.` A subtask
    without a section for its functions names the sections of the wrapper types that it uses.
- The build shows each call with a signature that a translator changed. Fix these calls in
  Step 4. For a container or a view that a translator reports, change the skeleton or send a
  designer for that type, then send the fixes to translators.
- The design and the sub-agent reports mark non-local jumps, variadic functions and heap
  allocations that C does not make (S5). Decide how to handle each one, and write it in "Notes for
  future-me".
- At the end, `grep -rn 'todo!' src/` finds nothing.
