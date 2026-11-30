#!/usr/bin/env python3
"""
parse_trace.py — Parser and visualizer for HARVEST agent session traces.

A trace is the captured stdout of a benchmark run: agent_runner log lines
interleaved with the agent's JSON stream. Two agent formats are supported
and auto-detected (`--format auto|claude|opencode`):

  - **Claude Code** `stream-json`: assistant/user records (sub-agent records
    carry `parent_tool_use_id`), system/task_* monitoring events, and a
    `result` event with per-model usage (one per round of the main agent
    when background tasks or wakeups start new rounds).
  - **OpenCode**: the `--format=json` event stream, plus the `opencode
    export` blocks that agent_runner appends after each run. Per session the
    most complete source wins: in-file export > live `opencode export` >
    JSONL. Child sessions (sub-agents) are attached under their parent's
    `task` call.

Pipeline:
  1. Parse into one agent-agnostic IR: Session → Turn → ContentBlock /
     ToolUse, where ToolUse.subagent nests a sub-agent's own Turns.
  2. Name each root session's stage and get its process wall time from the
     agent_runner "Invoking … agent" markers.
  3. Render from the IR: session statistics (default), readable transcript
     (-r), SVG timeline (-v), per-file I/O report (-f).

Usage:
    python3 parse_trace.py trace.txt              # print statistics
    python3 parse_trace.py trace.txt -vr          # SVG + readable transcript
    python3 parse_trace.py trace.txt --format claude
"""

from __future__ import annotations

import bisect
import html
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterator, Literal, Optional


# ---------------------------------------------------------------------------
# Data structures: the agent-agnostic IR
# ---------------------------------------------------------------------------

@dataclass
class TokenUsage:
    """Agent-agnostic token counts for one API call / step.

    `output_tokens` always includes reasoning/thinking tokens, so it can be
    multiplied by the model's output price directly. Claude already reports
    them that way; the OpenCode parsers fold `tokens.reasoning` in at
    ingestion. `reasoning_tokens` is the informational subset, NOT an
    addition — never sum it on top of `output_tokens`.
    """
    input_tokens: int
    output_tokens: int
    cache_creation_tokens: int
    cache_read_tokens: int
    reasoning_tokens: int = 0


@dataclass
class ProgressSnapshot:
    """
    A framework-emitted progress update for a running sub-agent.
    These are emitted as system/task_progress events and do NOT enter
    the Claude API conversation — they are observability artifacts only.
    """
    total_tokens: int
    tool_uses: int
    duration_ms: int
    last_tool_name: str
    description: str


@dataclass
class ToolResult:
    tool_use_id: str   # matches the ToolUse.id that produced this result
    content: str
    is_error: bool = False


@dataclass
class SubAgent:
    """
    A sub-agent invocation embedded inside an Agent tool call (Claude Code
    Agent/Task/Workflow, or an OpenCode `task` call with its child session).

    SYNC vs BACKGROUND (Claude Code):
    - Synchronous (default; `run_in_background` not set or false): the parent's
      API call loop blocks until this SubAgent finishes and returns its result.
      Its full conversation is recorded in the trace as assistant/user records
      tagged with `parent_tool_use_id` — so `conversation` is fully populated.
    - Background (`run_in_background: true`, `background` set): the parent
      receives an "Async agent launched" tool_result immediately and
      continues working. Its conversation is recorded like a synchronous
      one; its end is `end_ms` (the task's `task_updated.patch.end_time`),
      not the parent's tool_result. When it ends, a `task_notification`
      wakes the main agent for a new round (see Turn.wake).
    - Progress only (`is_async`): the trace has no records of the
      sub-agent's own conversation, only `task_progress` snapshots (one per
      tool call inside it); this is the case for a synchronous sub-agent's
      own sub-agents. For these, `conversation` is synthesized from
      `progress_snapshots` so the visualizer has something to show.

    The sub-agent's execution is a recursive list[Turn], embedded here rather
    than at the Session level. This tree naturally handles deeper nesting
    (sub-agents spawning their own sub-agents) without schema changes.

    Linkage: SubAgent.tool_use_id == the parent ToolUse.id that spawned it.
    This is the same ID that appears in system/task_started,
    system/task_progress, system/task_notification, and the final user
    tool_result that returns control to the parent.
    """
    task_id: str
    tool_use_id: str
    description: str
    prompt: str
    status: str

    # Full nested conversation of the sub-agent (same structure as parent).
    # For async sub-agents this is synthesized from progress_snapshots and
    # is_async is set True.
    conversation: list[Turn] = field(default_factory=list)
    is_async: bool = False

    # Claude Code: launched with `run_in_background` (task_started
    # `is_backgrounded`), and when the task ended (epoch ms, from
    # `task_updated.patch.end_time`; 0 while it runs or when unknown).
    background: bool = False
    end_ms: int = 0

    # Context compactions that occurred inside this sub-agent session.
    compact_events: list[CompactEvent] = field(default_factory=list)

    # Framework-level progress snapshots (not API messages)
    progress_snapshots: list[ProgressSnapshot] = field(default_factory=list)

    # Aggregate stats from system/task_notification
    total_tokens: int = 0
    total_tool_uses: int = 0
    duration_ms: int = 0

    # The sub-agent's own cost, excluding its nested sub-agents. Set only for
    # OpenCode child sessions, whose cost is billed per session and is not in
    # the parent's total. None when the trace does not give it separately.
    cost_usd: float | None = None

    @property
    def stopped(self) -> bool:
        """The task was stopped before it finished: `task_updated` says
        "killed", `task_notification` says "stopped". The runtime stops a
        background task still running when the print-mode wait limit runs
        out; the agent can stop one with TaskStop."""
        return self.status in _STOPPED_STATUSES


def _task_run_key(obj: dict) -> str:
    """Key of one run of a Claude Code task in its task_* records: the
    run_id, or the task_id in traces without run_id."""
    return obj.get("run_id") or obj.get("task_id", "")


# Claude Code task statuses of a task that was stopped before it finished.
_STOPPED_STATUSES = ("killed", "stopped")


@dataclass
class WakeEvent:
    """What started a new round of the Claude Code main agent.

    In print mode the main agent can end its turn while background tasks
    (sub-agents, Bash) still run; the session then waits. When a task ends,
    its `task_notification` starts a new round; a `ScheduleWakeup` fires as a
    `command_lifecycle` record with `wakeup_source`. Each round begins with a
    new `system/init` record. The wait before the round is idle time of the
    main agent, not LLM time.
    """
    kind: str            # "task" (a background task ended), "wakeup", or "unknown"
    label: str           # task description, or the wakeup source
    at_ms: int = 0       # when the waker fired: the task's end_time or the
                         # wakeup's scheduled_for (epoch ms); 0 when unknown
    task_type: str = ""  # Claude Code task_type of a task waker ("local_agent", "local_bash")
    # tool_use_id of the call that started a task waker (the Agent or Bash
    # call); joins the waker to its sub-agent group or Bash segment.
    tool_use_id: str = ""
    # Main-agent idle time before this round: from the end of the previous
    # main turn to `at_ms`. Set by TraceParser._parse_conversation.
    idle_ms: int = 0

    def describe(self) -> str:
        if self.kind == "task":
            what = "sub-agent" if self.task_type == "local_agent" else "background task"
            # A Bash task's description can be its whole (multi-line) command.
            lines = self.label.strip().splitlines() or [""]
            label = lines[0][:80] + ("…" if len(lines) > 1 or len(lines[0]) > 80 else "")
            return f"{what} ended: {label}"
        if self.kind == "wakeup":
            return f"scheduled wakeup ({self.label})"
        return "unknown waker"


@dataclass
class ToolUse:
    """
    One tool invocation within a Turn.

    PARALLEL EXECUTION: Multiple ToolUse objects may exist within a single
    Turn. When the model outputs multiple tool_use blocks in one API
    response, Claude Code executes them concurrently on the local machine.
    However, the Turn boundary is strictly synchronous: ALL ToolUse objects
    in a Turn must complete before the next Turn's API request is sent.

    Matching: ToolUse.id (a.k.a. tool_use_id) is the join key between a
    tool_use content block and its tool_result. Matching is by ID, not by
    position, so parallel results that arrive out of order are handled
    correctly.

    Sub-agent case: when name is Agent/Task/Workflow (Claude) or task
    (OpenCode), this ToolUse spawns a sub-agent and the `subagent` field holds
    the full nested execution. For a sync sub-agent, the parent turn does not
    advance until it completes and `result` is populated.
    """
    id: str       # tool_use_id
    name: str     # e.g. "Bash", "Read", "Write", "Agent", "Edit"
    input: dict

    # Populated after local execution (or sub-agent completion)
    result: Optional[ToolResult] = None

    # Populated only when name == "Agent"
    subagent: Optional[SubAgent] = None

    # When set, overrides the size computed from `result.content` etc.
    # Used for synthesized ToolUses (async sub-agent progress events) where
    # the real result content isn't in the trace; we substitute a token-delta
    # estimate so the bar segment has a meaningful width.
    size_override: Optional[int] = None

    # True when the trace shows this call never completed: an OpenCode export
    # captured its state as "running"/"pending", meaning the agent process
    # ended (typically killed by the harness timeout) while the tool — most
    # often a `task` sub-agent — was still in flight.
    frozen: bool = False

    # Local execution window (epoch ms), 0 when the source has no timing.
    # OpenCode exports carry `state.time.start/end` on every tool part; the
    # Claude Code stream has it when its assistant records are timestamped
    # (see TraceParser).
    start_ms: int = 0
    end_ms: int = 0

    # Claude Code Agent calls only: final usage of the sub-agent's last API
    # call (its reply to the parent), from the tool_result's
    # `tool_use_result.usage`. That call is never streamed as an assistant
    # record, so _attach_subagents turns this into the sub-agent's last Turn.
    # `subagent_final_text` is that reply as generated (`tool_use_result.
    # content`; the tool_result itself wraps it in harness notes).
    subagent_final_usage: Optional[TokenUsage] = None
    subagent_final_text: str = ""


@dataclass
class ContentBlock:
    """
    One content block within an API response, in server emission order.

    Within a single Turn, the server streams blocks in a fixed order:
        thinking* → text* → tool_use*

    Claude API enforces that all thinking blocks precede any tool_use block.
    Preserving this ordering allows downstream analysis of the model's
    reasoning-before-action pattern.

    Each ContentBlock corresponds to one JSON record in the trace file
    (Claude Code emits each block as a separate streaming event), but all
    blocks in a Turn share the same logical API response.
    """
    type: Literal["thinking", "text", "tool_use"]
    thinking: Optional[str] = None
    text: Optional[str] = None
    tool_use: Optional[ToolUse] = None


@dataclass
class Turn:
    """
    One complete API request-response cycle for a given agent.

    Exactly one HTTP request is sent to the Claude API per Turn; the
    response may be streamed as multiple JSON events (one per ContentBlock)
    but they are all part of the same Turn.

    SYNCHRONOUS BARRIER: A new Turn does not begin until every ToolUse
    from the previous Turn has completed and returned a result. This
    includes Agent tool calls (sub-agents), which may internally span
    many turns of their own. The next API request carries the full
    accumulated context: all prior content + all tool results. (Claude
    Code may START a tool before the response finishes streaming, so a
    result can appear in the trace between chunks of the same Turn.)

    turn_index counts only the turns of the agent that owns this
    conversation. Sub-agent turns (nested inside a SubAgent) are counted
    separately in their own conversation and never contribute to the
    parent's index. This does NOT match the result event's num_turns,
    which Claude Code appears to count per tool-result round trip (the old
    per-round-trip split matched it), so a response with N parallel tool
    calls adds up to N there but 1 here.
    """
    turn_index: int
    content_blocks: list[ContentBlock] = field(default_factory=list)

    # Usage from the last streaming event of this turn's assistant records
    # (Claude Code echoes usage on each streamed block; only the final
    # value is meaningful as the cumulative total for the API call)
    usage: Optional[TokenUsage] = None

    # Step window (epoch ms): from the API request being issued to the step
    # completing, tool execution included. 0 when the source has no timing
    # (only OpenCode exports fill these: `message.info.time.created/completed`).
    start_ms: int = 0
    end_ms: int = 0
    # Streaming window of the model's visible output (reasoning + text parts):
    # first part start and last part end. 0 when unknown. Tool-call argument
    # streaming has no timestamp of its own; `llm_end_ms` covers it.
    first_stream_ms: int = 0
    last_stream_ms: int = 0

    # Claude Code main agent only: set on the first Turn of a round that a
    # background task or a scheduled wakeup started (see WakeEvent). The
    # Turn's start_ms is then the wake time, not the previous Turn's end.
    wake: Optional[WakeEvent] = None

    @property
    def llm_end_ms(self) -> int:
        """End of the Remote LLM interval for this step: the first tool start
        (tools run after the model asked for them), or the step end when the
        step issued no tool calls. 0 when the step has no timing."""
        if not self.start_ms or not self.end_ms:
            return 0
        starts = [tu.start_ms for tu in self.tool_uses if tu.start_ms]
        end = min(starts) if starts else self.end_ms
        return max(self.start_ms, min(end, self.end_ms))

    @property
    def tool_uses(self) -> list[ToolUse]:
        return [b.tool_use for b in self.content_blocks
                if b.type == "tool_use" and b.tool_use is not None]

    @property
    def thinking_texts(self) -> list[str]:
        return [b.thinking for b in self.content_blocks
                if b.type == "thinking" and b.thinking is not None]

    @property
    def texts(self) -> list[str]:
        return [b.text for b in self.content_blocks
                if b.type == "text" and b.text is not None]


@dataclass
class MonitoringEvent:
    """
    A framework-level event that does NOT enter the Claude API conversation.

    system/init, system/task_started, system/task_progress,
    system/task_notification, and rate_limit_event records are emitted by
    the Claude Code framework for observability. They share the session_id
    but are never included in API requests. Keeping them in a separate list
    makes it easy to reconstruct the pure API conversation history.
    """
    type: str
    subtype: Optional[str]
    line_number: int
    raw: dict


@dataclass
class CompactEvent:
    """
    A context-window compaction (`system/compact_boundary` event).

    Claude Code summarizes the prior conversation when context approaches the
    model's limit. The next API request then carries this compressed summary
    instead of the full history — ~95% smaller in our traces. Mark these as
    discontinuities: facts the agent established before a compact may be
    represented only fuzzily afterwards.
    """
    pre_tokens: int       # context size before compaction (tokens)
    post_tokens: int      # context size after compaction (tokens)
    duration_ms: int      # time the compaction itself took
    trigger: str          # "auto" or "manual"
    line_number: int

    # 1-based turn index AFTER which this compaction occurred. 0 means
    # "before any main-conversation turns". Populated post-parse by counting
    # main-conversation turn boundaries with line numbers below this event.
    after_turn_index: int = 0


@dataclass
class InitEvent:
    model: str
    cwd: str
    permission_mode: str
    claude_code_version: str
    tool_names: list[str]


@dataclass
class ModelUsage:
    """Per-model session totals. `output_tokens` includes reasoning tokens
    (see TokenUsage); `reasoning_tokens` is the informational subset."""
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    cost_usd: float
    reasoning_tokens: int = 0


@dataclass
class ResultEvent:
    is_error: bool
    stop_reason: str
    num_turns: int
    duration_ms: int
    duration_api_ms: int
    total_cost_usd: float
    result_text: str
    model_usage: dict[str, ModelUsage]  # keyed by model name


@dataclass
class Session:
    """
    One complete agent session lifecycle.

    A Session spans from system/init to the result event. Every JSON record
    sharing the same session_id belongs to one Session. A Claude Code session
    whose main agent is woken by background tasks has several rounds, each
    with its own system/init and its own result record (see `results`).

    SEPARATION OF CONCERNS:
    - conversation: only the top-level agent's Turns (pure API history)
    - monitoring:   framework events that never entered the API
    Sub-agent turns live recursively inside ToolUse.subagent.conversation,
    not in this list. This preserves the tree structure of nested agents
    while keeping the top-level view clean.
    """
    session_id: str
    # Which pipeline stage produced this session ("translation",
    # "verification", "conformance"), or None when the trace does not say.
    # Only the runner's own "Invoking … agent" lines are authoritative: the
    # stages run independently now, so a session's position in the file
    # implies nothing about which stage it is. Unknown renders as no name.
    phase: Optional[str]
    agent_type: str = "claude"  # "claude" | "opencode"
    data_source: str = "jsonl"  # "export" | "live-export" | "jsonl"

    init: Optional[InitEvent] = None
    conversation: list[Turn] = field(default_factory=list)
    monitoring: list[MonitoringEvent] = field(default_factory=list)
    compact_events: list[CompactEvent] = field(default_factory=list)
    result: Optional[ResultEvent] = None
    # Claude Code: every result record, one per main-agent round, in trace
    # order. `result` merges them (see _merge_results); with one round it is
    # that record.
    results: list[ResultEvent] = field(default_factory=list)

    # Claude Code: time the main agent sat idle between its rounds, waiting
    # for background tasks or a wakeup, plus the wait after its last round
    # for background tasks that ended without waking it (for example stopped
    # by the print-mode wait limit). 0 when the main agent never waited.
    main_idle_ms: int = 0

    # Wall-clock duration in ms, derived from the difference between the
    # earliest and latest event `timestamp` for this session_id (and the end
    # time of every Claude Code task). This is the only field that matches
    # "real time elapsed". The framework's
    # `result.duration_ms` is broken for async-heavy sessions (only counts
    # main-agent-active time), and `result.duration_api_ms` double-counts
    # parallel sub-agent work.
    wall_clock_ms: int = 0

    # Wall-clock duration of the agent *process* (from the harness's
    # "Invoking ... agent" log line to its post-exit export/append line),
    # when those agent_runner markers are present in the trace. A large gap
    # between this and `wall_clock_ms` means the process sat idle after the
    # session's last recorded activity — e.g. an OpenCode stall that ended
    # only when the harness timeout killed the process.
    process_wall_ms: int = 0


# ---------------------------------------------------------------------------
# Input helpers
# ---------------------------------------------------------------------------

# Tool names (lowercased) that dispatch a sub-agent. Some consumers count only
# Agent/Task: a Workflow call carries its phases as injected synthetic Task
# calls (see TraceParser), so it is not an agent of its own there.
_SUBAGENT_TOOLS = ("agent", "task", "workflow")
_AGENT_TOOLS = ("agent", "task")


def _iter_json_lines(path: str) -> Iterator[tuple[int, dict]]:
    """Yield (lineno, obj) for every line of `path` that is a JSON object on
    its own. Log lines and malformed JSON are skipped."""
    with open(path, "r") as f:
        for lineno, line in enumerate(f, 1):
            stripped = line.strip()
            if stripped.startswith("{"):
                try:
                    yield lineno, json.loads(stripped)
                except json.JSONDecodeError:
                    pass


def _group_by_session(
    records: Iterator[tuple[int, dict]], key: str,
) -> dict[str, list[tuple[int, dict]]]:
    by_session: dict[str, list[tuple[int, dict]]] = defaultdict(list)
    for lineno, obj in records:
        by_session[obj.get(key, "unknown")].append((lineno, obj))
    return by_session


def _wall_clock_ms(events: list[tuple[int, dict]]) -> int:
    """Span between the earliest and latest event `timestamp` across `events`.
    Handles both ISO-8601 strings (Claude Code) and epoch-ms integers (OpenCode).
    A Claude Code `task_updated` record has no timestamp but carries the
    task's `patch.end_time` (epoch ms); it counts too, because a background
    task can end after the last timestamped record (the print-mode wait
    limit stops it while the main agent is idle).
    Returns 0 if no timestamps are available."""
    times: list[int] = []   # epoch ms
    for _, obj in events:
        ts_raw = obj.get("timestamp")
        if ts_raw is None and obj.get("subtype") == "task_updated":
            ts_raw = (obj.get("patch") or {}).get("end_time")
        # OpenCode emits epoch-ms as int; Claude emits ISO strings.
        if isinstance(ts_raw, (int, float)):
            times.append(int(ts_raw))
        elif isinstance(ts_raw, str):
            t = _claude_ts_ms(ts_raw)
            if t:
                times.append(t)
    if not times:
        return 0
    return max(times) - min(times)


# ---------------------------------------------------------------------------
# Claude Code parser (stream-json)
# ---------------------------------------------------------------------------

def _claude_turn_starts(records: list[tuple[int, dict]]) -> list[int]:
    """Indices of the assistant records that open a new Turn.

    Claude Code streams one API response as several assistant records that
    share `message.id`, and runs each tool as soon as its block arrives. So a
    user tool_result can sit between two chunks of the same response (e.g. a
    fast sub-agent returns while the model is still writing the next Agent
    call). A Turn therefore starts where `message.id` changes. Records without
    an id fall back to "assistant after a non-assistant record"."""
    starts: list[int] = []
    cur_mid: Optional[str] = None
    prev_was_assistant = False
    for idx, (_, obj) in enumerate(records):
        if obj.get("type") != "assistant":
            prev_was_assistant = False
            continue
        mid = (obj.get("message") or {}).get("id") or None
        if mid is not None and cur_mid is not None:
            new_turn = mid != cur_mid
        else:
            new_turn = not prev_was_assistant
        if new_turn or not starts:
            starts.append(idx)
        cur_mid = mid
        prev_was_assistant = True
    return starts


def _extract_tool_result_content(raw_content) -> str:
    if isinstance(raw_content, str):
        return raw_content
    if isinstance(raw_content, list):
        return "\n".join(
            item.get("text", "") if isinstance(item, dict) else str(item)
            for item in raw_content
        )
    return str(raw_content)


def _claude_ts_ms(ts) -> int:
    """Epoch ms of a Claude Code ISO-8601 `timestamp`, 0 if absent/invalid."""
    if not isinstance(ts, str):
        return 0
    try:
        return int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return 0


def _parse_token_usage(raw: dict) -> TokenUsage:
    return TokenUsage(
        input_tokens=raw.get("input_tokens", 0),
        output_tokens=raw.get("output_tokens", 0),
        cache_creation_tokens=raw.get("cache_creation_input_tokens", 0),
        cache_read_tokens=raw.get("cache_read_input_tokens", 0),
        reasoning_tokens=raw.get("reasoning_tokens", 0),
    )


class TraceParser:
    def parse_file(self, path: str) -> list[Session]:
        """Read the trace file and return one Session per session_id.
        The stage is not guessed from position; _apply_runner_phases fills
        it in from the runner's markers when the trace has them."""
        by_session = _group_by_session(_iter_json_lines(path), "session_id")
        return [
            self._parse_session(sid, events)
            for sid, events in by_session.items()
        ]

    def _parse_session(
        self, session_id: str, events: list[tuple[int, dict]]
    ) -> Session:
        session = Session(session_id=session_id, phase=None)

        # ------------------------------------------------------------------
        # Step 1: Collect sub-agent metadata from the monitoring events.
        #
        # task_started opens a sub-agent and task_notification closes it
        # (same tool_use_id). The event indices in between form its
        # "bracket". Brackets are used only to drop a sub-agent's own
        # compact_boundary events from the main timeline; conversation
        # records are routed by parent_tool_use_id in Step 2.
        #
        # A Bash call is a task too (task_type "local_bash", foreground or
        # background); it is recorded in `tasks` only, never as a sub-agent.
        # ------------------------------------------------------------------
        subagent_map: dict[str, SubAgent] = {}   # tool_use_id -> SubAgent
        task_stack: dict[str, int] = {}        # tool_use_id -> event index
        in_bracket: set[int] = set()           # event indices inside a sub-agent bracket
        workflow_tasks: dict[str, str] = {}    # task_id -> tool_use_id
        workflow_progress: dict[str, list[dict]] = defaultdict(list)  # tool_use_id -> progress events
        # run key (see _task_run_key) -> tool_use_id, description,
        # task_type, background, end time (epoch ms): every task run, to name
        # the waker of a round (Step 2). A finished background sub-agent that
        # SendMessage continues starts again under the same task_id, with a
        # new run_id and the SendMessage call's tool_use_id; its steps stay
        # under the first Agent call, which `first_tid` keeps.
        tasks: dict[str, dict] = {}
        first_tid: dict[str, str] = {}  # task_id -> tool_use_id of its first run

        for i, (lineno, obj) in enumerate(events):
            sub = obj.get("subtype")
            if sub == "task_started":
                tid = obj.get("tool_use_id", "")
                task_id = obj.get("task_id", "")
                task_type = obj.get("task_type", "")
                first_tid.setdefault(task_id, tid)
                tasks[_task_run_key(obj)] = {
                    "tid": tid, "description": obj.get("description", ""),
                    "task_type": task_type,
                    "background": bool(obj.get("is_backgrounded")), "end_ms": 0,
                }
                if tid and task_type != "local_bash":
                    if task_type == "local_workflow":
                        # Workflow: no bracket (no task_notification). Collect
                        # its progress events and synthesize phases later.
                        workflow_tasks[task_id] = tid
                    else:
                        task_stack[tid] = i
                    subagent_map[tid] = SubAgent(
                        task_id=task_id,
                        tool_use_id=tid,
                        description=obj.get("description", ""),
                        prompt=obj.get("prompt", ""),
                        status="running",
                    )
            elif sub == "task_notification":
                tid = obj.get("tool_use_id", "")
                if tid and tid in task_stack:
                    start_idx = task_stack.pop(tid)
                    in_bracket.update(range(start_idx + 1, i))
                    st = subagent_map[tid]
                    st.status = obj.get("status", "completed")
                    # A stopped task's notification has `usage: null`.
                    usage = obj.get("usage") or {}
                    st.total_tokens = usage.get("total_tokens", 0)
                    st.total_tool_uses = usage.get("tool_uses", 0)
                    st.duration_ms = usage.get("duration_ms", 0)
            elif sub == "task_progress":
                tid = obj.get("tool_use_id", "")
                task_id = obj.get("task_id", "")
                # Route workflow progress separately from regular sub-agent progress.
                if task_id in workflow_tasks:
                    workflow_progress[workflow_tasks[task_id]].append(obj)
                elif tid and tid in subagent_map:
                    usage = obj.get("usage", {})
                    subagent_map[tid].progress_snapshots.append(ProgressSnapshot(
                        total_tokens=usage.get("total_tokens", 0),
                        tool_uses=usage.get("tool_uses", 0),
                        duration_ms=usage.get("duration_ms", 0),
                        last_tool_name=obj.get("last_tool_name", "") or "",
                        description=obj.get("description", "") or "",
                    ))
            elif sub == "task_updated":
                patch = obj.get("patch") or {}
                task = tasks.get(_task_run_key(obj))
                if task is not None:
                    if patch.get("end_time"):
                        task["end_ms"] = int(patch["end_time"])
                    if patch.get("is_backgrounded"):
                        task["background"] = True
                    # The status here ("killed" for a stopped task) holds
                    # until a task_notification gives the final one.
                    sa = subagent_map.get(task["tid"])
                    if sa is not None and patch.get("status"):
                        sa.status = patch["status"]

        # `tasks` is the record of background and end time; each sub-agent
        # gets a copy.
        for task in tasks.values():
            sa = subagent_map.get(task["tid"])
            if sa is not None:
                sa.background = task["background"]
                sa.end_ms = task["end_ms"]

        # ------------------------------------------------------------------
        # Step 2: Route each event to main conversation, sub-agent bucket,
        # or monitoring.
        #
        # Rounds of the main agent: every system/init after the first opens
        # a new round. Its waker is the last waker seen since the main
        # agent's last tool result and the last init: the task_notification
        # of a background task, or a command_lifecycle wakeup. A notification
        # before a tool result of the main agent goes into its next request
        # instead; one after its last tool result (during its final request)
        # waits for a new round. The order is task_updated →
        # task_notification → background_tasks_changed → system/init, so a
        # notification after the init is not the waker of that round. (The
        # result records name the waker too, in `origin`, but they are often
        # written only at the end of the stream, so a live trace may have
        # none; a wakeup round's origin is empty.)
        # ------------------------------------------------------------------
        main_records: list[tuple[int, dict]] = []
        subagent_records: dict[str, list[tuple[int, dict]]] = defaultdict(list)
        wakes: dict[int, WakeEvent] = {}        # lineno of a round's first main record -> waker
        waker: Optional[WakeEvent] = None       # last waker since the main agent's last tool result
        next_wake: Optional[WakeEvent] = None   # waker of the round an init just opened

        for i, (lineno, obj) in enumerate(events):
            typ = obj.get("type")
            sub = obj.get("subtype")

            if typ in ("system", "rate_limit_event"):
                session.monitoring.append(MonitoringEvent(
                    type=typ, subtype=sub, line_number=lineno, raw=obj,
                ))
                if sub == "init":
                    if session.init is not None:
                        next_wake = waker or WakeEvent(kind="unknown", label="")
                        waker = None
                    session.init = self._parse_init(obj)
                elif sub == "task_notification":
                    task = tasks.get(_task_run_key(obj))
                    # Only a background task can wake the main agent: a
                    # foreground one ends inside a round.
                    if task is not None and task["background"]:
                        waker = WakeEvent(
                            kind="task", label=task["description"],
                            at_ms=task["end_ms"], task_type=task["task_type"],
                            tool_use_id=first_tid.get(obj.get("task_id", ""), task["tid"]),
                        )
                elif sub == "compact_boundary" and i not in in_bracket:
                    md = obj.get("compact_metadata") or {}
                    session.compact_events.append(CompactEvent(
                        pre_tokens=md.get("pre_tokens", 0),
                        post_tokens=md.get("post_tokens", 0),
                        duration_ms=md.get("duration_ms", 0),
                        trigger=md.get("trigger", "") or "",
                        line_number=lineno,
                    ))
                continue

            if typ == "result":
                session.results.append(self._parse_result(obj))
                continue

            if typ == "command_lifecycle":
                # A ScheduleWakeup firing: `scheduled_for` is its time.
                if obj.get("state") == "started" and obj.get("wakeup_source"):
                    waker = WakeEvent(
                        kind="wakeup", label=obj["wakeup_source"],
                        at_ms=int(obj.get("scheduled_for") or 0),
                    )
                continue

            if typ not in ("assistant", "user"):
                continue

            # Route by parent_tool_use_id, NOT by bracket index ranges. When
            # the main agent dispatches a second sub-agent before the first
            # one finishes, the brackets overlap and cannot say which one a
            # record (including the parent's own tool_result) belongs to.
            # parent_tool_use_id is the authoritative pointer:
            # main-agent records have it empty, sub-agent records carry their
            # parent's tool_use_id. See c17 T17/T19 for the failure mode.
            parent_tid = obj.get("parent_tool_use_id") or ""
            if parent_tid:
                subagent_records[parent_tid].append((lineno, obj))
                # Be safe: a parent_tool_use_id we haven't seen via task_started
                # would otherwise have no SubAgent metadata. Create a stub.
                if parent_tid not in subagent_map:
                    subagent_map[parent_tid] = SubAgent(
                        task_id="", tool_use_id=parent_tid,
                        description="", prompt="", status="unknown",
                    )
            else:
                if typ == "assistant" and next_wake is not None:
                    wakes[lineno] = next_wake
                    next_wake = None
                if typ == "user":
                    # The main agent's next request carries the
                    # notifications that came before this tool result, so
                    # they do not start a new round.
                    waker = None
                main_records.append((lineno, obj))
        session.result = _merge_results(session.results)

        # ------------------------------------------------------------------
        # Step 3: Build conversations.
        # ------------------------------------------------------------------
        session.conversation = self._parse_conversation(main_records, wakes)

        # Locate each compact event in the main turn sequence by counting how
        # many turn boundaries fall before its line number. Same boundary rule
        # as _parse_conversation, so the indices line up.
        turn_start_linenos = [
            main_records[idx][0] for idx in _claude_turn_starts(main_records)
        ]
        for ev in session.compact_events:
            ev.after_turn_index = sum(
                1 for ts in turn_start_linenos if ts < ev.line_number
            )

        for tid, records in subagent_records.items():
            if tid in subagent_map:
                subagent_map[tid].conversation = self._parse_conversation(records)

        # Sub-agents that leave no parented assistant/user records — the
        # trace only carries `task_progress` snapshots. For each such
        # sub-agent, synthesize an approximate turn list from its progress
        # snapshots so the visualizer can show the internal activity (one row
        # per progress snapshot).
        for tid, sa in subagent_map.items():
            if not sa.conversation and sa.progress_snapshots:
                sa.is_async = True
                sa.conversation = _synthesize_async_subagent_turns(
                    sa.progress_snapshots
                )

        # Synthesize workflow sub-agents from task_progress events.
        # Workflow phases are independent context-isolated agents.  Create one
        # SubAgent per phase (agent label), each with grey turns (we don't know
        # the individual tool calls).  Inject synthetic Task ToolUses after the
        # original Workflow ToolUse so each phase gets its own purple guide line.
        # The original Workflow ToolUse stays for the purple dispatch bar on T1.
        for tid, progress_events in workflow_progress.items():
            if tid not in subagent_map:
                continue
            parent_sa = subagent_map[tid]
            # Inherit description/prompt from the task_started event so tooltips
            # on the purple bars show meaningful content.
            parent_desc = parent_sa.description or ""
            parent_prompt = parent_sa.prompt or ""

            # Group progress events by agent label.
            agent_groups: dict[str, list[dict]] = defaultdict(list)
            agent_order: list[str] = []
            for ev in progress_events:
                desc = ev.get("description", "") or "workflow-step"
                if desc not in agent_groups:
                    agent_order.append(desc)
                agent_groups[desc].append(ev)

            # Create one SubAgent per workflow agent.
            # prev_tokens carries across agents because task_progress total_tokens
            # is cumulative across the entire workflow, not per-agent.
            wf_subagents: list[tuple[str, SubAgent]] = []
            prev_tokens = 0
            for label in agent_order:
                evts = agent_groups[label]
                turns, prev_tokens = _synthesize_workflow_agent_turns(evts, prev_tokens)
                # Use per-agent tokens from workflow_progress[].tokens (which is
                # cumulative per-agent, starting from ~8k for the system prompt).
                # Do NOT use event-level usage.total_tokens — that is cumulative
                # across the ENTIRE workflow and would double-count.
                # Note: wp.label (e.g. "setup") differs from event description
                # (e.g. "Setup: setup"), so we match by taking the LAST
                # workflow_agent entry's tokens (each event has one active agent).
                agent_token_end = 0
                for ev in evts:
                    for wp in ev.get("workflow_progress", []):
                        if wp.get("type") == "workflow_agent":
                            tok = wp.get("tokens", 0)
                            if tok:
                                agent_token_end = tok
                last_usage = evts[-1].get("usage", {}) if evts else {}
                sa = SubAgent(
                    task_id=parent_sa.task_id,
                    tool_use_id=f"{tid}:{label}",
                    description=label,
                    prompt=parent_prompt,
                    status="completed",
                    conversation=turns,
                    is_async=True,
                    total_tokens=agent_token_end,
                    total_tool_uses=last_usage.get("tool_uses", 0),
                    duration_ms=last_usage.get("duration_ms", 0),
                )
                subagent_map[sa.tool_use_id] = sa
                wf_subagents.append((label, sa))

            # Inject synthetic Task ToolUses into the parent turn after the
            # original Workflow ToolUse.  Each Task carries its own SubAgent.
            # Also patch the Workflow ToolUse input so its tooltip shows
            # the description and prompt (original input only has "script").
            # Then remove the parent SubAgent so it doesn't create a phantom
            # empty sub-agent block with 0 turns.
            for turn in session.conversation:
                for blk in turn.content_blocks:
                    if blk.type == "tool_use" and blk.tool_use and blk.tool_use.id == tid:
                        # Patch Workflow ToolUse input for tooltip.
                        if isinstance(blk.tool_use.input, dict):
                            blk.tool_use.input.setdefault("description", parent_desc)
                            blk.tool_use.input.setdefault("prompt", parent_prompt)
                        insert_idx = turn.content_blocks.index(blk) + 1
                        for j, (label, sa) in enumerate(wf_subagents):
                            synthetic_tu = ToolUse(
                                id=sa.tool_use_id,
                                name="Task",
                                input={
                                    "description": label,
                                    "prompt": parent_prompt,
                                },
                            )
                            synthetic_tu.subagent = sa
                            turn.content_blocks.insert(
                                insert_idx + j,
                                ContentBlock(type="tool_use", tool_use=synthetic_tu),
                            )
                        break
            subagent_map.pop(tid, None)

        # Attach SubAgent objects to their parent Agent ToolUse
        self._attach_subagents(session.conversation, subagent_map)

        # A Bash call that was stopped (its sub-agent was stopped) gets no
        # tool_result; its task's end_time is its end.
        task_ends = {t["tid"]: t["end_ms"] for t in tasks.values()
                     if t["task_type"] == "local_bash" and t["end_ms"]}
        for tu in _iter_tool_uses(session.conversation):
            if tu.start_ms and not tu.end_ms and tu.id in task_ends:
                tu.end_ms = max(task_ends[tu.id], tu.start_ms)

        # Compute true wall-clock duration: span between earliest and latest
        # `timestamp` field across all events for this session_id. Robust
        # against async sub-agents (frame's duration_ms misses idle time)
        # and against parallelism (frame's duration_api_ms double-counts).
        session.wall_clock_ms = _wall_clock_ms(events)

        # Main-agent idle time: the waits before its woken rounds, plus the
        # wait after its last turn for background work that did not wake it
        # (stopped by the wait limit, or still running in a live trace).
        idle = sum(t.wake.idle_ms for t in session.conversation if t.wake)
        last_main_end = max((t.end_ms for t in session.conversation), default=0)
        bg_ends = [_background_end_ms(sa) for sa in subagent_map.values() if sa.background]
        bg_ends += [task["end_ms"] for task in tasks.values()
                    if task["background"] and task["tid"] not in subagent_map]
        bg_end = max(bg_ends, default=0)
        if last_main_end and bg_end > last_main_end:
            idle += bg_end - last_main_end
        session.main_idle_ms = idle

        return session

    def _parse_conversation(
        self, records: list[tuple[int, dict]],
        wakes: Optional[dict[int, WakeEvent]] = None,
    ) -> list[Turn]:
        """
        Build a Turn list from a flat sequence of assistant/user records.

        Turn boundaries follow _claude_turn_starts (one Turn per API
        response, keyed by message.id).

        Tool results are matched to ToolUse by tool_use_id across the whole
        conversation, not by position: Claude Code starts running a tool as
        soon as its block streams in, so a result can land between two
        chunks of the same response, or after later chunks.

        Timing: in a trace of a recent Claude Code (an old one timestamps
        only user records) every assistant record — one
        per content block — carries a `timestamp` taken when that block
        finished streaming, and the user tool_result record's `timestamp` is
        when the tool finished. From these:
          ToolUse.start_ms  its tool_use block's timestamp (execution starts
                            as soon as the block arrives)
          ToolUse.end_ms    its tool_result's timestamp
          Turn.end_ms       latest block or tool_result of the turn
          Turn.start_ms     the previous turn's end (the synchronous barrier:
                            the next request goes out once every result is
                            in); the first turn's start is unknown here and
                            is set by _attach_subagents for sub-agents. The
                            first turn of a woken round (`wakes`, keyed by
                            the line number of its first record) starts at
                            its waker's time when that is later: the wait
                            before it is idle, not LLM time
        A turn with any untimestamped assistant record keeps all its timing
        at 0, so older traces (user timestamps only, which cannot separate
        LLM from tool time) produce no time report instead of a wrong one.
        A `run_in_background` Bash returns its tool_result at once, so only
        the foreground (blocking) part is counted — by design.
        """
        turns: list[Turn] = []
        pending: dict[str, ToolUse] = {}   # tool_use_id -> ToolUse
        starts = set(_claude_turn_starts(records))
        turn: Optional[Turn] = None
        timed: dict[int, bool] = {}        # id(turn) -> all records timestamped
        owner: dict[str, Turn] = {}        # tool_use_id -> its Turn
        wakes = wakes or {}

        for idx, (lineno, obj) in enumerate(records):
            typ = obj.get("type")
            msg = obj.get("message", {})
            if typ == "assistant":
                if idx in starts:
                    turn = Turn(turn_index=len(turns) + 1, wake=wakes.get(lineno))
                    turns.append(turn)
                    timed[id(turn)] = True
                ts = _claude_ts_ms(obj.get("timestamp"))
                if ts:
                    turn.end_ms = max(turn.end_ms, ts)
                else:
                    timed[id(turn)] = False
                raw_usage = msg.get("usage")
                if raw_usage:
                    turn.usage = _parse_token_usage(raw_usage)
                for block in msg.get("content", []):
                    btype = block.get("type")
                    if btype == "thinking":
                        turn.content_blocks.append(ContentBlock(
                            type="thinking", thinking=block.get("thinking", ""),
                        ))
                    elif btype == "text":
                        turn.content_blocks.append(ContentBlock(
                            type="text", text=block.get("text", ""),
                        ))
                    elif btype == "tool_use":
                        tu = ToolUse(
                            id=block.get("id", ""),
                            name=block.get("name", ""),
                            input=block.get("input", {}),
                        )
                        tu.start_ms = ts
                        pending[tu.id] = tu
                        owner[tu.id] = turn
                        turn.content_blocks.append(ContentBlock(
                            type="tool_use", tool_use=tu,
                        ))
            elif typ == "user":
                content = msg.get("content", [])
                if not isinstance(content, list):
                    continue
                ts = _claude_ts_ms(obj.get("timestamp"))
                tur = obj.get("tool_use_result")
                for block in content:
                    if block.get("type") == "tool_result":
                        tid = block.get("tool_use_id", "")
                        if tid in pending:
                            pending[tid].result = ToolResult(
                                tool_use_id=tid,
                                content=_extract_tool_result_content(block.get("content", "")),
                                is_error=block.get("is_error", False),
                            )
                            # A finished sync sub-agent's result carries
                            # these two keys.
                            if (isinstance(tur, dict) and "totalDurationMs" in tur
                                    and isinstance(tur.get("usage"), dict)):
                                pending[tid].subagent_final_usage = _parse_token_usage(tur["usage"])
                                pending[tid].subagent_final_text = _extract_tool_result_content(
                                    tur.get("content", ""))
                            if ts and pending[tid].start_ms:
                                pending[tid].end_ms = ts
                                t = owner[tid]
                                t.end_ms = max(t.end_ms, ts)

        prev_end = 0
        for t in turns:
            if not timed[id(t)]:
                t.start_ms = t.end_ms = 0
                for tu in t.tool_uses:
                    tu.start_ms = tu.end_ms = 0
                prev_end = 0
                continue
            t.start_ms = prev_end
            if t.wake is not None and t.wake.at_ms:
                if prev_end and t.wake.at_ms > prev_end:
                    t.wake.idle_ms = t.wake.at_ms - prev_end
                t.start_ms = min(max(prev_end, t.wake.at_ms), t.end_ms)
            prev_end = t.end_ms
        return turns

    def _attach_subagents(
        self, turns: list[Turn], subagent_map: dict[str, SubAgent]
    ) -> None:
        """Wire SubAgent objects into their parent Agent ToolUse nodes, at
        every depth: a sub-agent's own Agent calls get their sub-agents too."""
        for turn in turns:
            for block in turn.content_blocks:
                if block.type == "tool_use" and block.tool_use is not None:
                    tu = block.tool_use
                    if tu.name.lower() in _SUBAGENT_TOOLS and tu.id in subagent_map:
                        tu.subagent = sa = subagent_map[tu.id]
                        # The sub-agent's first request goes out when its
                        # Agent call starts (timed traces only, see
                        # _parse_conversation).
                        conv = sa.conversation
                        if (tu.start_ms and conv and conv[0].end_ms
                                and not conv[0].start_ms):
                            conv[0].start_ms = tu.start_ms
                        # A stopped task's notification carries no usage.
                        start, end = _subagent_window(tu)
                        if sa.background and not sa.duration_ms and start and end > start:
                            sa.duration_ms = end - start
                        self._attach_subagents(conv, subagent_map)
                        self._append_final_reply_turn(tu)

    @staticmethod
    def _append_final_reply_turn(tu: ToolUse) -> None:
        """Add a sync sub-agent's missing last Turn: its reply to the parent.

        Claude Code streams a
        sub-agent's API calls as parented assistant records EXCEPT the last
        one, the final text reply: the recorded conversation always ends on a
        tool call, and the reply only arrives as the parent's tool_result.
        Its real usage is in `tool_use_result.usage` (with final output
        tokens, unlike the streamed per-turn snapshots). Without this Turn the
        sub-agent's input/cache totals miss that call (~5–10% of a session's
        cache reads) and its generation time is missing from the LLM time.

        Window: from the last recorded turn's end (its tool results are in,
        the request goes out) to the parent's tool_result, when the timing
        exists. Content: the reply text as the model wrote it.
        """
        sa = tu.subagent
        usage = tu.subagent_final_usage
        if sa is None or usage is None or sa.is_async or not sa.conversation:
            return
        last = sa.conversation[-1]
        if not last.tool_uses:
            return  # the reply was recorded after all: nothing missing
        turn = Turn(turn_index=len(sa.conversation) + 1, usage=usage)
        if tu.subagent_final_text:
            turn.content_blocks.append(ContentBlock(type="text", text=tu.subagent_final_text))
        if last.end_ms and tu.end_ms > last.end_ms:
            turn.start_ms = last.end_ms
            turn.end_ms = tu.end_ms
        sa.conversation.append(turn)

    def _parse_init(self, obj: dict) -> InitEvent:
        tools = obj.get("tools", [])
        tool_names = [
            t.get("name", "") if isinstance(t, dict) else str(t) for t in tools
        ]
        return InitEvent(
            model=obj.get("model", ""),
            cwd=obj.get("cwd", ""),
            permission_mode=obj.get("permissionMode", ""),
            claude_code_version=obj.get("claude_code_version", ""),
            tool_names=tool_names,
        )

    def _parse_result(self, obj: dict) -> ResultEvent:
        model_usage = {}
        for name, mu in obj.get("modelUsage", {}).items():
            model_usage[name] = ModelUsage(
                model=name,
                input_tokens=mu.get("inputTokens", 0),
                output_tokens=mu.get("outputTokens", 0),
                cache_read_tokens=mu.get("cacheReadInputTokens", 0),
                cache_creation_tokens=mu.get("cacheCreationInputTokens", 0),
                cost_usd=mu.get("costUSD", 0.0),
            )
        return ResultEvent(
            is_error=obj.get("is_error", False),
            stop_reason=obj.get("stop_reason", ""),
            num_turns=obj.get("num_turns", 0),
            duration_ms=obj.get("duration_ms", 0),
            duration_api_ms=obj.get("duration_api_ms", 0),
            total_cost_usd=obj.get("total_cost_usd", 0.0),
            result_text=obj.get("result", ""),
            model_usage=model_usage,
        )


def _merge_results(results: list[ResultEvent]) -> Optional[ResultEvent]:
    """One ResultEvent for a Claude Code session from its result records.

    Claude Code writes one result record per main-agent round. Each record's
    `total_cost_usd`, `modelUsage` and `duration_api_ms` are session totals
    so far, so the last record has the whole session. `num_turns` and
    `duration_ms` cover only that round: they are summed here, which makes
    `duration_ms` the main agent's active time, not the session's wall clock
    (see _session_duration_ms).
    """
    if len(results) <= 1:
        return results[0] if results else None
    last = results[-1]
    return ResultEvent(
        is_error=any(r.is_error for r in results),
        stop_reason=last.stop_reason,
        num_turns=sum(r.num_turns for r in results),
        duration_ms=sum(r.duration_ms for r in results),
        duration_api_ms=last.duration_api_ms,
        total_cost_usd=last.total_cost_usd,
        result_text=last.result_text,
        model_usage=last.model_usage,
    )


# Map from progress-event description prefix (per `last_tool_name`) to
# regex that strips the prefix to recover the closest thing to the original
# tool input. The prefix scheme is set by the framework, see how each tool
# emits task_progress descriptions: e.g. Read → "Reading <path>", Bash →
# "Running <agent-supplied-description>", etc.
_PROGRESS_PREFIX = {
    "Read":  re.compile(r"^Reading\s+", re.IGNORECASE),
    "Write": re.compile(r"^Writing\s+", re.IGNORECASE),
    "Edit":  re.compile(r"^Editing\s+", re.IGNORECASE),
    "Glob":  re.compile(r"^Finding\s+", re.IGNORECASE),
    "Grep":  re.compile(r"^Searching for\s+", re.IGNORECASE),
    "Bash":  re.compile(r"^Running\s+", re.IGNORECASE),
}


def _synthesize_async_subagent_turns(
    snapshots: list[ProgressSnapshot],
) -> list[Turn]:
    """Async sub-agents have no parented conversation records in the trace,
    only `task_progress` snapshots. Build one pseudo-Turn per snapshot, each
    holding a single ToolUse named after `last_tool_name`. Sizes use
    `total_tokens` deltas as a proxy for "context grown by this tool call".

    The synthesized turns are approximate — exact tool inputs/outputs are not
    in the trace — but they are enough for the visualizer to render the
    activity, and tooltips carry the framework-supplied description.

    Per-tool input population: framework progress descriptions follow stable
    prefix patterns ("Reading <path>", "Running <bash-desc>", ...). We strip
    the prefix and put the body into the field _classify_tool / _segment_turn
    expects (command for Bash, file_path for Read/Write/Edit, pattern for
    Glob/Grep), so downstream classifiers see something useful instead of an
    empty input dict.
    """
    turns: list[Turn] = []
    prev_tokens = 0
    for idx, snap in enumerate(snapshots):
        token_delta = max(snap.total_tokens - prev_tokens, 0)
        prev_tokens = snap.total_tokens
        tool_name = snap.last_tool_name or "Bash"
        # Strip the framework prefix to recover the body.
        body = snap.description or ""
        prefix_re = _PROGRESS_PREFIX.get(tool_name)
        if prefix_re is not None:
            body = prefix_re.sub("", body, count=1)
        # Populate the input field downstream code looks at, by tool kind.
        synthetic_input: dict = {"description": snap.description}
        if tool_name == "Bash":
            synthetic_input["command"] = body
        elif tool_name in ("Read", "Write", "Edit"):
            synthetic_input["file_path"] = body
        elif tool_name in ("Glob", "Grep"):
            synthetic_input["pattern"] = body
        tu = ToolUse(
            id=f"async-progress-{idx}",
            name=tool_name,
            input=synthetic_input,
            size_override=token_delta,
        )
        turn = Turn(turn_index=len(turns) + 1)
        turn.content_blocks.append(ContentBlock(type="tool_use", tool_use=tu))
        turns.append(turn)
    return turns


def _synthesize_workflow_agent_turns(
    progress_events: list[dict],
    prev_tokens: int = 0,
) -> tuple[list[Turn], int]:
    """Workflow tasks contain multiple sequential agents, each tracked by
    `task_progress` events.  Build one pseudo-Turn per progress event,
    using token deltas between consecutive events to approximate work done.

    The `workflow_progress` array in each event contains `workflow_agent`
    entries with `lastToolName` and `lastToolSummary`, which describe the
    actual tool the agent was using.  Use these for colorized tool names
    instead of the generic "Other" fallback.

    `prev_tokens` carries across agents because total_tokens is cumulative
    across the entire workflow.  Returns (turns, final_prev_tokens).
    """
    turns: list[Turn] = []
    for idx, ev in enumerate(progress_events):
        usage = ev.get("usage", {})
        total_tokens = usage.get("total_tokens", 0)
        token_delta = max(total_tokens - prev_tokens, 0)
        prev_tokens = total_tokens

        desc = ev.get("description", "") or "workflow-step"

        # Extract phase title and actual tool info from workflow_progress.
        phase_title = ""
        tool_name = ""
        tool_summary = ""
        for wp in ev.get("workflow_progress") or []:
            if wp.get("type") == "workflow_phase":
                phase_title = wp.get("title", "")
            elif wp.get("type") == "workflow_agent":
                # Prefer the most recent agent entry's tool info.
                tn = wp.get("lastToolName", "")
                ts = wp.get("lastToolSummary", "")
                if tn:
                    tool_name = tn
                if ts:
                    tool_summary = ts

        label = f"{phase_title}: {desc}" if phase_title and phase_title not in desc else desc

        # Build a ToolUse with the real tool name so _classify_tool assigns
        # the right category (Read → read, Write → write, Bash → by command).
        effective_name = tool_name if tool_name else "Other"
        synthetic_input: dict = {"description": label}
        if tool_name:
            if tool_name.lower() == "bash":
                synthetic_input["command"] = tool_summary
            elif tool_name.lower() in ("read", "write", "edit"):
                synthetic_input["file_path"] = tool_summary
            elif tool_name.lower() == "apply_patch":
                synthetic_input["patchText"] = tool_summary
            elif tool_name.lower() in ("glob", "grep"):
                synthetic_input["pattern"] = tool_summary

        tu = ToolUse(
            id=f"workflow-step-{idx}",
            name=effective_name,
            input=synthetic_input,
            size_override=token_delta,
        )
        turn = Turn(turn_index=len(turns) + 1)
        turn.content_blocks.append(ContentBlock(type="tool_use", tool_use=tu))
        turns.append(turn)
    return turns, prev_tokens


# ---------------------------------------------------------------------------
# OpenCode parsers (JSONL stream, session exports, child sessions)
# ---------------------------------------------------------------------------

class OpenCodeParser:
    """Parse an OpenCode --format=json event stream into Session objects.

    OpenCode emits a flat JSONL stream:
      step_start → reasoning? → text? → tool_use* → step_finish

    Each step_start/step_finish pair becomes one Turn.
    tool_use events carry both input AND output inside `part.state`.
    Token/cost totals arrive in step_finish.
    """

    def parse_file(self, path: str) -> list[Session]:
        """Parse every JSON line of `path` as JSONL events. Used only as the
        last-resort fallback of parse_trace_file."""
        by_session = _group_by_session(_iter_json_lines(path), "sessionID")
        return [
            self._parse_session(sid, events)
            for sid, events in by_session.items()
        ]

    def _parse_session(
        self, session_id: str, events: list[tuple[int, dict]]
    ) -> Session:
        session = Session(session_id=session_id, phase=None, agent_type="opencode", data_source="jsonl")
        session.wall_clock_ms = _wall_clock_ms(events)

        current_turn: Optional[Turn] = None
        turn_index = 0
        step_cost = 0.0

        for lineno, obj in events:
            typ = obj.get("type", "")
            part = obj.get("part", {})

            if typ == "step_start":
                turn_index += 1
                current_turn = Turn(turn_index=turn_index)
                continue

            if typ == "reasoning" and current_turn is not None:
                text = part.get("text", "")
                if text:
                    current_turn.content_blocks.append(
                        ContentBlock(type="thinking", thinking=text)
                    )
                continue

            if typ == "text" and current_turn is not None:
                text = part.get("text", "")
                if text:
                    current_turn.content_blocks.append(
                        ContentBlock(type="text", text=text)
                    )
                continue

            if typ == "tool_use" and current_turn is not None:
                tool_name = part.get("tool", "unknown")
                state = part.get("state", {})
                inp = _opencode_tool_input(state)
                output = state.get("output")
                status = state.get("status", "")
                call_id = part.get("callID", f"oc-{lineno}")

                result = None
                if output is not None or status:
                    result = ToolResult(
                        tool_use_id=call_id,
                        content=str(output) if output is not None else "",
                        is_error=status in ("error", "failed"),
                    )

                tu = ToolUse(id=call_id, name=tool_name, input=inp, result=result)
                current_turn.content_blocks.append(
                    ContentBlock(type="tool_use", tool_use=tu)
                )
                continue

            if typ == "step_finish" and current_turn is not None:
                current_turn.usage = _opencode_step_usage(part)
                cost = part.get("cost")
                if cost is not None:
                    step_cost += float(cost)
                session.conversation.append(current_turn)
                current_turn = None
                continue

        session.result = ResultEvent(
            is_error=False,
            stop_reason="end",
            num_turns=len(session.conversation),
            duration_ms=session.wall_clock_ms,
            duration_api_ms=0,
            total_cost_usd=step_cost if step_cost > 0 else 0.0,
            result_text="",
            model_usage={},
        )
        return session


def _opencode_step_usage(part: dict) -> TokenUsage:
    """TokenUsage of an OpenCode step-finish part (JSONL and export alike)."""
    tokens = part.get("tokens", {})
    cache = tokens.get("cache", {})
    # Use the explicit `input` field, NOT `total - output - reasoning`. The
    # `total` field includes cache_read tokens, so the subtraction would
    # inflate input by the cache_read amount.
    in_tok = tokens.get("input", 0)
    # OpenCode reports reasoning separately from output, but the provider
    # bills reasoning at the output rate — fold it in so output_tokens is
    # directly usable for cost estimation (see TokenUsage docstring).
    reason_tok = tokens.get("reasoning", 0)
    return TokenUsage(
        input_tokens=in_tok,
        output_tokens=tokens.get("output", 0) + reason_tok,
        cache_creation_tokens=cache.get("write", 0),
        cache_read_tokens=cache.get("read", 0),
        reasoning_tokens=reason_tok,
    )


def _opencode_tool_input(state: dict) -> dict:
    """A tool part's input as a dict (a bare value is wrapped as `input`)."""
    inp = state.get("input") or {}
    if not isinstance(inp, dict):
        inp = {"input": inp}
    return inp


def _note_stream_time(turn: Turn, part: dict) -> None:
    """Widen `turn`'s streaming window with a reasoning/text part's `time`."""
    tm = part.get("time") or {}
    start = tm.get("start")
    end = tm.get("end", start)
    if not isinstance(start, (int, float)):
        return
    if not isinstance(end, (int, float)):
        end = start
    start_i, end_i = int(start), int(end)
    if not turn.first_stream_ms or start_i < turn.first_stream_ms:
        turn.first_stream_ms = start_i
    if end_i > turn.last_stream_ms:
        turn.last_stream_ms = end_i


class OpenCodeExportParser:
    """Parse an OpenCode export JSON (from `opencode export <sessionID>`) into a Session.

    Export format has `info` (session metadata) and `messages[]` (conversation).
    Each message has `parts[]` with types: step-start, reasoning, text, tool, step-finish.
    """

    def parse_export(self, export_json: dict) -> Session:
        info = export_json.get("info", {})
        session_id = info.get("id", "unknown")
        title = info.get("title", "")
        agent_type = "opencode"
        # OpenCode names its agent definitions harvest-translate /
        # harvest-verify / harvest-conform, so the export itself usually says
        # which stage this was; leave it unknown rather than guess.
        haystack = f"{title} {info.get('agent', '')}".lower()
        phase = None
        for needle, name in (
            ("translate", "translation"),
            ("verify", "verification"),
            ("conform", "conformance"),
        ):
            if needle in haystack:
                phase = name
                break

        session = Session(session_id=session_id, phase=phase, agent_type=agent_type, data_source="export")

        # Extract wall-clock from info.time
        time_info = info.get("time", {})
        created = time_info.get("created")
        updated = time_info.get("updated")
        if isinstance(created, (int, float)) and isinstance(updated, (int, float)):
            session.wall_clock_ms = max(int(updated - created), 0)

        # Parse messages into turns
        messages = export_json.get("messages", [])
        current_turn: Optional[Turn] = None
        turn_index = 0
        step_cost = 0.0

        for msg in messages:
            msg_info = msg.get("info", {})
            parts = msg.get("parts", [])

            for part in parts:
                ptype = part.get("type", "")

                if ptype == "step-start":
                    # A step with no step-finish was cut off (the agent process
                    # was killed, then the session was resumed). Keep it, as
                    # the trailing flush below does: its tool calls may have
                    # launched sub-agents that are linked to it.
                    if current_turn is not None and current_turn.content_blocks:
                        session.conversation.append(current_turn)
                    turn_index += 1
                    current_turn = Turn(turn_index=turn_index)
                    msg_time = msg_info.get("time") or {}
                    created = msg_time.get("created")
                    completed = msg_time.get("completed")
                    if isinstance(created, (int, float)) and isinstance(completed, (int, float)):
                        current_turn.start_ms = int(created)
                        current_turn.end_ms = int(completed)
                    continue

                if ptype == "reasoning" and current_turn is not None:
                    text = part.get("text", "")
                    if text:
                        current_turn.content_blocks.append(
                            ContentBlock(type="thinking", thinking=text)
                        )
                    _note_stream_time(current_turn, part)
                    continue

                if ptype == "text" and current_turn is not None:
                    text = part.get("text", "")
                    if text:
                        current_turn.content_blocks.append(
                            ContentBlock(type="text", text=text)
                        )
                    _note_stream_time(current_turn, part)
                    continue

                if ptype == "compaction":
                    trigger = "auto" if part.get("auto") else "manual"
                    if part.get("overflow"):
                        trigger = f"{trigger}/overflow"
                    session.compact_events.append(CompactEvent(
                        pre_tokens=0,
                        post_tokens=0,
                        duration_ms=0,
                        trigger=trigger,
                        line_number=0,
                        after_turn_index=len(session.conversation),
                    ))
                    continue

                if ptype == "tool" and current_turn is not None:
                    tool_name = part.get("tool", "unknown")
                    state = part.get("state", {})
                    inp = _opencode_tool_input(state)
                    output = state.get("output")
                    status = state.get("status", "")
                    call_id = part.get("callID", f"export-{turn_index}")

                    # A tool still "running"/"pending" in a post-mortem export
                    # never completed: the agent process ended (usually killed
                    # by the harness timeout) while this call was in flight.
                    frozen = status in ("running", "pending")

                    result = None
                    if frozen:
                        result = ToolResult(
                            tool_use_id=call_id,
                            content=f"[FROZEN: still '{status}' at export time — "
                                    "never completed before the process ended]",
                            is_error=True,
                        )
                    elif output is not None or status:
                        result = ToolResult(
                            tool_use_id=call_id,
                            content=str(output) if output is not None else "",
                            is_error=status in ("error", "failed"),
                        )

                    tu = ToolUse(
                        id=call_id, name=tool_name, input=inp,
                        result=result, frozen=frozen,
                    )
                    tool_time = state.get("time") or {}
                    t_start = tool_time.get("start")
                    t_end = tool_time.get("end")
                    if isinstance(t_start, (int, float)) and isinstance(t_end, (int, float)):
                        tu.start_ms = int(t_start)
                        tu.end_ms = int(t_end)
                    current_turn.content_blocks.append(
                        ContentBlock(type="tool_use", tool_use=tu)
                    )
                    continue

                if ptype == "step-finish" and current_turn is not None:
                    current_turn.usage = _opencode_step_usage(part)
                    cost = part.get("cost")
                    if cost is not None:
                        step_cost += float(cost)
                    session.conversation.append(current_turn)
                    current_turn = None
                    continue

        # Flush a trailing unfinished turn. A session that ended mid-flight
        # (stall / timeout kill) has a final message with no step-finish;
        # dropping it would hide exactly the frozen tool calls we want to see.
        if current_turn is not None and current_turn.content_blocks:
            session.conversation.append(current_turn)
            current_turn = None

        # Build result from info-level aggregation
        info_tokens = info.get("tokens", {})
        info_cost = info.get("cost", 0.0)
        model_info = info.get("model", {})
        model_id = model_info.get("id", "unknown")
        model_usage = {}
        if info_tokens:
            # Fold reasoning into output: billed at the output rate
            # (see TokenUsage docstring).
            reason_tok = int(info_tokens.get("reasoning", 0))
            model_usage[model_id] = ModelUsage(
                model=model_id,
                input_tokens=int(info_tokens.get("input", 0)),
                output_tokens=int(info_tokens.get("output", 0)) + reason_tok,
                cache_read_tokens=int(info_tokens.get("cache", {}).get("read", 0)),
                cache_creation_tokens=int(info_tokens.get("cache", {}).get("write", 0)),
                cost_usd=float(info_cost) if info_cost else 0.0,
                reasoning_tokens=reason_tok,
            )
        session.result = ResultEvent(
            is_error=False,
            stop_reason="end",
            num_turns=len(session.conversation),
            duration_ms=session.wall_clock_ms,
            duration_api_ms=0,
            total_cost_usd=float(info_cost) if info_cost else 0.0,
            result_text="",
            model_usage=model_usage,
        )
        return session


def _read_mixed_trace(
    path: str,
) -> tuple[dict[str, dict], dict[str, list[tuple[int, dict]]]]:
    """Read a mixed-format trace file, separating export blocks from JSONL events.

    Returns:
        exports: session_id -> export JSON dict
        jsonl_events: session_id -> list of (lineno, event_dict)
    """
    exports: dict[str, dict] = {}
    jsonl_events: dict[str, list[tuple[int, dict]]] = defaultdict(list)

    def classify(obj: dict, lineno: int) -> None:
        if "info" in obj and "messages" in obj:
            exports[obj.get("info", {}).get("id", "unknown")] = obj
        elif "type" in obj:
            jsonl_events[obj.get("sessionID", "unknown")].append((lineno, obj))

    with open(path, "r") as f:
        text = f.read()
    lines = text.splitlines(keepends=True)
    # Character offset of each line in `text`, for raw_decode below.
    offsets: list[int] = []
    pos = 0
    for line in lines:
        offsets.append(pos)
        pos += len(line)
    decoder = json.JSONDecoder(strict=False)

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()

        # Skip empty / non-JSON lines (ANSI logs, benchmark output, markers)
        if not stripped:
            i += 1
            continue

        # Detect export block: a multi-line JSON object with "info" + "messages".
        # Single-line JSONL events are parsed immediately; multi-line export
        # blocks are accumulated until json.loads succeeds.
        if stripped.startswith("{"):
            # Try single-line parse first (covers all JSONL events).
            try:
                obj = json.loads(stripped, strict=False)
            except json.JSONDecodeError:
                obj = None

            if obj is not None:
                # Single-line JSON: classify immediately.
                classify(obj, i + 1)
                i += 1
                continue

            # Multi-line JSON (a pretty-printed export): decode one object
            # straight from the text, in a single pass. Re-joining the lines
            # and retrying json.loads at every line ending in '}' was
            # quadratic — ~40 s on a 50 MB trace with 30 exports.
            start = offsets[i] + (len(line) - len(line.lstrip()))
            try:
                parsed_obj, end = decoder.raw_decode(text, start)
            except json.JSONDecodeError:
                parsed_obj = None

            if parsed_obj is not None:
                if isinstance(parsed_obj, dict):
                    classify(parsed_obj, i + 1)
                # Resume after the line holding the object's last char.
                i = bisect.bisect_right(offsets, end - 1)
                continue

            # Could not parse as JSON; skip this line.
            i += 1
            continue

        # Non-JSON line; skip.
        i += 1

    return exports, jsonl_events


def _export_opencode_session_live(session_id: str, timeout_s: int = 30) -> Optional[dict]:
    """Try to export an OpenCode session directly from the local session store.

    This is used while a trace is still being written. The trace file may only
    contain live JSONL events because `agent_runner` appends `opencode export`
    blocks after `opencode run` exits. For visualization during an active run,
    pull the export by sessionID here and mark it as data_source="live-export".

    Important: OpenCode 1.16.x can truncate `opencode export` output when stdout
    is captured through a pipe. Mirror the Rust-side workaround: redirect stdout
    to a temporary file, then read that file.
    """
    with tempfile.NamedTemporaryFile(prefix="opencode-export-", suffix=".json") as tmp:
        try:
            result = subprocess.run(
                ["opencode", "export", session_id],
                stdout=tmp,
                stderr=subprocess.DEVNULL,
                timeout=timeout_s,
                check=False,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            return None

        if result.returncode != 0:
            return None

        tmp.flush()
        tmp.seek(0)
        data = tmp.read().decode("utf-8", errors="replace")

    if not data.strip():
        return None
    try:
        obj = json.loads(data, strict=False)
    except json.JSONDecodeError:
        return None
    if "info" not in obj or "messages" not in obj:
        return None
    return obj


def _opencode_session_parent_id(export_json: dict) -> str:
    """Return an OpenCode export's parent session ID, if it has one."""
    info = export_json.get("info", {}) or {}
    for key in ("parentID", "parentId", "parentSessionID", "parentSessionId", "parent_session_id"):
        sid = info.get(key)
        if isinstance(sid, str) and sid:
            return sid
    return ""


def _opencode_task_child_session_id(part: dict) -> str:
    """Return the child session ID created by an OpenCode task tool part."""
    state = part.get("state", {}) or {}
    metadata = state.get("metadata", {}) or part.get("metadata", {}) or {}
    for key in ("sessionID", "sessionId", "session_id"):
        sid = metadata.get(key)
        if isinstance(sid, str) and sid:
            return sid
    return ""


def _iter_opencode_task_parts(export_json: dict) -> Iterator[dict]:
    """Every `task` tool part of an OpenCode export, in message order."""
    for msg in export_json.get("messages", []):
        for part in msg.get("parts", []):
            if part.get("type") == "tool" and str(part.get("tool", "")).lower() == "task":
                yield part


def _extract_opencode_sub_session_ids(export_json: dict) -> list[str]:
    """Return child session IDs referenced by OpenCode task tool calls."""
    found: list[str] = []
    for part in _iter_opencode_task_parts(export_json):
        sid = _opencode_task_child_session_id(part)
        if sid and sid not in found:
            found.append(sid)
    return found


def _opencode_info_token_total(info: dict) -> int:
    tokens = info.get("tokens", {}) or {}
    cache = tokens.get("cache", {}) or {}
    return sum(
        int(src.get(k, 0) or 0)
        for src, k in ((tokens, "input"), (tokens, "output"), (tokens, "reasoning"),
                       (cache, "read"), (cache, "write"))
    )


def _attach_opencode_child_sessions(
    export_jsons: dict[str, dict],
    parsed_sessions: dict[str, Session],
) -> set[str]:
    """Attach exported OpenCode child sessions to their parent task ToolUse.

    OpenCode stdout JSONL only shows a `task` tool result in the parent session;
    the child conversation lives in a separate `opencode export <childSessionId>`.
    Once we have both exports, represent the child as `ToolUse.subagent` so the
    existing SVG flattener draws nested rows and purple sub-agent guide lines,
    instead of rendering child sessions as unrelated top-level S1/S2/... blocks.
    """
    child_sids: set[str] = set()

    # First pass: explicit parentID on child exports. This prevents child
    # sessions from being rendered top-level even if the parent task part is not
    # present yet in a live/incomplete export.
    for sid, export_json in export_jsons.items():
        parent_sid = _opencode_session_parent_id(export_json)
        if parent_sid and parent_sid in parsed_sessions:
            child_sids.add(sid)

    # Second pass: connect task ToolUse -> child SubAgent using task metadata.
    for parent_sid, export_json in export_jsons.items():
        parent_session = parsed_sessions.get(parent_sid)
        if parent_session is None:
            continue

        for part in _iter_opencode_task_parts(export_json):
            child_sid = _opencode_task_child_session_id(part)
            child_session = parsed_sessions.get(child_sid)
            if not child_sid or child_session is None:
                continue

            call_id = part.get("callID", "")
            if not call_id:
                continue
            task_tool = _find_tool_use_by_id(parent_session.conversation, call_id)
            if task_tool is None:
                continue

            state = part.get("state", {}) or {}
            inp = state.get("input") or {}
            if not isinstance(inp, dict):
                inp = {}
            child_info = export_jsons.get(child_sid, {}).get("info", {}) or {}
            task_tool.subagent = SubAgent(
                task_id=child_sid,
                tool_use_id=call_id,
                description=inp.get("description", "") or child_info.get("title", ""),
                prompt=inp.get("prompt", ""),
                status=state.get("status", "completed"),
                conversation=child_session.conversation,
                is_async=False,
                compact_events=child_session.compact_events,
                total_tokens=_opencode_info_token_total(child_info),
                total_tool_uses=sum(len(t.tool_uses) for t in child_session.conversation),
                duration_ms=child_session.wall_clock_ms,
                cost_usd=(
                    child_session.result.total_cost_usd if child_session.result else None
                ),
            )
            child_sids.add(child_sid)

    return child_sids


def _fetch_live_opencode_exports(
    jsonl_events: dict[str, list[tuple[int, dict]]],
    existing_exports: dict[str, dict],
) -> dict[str, dict]:
    """Fetch export JSON for JSONL sessions that lack in-file export blocks.

    Returns only successfully fetched exports. Failures are deliberately silent:
    the caller will fall back to JSONL for any session that cannot be exported.
    Child sessions discovered from task tool metadata are fetched breadth-first so
    live visualization can show sub-agent conversations before the run finishes.
    """
    live_exports: dict[str, dict] = {}
    queue = [sid for sid in jsonl_events if sid not in existing_exports]
    queued: set[str] = set(queue)

    while queue:
        sid = queue.pop(0)
        if sid in existing_exports or sid in live_exports:
            continue

        exported = _export_opencode_session_live(sid)
        if exported is None:
            continue

        live_exports[sid] = exported

        for child_sid in _extract_opencode_sub_session_ids(exported):
            if (
                child_sid not in existing_exports
                and child_sid not in live_exports
                and child_sid not in queued
            ):
                queue.append(child_sid)
                queued.add(child_sid)

    return live_exports


# ---------------------------------------------------------------------------
# Top-level parse: format detection, runner markers
# ---------------------------------------------------------------------------

_ISO_TS_RE = re.compile(r"(20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)")


# agent_runner logs one of these per agent process, e.g.
#   Invoking OpenCode verification agent (model=..., timeout=...)
#   Invoking Claude Code translation agent (model=..., timeout=...)
# The phase word is whatever AgentPhase::label() returns, so a stage added on
# the Rust side shows up here without this script being taught about it.
_RUNNER_INVOKE_RE = re.compile(r"Invoking .+? (\w+) agent\b")


def _extract_runner_phase_windows(path: str) -> list[tuple[str, int, Optional[int]]]:
    """Extract per-phase agent *process* windows from agent_runner log lines.

    The benchmark trace interleaves the agent's JSON stream with agent_runner
    tracing lines (ISO-8601 timestamps). The window from
    "Invoking <agent> <phase> agent" to the first post-exit marker
    ("Exporting OpenCode session" / "Appended agent trace") is the real
    process lifetime — including any stall between the session's last
    activity and the harness timeout kill, which is invisible in the
    session's own data.

    These lines are also the trace's only authoritative record of *which*
    stages ran: since the stages became independently runnable, a trace may
    hold a verify alone, a conform alone, or any combination, so position in
    the file says nothing about which stage a session is.

    Returns (phase, start_ms, end_ms) in file order. `end_ms` is None for a
    window that never closed (the process was killed, or the run died), which
    is kept rather than dropped so the list stays aligned with the agent
    processes that actually started.
    """
    windows: list[tuple[str, int, Optional[int]]] = []
    open_phase: Optional[str] = None
    open_start_ms = 0

    def _iso_ms(line: str) -> Optional[int]:
        m = _ISO_TS_RE.search(line)
        if not m:
            return None
        try:
            dt = datetime.fromisoformat(m.group(1).replace("Z", "+00:00"))
        except ValueError:
            return None
        return int(dt.timestamp() * 1000)

    try:
        with open(path, "r", errors="replace") as f:
            for line in f:
                if line.lstrip().startswith("{"):
                    continue  # JSON event/export content, not a runner log line
                m = _RUNNER_INVOKE_RE.search(line)
                if m:
                    ts = _iso_ms(line)
                    if ts is None:
                        continue
                    if open_phase is not None:
                        windows.append((open_phase, open_start_ms, None))
                    open_phase = m.group(1)
                    open_start_ms = ts
                elif open_phase is not None and (
                    "Exporting OpenCode session" in line
                    or "Appended agent trace" in line
                ):
                    ts = _iso_ms(line)
                    end_ms = ts if ts is not None and ts >= open_start_ms else None
                    windows.append((open_phase, open_start_ms, end_ms))
                    open_phase = None
    except OSError:
        return []

    if open_phase is not None:
        windows.append((open_phase, open_start_ms, None))
    return windows


def _apply_runner_phases(path: str, sessions: list[Session]) -> list[Session]:
    """Name root sessions after the stages the runner actually invoked, and
    give them their agent-process wall time.

    Pairing is by order of appearance: the Nth agent process the runner
    started produced the Nth root session. A session with no corresponding
    marker keeps `phase = None` and is rendered without a stage name — an
    unnamed lane is honest, a mislabeled one is not.
    """
    windows = _extract_runner_phase_windows(path)
    if not windows:
        return sessions
    if len(windows) != len(sessions):
        # Something is missing on one side (a crashed export, an unparsed
        # session). Pairing by position would start mislabeling from the first
        # gap onwards, so name nothing.
        return sessions
    for session, (phase, start_ms, end_ms) in zip(sessions, windows):
        if session.phase is None:
            session.phase = phase
        if session.process_wall_ms == 0 and end_ms is not None:
            session.process_wall_ms = end_ms - start_ms
    return sessions


def _detect_format(records: list[tuple[int, dict]]) -> str:
    """Peek at the first few JSON records and return 'opencode' or 'claude'.

    OpenCode traces always contain `step_start` / `step_finish` events.
    Claude traces use `type=assistant` / `type=user` / `type=system`.
    """
    for _, obj in records[:20]:
        typ = obj.get("type", "")
        if typ in ("step_start", "step_finish", "reasoning"):
            return "opencode"
        if typ in ("assistant", "user", "system", "result"):
            return "claude"
    return "claude"


def parse_trace_file(path: str, fmt: str = "auto") -> list[Session]:
    """Top-level entry point: detect the format (unless forced) and parse.

    OpenCode traces may hold JSONL events and export blocks for the same
    session. Priority per session:
      1. Export block in file -> OpenCodeExportParser (data_source="export")
      2. Live `opencode export <sessionID>` -> OpenCodeExportParser (data_source="live-export")
      3. JSONL events -> OpenCodeParser (data_source="jsonl")
    Child exports are attached under their parent's `task` call; only root
    sessions stay top-level.
    """
    if fmt == "auto":
        # Peek at the first JSON records (within the first 200 lines).
        peek_records: list[tuple[int, dict]] = []
        for lineno, obj in _iter_json_lines(path):
            if lineno > 200:
                break
            peek_records.append((lineno, obj))
            if len(peek_records) >= 5:
                break
        fmt = _detect_format(peek_records)

    if fmt == "claude":
        return _apply_runner_phases(path, TraceParser().parse_file(path))

    exports, jsonl_events = _read_mixed_trace(path)
    live_exports = _fetch_live_opencode_exports(jsonl_events, exports)

    # Parse every available export first (in-file ones win over live ones).
    combined_exports: dict[str, dict] = dict(exports)
    export_sources = {sid: "export" for sid in exports}
    for sid, export_json in live_exports.items():
        if sid not in combined_exports:
            combined_exports[sid] = export_json
            export_sources[sid] = "live-export"

    export_parser = OpenCodeExportParser()
    parsed_exports: dict[str, Session] = {}
    for sid, export_json in combined_exports.items():
        session = export_parser.parse_export(export_json)
        session.data_source = export_sources[sid]
        parsed_exports[sid] = session

    child_export_sids = _attach_opencode_child_sessions(combined_exports, parsed_exports)

    # Root sessions, in file order. The export usually names its own stage
    # (OpenCode's agent definitions are harvest-translate/-verify/-conform);
    # anything still unnamed is resolved from the runner's markers below.
    sessions = [
        parsed_exports[sid] for sid in combined_exports
        if sid not in child_export_sids
    ]

    # Then sessions that only exist as JSONL events (no export for that sid).
    jsonl_parser = OpenCodeParser()
    for sid, events in jsonl_events.items():
        if sid not in parsed_exports:
            sessions.append(jsonl_parser._parse_session(sid, events))

    # If we found nothing at all, fall back to the raw JSONL parser.
    if not sessions:
        return jsonl_parser.parse_file(path)

    # Name the stages and attach agent-process wall time from the runner's
    # markers, so stall time between a session's last activity and the
    # process's death (timeout kill) becomes visible.
    return _apply_runner_phases(path, sessions)


# ---------------------------------------------------------------------------
# Session analysis: tree walks, liveness, token/cost aggregates
# ---------------------------------------------------------------------------

def _iter_tool_uses(turns: list[Turn]) -> Iterator[ToolUse]:
    """Every ToolUse in the turn tree, pre-order: each call is yielded before
    the calls of the sub-agent it spawned."""
    for t in turns:
        for tu in t.tool_uses:
            yield tu
            if tu.subagent is not None:
                yield from _iter_tool_uses(tu.subagent.conversation)


def _iter_subagents(turns: list[Turn]) -> Iterator[SubAgent]:
    """Every SubAgent in the turn tree, nested ones included."""
    for tu in _iter_tool_uses(turns):
        if tu.subagent is not None:
            yield tu.subagent


def _iter_agent_calls(
    turns: list[Turn], parent: Optional[SubAgent] = None,
) -> Iterator[tuple[ToolUse, Optional[SubAgent]]]:
    """Every Agent/Task call that launched a sub-agent, nested ones included,
    pre-order (each call right before the calls of the sub-agent it
    launched), with the sub-agent that made the call (None at the top)."""
    for t in turns:
        for tu in t.tool_uses:
            if tu.subagent is None:
                continue
            if tu.name.lower() in _AGENT_TOOLS:
                yield tu, parent
            yield from _iter_agent_calls(tu.subagent.conversation, tu.subagent)


def _find_tool_use_by_id(turns: list[Turn], tool_use_id: str) -> Optional[ToolUse]:
    """Find a tool call by ID, descending into already-linked subagents."""
    return next((tu for tu in _iter_tool_uses(turns) if tu.id == tool_use_id), None)


def count_tools_in_conversation(turns: list[Turn]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for turn in turns:
        for tu in turn.tool_uses:
            counts[tu.name] += 1
    return dict(counts)


def _count_subagents(turns: list[Turn]) -> tuple[int, int]:
    """Count (sync, async) sub-agents recursively across the turn tree."""
    async_ = sum(1 for sa in _iter_subagents(turns) if sa.is_async)
    total = sum(1 for _ in _iter_subagents(turns))
    return total - async_, async_


def _count_frozen_tools(turns: list[Turn]) -> int:
    """Recursively count tool calls frozen mid-flight (never completed)."""
    return sum(1 for tu in _iter_tool_uses(turns) if tu.frozen)


def _session_ended(s: Session) -> bool:
    """
    Whether the process behind this session is known to have finished.

    A Claude stream trace ends with a `result` event; without one the trace
    is either still being written (live visualization of a running session)
    or was killed hard. A sub-agent with status "running" must NOT be
    reported as frozen unless the session actually ended — otherwise every
    in-flight sync sub-agent in a live trace shows up as a false FROZEN.
    Each round of the main agent opens with a `system/init` and has its own
    result, and a round's result can be written while a later round runs
    (Claude Code writes it at once when only a background Bash is left), so
    the session has ended only when every round has its result.

    OpenCode sessions can also be live: live-exports (and JSONL tails) of a
    running session report in-flight tools as status "running" exactly like
    a genuinely frozen one. The reliable end signal is the agent_runner
    phase window: `process_wall_ms` is only set once the trace contains the
    closing "Exporting"/"Appended" runner marker, which a live run has not
    written yet. (Session.result is synthesized for OpenCode and says
    nothing about liveness.)
    """
    if s.agent_type == "claude":
        rounds = sum(1 for m in s.monitoring if m.subtype == "init")
        return s.result is not None and len(s.results) >= rounds
    return bool(s.process_wall_ms)


def _session_duration_ms(s: Session) -> int:
    """The session's duration from its result, 0 without one. One result
    record covers the whole session, unless the main agent waited for
    background tasks after it. With several (one per main-agent round, see
    _merge_results) each covers only its own round. In both cases the
    duration is the wall clock."""
    if s.result is None:
        return 0
    if (len(s.results) > 1 or s.main_idle_ms) and s.wall_clock_ms:
        return s.wall_clock_ms
    return s.result.duration_ms


def _subagent_unfinished(tu: ToolUse) -> bool:
    """A sub-agent dispatch with no completion yet: the export caught the tool
    still running (tu.frozen) or the sub-agent status is stuck at
    running/pending. FROZEN vs in-flight is decided by _session_ended()."""
    return tu.frozen or (
        tu.subagent is not None and tu.subagent.status in ("running", "pending")
    )


_STALL_GAP_MS = 600_000  # ≥10 min between last session activity and process death


def _stall_gap_ms(s: Session) -> int:
    """Dead time between the session's last recorded activity and the agent
    process's end. Nonzero only when agent_runner markers were found and the
    gap exceeds `_STALL_GAP_MS` — the signature of a stalled process that sat
    idle until the harness timeout killed it."""
    if (
        s.process_wall_ms
        and s.wall_clock_ms
        and s.process_wall_ms > s.wall_clock_ms + _STALL_GAP_MS
    ):
        return s.process_wall_ms - s.wall_clock_ms
    return 0


def _sum_subagent_tokens(turns: list[Turn]) -> dict[str, int]:
    """Recursively sum token usage from all sub-agents in a turn tree.

    Returns a dict with keys: input, output, cache_read, cache_write,
    unclassified, output_partial (always 0 here; see _session_token_totals).
    - input/output/cache_read/cache_write: tokens from sub-agents that have per-turn
      breakdown (OpenCode exports).
    - unclassified: flat total_tokens from sub-agents without breakdown (Claude).
    """
    agg = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "unclassified": 0,
           "output_partial": 0}

    for sa in _iter_subagents(turns):
        # Prefer per-turn breakdown from the sub-agent's conversation.
        has_breakdown = False
        for t in sa.conversation:
            if t.usage:
                agg["input"] += t.usage.input_tokens
                agg["output"] += t.usage.output_tokens
                agg["cache_read"] += t.usage.cache_read_tokens
                agg["cache_write"] += t.usage.cache_creation_tokens
                has_breakdown = True

        # If no per-turn breakdown, count as unclassified.
        if not has_breakdown and sa.total_tokens:
            agg["unclassified"] += sa.total_tokens

    return agg


def _session_token_totals(s: Session) -> dict[str, int]:
    """Main-session tokens (from the result event) plus the classified
    sub-agent tokens; same keys as _sum_subagent_tokens, whose `unclassified`
    passes through unchanged.

    Claude Code's `result.modelUsage` is process-wide: it already includes
    every sub-agent — sync, async and workflow alike (main + sync sub-agent
    turns fall short of it by the async/workflow share). It is the whole
    total; adding the sub-agents' turns on top would double-count them, and
    their streamed per-turn output_tokens
    are partial anyway (see _parse_conversation).

    A Claude session with no result yet (live trace, or a killed process)
    falls back to its turns: main + sub-agents. Their input/cache counts are
    real, but the output is only the streamed snapshots (~1% of the truth),
    so `output_partial` is set and the output must not be shown as a number."""
    if s.agent_type == "claude" and s.result is not None:
        tok = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "unclassified": 0,
               "output_partial": 0}
    else:
        tok = _sum_subagent_tokens(s.conversation)
    if s.agent_type == "claude" and s.result is None:
        for t in s.conversation:
            if t.usage:
                tok["input"] += t.usage.input_tokens
                tok["output"] += t.usage.output_tokens
                tok["cache_read"] += t.usage.cache_read_tokens
                tok["cache_write"] += t.usage.cache_creation_tokens
        tok["output_partial"] = 1
    if s.result is not None:
        for mu in s.result.model_usage.values():
            tok["input"] += mu.input_tokens
            tok["output"] += mu.output_tokens
            tok["cache_read"] += mu.cache_read_tokens
            tok["cache_write"] += mu.cache_creation_tokens
    return tok


def _sum_subagent_cost(turns: list[Turn]) -> tuple[float, int]:
    """Recursively sum the separately billed cost of all sub-agents in a turn
    tree. Returns (cost_usd, number of sub-agents that carry a cost).
    Recursive rather than flat over _iter_subagents on purpose: it keeps the
    float summation order, so printed costs never shift in the last digit."""
    cost = 0.0
    count = 0
    for turn in turns:
        for tu in turn.tool_uses:
            sa = tu.subagent
            if sa is None:
                continue
            if sa.cost_usd is not None:
                cost += sa.cost_usd
                count += 1
            child_cost, child_count = _sum_subagent_cost(sa.conversation)
            cost += child_cost
            count += child_count
    return cost, count


def _session_total_cost(s: Session) -> tuple[float, int]:
    """Cost of a session including its separately billed sub-agents.
    Returns (cost_usd, number of sub-agents added to the main cost)."""
    main = s.result.total_cost_usd if s.result else 0.0
    sub_cost, sub_count = _sum_subagent_cost(s.conversation)
    return main + sub_cost, sub_count


def _format_duration(ms: int) -> str:
    if ms <= 0: return "?"
    s = ms // 1000
    if s < 60: return f"{s}s"
    m, s = divmod(s, 60)
    if m < 60: return f"{m}m{s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m"


def _format_compact_int(n: int) -> str:
    if n >= 1_000_000: return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:     return f"{n / 1_000:.1f}k"
    return str(n)


def _format_token_totals(tok: dict[str, int]) -> str:
    if tok.get("output_partial"):
        # Output unknown until the session's result event (Claude, live).
        return (
            f"tok (in={_format_compact_int(tok['input'])} out=n/a until done "
            f"cache_r={_format_compact_int(tok['cache_read'])} "
            f"cache_c={_format_compact_int(tok['cache_write'])})"
        )
    return (
        f"{_format_compact_int(tok['input'] + tok['output'])} new tok "
        f"(in={_format_compact_int(tok['input'])} out={_format_compact_int(tok['output'])} "
        f"cache_r={_format_compact_int(tok['cache_read'])} "
        f"cache_c={_format_compact_int(tok['cache_write'])})"
    )


def _apply_patch_files(patch_text: str) -> list[str]:
    """
    Extract per-file operations from an OpenAI `apply_patch` envelope
    (`*** Add File: p`, `*** Update File: p`, `*** Delete File: p`).
    GPT-family models on OpenCode write files through this tool instead of
    write/edit, so the visualizer must treat it as a write action.
    """
    ops = []
    for line in patch_text.splitlines():
        line = line.strip()
        for marker, tag in (("*** Add File:", "add"),
                            ("*** Update File:", "update"),
                            ("*** Delete File:", "delete")):
            if line.startswith(marker):
                ops.append(f"{tag} {line[len(marker):].strip()}")
    return ops


# ---------------------------------------------------------------------------
# Time attribution: Remote LLM Time vs Local Machine Time
# ---------------------------------------------------------------------------
#
# Every agent (main or sub) is a chain alternating between an LLM interval
# (API request issued → first tool start) and tool intervals. A `task`/`Agent`
# tool is a container whose window is filled by the child's own chain, so it
# is never counted as a leaf tool. Summing over all agents gives *work*
# (parallel siblings count fully, like CPU time across threads); the wall
# clock is the *span*. Only sources with per-step timestamps produce a
# report; otherwise the report is simply omitted (no cell is ever estimated):
#   - OpenCode exports: message/part `time` fields.
#   - Claude Code stream-json with assistant records timestamped per block
#     (see TraceParser._parse_conversation). Traces of an old Claude Code
#     timestamp only user records, so they get no report. Claude does not
#     stream per-turn output tokens or first-token times, so `decode` is
#     never shown for it and `overall` uses the session's result totals.
#     Workflow agents, async sub-agents and nested synchronous sub-agents
#     (a synchronous sub-agent's own sub-agents) leave no per-step records in
#     the Claude stream, only progress snapshots: they are left out of every
#     time cell, `overall` is dropped (its token total would include them),
#     and a warning counts them. A background sub-agent's records are in the
#     stream; the main agent's idle wait between its rounds is in no cell
#     but `main-idle` (see TraceParser._parse_conversation).
#
# Abbreviations printed:
#   wall       root session wall clock
#   llm        Remote LLM Time, Σ over all agents (share of llm+tool)
#   tool       Local Machine Time, Σ leaf tool intervals over all agents
#   work/wall  (llm+tool)/wall — parallel speedup, 1.00x = fully serial.
#              Idle wait of the Claude main agent (main-idle) is not work, so
#              a serial run that waits, for example for a background Bash
#              whose run time is in no cell, is below 1.00x
#   llm-conc   avg: llm / union(LLM intervals) — time-weighted mean number of
#              concurrent LLM calls while at least one is active;
#              peak: the maximum number of concurrent LLM calls
#   overall    Σ generated tokens / Σ LLM interval — tokens over the whole
#              request, first-token latency included
#   decode     Σ generated tokens / Σ decode time over all agents, where decode
#              time runs from the first streamed part to the end of streaming
#              (last part end, or first tool start when the step called tools);
#              token-weighted, so long steps dominate
#   ⚠ untimed  number of sub-agents without step timing (Claude workflow
#              phases / async sub-agents / nested synchronous sub-agents),
#              excluded from all cells above
#   main-idle  Claude only, shown when nonzero: time the main agent sat idle
#              waiting for background tasks or a scheduled wakeup (between
#              its rounds, and after its last round), then the number of
#              rounds that a waker started, when there are any. Idle time is
#              in no other cell.
#   sub        the three longest sub-agents: label, duration, steps, llm share.
#              A background sub-agent's duration runs to its task's end, not
#              to the "launched" reply; "(stopped)" marks one that was
#              stopped before it finished
#
# Generated tokens = output + reasoning as reported by the provider. Their split
# is unreliable (opencode-go sometimes folds reasoning into output), the sum is
# not; `Turn.usage.output_tokens` already holds that sum.

@dataclass
class TimeAttribution:
    wall_ms: int
    llm_ms: int            # L_work
    tool_ms: int           # T_work
    llm_cov_ms: int        # union of LLM intervals
    llm_peak: int          # max number of concurrent LLM calls
    gen_tokens: int        # Σ output(+reasoning) tokens over steps with timing
    decode_ms: int         # Σ decode time (steps with a streaming window)
    decode_tokens: int     # Σ generated tokens of those same steps
    # Wall partition by what is active: "L" only LLM, "T" only tool,
    # "LT" both, "idle" neither. Computed for downstream use, not printed.
    coverage: dict[str, int]
    # (label, duration_ms, steps, llm_ms, tool_ms) for the longest sub-agents.
    top_subagents: list[tuple[str, int, int, int, int]]
    # Sub-agents left out because they have no per-step timing.
    untimed_subagents: int = 0
    # Claude main agent: idle time (Session.main_idle_ms) and woken rounds.
    main_idle_ms: int = 0
    wakes: int = 0


def _union_ms(intervals: list[tuple[int, int]]) -> int:
    total = 0
    cur_a = cur_b = None
    for a, b in sorted(intervals):
        if cur_b is None or a > cur_b:
            if cur_b is not None:
                total += cur_b - cur_a
            cur_a, cur_b = a, b
        else:
            cur_b = max(cur_b, b)
    if cur_b is not None:
        total += cur_b - cur_a
    return total


def _collect_time_intervals(
    turns: list[Turn],
    llm_iv: list[tuple[int, int]],
    tool_iv: list[tuple[int, int]],
    acc: Optional[dict[str, int]] = None,
) -> None:
    """Append the LLM and leaf-tool intervals of `turns` and, recursively, of
    every sub-agent conversation nested under them. When `acc` is given, also
    accumulate generated tokens and decode time (keys: gen_tokens, decode_ms,
    decode_tokens)."""
    for t in turns:
        llm_end = t.llm_end_ms
        if t.start_ms and llm_end > t.start_ms:
            llm_iv.append((t.start_ms, llm_end))
            if acc is not None:
                gen = t.usage.output_tokens if t.usage else 0
                acc["gen_tokens"] = acc.get("gen_tokens", 0) + gen
                if t.first_stream_ms:
                    dec_end = max(t.last_stream_ms, llm_end)
                    dec = dec_end - t.first_stream_ms
                    if dec > 0:
                        acc["decode_ms"] = acc.get("decode_ms", 0) + dec
                        acc["decode_tokens"] = acc.get("decode_tokens", 0) + gen
        for tu in t.tool_uses:
            if tu.subagent is not None:
                _collect_time_intervals(tu.subagent.conversation, llm_iv, tool_iv, acc)
                continue
            if tu.name.lower() in _SUBAGENT_TOOLS:
                continue  # container without a parsed child: not a leaf
            if tu.start_ms and tu.end_ms > tu.start_ms:
                tool_iv.append((tu.start_ms, tu.end_ms))


def _background_end_ms(sa: SubAgent) -> int:
    """End (epoch ms) of a background sub-agent: its task's end time; while
    it still runs, its last recorded step is the end so far. 0 if unknown."""
    return sa.end_ms or max((t.end_ms for t in sa.conversation), default=0)


def _subagent_window(tu: ToolUse) -> tuple[int, int]:
    """(start, end) in epoch ms of the sub-agent that `tu` launched; a value
    is 0 when unknown. A synchronous sub-agent ends with its Agent call's
    result, a background one with its task (_background_end_ms)."""
    sa = tu.subagent
    if sa is not None and sa.background:
        return tu.start_ms, _background_end_ms(sa)
    return tu.start_ms, tu.end_ms


def _time_attribution(s: Session) -> Optional[TimeAttribution]:
    """Return the time attribution for a session, or None when the source
    carries no per-step timing (e.g. a trace of an old Claude Code)."""
    llm_iv: list[tuple[int, int]] = []
    tool_iv: list[tuple[int, int]] = []
    acc: dict[str, int] = {}
    _collect_time_intervals(s.conversation, llm_iv, tool_iv, acc)
    wall = s.wall_clock_ms
    if not wall or not llm_iv:
        return None
    llm_ms = sum(b - a for a, b in llm_iv)
    tool_ms = sum(b - a for a, b in tool_iv)
    llm_cov = _union_ms(llm_iv)

    # Coverage sweep over the wall clock, anchored at the first LLM start.
    w0 = min(a for a, _ in llm_iv)
    w1 = w0 + wall
    events: list[tuple[int, int, int]] = []
    for a, b in llm_iv:
        events.append((a, 1, 0)); events.append((b, -1, 0))
    for a, b in tool_iv:
        events.append((a, 0, 1)); events.append((b, 0, -1))
    coverage: dict[str, int] = {"L": 0, "T": 0, "LT": 0, "idle": 0}
    n_l = n_t = 0
    llm_peak = 0
    prev = w0
    for t, dl, dt in sorted(events):
        t = min(max(t, w0), w1)
        if t > prev:
            key = ("L" if n_l else "") + ("T" if n_t else "")
            coverage[key or "idle"] += t - prev
        prev = t
        n_l += dl
        n_t += dt
        llm_peak = max(llm_peak, n_l)
    coverage["idle"] += max(0, w1 - prev)

    # Longest sub-agents spawned by the main agent (direct children only).
    subs: list[tuple[str, int, int, int, int]] = []
    for t in s.conversation:
        for tu in t.tool_uses:
            start, end = _subagent_window(tu)
            if tu.subagent is None or not start or end <= start:
                continue
            sub_llm: list[tuple[int, int]] = []
            sub_tool: list[tuple[int, int]] = []
            _collect_time_intervals(tu.subagent.conversation, sub_llm, sub_tool)
            label = (tu.subagent.description or "").strip() or f"#{tu.subagent.task_id[-6:]}"
            if tu.subagent.stopped:
                label += " (stopped)"
            subs.append((
                label,
                end - start,
                len(tu.subagent.conversation),
                sum(b - a for a, b in sub_llm),
                sum(b - a for a, b in sub_tool),
            ))
    subs.sort(key=lambda x: -x[1])

    # Synthesized conversations (Claude workflow phases, async sub-agents,
    # nested synchronous sub-agents) carry no timing.
    untimed = sum(1 for sa in _iter_subagents(s.conversation) if sa.is_async)
    gen_tokens = acc.get("gen_tokens", 0)
    if s.agent_type == "claude":
        # The streamed per-turn output_tokens are partial snapshots (≈1% of
        # the real total), so take the session total from the
        # result event, which covers every agent. With untimed agents (or no
        # result yet, i.e. a live trace) that total has no matching LLM time.
        gen_tokens = 0
        if s.result is not None and not untimed:
            gen_tokens = sum(mu.output_tokens for mu in s.result.model_usage.values())

    return TimeAttribution(
        wall_ms=wall, llm_ms=llm_ms, tool_ms=tool_ms, llm_cov_ms=llm_cov,
        llm_peak=llm_peak, coverage=coverage, top_subagents=subs[:3],
        gen_tokens=gen_tokens, decode_ms=acc.get("decode_ms", 0),
        decode_tokens=acc.get("decode_tokens", 0),
        untimed_subagents=untimed,
        main_idle_ms=s.main_idle_ms,
        wakes=sum(1 for t in s.conversation if t.wake is not None),
    )


def _format_time_report(ta: TimeAttribution) -> list[str]:
    """One or two compact lines: totals, then the longest sub-agents."""
    work = ta.llm_ms + ta.tool_ms
    # `key=value` cells separated by " | " so a label cannot be mistaken for
    # belonging to the number on its left.
    cells = [
        f"wall={_format_duration(ta.wall_ms)}",
        f"llm={_format_duration(ta.llm_ms)} ({100 * ta.llm_ms / work:.0f}%)",
        f"tool={_format_duration(ta.tool_ms)} ({100 * ta.tool_ms / work:.0f}%)",
        f"work/wall={work / ta.wall_ms:.2f}x",
        f"llm-conc={ta.llm_ms / ta.llm_cov_ms:.2f}x avg, {ta.llm_peak} peak",
    ]
    if ta.gen_tokens:
        cells.append(f"overall={1000 * ta.gen_tokens / ta.llm_ms:.1f} tok/s")
    if ta.decode_ms and ta.decode_tokens:
        cells.append(f"decode={1000 * ta.decode_tokens / ta.decode_ms:.1f} tok/s")
    if ta.untimed_subagents:
        cells.append(f"⚠ untimed={ta.untimed_subagents} sub-agents without step timing")
    if ta.main_idle_ms:
        cell = f"main-idle={_format_duration(ta.main_idle_ms)}"
        if ta.wakes:
            cell += f" ({ta.wakes} wake{'s' if ta.wakes > 1 else ''})"
        cells.append(cell)
    lines = ["time: " + " | ".join(cells)]
    if ta.top_subagents:
        subs = []
        for label, dur, steps, l_ms, t_ms in ta.top_subagents:
            share = f"llm {100 * l_ms / (l_ms + t_ms):.0f}%" if l_ms + t_ms else "llm n/a"
            subs.append(f"{label}: {_format_duration(dur)}, {steps} steps, {share}")
        lines.append("sub: " + " | ".join(subs))
    return lines


# ---------------------------------------------------------------------------
# Output: session statistics (default)
# ---------------------------------------------------------------------------

def print_session_stats(sessions: list[Session]) -> None:
    print(f"Sessions parsed: {len(sessions)}")
    print()

    for s in sessions:
        r = s.result
        print(f"{'=' * 60}")
        source_hint = f" source={s.data_source}" if s.agent_type == "opencode" else ""
        phase_hint = f"[{s.phase}] " if s.phase else ""
        print(f"Session {phase_hint}({s.agent_type}{source_hint})  id={s.session_id[:8]}...")
        print(f"{'=' * 60}")

        if s.init:
            print(f"  Model:          {s.init.model}")
            print(f"  CC version:     {s.init.claude_code_version}")
            print(f"  Tools available:{len(s.init.tool_names)}")

        main_turns = len(s.conversation)
        main_with_thinking = sum(1 for t in s.conversation if t.thinking_texts)
        main_tool_uses = count_tools_in_conversation(s.conversation)
        agent_calls = [
            tu for t in s.conversation for tu in t.tool_uses
            if tu.name.lower() in _AGENT_TOOLS and tu.subagent is not None
        ]

        print(f"\n  --- Main conversation ---")
        print(f"  Turns (main agent API calls): {main_turns}")
        print(f"  Turns with extended thinking: {main_with_thinking}")
        print(f"  Tool calls by name:           {dict(sorted(main_tool_uses.items()))}")
        print(f"  Agent (sub-agent) calls:      {len(agent_calls)}")

        frozen_tasks = [
            tu for t in s.conversation for tu in t.tool_uses if tu.frozen
        ]
        if frozen_tasks:
            print(f"  ⚠ FROZEN tool calls:          {len(frozen_tasks)} "
                  "(still running when the process ended)")

        stall_ms = _stall_gap_ms(s)
        if stall_ms:
            print(
                f"  ⚠ STALL: no session activity for {_format_duration(stall_ms)} "
                f"before the process ended (process ran "
                f"{_format_duration(s.process_wall_ms)}, session active "
                f"{_format_duration(s.wall_clock_ms)}) — likely stalled until "
                "the harness timeout killed it"
            )

        for ag, parent in _iter_agent_calls(s.conversation):
            st = ag.subagent
            if st:
                sub_turns = len(st.conversation)
                sub_tools = count_tools_in_conversation(st.conversation)
                prog_steps = len(st.progress_snapshots)
                unfinished = ag.frozen or st.status in ("running", "pending")
                if unfinished and _session_ended(s):
                    frozen_note = "  ⚠ FROZEN (never completed; process ended mid-task)"
                elif unfinished:
                    frozen_note = "  ⏳ in progress (live trace — session still running)"
                elif st.stopped:
                    frozen_note = "  ⚠ stopped before it finished"
                else:
                    frozen_note = ""
                nested_note = f" (launched by [{parent.description}])" if parent else ""
                print(f"\n  --- Sub-agent [{st.description}]{nested_note} ---")
                print(f"    task_id:        {st.task_id}")
                if st.background:
                    print("    background:     yes")
                print(f"    status:         {st.status}{frozen_note}")
                print(f"    turns:          {sub_turns}")
                print(f"    tool calls:     {dict(sorted(sub_tools.items()))}")
                print(f"    progress snaps: {prog_steps}")
                print(f"    total_tokens:   {st.total_tokens}")
                print(f"    total_tool_uses:{st.total_tool_uses}")
                print(f"    duration_ms:    {st.duration_ms}")

        monitoring_subtypes: dict[str, int] = defaultdict(int)
        for m in s.monitoring:
            key = f"{m.type}/{m.subtype}" if m.subtype else m.type
            monitoring_subtypes[key] += 1
        print(f"\n  --- Monitoring events ---")
        for k, v in sorted(monitoring_subtypes.items()):
            print(f"    {k}: {v}")

        if r:
            print(f"\n  --- Result ---")
            print(f"    stop_reason:    {r.stop_reason}")
            print(f"    is_error:       {r.is_error}")
            rounds = len(s.results)
            if rounds > 1:
                # One result record per main-agent round (see _merge_results).
                print(f"    num_turns:      {r.num_turns} (sum over {rounds} rounds)")
                print(f"    duration_ms:    {r.duration_ms} (sum over {rounds} rounds: "
                      f"main agent active; wall clock {_format_duration(s.wall_clock_ms)})")
            else:
                print(f"    num_turns:      {r.num_turns}")
                print(f"    duration_ms:    {r.duration_ms}")
            print(f"    total_cost_usd: ${r.total_cost_usd:.4f}")
            all_cost, sub_count = _session_total_cost(s)
            if sub_count:
                tok = _session_token_totals(s)
                print(
                    f"    all sessions:   ${all_cost:.4f} "
                    f"(main + {sub_count} sub-agents), "
                    f"input={tok['input']} output={tok['output']} "
                    f"cache_read={tok['cache_read']}"
                )
            for model, mu in r.model_usage.items():
                print(f"    [{model}]")
                print(f"      input_tokens:  {mu.input_tokens}")
                if mu.reasoning_tokens:
                    print(
                        f"      output_tokens: {mu.output_tokens} "
                        f"(incl. {mu.reasoning_tokens} reasoning)"
                    )
                else:
                    print(f"      output_tokens: {mu.output_tokens}")
                print(f"      cache_read:    {mu.cache_read_tokens}")
                print(f"      cache_create:  {mu.cache_creation_tokens}")
                print(f"      cost_usd:      ${mu.cost_usd:.4f}")

        ta = _time_attribution(s)
        if ta is not None:
            print(f"\n  --- Time (remote LLM vs local tools) ---")
            for line in _format_time_report(ta):
                print(f"    {line}")
        print()


# ---------------------------------------------------------------------------
# Output: readable transcript (-r)
# ---------------------------------------------------------------------------

def _truncate(text: str, max_len: int = 30000) -> str:
    text = text.strip()
    if len(text) <= max_len:
        return text
    return text[:max_len] + f"  …[+{len(text) - max_len} chars]"


def _fmt_tool_input(name: str, inp: dict) -> str:
    """Format tool input as a compact one-or-few-liner."""
    name_lower = name.lower()
    if not isinstance(inp, dict):
        return str(inp)[:200]
    if name_lower == "apply_patch":
        patch = inp.get("patchText", inp.get("patch", "")) or ""
        ops = _apply_patch_files(patch)
        files = "; ".join(ops) if ops else "(no file headers in patch)"
        return f"{files}  ({len(patch)} chars)"
    if name_lower == "bash":
        cmd = inp.get("command", inp.get("input", "")).strip().replace("\n", " ↵ ")
        desc = inp.get("description", "")
        if desc:
            return f"[{desc}]\n         $ {_truncate(cmd)}"
        return f"$ {_truncate(cmd)}"
    if name_lower in ("read", "write", "edit"):
        path = inp.get("file_path", inp.get("filePath", inp.get("path", "")))
        extra = ""
        if name_lower == "write":
            content = inp.get("content", "")
            extra = f"  ({len(content)} chars)"
        elif name_lower == "edit":
            old = inp.get("old_string", inp.get("oldString", ""))[:60].replace("\n", "↵")
            new = inp.get("new_string", inp.get("newString", ""))[:60].replace("\n", "↵")
            extra = f"\n         - {old!r}\n         + {new!r}"
        return f"{path}{extra}"
    if name_lower in _AGENT_TOOLS:
        desc = inp.get("description", "")
        sub_type = inp.get("subagent_type", "")
        prompt_preview = _truncate(inp.get("prompt", ""))
        return f"[{sub_type}] {desc}\n         prompt: {prompt_preview}"
    # Generic fallback
    parts = []
    for k, v in inp.items():
        v_str = str(v).replace("\n", "↵")
        parts.append(f"{k}={_truncate(v_str)}")
    return "  ".join(parts)


def _fmt_turns(turns: list[Turn], out: list[str], indent: str = "") -> None:
    """Append formatted turn lines into `out` (a list[str] for efficient joining)."""
    for turn in turns:
        if turn.wake is not None:
            idle = f" after {_format_duration(turn.wake.idle_ms)} idle" if turn.wake.idle_ms else ""
            out.append(f"{indent}⏰ New round{idle}, woken by {turn.wake.describe()}")
            out.append("")
        out.append(f"{indent}┌─ Turn {turn.turn_index} {'─' * max(0, 60 - len(indent) - 10)}")

        # Thinking blocks
        for thinking in turn.thinking_texts:
            preview = _truncate(thinking)
            out.append(f"{indent}│  💭 Thinking: ({len(thinking)} chars)")
            for line in preview.splitlines():
                out.append(f"{indent}│     {line}")

        # Text blocks
        for text in turn.texts:
            out.append(f"{indent}│  💬 {_truncate(text)}")

        # Tool calls
        for tu in turn.tool_uses:
            is_agent = tu.name.lower() in _AGENT_TOOLS
            icon = "🤖" if is_agent else "🔧"
            fmt_input = _fmt_tool_input(tu.name, tu.input)
            input_lines = fmt_input.splitlines()
            # Interrupted/aborted tool calls (a killed session leaves
            # `tool:"unknown"` stubs with `input:{}`) format to an empty
            # string, so `input_lines` can be empty — guard the head access.
            head = input_lines[0] if input_lines else ""
            out.append(f"{indent}│  {icon} Tool: {tu.name}  {head}")
            for extra_line in input_lines[1:]:
                out.append(f"{indent}│     {extra_line}")

            # Sub-agent: recurse with deeper indentation
            if is_agent and tu.subagent:
                sa = tu.subagent
                out.append(f"{indent}│  ╔═ Sub-agent [{sa.description}] ({'─'*20})")
                out.append(f"{indent}│  ║  task_id: {sa.task_id}  status: {sa.status}")
                _fmt_turns(sa.conversation, out, indent=indent + "│  ║  ")
                end_word = "stopped before it finished" if sa.stopped else "done"
                out.append(
                    f"{indent}│  ╚═ Sub-agent {end_word}  "
                    f"tokens={sa.total_tokens}  tools={sa.total_tool_uses}  "
                    f"duration={sa.duration_ms}ms"
                )

            # Tool result (after sub-agent block when applicable)
            if tu.result:
                result_text = _truncate(tu.result.content)
                err_tag = " [ERROR]" if tu.result.is_error else ""
                out.append(f"{indent}│  📥 Result{err_tag}: ({len(tu.result.content)} chars)")
                for line in result_text.splitlines():
                    out.append(f"{indent}│     {line}")

        out.append(f"{indent}└{'─' * max(0, 62 - len(indent))}")
        out.append("")


def build_readable_history(sessions: list[Session]) -> str:
    """
    Build a human-readable narrative of the full agent execution.
    Returns a single string. Uses list accumulation + join for efficiency
    since the output can be very large (multiple MB).
    """
    out: list[str] = []
    total = len(sessions)

    for idx, s in enumerate(sessions, 1):
        r = s.result
        duration_s = f"{_session_duration_ms(s) / 1000:.1f}s" if r else "?"
        cost = f"${r.total_cost_usd:.4f}" if r else "?"
        all_cost, sub_count = _session_total_cost(s)
        header_cost = (
            f"${all_cost:.4f} (main {cost} + {sub_count} sub-agents)"
            if sub_count
            else cost
        )

        out.append("")
        out.append("=" * 70)
        heading = f"  Session {idx}/{total}"
        if s.phase:
            heading += f" — {s.phase.upper()}"
        out.append(heading)
        out.append(
            f"  model: {s.init.model if s.init else '?'}  "
            f"duration: {duration_s}  cost: {header_cost}"
        )
        ta = _time_attribution(s)
        if ta is not None:
            for line in _format_time_report(ta):
                out.append(f"  {line}")
        out.append("=" * 70)
        out.append("")

        # Surface rate-limit events
        for m in s.monitoring:
            if m.type == "rate_limit_event" or m.subtype == "rate_limit_event":
                info = m.raw.get("rate_limit_info", {})
                out.append(
                    f"  ⚠️  Rate limit: status={info.get('status')}  "
                    f"type={info.get('rateLimitType')}"
                )

        out.append("")
        _fmt_turns(s.conversation, out)

        if r:
            out.append(
                f"  ✅ Session ended: {r.stop_reason}  "
                f"turns={r.num_turns}  cost={cost}"
            )
            for model, mu in r.model_usage.items():
                short = model.split("-")[1] if "-" in model else model
                out.append(
                    f"     [{short}] in={mu.input_tokens} out={mu.output_tokens}  "
                    f"cache_read={mu.cache_read_tokens}  ${mu.cost_usd:.4f}"
                )
        out.append("")

    return "\n".join(out)


# ---------------------------------------------------------------------------
# Output: file I/O report (-f)
# ---------------------------------------------------------------------------

# The run directory <dir>/.tmpXXXXXX/ (tempfile's name: .tmp and 6 random characters), with
# <dir> anywhere. Not anchored; it ends at the first such directory.
_RUN_DIR = r'/(?:[^/\s\'"]+/)*?\.tmp\w{6}/'


def _normalize_io_path(path: str) -> str:
    """Normalize the run's temp directory paths to a relative form. The run directory is
    <dir>/.tmpXXX/ with <dir> /tmp before 2026-10-15 and /var/tmp (or $TMPDIR) after. Its
    working directory (<dir>/.tmpXXX/workspace/, before 2026-10 translated_rust/) becomes
    nothing, and the directories that its links inputs/ and shared/ point to
    (<dir>/.tmpXXX/inputs/, <dir>/.tmpXXX/shared/) become inputs/ and shared/. Traces of
    mid-October 2026 have <dir>/.tmpXXX/read_only/c_src/ (to c_src/) and
    <dir>/.tmpXXX/{read_only,scratch}/. The agent's TMPDIR <dir>/.tmpXXX/tmp/ becomes tmp/."""
    path = re.sub('^' + _RUN_DIR + r'(?:translated_rust|workspace)/', '', path)
    path = re.sub('^' + _RUN_DIR + r'read_only/c_src/', 'c_src/', path)
    path = re.sub('^' + _RUN_DIR + r'(inputs|shared|read_only|scratch|tmp)/', r'\1/', path)
    path = re.sub(r'^\./', '', path)
    return path.strip()


def _extract_bash_files(cmd: str) -> list[str]:
    """Extract file paths referenced in a Bash command."""
    files = set()
    for m in re.finditer(r'(?:c_src|src)/[\w./-]+\.(?:c|h|rs|toml)', cmd):
        files.add(m.group(0))
    for m in re.finditer(_RUN_DIR + r'(?:translated_rust|workspace)/([\w./-]+\.(?:c|h|rs|toml))', cmd):
        files.add(m.group(1))
    return list(files)


def _estimate_read_bytes(offset: int, limit: int) -> int:
    return max(0, (limit - offset + 1)) * 80


def _flatten_tool_uses(sessions: list[Session]) -> Iterator[tuple[str, ToolUse]]:
    """Yield (session_id, ToolUse) recursively including sub-agents. A
    sub-agent's calls are keyed by its task_id. Sub-agents are visited from a
    LIFO stack after their parent's calls, which fixes the report's op order."""
    stack: list[tuple[str, Session]] = [(s.session_id, s) for s in sessions]
    while stack:
        sid, sess = stack.pop()
        for turn in sess.conversation:
            for tu in turn.tool_uses:
                yield (sid, tu)
                if tu.subagent is not None:
                    stack.append((tu.subagent.task_id or sid, tu.subagent))


def generate_file_io_report(sessions: list[Session]) -> dict:
    """Return structured dict of per-file I/O patterns."""
    file_ops: dict[str, list[dict]] = defaultdict(list)

    for sid, tu in _flatten_tool_uses(sessions):
        inp = tu.input if isinstance(tu.input, dict) else {}
        ts = ''  # the IR carries no per-call timestamp; kept for the report schema

        name_lower = tu.name.lower()
        if name_lower == 'read':
            fp = inp.get('file_path', inp.get('filePath', ''))
            if not fp:
                continue
            np = _normalize_io_path(fp)
            offset = inp.get('offset', 1)
            limit = inp.get('limit', 500)
            if isinstance(offset, list): offset = offset[0] if offset else 1
            if isinstance(limit, list): limit = limit[0] if limit else 500
            if not isinstance(offset, int): offset = 1
            if not isinstance(limit, int): limit = 500
            file_ops[np].append({
                'op': 'read', 'session': sid, 'ts': ts,
                'bytes': _estimate_read_bytes(offset, limit),
                'offset': offset, 'limit': limit,
            })

        elif name_lower == 'write':
            fp = inp.get('file_path', inp.get('filePath', ''))
            if not fp:
                continue
            np = _normalize_io_path(fp)
            clen = len(inp.get('content', '')) if isinstance(inp.get('content', ''), str) else 0
            file_ops[np].append({
                'op': 'write', 'session': sid, 'ts': ts, 'bytes': clen,
            })

        elif name_lower == 'edit':
            fp = inp.get('file_path', inp.get('filePath', ''))
            if not fp:
                continue
            np = _normalize_io_path(fp)
            old_l = len(inp.get('old_string', inp.get('oldString', ''))) if isinstance(inp.get('old_string', inp.get('oldString', '')), str) else 0
            new_l = len(inp.get('new_string', inp.get('newString', ''))) if isinstance(inp.get('new_string', inp.get('newString', '')), str) else 0
            file_ops[np].append({
                'op': 'edit', 'session': sid, 'ts': ts,
                'old_len': old_l, 'new_len': new_l,
            })

        elif name_lower == 'bash':
            cmd = inp.get('command', '')
            for fp in _extract_bash_files(cmd):
                np = _normalize_io_path(fp)
                file_ops[np].append({
                    'op': 'bash_ref', 'session': sid, 'ts': ts,
                    'cmd': cmd[:200],
                })

    files = {}
    for fp in sorted(file_ops.keys()):
        ops = file_ops[fp]
        reads = [o for o in ops if o['op'] == 'read']
        writes = [o for o in ops if o['op'] == 'write']
        edits = [o for o in ops if o['op'] == 'edit']
        bash_refs = [o for o in ops if o['op'] == 'bash_ref']
        files[fp] = {
            'read_count': len(reads),
            'write_count': len(writes),
            'edit_count': len(edits),
            'bash_ref_count': len(bash_refs),
            'total_read_bytes': sum(o.get('bytes', 0) for o in reads),
            'total_write_bytes': sum(o.get('bytes', 0) for o in writes),
            'sessions': sorted(set(o['session'][:8] for o in ops)),
            'ops': ops,
        }

    return {
        'files': files,
        'summary': {
            'total_files': len(files),
            'total_read_bytes': sum(f['total_read_bytes'] for f in files.values()),
            'total_write_bytes': sum(f['total_write_bytes'] for f in files.values()),
            'total_reads': sum(f['read_count'] for f in files.values()),
            'total_writes': sum(f['write_count'] for f in files.values()),
            'total_edits': sum(f['edit_count'] for f in files.values()),
            'total_bash_refs': sum(f['bash_ref_count'] for f in files.values()),
        },
    }


# ---------------------------------------------------------------------------
# Output: SVG timeline (-v)
#
# Each turn becomes one horizontal bar. The bar is split into colored
# segments, one per operation, in execution order. Segment width is
# proportional to the character count that flowed through that operation:
#
#   read  — content read INTO context (tool_result of Read/Glob/Grep,
#           or Bash commands like cat/ls/grep that pull data in)
#   output — model output (thinking blocks + assistant text)
#   write — content the agent produced (Write content, Edit new_string,
#           Bash redirects/sed -i)
#   exec  — execution of a program (cargo/cmake/make/gcc/python/./bin/...)
#           sized by tool_result length (the output that re-entered context)
#   sub-agent — a sub-agent dispatch, sized by its returned result; the
#           sub-agent's own turns follow as indented rows with a guide line
#   other — anything we couldn't classify
#
# Synthesized turns (async sub-agents, workflow phases) have no content, so
# their segments are sized by `size_override` (a token delta) instead.
#
# Bar TOTAL width is normalized to the longest turn in the trace, so a
# row that fills the whole strip = the heaviest turn; short rows = short
# turns. Hover any segment to see the full command/preview as a tooltip.
# ---------------------------------------------------------------------------

CAT_READ, CAT_OUTPUT, CAT_WRITE, CAT_EXEC, CAT_SUBAGENT, CAT_OTHER = (
    "read", "output", "write", "exec", "sub-agent", "other",
)

CAT_COLORS = {
    CAT_READ:     "#85c955",   # green
    CAT_OUTPUT:   "#5b9bd5",   # blue
    CAT_WRITE:    "#e8a020",   # amber
    CAT_EXEC:     "#e05050",   # red
    CAT_SUBAGENT: "#9b80c8",   # purple-grey
    CAT_OTHER:    "#555555",   # dark grey
}

# Dark theme palette
_BG          = "#1e1e1e"
_ROW_ALT     = "#252525"
_TEXT        = "#cccccc"
_TEXT_DIM    = "#888888"
_GRID        = "#333333"
_TITLE       = "#e0e0e0"

# Bash command classification by leading word.
_READ_CMDS = {
    # Real shell commands
    "ls", "cat", "head", "tail", "find", "grep", "rg", "wc", "file",
    "stat", "du", "pwd", "which", "tree", "diff", "less", "more",
    "nm", "objdump", "readelf", "strings", "od", "xxd", "awk", "sed",
    "jq", "column", "sort", "uniq", "cut", "tr",
    "ps", "pgrep", "pidof", "ldd", "ldconfig",
    "echo", "printf",
    # English-verb intent (used by async sub-agent progress descriptions
    # that carry a prose summary instead of an actual shell command).
    "list", "show", "view", "check", "verify", "search", "count",
    "look", "examine", "read", "inspect", "scan", "lookup",
}
_WRITE_CMDS = {
    "cp", "mv", "mkdir", "touch", "rm", "rmdir", "ln", "chmod", "chown",
    "patch", "tar", "unzip", "zip",
    # English-verb intent
    "create", "delete", "remove", "write", "save", "make_dir", "rename",
}
_EXEC_CMDS = {
    "cargo", "cmake", "make", "ninja", "gcc", "clang", "g++", "clang++",
    "rustc", "rustfmt", "clippy", "go", "python", "python3", "node",
    "npm", "yarn", "pnpm",
    "ctest", "bear", "opt", "llvm-link", "llc", "ld", "ar",
    "bash", "sh", "zsh", "fish",
    # English-verb intent
    "compile", "build", "test", "run",
}


def _peel_bash(cmd: str) -> str:
    """Strip wrapper prefixes / loop scaffolding and return a simple head command.

    Handles: set -..., timeout, cd X (&&|newline), env, leading comments,
    backslash line-continuation, bare VAR=value assignments, echo "..." &&,
    and for/while/until ...; do BODY; done (returns BODY's head)."""
    cmd = cmd.strip()
    while True:
        new_cmd = cmd
        # Leading comment lines: "# foo\n..."
        new_cmd = re.sub(r"^#[^\n]*\n+", "", new_cmd)
        # Backslash line-continuation at start: "\\\n cmd"
        new_cmd = re.sub(r"^\\\s*\n+", "", new_cmd)
        # set -e; / set -o pipefail; / etc
        new_cmd = re.sub(r"^set\s+-\S+(\s+\S+)*\s*;\s*", "", new_cmd)
        # timeout NN
        new_cmd = re.sub(r"^timeout\s+\S+\s+", "", new_cmd)
        # cd X (followed by &&, ;, or newline)
        new_cmd = re.sub(r"^cd\s+\S+\s*(?:&&|;|\n)\s*", "", new_cmd)
        # env VAR=val ...
        new_cmd = re.sub(r"^env\s+(?:\w+=\S+\s+)+", "", new_cmd)
        # Bare VAR=val assignments (one or more), incl. VAR=$(...) and VAR="..."
        # Stops at the first token that isn't an assignment. Uses [\s\S] inside
        # $(...) and quoted strings so multiline values are handled. Trailing
        # separator can be whitespace or `;`.
        new_cmd = re.sub(
            r"""^(?:\w+=(?:"[^"]*"|'[^']*'|\$\([\s\S]*?\)|[^\s$"'(]\S*)[;\s]+)+""",
            "", new_cmd,
        )
        # echo "..." &&  (a "report header" before the real cmd)
        new_cmd = re.sub(
            r"""^echo\s+(?:"[^"]*"|'[^']*'|\S+)\s*&&\s*""",
            "", new_cmd,
        )
        new_cmd = new_cmd.lstrip()
        if new_cmd == cmd:
            break
        cmd = new_cmd

    # for/while/until ... do BODY; done — recurse into BODY
    m = re.match(
        r"^(?:for|while|until)\b.*?\bdo\s+(.+?)(?:;\s*done\b.*)?$",
        cmd, re.DOTALL,
    )
    if m:
        body = m.group(1).strip()
        if body and body != cmd:
            return _peel_bash(body)

    # if COND; then BODY; (else ...;)? fi — recurse into BODY
    m = re.match(
        r"^if\b.*?;\s*then\s+(.+?)(?:;\s*(?:elif|else|fi)\b.*)?$",
        cmd, re.DOTALL,
    )
    if m:
        body = m.group(1).strip()
        if body and body != cmd:
            return _peel_bash(body)

    # Split on first command separator (newline, |, ;, &&, ||).
    parts = re.split(r"[\|;\n]|&&|\|\|", cmd, maxsplit=1)
    return parts[0].strip()


def _classify_bash(cmd: str) -> str:
    """Classify a bash command by its primary purpose.

    Also handles English-prose descriptions emitted by async sub-agent
    progress events (e.g. "Check compilation", "List source files") by
    matching a lowercased leading verb against the same category sets."""
    # Write detection: redirect, tee, sed -i anywhere in the line.
    if (re.search(r"(^|\s)>>?\s", cmd)
            or re.search(r"\btee\s", cmd)
            or re.search(r"\bsed\s+-i\b", cmd)):
        return CAT_WRITE

    head = _peel_bash(cmd)
    if not head:
        return CAT_OTHER
    tokens = head.split()
    first = tokens[0] if tokens else ""
    first_lc = first.lower()

    if first.startswith(("./", "/", "../")):
        return CAT_EXEC
    # Lowercase comparison so English-verb prose ("Check ...", "List ...")
    # still matches. Real shell commands are already lowercase, so this
    # doesn't change their classification.
    if first_lc in _READ_CMDS:
        return CAT_READ
    if first_lc in _WRITE_CMDS:
        return CAT_WRITE
    if first_lc in _EXEC_CMDS:
        return CAT_EXEC
    return CAT_OTHER


def _classify_tool(tu: ToolUse) -> str:
    name_lower = tu.name.lower()
    if name_lower in ("read", "glob", "grep"):
        return CAT_READ
    if name_lower in ("write", "edit", "notebookedit", "apply_patch"):
        return CAT_WRITE
    if name_lower == "bash":
        cmd = tu.input.get("command", "") if isinstance(tu.input, dict) else ""
        return _classify_bash(cmd)
    if name_lower in _SUBAGENT_TOOLS:
        return CAT_SUBAGENT
    return CAT_OTHER


def _tool_size(tu: ToolUse) -> int:
    """Visualization weight for a tool use, in characters."""
    if tu.size_override is not None:
        return tu.size_override
    name_lower = tu.name.lower()
    if name_lower == "write":
        return len(tu.input.get("content", "")) if isinstance(tu.input, dict) else 0
    if name_lower == "edit":
        return len(tu.input.get("new_string", "")) if isinstance(tu.input, dict) else 0
    if name_lower == "apply_patch":
        # Weight by the patch body; a few events carry an empty patchText
        # (observed for PLAN.md updates), fall back to the result size.
        patch = tu.input.get("patchText", "") if isinstance(tu.input, dict) else ""
        if patch:
            return len(patch)
    # All others: characters that came back into context.
    return len(tu.result.content) if tu.result else 0


def _output_size(turn: Turn) -> int:
    return sum(
        len(b.thinking or "") if b.type == "thinking" else len(b.text or "")
        for b in turn.content_blocks
        if b.type in ("thinking", "text")
    )


@dataclass
class _Segment:
    category: str
    size: int
    tooltip: str
    # Unit of `size`: characters, except for synthesized ToolUses (async
    # sub-agent / workflow steps), whose size is a context-token delta.
    unit: str = "chars"
    tool_use_id: str = ""  # the ToolUse of a tool segment; empty for output

PREVIEW_SIZE = 400  # chars of tool input/result to show in tooltip


# Height of the title row above each sub-agent of a batch, and of the gap
# above that title.
_HEADER_ROW_H = 13
_SIBLING_GAP_H = 6


def _subagent_title(tu: ToolUse) -> str:
    """Short title of a sub-agent dispatch: its description, else the
    first line of its prompt."""
    desc, prompt_preview, _ = _task_previews(tu)
    title = (desc or prompt_preview).strip()
    return title if len(title) <= 80 else title[:79] + "…"


def _task_previews(tu: ToolUse) -> tuple[str, str, str]:
    """(description, prompt preview, result preview) of a sub-agent dispatch,
    for tooltips. A Workflow call's input has only "script"; fall back to its
    SubAgent's description and prompt."""
    inp = tu.input if isinstance(tu.input, dict) else {}
    desc = inp.get("description", "")
    prompt_text = inp.get("prompt", "")
    if tu.subagent:
        desc = desc or tu.subagent.description or ""
        prompt_text = prompt_text or tu.subagent.prompt or ""
    prompt_preview = prompt_text[:PREVIEW_SIZE].replace("\n", " ") if prompt_text else ""
    result_preview = (tu.result.content[:PREVIEW_SIZE] if tu.result else "").replace("\n", " ")
    return desc, prompt_preview, result_preview


def _segment_turn(turn: Turn) -> list[_Segment]:
    """Break a turn into ordered segments; model output first, then tool ops."""
    segs: list[_Segment] = []

    output_size = _output_size(turn)
    if output_size > 0:
        previews: list[str] = []
        for b in turn.content_blocks:
            if b.type == "thinking" and b.thinking:
                previews.append("💭 " + b.thinking[:200].replace("\n", " "))
            elif b.type == "text" and b.text:
                previews.append("💬 " + b.text[:200].replace("\n", " "))
        tip = "\n".join(previews[:4]) if previews else f"output ({output_size})"
        segs.append(_Segment(CAT_OUTPUT, output_size, tip))

    for tu in turn.tool_uses:
        size = _tool_size(tu)
        if size <= 0:
            continue
        cat = _classify_tool(tu)
        inp = tu.input if isinstance(tu.input, dict) else {}
        # For synthesized async-sub-agent ToolUses the only input we have is
        # `description` (lifted from a task_progress snapshot). Use it as a
        # universal fallback when the usual fields aren't present.
        desc_fallback = inp.get("description", "")
        name_lower = tu.name.lower()
        if name_lower == "bash":
            cmd = inp.get("command", "")
            tip = f"$ {cmd[:400]}" if cmd else f"Bash: {desc_fallback}"
        elif name_lower in ("read", "glob", "grep"):
            target = (
                inp.get("file_path") or inp.get("filePath")
                or inp.get("pattern", "") or desc_fallback
            )
            tip = f"{tu.name}: {target}"
        elif name_lower in ("write", "edit"):
            target = inp.get("file_path") or inp.get("filePath") or desc_fallback
            tip = f"{tu.name}: {target}"
        elif name_lower == "apply_patch":
            ops = _apply_patch_files(inp.get("patchText", ""))
            target = "; ".join(ops) or desc_fallback
            tip = f"{tu.name}: {target}"
        elif name_lower in _SUBAGENT_TOOLS:
            desc, prompt_preview, result_preview = _task_previews(tu)
            frozen_note = "⚠ FROZEN — never completed\n" if tu.frozen else ""
            tip = f"{frozen_note}[task] {desc}\n[prompt] {prompt_preview}\n[result] {result_preview}"
        else:
            tip = f"{tu.name}: {desc_fallback}" if desc_fallback else tu.name
        unit = "tok" if tu.size_override is not None else "chars"
        segs.append(_Segment(cat, size, tip, unit, tu.id))

    return segs


@dataclass
class _Row:
    """One line in the SVG timeline. Either a turn (segments; `wake` set on
    the first turn of a woken round of the main agent), a context
    compaction divider (compact set), a blank spacer (spacer=True; with
    `header` set, the title line above one sub-agent of a batch), or a
    session summary banner (summary_text set).
    `height` overrides the default row height."""
    label: str
    depth: int
    segments: list[_Segment] = field(default_factory=list)
    compact: Optional[CompactEvent] = None
    wake: Optional[WakeEvent] = None
    # Description of the only sub-agent the turn dispatched, shown after
    # the bar. A turn that dispatches several gets a `header` row per
    # sub-agent instead.
    dispatch_note: str = ""
    header: str = ""
    # tool_use_id of the sub-agent that `dispatch_note` or `header` names.
    title_tool_use_id: str = ""
    spacer: bool = False
    height: Optional[int] = None
    summary_text: Optional[str] = None
    # A continuation line under the session banner (time report): same band,
    # regular weight instead of bold.
    summary_minor: bool = False


@dataclass
class _Group:
    """A contiguous span of rows belonging to one sub-agent dispatch.
    Rendered as a thin vertical guide line in the indent gutter so siblings
    are visually grouped. Async sub-agents draw the line dashed because the
    row order is approximate (synthesized from progress snapshots)."""
    depth: int       # depth of the sub-agent's own rows (parent_depth + 1)
    start_idx: int   # first row index belonging to this sub-agent (inclusive)
    end_idx: int     # last row index (inclusive)
    tool_use: Optional[ToolUse] = None  # the parent's Agent ToolUse that spawned this group
    is_async: bool = False
    session_ended: bool = True  # False for a live trace (no result event yet)


def _count_live_subagents(sessions: list[Session]) -> int:
    """
    Count sub-agents still in flight in live OpenCode sessions.

    Only OpenCode counts: its sub-agents are opaque in the parent's JSONL, so
    the trace file does not grow while one runs, yet a re-parse pulls fresh
    child sessions via live-export. Claude sub-agents stream into the trace
    itself, so the trace mtime already drives re-rendering. Written into the
    SVG as a marker so visualize_all.py can re-render such traces on a timer.
    """
    return sum(
        1
        for s in sessions
        if s.agent_type == "opencode" and not _session_ended(s)
        for tu in _iter_tool_uses(s.conversation)
        if tu.name.lower() in _SUBAGENT_TOOLS and _subagent_unfinished(tu)
    )


def _flatten_rows(sessions: list[Session]) -> tuple[list[_Row], list[_Group]]:
    """
    Flatten sessions + sub-agents into renderable rows.

    Sub-agent turns are emitted immediately after the parent turn that
    spawned them, with depth = parent_depth + 1, so the SVG renderer can
    indent them visually. Top-level `compact_boundary` events are inserted
    between the turns they fall between.

    Also returns a list of `_Group` markers, one per sub-agent dispatch,
    so the renderer can draw a vertical guide line spanning each group.
    """
    rows: list[_Row] = []
    groups: list[_Group] = []

    def emit(turns: list[Turn], prefix: str, depth: int,
             compacts_by_after: dict[int, list[CompactEvent]],
             session_ended: bool) -> None:
        # Compaction can occur before any turn was issued (rare).
        for ev in compacts_by_after.get(0, []):
            rows.append(_Row(label="", depth=depth, compact=ev))

        for t in turns:
            label = f"{prefix}T{t.turn_index}"
            # Number sub-agents within this turn so labels disambiguate them.
            # A turn can issue several Agent calls (true parallel via multiple
            # tool_use blocks in one message); without numbering, every
            # sub-agent's "T1" looks identical to every other sub-agent's "T1".
            subs = [
                tu for tu in t.tool_uses
                if tu.name.lower() in _SUBAGENT_TOOLS and tu.subagent is not None
            ]
            # The title of a sub-agent goes after the bar of the dispatching
            # turn when it is the only one, else on a header row above it.
            rows.append(_Row(
                label=label, depth=depth, segments=_segment_turn(t), wake=t.wake,
                dispatch_note=_subagent_title(subs[0]) if len(subs) == 1 else "",
                title_tool_use_id=subs[0].id if len(subs) == 1 else "",
            ))
            for sub_idx, tu in enumerate(subs, 1):
                sub_prefix = f"{prefix}T{t.turn_index}/A{sub_idx}:"
                if len(subs) > 1:
                    # A thin gap above the title separates this sub-agent
                    # from the row above (the dispatching turn or the
                    # previous sibling); the title stays close to its rows.
                    rows.append(_Row(
                        label="", depth=depth + 1, spacer=True, height=_SIBLING_GAP_H,
                    ))
                    rows.append(_Row(
                        label="", depth=depth + 1, spacer=True,
                        height=_HEADER_ROW_H, header=_subagent_title(tu),
                        title_tool_use_id=tu.id,
                    ))
                grp_start = len(rows)
                sub_compacts: dict[int, list[CompactEvent]] = defaultdict(list)
                for ev in tu.subagent.compact_events:
                    sub_compacts[ev.after_turn_index].append(ev)
                emit(tu.subagent.conversation, sub_prefix, depth + 1,
                     sub_compacts, session_ended)
                grp_end = len(rows) - 1
                if grp_end >= grp_start:
                    groups.append(_Group(
                        depth=depth + 1,
                        start_idx=grp_start, end_idx=grp_end,
                        tool_use=tu,
                        is_async=tu.subagent.is_async,
                        session_ended=session_ended,
                    ))
            for ev in compacts_by_after.get(t.turn_index, []):
                rows.append(_Row(label="", depth=depth, compact=ev))

    for s_idx, s in enumerate(sessions, 1):
        # Full-height blank row between sessions, so the visual transition
        # from translation → verification is unmistakable.
        if s_idx > 1:
            rows.append(_Row(label="", depth=0, spacer=True))
        prefix = f"S{s_idx}." if len(sessions) > 1 else ""
        # Bucket compacts by the main turn they follow.
        by_after: dict[int, list[CompactEvent]] = defaultdict(list)
        for ev in s.compact_events:
            by_after[ev.after_turn_index].append(ev)
        emit(s.conversation, prefix, 0, by_after, _session_ended(s))
        # Append a summary banner at the end of this session, followed by the
        # compact time report when the source carries per-step timing.
        rows.append(_Row(
            label="", depth=0, summary_text=_format_session_summary(s, s_idx),
        ))
        ta = _time_attribution(s)
        if ta is not None:
            for line in _format_time_report(ta):
                rows.append(_Row(
                    label="", depth=0, summary_text=line, summary_minor=True,
                ))

    return rows, groups


def _format_cost_label(s: Session, unclassified_tok: int) -> str:
    """SVG cost label: the total over the main session and its separately
    billed sub-agents, or the main cost marked as such when sub-agent cost is
    not in the trace."""
    total, sub_count = _session_total_cost(s)
    if total <= 0:
        return ""
    label = f"${total:.2f}"
    if sub_count:
        label += f" (main + {sub_count} sub-agents)"
    elif unclassified_tok > 0:
        label += " (main only)"
    return label


def _format_session_summary(s: Session, s_idx: int) -> str:
    parts = [f"S{s_idx} {s.phase}:" if s.phase else f"S{s_idx}:"]
    r = s.result
    if s.agent_type == "opencode":
        parts.append(f"[{s.data_source}]")
    parts.append(f"{len(s.conversation)} turns")
    sync_n, async_n = _count_subagents(s.conversation)
    if sync_n or async_n:
        if async_n:
            parts.append(f"{sync_n + async_n} sub-agents ({async_n} async)")
        else:
            parts.append(f"{sync_n} sub-agents")
    if s.compact_events:
        parts.append(f"{len(s.compact_events)} compactions")
    # Token totals: main session + classified sub-agent tokens.
    tok = _session_token_totals(s)
    if tok["input"] or tok["output"] or tok["cache_read"] or tok["cache_write"]:
        parts.append(_format_token_totals(tok))
    # Unclassified sub-agent tokens (Claude: no per-turn breakdown available).
    if tok["unclassified"] > 0:
        parts.append(
            f"+{_format_compact_int(tok['unclassified'])} sub-agent tok (mixed)"
        )
    # Use the timestamp-derived wall clock — the only field that matches
    # actual elapsed time. Frame-side `duration_ms` is broken for async
    # sub-agents (only counts main-agent activity, missing idle wait), and
    # `duration_api_ms` double-counts parallel sub-agent work.
    # If parallel work compressed real time noticeably (api_ms > 1.3× wall),
    # also report api_ms as a secondary "parallel work" figure.
    if s.wall_clock_ms:
        parts.append(_format_duration(s.wall_clock_ms))
        if r is not None and r.duration_api_ms > s.wall_clock_ms * 13 // 10:
            parts.append(
                f"({_format_duration(r.duration_api_ms)} api, parallelized)"
            )
    elif r is not None and r.duration_ms:
        parts.append(_format_duration(r.duration_ms))
    cost_label = _format_cost_label(s, tok["unclassified"])
    if cost_label:
        parts.append(cost_label)
    if r is not None and r.is_error:
        parts.append(f"⚠ stop={r.stop_reason}")
    # Stall + frozen-task warnings: the session data alone under-reports wall
    # time when the process hung after its last activity (see _stall_gap_ms).
    stall_ms = _stall_gap_ms(s)
    if stall_ms:
        parts.append(
            f"⚠ stalled {_format_duration(stall_ms)} after last activity "
            f"(process ran {_format_duration(s.process_wall_ms)})"
        )
    frozen_n = _count_frozen_tools(s.conversation)
    if frozen_n:
        parts.append(f"⚠ {frozen_n} frozen task(s) never completed")
    return "   ".join(parts)


# XML 1.0 forbids control chars other than \t \n \r, lone surrogates,
# and U+FFFE/U+FFFF, even in character references. Trace text can contain
# these verbatim. Also keep escaping DEL for readability.
_XML_INVALID_RE = re.compile(
    r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F\uD800-\uDFFF\uFFFE\uFFFF]"
)


def _svg_escape(text: str) -> str:
    # Keep the chars visible (`\x1f`) rather than dropping them: tooltips
    # exist for debugging and the raw byte is often the interesting part.
    text = _XML_INVALID_RE.sub(
        lambda m: (f"\\x{ord(m.group()):02x}" if ord(m.group()) <= 0xFF
                   else f"\\u{ord(m.group()):04x}"),
        text,
    )
    return html.escape(text)


def render_timeline_svg(sessions: list[Session]) -> str:
    rows, groups = _flatten_rows(sessions)
    if not rows:
        return '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="20"/>'

    max_total = max(
        (sum(seg.size for seg in row.segments) for row in rows), default=1
    ) or 1
    max_depth = max((row.depth for row in rows), default=0)

    row_h = 14
    label_w = 90
    bar_w = 1400
    indent_px = 24
    bar_inset = 8   # gap between the group guide line and the start of bars
    pad_top = 90
    pad_bottom = 30

    # Pre-compute the y-offset and height of each row, so the renderer can
    # support variable-height rows (e.g. thin sub-agent spacers).
    row_y: list[int] = []
    row_heights: list[int] = []
    cursor = pad_top
    for row in rows:
        row_y.append(cursor)
        h = row.height if row.height is not None else row_h
        row_heights.append(h)
        cursor += h
    total_rows_height = cursor - pad_top
    grand_total_extra = (row_h + 12) if len(sessions) > 1 else 0
    height = pad_top + total_rows_height + grand_total_extra + pad_bottom
    width = label_w + max_depth * indent_px + bar_inset + bar_w + 40

    out: list[str] = []
    out.append('<?xml version="1.0" encoding="UTF-8"?>')
    # Read by visualize_all.py (first line after the XML declaration).
    out.append(f'<!-- harvest-live: in_flight_subagents={_count_live_subagents(sessions)} -->')
    out.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" '
        f'font-family="ui-monospace, monospace" font-size="11">'
    )
    out.append(f'<rect width="{width}" height="{height}" fill="{_BG}"/>')

    title = "Trace timeline"
    out.append(
        f'<text x="20" y="28" font-size="16" font-weight="bold" fill="{_TITLE}">'
        f'{_svg_escape(title)}</text>'
    )

    legend_x = 20
    # Square + gap + longest label (about 7 px per char at font-size 11) + gap.
    legend_step = max(80, 20 + 7 * max(len(cat) for cat in CAT_COLORS) + 16)
    for cat, color in CAT_COLORS.items():
        out.append(
            f'<rect x="{legend_x}" y="50" width="14" height="14" '
            f'fill="{color}"/>'
        )
        out.append(
            f'<text x="{legend_x + 20}" y="62" fill="{_TEXT}">{cat}</text>'
        )
        legend_x += legend_step

    # X-axis tick marks (rough scale guide). Anchored at where depth-0 bars
    # actually start (label_w + bar_inset), so the ticks line up with the
    # left edge of the bar area.
    tick_origin = label_w + bar_inset
    for frac in (0.25, 0.5, 0.75, 1.0):
        x = tick_origin + bar_w * frac
        out.append(
            f'<line x1="{x}" y1="{pad_top - 6}" x2="{x}" y2="{height - pad_bottom}" '
            f'stroke="{_GRID}" stroke-dasharray="2,3"/>'
        )
        out.append(
            f'<text x="{x}" y="{pad_top - 10}" text-anchor="middle" '
            f'fill="{_TEXT_DIM}" font-size="10">{int(max_total * frac):,}</text>'
        )

    compact_color = "#c878d8"  # magenta-ish; stands out on dark bg

    # Sub-agent group guide lines: a purple vertical stroke spanning all
    # rows that belong to one sub-agent dispatch. Sits in the indent gutter
    # at the column where bars would have started without `bar_inset`,
    # `bar_inset` pixels to the left of the actual bars. Hovering the line
    # surfaces the same tooltip as the parent's purple Agent bar segment.
    group_color = CAT_COLORS[CAT_SUBAGENT]
    # Unfinished sub-agents keep the normal purple but the guide line fades
    # out toward the bottom ("the thread was never closed") and ends in a
    # small glyph: ✕ = still running when the process ended (killed), or
    # stopped before it finished (task status killed/stopped),
    # ○ = trace has no result event yet (session may still be live).
    # Red is deliberately not used — it already means build/error elsewhere.
    # Linked elements. All elements of one sub-agent (its Agent segment, its
    # guide line, its title, the line that returns to the main agent when it
    # wakes it) share one CSS class; so do the segment and the return line
    # of a background task that woke the main agent. Each such element
    # carries a white outline (class "hl") at zero opacity; hovering any of
    # them shows the outlines of all of them (CSS :has()). Titles and tags
    # (class "ht") turn white instead. Every element shows the details as a
    # tooltip.
    link_ids = {g.tool_use.id for g in groups if g.tool_use is not None}
    link_ids |= {r.wake.tool_use_id for r in rows if r.wake is not None and r.wake.tool_use_id}
    link_class = {tid: f"lk{i}" for i, tid in enumerate(sorted(link_ids))}
    if link_class:
        out.append("<style>" + "".join(
            f"svg:has(.{k}:hover) .{k} .hl{{stroke-opacity:1}}"
            f"svg:has(.{k}:hover) .{k} .ht{{fill:{_TITLE}}}"
            for k in link_class.values()
        ) + "</style>")
    halo = f'class="hl" stroke="{_TITLE}" stroke-opacity="0"'
    group_tip: dict[str, str] = {}  # tool_use_id -> escaped tooltip of its sub-agent

    fade_defs: list[str] = []
    for grp_i, grp in enumerate(groups):
        gx = label_w + grp.depth * indent_px + 3
        gy1 = row_y[grp.start_idx] + 1
        gy2 = row_y[grp.end_idx] + row_heights[grp.end_idx] - 1
        # "Never completed" evidence: an export that caught the tool still
        # running (tu.frozen) or a sub-agent status stuck at running/pending.
        # Either is only FROZEN once the session actually ended; in a live
        # trace it just means the sub-agent is still running right now.
        unfinished = grp.tool_use is not None and _subagent_unfinished(grp.tool_use)
        frozen = unfinished and grp.session_ended
        in_flight = unfinished and not grp.session_ended
        # Stopped before it finished (task status killed/stopped): drawn like a
        # frozen one, with its own tooltip.
        stopped = (grp.tool_use is not None and grp.tool_use.subagent is not None
                   and grp.tool_use.subagent.stopped)
        tooltip_lines = []
        if grp.tool_use is not None:
            tu = grp.tool_use
            size = _tool_size(tu)
            desc, prompt_preview, result_preview = _task_previews(tu)
            if frozen:
                tooltip_lines.append(
                    "⚠ FROZEN — still running when the process ended"
                )
            elif stopped:
                tooltip_lines.append(
                    "⚠ STOPPED — this sub-agent was stopped before it finished"
                )
            elif in_flight:
                tooltip_lines.append(
                    "⏳ in progress — trace has no result event yet (live session)"
                )
            tooltip_lines.append(f"{CAT_SUBAGENT}: {size:,} chars")
            tooltip_lines.append(f"[task] {desc}")
            tooltip_lines.append(f"[prompt] {prompt_preview}")
            tooltip_lines.append(f"[result] {result_preview}")
        tooltip = _svg_escape("\n".join(tooltip_lines)) if tooltip_lines else ""
        # Async sub-agents: dashed line, signaling that the row order is
        # only approximate (synthesized from progress snapshots, not a true
        # API conversation).
        dash_attr = ' stroke-dasharray="5,3"' if grp.is_async else ''
        if unfinished or stopped:
            grad_id = f"gfade{grp_i}"
            fade_defs.append(
                f'<linearGradient id="{grad_id}" gradientUnits="userSpaceOnUse" '
                f'x1="0" y1="{gy1}" x2="0" y2="{gy2}">'
                f'<stop offset="55%" stop-color="{group_color}" stop-opacity="1"/>'
                f'<stop offset="100%" stop-color="{group_color}" stop-opacity="0"/>'
                f'</linearGradient>'
            )
            stroke = f"url(#{grad_id})"
        else:
            stroke = group_color
        parts = [
            f'<line {halo} x1="{gx}" y1="{gy1}" x2="{gx}" y2="{gy2}" stroke-width="6"/>',
            f'<line x1="{gx}" y1="{gy1}" x2="{gx}" y2="{gy2}" '
            f'stroke="{stroke}" stroke-width="3"{dash_attr}/>',
        ]
        if frozen or stopped:
            # Thick stroked ✕ at the line end (a text glyph renders too thin).
            cy = gy2 - 3
            parts.append(
                f'<path d="M {gx - 4} {cy - 4} L {gx + 4} {cy + 4} '
                f'M {gx - 4} {cy + 4} L {gx + 4} {cy - 4}" '
                f'stroke="{group_color}" stroke-width="2.5" '
                f'stroke-linecap="round" fill="none"/>'
            )
        elif in_flight:
            # Three chevrons pointing down ("still flowing"), drawn over the
            # faded tail of the guide line.
            chevrons = []
            for k in range(3):
                y0 = gy2 - 14 + k * 5
                chevrons.append(
                    f'<path d="M {gx - 4} {y0} L {gx} {y0 + 4} L {gx + 4} {y0}" '
                    f'stroke="{group_color}" stroke-width="2.5" '
                    f'stroke-linecap="round" fill="none"/>'
                )
            parts.extend(chevrons)
        cls = f' class="{link_class[grp.tool_use.id]}"' if grp.tool_use is not None else ""
        if grp.tool_use is not None and tooltip:
            group_tip[grp.tool_use.id] = tooltip
        title = f"<title>{tooltip}</title>" if tooltip else ""
        out.append(f'<g{cls}>{title}{"".join(parts)}</g>')

    if fade_defs:
        out.append("<defs>" + "".join(fade_defs) + "</defs>")

    # Wake marks. The first turn of a woken round of the main agent gets an
    # arrow from the narrow lane between the labels and the depth-0 bars,
    # plus a tag after its bar naming the waker. The waker end gets a hook:
    # a sub-agent's guide line bends into the lane (purple), a background
    # task's turn sends a hook into it (exec red). When only main-agent rows
    # lie between, the two ends join into one line. A scheduled wakeup or an
    # unknown waker has no source and is grey. The return line of a
    # sub-agent or task is one of its linked elements (see above). The x axis is size, not time, so the
    # idle wait is only in the tooltip.
    wake_lane = label_w + 4
    group_by_tid = {g.tool_use.id: g for g in groups if g.tool_use is not None}
    row_by_tid = {seg.tool_use_id: i for i, r in enumerate(rows)
                  for seg in r.segments if seg.tool_use_id}

    def only_main_rows(lo: int, hi: int) -> bool:
        return all(r.depth == 0 and not r.header for r in rows[lo:hi])

    def wake_mark(idx: int) -> tuple[str, str, str, str, str]:
        """SVG of the wake mark of row `idx`, its tag text, its color, and
        the class and escaped tooltip that the tag shares."""
        ev = rows[idx].wake
        mid = row_y[idx] + row_h / 2
        lane, bar0 = wake_lane, label_w + bar_inset
        arrive = f"M {lane} {mid - 9} L {lane} {mid - 3} Q {lane} {mid} {lane + 3} {mid}"
        to_row = f" L {lane} {mid - 3} Q {lane} {mid} {lane + 3} {mid}"
        paths: list[tuple[str, bool]] = []  # (path, dotted)
        extra = ""
        grp = group_by_tid.get(ev.tool_use_id) if ev.tool_use_id else None
        src = row_by_tid.get(ev.tool_use_id) if ev.tool_use_id and grp is None else None
        if grp is not None and grp.end_idx < idx:
            color = CAT_COLORS[CAT_SUBAGENT]
            gx = label_w + grp.depth * indent_px + 3
            gy = row_y[grp.end_idx] + row_heights[grp.end_idx] - 1
            hook = (f"M {gx} {gy} Q {gx} {gy + 6} {gx - 8} {gy + 6} "
                    f"L {lane + 4} {gy + 6}")
            if only_main_rows(grp.end_idx + 1, idx):
                paths = [(hook + f" Q {lane} {gy + 6} {lane} {gy + 10}" + to_row, False)]
            else:
                paths = [(hook, True), (arrive, False)]
                extra = (f'<circle {halo} cx="{gx}" cy="{gy}" r="2.5" '
                         f'fill="{color}" stroke-width="1.5"/>')
            source = rows[grp.start_idx].label.rsplit(":", 1)[0]
            tag = f"↩ {source} {_subagent_title(grp.tool_use)}"
        elif src is not None and src < idx and rows[src].depth == 0:
            color = CAT_COLORS[CAT_EXEC]
            ys = row_y[src] + row_h / 2
            depart = f"M {bar0 - 2} {ys} Q {lane} {ys} {lane} {ys + 4}"
            if only_main_rows(src + 1, idx):
                paths = [(depart + to_row, False)]
            else:
                paths = [(depart + f" L {lane} {ys + 10}", True), (arrive, False)]
            what = (ev.label.strip().splitlines() or [""])[0]
            what = what if len(what) <= 60 else what[:59] + "…"
            kind = "bash: " if ev.task_type == "local_bash" else ""
            tag = f"↩ {rows[src].label} {kind}{what}"
        else:
            color = _TEXT_DIM
            paths = [(arrive, False)]
            tag = "⏰ wakeup" if ev.kind == "wakeup" else f"↩ {ev.describe()}"
        idle = f" after {_format_duration(ev.idle_ms)} idle" if ev.idle_ms else ""
        tooltip = _svg_escape(f"new round of the main agent{idle}: {ev.describe()}")
        linked = color != _TEXT_DIM
        cls = f' class="{link_class[ev.tool_use_id]}"' if linked else ""
        if linked and ev.tool_use_id in group_tip:
            tooltip += "\n" + group_tip[ev.tool_use_id]
        dots = ' stroke-dasharray="1.5,2.5"'
        svg = "".join(
            f'<path {halo} d="{d}" fill="none" stroke-width="4.5" stroke-linecap="round"/>'
            f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.5" '
            f'stroke-linecap="round"{dots if dotted else ""}/>'
            for d, dotted in paths
        ) + extra + (
            f'<path {halo} d="M {bar0 - 4} {mid - 3} L {bar0 - 0.5} {mid} L {bar0 - 4} {mid + 3} Z" '
            f'fill="{color}" stroke-width="1"/>'
        )
        return f'<g{cls}><title>{tooltip}</title>{svg}</g>', tag, color, cls, tooltip

    for idx, row in enumerate(rows):
        y = row_y[idx]
        rh = row_heights[idx]

        # Spacer: blank vertical gap (a full row between sessions). A header
        # spacer carries the title of one sub-agent of a batch.
        if row.spacer:
            if row.header:
                hx = label_w + row.depth * indent_px + bar_inset
                k = link_class.get(row.title_tool_use_id)
                cls = f' class="{k}"' if k else ""
                tip = group_tip.get(row.title_tool_use_id, "")
                out.append(
                    f'<g{cls}>{f"<title>{tip}</title>" if tip else ""}'
                    f'<text class="ht" x="{hx}" y="{y + rh - 3}" '
                    f'fill="{CAT_COLORS[CAT_SUBAGENT]}" font-size="10">'
                    f'{_svg_escape(row.header)}</text></g>'
                )
            continue

        # Session summary banner: end-of-session stats (turns, sub-agents,
        # compactions, tokens, duration, cost). Spans the full width.
        if row.summary_text is not None:
            band_x = label_w
            band_w = width - band_x - 40
            out.append(
                f'<rect x="{band_x}" y="{y}" width="{band_w}" '
                f'height="{rh}" fill="#2a2f3a" stroke="{_GRID}" stroke-width="0.5"/>'
            )
            weight = "normal" if row.summary_minor else "bold"
            out.append(
                f'<text x="{band_x + 8}" y="{y + 11}" '
                f'fill="{_TITLE}" font-size="11" font-weight="{weight}">'
                f'{_svg_escape(row.summary_text)}</text>'
            )
            continue

        # Compaction divider: full-width band with a label.
        if row.compact is not None:
            ev = row.compact
            band_x = label_w
            band_w = width - band_x - 40
            cy = y + row_h / 2
            token_line = (
                f"{ev.pre_tokens:,} → {ev.post_tokens:,} tokens "
                f"({100 * ev.post_tokens / max(ev.pre_tokens, 1):.0f}%)"
                if ev.pre_tokens or ev.post_tokens else
                "token counts unavailable"
            )
            tooltip = _svg_escape(
                f"context compaction ({ev.trigger})\n"
                f"{token_line}\n"
                f"duration: {ev.duration_ms / 1000:.1f}s"
            )
            token_label = (
                f"{ev.pre_tokens // 1000}k → {ev.post_tokens // 1000}k tok"
                if ev.pre_tokens or ev.post_tokens else
                "tokens n/a"
            )
            label = f"⌁ compact: {token_label} ({ev.duration_ms / 1000:.0f}s, {ev.trigger})"
            out.append(
                f'<g><title>{tooltip}</title>'
                f'<line x1="{band_x}" y1="{cy:.1f}" x2="{band_x + band_w}" y2="{cy:.1f}" '
                f'stroke="{compact_color}" stroke-width="1" stroke-dasharray="4,3"/>'
                f'<text x="{band_x + 10}" y="{cy + 4:.1f}" '
                f'fill="{compact_color}" font-size="10">{_svg_escape(label)}</text>'
                f'</g>'
            )
            continue

        # `gutter_x` is where the group guide line lives; bars start
        # `bar_inset` pixels further to the right.
        gutter_x = label_w + row.depth * indent_px
        bar_start = gutter_x + bar_inset
        if idx % 2 == 0:
            # Start the zebra stripe at bar_start (not gutter_x) so the
            # `bar_inset` gap stays clear and doesn't paint over the
            # purple group guide line.
            out.append(
                f'<rect x="{bar_start}" y="{y}" '
                f'width="{width - bar_start - 40}" '
                f'height="{row_h}" fill="{_ROW_ALT}"/>'
            )
        label_fill = _TEXT_DIM if row.depth > 0 else _TEXT
        out.append(
            f'<text x="{gutter_x - 5}" y="{y + 11}" text-anchor="end" '
            f'fill="{label_fill}">{_svg_escape(row.label)}</text>'
        )
        x = float(bar_start)
        seg_gap = 2.0  # px gap between adjacent segments so equal-color blocks read separately
        for i, seg in enumerate(row.segments):
            w = max(seg.size / max_total * bar_w, 0.5)
            color = CAT_COLORS.get(seg.category, "#999")
            tooltip = _svg_escape(
                f"{seg.category}: {seg.size:,} {seg.unit}\n{seg.tooltip}"
            )
            k = link_class.get(seg.tool_use_id) if seg.tool_use_id else None
            cls = f' class="{k}"' if k else ""
            outline = f' {halo} stroke-width="1.5"' if k else ""
            out.append(
                f'<g{cls}><title>{tooltip}</title>'
                f'<rect{outline} x="{x:.2f}" y="{y + 1}" width="{w:.2f}" '
                f'height="{row_h - 2}" fill="{color}"/></g>'
            )
            x += w
            if i < len(row.segments) - 1:
                x += seg_gap
        # Text after the bar: the wake tag, then the title of the only
        # sub-agent this turn dispatched. About 6 px per char at size 10.
        tx = x + 8
        notes: list[tuple[str, str, str, str]] = []  # text, color, class, tooltip
        if row.wake is not None:
            mark, tag, tag_color, cls, tip = wake_mark(idx)
            out.append(mark)
            notes.append((tag, tag_color, cls, tip))
        if row.dispatch_note:
            k = link_class.get(row.title_tool_use_id)
            notes.append((row.dispatch_note, CAT_COLORS[CAT_SUBAGENT],
                          f' class="{k}"' if k else "",
                          group_tip.get(row.title_tool_use_id, "")))
        for text, color, cls, tip in notes:
            out.append(
                f'<g{cls}>{f"<title>{tip}</title>" if tip else ""}'
                f'<text class="ht" x="{tx:.1f}" y="{y + 10.5}" fill="{color}" '
                f'font-size="10">{_svg_escape(text)}</text></g>'
            )
            tx += 6 * len(text) + 16

    # Grand total across all sessions.
    if len(sessions) > 1:
        grand = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "unclassified": 0,
                 "output_partial": 0}
        grand_cost = 0.0
        for s in sessions:
            grand_cost += _session_total_cost(s)[0]
            for k, v in _session_token_totals(s).items():
                grand[k] += v
        grand_y = cursor + 6
        grand_text = f"Grand total: {_format_token_totals(grand)}"
        if grand["unclassified"] > 0:
            grand_text += f"   +{_format_compact_int(grand['unclassified'])} sub-agent tok (mixed)"
        if grand_cost > 0:
            grand_text += f"   ${grand_cost:.2f}"
            if grand["unclassified"] > 0:
                grand_text += " (main only)"
        band_x = label_w
        band_w = width - band_x - 40
        out.append(
            f'<rect x="{band_x}" y="{grand_y}" width="{band_w}" '
            f'height="{row_h}" fill="#2a2f3a" stroke="{_GRID}" stroke-width="0.5"/>'
        )
        out.append(
            f'<text x="{band_x + 8}" y="{grand_y + 11}" '
            f'fill="{_TITLE}" font-size="11" font-weight="bold">'
            f'{_svg_escape(grand_text)}</text>'
        )

    out.append('</svg>')
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Command-line entry point
# ---------------------------------------------------------------------------

def _write_atomic(path: str, content: str) -> None:
    """Write via a temp file + rename so a concurrent reader (serve.bash while
    the live loop re-renders) never sees a half-written file. The temp name
    starts with "." so visualize_all.py's trace_* glob never picks it up."""
    d, base = os.path.split(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=f".{base}.", dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(content)
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(tmp, 0o666 & ~umask)  # mkstemp creates 0600
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise



if __name__ == "__main__":
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print("Usage: parse_trace.py <file> [-v] [-r] [-f] [--readable] [--visualize] [--file-io] [--format auto|claude|opencode]")
        print("")
        print("  <file>          Path to the trace file to parse")
        print("  -v, --visualize Generate SVG timeline visualization")
        print("  -r, --readable  Generate human-readable text history")
        print("  -f, --file-io   Generate file I/O analysis JSON")
        print("  --format        Force trace format: auto (default), claude, or opencode")
        print("")
        print("If no output flags are given, prints session statistics.")
        sys.exit(0)

    path = args[0]

    # Parse flags: -v, -r, -f, --readable, --visualize, --file-io, --format
    flags: set[str] = set()
    fmt = "auto"
    i = 1
    while i < len(args):
        arg = args[i]
        if arg == "--format" and i + 1 < len(args):
            fmt = args[i + 1]
            i += 2
            continue
        if arg.startswith("--format="):
            fmt = arg.split("=", 1)[1]
            i += 1
            continue
        if arg.startswith("--"):
            flags.add(arg)
        elif arg.startswith("-"):
            for ch in arg[1:]:
                flags.add(ch)
        i += 1

    readable = "r" in flags or "--readable" in flags
    visualize = "v" in flags or "--visualize" in flags
    file_io = "f" in flags or "--file-io" in flags

    sessions = parse_trace_file(path, fmt)
    detected = sessions[0].agent_type if sessions else "unknown"
    print(f"Detected format: {detected}")

    if readable:
        out_path = path.rsplit(".", 1)[0] + "_readable.txt"
        content = build_readable_history(sessions)
        with open(out_path, "w") as f:
            f.write(content)
        print(f"Written to {out_path}  ({len(content):,} chars)")

    if visualize:
        out_path = path.rsplit(".", 1)[0] + "_timeline.svg"
        content = render_timeline_svg(sessions)
        _write_atomic(out_path, content)
        print(f"Written to {out_path}  ({len(content):,} chars)")

    if file_io:
        out_path = path.rsplit(".", 1)[0] + "_file_io.json"
        report = generate_file_io_report(sessions)
        with open(out_path, "w") as f:
            json.dump(report, f, indent=2)
        print(f"Written to {out_path}")

    if not readable and not visualize and not file_io:
        print_session_stats(sessions)
