"""Execution boundary DTOs and ingestion lifecycle decisions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from kotekomi_domain import (
    IngestionFailureCode,
    IngestionFailureStage,
    IngestionRun,
    IngestionRunStatus,
)
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.ingestion_inspection import ParagraphSnapshot
from kotekomi_application.ingestion_runs import (
    CompleteIngestionRunErrorInput,
    IngestionRunClock,
    IngestionRunRepository,
    complete_ingestion_run_as_error,
)


class ProcessRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class IngestionProcessRequest(ProcessRecord):
    config_path: str
    source_path: str
    source_url: str
    ledger_path: str
    ingestion_run_id: str
    paragraph_ordinal: int | None
    inspection_requested: bool = True
    named_source_context_requested: bool = False


class ParagraphEvent(ProcessRecord):
    kind: Literal["paragraph"] = "paragraph"
    snapshot: ParagraphSnapshot


class TextEvent(ProcessRecord):
    kind: Literal["text"] = "text"
    text: str
    is_error: bool


class CompositionFailure(ProcessRecord):
    """Typed fact that Composition raised after the Source was captured."""

    ingestion_run_id: str
    diagnostic: str


class FinishedEvent(ProcessRecord):
    kind: Literal["finished"] = "finished"
    code: int
    composition_failure: CompositionFailure | None = None
    admission_refused: bool = Field(default=False, exclude_if=lambda refused: not refused)

    @model_validator(mode="after")
    def validate_run_outcome(self) -> FinishedEvent:
        if self.admission_refused and self.code == 0:
            raise ValueError("Ingestion admission refusal requires a failed exit code.")
        if self.composition_failure is not None and self.code != 0:
            raise ValueError("A Composition failure preserves the successful ingestion exit code.")
        return self


class ShutdownDiagnosticEvent(ProcessRecord):
    """Bounded worker-local stack names sampled after the terminal event."""

    kind: Literal["shutdown_diagnostic"] = "shutdown_diagnostic"
    workflow_elapsed_ms: Annotated[int, Field(ge=0)]
    docling_cleanup_ms: Annotated[int, Field(ge=0)]
    docling_cleanup_succeeded: bool
    post_terminal_ms: Annotated[int, Field(ge=0)]
    stacks: Annotated[
        tuple[Annotated[str, Field(max_length=600, pattern=r"^[A-Za-z0-9_.<>: >-]+$")], ...],
        Field(max_length=4),
    ]


ProcessEvent = Annotated[
    ParagraphEvent | TextEvent | FinishedEvent | ShutdownDiagnosticEvent,
    Field(discriminator="kind"),
]


@dataclass(frozen=True)
class AssignedIngestionRunIdFactory:
    record_id: str

    def new_ingestion_run_id(self) -> str:
        return self.record_id


@dataclass(frozen=True)
class WorkerExit:
    """Observed operating-system outcome of a reaped child."""

    code: int
    signal: int | None = None
    supervisor_terminated: bool = False

    def __post_init__(self) -> None:
        if self.signal is not None and (self.signal <= 0 or self.code != -self.signal):
            raise ValueError("Worker exit signal must match its raw negative exit code.")

    @classmethod
    def from_reaped(
        cls, code: int, *, posix_signals: bool, delivered_signals: frozenset[int]
    ) -> WorkerExit:
        observed_signal = -code if posix_signals and code < 0 else None
        # A signal sent to the process group is not proof that it killed the
        # leader. A different raw signal (or a normal POSIX exit) is independent.
        terminated = (
            observed_signal in delivered_signals if posix_signals else bool(delivered_signals)
        )
        return cls(code, observed_signal, terminated)

    @property
    def diagnostic(self) -> str:
        message = f"worker exit code {self.code}"
        if self.signal is not None:
            message += f" (signal {self.signal})"
        if self.supervisor_terminated:
            message += " after supervisor cleanup"
        return message

    @property
    def cli_code(self) -> int:
        if self.signal is not None:
            return 128 + self.signal
        return self.code if 0 < self.code <= 255 else 1


@dataclass(frozen=True)
class StoppedExecutionInput:
    ingestion_run_id: str
    interrupted: bool
    worker_exit: WorkerExit | None = None
    supervisor_signal: int | None = None


@dataclass(frozen=True)
class StoppedExecutionResult:
    disposition: Literal["not_started", "already_terminal", "closed_error"]
    run: IngestionRun | None


def finalize_ingestion_execution(
    input: StoppedExecutionInput, ledger: IngestionRunRepository, clock: IngestionRunClock
) -> StoppedExecutionResult:
    run = ledger.get_ingestion_run(input.ingestion_run_id)
    if run is None:
        return StoppedExecutionResult("not_started", None)
    if run.status is not IngestionRunStatus.RUNNING:
        return StoppedExecutionResult("already_terminal", run)
    if input.worker_exit is None:
        raise ValueError("Closing a running IngestionRun requires an observed reaped worker exit.")
    message = (
        "Ingestion interrupted by the user."
        if input.interrupted
        else "The ingestion worker stopped unexpectedly."
    )
    if input.supervisor_signal is not None:
        if not input.interrupted:
            raise ValueError("A supervisor signal must be an explicit interruption.")
        message = f"Ingestion interrupted by supervisor signal {input.supervisor_signal}."
    message = f"{message} Observed {input.worker_exit.diagnostic}."
    result = complete_ingestion_run_as_error(
        CompleteIngestionRunErrorInput(
            ingestion_run_id=run.id,
            failure_stage=IngestionFailureStage.INTERRUPTION
            if input.interrupted
            else IngestionFailureStage.AUTOMATIC_EXTRACTION,
            failure_code=IngestionFailureCode.USER_INTERRUPTED
            if input.interrupted
            else IngestionFailureCode.AUTOMATIC_EXTRACTION_FAILED,
            safe_failure_message=message,
        ),
        ledger,
        clock,
    )
    return StoppedExecutionResult("closed_error", result)
