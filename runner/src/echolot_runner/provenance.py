"""From what a script declared about a record (declarations.py) to its provenance envelopes.

This side runs in the harness. It builds each envelope with ``echolot_prov`` from the
declarations, adding what the script does not get to say: the activity ids, the agent, and the
input file, by the name and content hash the app sent, as a source of the record's first
envelope. The harness writes them to NeoWiki with ``echolot_neowiki_client``.

Off unless ``ECHOLOT_NEOWIKI_URL``, ``_USER`` and ``_PASSWORD`` are set on the runner host. While
on, a record whose envelope cannot be built fails with ``ProvenanceBuildError``.
"""

from __future__ import annotations

import dataclasses
import hashlib
import re
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import quote

from echolot_prov.context import Context as ProvContext
from echolot_prov.context import config_hash
from echolot_prov.emitter import build_envelope
from echolot_prov.models import (
    ABSOLUTE_IRI_PATTERN,
    ActivityType,
    Source,
    StatementRef,
    Validation,
    ValidationState,
)
from pydantic import ValidationError

from echolot_runner.declarations import Action, Declared
from echolot_runner.params import RunnerParams

BASE_IRI = "https://demo.echolot.eu"
"""The declared base; NeoWiki page titles are the path after it (``Provenance/wp4/zkm/102``)."""
SUBJECT_ROOT = f"{BASE_IRI}/wp4"
AGENT_ID = "echolot-wp4-runner"
# each step is a wiki edit, and a script chooses how many it declares
MAX_STEPS = 20

_ABSOLUTE_IRI = re.compile(ABSOLUTE_IRI_PATTERN)
_SOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_ACTIVITIES = ", ".join(a.value for a in ActivityType)

Window = tuple[datetime, datetime]
"""When the harness sent a record and when its result came back."""


class ProvenanceBuildError(Exception):
    """The record's envelope could not be built from what the script declared."""


class ProvenanceWriter(Protocol):
    """Where envelopes go. ``echolot_neowiki_client.client.NeoWikiClient`` is one."""

    def append(self, envelope: dict[str, Any]) -> dict[str, Any]: ...


class EnvelopeBuilder:
    """Turns one record's declarations into envelopes, as JSON."""

    def __init__(self, params: RunnerParams) -> None:
        sha = params.script_sha256 or hashlib.sha256(params.script.encode("utf-8")).hexdigest()
        self._run_id = params.run_id
        self._input = _input_source(params)
        self._context = ProvContext(
            service=AGENT_ID,
            model=f"workspace-script@{sha[:12]}",
            config_hash=config_hash(
                {
                    "script_sha256": sha,
                    "script_params": params.script_params,
                    "services": sorted(params.services),
                }
            ),
            run_id=params.run_id,
        )

    def build(self, declarations: Any, *, row: int, window: Window) -> list[dict[str, Any]]:
        """The record's envelopes: one per step, else one for the whole call. All or none.
        ``declarations`` is what the worker sent; its times are kept inside ``window``."""
        try:
            declared = Declared.from_wire(declarations)
            return self._build(declared, row, window)
        except ProvenanceBuildError:
            raise
        except Exception as exc:  # whatever a script put there fails its record, not the run
            raise ProvenanceBuildError(
                f"the declarations cannot be read ({type(exc).__name__})"
            ) from exc

    def _build(self, declared: Declared, row: int, window: Window) -> list[dict[str, Any]]:
        subject = _subject(declared)
        record_id = f"{self._run_id}/row-{row}"
        if not declared.steps:
            timed = dataclasses.replace(
                declared.whole, started_at=declared.started_at, ended_at=declared.ended_at
            )
            return [self._envelope(subject, timed, window, activity_id=record_id, first=True)]
        if declared.whole != Action():
            raise ProvenanceBuildError(
                "declared outside a step: with ctx.provenance.step(...) blocks, call method, "
                "used, statements, validated and activity inside one of them"
            )
        if len(declared.steps) > MAX_STEPS:
            raise ProvenanceBuildError(f"more than {MAX_STEPS} steps for one record")
        envelopes = []
        for number, action in enumerate(declared.steps, start=1):
            try:
                envelopes.append(
                    self._envelope(
                        subject,
                        action,
                        window,
                        activity_id=f"{record_id}/step-{number}",
                        first=number == 1,
                    )
                )
            except ProvenanceBuildError as exc:
                raise ProvenanceBuildError(f"step {number} ({action.activity}): {exc}") from exc
        return envelopes

    def _envelope(
        self, subject: str, action: Action, window: Window, *, activity_id: str, first: bool
    ) -> dict[str, Any]:
        if action.activity is None:
            raise ProvenanceBuildError(
                f"no activity declared: call ctx.provenance.activity(...) in process() "
                f"with one of {_ACTIVITIES}"
            )
        if action.activity not in [a.value for a in ActivityType]:
            raise ProvenanceBuildError(f"activity {action.activity!r} is not one of {_ACTIVITIES}")
        if not action.method:
            raise ProvenanceBuildError(
                "no method declared: call ctx.provenance.method('<how the result was reached>')"
                " in process()"
            )
        assert action.started_at is not None and action.ended_at is not None
        started_at = _within(action.started_at, window)
        ended_at = max(started_at, _within(action.ended_at, window))
        sources = action.sources
        if first and self._input is not None:  # where the record came from
            sources = [self._input, *(s for s in sources if s != self._input)]
        # One activity per envelope, all of them in the run's batch (build_envelope's rule).
        context = dataclasses.replace(self._context, task_id=activity_id)
        try:
            state, by, at = action.validation or (ValidationState.PENDING.value, None, None)
            envelope = build_envelope(
                context,
                kind=action.activity,
                subject=subject,
                started_at=started_at,
                ended_at=ended_at,
                method_name=action.method,
                parameters=action.parameters,
                confidence=action.confidence,
                candidate_rank=action.candidate_rank,
                statements=[StatementRef(property=p) for p in action.statements],
                sources=[
                    Source.model_validate({"id": s, "snapshot": snap, "harvested_at": when})
                    for s, snap, when in sources
                ],
                validation=Validation.model_validate({"state": state, "by": by, "at": at}),
            )
            return envelope.model_dump(mode="json", exclude_none=True)
        except (ValueError, TypeError) as exc:
            raise ProvenanceBuildError(_describe(exc)) from exc


def _within(moment: datetime, window: Window) -> datetime:
    return min(max(moment, window[0]), window[1])


def _input_source(params: RunnerParams) -> tuple[str, str, None] | None:
    """The input file as a source, pinned to its content. Without a hash it cannot be pinned."""
    file = params.input_file
    if file is None or file.sha256 is None:
        return None
    return (file.name, f"file-sha256:{file.sha256}", None)


def _subject(declared: Declared) -> str:
    if declared.subject is None:
        raise ProvenanceBuildError(
            "no subject declared: call ctx.provenance.subject(<record id>, source=...) in process()"
        )
    identifier, source = declared.subject
    text = "" if identifier is None else str(identifier).strip()
    if not text:
        raise ProvenanceBuildError("the subject id is empty")
    if _ABSOLUTE_IRI.match(text):
        return text
    if not source:
        raise ProvenanceBuildError(
            f"{text!r} is not an absolute IRI, so it needs the collection it comes from: "
            f"ctx.provenance.subject(..., source='zkm')"
        )
    if not _SOURCE.fullmatch(source):
        raise ProvenanceBuildError(
            f"source {source!r} must be a plain name: letters, digits, '.', '_' or '-'"
        )
    return f"{SUBJECT_ROOT}/{source}/{quote(text, safe='')}"


def _describe(exc: ValueError | TypeError) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(
            f"{exc.title}.{'.'.join(str(p) for p in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
    return str(exc)
