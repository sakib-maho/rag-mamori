"""Shared helpers. Tests drive the event loop with asyncio.run, so no plugin is needed."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from mamori.integrations import reference
from mamori.models import Layer, ScenarioResult, Status


def failing(result: ScenarioResult, status: Status = Status.VIOLATION) -> set[tuple[Layer, str]]:
    return {(c.layer, c.name) for c in result.checks if c.status is status and c.mandatory}


@pytest.fixture
def make_reference() -> Callable[..., Any]:
    def build(*defects: str, **kwargs: Any) -> Any:
        return reference.factory(frozenset(reference.Defect(d) for d in defects), **kwargs)

    return build
