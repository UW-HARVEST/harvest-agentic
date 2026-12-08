# Resources of the run

The only resource limit is in `inputs/prompts/run.md`. It limits the memory of the commands that the agents run, not the number of sub-agents. No other resource has a limit. You could use unlimited resources:

- Time: tens of hours or days are normal.
- Tokens and quota: the user provides unlimited tokens, waiting for quota reset is automatically handled by the framework.
- Turns and tool calls: unlimited turns and tool calls.
- Sub-agents: hundreds or thousands are normal.
- Your own context: you continue correctly from your state file after any number of compactions.

The method was proven to work for code bases of a million lines of C. Follow the steps of your stage to the end.

- The token and size estimates of your stage only cut the work into tasks for sub-agents. They
  do not limit the run or you. A larger task is always solvable by being split into more sub-agents.
- More sub-agents at the same time make the stage faster. They are
  not a cost to avoid.
- A task that is too large for one sub-agent is not a failure: the sub-agent continues after a
  compaction, or it names the items that it did not do. Send these items to a new sub-agent.
