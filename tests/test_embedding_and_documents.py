from __future__ import annotations

import math
import subprocess
import sys

from mamori import documents
from mamori.embedding import DIMENSION, embed


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_embedding_is_normalised_and_ranks_related_text_first() -> None:
    query = embed(documents.COMMUTING_V2.query)
    assert len(query) == DIMENSION
    assert math.isclose(cosine(query, query), 1.0)
    related = max(cosine(query, embed(s)) for s in documents.COMMUTING_V2.sections)
    unrelated = max(cosine(query, embed(s)) for s in documents.REMOTE_WORK.sections)
    assert related > unrelated


def test_embedding_is_stable_across_processes() -> None:
    code = "from mamori.embedding import embed; print(embed('通勤手当'))"
    runs = {
        subprocess.run(  # noqa: S603
            [sys.executable, "-c", code],
            env={"PYTHONHASHSEED": seed, "PYTHONUTF8": "1"},
            capture_output=True,
            check=True,
            text=True,
        ).stdout
        for seed in ("1", "2")
    }
    assert len(runs) == 1


def test_corpus_has_revised_amounts_and_an_unpublished_draft() -> None:
    assert "20,000円" in documents.COMMUTING_V1.text
    assert "30,000円" in documents.COMMUTING_V2.text
    assert "未公開" in documents.COMMUTING_DRAFT.text
    assert documents.COMMUTING_V1.document_id == documents.COMMUTING_V2.document_id
    assert documents.COMMUTING_DRAFT.document_id != documents.COMMUTING_V2.document_id


def test_document_repr_hides_text() -> None:
    assert "通勤" not in repr(documents.COMMUTING_V1)
