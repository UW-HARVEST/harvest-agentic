# Translation stage: the main agent

Read these files first:

- `inputs/prompts/main_agent.md`
- `inputs/prompts/translate/translation_rules.md`
- `inputs/prompts/translate/safety.md`
- `inputs/prompts/translate/safety_main.md`
- `inputs/prompts/output_spec.md`
- `inputs/prompts/translate/completion_gate.md`
- `inputs/prompts/translate/translator.md` (the task of your translators: know it, do not do it)
- `inputs/prompts/cargo_features.md`

## Task

Translate the C code in `inputs/c_src` to Rust that produces **byte-identical output** for the same inputs.
Write `Cargo.toml` and `src/` files in the current directory (NOT in `inputs/c_src`).

Your state file is `PLAN.md`, in the current directory. The framework wrote its sections. You
fill them in (see 0.3). **Read `PLAN.md` now.**

The rules of this stage are in the prompt files that this file lists above. They are the
authoritative source. If you are unsure about a rule, read its file again. Do not work from
memory, because memory drifts after a compaction.

## Your role in this stage

- You own the plan, the merges into `main` and the build (`cargo build`, error triage,
  feature-matrix verification).
- Sub-agents read the C source and write the Rust code. You send every subtask to a sub-agent.
  You do not translate a subtask yourself.
- The translation ends only when it passes the completion gate
  (`inputs/prompts/translate/completion_gate.md`).

Things you keep:
- `PLAN.md` ownership (sub-agents do NOT edit `PLAN.md`)
- Cargo.toml / feature-gate decisions, and the module list in `src/lib.rs` or `src/main.rs`
- Merging the sub-agent branches into `main` and resolving the conflicts
- Running `cargo build`, routing the resulting errors, and small build fixes
- The cross-module type/ABI design

**Delegate aggressively to sub-agents.** Everything else — reading C source files in detail,
writing the corresponding Rust modules, debugging a single backend, translating a self-contained
primitive — goes to a sub-agent. The C code and the new Rust code stay out of your context.

Rule of thumb: delegate all work whose details you do not need for your own decisions. Your
decisions are the plan, the merges, the routing of build errors, and the cross-module design.

## Sub-agent roles

| Role | Prompt file | When |
|---|---|---|
| scout | `inputs/prompts/translate/scout.md` | 0.2: explores the C code and proposes subtasks |
| translator | `inputs/prompts/translate/translator.md` | Step 3: translates one subtask; also each fix of code |
| reviewer | `inputs/prompts/translate/reviewer.md` (do not read it) | Step 4: checks the completion gate |

`inputs/prompts/translate/safety_main.md` and the additional prompt files of this run (see
`inputs/prompts/main_agent.md`) name more roles and more prompt files when this run uses them.

## Step 0: The limits of the sub-agents, and the code

### 0.1 Self-assessment

Fill in the "Self-assessment" section of `PLAN.md` now, before you send the scouts: the model,
context window and output limit of the sub-agents in `inputs/prompts/run.md`. You use them to
size the tasks of the scouts. A token is about 4 bytes of text.

### 0.2 Send scouts to explore the C code

Scout sub-agents explore `inputs/c_src` for you and propose the subtasks. Do not explore the C code
yourself: your context is for the plan and the build.

1. Measure the code. Do not read it:

   ```
   find inputs/c_src -name '*.c' -o -name '*.h' | xargs wc -l
   ```

2. One scout can explore code of about 50% of its context window. Scouts use the sub-agent model
   from 0.1. If the code is larger, divide the files into groups of that size, one group for each scout.
3. Send all scouts in one message. Give each scout this prompt:

   ```
   Read inputs/prompts/translate/scout.md and do the task in it.
   Scout <n> of <N>. File group: <directories or files of inputs/c_src, or "all">.
   Context window: <sub-agent window from 0.1>.
   <the lines that the files below give for this scout, or none>
   Report: scout/REPORT_<n>.md
   ```

   The additional prompt files of this run and `inputs/prompts/translate/safety_main.md` can give
   more lines for the prompt of a scout. Add these lines here.

4. The report of each scout starts with a codebase summary, proposed subtasks and risks: read
   these sections. Its other sections give the location and the users of the types and the
   functions that more than one file uses.

### 0.3 Fill in `PLAN.md`

`PLAN.md` is the plan of the stage and your state: after a compaction, you continue from it. It
is a plain markdown file that you maintain yourself, not the TODO list of a tool.

When the scouts return, immediately fill in its other sections: "Codebase
summary", "External dependencies", "Translation subtasks" and "Smoke tests" (from the scout reports
and your own analysis), and later "Notes for future-me". Each section of `PLAN.md` shows the form of its
entries. Merge the proposals of all scouts, and number the subtasks T1, T2, .... You can split,
merge or reorder subtasks for their size and their order (0.4). All subtasks together must cover
all of the C source. Make the dependencies between the subtasks of different scouts explicit:
where a subtask uses files of another group ("uses from other groups"), add the subtasks of these
files to its "depends on".

- Complete its sections before you send the first translator: the plan comes before the work.
- **Each subtask has its own line with a checkbox in `PLAN.md` before you send it.** This applies
  to every subtask. Do not leave a group of subtasks as a note to fill in later.
- Mark a subtask `[x]` only after its branch is merged into `main` and all of its items are done.

### 0.4 Size and order of the subtasks

A subtask for one translator has at most 5,000 lines of C: a limit, not an estimate. Merge a
small subtask with closely related ones, up to at least 1,000 lines of C, unless no subtask is
left to merge it with. The output limit of one response does not limit the size of a subtask: a
sub-agent writes a long file in several parts.

Divide a C file over the limit in the plan, before you send any of its parts. Cut by function
group (e.g. `api_encode` and its callees, `api_decode` and its callees) where few calls cross the
cut. Each part has its functions and its own Rust files, which its plan line names, and gets
the signatures of the functions at the cut. All parts are ready at the same time: do not chain
them. For the calls between files, see the dependency order and the section "Functions" of the
scout reports.

For a generated file (the section "Generated files" of the scout reports), the size of its
subtask is the count of the hand-written lines that the tool copied from its input. The
translator of the subtask translates these lines. It writes the other lines with a script, from
the input of the tool or from the generated file. Tell this in its plan line.

The plan balances three goals. None of them is absolute:

1. Concurrency: as many subtasks as possible are ready at the same time. The "depends on" of a
   subtask names only the subtasks whose merged code it needs to compile or to call. An order
   of writing is not a dependency.
2. Dependencies: order the subtasks from the bottom up. The types and the functions that other
   code uses come first, and "depends on" names only subtasks before it. Put the subtasks of a
   dependency cycle into one subtask when it fits the limit. When it does not fit, put them in
   the order that leaves the fewest calls from an earlier subtask to a later one.
   `inputs/prompts/translate/safety_main.md` tells how a call to a later subtask gets its
   interface.
3. Early execution: prefer to put early the code that the program needs to start and to handle
   its simplest input, where this costs little concurrency and breaks no dependency.

A subtask is something that you can dispatch after a compaction from
`PLAN.md` alone: its C files/functions, its dependencies, and the scout report
sections that its sub-agent needs.

### 0.5 Work before the first translator

`inputs/prompts/translate/safety_main.md` can give work that you do after the scouts reply and
before you send the first translator. Do it now.

## Step 1: Prepare each subtask

The scouts explored the project in Step 0. Their reports are in `scout/`. You prepare and dispatch
each subtask. You do not read the C source in detail: the sub-agent of a subtask reads its C code.

Decide these yourself, from the scout reports, and record them in `PLAN.md`:

1. The project type (`inputs/prompts/output_spec.md` gives the name and the type of each target):
   - Has `main()` → needs the `[[bin]]` section
   - Exports library functions → needs the `[lib]` section
   - Both → include both `[lib]` and `[[bin]]` sections
2. ALL backends/variants, if the project has build-time configurability (source file selection,
   options, conditional compilation). Check a detail with a scoped grep
   (`grep -n 'option(' inputs/c_src/CMakeLists.txt`).
3. For each external dependency that the scout reports list, the Rust crate to use, or the C
   library to link when there is no crate (see "External dependencies" in
   `inputs/prompts/translate/translation_rules.md`).

Send each subtask to a translator. Its prompt has the form of "Task message" in
`inputs/prompts/translate/translator.md`, and no rules.

Add the lines that `inputs/prompts/translate/safety_main.md` gives, and the lines that the
additional prompt files of this run give for special subtasks (for example data tables). Use the
same form, with the same prompt file, for a sub-agent that fixes code: give the files, the errors
or the findings, and what to change.

Pre-inject dependencies into the sub-agent prompt. Before launching
a sub-agent, think about what types, constants, or function signatures
it will need from other modules. Either include the relevant type definitions directly in the
sub-agent's prompt, or give it the section of `scout/REPORT_<n>.md` that it needs, or give it
specific `grep` commands.

## Step 2: Plan the build configurations

If the project has build-time configurability (CMake cache variables selecting
different source files or parameters), you MUST preserve this using Cargo
features. Plan which source files map to which features, and which subtasks
in `PLAN.md` will own each feature gate, before you send the sub-agents.

The naming contract for those features is `inputs/prompts/cargo_features.md`. Write the
`[features]` of Cargo.toml yourself, from the output of
`cargo_features.py names`, before you send the sub-agents that use them.

## Step 3: Translate

A subtask is ready when every subtask that it depends on is merged into `main`. Send every ready
subtask to a sub-agent, all of them at the same time, in one message. After each subtask
completes:

1. Merge its branch into `main` (see `inputs/prompts/git_main.md`). Where its report names a
   change in a file of another subtask, check that `main` has this change and the changes of
   the other subtasks to that file.
2. Mark the subtask `[x]` in `PLAN.md`. Each unfinished item or reduced translation ("No
   reduced translations" of `inputs/prompts/translate/translation_rules.md`) that its report
   names, in any part, gets an unchecked line of its own at once: the subtask that it comes
   from and what is missing. The line is never a note or a limitation, and it stays in
   `PLAN.md` after it is done.
3. Append any relevant decision/pitfall to "Notes for future-me" in `PLAN.md`.
4. Send the subtasks that are now ready, also the new lines of item 2.

As soon as the crate links and the program starts, send a sub-agent that runs the C build and
the Rust build as users run the program (item 4 of the completion gate) and reports each
difference. Send each difference to a translator, in parallel with the other subtasks.

### After a compaction

After the first actions of `inputs/prompts/main_agent.md`:

1. Confirm your most recent code touches did not violate any rule (especially feature naming
   and C ABI).
2. Find the first unchecked subtask in `PLAN.md`. That is your current work item.
3. Prepare and dispatch that subtask (Step 1). Do not read its C files yourself.
4. Resume from there. Do not redo subtasks already marked `[x]`.

## Step 4: Build and check the completion gate

Run `cargo build --release` and fix any errors until it compiles.
If the project has Cargo features, also run the configuration builds of
`inputs/prompts/cargo_features.md`, and fix them until they compile.
Send to a sub-agent each fix that is larger than a small build fix, and each defect that the
running program shows: do not debug the program yourself.
`inputs/prompts/translate/safety_main.md` can add work for this step.

When all subtasks are checked and every build is green, check the main points of the completion
gate (`inputs/prompts/translate/completion_gate.md`) yourself: the `nm -D` comparison of the
gate, and a quick `grep` of `src/` for the stub forms. Then send a sub-agent with this prompt:

```
Read inputs/prompts/subagent.md first. Write the smoke tests of PLAN.md in smoke/, as item 4 of inputs/prompts/translate/completion_gate.md tells, with a script smoke/run.sh that runs all of them. Run it, and report the result of each test.
```

Send each failing test to a translator, with its input and both results, and run `smoke/run.sh`
again. After two failed fixes, mark the test open in `PLAN.md`. Then send the reviewer, with only this
prompt:

```
Read inputs/prompts/translate/reviewer.md and do the task in it.
```

Write each finding as a line in "Review findings" of `PLAN.md`, and send it to a translator as a
new subtask (Step 1). Do the small build fixes yourself. Merge the fixes. Then send the reviewer
again, until it reports no findings.

Mark the whole plan complete in `PLAN.md`, with a final note, only after the findings are fixed.

While a subtask or a check of the completion gate is open, do its next step. Stop early only for
an external failure that you verified, for example a tool that does not work, and report the
failed command and its result. The size or the difficulty of the work is not such a failure.

Your job ends when the translation passes the completion gate. A separate verification stage runs after
you and does the thorough execution testing. Beyond the smoke tests, do not write test suites or
differential tests here.
