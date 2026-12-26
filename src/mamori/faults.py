"""Deterministic fault controller.

An adapter calls ``await faults.reach(boundary)`` from inside the component it instruments. The
controller then does nothing, raises, or blocks on an event. Nothing depends on elapsed time.

The controller belongs to one event loop. Calls from worker threads are not supported.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum

from mamori.models import FaultReceipt

_operation: ContextVar[str | None] = ContextVar("mamori_operation", default=None)


class Boundary(StrEnum):
    """Points in an ingest that an adapter can instrument."""

    EMBED = "embed"
    """Chunks are ready and embedding was requested. No new vector is in the index yet."""

    PARTIAL_WRITE = "partial-write"
    """At least one batch was handed to the index and at least one is still to come."""

    COMMIT = "commit"
    """The index write was issued or staged. The document manifest is not updated yet."""


class FaultAction(StrEnum):
    FAIL = "fail"
    PAUSE = "pause"


class InjectedFault(Exception):
    """Raised by the controller. Carries no message so there is nothing to leak."""


@dataclass(frozen=True)
class FaultSpec:
    operation: str
    boundary: Boundary
    action: FaultAction
    occurrence: int = 1

    def __post_init__(self) -> None:
        if self.occurrence < 1:
            raise ValueError("occurrence must be at least 1")


class ArmedFault:
    def __init__(self, spec: FaultSpec) -> None:
        self.spec = spec
        self.hits = 0
        self.fired = False
        self.reached = asyncio.Event()
        self._resume = asyncio.Event()

    def resume(self) -> None:
        self._resume.set()

    async def hit(self) -> None:
        self.hits += 1
        if self.hits != self.spec.occurrence:
            return
        self.fired = True
        self.reached.set()
        if self.spec.action is FaultAction.FAIL:
            raise InjectedFault
        await self._resume.wait()

    def receipt(self) -> FaultReceipt:
        return FaultReceipt(
            operation=self.spec.operation,
            boundary=self.spec.boundary,
            action=self.spec.action,
            occurrence=self.spec.occurrence,
            hits=self.hits,
            fired=self.fired,
            released=self._resume.is_set(),
        )


class FaultController:
    def __init__(self) -> None:
        self._armed: list[ArmedFault] = []
        self._closed = False

    def arm(self, spec: FaultSpec) -> ArmedFault:
        fault = ArmedFault(spec)
        self._armed.append(fault)
        return fault

    @contextmanager
    def operation(self, label: str) -> Iterator[None]:
        """Label the current task, and tasks it creates, so faults hit only their target."""
        token = _operation.set(label)
        try:
            yield
        finally:
            _operation.reset(token)

    async def reach(self, boundary: Boundary) -> None:
        if self._closed:
            return
        for fault in self._armed:
            if fault.spec.operation == _operation.get() and fault.spec.boundary is boundary:
                await fault.hit()

    def close(self) -> None:
        """Release anything still paused and turn every later hook call into a no-op."""
        self._closed = True
        for fault in self._armed:
            fault.resume()

    def receipts(self) -> tuple[FaultReceipt, ...]:
        return tuple(fault.receipt() for fault in self._armed)
