from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from mamori import documents
from mamori.cli import main


def report(tmp_path: Path, *argv: str) -> tuple[int, dict]:
    path = tmp_path / "report.json"
    code = main([*argv, "--json", str(path)])
    return code, json.loads(path.read_text(encoding="utf-8"))


def test_healthy_demo_exits_zero(tmp_path: Path) -> None:
    code, data = report(tmp_path, "demo", "--profile", "healthy")
    assert (code, data["status"], data["exit_code"]) == (0, "pass", 0)
    assert data["schema_version"] == "1.0"
    assert len(data["results"]) == 3


def test_faulty_demo_exits_one_with_every_contract_violated(tmp_path: Path) -> None:
    code, data = report(tmp_path, "demo", "--profile", "faulty")
    assert code == 1
    assert [r["status"] for r in data["results"]] == ["violation"] * 3


def test_incomplete_outranks_violation(tmp_path: Path) -> None:
    code, data = report(tmp_path, "run", "--adapter", "reference-faulty", "--occurrence", "9")
    assert (code, data["status"]) == (2, "incomplete")


def test_report_records_versions_receipts_and_schedule_without_document_text(
    tmp_path: Path,
) -> None:
    _, data = report(tmp_path, "demo", "--profile", "faulty")
    assert data["environment"]["python"]
    assert "rag-mamori" in data["dependencies"]
    for result in data["results"]:
        assert result["schedule"]
        assert all(fault["fired"] for fault in result["faults"])
    rendered = json.dumps(data, ensure_ascii=False)
    for document in documents.CORPUS:
        assert not any(section in rendered for section in document.sections)
        assert document.query not in rendered


def test_junit_maps_statuses(tmp_path: Path) -> None:
    path = tmp_path / "junit.xml"
    assert main(["demo", "--profile", "faulty", "--junit", str(path)]) == 1
    root = ET.parse(path).getroot()  # noqa: S314 - our own output
    assert root.tag == "testsuites"
    assert int(root.get("failures", 0)) > 0
    assert root.get("errors") == "0"
    names = {p.get("name") for p in root.iter("property")}
    assert {"schema_version", "schedule", "faults", "dependency.rag-mamori"} <= names

    main(["run", "--adapter", "reference", "--occurrence", "9", "--junit", str(path)])
    root = ET.parse(path).getroot()  # noqa: S314 - our own output
    assert int(root.get("errors", 0)) == 3


def test_replay_reproduces_a_recorded_run(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    code, first = report(tmp_path, "run", "--adapter", "reference-faulty", "--retries", "3")
    again = tmp_path / "again.json"
    assert main(["replay", str(tmp_path / "report.json"), "--json", str(again)]) == code == 1
    assert json.loads(again.read_text(encoding="utf-8")) == first
    assert "same outcome as recorded" in capsys.readouterr().out


@pytest.mark.parametrize(
    "tamper",
    [
        lambda d: d.update(schema_version="9.0"),
        lambda d: d["results"][0]["schedule"].pop(),
        lambda d: d.update(results=[]),
        lambda d: d["results"][0]["spec"].update(scenario="nope"),
        lambda d: d["results"][0]["spec"].update(retries="many"),
        lambda d: d.pop("adapter"),
        lambda d: d.update(options={"defects": 3}),
    ],
)
def test_replay_refuses_reports_it_cannot_reproduce(tmp_path: Path, tamper) -> None:
    _, data = report(tmp_path, "demo", "--profile", "healthy")
    tamper(data)
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert main(["replay", str(path)]) == 2


def test_replay_never_imports_code_named_by_a_report(tmp_path: Path) -> None:
    _, data = report(tmp_path, "demo", "--profile", "healthy")
    data["adapter"] = "evil_module:factory"
    (tmp_path / "evil_module.py").write_text("raise SystemExit('imported')")
    path = tmp_path / "evil.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "mamori", "replay", str(path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "imported" not in result.stdout + result.stderr
    assert "--adapter" in result.stderr


def test_custom_adapter_is_loaded_only_from_the_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "team_adapter.py").write_text(
        "from mamori.integrations import reference\nfactory = reference.factory()\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    code, data = report(tmp_path, "run", "--adapter", "team_adapter:factory")
    assert (code, data["adapter"]) == (0, "team_adapter:factory")
    recorded = str(tmp_path / "report.json")
    assert main(["replay", recorded]) == 2
    assert main(["replay", recorded, "--adapter", "team_adapter:factory"]) == 0


@pytest.mark.parametrize(
    "argv",
    [
        ["run", "--adapter", "unknown"],
        ["run", "--adapter", "reference", "--option", "nope=1"],
        ["run", "--adapter", "missing_module_xyz:factory"],
        ["replay", "/nonexistent/report.json"],
        ["demo", "--profile", "healthy", "--json", "/nonexistent/dir/report.json"],
    ],
)
def test_usage_problems_exit_two(argv: list[str]) -> None:
    assert main(argv) == 2


@pytest.mark.parametrize("argv", [["run", "--retries", "0"], ["run", "--deadline", "0"], []])
def test_invalid_arguments_exit_two(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(argv)
    assert caught.value.code == 2


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGINT])
def test_termination_removes_temporary_storage(tmp_path: Path, sent: signal.Signals) -> None:
    (tmp_path / "stuck.py").write_text(
        "import asyncio\n"
        "from contextlib import asynccontextmanager\n"
        "from mamori.integrations.reference import ReferenceAdapter\n"
        "class Stuck(ReferenceAdapter):\n"
        "    async def delete(self, document_id):\n"
        "        print('stuck', flush=True)\n"
        "        await asyncio.Event().wait()\n"
        "@asynccontextmanager\n"
        "async def factory(env):\n"
        "    yield Stuck(env)\n"
    )
    storage = tmp_path / "tmp"
    storage.mkdir()
    argv = ["run", "--adapter", "stuck:factory", "--scenario", "delete-during-indexing"]
    with subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "mamori", *argv],
        cwd=tmp_path,
        env={**os.environ, "TMPDIR": str(storage)},
        stdout=subprocess.PIPE,
        text=True,
        # Shells start background jobs with SIGINT ignored, and children inherit that.
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    ) as process:
        assert process.stdout is not None
        assert process.stdout.readline() == "stuck\n"
        assert len(list(storage.iterdir())) == 1
        process.send_signal(sent)
        assert process.wait(timeout=20) == 2
    assert list(storage.iterdir()) == []


def test_example_adapter_reports_what_it_cannot_verify(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).parent.parent / "examples"))
    run = ["run", "--adapter", "custom_adapter:factory"]
    assert main([*run, "--scenario", "failed-initial-ingestion"]) == 0
    assert main(run) == 2
