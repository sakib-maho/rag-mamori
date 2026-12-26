"""The runner must never turn missing evidence into success, and must always clean up."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from mamori import documents
from mamori.adapters import AdapterDescription, Capability, Environment, ObservedChunk, Target
from mamori.faults import Boundary
from mamori.integrations.reference import ReferenceAdapter
from mamori.models import ScenarioResult, Status
from mamori.policy import ConsistencyPolicy, ReplacementGuarantee
from mamori.runner import run_scenario
from mamori.scenarios import ScenarioId, ScenarioSpec

A, B, C = (
    ScenarioId.FAILED_REPLACEMENT,
    ScenarioId.FAILED_INITIAL_INGESTION,
    ScenarioId.DELETE_DURING_INDEXING,
)


def wrap(cls: type[ReferenceAdapter], seen: list[Environment] | None = None) -> Any:
    @asynccontextmanager
    async def factory(env: Environment) -> AsyncIterator[ReferenceAdapter]:
        if seen is not None:
            seen.append(env)
        adapter = cls(env)
        try:
            yield adapter
        finally:
            adapter.close()

    return factory


def redescribe(change: Callable[[AdapterDescription], AdapterDescription]) -> Any:
    class Adapter(ReferenceAdapter):
        def describe(self) -> AdapterDescription:
            return change(super().describe())

    return wrap(Adapter)


def run(factory: Any, scenario: ScenarioId = B, deadline: float = 10, **kw: Any) -> ScenarioResult:
    return asyncio.run(run_scenario(factory, ScenarioSpec(scenario, **kw), deadline=deadline))


def codes(result: ScenarioResult) -> list[str]:
    return [reason.code for reason in result.incomplete_reasons]


@pytest.mark.parametrize(
    ("scenario", "missing"),
    [
        (A, Capability.REPLACE),
        (B, Capability.INVENTORY),
        (B, Capability.RETRIEVE),
        (C, Capability.DELETE),
        (C, Capability.MANIFEST),
    ],
)
def test_unsupported_capability_is_incomplete(scenario: ScenarioId, missing: Capability) -> None:
    result = run(
        redescribe(lambda d: dataclasses.replace(d, capabilities=d.capabilities - {missing})),
        scenario,
    )
    assert result.status is Status.INCOMPLETE
    assert [(r.code, r.detail) for r in result.incomplete_reasons] == [
        ("unsupported-capability", missing.value)
    ]
    assert result.operations == ()


def test_explicit_policy_needs_an_availability_signal() -> None:
    factory = redescribe(
        lambda d: dataclasses.replace(d, capabilities=d.capabilities - {Capability.AVAILABILITY})
    )
    policy = ConsistencyPolicy(ReplacementGuarantee.EXPLICIT_UNAVAILABILITY)
    assert codes(run(factory, A, policy=policy)) == ["unsupported-capability"]
    assert run(factory, A).status is Status.PASS


def test_declared_but_unimplemented_capability_is_incomplete() -> None:
    class Adapter(ReferenceAdapter):
        delete = None  # type: ignore[assignment]

    assert codes(run(wrap(Adapter), C)) == ["unsupported-capability"]


def test_uninstrumented_boundary_is_incomplete() -> None:
    factory = redescribe(lambda d: dataclasses.replace(d, boundaries=frozenset({Boundary.COMMIT})))
    assert codes(run(factory, B)) == ["unsupported-boundary"]


@pytest.mark.parametrize("scenario", ScenarioId)
def test_fault_that_never_fires_is_incomplete(scenario: ScenarioId) -> None:
    result = run(redescribe(lambda d: d), scenario, occurrence=99)
    assert result.status is Status.INCOMPLETE
    assert "fault-not-fired" in codes(result)
    assert not result.faults[0].fired


def test_swallowed_fault_is_incomplete() -> None:
    class Adapter(ReferenceAdapter):
        async def ingest(self, document: documents.SourceDocument) -> None:
            try:
                await super().ingest(document)
            except Exception:
                return

    assert "failure-not-surfaced" in codes(run(wrap(Adapter), B))


def test_unexpected_error_is_incomplete_and_its_message_is_not_reported() -> None:
    class Adapter(ReferenceAdapter):
        async def retrieve(self, query: str, top_k: int) -> Sequence[ObservedChunk]:
            raise RuntimeError("password=hunter2")

    result = run(wrap(Adapter))
    assert result.status is Status.INCOMPLETE
    assert [(r.code, r.detail) for r in result.incomplete_reasons] == [
        ("unexpected-error", "RuntimeError")
    ]
    assert "hunter2" not in repr(result)


def test_baseline_failure_is_incomplete_rather_than_a_violation() -> None:
    class Adapter(ReferenceAdapter):
        async def inventory(self) -> Sequence[ObservedChunk]:
            return ()

    assert codes(run(wrap(Adapter), A)) == ["baseline-not-established"]


def test_index_that_already_holds_data_is_refused_untouched() -> None:
    calls: list[str] = []

    class Adapter(ReferenceAdapter):
        async def inventory(self) -> Sequence[ObservedChunk]:
            return (ObservedChunk("1", "existing"),)

        async def ingest(self, document: documents.SourceDocument) -> None:
            calls.append("ingest")

        async def delete(self, document_id: str) -> None:
            calls.append("delete")

    assert codes(run(wrap(Adapter), C)) == ["existing-data-refused"]
    assert calls == []


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://vectors.example.com",
        "http://10.0.0.5:6333",
        "http://127.0.0.1.example.com",
        "postgresql://user:pw@db.internal/prod",
        "http://localhost@evil.example.com",
        "http://admin:pw@localhost:6333",
        "not a url",
        "",
    ],
)
def test_non_loopback_endpoint_is_refused(endpoint: str) -> None:
    result = run(
        redescribe(
            lambda d: dataclasses.replace(
                d, target=dataclasses.replace(d.target, endpoint=endpoint, path=None)
            )
        )
    )
    assert codes(result) == ["unsafe-target"]
    assert not endpoint or endpoint not in repr(result)


@pytest.mark.parametrize(
    "endpoint", ["http://localhost:6333", "http://[::1]:80", "tcp://127.0.0.1"]
)
def test_loopback_endpoint_is_allowed(endpoint: str) -> None:
    factory = redescribe(
        lambda d: dataclasses.replace(d, target=Target(d.target.collection, endpoint))
    )
    assert run(factory).status is Status.PASS


def test_shared_collection_name_and_outside_path_are_refused() -> None:
    shared = redescribe(lambda d: dataclasses.replace(d, target=Target("company-documents")))
    outside = redescribe(
        lambda d: dataclasses.replace(d, target=Target(d.target.collection, path=Path.home()))
    )
    assert codes(run(shared)) == ["unsafe-target"]
    assert codes(run(outside)) == ["unsafe-target"]


def test_deadline_is_incomplete_and_cleans_up() -> None:
    seen: list[Environment] = []

    class Adapter(ReferenceAdapter):
        async def delete(self, document_id: str) -> None:
            await asyncio.Event().wait()

    result = run(wrap(Adapter, seen), C, deadline=0.2)
    assert codes(result) == ["deadline-exceeded"]
    assert not seen[0].directory.exists()


def test_adapter_timeout_is_not_mistaken_for_our_deadline() -> None:
    class Adapter(ReferenceAdapter):
        async def retrieve(self, query: str, top_k: int) -> Sequence[ObservedChunk]:
            raise TimeoutError

    assert codes(run(wrap(Adapter))) == ["unexpected-error"]


def test_cleanup_failure_is_incomplete() -> None:
    @asynccontextmanager
    async def factory(env: Environment) -> AsyncIterator[ReferenceAdapter]:
        adapter = ReferenceAdapter(env)
        yield adapter
        adapter.close()
        raise OSError("secret path")

    result = run(factory)
    assert codes(result) == ["cleanup-failed"]
    assert "secret" not in repr(result)


def test_failure_to_start_the_adapter_is_incomplete() -> None:
    @asynccontextmanager
    async def factory(env: Environment) -> AsyncIterator[ReferenceAdapter]:
        raise ConnectionError("dsn")
        yield ReferenceAdapter(env)

    assert codes(run(factory)) == ["unexpected-error"]


def test_cancellation_while_paused_releases_resources_and_propagates() -> None:
    async def scenario() -> tuple[bool, bool, int]:
        seen: list[Environment] = []
        closed: list[bool] = []
        paused = asyncio.Event()

        class Adapter(ReferenceAdapter):
            async def delete(self, document_id: str) -> None:
                paused.set()
                await asyncio.Event().wait()

            def close(self) -> None:
                closed.append(True)
                super().close()

        task = asyncio.create_task(run_scenario(wrap(Adapter, seen), ScenarioSpec(C)))
        await paused.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        leftover = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        return seen[0].directory.exists(), bool(closed), len(leftover)

    assert asyncio.run(scenario()) == (False, True, 0)


def test_hooks_are_inert_once_the_scenario_has_ended() -> None:
    async def scenario() -> None:
        seen: list[Environment] = []
        spec = ScenarioSpec(B, occurrence=99)
        await run_scenario(wrap(ReferenceAdapter, seen), spec)
        faults = seen[0].faults
        with faults.operation("failed-ingest"):
            for _ in range(200):
                await faults.reach(Boundary.EMBED)

    asyncio.run(scenario())
