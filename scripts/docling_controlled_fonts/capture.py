"""Emit font and raster identities for two fixed public pages, without layout inference."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from hashlib import sha256
from importlib.metadata import version
from io import BytesIO
from pathlib import Path

ADOPTION = "3db46366f0418fa2090841d9ed370350b15de13f"
FIXTURES = {
    "mixed": (
        "mixed/mixed_born_digital_scan_v1.pdf",
        "236492169fa4dcdd0ca95e59f1ceaba26ad948f74cea3d74556c34bdd1d8a2e9",
    ),
    "nist": (
        "tables/nist-srm-2259-certificate.pdf",
        "f3dcad66dcba49e3cd17215abe5fa1e350303073ae8480506d9aba95a51ca5cd",
    ),
}
NATIVE_FACE = re.compile(
    r"loading resolved font "
    r"selected_key=\x60([^\x60]+)\x60 path=\x60([^\x60]+)\x60 face_index=(\d+)"
)
EMBEDDED_FACE = re.compile(
    r"embedded font cache: loaded face font_name=\x60([^\x60]+)\x60 .*? "
    r"bytes=(\d+) cache_key=([0-9a-f]+-\d+)"
)


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def json_bytes(data: object) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


def capture_page(name: str, out: Path) -> None:
    from docling.backend import docling_parse_backend as native
    from docling.datamodel.backend_options import PdfBackendOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.document import InputDocument
    from docling.datamodel.settings import DocumentLimits
    from docling.document_converter import PdfFormatOption
    from docling_parse import pdf_parsers
    from kotekomi_adapters import docling_pdf_parser as adapter
    from kotekomi_adapters.docling_pdf_tagged_scope import TaggedScopePdfBackend

    supported_name, expected_hash = FIXTURES[name]
    path = Path("packages/adapters/tests/fixtures/pdf") / supported_name
    source = path.read_bytes()
    if digest(source) != expected_hash:
        raise ValueError("Public fixture content changed")
    prepared = adapter._prepare_pdf_source(
        source, None, qpdf_executable=adapter._configured_qpdf_executable(None)
    )
    if prepared is None or prepared.working_bytes != source:
        raise ValueError("Unexpected change to public working PDF bytes")

    original_parser = native.DoclingThreadedPdfParser

    class LoggingParser(original_parser):
        def __init__(self, parser_config, decode_config):
            parser_config.loglevel = "info"
            super().__init__(parser_config, decode_config)

    # Use the pinned production backend. The observer changes its logging level only.
    native.DoclingThreadedPdfParser = LoggingParser
    options = PdfBackendOptions.model_validate(
        {"do_char_normalization": adapter._DOCLING_CHARACTER_NORMALIZATION}
    )
    kind = TaggedScopePdfBackend if name == "mixed" else PdfFormatOption().backend
    document = InputDocument(
        BytesIO(source),
        InputFormat.PDF,
        kind,
        options,
        filename=path.name,
        limits=DocumentLimits(page_range=(3, 3)),
    )
    backend = document._backend
    if not document.valid or not isinstance(backend, native.ThreadedDoclingParseDocumentBackend):
        raise ValueError("Public document failed the production decoder boundary")
    try:
        (page,) = backend.iter_pages()
        if page.page_no != 3 or not page.is_valid():
            raise ValueError("Expected one valid physical page 3")
        parser = backend.parser
        render = parser._parser_config.render_config
        decode = parser._decode_config
        if render is None or render.scale != 1 or decode.do_char_normalization:
            raise ValueError("Unexpected adoption renderer or decoder configuration")
        result = page._result
        drawing = result._export_render_instructions_json()
        fonts = Counter(
            (x["font_key"], x["font_name"], x["base_font"], x["has_embedded_font"])
            for x in drawing["instructions"]
            if x["type"] == "text"
        )
        segmented = page.get_segmented_page()
        if segmented is None:
            raise ValueError("Expected authoritative decoded text cells")
        decoded = [
            {"text": cell.text, "box": list(cell.rect.to_bounding_box().as_tuple())}
            for cell in segmented.textline_cells
        ]
        image = page.get_page_image(scale=1.0)
        out.write_bytes(
            json_bytes(
                {
                    "fixture": name,
                    "physical_page": 3,
                    "source_sha256": expected_hash,
                    "working_sha256": digest(prepared.working_bytes),
                    "packages": {
                        package: version(package)
                        for package in ("docling", "docling-parse", "docling-core", "Pillow")
                    },
                    "native_sha256": digest(Path(pdf_parsers.__file__).read_bytes()),
                    "backend": kind.__name__,
                    "decoder": {
                        "threads": parser._parser_config.threads,
                        "normalization": decode.do_char_normalization,
                        "same_font": decode.enforce_same_font,
                    },
                    "render": {
                        "scale": render.scale,
                        "resolve_fonts": render.resolve_fonts,
                        "use_embedded_fonts": render.use_embedded_fonts,
                        "mode": image.mode,
                        "size": image.size,
                        "rgb_sha256": digest(image.tobytes()),
                    },
                    "drawing_sha256": digest(json_bytes(drawing)),
                    "drawing_instruction_count": len(drawing["instructions"]),
                    "decoded_sha256": digest(json_bytes(decoded)),
                    "decoded_line_count": len(decoded),
                    "pdf_font_resources": [
                        [*font, glyphs] for font, glyphs in sorted(fonts.items())
                    ],
                }
            )
        )
    finally:
        backend.unload()


def resolved_fonts(log: str) -> list[dict[str, object]]:
    rows = []
    paths = (Path("/usr/share/fonts"), Path("/usr/local/share/fonts"))
    for name, raw_path, index in sorted(set(NATIVE_FACE.findall(log))):
        path = Path(raw_path)
        root = path.resolve()
        if any(root.is_relative_to(base) for base in paths):
            origin = "system"
        elif "pdf_resources" in root.parts and "docling_parse" in root.parts:
            origin = "bundled"
        elif root.is_relative_to(Path.home() / ".local/share/fonts") or root.is_relative_to(
            Path.home() / ".fonts"
        ):
            origin = "user"
        else:
            raise ValueError("Unexpected resolved font storage origin")
        rows.append(
            {
                "pdf_name": name,
                "file": root.name,
                "origin": origin,
                "face_index": int(index),
                "sha256": digest(root.read_bytes()),
            }
        )
    return rows


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if revision != ADOPTION:
        raise ValueError("Use the separate checkout of the unchanged adoption revision")
    failures = 0
    for name in FIXTURES:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            page = runtime / "page.json"
            native_log = runtime / "native.log"
            environment = {**os.environ, "OMP_NUM_THREADS": "1"}
            with native_log.open("wb") as log:
                result = subprocess.run(
                    [sys.executable, "-B", __file__, "--page", name, str(page)],
                    env=environment,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    check=False,
                    timeout=60,
                )
            log = native_log.read_text(errors="replace")
            try:
                if result.returncode:
                    raise RuntimeError(f"native page process exited {result.returncode}")
                record = json.loads(page.read_bytes())
                record["adoption_revision"] = revision
                record["python_version"] = sys.version.split()[0]
                record["fallback_override_present"] = {
                    name: bool(environment.get(name))
                    for name in (
                        "DOCLING_PARSE_FALLBACK_FONT",
                        "DOCLING_PARSE_CJK_FALLBACK_FONT",
                        "DOCLING_PARSE_ARABIC_FALLBACK_FONT",
                    )
                }
                record["resolved_fonts"] = resolved_fonts(log)
                record["embedded_faces"] = sorted(set(EMBEDDED_FACE.findall(log)))
                record["fallback_logged"] = bool(
                    re.search(r"blend2d font resolver: using (?:CJK |Arabic )?fallback font", log)
                )
                if not record["resolved_fonts"]:
                    failures += 1
                    record["error"] = "FontResolutionEvidenceMissing"
                if record["decoder"]["threads"] != 1:
                    raise ValueError("Native observer has an unexpected thread setting")
            except (OSError, RuntimeError, ValueError) as error:
                failures += 1
                record = {"fixture": name, "error": type(error).__name__}
                if result.returncode:
                    record["native_exit"] = result.returncode
                    kinds = re.findall(r"(?m)^([A-Za-z]+(?:Error|Exception)):", log)
                    if kinds:
                        record["native_error_kind"] = kinds[-1]
            (out / f"{name}.json").write_bytes(json_bytes(record) + b"\n")
            print(name, "failed" if "error" in record else record["render"]["rgb_sha256"])
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    if sys.argv[1] == "--page":
        capture_page(sys.argv[2], Path(sys.argv[3]))
    else:
        main(Path(sys.argv[1]))
