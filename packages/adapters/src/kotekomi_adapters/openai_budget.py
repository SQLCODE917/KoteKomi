"""Per-experiment GPT-5.4 mini standard-rate accounting in hundredths of a microdollar."""

from dataclasses import dataclass
from typing import Literal

from kotekomi_application import ModelRuntimeResponseError

ONE_DOLLAR = 100_000_000
type OpenAIProviderPhase = Literal["readiness", "token counting", "generation"]


@dataclass(frozen=True)
class OpenAIProviderFailure:
    phase: OpenAIProviderPhase
    category: str


def _price(inputs: int, outputs: int) -> int:
    # Count even cached inputs at the full rate. No tools or priority processing.
    return inputs * 75 + outputs * 450


@dataclass
class OpenAIExperimentBudget:
    """Share across all runtimes of a single serial experiment. Fail closed on interruption."""

    limit: int = ONE_DOLLAR
    input_tokens: int = 0
    output_tokens: int = 0
    completed: int = 0
    reserved: int = 0
    stopped: bool = False
    failure: str | None = None
    provider_failure: OpenAIProviderFailure | None = None

    def __post_init__(self) -> None:
        if not 0 < self.limit <= ONE_DOLLAR:
            raise ValueError("Experiment requires a positive budget up to one dollar.")

    @property
    def committed(self) -> int:
        return _price(self.input_tokens, self.output_tokens) + self.reserved

    def reserve(self, inputs: int, maximum_outputs: int) -> None:
        amount = _price(inputs, maximum_outputs)
        if self.stopped or self.reserved or self.committed + amount > self.limit:
            self.stopped = True
            raise ModelRuntimeResponseError("OpenAI experiment stopped before generation.")
        self.reserved = amount

    def settle(self, inputs: int, outputs: int) -> None:
        reserved, self.reserved = self.reserved, 0
        self.input_tokens += inputs
        self.output_tokens += outputs
        self.completed += 1
        if _price(inputs, outputs) > reserved:
            self.stopped = True
            raise ModelRuntimeResponseError("OpenAI usage exceeded its reservation.")
