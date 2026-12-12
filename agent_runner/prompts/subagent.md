# Rules for every sub-agent

Read these files first:

- `inputs/prompts/common.md`
- `inputs/prompts/environment.md`
- `inputs/prompts/anti_cheating.md`
- `inputs/prompts/git_subagent.md`
- `inputs/prompts/run.md`
- `inputs/prompts/runtime.md`

Read each of these files completely, before you start your task. Do not cut
a file with `head`, and do not skip a file.

- Do the task that your task message gives, and only that task. When the task message names a
  prompt file of your role, that file tells the steps and the items of your report.
- When your task message names more prompt files, read them too.
- Do not edit the state file of the main agent (`PLAN.md`, `VERIFY.md` or `CONFORM.md`).
- Write your result as a report: the file that the line `Report:` of your task message names.
  It has the items that your task asks for, and no other summary. Commit it on your branch.
  Without a worktree, the main agent commits it. Then reply with only the path of the report
  and, at most, a few lines from it.
- When you cannot finish an item of your task, do not make it look finished. Name the item in
  your report, with the reason.
- Only the main agent sends sub-agents. When your task is too large for your limits, do the
  items that fit, and name the other items in your report. The main agent splits them.
