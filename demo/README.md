# Demo data

`people-demo.csv` is illustrative, not catalogue data: 20 people linked to Basque culture with a
made-up id, a type, an English description and, for three of them, an existing Wikidata link
(two right, Goya's deliberately wrong). Against ECHOLOT (2026-10-27) it shows the three kinds of
result the review is for. In a dry run on 2026-10-27 with the example script of
`services/echolot.md`: 2 agree (Baroja, Unamuno), 1 conflict (Goya), 14 new, mostly at score 1.0
(Picasso, Gehry, Ravel, …), 3 without a candidate (Chillida, Atxaga, Aurelio Arteta), and
confident wrong matches (Jorge Oteiza → "Oteiza" Q682821 at 1.0, Rafael Ruiz Balerdi → the
footballer Leonardo Balerdi at 0.93). ECHOLOT's answers vary a little between calls: on
2026-10-27 Aurelio Arteta matched the football manager Mikel Arteta.

## Provenance demo: import, reconciliation and enrichment

`person-demo.json` (one person) or `people-demo.csv`, with the script `person_enrich.py`: each of
the three actions on a person becomes a provenance envelope on that person's wiki page
(`Provenance/wp4/people/<id>`).

Needs: ECHOLOT, with a key for the reconciliation algorithm (a Wikifier key by default, the
user's or the server's) and a language model for `/enrich`; a `services.toml` that names it; and
a NeoWiki in the runner's environment (`ECHOLOT_NEOWIKI_*`, docs/runner-host.md). The runner
needs Linux or macOS.

1. Upload one of the two files to a workspace.
2. Open the workspace's script, paste `person_enrich.py` into the editor and save.
3. Run it on the file. The envelopes name whichever file was chosen: the runner records it.

Only Wikifier's matches are enriched, since `/enrich` reads the Wikipedia article a match links
to. `script_params` `{"algorithm": "rule_based"}` tries another reconciliation algorithm.
