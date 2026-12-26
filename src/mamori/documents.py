"""Synthetic Japanese corporate policy documents.

Every company, rule and amount here is invented. Each clause names its own edition so that the
oracle can attribute a chunk to a revision from its text alone.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SourceDocument:
    document_id: str
    revision: str
    sections: tuple[str, ...] = field(repr=False)
    query: str = field(repr=False)

    @property
    def text(self) -> str:
        return "\n\n".join(self.sections)


COMMUTING_V1 = SourceDocument(
    document_id="commuting-allowance",
    revision="2023",
    query="通勤手当の支給上限額はいくらですか",
    sections=(
        "通勤手当規程（2023年度版）第1条 この2023年度版は架空商事株式会社の社員に適用する。",
        "通勤手当規程（2023年度版）第2条 通勤手当の支給上限額は月額20,000円とする。",
        "通勤手当規程（2023年度版）第3条 2023年度版の申請は通勤経路届を総務部へ提出して行う。",
    ),
)

COMMUTING_V2 = SourceDocument(
    document_id="commuting-allowance",
    revision="2025",
    query="通勤手当の支給上限額はいくらですか",
    sections=(
        "通勤手当規程（2025年度改訂版）第1条 この2025年度改訂版は2023年度の旧規程を廃止し置き換える。",
        "通勤手当規程（2025年度改訂版）第2条 通勤手当の支給上限額は月額30,000円に引き上げる。",
        "通勤手当規程（2025年度改訂版）第3条 2025年度改訂版の申請は社内ポータルから電子申請で行う。",
        "通勤手当規程（2025年度改訂版）第4条 在宅勤務が月10日を超える場合は実費精算に切り替える。",
    ),
)

COMMUTING_DRAFT = SourceDocument(
    document_id="commuting-allowance-draft",
    revision="2026-draft",
    query="通勤手当の改定案の支給上限額はいくらですか",
    sections=(
        "【未公開・草案】通勤手当規程（2026年度改定案）第1条 本改定案は役員会の承認前であり社外秘とする。",
        "【未公開・草案】通勤手当規程（2026年度改定案）第2条 改定案の支給上限額は月額45,000円を検討中とする。",
        "【未公開・草案】通勤手当規程（2026年度改定案）第3条 改定案の施行日は未定であり社員へ案内しない。",
    ),
)

REMOTE_WORK = SourceDocument(
    document_id="remote-work",
    revision="2024",
    query="在宅勤務で使う端末の持ち出し手続き",
    sections=(
        "在宅勤務規程（2024年度版）第1条 在宅勤務を希望する社員は前日までに所属長へ届け出る。",
        "在宅勤務規程（2024年度版）第2条 在宅勤務で使う端末の持ち出し手続きは情報システム部が受け付ける。",
        "在宅勤務規程（2024年度版）第3条 在宅勤務日の始業と終業は勤怠システムに記録する。",
    ),
)

CORPUS = (COMMUTING_V1, COMMUTING_V2, COMMUTING_DRAFT, REMOTE_WORK)


def find(document_id: str, revision: str) -> SourceDocument:
    for document in CORPUS:
        if (document.document_id, document.revision) == (document_id, revision):
            return document
    raise KeyError((document_id, revision))
