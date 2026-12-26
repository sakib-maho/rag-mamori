from __future__ import annotations

import asyncio

import pytest

from mamori.faults import Boundary, FaultAction, FaultController, FaultSpec, InjectedFault


def spec(action: FaultAction, occurrence: int = 1) -> FaultSpec:
    return FaultSpec("target", Boundary.EMBED, action, occurrence)


def test_fail_fires_once_at_the_requested_occurrence_only() -> None:
    async def run() -> tuple[list[bool], int]:
        faults = FaultController()
        armed = faults.arm(spec(FaultAction.FAIL, 2))
        raised = []
        with faults.operation("target"):
            for _ in range(3):
                try:
                    await faults.reach(Boundary.EMBED)
                    raised.append(False)
                except InjectedFault:
                    raised.append(True)
        return raised, armed.hits

    assert asyncio.run(run()) == ([False, True, False], 3)


def test_other_operations_and_boundaries_do_not_trigger_the_fault() -> None:
    async def run() -> bool:
        faults = FaultController()
        armed = faults.arm(spec(FaultAction.FAIL))
        await faults.reach(Boundary.EMBED)
        with faults.operation("other"):
            await faults.reach(Boundary.EMBED)
        with faults.operation("target"):
            await faults.reach(Boundary.COMMIT)
        return armed.receipt().fired

    assert asyncio.run(run()) is False


def test_operation_label_follows_child_tasks() -> None:
    async def run() -> None:
        faults = FaultController()
        faults.arm(spec(FaultAction.FAIL))
        with faults.operation("target"):
            await asyncio.gather(faults.reach(Boundary.EMBED))

    with pytest.raises(InjectedFault):
        asyncio.run(run())


def test_pause_holds_the_operation_until_resumed() -> None:
    async def run() -> list[str]:
        faults = FaultController()
        armed = faults.arm(spec(FaultAction.PAUSE))
        events: list[str] = []

        async def operation() -> None:
            with faults.operation("target"):
                await faults.reach(Boundary.EMBED)
                events.append("resumed")

        async with asyncio.TaskGroup() as group:
            group.create_task(operation())
            await armed.reached.wait()
            events.append("paused")
            armed.resume()
        assert armed.receipt().released
        return events

    assert asyncio.run(run()) == ["paused", "resumed"]


def test_close_releases_paused_operations_and_disables_hooks() -> None:
    async def run() -> None:
        faults = FaultController()
        paused = faults.arm(spec(FaultAction.PAUSE))
        faults.arm(FaultSpec("late", Boundary.EMBED, FaultAction.FAIL))

        async def operation() -> None:
            with faults.operation("target"):
                await faults.reach(Boundary.EMBED)

        async with asyncio.TaskGroup() as group:
            group.create_task(operation())
            await paused.reached.wait()
            faults.close()
        with faults.operation("late"):
            await faults.reach(Boundary.EMBED)

    asyncio.run(run())


def test_occurrence_must_be_positive() -> None:
    with pytest.raises(ValueError, match="occurrence"):
        spec(FaultAction.FAIL, 0)
