"""Structured results. Nothing in this module may carry document text or exception messages."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum


class Status(StrEnum):
    PASS = "pass"
    VIOLATION = "violation"
    INCOMPLETE = "incomplete"


class Layer(StrEnum):
    """Where an observation was made. Physical and retrieval evidence are never merged."""

    PHYSICAL = "physical"
    RETRIEVAL = "retrieval"
    MANIFEST = "manifest"
    AVAILABILITY = "availability"


@dataclass(frozen=True)
class CheckResult:
    name: str
    layer: Layer
    status: Status
    expected: str
    observed: str
    mandatory: bool = True
    phase: str = ""


@dataclass(frozen=True)
class FaultReceipt:
    """Evidence of what a planned fault actually did."""

    operation: str
    boundary: str
    action: str
    occurrence: int
    hits: int
    fired: bool
    released: bool


@dataclass(frozen=True)
class OperationOutcome:
    """How one lifecycle operation ended. Only the exception's class name is kept."""

    operation: str
    outcome: str
    error_type: str | None = None


@dataclass(frozen=True)
class IncompleteReason:
    code: str
    detail: str | None = None


@dataclass(frozen=True)
class ScenarioResult:
    scenario: str
    title: str
    status: Status
    spec: dict[str, object]
    schedule: tuple[dict[str, object], ...]
    checks: tuple[CheckResult, ...] = ()
    faults: tuple[FaultReceipt, ...] = ()
    operations: tuple[OperationOutcome, ...] = ()
    incomplete_reasons: tuple[IncompleteReason, ...] = ()


@dataclass(frozen=True)
class RunReport:
    adapter: str
    options: dict[str, str]
    capabilities: tuple[str, ...]
    fault_boundaries: tuple[str, ...]
    dependencies: dict[str, str]
    versions_verified: bool | None
    notes: tuple[str, ...]
    results: tuple[ScenarioResult, ...]
    environment: dict[str, str] = field(default_factory=dict)
    isolation: str = "unknown"
    """verified: the adapter proved it owns the target. declared: only described it as isolated.
    refused: the target was rejected. unknown: the adapter never started."""

    @property
    def status(self) -> Status:
        return combine(result.status for result in self.results)


def combine(statuses: Iterable[Status]) -> Status:
    """Incomplete outranks violation, which outranks pass. No evidence is incomplete."""
    found = set(statuses)
    if not found or Status.INCOMPLETE in found:
        return Status.INCOMPLETE
    return Status.VIOLATION if Status.VIOLATION in found else Status.PASS


def exit_code(status: Status) -> int:
    return {Status.PASS: 0, Status.VIOLATION: 1, Status.INCOMPLETE: 2}[status]
