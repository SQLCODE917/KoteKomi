"""Supervise an owned ingestion worker without changing its use cases."""

from __future__ import annotations

import multiprocessing
import os
import re
import signal
import stat
import sys
from collections.abc import Callable
from io import StringIO
from itertools import islice
from multiprocessing import resource_tracker
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from threading import Event, Lock, Timer, get_ident, main_thread
from time import monotonic
from typing import TextIO

from kotekomi_application.ingestion_execution import (
    FinishedEvent,
    IngestionProcessRequest,
    ParagraphEvent,
    ProcessEvent,
    ShutdownDiagnosticEvent,
    StoppedExecutionInput,
    TextEvent,
    WorkerExit,
)
from kotekomi_application.ingestion_inspection import ParagraphSnapshot
from kotekomi_application.ingestion_runs import Uuid4IngestionRunIdFactory
from pydantic import TypeAdapter

INTERRUPTED_EXIT_CODE = 130
_FRAME_LIMIT = 16 * 1024 * 1024
_EXIT_GRACE_SECONDS = 2.0
_SHUTDOWN_SAMPLE_SECONDS = 1.0
_SHUTDOWN_FRAME_LIMIT = 4096


_EVENT_ADAPTER: TypeAdapter[ProcessEvent] = TypeAdapter(ProcessEvent)


def _terminal_milestone(name: str) -> None:
    """Opt-in fixed metadata on inherited stderr, never on the progress pipe."""
    if os.environ.get("KOTEKOMI_POST_TERMINAL_MILESTONES") != "1":
        return
    try:
        # The private diagnostic run redirects stderr to a file. Never fill
        # an unconsumed pipe or write the optional trace into a terminal UI.
        if not stat.S_ISREG(os.fstat(2).st_mode):
            return
        os.write(2, f"INGESTION_TERMINAL {os.getpid()} {int(monotonic() * 1000)} {name}\n".encode())
    except OSError:
        pass


def send_event(connection: Connection, event: ProcessEvent) -> None:
    terminal = isinstance(event, FinishedEvent)
    if terminal:
        _terminal_milestone("worker_finished_send_attempt")
    payload = _EVENT_ADAPTER.dump_json(event)
    if len(payload) > _FRAME_LIMIT:
        raise ValueError("Ingestion progress frame exceeds its size limit.")
    connection.send_bytes(payload)
    if terminal:
        _terminal_milestone("worker_finished_send_returned")


def arm_post_terminal_diagnostic(
    connection: Connection,
    *,
    workflow_elapsed_ms: int,
    docling_cleanup_ms: int,
    docling_cleanup_succeeded: bool,
) -> None:
    """Sample Python wait state without delaying natural child shutdown.

    A bounded frame fits the otherwise idle owned pipe. The supervisor only
    reports it after reaping an abnormally exited child. A native GIL stall
    or interpreter finalization may prevent this optional sample entirely.
    """
    _terminal_milestone("worker_arm_attempt")
    terminal_time = monotonic()

    def safe_name(value: object) -> str:
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.<>-]{1,45}", value):
            return value
        return "unknown"

    def sample() -> None:
        _terminal_milestone("worker_callback_entered")
        try:
            # Documented CPython deadlock/debugging API; no frame locals are read.
            frames = sys._current_frames()  # pyright: ignore[reportPrivateUsage]
            main = main_thread().ident
            thread_ids = sorted(
                (key for key in frames if key != get_ident()), key=lambda key: key != main
            )
            stacks: list[str] = []
            for thread_id in thread_ids[:4]:
                frame = frames[thread_id]
                names: list[str] = []
                for _ in range(6):
                    module = safe_name(frame.f_globals.get("__name__"))
                    name = safe_name(frame.f_code.co_name)
                    names.append(f"{module}.{name}")
                    previous = frame.f_back
                    if previous is None:
                        break
                    frame = previous
                stacks.append(("main: " if thread_id == main else "thread: ") + " > ".join(names))
            event = ShutdownDiagnosticEvent(
                workflow_elapsed_ms=workflow_elapsed_ms,
                docling_cleanup_ms=docling_cleanup_ms,
                docling_cleanup_succeeded=docling_cleanup_succeeded,
                post_terminal_ms=int((monotonic() - terminal_time) * 1000),
                stacks=tuple(stacks),
            )
            payload = _EVENT_ADAPTER.dump_json(event)
            if len(payload) + 4 <= _SHUTDOWN_FRAME_LIMIT:
                _terminal_milestone("worker_sample_send_attempt")
                connection.send_bytes(payload)
                _terminal_milestone("worker_sample_send_returned")
            else:
                _terminal_milestone("worker_sample_over_limit")
        except (OSError, RuntimeError, ValueError):
            # Diagnostics never replace the actual observed worker exit.
            _terminal_milestone("worker_sample_error")

    timer = Timer(_SHUTDOWN_SAMPLE_SECONDS, sample)
    timer.daemon = True
    _terminal_milestone("worker_timer_start_attempt")
    try:
        timer.start()
        _terminal_milestone("worker_timer_started")
    except (OSError, RuntimeError):
        # A constrained worker need not be able to start a diagnostic thread.
        _terminal_milestone("worker_timer_start_error")


def _report_post_terminal_diagnostic(connection: Connection, err: TextIO) -> bool:
    """Read at most one bounded diagnostic after the owned child is reaped."""
    _terminal_milestone("parent_diagnostic_poll_attempt")
    try:
        if not connection.poll(0):
            _terminal_milestone("parent_diagnostic_poll_empty")
            return False
        _terminal_milestone("parent_diagnostic_poll_ready")
        event = _EVENT_ADAPTER.validate_json(connection.recv_bytes(_SHUTDOWN_FRAME_LIMIT - 4))
        if not isinstance(event, ShutdownDiagnosticEvent):
            _terminal_milestone("parent_diagnostic_read_other")
            return False
        _terminal_milestone("parent_diagnostic_read_sample")
        err.write(
            "Post-terminal worker diagnostic: "
            f"workflow_ms={event.workflow_elapsed_ms}; "
            f"docling_cleanup_ms={event.docling_cleanup_ms}; "
            f"docling_cleanup_succeeded={str(event.docling_cleanup_succeeded).lower()}; "
            f"post_terminal_ms={event.post_terminal_ms}; " + "; ".join(event.stacks) + "\n"
        )
        return bool(event.stacks)
    except EOFError:
        _terminal_milestone("parent_diagnostic_read_eof")
        return False
    except OSError:
        _terminal_milestone("parent_diagnostic_os_error")
        return False
    except ValueError:
        # Optional diagnostic parsing/output cannot replace reaping or finalization.
        _terminal_milestone("parent_diagnostic_invalid")
        return False


def _owned_child_wait_state(pid: int) -> str | None:
    """Best-effort Linux snapshot of the exact still-owned worker before TERM."""
    if sys.platform != "linux" or pid <= 0:
        return None
    proc = Path("/proc") / str(pid)

    def stat_fields(path: Path) -> list[str]:
        return path.read_text(encoding="ascii", errors="replace").rsplit(")", 1)[1].split()

    def safe_wait(path: Path, *, leader: bool) -> str:
        try:
            state = stat_fields(path / "stat")[0]
            if len(state) != 1 or state not in "RSDZTtXxKWPI":
                state = "unavailable"
        except (OSError, IndexError):
            state = "unavailable"
        try:
            channel = (path / "wchan").read_text(encoding="ascii", errors="replace").strip()
            if channel == "0" or re.fullmatch(r"[A-Za-z0-9_.]{1,80}", channel) is None:
                channel = "unavailable"
        except OSError:
            channel = "unavailable"
        return f"{'leader' if leader else 'thread'}:{state}/{channel}"

    try:
        initial = stat_fields(proc / "stat")
        # ppid and birth tick are stable while this child is unreaped. Never
        # enumerate another process's tasks, even if a stale PID were supplied.
        if int(initial[1]) != os.getpid():
            return None
        birth = initial[19]
        count = int(initial[17])
        samples = [safe_wait(proc / "task" / str(pid), leader=True)]
        try:
            with os.scandir(proc / "task") as entries:
                others = islice(
                    (
                        entry.name
                        for entry in entries
                        if entry.name.isascii()
                        and entry.name.isdecimal()
                        and entry.name != str(pid)
                    ),
                    7,
                )
                for tid in others:
                    samples.append(safe_wait(proc / "task" / tid, leader=False))
        except OSError:
            pass
        final = stat_fields(proc / "stat")
        if (final[1], final[19]) != (initial[1], birth):
            return None
        return f"threads={count}; " + "; ".join(samples)
    except (OSError, ValueError, IndexError):
        return None


def _report_worker_wait_state(wait_state: str | None, err: TextIO) -> None:
    if wait_state is not None:
        try:
            err.write("Post-terminal worker OS wait state: " + wait_state + "\n")
        except (OSError, ValueError):
            pass


class ProcessOutput(StringIO):
    def __init__(self, connection: Connection, *, is_error: bool = False) -> None:
        super().__init__()
        self.connection = connection
        self.is_error = is_error
        self.pending = ""

    def write(self, text: str) -> int:
        self.pending += text
        if self.is_error:
            complete, newline, pending = self.pending.rpartition("\n")
            if newline:
                self.pending = pending
                if complete:
                    send_event(self.connection, TextEvent(text=complete, is_error=True))
            return len(text)
        while "\n" in self.pending:
            line, self.pending = self.pending.split("\n", 1)
            if line:
                send_event(self.connection, TextEvent(text=line, is_error=self.is_error))
        return len(text)

    def flush(self) -> None:
        if self.pending:
            send_event(self.connection, TextEvent(text=self.pending, is_error=self.is_error))
            self.pending = ""


class IngestionWorkerStopped(RuntimeError):
    """The owned worker did not deliver its terminal protocol result."""

    worker_exit: WorkerExit | None = None


class IngestionProcess:
    def __init__(
        self,
        *,
        config_path: str,
        source_path: str,
        source_url: str,
        ledger_path: str,
        paragraph_ordinal: int | None,
        worker: Callable[[IngestionProcessRequest, Connection], None],
        on_stopped: Callable[[StoppedExecutionInput], None],
        inspection_requested: bool = True,
        named_source_context_requested: bool = False,
    ) -> None:
        # Bootstrap before Textual captures stderr: its capture stream reports
        # fileno() == -1, which Python's first resource-tracker spawn otherwise
        # tries to inherit. Subsequent worker launches reuse the tracker.
        resource_tracker.ensure_running()
        self.worker = worker
        self.on_stopped = on_stopped
        self.request = IngestionProcessRequest(
            config_path=config_path,
            source_path=source_path,
            source_url=source_url,
            ledger_path=str(Path(ledger_path).resolve()),
            ingestion_run_id=Uuid4IngestionRunIdFactory().new_ingestion_run_id(),
            paragraph_ordinal=paragraph_ordinal,
            inspection_requested=inspection_requested,
            named_source_context_requested=named_source_context_requested,
        )
        self.cancelled = Event()
        self.lock = Lock()
        self.process: BaseProcess | None = None
        self.group_id: int | None = None
        self.delivered_signals: set[int] = set()
        self.supervisor_signal: int | None = None

    def request_interruption(self, signal_number: int) -> None:
        """Signal-handler-safe notification; the run loop owns cleanup and persistence."""
        self.supervisor_signal = signal_number

    def _interrupted(self) -> bool:
        return self.cancelled.is_set() or self.supervisor_signal is not None

    def _interruption_code(self) -> int:
        return (
            128 + self.supervisor_signal
            if self.supervisor_signal is not None
            else INTERRUPTED_EXIT_CODE
        )

    def cancel(self) -> None:
        self.cancelled.set()
        with self.lock:
            # A model call cannot reliably handle a graceful interrupt. Stop the
            # entire owned group together before reaping its leader.
            self._signal(signal.SIGKILL)

    def _signal(self, sig: signal.Signals) -> bool:
        process = self.process
        if process is None or process.pid is None:
            return False
        if os.name == "posix":
            try:
                if self.group_id is None and os.getpgid(process.pid) == process.pid:
                    self.group_id = process.pid
                if self.group_id is not None:
                    os.killpg(self.group_id, sig)
                    self.delivered_signals.add(int(sig))
                    return True
            except ProcessLookupError:
                return False
        if process.is_alive():
            if sig == signal.SIGTERM:
                process.terminate()
            else:
                process.kill()
            self.delivered_signals.add(int(sig))
            return True
        return False

    def _reap(
        self, process: BaseProcess, *, terminal_or_eof: bool, terminal_observed: bool
    ) -> tuple[WorkerExit | None, str | None]:
        """Allow natural exit after protocol completion, then confirm owned cleanup."""
        with self.lock:
            if process.pid is None:
                self.process = None
                return None, None
            wait_state = None
            if terminal_or_eof:
                if terminal_observed:
                    _terminal_milestone("parent_wait_entered")
                deadline = monotonic() + _EXIT_GRACE_SECONDS
                while process.is_alive() and not self._interrupted() and monotonic() < deadline:
                    process.join(timeout=0.05)
            if process.is_alive() and not self._interrupted():
                if terminal_observed:
                    wait_state = _owned_child_wait_state(process.pid)
                self._signal(signal.SIGTERM)
                process.join(timeout=0.25)
            if process.is_alive():
                self._signal(signal.SIGKILL)
                process.join(timeout=0.25)
            # Do not confuse a wait deadline with an observed death.
            if process.is_alive() or process.exitcode is None:
                raise RuntimeError("Unable to reap the ingestion worker.")
            outcome = WorkerExit.from_reaped(
                process.exitcode,
                posix_signals=os.name == "posix",
                delivered_signals=frozenset(self.delivered_signals),
            )
            self.process = None
            process.close()
            if terminal_observed:
                _terminal_milestone("parent_reaped")
            return outcome, wait_state

    def run(
        self, publish: Callable[[ParagraphSnapshot], None], out: TextIO, err: TextIO
    ) -> FinishedEvent | int:
        context = multiprocessing.get_context("spawn")
        receive, send = context.Pipe(duplex=False)
        process = context.Process(target=self.worker, args=(self.request, send))
        terminal: FinishedEvent | None = None
        stopped: IngestionWorkerStopped | None = None
        try:
            with self.lock:
                if self._interrupted():
                    return self._interruption_code()
                self.process = process
                process.start()
            send.close()
            while not self._interrupted():
                if not receive.poll(0.05):
                    if not process.is_alive():
                        stopped = IngestionWorkerStopped(
                            "Ingestion worker exited without a terminal result."
                        )
                        raise stopped
                    continue
                event = _EVENT_ADAPTER.validate_json(receive.recv_bytes(_FRAME_LIMIT))
                if isinstance(event, ParagraphEvent):
                    snapshot_context = event.snapshot.context
                    if (
                        snapshot_context is not None
                        and snapshot_context.ingestion_run_id != self.request.ingestion_run_id
                    ):
                        raise RuntimeError(
                            "Ingestion worker snapshot belongs to another IngestionRun."
                        )
                    publish(event.snapshot)
                elif isinstance(event, TextEvent):
                    stream = err if event.is_error else out
                    stream.write(event.text + "\n")
                elif isinstance(event, ShutdownDiagnosticEvent):
                    raise RuntimeError("Worker shutdown diagnostic arrived before terminal result.")
                else:
                    failure = event.composition_failure
                    if (
                        failure is not None
                        and failure.ingestion_run_id != self.request.ingestion_run_id
                    ):
                        raise RuntimeError(
                            "Ingestion worker Composition failure belongs to another IngestionRun."
                        )
                    terminal = event
                    _terminal_milestone("parent_terminal_received")
                    break
        except KeyboardInterrupt:
            self.cancel()
        except (EOFError, OSError) as error:
            if not self._interrupted():
                stopped = IngestionWorkerStopped(
                    "Ingestion worker progress channel closed unexpectedly."
                )
                raise stopped from error
        finally:
            try:
                worker_exit, wait_state = self._reap(
                    process,
                    terminal_or_eof=terminal is not None or stopped is not None,
                    terminal_observed=terminal is not None,
                )
                if terminal is not None and worker_exit is not None and worker_exit.code != 0:
                    if not _report_post_terminal_diagnostic(receive, err):
                        _report_worker_wait_state(wait_state, err)
            finally:
                receive.close()
                send.close()
            abnormal_exit = worker_exit is not None and worker_exit.code != 0
            unexpected_exit = (
                worker_exit is not None
                and worker_exit.code != 0
                and not worker_exit.supervisor_terminated
            )
            interrupted = self._interrupted() and not unexpected_exit
            should_finalize = (
                terminal is None
                or abnormal_exit
                or (not terminal.admission_refused and (interrupted or terminal.code != 0))
            )
            if worker_exit is not None and should_finalize:
                self.on_stopped(
                    StoppedExecutionInput(
                        self.request.ingestion_run_id,
                        interrupted,
                        worker_exit,
                        self.supervisor_signal if interrupted else None,
                    )
                )
            if stopped is not None:
                stopped.worker_exit = worker_exit
        if interrupted:
            return self._interruption_code()
        if abnormal_exit:
            failure = IngestionWorkerStopped("Ingestion worker exited abnormally.")
            failure.worker_exit = worker_exit
            raise failure
        if terminal is None:
            raise RuntimeError("Ingestion worker exited without a terminal result.")
        return terminal
