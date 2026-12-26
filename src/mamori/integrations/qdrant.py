"""Drives the real LlamaIndex ingestion pipeline against a real Qdrant server.

Chunks are written by ``llama-index-vector-stores-qdrant`` one point per request, so the server
has acknowledged some of a document before a ``partial-write`` fault. Search goes through a
LlamaIndex retriever. The physical inventory is read over plain HTTP, without LlamaIndex or
qdrant-client.

The LlamaIndex document store stays in memory. Deletion is composed as described in
``mamori.integrations.llamaindex``.
"""

from __future__ import annotations

import asyncio
import json
import warnings
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any
from urllib.error import HTTPError

from llama_index.core import VectorStoreIndex
from llama_index.core.ingestion import DocstoreStrategy
from llama_index.core.schema import BaseNode, MetadataMode
from llama_index.vector_stores.qdrant import QdrantVectorStore
from qdrant_client import AsyncQdrantClient

from mamori.adapters import AdapterDescription, AdapterFactory, Environment, ObservedChunk, Target
from mamori.faults import Boundary, FaultController
from mamori.integrations.batches import batch_written, expect_batches
from mamori.integrations.llamaindex import PipelineAdapter
from mamori.integrations.qdrant_server import DIGEST, VERSION, QdrantServer, start_server

VERIFIED_VERSIONS = {
    "llama-index-core": ("0.14.26",),
    "llama-index-vector-stores-qdrant": ("0.11.0",),
    "qdrant-client": ("1.21.0",),
    "qdrant-server": (VERSION,),
}
PAGE_SIZE = 64
NODE_KEY = "_node_content"
"""Payload field in which LlamaIndex stores each node, including its text, as JSON."""


class InconsistentReadback(Exception):
    """Two independent ways of reading the collection disagree."""


class _Client(AsyncQdrantClient):
    def __init__(self, server: QdrantServer, faults: FaultController) -> None:
        with warnings.catch_warnings():
            # The connection never leaves the loopback interface.
            warnings.filterwarnings("ignore", message="Api key is used with an insecure")
            super().__init__(
                url=server.url, api_key=server.api_key, trust_env=False, check_compatibility=False
            )
        self._faults = faults

    async def upsert(self, *args: Any, **kwargs: Any) -> Any:
        result = await super().upsert(*args, **kwargs)
        await batch_written(self._faults)
        return result


class _VectorStore(QdrantVectorStore):
    def __init__(self, collection: str, client: AsyncQdrantClient) -> None:
        super().__init__(collection_name=collection, aclient=client, batch_size=1)

    async def async_add(
        self, nodes: Sequence[BaseNode], shard_identifier: Any | None = None, **kwargs: Any
    ) -> list[str]:
        with expect_batches(len(nodes), self.batch_size):
            return await super().async_add(list(nodes), shard_identifier, **kwargs)


class QdrantAdapter(PipelineAdapter):
    def __init__(
        self,
        env: Environment,
        server: QdrantServer,
        client: AsyncQdrantClient,
        strategy: DocstoreStrategy,
        reuse_pipeline: bool,
    ) -> None:
        self._server = server
        self._vectors = _VectorStore(env.collection, client)
        super().__init__(env, self._vectors, strategy, reuse_pipeline)

    def describe(self) -> AdapterDescription:
        return AdapterDescription(
            name="qdrant",
            target=Target(self._env.collection, endpoint=self._server.url),
            capabilities=self._capabilities(),
            boundaries=frozenset(Boundary),
            distributions=(
                "llama-index-core",
                "llama-index-vector-stores-qdrant",
                "qdrant-client",
            ),
            services={"qdrant-server": VERSION},
            verified_versions=VERIFIED_VERSIONS,
            notes=(
                f"Qdrant runs in a disposable container from image digest {DIGEST}.",
                "Points are written one per request. The LlamaIndex docstore is in memory.",
                "Deletion is composed by the adapter from public vector store and docstore calls.",
                "A new pipeline object is built for each ingest unless reuse-pipeline=true.",
            ),
        )

    async def verify_ownership(self) -> bool:
        return await self._server.is_ours()

    async def inventory(self) -> Sequence[ObservedChunk]:
        return await asyncio.to_thread(read_collection, self._server, self._env.collection)

    async def retrieve(self, query: str, top_k: int) -> Sequence[ObservedChunk]:
        index = VectorStoreIndex.from_vector_store(self._vectors, embed_model=self._embedding)
        found = await index.as_retriever(similarity_top_k=top_k).aretrieve(query)
        return [
            ObservedChunk(hit.node.node_id, hit.node.get_content(metadata_mode=MetadataMode.NONE))
            for hit in found
        ]


def read_collection(server: QdrantServer, collection: str) -> list[ObservedChunk]:
    """Scroll through every point and cross-check the number against an exact count."""
    points = f"/collections/{collection}/points"
    chunks: list[ObservedChunk] = []
    offset: object = None
    try:
        while True:
            page = server.request(
                "POST",
                f"{points}/scroll",
                {"limit": PAGE_SIZE, "with_payload": [NODE_KEY], "offset": offset},
            )["result"]
            chunks += [
                ObservedChunk(str(point["id"]), _node_text(point["payload"]))
                for point in page["points"]
            ]
            offset = page["next_page_offset"]
            if offset is None:
                break
        count = server.request("POST", f"{points}/count", {"exact": True})["result"]["count"]
    except HTTPError as error:
        if error.code == 404:
            return []  # The pipeline creates the collection on its first write.
        raise
    if count != len(chunks):
        raise InconsistentReadback
    return sorted(chunks, key=lambda chunk: chunk.text)


def _node_text(payload: dict[str, str]) -> str:
    """The stored text, or nothing if the format is unknown. Unknown text is never a pass."""
    try:
        node = json.loads(payload[NODE_KEY])
        return str(node.get("text") or node["text_resource"]["text"])
    except (KeyError, TypeError, ValueError):
        return ""


def factory(
    *,
    strategy: str = "upserts",
    reuse_pipeline: bool = False,
    server: QdrantServer | None = None,
) -> AdapterFactory:
    """Start a server for each scenario, or use one already started with ``start_server``."""

    @asynccontextmanager
    async def open_adapter(env: Environment) -> AsyncIterator[QdrantAdapter]:
        async with AsyncExitStack() as stack:
            running = server or await stack.enter_async_context(start_server())
            env.secrets.add(running.api_key)
            client = _Client(running, env.faults)
            stack.push_async_callback(client.close)
            stack.push_async_callback(_drop_collection, running, env.collection)
            yield QdrantAdapter(env, running, client, DocstoreStrategy(strategy), reuse_pipeline)

    return open_adapter


async def _drop_collection(server: QdrantServer, collection: str) -> None:
    """Delete this run's collection, which has a random name, and check that it is gone."""
    await asyncio.to_thread(server.request, "DELETE", f"/collections/{collection}")
    try:
        await asyncio.to_thread(server.request, "GET", f"/collections/{collection}")
    except HTTPError as error:
        if error.code == 404:
            return
        raise
    raise InconsistentReadback
