"""Drives the real ``llama_index.core`` ingestion pipeline with its in-memory stores.

Upstream classes are subclassed only to call the fault controller before delegating. No global
state or upstream module is patched.

``IngestionPipeline`` has no operation that deletes one document. ``delete`` therefore calls the
same public store methods that the pipeline's own ``UPSERTS_AND_DELETE`` strategy uses. Results of
the deletion contract describe that composition, not a guarantee LlamaIndex documents.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.core.bridge.pydantic import PrivateAttr
from llama_index.core.ingestion import DocstoreStrategy, IngestionPipeline
from llama_index.core.node_parser import SentenceSplitter
from llama_index.core.schema import BaseNode, Document, MetadataMode
from llama_index.core.storage.docstore import SimpleDocumentStore
from llama_index.core.vector_stores import SimpleVectorStore
from llama_index.core.vector_stores.types import BasePydanticVectorStore, VectorStoreQuery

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

VERIFIED_VERSIONS = {"llama-index-core": ("0.14.23", "0.14.26")}


class DeterministicEmbedding(BaseEmbedding):
    _faults: FaultController = PrivateAttr()

    def __init__(self, faults: FaultController) -> None:
        super().__init__(model_name="mamori-deterministic")
        self._faults = faults

    def _get_query_embedding(self, query: str) -> list[float]:
        return embed(query)

    async def _aget_query_embedding(self, query: str) -> list[float]:
        return embed(query)

    def _get_text_embedding(self, text: str) -> list[float]:
        return embed(text)

    async def _aget_text_embeddings(self, texts: list[str]) -> list[list[float]]:
        await self._faults.reach(Boundary.EMBED)
        return [embed(text) for text in texts]


class _VectorStore(SimpleVectorStore):
    """``SimpleVectorStore`` keeps vectors but not text, so remember the text of each node id.

    The ledger only translates ids to text. Which ids exist always comes from the real store.
    """

    _texts: dict[str, str] = PrivateAttr(default_factory=dict)

    async def async_add(self, nodes: Sequence[BaseNode], **kwargs: Any) -> list[str]:
        for node in nodes:
            self._texts[node.node_id] = node.get_content(metadata_mode=MetadataMode.NONE)
        return await super().async_add(nodes, **kwargs)

    def observed(self, node_ids: Sequence[str]) -> list[ObservedChunk]:
        return [ObservedChunk(node_id, self._texts.get(node_id, "")) for node_id in node_ids]


class InstrumentedDocumentStore(SimpleDocumentStore):
    """Signals the first docstore write that follows the vector store write."""

    def __init__(self, faults: FaultController) -> None:
        super().__init__()
        self._faults = faults

    async def aset_document_hashes(self, doc_hashes: dict[str, str]) -> None:
        await self._faults.reach(Boundary.COMMIT)
        await super().aset_document_hashes(doc_hashes)

    async def async_add_documents(self, *args: Any, **kwargs: Any) -> None:
        await self._faults.reach(Boundary.COMMIT)
        await super().async_add_documents(*args, **kwargs)


class PipelineAdapter:
    """The parts of an ``IngestionPipeline`` adapter that do not depend on the vector store."""

    def __init__(
        self,
        env: Environment,
        vectors: BasePydanticVectorStore,
        strategy: DocstoreStrategy,
        reuse_pipeline: bool,
    ) -> None:
        self._env = env
        self._strategy = strategy
        self._store = vectors
        self._documents = InstrumentedDocumentStore(env.faults)
        self._embedding = DeterministicEmbedding(env.faults)
        self._shared = self._pipeline() if reuse_pipeline else None

    def _pipeline(self) -> IngestionPipeline:
        return IngestionPipeline(
            transformations=[SentenceSplitter(chunk_size=80, chunk_overlap=0), self._embedding],
            docstore=self._documents,
            vector_store=self._store,
            docstore_strategy=self._strategy,
        )

    def _capabilities(self) -> frozenset[Capability]:
        capabilities = {
            Capability.DELETE,
            Capability.INVENTORY,
            Capability.RETRIEVE,
            Capability.MANIFEST,
        }
        if self._strategy is DocstoreStrategy.UPSERTS:
            capabilities.add(Capability.REPLACE)
        return frozenset(capabilities)

    async def ingest(self, document: SourceDocument) -> None:
        pipeline = self._shared or self._pipeline()
        await pipeline.arun(documents=[Document(text=document.text, id_=document.document_id)])

    async def delete(self, document_id: str) -> None:
        await self._documents.adelete_document(document_id, raise_error=False)
        await self._store.adelete(document_id)

    async def in_manifest(self, document_id: str) -> bool:
        return await self._documents.aget_document_hash(document_id) is not None


class LlamaIndexAdapter(PipelineAdapter):
    def __init__(self, env: Environment, strategy: DocstoreStrategy, reuse_pipeline: bool) -> None:
        self._vectors = _VectorStore()
        super().__init__(env, self._vectors, strategy, reuse_pipeline)

    def describe(self) -> AdapterDescription:
        return AdapterDescription(
            name="llamaindex",
            target=Target(self._env.collection),
            capabilities=self._capabilities(),
            # SimpleVectorStore stores every chunk in one call, so a write cannot be partial.
            boundaries=frozenset({Boundary.EMBED, Boundary.COMMIT}),
            distributions=("llama-index-core",),
            verified_versions=VERIFIED_VERSIONS,
            notes=(
                "Deletion is composed by the adapter from public vector store and docstore calls.",
                "Retrieval is a SimpleVectorStore query, not a LlamaIndex query engine.",
                "A new pipeline object is built for each ingest unless reuse-pipeline=true.",
            ),
        )

    async def inventory(self) -> Sequence[ObservedChunk]:
        return self._vectors.observed(list(self._vectors.data.embedding_dict))

    async def retrieve(self, query: str, top_k: int) -> Sequence[ObservedChunk]:
        embedding = await self._embedding.aget_query_embedding(query)
        result = await self._vectors.aquery(
            VectorStoreQuery(query_embedding=embedding, similarity_top_k=top_k)
        )
        return self._vectors.observed(result.ids or [])


def factory(*, strategy: str = "upserts", reuse_pipeline: bool = False) -> AdapterFactory:
    @asynccontextmanager
    async def open_adapter(env: Environment) -> AsyncIterator[LlamaIndexAdapter]:
        yield LlamaIndexAdapter(env, DocstoreStrategy(strategy), reuse_pipeline)

    return open_adapter
