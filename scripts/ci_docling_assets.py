"""Provision and verify the exact public Docling snapshots used by PDF CI."""

import argparse
import json
import os
import sys
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypedDict, cast

MANIFEST = Path(__file__).with_name("ci_docling_snapshots.json")


class Snapshot(TypedDict):
    repo: str
    alias: str
    revision: str
    files: dict[str, str]


class SnapshotError(ValueError):
    """The CI model assets do not match their committed inventory."""


def model_directory(home: Path, snapshot: Snapshot) -> Path:
    return home / "hub" / ("models--" + snapshot["repo"].replace("/", "--"))


def verify(home: Path, snapshots: list[Snapshot]) -> None:
    for snapshot in snapshots:
        repo, revision = snapshot["repo"], snapshot["revision"]
        model = model_directory(home, snapshot)
        ref = model / "refs" / snapshot["alias"]
        if ref.is_symlink() or not ref.is_file() or ref.read_bytes() != revision.encode("ascii"):
            raise SnapshotError(f"{repo}: missing or incorrect offline revision alias")
        path = model / "snapshots" / revision
        if not path.is_dir() or path.resolve() != path:
            raise SnapshotError(f"{repo}: missing or invalid snapshot directory")
        files = {
            (directory / name).relative_to(path).as_posix()
            for directory, _, names in path.walk()
            for name in names
        }
        if files != snapshot["files"].keys():
            raise SnapshotError(f"{repo}: snapshot file inventory differs from the pinned revision")
        for relative, expected_sha256 in snapshot["files"].items():
            file = path / relative
            target = file.resolve()
            if not target.is_file() or (
                target != file and not target.is_relative_to(model / "blobs")
            ):
                raise SnapshotError(f"{repo}: missing or invalid model file {relative}")
            with target.open("rb") as reader:
                if file_digest(reader, "sha256").hexdigest() != expected_sha256:
                    raise SnapshotError(f"{repo}: SHA-256 mismatch for {relative}")


def _download_failure_types(error: BaseException) -> str:
    """Report explicit cause types and status codes without exception messages."""
    from httpx import HTTPStatusError

    details: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        detail = type(current).__name__
        if isinstance(current, HTTPStatusError):
            detail += f" [HTTP {current.response.status_code}]"
        details.append(detail)
        current = current.__cause__
    return " <- ".join(details)


def provision(home: Path, snapshots: list[Snapshot]) -> None:
    if home.exists():
        raise SnapshotError("provisioning requires a fresh job model directory")
    with TemporaryDirectory(prefix=".docling-", dir=home.parent) as staging:
        staged_home = Path(staging)
        os.environ.update(
            HF_HOME=staging,
            HF_HUB_CACHE=str(staged_home / "hub"),
            HF_XET_CACHE=str(staged_home / "xet"),
            HF_HUB_DISABLE_XET="1",
            HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
            HF_ENDPOINT="https://huggingface.co",
        )
        from httpx import HTTPError
        from huggingface_hub import snapshot_download  # pyright: ignore[reportUnknownVariableType]

        for snapshot in snapshots:
            repo, revision = snapshot["repo"], snapshot["revision"]
            try:
                location = Path(
                    snapshot_download(
                        repo, revision=revision, cache_dir=staged_home / "hub", token=False
                    )
                )
            except (HTTPError, OSError, ValueError) as error:
                raise SnapshotError(
                    f"{repo}: snapshot download failed ({_download_failure_types(error)})"
                ) from None
            model = model_directory(staged_home, snapshot)
            if location != model / "snapshots" / revision:
                raise SnapshotError(f"{repo}: download returned a different revision")
            alias = model / "refs" / snapshot["alias"]
            alias.parent.mkdir(exist_ok=True)
            # Docling asks for these aliases. Resolve them locally to the pinned commits.
            alias.write_text(revision, encoding="ascii")
        verify(staged_home, snapshots)
        staged_home.rename(home)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("home", type=Path)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("provision")
    run = modes.add_parser("run")
    run.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    manifest = MANIFEST.read_bytes()
    snapshots = cast(list[Snapshot], json.loads(manifest))
    home = cast(Path, args.home).resolve()
    try:
        if args.mode == "provision":
            provision(home, snapshots)
        else:
            if not args.command:
                parser.error("run requires a command")
            verify(home, snapshots)
        print(
            f"Docling snapshots verified (manifest SHA-256 {sha256(manifest).hexdigest()})",
            flush=True,
        )
        if args.mode == "run":
            environment = {
                **os.environ,
                "HF_HOME": str(home),
                "HF_HUB_CACHE": str(home / "hub"),
                "HF_ASSETS_CACHE": str(home / "assets"),
                "HF_XET_CACHE": str(home / "xet"),
                "HF_HUB_OFFLINE": "1",
                "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
                "TRANSFORMERS_OFFLINE": "1",
                "TRANSFORMERS_CACHE": str(home / "hub"),
            }
            command = cast(list[str], args.command)
            os.execvpe(command[0], command, environment)
    except (SnapshotError, OSError) as error:
        detail = str(error) if isinstance(error, SnapshotError) else type(error).__name__
        print(f"Docling CI setup failed: {detail}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
