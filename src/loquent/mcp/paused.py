"""What a thread's stored events say about a turn that waits, or waited, for the user.

A turn that needs the user runs nothing. Its run ends with ``pendingToolCallIds`` (the cards and
widgets to answer) and, in the event's metadata, ``heldToolCallIds`` (the agent's calls to settle
once every answer is in). Everything a later run needs is read back from those events, so the
answers may arrive one by one, on any replica. Nothing here trusts the browser: an answer only
says yes or no to a card Loquent opened, and the call that runs is the one the agent made.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from loquent.protocol import events_to_messages, is_agent_made, is_recorded
from loquent.ui import APPROVE_TOOL, CONNECT_TOOL, ELICIT_TOOL

if TYPE_CHECKING:
    from ag_ui.core import Message

    from loquent.store.base import Store
    from loquent.store.models import StoredEvent

HELD = "heldToolCallIds"
DECLINED = "The user declined to run this tool."
UNAVAILABLE = "This tool is not available."
TOO_LONG = "The arguments are too long for the user to approve."
EXPIRED = "The question from this tool expired, so the call was not finished."
NO_ANSWER = "The user did not answer."
NO_RESULT = "This call has no recorded result."


@dataclass
class HeldCall:
    """A call the agent made in the paused turn, exactly as it was stored."""

    id: str
    name: str
    args: str = ""
    ended: bool = False
    agent_made: bool = False
    # The user's answer: to the call's approval card, or to the call itself when the agent
    # called ``loquent_connect``. None when there is no answer that still counts.
    answer: bool | None = None
    shown: dict | None = None  # the approval card's args: what the answer is about
    # The server's last questions about this call, once all are answered: (card args, answer).
    questions: list[tuple[dict, dict]] | None = None
    # The server and tool, when the agent named them itself (``ctx.mcp``).
    target: tuple[str, str] | None = None
    # The server and tool a stored ``ctx.mcp`` call was for; None for every other call.
    made_for: tuple[str, str] | None = None


@dataclass
class Batch:
    """The paused turn the current run continues."""

    calls: list[HeldCall]  # still to settle, in the agent's order
    waiting: list[str]  # ids the user has yet to answer
    connects: dict[str, bool] = field(default_factory=dict)  # server -> last Connect answer


@dataclass
class ThreadLog:
    history: list[dict]
    batch: Batch | None
    unanswered: set[str]  # calls of paused turns that the user left for a new message
    reader: _Reader = field(repr=False)

    def messages(self, more: Iterable[dict] = ()) -> list[Message]:
        """The agent's view of the thread, plus ``more`` events: every call has a result."""
        return events_to_messages(
            [*self.history, *more],
            group_turns=True,
            fill=self._missing,
        )

    def _missing(self, call_id: str) -> str:
        return NO_ANSWER if call_id in self.unanswered else NO_RESULT

    # For function agents, which run from the top each time.

    @property
    def chain(self) -> str:
        """The id of the user's last message: what the agent is replying to, run after run."""
        return self.reader.chain

    @property
    def connects(self) -> dict[str, bool]:
        """Server -> the user's last answer to a Connect card since their last message."""
        return self.reader.connects_since

    def call(self, call_id: str) -> HeldCall | None:
        """A ``ctx.mcp`` call of an earlier run, with the user's answers about it.

        Only a call that Loquent recorded itself, not one from the agent's own events."""
        call = self.reader.held_call(call_id)
        return call if call is not None and call.made_for is not None else None

    def result(self, call_id: str) -> dict | None:
        """The result Loquent recorded for an earlier ``ctx.mcp`` call, unless its run was
        replaced."""
        return self.reader.done.get(call_id)

    def rerun_messages(self) -> list[Message]:
        """What a function agent is given: after one of Loquent's own cards was answered, the
        same as before that card.

        The agent doesn't know that its run was paused, and what it calls may depend on the
        messages. Its ``ctx.mcp`` calls are each directly followed by their result.
        """
        events: list[dict] = []
        for ev in self.history[: self.reader.given]:
            cid = str(ev.get("toolCallId", ""))
            ours = is_recorded(ev)
            if ours and ev["type"] == "TOOL_CALL_RESULT":
                continue
            events.append(ev)
            if ours and ev["type"] == "TOOL_CALL_END":
                events.append(
                    self.result(cid)
                    or {"type": "TOOL_CALL_RESULT", "messageId": f"none-{cid}", "toolCallId": cid,
                        "content": self._missing(cid)}
                )  # fmt: skip
        return events_to_messages(events)

    def attachments(self) -> list[str]:
        """The ids of the files the user sent with the message, if that is the input the agent
        is given (and not, say, a widget answer)."""
        given = self.history[: self.reader.given]
        if not given or given[-1].get("type") != "TEXT_MESSAGE_END":
            return []
        mid = given[-1]["messageId"]
        start = next(e for e in given if e["type"] == "TEXT_MESSAGE_START"
                     and e["messageId"] == mid)  # fmt: skip
        return [a["id"] for a in (start.get("metadata") or {}).get("attachments", [])]


def used_mcp(history: Iterable[dict]) -> bool:
    """Whether a turn with MCP calls ever waited for the user in this thread."""
    return any(
        ev.get("type") == "RUN_FINISHED" and HELD in (ev.get("metadata") or {}) for ev in history
    )


def _object(text: Any) -> dict:
    try:
        value = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _ids(value: Any) -> list[str]:
    return [i for i in value if isinstance(i, str)] if isinstance(value, list) else []


class _Reader:
    def __init__(self) -> None:
        self.history: list[dict] = []
        self.calls: dict[str, HeldCall] = {}
        self.results: set[str] = set()
        self.unanswered: set[str] = set()
        self.pending: list[str] = []
        self.held: list[str] = []
        self.approvals: dict[str, tuple[dict, bool]] = {}  # call id -> card args, answer
        self.connects: dict[str, bool] = {}  # for the paused turn
        self.connects_since: dict[str, bool] = {}  # since the user's last message
        # Call id -> the cards with the server's latest questions, and the answers by card id.
        self.questions: dict[str, list[str]] = {}
        self.replies: dict[str, dict] = {}
        self.own_answers: dict[str, bool] = {}  # the agent's own loquent_connect calls
        self.done: dict[str, dict] = {}  # ``ctx.mcp`` call id -> the event with its result
        self.chain = ""  # the id of the user's last message
        self.given = 0  # how much of ``history`` a function agent is given

    def run(self, superseded: bool, events: Sequence[StoredEvent]) -> None:
        self.inputs([e.event for e in events if e.is_input])
        if superseded:
            # Regenerate or Retry replaced this run, which may have used the answers given so
            # far. They don't count again: the user is asked anew. A run without events was
            # discarded before it started, and has used nothing.
            if events:
                self.approvals.clear()
                self.connects.clear()
                self.connects_since.clear()
                self.questions.clear()
            return
        asked: dict[str, list[str]] = {}
        for e in events:
            if not e.is_input:
                self.output(e.event)
                if e.event.get("type") == "TOOL_CALL_END":
                    self.note_question(e.event.get("toolCallId"), asked)
        self.questions.update(asked)
        last = events[-1].event if events else {}
        outcome = last.get("outcome") if last.get("type") == "RUN_FINISHED" else None
        pending = _ids(outcome.get("pendingToolCallIds")) if isinstance(outcome, dict) else []
        held = _ids((last.get("metadata") or {}).get(HELD)) if pending else []
        if not set(held) <= set(self.held):  # another turn
            self.connects.clear()
        self.pending, self.held = pending, held

    def inputs(self, events: Iterable[dict]) -> None:
        """What the user sent. It stays in the thread even when its run is superseded."""
        for ev in events:
            self.history.append(ev)
            card = self.calls.get(ev.get("toolCallId", ""))
            if ev.get("type") != "TOOL_CALL_RESULT" or (card is not None and card.agent_made):
                self.given = len(self.history)  # not just an answer to a card of Loquent's own
            if ev.get("type") == "TEXT_MESSAGE_START":  # a new message: the thread moves on
                self.chain = ev["messageId"]
                self.connects.clear()
                self.connects_since.clear()
                self.unanswered.update(self.pending, self.held)
                self.pending, self.held = [], []
            elif ev.get("type") == "TOOL_CALL_RESULT":
                self.results.add(ev["toolCallId"])
                self.answer(ev["toolCallId"], _object(ev.get("content")))

    def answer(self, card_id: str, answer: dict) -> None:
        if card_id not in self.pending:
            return
        self.pending = [i for i in self.pending if i != card_id]
        card = self.calls.get(card_id)
        if card is None:
            return
        args = _object(card.args)
        if card.name == APPROVE_TOOL and not card.agent_made:
            if isinstance(args.get("call_id"), str):
                self.approvals[args["call_id"]] = (args, answer.get("approved") is True)
        elif card.name == ELICIT_TOOL and not card.agent_made:
            self.replies[card_id] = answer
        elif card.name == CONNECT_TOOL and isinstance(args.get("server"), str):
            connected = answer.get("connected") is True
            self.connects[args["server"]] = self.connects_since[args["server"]] = connected
            if card.agent_made:
                self.own_answers[card_id] = connected

    def note_question(self, card_id: Any, asked: dict[str, list[str]]) -> None:
        card = self.calls.get(card_id)
        if card is not None and card.name == ELICIT_TOOL and not card.agent_made:
            call_id = _object(card.args).get("call_id")
            if isinstance(call_id, str):
                asked.setdefault(call_id, []).append(card_id)

    def output(self, ev: dict) -> None:
        self.history.append(ev)
        kind, cid = ev.get("type"), ev.get("toolCallId")
        recorded = is_recorded(ev)
        if cid in self.calls and self.calls[cid].made_for is not None and not recorded:
            return  # someone else's event with that id
        if kind == "TOOL_CALL_START":
            self.calls[cid] = HeldCall(cid, ev["toolCallName"], agent_made=is_agent_made(ev))
            of = (ev["metadata"].get("server"), ev["metadata"].get("tool")) if recorded else ()
            if of and all(isinstance(name, str) for name in of):
                self.calls[cid].made_for = of
        elif kind == "TOOL_CALL_RESULT":
            self.results.add(cid)
            if recorded:
                self.done[cid] = ev
        elif cid in self.calls and not self.calls[cid].ended:
            if kind == "TOOL_CALL_ARGS":
                self.calls[cid].args += ev["delta"]
            elif kind == "TOOL_CALL_END":
                self.calls[cid].ended = True

    def held_call(self, cid: str) -> HeldCall | None:
        """A complete call with the user's answers about it."""
        call = self.calls.get(cid)
        if call is None or not call.ended:
            return None
        if call.name == CONNECT_TOOL:
            call.answer = self.own_answers.get(cid)
        elif cid in self.approvals:
            call.shown, call.answer = self.approvals[cid]
        cards = self.questions.get(cid, [])
        if cards and all(i in self.replies for i in cards):
            call.questions = [(_object(self.calls[i].args), self.replies[i]) for i in cards]
        return call

    def batch(self) -> Batch | None:
        calls = []
        for cid in self.held:
            call = self.held_call(cid)
            if call is not None and (call.name == CONNECT_TOOL or cid not in self.results):
                calls.append(call)
        if not calls and not self.pending:
            return None
        return Batch(calls, list(self.pending), dict(self.connects))


def read_thread(
    runs: Iterable[tuple[bool, Sequence[StoredEvent]]], inputs: Iterable[dict] = ()
) -> ThreadLog:
    """Read a thread's runs, oldest first as ``(superseded, events)``, then the new input."""
    reader = _Reader()
    for superseded, events in runs:
        reader.run(superseded, events)
    reader.inputs(inputs)
    return ThreadLog(reader.history, reader.batch(), reader.unanswered, reader)


async def load_thread(
    store: Store, thread_id: str, *, current_run: str, inputs: Iterable[dict]
) -> ThreadLog:
    """The thread as ``current_run`` finds it. Call it only once that run holds the thread."""
    runs = [
        (r.superseded, await store.list_events(r.id))
        for r in await store.list_runs(thread_id)
        if r.id != current_run
    ]
    return read_thread(runs, inputs)
