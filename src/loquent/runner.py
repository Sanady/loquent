"""Background run executor.

Each chat reply runs as an ``asyncio.Task`` that is independent of any HTTP listener. It
persists every event to the store in batches, keeps a heartbeat, polls the store's cancel
flag, and always ends with a terminal status. Housekeeping (flush, heartbeat, cancel poll)
runs inside the main loop by timestamp, including while the adapter or a tool is slow.

With MCP servers configured (``mcp``), a run is a loop of agent turns: read a whole turn, run
the MCP tools it called, record the results, and call the agent again with them. If any call of
the turn needs the user, none of them runs: the run ends, and the one that brings the last answer
settles the turn first (see ``loquent.mcp.paused``). Without MCP servers, the agent is called
once and stops at its first widget call. So is a Python function agent with MCP servers:
it calls tools itself (``ctx.mcp``), and each call is settled like a turn with that one call.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ag_ui.core import (
    PROTOCOL_VERSION,
    BaseEvent,
    EventType,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from loquent.adapters.base import Adapter, AgentError
from loquent.context import RunContext
from loquent.mcp.paused import DECLINED, EXPIRED, HELD, TOO_LONG, UNAVAILABLE, Batch
from loquent.mcp.results import ToolOutcome, error_outcome
from loquent.protocol import (
    event_to_dict,
    events_to_messages,
    is_reserved_id,
    mark_agent_call,
    mark_recorded,
    new_id,
)
from loquent.store.base import Store
from loquent.store.models import Run, RunStatus, StoredEvent
from loquent.ui import APPROVE_TOOL, CONNECT_TOOL, ELICIT_TOOL

if TYPE_CHECKING:
    from loquent.mcp.ctx import Ask
    from loquent.mcp.elicit import Questions
    from loquent.mcp.loop import MCPLoop, Step
    from loquent.mcp.paused import ThreadLog

HEARTBEAT_INTERVAL_S = 5
STALE_AFTER_S = 30
CANCEL_POLL_S = 0.5
FLUSH_INTERVAL_S = 0.25
FLUSH_MAX_EVENTS = 50
ADAPTER_CLOSE_TIMEOUT_S = 5
FINAL_FLUSH_ATTEMPTS = 3
PAUSE_GRACE_S = 1  # what a function agent gets to clean up once its run pauses
TURN_TAIL_S = 10  # what an agent gets to finish its turn once a call waits for the user

GENERIC_ERROR = "The agent ran into an error."
SAVE_ERROR = "Could not save the run's events."
OUTDATED_ERROR = "The connection to a service changed in the meantime. Please try again."
GAVE_UP = "The agent stopped waiting for this tool."
STEP_LIMIT_ERROR = "The agent used too many tools in one reply (limit {n})."

log = logging.getLogger("loquent.runner")

_LIFECYCLE = {EventType.RUN_STARTED, EventType.RUN_FINISHED, EventType.RUN_ERROR}
_CALL_EVENTS = {
    EventType.TOOL_CALL_ARGS,
    EventType.TOOL_CALL_END,
    EventType.TOOL_CALL_RESULT,
}
_END = object()  # stream sentinel
_DONE = object()  # adapter exhausted
# Steps whose result is known without running anything or asking the user.
_SETTLED = {"too_long": TOO_LONG, "expired": EXPIRED}

# Strong references so a run survives even if every handle to it is dropped.
_LIVE_TASKS: set[asyncio.Task] = set()


class RunHandle:
    """A live view of one run: a replay buffer plus one queue per listener."""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.task: asyncio.Task[None]
        self._buffer: list[tuple[int, dict]] = []
        self._listeners: set[asyncio.Queue] = set()
        self._closed = False

    def _publish(self, seq: int, event: dict) -> None:
        item = (seq, event)
        self._buffer.append(item)
        for q in self._listeners:
            q.put_nowait(item)

    def _close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for q in self._listeners:
            q.put_nowait(_END)

    async def stream(self) -> AsyncIterator[tuple[int, dict]]:
        """Yield ``(seq, event)`` from seq 1; ends after the run's last event."""
        q: asyncio.Queue = asyncio.Queue()
        # Snapshot and subscribe with no await in between, so nothing is missed or doubled.
        for item in self._buffer:
            q.put_nowait(item)
        if self._closed:
            q.put_nowait(_END)
        else:
            self._listeners.add(q)
        try:
            while True:
                item = await q.get()
                if item is _END:
                    return
                yield item
        finally:
            self._listeners.discard(q)


class _CancelRequested(Exception):
    pass


class _Stop(Exception):
    """End the run as failed, with this message for the user."""


class _Pause(Exception):
    """A function agent's call needs the user, who has to answer ``pending``."""

    def __init__(self, pending: list[str]) -> None:
        self.pending = pending


class _LostRun(Exception):
    """The store no longer has this run as the thread's live one: another replica took over."""


@dataclass
class _Call:
    """A tool call of the current turn."""

    id: str
    name: str
    args: str = ""  # final once the call has ended
    ended: bool = False
    answer: None = None  # as in ``HeldCall``: nobody was asked about it yet
    shown: None = None
    questions: None = None
    target: None = None  # known by its name only
    resolved: bool = False  # the agent ran it itself and yielded the result
    deadline: float = math.inf  # for the agent to finish its turn, if this waits for the user


def _finished(fut: asyncio.Future) -> bool:
    """Whether the adapter has ended, one way or the other."""
    return fut.done() and (fut.exception() is not None or fut.result() is _DONE)


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"))


class _AdapterPump:
    """Drives the adapter's generator in one dedicated task, one event per request.

    Pulling happens only on request, so nothing is read past the point where the runner
    stops. Keeping the generator in a single task preserves its context and cancel scopes.
    """

    def __init__(self, gen: AsyncIterator[BaseEvent]) -> None:
        self._gen = gen
        self._requests: asyncio.Queue[asyncio.Future | None] = asyncio.Queue()
        self.task = asyncio.create_task(self._produce())
        self.task.add_done_callback(_consume_result)
        self._closed = False

    async def _produce(self) -> None:
        try:
            while True:
                fut = await self._requests.get()
                if fut is None:
                    return
                try:
                    event = await anext(self._gen)
                except StopAsyncIteration:
                    fut.set_result(_DONE)
                    return
                except Exception as e:  # noqa: BLE001 - handed to the runner via the future
                    fut.set_exception(e)
                    return
                fut.set_result(event)
        finally:
            aclose = getattr(self._gen, "aclose", None)
            if aclose is not None:
                await aclose()

    def request(self) -> asyncio.Future:
        fut = asyncio.get_running_loop().create_future()
        self._requests.put_nowait(fut)
        return fut

    async def close(self, *, cancel: bool, grace: float = 0) -> None:
        """Stop the adapter; with ``cancel``, by force once ``grace`` seconds are over."""
        if self._closed:
            return
        self._closed = True
        self._requests.put_nowait(None)
        if grace:
            await asyncio.wait({self.task}, timeout=grace)
        if cancel:
            self.task.cancel()
        await asyncio.wait({self.task}, timeout=ADAPTER_CLOSE_TIMEOUT_S)
        if not self.task.done():
            log.warning("adapter did not stop within %ss; abandoning it", ADAPTER_CLOSE_TIMEOUT_S)
        elif not self.task.cancelled() and isinstance(self.task.exception(), Exception):
            log.error("adapter raised while closing", exc_info=self.task.exception())


def _consume_result(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()  # mark retrieved; reported by whoever awaits/inspects the task


class _Runner:
    def __init__(
        self,
        *,
        store: Store,
        adapter: Adapter,
        run: Run,
        input: RunAgentInput,
        ctx: RunContext,
        input_events: list[BaseEvent],
        handle: RunHandle,
        clock: Callable[[], float],
        mcp: MCPLoop | None = None,
        thread: ThreadLog | None = None,
    ) -> None:
        self.mcp = mcp  # for an agent that is given the tools: the runner loops over its turns
        self.direct = ctx.mcp  # for a function agent, which calls tools itself
        self.tools = mcp if mcp is not None else ctx.mcp._loop if ctx.mcp is not None else None
        self.waiter: asyncio.Future | None = None  # the function agent's wait for a tool
        self.thread = thread
        self.steps = 0  # tool calls settled in this run
        self.held: list[str] = []  # calls that wait for the user's answers
        self.moved: set[str] = set()  # approved calls whose connection changed under them
        self.pump: _AdapterPump | None = None
        self.base_messages = list(input.messages)
        self.own_events: list[
            dict
        ] = []  # this run's agent events (kept only with ``thread``/``mcp``)
        self.call_ids = {  # ids the thread already uses
            c.id for m in input.messages for c in getattr(m, "tool_calls", None) or []
        }
        self.store = store
        self.adapter = adapter
        self.run = run
        self.input = input
        self.ctx = replace(ctx, runs_tools=mcp is not None)
        self.input_events = input_events
        self.handle = handle
        self.clock = clock
        self.seq = 0
        self.pending: list[StoredEvent] = []
        self.flush_failing = False
        self.open_texts: dict[str, TextMessageStartEvent] = {}  # unclosed text messages by id
        # Texts ended early for a tool row, by the agent's id for them: how they started, and the
        # id under which the text goes on after the row.
        self.split_texts: dict[str, tuple[TextMessageStartEvent, str]] = {}
        self.unreserved: dict[str, str] = {}  # reserved call ids the agent used -> new ones
        self.terminated = False
        now = clock()
        self.last_flush = now
        self.last_heartbeat = now
        self.last_cancel_check = -math.inf
        self.cancel_seen = False  # a stop, once seen, holds even if the store can't be asked

    # persistence

    async def emit(
        self, event: BaseEvent, *, is_input: bool = False, recorded: bool = False
    ) -> None:
        """``recorded``: the runner made this event for a ``ctx.mcp`` call. Never for an event
        from anyone else, since later runs trust it."""
        data = event_to_dict(event)  # may raise for a malformed event; no seq consumed then
        mark_recorded(data, recorded)
        self.seq += 1
        self.pending.append(StoredEvent(seq=self.seq, event=data, is_input=is_input))
        self.handle._publish(self.seq, data)
        if (self.mcp is not None or self.thread is not None) and not is_input:
            self.own_events.append(data)
        if event.type == EventType.TEXT_MESSAGE_START and not is_input:
            self.open_texts[event.message_id] = event
        elif event.type == EventType.TEXT_MESSAGE_END:
            self.open_texts.pop(event.message_id, None)
        due = self.clock() - self.last_flush >= FLUSH_INTERVAL_S
        if due or (len(self.pending) >= FLUSH_MAX_EVENTS and not self.flush_failing):
            await self.flush()

    async def flush(self) -> bool:
        self.last_flush = self.clock()
        if not self.pending:
            return True
        batch, self.pending = self.pending, []
        try:
            await self.store.append_events(self.run.id, batch)
        except Exception:
            log.exception("could not persist events for run %s; will retry", self.run.id)
            self.pending = batch + self.pending
            self.flush_failing = True
            return False
        self.flush_failing = False
        return True

    async def final_flush(self) -> bool:
        for attempt in range(FINAL_FLUSH_ATTEMPTS):
            if attempt:
                await asyncio.sleep(FLUSH_INTERVAL_S)
            if await self.flush():
                return True
        return False

    # housekeeping

    def _next_deadline(self) -> float:
        deadlines = [
            self.last_heartbeat + HEARTBEAT_INTERVAL_S,
            self.last_cancel_check + CANCEL_POLL_S,
        ]
        if self.pending:
            deadlines.append(self.last_flush + FLUSH_INTERVAL_S)
        return min(deadlines)

    async def tick(self) -> bool:
        """Do whatever housekeeping is due. Returns True when cancellation was requested."""
        now = self.clock()
        if self.pending and now - self.last_flush >= FLUSH_INTERVAL_S:
            await self.flush()
        if now - self.last_heartbeat >= HEARTBEAT_INTERVAL_S:
            self.last_heartbeat = now
            try:
                await self.store.heartbeat(self.run.id)
            except Exception:
                log.exception("heartbeat failed for run %s", self.run.id)
        if not self.cancel_seen and now - self.last_cancel_check >= CANCEL_POLL_S:
            self.last_cancel_check = now
            try:
                self.cancel_seen = await self.store.is_cancel_requested(self.run.id)
            except Exception:
                log.exception("cancel check failed for run %s", self.run.id)
        return self.cancel_seen

    async def next_event(self, pump: _AdapterPump, deadline: float = math.inf) -> Any:
        """Wait for the adapter's next event, doing housekeeping while it is slow."""
        fut = pump.request()
        while True:
            # Before any event the agent yielded after making the call.
            if self.direct is not None and not _finished(fut) and (ask := self.direct._take()):
                await self.settle(ask)
                continue
            if self.clock() >= deadline:
                raise TimeoutError("the agent did not finish its turn in time")
            timeout = max(0.0, min(self._next_deadline(), deadline) - self.clock())
            wake = {self.direct._wake} if self.direct is not None else set()
            await asyncio.wait({fut, pump.task, *wake}, timeout=timeout,
                               return_when=asyncio.FIRST_COMPLETED)  # fmt: skip
            if fut.done() and (_finished(fut) or not any(w.done() for w in wake)):
                return fut.result()
            if pump.task.done():
                raise RuntimeError("adapter stopped without producing a result")
            if await self.tick():
                raise _CancelRequested

    async def wait_for_tool(self, task: asyncio.Task[ToolOutcome]) -> ToolOutcome:
        """Wait for a tool, doing housekeeping meanwhile; a stop request cancels the tool.

        So does a function agent that no longer waits for it; the outcome is then an error.
        A tool that finished anyway, while the store was asked or despite the cancellation, has
        had its effect, so its result is returned; the caller checks for the stop again.
        """
        task.add_done_callback(_consume_result)
        try:
            while True:
                timeout = max(0.0, self._next_deadline() - self.clock())
                waiter = {self.waiter} if self.waiter is not None else set()
                await asyncio.wait({task, *waiter}, timeout=timeout,
                                   return_when=asyncio.FIRST_COMPLETED)  # fmt: skip
                if task.cancelled():
                    raise RuntimeError("the tool call was cancelled")
                if task.done():
                    return task.result()
                gave_up = self.waiter is not None and self.waiter.cancelled()
                if gave_up or await self.tick():
                    if not task.done():
                        task.cancel()
                        await asyncio.wait({task}, timeout=ADAPTER_CLOSE_TIMEOUT_S)
                    if task.done() and not task.cancelled():
                        return task.result()
                    if gave_up:  # on record, so that a later run of the agent won't repeat it
                        return error_outcome(GAVE_UP)
                    raise _CancelRequested
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=ADAPTER_CLOSE_TIMEOUT_S)

    async def check_cancel(self) -> None:
        """Ask the store now, whenever it was last asked."""
        self.last_cancel_check = -math.inf
        if await self.tick():
            raise _CancelRequested

    async def claim(self) -> None:
        """Raise unless everything so far is saved and this run is still the thread's live one.

        Checked right before each tool call and each further agent turn: a run that another
        replica declared dead may already be repeated there by Retry.
        """
        for attempt in range(FINAL_FLUSH_ATTEMPTS):
            if attempt:
                await asyncio.sleep(FLUSH_INTERVAL_S)
            if not await self.flush():
                continue
            try:
                # First a sign of life, so that nobody declares the run dead from here on.
                await self.store.heartbeat(self.run.id)
                runs = await self.store.list_runs(self.run.thread_id)
            except Exception:
                log.exception("could not check run %s", self.run.id)
                continue
            mine = next((r for r in runs if r.id == self.run.id), None)
            if mine is None or mine.status != "running" or mine.superseded:
                raise _LostRun
            # A thread gets a newer run while this one says "running" only once this one's
            # heartbeat went stale. The margin allows for clocks that differ between replicas.
            newer = mine.created_at + timedelta(seconds=STALE_AFTER_S / 2)
            if any(r.created_at > newer for r in runs):
                raise _LostRun
            return
        raise _Stop(SAVE_ERROR)

    # terminal events

    async def close_open_texts(self) -> None:
        for message_id in list(self.open_texts):
            await self.emit(TextMessageEndEvent(message_id=message_id))

    async def finished(self, outcome: dict) -> None:
        await self.close_open_texts()
        held = {HELD: self.held} if self.held and "pendingToolCallIds" in outcome else None
        await self.emit(
            RunFinishedEvent(
                thread_id=self.run.thread_id, run_id=self.run.id, outcome=outcome, metadata=held
            )
        )
        self.terminated = True

    async def errored(self, message: str) -> None:
        await self.close_open_texts()
        await self.emit(RunErrorEvent(message=message, code="agent_error"))
        self.terminated = True

    # main

    async def drive(self) -> tuple[RunStatus, str | None]:
        started = RunStartedEvent(
            thread_id=self.run.thread_id, run_id=self.run.id, protocol_version=PROTOCOL_VERSION
        )
        await self.emit(started)
        for event in self.input_events:
            await self.emit(event, is_input=True)

        try:
            if await self.tick():
                raise _CancelRequested
            pending = await self.turns()
            outcome: dict = {"type": "success"}
            if pending:
                outcome["pendingToolCallIds"] = pending
            await self.finished(outcome)
            return "succeeded", None
        except _CancelRequested:
            if self.pump is not None:
                await self.pump.close(cancel=True)
            await self.finished({"type": "cancelled"})
            return "cancelled", None
        except _LostRun:
            # Like a cancelled task: no terminal event, since the store has moved on.
            log.warning("run %s was taken over; stopping it here", self.run.id)
            return "interrupted", None
        except _Stop as e:
            log.warning("run %s stopped: %s", self.run.id, e)
            await self.errored(str(e))
            return "failed", str(e)
        except Exception as e:
            log.exception("agent error in run %s", self.run.id)
            message = str(e) if isinstance(e, AgentError) and str(e) else GENERIC_ERROR
            if self.pump is not None:
                await self.pump.close(cancel=True)
            await self.errored(message)
            return "failed", message
        finally:
            if self.pump is not None:
                await self.pump.close(cancel=True)  # no-op unless leaving abnormally

    async def turns(self) -> list[str]:
        """Call the agent until it is done; returns the ids of calls the user has to answer."""
        batch = self.thread.batch if self.thread is not None else None
        if batch is not None:
            if batch.waiting:  # other answers are still missing: nothing of that turn runs yet
                self.held = [c.id for c in batch.calls]
                return batch.waiting
            if batch.calls and self.direct is None:  # a function makes its calls again itself
                if self.mcp is None:
                    await self.drop(batch)
                elif pending := await self.act(await self.mcp.plan(batch.calls, batch), batch):
                    return pending
                await self.hand_over()
        while True:
            self.pump = _AdapterPump(self.adapter.run(self.input, self.ctx))
            try:
                calls = await self.consume(self.pump)
            except _Pause as pause:
                assert self.direct is not None
                self.direct._end(paused=True)
                await self.pump.close(cancel=True, grace=PAUSE_GRACE_S)
                return pause.pending
            finally:
                if self.direct is not None:
                    self.direct._end()
            await self.pump.close(cancel=False)
            if self.mcp is None:
                return [c.id for c in calls]
            plan = await self.mcp.plan(calls)
            if not plan:
                return []
            if pending := await self.act(plan):
                return pending
            await self.hand_over()

    async def settle(self, ask: Ask) -> None:
        """Settle what a function agent asked for with ``ctx.mcp``, as a turn with one call.

        Raises ``_Pause`` when the user has to answer first.
        """
        direct, tools, thread, call = self.direct, self.tools, self.thread, ask.call
        assert direct is not None and tools is not None and thread is not None
        if call is None:
            await self.close_open_texts()
            card = tools.connect_card(ask.server)
            raise _Pause([await self.open_card(CONNECT_TOOL, card)])
        assert call.target is not None
        batch = Batch([call], [], thread.connects)
        plan = await tools.plan([call], batch)
        if ask.future.done():
            return  # the agent has given up on it, and nothing has happened yet
        if (objection := direct._objection(ask, plan[0])) is not None:
            ask.future.set_exception(objection)
            return
        if ask.show and not plan[0].waits:
            raise _Stop(OUTDATED_ERROR)
        for message_id, start in self.open_texts.items():
            self.split_texts.setdefault(message_id, (start, message_id))
        await self.close_open_texts()
        if not ask.stored:
            cid = call.id
            await self.emit(
                ToolCallStartEvent(
                    tool_call_id=cid, tool_call_name=call.name,
                    metadata={"server": ask.server, "tool": call.target[1]},
                ),
                recorded=True,
            )  # fmt: skip
            await self.emit(ToolCallArgsEvent(tool_call_id=cid, delta=call.args), recorded=True)
            await self.emit(ToolCallEndEvent(tool_call_id=cid), recorded=True)
        self.waiter = ask.future
        try:
            pending = await self.act(plan, batch)
        finally:
            self.waiter = None
        if pending:
            raise _Pause(pending)
        # The result is saved, and the run still ours, before the agent goes on.
        await self.check_cancel()
        await self.claim()
        if not ask.future.done():
            ask.future.set_result(
                next(e for e in reversed(self.own_events)
                     if e["type"] == "TOOL_CALL_RESULT" and e["toolCallId"] == call.id)
            )  # fmt: skip

    async def act(self, plan: list[Step], batch: Batch | None = None) -> list[str]:
        """Settle a turn's calls in order, or, if any needs the user, run none of them.

        ``batch`` is the paused turn the calls are from, if any. A server's question is only
        known once its call ran; the calls after it then wait for the answer too.

        Returns the ids the user has to answer; empty when every call has its result.
        """
        mcp = self.tools
        assert mcp is not None
        pausing = any(s.waits for s in plan)
        tools = sum(s.is_tool for s in plan)
        # A paused turn's calls count in the run that settles them. One that could never be
        # settled is stopped here, before the user is asked.
        if (tools if pausing else self.steps + tools) > mcp.max_steps:
            raise _Stop(STEP_LIMIT_ERROR.format(n=mcp.max_steps))
        await self.close_open_texts()
        if pausing:
            return await self.pause(plan)
        self.steps += tools
        for i, step in enumerate(plan):
            await self.check_cancel()
            call = step.call
            if step.action == "run":
                outcome = await self.run_tool(step)
                if not isinstance(outcome, ToolOutcome):
                    return await self.open_questions(outcome, plan[i:])
                if outcome.moved and self.thread is not None and call.id not in self.moved:
                    # Not run: the user reconnected, maybe as someone else, or disconnected.
                    # Ask again about this call and what follows; what already ran is settled.
                    self.moved.add(call.id)
                    self.steps -= sum(s.is_tool for s in plan[i:])
                    rest = [s.call for s in plan[i:]]
                    return await self.act(await mcp.plan(rest, batch), batch)
                await self.result(call.id, outcome)
            elif step.action in _SETTLED:
                await self.result(call.id, _SETTLED[step.action], {"isError": True})
            elif step.action == "decline":
                await self.result(call.id, DECLINED, {"declined": True})
            elif step.action == "unconnected":
                await self.result(call.id, mcp.not_connected(step.server))
            elif step.action == "connection":
                await self.result(call.id, _json({"connected": step.connected}))
            elif step.action != "answered":
                await self.result(call.id, mcp.unavailable())
            await self.flush()
        return []

    async def run_tool(self, step: Step) -> ToolOutcome | Questions:
        """Run one call. Returns its outcome, or the server's questions for the user.

        Questions that Loquent answers itself are answered here, with another request.
        """
        mcp, call = self.tools, step.call
        assert mcp is not None
        turn = step.round
        connection = step.connection if step.approved or not turn.fresh else None
        while True:
            await self.claim()  # on record, and still ours, before it has any effect
            outcome = await self.wait_for_tool(
                asyncio.create_task(
                    mcp.execute(
                        mcp.identity, call.id, call.name, call.args,
                        approved=step.approved, connection=connection, round=turn,
                        target=call.target,
                    )
                )
            )  # fmt: skip
            if outcome.input_required is None:
                return outcome
            await self.check_cancel()
            asked = mcp.questions(step, outcome, turn)
            if isinstance(asked, ToolOutcome) or asked.cards:
                return asked
            # The answers are for the account that was asked, and no other.
            turn, connection = asked.round, outcome.connection

    async def open_questions(self, asked: Questions, rest: list[Step]) -> list[str]:
        """Show a server's questions. ``rest`` is the call that asked and those after it."""
        assert self.tools is not None
        self.held.append(rest[0].call.id)
        for step in rest[1:]:
            if step.action == "refuse":  # final already, whatever the user answers
                await self.result(step.call.id, self.tools.unavailable())
            elif step.action in _SETTLED:
                await self.result(step.call.id, _SETTLED[step.action], {"isError": True})
            else:
                self.held.append(step.call.id)
        return [await self.open_card(ELICIT_TOOL, card) for card in asked.cards]

    async def drop(self, batch: Batch) -> None:
        """Settle a paused turn when no MCP server is configured any more: nothing can run."""
        for call in batch.calls:
            if call.answer is False and call.shown is not None:
                await self.result(call.id, DECLINED, {"declined": True})
            else:
                await self.result(call.id, UNAVAILABLE, {"isError": True})

    async def pause(self, plan: list[Step]) -> list[str]:
        """Open the cards a turn needs. Its calls stay without a result, to be settled later."""
        assert self.tools is not None
        asked = {s.server for s in plan if s.action == "connect" and s.own_card}
        pending: list[str] = []
        for step in plan:
            call = step.call
            if step.action == "refuse":  # final already, whatever the user answers
                await self.result(call.id, self.tools.unavailable())
                continue
            if step.action in _SETTLED:
                await self.result(call.id, _SETTLED[step.action], {"isError": True})
                continue
            if step.action == "widget":
                pending.append(call.id)
                continue
            self.held.append(call.id)
            if step.action == "approve":
                pending.append(await self.open_card(APPROVE_TOOL, self.tools.approve_card(step)))
            elif step.action == "connect" and step.own_card:
                pending.append(call.id)
            elif step.action == "connect" and step.server not in asked:  # one card per server
                asked.add(step.server)
                card = self.tools.connect_card(step.server)
                pending.append(await self.open_card(CONNECT_TOOL, card))
        return pending

    async def open_card(self, tool: str, args: dict) -> str:
        """Emit a call of Loquent's own, which the UI shows as a card; returns its id."""
        cid = new_id()
        await self.emit(ToolCallStartEvent(tool_call_id=cid, tool_call_name=tool))
        await self.emit(ToolCallArgsEvent(tool_call_id=cid, delta=_json(args)))
        await self.emit(ToolCallEndEvent(tool_call_id=cid))
        return cid

    async def result(
        self, call_id: str, outcome: ToolOutcome | str, metadata: dict | None = None
    ) -> None:
        if not isinstance(outcome, str):
            metadata = {"isError": True} if outcome.is_error else None
            outcome = outcome.text
        await self.emit(
            ToolCallResultEvent(
                message_id=new_id(), tool_call_id=call_id, content=outcome, role="tool",
                metadata=metadata,
            ),
            recorded=is_reserved_id(call_id),  # no call of an agent's own has such an id
        )  # fmt: skip

    async def hand_over(self) -> None:
        """Prepare the next agent turn, with this run's events so far in the messages."""
        await self.check_cancel()
        await self.claim()
        if self.thread is not None:
            messages = self.thread.messages(self.own_events)
        else:
            messages = self.base_messages + events_to_messages(self.own_events, group_turns=True)
        self.input = self.input.model_copy(update={"messages": messages})
        self.ctx = replace(self.ctx, messages=messages)

    async def consume(self, pump: _AdapterPump) -> list[_Call]:
        """Forward one agent turn and return the tool calls left for Loquent or the user.

        Without MCP this stops right after the first widget call and returns only that one.
        With it, the turn is read to its end, and every finished call the agent did not answer
        itself is returned, in order. While a call waits for the user, the agent has
        ``TURN_TAIL_S`` from that call to finish, and an error does not fail the run.
        """
        calls: dict[str, _Call] = {}
        if self.mcp is None:
            stopped_at = await self.read_turn(pump, calls)
            return [stopped_at] if stopped_at is not None else []
        try:
            await self.read_turn(pump, calls)
        except _CancelRequested:
            raise
        except Exception:
            for call in calls.values():
                if await self.needs_user(call):
                    break
            else:
                raise
            log.exception("agent error after a call for the user in run %s", self.run.id)
            await pump.close(cancel=True)
        return [c for c in calls.values() if c.ended and not c.resolved]

    async def needs_user(self, call: _Call) -> bool:
        """Whether ``call`` is complete and can only be answered by the user."""
        if not call.ended or call.resolved or self.mcp is None:
            return False
        return await self.mcp.needs_user(call)

    async def read_turn(self, pump: _AdapterPump, calls: dict[str, _Call]) -> _Call | None:
        """Forward events, collecting ``calls``; returns the widget call it stopped at, if any."""
        renamed: dict[str, str] = {}
        deadline = math.inf
        while True:
            event = await self.next_event(pump, deadline)
            if event is _DONE:
                return None
            if not isinstance(event, BaseEvent):
                raise TypeError(f"adapter yielded a non-event: {type(event).__name__}")
            if event.type in _LIFECYCLE:
                log.warning("dropping %s yielded by adapter in run %s", event.type, self.run.id)
                continue
            event = self.unreserved_call_id(event)
            if self.mcp is not None:
                event = self.unique_call_id(event, renamed)
            if event.type == EventType.TOOL_CALL_START:
                event = mark_agent_call(event)
            if self.split_texts and (event := await self.rejoin(event)) is None:
                continue
            await self.emit(event)
            if event.type == EventType.TOOL_CALL_START:
                calls[event.tool_call_id] = _Call(event.tool_call_id, event.tool_call_name)
            elif event.type in _CALL_EVENTS and event.tool_call_id in calls:
                call = calls[event.tool_call_id]
                if event.type == EventType.TOOL_CALL_ARGS:
                    if not call.ended:
                        call.args += event.delta
                elif event.type == EventType.TOOL_CALL_RESULT:
                    call.resolved = True
                    deadline = min((c.deadline for c in calls.values() if not c.resolved),
                                   default=math.inf)  # fmt: skip
                else:
                    call.ended = True
                    registry = self.ctx.widget_registry
                    if (
                        self.mcp is None
                        and registry.is_widget(call.name)
                        and not registry.is_internal(call.name)
                    ):
                        return call
                    if call.deadline == math.inf and await self.needs_user(call):
                        call.deadline = self.clock() + TURN_TAIL_S
                        deadline = min(deadline, call.deadline)
            if await self.tick():
                raise _CancelRequested

    async def rejoin(self, event: BaseEvent) -> BaseEvent | None:
        """Put text that goes on after a tool row into a message of its own.

        The agent doesn't know that its message was ended for the row, and may have yielded this
        event before that. None: there is nothing to emit.
        """
        if event.type == EventType.TOOL_CALL_START:
            _, current = self.split_texts.get(event.parent_message_id, (None, None))
            return event.model_copy(update={"parent_message_id": current}) if current else event
        if event.type == EventType.TEXT_MESSAGE_START:
            self.split_texts.pop(event.message_id, None)  # the agent's own new message
            return event
        if event.type not in (EventType.TEXT_MESSAGE_CONTENT, EventType.TEXT_MESSAGE_END):
            return event
        if event.message_id not in self.split_texts:
            return event
        start, current = self.split_texts[event.message_id]
        if current not in self.open_texts:
            if event.type == EventType.TEXT_MESSAGE_END:
                return None
            current = new_id()
            self.split_texts[event.message_id] = (start, current)
            await self.emit(start.model_copy(update={"message_id": current}))
        return event.model_copy(update={"message_id": current})

    def unreserved_call_id(self, event: BaseEvent) -> BaseEvent:
        """Give a call of the agent's with an id like those of ``ctx.mcp`` calls a new one."""
        given = getattr(event, "tool_call_id", None)
        if not is_reserved_id(given):
            return event
        new = self.unreserved.setdefault(given, new_id())
        return event.model_copy(update={"tool_call_id": new})

    def unique_call_id(self, event: BaseEvent, renamed: dict[str, str]) -> BaseEvent:
        """Give a call whose id the thread already uses a new one.

        Some model servers number their calls from zero in every response. Results are matched
        by id, so a repeated id would mix up two calls once a run has several turns.
        """
        if event.type == EventType.TOOL_CALL_START:
            given = event.tool_call_id
            if given in self.call_ids:
                renamed[given] = new_id()
            self.call_ids.add(renamed.get(given, given))
        elif event.type not in _CALL_EVENTS:
            return event
        new = renamed.get(event.tool_call_id)
        return event if new is None else event.model_copy(update={"tool_call_id": new})

    async def execute(self) -> None:
        status: RunStatus = "failed"
        error: str | None = GENERIC_ERROR
        try:
            try:
                status, error = await self.drive()
            except asyncio.CancelledError:
                status, error = "interrupted", None
                raise
            except Exception:
                log.exception("runner failed for run %s", self.run.id)
                if not self.terminated:
                    try:
                        await self.errored(GENERIC_ERROR)
                    except Exception:
                        log.exception("could not emit RUN_ERROR for run %s", self.run.id)
            finally:
                if not await self.final_flush() and status != "interrupted":
                    status, error = "failed", SAVE_ERROR
                try:
                    await self.store.finish_run(self.run.id, status, error)
                except Exception:
                    log.exception("could not finish run %s as %s", self.run.id, status)
        finally:
            self.handle._close()


def start_run(
    *,
    store: Store,
    adapter: Adapter,
    run: Run,
    input: RunAgentInput,
    ctx: RunContext,
    input_events: list[BaseEvent],
    clock: Callable[[], float] = time.monotonic,
    mcp: MCPLoop | None = None,
    thread: ThreadLog | None = None,
) -> RunHandle:
    """Start a run in the background. It runs to completion whether or not anyone listens.

    ``mcp`` is the run's ``MCPLoop``, already offered; without it no tool is ever run.
    ``thread`` is what came before, including a paused turn that this run continues.
    """
    handle = RunHandle(run.id)
    runner = _Runner(
        store=store, adapter=adapter, run=run, input=input, ctx=ctx,
        input_events=list(input_events), handle=handle, clock=clock, mcp=mcp, thread=thread,
    )  # fmt: skip
    task = asyncio.create_task(runner.execute(), name=f"loquent-run-{run.id}")
    _LIVE_TASKS.add(task)
    task.add_done_callback(_LIVE_TASKS.discard)
    handle.task = task
    return handle


async def effective_status(
    store: Store,
    run: Run,
    now: datetime | None = None,
    stale_after_s: float = STALE_AFTER_S,
) -> RunStatus:
    """The run's status, flipping a running run with a stale heartbeat to ``interrupted``."""
    if run.status != "running":
        return run.status
    now = now or datetime.now(UTC)
    heartbeat = run.heartbeat_at
    if heartbeat.tzinfo is None:
        heartbeat = heartbeat.replace(tzinfo=UTC)
    if now - heartbeat <= timedelta(seconds=stale_after_s):
        return "running"
    # Not if it has woken up since ``run`` was read: it may be running a tool, which a Retry
    # would then run again.
    await store.finish_run(run.id, "interrupted", heartbeat_at=run.heartbeat_at)
    fresh = await store.get_run(run.id)
    return fresh.status if fresh is not None else "interrupted"
