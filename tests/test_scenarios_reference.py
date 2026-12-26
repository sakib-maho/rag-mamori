"""The reference fixture calibrates the contracts: healthy passes, each defect is caught."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from conftest import failing
from hypothesis import given, settings
from hypothesis import strategies as st

from mamori.faults import Boundary
from mamori.integrations import reference
from mamori.integrations.reference import Defect
from mamori.models import Layer, ScenarioResult, Status
from mamori.policy import ConsistencyPolicy, ReplacementGuarantee
from mamori.runner import run_scenario
from mamori.scenarios import ScenarioId, ScenarioSpec

A, B, C = (
    ScenarioId.FAILED_REPLACEMENT,
    ScenarioId.FAILED_INITIAL_INGESTION,
    ScenarioId.DELETE_DURING_INDEXING,
)


def run(factory: Any, scenario: ScenarioId, **kwargs: Any) -> ScenarioResult:
    return asyncio.run(run_scenario(factory, ScenarioSpec(scenario, **kwargs)))


@settings(max_examples=40, deadline=None)
@given(
    scenario=st.sampled_from(ScenarioId),
    boundary=st.sampled_from(Boundary),
    retries=st.integers(1, 4),
    top_k=st.integers(4, 12),
    strict=st.booleans(),
)
def test_healthy_reference_passes_every_schedule(
    scenario: ScenarioId, boundary: Boundary, retries: int, top_k: int, strict: bool
) -> None:
    result = run(
        reference.factory(),
        scenario,
        boundary=boundary,
        retries=retries,
        top_k=top_k,
        policy=ConsistencyPolicy(strict_isolation=strict),
    )
    assert result.status is Status.PASS, result


@pytest.mark.parametrize("boundary", Boundary)
@pytest.mark.parametrize(
    ("defect", "scenario", "check"),
    [
        (Defect.EAGER_DELETE, A, (Layer.PHYSICAL, "previous-revision-retained")),
        (Defect.EAGER_HASH, B, (Layer.PHYSICAL, "intended-revision-complete")),
        (Defect.LATE_WRITE, C, (Layer.PHYSICAL, "no-orphaned-chunks")),
    ],
)
def test_each_defect_is_caught_by_its_own_contract_only(
    make_reference: Any,
    defect: Defect,
    scenario: ScenarioId,
    check: tuple[Layer, str],
    boundary: Boundary,
) -> None:
    results = {s: run(make_reference(defect), s, boundary=boundary) for s in ScenarioId}
    assert results[scenario].status is Status.VIOLATION
    assert check in failing(results[scenario])


def test_defects_do_not_cause_false_alarms_in_unrelated_contracts(make_reference: Any) -> None:
    assert run(make_reference(Defect.EAGER_DELETE), B).status is Status.PASS
    assert run(make_reference(Defect.EAGER_DELETE), C).status is Status.PASS
    assert run(make_reference(Defect.LATE_WRITE), A).status is Status.PASS
    assert run(make_reference(Defect.LATE_WRITE), B).status is Status.PASS
    assert run(make_reference(Defect.EAGER_HASH), C).status is Status.PASS


def test_non_idempotent_retry_is_reported_as_duplicates(make_reference: Any) -> None:
    result = run(make_reference(Defect.UNSTABLE_IDS), B, boundary=Boundary.COMMIT)
    assert (Layer.PHYSICAL, "no-duplicate-chunks") in failing(result)


def test_offline_replacement_depends_on_the_declared_policy() -> None:
    offline = ConsistencyPolicy(ReplacementGuarantee.EXPLICIT_UNAVAILABILITY)
    factory = reference.factory(offline_replacement=True)
    assert run(factory, A, policy=offline).status is Status.PASS
    assert run(factory, A).status is Status.VIOLATION


def test_silent_loss_violates_the_explicit_unavailability_policy(make_reference: Any) -> None:
    offline = ConsistencyPolicy(ReplacementGuarantee.EXPLICIT_UNAVAILABILITY)
    result = run(make_reference(Defect.EAGER_DELETE), A, policy=offline)
    assert failing(result) == {(Layer.AVAILABILITY, "unavailability-reported")}


def test_receipt_and_schedule_describe_what_happened() -> None:
    result = run(reference.factory(), C)
    assert [(f.boundary, f.action, f.fired, f.released) for f in result.faults] == [
        ("embed", "pause", True, True)
    ]
    actions = [step["action"] for step in result.schedule]
    assert actions.index("start-paused") < actions.index("delete") < actions.index("resume")


def test_two_runs_produce_identical_results(make_reference: Any) -> None:
    for scenario in ScenarioId:
        factory = make_reference(*Defect)
        assert run(factory, scenario) == run(factory, scenario)
