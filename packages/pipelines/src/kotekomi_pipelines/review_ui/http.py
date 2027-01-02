"""Bounded loopback HTTP transport for the existing exact review command service."""

from __future__ import annotations

import json
import math
import secrets
import sys
import time
from collections.abc import Buffer
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from io import BufferedReader, RawIOBase
from socket import socket
from threading import Lock
from typing import cast

from kotekomi_application.graph_patch_review_commands import (
    ReviewPatchCommandError,
    ReviewPatchCommandService,
    ReviewPatchCommitCommandInput,
    ReviewPatchEditCommandInput,
    ReviewPatchWorkspace,
    ReviewPatchWorkspaceInput,
)
from kotekomi_application.graph_patch_review_plan import ReviewPatchPlanInput
from pydantic import BaseModel, ConfigDict, ValidationError

MAX_REVIEW_BODY_BYTES = 1024 * 1024
READ_TIMEOUT_SECONDS = 5.0
SESSION_HEADER = "X-KoteKomi-Review-Session"
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; "
    "form-action 'none'; object-src 'none'"
)
_STATIC: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("bootstrap.js", "text/javascript; charset=utf-8"),
    "/app.css": ("styles.css", "text/css; charset=utf-8"),
}


class ReviewUiWorkspaceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    patch_id: str | None = None
    inspect_held_choices: bool = False


class ReviewUiWorkspace(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    reviewer: str
    workspace: ReviewPatchWorkspace


class _RequestFailure(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key.")
        result[key] = value
    return result


def _reject_nonfinite(_: str) -> object:
    raise ValueError("Nonfinite JSON number.")


def _finite_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("Nonfinite JSON number.")
    return parsed


class ReviewUiServer(ThreadingHTTPServer):
    """One process-owned local listener; shutdown joins its request workers."""

    daemon_threads = False
    block_on_close = True

    def __init__(
        self,
        service: ReviewPatchCommandService,
        ingestion_run_id: str,
        reviewer: str,
        *,
        read_timeout_seconds: float = READ_TIMEOUT_SECONDS,
    ) -> None:
        if not ingestion_run_id.strip() or not reviewer.strip():
            raise ValueError("Review UI requires one ingestion run and reviewer.")
        if not 0 < read_timeout_seconds <= READ_TIMEOUT_SECONDS:
            raise ValueError("Review UI read timeout must be bounded.")
        self.service = service
        self.ingestion_run_id = ingestion_run_id
        self.reviewer = reviewer
        self.read_timeout_seconds = read_timeout_seconds
        self.session_nonce = secrets.token_urlsafe(32)
        self._failure_lock = Lock()
        self.first_unexpected_failure: str | None = None
        super().__init__(("127.0.0.1", 0), _ReviewUiHandler)
        self.expected_host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.expected_host}"

    def record_unexpected_failure(self, stage: str, name: str) -> None:
        # First bounded, sanitized diagnostic only; no exception message, source
        # text, path, raw request, credentials or traceback.
        with self._failure_lock:
            if self.first_unexpected_failure is None:
                self.first_unexpected_failure = f"{stage}:{name}"

    def handle_error(self, request: object, client_address: object) -> None:
        error_type = sys.exc_info()[0]
        self.record_unexpected_failure("worker", error_type.__name__ if error_type else "Error")


class _AdmissionReader(RawIOBase):
    """One deadline for request line, headers and body, even across buffered reads."""

    def __init__(self, connection: socket, timeout: float) -> None:
        super().__init__()
        self.connection = connection
        self.deadline = time.monotonic() + timeout

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Buffer) -> int:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Review request deadline expired.")
        self.connection.settimeout(remaining)
        return self.connection.recv_into(memoryview(buffer))


class _ReviewUiHandler(BaseHTTPRequestHandler):
    server_version = "KoteKomiReview"
    sys_version = ""

    @property
    def review(self) -> ReviewUiServer:
        return cast(ReviewUiServer, self.server)

    def setup(self) -> None:
        self.request.settimeout(self.review.read_timeout_seconds)
        super().setup()
        # Buffered readline may perform arbitrarily many underlying reads.
        # Set its absolute deadline at the raw socket read, not at each line.
        self.rfile.close()
        self.rfile = BufferedReader(
            _AdmissionReader(self.connection, self.review.read_timeout_seconds)
        )

    def log_message(self, format: str, *args: object) -> None:
        return

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self._error(code, "invalid_request", "Request not accepted.")

    def _response(self, status: int, payload: bytes, content_type: str) -> None:
        self.close_connection = True
        try:
            # Admission deadline does not cancel or shorten an admitted command.
            self.connection.settimeout(self.review.read_timeout_seconds)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", _CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.end_headers()
            self.wfile.write(payload)
        except OSError:
            # A disconnected client retries the exact decision receipt, not
            # another review decision.
            return

    def _json(self, status: int, value: BaseModel) -> None:
        self._response(status, value.model_dump_json().encode("utf-8"), "application/json")

    def _error(self, status: int, code: str, message: str) -> None:
        self._response(
            status,
            json.dumps({"code": code, "message": message}).encode("utf-8"),
            "application/json",
        )

    def _require_host(self) -> None:
        if self.headers.get_all("Host") != [self.review.expected_host]:
            raise _RequestFailure(403, "forbidden", "Request not authorized.")

    def _require_session(self) -> None:
        nonce = self.headers.get_all(SESSION_HEADER)
        if (
            self.headers.get_all("Origin") != [self.review.origin]
            or nonce is None
            or len(nonce) != 1
            or not secrets.compare_digest(
                nonce[0].encode("utf-8"), self.review.session_nonce.encode("ascii")
            )
        ):
            raise _RequestFailure(403, "forbidden", "Request not authorized.")

    def _read_json(self) -> bytes:
        if self.headers.get_all("Content-Type") != ["application/json"]:
            raise _RequestFailure(415, "unsupported_media_type", "Use application/json.")
        if any(
            self.headers.get_all(header)
            for header in ("Transfer-Encoding", "Content-Encoding", "Expect")
        ):
            raise _RequestFailure(400, "invalid_request", "Request framing not accepted.")
        lengths = self.headers.get_all("Content-Length")
        if lengths is None:
            raise _RequestFailure(411, "length_required", "Content-Length required.")
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal():
            raise _RequestFailure(400, "invalid_request", "Invalid Content-Length.")
        digits = lengths[0].lstrip("0") or "0"
        if len(digits) > len(str(MAX_REVIEW_BODY_BYTES)):
            raise _RequestFailure(413, "request_too_large", "Request exceeds review body limit.")
        size = int(digits)
        if size > MAX_REVIEW_BODY_BYTES:
            raise _RequestFailure(413, "request_too_large", "Request exceeds review body limit.")
        if size == 0:
            raise _RequestFailure(400, "invalid_request", "JSON body required.")
        received = bytearray()
        try:
            while len(received) < size:
                chunk = self.rfile.read1(min(size - len(received), 65536))
                if not chunk:
                    raise _RequestFailure(400, "invalid_request", "Incomplete JSON body.")
                received.extend(chunk)
        except TimeoutError as error:
            raise _RequestFailure(408, "request_timeout", "Request read timed out.") from error
        raw = bytes(received)
        try:
            json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_nonfinite,
                parse_float=_finite_float,
            )
        except (ValueError, UnicodeError, RecursionError) as error:
            raise _RequestFailure(400, "invalid_request", "Invalid JSON body.") from error
        return raw

    def _require_scope(self, request: ReviewPatchPlanInput) -> None:
        if (
            request.ingestion_run_id != self.review.ingestion_run_id
            or request.reviewer != self.review.reviewer
        ):
            raise _RequestFailure(403, "forbidden", "Request not authorized for this review.")

    def do_GET(self) -> None:
        try:
            self._require_host()
            resource = _STATIC.get(self.path)
            if resource is None:
                raise _RequestFailure(404, "not_found", "Resource not found.")
            filename, content_type = resource
            body = files("kotekomi_pipelines.review_ui").joinpath(filename).read_bytes()
            if self.path == "/":
                body = body.replace(
                    b"__REVIEW_SESSION_TOKEN__", self.review.session_nonce.encode("ascii")
                )
            self._response(200, body, content_type)
        except _RequestFailure as failure:
            self._error(failure.status, failure.code, failure.message)
        except OSError:
            self._error(503, "storage_unavailable", "Review interface unavailable.")

    def do_POST(self) -> None:
        try:
            self._require_host()
            self._require_session()
            if self.path not in {"/api/workspace", "/api/plan", "/api/edit", "/api/commit"}:
                raise _RequestFailure(404, "not_found", "Resource not found.")
            raw = self._read_json()
            result: BaseModel
            if self.path == "/api/workspace":
                workspace = ReviewUiWorkspaceInput.model_validate_json(raw)
                result = ReviewUiWorkspace(
                    reviewer=self.review.reviewer,
                    workspace=self.review.service.workspace(
                        ReviewPatchWorkspaceInput(
                            ingestion_run_id=self.review.ingestion_run_id,
                            patch_id=workspace.patch_id,
                            inspect_held_choices=workspace.inspect_held_choices,
                        )
                    ),
                )
            elif self.path == "/api/plan":
                plan = ReviewPatchPlanInput.model_validate_json(raw)
                self._require_scope(plan)
                if plan.edit is not None:
                    raise _RequestFailure(400, "invalid_request", "Use the edit preview command.")
                result = (
                    self.review.service.plan_held(plan)
                    if plan.held_choice is not None
                    else self.review.service.plan(plan)
                )
            elif self.path == "/api/edit":
                edit = ReviewPatchEditCommandInput.model_validate_json(raw)
                self._require_scope(edit.original_plan.request)
                result = self.review.service.edit(edit)
            else:
                commit = ReviewPatchCommitCommandInput.model_validate_json(raw)
                self._require_scope(commit.displayed_plan.request)
                result = self.review.service.commit(commit)
            self._json(200, result)
        except _RequestFailure as failure:
            self._error(failure.status, failure.code, failure.message)
        except ValidationError:
            self._error(400, "invalid_request", "Request does not match the review command.")
        except ReviewPatchCommandError as error:
            code = error.failure.code
            status, message = {
                "not_found": (404, "Review patch not found."),
                "review_conflict": (
                    409,
                    "Review request cannot be applied. Refresh and review the exact version.",
                ),
                "storage_unavailable": (503, "The local review Ledger is unavailable."),
            }[code]
            self._error(status, code, message)
        except Exception as error:
            self.review.record_unexpected_failure("command", type(error).__name__)
            self._error(500, "internal_error", "Local review command failed.")


def serve_review_ui(
    service: ReviewPatchCommandService, ingestion_run_id: str, reviewer: str
) -> int:
    """Run the explicit local CLI listener until interrupted; join owned workers."""
    with ReviewUiServer(service, ingestion_run_id, reviewer) as server:
        print(f"Review UI: {server.origin}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            # serve_forever has stopped accepting before server_close joins
            # non-daemon request workers; never release their dependencies early.
            pass
    if server.first_unexpected_failure is not None:
        print(
            f"Unexpected local review failure: {server.first_unexpected_failure}", file=sys.stderr
        )
    return 0
