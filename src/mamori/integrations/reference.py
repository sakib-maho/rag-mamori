"""Reference ingestion system backed by a temporary SQLite file.

It calibrates the contracts: the healthy form must pass them, and each deliberate defect must
make its own contract fail. It is a small model, not an implementation of any third-party system.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator, Collection, Sequence
from contextlib import asynccontextmanager
from enum import StrEnum

from mamori.adapters import (
    AdapterDescription,
    AdapterFactory,
    Availability,
    Capability,
    Environment,
    ObservedChunk,
    Target,
)
from mamori.documents import SourceDocument
from mamori.embedding import embed
from mamori.faults import Boundary


class Defect(StrEnum):
    EAGER_DELETE = "eager-delete"
    """Drops the old revision before the new one is ready."""
    EAGER_HASH = "eager-hash"
    """Remembers a revision as processed before it is indexed."""
    LATE_WRITE = "late-write"
    """Writes to the index without checking that the document was deleted or updated meanwhile."""
    UNSTABLE_IDS = "unstable-ids"
    """Writes chunks before commit under identifiers that change on every attempt."""


FAULTY_PROFILE = frozenset({Defect.EAGER_DELETE, Defect.EAGER_HASH, Defect.LATE_WRITE})

_SCHEMA = """
CREATE TABLE documents (id TEXT PRIMARY KEY, revision TEXT NOT NULL);
CREATE TABLE epochs (id TEXT PRIMARY KEY, ticket INTEGER NOT NULL);
CREATE TABLE processed (id TEXT, revision TEXT, PRIMARY KEY (id, revision));
CREATE TABLE offline (id TEXT PRIMARY KEY);
CREATE TABLE chunks (
    chunk_id TEXT PRIMARY KEY, id TEXT NOT NULL, text TEXT NOT NULL, vector TEXT NOT NULL
);
"""


class ReferenceAdapter:
    def __init__(
        self,
        env: Environment,
        defects: Collection[Defect] = (),
        *,
        offline_replacement: bool = False,
    ) -> None:
        self._env = env
        self._defects = frozenset(defects)
        self._offline_replacement = offline_replacement
        self._path = env.directory / "reference.sqlite3"
        self._ticket = 0
        self._db = sqlite3.connect(self._path)
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def describe(self) -> AdapterDescription:
        return AdapterDescription(
            name="reference",
            target=Target(self._env.collection, path=self._path),
            capabilities=frozenset(Capability),
            boundaries=frozenset(Boundary),
            notes=("SQLite model used to calibrate the contracts.",),
        )

    async def ingest(self, document: SourceDocument) -> None:
        key = (document.document_id, document.revision)
        if self._row("SELECT 1 FROM processed WHERE id=? AND revision=?", *key):
            return
        ticket = self._next_ticket()
        self._begin(document)

        await self._env.faults.reach(Boundary.EMBED)
        prefix = f"{document.document_id}/{document.revision}"
        if Defect.UNSTABLE_IDS in self._defects:
            prefix += f"/attempt-{ticket}"
        rows = [
            (f"{prefix}/{number}", document.document_id, text, json.dumps(embed(text)))
            for number, text in enumerate(document.sections)
        ]
        for number, row in enumerate(rows, start=1):
            if Defect.UNSTABLE_IDS in self._defects:
                self._insert([row])
            if number < len(rows):
                await self._env.faults.reach(Boundary.PARTIAL_WRITE)

        await self._env.faults.reach(Boundary.COMMIT)
        if ticket < self._latest_ticket(document.document_id):
            if Defect.LATE_WRITE in self._defects:
                self._insert(rows)
            return
        self._commit(key, rows, ticket)

    def _begin(self, document: SourceDocument) -> None:
        document_id = document.document_id
        replacing = self._row("SELECT 1 FROM documents WHERE id=?", document_id)
        with self._db:
            if replacing and (self._offline_replacement or Defect.EAGER_DELETE in self._defects):
                self._db.execute("DELETE FROM chunks WHERE id=?", (document_id,))
            if replacing and self._offline_replacement:
                self._db.execute("INSERT OR IGNORE INTO offline VALUES (?)", (document_id,))
            if Defect.EAGER_HASH in self._defects:
                self._db.execute(
                    "INSERT OR IGNORE INTO processed VALUES (?,?)",
                    (document_id, document.revision),
                )

    def _commit(
        self, key: tuple[str, str], rows: list[tuple[str, str, str, str]], ticket: int
    ) -> None:
        document_id = key[0]
        with self._db:
            if Defect.UNSTABLE_IDS not in self._defects:
                self._db.execute("DELETE FROM chunks WHERE id=?", (document_id,))
                self._db.executemany("INSERT INTO chunks VALUES (?,?,?,?)", rows)
            self._db.execute("INSERT OR REPLACE INTO epochs VALUES (?,?)", (document_id, ticket))
            self._db.execute("DELETE FROM processed WHERE id=?", (document_id,))
            self._db.execute("INSERT INTO processed VALUES (?,?)", key)
            self._db.execute("INSERT OR REPLACE INTO documents VALUES (?,?)", key)
            self._db.execute("DELETE FROM offline WHERE id=?", (document_id,))

    def _insert(self, rows: list[tuple[str, str, str, str]]) -> None:
        with self._db:
            self._db.executemany("INSERT OR REPLACE INTO chunks VALUES (?,?,?,?)", rows)

    async def delete(self, document_id: str) -> None:
        ticket = self._next_ticket()
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO epochs VALUES (?,?)", (document_id, ticket))
            for statement in (
                "DELETE FROM documents WHERE id=?",
                "DELETE FROM processed WHERE id=?",
                "DELETE FROM offline WHERE id=?",
                "DELETE FROM chunks WHERE id=?",
            ):
                self._db.execute(statement, (document_id,))

    async def inventory(self) -> Sequence[ObservedChunk]:
        rows = self._db.execute("SELECT chunk_id, text FROM chunks ORDER BY chunk_id")
        return [ObservedChunk(chunk_id, text) for chunk_id, text in rows]

    async def retrieve(self, query: str, top_k: int) -> Sequence[ObservedChunk]:
        wanted = embed(query)
        scored = [
            (-sum(a * b for a, b in zip(wanted, json.loads(vector), strict=True)), chunk_id, text)
            for chunk_id, text, vector in self._db.execute(
                "SELECT chunk_id, text, vector FROM chunks"
            )
        ]
        return [ObservedChunk(chunk_id, text) for _, chunk_id, text in sorted(scored)[:top_k]]

    async def in_manifest(self, document_id: str) -> bool:
        return self._row("SELECT 1 FROM documents WHERE id=?", document_id)

    async def availability(self, document_id: str) -> Availability:
        if self._row("SELECT 1 FROM offline WHERE id=?", document_id):
            return Availability.UNAVAILABLE
        if await self.in_manifest(document_id):
            return Availability.AVAILABLE
        return Availability.UNKNOWN

    def _row(self, statement: str, *parameters: str) -> bool:
        return self._db.execute(statement, parameters).fetchone() is not None

    def _next_ticket(self) -> int:
        """Operations are ordered by when they were requested, not by when they finish."""
        self._ticket += 1
        return self._ticket

    def _latest_ticket(self, document_id: str) -> int:
        row = self._db.execute("SELECT ticket FROM epochs WHERE id=?", (document_id,)).fetchone()
        return int(row[0]) if row else 0


def factory(
    defects: Collection[Defect] = (), *, offline_replacement: bool = False
) -> AdapterFactory:
    @asynccontextmanager
    async def open_adapter(env: Environment) -> AsyncIterator[ReferenceAdapter]:
        adapter = ReferenceAdapter(env, defects, offline_replacement=offline_replacement)
        try:
            yield adapter
        finally:
            adapter.close()

    return open_adapter
