"""``ctx.provenance``: the script declares in its worker, the harness builds an envelope per ok
record and writes it to NeoWiki (docs/PLAN.md 7.1).

The writer is injected (``provenance_writer=``), so no wiki is needed. NeoWikiClient's own
behaviour is tested in the echolot-neowiki-client package.
"""

from __future__ import annotations

import itertools
import logging
import re
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from echolot_neowiki_client.client import NeoWikiError

from echolot_runner.declarations import Provenance
from echolot_runner.harness import WINDOW_PER_WORKER, RunFailed, _Provenance, run
from echolot_runner.params import RunnerParams
from echolot_runner.provenance import MAX_STEPS, EnvelopeBuilder, ProvenanceBuildError

from .conftest import FakeWorld, params

SUBJECT = 'ctx.provenance.subject(record["id"], source="zkm")'
ACTIVITY = 'ctx.provenance.activity("reconciliation")'
METHOD = 'ctx.provenance.method("echolot-reconcile")'


def script(*calls: str) -> str:
    body = "".join(f"    {call}\n" for call in calls)
    return f"def process(record, ctx):\n{body}    return {{}}\n"


class FakeWiki:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.envelopes: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def append(self, envelope: dict[str, Any]) -> dict[str, Any]:
        if self.error:
            raise self.error
        with self._lock:
            self.envelopes.append(envelope)
        return {"page": "Provenance/x", "revision": 1, "url": "http://wiki.test/h"}


def go(code: str, records: list[dict[str, Any]], wiki: FakeWiki, **extra: Any) -> FakeWorld:
    world = FakeWorld(records=records)
    run(params(code, **extra), http=world.client(), services={}, provenance_writer=wiki)
    return world


def test_each_ok_record_gets_one_envelope() -> None:
    code = (
        "def process(record, ctx):\n"
        f"    {SUBJECT}\n"
        f"    {ACTIVITY}\n"
        '    ctx.provenance.method("echolot-reconcile", confidence=0.9, candidate_rank=1,'
        " candidates=3)\n"
        '    return {"top": record["id"]}\n'
    )
    wiki = FakeWiki()
    world = go(code, [{"id": "101"}, {"id": "102"}], wiki, script_sha256="ab" * 32)

    first = world.lines()[0]
    assert first == {"_row": 0, "_status": "ok", "_error": None, "top": "101", "_ms": first["_ms"]}
    by_subject = {e["target"]["subject"]: e for e in wiki.envelopes}
    assert set(by_subject) == {
        "https://demo.echolot.eu/wp4/zkm/101",
        "https://demo.echolot.eu/wp4/zkm/102",
    }
    envelope = by_subject["https://demo.echolot.eu/wp4/zkm/101"]
    assert envelope["activity"]["type"] == "reconciliation"
    assert envelope["activity"]["id"] == "r1/row-0"
    assert envelope["activity"]["batch_of"] == "r1"
    agent = envelope["agents"][0]
    assert (agent["type"], agent["role"], agent["id"], agent["model"]) == (
        "software",
        "executed",
        "echolot-wp4-runner",
        "workspace-script@abababababab",
    )
    assert agent["config_hash"].startswith("sha256:")
    assert envelope["method"] == {
        "name": "echolot-reconcile",
        "parameters": {"candidates": 3},
        "confidence": 0.9,
        "candidate_rank": 1,
    }
    # The service only proposes candidates; a person confirms.
    assert envelope["validation"] == {"state": "pending"}


@pytest.mark.parametrize(
    ("call", "subject"),
    [
        (
            'ctx.provenance.subject("http://viaf.org/viaf/24668337")',
            "http://viaf.org/viaf/24668337",
        ),
        (
            'ctx.provenance.subject("a b/c", source="zkm")',
            "https://demo.echolot.eu/wp4/zkm/a%20b%2Fc",
        ),
        ('ctx.provenance.subject(102, source="zkm")', "https://demo.echolot.eu/wp4/zkm/102"),
    ],
)
def test_the_subject_rule(call: str, subject: str) -> None:
    wiki = FakeWiki()
    go(script(call, ACTIVITY, METHOD), [{"id": "7"}], wiki)
    assert wiki.envelopes[0]["target"]["subject"] == subject


def test_optional_declarations_reach_the_envelope() -> None:
    wiki = FakeWiki()
    go(
        script(
            SUBJECT,
            ACTIVITY,
            METHOD,
            'ctx.provenance.used("https://www.wikidata.org/", snapshot="2026-02-01")',
            'ctx.provenance.statements(["http://purl.org/dc/terms/creator"])',
            'ctx.provenance.validated("human_accepted", by="https://orcid.org/0000-0002-1825-0097")',
        ),
        [{"id": "7"}],
        wiki,
    )
    envelope = wiki.envelopes[0]
    assert envelope["sources"] == [{"id": "https://www.wikidata.org/", "snapshot": "2026-02-01"}]
    assert envelope["target"]["statements"] == [{"property": "http://purl.org/dc/terms/creator"}]
    assert envelope["validation"] == {
        "state": "human_accepted",
        "by": "https://orcid.org/0000-0002-1825-0097",
    }


@pytest.mark.parametrize(
    ("calls", "message"),
    [
        ((ACTIVITY, METHOD), "ProvenanceBuildError: no subject declared"),
        ((SUBJECT, METHOD), "ProvenanceBuildError: no activity declared"),
        ((SUBJECT, ACTIVITY), "ProvenanceBuildError: no method declared"),
        (
            ('ctx.provenance.subject(record["id"])', ACTIVITY, METHOD),
            "ProvenanceBuildError: '7' is not an absolute IRI",
        ),
        (
            ('ctx.provenance.subject(record["id"], source="zk m")', ACTIVITY, METHOD),
            "ProvenanceBuildError: source 'zk m' must be a plain name",
        ),
        (
            ('ctx.provenance.subject("", source="zkm")', ACTIVITY, METHOD),
            "ProvenanceBuildError: the subject id is empty",
        ),
        (
            (SUBJECT, 'ctx.provenance.activity("guess")', METHOD),
            "ProvenanceBuildError: activity 'guess' is not one of",
        ),
        (
            (SUBJECT, ACTIVITY, 'ctx.provenance.method("m", confidence=1.5)'),
            "ProvenanceBuildError: Method.confidence:",
        ),
        (
            (SUBJECT, ACTIVITY, METHOD, 'ctx.provenance.statements(["creator"])'),
            "ProvenanceBuildError: StatementRef.property:",
        ),
    ],
)
def test_what_cannot_be_built_fails_the_record(calls: tuple[str, ...], message: str) -> None:
    wiki = FakeWiki()
    world = go(script(*calls), [{"id": "7"}], wiki)
    line = world.lines()[0]
    assert line["_status"] == "error"
    assert line["_error"].startswith(message), line["_error"]
    assert wiki.envelopes == []


@pytest.mark.parametrize("writer", [None, "environment"])
def test_with_provenance_off_nothing_is_required(writer: Any) -> None:
    world = FakeWorld(records=[{"id": "7"}])
    run(params(script(ACTIVITY)), http=world.client(), services={}, provenance_writer=writer)
    assert world.lines()[0]["_status"] == "ok"


def test_a_failing_record_writes_no_envelope() -> None:
    wiki = FakeWiki()
    world = go(
        script(SUBJECT, ACTIVITY, METHOD, 'raise ValueError("bad row")'), [{"id": "7"}], wiki
    )
    assert world.lines()[0]["_error"] == "ValueError: bad row"
    assert wiki.envelopes == []


def test_a_wiki_failure_is_logged_and_the_record_stays_ok(caplog: pytest.LogCaptureFixture) -> None:
    wiki = FakeWiki(error=NeoWikiError("wiki down"))
    with caplog.at_level(logging.INFO, logger="echolot_runner"):
        world = go(script(SUBJECT, ACTIVITY, METHOD), [{"id": "7"}], wiki)
    assert world.lines()[0]["_status"] == "ok"
    assert "row 0: provenance not written to NeoWiki: NeoWikiError: wiki down" in caplog.text
    assert "0 written to NeoWiki, 1 not written" in caplog.text


def test_parallel_records_keep_their_own_declarations() -> None:
    racing = (
        "import time\n"
        "def process(record, ctx):\n"
        f"    {SUBJECT}\n"
        "    time.sleep(0.001)\n"
        f"    {ACTIVITY}\n"
        '    ctx.provenance.method("m", candidate_rank=int(record["id"]) + 1)\n'
        "    return {}\n"
    )
    wiki = FakeWiki()
    go(racing, [{"id": str(i)} for i in range(200)], wiki, concurrency=16)
    assert len(wiki.envelopes) == 200
    for envelope in wiki.envelopes:
        row = int(envelope["activity"]["id"].rsplit("-", 1)[1])
        assert envelope["target"]["subject"] == f"https://demo.echolot.eu/wp4/zkm/{row}"
        assert envelope["method"]["candidate_rank"] == row + 1


STEPS = (
    "def process(record, ctx):\n"
    f"    {SUBJECT}\n"
    '    with ctx.provenance.step("import"):\n'
    '        ctx.provenance.method("json-record-import")\n'
    '        ctx.provenance.used("people.json", snapshot="v1")\n'
    '    with ctx.provenance.step("reconciliation"):\n'
    '        ctx.provenance.method("echolot-reconcile", confidence=0.5, candidate_rank=1)\n'
    '    if record["id"] == "7":\n'
    '        with ctx.provenance.step("enrichment"):\n'
    '            ctx.provenance.method("echolot-enrich")\n'
    "    return {}\n"
)


def test_each_step_gets_its_own_envelope_in_order() -> None:
    wiki = FakeWiki()
    go(STEPS, [{"id": "7"}], wiki)
    imported, reconciled, enriched = wiki.envelopes
    activities = [e["activity"] for e in wiki.envelopes]
    assert [a["type"] for a in activities] == ["import", "reconciliation", "enrichment"]
    assert [a["id"] for a in activities] == [f"r1/row-0/step-{n}" for n in (1, 2, 3)]
    assert {a["batch_of"] for a in activities} == {"r1"}
    assert {e["target"]["subject"] for e in wiki.envelopes} == {"https://demo.echolot.eu/wp4/zkm/7"}
    # what is declared in one block stays in that step
    assert imported["sources"] == [{"id": "people.json", "snapshot": "v1"}]
    assert reconciled["sources"] == enriched["sources"] == []
    assert reconciled["method"]["confidence"] == 0.5
    assert "confidence" not in enriched["method"]
    for earlier, later in itertools.pairwise(activities):
        assert earlier["started_at"] <= earlier["ended_at"] <= later["started_at"]


def test_a_skipped_step_writes_nothing_for_it() -> None:
    wiki = FakeWiki()
    go(STEPS, [{"id": "8"}], wiki)
    assert [e["activity"]["type"] for e in wiki.envelopes] == ["import", "reconciliation"]


def test_a_step_that_raised_and_was_caught_is_not_recorded() -> None:
    code = (
        "def process(record, ctx):\n"
        f"    {SUBJECT}\n"
        '    with ctx.provenance.step("import"):\n'
        '        ctx.provenance.method("json-record-import")\n'
        "    try:\n"
        '        with ctx.provenance.step("enrichment"):\n'
        '            raise ValueError("service down")\n'
        "    except ValueError:\n"
        "        pass\n"
        "    return {}\n"
    )
    wiki = FakeWiki()
    world = go(code, [{"id": "7"}], wiki)
    assert world.lines()[0]["_status"] == "ok"
    assert [e["activity"]["type"] for e in wiki.envelopes] == ["import"]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            '    with ctx.provenance.step("import"):\n'
            '        ctx.provenance.method("m")\n'
            '    with ctx.provenance.step("enrichment"):\n'
            "        pass\n",
            "ProvenanceBuildError: step 2 (enrichment): no method declared",
        ),
        (
            '    with ctx.provenance.step("guess"):\n        ctx.provenance.method("m")\n',
            "ProvenanceBuildError: step 1 (guess): activity 'guess' is not one of",
        ),
        (
            '    with ctx.provenance.step("import"):\n'
            '        ctx.provenance.method("m")\n'
            '    ctx.provenance.used("people.json", snapshot="v1")\n',
            "ProvenanceBuildError: declared outside a step",
        ),
        (
            '    with ctx.provenance.step("import"):\n'
            '        with ctx.provenance.step("enrichment"):\n'
            "            pass\n",
            "RuntimeError: ctx.provenance.step(...) blocks cannot be nested",
        ),
    ],
)
def test_a_bad_step_fails_the_record_and_writes_none(body: str, message: str) -> None:
    wiki = FakeWiki()
    code = f"def process(record, ctx):\n    {SUBJECT}\n{body}    return {{}}\n"
    world = go(code, [{"id": "7"}], wiki)
    line = world.lines()[0]
    assert line["_status"] == "error"
    assert line["_error"].startswith(message), line["_error"]
    assert wiki.envelopes == []


def test_steps_are_accepted_with_provenance_off() -> None:
    world = FakeWorld(records=[{"id": "7"}])
    run(params(STEPS), http=world.client(), services={}, provenance_writer=None)
    assert world.lines()[0]["_status"] == "ok"


def test_provenance_in_setup_fails_the_run() -> None:
    code = (
        "def setup(ctx):\n    ctx.provenance.activity('import')\n"
        "def process(r, c):\n    return {}\n"
    )
    expected = re.escape("setup failed: RuntimeError: ctx.provenance describes one record")
    with pytest.raises(RunFailed, match=expected):
        go(code, [{"id": "7"}], FakeWiki())


def test_a_half_configured_wiki_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ECHOLOT_NEOWIKI_URL", "http://wiki.test/w")
    world = FakeWorld(records=[{"id": "7"}])
    with pytest.raises(RunFailed, match="NeoWiki is not fully configured on this runner host"):
        run(params(script()), http=world.client(), services={})
    assert world.result is None


# ------------------------------------------------------------------ the input file

INPUT = {"name": "people.csv", "sha256": "ab" * 32, "format": "csv"}
FILE_SOURCE = {"id": "people.csv", "snapshot": f"file-sha256:{'ab' * 32}"}


def test_the_input_file_is_a_source_without_the_script_naming_it() -> None:
    wiki = FakeWiki()
    go(script(SUBJECT, ACTIVITY, METHOD), [{"id": "1"}], wiki, input_file=INPUT)
    assert wiki.envelopes[0]["sources"] == [FILE_SOURCE]


def test_with_steps_only_the_first_envelope_names_the_input_file() -> None:
    wiki = FakeWiki()
    go(STEPS, [{"id": "1"}], wiki, input_file=INPUT)
    named = [FILE_SOURCE in e.get("sources", []) for e in wiki.envelopes]
    assert named == [True] + [False] * (len(wiki.envelopes) - 1)
    assert len(wiki.envelopes) > 1


def test_declared_sources_are_kept_and_the_file_is_not_repeated() -> None:
    wiki = FakeWiki()
    repeat = f'ctx.provenance.used("people.csv", snapshot="file-sha256:{"ab" * 32}")'
    other = 'ctx.provenance.used("wikidata", snapshot="2026-12-01")'
    go(script(SUBJECT, ACTIVITY, METHOD, repeat, other), [{"id": "1"}], wiki, input_file=INPUT)
    assert wiki.envelopes[0]["sources"] == [
        FILE_SOURCE,
        {"id": "wikidata", "snapshot": "2026-12-01"},
    ]


@pytest.mark.parametrize("input_file", [None, {"name": "people.csv", "sha256": None}])
def test_without_a_named_and_hashed_file_no_source_is_added(input_file: Any) -> None:
    wiki = FakeWiki()
    go(script(SUBJECT, ACTIVITY, METHOD), [{"id": "1"}], wiki, input_file=input_file)
    assert not wiki.envelopes[0].get("sources")


def test_the_script_can_read_the_input_file() -> None:
    read = 'return {"seen": ctx.input_file and ctx.input_file.format}'
    code = script(SUBJECT, ACTIVITY, METHOD, read)
    named = go(code, [{"id": "1"}], FakeWiki(), input_file=INPUT)
    unnamed = go(code, [{"id": "1"}], FakeWiki())
    assert named.lines()[0]["seen"] == "csv"
    assert unnamed.lines()[0]["seen"] is None


# ------------------------------------------------------------------ the worker and the harness


def test_the_worker_loads_nothing_that_writes_provenance() -> None:
    code = (
        "import sys\n"
        "def process(record, ctx):\n"
        f"    {SUBJECT}\n"
        f"    {ACTIVITY}\n"
        f"    {METHOD}\n"
        "    ours = ('echolot', 'httpx', 'pydantic')\n"
        "    return {'loaded': sorted(m for m in sys.modules if m.startswith(ours))}\n"
    )
    wiki = FakeWiki()
    world = go(code, [{"id": "1"}], wiki)
    assert world.lines()[0]["loaded"] == [
        "echolot_runner",
        "echolot_runner.context",
        "echolot_runner.declarations",
        "echolot_runner.protocol",
    ]
    assert len(wiki.envelopes) == 1


def test_the_agents_single_requests_record_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    # service_call's own script declares nothing, and a wiki problem must not stop it
    monkeypatch.setenv("ECHOLOT_NEOWIKI_URL", "http://wiki.test/w")
    world = FakeWorld(records=[{"id": "7"}])
    run(params(script(), provenance=False), http=world.client(), services={})
    assert world.lines()[0]["_status"] == "ok"
    wiki = FakeWiki()
    go(script(SUBJECT, ACTIVITY, METHOD), [{"id": "7"}], wiki, provenance=False)
    assert wiki.envelopes == []


def test_more_steps_than_a_record_may_have() -> None:
    code = (
        "def process(record, ctx):\n"
        f"    {SUBJECT}\n"
        f"    for n in range({MAX_STEPS + 1}):\n"
        '        with ctx.provenance.step("enrichment"):\n'
        '            ctx.provenance.method("m")\n'
        "    return {}\n"
    )
    wiki = FakeWiki()
    world = go(code, [{"id": "7"}], wiki)
    assert world.lines()[0]["_error"] == (
        f"ProvenanceBuildError: more than {MAX_STEPS} steps for one record"
    )
    assert wiki.envelopes == []


def test_the_summary_counts_a_record_that_cannot_be_built_as_an_error() -> None:
    world = FakeWorld(records=[{"id": "7"}, {"id": ""}])
    wiki = FakeWiki()
    summary = run(
        params(script(SUBJECT, ACTIVITY, METHOD)),
        http=world.client(),
        services={},
        provenance_writer=wiki,
    )
    assert (summary["ok"], summary["error"]) == (1, 1)
    assert world.progress[-1] == {"done": 2, "total": 2, "ok": 1, "error": 1}
    assert len(wiki.envelopes) == 1


def test_at_most_a_window_of_records_waits_for_the_wiki() -> None:
    release = threading.Event()

    class StuckWiki(FakeWiki):
        def append(self, envelope: dict[str, Any]) -> dict[str, Any]:
            release.wait(10)
            return super().append(envelope)

    wiki = StuckWiki()
    keeper = _Provenance(RunnerParams.from_dict(params(script(), concurrency=1)), wiki)
    taken: list[int] = []

    def results_come_in() -> None:
        for row in range(10):
            collector = Provenance()
            declared = collector.begin()
            collector.subject(row, source="zkm")
            collector.activity("import")
            collector.method("m")
            now = datetime.now(UTC)
            keeper.record(
                {"_row": row, "_status": "ok"}, declared.to_wire(now, now), 100, (now, now)
            )
            taken.append(row)

    thread = threading.Thread(target=results_come_in, daemon=True)
    thread.start()
    thread.join(0.5)
    assert thread.is_alive() and len(taken) == WINDOW_PER_WORKER  # it waits for the wiki

    release.set()
    thread.join(10)
    keeper.finish()
    assert len(wiki.envelopes) == 10


def builder() -> EnvelopeBuilder:
    return EnvelopeBuilder(RunnerParams.from_dict(params(script())))


@pytest.mark.parametrize(
    "garbage",
    [
        None,
        "x",
        {},
        {"subject": 1, "whole": {}, "steps": [], "started_at": "?", "ended_at": "?"},
        {"subject": None, "whole": {"unknown": 1}, "steps": []},
    ],
)
def test_declarations_that_cannot_be_read_fail_the_record(garbage: Any) -> None:
    now = datetime.now(UTC)
    with pytest.raises(ProvenanceBuildError, match="the declarations cannot be read"):
        builder().build(garbage, row=0, window=(now, now))


def test_a_scripts_times_stay_within_what_the_harness_saw() -> None:
    sent = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    back = sent + timedelta(seconds=5)
    collector = Provenance()
    declared = collector.begin()
    collector.subject("7", source="zkm")
    collector.activity("import")
    collector.method("m")
    wire = declared.to_wire(sent - timedelta(days=400), back + timedelta(days=400))

    [envelope] = builder().build(wire, row=0, window=(sent, back))

    times = [envelope["activity"][name] for name in ("started_at", "ended_at")]
    assert [datetime.fromisoformat(moment) for moment in times] == [sent, back]
