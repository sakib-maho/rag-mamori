"""Independent verification oracle.

The oracle holds the source documents and decides from observed text alone which revision each
chunk came from. It never asks the adapter what should be there.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from mamori.adapters import Availability, ObservedChunk
from mamori.documents import SourceDocument
from mamori.models import CheckResult, Layer, Status
from mamori.policy import ConsistencyPolicy, ReplacementGuarantee


@dataclass(frozen=True)
class Observation:
    inventory: Sequence[ObservedChunk]
    hits: Sequence[ObservedChunk]
    in_manifest: bool | None = None
    availability: Availability | None = None


def _compact(text: str) -> str:
    return "".join(text.split())


class _Census:
    """Chunks grouped by the only (document, revision) whose text contains them."""

    def __init__(self, corpus: Iterable[SourceDocument], chunks: Iterable[ObservedChunk]) -> None:
        texts = {(d.document_id, d.revision): _compact(d.text) for d in corpus}
        self._found: dict[tuple[str, str], list[str]] = defaultdict(list)
        self.unattributed = 0
        for chunk in chunks:
            piece = _compact(chunk.text)
            owners = [key for key, text in texts.items() if piece and piece in text]
            if len(owners) == 1:
                self._found[owners[0]].append(piece)
            else:
                self.unattributed += 1

    def count(self, document: SourceDocument) -> int:
        return len(self._of(document))

    def count_other_revisions(self, document: SourceDocument) -> int:
        return sum(
            len(pieces)
            for (document_id, revision), pieces in self._found.items()
            if document_id == document.document_id and revision != document.revision
        )

    def duplicates(self, document: SourceDocument) -> int:
        pieces = self._of(document)
        return len(pieces) - len(set(pieces))

    def coverage(self, document: SourceDocument) -> str:
        text = _compact(document.text)
        covered = [False] * len(text)
        for piece in set(self._of(document)):
            start = text.find(piece)
            while start != -1:
                covered[start : start + len(piece)] = [True] * len(piece)
                start = text.find(piece, start + 1)
        if all(covered):
            return "complete"
        return "partial" if any(covered) else "absent"

    def _of(self, document: SourceDocument) -> list[str]:
        return self._found.get((document.document_id, document.revision), [])


def _equal(name: str, layer: Layer, expected: object, observed: object) -> CheckResult:
    status = Status.PASS if expected == observed else Status.VIOLATION
    return CheckResult(name, layer, status, str(expected), str(observed))


def _served(name: str, count: int) -> CheckResult:
    status = Status.PASS if count else Status.VIOLATION
    return CheckResult(name, Layer.RETRIEVAL, status, ">=1", str(count))


class Oracle:
    def __init__(self, corpus: Sequence[SourceDocument]) -> None:
        self._corpus = corpus

    def present_exactly(self, document: SourceDocument, seen: Observation) -> list[CheckResult]:
        """The document is indexed once, completely, in this revision and no other."""
        stored, served = self._census(seen)
        others = served.count_other_revisions(document)
        return [
            self._attributable(stored, served),
            _equal(
                "intended-revision-complete",
                Layer.PHYSICAL,
                "complete",
                stored.coverage(document),
            ),
            _equal("no-duplicate-chunks", Layer.PHYSICAL, 0, stored.duplicates(document)),
            _equal(
                "other-revisions-absent",
                Layer.PHYSICAL,
                0,
                stored.count_other_revisions(document),
            ),
            _served("intended-revision-served", served.count(document)),
            _equal("other-revisions-not-served", Layer.RETRIEVAL, 0, others),
        ]

    def absent(self, document: SourceDocument, seen: Observation) -> list[CheckResult]:
        """The document is gone. Search results alone never establish this."""
        stored, served = self._census(seen)
        if seen.in_manifest is None:
            manifest = CheckResult(
                "document-not-resurrected",
                Layer.MANIFEST,
                Status.INCOMPLETE,
                "False",
                "not-observable",
            )
        else:
            manifest = _equal("document-not-resurrected", Layer.MANIFEST, False, seen.in_manifest)
        return [
            self._attributable(stored, served),
            _equal(
                "no-orphaned-chunks",
                Layer.PHYSICAL,
                0,
                stored.count(document) + stored.count_other_revisions(document),
            ),
            _equal(
                "deleted-document-not-served",
                Layer.RETRIEVAL,
                0,
                served.count(document) + served.count_other_revisions(document),
            ),
            manifest,
        ]

    def failed_replacement(
        self,
        previous: SourceDocument,
        attempted: SourceDocument,
        seen: Observation,
        policy: ConsistencyPolicy,
    ) -> list[CheckResult]:
        stored, served = self._census(seen)
        checks = [
            self._attributable(stored, served),
            self._uncommitted(attempted, stored, policy),
        ]
        retained = stored.coverage(previous)
        serving = served.count(previous)
        offline = policy.replacement is ReplacementGuarantee.EXPLICIT_UNAVAILABILITY
        if offline and not (retained == "complete" and serving):
            checks.append(self._unavailability(seen.availability))
        else:
            checks += [
                _equal("previous-revision-retained", Layer.PHYSICAL, "complete", retained),
                _served("previous-revision-served", serving),
            ]
        return checks

    def failed_initial(
        self, attempted: SourceDocument, seen: Observation, policy: ConsistencyPolicy
    ) -> list[CheckResult]:
        stored, served = self._census(seen)
        return [
            self._attributable(stored, served),
            self._uncommitted(attempted, stored, policy),
        ]

    def _census(self, seen: Observation) -> tuple[_Census, _Census]:
        return _Census(self._corpus, seen.inventory), _Census(self._corpus, seen.hits)

    @staticmethod
    def _attributable(stored: _Census, served: _Census) -> CheckResult:
        """Text the oracle cannot place means it cannot vouch for the rest of the picture."""
        unknown = stored.unattributed + served.unattributed
        return CheckResult(
            "chunks-attributable",
            Layer.PHYSICAL,
            Status.INCOMPLETE if unknown else Status.PASS,
            "0",
            str(unknown),
        )

    @staticmethod
    def _uncommitted(
        attempted: SourceDocument, stored: _Census, policy: ConsistencyPolicy
    ) -> CheckResult:
        count = stored.count(attempted)
        return CheckResult(
            "uncommitted-revision-absent",
            Layer.PHYSICAL,
            Status.VIOLATION if count else Status.PASS,
            "0",
            str(count),
            mandatory=policy.strict_isolation,
        )

    @staticmethod
    def _unavailability(reported: Availability | None) -> CheckResult:
        status = {
            Availability.UNAVAILABLE: Status.PASS,
            Availability.AVAILABLE: Status.VIOLATION,
        }.get(reported or Availability.UNKNOWN, Status.INCOMPLETE)
        return CheckResult(
            "unavailability-reported",
            Layer.AVAILABILITY,
            status,
            Availability.UNAVAILABLE,
            reported or "not-observable",
        )
