"""LlamaIndex: a docstore failure after the vector write makes a retry duplicate every chunk.

Needs only llama-index-core. No API key, no network, no RAG Mamori.

    python -m pip install llama-index-core==0.14.26
    python llamaindex_docstore_failure_duplicates.py

Exit code 1 means duplicates were observed, 0 means they were not.
"""

import asyncio
import sys
from importlib.metadata import version

from llama_index.core.embeddings.mock_embed_model import MockEmbedding
from llama_index.core.ingestion import DocstoreStrategy, IngestionPipeline
from llama_index.core.node_parser import SentenceSplitter
from llama_index.core.schema import Document
from llama_index.core.storage.docstore import SimpleDocumentStore
from llama_index.core.vector_stores import SimpleVectorStore


class FailsOnce(SimpleDocumentStore):
    """A docstore whose first document write fails, like a dropped database connection."""

    failures_left = 1

    def _fail(self):
        if self.failures_left:
            self.failures_left -= 1
            raise ConnectionError("injected")

    def add_documents(self, *args, **kwargs):
        self._fail()
        return super().add_documents(*args, **kwargs)

    async def async_add_documents(self, *args, **kwargs):
        self._fail()
        return await super().async_add_documents(*args, **kwargs)

    def set_document_hashes(self, *args, **kwargs):
        self._fail()
        return super().set_document_hashes(*args, **kwargs)

    async def aset_document_hashes(self, *args, **kwargs):
        self._fail()
        return await super().aset_document_hashes(*args, **kwargs)


def ingest(docstore, vector_store, use_async):
    # A new pipeline object per attempt, as after a worker restart.
    pipeline = IngestionPipeline(
        transformations=[SentenceSplitter(), MockEmbedding(embed_dim=4)],
        docstore=docstore,
        vector_store=vector_store,
        docstore_strategy=DocstoreStrategy.UPSERTS,
    )
    documents = [Document(text="One short document, one chunk.", id_="doc-1")]
    if use_async:
        asyncio.run(pipeline.arun(documents=documents))
    else:
        pipeline.run(documents=documents)


def attempt(use_async):
    docstore, vector_store = FailsOnce(), SimpleVectorStore()
    try:
        ingest(docstore, vector_store, use_async)
    except ConnectionError:
        pass
    else:
        raise SystemExit("the injected failure did not surface")
    after_failure = len(vector_store.data.embedding_dict)
    ingest(docstore, vector_store, use_async)
    after_retry = len(vector_store.data.embedding_dict)
    ingest(docstore, vector_store, use_async)
    after_second_retry = len(vector_store.data.embedding_dict)
    return after_failure, after_retry, after_second_retry


print("llama-index-core", version("llama-index-core"))
duplicated = False
for name, use_async in (("run", False), ("arun", True)):
    counts = attempt(use_async)
    duplicated |= counts[1] > 1
    print(f"{name:<5} vectors after failure, retry, second retry: {counts} (one chunk expected)")
sys.exit(1 if duplicated else 0)
