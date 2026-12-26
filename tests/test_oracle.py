from __future__ import annotations

from itertools import pairwise

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mamori import documents
from mamori.adapters import Availability, ObservedChunk
from mamori.models import CheckResult, Layer, Status
from mamori.oracle import Observation, Oracle
from mamori.policy import ConsistencyPolicy, ReplacementGuarantee

V1, V2, DRAFT = documents.COMMUTING_V1, documents.COMMUTING_V2, documents.COMMUTING_DRAFT
KEEP = ConsistencyPolicy()
OFFLINE = ConsistencyPolicy(ReplacementGuarantee.EXPLICIT_UNAVAILABILITY)


def chunks(*docs: documents.SourceDocument) -> tuple[ObservedChunk, ...]:
    return tuple(
        ObservedChunk(f"{d.document_id}-{d.revision}-{i}", s)
        for d in docs
        for i, s in enumerate(d.sections)
    )


def observe(
    inventory: tuple[ObservedChunk, ...],
    hits: tuple[ObservedChunk, ...] | None = None,
    manifest: bool | None = None,
    availability: Availability | None = None,
) -> Observation:
    return Observation(inventory, inventory if hits is None else hits, manifest, availability)


def by_name(checks: list[CheckResult]) -> dict[str, Status]:
    return {c.name: c.status for c in checks}


@pytest.fixture
def oracle() -> Oracle:
    return Oracle(documents.CORPUS)


def test_exact_revision_passes_every_check(oracle: Oracle) -> None:
    checks = oracle.present_exactly(V2, observe(chunks(V2)))
    assert {c.status for c in checks} == {Status.PASS}
    assert {c.layer for c in checks} == {Layer.PHYSICAL, Layer.RETRIEVAL}


def test_obsolete_revision_left_in_index_is_a_violation(oracle: Oracle) -> None:
    result = by_name(oracle.present_exactly(V2, observe(chunks(V1, V2), chunks(V2))))
    assert result["other-revisions-absent"] is Status.VIOLATION
    assert result["other-revisions-not-served"] is Status.PASS


def test_partial_index_is_not_complete(oracle: Oracle) -> None:
    result = by_name(oracle.present_exactly(V2, observe(chunks(V2)[:-1])))
    assert result["intended-revision-complete"] is Status.VIOLATION


def test_same_content_under_different_ids_is_a_duplicate(oracle: Oracle) -> None:
    copy = ObservedChunk("other-id", V2.sections[0])
    result = by_name(oracle.present_exactly(V2, observe((*chunks(V2), copy))))
    assert result["no-duplicate-chunks"] is Status.VIOLATION


def test_empty_search_result_does_not_prove_deletion(oracle: Oracle) -> None:
    result = by_name(oracle.absent(DRAFT, observe(chunks(DRAFT), hits=())))
    assert result["deleted-document-not-served"] is Status.PASS
    assert result["no-orphaned-chunks"] is Status.VIOLATION


def test_manifest_resurrection_is_detected_separately(oracle: Oracle) -> None:
    result = by_name(oracle.absent(DRAFT, observe((), manifest=True)))
    assert result["no-orphaned-chunks"] is Status.PASS
    assert result["document-not-resurrected"] is Status.VIOLATION


def test_unobservable_manifest_is_incomplete_not_passed(oracle: Oracle) -> None:
    assert (
        by_name(oracle.absent(DRAFT, observe(())))["document-not-resurrected"] is Status.INCOMPLETE
    )


@pytest.mark.parametrize("text", ["知らない文章", "", "。"])
def test_unattributable_content_is_incomplete(oracle: Oracle, text: str) -> None:
    stray = ObservedChunk("stray", text)
    for checks in (
        oracle.present_exactly(V2, observe((*chunks(V2), stray))),
        oracle.absent(DRAFT, observe((stray,))),
    ):
        assert by_name(checks)["chunks-attributable"] is Status.INCOMPLETE


def test_keep_previous_policy_requires_previous_revision(oracle: Oracle) -> None:
    kept = oracle.failed_replacement(V1, V2, observe(chunks(V1)), KEEP)
    assert {c.status for c in kept} == {Status.PASS}
    lost = by_name(oracle.failed_replacement(V1, V2, observe(()), KEEP))
    assert lost["previous-revision-retained"] is Status.VIOLATION
    assert lost["previous-revision-served"] is Status.VIOLATION


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        (Availability.UNAVAILABLE, Status.PASS),
        (Availability.AVAILABLE, Status.VIOLATION),
        (Availability.UNKNOWN, Status.INCOMPLETE),
        (None, Status.INCOMPLETE),
    ],
)
def test_explicit_unavailability_policy(
    oracle: Oracle, reported: Availability | None, expected: Status
) -> None:
    checks = oracle.failed_replacement(V1, V2, observe((), availability=reported), OFFLINE)
    assert by_name(checks)["unavailability-reported"] is expected


def test_uncommitted_revision_is_advisory_unless_isolation_is_strict(oracle: Oracle) -> None:
    seen = observe(chunks(V1, V2))
    for strict in (False, True):
        policy = ConsistencyPolicy(strict_isolation=strict)
        check = next(
            c
            for c in oracle.failed_replacement(V1, V2, seen, policy)
            if c.name == "uncommitted-revision-absent"
        )
        assert check.status is Status.VIOLATION
        assert check.mandatory is strict


def test_checks_never_contain_document_text(oracle: Oracle) -> None:
    rendered = repr(oracle.present_exactly(V2, observe(chunks(V1, V2))))
    assert "通勤" not in rendered


@given(cuts=st.lists(st.integers(1, len(V2.text) - 1), max_size=6, unique=True))
def test_attribution_and_coverage_do_not_depend_on_the_chunker(cuts: list[int]) -> None:
    """However the text is cut, the oracle must never call a complete index a violation."""
    bounds = [0, *sorted(cuts), len(V2.text)]
    pieces = tuple(ObservedChunk(str(i), V2.text[a:b]) for i, (a, b) in enumerate(pairwise(bounds)))
    result = by_name(Oracle(documents.CORPUS).present_exactly(V2, observe(pieces)))
    if result["chunks-attributable"] is Status.PASS:
        assert result["intended-revision-complete"] is Status.PASS
        assert result["other-revisions-absent"] is Status.PASS


@given(dropped=st.sets(st.integers(0, len(V2.sections) - 1), min_size=1))
def test_any_missing_section_is_detected(dropped: set[int]) -> None:
    kept = tuple(c for i, c in enumerate(chunks(V2)) if i not in dropped)
    result = by_name(Oracle(documents.CORPUS).present_exactly(V2, observe(kept)))
    assert result["intended-revision-complete"] is Status.VIOLATION
