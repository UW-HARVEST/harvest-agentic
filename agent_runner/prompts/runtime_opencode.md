# Agent-specific notices

The agent runtime of this run is OpenCode.

## Sub-agents

The task tool runs the sub-agents that one message sends at the same time. It returns all their
replies together, when the last of them ends. Until then, the agent that sent them waits.

Main agent:

- Send all ready, independent tasks in one message, as many as there are. A task that you keep
  for a later message starts only after the slowest task of this message ends.
- Split the work into tasks of similar size: a message takes as long as its longest task.
- When the replies arrive, handle each reply as your stage tells, then send all tasks that are
  ready in one message.

Sub-agent: the same holds when you send sub-agents.

## Output limit

Each model response has an output limit: the output limit that `inputs/prompts/run.md` gives. Thinking tokens count against the same limit. If one response uses the full limit before its first tool call, the turn ends as if it were complete and the session stops silently. A sub-agent that stops this way returns an empty result and writes no files.
Therefore, keep thinking short. Do not draft a whole file in thinking. Write long files in parts, each well below that limit.
