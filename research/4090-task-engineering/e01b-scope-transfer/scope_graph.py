"""Carry the source-owned ordered scope graph into a pending assertion."""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from pathlib import Path
import sys
from types import MappingProxyType

import transfer_primitives as e01
v2 = e01.v2

RECORD_KEYS = ("record_ref", "source", "proposition_id", "core", "occurrence_evidence",
               "adjudication_status", "scope", "ordered_modifiers", "evidence")
SOURCE_KEYS = ("document_id", "sha256", "anchor_occurrence_id", "core_id", "role_occurrence_ids")
INTENT_KEYS = {"candidate_id", "mode", "source_ref", "expected"}


def validate_source(source):
    v2.object_keys(source, SOURCE_KEYS, "source identity")
    v2.match(source["sha256"], v2.SHA256, "source digest")
    for field in ("document_id", "anchor_occurrence_id", "core_id"):
        v2.match(source[field], v2.IDENTIFIER, field)
    roles = source["role_occurrence_ids"]
    v2.object_keys(roles, ("subject", "object"), "source role occurrences")
    for role, key in roles.items():
        v2.match(key, v2.IDENTIFIER, role)
    v2.require(roles["subject"] != roles["object"], "source roles require distinct occurrences")


def validate_ref(ref, *, frozen=True):
    fields = {"record_id", "revision"} | ({"digest"} if frozen else set())
    v2.object_keys(ref, fields, "record reference")
    v2.match(ref["record_id"], v2.IDENTIFIER, "record ID")
    e01.revision(ref["revision"])
    if frozen:
        v2.match(ref["digest"], v2.SHA256, "record digest")


def validate_graph(graph, proposition, evidence=None):
    """Every declared node has one verifiable, acyclic path to this anchor."""
    v2.object_keys(graph, ("state", "nodes"), "ordered modifiers")
    v2.choice(graph["state"], ("resolved", "unresolved"), "graph state")
    nodes = graph["nodes"]
    v2.require(type(nodes) is list, "ordered modifiers: nodes must be a list")
    outgoing = {}
    for node in nodes:
        v2.object_keys(node, ("operator_id", "kind", "marker_evidence_ids", "governs"), "modifier")
        key, target = node["operator_id"], node["governs"]
        v2.match(key, v2.IDENTIFIER, "modifier ID")
        v2.match(target, v2.IDENTIFIER, "modifier target")
        v2.match(node["kind"], v2.IDENTIFIER, "modifier kind")
        v2.require(key != proposition and key not in outgoing, "duplicate or reserved modifier ID")
        refs = node["marker_evidence_ids"]
        v2.require(type(refs) is list and refs, "modifier requires its exact marker evidence")
        for ref in refs:
            v2.match(ref, v2.IDENTIFIER, "modifier marker")
            v2.require(evidence is None or ref in evidence, "modifier references missing evidence")
        v2.require(len(set(refs)) == len(refs), "modifier has repeated marker references")
        outgoing[key] = target

    visited = {proposition}
    for start in outgoing:
        path = set()
        node = start
        while node not in visited:
            v2.require(node not in path, "cycle in modifier graph")
            v2.require(node in outgoing, "modifier target is missing or foreign")
            path.add(node)
            node = outgoing[node]
        visited.update(path)


def proof_inputs(record, original):
    """Translate exact evidence fields for V2 validation without altering the record."""
    raw = record["evidence"]
    v2.require(type(raw) is list, "evidence must be a list")
    translated = []
    for span in raw:
        v2.object_keys(span, ("evidence_id", "start_byte", "end_byte", "excerpt", "sha256"), "source evidence")
        translated.append(dict(id=span["evidence_id"], start_byte=span["start_byte"], end_byte=span["end_byte"],
                               text=span["excerpt"], sha256=span["sha256"]))
    evidence = v2.validate_evidence(original, translated)
    refs = record["occurrence_evidence"]
    v2.require(type(refs) is dict, "occurrence evidence must be an object")
    for occurrence, key in refs.items():
        v2.match(occurrence, v2.IDENTIFIER, "occurrence ID")
        v2.match(key, v2.IDENTIFIER, "occurrence evidence")
        v2.require(key in evidence, "missing occurrence evidence")
    anchor = record["source"]["anchor_occurrence_id"]
    roles = record["source"]["role_occurrence_ids"]
    v2.require({anchor, *roles.values()} <= refs.keys(), "missing anchor or role occurrence binding")
    v2.require(refs[roles["subject"]] != refs[roles["object"]], "roles bind the same physical occurrence")

    scope = deepcopy(record["scope"])
    v2.object_keys(scope, v2.FIELDS, "source scope")
    cell = scope["perspective"]
    value = cell.get("value") if type(cell) is dict else None
    if type(value) is dict and value.get("kind") == "speaker":
        v2.object_keys(value, ("kind", "occurrence_id"), "speaker value")
        occurrence = value["occurrence_id"]
        v2.match(occurrence, v2.IDENTIFIER, "speaker occurrence")
        key = refs.get(occurrence)
        v2.require(key is not None and key == cell.get("speaker_evidence_id"), "unbound speaker occurrence")
        # V2 checks a derived speaker ID. The original opaque ownership ID is
        # still independently matched above, and the projection remains exact.
        value["occurrence_id"] = v2.occurrence_id(record["source"]["sha256"], evidence[key])
    return evidence, dict(scope=scope, source_sha256=record["source"]["sha256"], anchor_evidence_id=refs[anchor])


def validate_record(record, documents, *, frozen):
    v2.object_keys(record, RECORD_KEYS, "source record")
    validate_ref(record["record_ref"], frozen=frozen)
    source = record["source"]
    validate_source(source)
    v2.match(record["proposition_id"], v2.IDENTIFIER, "proposition ID")
    v2.validate_core(record["core"])
    v2.choice(record["adjudication_status"], ("adjudicated", "provisional"), "adjudication status")
    original = documents.get(source["document_id"])
    v2.require(type(original) is bytes and v2.digest(original) == source["sha256"], "source digest or document mismatch")
    try:
        original.decode("utf-8")
    except UnicodeDecodeError as error:
        raise v2.ContractError("original document is not valid UTF-8") from error
    evidence, proof = proof_inputs(record, original)
    v2.validate_scope_proof(proof, evidence)
    validate_graph(record["ordered_modifiers"], record["proposition_id"], evidence)


def record_digest(record):
    ref = {key: value for key, value in record["record_ref"].items() if key != "digest"}
    return v2.digest(v2.canonical(dict(record, record_ref=ref)))


def freeze_record(draft, documents):
    validate_record(draft, documents, frozen=False)
    frozen = v2.decode(v2.canonical(draft))
    frozen["record_ref"]["digest"] = record_digest(frozen)
    return frozen


def expected_binding(record):
    return deepcopy({key:record[key] for key in ("source", "proposition_id", "core")})


def catalog(rows, documents):
    """Index one immutable source owner per proposition and exact anchor/core."""
    records = {}
    owners, anchors, record_ids = set(), set(), set()
    occurrences = {}
    for row in rows:
        validate_record(row, documents, frozen=True)
        ref = row["record_ref"]
        v2.require(ref["digest"] == record_digest(row), "frozen record digest mismatch")
        source = row["source"]
        document = source["document_id"]
        owner = (document, row["proposition_id"])
        spans = {item["evidence_id"]: item for item in row["evidence"]}
        exact = {}
        for key, span_ref in row["occurrence_evidence"].items():
            span = spans[span_ref]
            exact[key] = (span["start_byte"], span["end_byte"], span["sha256"])
            v2.require(occurrences.setdefault((document,key),exact[key]) == exact[key],
                       "occurrence ID points at different bytes")
        roles = source["role_occurrence_ids"]
        core = row["core"]
        anchor = (document, exact[source["anchor_occurrence_id"]], core["relation_id"], core["direction_id"],
                  exact[roles["subject"]], exact[roles["object"]])
        v2.require(owner not in owners and anchor not in anchors, "more than one current owner")
        v2.require(ref["record_id"] not in record_ids, "duplicate current record ID")
        owners.add(owner)
        anchors.add(anchor)
        record_ids.add(ref["record_id"])
        records[ref["digest"]] = v2.canonical(dict(ref=ref,binding=expected_binding(row),record=row))
    v2.require(bool(records), "empty source catalog")
    return MappingProxyType(records)


def validate_address(intent):
    binding = intent["expected"]
    v2.object_keys(binding, ("source", "proposition_id", "core"), "expected binding")
    validate_source(binding["source"])
    v2.match(binding["proposition_id"], v2.IDENTIFIER, "expected proposition ID")
    v2.validate_core(binding["core"])
    validate_ref(intent["source_ref"])


def validate_intent(intent):
    v2.require(type(intent) is dict, "intent must be an object")
    mode = intent.get("mode")
    v2.choice(mode, ("INHERIT", "EXPLICIT_OVERRIDE"), "intent mode")
    v2.object_keys(intent, INTENT_KEYS | ({"proposed"} if mode == "EXPLICIT_OVERRIDE" else set()), "intent")
    v2.match(intent["candidate_id"], v2.IDENTIFIER, "candidate ID")
    validate_address(intent)
    if mode=="EXPLICIT_OVERRIDE":
        proposal = intent["proposed"]
        v2.object_keys(proposal, ("expected", "source_ref", "scope", "ordered_modifiers"), "override")
        validate_address(proposal)
        v2.object_keys(proposal["scope"], v2.FIELDS, "override scope")
        for field,value in proposal["scope"].items():
            if field == "perspective" and type(value) is dict and value.get("kind") == "speaker":
                v2.object_keys(value, ("kind", "occurrence_id"), "override speaker")
                v2.match(value["occurrence_id"], v2.IDENTIFIER, "override speaker occurrence")
            else:
                v2.validate_value(field,value)
        validate_graph(proposal["ordered_modifiers"], proposal["expected"]["proposition_id"])


def require_eligible(record):
    e01.require(record["adjudication_status"] == "adjudicated", "source_provisional")
    e01.require(record["ordered_modifiers"]["state"] == "resolved", "unresolved_source_operator_graph")
    e01.require(not any(v2.unresolved(cell["value"]) for cell in record["scope"].values()), "unresolved_source_scope")


def pending(intent, source, reason, *, comparisons=0):
    return e01.receipt(intent,"PENDING",reason,comparisons=comparisons,
                       provisional=dict(record=source,origin="source_oracle",disposition="pending_only"))


def materialize(intent, records):
    try:
        validate_intent(intent)
    except v2.ContractError as error:
        return e01.receipt(intent,"HOLD","invalid_intent",detail=str(error))
    try:
        original = e01.bind(intent, records)["record"]
        require_eligible(original)
        if intent["mode"] == "INHERIT":
            return pending(intent,original,"inherited_source_scope")
        proposal = intent["proposed"]
        target = e01.bind(proposal,records)["record"]
        require_eligible(target)
    except e01.Unavailable as error:
        return e01.receipt(intent,"HOLD",str(error))

    if proposal["ordered_modifiers"] != target["ordered_modifiers"]:
        return e01.receipt(intent,"HOLD","override_graph_differs",comparisons=1)
    if proposal["scope"] != {field:cell["value"] for field,cell in target["scope"].items()}:
        return e01.receipt(intent,"HOLD","override_scope_differs",comparisons=1)
    if expected_binding(original) == expected_binding(target):
        return e01.receipt(intent,"REDUNDANT","override_matches_original_scope",comparisons=1)
    return pending(intent,target,"separate_proposed_assertion",comparisons=1)


def read_documents(path):
    files = v2.decode(path.read_bytes())
    v2.require(type(files) is dict,"document manifest must be an object")
    documents = {}
    for key,name in files.items():
        v2.match(key,v2.IDENTIFIER,"document ID")
        v2.require(type(name) is str and bool(name),"document path must be a nonempty string")
        documents[key] = (path.parent / name).read_bytes()
    return documents


def source_rows(data):
    for line,row,error in v2.jsonl(data):
        v2.require(error is None,f"source line {line}: {error}")
        yield row


def freeze_file(document_manifest, incoming, outgoing):
    documents = read_documents(document_manifest)
    rows = [freeze_record(row,documents) for row in source_rows(incoming.read_bytes())]
    catalog(rows,documents)
    data = b"".join(v2.canonical(row)+b"\n" for row in rows)
    with outgoing.open("xb") as stream:
        stream.write(data)
    print(v2.canonical(dict(records=len(rows),frozen_sha256=v2.digest(data))).decode())


def materialize_file(document_manifest, frozen, intents, expected):
    try:
        v2.match(expected,v2.SHA256,"expected catalog hash")
        data = frozen.read_bytes()
        v2.require(v2.digest(data) == expected,"source catalog digest mismatch")
        records = catalog(source_rows(data),read_documents(document_manifest))
        error = None
    except (OSError,v2.ContractError) as fault:
        error = str(fault)
    rows = list(v2.jsonl(intents.read_bytes()))
    counts = Counter(row["candidate_id"] for _,row,_ in rows
                     if type(row) is dict and type(row.get("candidate_id")) is str)
    for line,row,bad_json in rows:
        if error is not None:
            result = e01.receipt(row,"HOLD","frozen_catalog_invalid",detail=error)
        elif bad_json is not None:
            result = e01.receipt(row,"HOLD","invalid_intent_json",detail=bad_json)
        elif type(row) is dict and type(row.get("candidate_id")) is str and counts[row["candidate_id"]]>1:
            result = e01.receipt(row,"HOLD","duplicate_candidate_id")
        else:
            result = materialize(row,records)
        print(v2.canonical(dict(result,candidate_line=line)).decode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action",required=True)
    for action in ("freeze","materialize"):
        command = commands.add_parser(action)
        command.add_argument("documents",type=Path)
        command.add_argument("source",type=Path)
    commands.choices["freeze"].add_argument("output",type=Path)
    commands.choices["materialize"].add_argument("intents",type=Path)
    commands.choices["materialize"].add_argument("--frozen-sha256",required=True)
    args = parser.parse_args()
    try:
        if args.action=="freeze":
            freeze_file(args.documents,args.source,args.output)
        else:
            materialize_file(args.documents,args.source,args.intents,args.frozen_sha256)
    except (OSError,v2.ContractError) as error:
        print(str(error),file=sys.stderr)
        return 2
    return 0


if __name__=="__main__":
    raise SystemExit(main())
