"""Executes schedules against an adapter and records evidence."""

from __future__ import annotations

import asyncio
import platform
from collections.abc import Coroutine, Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import replace
from importlib import metadata
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from mamori import __version__, documents
from mamori.adapters import (
    AdapterDescription,
    AdapterFactory,
    AvailabilityAdapter,
    Capability,
    DeletionAdapter,
    Environment,
    IngestionAdapter,
    InventoryAdapter,
    ManifestAdapter,
    OwnershipAdapter,
    RetrievalAdapter,
    discover,
)
from mamori.documents import SourceDocument
from mamori.faults import ArmedFault, FaultController
from mamori.models import (
    CheckResult,
    IncompleteReason,
    OperationOutcome,
    RunReport,
    ScenarioResult,
    Status,
    combine,
)
from mamori.oracle import Observation, Oracle
from mamori.redaction import Redactor
from mamori.safety import is_isolated
from mamori.scenarios import (
    TITLES,
    Action,
    ActionKind,
    Expectation,
    ScenarioSpec,
    build_schedule,
    required_capabilities,
)

DEFAULT_DEADLINE = 30.0
CLEANUP_DEADLINE = 5.0


class _Stop(Exception):
    """The scenario cannot be verified any further."""

    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code)
        self.reason = IncompleteReason(code, detail)


class _Session:
    def __init__(self, spec: ScenarioSpec, faults: FaultController) -> None:
        self.spec = spec
        self.faults = faults
        self.secrets = Redactor()
        self.isolation = "unknown"
        self.schedule = build_schedule(spec)
        self.oracle = Oracle(documents.CORPUS)
        self.checks: list[CheckResult] = []
        self.operations: list[OperationOutcome] = []
        self.reasons: list[IncompleteReason] = []
        self.description: AdapterDescription | None = None
        self.capabilities: frozenset[Capability] = frozenset()
        self._paused: tuple[ArmedFault, asyncio.Task[str | None]] | None = None

    async def execute(self, adapter: IngestionAdapter, env: Environment) -> None:
        async with asyncio.TaskGroup() as group:
            try:
                await self._preflight(adapter, env)
                for action in self.schedule:
                    await self._perform(action, adapter, group)
            except _Stop as stop:
                self.reasons.append(stop.reason)
            except Exception as exc:
                self.fail("unexpected-error", exc)
            finally:
                if self._paused is not None:
                    self._paused[1].cancel()

    def fail(self, code: str, error: BaseException) -> None:
        self.reasons.append(IncompleteReason(code, self.secrets.error_type(error)))

    async def _verify_ownership(self, adapter: IngestionAdapter) -> None:
        if isinstance(adapter, OwnershipAdapter):
            if not await adapter.verify_ownership():
                self.isolation = "refused"
                raise _Stop("ownership-not-proven")
            self.isolation = "verified"

    async def _preflight(self, adapter: IngestionAdapter, env: Environment) -> None:
        self.description = description = adapter.describe()
        if not is_isolated(description.target, env):
            self.isolation = "refused"
            raise _Stop("unsafe-target")
        self.isolation = "declared"
        await self._verify_ownership(adapter)
        self.capabilities = discover(adapter)
        missing = required_capabilities(self.spec) - self.capabilities
        if missing:
            raise _Stop("unsupported-capability", ",".join(sorted(missing)))
        if self.spec.boundary not in description.boundaries:
            raise _Stop("unsupported-boundary", self.spec.boundary)
        assert isinstance(adapter, InventoryAdapter)  # noqa: S101 - established by discover()
        if await adapter.inventory():
            self.isolation = "refused"
            raise _Stop("existing-data-refused")

    async def _perform(
        self, action: Action, adapter: IngestionAdapter, group: asyncio.TaskGroup
    ) -> None:
        document = documents.find(action.document_id, action.revision)
        match action.action:
            case ActionKind.INGEST:
                self._require_success(await self._attempt(action, adapter.ingest(document)))
            case ActionKind.DELETE:
                assert isinstance(adapter, DeletionAdapter)  # noqa: S101
                await self._verify_ownership(adapter)
                self._require_success(
                    await self._attempt(action, adapter.delete(document.document_id))
                )
            case ActionKind.INGEST_WITH_FAILURE:
                fault = self._arm(action)
                error = await self._attempt(action, adapter.ingest(document))
                if not fault.fired:
                    self._require_success(error)
                    raise _Stop("fault-not-fired")
                if error is None:
                    raise _Stop("failure-not-surfaced")
            case ActionKind.START_PAUSED:
                fault = self._arm(action)
                task = group.create_task(self._attempt(action, adapter.ingest(document)))
                self._paused = (fault, task)
                reached = group.create_task(fault.reached.wait())
                await asyncio.wait({task, reached}, return_when=asyncio.FIRST_COMPLETED)
                if not fault.fired:
                    reached.cancel()
                    self._require_success(await task)
                    raise _Stop("fault-not-fired")
            case ActionKind.RESUME:
                assert self._paused is not None  # noqa: S101 - schedules start before resuming
                fault, task = self._paused
                fault.resume()
                # Rejecting the resumed work is legitimate: its document no longer exists.
                await task
            case ActionKind.CANCEL:
                assert self._paused is not None  # noqa: S101 - schedules start before cancelling
                task = self._paused[1]
                task.cancel()
                await asyncio.wait({task})
                if not task.cancelled() and task.result() is None:
                    raise _Stop("interruption-not-effective")
            case ActionKind.VERIFY:
                await self._verify(action, document, adapter)

    def _arm(self, action: Action) -> ArmedFault:
        assert action.fault is not None  # noqa: S101 - set by the schedule builder
        return self.faults.arm(action.fault)

    async def _attempt(self, action: Action, work: Coroutine[object, object, None]) -> str | None:
        """Run one operation and return the class name of its error, if any."""
        error: str | None = None
        with self.faults.operation(action.step):
            try:
                await work
            except asyncio.CancelledError:
                self.operations.append(OperationOutcome(action.step, "cancelled"))
                raise
            except Exception as exc:
                error = self.secrets.error_type(exc)
        outcome = "succeeded" if error is None else "raised"
        self.operations.append(OperationOutcome(action.step, outcome, error))
        return error

    @staticmethod
    def _require_success(error: str | None) -> None:
        if error is not None:
            raise _Stop("unexpected-error", error)

    async def _verify(
        self, action: Action, document: SourceDocument, adapter: IngestionAdapter
    ) -> None:
        seen = await self._observe(document, adapter)
        match action.expect:
            case Expectation.PRESENT | Expectation.BASELINE:
                checks = self.oracle.present_exactly(document, seen)
            case Expectation.ABSENT:
                checks = self.oracle.absent(document, seen)
            case Expectation.PREVIOUS_AVAILABLE:
                previous = documents.find(document.document_id, str(action.previous_revision))
                checks = self.oracle.failed_replacement(previous, document, seen, self.spec.policy)
            case Expectation.ATTEMPT_ABSENT:
                checks = self.oracle.failed_initial(document, seen, self.spec.policy)
            case None:
                raise _Stop("invalid-schedule")
        if action.expect is Expectation.BASELINE and any(
            check.status is not Status.PASS for check in checks
        ):
            raise _Stop("baseline-not-established")
        phase = f"{action.step}:{document.document_id}"
        self.checks += [replace(check, phase=phase) for check in checks]

    async def _observe(self, document: SourceDocument, adapter: IngestionAdapter) -> Observation:
        assert isinstance(adapter, InventoryAdapter)  # noqa: S101
        assert isinstance(adapter, RetrievalAdapter)  # noqa: S101
        in_manifest = availability = None
        if Capability.MANIFEST in self.capabilities:
            assert isinstance(adapter, ManifestAdapter)  # noqa: S101
            in_manifest = await adapter.in_manifest(document.document_id)
        if Capability.AVAILABILITY in self.capabilities:
            assert isinstance(adapter, AvailabilityAdapter)  # noqa: S101
            availability = await adapter.availability(document.document_id)
        return Observation(
            inventory=await adapter.inventory(),
            hits=await adapter.retrieve(document.query, self.spec.top_k),
            in_manifest=in_manifest,
            availability=availability,
        )

    def result(self) -> ScenarioResult:
        statuses = [check.status for check in self.checks if check.mandatory]
        if self.reasons:
            statuses.append(Status.INCOMPLETE)
        return ScenarioResult(
            scenario=self.spec.scenario,
            title=TITLES[self.spec.scenario],
            status=combine(statuses),
            spec=self.spec.to_dict(),
            schedule=tuple(action.to_dict() for action in self.schedule),
            checks=tuple(self.checks),
            faults=self.faults.receipts(),
            operations=tuple(self.operations),
            incomplete_reasons=tuple(self.reasons),
        )


async def _run(factory: AdapterFactory, spec: ScenarioSpec, deadline: float) -> _Session:
    faults = FaultController()
    session = _Session(spec, faults)
    with TemporaryDirectory(prefix="mamori-", ignore_cleanup_errors=True) as name:
        directory = Path(name)
        env = Environment(directory, f"mamori-{uuid4().hex}", faults, session.secrets)
        stack = AsyncExitStack()
        limit = asyncio.timeout(deadline)
        try:
            async with limit:
                adapter = await stack.enter_async_context(factory(env))
                await session.execute(adapter, env)
        except Exception as exc:
            if limit.expired():
                session.reasons.append(IncompleteReason("deadline-exceeded"))
            else:
                session.fail("unexpected-error", exc)
        finally:
            faults.close()
            try:
                async with asyncio.timeout(CLEANUP_DEADLINE):
                    await stack.aclose()
            except Exception as exc:
                session.fail("cleanup-failed", exc)
    if directory.exists():  # noqa: ASYNC240 - one local stat after all work has finished
        session.reasons.append(IncompleteReason("cleanup-failed", "temporary-directory"))
    return session


async def run_scenario(
    factory: AdapterFactory, spec: ScenarioSpec, *, deadline: float = DEFAULT_DEADLINE
) -> ScenarioResult:
    """Run one contract in a new isolated environment.

    The deadline uses the event loop's monotonic clock. It cannot interrupt an adapter that
    blocks the event loop with synchronous work.
    """
    return (await _run(factory, spec, deadline)).result()


async def run_suite(
    name: str,
    factory: AdapterFactory,
    specs: Sequence[ScenarioSpec],
    *,
    options: Mapping[str, str] | None = None,
    deadline: float = DEFAULT_DEADLINE,
) -> RunReport:
    """Run contracts one after another, each in its own environment."""
    sessions = [await _run(factory, spec, deadline) for spec in specs]
    described = next((s for s in sessions if s.description is not None), None)
    description = described.description if described else None
    distributions = description.distributions if description else ()
    versions = {name: _version(name) for name in distributions}
    versions |= description.services if description else {}
    # One scenario's secret must not appear through another scenario's description.
    secrets = Redactor(value for session in sessions for value in session.secrets.registered)
    verified = description.verified_versions if description else {}
    return RunReport(
        adapter=name,
        options=secrets.mapping(options or {}),
        capabilities=tuple(sorted(described.capabilities)) if described else (),
        fault_boundaries=tuple(sorted(description.boundaries)) if description else (),
        dependencies=secrets.mapping({"rag-mamori": __version__, **versions}),
        versions_verified=(
            all(version in verified.get(dist, ()) for dist, version in versions.items())
            if versions
            else None
        ),
        notes=tuple(map(secrets.text, description.notes)) if description else (),
        results=tuple(session.result() for session in sessions),
        environment={
            "python": platform.python_version(),
            "implementation": platform.python_implementation(),
            "system": platform.system(),
        },
        isolation=sessions[0].isolation if len({s.isolation for s in sessions}) == 1 else "mixed",
    )


def _version(distribution: str) -> str:
    try:
        return metadata.version(distribution)
    except metadata.PackageNotFoundError:
        return "not-installed"
