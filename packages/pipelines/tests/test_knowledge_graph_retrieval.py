from pathlib import Path

from kotekomi_pipelines.cli import main
from pytest import MonkeyPatch, raises


def test_graph_retrieval_commands_route_to_the_public_pipeline(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}

    def build(**kwargs: object) -> int:
        captured.update(kwargs)
        return 0

    def query(**kwargs: object) -> int:
        captured.update(kwargs)
        return 0

    monkeypatch.setattr("kotekomi_pipelines.cli.build_knowledge_graph_retrieval_index", build)
    assert main(["retrieval", "build-graph", "--ledger-path", str(tmp_path / "ledger.sqlite")]) == 0
    assert captured["rebuild"] is False

    monkeypatch.setattr("kotekomi_pipelines.cli.query_knowledge_graph_retrieval_index", query)
    assert (
        main(
            [
                "retrieval",
                "query-graph",
                "--ledger-path",
                str(tmp_path / "ledger.sqlite"),
                "--seed",
                "Anthropic",
                "--maximum-hops",
                "2",
                "--maximum-hits",
                "5",
                "--context-profile",
                "retrieval-validation-v1",
            ]
        )
        == 0
    )
    assert captured["seed"] == "Anthropic"
    assert captured["maximum_hops"] == 2
    args = [
        "retrieval",
        "query-graph",
        "--seed-assertion",
        "ast_exact",
        "--maximum-hits",
        "5",
        "--context-profile",
        "retrieval-validation-v1",
    ]
    assert main(args) == 0
    assert captured["seed"] is None and captured["seed_assertion_id"] == "ast_exact"
    with raises(SystemExit):
        main([*args, "--seed", "Anthropic"])


def test_cross_plane_query_routes_one_free_text_query_to_the_public_pipeline(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}

    def query(**kwargs: object) -> int:
        captured.update(kwargs)
        return 0

    monkeypatch.setattr("kotekomi_pipelines.cli.query_cross_plane_retrieval_index", query)
    assert (
        main(
            [
                "retrieval",
                "query-cross-plane",
                "--ledger-path",
                str(tmp_path / "ledger.sqlite"),
                "--query",
                "Anthropic",
            ]
        )
        == 0
    )
    assert captured["query"] == "Anthropic"


def test_cross_plane_query_rejects_caller_supplied_plane_limits() -> None:
    with raises(SystemExit):
        main(
            [
                "retrieval",
                "query-cross-plane",
                "--query",
                "Anthropic",
                "--maximum-hits",
                "5",
            ]
        )


def test_evidence_graph_commands_route_to_the_public_pipeline(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}

    def build(**kwargs: object) -> int:
        captured.update(kwargs)
        return 0

    monkeypatch.setattr("kotekomi_pipelines.cli.build_evidence_graph_projection_index", build)
    assert (
        main(
            [
                "retrieval",
                "build-graph-evidence",
                "--ledger-path",
                str(tmp_path / "ledger.sqlite"),
                "--rebuild",
                "--as-of",
                "2026-08-20T12:00:00Z",
            ]
        )
        == 0
    )
    assert captured["rebuild"] is True
    assert str(captured["as_of"]) == "2026-08-20 12:00:00+00:00"

    def explain(**kwargs: object) -> int:
        captured.update(kwargs)
        return 0

    monkeypatch.setattr("kotekomi_pipelines.cli.explain_evidence_graph_relationship_index", explain)
    assert (
        main(
            [
                "retrieval",
                "explain-graph-relationship",
                "--ledger-path",
                str(tmp_path / "ledger.sqlite"),
                "--relationship-id",
                "rel_policy",
                "--as-of",
                "2026-08-20T12:00:00Z",
                "--context-profile",
                "retrieval-validation-v1",
            ]
        )
        == 0
    )
    assert captured["relationship_id"] == "rel_policy"
    assert str(captured["as_of"]) == "2026-08-20 12:00:00+00:00"


def test_evidence_graph_temporal_commands_reject_a_timestamp_without_an_offset() -> None:
    with raises(SystemExit):
        main(
            [
                "retrieval",
                "build-graph-evidence",
                "--as-of",
                "2026-08-20T12:00:00",
            ]
        )
