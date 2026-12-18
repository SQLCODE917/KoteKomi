"""Command-line transport for the replay reader.

Reads the same isolated state root the HP-8 verifier produces and hands the
persisted stage outputs to the pure model and render layers. Read-only: this
module never opens the Ledger or Archive for writing.
"""

from __future__ import annotations

import argparse
import math
import sqlite3
from pathlib import Path

from kotekomi_application.ingestion_inspection import ParagraphInput

from kotekomi_pipelines.config import StorageConfig, load_processing_storage_config
from kotekomi_pipelines.ingestion_run_inputs import load_ingestion_run_inputs


def load_paragraph_inputs(
    ledger_path: Path, archive_path: Path, *, ingestion_run_id: str | None = None
) -> tuple[ParagraphInput, ...]:
    return load_ingestion_run_inputs(ledger_path, archive_path, ingestion_run_id=ingestion_run_id)


def resolve_replay_storage(state_root: Path, config_path: Path | None) -> StorageConfig:
    """Select the state root's Ledger and its explicitly associated Archive."""
    root = state_root.resolve()
    storage = StorageConfig((root / "kotekomi.db").resolve(), (root / "archive").resolve())
    saved_config = root / "kotekomi.toml"
    candidates = (config_path, saved_config if saved_config.is_file() else None)
    for candidate in dict.fromkeys(candidates):
        if candidate is None:
            continue
        configured = load_processing_storage_config(
            config_path=candidate, ledger_path_override=None, archive_path_override=None
        ).storage
        if configured.ledger_path == storage.ledger_path:
            storage = configured
            break
    if not storage.ledger_path.is_file() or not storage.archive_path.is_dir():
        raise ValueError(
            "state root is not replayable "
            f"(expected Ledger {storage.ledger_path} and Archive {storage.archive_path})."
        )
    return storage


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kotekomi-replay",
        description="Replay persisted HP-8 state as per-paragraph stage annotations.",
    )
    parser.add_argument("--state-root", type=Path, required=True)
    parser.add_argument(
        "--config", type=Path, help="config for the Ledger and Archive in this state root"
    )
    parser.add_argument(
        "--ingestion-run",
        default=None,
        help="IngestionRun ID to replay; defaults to the latest run in Ledger history",
    )
    parser.add_argument(
        "--paragraph",
        type=int,
        default=None,
        help="one-based paragraph ordinal to render; omit to render all paragraphs",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.0,
        help="seconds between stored phase results",
    )
    parser.add_argument("--plain", action="store_true", help="use ANSI-free source-attached output")
    args = parser.parse_args(argv)
    if not math.isfinite(args.delay) or args.delay < 0:
        parser.error("--delay must be finite and >= 0")
    try:
        storage = resolve_replay_storage(args.state_root, args.config)
        inputs = load_paragraph_inputs(
            storage.ledger_path, storage.archive_path, ingestion_run_id=args.ingestion_run
        )
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.error(f"cannot replay state root {args.state_root}: {error}")
    if args.paragraph is not None:
        if args.paragraph < 1:
            parser.error("--paragraph must be >= 1")
        selected = [item for item in inputs if item.ordinal + 1 == args.paragraph]
        if not selected:
            raise SystemExit(f"no paragraph with ordinal {args.paragraph - 1}")
    from kotekomi_pipelines.replay_reader.live import replay_paragraphs

    return replay_paragraphs(
        inputs,
        None if args.paragraph is None else args.paragraph - 1,
        plain=args.plain,
        delay=args.delay,
        ledger_path=storage.ledger_path,
        archive_path=storage.archive_path,
    )
