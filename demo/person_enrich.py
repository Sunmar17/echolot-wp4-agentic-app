"""Demo script for person-demo.json and people-demo.csv: import, reconcile, enrich, with
provenance per step.

Save it as a workspace's script (README.md here). Each ``ctx.provenance.step`` block becomes one
provenance envelope on the person's wiki page. The input file is not named here: the runner
records it on the first envelope. ``script_params`` ``{"algorithm": ...}`` picks the
reconciliation algorithm; ``wikifier`` when none is given.
"""

from datetime import UTC, datetime

WIKIDATA_PROPERTY = "http://www.wikidata.org/prop/direct/"


def process(record, ctx):
    ctx.provenance.subject(record["id"], source="people")

    with ctx.provenance.step("import"):
        name = record.get("name") or record.get("label") or ""
        name = name.replace('"', "").replace("\\", "").strip()
        if not name:
            raise ValueError("the record has no name or label")
        file_format = ctx.input_file.format if ctx.input_file else None
        ctx.provenance.method(
            f"{file_format}-record-import" if file_format else "record-import",
            fields=sorted(record),
        )

    algorithm = ctx.params.get("algorithm", "wikifier")
    with ctx.provenance.step("reconciliation"):
        reply = ctx.service("echolot").post(
            "/reconcile",
            json={
                "uri": record["id"],
                "name": name,
                "entity_type": record.get("type") or "person",
                "context": record.get("description", ""),
            },
            params={"algorithm": algorithm},
        )
        matches = reply["matches"]
        top = matches[0] if matches else None
        qid = top["wikidata_item_id"] if top else None
        url = top["url"] if top else None
        scored = top is not None and algorithm != "llm_based"  # llm_based's score is always 1.0
        ctx.provenance.method(
            "echolot-reconcile",
            confidence=top["score"] if scored else None,  # ranks candidates, does not verify
            candidate_rank=1 if top else None,
            algorithm=algorithm,
            candidates=len(matches),
            wikidata_id=qid,
            match_url=url,
        )

    suggestions = []
    # /enrich reads a Wikipedia article about a Wikidata item: without both, nothing to do
    if qid and url and "wikipedia.org/wiki/" in url:
        with ctx.provenance.step("enrichment"):
            enrichment = ctx.service("echolot").post(
                "/enrich", json={"wikidata_id": qid, "wikipedia_url": url}
            )
            suggestions = enrichment["suggestions"]
            proposed = [s for s in suggestions if s["status"] != "confirms"]
            ctx.provenance.method(
                "echolot-enrich",
                llm_model=enrichment["model"],
                wikidata_id=qid,
                suggestions=len(suggestions),
                new=sum(s["status"] == "new" for s in suggestions),
                conflicts=sum(s["status"] == "conflict" for s in suggestions),
            )
            ctx.provenance.used(
                enrichment["wikipedia_url"],
                snapshot=f"retrieved-{datetime.now(UTC).date().isoformat()}",
            )
            ctx.provenance.statements(
                sorted({WIKIDATA_PROPERTY + s["property_id"] for s in proposed})
            )

    return {
        "wikidata_id": qid,
        "match_title": top["title"] if top else None,
        "score": top["score"] if scored else None,
        "suggestion_count": len(suggestions),
        "suggestions": suggestions,
    }
