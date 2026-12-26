from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mamori.models import CheckResult, Layer, Status, combine, exit_code


def check(status: Status, mandatory: bool = True) -> CheckResult:
    return CheckResult("x", Layer.PHYSICAL, status, "0", "0", mandatory)


@given(st.lists(st.sampled_from(Status), min_size=1))
def test_precedence_is_incomplete_then_violation_then_pass(statuses: list[Status]) -> None:
    result = combine(statuses)
    if Status.INCOMPLETE in statuses:
        assert result is Status.INCOMPLETE
    elif Status.VIOLATION in statuses:
        assert result is Status.VIOLATION
    else:
        assert result is Status.PASS


def test_nothing_verified_is_incomplete() -> None:
    assert combine([]) is Status.INCOMPLETE


@pytest.mark.parametrize(
    ("status", "code"), [(Status.PASS, 0), (Status.VIOLATION, 1), (Status.INCOMPLETE, 2)]
)
def test_exit_codes(status: Status, code: int) -> None:
    assert exit_code(status) == code


def test_checks_are_mandatory_by_default() -> None:
    assert check(Status.PASS).mandatory
