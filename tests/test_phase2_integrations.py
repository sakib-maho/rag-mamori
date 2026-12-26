"""Interruption, reordering and partial writes against the real in-memory library stores."""

from __future__ import annotations

import asyncio
import importlib.util
from typing import Any

import pytest
from conftest import failing

from mamori.cli import main
from mamori.faults import Boundary
from mamori.models import Layer, ScenarioResult, Status
from mamori.registry import resolve
from mamori.runner import run_scenario
from mamori.scenarios import ScenarioId, ScenarioSpec

REPLACE, INITIAL, DELETE, INTERRUPTED, OUT_OF_ORDER = ScenarioId
E, W, C = Boundary.EMBED, Boundary.PARTIAL_WRITE, Boundary.COMMIT
P, R, M = Layer.PHYSICAL, Layer.RETRIEVAL, Layer.MANIFEST
LOST = {(P, "previous-revision-retained"), (R, "previous-revision-served")}
STALE = {(P, "other-revisions-absent"), (R, "other-revisions-not-served")}
GHOST = {
    (P, "no-orphaned-chunks"),
    (R, "deleted-document-not-served"),
    (M, "document-not-resurrected"),
}

LLAMA = [
    pytest.mark.llamaindex,
    pytest.mark.skipif(
        importlib.util.find_spec("llama_index") is None, reason="llama_index is not installed"
    ),
]
LANGCHAIN = [
    pytest.mark.langchain,
    pytest.mark.skipif(
        importlib.util.find_spec("langchain_core") is None,
        reason="langchain_core is not installed",
    ),
]
ONE = {"batch-size": "1"}


def run(name: str, options: dict[str, str], scenario: ScenarioId, **kw: Any) -> ScenarioResult:
    return asyncio.run(run_scenario(resolve(name, options), ScenarioSpec(scenario, **kw)))


@pytest.mark.parametrize(
    ("name", "options", "scenario", "boundary", "occurrence", "expected"),
    [
        pytest.param("llamaindex", {}, INTERRUPTED, E, 1, LOST, marks=LLAMA),
        pytest.param("llamaindex", {}, INTERRUPTED, C, 1, LOST, marks=LLAMA),
        pytest.param("llamaindex", {}, OUT_OF_ORDER, E, 1, STALE, marks=LLAMA),
        pytest.param("llamaindex", {}, OUT_OF_ORDER, C, 1, STALE, marks=LLAMA),
        pytest.param("langchain", {}, INTERRUPTED, E, 1, set(), marks=LANGCHAIN),
        pytest.param("langchain", {}, INTERRUPTED, C, 1, set(), marks=LANGCHAIN),
        pytest.param("langchain", {}, OUT_OF_ORDER, E, 1, STALE, marks=LANGCHAIN),
        pytest.param("langchain", {}, OUT_OF_ORDER, C, 1, STALE, marks=LANGCHAIN),
        pytest.param("langchain", ONE, REPLACE, W, 1, set(), marks=LANGCHAIN),
        # Incremental cleanup after the first batch removes the whole previous revision.
        pytest.param("langchain", ONE, REPLACE, W, 2, LOST, marks=LANGCHAIN),
        pytest.param("langchain", ONE, REPLACE, E, 2, LOST, marks=LANGCHAIN),
        pytest.param("langchain", ONE, INTERRUPTED, W, 2, LOST, marks=LANGCHAIN),
        pytest.param("langchain", ONE, INITIAL, W, 1, set(), marks=LANGCHAIN),
        pytest.param("langchain", ONE, DELETE, W, 1, GHOST, marks=LANGCHAIN),
        pytest.param("langchain", ONE, OUT_OF_ORDER, W, 1, STALE, marks=LANGCHAIN),
    ],
)
def test_observed_behaviour(
    name: str,
    options: dict[str, str],
    scenario: ScenarioId,
    boundary: Boundary,
    occurrence: int,
    expected: set[tuple[Layer, str]],
) -> None:
    result = run(name, options, scenario, boundary=boundary, occurrence=occurrence)
    assert result.incomplete_reasons == ()
    assert failing(result) == expected
    assert result.status is (Status.VIOLATION if expected else Status.PASS)


@pytest.mark.parametrize(
    "name",
    [pytest.param("llamaindex", marks=LLAMA), pytest.param("langchain", marks=LANGCHAIN)],
)
def test_stores_that_write_in_one_call_do_not_claim_partial_writes(name: str) -> None:
    result = run(name, {}, INITIAL, boundary=W)
    assert [r.code for r in result.incomplete_reasons] == ["unsupported-boundary"]


@pytest.mark.parametrize("value", ["0", "-1", "x", "", "1001"])
def test_invalid_batch_size_is_a_usage_error(value: str) -> None:
    assert main(["run", "--adapter", "langchain", "--option", f"batch-size={value}"]) == 2
