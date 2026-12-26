"""Drives the real ``langchain_core.indexing`` API with its in-memory store and record manager.

Upstream classes are subclassed only to call the fault controller before delegating, and to replace
the record manager's wall clock with a counter so that cleanup never depends on clock resolution.

Deletion uses the documented route: ``aindex(..., cleanup="full")`` over the documents that remain
in the source. No documented guarantee was found for overlapping indexing runs, so results of the
deletion contract describe that composition.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from itertools import count
from typing import Any, Literal

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.indexing import InMemoryRecordManager, aindex
from langchain_core.vectorstores import InMemoryVectorStore

from mamori.adapters import (
    AdapterDescription,
    AdapterFactory,
    Capability,
    Environment,
    ObservedChunk,
    Target,
)
from mamori.documents import SourceDocument
from mamori.embedding import embed
from mamori.faults import Boundary, FaultController
from mamori.integrations.batches import batch_written, expect_batches

SMALLEST_DOCUMENT = 3
"""Clauses in the shortest built-in document. Two batches are needed for a partial write."""

VERIFIED_VERSIONS = {"langchain-core": ("1.9.6",)}


class _Embedding(Embeddings):
    def __init__(self, faults: FaultController) -> None:
        self._faults = faults

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return embed(text)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        await self._faults.reach(Boundary.EMBED)
        return self.embed_documents(texts)


class _VectorStore(InMemoryVectorStore):
    def __init__(self, faults: FaultController) -> None:
        super().__init__(_Embedding(faults))
        self._faults = faults

    async def aadd_documents(
        self, documents: list[Document], ids: list[str] | None = None, **kwargs: Any
    ) -> list[str]:
        added = await super().aadd_documents(documents, ids, **kwargs)
        await batch_written(self._faults)
        return added


class _RecordManager(InMemoryRecordManager):
    def __init__(self, namespace: str, faults: FaultController) -> None:
        super().__init__(namespace)
        self._faults = faults
        self._ticks = count(1)

    def get_time(self) -> float:
        return float(next(self._ticks))

    async def aupdate(
        self,
        keys: Sequence[str],
        *,
        group_ids: Sequence[str | None] | None = None,
        time_at_least: float | None = None,
    ) -> None:
        # aindex passes group_ids only when it records chunks it has just written.
        if group_ids is not None:
            await self._faults.reach(Boundary.COMMIT)
        await super().aupdate(keys, group_ids=group_ids, time_at_least=time_at_least)


class LangChainAdapter:
    def __init__(self, env: Environment, batch_size: int = 100) -> None:
        self._env = env
        self._batch_size = batch_size
        self._vectors = _VectorStore(env.faults)
        self._records = _RecordManager(env.collection, env.faults)
        self._source: dict[str, SourceDocument] = {}

    def describe(self) -> AdapterDescription:
        boundaries = {Boundary.EMBED, Boundary.COMMIT}
        if self._batch_size <= SMALLEST_DOCUMENT // 2:
            boundaries.add(Boundary.PARTIAL_WRITE)
        return AdapterDescription(
            name="langchain",
            target=Target(self._env.collection),
            capabilities=frozenset(
                {
                    Capability.REPLACE,
                    Capability.DELETE,
                    Capability.INVENTORY,
                    Capability.RETRIEVE,
                    Capability.MANIFEST,
                }
            ),
            boundaries=frozenset(boundaries),
            distributions=("langchain-core",),
            verified_versions=VERIFIED_VERSIONS,
            notes=(
                "Ingest is aindex with cleanup=incremental; each clause is one chunk.",
                "Deletion is aindex with cleanup=full over the remaining source documents.",
                f"aindex runs with batch_size={self._batch_size}.",
                "The record manager clock is replaced by a counter.",
            ),
        )

    async def ingest(self, document: SourceDocument) -> None:
        await self._index([document], "incremental")
        self._source[document.document_id] = document

    async def delete(self, document_id: str) -> None:
        self._source.pop(document_id, None)
        await self._index(list(self._source.values()), "full")

    async def _index(
        self, documents: Sequence[SourceDocument], cleanup: Literal["incremental", "full"]
    ) -> None:
        chunks = [
            Document(page_content=section, metadata={"source": document.document_id})
            for document in documents
            for section in document.sections
        ]
        with expect_batches(len(chunks), self._batch_size):
            await aindex(
                chunks,
                self._records,
                self._vectors,
                batch_size=self._batch_size,
                cleanup=cleanup,
                source_id_key="source",
                key_encoder="sha256",
            )

    async def inventory(self) -> Sequence[ObservedChunk]:
        return [ObservedChunk(key, entry["text"]) for key, entry in self._vectors.store.items()]

    async def retrieve(self, query: str, top_k: int) -> Sequence[ObservedChunk]:
        found = await self._vectors.asimilarity_search(query, k=top_k)
        return [ObservedChunk(document.id or "", document.page_content) for document in found]

    async def in_manifest(self, document_id: str) -> bool:
        return bool(await self._records.alist_keys(group_ids=[document_id]))


def factory(*, batch_size: int = 100) -> AdapterFactory:
    @asynccontextmanager
    async def open_adapter(env: Environment) -> AsyncIterator[LangChainAdapter]:
        yield LangChainAdapter(env, batch_size)

    return open_adapter
