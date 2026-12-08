"""The result of a paginated service query."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ResultPage[T]:
    """One page of ``items`` and how many records match across all pages."""

    items: list[T]
    total: int
