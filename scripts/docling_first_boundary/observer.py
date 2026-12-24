"""Passive stage projections for the public fixtures in the ordinary pytest worker."""

import json
import os
import sys
from traceback import extract_tb
from functools import wraps
from hashlib import sha256
from itertools import count
from pathlib import Path
from typing import Any

from fixtures import PUBLIC

_active: dict[str, Any] | None = None
_sequence = count(1)


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def box(value):
    return [value.l, value.t, value.r, value.b]


def cells(value):
    return [{"text": c.text, "box": box(c.rect.to_bounding_box())} for c in value]


def describe_clusters(items):
    return [
        {
            "label": str(c.label),
            "box": box(c.bbox),
            "confidence": round(float(c.confidence), 8),
            "cells": [x.text for x in c.cells],
        }
        for c in items
    ]


def observe(phase, capture, *args):
    if _active is not None:
        try:
            capture(_active, *args)
        except Exception as error:
            _active["observation_errors"].append({"phase": phase, "error": type(error).__name__})


def after(owner, attribute, capture):
    """Call the existing boundary first and preserve its exact returned object."""
    original = getattr(owner, attribute)

    @wraps(original)
    def wrapped(*args, **kwargs):
        value = original(*args, **kwargs)
        observe(attribute, capture, value, args, kwargs)
        return value

    setattr(owner, attribute, wrapped)


def prepared(probe, value, _args, _kwargs):
    if value is not None:
        probe["working_sha256"] = digest(value.working_bytes)


def resolved(probe, value, args, kwargs):
    repo = kwargs.get("repo_id") or args[0]
    if repo in {"docling-project/docling-layout-heron", "docling-project/docling-models"}:
        path = Path(value)
        probe["resolved_assets"].append(
            {"repo": repo, "requested_revision": kwargs.get("revision"), "resolved_revision": path.name}
        )


def decoded(probe, value, args, _kwargs):
    if value is not None:
        probe["decoder"][args[0].page_no] = cells(value.textline_cells)


def decoded_sequential(probe, _value, args, _kwargs):
    backend = args[0]
    if backend._dpage is not None:
        probe["decoder"][backend.page_no] = cells(backend._dpage.textline_cells)


def page_image(probe, value, args, kwargs):
    probe["raster"].setdefault(args[0].page_no, []).append(
        {
            "scale": float(args[1] if len(args) > 1 else kwargs.get("scale", 1.0)),
            "mode": value.mode,
            "size": list(value.size),
            "sha256": digest(value.tobytes()),
        }
    )


def decoder_settings(probe, _value, args, _kwargs):
    parser = args[0]
    config = parser._parser_config
    probe["decoder_options"].append(
        {
            "threads": config.threads,
            "max_concurrent_results": config.max_concurrent_results,
            "render_pages": config.render_config is not None,
            "character_normalization": getattr(
                getattr(parser, "_decode_config", None), "do_char_normalization", None
            ),
        }
    )


def read_native_document(probe, _value, args, _kwargs):
    doc = args[0]
    probe["native_items"] = [
        {
            "label": str(item.label),
            "text": getattr(item, "text", None),
            "provenance": [{"page": p.page_no, "box": box(p.bbox)} for p in item.prov],
        }
        for item, _ in doc.iterate_items()
    ]


def read_native_tables(probe, _value, args, _kwargs):
    doc = args[0]
    probe["native_tables"] = [
        {
            "pages": [p.page_no for p in table.prov],
            "rows": table.data.num_rows,
            "columns": table.data.num_cols,
            "cells": [
                {
                    "text": cell.text,
                    "row": cell.start_row_offset_idx,
                    "column": cell.start_col_offset_idx,
                    "header": cell.column_header,
                }
                for cell in table.data.table_cells
            ],
        }
        for table in doc.tables
    ]


def format_options(probe, _value, _args, kwargs):
    for option in kwargs.get("format_options", {}).values():
        pipeline = option.pipeline_options
        backend_options = option.backend_options
        probe["converter"].append({
            "backend": option.backend.__name__,
            "pipeline": option.pipeline_cls.__name__,
            "backend_options": {
                key: getattr(backend_options, key, None) for key in
                ("do_char_normalization", "enforce_same_font", "include_bitmap_images", "parser_threads")
            } if backend_options else None,
            "layout_options_type": type(getattr(pipeline, "layout_options", None)).__name__,
            "ocr": pipeline.do_ocr,
            "table_structure": pipeline.do_table_structure,
            "accelerator": pipeline.accelerator_options.model_dump(mode="json"),
        })


def capture_final(probe, outcome, parser, parse_input):
    probe["effective_config"] = parser.processing_identity(parse_input.policy_id).processor_config_digest
    bundle = outcome.representation_bundle
    probe["blocked"] = list(outcome.blocking_reasons)
    if bundle is None:
        return
    logical = next(v for v in bundle.text_views if v.kind.value == "logical")
    fragments = {f.id: f for f in bundle.table_fragments}
    probe["final"] = {
        "logical": logical.text,
        "logical_sha256": logical.content_digest,
        "representation": bundle.representation.model_dump(mode="json"),
        "nodes": [node.model_dump(mode="json") for node in bundle.nodes],
        "regions": [region.model_dump(mode="json") for region in bundle.source_regions],
        "table_cells": [cell.model_dump(mode="json") for cell in bundle.table_cells],
        "table_fragments": [fragment.model_dump(mode="json") for fragment in bundle.table_fragments],
        "continuations": [[list(fragments[i].page_numbers) for i in table.fragment_ids] for table in bundle.tables],
    }


def track_requests(module, output, expected_hash):
    original = module.DoclingPdfParser._parse_in_process

    @wraps(original)
    def traced(parser, parse_input):
        global _active
        source_hash = digest(parse_input.raw_bytes)
        if source_hash != expected_hash or parse_input.access_credential is not None:
            raise ValueError("Diagnostic worker received bytes outside the public fixture allowlist")
        probe: dict[str, Any] = {
            "schema_version": 1,
            "fixture": os.environ["KOTEKOMI_PUBLIC_BOUNDARY_FIXTURE"],
            "request": next(_sequence),
            "source_sha256": source_hash,
            "working_sha256": None,
            "decoder": {},
            "decoder_options": [],
            "raster": {},
            "layout": {},
            "native_items": [],
            "native_tables": [],
            "resolved_assets": [],
            "observed_model_files": [],
            "converter": [],
            "observation_errors": [],
        }
        _active = probe
        try:
            result = original(parser, parse_input)
            observe("final", capture_final, result, parser, parse_input)
            return result
        except Exception as error:
            errors = []
            cause = error
            while cause is not None and len(errors) < 4:
                errors.append({"type":type(cause).__name__,
                    "module":cause.name if isinstance(cause, ModuleNotFoundError) else None,
                    "frames":[[Path(frame.filename).name,frame.lineno,frame.name]
                              for frame in extract_tb(cause.__traceback__)[-5:]]})
                cause = cause.__cause__
            probe["parse_error"] = errors
            raise
        finally:
            _active = None
            dest = output / f"trace-{os.getpid()}-{probe['request']:03d}.json"
            dest.write_text(json.dumps(probe, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")

    module.DoclingPdfParser._parse_in_process = traced


def install():
    import huggingface_hub

    # Install before importing Docling so its model loader sees the observer.
    after(huggingface_hub, "snapshot_download", resolved)

    from docling.backend import docling_parse_backend as backend
    from docling.document_converter import DocumentConverter
    from docling.utils.layout_postprocessor import LayoutPostprocessor
    from kotekomi_adapters import docling_pdf_parser as module

    after(backend.DoclingThreadedPdfParser, "__init__", decoder_settings)
    after(backend.ThreadedDoclingParsePageBackend, "get_segmented_page", decoded)
    after(backend.ThreadedDoclingParsePageBackend, "get_page_image", page_image)
    if hasattr(backend, "DoclingParsePageBackend"):
        after(backend.DoclingParsePageBackend, "_ensure_parsed", decoded_sequential)
        after(backend.DoclingParsePageBackend, "get_page_image", page_image)
    after(DocumentConverter, "__init__", format_options)
    after(module, "_prepare_pdf_source", prepared)
    after(module, "_layout_items_from_document", read_native_document)
    after(module, "_table_layout_from_document", read_native_tables)

    postprocess = LayoutPostprocessor.postprocess

    @wraps(postprocess)
    def observed(processor):
        def before(probe):
            probe["layout"][processor.page.page_no] = {
                "raw": describe_clusters(processor.all_clusters),
                "options_type": type(processor.options).__name__,
            }

        observe("raw_clusters", before)
        result = postprocess(processor)

        def assigned(probe):
            clusters = result[0] if isinstance(result, tuple) else result
            probe["layout"][processor.page.page_no]["assigned"] = describe_clusters(clusters)

        observe("assigned_clusters", assigned)
        return result

    LayoutPostprocessor.postprocess = observed
    def asset_open(event, args):
        if _active is None or event != "open" or not args or not isinstance(args[0], str):
            return
        file = args[0]
        prefix, separator, suffix = file.partition("/snapshots/")
        if not separator or "models--docling-project--" not in prefix:
            return
        identity = f"{Path(prefix).name}/{suffix}"
        if identity not in _active["observed_model_files"]:
            _active["observed_model_files"].append(identity)

    sys.addaudithook(asset_open)
    fixture = os.environ["KOTEKOMI_PUBLIC_BOUNDARY_FIXTURE"]
    track_requests(module, Path(os.environ["KOTEKOMI_PUBLIC_BOUNDARY_DIR"]), PUBLIC[fixture][1])
