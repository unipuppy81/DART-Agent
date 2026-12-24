"""문장 청킹, 표 복원, 근거 정답 테스트."""
from __future__ import annotations

import io
import zipfile

from dart_agent.disclosures.chunking import (
    build_chunks, drop_near_duplicates, pack, split_sentences,
)
from dart_agent.disclosures.evidence_gold import evidence_keys, is_positive

MANIFEST = {"rcept_no": "20260310002820", "source_sha256": "a" * 64, "corp_code": "00126380",
            "corp_name": "예시", "stock_code": "005930", "year": 2025}


def _zip(body: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("main.xml", f"<DOCUMENT><BODY>{body}</BODY></DOCUMENT>")
    return buffer.getvalue()


def test_split_sentences_without_space_and_keeps_decimals():
    text = "매출은 1.5% 증가했습니다.또한 수출이 늘었습니다. 끝"
    assert split_sentences(text) == ["매출은 1.5% 증가했습니다.", "또한 수출이 늘었습니다.", "끝"]


def test_pack_overlaps_neighbours_within_size():
    sentences = [f"{i}번 문장은 길이를 맞추기 위한 예시 내용입니다." for i in range(8)]
    chunks, forced = pack(sentences, size=100, overlap=1)
    assert forced == 0 and all(len(c) <= 100 for c in chunks)
    for left, right in zip(chunks, chunks[1:]):
        assert split_sentences(left)[-1] == split_sentences(right)[0]
    assert all(any(s in c for c in chunks) for s in sentences)


def test_sections_are_not_merged_and_table_is_optional():
    body = ("<SECTION-1><TITLE>사업</TITLE><P>당사의 주요 원재료 매입 현황은 다음 표와 같습니다.</P>"
            "<TABLE><TR><TH>품목</TH><TH>매입처</TH></TR><TR><TD>원사</TD><TD>국내업체</TD></TR></TABLE>"
            "</SECTION-1><SECTION-1><TITLE>위험</TITLE><P>환율변동 위험을 정기적으로 관리하고 있습니다.</P></SECTION-1>")
    plain, _ = build_chunks(_zip(body), MANIFEST)
    tables, _ = build_chunks(_zip(body), MANIFEST, keep_tables=True)
    assert [c["section_path"] for c in plain] == ["사업", "위험"]
    assert "원사" not in plain[0]["text"]
    assert "품목: 원사 | 매입처: 국내업체" in tables[0]["text"]


def test_evidence_matches_any_chunking():
    evidence = "당사는 실리콘 고무 제품을 제조하는 단일 사업을 국내외에서 영위하고 있습니다. 평택과 아산에 공장이 있습니다."
    keys = evidence_keys([evidence])
    assert is_positive("머리말입니다. " + evidence, keys)
    assert is_positive(split_sentences(evidence)[0], keys)
    assert not is_positive("감사보고서의 정형 문구입니다.", keys)


def test_drop_near_duplicates():
    texts = {"a": "가나다라마바사아자차카타파하" * 3, "b": "가나다라마바사아자차카타파하" * 3,
             "c": "전혀 다른 내용의 문단으로 겹치는 부분이 없습니다."}
    results = [{"chunk_id": key} for key in texts]
    assert [r["chunk_id"] for r in drop_near_duplicates(results, texts)] == ["a", "c"]
