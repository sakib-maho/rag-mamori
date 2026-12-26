"""Contracts executed against the real, installed upstream packages.

Expected statuses are observations of the pinned versions, not opinions about how the packages
should behave. If an upstream release changes a result, the test must fail so we notice.
"""

from __future__ import annotations

import asyncio
import importlib.util
import socket
from importlib import metadata
from typing import Any

import pytest
from conftest import failing

from mamori.faults import Boundary
from mamori.models import Layer, ScenarioResult, Status
from mamori.registry import resolve
from mamori.runner import run_scenario, run_suite
from mamori.scenarios import ScenarioId, ScenarioSpec, build_schedule

A, B, C = (
    ScenarioId.FAILED_REPLACEMENT,
    ScenarioId.FAILED_INITIAL_INGESTION,
    ScenarioId.DELETE_DURING_INDEXING,
)
P, R, M = Layer.PHYSICAL, Layer.RETRIEVAL, Layer.MANIFEST

LOST = {(P, "previous-revision-retained"), (R, "previous-revision-served")}
MISSING = {(P, "intended-revision-complete"), (R, "intended-revision-served")}
ORPHANED = {(P, "no-orphaned-chunks"), (R, "deleted-document-not-served")}
RESURRECTED = {(M, "document-not-resurrected")}


def needs(package: str) -> Any:
    marker = {"llama_index": pytest.mark.llamaindex, "langchain_core": pytest.mark.langchain}
    missing = importlib.util.find_spec(package) is None
    return [marker[package], pytest.mark.skipif(missing, reason=f"{package} is not installed")]


LLAMA, LANGCHAIN = needs("llama_index"), needs("langchain_core")


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object) -> None:
        raise AssertionError("integration tests must not open network connections")

    monkeypatch.setattr(socket.socket, "connect", refuse)


def run(name: str, options: dict[str, str], scenario: ScenarioId, **kw: Any) -> ScenarioResult:
    return asyncio.run(run_scenario(resolve(name, options), ScenarioSpec(scenario, **kw)))


UPSERTS = {"strategy": "upserts"}
DUPLICATES = {"strategy": "duplicates_only"}
E, W = Boundary.EMBED, Boundary.COMMIT


@pytest.mark.parametrize(
    ("name", "options", "scenario", "boundary", "expected"),
    [
        # Reported upstream as run-llama/llama_index#22639 (still open when checked).
        pytest.param("llamaindex", UPSERTS, A, E, LOST, marks=LLAMA),
        pytest.param("llamaindex", UPSERTS, A, W, LOST, marks=LLAMA),
        pytest.param("llamaindex", UPSERTS, B, E, set(), marks=LLAMA),
        # Node ids are random per pipeline run, so a restarted worker inserts a second copy.
        pytest.param("llamaindex", UPSERTS, B, W, {(P, "no-duplicate-chunks")}, marks=LLAMA),
        pytest.param("llamaindex", UPSERTS, C, E, ORPHANED | RESURRECTED, marks=LLAMA),
        pytest.param("llamaindex", UPSERTS, C, W, RESURRECTED, marks=LLAMA),
        # Reported upstream as run-llama/llama_index#22638 (still open when checked).
        pytest.param("llamaindex", DUPLICATES, B, E, MISSING, marks=LLAMA),
        pytest.param("llamaindex", DUPLICATES, B, W, set(), marks=LLAMA),
        pytest.param("llamaindex", DUPLICATES, C, E, ORPHANED | RESURRECTED, marks=LLAMA),
        pytest.param("llamaindex", DUPLICATES, C, W, RESURRECTED, marks=LLAMA),
        pytest.param("langchain", {}, A, E, set(), marks=LANGCHAIN),
        pytest.param("langchain", {}, A, W, set(), marks=LANGCHAIN),
        pytest.param("langchain", {}, B, E, set(), marks=LANGCHAIN),
        pytest.param("langchain", {}, B, W, set(), marks=LANGCHAIN),
        pytest.param("langchain", {}, C, E, ORPHANED | RESURRECTED, marks=LANGCHAIN),
        pytest.param("langchain", {}, C, W, ORPHANED | RESURRECTED, marks=LANGCHAIN),
    ],
)
def test_observed_behaviour_of_pinned_versions(
    name: str,
    options: dict[str, str],
    scenario: ScenarioId,
    boundary: Boundary,
    expected: set[tuple[Layer, str]],
) -> None:
    result = run(name, options, scenario, boundary=boundary)
    assert result.incomplete_reasons == ()
    assert result.faults[0].fired
    assert failing(result) == expected
    assert result.status is (Status.VIOLATION if expected else Status.PASS)


@pytest.mark.parametrize("_", [pytest.param(0, marks=[*LLAMA, *LANGCHAIN])])
@pytest.mark.parametrize("scenario", ScenarioId)
def test_identical_contract_runs_to_a_verdict_on_both_integrations(
    scenario: ScenarioId, _: int
) -> None:
    spec = ScenarioSpec(scenario)
    results = [
        asyncio.run(run_scenario(resolve(name, {}), spec)) for name in ("llamaindex", "langchain")
    ]
    schedule = tuple(action.to_dict() for action in build_schedule(spec))
    for result in results:
        assert result.schedule == schedule
        assert result.status in {Status.PASS, Status.VIOLATION}


@pytest.mark.parametrize("_", [pytest.param(0, marks=LLAMA)])
def test_reusing_the_pipeline_object_makes_the_retry_idempotent(_: int) -> None:
    options = {**UPSERTS, "reuse-pipeline": "true"}
    assert run("llamaindex", options, B, boundary=W).status is Status.PASS


@pytest.mark.parametrize("_", [pytest.param(0, marks=LLAMA)])
def test_duplicates_only_does_not_claim_to_support_replacement(_: int) -> None:
    result = run("llamaindex", DUPLICATES, A)
    assert result.status is Status.INCOMPLETE
    assert result.incomplete_reasons[0].detail == "replace"


@pytest.mark.parametrize("_", [pytest.param(0, marks=LANGCHAIN)])
def test_langchain_leaves_both_revisions_visible_until_recovery(_: int) -> None:
    """Advisory by default because LangChain documents duplicated content during indexing."""
    result = run("langchain", {}, A, boundary=W)
    advisory = [c.name for c in result.checks if not c.mandatory and c.status is Status.VIOLATION]
    assert advisory == ["uncommitted-revision-absent"]


@pytest.mark.parametrize(
    ("name", "distribution"),
    [
        pytest.param("llamaindex", "llama-index-core", marks=LLAMA),
        pytest.param("langchain", "langchain-core", marks=LANGCHAIN),
    ],
)
def test_report_states_the_installed_version(name: str, distribution: str) -> None:
    report = asyncio.run(run_suite(name, resolve(name, {}), [ScenarioSpec(B)]))
    assert report.dependencies[distribution] == metadata.version(distribution)
    assert report.versions_verified is True
