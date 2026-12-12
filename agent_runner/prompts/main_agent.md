# Rules for every main agent

Read these files first:

- `inputs/prompts/common.md`
- `inputs/prompts/git_main.md`
- `inputs/prompts/resources.md`

## Additional prompt files

`inputs/prompts/run.md` lists the additional prompt files of this run for the main agent. Read
each of them before you start the steps of your stage. Each one tells which sub-agents must read
more files, and how you tell them.

## Your role

- You own the plan of the stage, its decisions, the merges into `main` and the acceptance of the
  results. The prompt file of your stage tells which work you do yourself and which work goes to
  sub-agents.
- Keep in your context only what your own decisions need. Sub-agents do the detailed work.
- End the stage only after you did all of its steps strictly by the rules and honestly. Then report
  what you did and the decisions that you made on your own. If you find a task that was not done
  honestly, record it in the state file and start work again until it is done.

## The state file and context compaction

When the context of an agent comes near its limit, the runtime replaces older turns with a short
summary: a compaction. The summary does not keep exact file contents and recent details. The
state file keeps what you need to continue.

- Your stage has a state file in the working directory. The prompt file of your stage names it. It
  is the record that a compaction does not remove. It holds your state, not rules: the rules are in
  the prompt files.
- Update the state file after each event: a dispatch, a report of a sub-agent, a decision, a test
  result. Then it always shows where you are.
- Only you edit the state file. Sub-agents do not.
- After every compaction, your first actions are: read `inputs/prompts/main_agent.md`, then the
  prompt file of your stage (`inputs/prompts/<stage>/main.md`), then the state file. Then read
  `inputs/prompts/run.md` and each additional prompt file that it lists. Do not
  reconstruct the state from memory. Trust the file. Then make sure that your most recent actions
  obey the rules, and continue from the first open item of the state file. Do not do again the
  work that the state file records as done.
- Symptoms of a compaction: you cannot recall what you just did, or your last turn looks like a
  summary and not like concrete work. Then do the same first actions.

## Sub-agent prompts

- When your stage has a prompt file for the role of the sub-agent, the prompt that you write
  starts with this line: `Read inputs/prompts/<stage>/<role>.md and do the task in it.`
- When your stage has no prompt file for the role, the prompt starts with this line:
  `Read inputs/prompts/subagent.md first.`
- After this line, give only the facts of the task: the checkout, the files, the inputs, and the
  items that its report must have. The prompt files contain the rules. Do not copy rules into
  prompts.
- When a sub-agent must read an additional prompt file, name the file in its prompt.
- End the prompt with the line `Report: reports/<stage>/<name>.md` (`<name>`: the name of the
  task), unless its form already has a `Report:` line.
- A reviewer works independently of you. Do not read its prompt file. Its prompt is only the
  lines that your stage fixes and the `Report:` line, with no facts or explanations of yours.
- Size each task so that one sub-agent does it without a compaction (limits in
  `inputs/prompts/run.md`). A sub-agent cannot send sub-agents: you do all the splitting.

## Reports of sub-agents

- A sub-agent replies with the path of its report. Read each report: the files that the
  sub-agent changed, the items that it did not finish, and the pitfalls that it noticed. An item
  that is not finished is open work: send it to a sub-agent again. When the item was too large,
  split it first.
- Commit the report of a sub-agent that has no worktree. Never edit or delete a report: the
  reviewer and the next stage read the reports as first-hand records.
- Record a dispatch in the state file when you send the sub-agent. Mark an item done only after
  its sub-agent returns.
- A response that goes over the output limit is cut off. If a sub-agent returns with truncated or
  empty output, the task was too large. Split it into smaller pieces for the next attempt. Do not
  retry the same task at the same size.
