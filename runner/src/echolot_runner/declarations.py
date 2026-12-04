"""What a script declares about each record through ``ctx.provenance`` (docs/PLAN.md 7.1).

The declarations are collected in the script's worker and sent to the harness with the record's
result; the harness builds the envelopes and writes them (provenance.py), so neither the wiki nor
its credentials reach the script. They are the script's own word, kept raw here and checked when
the envelope is built. Standard library only: the worker loads this module.
"""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass
class Action:
    """What the script said about one thing done to a record. The times are set for a ``step``
    block; without one the whole call counts."""

    activity: Any = None
    method: Any = None
    parameters: dict[str, Any] = field(default_factory=dict)
    confidence: Any = None
    candidate_rank: Any = None
    sources: list[tuple[Any, ...]] = field(default_factory=list)  # (source, snapshot, harvested)
    statements: list[Any] = field(default_factory=list)
    validation: tuple[Any, ...] | None = None  # (state, by, at)
    started_at: datetime | None = None
    ended_at: datetime | None = None


@dataclass
class Declared:
    """What the script said about one record, and when its call ran."""

    subject: tuple[Any, ...] | None = None  # (identifier, source)
    whole: Action = field(default_factory=Action)  # declared outside any step
    steps: list[Action] = field(default_factory=list)  # finished steps, in order
    open: Action | None = None  # the step whose block is running
    started_at: datetime | None = None
    ended_at: datetime | None = None

    def to_wire(self, started_at: datetime, ended_at: datetime) -> dict[str, Any]:
        """For the result message; values JSON does not know are sent as their text."""
        return {
            "subject": self.subject,
            "whole": _fields(self.whole),
            "steps": [_fields(step) for step in self.steps],
            "started_at": started_at.isoformat(),
            "ended_at": ended_at.isoformat(),
        }

    @classmethod
    def from_wire(cls, raw: Any) -> Declared:
        """The harness's reading of what came from the worker, which is untrusted: KeyError,
        TypeError or ValueError when it is not what ``to_wire`` writes."""
        subject = raw["subject"]
        return cls(
            subject=None if subject is None else tuple(subject),
            whole=_action(raw["whole"]),
            steps=[_action(step) for step in raw["steps"]],
            started_at=_time(raw["started_at"]),
            ended_at=_time(raw["ended_at"]),
        )


def _fields(action: Action) -> dict[str, Any]:
    values = {f.name: getattr(action, f.name) for f in dataclasses.fields(action)}
    for name in ("started_at", "ended_at"):
        if values[name] is not None:
            values[name] = values[name].isoformat()
    return values


def _action(raw: Mapping[str, Any]) -> Action:
    values = dict(raw)
    for name in ("started_at", "ended_at"):
        if values.get(name) is not None:
            values[name] = _time(values[name])
    action = Action(**values)
    if not isinstance(action.parameters, dict):
        raise TypeError("parameters is not an object")
    action.sources = [tuple(source) for source in action.sources]
    action.validation = None if action.validation is None else tuple(action.validation)
    return action


def _time(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError(f"{text!r} has no time zone")
    return moment


class Provenance:
    """``ctx.provenance``. One per run, shared by the worker's threads; each record's
    declarations are kept on the thread that runs it. Accepted and ignored when the runner host
    stores no provenance, so one script runs the same either way."""

    def __init__(self) -> None:
        self._local = threading.local()

    # -------------------------------------------------------------- for the script

    def subject(self, identifier: object, *, source: str | None = None) -> None:
        """Name the record. An id that is already an absolute IRI is used as given; any other
        id needs ``source``, the collection it comes from, e.g. ``source="zkm"``."""
        self._current().subject = (None if identifier is None else str(identifier), source)

    @contextmanager
    def step(self, kind: str) -> Iterator[None]:
        """One of several actions on the record, with its own envelope. ``kind`` is its
        activity; call ``method`` and the rest inside the block. A block that raises is not
        recorded."""
        declared = self._current()
        if declared.open is not None:
            raise RuntimeError("ctx.provenance.step(...) blocks cannot be nested")
        action = declared.open = Action(activity=kind, started_at=datetime.now(UTC))
        try:
            yield
            action.ended_at = datetime.now(UTC)
            declared.steps.append(action)
        finally:
            declared.open = None

    def activity(self, kind: str) -> None:
        """What was done to the record: reconciliation, enrichment, validation, import, deletion."""
        self._action().activity = kind

    def method(
        self,
        name: str,
        *,
        confidence: float | None = None,
        candidate_rank: int | None = None,
        **parameters: Any,
    ) -> None:
        """How the result was reached, how sure it is, and which candidate it is."""
        action = self._action()
        action.method = name
        action.confidence = confidence
        action.candidate_rank = candidate_rank
        action.parameters = parameters

    def used(
        self, source: str, *, snapshot: str, harvested_at: datetime | str | None = None
    ) -> None:
        """A source the result drew on, pinned to a dump date or revision."""
        self._action().sources.append((source, snapshot, harvested_at))

    def statements(self, properties: list[str]) -> None:
        """The properties the result changes, as absolute IRIs."""
        self._action().statements = list(properties)

    def validated(
        self, state: str, *, by: str | None = None, at: datetime | str | None = None
    ) -> None:
        """Whether a person has seen the result. Defaults to ``pending``."""
        self._action().validation = (state, by, at)

    # -------------------------------------------------------------- for the worker

    def begin(self) -> Declared:
        declared = Declared()
        self._local.declared = declared
        return declared

    def end(self) -> None:
        self._local.declared = None

    def _action(self) -> Action:
        declared = self._current()
        return declared.open or declared.whole

    def _current(self) -> Declared:
        declared = getattr(self._local, "declared", None)
        if declared is None:
            raise RuntimeError(
                "ctx.provenance describes one record: use it inside process(), not in setup()"
            )
        return declared
