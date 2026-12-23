"""원문 검색 후보를 질문별 섹션 우선순위로 재정렬한다.

기본 lexical 검색은 유지한다. 하이브리드는 후보를 임의 생성하지 않고
lexical Top-8에서만 질문에 맞는 섹션과 표현을 고려해 재정렬한다.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from dart_agent.disclosures.filing_rag import (
    FilingRagError, _load_chunks, load_manifests, resolve_company, search_chunks,
)
from dart_agent.agent.integrated_analysis import _validate_index_rows, _verify_original_archive

_TOPICS = frozenset({"business", "risk"})


def _section_bonus(section: str, question: str, topic: str) -> float:
    """사업 개요만 기계적으로 올리지 않도록 구체적인 질문 주제를 반영한다."""
    s = re.sub(r"\s+", "", section).casefold()
    q = re.sub(r"\s+", "", question).casefold()
    if topic == "business":
        if any(x in s for x in ("회사의연혁", "경영진단", "파생거래", "위험관리", "주석")):
            return -1.8
        specific_material = any(x in q for x in ("웨이퍼", "원재료", "공급사", "pcb", "substrate"))
        if specific_material:
            if any(x in s for x in ("원재료", "생산설비")):
                return 1.45
            if "사업의개요" in s:
                return .1
        if "사업의개요" in s or "사업개요" in s:
            return 1.05
        if any(x in s for x in ("주요제품", "주요서비스", "사업부문")):
            return 1.05
        if "사업의내용" in s:
            return .3
        return 0.0
    if topic == "risk":
        if "위험관리" in s and "사업의내용" in s:
            return 1.1
        if "위험관리" in s or "위험요인" in s or "재무위험" in s:
            return .85
        if "주석" in s and any(x in q for x in ("시장위험", "유동성위험", "신용위험", "재무위험")):
            return .5
        if "주석" in s:
            return .15
        if "사업의개요" in s:
            return -.5
        return 0.0
    raise ValueError("검색 주제는 business 또는 risk여야 합니다.")


def search_hybrid_chunks(chunks: list[dict[str, Any]], question: str, *, topic: str,
                         top_k: int = 5) -> list[dict[str, Any]]:
    """단어 일치 기준선을 유지하면서 섹션 맥락과 세부 질문을 소폭 반영한다.

    최대 8개 기존 lexical 후보만 재정렬하기 때문에 단순 주제명만 포함한
    무관 문단이 검색 결과를 잠식할 수 없다. 동일 점수는 원래 순위를 보존한다.
    """
    if topic not in _TOPICS or not 1 <= top_k <= 8:
        raise FilingRagError("검색 주제 또는 Top-K가 올바르지 않습니다.")
    candidates = search_chunks(chunks, question, top_k=8)
    scored: list[tuple[float, int, dict[str, Any]]] = []
    q = question.casefold()
    for lexical_rank, item in enumerate(candidates):
        # 최초 순위와 수치가 감사 추적에 남으며 원본 검색 결과는 변경하지 않는다.
        bonus = _section_bonus(item["section_path"], q, topic)
        excerpt = item["excerpt"].casefold()
        if topic == "business":
            for keyword in ("웨이퍼", "원재료", "공급사", "substrate", "pcb"):
                if keyword in q and keyword in excerpt:
                    bonus += .45
        else:
            for keyword in ("환율", "신용위험", "유동성위험", "시장위험", "외환", "이자율"):
                if keyword in q and keyword in excerpt:
                    bonus += .25
        score = round(float(item["score"]) + bonus, 4)
        row = {**item, "score": score, "lexical_score": item["score"],
               "lexical_rank": lexical_rank + 1, "section_bonus": round(bonus, 4),
               "retrieval_rule": "lexical_query_aware_section_rerank_v1"}
        scored.append((-score, lexical_rank, row))
    scored.sort(key=lambda x: (x[0], x[1]))
    return [row for _, _, row in scored[:top_k]]


def search_hybrid_index(data_dir: Path, question: str, *, topic: str, year: int = 2025,
                        top_k: int = 5) -> dict[str, Any]:
    """로컬 원문 검색. 기업명/연도/원본 해시 검증 없이 다른 공시를 섞지 않는다."""
    if topic not in _TOPICS or not 2015 <= year <= 2100 or not 1 <= top_k <= 8:
        raise FilingRagError("검색 주제·사업연도·결과 개수가 올바르지 않습니다.")
    years = {int(y) for y in re.findall(r"(?<!\d)(20\d{2})(?:년)?(?!\d)", question)}
    if years and years != {year}:
        raise FilingRagError("질문의 연도와 검색 사업연도가 일치하지 않습니다.")
    data_dir = Path(data_dir)
    manifests = resolve_company(question, load_manifests(data_dir), year=year)
    chunks: list[dict[str, Any]] = []
    for manifest in manifests:
        _verify_original_archive(data_dir, manifest)
        rows = _load_chunks(data_dir, manifest)
        _validate_index_rows(rows, manifest)
        chunks.extend(rows)
    company = manifests[0]["corp_name"]
    query = re.sub(re.escape(company), " ", question, flags=re.I)
    query = re.sub(r"(?<![0-9A-Za-z])" + re.escape(manifests[0]["stock_code"]) +
                   r"(?![0-9A-Za-z])", " ", query, flags=re.I)
    matches = search_hybrid_chunks(chunks, query.strip(), topic=topic, top_k=top_k)
    lines = [f"{year}년 {company} 사업보고서 하이브리드 검색", "질문별 섹션 재정렬 (원문 근거 후보·AI 요약 없음)"]
    if not matches:
        lines.append("검색 근거가 없습니다.")
    for idx, item in enumerate(matches, 1):
        lines.extend((f"\n[{idx}] {item['section_path']} · {item['file_name']} · 문단 {item['paragraph_no']}",
                      item["excerpt"], "공시: " + item["source_url"]))
    lines.append("\n주의: 검색 결과는 정답 판정이 아니며 최신 정정공시는 별도로 확인해야 합니다.")
    return {"question": question, "year": year, "company": company, "matches": matches,
            "source_count": len(manifests), "answer": "\n".join(lines),
            "retrieval_method": "hybrid", "generated_summary": False}
