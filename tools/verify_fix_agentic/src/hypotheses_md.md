# Verification Hypotheses Log

This file is the working state of the main agent of the verification stage. It holds state, not
rules. The hypothesis log is append-only: the main agent adds an entry for each bug hypothesis,
and updates its status.

## Hypothesis log

Format per entry:
### H<N>: <one-line hypothesis>
- Status: open | confirmed | refuted | fixed
- Evidence: <how I think I know>
- Coverage: <entry point / CONFIGS.md region / test name; omit when not tied to any of them>
- Files/lines suspected: <file path:line>
- Action taken: <Edit/test/none yet>
- Outcome: <what happened after the action>

## Review

One line for the final review:
- Review: <N> findings. Open: <the findings that you did not fix, each with the reason, or none>
