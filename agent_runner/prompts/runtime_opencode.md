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

## Long commands

Start a long command in the background, then wait for it in steps:

```
nohup sh -c '<command> > scratch/run.log 2>&1; echo "EXIT $?" >> scratch/run.log' > /dev/null 2>&1 &
timeout 240 sh -c 'until grep -q "^EXIT" scratch/run.log; do sleep 15; done'; tail -5 scratch/run.log
```

Repeat the second line until the log has the `EXIT` line. Without a 10-minute tool timeout, use
`timeout 100` in place of `timeout 240`.

## Output limit

Thinking counts against the output limit of one response (`inputs/prompts/run.md`). A response that reaches this limit before its first tool call ends the agent: a sub-agent then returns an empty result and writes no files.
Therefore, think one step at a time, and do not draft a whole file in thinking. Write long files in parts, each well below that limit.
