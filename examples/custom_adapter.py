"""Minimal adapter for your own pipeline.

Run it from this directory:

    mamori run --adapter custom_adapter:factory --scenario failed-initial-ingestion

This toy index has no delete or replace operation, so it does not declare them. The other two
contracts therefore report "unsupported-capability" and exit 2 instead of passing.
"""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

from mamori.adapters import AdapterDescription, Capability, Environment, ObservedChunk, Target
from mamori.documents import SourceDocument
from mamori.embedding import embed
from mamori.faults import Boundary


class DictionaryAdapter:
    def __init__(self, env: Environment) -> None:
        self.env = env
        self.index: dict[str, tuple[str, list[float]]] = {}

    def describe(self) -> AdapterDescription:
        return AdapterDescription(
            name="dictionary",
            # Create resources under env.directory or with a name that starts with env.collection.
            # If they live on a server, also implement verify_ownership() and register every
            # credential with env.secrets.add(). mamori/integrations/qdrant.py shows both.
            target=Target(self.env.collection),
            capabilities=frozenset({Capability.INVENTORY, Capability.RETRIEVE}),
            boundaries=frozenset({Boundary.EMBED}),
        )

    async def ingest(self, document: SourceDocument) -> None:
        # Call the controller where the real embedding request happens.
        await self.env.faults.reach(Boundary.EMBED)
        for number, text in enumerate(document.sections):
            self.index[f"{document.document_id}/{number}"] = (text, embed(text))

    async def inventory(self) -> Sequence[ObservedChunk]:
        return [ObservedChunk(key, text) for key, (text, _) in self.index.items()]

    async def retrieve(self, query: str, top_k: int) -> Sequence[ObservedChunk]:
        wanted = embed(query)

        def score(key: str) -> float:
            return sum(a * b for a, b in zip(wanted, self.index[key][1], strict=True))

        best = sorted(self.index, key=score, reverse=True)[:top_k]
        return [ObservedChunk(key, self.index[key][0]) for key in best]


@asynccontextmanager
async def factory(env: Environment) -> AsyncIterator[DictionaryAdapter]:
    adapter = DictionaryAdapter(env)
    try:
        yield adapter
    finally:
        adapter.index.clear()  # Close clients and drop collections here.
