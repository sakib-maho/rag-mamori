"""Lets an instrumented store signal ``PARTIAL_WRITE`` only while more batches are coming."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from math import ceil

from mamori.faults import Boundary, FaultController

_pending: ContextVar[list[int] | None] = ContextVar("mamori_pending_batches", default=None)


@contextmanager
def expect_batches(items: int, batch_size: int) -> Iterator[None]:
    """Announce one write of ``items`` in batches. Concurrent writes are counted separately."""
    token = _pending.set([ceil(items / batch_size)])
    try:
        yield
    finally:
        _pending.reset(token)


async def batch_written(faults: FaultController) -> None:
    """Call after a batch has been acknowledged by the index."""
    pending = _pending.get()
    if pending is None:
        return
    pending[0] -= 1
    if pending[0] > 0:
        await faults.reach(Boundary.PARTIAL_WRITE)
