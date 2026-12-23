"""Typed scope and byte-proof primitives shared with the sealed V2 implementation."""
from hashlib import sha256
import json
import re


FIELDS=("polarity","modality","perspective","restriction","time","qualification")


POLARITY=frozenset({"affirmative","negative","unresolved"})


MODALITY=frozenset({"actual","intended","obligatory","possible","hypothetical","predicted",
                    "permitted","assumed","believed","evaluative","unresolved"})


IDENTIFIER=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}")


SHA256=re.compile(r"[a-f0-9]{64}")


OCCURRENCE_ID=re.compile(r"occ_[a-f0-9]{64}")


class ContractError(ValueError):
    """Input violates the frozen wire contract."""


def require(condition, message):
    if not condition:
        raise ContractError(message)


def object_keys(value, keys, context):
    require(type(value) is dict and value.keys()==set(keys),f"{context}: unexpected or missing fields")


def match(value, pattern, context):
    require(type(value) is str and pattern.fullmatch(value) is not None,f"{context}: invalid identifier or digest")


def choice(value, choices, context):
    require(type(value) is str and value in choices,f"{context}: value outside frozen vocabulary")


def canonical(value):
    try:
        return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode("utf-8")
    except (TypeError,ValueError) as error:
        raise ContractError("record cannot be encoded as canonical UTF-8 JSON") from error


def digest(data):
    return sha256(data).hexdigest()


def occurrence_id(source_sha256, span):
    location=[source_sha256,span["start_byte"],span["end_byte"],span["sha256"]]
    return "occ_"+digest(canonical(["scope-speaker-occurrence-v1",*location]))


def validate_core(core):
    object_keys(core,("relation_id","direction_id"),"core")
    for key,value in core.items():
        match(value,IDENTIFIER,f"core.{key}")


def validate_value(field, value):
    if field=="polarity":
        choice(value,POLARITY,field)
        return
    if field=="modality":
        choice(value,MODALITY,field)
        return
    require(type(value) is dict,f"{field}: requires a typed object")
    if field=="perspective":
        kind=value.get("kind")
        choice(kind,{"narrator","speaker","unresolved"},field)
        object_keys(value,("kind","occurrence_id") if kind=="speaker" else ("kind",),field)
        if kind=="speaker":
            match(value["occurrence_id"],OCCURRENCE_ID,"perspective.occurrence_id")
        return
    state=value.get("state")
    choice(state,{"none","specified","unresolved"},field)
    object_keys(value,("state","ids") if state=="specified" else ("state",),field)
    if state=="specified":
        ids=value["ids"]
        require(type(ids) is list and bool(ids),f"{field}: requires one or more canonical IDs")
        for item in ids:
            match(item,IDENTIFIER,f"{field}.ids")
            require(item.startswith(field+":") and item!=field+":",f"{field}: wrong identifier namespace")
        require(ids==sorted(set(ids)),f"{field}: IDs must be distinct and sorted")


def validate_evidence(data, evidence_rows):
    require(type(evidence_rows) is list and bool(evidence_rows),"evidence: requires an array of spans")
    evidence={}
    ranges=set()
    for span in evidence_rows:
        object_keys(span,("id","start_byte","end_byte","text","sha256"),"evidence span")
        key=span["id"]
        match(key,IDENTIFIER,"evidence.id")
        match(span["sha256"],SHA256,"evidence.sha256")
        start,end=span["start_byte"],span["end_byte"]
        require(type(start) is int and type(end) is int and 0<=start<end<=len(data),"evidence: invalid byte range")
        raw=data[start:end]
        try:
            excerpt=raw.decode("utf-8")
        except UnicodeError as error:
            raise ContractError("evidence: range splits a UTF-8 sequence") from error
        require(type(span["text"]) is str and excerpt==span["text"] and bool(excerpt.strip()),
                "evidence: excerpt differs from nonblank source slice")
        require(digest(raw)==span["sha256"],"evidence: excerpt digest mismatch")
        require(key not in evidence and (start,end) not in ranges,"evidence: repeated ID or byte range")
        ranges.add((start,end))
        evidence[key]=span
    return evidence


def validate_scope_proof(record, evidence):
    scope=record["scope"]
    object_keys(scope,FIELDS,"source scope")
    for field,cell in scope.items():
        require(type(cell) is dict,f"{field}: requires a proof object")
        value=cell.get("value")
        validate_value(field,value)
        speaker=field=="perspective" and value["kind"]=="speaker"
        keys=("value","evidence_ids","speaker_evidence_id") if speaker else ("value","evidence_ids")
        object_keys(cell,keys,f"{field} proof")
        refs=cell["evidence_ids"]
        require(type(refs) is list and bool(refs),f"{field}: evidence required")
        for key in refs:
            match(key,IDENTIFIER,f"{field}.evidence_ids")
            require(key in evidence,f"{field}: missing referenced evidence")
        require(len(refs)==len(set(refs)),f"{field}: repeated proof reference")
        if speaker:
            speaker_ref=cell["speaker_evidence_id"]
            match(speaker_ref,IDENTIFIER,"perspective.speaker_evidence_id")
            require(speaker_ref in refs and speaker_ref!=record["anchor_evidence_id"],
                    "perspective: needs a distinct, referenced speaker occurrence")
            require(value["occurrence_id"]==occurrence_id(record["source_sha256"],evidence[speaker_ref]),
                    "perspective: occurrence does not resolve to the bound speaker span")


def unresolved(value):
    if isinstance(value,str):
        return value=="unresolved"
    return value.get("kind")=="unresolved" or value.get("state")=="unresolved"


def strict_object(pairs):
    obj={}
    for key,value in pairs:
        require(key not in obj,"JSON object contains a repeated key")
        obj[key]=value
    return obj


def decode(raw):
    try:
        return json.loads(raw.decode("utf-8"),object_pairs_hook=strict_object,
                          parse_constant=reject_constant)
    except (UnicodeError,json.JSONDecodeError) as error:
        raise ContractError("invalid UTF-8 JSON") from error


def reject_constant(value):
    raise ContractError("non-finite JSON number")


def jsonl(data):
    for n,line in enumerate(data.split(b"\n"),1):
        if line.strip():
            try:
                yield n,decode(line),None
            except ContractError as error:
                yield n,None,str(error)
