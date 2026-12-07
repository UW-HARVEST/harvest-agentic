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

## Output limit

Thinking counts against the output limit of one response (`inputs/prompts/run.md`). A response that reaches this limit before its first tool call ends the agent: a sub-agent then returns an empty result and writes no files.
Therefore, think one step at a time, and do not draft a whole file in thinking. Write long files in parts, each well below that limit.
