"""Docling implementation of the PDF parser Port for born-digital PDF layout."""
# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnusedFunction=false

from __future__ import annotations

import atexit
import base64
import hashlib
import json
import math
import os
import re
import selectors
import subprocess
import sys
import tempfile
import threading
import unicodedata
from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import dataclass, replace
from functools import cache
from importlib.metadata import PackageNotFoundError, version
from io import BytesIO
from itertools import combinations, pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from kotekomi_application.pdf_ingest import (
    MISSING_FONT_MAP,
    STANDARD_LATIN_WITHOUT_MAP,
    PdfAccessCredential,
    PdfDocumentParser,
    PdfExtractionPolicy,
    PdfPagePreflight,
    PdfParseInput,
    PdfParseResult,
    PdfPreflight,
    PdfProcessingError,
    PdfProcessorIdentity,
    PdfTransformationPayload,
)
from pydantic import JsonValue

if TYPE_CHECKING:
    from docling_core.types.doc.document import DoclingDocument
    from docling_core.types.doc.items.table.table import TableItem
    from docling_core.types.doc.items.table.table_data import RichTableCell
    from docling_core.types.doc.page import TextCell
    from docling_parse.pdf_parser import PdfMarkedContentTag

    from kotekomi_adapters.docling_pdf_tagged_scope import (
        AuthoredBlockQuoteProof,
        TaggedBlockEvidence,
        TaggedParagraphGlyphPage,
        TaggedRow,
        TaggedTablePage,
    )
from kotekomi_application.representation_identity import deterministic_representation_id
from kotekomi_domain import (
    DocumentEdge,
    DocumentEdgeProvenanceKind,
    DocumentNode,
    DocumentReference,
    DocumentReferenceKind,
    DocumentRepresentation,
    DocumentRepresentationBundle,
    DocumentTable,
    DocumentTableAnnotation,
    DocumentTableCell,
    DocumentTableFragment,
    DocumentTableRow,
    ParseQualityReport,
    PdfExtractionPath,
    PdfPageInventoryDisposition,
    PdfTransformationType,
    RepresentationAnalyzability,
    SourceCoordinateSystem,
    SourceRegion,
    TableAnnotationKind,
    TextView,
    TextViewKind,
    canonical_representation_digest,
)

from kotekomi_adapters.pdf_named_references import (
    NativeNamedLinkCapture,
    capture_pdf_named_links,
    resolve_pdf_named_references,
)

HASH_ID_LENGTH = 24
# pdfinfo -box rounds to hundredths of a point. Allow half one display unit.
PAGE_GEOMETRY_TOLERANCE_POINTS = 0.005
COLUMN_START_SEPARATION_FRACTION = 0.15
LIST_INDENT_TOLERANCE_POINTS = 1.0
_ORDERED_LIST_PREFIX = re.compile(r"([1-9][0-9]{0,2}|[a-z])\.[ \t]+(?=\S)")


@dataclass(frozen=True)
class DoclingPdfParserConfig:
    enable_ocr: bool = True
    enable_table_structure: bool = False
    ocr_language: str = "english"
    ocr_render_scale: int = 2
    ocr_text_score: float = 0.5
    worker_timeout_seconds: float = 300.0
    qpdf_executable: str | None = None

    def __post_init__(self) -> None:
        if self.worker_timeout_seconds <= 0:
            raise ValueError("Docling PDF worker timeout must be positive.")


@dataclass(frozen=True)
class _PageGeometry:
    page_number: int
    width: float
    height: float
    rotation: int


@dataclass(frozen=True)
class _LayoutRegion:
    page_number: int
    page_width: float
    page_height: float
    left: float
    top: float
    right: float
    bottom: float
    rotation_applied: int


@dataclass(frozen=True)
class _LayoutItem:
    text: str
    node_type: str
    regions: tuple[_LayoutRegion, ...]
    heading_level: int | None = None
    marker: str | None = None
    extraction_path: PdfExtractionPath = PdfExtractionPath.EMBEDDED
    confidence: float | None = None
    semantic_key: str | None = None
    source_item_key: str | None = None
    source_heading_parent_key: str | None = None
    source_page_header: bool = False
    reading_column_left: float | None = None
    authored_blockquote: AuthoredBlockQuoteProof | None = None


@dataclass(frozen=True)
class _TableCellSpec:
    semantic_key: str | None
    row_index: int
    column_index: int
    row_span: int
    column_span: int
    is_row_header: bool
    is_column_header: bool
    row_header_keys: tuple[str, ...]
    column_header_keys: tuple[str, ...]


@dataclass(frozen=True)
class _TableFragmentSpec:
    table_index: int
    fragment_index: int
    page_numbers: tuple[int, ...]
    regions: tuple[_LayoutRegion, ...]
    row_count: int
    column_count: int
    cells: tuple[_TableCellSpec, ...]


@dataclass(frozen=True)
class _ReferenceTableGroup:
    regions: tuple[_LayoutRegion, ...]
    member_keys: tuple[str, ...]


@dataclass(frozen=True)
class _NativeTableLayout:
    """Docling table data retained until adjacent fragments can be classified."""

    native_table_index: int
    page_numbers: tuple[int, ...]
    regions: tuple[_LayoutRegion, ...]
    raw_cells: tuple[Any, ...]
    row_count: int
    column_count: int
    declared_header_signature: tuple[tuple[int, str], ...]
    leading_row_index: int
    leading_row_signature: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class _PreparedPdfSource:
    working_bytes: bytes
    transformation: PdfTransformationPayload | None
    encrypted: bool
    warning: str | None


class PdfSourcePreflightError(RuntimeError):
    """The source bytes cannot yield a trustworthy PDF page inventory."""


class PdfOcrNoUsableTextError(RuntimeError):
    def __init__(
        self,
        page_number: int,
        transformation_payloads: tuple[PdfTransformationPayload, ...],
    ) -> None:
        super().__init__(f"Selective OCR produced no usable text for page {page_number}.")
        self.page_number = page_number
        self.transformation_payloads = transformation_payloads


class DoclingPdfParser(PdfDocumentParser):
    """Convert PDF bytes with pinned Docling settings and fail closed on structure."""

    def __init__(self, config: DoclingPdfParserConfig) -> None:
        self._config = replace(
            config,
            qpdf_executable=_configured_qpdf_executable(config.qpdf_executable),
        )

    def processing_identity(self, policy_id: str) -> PdfProcessorIdentity:
        parser_version = _docling_version()
        configuration = _parser_configuration(self._config, policy_id)
        config_digest = hashlib.sha256(
            json.dumps(configuration, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return PdfProcessorIdentity("docling", parser_version, config_digest, "10")

    def parse(self, parse_input: PdfParseInput) -> PdfParseResult:
        if os.environ.get("KOTEKOMI_DOCLING_WORKER") != "1":
            return _parse_with_large_stack_worker(parse_input, self._config)
        return self._parse_in_process(parse_input)

    def _parse_in_process(self, parse_input: PdfParseInput) -> PdfParseResult:
        parser_version = _docling_version()
        source_encrypted = _pdf_is_encrypted(parse_input.raw_bytes)
        structural_blocker = _strict_pdf_source_blocker(parse_input.raw_bytes)
        if structural_blocker is not None:
            return PdfParseResult(
                preflight=_blocked_preflight(
                    parser_version,
                    (structural_blocker,),
                    parse_input.raw_bytes,
                    encrypted=source_encrypted,
                ),
                representation_bundle=None,
                blocking_reasons=(structural_blocker,),
            )
        raw_source_preflight: PdfPreflight | None = None
        if not source_encrypted:
            try:
                raw_source_preflight = preflight_pdf_source(parse_input.raw_bytes, parser_version)
            except PdfSourcePreflightError as exc:
                reason = str(exc)
                return PdfParseResult(
                    preflight=_blocked_preflight(
                        parser_version,
                        (reason,),
                        parse_input.raw_bytes,
                        encrypted=False,
                    ),
                    representation_bundle=None,
                    blocking_reasons=(reason,),
                )
        prepared = _prepare_pdf_source(
            parse_input.raw_bytes,
            parse_input.access_credential,
            qpdf_executable=_configured_qpdf_executable(self._config.qpdf_executable),
        )
        if prepared is None:
            reason = (
                "invalid_password"
                if parse_input.access_credential is not None
                else "password_required"
            )
            return PdfParseResult(
                preflight=_blocked_preflight(
                    parser_version,
                    (reason,),
                    parse_input.raw_bytes,
                    encrypted=True,
                ),
                representation_bundle=None,
                blocking_reasons=(reason,),
            )
        initial_transformations = (
            (prepared.transformation,) if prepared.transformation is not None else ()
        )
        if raw_source_preflight is not None and prepared.transformation is None:
            source_preflight = raw_source_preflight
        else:
            try:
                source_preflight = preflight_pdf_source(prepared.working_bytes, parser_version)
            except PdfSourcePreflightError as exc:
                reason = str(exc)
                return PdfParseResult(
                    preflight=_blocked_preflight(
                        parser_version,
                        (reason,),
                        parse_input.raw_bytes,
                        encrypted=prepared.encrypted,
                    ),
                    representation_bundle=None,
                    transformation_payloads=initial_transformations,
                    blocking_reasons=(reason,),
                )
        source_preflight = replace(
            source_preflight,
            encrypted=prepared.encrypted,
            warnings=tuple(
                dict.fromkeys(
                    (
                        *source_preflight.warnings,
                        *((prepared.warning,) if prepared.warning is not None else ()),
                    )
                )
            ),
        )
        if source_preflight.page_count is None:
            raise RuntimeError("Successful PDF preflight must provide a complete page inventory.")
        initial_transformations = tuple(
            replace(
                transformation,
                page_scope=tuple(range(1, source_preflight.page_count + 1)),
            )
            for transformation in initial_transformations
        )
        extraction_policy = PdfExtractionPolicy(parse_input.policy_id)
        selected_ocr_pages = tuple(
            page.page_index
            for page in source_preflight.pages
            if extraction_policy.select_extraction_path(page) is PdfExtractionPath.OCR
        )
        if selected_ocr_pages and not self._config.enable_ocr:
            reason = "Selective OCR is required but disabled for pages: " + ",".join(
                str(page) for page in selected_ocr_pages
            )
            return PdfParseResult(
                preflight=replace(
                    source_preflight,
                    warnings=(*source_preflight.warnings, "selected_ocr_disabled"),
                ),
                representation_bundle=None,
                blocking_reasons=(reason,),
            )
        try:
            page_geometry = _page_geometry_from_preflight(source_preflight)
            table_fragments: tuple[_TableFragmentSpec, ...] = ()
            reference_table_groups: tuple[_ReferenceTableGroup, ...] = ()
            tagged_paragraph_glyph_pages: dict[int, TaggedParagraphGlyphPage] = {}
            tagged_scope_pages: tuple[
                tuple[int, tuple[TaggedRow, ...], tuple[PdfMarkedContentTag, ...]], ...
            ] = ()
            if len(selected_ocr_pages) == source_preflight.page_count:
                embedded_items: tuple[_LayoutItem, ...] = ()
            else:
                (
                    document_stream_type,
                    input_format,
                    pdf_pipeline_options_type,
                    document_converter_type,
                    pdf_format_option_type,
                ) = _load_docling_components()
                from docling.datamodel.accelerator_options import AcceleratorDevice
                from docling.datamodel.backend_options import PdfBackendOptions

                if self._config.enable_table_structure:
                    _pin_docling_model_runtime()
                pipeline_options = pdf_pipeline_options_type()
                pipeline_options.accelerator_options.num_threads = 1
                pipeline_options.accelerator_options.device = AcceleratorDevice.CPU
                pipeline_options.ocr_batch_size = 1
                pipeline_options.layout_batch_size = 1
                pipeline_options.table_batch_size = 1
                pipeline_options.do_ocr = False
                pipeline_options.do_table_structure = self._config.enable_table_structure
                format_option = pdf_format_option_type(
                    pipeline_options=pipeline_options,
                    backend_options=PdfBackendOptions.model_validate(
                        {"do_char_normalization": _DOCLING_CHARACTER_NORMALIZATION}
                    ),
                )
                from kotekomi_adapters.docling_pdf_tagged_scope import (
                    TaggedScopePdfBackend,
                    TaggedTablePdfBackend,
                )

                format_option.backend = (
                    TaggedTablePdfBackend
                    if self._config.enable_table_structure
                    else TaggedScopePdfBackend
                )
                converter = document_converter_type(
                    allowed_formats=[input_format.PDF],
                    format_options={input_format.PDF: format_option},
                )
                conversion = converter.convert(
                    document_stream_type(
                        name=f"{parse_input.document.id}.pdf",
                        stream=BytesIO(prepared.working_bytes),
                    ),
                    raises_on_error=False,
                )
                blocking_reasons = _conversion_blocking_reasons(conversion)
                if blocking_reasons:
                    return PdfParseResult(
                        preflight=replace(
                            source_preflight,
                            warnings=tuple(
                                dict.fromkeys(
                                    (
                                        *source_preflight.warnings,
                                        "source_access_blocked",
                                        *blocking_reasons,
                                    )
                                )
                            ),
                        ),
                        representation_bundle=None,
                        blocking_reasons=blocking_reasons,
                    )
                if _conversion_failed(conversion):
                    raise RuntimeError("Docling conversion returned a processor failure status.")
                if not self._config.enable_table_structure:
                    tagged_paragraph_glyph_pages = {
                        page: evidence
                        for page, evidence in getattr(
                            conversion.input._backend, "tagged_paragraph_glyph_pages", {}
                        ).items()
                        if page not in selected_ocr_pages
                    }
                    tagged_scope_pages = tuple(
                        (page, rows, tags)
                        for page, rows, tags in getattr(
                            conversion.input._backend, "tagged_scope_pages", ()
                        )
                        if page not in selected_ocr_pages
                    )
                docling_page_geometry = tuple(
                    page
                    for page in _page_geometry_from_document(conversion.document)
                    if page.page_number not in selected_ocr_pages
                )
                embedded_page_geometry = tuple(
                    page for page in page_geometry if page.page_number not in selected_ocr_pages
                )
                _validate_docling_page_geometry(docling_page_geometry, embedded_page_geometry)
                ordinary_items = tuple(
                    item
                    for item in _layout_items_from_document(conversion.document, page_geometry)
                    if item.regions[0].page_number not in selected_ocr_pages
                )
                table_items, table_fragments, reference_table_groups, ordinary_items = (
                    _table_layout_with_source_tables(
                        conversion.document,
                        page_geometry,
                        excluded_pages=frozenset(selected_ocr_pages),
                        tagged_table_pages=getattr(
                            conversion.input._backend, "tagged_table_pages", ()
                        ),
                        ordinary_items=ordinary_items,
                    )
                )
                table_member_keys = frozenset(
                    key for group in reference_table_groups for key in group.member_keys
                )
                source_cells = _tagged_block_patterns(
                    ordinary_items, getattr(conversion.input._backend, "tagged_cell_pages", {})
                )
                source_paragraphs = _tagged_block_patterns(
                    ordinary_items,
                    getattr(conversion.input._backend, "tagged_paragraph_pages", {}),
                )
                ordinary_items = _partition_tagged_cells(
                    ordinary_items, source_cells, table_member_keys
                )
                # The exact release label and its peer may exist as individual
                # source-owned cells only after the tagged partition.
                ordinary_items = _restore_tagged_release_preamble(
                    ordinary_items, source_cells, source_paragraphs, table_member_keys
                )
                source_lines = _decoded_source_lines(
                    embedded_page_geometry,
                    getattr(conversion.input._backend, "source_line_pages", {}),
                )
                ordinary_items = _partition_source_columns(
                    ordinary_items, source_lines, table_member_keys
                )
                ordinary_items = _partition_tagged_separator(
                    ordinary_items,
                    source_paragraphs,
                    table_member_keys,
                )
                ordinary_items = _restore_source_list_items(
                    ordinary_items, source_lines, table_member_keys
                )
                ordinary_items = _restore_table_unit_lines(
                    ordinary_items,
                    table_fragments,
                    source_lines,
                    protected_item_keys=table_member_keys,
                )
                embedded_items = _preserve_standalone_paragraph(
                    (*ordinary_items, *table_items), source_preflight.pages
                )
            try:
                ocr_items, transformation_payloads = _ocr_selected_pages(
                    prepared.working_bytes,
                    page_geometry,
                    selected_ocr_pages,
                    self._config,
                )
            except PdfOcrNoUsableTextError:
                raise
            except Exception as exc:
                raise PdfProcessingError(
                    code="pdf_ocr_failure",
                    failure_type=type(exc).__name__,
                    safe_message="Selective PDF OCR failed before producing a page result.",
                    retryable=True,
                ) from exc
            layout_items = _finalize_layout_items(
                (*embedded_items, *ocr_items),
                page_geometry,
                tagged_paragraph_glyph_pages=tagged_paragraph_glyph_pages,
            )
        except PdfOcrNoUsableTextError as exc:
            reason = str(exc)
            return PdfParseResult(
                preflight=replace(
                    source_preflight,
                    warnings=(*source_preflight.warnings, "selected_ocr_no_usable_text"),
                ),
                representation_bundle=None,
                transformation_payloads=(*initial_transformations, *exc.transformation_payloads),
                blocking_reasons=(reason,),
            )
        except PdfProcessingError:
            raise
        except Exception as exc:
            blocked_result = _source_blocked_result(
                exc,
                source_preflight,
            )
            if blocked_result is not None:
                return blocked_result
            raise PdfProcessingError(
                code="pdf_parser_failure",
                failure_type=type(exc).__name__,
                safe_message="PDF parser failed while constructing the representation.",
                retryable=True,
            ) from exc
        preflight = _preflight_from_layout(
            source_preflight,
            layout_items,
        )
        bundle = build_docling_representation_bundle(
            parse_input=parse_input,
            page_geometry=page_geometry,
            layout_items=layout_items,
            parser_version=parser_version,
            config=self._config,
            table_fragments=table_fragments,
            reference_table_groups=reference_table_groups,
            tagged_scope_pages=tagged_scope_pages,
            tagged_uri_pages=tagged_paragraph_glyph_pages,
            native_named_links=(
                capture_pdf_named_links(
                    prepared.working_bytes,
                    _configured_qpdf_executable(self._config.qpdf_executable),
                )
                if prepared.transformation is None and not source_encrypted
                else None
            ),
        )
        if prepared.warning == "source_repaired_with_versioned_transformation":
            bundle = _mark_repaired_bundle_degraded(bundle)

        return PdfParseResult(
            preflight=preflight,
            representation_bundle=bundle,
            transformation_payloads=(*initial_transformations, *transformation_payloads),
        )


def _mark_repaired_bundle_degraded(
    bundle: DocumentRepresentationBundle,
) -> DocumentRepresentationBundle:
    quality_report = bundle.quality_report.model_copy(
        update={
            "issues": tuple(dict.fromkeys((*bundle.quality_report.issues, "source_pdf_repaired"))),
            "analyzability": RepresentationAnalyzability.DEGRADED,
        }
    )
    template = bundle.representation.model_copy(update={"canonical_output_digest": "0" * 64})
    representation = template.model_copy(
        update={
            "canonical_output_digest": canonical_representation_digest(
                template,
                text_views=bundle.text_views,
                nodes=bundle.nodes,
                edges=bundle.edges,
                source_regions=bundle.source_regions,
                quality_report=quality_report,
                tables=bundle.tables,
                table_fragments=bundle.table_fragments,
                table_rows=bundle.table_rows,
                table_cells=bundle.table_cells,
                table_annotations=bundle.table_annotations,
                references=bundle.references,
            )
        }
    )
    return bundle.model_copy(
        update={"representation": representation, "quality_report": quality_report}
    )


@cache
def _load_docling_components() -> tuple[type[Any], type[Any], type[Any], type[Any], type[Any]]:
    """Load Docling only for an explicit PDF parse request."""

    _raise_stack_limit_for_docling_import()
    from docling.datamodel.base_models import DocumentStream, InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    return DocumentStream, InputFormat, PdfPipelineOptions, DocumentConverter, PdfFormatOption


@cache
def _pin_docling_model_runtime() -> None:
    """Make the authoritative CPU model runtime single-threaded and deterministic."""
    import random

    import numpy
    import torch

    random.seed(0)
    numpy.random.seed(0)
    torch.manual_seed(0)
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)


def cached_docling_model_snapshots() -> tuple[str, ...]:
    """Report local cache observations without resolving refs over the network."""
    try:
        from huggingface_hub.constants import HF_HUB_CACHE
    except ImportError:
        return ("docling_model_cache=unavailable",)

    observations: list[str] = []
    for name, ref in (("docling-layout-heron", "main"), ("docling-models", "v2.3.0")):
        model = Path(HF_HUB_CACHE) / f"models--docling-project--{name}"
        label = f"{name}@{ref}"
        try:
            revision = (model / "refs" / ref).read_text(encoding="ascii").strip()
            if not re.fullmatch(r"[a-f0-9]{40}", revision):
                observations.append(f"{label}=unrecognized_ref")
                continue
            snapshot = model / "snapshots" / revision
            count = sum(path.is_file() for path in snapshot.rglob("*"))
            observations.append(f"{label}={revision} cached_files={count}")
        except (OSError, UnicodeError):
            observations.append(f"{label}=cache_unavailable")
    return tuple(observations)


def _raise_stack_limit_for_docling_import() -> None:
    """Retain the operating-system stack contract for Docling imports."""


class _DoclingWorkerClient:
    """One bounded sequential request channel to a reusable native worker."""

    def __init__(self) -> None:
        self._process: subprocess.Popen[bytes] | None = None
        self._retiring = False
        self._lock = threading.Lock()

    def request(self, request_bytes: bytes, timeout_seconds: float) -> bytes:
        with self._lock:
            process = self._require_process()
            assert process.stdin is not None
            assert process.stdout is not None
            try:
                process.stdin.write(request_bytes + b"\n")
                process.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                return_code = process.poll()
                self._discard_process()
                raise _worker_exit_error(return_code) from exc
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                if not selector.select(timeout_seconds):
                    self._discard_process()
                    raise PdfProcessingError(
                        code="pdf_parser_timeout",
                        failure_type="WorkerRequestTimeout",
                        safe_message="PDF parser worker exceeded its configured timeout.",
                        retryable=True,
                    )
            response = process.stdout.readline()
            if response:
                return response
            return_code = process.poll()
            self._discard_process()
            raise _worker_exit_error(return_code)

    def close(self) -> None:
        with self._lock:
            self._discard_process()

    def _require_process(self) -> subprocess.Popen[bytes]:
        if self._process is not None and not self._retiring and self._process.poll() is None:
            return self._process
        self._discard_process()
        environment = {
            **os.environ,
            "KOTEKOMI_DOCLING_WORKER": "1",
            "OMP_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "NUMEXPR_NUM_THREADS": "1",
            "PYTHONFAULTHANDLER": "1",
            "PYTHONUNBUFFERED": "1",
        }
        try:
            self._process = subprocess.Popen(
                [sys.executable, "-m", "kotekomi_adapters.docling_pdf_worker"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=environment,
            )
        except OSError as exc:
            raise PdfProcessingError(
                code="pdf_parser_subprocess_failure",
                failure_type=type(exc).__name__,
                safe_message="PDF parser worker could not be started.",
                retryable=True,
            ) from exc
        return self._process

    def _discard_process(self) -> None:
        process = self._process
        if process is None:
            return
        # Until reaped, this is still our child even when terminate/wait
        # fails. Keep its handle for cleanup, never for another request.
        self._retiring = True
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                stream.close()
        self._process = None
        self._retiring = False


def _worker_exit_error(return_code: int | None) -> PdfProcessingError:
    forced = return_code is not None and return_code < 0
    return PdfProcessingError(
        code=("pdf_parser_forced_termination" if forced else "pdf_parser_subprocess_failure"),
        failure_type=("WorkerForcedTermination" if forced else "WorkerProcessFailure"),
        safe_message=(
            "PDF parser worker was forcibly terminated."
            if forced
            else "PDF parser worker exited without a valid result."
        ),
        retryable=True,
    )


_DOCLING_WORKER_CLIENTS = {
    "embedded": _DoclingWorkerClient(),
    "ocr": _DoclingWorkerClient(),
    "table": _DoclingWorkerClient(),
}


def close_docling_workers() -> None:
    """Close the cached native PDF subprocesses owned by this process."""
    with ExitStack() as cleanup:
        for client in _DOCLING_WORKER_CLIENTS.values():
            cleanup.callback(client.close)


atexit.register(close_docling_workers)


def _one_shot_worker_request(request_bytes: bytes, timeout_seconds: float) -> bytes:
    """Fault-injection seam retained for subprocess-boundary tests."""

    environment = {
        **os.environ,
        "KOTEKOMI_DOCLING_WORKER": "1",
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "PYTHONFAULTHANDLER": "1",
    }
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "kotekomi_adapters.docling_pdf_worker"],
            input=request_bytes,
            capture_output=True,
            check=False,
            env=environment,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise PdfProcessingError(
            code="pdf_parser_timeout",
            failure_type=type(exc).__name__,
            safe_message="PDF parser worker exceeded its configured timeout.",
            retryable=True,
        ) from exc
    except OSError as exc:
        raise PdfProcessingError(
            code="pdf_parser_subprocess_failure",
            failure_type=type(exc).__name__,
            safe_message="PDF parser worker could not be started.",
            retryable=True,
        ) from exc
    if completed.returncode != 0:
        raise _worker_exit_error(completed.returncode)
    return completed.stdout


def _worker_profile(parse_input: PdfParseInput, config: DoclingPdfParserConfig) -> str:
    if config.enable_table_structure:
        return "table"
    if not config.enable_ocr:
        return "embedded"
    try:
        preflight = preflight_pdf_source(parse_input.raw_bytes, _docling_version())
        requires_ocr = any(
            PdfExtractionPolicy(parse_input.policy_id).select_extraction_path(page)
            is PdfExtractionPath.OCR
            for page in preflight.pages
        )
    except Exception:
        return "embedded"
    return "ocr" if requires_ocr else "embedded"


def _parse_with_large_stack_worker(
    parse_input: PdfParseInput,
    config: DoclingPdfParserConfig,
) -> PdfParseResult:
    request = {
        "document": parse_input.document.model_dump(mode="json"),
        "raw_bytes_base64": base64.b64encode(parse_input.raw_bytes).decode("ascii"),
        "policy_id": parse_input.policy_id,
        "processing_task_fingerprint_id": parse_input.processing_task_fingerprint_id,
        "parsed_at": parse_input.parsed_at.isoformat(),
        "access_credential": (
            {
                "credential_id": parse_input.access_credential.credential_id,
                "password": parse_input.access_credential.password,
            }
            if parse_input.access_credential is not None
            else None
        ),
        "expected_processor_config_digest": parse_input.expected_processor_config_digest,
        "config": {
            "enable_ocr": config.enable_ocr,
            "enable_table_structure": config.enable_table_structure,
            "ocr_language": config.ocr_language,
            "ocr_render_scale": config.ocr_render_scale,
            "ocr_text_score": config.ocr_text_score,
            "worker_timeout_seconds": config.worker_timeout_seconds,
            "qpdf_executable": _configured_qpdf_executable(config.qpdf_executable),
        },
    }
    request_bytes = json.dumps(request, separators=(",", ":")).encode()
    if getattr(subprocess.run, "__module__", "subprocess") != "subprocess":
        response_bytes = _one_shot_worker_request(request_bytes, config.worker_timeout_seconds)
    else:
        response_bytes = _DOCLING_WORKER_CLIENTS[_worker_profile(parse_input, config)].request(
            request_bytes, config.worker_timeout_seconds
        )
    try:
        payload = json.loads(response_bytes)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Docling worker returned malformed JSON.") from exc
    if not isinstance(payload, dict):
        raise PdfProcessingError(
            code="pdf_parser_subprocess_failure",
            failure_type="WorkerProtocolError",
            safe_message="PDF parser worker returned an invalid result envelope.",
            retryable=True,
        )
    error_payload = payload.get("error")
    if isinstance(error_payload, dict):
        raise PdfProcessingError(
            code=str(error_payload["code"]),
            failure_type=str(error_payload["failure_type"]),
            safe_message=str(error_payload["safe_message"]),
            retryable=bool(error_payload["retryable"]),
        )
    return _pdf_parse_result_from_payload(payload)


def _pdf_parse_result_to_payload(result: PdfParseResult) -> dict[str, object]:
    return {
        "preflight": {
            "parser_name": result.preflight.parser_name,
            "parser_version": result.preflight.parser_version,
            "encrypted": result.preflight.encrypted,
            "page_inventory_disposition": result.preflight.page_inventory_disposition.value,
            "page_count": result.preflight.page_count,
            "pages": [page.__dict__ for page in result.preflight.pages],
            "warnings": list(result.preflight.warnings),
            "pdf_version": result.preflight.pdf_version,
            "permissions": list(result.preflight.permissions),
            "preflight_tool": result.preflight.preflight_tool,
            "preflight_tool_version": result.preflight.preflight_tool_version,
        },
        "representation_bundle": (
            _representation_bundle_to_worker_payload(result.representation_bundle)
            if result.representation_bundle is not None
            else None
        ),
        "transformation_payloads": [
            {
                "activity_type": payload.activity_type.value,
                "input_digest": payload.input_digest,
                "output_payload_base64": base64.b64encode(payload.output_payload).decode("ascii"),
                "output_media_type": payload.output_media_type,
                "tool_name": payload.tool_name,
                "tool_version": payload.tool_version,
                "model_name": payload.model_name,
                "model_version": payload.model_version,
                "model_digest": payload.model_digest,
                "configuration_digest": payload.configuration_digest,
                "page_scope": list(payload.page_scope),
                "language_set": list(payload.language_set),
                "confidence": payload.confidence,
            }
            for payload in result.transformation_payloads
        ],
        "blocking_reasons": list(result.blocking_reasons),
    }


def _representation_bundle_to_worker_payload(
    bundle: DocumentRepresentationBundle,
) -> dict[str, object]:
    """Serialize a large flat bundle without Pydantic's recursive bundle serializer."""
    return {
        "representation": bundle.representation.model_dump(mode="json"),
        "text_views": [record.model_dump(mode="json") for record in bundle.text_views],
        "nodes": [record.model_dump(mode="json") for record in bundle.nodes],
        "edges": [record.model_dump(mode="json") for record in bundle.edges],
        "source_regions": [record.model_dump(mode="json") for record in bundle.source_regions],
        "tables": [record.model_dump(mode="json") for record in bundle.tables],
        "table_fragments": [record.model_dump(mode="json") for record in bundle.table_fragments],
        "table_rows": [record.model_dump(mode="json") for record in bundle.table_rows],
        "table_cells": [record.model_dump(mode="json") for record in bundle.table_cells],
        "table_annotations": [
            record.model_dump(mode="json") for record in bundle.table_annotations
        ],
        "references": [record.model_dump(mode="json") for record in bundle.references],
        "quality_report": bundle.quality_report.model_dump(mode="json"),
    }


def _worker_record_list(payload: dict[str, object], key: str) -> list[object]:
    records = payload.get(key)
    if not isinstance(records, list):
        raise RuntimeError(f"Docling worker bundle {key} must be a list.")
    return records


def _representation_bundle_from_worker_payload(
    payload: dict[str, object],
) -> DocumentRepresentationBundle:
    """Validate every worker record before constructing the authoritative bundle."""
    representation = payload.get("representation")
    quality_report = payload.get("quality_report")
    if not isinstance(representation, dict) or not isinstance(quality_report, dict):
        raise RuntimeError("Docling worker bundle envelope is malformed.")
    try:
        return DocumentRepresentationBundle(
            representation=DocumentRepresentation.model_validate_json(json.dumps(representation)),
            text_views=tuple(
                TextView.model_validate_json(json.dumps(record))
                for record in _worker_record_list(payload, "text_views")
            ),
            nodes=tuple(
                DocumentNode.model_validate_json(json.dumps(record))
                for record in _worker_record_list(payload, "nodes")
            ),
            edges=tuple(
                DocumentEdge.model_validate_json(json.dumps(record))
                for record in _worker_record_list(payload, "edges")
            ),
            source_regions=tuple(
                SourceRegion.model_validate_json(json.dumps(record))
                for record in _worker_record_list(payload, "source_regions")
            ),
            tables=tuple(
                DocumentTable.model_validate_json(json.dumps(record))
                for record in _worker_record_list(payload, "tables")
            ),
            table_fragments=tuple(
                DocumentTableFragment.model_validate_json(json.dumps(record))
                for record in _worker_record_list(payload, "table_fragments")
            ),
            table_rows=tuple(
                DocumentTableRow.model_validate_json(json.dumps(record))
                for record in _worker_record_list(payload, "table_rows")
            ),
            table_cells=tuple(
                DocumentTableCell.model_validate_json(json.dumps(record))
                for record in _worker_record_list(payload, "table_cells")
            ),
            table_annotations=tuple(
                DocumentTableAnnotation.model_validate_json(json.dumps(record))
                for record in _worker_record_list(payload, "table_annotations")
            ),
            references=tuple(
                DocumentReference.model_validate_json(json.dumps(record))
                for record in _worker_record_list(payload, "references")
            ),
            quality_report=ParseQualityReport.model_validate_json(json.dumps(quality_report)),
        )
    except ValueError as exc:
        raise RuntimeError("Docling worker bundle records are invalid.") from exc


def _pdf_parse_result_from_payload(payload: dict[str, object]) -> PdfParseResult:
    preflight_payload = payload.get("preflight")
    if not isinstance(preflight_payload, dict):
        raise RuntimeError("Docling worker result is missing preflight.")
    pages_payload = preflight_payload.get("pages")
    if not isinstance(pages_payload, list):
        raise RuntimeError("Docling worker preflight pages are malformed.")
    try:
        pages = tuple(
            PdfPagePreflight(
                page_index=int(page["page_index"]),
                width=float(page["width"]),
                height=float(page["height"]),
                rotation=int(page["rotation"]),
                embedded_text_character_count=int(page["embedded_text_character_count"]),
                warnings=tuple(page.get("warnings", [])),
                crop_left=float(page.get("crop_left", 0.0)),
                crop_top=float(page.get("crop_top", 0.0)),
                crop_right=(
                    float(page["crop_right"]) if page.get("crop_right") is not None else None
                ),
                crop_bottom=(
                    float(page["crop_bottom"]) if page.get("crop_bottom") is not None else None
                ),
                image_coverage=float(page.get("image_coverage", 0.0)),
                suspicious_glyph_rate=float(page.get("suspicious_glyph_rate", 0.0)),
                glyph_issue_count=int(page.get("glyph_issue_count", 0)),
            )
            for page in pages_payload
            if isinstance(page, dict)
        )
        if len(pages) != len(pages_payload):
            raise ValueError("page must be an object")
        preflight = PdfPreflight(
            parser_name=str(preflight_payload["parser_name"]),
            parser_version=str(preflight_payload["parser_version"]),
            preflight_tool=str(preflight_payload["preflight_tool"]),
            preflight_tool_version=str(preflight_payload["preflight_tool_version"]),
            encrypted=bool(preflight_payload["encrypted"]),
            page_inventory_disposition=PdfPageInventoryDisposition(
                str(preflight_payload["page_inventory_disposition"])
            ),
            page_count=(
                int(preflight_payload["page_count"])
                if preflight_payload.get("page_count") is not None
                else None
            ),
            pages=pages,
            warnings=tuple(preflight_payload.get("warnings", [])),
            pdf_version=str(preflight_payload.get("pdf_version", "unknown")),
            permissions=tuple(preflight_payload.get("permissions", [])),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Docling worker preflight is malformed.") from exc
    bundle_payload = payload.get("representation_bundle")
    if bundle_payload is not None and not isinstance(bundle_payload, dict):
        raise RuntimeError("Docling worker representation bundle is malformed.")
    blocking_reasons = payload.get("blocking_reasons", [])
    if not isinstance(blocking_reasons, list) or not all(
        isinstance(reason, str) for reason in blocking_reasons
    ):
        raise RuntimeError("Docling worker blocking reasons are malformed.")
    transformations_payload = payload.get("transformation_payloads", [])
    if not isinstance(transformations_payload, list):
        raise RuntimeError("Docling worker transformation payloads are malformed.")
    try:
        transformations = tuple(
            PdfTransformationPayload(
                activity_type=PdfTransformationType(str(item["activity_type"])),
                input_digest=str(item["input_digest"]),
                output_payload=base64.b64decode(str(item["output_payload_base64"]), validate=True),
                output_media_type=str(item["output_media_type"]),
                tool_name=str(item["tool_name"]),
                tool_version=str(item["tool_version"]),
                model_name=str(item["model_name"]),
                model_version=str(item["model_version"]),
                model_digest=str(item["model_digest"]),
                configuration_digest=str(item["configuration_digest"]),
                page_scope=tuple(int(page) for page in item["page_scope"]),
                language_set=tuple(str(language) for language in item["language_set"]),
                confidence=(
                    float(item["confidence"]) if item.get("confidence") is not None else None
                ),
            )
            for item in transformations_payload
            if isinstance(item, dict)
        )
        if len(transformations) != len(transformations_payload):
            raise ValueError("transformation must be an object")
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Docling worker transformation payload is malformed.") from exc
    return PdfParseResult(
        preflight=preflight,
        representation_bundle=(
            _representation_bundle_from_worker_payload(bundle_payload)
            if bundle_payload is not None
            else None
        ),
        transformation_payloads=transformations,
        blocking_reasons=tuple(blocking_reasons),
    )


def _docling_version() -> str:
    try:
        return version("docling")
    except PackageNotFoundError as exc:
        raise RuntimeError(
            "Docling package version is unavailable for authoritative processing."
        ) from exc


_DOCLING_CHARACTER_NORMALIZATION = False


def _parser_configuration(
    config: DoclingPdfParserConfig,
    policy_id: str,
) -> dict[str, object]:
    ocr_identity = _rapidocr_identity() if config.enable_ocr else None
    return {
        "enable_ocr": config.enable_ocr,
        "enable_table_structure": config.enable_table_structure,
        "docling_parse_character_normalization": _DOCLING_CHARACTER_NORMALIZATION,
        "docling_parse_version": version("docling-parse"),
        "ocr_language": config.ocr_language,
        "ocr_render_scale": config.ocr_render_scale,
        "ocr_text_score": config.ocr_text_score,
        "worker_timeout_seconds": config.worker_timeout_seconds,
        "qpdf_executable": _configured_qpdf_executable(config.qpdf_executable),
        "ocr_identity": ocr_identity,
        "ocr_render_engine": (
            {"name": "pypdfium2", "version": version("pypdfium2")} if config.enable_ocr else None
        ),
        "page_selection_policy_version": PdfExtractionPolicy.policy_version,
        "policy_id": policy_id,
        "layout_contract_version": "canonical_pdf_layout_v20",
        "native_named_citation_contract": {
            "version": "pdf_named_citation_v2",
            "pdfium_version": version("pypdfium2"),
        },
        "blocked_inventory_contract": "pdf_syntax_page_tree_v1",
        "docling_execution": {
            "accelerator_device": "cpu",
            "accelerator_threads": 1,
            "ocr_batch_size": 1,
            "layout_batch_size": 1,
            "table_batch_size": 1,
            "table_structure_mode": "accurate",
            "worker_protocol": "persistent_line_delimited_flat_bundle_records_v2",
            "worker_pool_partition": "table_or_ocr_requirement_or_embedded",
            "worker_main_stack_bytes": "operating_system_default",
            "worker_thread_stack_bytes": "runtime_default",
            "python_hash_seed": "runtime_randomized_but_output_canonicalized",
            "table_model_runtime": (
                {
                    "random_seed": 0,
                    "torch_deterministic_algorithms": True,
                }
                if config.enable_table_structure
                else None
            ),
        },
        "pdfimages_version": _pdfimages_version(),
        "pdffonts_version": _pdffonts_version(),
        "pdfinfo_version": _pdfinfo_version(),
        "pdftotext_version": _pdftotext_version(),
        "qpdf_version": _qpdf_version(_configured_qpdf_executable(config.qpdf_executable)),
    }


def _page_geometry_from_document(document: DoclingDocument) -> tuple[_PageGeometry, ...]:
    pages = tuple(
        _PageGeometry(
            page_number=int(page_number),
            width=float(page.size.width),
            height=float(page.size.height),
            rotation=0,
        )
        for page_number, page in sorted(document.pages.items())
    )
    if not pages:
        raise ValueError("Docling conversion produced no PDF pages.")
    return pages


def _page_geometry_from_preflight(
    preflight: PdfPreflight,
) -> tuple[_PageGeometry, ...]:
    return tuple(
        _PageGeometry(page.page_index, page.width, page.height, page.rotation)
        for page in preflight.pages
    )


def _validate_docling_page_geometry(
    docling_pages: tuple[_PageGeometry, ...],
    source_pages: tuple[_PageGeometry, ...],
) -> None:
    source_by_number = {page.page_number: page for page in source_pages}
    for docling_page in docling_pages:
        source_page = source_by_number.get(docling_page.page_number)
        if source_page is None:
            raise ValueError("Docling returned a page outside the source inventory.")
        if not (
            math.isclose(
                docling_page.width,
                source_page.width,
                rel_tol=0.0,
                abs_tol=PAGE_GEOMETRY_TOLERANCE_POINTS,
            )
            and math.isclose(
                docling_page.height,
                source_page.height,
                rel_tol=0.0,
                abs_tol=PAGE_GEOMETRY_TOLERANCE_POINTS,
            )
        ):
            raise ValueError("Docling page geometry disagrees with canonical source geometry.")


def _layout_items_from_document(
    document: DoclingDocument,
    page_geometry: tuple[_PageGeometry, ...],
) -> tuple[_LayoutItem, ...]:
    geometry_by_page = {page.page_number: page for page in page_geometry}
    layout_items: list[_LayoutItem] = []
    seen_item_refs: set[str] = set()
    heading_stack: list[tuple[int, str]] = []
    for item, depth in document.iterate_items():
        layout_item = _layout_item_from_docling_item(item, geometry_by_page)
        if layout_item is not None:
            item_key = str(getattr(item, "self_ref", ""))
            while heading_stack and heading_stack[-1][0] >= depth:
                heading_stack.pop()
            source_heading_parent_key = heading_stack[-1][1] if heading_stack else None
            layout_items.append(
                replace(
                    layout_item,
                    source_item_key=item_key or None,
                    source_heading_parent_key=source_heading_parent_key,
                )
            )
            seen_item_refs.add(item_key)
            if layout_item.node_type == "heading" and item_key:
                heading_stack.append((depth, item_key))
    for item in cast(Any, document.texts):
        content_layer = getattr(getattr(item, "content_layer", None), "value", None)
        item_ref = str(getattr(item, "self_ref", ""))
        if content_layer != "furniture" or item_ref in seen_item_refs:
            continue
        layout_item = _layout_item_from_docling_item(item, geometry_by_page, node_type="furniture")
        if layout_item is not None:
            layout_items.append(layout_item)
    return tuple(layout_items)


def _table_layout_from_document(
    document: DoclingDocument,
    page_geometry: tuple[_PageGeometry, ...],
    *,
    excluded_pages: frozenset[int],
) -> tuple[
    tuple[_LayoutItem, ...], tuple[_TableFragmentSpec, ...], tuple[_ReferenceTableGroup, ...]
]:
    items, fragments, groups, _ = _table_layout_with_source_tables(
        document,
        page_geometry,
        excluded_pages=excluded_pages,
        tagged_table_pages=(),
        ordinary_items=(),
    )
    return items, fragments, groups


def _table_layout_with_source_tables(
    document: DoclingDocument,
    page_geometry: tuple[_PageGeometry, ...],
    *,
    excluded_pages: frozenset[int],
    tagged_table_pages: tuple[TaggedTablePage, ...],
    ordinary_items: tuple[_LayoutItem, ...],
) -> tuple[
    tuple[_LayoutItem, ...],
    tuple[_TableFragmentSpec, ...],
    tuple[_ReferenceTableGroup, ...],
    tuple[_LayoutItem, ...],
]:
    native_tables, reference_groups = _native_table_layouts(
        document, page_geometry, excluded_pages=excluded_pages
    )
    geometry_by_page = {page.page_number: page for page in page_geometry}
    if tagged_table_pages:
        native_tables, ordinary_items = _fill_tagged_table_gaps(
            native_tables,
            tagged_table_pages,
            ordinary_items,
            geometry_by_page,
            excluded_pages
            | frozenset(
                region.page_number for group in reference_groups for region in group.regions
            ),
        )
    continuations = _source_table_continuations(native_tables, reference_groups, ordinary_items)
    recovered_header_indexes = _recovered_column_header_indexes(native_tables, continuations)
    items: list[_LayoutItem] = []
    fragments: list[_TableFragmentSpec] = []
    prior_signature: tuple[tuple[int, str], ...] | None = None
    prior_table_index: int | None = None
    logical_table_index = 0
    fragment_index = 0
    for native_table in native_tables:
        native_table_index = native_table.native_table_index
        table_regions = native_table.regions
        page_numbers = native_table.page_numbers
        raw_cells = native_table.raw_cells
        row_count = native_table.row_count
        column_count = native_table.column_count
        promoted_header_indexes = recovered_header_indexes.get(native_table_index, frozenset())
        header_signature = native_table.declared_header_signature or (
            native_table.leading_row_signature if promoted_header_indexes else ()
        )
        if (
            header_signature
            and prior_signature == header_signature
            and prior_table_index is not None
            and (prior_table_index, native_table_index) in continuations
        ):
            fragment_index += 1
        else:
            logical_table_index += 1
            fragment_index = 0
        prior_signature = header_signature
        prior_table_index = native_table_index

        normalized = _normalized_docling_table_cells(
            raw_cells,
            row_count=row_count,
            column_count=column_count,
        )
        column_header_indexes = frozenset(
            native_index
            for native_index, cell in enumerate(raw_cells)
            if bool(cell.column_header) or native_index in promoted_header_indexes
        )

        semantic_key_by_native_index: dict[int, str] = {}
        for native_index, cell in enumerate(raw_cells):
            text = " ".join(str(cell.text).split())
            if not text:
                continue
            semantic_key = f"table:{native_table_index}:cell:{native_index}"
            semantic_key_by_native_index[native_index] = semantic_key
            page = geometry_by_page[page_numbers[0]]
            region = _layout_region_from_bbox(cell.bbox, page)
            is_row_header = bool(cell.row_header)
            cell_is_column_header = native_index in column_header_indexes
            if is_row_header and cell_is_column_header:
                node_type = "table_corner_header"
            elif is_row_header:
                node_type = "table_row_header"
            elif cell_is_column_header:
                node_type = "table_column_header"
            else:
                node_type = "table_cell"
            items.append(
                _LayoutItem(
                    text=text,
                    node_type=node_type,
                    regions=(region,),
                    semantic_key=semantic_key,
                )
            )
        specs: list[_TableCellSpec] = []
        occupied: set[tuple[int, int]] = set()
        for native_index, normalized_cell in enumerate(normalized):
            start_row, end_row, start_column, end_column = normalized_cell
            occupied.update(
                (row, column)
                for row in range(start_row, end_row)
                for column in range(start_column, end_column)
            )
            cell = raw_cells[native_index]
            row_header_keys = tuple(
                semantic_key_by_native_index[index]
                for index, header in enumerate(normalized)
                if index in semantic_key_by_native_index
                and bool(raw_cells[index].row_header)
                and header[0] <= start_row < header[1]
                and header[2] < start_column
            )
            column_header_keys = tuple(
                semantic_key_by_native_index[index]
                for index, header in enumerate(normalized)
                if index in semantic_key_by_native_index
                and index in column_header_indexes
                and header[0] < start_row
                and header[2] <= start_column < header[3]
            )
            specs.append(
                _TableCellSpec(
                    semantic_key=semantic_key_by_native_index.get(native_index),
                    row_index=start_row,
                    column_index=start_column,
                    row_span=end_row - start_row,
                    column_span=end_column - start_column,
                    is_row_header=bool(cell.row_header),
                    is_column_header=native_index in column_header_indexes,
                    row_header_keys=row_header_keys,
                    column_header_keys=column_header_keys,
                )
            )
        for row in range(row_count):
            for column in range(column_count):
                if (row, column) not in occupied:
                    specs.append(
                        _TableCellSpec(
                            semantic_key=None,
                            row_index=row,
                            column_index=column,
                            row_span=1,
                            column_span=1,
                            is_row_header=False,
                            is_column_header=False,
                            row_header_keys=tuple(
                                semantic_key_by_native_index[index]
                                for index, header in enumerate(normalized)
                                if index in semantic_key_by_native_index
                                and bool(raw_cells[index].row_header)
                                and header[0] <= row < header[1]
                                and header[2] < column
                            ),
                            column_header_keys=tuple(
                                semantic_key_by_native_index[index]
                                for index, header in enumerate(normalized)
                                if index in semantic_key_by_native_index
                                and index in column_header_indexes
                                and header[0] < row
                                and header[2] <= column < header[3]
                            ),
                        )
                    )
        fragments.append(
            _TableFragmentSpec(
                table_index=logical_table_index,
                fragment_index=fragment_index,
                page_numbers=page_numbers,
                regions=table_regions,
                row_count=row_count,
                column_count=column_count,
                cells=tuple(sorted(specs, key=lambda spec: (spec.row_index, spec.column_index))),
            )
        )
    return tuple(items), tuple(fragments), reference_groups, ordinary_items


def _text_marks(text: str) -> Counter[str]:
    return Counter(character for character in text if not character.isspace())


def _tagged_grid_cells(
    grid: TaggedTablePage, page: _PageGeometry, ordinary_items: tuple[_LayoutItem, ...]
) -> tuple[tuple[Any, ...], frozenset[int]] | None:
    from docling_core.types.doc.items.table.table_data import TableCell

    _, rows, tags = grid
    by_mark: dict[int, list[PdfMarkedContentTag]] = defaultdict(list)
    for tag in tags:
        by_mark[tag.mcid].append(tag)
    page_nodes = {
        index: item
        for index, item in enumerate(ordinary_items)
        if all(region.page_number == page.page_number for region in item.regions)
    }
    owners: dict[int, Counter[str]] = defaultdict(Counter)
    cells: list[TableCell] = []
    for row, marks in enumerate(rows):
        for column, mcid in enumerate(marks):
            glyphs = sorted(by_mark[mcid], key=lambda tag: tag.index)
            if not glyphs or any(tag.artifact_type is not None for tag in glyphs):
                return None
            boxes = []
            for tag in glyphs:
                if not tag.text.strip():
                    continue
                if tag.rect is None:
                    return None
                box = tag.rect.to_bounding_box().to_top_left_origin(page.height)
                x, y = (box.l + box.r) / 2, (box.t + box.b) / 2
                hits = [
                    index
                    for index, item in page_nodes.items()
                    if any(
                        region.left <= x <= region.right and region.top <= y <= region.bottom
                        for region in item.regions
                    )
                ]
                if len(hits) != 1 or page_nodes[hits[0]].node_type == "furniture":
                    return None
                owners[hits[0]].update(_text_marks(tag.text))
                boxes.append(box)
            bbox = (
                boxes[0].model_copy(
                    update={
                        "l": min(box.l for box in boxes),
                        "r": max(box.r for box in boxes),
                        "t": min(box.t for box in boxes),
                        "b": max(box.b for box in boxes),
                    }
                )
                if boxes
                else None
            )
            cells.append(
                TableCell(
                    bbox=bbox,
                    text="".join(tag.text for tag in glyphs),
                    start_row_offset_idx=row,
                    end_row_offset_idx=row + 1,
                    start_col_offset_idx=column,
                    end_col_offset_idx=column + 1,
                    column_header=row == 0,
                )
            )
    if any(marks != _text_marks(page_nodes[index].text) for index, marks in owners.items()):
        return None
    return tuple(cells), frozenset(owners)


def _fill_tagged_table_gaps(
    native_tables: tuple[_NativeTableLayout, ...],
    tagged_pages: tuple[TaggedTablePage, ...],
    ordinary_items: tuple[_LayoutItem, ...],
    geometry: dict[int, _PageGeometry],
    excluded_pages: frozenset[int],
) -> tuple[tuple[_NativeTableLayout, ...], tuple[_LayoutItem, ...]]:
    grids: dict[int, list[TaggedTablePage]] = defaultdict(list)
    for grid in tagged_pages:
        grids[grid[0]].append(grid)
    tables: list[_NativeTableLayout] = []
    consumed: set[int] = set()
    next_index = max((table.native_table_index for table in native_tables), default=0) + 1
    for left, right in zip(native_tables, native_tables[1:], strict=False):
        tables.append(left)
        page = left.page_numbers[-1] + 1
        signature = left.declared_header_signature
        if (
            right.page_numbers[0] != page + 1
            or page in excluded_pages
            or not signature
            or signature != right.declared_header_signature
            or len(grids[page]) != 1
            or page not in geometry
        ):
            continue
        (grid,) = grids[page]
        recovered = _tagged_grid_cells(grid, geometry[page], ordinary_items)
        if recovered is None:
            continue
        cells, indexes = recovered
        rows = grid[1]
        tagged_signature = _table_row_signature(cells, row_index=0, column_headers_only=True)
        if tuple((col, "".join(text.split())) for col, text in tagged_signature) != tuple(
            (col, "".join(text.split())) for col, text in signature
        ):
            continue
        boxes = [cell.bbox for cell in cells if cell.bbox is not None]
        region = boxes[0].model_copy(
            update={
                "l": min(box.l for box in boxes),
                "r": max(box.r for box in boxes),
                "t": min(box.t for box in boxes),
                "b": max(box.b for box in boxes),
            }
        )
        tables.append(
            _NativeTableLayout(
                native_table_index=next_index,
                page_numbers=(page,),
                regions=(_layout_region_from_bbox(region, geometry[page]),),
                raw_cells=cells,
                row_count=len(rows),
                column_count=len(rows[0]),
                declared_header_signature=signature,
                leading_row_index=0,
                leading_row_signature=tagged_signature,
            )
        )
        next_index += 1
        consumed.update(indexes)
    tables.extend(native_tables[-1:])
    return tuple(tables), tuple(
        item for index, item in enumerate(ordinary_items) if index not in consumed
    )


def _native_table_layouts(
    document: DoclingDocument,
    page_geometry: tuple[_PageGeometry, ...],
    *,
    excluded_pages: frozenset[int],
) -> tuple[tuple[_NativeTableLayout, ...], tuple[_ReferenceTableGroup, ...]]:
    from docling_core.types.doc.items.table.table_data import RichTableCell

    geometry_by_page = {page.page_number: page for page in page_geometry}
    native_tables: list[_NativeTableLayout] = []
    reference_groups: list[_ReferenceTableGroup] = []
    for native_table_index, table in enumerate(document.tables, start=1):
        provenance = tuple(table.prov)
        if not provenance:
            raise ValueError("Docling table has no PDF provenance.")
        regions = tuple(
            _layout_region_from_provenance(item, geometry_by_page) for item in provenance
        )
        page_numbers = tuple(sorted({region.page_number for region in regions}))
        if set(page_numbers) & excluded_pages:
            continue
        data = table.data
        raw_cells = tuple(data.table_cells)
        row_count = int(data.num_rows)
        column_count = int(data.num_cols)
        # Docling wraps a zero-grid region with children in a geometry-free RichTableCell.
        if row_count == column_count == len(raw_cells) == 1:
            cell = raw_cells[0]
            if (
                isinstance(cell, RichTableCell)
                and not cell.text
                and cell.bbox is None
                and not (cell.row_header or cell.column_header or cell.row_section)
                and cell.row_span == cell.col_span == 1
                and cell.start_row_offset_idx == cell.start_col_offset_idx == 0
                and cell.end_row_offset_idx == cell.end_col_offset_idx == 1
            ):
                reference_groups.append(
                    _ReferenceTableGroup(
                        regions, _reference_table_member_keys(document, table, cell)
                    )
                )
                continue
        if row_count <= 0 or column_count <= 0 or not raw_cells:
            raise ValueError("Docling table structure has no canonical rows or cells.")
        column_header_rows = tuple(
            int(cell.start_row_offset_idx) for cell in raw_cells if bool(cell.column_header)
        )
        leading_row_index = min(int(cell.start_row_offset_idx) for cell in raw_cells)
        native_tables.append(
            _NativeTableLayout(
                native_table_index=native_table_index,
                page_numbers=page_numbers,
                regions=regions,
                raw_cells=raw_cells,
                row_count=row_count,
                column_count=column_count,
                declared_header_signature=_table_row_signature(
                    raw_cells,
                    row_index=min(column_header_rows, default=-1),
                    column_headers_only=True,
                ),
                leading_row_index=leading_row_index,
                leading_row_signature=_table_row_signature(
                    raw_cells,
                    row_index=leading_row_index,
                    column_headers_only=False,
                ),
            )
        )
    return tuple(native_tables), tuple(reference_groups)


def _reference_table_member_keys(
    document: DoclingDocument, table: TableItem, cell: RichTableCell
) -> tuple[str, ...]:
    from docling_core.types.doc.items.group import GroupItem

    try:
        group = cell.ref.resolve(document)
    except (AttributeError, IndexError, RuntimeError) as exc:
        raise ValueError("Docling reference-backed table has an unresolved group.") from exc
    if not isinstance(group, GroupItem) or group.parent != table.get_ref():
        raise ValueError("Docling reference-backed table does not own its referenced group.")
    member_keys = tuple(child.cref for child in group.children)
    if not member_keys or len(set(member_keys)) != len(member_keys):
        raise ValueError(
            "Docling reference-backed table has missing or repeated member references."
        )
    return member_keys


def _table_row_signature(
    raw_cells: tuple[Any, ...],
    *,
    row_index: int,
    column_headers_only: bool,
) -> tuple[tuple[int, str], ...]:
    return tuple(
        (int(cell.start_col_offset_idx), " ".join(str(cell.text).split()).casefold())
        for _, cell in sorted(
            enumerate(raw_cells),
            key=lambda item: (
                int(item[1].start_col_offset_idx),
                int(item[1].end_col_offset_idx),
                item[0],
            ),
        )
        if int(cell.start_row_offset_idx) == row_index
        and (not column_headers_only or bool(cell.column_header))
    )


def _source_table_continuations(
    native_tables: tuple[_NativeTableLayout, ...],
    reference_groups: tuple[_ReferenceTableGroup, ...],
    ordinary_items: tuple[_LayoutItem, ...],
) -> frozenset[tuple[int, int]]:
    """Find reciprocal exact captions around otherwise independent page fragments."""
    table_counts = Counter(page for table in native_tables for page in table.page_numbers)
    for group in reference_groups:
        table_counts.update({region.page_number for region in group.regions})
    caption = re.compile(
        r"Table\s+([a-z0-9]+(?:[.-][a-z0-9]+)*)\s+Continued"
        r"(?:\s+on\s+Page\s+([1-9][0-9]*))?\.?",
        re.IGNORECASE,
    )
    notes: dict[int, list[tuple[_LayoutRegion, str, str | None]]] = defaultdict(list)
    for item in ordinary_items:
        if item.node_type != "table_caption" or len(item.regions) != 1:
            continue
        match = caption.fullmatch(item.text.strip())
        if match is not None:
            (region,) = item.regions
            notes[region.page_number].append((region, match[1].casefold(), match[2]))

    def scoped_note(
        table: _NativeTableLayout, page: int, *, before: bool
    ) -> tuple[str, str | None] | None:
        page_regions = [region for region in table.regions if region.page_number == page]
        if table_counts[page] != 1 or len(page_regions) != 1:
            return None
        (bounds,) = page_regions
        adjacent = [
            (label, destination)
            for region, label, destination in notes[page]
            if max(bounds.left, region.left) < min(bounds.right, region.right)
            and (region.bottom <= bounds.top if before else bounds.bottom <= region.top)
        ]
        return adjacent[0] if len(adjacent) == 1 else None

    pairs: set[tuple[int, int]] = set()
    for left, right in zip(native_tables, native_tables[1:], strict=False):
        left_page, right_page = left.page_numbers[-1], right.page_numbers[0]
        if right_page != left_page + 1:
            continue
        departure = scoped_note(left, left_page, before=False)
        arrival = scoped_note(right, right_page, before=True)
        if (
            arrival is not None
            and arrival[1] is None
            and departure == (arrival[0], str(right_page))
        ):
            pairs.add((left.native_table_index, right.native_table_index))
    return frozenset(pairs)


def _recovered_column_header_indexes(
    native_tables: tuple[_NativeTableLayout, ...],
    continuations: frozenset[tuple[int, int]],
) -> dict[int, frozenset[int]]:
    recovered: dict[int, frozenset[int]] = {}
    for current, following in zip(native_tables, native_tables[1:], strict=False):
        if (
            current.declared_header_signature
            or not current.leading_row_signature
            or current.leading_row_signature != following.declared_header_signature
            or (current.native_table_index, following.native_table_index) not in continuations
        ):
            continue
        recovered[current.native_table_index] = frozenset(
            native_index
            for native_index, cell in enumerate(current.raw_cells)
            if int(cell.start_row_offset_idx) == current.leading_row_index
        )
    return recovered


def _normalized_docling_table_cells(
    raw_cells: tuple[Any, ...],
    *,
    row_count: int,
    column_count: int,
) -> tuple[tuple[int, int, int, int], ...]:
    normalized = [
        [
            int(cell.start_row_offset_idx),
            int(cell.end_row_offset_idx),
            int(cell.start_col_offset_idx),
            int(cell.end_col_offset_idx),
        ]
        for cell in raw_cells
    ]
    for index, cell in enumerate(raw_cells):
        if bool(cell.row_header):
            next_rows = tuple(
                candidate[0]
                for candidate, other in zip(normalized, raw_cells, strict=True)
                if bool(other.row_header)
                and candidate[2] == normalized[index][2]
                and candidate[0] > normalized[index][0]
            )
            normalized[index][1] = min(next_rows, default=row_count)
        if bool(cell.column_header):
            peers = tuple(
                (peer_index, candidate)
                for peer_index, (candidate, other) in enumerate(
                    zip(normalized, raw_cells, strict=True)
                )
                if bool(other.column_header) and candidate[0] == normalized[index][0]
            )
            later_starts = tuple(
                candidate[2]
                for peer_index, candidate in peers
                if peer_index != index and candidate[2] > normalized[index][2]
            )
            if later_starts:
                normalized[index][3] = min(later_starts)
            elif len(peers) > 1:
                normalized[index][3] = column_count
            else:
                child_headers = tuple(
                    candidate
                    for candidate, other in zip(normalized, raw_cells, strict=True)
                    if bool(other.column_header) and candidate[0] > normalized[index][0]
                )
                if child_headers:
                    normalized[index][2] = min(candidate[2] for candidate in child_headers)
                    normalized[index][3] = max(candidate[3] for candidate in child_headers)
    for start_row, end_row, start_column, end_column in normalized:
        if not (
            0 <= start_row < end_row <= row_count and 0 <= start_column < end_column <= column_count
        ):
            raise ValueError("Docling table cell span lies outside its table grid.")
    return tuple(tuple(values) for values in normalized)  # type: ignore[return-value]


def _layout_region_from_bbox(bounding_box: Any, page: _PageGeometry) -> _LayoutRegion:
    coordinate_origin = str(getattr(getattr(bounding_box, "coord_origin", None), "value", ""))
    left = float(bounding_box.l)
    right = float(bounding_box.r)
    if coordinate_origin == "BOTTOMLEFT":
        top = page.height - float(bounding_box.t)
        bottom = page.height - float(bounding_box.b)
    elif coordinate_origin == "TOPLEFT":
        top = float(bounding_box.t)
        bottom = float(bounding_box.b)
    else:
        raise ValueError("Docling table cell uses an unknown coordinate origin.")
    if left < 0 or top < 0 or right <= left or bottom <= top:
        raise ValueError("Docling table cell has invalid PDF bounds.")
    if right > page.width or bottom > page.height:
        raise ValueError("Docling table cell exceeds its PDF page bounds.")
    return _LayoutRegion(
        page.page_number,
        page.width,
        page.height,
        left,
        top,
        right,
        bottom,
        page.rotation,
    )


def _preserve_standalone_paragraph(
    items: tuple[_LayoutItem, ...], pages: tuple[PdfPagePreflight, ...]
) -> tuple[_LayoutItem, ...]:
    # On the short standard-font path a lone sentence can be labeled as a
    # heading. Preserve the paragraph that OCR used to expose for review.
    if len(pages) != 1 or len(items) != 1 or STANDARD_LATIN_WITHOUT_MAP not in pages[0].warnings:
        return items
    item = items[0]
    if (
        item.node_type == "heading"
        and item.text.rstrip().endswith(".")
        and len(item.text.split()) > 1
    ):
        return (replace(item, node_type="paragraph", heading_level=None),)
    return items


def _finalize_layout_items(
    layout_items: tuple[_LayoutItem, ...],
    page_geometry: tuple[_PageGeometry, ...],
    *,
    tagged_paragraph_glyph_pages: dict[int, TaggedParagraphGlyphPage] | None = None,
) -> tuple[_LayoutItem, ...]:
    if not layout_items:
        raise ValueError("PDF processing produced no usable text items.")
    # Only exact corroborating native furniture can repair a missing
    # embedded label; text recurrence never demotes body.
    items = _corroborate_native_furniture(layout_items)
    if tagged_paragraph_glyph_pages:
        from kotekomi_adapters.docling_pdf_tagged_scope import (
            bind_authored_blockquotes,
            restore_authored_paragraphs,
        )

        items = restore_authored_paragraphs(items, tagged_paragraph_glyph_pages)
        items = bind_authored_blockquotes(items, tagged_paragraph_glyph_pages)
    leveled_items = _assign_heading_levels(_restore_corroborated_headings(items))
    return _order_layout_items(leveled_items, page_geometry)


def _layout_item_from_docling_item(
    item: Any,
    geometry_by_page: dict[int, _PageGeometry],
    *,
    node_type: str | None = None,
) -> _LayoutItem | None:
    text = getattr(item, "text", None)
    if text is None:
        return None
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Docling text item has no usable text.")
    provenance = tuple(cast(Any, getattr(item, "prov", ())))
    if not provenance:
        raise ValueError("Docling text item has no PDF provenance.")
    regions = tuple(
        _layout_region_from_provenance(provenance_item, geometry_by_page)
        for provenance_item in provenance
    )
    label = getattr(getattr(item, "label", None), "value", None)
    content_layer = getattr(getattr(item, "content_layer", None), "value", None)
    resolved_node_type = node_type
    if resolved_node_type is None:
        resolved_node_type = {
            "section_header": "heading",
            "title": "heading",
            "list_item": "list_item",
            "caption": "caption",
            "footnote": "footnote",
            "page_header": "furniture",
            "page_footer": "furniture",
        }.get(str(label), "paragraph")
    if content_layer == "furniture":
        resolved_node_type = "furniture"
    normalized_text = text.strip()
    if resolved_node_type == "heading" and not _has_semantic_heading_text(normalized_text):
        resolved_node_type = "paragraph"
    if re.match(r"^Table\s+\w+", normalized_text, re.IGNORECASE):
        resolved_node_type = "table_caption"
    elif _is_table_unit_line(normalized_text):
        resolved_node_type = "table_unit"
    elif re.match(r"^Footnote\s+\([A-Za-z0-9]+\):", normalized_text, re.IGNORECASE):
        resolved_node_type = "footnote"
    elif re.match(r"^(?:Note|\([A-Za-z0-9]+\)):", normalized_text, re.IGNORECASE):
        resolved_node_type = "table_note"
    heading_level = getattr(item, "level", None) if resolved_node_type == "heading" else None
    marker = getattr(item, "marker", None) if resolved_node_type == "list_item" else None
    return _LayoutItem(
        text=text,
        node_type=resolved_node_type,
        regions=regions,
        heading_level=int(heading_level) if heading_level is not None else None,
        marker=str(marker) if marker else None,
        source_page_header=label == "page_header",
    )


def _has_semantic_heading_text(value: str) -> bool:
    return any(character.isalnum() for character in value)


def _ocr_selected_pages(
    raw_bytes: bytes,
    page_geometry: tuple[_PageGeometry, ...],
    selected_pages: tuple[int, ...],
    config: DoclingPdfParserConfig,
) -> tuple[tuple[_LayoutItem, ...], tuple[PdfTransformationPayload, ...]]:
    if not selected_pages:
        return (), ()
    try:
        import pypdfium2 as pdfium  # pyright: ignore[reportMissingTypeStubs]
        from rapidocr import RapidOCR  # pyright: ignore[reportMissingTypeStubs]
    except ImportError as exc:
        raise RuntimeError("Pinned selective OCR runtime is unavailable.") from exc

    identity = _rapidocr_identity()
    ocr_configuration = {
        "engine": "rapidocr_onnxruntime",
        "language": config.ocr_language,
        "render_scale": config.ocr_render_scale,
        "text_score": config.ocr_text_score,
        "selection_policy": PdfExtractionPolicy.policy_version,
    }
    ocr_configuration_digest = _canonical_json_digest(ocr_configuration)
    render_configuration = {
        "format": "png",
        "render_scale": config.ocr_render_scale,
        "rotation_contract": "canonical_page_orientation_v1",
    }
    render_configuration_digest = _canonical_json_digest(render_configuration)
    renderer_version = version("pypdfium2")
    renderer_model_digest = _canonical_json_digest(
        {"renderer": "pdfium", "version": renderer_version}
    )
    pdf = pdfium.PdfDocument(BytesIO(raw_bytes))
    ocr = RapidOCR(params={"Global.text_score": config.ocr_text_score})
    geometry_by_page = {page.page_number: page for page in page_geometry}
    items: list[_LayoutItem] = []
    payloads: list[PdfTransformationPayload] = []
    raw_digest = hashlib.sha256(raw_bytes).hexdigest()
    for page_number in selected_pages:
        geometry = geometry_by_page[page_number]
        page = pdf[page_number - 1]
        bitmap = page.render(scale=config.ocr_render_scale)
        image = bitmap.to_pil()
        png_buffer = BytesIO()
        image.save(png_buffer, format="PNG", optimize=False, compress_level=9)
        png_bytes = png_buffer.getvalue()
        png_digest = hashlib.sha256(png_bytes).hexdigest()
        payloads.append(
            PdfTransformationPayload(
                activity_type=PdfTransformationType.RENDER,
                input_digest=raw_digest,
                output_payload=png_bytes,
                output_media_type="image/png",
                tool_name="pypdfium2",
                tool_version=renderer_version,
                model_name="pdfium_page_renderer",
                model_version=renderer_version,
                model_digest=renderer_model_digest,
                configuration_digest=render_configuration_digest,
                page_scope=(page_number,),
            )
        )
        result = cast(Any, ocr(image))
        if result is None or not result.txts:
            raise PdfOcrNoUsableTextError(page_number, tuple(payloads))
        scores = tuple(float(score) for score in result.scores)
        boxes = tuple(box.tolist() for box in result.boxes)
        if not (len(result.txts) == len(scores) == len(boxes)):
            raise RuntimeError("Selective OCR returned inconsistent text, score, and box counts.")
        sidecar_records: list[dict[str, object]] = []
        for text, score, box in zip(result.txts, scores, boxes, strict=True):
            normalized_text = str(text).strip()
            if not normalized_text:
                raise RuntimeError("Selective OCR returned an empty text record.")
            xs = tuple(float(point[0]) for point in box)
            ys = tuple(float(point[1]) for point in box)
            left = min(xs) * geometry.width / image.width
            right = max(xs) * geometry.width / image.width
            top = min(ys) * geometry.height / image.height
            bottom = max(ys) * geometry.height / image.height
            region = _LayoutRegion(
                page_number,
                geometry.width,
                geometry.height,
                left,
                top,
                right,
                bottom,
                geometry.rotation,
            )
            items.append(
                _LayoutItem(
                    text=normalized_text,
                    node_type="paragraph",
                    regions=(region,),
                    extraction_path=PdfExtractionPath.OCR,
                    confidence=score,
                )
            )
            sidecar_records.append(
                {
                    "box": [[round(float(value), 6) for value in point] for point in box],
                    "confidence": round(score, 6),
                    "text": normalized_text,
                }
            )
        page_confidence = sum(scores) / len(scores)
        sidecar = json.dumps(
            {
                "configuration": ocr_configuration,
                "engine": identity,
                "input_digest": png_digest,
                "page": page_number,
                "records": sidecar_records,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        payloads.append(
            PdfTransformationPayload(
                activity_type=PdfTransformationType.OCR,
                input_digest=png_digest,
                output_payload=sidecar,
                output_media_type="application/vnd.kotekomi.pdf-ocr+json",
                tool_name="rapidocr",
                tool_version=cast(str, identity["engine_version"]),
                model_name=cast(str, identity["model_name"]),
                model_version=cast(str, identity["model_version"]),
                model_digest=cast(str, identity["model_digest"]),
                configuration_digest=ocr_configuration_digest,
                page_scope=(page_number,),
                language_set=(config.ocr_language,),
                confidence=page_confidence,
            )
        )
    return tuple(items), tuple(payloads)


@cache
def _rapidocr_identity() -> dict[str, object]:
    import rapidocr  # pyright: ignore[reportMissingTypeStubs]

    model_root = Path(rapidocr.__file__).parent / "models"
    model_names = (
        "PP-OCRv6_det_small.onnx",
        "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        "PP-OCRv6_rec_small.onnx",
    )
    model_digests = {
        name: hashlib.sha256((model_root / name).read_bytes()).hexdigest() for name in model_names
    }
    engine_version = version("rapidocr")
    return {
        "backend": "onnxruntime",
        "backend_version": version("onnxruntime"),
        "engine_version": engine_version,
        "model_digest": _canonical_json_digest(model_digests),
        "model_name": "+".join(model_names),
        "model_version": f"rapidocr-bundled-{engine_version}",
        "models": model_digests,
    }


def _canonical_json_digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _furniture_key(text: str) -> str:
    return re.sub(r"\d+", "#", " ".join(text.casefold().split()))


def _heading_position(region: _LayoutRegion) -> tuple[float, float, int, float, float, float]:
    return (
        region.page_width,
        region.page_height,
        region.rotation_applied,
        region.left,
        region.top,
        region.bottom,
    )


def _corroborate_native_furniture(
    layout_items: tuple[_LayoutItem, ...],
) -> tuple[_LayoutItem, ...]:
    """Repair a missing embedded furniture label using another page's native label."""

    def key(item: _LayoutItem) -> tuple[str, tuple[float, float, int, float, float, float], float]:
        region = item.regions[0]
        return item.text, _heading_position(region), region.right

    native_pages: dict[
        tuple[str, tuple[float, float, int, float, float, float], float], set[int]
    ] = {}
    for item in layout_items:
        if item.node_type == "furniture" and len(item.regions) == 1:
            native_pages.setdefault(key(item), set()).add(item.regions[0].page_number)

    candidates = {
        index
        for index, item in enumerate(layout_items)
        if item.node_type == "paragraph"
        and item.extraction_path is PdfExtractionPath.EMBEDDED
        and len(item.regions) == 1
        and native_pages.get(key(item), set()) - {item.regions[0].page_number}
    }
    # Do not let multiple possible furniture repairs corroborate each other;
    # each affected page must still contain independent, nonoverlapping body.
    body_regions: dict[int, list[_LayoutRegion]] = {}
    for index, item in enumerate(layout_items):
        if item.node_type != "furniture" and index not in candidates:
            for region in item.regions:
                body_regions.setdefault(region.page_number, []).append(region)

    def corroborated(index: int, item: _LayoutItem) -> bool:
        if index not in candidates:
            return False
        region = item.regions[0]
        return any(
            region.bottom <= body.top or body.bottom <= region.top
            for body in body_regions.get(region.page_number, ())
        )

    return tuple(
        replace(item, node_type="furniture") if corroborated(index, item) else item
        for index, item in enumerate(layout_items)
    )


def _restore_corroborated_headings(
    layout_items: tuple[_LayoutItem, ...],
) -> tuple[_LayoutItem, ...]:
    """Keep an exact native header when a leading heading corroborates its placement."""
    first_body_top: dict[int, float] = {}
    furniture_pages: dict[str, set[int]] = {}
    for item in layout_items:
        if item.node_type == "furniture":
            # This existing recurrence guard protects native furniture from
            # heading promotion. It never classifies body or uses margins.
            furniture_pages.setdefault(_furniture_key(item.text), set()).update(
                region.page_number for region in item.regions
            )
        else:
            for region in item.regions:
                first_body_top[region.page_number] = min(
                    region.top, first_body_top.get(region.page_number, region.top)
                )
    recurring = {key for key, pages in furniture_pages.items() if len(pages) >= 2}
    leading_heading_positions = {
        _heading_position(item.regions[0])
        for item in layout_items
        if item.node_type == "heading"
        and len(item.regions) == 1
        and item.regions[0].top == first_body_top[item.regions[0].page_number]
    }
    # Repeated native furniture must stay furniture when another page
    # uses its position for a heading.
    candidates: dict[int, list[int]] = {}
    for index, item in enumerate(layout_items):
        if (
            item.node_type != "furniture"
            or not item.source_page_header
            or len(item.regions) != 1
            or _furniture_key(item.text) in recurring
            or not _has_semantic_heading_text(item.text)
        ):
            continue
        region = item.regions[0]
        body_top = first_body_top.get(region.page_number)
        if (
            body_top is not None
            and region.bottom <= body_top
            and _heading_position(region) in leading_heading_positions
        ):
            candidates.setdefault(region.page_number, []).append(index)
    recovered = {indices[0] for indices in candidates.values() if len(indices) == 1}
    return tuple(
        replace(item, node_type="heading") if index in recovered else item
        for index, item in enumerate(layout_items)
    )


def _assign_heading_levels(
    layout_items: tuple[_LayoutItem, ...],
) -> tuple[_LayoutItem, ...]:
    headings = tuple(item for item in layout_items if item.node_type == "heading")
    if not headings:
        return layout_items
    declared_levels = {item.heading_level for item in headings if item.heading_level is not None}
    if len(declared_levels) > 1:
        return layout_items
    heights = sorted(
        {round(max(region.bottom - region.top for region in item.regions), 1) for item in headings},
        reverse=True,
    )
    level_by_height = {height: index + 1 for index, height in enumerate(heights)}
    return tuple(
        replace(
            item,
            heading_level=level_by_height[
                round(max(region.bottom - region.top for region in item.regions), 1)
            ],
        )
        if item.node_type == "heading"
        else item
        for item in layout_items
    )


def _order_layout_items(
    layout_items: tuple[_LayoutItem, ...],
    page_geometry: tuple[_PageGeometry, ...],
) -> tuple[_LayoutItem, ...]:
    ordered: list[_LayoutItem] = []
    for page in page_geometry:
        page_items = tuple(
            item for item in layout_items if item.regions[0].page_number == page.page_number
        )
        furniture = tuple(item for item in page_items if item.node_type == "furniture")
        top_furniture = sorted(
            (item for item in furniture if item.regions[0].top < page.height / 2),
            key=_layout_item_visual_key,
        )
        bottom_furniture = sorted(
            (item for item in furniture if item.regions[0].top >= page.height / 2),
            key=_layout_item_visual_key,
        )
        body_items = tuple(item for item in page_items if item.node_type != "furniture")
        headings = sorted(
            (item for item in body_items if item.node_type == "heading"),
            key=_layout_item_visual_key,
        )
        remaining = set(range(len(body_items)))
        body_by_index = dict(enumerate(body_items))
        body_order: list[_LayoutItem] = []
        previous_top = float("-inf")
        for heading in headings:
            heading_top = heading.regions[0].top
            segment_indices = tuple(
                index
                for index in sorted(remaining)
                if body_by_index[index].node_type != "heading"
                and previous_top <= body_by_index[index].regions[0].top < heading_top
            )
            body_order.extend(
                _order_column_segment(
                    tuple(body_by_index[index] for index in segment_indices),
                    page.width,
                )
            )
            remaining.difference_update(segment_indices)
            heading_index = next(
                index for index in sorted(remaining) if body_by_index[index] is heading
            )
            remaining.remove(heading_index)
            body_order.append(heading)
            previous_top = heading_top
        body_order.extend(
            _order_column_segment(
                tuple(body_by_index[index] for index in sorted(remaining)),
                page.width,
            )
        )
        ordered.extend((*top_furniture, *body_order, *bottom_furniture))
    return tuple(ordered)


def _order_column_segment(
    items: tuple[_LayoutItem, ...],
    page_width: float,
) -> tuple[_LayoutItem, ...]:
    if len(items) < 2:
        return items

    def column_start(item: _LayoutItem) -> float:
        return (
            item.regions[0].left if item.reading_column_left is None else item.reading_column_left
        )

    by_left = sorted(items, key=column_start)
    columns: list[list[_LayoutItem]] = []
    threshold = page_width * COLUMN_START_SEPARATION_FRACTION
    for item in by_left:
        if not columns or column_start(item) - column_start(columns[-1][-1]) > threshold:
            columns.append([item])
        else:
            columns[-1].append(item)
    return tuple(item for column in columns for item in sorted(column, key=_layout_item_visual_key))


def _layout_item_visual_key(item: _LayoutItem) -> tuple[float, float, str]:
    region = item.regions[0]
    return region.top, region.left, item.text


def _layout_region_from_provenance(
    provenance: Any,
    geometry_by_page: dict[int, _PageGeometry],
) -> _LayoutRegion:
    page_number = int(provenance.page_no)
    page = geometry_by_page.get(page_number)
    if page is None:
        raise ValueError("Docling text provenance references an unknown PDF page.")
    bounding_box = provenance.bbox
    left = float(bounding_box.l)
    right = float(bounding_box.r)
    coordinate_origin = str(getattr(getattr(bounding_box, "coord_origin", None), "value", ""))
    if coordinate_origin == "BOTTOMLEFT":
        top = page.height - float(bounding_box.t)
        bottom = page.height - float(bounding_box.b)
    elif coordinate_origin == "TOPLEFT":
        top = float(bounding_box.t)
        bottom = float(bounding_box.b)
    else:
        raise ValueError("Docling provenance uses an unknown coordinate origin.")
    if left < 0 or top < 0 or right <= left or bottom <= top:
        raise ValueError("Docling text provenance has invalid PDF bounds.")
    if right > page.width or bottom > page.height:
        raise ValueError("Docling text provenance exceeds its PDF page bounds.")
    return _LayoutRegion(
        page_number,
        page.width,
        page.height,
        left,
        top,
        right,
        bottom,
        page.rotation,
    )


def _preflight_from_layout(
    source_preflight: PdfPreflight,
    layout_items: tuple[_LayoutItem, ...],
) -> PdfPreflight:
    source_pages = {page.page_index for page in source_preflight.pages}
    for item in layout_items:
        for page_number in {region.page_number for region in item.regions}:
            if page_number not in source_pages:
                raise ValueError("Docling returned content outside the source page inventory.")
    return source_preflight


def _conversion_blocking_reasons(conversion: Any) -> tuple[str, ...]:
    categories = {
        str(getattr(getattr(error, "category", None), "value", ""))
        for error in getattr(conversion, "errors", ())
    }
    reasons: list[str] = []
    if "policy" in categories:
        reasons.append("PDF source is blocked by the configured extraction policy.")
    if "source_unavailable" in categories:
        reasons.append("PDF source is inaccessible to the configured parser.")
    return tuple(reasons)


def _conversion_failed(conversion: Any) -> bool:
    status = str(getattr(getattr(conversion, "status", None), "value", ""))
    return status not in {"success", "partial_success"}


def _source_blocked_result(
    error: Exception,
    source_preflight: PdfPreflight,
) -> PdfParseResult | None:
    try:
        from docling.exceptions import DocumentLoadError, OperationNotAllowed, SecurityError
    except ImportError:
        return None
    if isinstance(error, SecurityError):
        reasons = ("PDF source is inaccessible under the configured security policy.",)
    elif isinstance(error, OperationNotAllowed):
        reasons = ("PDF source access is not permitted by the configured policy.",)
    elif isinstance(error, DocumentLoadError):
        reasons = ("PDF source cannot be loaded by the configured parser.",)
    else:
        return None
    return PdfParseResult(
        preflight=replace(
            source_preflight,
            warnings=tuple(
                dict.fromkeys((*source_preflight.warnings, "source_access_blocked", *reasons))
            ),
        ),
        representation_bundle=None,
        blocking_reasons=reasons,
    )


def _blocked_preflight(
    parser_version: str,
    reasons: tuple[str, ...],
    raw_bytes: bytes,
    *,
    encrypted: bool,
) -> PdfPreflight:
    pages = _structural_page_inventory(raw_bytes, reasons)
    if pages is not None:
        return PdfPreflight(
            parser_name="docling",
            parser_version=parser_version,
            encrypted=encrypted,
            page_inventory_disposition=PdfPageInventoryDisposition.COMPLETE,
            page_count=len(pages),
            pages=pages,
            warnings=("source_access_blocked", *reasons),
            pdf_version=_pdf_version(raw_bytes),
            preflight_tool="kotekomi_pdf_syntax_preflight",
            preflight_tool_version="pdf_syntax_page_tree_v1",
        )
    return PdfPreflight(
        parser_name="docling",
        parser_version=parser_version,
        encrypted=encrypted,
        page_inventory_disposition=PdfPageInventoryDisposition.UNAVAILABLE,
        page_count=None,
        pages=(),
        warnings=("source_access_blocked", *reasons),
        pdf_version=_pdf_version(raw_bytes),
        preflight_tool="poppler_pdf_preflight",
        preflight_tool_version=_pdfinfo_version(),
    )


def _structural_page_inventory(
    raw_bytes: bytes,
    reasons: tuple[str, ...],
) -> tuple[PdfPagePreflight, ...] | None:
    """Read an uncompressed PDF page tree without opening encrypted page content."""
    objects = {
        int(match.group(1)): match.group(2)
        for match in re.finditer(rb"(?ms)^\s*(\d+)\s+\d+\s+obj\b(.*?)\bendobj\b", raw_bytes)
    }
    catalog = next(
        (body for body in objects.values() if re.search(rb"/Type\s*/Catalog\b", body)),
        None,
    )
    if catalog is None:
        return None
    root_match = re.search(rb"/Pages\s+(\d+)\s+\d+\s+R\b", catalog)
    if root_match is None:
        return None

    def box(body: bytes, name: bytes) -> tuple[float, float, float, float] | None:
        match = re.search(rb"/" + name + rb"\s*\[([^\]]+)\]", body)
        if match is None:
            return None
        values = tuple(float(value) for value in match.group(1).split())
        if len(values) != 4:
            return None
        return values

    pages: list[PdfPagePreflight] = []
    visiting: set[int] = set()

    def walk(
        object_id: int,
        inherited_media: tuple[float, float, float, float] | None,
        inherited_crop: tuple[float, float, float, float] | None,
        inherited_rotation: int,
    ) -> bool:
        if object_id in visiting or object_id not in objects:
            return False
        visiting.add(object_id)
        body = objects[object_id]
        media = box(body, b"MediaBox") or inherited_media
        crop = box(body, b"CropBox") or inherited_crop or media
        rotation_match = re.search(rb"/Rotate\s+(-?\d+)\b", body)
        rotation = (
            int(rotation_match.group(1)) % 360 if rotation_match is not None else inherited_rotation
        )
        if re.search(rb"/Type\s*/Pages\b", body):
            kids_match = re.search(rb"/Kids\s*\[([^\]]*)\]", body)
            count_match = re.search(rb"/Count\s+(\d+)\b", body)
            if kids_match is None or count_match is None:
                return False
            before = len(pages)
            child_ids = tuple(
                int(match.group(1))
                for match in re.finditer(rb"(\d+)\s+\d+\s+R\b", kids_match.group(1))
            )
            if not child_ids or not all(
                walk(child_id, media, crop, rotation) for child_id in child_ids
            ):
                return False
            return len(pages) - before == int(count_match.group(1))
        if not re.search(rb"/Type\s*/Page\b", body) or media is None or crop is None:
            return False
        width, height, canonical_crop = _canonical_page_bounds(media, crop, rotation)
        pages.append(
            PdfPagePreflight(
                page_index=len(pages) + 1,
                width=width,
                height=height,
                rotation=rotation,
                embedded_text_character_count=0,
                warnings=("page_content_inaccessible", *reasons),
                crop_left=canonical_crop[0],
                crop_top=canonical_crop[1],
                crop_right=canonical_crop[2],
                crop_bottom=canonical_crop[3],
            )
        )
        return True

    if not walk(int(root_match.group(1)), None, None, 0):
        return None
    return tuple(pages)


def _prepare_pdf_source(
    raw_bytes: bytes,
    credential: PdfAccessCredential | None,
    *,
    qpdf_executable: str,
) -> _PreparedPdfSource | None:
    encrypted = _pdf_is_encrypted(raw_bytes)
    if encrypted:
        decrypted = _qpdf_transform(
            raw_bytes,
            credential=credential,
            decrypt=True,
            qpdf_executable=qpdf_executable,
        )
        if decrypted is None:
            return None
        return _PreparedPdfSource(
            working_bytes=decrypted,
            transformation=_repair_transformation_payload(
                raw_bytes,
                decrypted,
                configuration={
                    "operation": "decrypt",
                    "access_mode": (
                        "supplied_credential"
                        if credential is not None
                        else "no_credential_required"
                    ),
                    **(
                        {"credential_id": credential.credential_id}
                        if credential is not None
                        else {}
                    ),
                    "contract_version": "qpdf_pdf_access_v1",
                },
                qpdf_executable=qpdf_executable,
            ),
            encrypted=True,
            warning="source_decrypted_with_versioned_transformation",
        )
    repair_required = _qpdf_repair_required(raw_bytes, qpdf_executable=qpdf_executable)
    if not repair_required:
        return _PreparedPdfSource(raw_bytes, None, False, None)
    repaired = _qpdf_transform(
        raw_bytes,
        credential=None,
        decrypt=False,
        qpdf_executable=qpdf_executable,
    )
    if repaired is None:
        return _PreparedPdfSource(raw_bytes, None, False, None)
    return _PreparedPdfSource(
        working_bytes=repaired,
        transformation=_repair_transformation_payload(
            raw_bytes,
            repaired,
            configuration={
                "operation": "structural_repair",
                "contract_version": "qpdf_pdf_repair_v1",
            },
            qpdf_executable=qpdf_executable,
        ),
        encrypted=False,
        warning="source_repaired_with_versioned_transformation",
    )


def _strict_pdf_source_blocker(raw_bytes: bytes) -> str | None:
    """Detect source-level structures that tolerant renderers may silently ignore."""
    for match in re.finditer(rb"(?ms)^\s*(\d+)\s+0\s+obj\b(.*?)\bendobj\b", raw_bytes):
        object_id, body = match.groups()
        if re.search(rb"/Type\s*/Outlines\b", body) and re.search(
            rb"/Last\s+" + re.escape(object_id) + rb"\s+0\s+R\b",
            body,
        ):
            return "invalid_outline_self_reference"
    if b"/PDFpenMarker" in raw_bytes:
        return "invalid_content_stream_structure"
    return None


def _qpdf_repair_required(raw_bytes: bytes, *, qpdf_executable: str) -> bool:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as source:
        source.write(raw_bytes)
        source.flush()
        try:
            completed = subprocess.run(
                (qpdf_executable, "--check", source.name),
                check=False,
                capture_output=True,
            )
        except OSError as exc:
            raise PdfProcessingError(
                code="pdf_source_tool_failure",
                failure_type=type(exc).__name__,
                safe_message="The pinned PDF source validation tool could not run.",
                retryable=True,
            ) from exc
    if completed.returncode != 3:
        return False
    diagnostic = completed.stderr.lower()
    repair_signals = (
        b"file is damaged",
        b"attempting to reconstruct",
        b"attempting to recover stream length",
        b"expected endstream",
    )
    return any(signal in diagnostic for signal in repair_signals)


def _qpdf_transform(
    raw_bytes: bytes,
    *,
    credential: PdfAccessCredential | None,
    decrypt: bool,
    qpdf_executable: str,
) -> bytes | None:
    with tempfile.TemporaryDirectory(prefix="kotekomi-pdf-") as temporary_directory:
        root = Path(temporary_directory)
        source = root / "source.pdf"
        output = root / "output.pdf"
        source.write_bytes(raw_bytes)
        command = [qpdf_executable, "--warning-exit-0", "--deterministic-id"]
        if credential is not None:
            password_file = root / "credential"
            password_file.write_text(credential.password, encoding="utf-8")
            password_file.chmod(0o600)
            command.append(f"--password-file={password_file}")
        if decrypt:
            command.append("--decrypt")
        command.extend((str(source), str(output)))
        try:
            completed = subprocess.run(command, check=False, capture_output=True)
        except OSError as exc:
            raise PdfProcessingError(
                code="pdf_source_tool_failure",
                failure_type=type(exc).__name__,
                safe_message="The pinned PDF transformation tool could not run.",
                retryable=True,
            ) from exc
        if completed.returncode != 0 or not output.is_file():
            if decrypt and b"invalid password" not in completed.stderr.lower():
                raise PdfProcessingError(
                    code="pdf_source_tool_failure",
                    failure_type="QpdfDecryptionFailure",
                    safe_message="The pinned PDF access tool failed before decrypting the source.",
                    retryable=True,
                )
            return None
        return output.read_bytes()


def _repair_transformation_payload(
    input_bytes: bytes,
    output_bytes: bytes,
    *,
    configuration: dict[str, object],
    qpdf_executable: str,
) -> PdfTransformationPayload:
    configuration_digest = hashlib.sha256(
        json.dumps(configuration, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return PdfTransformationPayload(
        activity_type=PdfTransformationType.REPAIR,
        input_digest=hashlib.sha256(input_bytes).hexdigest(),
        output_payload=output_bytes,
        output_media_type="application/pdf",
        tool_name="qpdf",
        tool_version=_qpdf_version(qpdf_executable),
        model_name="deterministic_pdf_transformation",
        model_version="1",
        model_digest=hashlib.sha256(b"deterministic_pdf_transformation_v1").hexdigest(),
        configuration_digest=configuration_digest,
        page_scope=(),
    )


def preflight_pdf_source(raw_bytes: bytes, parser_version: str) -> PdfPreflight:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as temporary_pdf:
        temporary_pdf.write(raw_bytes)
        temporary_pdf.flush()
        completed = subprocess.run(
            ("pdfinfo", "-f", "1", "-l", "999999", "-box", temporary_pdf.name),
            check=False,
            capture_output=True,
            text=True,
            env={**os.environ, "LC_ALL": "C"},
        )
    if completed.returncode != 0:
        raise PdfSourcePreflightError(
            "PDF source preflight could not establish an authoritative page inventory."
        )
    output = completed.stdout
    page_count_match = re.search(r"^Pages:\s+(\d+)\s*$", output, re.MULTILINE)
    version_match = re.search(r"^PDF version:\s+([^\s]+)\s*$", output, re.MULTILINE)
    encrypted_match = re.search(r"^Encrypted:\s+(yes|no)(?:\s+\((.*)\))?\s*$", output, re.MULTILINE)
    if page_count_match is None or version_match is None or encrypted_match is None:
        raise PdfSourcePreflightError("PDF source preflight returned incomplete document metadata.")
    page_count = int(page_count_match.group(1))
    geometries: list[_PageGeometry] = []
    page_preflights: list[PdfPagePreflight] = []
    for page_index in range(1, page_count + 1):
        media_box = _pdfinfo_page_box(output, page_index, "MediaBox")
        crop_box = _pdfinfo_page_box(output, page_index, "CropBox")
        rotation_match = re.search(
            rf"^Page\s+{page_index}\s+rot:\s+(\d+)\s*$",
            output,
            re.MULTILINE,
        )
        if rotation_match is None:
            raise PdfSourcePreflightError("PDF source preflight omitted page rotation metadata.")
        rotation = int(rotation_match.group(1)) % 360
        width, height, canonical_crop = _canonical_page_bounds(
            media_box,
            crop_box,
            rotation,
        )
        canonical_left, canonical_top, canonical_right, canonical_bottom = canonical_crop
        geometries.append(_PageGeometry(page_index, width, height, rotation))
        page_preflights.append(
            PdfPagePreflight(
                page_index=page_index,
                width=width,
                height=height,
                rotation=rotation,
                embedded_text_character_count=0,
                crop_left=canonical_left,
                crop_top=canonical_top,
                crop_right=canonical_right,
                crop_bottom=canonical_bottom,
            )
        )
    image_coverage = _image_coverage_by_page(raw_bytes, tuple(geometries))
    text_metrics = _embedded_text_metrics_by_page(raw_bytes, page_count)
    font_warnings = _font_mapping_warnings_by_page(raw_bytes, page_count)
    pages = tuple(
        replace(
            page,
            embedded_text_character_count=text_metrics[page.page_index][0],
            image_coverage=image_coverage[page.page_index],
            suspicious_glyph_rate=text_metrics[page.page_index][1],
            glyph_issue_count=text_metrics[page.page_index][2],
            warnings=(
                font_warnings[page.page_index] if text_metrics[page.page_index][0] < 64 else ()
            ),
        )
        for page in page_preflights
    )
    permission_details = encrypted_match.group(2)
    permissions = (
        tuple(part.strip() for part in permission_details.split() if part.strip())
        if permission_details
        else (("all",) if encrypted_match.group(1) == "no" else ())
    )
    return PdfPreflight(
        parser_name="docling",
        parser_version=parser_version,
        encrypted=encrypted_match.group(1) == "yes",
        page_inventory_disposition=PdfPageInventoryDisposition.COMPLETE,
        page_count=page_count,
        pages=pages,
        pdf_version=version_match.group(1),
        permissions=permissions,
        preflight_tool="poppler_pdf_preflight",
        preflight_tool_version=_pdfinfo_version(),
    )


def _pdfinfo_page_box(
    output: str,
    page_index: int,
    box_name: str,
) -> tuple[float, float, float, float]:
    match = re.search(
        rf"^Page\s+{page_index}\s+{box_name}:\s+"
        r"(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+"
        r"(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s*$",
        output,
        re.MULTILINE,
    )
    if match is None:
        raise PdfSourcePreflightError(f"PDF source preflight omitted page {box_name} metadata.")
    return cast(tuple[float, float, float, float], tuple(map(float, match.groups())))


def _canonical_page_bounds(
    media_box: tuple[float, float, float, float],
    crop_box: tuple[float, float, float, float],
    rotation: int,
) -> tuple[float, float, tuple[float, float, float, float]]:
    media_left, media_bottom, media_right, media_top = media_box
    raw_width = media_right - media_left
    raw_height = media_top - media_bottom
    left = crop_box[0] - media_left
    bottom = crop_box[1] - media_bottom
    right = crop_box[2] - media_left
    top = crop_box[3] - media_bottom
    if rotation == 0:
        return raw_width, raw_height, (left, raw_height - top, right, raw_height - bottom)
    if rotation == 90:
        return raw_height, raw_width, (bottom, left, top, right)
    if rotation == 180:
        return raw_width, raw_height, (raw_width - right, bottom, raw_width - left, top)
    if rotation == 270:
        return (
            raw_height,
            raw_width,
            (raw_height - top, raw_width - right, raw_height - bottom, raw_width - left),
        )
    raise PdfSourcePreflightError("PDF source preflight returned a non-cardinal rotation.")


def _embedded_text_metrics_by_page(
    raw_bytes: bytes,
    page_count: int,
) -> dict[int, tuple[int, float, int]]:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as temporary_pdf:
        temporary_pdf.write(raw_bytes)
        temporary_pdf.flush()
        completed = subprocess.run(
            ("pdftotext", "-enc", "UTF-8", temporary_pdf.name, "-"),
            check=False,
            capture_output=True,
            text=True,
            env={**os.environ, "LC_ALL": "C"},
        )
    if completed.returncode != 0:
        raise PdfSourcePreflightError("PDF source preflight could not measure embedded text.")
    page_texts = completed.stdout.split("\f")
    if len(page_texts) < page_count:
        raise PdfSourcePreflightError("PDF source preflight returned incomplete page text metrics.")
    metrics: dict[int, tuple[int, float, int]] = {}
    for page_index, page_text in enumerate(page_texts[:page_count], start=1):
        text = page_text.strip()
        issue_count = sum(
            character == "\ufffd"
            or (unicodedata.category(character) in {"Cc", "Co"} and not character.isspace())
            for character in text
        )
        metrics[page_index] = (
            len(text),
            issue_count / len(text) if text else 0.0,
            issue_count,
        )
    return metrics


# The twelve Latin members of the PDF standard 14. Symbol and ZapfDingbats
# have their own encodings and do not provide this evidence.
_STANDARD_LATIN_FONTS = frozenset(
    {
        "Courier",
        "Courier-Bold",
        "Courier-Oblique",
        "Courier-BoldOblique",
        "Helvetica",
        "Helvetica-Bold",
        "Helvetica-Oblique",
        "Helvetica-BoldOblique",
        "Times-Roman",
        "Times-Bold",
        "Times-Italic",
        "Times-BoldItalic",
    }
)


def _font_mapping_warnings(rows: tuple[list[str], ...]) -> tuple[str, ...]:
    # pdffonts prints name, type (possibly multiple words), encoding,
    # embedded, subset, Unicode map and the two object ID fields.
    if not any(len(row) >= 3 and row[-3] == "no" for row in rows):
        return ()
    if all(
        len(row) == 9
        and row[0] in _STANDARD_LATIN_FONTS
        and row[1:7] == ["Type", "1", "WinAnsi", "no", "no", "no"]
        and row[7].isdigit()
        and row[8].isdigit()
        for row in rows
    ):
        return (STANDARD_LATIN_WITHOUT_MAP,)
    return (MISSING_FONT_MAP,)


def _font_mapping_warnings_by_page(
    raw_bytes: bytes,
    page_count: int,
) -> dict[int, tuple[str, ...]]:
    warnings: dict[int, tuple[str, ...]] = {}
    with tempfile.NamedTemporaryFile(suffix=".pdf") as temporary_pdf:
        temporary_pdf.write(raw_bytes)
        temporary_pdf.flush()
        for page_index in range(1, page_count + 1):
            completed = subprocess.run(
                ("pdffonts", "-f", str(page_index), "-l", str(page_index), temporary_pdf.name),
                check=False,
                capture_output=True,
                text=True,
                env={**os.environ, "LC_ALL": "C"},
            )
            if completed.returncode != 0:
                raise PdfSourcePreflightError(
                    "PDF source preflight could not inspect font Unicode mappings."
                )
            font_rows = tuple(
                line.split() for line in completed.stdout.splitlines()[2:] if line.strip()
            )
            warnings[page_index] = _font_mapping_warnings(font_rows)
    return warnings


def _pdf_version(raw_bytes: bytes) -> str:
    match = re.search(rb"%PDF-([0-9]+\.[0-9]+)", raw_bytes[:1024])
    return match.group(1).decode("ascii") if match is not None else "unknown"


def _pdf_is_encrypted(raw_bytes: bytes) -> bool:
    return re.search(rb"/Encrypt(?:\s|/|<<)", raw_bytes) is not None


def _configured_qpdf_executable(configured_executable: str | None) -> str:
    if configured_executable is not None:
        return configured_executable
    return os.environ.get("KOTEKOMI_QPDF_EXECUTABLE", "qpdf")


@cache
def _qpdf_version(qpdf_executable: str) -> str:
    completed = subprocess.run(
        (qpdf_executable, "--version"),
        check=True,
        capture_output=True,
        text=True,
    )
    match = re.search(r"qpdf version ([^\s]+)", completed.stdout)
    if match is None:
        raise RuntimeError("qpdf version is unavailable for processing identity.")
    return match.group(1)


@cache
def _pdfimages_version() -> str:
    completed = subprocess.run(
        ("pdfimages", "-v"),
        check=True,
        capture_output=True,
        text=True,
    )
    output = f"{completed.stdout}\n{completed.stderr}"
    first_line = next(
        (line.strip() for line in output.splitlines() if line.strip()),
        "",
    )
    if not first_line.startswith("pdfimages version "):
        raise RuntimeError("pdfimages version is unavailable for processing identity.")
    return first_line.removeprefix("pdfimages version ")


@cache
def _pdffonts_version() -> str:
    completed = subprocess.run(
        ("pdffonts", "-v"),
        check=True,
        capture_output=True,
        text=True,
    )
    output = f"{completed.stdout}\n{completed.stderr}"
    first_line = next((line.strip() for line in output.splitlines() if line.strip()), "")
    if not first_line.startswith("pdffonts version "):
        raise RuntimeError("pdffonts version is unavailable for processing identity.")
    return first_line.removeprefix("pdffonts version ")


@cache
def _pdfinfo_version() -> str:
    completed = subprocess.run(
        ("pdfinfo", "-v"),
        check=True,
        capture_output=True,
        text=True,
    )
    output = f"{completed.stdout}\n{completed.stderr}"
    first_line = next((line.strip() for line in output.splitlines() if line.strip()), "")
    if not first_line.startswith("pdfinfo version "):
        raise RuntimeError("pdfinfo version is unavailable for processing identity.")
    return first_line.removeprefix("pdfinfo version ")


@cache
def _pdftotext_version() -> str:
    completed = subprocess.run(
        ("pdftotext", "-v"),
        check=True,
        capture_output=True,
        text=True,
    )
    output = f"{completed.stdout}\n{completed.stderr}"
    first_line = next((line.strip() for line in output.splitlines() if line.strip()), "")
    if not first_line.startswith("pdftotext version "):
        raise RuntimeError("pdftotext version is unavailable for processing identity.")
    return first_line.removeprefix("pdftotext version ")


def _image_coverage_by_page(
    raw_bytes: bytes,
    page_geometry: tuple[_PageGeometry, ...],
) -> dict[int, float]:
    coverage = {page.page_number: 0.0 for page in page_geometry}
    page_area = {page.page_number: page.width * page.height for page in page_geometry}
    with tempfile.NamedTemporaryFile(suffix=".pdf") as temporary_pdf:
        temporary_pdf.write(raw_bytes)
        temporary_pdf.flush()
        completed = subprocess.run(
            ("pdfimages", "-list", temporary_pdf.name),
            check=False,
            capture_output=True,
            text=True,
            env={**os.environ, "LC_ALL": "C"},
        )
    if completed.returncode != 0:
        raise PdfSourcePreflightError("PDF source preflight could not measure page image coverage.")
    for line in completed.stdout.splitlines():
        fields = line.split()
        if len(fields) < 14 or not fields[0].isdigit() or fields[2] != "image":
            continue
        page_number = int(fields[0])
        if page_number not in coverage:
            continue
        width_pixels = int(fields[3])
        height_pixels = int(fields[4])
        x_dpi = float(fields[12])
        y_dpi = float(fields[13])
        if x_dpi <= 0 or y_dpi <= 0:
            raise RuntimeError("pdfimages returned an invalid image resolution.")
        image_area = (width_pixels * 72 / x_dpi) * (height_pixels * 72 / y_dpi)
        coverage[page_number] = min(
            1.0,
            coverage[page_number] + image_area / page_area[page_number],
        )
    return coverage


def build_docling_representation_bundle(
    *,
    parse_input: PdfParseInput,
    page_geometry: tuple[_PageGeometry, ...],
    layout_items: tuple[_LayoutItem, ...],
    parser_version: str,
    config: DoclingPdfParserConfig,
    table_fragments: tuple[_TableFragmentSpec, ...] = (),
    reference_table_groups: tuple[_ReferenceTableGroup, ...] = (),
    tagged_scope_pages: tuple[
        tuple[int, tuple[TaggedRow, ...], tuple[PdfMarkedContentTag, ...]], ...
    ] = (),
    native_named_links: NativeNamedLinkCapture | None = None,
    tagged_uri_pages: dict[int, TaggedParagraphGlyphPage] | None = None,
) -> DocumentRepresentationBundle:
    input_digest = hashlib.sha256(parse_input.raw_bytes).hexdigest()
    configuration = _parser_configuration(config, parse_input.policy_id)
    config_digest = (
        parse_input.expected_processor_config_digest
        or hashlib.sha256(
            json.dumps(configuration, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    representation_id = deterministic_representation_id(parse_input.processing_task_fingerprint_id)
    representation_key = representation_id.removeprefix("rep_")
    logical_view_id = f"tvw_{representation_key}_logical"
    display_view_id = f"tvw_{representation_key}_display"
    root_node_id = f"nod_{representation_key}_document"
    quality_id = f"pqr_{representation_key}_quality_v1"
    logical_text, display_text, nodes, source_regions, semantic_node_ids = (
        _canonical_layout_records(
            representation_id=representation_id,
            representation_key=representation_key,
            logical_view_id=logical_view_id,
            display_view_id=display_view_id,
            layout_items=layout_items,
        )
    )
    logical_view = TextView(
        id=logical_view_id,
        representation_id=representation_id,
        kind=TextViewKind.LOGICAL,
        content_digest=hashlib.sha256(logical_text.encode("utf-8")).hexdigest(),
        text=logical_text,
        normalization_policy="docling_analysis_text_v2",
    )
    display_view = TextView(
        id=display_view_id,
        representation_id=representation_id,
        kind=TextViewKind.DISPLAY,
        content_digest=hashlib.sha256(display_text.encode("utf-8")).hexdigest(),
        text=display_text,
        normalization_policy="docling_display_text_v2",
    )
    root = DocumentNode(
        id=root_node_id,
        representation_id=representation_id,
        node_type="document",
        order_index=0,
        structural_path=("document",),
        text_view_id=logical_view_id,
        start_char=0,
        end_char=len(logical_text),
        extraction_path=(
            PdfExtractionPath.MIXED
            if len({item.extraction_path for item in layout_items}) > 1
            else layout_items[0].extraction_path
        ),
    )
    nodes = (root, *nodes)
    (
        tables,
        canonical_fragments,
        table_rows,
        table_cells,
        table_annotations,
        references,
        table_source_regions,
    ) = _canonical_table_records(
        representation_id=representation_id,
        representation_key=representation_key,
        table_fragments=table_fragments,
        semantic_node_ids=semantic_node_ids,
        nodes=nodes,
        text_views=(logical_view, display_view),
    )
    reference_regions, unavailable_grids = _reference_table_records(
        reference_table_groups, layout_items, nodes[1:], representation_id, representation_key
    )
    source_regions = (*source_regions, *table_source_regions, *reference_regions)
    native_link_metrics = None
    if native_named_links is not None:
        if native_named_links.source_sha256 != input_digest:
            raise ValueError("Native PDF link evidence belongs to a different source.")
        native_references, native_link_metrics = resolve_pdf_named_references(
            native_named_links,
            representation_id=representation_id,
            representation_key=representation_key,
            nodes=nodes,
            text_views=(logical_view, display_view),
            source_regions=source_regions,
            existing_reference_count=len(references),
        )
        references = (*references, *native_references)

    contains_edges = tuple(
        DocumentEdge(
            id=f"deg_{representation_key}_contains_{node.order_index:04d}",
            representation_id=representation_id,
            from_node_id=cast(str, node.parent_node_id),
            to_node_id=node.id,
            edge_type="contains",
            provenance_kind=DocumentEdgeProvenanceKind.PARSER,
            provenance_id="docling_layout_v2",
        )
        for node in nodes[1:]
    )
    logical_nodes = tuple(node for node in nodes[1:] if node.node_type != "furniture")
    reading_order_edges = tuple(
        DocumentEdge(
            id=f"deg_{representation_key}_reading_{index:04d}",
            representation_id=representation_id,
            from_node_id=earlier.id,
            to_node_id=later.id,
            edge_type="reading_order",
            provenance_kind=DocumentEdgeProvenanceKind.DETERMINISTIC,
            provenance_id="canonical_xy_cut_reading_order_v1",
        )
        for index, (earlier, later) in enumerate(
            zip(logical_nodes, logical_nodes[1:], strict=False),
            start=1,
        )
    )
    edges = (*contains_edges, *reading_order_edges)
    if any(item.authored_blockquote is not None for item in layout_items):
        from kotekomi_adapters.docling_pdf_tagged_scope import tagged_blockquote_edges

        edges = (*edges, *tagged_blockquote_edges(layout_items, nodes[1:]))
    if tagged_scope_pages:
        from kotekomi_adapters.docling_pdf_tagged_scope import tagged_header_edges

        edges = (
            *edges,
            *tagged_header_edges(tagged_scope_pages, layout_items, nodes[1:], representation_id),
        )
    if tagged_uri_pages and native_named_links is not None:
        from kotekomi_adapters.docling_pdf_tagged_scope import tagged_literal_uri_display_edges

        edges = (
            *edges,
            *tagged_literal_uri_display_edges(
                tagged_uri_pages,
                layout_items,
                nodes[1:],
                logical_text,
                native_named_links,
            ),
        )
    quality_report = _quality_report(
        quality_id=quality_id,
        representation_id=representation_id,
        page_geometry=page_geometry,
        nodes=nodes,
        source_regions=source_regions,
        logical_text=logical_text,
        display_text=display_text,
        tables=tables,
        table_cells=table_cells,
        table_fragments=canonical_fragments,
        unavailable_table_grids=unavailable_grids,
    )
    if native_link_metrics is not None and (
        native_named_links is not None
        and (native_named_links.links or native_named_links.held or native_named_links.unavailable)
    ):
        quality_report = quality_report.model_copy(
            update={
                "metric_values": {
                    **quality_report.metric_values,
                    "pdf_native_named_links": native_link_metrics,
                }
            }
        )
    template = DocumentRepresentation(
        id=representation_id,
        document_id=parse_input.document.id,
        parser_name="docling",
        parser_version=parser_version,
        parser_config_digest=config_digest,
        processing_task_fingerprint_id=parse_input.processing_task_fingerprint_id,
        input_blob_digest=input_digest,
        canonical_output_digest="0" * 64,
        created_at=parse_input.parsed_at,
    )
    representation = template.model_copy(
        update={
            "canonical_output_digest": canonical_representation_digest(
                template,
                text_views=(logical_view, display_view),
                nodes=nodes,
                edges=edges,
                source_regions=source_regions,
                quality_report=quality_report,
                tables=tables,
                table_fragments=canonical_fragments,
                table_rows=table_rows,
                table_cells=table_cells,
                table_annotations=table_annotations,
                references=references,
            )
        }
    )
    return DocumentRepresentationBundle(
        representation=representation,
        text_views=(logical_view, display_view),
        nodes=nodes,
        edges=edges,
        source_regions=source_regions,
        tables=tables,
        table_fragments=canonical_fragments,
        table_rows=table_rows,
        table_cells=table_cells,
        table_annotations=table_annotations,
        references=references,
        quality_report=quality_report,
    )


def _canonical_layout_records(
    *,
    representation_id: str,
    representation_key: str,
    logical_view_id: str,
    display_view_id: str,
    layout_items: tuple[_LayoutItem, ...],
) -> tuple[
    str,
    str,
    tuple[DocumentNode, ...],
    tuple[SourceRegion, ...],
    dict[str, str],
]:
    display_text, display_ranges = _render_layout_text(layout_items)
    logical_items = tuple(item for item in layout_items if item.node_type != "furniture")
    logical_text, compact_logical_ranges = _render_layout_text(logical_items)
    logical_ranges: dict[int, tuple[int, int]] = {}
    logical_index = 0
    for item_index, item in enumerate(layout_items):
        if item.node_type != "furniture":
            logical_ranges[item_index] = compact_logical_ranges[logical_index]
            logical_index += 1
    nodes: list[DocumentNode] = []
    source_regions: list[SourceRegion] = []
    semantic_node_ids: dict[str, str] = {}
    root_node_id = f"nod_{representation_key}_document"
    parent_paths: dict[str, tuple[str, ...]] = {root_node_id: ("document",)}
    source_heading_nodes: dict[str, DocumentNode] = {}
    section_stack: list[tuple[int, str, str]] = []
    list_stack: list[tuple[float, str]] = []
    current_page: int | None = None
    for item_index, item in enumerate(layout_items):
        order_index = item_index + 1
        node_id = f"nod_{representation_key}_{order_index:04d}"
        page_number = item.regions[0].page_number
        if page_number != current_page:
            list_stack.clear()
            current_page = page_number
        rendered_text = _rendered_layout_item_text(item)
        if item.node_type == "furniture":
            parent_id = root_node_id
            section_path: tuple[str, ...] = ()
            text_view_id = display_view_id
            start_char, end_char = display_ranges[item_index]
        elif item.node_type == "heading":
            level = item.heading_level or 1
            while section_stack and section_stack[-1][0] >= level:
                section_stack.pop()
            parent_id = section_stack[-1][1] if section_stack else root_node_id
            section_path = (*tuple(entry[2] for entry in section_stack), item.text)
            text_view_id = logical_view_id
            start_char, end_char = logical_ranges[item_index]
            list_stack.clear()
        elif item.node_type == "list_item":
            item_left = min(region.left for region in item.regions)
            while list_stack and item_left <= list_stack[-1][0] + LIST_INDENT_TOLERANCE_POINTS:
                list_stack.pop()
            parent_id = (
                list_stack[-1][1]
                if list_stack
                else (section_stack[-1][1] if section_stack else root_node_id)
            )
            section_path = tuple(entry[2] for entry in section_stack)
            text_view_id = logical_view_id
            start_char, end_char = logical_ranges[item_index]
        else:
            source_parent = (
                source_heading_nodes.get(item.source_heading_parent_key)
                if item.source_heading_parent_key is not None
                else None
            )
            if item.source_heading_parent_key is not None and source_parent is None:
                raise ValueError("Docling heading parent is unavailable in canonical layout order.")
            parent_id = (
                source_parent.id
                if source_parent is not None
                else (section_stack[-1][1] if section_stack else root_node_id)
            )
            section_path = (
                source_parent.section_path
                if source_parent is not None
                else tuple(entry[2] for entry in section_stack)
            )
            text_view_id = logical_view_id
            start_char, end_char = logical_ranges[item_index]
            list_stack.clear()
        region_ids: list[str] = []
        for region_index, region in enumerate(item.regions, start=1):
            region_id = f"srg_{representation_key}_{order_index:04d}_{region_index:02d}"
            region_ids.append(region_id)
            source_regions.append(_canonical_source_region(region_id, representation_id, region))
        structural_path = (
            *parent_paths[parent_id],
            f"{item.node_type}:{order_index:04d}",
        )
        node = DocumentNode(
            id=node_id,
            representation_id=representation_id,
            parent_node_id=parent_id,
            node_type=item.node_type,
            order_index=order_index,
            structural_path=structural_path,
            section_path=section_path,
            text_view_id=text_view_id,
            start_char=start_char,
            end_char=end_char,
            source_region_ids=tuple(region_ids),
            source_page_numbers=tuple(sorted({region.page_number for region in item.regions})),
            source_text_digest=hashlib.sha256(rendered_text.encode("utf-8")).hexdigest(),
            parser_confidence=item.confidence,
            extraction_path=item.extraction_path,
        )
        nodes.append(node)
        if item.semantic_key is not None:
            if item.semantic_key in semantic_node_ids:
                raise ValueError("PDF layout semantic keys must be unique.")
            semantic_node_ids[item.semantic_key] = node.id
        parent_paths[node.id] = structural_path
        if item.node_type == "heading" and item.source_item_key is not None:
            source_heading_nodes[item.source_item_key] = node
        if item.node_type == "heading":
            section_stack.append((item.heading_level or 1, node.id, item.text))
        elif item.node_type == "list_item":
            list_stack.append((min(region.left for region in item.regions), node.id))
    return logical_text, display_text, tuple(nodes), tuple(source_regions), semantic_node_ids


def _canonical_source_region(
    region_id: str, representation_id: str, region: _LayoutRegion
) -> SourceRegion:
    return SourceRegion(
        id=region_id,
        representation_id=representation_id,
        coordinate_system=SourceCoordinateSystem.PDF_POINTS_TOP_LEFT_V1,
        page_number=region.page_number,
        page_width=region.page_width,
        page_height=region.page_height,
        left=region.left,
        top=region.top,
        right=region.right,
        bottom=region.bottom,
        rotation_applied=region.rotation_applied,
    )


def _reference_table_records(
    groups: tuple[_ReferenceTableGroup, ...],
    items: tuple[_LayoutItem, ...],
    nodes: tuple[DocumentNode, ...],
    representation_id: str,
    representation_key: str,
) -> tuple[tuple[SourceRegion, ...], list[JsonValue]]:
    if not groups:
        return (), []
    wanted = {key for group in groups for key in group.member_keys}
    members: dict[str, DocumentNode] = {}
    for item, node in zip(items, nodes, strict=True):
        key = item.source_item_key
        if key is not None and key in wanted and node.node_type != "furniture":
            if key in members:
                raise ValueError("Docling reference-backed table member is repeated in layout.")
            members[key] = node

    regions: list[SourceRegion] = []
    unavailable_grids: list[JsonValue] = []
    for index, group in enumerate(groups, start=1):
        pages = {region.page_number for region in group.regions}
        group_nodes = [members[key] for key in group.member_keys if key in members]
        if len(group_nodes) != len(group.member_keys) or any(
            not pages.issuperset(node.source_page_numbers) for node in group_nodes
        ):
            raise ValueError("Docling reference-backed table member lacks matching source layout.")
        region_ids = [
            f"srg_{representation_key}_table_group_{index:02d}_{ordinal:02d}"
            for ordinal in range(1, len(group.regions) + 1)
        ]
        regions.extend(
            _canonical_source_region(region_id, representation_id, region)
            for region_id, region in zip(region_ids, group.regions, strict=True)
        )
        group_record: dict[str, JsonValue] = {
            "source_region_ids": list(region_ids),
            "member_node_ids": [
                node.id for node in sorted(group_nodes, key=lambda n: n.order_index)
            ],
        }
        unavailable_grids.append(group_record)
    return tuple(regions), unavailable_grids


def _canonical_table_records(
    *,
    representation_id: str,
    representation_key: str,
    table_fragments: tuple[_TableFragmentSpec, ...],
    semantic_node_ids: dict[str, str],
    nodes: tuple[DocumentNode, ...],
    text_views: tuple[TextView, ...],
) -> tuple[
    tuple[DocumentTable, ...],
    tuple[DocumentTableFragment, ...],
    tuple[DocumentTableRow, ...],
    tuple[DocumentTableCell, ...],
    tuple[DocumentTableAnnotation, ...],
    tuple[DocumentReference, ...],
    tuple[SourceRegion, ...],
]:
    nodes_by_id = {node.id: node for node in nodes}
    views_by_id = {view.id: view for view in text_views}
    fragments_by_table: dict[int, list[_TableFragmentSpec]] = {}
    for fragment in table_fragments:
        fragments_by_table.setdefault(fragment.table_index, []).append(fragment)
    semantic_cell_ids: dict[str, str] = {}
    for fragment in table_fragments:
        for cell in fragment.cells:
            if cell.semantic_key is None:
                continue
            semantic_cell_ids[cell.semantic_key] = (
                f"tcl_{representation_key}_{fragment.table_index:02d}_"
                f"{fragment.fragment_index:02d}_{cell.row_index:04d}_{cell.column_index:04d}"
            )

    canonical_tables: list[DocumentTable] = []
    canonical_fragments: list[DocumentTableFragment] = []
    canonical_rows: list[DocumentTableRow] = []
    canonical_cells: list[DocumentTableCell] = []
    canonical_annotations: list[DocumentTableAnnotation] = []
    table_regions: list[SourceRegion] = []
    for table_index, fragment_specs in sorted(fragments_by_table.items()):
        ordered_fragments = tuple(sorted(fragment_specs, key=lambda item: item.fragment_index))
        table_id = f"tbl_{representation_key}_{table_index:02d}"
        table_fragment_ids: list[str] = []
        table_row_ids: list[str] = []
        table_cell_ids: list[str] = []
        row_offset = 0
        prior_fragment_id: str | None = None
        for fragment in ordered_fragments:
            fragment_id = (
                f"tfr_{representation_key}_{table_index:02d}_{fragment.fragment_index:02d}"
            )
            table_fragment_ids.append(fragment_id)
            fragment_region_ids: list[str] = []
            for region_index, region in enumerate(fragment.regions, start=1):
                region_id = (
                    f"srg_{representation_key}_table_{table_index:02d}_"
                    f"{fragment.fragment_index:02d}_{region_index:02d}"
                )
                fragment_region_ids.append(region_id)
                table_regions.append(_canonical_source_region(region_id, representation_id, region))
            cells_by_row: dict[int, list[_TableCellSpec]] = {}
            for cell in fragment.cells:
                cells_by_row.setdefault(cell.row_index, []).append(cell)
            fragment_cell_ids: dict[tuple[int, int], str] = {}
            for local_row_index, row_cells in sorted(cells_by_row.items()):
                global_row_index = row_offset + local_row_index
                row_id = (
                    f"trw_{representation_key}_{table_index:02d}_"
                    f"{fragment.fragment_index:02d}_{local_row_index:04d}"
                )
                row_cell_ids: list[str] = []
                for cell in sorted(row_cells, key=lambda item: item.column_index):
                    cell_id = (
                        semantic_cell_ids[cell.semantic_key]
                        if cell.semantic_key is not None
                        else (
                            f"tcl_{representation_key}_{table_index:02d}_"
                            f"{fragment.fragment_index:02d}_{cell.row_index:04d}_"
                            f"{cell.column_index:04d}_empty"
                        )
                    )
                    row_cell_ids.append(cell_id)
                    table_cell_ids.append(cell_id)
                    fragment_cell_ids[(cell.row_index, cell.column_index)] = cell_id
                    node_id = (
                        semantic_node_ids[cell.semantic_key]
                        if cell.semantic_key is not None
                        else None
                    )
                    source_region_ids = (
                        nodes_by_id[node_id].source_region_ids if node_id is not None else ()
                    )
                    canonical_cells.append(
                        DocumentTableCell(
                            id=cell_id,
                            representation_id=representation_id,
                            table_id=table_id,
                            fragment_id=fragment_id,
                            row_id=row_id,
                            node_id=node_id,
                            row_index=global_row_index,
                            column_index=cell.column_index,
                            row_span=cell.row_span,
                            column_span=cell.column_span,
                            is_row_header=cell.is_row_header,
                            is_column_header=cell.is_column_header,
                            row_header_cell_ids=tuple(
                                semantic_cell_ids[key] for key in cell.row_header_keys
                            ),
                            column_header_cell_ids=tuple(
                                semantic_cell_ids[key] for key in cell.column_header_keys
                            ),
                            source_region_ids=source_region_ids,
                        )
                    )
                table_row_ids.append(row_id)
                canonical_rows.append(
                    DocumentTableRow(
                        id=row_id,
                        representation_id=representation_id,
                        table_id=table_id,
                        fragment_id=fragment_id,
                        row_index=global_row_index,
                        fragment_row_index=local_row_index,
                        cell_ids=tuple(row_cell_ids),
                    )
                )
            repeated_headers = tuple(
                fragment_cell_ids[(cell.row_index, cell.column_index)]
                for cell in fragment.cells
                if fragment.fragment_index > 0 and (cell.is_row_header or cell.is_column_header)
            )
            canonical_fragments.append(
                DocumentTableFragment(
                    id=fragment_id,
                    representation_id=representation_id,
                    table_id=table_id,
                    fragment_index=fragment.fragment_index,
                    page_numbers=fragment.page_numbers,
                    source_region_ids=tuple(fragment_region_ids),
                    continued_from_fragment_id=prior_fragment_id,
                    repeated_header_cell_ids=repeated_headers,
                )
            )
            prior_fragment_id = fragment_id
            row_offset += fragment.row_count

        canonical_tables.append(
            DocumentTable(
                id=table_id,
                representation_id=representation_id,
                fragment_ids=tuple(table_fragment_ids),
                row_ids=tuple(table_row_ids),
                cell_ids=tuple(table_cell_ids),
                annotation_ids=(),
            )
        )
    table_pages = {
        table.id: {
            page
            for fragment in canonical_fragments
            if fragment.table_id == table.id
            for page in fragment.page_numbers
        }
        for table in canonical_tables
    }
    table_node_orders = {
        table.id: tuple(
            nodes_by_id[cell.node_id].order_index
            for cell in canonical_cells
            if cell.table_id == table.id and cell.node_id is not None
        )
        for table in canonical_tables
    }
    annotation_ids_by_table: dict[str, list[str]] = {table.id: [] for table in canonical_tables}
    table_node_ids = {cell.node_id for cell in canonical_cells if cell.node_id is not None}
    for node in nodes:
        annotation_kind = _table_annotation_kind(node, views_by_id)
        if annotation_kind is None or node.id in table_node_ids:
            continue
        eligible_tables = tuple(
            table
            for table in canonical_tables
            if set(node.source_page_numbers) & table_pages[table.id] and table_node_orders[table.id]
        )
        if not eligible_tables:
            continue
        table = min(
            eligible_tables,
            key=lambda candidate: (
                min(abs(node.order_index - order) for order in table_node_orders[candidate.id]),
                candidate.id,
            ),
        )
        table_index = canonical_tables.index(table) + 1
        annotation_id = (
            f"tan_{representation_key}_{table_index:02d}_{annotation_kind.value}_"
            f"{len(annotation_ids_by_table[table.id]) + 1:02d}"
        )
        annotation_ids_by_table[table.id].append(annotation_id)
        matching_fragments = tuple(
            fragment
            for fragment in canonical_fragments
            if fragment.table_id == table.id
            and set(fragment.page_numbers) & set(node.source_page_numbers)
        )
        canonical_annotations.append(
            DocumentTableAnnotation(
                id=annotation_id,
                representation_id=representation_id,
                table_id=table.id,
                fragment_id=(matching_fragments[0].id if len(matching_fragments) == 1 else None),
                kind=annotation_kind,
                node_id=node.id,
                source_region_ids=node.source_region_ids,
            )
        )
    canonical_tables = [
        table.model_copy(update={"annotation_ids": tuple(annotation_ids_by_table[table.id])})
        for table in canonical_tables
    ]
    references = _canonical_document_references(
        representation_id=representation_id,
        representation_key=representation_key,
        nodes=nodes,
        text_views=views_by_id,
    )
    return (
        tuple(canonical_tables),
        tuple(canonical_fragments),
        tuple(canonical_rows),
        tuple(canonical_cells),
        tuple(canonical_annotations),
        references,
        tuple(table_regions),
    )


def _is_table_unit_line(text: str) -> bool:
    return re.match(r"^Units?:", text.strip(), re.IGNORECASE) is not None


def _region_contains(outer: _LayoutRegion, inner: _LayoutRegion) -> bool:
    t = PAGE_GEOMETRY_TOLERANCE_POINTS
    return (
        outer.page_number == inner.page_number
        and outer.left - t <= inner.left
        and outer.top - t <= inner.top
        and outer.right + t >= inner.right
        and outer.bottom + t >= inner.bottom
    )


type _TaggedBlockPatterns = dict[int, list[tuple[str, re.Pattern[str], _LayoutRegion]]]


def _tagged_block_patterns(
    items: tuple[_LayoutItem, ...],
    blocks_by_page: dict[int, tuple[TaggedBlockEvidence, ...]],
) -> _TaggedBlockPatterns:
    regions_by_page = {
        item.regions[0].page_number: item.regions[0] for item in items if len(item.regions) == 1
    }
    source_blocks: _TaggedBlockPatterns = defaultdict(list)
    for number, blocks in blocks_by_page.items():
        template = regions_by_page.get(number)
        if template is None:
            continue
        for block_id, marks in blocks:
            ordered = sorted(marks, key=lambda mark: mark.index)
            glyphs = [mark for mark in ordered if mark.text.strip()]
            boxes = [
                mark.rect.to_bounding_box().to_top_left_origin(template.page_height)
                for mark in glyphs
                if mark.rect is not None
            ]
            if not boxes or len(boxes) != len(glyphs):
                continue
            pattern = _source_line_pattern("".join(mark.text for mark in ordered))
            box = replace(
                template,
                left=min(b.l for b in boxes),
                right=max(b.r for b in boxes),
                top=min(b.t for b in boxes),
                bottom=max(b.b for b in boxes),
            )
            source_blocks[number].append((block_id, pattern, box))
    return source_blocks


def _whole_tagged_block_ids(item: _LayoutItem, patterns: _TaggedBlockPatterns) -> tuple[str, ...]:
    return tuple(
        block_id
        for block_id, pattern, region in patterns.get(item.regions[0].page_number, ())
        if pattern.fullmatch(item.text.strip()) is not None
        and any(_region_contains(outer, region) for outer in item.regions)
    )


def _restore_tagged_release_preamble(
    items: tuple[_LayoutItem, ...],
    source_cells: _TaggedBlockPatterns,
    source_paragraphs: _TaggedBlockPatterns,
    protected_item_keys: frozenset[str],
) -> tuple[_LayoutItem, ...]:
    """Separate conventional release metadata from prose using authored source bounds."""
    if 1 not in source_cells or 1 not in source_paragraphs:
        return items
    page_items = tuple(
        item
        for item in items
        if item.node_type in {"heading", "paragraph"}
        and len(item.regions) == 1
        and item.regions[0].page_number == 1
        and item.source_item_key not in protected_item_keys
        and item.source_heading_parent_key is None
    )
    banners = tuple(
        item
        for item in page_items
        if item.node_type == "heading" and " ".join(item.text.casefold().split()) == "press release"
    )
    labels = tuple(
        item
        for item in page_items
        if " ".join(item.text.casefold().split()) == "for immediate release"
    )
    if len(banners) != 1 or len(labels) != 1:
        return items
    (banner,), (label,) = banners, labels
    banner_box, label_box = banner.regions[0], label.regions[0]
    if (
        not banner_box.bottom < label_box.top
        or len(_whole_tagged_block_ids(banner, source_paragraphs)) != 1
    ):
        return items
    row_ids = _whole_tagged_block_ids(label, source_cells)
    if len(row_ids) != 1:
        return items
    peers = tuple(
        item
        for item in page_items
        if label_box.right < item.regions[0].left
        and max(label_box.top, item.regions[0].top) < min(label_box.bottom, item.regions[0].bottom)
        and _whole_tagged_block_ids(item, source_cells) == row_ids
    )
    if len(peers) != 1:
        return items

    # A uniquely marked right-hand name/title line before the release banner
    # belongs to the preamble, not the section hierarchy. Keep section parents.
    parents = {item.source_heading_parent_key for item in items}
    bylines = tuple(
        item
        for item in page_items
        if item.regions[0].bottom < banner_box.top
        and item.regions[0].left >= banner_box.page_width / 2
        and _is_masthead_byline(item.text)
        and len(_whole_tagged_block_ids(item, source_paragraphs)) == 1
        and not _whole_tagged_block_ids(item, source_cells)
    )
    byline = bylines[0] if len(bylines) == 1 and bylines[0].source_item_key not in parents else None
    return tuple(
        replace(item, node_type="heading", heading_level=banner.heading_level or 1)
        if item is label and item.node_type != "heading"
        else replace(item, node_type="paragraph", heading_level=None)
        if item is byline and item.node_type == "heading"
        else item
        for item in items
    )


def _is_masthead_byline(text: str) -> bool:
    name, separator, title = text.partition(",")
    return bool(
        separator
        and len(name.split()) >= 2
        and all(character.isalpha() or character in " -'.’" for character in name.strip())
        and title.strip()
        and all(character.isalpha() or character in " -&" for character in title.strip())
    )


def _partition_tagged_cells(
    items: tuple[_LayoutItem, ...],
    source_cells: _TaggedBlockPatterns,
    protected_item_keys: frozenset[str],
) -> tuple[_LayoutItem, ...]:
    """Separate explicitly tagged rows that native layout interleaved into a paragraph."""

    result: list[_LayoutItem] = []
    for item in items:
        if (
            item.node_type != "paragraph"
            or len(item.regions) != 1
            or item.source_item_key in protected_item_keys
        ):
            result.append(item)
            continue
        outer = item.regions[0]
        pieces: list[tuple[str, int, int, _LayoutRegion]] = []
        for row, pattern, region in source_cells.get(outer.page_number, ()):
            span = _unique_source_span(item, pattern, region)
            if span is not None:
                pieces.append((row, *span))
        # Separate interleaved rows, while keeping adjacent content within a single row.
        if len({row for row, *_ in pieces}) < 2 or not any(
            a_row == b_row
            and (a.right < b.left or b.right < a.left)
            and max(a.top, b.top) < min(a.bottom, b.bottom)
            for (a_row, _, _, a), (b_row, _, _, b) in combinations(pieces, 2)
        ):
            result.append(item)
            continue
        result.extend(_partition_exact_source_spans(item, [part[1:] for part in pieces]))
    return tuple(result)


def _partition_tagged_separator(
    items: tuple[_LayoutItem, ...],
    source_paragraphs: _TaggedBlockPatterns,
    protected_item_keys: frozenset[str],
) -> tuple[_LayoutItem, ...]:
    """Separate a tagged marker paragraph from its independently tagged prose."""
    output: list[_LayoutItem] = []
    owners: dict[tuple[int, str], list[int]] = defaultdict(list)
    for item in items:
        if (
            item.node_type != "paragraph"
            or len(item.regions) != 1
            or item.source_item_key in protected_item_keys
        ):
            output.append(item)
            continue
        (outer,) = item.regions
        page = outer.page_number
        matches = [
            (block_id, span)
            for block_id, pattern, region in source_paragraphs.get(page, ())
            if (span := _unique_source_span(item, pattern, region)) is not None
        ]
        if len(matches) == 1:
            block_id, (start, end, _) = matches[0]
            if not (item.text[:start] + item.text[end:]).strip():
                owners[page, block_id].append(len(output))
        elif len(matches) == 2:
            spans = [span for _, span in matches]
            first, second = sorted(spans, key=lambda span: span[2].top)
            if first[2].bottom < second[2].top and _has_semantic_heading_text(
                item.text[first[0] : first[1]]
            ) != _has_semantic_heading_text(item.text[second[0] : second[1]]):
                parts = _partition_exact_source_spans(item, spans)
                if len(parts) == 2:
                    for offset, (block_id, _) in enumerate(
                        sorted(matches, key=lambda match: match[1][0])
                    ):
                        owners[page, block_id].append(len(output) + offset)
                    output.extend(parts)
                    continue
        output.append(item)

    # Consecutive tagged paragraphs establish which prose owns a centered separator.
    # Share its reading column while retaining both exact source boxes.
    for page, tagged in source_paragraphs.items():
        for (before, _, above), (after, _, below) in pairwise(tagged):
            marker_indices = owners.get((page, before), ())
            body_indices = owners.get((page, after), ())
            if len(marker_indices) != 1 or len(body_indices) != 1:
                continue
            (marker_index,), (body_index,) = marker_indices, body_indices
            marker, body = output[marker_index], output[body_index]
            if (
                below.left <= above.left < above.right <= below.right
                and 0 < below.top - above.bottom <= above.bottom - above.top
                and not _has_semantic_heading_text(marker.text)
                and _has_semantic_heading_text(body.text)
            ):
                output[marker_index] = replace(marker, reading_column_left=body.regions[0].left)
    return tuple(output)


def _source_line_pattern(text: str) -> re.Pattern[str]:
    return re.compile(r"(?<!\S)" + r"\s+".join(map(re.escape, text.split())) + r"(?!\S)")


def _unique_source_span(
    item: _LayoutItem, pattern: re.Pattern[str], region: _LayoutRegion
) -> tuple[int, int, _LayoutRegion] | None:
    if not any(_region_contains(outer, region) for outer in item.regions):
        return None
    matches = tuple(pattern.finditer(item.text))
    if len(matches) != 1:
        return None
    (match,) = matches
    return match.start(), match.end(), region


def _partition_exact_source_spans(
    item: _LayoutItem, pieces: list[tuple[int, int, _LayoutRegion]]
) -> tuple[_LayoutItem, ...]:
    cursor = 0
    parts: list[_LayoutItem] = []
    for start, end, region in sorted(pieces, key=lambda part: part[0]):
        if start < cursor or item.text[cursor:start].strip():
            return (item,)
        parts.append(replace(item, text=item.text[start:end], regions=(region,)))
        cursor = end
    return tuple(parts) if parts and not item.text[cursor:].strip() else (item,)


def _decoded_source_lines(
    pages: tuple[_PageGeometry, ...], decoded: dict[int, tuple[TextCell, ...]]
) -> dict[int, tuple[_LayoutItem, ...]]:
    lines_by_page: dict[int, tuple[_LayoutItem, ...]] = {}
    for page in pages:
        try:
            lines_by_page[page.page_number] = tuple(
                _LayoutItem(
                    text=line.text.strip(),
                    node_type="paragraph",
                    regions=(_layout_region_from_bbox(line.rect.to_bounding_box(), page),),
                )
                for line in decoded.get(page.page_number, ())
                if line.text.strip()
            )
        except ValueError:
            continue
    return lines_by_page


def _partition_source_columns(
    items: tuple[_LayoutItem, ...],
    lines_by_page: dict[int, tuple[_LayoutItem, ...]],
    protected_item_keys: frozenset[str],
) -> tuple[_LayoutItem, ...]:
    """Split conflated columns only where spaced, aligned source rows prove separable lines."""
    evidence: dict[int, list[tuple[re.Pattern[str], _LayoutRegion]]] = {}
    for page, lines in lines_by_page.items():
        rows: dict[float, list[_LayoutItem]] = defaultdict(list)
        for line in lines:
            rows[round(line.regions[0].top, 2)].append(line)
        confirmed: set[_LayoutItem] = set()
        for upper, lower in pairwise([rows[top] for top in sorted(rows)]):
            upper_bounds, lower_bounds = (
                sorted((line.regions[0] for line in row), key=lambda box: box.left)
                for row in (upper, lower)
            )
            if (
                len(upper_bounds) < 2
                or len(upper_bounds) != len(lower_bounds)
                or any(
                    abs(a.left - b.left) > PAGE_GEOMETRY_TOLERANCE_POINTS
                    for a, b in zip(upper_bounds, lower_bounds, strict=True)
                )
            ):
                continue
            threshold = upper_bounds[0].page_width * COLUMN_START_SEPARATION_FRACTION
            if any(
                a.right >= b.left or b.left - a.left <= threshold
                for row in (upper_bounds, lower_bounds)
                for a, b in pairwise(row)
            ):
                continue
            # Consecutive lines of wrapped prose are not independent source rows.
            if min(b.top for b in lower_bounds) - max(b.bottom for b in upper_bounds) <= max(
                b.bottom - b.top for b in (*upper_bounds, *lower_bounds)
            ):
                continue
            confirmed.update((*upper, *lower))
        evidence[page] = [
            (_source_line_pattern(line.text), line.regions[0])
            for line in lines
            if line in confirmed
        ]

    output: list[_LayoutItem] = []
    for item in items:
        if (
            item.node_type != "paragraph"
            or len(item.regions) != 1
            or item.source_item_key in protected_item_keys
        ):
            output.append(item)
            continue
        (outer,) = item.regions
        pieces = [
            span
            for pattern, region in evidence.get(outer.page_number, ())
            if (span := _unique_source_span(item, pattern, region)) is not None
        ]
        column_starts = [bounds.left for _, _, bounds in pieces]
        if (
            not column_starts
            or max(column_starts) - min(column_starts)
            <= outer.page_width * COLUMN_START_SEPARATION_FRACTION
        ):
            output.append(item)
            continue
        output.extend(_partition_exact_source_spans(item, pieces))
    return tuple(output)


def _corroborated_list_lines(lines: tuple[_LayoutItem, ...]) -> tuple[_LayoutItem, ...]:
    """Find numbered siblings with a corroborated alphabetic level between them."""
    ordered = sorted(lines, key=_layout_item_visual_key)
    markers = [
        match[1] if (match := _ORDERED_LIST_PREFIX.match(item.text)) else None for item in ordered
    ]
    confirmed: set[_LayoutItem] = set()
    for start, (first, number) in enumerate(zip(ordered, markers, strict=True)):
        if number is None or not number.isdecimal():
            continue
        (outer,) = first.regions
        previous_bottom = outer.bottom
        letters_by_indent: dict[float, str] = {}
        nested_siblings = False
        for end in range(start + 1, len(ordered)):
            (region,) = ordered[end].regions
            marker = markers[end]
            indent = region.left - outer.left
            if (
                marker is None
                or region.top < previous_bottom
                or indent < -LIST_INDENT_TOLERANCE_POINTS
                or indent > outer.page_width * COLUMN_START_SEPARATION_FRACTION
            ):
                break
            if indent <= LIST_INDENT_TOLERANCE_POINTS:
                if nested_siblings and marker == str(int(number) + 1):
                    confirmed.update(ordered[start : end + 1])
                break
            previous_bottom = region.bottom
            if marker.isalpha():
                key = round(region.left, 2)
                previous = letters_by_indent.get(key)
                nested_siblings |= previous is not None and ord(marker) == ord(previous) + 1
                letters_by_indent[key] = marker
    return tuple(item for item in ordered if item in confirmed)


def _restore_source_list_items(
    items: tuple[_LayoutItem, ...],
    source_lines: dict[int, tuple[_LayoutItem, ...]],
    protected_item_keys: frozenset[str],
) -> tuple[_LayoutItem, ...]:
    evidence = {
        page: tuple(
            (_source_line_pattern(line.text), line.regions[0])
            for line in _corroborated_list_lines(lines)
        )
        for page, lines in source_lines.items()
    }
    output: list[_LayoutItem] = []
    for item in items:
        pages = {region.page_number for region in item.regions}
        if (
            item.node_type not in {"paragraph", "list_item"}
            or len(pages) != 1
            or item.source_item_key in protected_item_keys
        ):
            output.append(item)
            continue
        (page,) = pages
        if not (page_evidence := evidence.get(page)):
            output.append(item)
            continue
        # A partial native list item may store its first marker outside the body.
        rendered = replace(item, text=_rendered_layout_item_text(item), marker=None)
        spans = [
            span
            for pattern, region in page_evidence
            if (span := _unique_source_span(rendered, pattern, region)) is not None
        ]
        parts = _partition_exact_source_spans(rendered, spans)
        if parts[0] is rendered or (len(parts) == 1 and item.node_type == "list_item"):
            output.append(item)
        else:
            output.extend(replace(part, node_type="list_item") for part in parts)
    return tuple(output)


def _restore_table_unit_lines(
    items: tuple[_LayoutItem, ...],
    fragments: tuple[_TableFragmentSpec, ...],
    source_pages: dict[int, tuple[_LayoutItem, ...]],
    *,
    protected_item_keys: frozenset[str] = frozenset(),
) -> tuple[_LayoutItem, ...]:
    """Recover explicit source Unit lines only between a caption and a real table."""

    if not fragments or not source_pages:
        return items
    recovered = list(items)
    captions = tuple(
        item.regions[0]
        for item in items
        if item.node_type == "table_caption" and len(item.regions) == 1
    )
    for lines in source_pages.values():
        for line in lines:
            if not _is_table_unit_line(line.text) or not line.text.partition(":")[2].strip():
                continue
            (region,) = line.regions
            between = [
                (caption, table_region)
                for fragment in fragments
                for table_region in fragment.regions
                for caption in captions
                if caption.page_number == table_region.page_number == region.page_number
                and caption.bottom <= region.top < region.bottom <= table_region.top
                and abs(caption.left - region.left) <= PAGE_GEOMETRY_TOLERANCE_POINTS
            ]
            if len(between) != 1:
                continue
            overlaps = [
                index
                for index, item in enumerate(recovered)
                if any(
                    r.page_number == region.page_number
                    and r.left < region.right
                    and region.left < r.right
                    and r.top < region.bottom
                    and region.top < r.bottom
                    for r in item.regions
                )
            ]
            unit = replace(line, node_type="table_unit")
            if not overlaps:
                recovered.append(unit)
                continue
            if len(overlaps) != 1:
                continue
            (index,) = overlaps
            original = recovered[index]
            if (
                original.node_type != "paragraph"
                or len(original.regions) != 1
                or original.source_item_key in protected_item_keys
            ):
                continue
            (outer,) = original.regions
            owned = [part for part in lines if _region_contains(outer, part.regions[0])]
            if line not in owned or " ".join(
                " ".join(part.text for part in owned).split()
            ) != " ".join(original.text.split()):
                continue
            offset = owned.index(line)
            replacement = []
            for segment in (owned[:offset], owned[offset + 1 :]):
                if segment:
                    replacement.append(
                        replace(
                            original,
                            text=" ".join(part.text for part in segment),
                            regions=tuple(part.regions[0] for part in segment),
                            source_item_key=original.source_item_key if not replacement else None,
                        )
                    )
            recovered[index : index + 1] = [*replacement, unit]
    return tuple(recovered)


def _table_annotation_kind(
    node: DocumentNode,
    text_views: dict[str, TextView],
) -> TableAnnotationKind | None:
    text = text_views[node.text_view_id].text[node.start_char : node.end_char].strip()
    if re.match(r"^Table\s+\w+", text, re.IGNORECASE):
        return TableAnnotationKind.CAPTION
    if _is_table_unit_line(text):
        return TableAnnotationKind.UNIT
    if node.node_type in {"footnote", "table_note"} or re.match(
        r"^(?:Note|Footnote|\([A-Za-z0-9]+\)):", text, re.IGNORECASE
    ):
        return TableAnnotationKind.NOTE
    return None


def _canonical_document_references(
    *,
    representation_id: str,
    representation_key: str,
    nodes: tuple[DocumentNode, ...],
    text_views: dict[str, TextView],
) -> tuple[DocumentReference, ...]:
    references: list[DocumentReference] = []
    node_text = {
        node.id: text_views[node.text_view_id].text[node.start_char : node.end_char]
        for node in nodes
    }
    caption_targets: dict[str, list[DocumentNode]] = {}
    footnote_targets: dict[str, list[DocumentNode]] = {}
    for node in nodes:
        if node.parent_node_id is None:
            continue
        text = node_text[node.id].strip()
        caption_match = re.match(r"^(Table\s+\w+)", text, re.IGNORECASE)
        if caption_match:
            caption_targets.setdefault(caption_match.group(1).casefold(), []).append(node)
        footnote_match = re.match(
            r"^(?:Footnote\s+)?(\([A-Za-z0-9]+\)|[*†‡]):?", text, re.IGNORECASE
        )
        if footnote_match and node.node_type in {"footnote", "table_note"}:
            footnote_targets.setdefault(footnote_match.group(1).casefold(), []).append(node)
    for marker_node in nodes:
        if marker_node.parent_node_id is None:
            continue
        text = node_text[marker_node.id]
        for label, targets in caption_targets.items():
            for match in re.finditer(re.escape(label), text, re.IGNORECASE):
                eligible_targets = tuple(
                    target for target in targets if target.id != marker_node.id
                )
                if not eligible_targets:
                    continue
                target = min(
                    eligible_targets,
                    key=lambda candidate: (
                        abs(marker_node.order_index - candidate.order_index),
                        candidate.id,
                    ),
                )
                references.append(
                    _document_reference(
                        representation_id,
                        representation_key,
                        len(references) + 1,
                        DocumentReferenceKind.CROSS_REFERENCE,
                        marker_node,
                        target,
                        match,
                    )
                )
        for label, targets in footnote_targets.items():
            for match in re.finditer(re.escape(label), text, re.IGNORECASE):
                eligible_targets = tuple(
                    target for target in targets if target.id != marker_node.id
                )
                if not eligible_targets:
                    continue
                target = min(
                    eligible_targets,
                    key=lambda candidate: (
                        abs(marker_node.order_index - candidate.order_index),
                        candidate.id,
                    ),
                )
                references.append(
                    _document_reference(
                        representation_id,
                        representation_key,
                        len(references) + 1,
                        DocumentReferenceKind.FOOTNOTE,
                        marker_node,
                        target,
                        match,
                    )
                )
    return tuple(references)


def _document_reference(
    representation_id: str,
    representation_key: str,
    index: int,
    kind: DocumentReferenceKind,
    marker_node: DocumentNode,
    target_node: DocumentNode,
    match: re.Match[str],
) -> DocumentReference:
    return DocumentReference(
        id=f"drf_{representation_key}_{index:04d}",
        representation_id=representation_id,
        kind=kind,
        marker_node_id=marker_node.id,
        target_node_id=target_node.id,
        marker_start_char=marker_node.start_char + match.start(),
        marker_end_char=marker_node.start_char + match.end(),
        marker_text=match.group(0),
    )


def _render_layout_text(
    layout_items: tuple[_LayoutItem, ...],
) -> tuple[str, tuple[tuple[int, int], ...]]:
    parts: list[str] = []
    ranges: list[tuple[int, int]] = []
    cursor = 0
    for item in layout_items:
        if parts:
            parts.append("\n")
            cursor += 1
        rendered_text = _rendered_layout_item_text(item)
        start = cursor
        parts.append(rendered_text)
        cursor += len(rendered_text)
        ranges.append((start, cursor))
    return "".join(parts), tuple(ranges)


def _rendered_layout_item_text(item: _LayoutItem) -> str:
    return f"{item.marker} {item.text}" if item.marker else item.text


def _quality_report(
    *,
    quality_id: str,
    representation_id: str,
    page_geometry: tuple[_PageGeometry, ...],
    nodes: tuple[DocumentNode, ...],
    source_regions: tuple[SourceRegion, ...],
    logical_text: str,
    display_text: str,
    tables: tuple[DocumentTable, ...] = (),
    table_cells: tuple[DocumentTableCell, ...] = (),
    table_fragments: tuple[DocumentTableFragment, ...] = (),
    unavailable_table_grids: list[JsonValue] | None = None,
) -> ParseQualityReport:
    expected_pages = {page.page_number for page in page_geometry}
    covered_pages = {region.page_number for region in source_regions}
    content_nodes = nodes[1:]
    logical_nodes = tuple(node for node in content_nodes if node.node_type != "furniture")
    issues: list[str] = []
    if not logical_text:
        issues.append("empty_logical_text")
    if not content_nodes:
        issues.append("missing_content_nodes")
    if any(not node.source_region_ids for node in content_nodes):
        issues.append("content_node_missing_source_region")
    if covered_pages != expected_pages:
        issues.append("missing_page_region_coverage")
    return ParseQualityReport(
        id=quality_id,
        representation_id=representation_id,
        metric_values={
            "page_count": len(page_geometry),
            "covered_page_count": len(covered_pages),
            "logical_text_char_count": len(logical_text),
            "display_text_char_count": len(display_text),
            "reading_order_node_count": len(logical_nodes),
            "heading_node_count": sum(node.node_type == "heading" for node in content_nodes),
            "paragraph_node_count": sum(node.node_type == "paragraph" for node in content_nodes),
            "list_item_node_count": sum(node.node_type == "list_item" for node in content_nodes),
            "furniture_node_count": sum(node.node_type == "furniture" for node in content_nodes),
            "embedded_node_count": sum(
                node.extraction_path is PdfExtractionPath.EMBEDDED for node in content_nodes
            ),
            "ocr_node_count": sum(
                node.extraction_path is PdfExtractionPath.OCR for node in content_nodes
            ),
            "source_region_count": len(source_regions),
            "table_count": len(tables),
            "table_cell_count": len(table_cells),
            "table_fragment_count": len(table_fragments),
            **(
                {"unavailable_table_grids": unavailable_table_grids}
                if unavailable_table_grids
                else {}
            ),
        },
        issues=tuple(issues),
        analyzability=(
            RepresentationAnalyzability.ACCEPTABLE
            if not issues
            else RepresentationAnalyzability.BLOCKED
        ),
    )
