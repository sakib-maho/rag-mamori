"""Partial writes, interruption and out-of-order updates on the reference system."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from conftest import failing

from mamori import documents
from mamori.adapters import Environment
from mamori.faults import Boundary, FaultController
from mamori.integrations import reference
from mamori.integrations.batches import batch_written, expect_batches
from mamori.integrations.reference import Defect, ReferenceAdapter
from mamori.models import Layer, ScenarioResult, Status
from mamori.runner import run_scenario
from mamori.scenarios import CORE_SCENARIOS, ScenarioId, ScenarioSpec

INTERRUPTED, OUT_OF_ORDER = ScenarioId.INTERRUPTED_UPDATE, ScenarioId.OUT_OF_ORDER_UPDATE
P = Layer.PHYSICAL


def run(factory: Any, scenario: ScenarioId, **kwargs: Any) -> ScenarioResult:
    return asyncio.run(run_scenario(factory, ScenarioSpec(scenario, **kwargs), deadline=10))


def test_core_scenarios_are_the_phase_one_contracts() -> None:
    assert [s.value for s in CORE_SCENARIOS] == [
        "failed-replacement",
        "failed-initial-ingestion",
        "delete-during-indexing",
    ]


@pytest.mark.parametrize("boundary", Boundary)
def test_interruption_with_eager_delete_loses_the_previous_revision(boundary: Boundary) -> None:
    result = run(reference.factory({Defect.EAGER_DELETE}), INTERRUPTED, boundary=boundary)
    assert (P, "previous-revision-retained") in failing(result)
    assert ("interrupted-update", "cancelled") in [
        (o.operation, o.outcome) for o in result.operations
    ]


@pytest.mark.parametrize("boundary", Boundary)
def test_late_write_brings_an_old_revision_back(boundary: Boundary) -> None:
    result = run(reference.factory({Defect.LATE_WRITE}), OUT_OF_ORDER, boundary=boundary)
    phases = {
        c.phase
        for c in result.checks
        if c.name == "other-revisions-absent" and c.status is Status.VIOLATION
    }
    assert phases == {
        "after-resume:commuting-allowance",
        "after-resubmission:commuting-allowance",
    }


def test_two_healthy_updates_that_finish_in_order_both_apply() -> None:
    """The newer update must not be rejected only because an older one finished meanwhile."""

    async def scenario() -> list[str]:
        seen: list[str] = []

        @asynccontextmanager
        async def factory(env: Environment) -> AsyncIterator[ReferenceAdapter]:
            adapter = ReferenceAdapter(env)
            started = {name: asyncio.Event() for name in ("older", "newer")}
            release = {name: asyncio.Event() for name in ("older", "newer")}

            async def reach(boundary: Boundary) -> None:
                task = asyncio.current_task()
                if boundary is Boundary.EMBED and task is not None:
                    started[task.get_name()].set()
                    await release[task.get_name()].wait()

            env.faults.reach = reach  # type: ignore[method-assign]
            tasks = {}
            for name, document in (
                ("older", documents.COMMUTING_V1),
                ("newer", documents.COMMUTING_V2),
            ):
                tasks[name] = asyncio.create_task(adapter.ingest(document), name=name)
                await started[name].wait()
            for name, task in tasks.items():
                release[name].set()
                await task
            seen.extend(c.chunk_id for c in await adapter.inventory())
            adapter.close()
            raise ConnectionError
            yield adapter

        await run_scenario(factory, ScenarioSpec(INTERRUPTED))
        return seen

    chunks = asyncio.run(scenario())
    assert len(chunks) == len(documents.COMMUTING_V2.sections)
    assert all("/2025/" in chunk for chunk in chunks)


def test_partial_write_leaves_only_part_of_the_document_in_the_index() -> None:
    result = run(
        reference.factory({Defect.UNSTABLE_IDS}),
        ScenarioId.FAILED_INITIAL_INGESTION,
        boundary=Boundary.PARTIAL_WRITE,
    )
    left = next(c for c in result.checks if c.name == "uncommitted-revision-absent")
    assert 0 < int(left.observed) < len(documents.COMMUTING_V2.sections)
    assert (P, "no-duplicate-chunks") in failing(result)


def test_ignored_interruption_is_incomplete() -> None:
    class Adapter(ReferenceAdapter):
        async def ingest(self, document: documents.SourceDocument) -> None:
            try:
                await super().ingest(document)
            except asyncio.CancelledError:
                return

    @asynccontextmanager
    async def factory(env: Environment) -> AsyncIterator[ReferenceAdapter]:
        adapter = Adapter(env)
        yield adapter
        adapter.close()

    result = run(factory, INTERRUPTED)
    assert result.status is Status.INCOMPLETE
    assert [r.code for r in result.incomplete_reasons] == ["interruption-not-effective"]


@pytest.mark.parametrize(("items", "batch_size", "expected"), [(3, 1, 2), (3, 2, 1), (2, 2, 0)])
def test_partial_write_is_signalled_only_between_batches(
    items: int, batch_size: int, expected: int
) -> None:
    async def write() -> int:
        reached = 0

        class Faults(FaultController):
            async def reach(self, boundary: Boundary) -> None:
                nonlocal reached
                assert boundary is Boundary.PARTIAL_WRITE
                reached += 1

        with expect_batches(items, batch_size):
            for _ in range(0, items, batch_size):
                await batch_written(Faults())
        return reached

    assert asyncio.run(write()) == expected
