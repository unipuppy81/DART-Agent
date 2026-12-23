"""종합분석 근거 문단의 목적별 우선순위 (검색 엔진 평가 점수와 분리).

일반 사업구조 질문에 시장 전망·실적 논평을 주요 사업 정의 대신 올리지 않는다.
일반 검색 결과는 후보이며, 출처 검증은 integrated_analysis에서 수행한다.
"""
from __future__ import annotations

import re
from typing import Any

_SPECIFIC_BUSINESS = ("원재료", "웨이퍼", "공급사", "생산설비", "생산 시설", "연구개발", "특허", "점유율", "경쟁", "시장 동향")
_OVERVIEW = ("사업의개요", "사업개요")
_PRODUCTS = ("주요제품", "주요서비스", "사업부문")
_DISCOURAGED = ("기타참고사항", "영업실적", "경영진단", "이사의경영진단")
_PRODUCT_SIGNALS = ("주요 제품", "주력 제품", "주력 생산", "사업별로", "사업부문", "생산ㆍ판매", "제조 및 판매")


def _clean(value: str) -> str:
    return re.sub(r"\s+", "", value or "").casefold()


def prioritize_evidence(candidates: list[dict[str, Any]], topic: str, question: str) -> list[dict[str, Any]]:
    """같은 후보 집합에서만 순위를 수정한다. 새 문단이나 출처는 만들지 않는다."""
    if topic not in {"business", "risk"}:
        raise ValueError("지원하지 않는 주제")
    q = _clean(question)
    generic = topic == "business" and not any(_clean(w) in q for w in _SPECIFIC_BUSINESS)
    def weight(item: dict[str, Any]) -> float:
        section = _clean(str(item.get("section_path", "")))
        body = str(item.get("excerpt", ""))
        # 본문 자체의 토큰 반복보다 출처 절의 목적을 우선한다.
        score = 0.0
        if generic:
            if any(w in section for w in _OVERVIEW):
                score += 90
            elif any(w in section for w in _PRODUCTS):
                score += 55
            elif any(w in section for w in _DISCOURAGED):
                score -= 70
            if any(w in body for w in _PRODUCT_SIGNALS):
                score += 8
            if "분기" in body or "전년 대비" in body or "전망" in body:
                score -= 8
        if topic == "risk":
            if "위험관리" in section and "사업의내용" in section:
                score += 35
            if "주석" in section:
                score -= 10
        # 같은 우선순위 그룹에서는 원래 검색 순위를 보존한다.
        return -score
    return sorted(candidates, key=weight)
