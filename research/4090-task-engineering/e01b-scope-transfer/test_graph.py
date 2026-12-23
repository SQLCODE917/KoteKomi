"""Synthetic source-owned scope graphs exercised through the E01b contract."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import scope_graph as exp

TEXT = "If inventory falls, Mira estimates that Jo will not file the report on 2027-04-05."


def source(text=TEXT, *, document="doc-synthetic", proposition="prop-file", suffix=""):
    names = {"condition":"If inventory falls", "reporting":"estimates", "prediction":"will", "negation":"not",
             "anchor":"file", "subject":"Jo", "speaker":"Mira", "object":"the report", "time":"2027-04-05"}
    spans = []
    for key, excerpt in names.items():
        start = len(text[:text.index(excerpt)].encode())
        raw = excerpt.encode()
        spans.append(dict(evidence_id=key, start_byte=start, end_byte=start+len(raw), excerpt=excerpt,
                          sha256=exp.v2.digest(raw)))
    occurrence = {name:"occ-"+name+suffix for name in ("anchor","subject","object","speaker")}
    nodes = [
        dict(operator_id="condition-node",kind="condition",marker_evidence_ids=["condition"],governs="report-node"),
        dict(operator_id="report-node",kind="reporting",marker_evidence_ids=["reporting"],governs="prediction-node"),
        dict(operator_id="prediction-node",kind="prediction",marker_evidence_ids=["prediction"],governs="negation-node"),
        dict(operator_id="negation-node",kind="negation",marker_evidence_ids=["negation"],governs="time-node"),
        dict(operator_id="time-node",kind="time",marker_evidence_ids=["time"],governs=proposition),
    ]
    scope = {
        "polarity":{"value":"negative","evidence_ids":["negation"]},
        "modality":{"value":"predicted","evidence_ids":["prediction"]},
        "perspective":{"value":{"kind":"speaker","occurrence_id":occurrence["speaker"]},
                       "evidence_ids":["speaker","reporting"],"speaker_evidence_id":"speaker"},
        "time":{"value":{"state":"specified","ids":["time:date:2027-04-05"]},"evidence_ids":["time"]},
        "restriction":{"value":{"state":"specified","ids":["restriction:inventory-decline"]},"evidence_ids":["condition"]},
        "qualification":{"value":{"state":"none"},"evidence_ids":["anchor"]},
    }
    return dict(record_ref=dict(record_id="scope-file"+suffix,revision=1),
                source=dict(document_id=document,sha256=exp.v2.digest(text.encode()),
                            anchor_occurrence_id=occurrence["anchor"],core_id="fixed-file-core"+suffix,
                            role_occurrence_ids={key:occurrence[key] for key in ("subject","object")}),
                proposition_id=proposition,core=dict(relation_id="file",direction_id="subject-to-object"),
                occurrence_evidence={value:key for key,value in occurrence.items()},
                adjudication_status="adjudicated",scope=scope,
                ordered_modifiers=dict(state="resolved",nodes=nodes),evidence=spans)


def doc(record, text=TEXT):
    return {record["source"]["document_id"]:text.encode()}


def intent(record, key="candidate"):
    return dict(candidate_id=key,mode="INHERIT",source_ref=deepcopy(record["record_ref"]),
                expected=exp.expected_binding(record))


def override(old, new):
    i = intent(old)
    i["mode"] = "EXPLICIT_OVERRIDE"
    i["proposed"] = dict(source_ref=deepcopy(new["record_ref"]),expected=exp.expected_binding(new),
                         scope={key:deepcopy(cell["value"]) for key,cell in new["scope"].items()},
                         ordered_modifiers=deepcopy(new["ordered_modifiers"]))
    return i


class GraphTest(unittest.TestCase):
    def setUp(self):
        self.original=source()
        self.documents=doc(self.original)
        self.frozen=exp.freeze_record(self.original,self.documents)

    def bound(self, record=None):
        return exp.catalog([record or self.frozen], self.documents)

    def result(self, record=None):
        row=record or self.frozen
        return exp.materialize(intent(row),self.bound(row))

    def test_nested_graph_and_exact_snapshot(self):
        result=self.result()
        self.assertEqual(result["status"],"PENDING")
        self.assertEqual(result["scope_comparisons"],0)
        self.assertEqual(result["provisional"]["record"],self.frozen)
        self.assertEqual(result["provisional"]["record"]["ordered_modifiers"],self.original["ordered_modifiers"])
        self.assertEqual(result["provisional"]["record"]["scope"],self.original["scope"])
        self.assertEqual(result["truth_status"],"unassessed")
        self.assertFalse(result["publication_allowed"])
        result["provisional"]["record"]["ordered_modifiers"]["nodes"].clear()
        self.assertEqual(self.result()["provisional"]["record"],self.frozen)

    def test_explicit_absence_and_unresolved_are_distinct(self):
        draft=deepcopy(self.original)
        draft["ordered_modifiers"]=dict(state="resolved",nodes=[])
        row=exp.freeze_record(draft,self.documents)
        self.assertEqual(self.result(row)["status"],"PENDING")
        draft["ordered_modifiers"]["state"]="unresolved"
        unresolved=exp.freeze_record(draft,self.documents)
        self.assertNotEqual(row["record_ref"]["digest"],unresolved["record_ref"]["digest"])
        self.assertEqual(self.result(unresolved)["reason"],"unresolved_source_operator_graph")

    def test_status_is_bound_and_provisional_holds(self):
        draft=deepcopy(self.original)
        draft["adjudication_status"]="provisional"
        row=exp.freeze_record(draft,self.documents)
        self.assertNotEqual(self.frozen["record_ref"]["digest"],row["record_ref"]["digest"])
        self.assertEqual(self.result(row)["reason"],"source_provisional")
        changed=deepcopy(self.frozen)
        changed["adjudication_status"]="provisional"
        with self.assertRaisesRegex(ValueError,"record digest"):
            self.bound(changed)

    def test_unresolved_cell_holds(self):
        self.original["scope"]["restriction"]["value"]={"state":"unresolved"}
        frozen=exp.freeze_record(self.original,self.documents)
        self.assertEqual(self.result(frozen)["reason"],"unresolved_source_scope")

    def test_cycle_orphan_foreign_target_and_unbound_marker(self):
        for key,new,message in [
            ("governs","report-node","cycle"),
            ("governs","lonely-node","missing or foreign"),
            ("governs","neighboring-proposition","missing or foreign"),
            ("marker_evidence_ids",["missing-span"],"missing evidence"),
            ("marker_evidence_ids",["time","time"],"repeated"),
        ]:
            with self.subTest(new=new):
                draft=deepcopy(self.original)
                draft["ordered_modifiers"]["nodes"][-1][key]=new
                with self.assertRaisesRegex(ValueError,message):
                    exp.freeze_record(draft,self.documents)

    def test_duplicate_operator_id_and_reserved_target(self):
        for wrong in ("condition-node","prop-file"):
            draft=deepcopy(self.original)
            draft["ordered_modifiers"]["nodes"][-1]["operator_id"]=wrong
            with self.assertRaisesRegex(ValueError,"duplicate or reserved"):
                exp.freeze_record(draft,self.documents)

    def test_valid_target_edge_swap_cannot_change_frozen_record(self):
        # Both graphs are structurally valid. The semantic edge change still
        # changes source authority and fails validation under the old seal.
        swapped=deepcopy(self.frozen)
        swapped["ordered_modifiers"]["nodes"][0]["governs"]="negation-node"
        with self.assertRaisesRegex(ValueError,"record digest"):
            self.bound(swapped)
        draft={**swapped,"record_ref":dict(record_id="scope-file",revision=2)}
        newer=exp.freeze_record(draft,self.documents)
        self.assertEqual(self.result(newer)["status"],"PENDING")
        staled=intent(self.frozen)
        self.assertEqual(exp.materialize(staled,self.bound(newer))["reason"],"reference_not_in_current_catalog")

    def test_wrong_occurrence_bytes_missing_proof_and_wrong_speaker(self):
        for mutation,reason in [
            (lambda r:r["evidence"][0].update(excerpt="If missing"),"excerpt differs"),
            (lambda r:r["occurrence_evidence"].update({"occ-subject":"absent"}),"missing occurrence evidence"),
            (lambda r:r["scope"]["perspective"].update(speaker_evidence_id="reporting"),"speaker occurrence"),
        ]:
            draft=deepcopy(self.original)
            mutation(draft)
            with self.assertRaisesRegex(ValueError,reason):
                exp.freeze_record(draft,self.documents)

    def test_second_scope_owner_and_document_digest_conflict_hold(self):
        duplicate=deepcopy(self.original)
        duplicate["record_ref"]["record_id"]="scope-other"
        alternative=exp.freeze_record(duplicate,self.documents)
        with self.assertRaisesRegex(ValueError,"current owner"):
            exp.catalog([self.frozen,alternative],self.documents)
        with self.assertRaisesRegex(ValueError,"source digest"):
            exp.catalog([self.frozen],doc(self.original,TEXT+" Extra."))

    def test_aliases_cannot_create_second_owner_at_same_physical_anchor(self):
        renamed=source(proposition="prop-alias",suffix="-alias")
        other=exp.freeze_record(renamed,self.documents)
        with self.assertRaisesRegex(ValueError,"current owner"):
            exp.catalog([self.frozen,other],self.documents)

    def test_quantifier_node_survives_pending(self):
        # A source-supplied operator kind is an opaque tag. The validator
        # preserves its exact target and marker without imposing an ontology.
        text="Mira estimates Jo will not file every one of the report copies."
        draft=source()
        start=text.index("every")
        occurrences={"reporting":"estimates","prediction":"will","negation":"not",
                     "all":"every","anchor":"file","speaker":"Mira","subject":"Jo","object":"the report"}
        draft["source"]["sha256"]=exp.v2.digest(text.encode())
        draft["evidence"]=[dict(evidence_id=key,start_byte=text.index(value),
                               end_byte=text.index(value)+len(value),excerpt=value,
                               sha256=exp.v2.digest(value.encode())) for key,value in occurrences.items()]
        scope=draft["scope"]
        for field in ("restriction","time"):
            scope[field]={"value":{"state":"none"},"evidence_ids":["anchor"]}
        graph=draft["ordered_modifiers"]
        graph["nodes"]=graph["nodes"][1:-1]
        graph["nodes"][-1]["governs"]="all-node"
        graph["nodes"].append(dict(operator_id="all-node",kind="universal_quantifier",
                                  marker_evidence_ids=["all"],governs=draft["proposition_id"]))
        documents=doc(draft,text)
        record=exp.freeze_record(draft,documents)
        result=exp.materialize(intent(record),exp.catalog([record],documents))
        self.assertEqual(result["provisional"]["record"]["ordered_modifiers"],graph)
        self.assertEqual(result["provisional"]["record"]["evidence"][3]["start_byte"],start)

    def test_valid_reference_to_wrong_target_and_swapped_role_holds(self):
        text=TEXT+" If inventory falls, Mira estimates that Jo will not file the report on 2027-04-05."
        unsealed=source(text)
        other=source(text,proposition="prop-other",suffix="-second")
        added=len((TEXT+" ").encode())
        for span in other["evidence"]:
            span["start_byte"]+=added
            span["end_byte"]+=added
        docs=doc(unsealed,text)
        one=exp.freeze_record(unsealed,docs)
        two=exp.freeze_record(other,docs)
        records=exp.catalog([one,two],docs)
        wrong=intent(one)
        wrong["source_ref"]=two["record_ref"]
        self.assertEqual(exp.materialize(wrong,records)["reason"],"expected_binding_mismatch")
        wrong=intent(one)
        wrong["expected"]["core"]["direction_id"]="object-to-subject"
        self.assertEqual(exp.materialize(wrong,records)["reason"],"expected_binding_mismatch")
        wrong=intent(one)
        roles=wrong["expected"]["source"]["role_occurrence_ids"]
        roles["subject"],roles["object"]=roles["object"],roles["subject"]
        self.assertEqual(exp.materialize(wrong,records)["reason"],"expected_binding_mismatch")

    def test_no_candidate_scope_inherit_override_bypass(self):
        injected=intent(self.frozen)
        injected["ordered_modifiers"]={"state":"resolved","nodes":[]}
        self.assertEqual(exp.materialize(injected,self.bound())["reason"],"invalid_intent")
        same=override(self.frozen,self.frozen)
        self.assertEqual(exp.materialize(same,self.bound())["status"],"REDUNDANT")
        same["proposed"]["ordered_modifiers"]["nodes"][0]["governs"]="prediction-node"
        changed=exp.materialize(same,self.bound())
        self.assertEqual(changed["status"],"HOLD")
        self.assertEqual(changed["reason"],"override_graph_differs")
        self.assertNotIn("provisional",changed)

    def test_separate_verified_override_is_separate_pending(self):
        distinct=source(document="doc-other",proposition="prop-other",suffix="-other")
        docs={**self.documents,**doc(distinct)}
        other=exp.freeze_record(distinct,docs)
        result=exp.materialize(override(self.frozen,other),exp.catalog([self.frozen,other],docs))
        self.assertEqual(result["status"],"PENDING")
        self.assertEqual(result["reason"],"separate_proposed_assertion")
        self.assertEqual(result["provisional"]["record"],other)
        self.assertNotEqual(result["provisional"]["record"],self.frozen)

    def test_exact_utf8_no_rounded_offsets(self):
        text="Caf\u00e9. "+TEXT
        draft=source(text)
        self.assertEqual(exp.freeze_record(draft,doc(draft,text))["evidence"],draft["evidence"])
        draft["evidence"][0]["start_byte"]=4
        with self.assertRaisesRegex(ValueError,"splits a UTF-8 sequence"):
            exp.freeze_record(draft,doc(draft,text))

    def test_cli_freeze_round_trip_and_frozen_mismatch(self):
        def run(*args):
            return subprocess.run([sys.executable,"-B",str(Path(exp.__file__)),*map(str,args)],
                                  check=True,capture_output=True,text=True)
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            docs=root/"docs"
            docs.mkdir()
            (docs/"bytes.utf8").write_bytes(TEXT.encode())
            manifest=root/"documents.json"
            manifest.write_bytes(exp.v2.canonical({"doc-synthetic":"docs/bytes.utf8"}))
            incoming=root/"source.jsonl"
            incoming.write_bytes(exp.v2.canonical(self.original)+b"\n")
            frozen=root/"frozen.jsonl"
            frozen_meta=json.loads(run("freeze",manifest,incoming,frozen).stdout)
            self.assertEqual(exp.v2.decode(frozen.read_bytes()),self.frozen)
            intents=root/"intents.jsonl"
            intents.write_bytes(exp.v2.canonical(intent(self.frozen))+b"\n")
            result=json.loads(run("materialize",manifest,frozen,intents,"--frozen-sha256",frozen_meta["frozen_sha256"]).stdout)
            self.assertEqual(result["provisional"]["record"],self.frozen)
            # Changing only the seal makes this same source batch unavailable.
            held=json.loads(run("materialize",manifest,frozen,intents,"--frozen-sha256","0"*64).stdout)
            self.assertEqual(held["reason"],"frozen_catalog_invalid")


if __name__=="__main__":
    unittest.main(verbosity=2)
