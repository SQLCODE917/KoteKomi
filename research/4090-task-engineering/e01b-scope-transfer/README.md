# Source-owned scope transfer

The prototype checks an independently authored source record, freezes it under an exact digest, and carries its source-owned scope and provenance into a pending assertion. A valid inherit intent binds a proposition, its directed core, role occurrences, and the exact version of its source record. The pending receipt preserves the original operator graph, adjudication status, and evidence. Truth stays unassessed and publication stays disabled.

A record with unresolved scope, a provisional status, stale identity, invalid source bytes, or a broken graph holds. An explicit override requires independently verified source evidence and exact agreement with the proposed typed scope and graph. The prototype has no model or service dependency.

## Replay the invented fixtures

Run from this directory with Python 3.10 or newer.

    python3 -B -m unittest -v

To replay only the end-to-end freeze, inherit, and wrong-seal control:

    python3 -B -m unittest -v test_graph.GraphTest.test_cli_freeze_round_trip_and_frozen_mismatch

The tests construct their own invented text, exact UTF-8 occurrences, scope graphs, and candidate intents in an isolated temporary directory. The end-to-end test invokes the same CLI used for a source draft and its intents.

    python3 -B scope_graph.py freeze DOCUMENTS.json SOURCE.DRAFT.jsonl SOURCE.FROZEN.jsonl
    python3 -B scope_graph.py materialize DOCUMENTS.json SOURCE.FROZEN.jsonl INTENTS.jsonl --frozen-sha256 CATALOG_SHA256

DOCUMENTS.json maps opaque document IDs to files containing the original bytes. Each source row includes the record ID and revision, source and directed core identities, exact anchor and argument occurrence evidence, adjudication status, typed scope, and ordered modifier graph. The freeze command prints the catalog SHA-256 for the next command. Inherit intents supply the expected source, proposition, core and frozen record reference. Override intents add an independent source reference, its expected identity, and the proposed typed values and graph. The test fixtures in test_graph.py give complete examples.

## Upstream lineage

| Sealed ancestor | SHA-256 of its manifest |
| --- | --- |
| E01b scope graph transfer | 06a143b073adbd471272c8e6cbed2e0f9741d374f5f221577b5eb8d4a1f823ee |
| E01 reference and receipt implementation | 83952ad11da15e402262c9286d6e91cabd4290ad7cdd7c0a84b78e1360c118db |
| V2 source evidence and typed scope validation | 992f632234b382d89731a09ad18b88437fa4cfe3a5a8cb60f43742d5acec16d9 |

The public port replaces the original workspace-specific dependency loader with local imports. The transfer implementation below that loader and the synthetic tests are byte-identical. Five required E01 binding and receipt definitions and 23 required V2 definitions are copied byte for byte. No other ancestor code or artifacts are needed at replay time.
