"""Contracts executed by a real LlamaIndex pipeline against a real Qdrant server in Docker.

Set MAMORI_REQUIRE_QDRANT=1 to fail instead of skipping when Docker or the packages are missing.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from uuid import uuid4

import pytest
from conftest import failing

from mamori import documents
from mamori.adapters import Environment, ObservedChunk
from mamori.faults import Boundary, FaultController
from mamori.integrations import qdrant_server
from mamori.integrations.qdrant_server import LABEL, QdrantServer, start_server
from mamori.models import Layer, ScenarioResult, Status
from mamori.runner import run_scenario, run_suite
from mamori.scenarios import ScenarioId, ScenarioSpec


def unavailable() -> str | None:
    if not all(map(importlib.util.find_spec, ("llama_index", "qdrant_client"))):
        return "the qdrant extra is not installed"
    try:
        qdrant_server.check_docker()
    except qdrant_server.DockerUnavailable as exc:
        return str(exc)
    return None


REASON = unavailable()
if REASON and os.environ.get("MAMORI_REQUIRE_QDRANT"):
    raise RuntimeError(REASON)
pytestmark = [pytest.mark.qdrant, pytest.mark.skipif(REASON is not None, reason=str(REASON))]

REPLACE, INITIAL, DELETE, INTERRUPTED, OUT_OF_ORDER = ScenarioId
E, W, C = Boundary.EMBED, Boundary.PARTIAL_WRITE, Boundary.COMMIT
P, R, M = Layer.PHYSICAL, Layer.RETRIEVAL, Layer.MANIFEST
LOST = {(P, "previous-revision-retained"), (R, "previous-revision-served")}
MISSING = {(P, "intended-revision-complete"), (R, "intended-revision-served")}
PARTIAL = {(P, "intended-revision-complete")}
DUPLICATED = {(P, "no-duplicate-chunks")}
ORPHANED = {(P, "no-orphaned-chunks"), (R, "deleted-document-not-served")}
RESURRECTED = {(M, "document-not-resurrected")}
STALE = {(P, "other-revisions-absent"), (R, "other-revisions-not-served")}


def containers(owner: str | None = None) -> list[str]:
    label = LABEL if owner is None else f"{LABEL}={owner}"
    return subprocess.run(  # noqa: S603
        ["docker", "ps", "-aq", "--filter", f"label={label}"],  # noqa: S607
        capture_output=True,
        check=True,
        text=True,
    ).stdout.split()


@pytest.fixture(scope="module")
def server() -> Iterator[QdrantServer]:
    with asyncio.Runner() as runner:
        context = start_server()
        running = runner.run(context.__aenter__())
        try:
            yield running
        finally:
            runner.run(context.__aexit__(None, None, None))
    assert containers(running.owner) == []


def run(server: QdrantServer, scenario: ScenarioId, strategy: str, **kw: Any) -> ScenarioResult:
    from mamori.integrations.qdrant import factory

    chosen = factory(strategy=strategy, server=server)
    return asyncio.run(run_scenario(chosen, ScenarioSpec(scenario, **kw)))


@pytest.mark.parametrize(
    ("strategy", "scenario", "boundary", "expected"),
    [
        ("upserts", REPLACE, E, LOST),
        ("upserts", REPLACE, W, LOST),
        ("upserts", REPLACE, C, LOST),
        ("upserts", INITIAL, E, set()),
        ("upserts", INITIAL, W, DUPLICATED),
        ("upserts", INITIAL, C, DUPLICATED),
        ("upserts", DELETE, E, ORPHANED | RESURRECTED),
        ("upserts", DELETE, W, ORPHANED | RESURRECTED),
        ("upserts", DELETE, C, RESURRECTED),
        ("upserts", INTERRUPTED, E, LOST),
        ("upserts", INTERRUPTED, W, LOST),
        ("upserts", INTERRUPTED, C, LOST),
        ("upserts", OUT_OF_ORDER, E, STALE),
        ("upserts", OUT_OF_ORDER, W, STALE),
        ("upserts", OUT_OF_ORDER, C, STALE),
        ("duplicates_only", INITIAL, E, MISSING),
        ("duplicates_only", INITIAL, W, PARTIAL),
        ("duplicates_only", INITIAL, C, set()),
    ],
)
def test_observed_behaviour(
    server: QdrantServer,
    strategy: str,
    scenario: ScenarioId,
    boundary: Boundary,
    expected: set[tuple[Layer, str]],
) -> None:
    result = run(server, scenario, strategy, boundary=boundary)
    assert result.incomplete_reasons == ()
    assert result.faults[0].fired
    assert failing(result) == expected
    assert result.status is (Status.VIOLATION if expected else Status.PASS)


def test_partial_write_is_really_partial_on_the_server(server: QdrantServer) -> None:
    result = run(server, INITIAL, "upserts", boundary=W, occurrence=2)
    left = next(c for c in result.checks if c.name == "uncommitted-revision-absent")
    assert left.observed == "2"


def test_resubmission_repairs_an_out_of_order_update(server: QdrantServer) -> None:
    result = run(server, OUT_OF_ORDER, "upserts")
    violated = {c.phase for c in result.checks if c.status is Status.VIOLATION}
    assert violated == {"after-resume:commuting-allowance"}


def test_collections_are_removed_after_every_scenario(server: QdrantServer) -> None:
    run(server, INITIAL, "upserts")
    assert server.request("GET", "/collections")["result"]["collections"] == []


def test_readback_pages_through_everything_without_the_client_library(
    server: QdrantServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mamori.integrations import qdrant

    def node(number: int) -> str:
        return json.dumps({"text_resource": {"text": f"t{number}"}})

    monkeypatch.setattr(qdrant, "PAGE_SIZE", 2)
    path = f"/collections/mamori-{uuid4().hex}"
    server.request("PUT", path, {"vectors": {"size": 1, "distance": "Dot"}})
    try:
        points = [
            {"id": i, "vector": [1.0], "payload": {"_node_content": node(i)}} for i in range(5)
        ]
        server.request("PUT", f"{path}/points?wait=true", {"points": points})
        found = qdrant.read_collection(server, path.rpartition("/")[2])
        assert found == [ObservedChunk(str(i), f"t{i}") for i in range(5)]
        server.request("PUT", f"{path}/points?wait=true", {"points": [{"id": 9, "vector": [1.0]}]})
        unreadable = qdrant.read_collection(server, path.rpartition("/")[2])[0]
        assert (unreadable.chunk_id, unreadable.text) == ("9", "")
    finally:
        server.request("DELETE", path)


def test_ownership_needs_our_label_our_port_and_our_key(server: QdrantServer) -> None:
    from dataclasses import replace

    async def check(candidate: QdrantServer) -> bool:
        return await candidate.is_ours()

    assert asyncio.run(check(server))
    for changed in (
        replace(server, owner="someone-else"),
        replace(server, api_key="wrong-key"),
        replace(server, url="http://127.0.0.1:1"),
        replace(server, name="mamori-qdrant-missing"),
    ):
        assert not asyncio.run(check(changed))


def test_foreign_server_is_refused_before_any_write(server: QdrantServer) -> None:
    from dataclasses import replace

    result = run(replace(server, owner="someone-else"), DELETE, "upserts")
    assert [r.code for r in result.incomplete_reasons] == ["ownership-not-proven"]
    assert result.operations == ()


def test_container_is_locked_down_and_key_is_hidden(server: QdrantServer) -> None:
    assert server.api_key not in repr(server)
    details = json.loads(
        subprocess.run(  # noqa: S603
            ["docker", "inspect", server.name],  # noqa: S607
            capture_output=True,
            check=True,
            text=True,
        ).stdout
    )[0]
    assert details["HostConfig"]["CapDrop"] == ["ALL"]
    assert details["HostConfig"]["AutoRemove"] is True
    assert details["Mounts"] == []
    assert {b["HostIp"] for b in details["NetworkSettings"]["Ports"]["6333/tcp"]} == {"127.0.0.1"}
    assert details["Args"][:2] == ["--kill-after=5", str(qdrant_server.LIFETIME_SECONDS)]


def test_losing_the_server_midway_is_incomplete_and_leaves_nothing_behind() -> None:
    from mamori.integrations.qdrant import QdrantAdapter, factory

    before = containers()
    opened = factory()

    @contextlib.asynccontextmanager
    async def fragile(env: Environment) -> Any:
        async with opened(env) as adapter:
            assert isinstance(adapter, QdrantAdapter)
            original = adapter.ingest

            async def ingest(document: documents.SourceDocument) -> None:
                await original(document)
                await qdrant_server._docker("kill", adapter._server.name)

            adapter.ingest = ingest  # type: ignore[method-assign]
            yield adapter

    result = asyncio.run(run_scenario(fragile, ScenarioSpec(INITIAL)))
    assert result.status is Status.INCOMPLETE
    assert containers() == before


def test_cancelling_during_startup_leaves_no_container() -> None:
    async def scenario() -> None:
        async def start() -> None:
            async with start_server():
                pytest.fail("should have been cancelled")

        task = asyncio.create_task(start())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    before = containers()
    asyncio.run(scenario())
    assert containers() == before


def test_command_line_run_reports_versions_and_verified_isolation(tmp_path: Path) -> None:
    before = containers()
    path = tmp_path / "report.json"
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "mamori", "run", "--adapter", "qdrant", "--json", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    assert result.returncode == data["exit_code"] == 1
    assert data["isolation"] == "verified"
    assert data["versions_verified"] is True
    assert data["dependencies"]["qdrant-server"] == qdrant_server.VERSION
    assert result.stderr == ""
    assert containers() == before


@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGINT])
def test_signal_removes_the_container(tmp_path: Path, sent: signal.Signals) -> None:
    (tmp_path / "stuck.py").write_text(
        "import asyncio\n"
        "from contextlib import asynccontextmanager\n"
        "from mamori.integrations.qdrant import factory as qdrant\n"
        "@asynccontextmanager\n"
        "async def factory(env):\n"
        "    async with qdrant()(env) as adapter:\n"
        "        print(adapter._server.owner, flush=True)\n"
        "        await asyncio.Event().wait()\n"
        "        yield adapter\n"
    )
    with subprocess.Popen(
        [sys.executable, "-m", "mamori", "run", "--adapter", "stuck:factory"],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        text=True,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    ) as process:
        assert process.stdout is not None
        owner = process.stdout.readline().strip()
        assert len(containers(owner)) == 1
        process.send_signal(sent)
        assert process.wait(timeout=20) == 2
    assert containers(owner) == []


def test_api_key_is_registered_for_redaction(server: QdrantServer, tmp_path: Path) -> None:
    from mamori.integrations.qdrant import factory

    async def check() -> str:
        env = Environment(tmp_path, f"mamori-{uuid4().hex}", FaultController())
        async with factory(server=server)(env) as adapter:
            await adapter.ingest(documents.REMOTE_WORK)
            return env.secrets.text(f"key {server.api_key}")

    assert server.api_key not in asyncio.run(check())
    report = asyncio.run(run_suite("qdrant", factory(server=server), [ScenarioSpec(INITIAL)]))
    assert server.api_key not in repr(report)


def test_readback_that_disagrees_with_the_exact_count_is_rejected() -> None:
    from mamori.integrations.qdrant import InconsistentReadback, read_collection

    class Server(qdrant_server.QdrantServer):
        def request(self, method: str, path: str, *args: Any, **kwargs: Any) -> Any:
            if path.endswith("/count"):
                return {"result": {"count": 1}}
            return {"result": {"points": [], "next_page_offset": None}}

    with pytest.raises(InconsistentReadback):
        read_collection(Server("name", "owner", "http://127.0.0.1:1", "unused"), "collection")


@pytest.mark.parametrize(("anonymous", "ours"), [(401, True), (500, False), (200, False)])
def test_server_must_refuse_requests_without_the_key(
    anonymous: int, ours: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Server(qdrant_server.QdrantServer):
        def request(self, *args: Any, authenticate: bool = True, **kwargs: Any) -> Any:
            if not authenticate and anonymous != 200:
                raise HTTPError(self.url, anonymous, "refused", Message(), None)
            return {}

    async def label(*_: str) -> str:
        return "owner"

    async def url(_: str) -> str:
        return "http://127.0.0.1:1"

    monkeypatch.setattr(qdrant_server, "_docker", label)
    monkeypatch.setattr(qdrant_server, "_published_url", url)
    assert asyncio.run(Server("name", "owner", "http://127.0.0.1:1", "key").is_ours()) is ours


def test_remote_docker_daemon_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(qdrant_server.shutil, "which", lambda _: "docker")
    monkeypatch.setattr(qdrant_server, "_run", lambda *_: "ssh://build-host")
    with pytest.raises(qdrant_server.DockerUnavailable, match="only a local Docker daemon"):
        qdrant_server.check_docker()


def test_unexpected_server_version_is_refused() -> None:
    class Server(qdrant_server.QdrantServer):
        def request(self, *args: Any, **kwargs: Any) -> Any:
            return {"version": "0.0.0"}

    with pytest.raises(qdrant_server.ServerError):
        asyncio.run(qdrant_server._wait_until_ready(Server("n", "o", "http://127.0.0.1:1", "k")))


def test_shared_server_example_runs_every_contract_at_every_boundary() -> None:
    example = Path(__file__).parents[1] / "examples" / "qdrant_shared_server.py"
    done = subprocess.run(  # noqa: S603
        [sys.executable, str(example)], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0
    assert len(done.stdout.splitlines()) == 15
    assert "incomplete" not in done.stdout
