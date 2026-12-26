"""Adapter contracts. An adapter drives a real ingestion stack and exposes raw observations.

``IngestionAdapter`` is the minimum. Everything else is an optional protocol matched to a
``Capability``. A capability counts only if it is both declared and implemented.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable

from mamori.documents import SourceDocument
from mamori.faults import Boundary, FaultController
from mamori.redaction import Redactor


class Capability(StrEnum):
    REPLACE = "replace"
    DELETE = "delete"
    INVENTORY = "inventory"
    RETRIEVE = "retrieve"
    MANIFEST = "manifest"
    AVAILABILITY = "availability"


class Availability(StrEnum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ObservedChunk:
    """A chunk as stored or returned. The adapter does not say which revision it belongs to."""

    chunk_id: str
    text: str = field(repr=False)


@dataclass(frozen=True)
class Target:
    """Where the adapter's data lives. Checked before the first operation."""

    collection: str
    endpoint: str | None = None
    path: Path | None = None


@dataclass(frozen=True)
class AdapterDescription:
    name: str
    target: Target
    capabilities: frozenset[Capability]
    boundaries: frozenset[Boundary]
    distributions: tuple[str, ...] = ()
    verified_versions: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    notes: tuple[str, ...] = ()
    services: Mapping[str, str] = field(default_factory=dict)
    """Versions of servers the adapter talks to, as reported by the servers."""


@dataclass(frozen=True)
class Environment:
    """A fresh, isolated place for one scenario. ``collection`` is unique to this run.

    Call ``secrets.add(value)`` for every credential the adapter handles.
    """

    directory: Path
    collection: str
    faults: FaultController
    secrets: Redactor = field(default_factory=Redactor)


@runtime_checkable
class IngestionAdapter(Protocol):
    def describe(self) -> AdapterDescription: ...

    async def ingest(self, document: SourceDocument) -> None:
        """Index the document, replacing an older revision if REPLACE is declared."""


@runtime_checkable
class DeletionAdapter(Protocol):
    async def delete(self, document_id: str) -> None: ...


@runtime_checkable
class InventoryAdapter(Protocol):
    async def inventory(self) -> Sequence[ObservedChunk]:
        """Every chunk physically in the index, read without going through search."""


@runtime_checkable
class RetrievalAdapter(Protocol):
    async def retrieve(self, query: str, top_k: int) -> Sequence[ObservedChunk]: ...


@runtime_checkable
class ManifestAdapter(Protocol):
    async def in_manifest(self, document_id: str) -> bool:
        """Whether the system's own bookkeeping says the document is indexed."""


@runtime_checkable
class AvailabilityAdapter(Protocol):
    async def availability(self, document_id: str) -> Availability: ...


@runtime_checkable
class OwnershipAdapter(Protocol):
    async def verify_ownership(self) -> bool:
        """Check with the target itself that it was created for this run.

        Called before the first write and before every delete.
        """


AdapterFactory = Callable[[Environment], AbstractAsyncContextManager[IngestionAdapter]]

_PROTOCOLS: dict[Capability, type] = {
    Capability.DELETE: DeletionAdapter,
    Capability.INVENTORY: InventoryAdapter,
    Capability.RETRIEVE: RetrievalAdapter,
    Capability.MANIFEST: ManifestAdapter,
    Capability.AVAILABILITY: AvailabilityAdapter,
}


def discover(adapter: IngestionAdapter) -> frozenset[Capability]:
    """Declared capabilities that the adapter actually implements."""
    return frozenset(
        capability
        for capability in adapter.describe().capabilities
        if capability not in _PROTOCOLS or isinstance(adapter, _PROTOCOLS[capability])
    )
