"""Deterministic character-bigram embedding: no model, no API key, no network."""

from __future__ import annotations

import math
from hashlib import blake2b

DIMENSION = 256


def embed(text: str) -> list[float]:
    compact = "".join(text.split())
    grams = [compact[i : i + 2] for i in range(len(compact) - 1)] or [compact]
    vector = [0.0] * DIMENSION
    for gram in grams:
        digest = blake2b(gram.encode(), digest_size=4).digest()
        vector[int.from_bytes(digest) % DIMENSION] += 1.0
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector]
