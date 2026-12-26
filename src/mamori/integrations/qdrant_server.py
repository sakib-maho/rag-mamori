"""Starts a disposable Qdrant server in Docker and proves that it is ours.

The container gets a random name, a random label and a random API key. It listens on a random
loopback port, keeps its data in memory, and stops by itself after ``LIFETIME_SECONDS`` even if
this process is killed. Only the container created here is ever removed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import shutil
import subprocess
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

VERSION = "1.21.0"
DIGEST = "sha256:2cbc4543e574deb7df55e41eea0acfe577765ed5c3eebd850e9b6000466aeb23"
IMAGE = f"qdrant/qdrant:v{VERSION}@{DIGEST}"
LABEL = "io.github.sakib-maho.rag-mamori.owner"
LIFETIME_SECONDS = 900

_open = build_opener(ProxyHandler({})).open  # Never send the key through a configured proxy.


class DockerUnavailable(Exception):
    """Docker cannot run the pinned image. The message is safe to print."""


class ServerError(Exception):
    """The server could not be started, identified or removed."""


def check_docker() -> None:
    """Raise DockerUnavailable unless a local daemon already has the pinned image."""
    if shutil.which("docker") is None:
        raise DockerUnavailable("the docker command was not found")
    try:
        host = _run("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
        if not host.startswith(("unix://", "npipe://")):
            raise DockerUnavailable("only a local Docker daemon is allowed, not a remote one")
        _run("version", "--format", "{{.Server.Version}}")
    except (subprocess.SubprocessError, OSError):
        raise DockerUnavailable("the Docker daemon is not running") from None
    try:
        _run("image", "inspect", "--format", "{{.Id}}", IMAGE)
    except (subprocess.SubprocessError, OSError):
        raise DockerUnavailable(f"pull the pinned image first: docker pull {IMAGE}") from None


def _run(*arguments: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed arguments, no shell
        ["docker", *arguments],  # noqa: S607 - docker is looked up on PATH on purpose
        capture_output=True,
        check=True,
        text=True,
        timeout=15,
    ).stdout.strip()


@dataclass(frozen=True)
class QdrantServer:
    name: str
    owner: str
    url: str
    api_key: str = field(repr=False)

    def request(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None = None,
        *,
        authenticate: bool = True,
    ) -> Any:
        """Plain HTTP, independent of qdrant-client and of the code under test. Blocks."""
        headers = {"Content-Type": "application/json"}
        if authenticate:
            headers["api-key"] = self.api_key
        data = None if body is None else json.dumps(body).encode()
        request = Request(self.url + path, data, headers, method=method)  # noqa: S310
        with _open(request, timeout=10) as response:
            return json.load(response)

    async def is_ours(self) -> bool:
        """The container carries our label, and the port accepts our key and nothing else."""
        try:
            label = await _docker(
                "inspect", "--format", f'{{{{index .Config.Labels "{LABEL}"}}}}', self.name
            )
            if label != self.owner or await _published_url(self.name) != self.url:
                return False
            await asyncio.to_thread(self.request, "GET", "/collections")
        except (ServerError, OSError, ValueError):
            return False
        try:
            await asyncio.to_thread(self.request, "GET", "/collections", authenticate=False)
        except HTTPError as error:
            return error.code == 401
        except (OSError, ValueError):
            return False
        return False


async def _docker(*arguments: str, environment: Mapping[str, str] | None = None) -> str:
    process = await asyncio.create_subprocess_exec(
        "docker",
        *arguments,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={**os.environ, **(environment or {})},
        # Ctrl-C must reach us, not the docker command that is cleaning up for us.
        start_new_session=True,
    )
    output, _ = await process.communicate()
    if process.returncode != 0:
        raise ServerError(arguments[0])
    return output.decode().strip()


async def _published_url(name: str) -> str:
    bindings = json.loads(
        await _docker("inspect", "--format", "{{json .NetworkSettings.Ports}}", name)
    ).get("6333/tcp")
    if not bindings or len(bindings) != 1 or bindings[0]["HostIp"] != "127.0.0.1":
        raise ServerError("ports")
    return f"http://127.0.0.1:{bindings[0]['HostPort']}"


async def _remove(name: str) -> None:
    with contextlib.suppress(ServerError):
        await _docker("rm", "--force", "--volumes", name)
    # "--rm" may still be finishing on the daemon's side.
    for _ in range(40):
        if not await _docker("ps", "--all", "--quiet", "--filter", f"name=^{name}$"):
            return
        await asyncio.sleep(0.05)
    raise ServerError("remove")


@asynccontextmanager
async def start_server() -> AsyncIterator[QdrantServer]:
    owner = secrets.token_hex(16)
    name = f"mamori-qdrant-{owner}"
    api_key = secrets.token_urlsafe(32)
    creation = asyncio.create_task(
        _docker(
            "run",
            "--detach",
            "--rm",
            "--pull=never",
            f"--name={name}",
            f"--label={LABEL}={owner}",
            "--publish=127.0.0.1::6333",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--memory=1g",
            "--tmpfs=/qdrant/storage",
            "--tmpfs=/qdrant/snapshots",
            # Only the variable's name is on the command line. Its value is inherited.
            "--env=QDRANT__SERVICE__API_KEY",
            "--env=QDRANT__TELEMETRY_DISABLED=true",
            "--entrypoint=timeout",
            IMAGE,
            "--kill-after=5",
            str(LIFETIME_SECONDS),
            "./entrypoint.sh",
            environment={"QDRANT__SERVICE__API_KEY": api_key},
        )
    )
    try:
        await asyncio.shield(creation)
        server = QdrantServer(name, owner, await _published_url(name), api_key)
        await _wait_until_ready(server)
        yield server
    finally:
        # If we were cancelled while Docker was creating the container, let it finish first.
        # Otherwise the container could appear after we tried to remove it.
        await asyncio.wait({creation})
        if not creation.cancelled():
            creation.exception()
        await _remove(name)


async def _wait_until_ready(server: QdrantServer) -> None:
    """Poll until the process answers. The scenario deadline bounds the wait."""
    while True:
        try:
            answer = await asyncio.to_thread(server.request, "GET", "/")
        except (OSError, ValueError):
            await asyncio.sleep(0.05)
            continue
        if answer.get("version") != VERSION:
            raise ServerError("version")
        return
