"""The lifecycle contracts, expressed as schedules that any adapter can execute."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import StrEnum

from mamori.adapters import Capability
from mamori.documents import COMMUTING_DRAFT, COMMUTING_V1, COMMUTING_V2, REMOTE_WORK
from mamori.documents import SourceDocument as Doc
from mamori.faults import Boundary, FaultAction, FaultSpec
from mamori.policy import ConsistencyPolicy, ReplacementGuarantee


class ScenarioId(StrEnum):
    FAILED_REPLACEMENT = "failed-replacement"
    FAILED_INITIAL_INGESTION = "failed-initial-ingestion"
    DELETE_DURING_INDEXING = "delete-during-indexing"
    INTERRUPTED_UPDATE = "interrupted-update"
    OUT_OF_ORDER_UPDATE = "out-of-order-update"


CORE_SCENARIOS = (
    ScenarioId.FAILED_REPLACEMENT,
    ScenarioId.FAILED_INITIAL_INGESTION,
    ScenarioId.DELETE_DURING_INDEXING,
)
"""Run by default. The others are opt-in so that existing runs keep their meaning."""

TITLES = {
    ScenarioId.FAILED_REPLACEMENT: "A failed update does not lose the previous revision",
    ScenarioId.FAILED_INITIAL_INGESTION: "A failed first ingest can be retried without duplicates",
    ScenarioId.DELETE_DURING_INDEXING: "A document deleted during indexing stays deleted",
    ScenarioId.INTERRUPTED_UPDATE: "An update cancelled midway can be repeated safely",
    ScenarioId.OUT_OF_ORDER_UPDATE: "A slow old update does not overwrite a newer one",
}


class ActionKind(StrEnum):
    INGEST = "ingest"
    INGEST_WITH_FAILURE = "ingest-with-failure"
    START_PAUSED = "start-paused"
    DELETE = "delete"
    RESUME = "resume"
    CANCEL = "cancel"
    VERIFY = "verify"


class Expectation(StrEnum):
    BASELINE = "baseline"
    """As PRESENT, but failing it means the setup is broken, so the scenario is incomplete."""
    PRESENT = "present"
    ABSENT = "absent"
    PREVIOUS_AVAILABLE = "previous-available"
    ATTEMPT_ABSENT = "attempt-absent"


@dataclass(frozen=True)
class Action:
    action: ActionKind
    step: str
    document_id: str
    revision: str
    expect: Expectation | None = None
    previous_revision: str | None = None
    fault: FaultSpec | None = None

    def to_dict(self) -> dict[str, object]:
        return {key: value for key, value in asdict(self).items() if value is not None}


@dataclass(frozen=True)
class ScenarioSpec:
    """Everything needed to rebuild a schedule exactly."""

    scenario: ScenarioId
    boundary: Boundary = Boundary.EMBED
    occurrence: int = 1
    retries: int = 2
    top_k: int = 5
    policy: ConsistencyPolicy = field(default_factory=ConsistencyPolicy)

    def __post_init__(self) -> None:
        if min(self.occurrence, self.retries, self.top_k) < 1:
            raise ValueError("occurrence, retries and top_k must be at least 1")

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ScenarioSpec:
        """Rebuild a spec from a report. Raises ValueError for anything unexpected."""
        policy = data.get("policy")
        if not isinstance(policy, Mapping) or not isinstance(policy.get("strict_isolation"), bool):
            raise ValueError("invalid policy")

        def integer(key: str) -> int:
            value = data.get(key)
            if type(value) is not int:
                raise ValueError(f"invalid {key}")
            return value

        return cls(
            scenario=ScenarioId(str(data.get("scenario"))),
            boundary=Boundary(str(data.get("boundary"))),
            occurrence=integer("occurrence"),
            retries=integer("retries"),
            top_k=integer("top_k"),
            policy=ConsistencyPolicy(
                ReplacementGuarantee(str(policy.get("replacement"))),
                policy["strict_isolation"],
            ),
        )


_REPLACING = {
    ScenarioId.FAILED_REPLACEMENT,
    ScenarioId.INTERRUPTED_UPDATE,
    ScenarioId.OUT_OF_ORDER_UPDATE,
}


def required_capabilities(spec: ScenarioSpec) -> frozenset[Capability]:
    needed = {Capability.INVENTORY, Capability.RETRIEVE}
    if spec.scenario in _REPLACING:
        needed.add(Capability.REPLACE)
    if (
        spec.scenario in {ScenarioId.FAILED_REPLACEMENT, ScenarioId.INTERRUPTED_UPDATE}
        and spec.policy.replacement is ReplacementGuarantee.EXPLICIT_UNAVAILABILITY
    ):
        needed.add(Capability.AVAILABILITY)
    if spec.scenario is ScenarioId.DELETE_DURING_INDEXING:
        needed |= {Capability.DELETE, Capability.MANIFEST}
    return frozenset(needed)


def build_schedule(spec: ScenarioSpec) -> tuple[Action, ...]:
    return _BUILDERS[spec.scenario](spec)


def _do(kind: ActionKind, step: str, doc: Doc, fault: FaultSpec | None = None) -> Action:
    return Action(kind, step, doc.document_id, doc.revision, fault=fault)


def _verify(step: str, doc: Doc, expect: Expectation, previous: Doc | None = None) -> Action:
    return Action(
        ActionKind.VERIFY,
        step,
        doc.document_id,
        doc.revision,
        expect=expect,
        previous_revision=previous.revision if previous else None,
    )


def _fault(spec: ScenarioSpec, step: str, action: FaultAction) -> FaultSpec:
    return FaultSpec(step, spec.boundary, action, spec.occurrence)


def _failed_replacement(spec: ScenarioSpec) -> tuple[Action, ...]:
    old, new, control = COMMUTING_V1, COMMUTING_V2, REMOTE_WORK
    fail = _fault(spec, "failed-update", FaultAction.FAIL)
    return (
        _do(ActionKind.INGEST, "seed-control", control),
        _do(ActionKind.INGEST, "seed", old),
        _verify("baseline", control, Expectation.BASELINE),
        _verify("baseline", old, Expectation.BASELINE),
        _do(ActionKind.INGEST_WITH_FAILURE, "failed-update", new, fail),
        _verify("after-failure", new, Expectation.PREVIOUS_AVAILABLE, old),
        _do(ActionKind.INGEST, "recovery", new),
        _verify("after-recovery", new, Expectation.PRESENT),
        _verify("after-recovery", control, Expectation.PRESENT),
    )


def _failed_initial(spec: ScenarioSpec) -> tuple[Action, ...]:
    doc, control = COMMUTING_V2, REMOTE_WORK
    fail = _fault(spec, "failed-ingest", FaultAction.FAIL)
    retries: list[Action] = []
    for number in range(1, spec.retries + 1):
        retries += [
            _do(ActionKind.INGEST, f"retry-{number}", doc),
            _verify(f"after-retry-{number}", doc, Expectation.PRESENT),
        ]
    return (
        _do(ActionKind.INGEST, "seed-control", control),
        _verify("baseline", control, Expectation.BASELINE),
        _do(ActionKind.INGEST_WITH_FAILURE, "failed-ingest", doc, fail),
        _verify("after-failure", doc, Expectation.ATTEMPT_ABSENT),
        *retries,
        _verify("after-retries", control, Expectation.PRESENT),
    )


def _delete_during_indexing(spec: ScenarioSpec) -> tuple[Action, ...]:
    draft, published = COMMUTING_DRAFT, COMMUTING_V2
    pause = _fault(spec, "indexing", FaultAction.PAUSE)
    return (
        _do(ActionKind.INGEST, "seed-control", published),
        _verify("baseline", published, Expectation.BASELINE),
        _do(ActionKind.START_PAUSED, "indexing", draft, pause),
        _do(ActionKind.DELETE, "deletion", draft),
        _do(ActionKind.RESUME, "indexing", draft),
        _verify("after-resume", draft, Expectation.ABSENT),
        _verify("after-resume", published, Expectation.PRESENT),
    )


def _interrupted_update(spec: ScenarioSpec) -> tuple[Action, ...]:
    old, new, control = COMMUTING_V1, COMMUTING_V2, REMOTE_WORK
    pause = _fault(spec, "interrupted-update", FaultAction.PAUSE)
    return (
        _do(ActionKind.INGEST, "seed-control", control),
        _do(ActionKind.INGEST, "seed", old),
        _verify("baseline", control, Expectation.BASELINE),
        _verify("baseline", old, Expectation.BASELINE),
        _do(ActionKind.START_PAUSED, "interrupted-update", new, pause),
        _do(ActionKind.CANCEL, "interrupted-update", new),
        _verify("after-interruption", new, Expectation.PREVIOUS_AVAILABLE, old),
        _do(ActionKind.INGEST, "recovery", new),
        _verify("after-recovery", new, Expectation.PRESENT),
        _do(ActionKind.INGEST, "repeat", new),
        _verify("after-repeat", new, Expectation.PRESENT),
        _verify("after-repeat", control, Expectation.PRESENT),
    )


def _out_of_order_update(spec: ScenarioSpec) -> tuple[Action, ...]:
    old, new, control = COMMUTING_V1, COMMUTING_V2, REMOTE_WORK
    pause = _fault(spec, "slow-old-update", FaultAction.PAUSE)
    return (
        _do(ActionKind.INGEST, "seed-control", control),
        _verify("baseline", control, Expectation.BASELINE),
        _do(ActionKind.START_PAUSED, "slow-old-update", old, pause),
        _do(ActionKind.INGEST, "newer-update", new),
        _do(ActionKind.RESUME, "slow-old-update", old),
        _verify("after-resume", new, Expectation.PRESENT),
        _do(ActionKind.INGEST, "resubmission", new),
        _verify("after-resubmission", new, Expectation.PRESENT),
        _verify("after-resubmission", control, Expectation.PRESENT),
    )


_BUILDERS = {
    ScenarioId.FAILED_REPLACEMENT: _failed_replacement,
    ScenarioId.FAILED_INITIAL_INGESTION: _failed_initial,
    ScenarioId.DELETE_DURING_INDEXING: _delete_during_indexing,
    ScenarioId.INTERRUPTED_UPDATE: _interrupted_update,
    ScenarioId.OUT_OF_ORDER_UPDATE: _out_of_order_update,
}
