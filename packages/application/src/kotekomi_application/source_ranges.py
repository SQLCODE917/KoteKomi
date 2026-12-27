"""Production ownership of one source-exact half-open range."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Self, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SourceRange(BaseModel):
    """One source-exact half-open range bound to its own text."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(gt=0)]
    text: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.end - self.start != len(self.text):
            raise ValueError("Source range does not match its text length.")
        return self


def whitespace_separated_ranges(
    source: str, ranges: tuple[SourceRange, ...], *, origin: int = 0
) -> bool:
    """Check that no substantive source characters were omitted between exact ranges."""
    return all(
        left.end <= right.start and not source[left.end - origin : right.start - origin].strip()
        for left, right in zip(ranges, ranges[1:], strict=False)
    )


def map_source_range_fields(
    model: BaseModel, transform: Callable[[SourceRange], SourceRange]
) -> dict[str, object]:
    """Map only typed SourceRange leaves, retaining every other contract field."""

    def project(value: object) -> object:
        if isinstance(value, SourceRange):
            return transform(value)
        if isinstance(value, BaseModel):
            return map_source_range_fields(value, transform)
        if isinstance(value, tuple):
            return tuple(project(item) for item in cast(tuple[object, ...], value))
        return value

    return {name: project(cast(object, getattr(model, name))) for name in type(model).model_fields}
