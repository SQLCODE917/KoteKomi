from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from kotekomi_adapters.correlated_worker_transport import CorrelatedWorkerExchange
from kotekomi_adapters.refined_entity_linking import (
    REFINED_ENTITY_SET,
    REFINED_MODEL_ID,
    REFINED_MODEL_REVISION,
    REFINED_PACKAGE_REVISION,
    REFINED_RESOURCE_MANIFEST_SHA256,
    REFINED_RUNTIME_IDENTITY,
    RefinedEntityLinkingAdapter,
    RefinedEntityLinkingConfig,
    RefinedEntityLinkingWorkerError,
)
from kotekomi_application.hybrid_entity_grounding import (
    EntityLinkCandidateKind,
    EntityLinkerIdentity,
    EntityLinkingInput,
    EntityLinkMention,
)


class FakeTransport:
    def __init__(self, response: dict[str, object]) -> None:
        self.response = response
        self.requests: list[dict[str, object]] = []
        self.discarded = False

    def request(self, payload: dict[str, object]) -> CorrelatedWorkerExchange:
        self.requests.append(payload)
        request_id = "rwr_11111111111111111111111111111111"
        raw_output = json.dumps(
            {
                "schema_version": "model_worker_exchange_v1",
                "request_id": request_id,
                "payload": self.response,
            },
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        return CorrelatedWorkerExchange(request_id, self.response, raw_output)

    def discard(self) -> None:
        self.discarded = True

    def close(self) -> None:
        pass


def test_refined_linker_sends_offline_caller_spans_and_preserves_all_ranks() -> None:
    source = "NIST worked."
    request = _request(source)
    transport = FakeTransport(_response(request))
    adapter = RefinedEntityLinkingAdapter(_config(), transport=transport)

    execution = adapter.link(request)

    assert transport.requests[0]["download_files"] is False
    assert transport.requests[0]["options"] == {
        "apply_class_check": True,
        "prune_ner_types": True,
        "return_special_spans": False,
    }
    candidates = execution.batch.evidences[0].candidates
    assert execution.batch.evidences[0].coarse_mention_type == "ORG"
    assert execution.batch.evidences[0].linked_entity_classes is not None
    assert execution.batch.evidences[0].linked_entity_classes.wikidata_id == "Q176691"
    assert [
        item.class_id for item in execution.batch.evidences[0].linked_entity_classes.classes
    ] == ["Q43229"]
    assert [(item.rank, item.kind, item.wikidata_id) for item in candidates] == [
        (1, EntityLinkCandidateKind.KNOWLEDGE_BASE_ENTITY, "Q176691"),
        (2, EntityLinkCandidateKind.NIL, None),
    ]
    assert candidates[0].wikipedia_title == "National Institute of Standards and Technology"
    types = execution.batch.evidences[0].type_evidence
    assert types is not None and types.failed_class_check is False
    assert types.predicted_types[0].class_id == "Q43229"
    assert types.predicted_types[0].confidence == 0.92
    assert execution.raw_output


@pytest.mark.parametrize(
    "failure",
    ["rank", "duplicate", "title", "source", "nonfinite", "class_identity", "class_order"],
)
def test_refined_linker_rejects_malformed_external_output(failure: str) -> None:
    source = "NIST worked."
    request = _request(source)
    response = _response(request)
    evidence = response["evidences"][0]  # type: ignore[index]
    candidates = evidence["candidates"]  # type: ignore[index]
    if failure == "rank":
        candidates[0]["rank"] = 2  # type: ignore[index]
    elif failure == "duplicate":
        candidates[1] = dict(candidates[0], rank=2)  # type: ignore[index]
    elif failure == "title":
        candidates[0]["wikipedia_title_wikidata_id"] = "Q1"  # type: ignore[index]
    elif failure == "source":
        evidence["returned_text"] = "NISX"  # type: ignore[index]
    elif failure == "nonfinite":
        candidates[0]["score"] = "NaN"  # type: ignore[index]
    elif failure == "class_identity":
        evidence["linked_entity_classes"]["wikidata_id"] = "Q1"  # type: ignore[index]
    else:
        evidence["linked_entity_classes"]["classes"] = [  # type: ignore[index]
            {"class_id": "Q5", "label": "human"},
            {"class_id": "Q43229", "label": "organization"},
        ]

    transport = FakeTransport(response)
    adapter = RefinedEntityLinkingAdapter(_config(), transport=transport)

    with pytest.raises(ValueError):
        adapter.link(request)

    assert transport.discarded is True


def test_refined_linker_exposes_typed_worker_failure() -> None:
    transport = FakeTransport(
        {
            "schema_version": "refined_entity_linking_response_v4",
            "status": "blocked",
            "failure": "resources_unavailable",
            "diagnostics": ["Pinned resources are unavailable."],
        }
    )
    adapter = RefinedEntityLinkingAdapter(
        _config(),
        transport=transport,
    )

    with pytest.raises(RefinedEntityLinkingWorkerError) as captured:
        adapter.link(_request("NIST worked."))

    assert captured.value.failure == "resources_unavailable"
    assert captured.value.raw_output
    assert transport.discarded is False


def test_worker_looks_up_each_ranked_title_by_its_own_wikidata_id() -> None:
    worker = _load_worker_module()
    processor = SimpleNamespace(
        preprocessor=SimpleNamespace(qcode_to_wiki={"Q1": "Universe", "Q2": "Earth"})
    )
    entity = SimpleNamespace(
        wikidata_entity_id="Q2",
        human_readable_name="Earth",
        parsed_string=None,
    )

    result = worker._ranked_candidate(processor, 2, entity, 0.25)

    assert result["wikidata_id"] == "Q2"
    assert result["wikipedia_title"] == "Earth"
    assert result["wikipedia_title_wikidata_id"] == "Q2"


def test_worker_does_not_duplicate_nil_when_refined_already_ranked_it() -> None:
    worker = _load_worker_module()
    nil_entity = SimpleNamespace(wikidata_entity_id=None)
    span = SimpleNamespace(
        predicted_entity=nil_entity,
        predicted_entity_types=[("Q43229", "organization", 0.92)],
        failed_class_check=None,
        entity_linking_model_confidence_score=0.4,
        top_k_predicted_entities=[(nil_entity, 0.4)],
        coarse_mention_type="ORG",
        text="Michael",
        start=0,
        ln=7,
    )
    processor = SimpleNamespace(preprocessor=SimpleNamespace(qcode_to_wiki={}))

    evidence = worker._evidence(processor, "mnc_fixture", span)

    assert [item["kind"] for item in evidence["candidates"]] == ["nil"]
    assert evidence["coarse_mention_type"] == "ORG"
    assert evidence["linked_entity_classes"] is None
    assert evidence["type_evidence"]["failed_class_check"] is None
    assert evidence["type_evidence"]["predicted_types"][0]["class_id"] == "Q43229"


def test_worker_exposes_sorted_wikidata_classes_for_predicted_identity() -> None:
    worker = _load_worker_module()
    class_row = SimpleNamespace(tolist=lambda: [2, 1, 3, 0])

    def get_classes_idx_for_qcode_batch(qcodes: list[str]) -> tuple[object, ...]:
        assert qcodes == ["Q176691"]
        return (class_row,)

    processor = SimpleNamespace(
        preprocessor=SimpleNamespace(
            class_handler=SimpleNamespace(
                get_classes_idx_for_qcode_batch=get_classes_idx_for_qcode_batch
            ),
            index_to_class={1: "Q43229", 2: "<country,Q30>", 3: "Q5"},
            class_to_label={"Q43229": "organization", "Q5": "human"},
        )
    )

    result = worker._linked_entity_classes(processor, "Q176691")

    assert result == {
        "wikidata_id": "Q176691",
        "classes": [
            {"class_id": "Q43229", "label": "organization"},
            {"class_id": "Q5", "label": "human"},
        ],
    }


def test_worker_exchange_echoes_request_id_for_success_and_failure() -> None:
    worker = _load_worker_module()
    request_id = "rwr_11111111111111111111111111111111"

    observed_id, payload = worker._exchange_request(
        {
            "schema_version": "model_worker_exchange_v1",
            "request_id": request_id,
            "payload": {"fixture": True},
        }
    )

    assert observed_id == request_id
    assert payload == {"fixture": True}
    for status in ("completed", "blocked"):
        assert worker._exchange_response(request_id, {"status": status}) == {
            "schema_version": "model_worker_exchange_v1",
            "request_id": request_id,
            "payload": {"status": status},
        }


def _request(source: str) -> EntityLinkingInput:
    return EntityLinkingInput(
        source_segment_id="src_fixture",
        source_text_sha256=hashlib.sha256(source.encode()).hexdigest(),
        source_text=source,
        mentions=(EntityLinkMention(candidate_id="mnc_" + "1" * 24, text="NIST", start=0, end=4),),
    )


def _config() -> RefinedEntityLinkingConfig:
    return RefinedEntityLinkingConfig(
        python_executable=Path("/worker/bin/python"),
        worker_script=Path("/worker/refined_entity_linking_worker.py"),
        data_dir=Path("/worker/resources"),
    )


def _response(request: EntityLinkingInput) -> dict[str, object]:
    return {
        "schema_version": "refined_entity_linking_response_v4",
        "status": "completed",
        "identity": EntityLinkerIdentity(
            producer_id="refined:1.0",
            model_id=REFINED_MODEL_ID,
            model_revision=REFINED_MODEL_REVISION,
            entity_set=REFINED_ENTITY_SET,
            package_revision=REFINED_PACKAGE_REVISION,
            resource_manifest_sha256=REFINED_RESOURCE_MANIFEST_SHA256,
            runtime_identity=REFINED_RUNTIME_IDENTITY,
            timeout_seconds=300.0,
        ).model_dump(mode="json"),
        "load_elapsed_ms": 100,
        "inference_elapsed_ms": 20,
        "evidences": [
            {
                "candidate_id": request.mentions[0].candidate_id,
                "returned_text": "NIST",
                "start": 0,
                "end": 4,
                "coarse_mention_type": "ORG",
                "type_evidence": {
                    "predicted_types": [
                        {"class_id": "Q43229", "label": "organization", "confidence": 0.92}
                    ],
                    "failed_class_check": False,
                },
                "linked_entity_classes": {
                    "wikidata_id": "Q176691",
                    "classes": [{"class_id": "Q43229", "label": "organization"}],
                },
                "candidates": [
                    {
                        "rank": 1,
                        "kind": "knowledge_base_entity",
                        "wikidata_id": "Q176691",
                        "wikipedia_title": "National Institute of Standards and Technology",
                        "wikipedia_title_wikidata_id": "Q176691",
                        "label": "National Institute of Standards and Technology",
                        "score": 0.99,
                    },
                    {
                        "rank": 2,
                        "kind": "nil",
                        "wikidata_id": None,
                        "wikipedia_title": None,
                        "wikipedia_title_wikidata_id": None,
                        "label": None,
                        "score": 0.01,
                    },
                ],
            }
        ],
    }


def _load_worker_module() -> Any:
    path = Path(__file__).resolve().parents[3] / "scripts" / "refined_entity_linking_worker.py"
    spec = importlib.util.spec_from_file_location("refined_entity_linking_worker_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_class_check_penalty_never_replaces_the_ranked_score() -> None:
    worker = _load_worker_module()
    entity = SimpleNamespace(
        wikidata_entity_id="Q240581", human_readable_name=None, parsed_string=None
    )
    span = SimpleNamespace(
        text="Anthropic",
        start=0,
        ln=9,
        coarse_mention_type="ORG",
        predicted_entity=entity,
        predicted_entity_types=[("Q4830453", "business", 0.91)],
        failed_class_check=True,
        entity_linking_model_confidence_score=-1.0,
        top_k_predicted_entities=[(entity, 0.8263), (None, 0.1737)],
    )

    def classes(qcodes: list[str]) -> list[SimpleNamespace]:
        assert qcodes == ["Q240581"]
        return [SimpleNamespace(tolist=lambda: [1])]

    processor = SimpleNamespace(
        preprocessor=SimpleNamespace(
            qcode_to_wiki={"Q240581": "Anthropic principle"},
            class_handler=SimpleNamespace(get_classes_idx_for_qcode_batch=classes),
            index_to_class={1: "Q7184903"},
            class_to_label={"Q7184903": "abstract object"},
        )
    )
    row = worker._evidence(processor, "mnc_fixture", span)
    assert row["type_evidence"]["failed_class_check"] is True
    assert [c["score"] for c in row["candidates"]] == [0.8263, 0.1737]


@pytest.mark.parametrize("bad_value", ["false", 1, 0])
def test_malformed_class_check_is_rejected(bad_value: object) -> None:
    request = _request("NIST worked.")
    response = _response(request)
    evidence: Any = response["evidences"][0]  # type: ignore[index]
    evidence["type_evidence"]["failed_class_check"] = bad_value
    transport = FakeTransport(response)
    with pytest.raises(ValueError, match="failed_class_check"):
        RefinedEntityLinkingAdapter(_config(), transport=transport).link(request)
    assert transport.discarded
