"""Ownership proof, redaction and command line failure handling."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mamori import cli
from mamori.adapters import AdapterDescription, Environment
from mamori.documents import SourceDocument
from mamori.integrations.reference import ReferenceAdapter
from mamori.models import RunReport
from mamori.redaction import MASK, Redactor
from mamori.reports import to_json, to_junit
from mamori.runner import run_suite
from mamori.scenarios import ScenarioId, ScenarioSpec

SPEC = ScenarioSpec(ScenarioId.FAILED_INITIAL_INGESTION)
SECRET = "correct horse battery staple"  # noqa: S105 - test value


def suite(
    cls: type[ReferenceAdapter], specs: Sequence[ScenarioSpec] = (SPEC,), **kwargs: Any
) -> RunReport:
    @asynccontextmanager
    async def factory(env: Environment) -> AsyncIterator[ReferenceAdapter]:
        adapter = cls(env)
        try:
            yield adapter
        finally:
            adapter.close()

    return asyncio.run(run_suite("custom", factory, specs, **kwargs))


def test_unproven_ownership_stops_before_any_write() -> None:
    calls: list[str] = []

    class Adapter(ReferenceAdapter):
        async def verify_ownership(self) -> bool:
            return False

        async def ingest(self, document: SourceDocument) -> None:
            calls.append("ingest")

    report = suite(Adapter)
    assert report.results[0].incomplete_reasons[0].code == "ownership-not-proven"
    assert calls == []
    assert report.isolation == "refused"


def test_ownership_is_checked_again_before_a_delete() -> None:
    deleted: list[str] = []

    class Adapter(ReferenceAdapter):
        checks = 0

        async def verify_ownership(self) -> bool:
            self.checks += 1
            return self.checks == 1

        async def delete(self, document_id: str) -> None:
            deleted.append(document_id)

    report = suite(Adapter, [ScenarioSpec(ScenarioId.DELETE_DURING_INDEXING)])
    assert report.results[0].incomplete_reasons[0].code == "ownership-not-proven"
    assert deleted == []


def test_report_distinguishes_proven_from_declared_isolation() -> None:
    class Proven(ReferenceAdapter):
        async def verify_ownership(self) -> bool:
            return True

    assert suite(Proven).isolation == "verified"
    assert suite(ReferenceAdapter).isolation == "declared"


def test_registered_secret_never_reaches_a_report() -> None:
    class Leaky(ReferenceAdapter):
        def __init__(self, env: Environment) -> None:
            super().__init__(env)
            env.secrets.add(SECRET)

        def describe(self) -> AdapterDescription:
            return dataclasses.replace(
                super().describe(),
                notes=(f"connected with {SECRET}", "postgresql://admin:hunter2@localhost/db"),
                services={"server": f"1.0 {SECRET}"},
            )

        async def ingest(self, document: SourceDocument) -> None:
            raise type(f"Failed_{SECRET}", (Exception,), {})

    report = suite(Leaky, options={"api-key": "abc123", "mode": f"x {SECRET}"})
    for rendered in (to_json(report), to_junit(report), repr(report)):
        assert SECRET not in rendered
        assert "hunter2" not in rendered
        assert "abc123" not in rendered
    assert report.notes[0] == f"connected with {MASK}"


def test_secret_of_a_later_scenario_is_masked_in_the_whole_report() -> None:
    opened: list[Environment] = []

    class Adapter(ReferenceAdapter):
        def __init__(self, env: Environment) -> None:
            super().__init__(env)
            opened.append(env)
            if len(opened) == 2:
                env.secrets.add(SECRET)

    report = suite(Adapter, [SPEC, SPEC], options={"mode": SECRET})
    assert SECRET not in to_json(report)


def test_a_secret_that_contains_another_is_masked_completely() -> None:
    assert Redactor(["abcd", "abcd-efgh"]).text("abcd-efgh") == MASK


@pytest.mark.parametrize(
    "text",
    [
        "https://user:S3cret@host/path",
        "api_key=S3cret",
        "API-Key: S3cret",
        "password = S3cret",
        "Authorization: Bearer S3cret",
        "?token=S3cret&x=1",
        "sk-S3cretS3cretS3cretS3cret",
        "eyJhbGciOiJI.eyJzdWIiOiIx.S3cretS3cret",
    ],
)
def test_common_credential_shapes_are_masked(text: str) -> None:
    masked = Redactor().text(text)
    assert "S3cret" not in masked
    assert MASK in masked


def test_ordinary_text_is_not_masked() -> None:
    for text in ("cleanup=incremental", "llama-index-core 0.14.26", "keep-previous", "tokenizer"):
        assert Redactor().text(text) == text


@given(secret=st.text(min_size=4), before=st.text(), after=st.text())
def test_registered_values_are_removed_wherever_they_appear(
    secret: str, before: str, after: str
) -> None:
    masked = Redactor([secret]).text(f"{before}{secret}{after}")
    assert all(secret not in part for part in masked.split(MASK))


def test_short_secrets_are_rejected_instead_of_masking_everything() -> None:
    with pytest.raises(ValueError, match="too short"):
        Redactor(["ab"])


def test_internal_error_exits_two_without_its_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("dsn=secret")

    monkeypatch.setattr(cli, "run_suite", broken)
    assert cli.main(["demo", "--profile", "healthy"]) == 2
    captured = capsys.readouterr()
    assert "RuntimeError" in captured.err
    assert "secret" not in captured.err + captured.out


def test_background_task_errors_do_not_print_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "noisy.py").write_text(
        "import asyncio, gc\n"
        "from contextlib import asynccontextmanager\n"
        "from mamori.integrations.reference import ReferenceAdapter\n"
        "async def fail():\n"
        "    raise RuntimeError('dsn=hunter2')\n"
        "@asynccontextmanager\n"
        "async def factory(env):\n"
        "    task = asyncio.create_task(fail())\n"
        "    await asyncio.sleep(0)\n"
        "    del task\n"
        "    gc.collect()\n"
        "    adapter = ReferenceAdapter(env)\n"
        "    yield adapter\n"
        "    adapter.close()\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    cli.main(["run", "--adapter", "noisy:factory"])
    captured = capfd.readouterr()
    assert "hunter2" not in captured.err + captured.out
    assert "RuntimeError" in captured.err


def test_all_scenarios_can_be_selected_together(tmp_path: Path) -> None:
    path = tmp_path / "all.json"
    assert cli.main(["run", "--scenario", "all", "--json", str(path)]) == 0
    names = [r["scenario"] for r in json.loads(path.read_text(encoding="utf-8"))["results"]]
    assert names == [s.value for s in ScenarioId]
    assert cli.main(["replay", str(path)]) == 0
    assert cli.main(["demo", "--profile", "faulty", "--scenario", "all"]) == 1
