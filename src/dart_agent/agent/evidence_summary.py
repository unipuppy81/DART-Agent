"""검증된 수치·근거 ID를 자연어 요약으로 정리하되 새 사실/인과관계는 생성하지 않는다."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any


def make_summary(financial: dict[str, Any], evidence: list[dict[str, Any]]) -> list[str]:
    """상대 비교는 기존 결정적 계산 결과만 사용하고 주관적 판정은 배제한다."""
    items: list[str] = []
    companies = financial.get("report", {}).get("companies", [])
    for company in companies:
        rows = [r for r in evidence if r.get("corp_code") == company.get("corp_code") and r.get("topic") == "business"]
        if rows:
            refs = ", ".join(str(r["evidence_id"]) for r in rows)
            items.append(f"{company['corp_name']}: 선택된 사업보고서 사업 관련 원문 {len(rows)}건을 확인했습니다. [근거 {refs}]")
        else:
            items.append(f"{company['corp_name']}: 사업 관련 원문 근거가 확보되지 않아 정성 설명을 보류합니다.")
    for comparison in financial.get("comparisons", []):
        if comparison.get("status") != "compared":
            continue
        try:
            gap = abs(Decimal(comparison["difference_pct_points"]))
        except (InvalidOperation, KeyError, TypeError):
            continue
        metric = comparison.get("metric", "")
        higher = comparison.get("higher", "")
        if higher == "동일":
            items.append(f"{metric}: 두 기업의 계산 결과가 같습니다. (동일 연도·재무기준)")
        elif higher and metric:
            items.append(f"{metric}: {higher} 수치가 {gap:.2f}%p 높습니다. (PASS 재무데이터 기반 계산)")
    return items
