"""What a system under test promises while a replacement has failed and not yet been retried."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ReplacementGuarantee(StrEnum):
    KEEP_PREVIOUS = "keep-previous"
    EXPLICIT_UNAVAILABILITY = "explicit-unavailability"


@dataclass(frozen=True)
class ConsistencyPolicy:
    """Chosen by whoever runs the test. It is not a claim about what a vendor guarantees.

    ``strict_isolation`` makes it mandatory that chunks written by a failed operation are not in
    the index. Otherwise that observation is reported as advisory.
    """

    replacement: ReplacementGuarantee = ReplacementGuarantee.KEEP_PREVIOUS
    strict_isolation: bool = False
