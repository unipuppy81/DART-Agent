"""모델이 채우는 요청 형식과 지시문."""
from __future__ import annotations

from typing import Any

from dart_agent.agent.financial_query import METRIC_NAMES

METRICS = {**METRIC_NAMES, "debt_ratio": "부채비율", "current_ratio": "유동비율", "roe": "ROE", "roa": "ROA",
           "eps": "EPS", "free_cash_flow": "잉여현금흐름"}
TOOLS = ("financials", "overview", "screen", "events", "table", "filing", "theme", "analysis")
TARGETS = ("named", "previous", "previous_list", "all")
UNSUPPORTED_REASONS = {
    "price_or_forecast": "주가와 전망은 답하지 않습니다. 재무 수치와 공시 내용은 찾아 드릴 수 있습니다.",
    "advice": "투자 판단은 답하지 않습니다.",
    "unrelated": "공시와 관계없는 질문에는 답하지 않습니다.",
    "not_collected": "수집하지 않은 자료라 답할 수 없습니다.",
}
CONDITIONS = ("value", "growth", "turn_black", "turn_red", "streak_up", "streak_down", "streak_black", "streak_red")
EVENTS = {"paid_increase": "유상증자", "free_increase": "무상증자", "capital_reduction": "감자",
          "convertible_bond": "전환사채", "warrant_bond": "신주인수권부사채", "exchangeable_bond": "교환사채",
          "buyback": "자사주 취득", "treasury_disposal": "자사주 처분", "trust_contract": "자사주 신탁계약"}
TABLE_ITEMS = {"dividend": "배당금", "payout": "배당성향", "employees": "직원 수", "tenure": "직원 평균 근속연수",
               "salary": "직원 평균 급여", "major_holder": "최대주주 지분율", "minor_holder": "소액주주 비율",
               "segment_sales": "부문별 매출", "utilization": "가동률", "backlog": "수주잔고"}

_AMOUNT: dict[str, Any] = {
    "type": "object",
    "properties": {"number": {"type": "string"}, "unit": {"type": "string", "enum": ["조", "억", "원", "%", "none"]}},
    "required": ["number", "unit"],
}
_TASK: dict[str, Any] = {
    "type": "object",
    "properties": {
        "tool": {"type": "string", "enum": list(TOOLS)},
        "metrics": {"type": "array", "items": {"type": "string", "enum": list(METRICS)}, "maxItems": 4},
        "years": {"type": "array", "items": {"type": "integer"}, "maxItems": 3},
        "quarter": {"type": "string", "enum": ["none", "q3", "q3_ytd"]},
        "basis": {"type": "string", "enum": ["none", "CFS", "OFS"]},
        "conditions": {"type": "array", "maxItems": 4, "items": {
            "type": "object",
            "properties": {"metric": {"type": "string", "enum": list(METRICS)},
                           "kind": {"type": "string", "enum": list(CONDITIONS)},
                           "op": {"type": "string", "enum": ["ge", "gt", "le", "lt"]}, "amount": _AMOUNT},
            "required": ["metric", "kind"]}},
        "sort": {"type": "string", "enum": ["none", *METRICS, "amount", "count"]},
        "by_growth": {"type": "boolean"},
        "order": {"type": "string", "enum": ["desc", "asc"]},
        "limit": {"type": "integer"},
        "market": {"type": "string", "enum": ["none", "KOSPI", "KOSDAQ"]},
        "topic": {"type": "string"},
        "events": {"type": "array", "items": {"type": "string", "enum": list(EVENTS)}, "maxItems": 4},
        "items": {"type": "array", "items": {"type": "string", "enum": list(TABLE_ITEMS)}, "maxItems": 3},
        "analysis": {"type": "string", "enum": ["financial", "integrated"]},
    },
    "required": ["tool"],
}
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "unsupported": {"type": "string", "enum": ["none", *UNSUPPORTED_REASONS]},
        "target": {"type": "string", "enum": list(TARGETS)},
        "tasks": {"type": "array", "items": _TASK, "maxItems": 2},
    },
    "required": ["unsupported", "target", "tasks"],
}

PROMPT = """한국 상장사 공시 챗봇의 질문 해석기입니다. 답하지 말고 무엇을 조회할지 JSON으로만 고릅니다.
올해는 2026년입니다. 가장 최근 사업보고서는 2025년(작년)이고 재작년은 2024년입니다. 분기 자료는 2026년 3분기뿐입니다.

target
- named: 질문에 회사가 있음 (질문에는 '회사'로 표시)
- previous: 회사가 없고 앞에서 물은 회사를 이어 묻는 말
- previous_list: 앞에서 찾은 회사 목록 안에서 다시 묻는 말
- all: 회사를 정하지 않고 조건이나 주제로 찾는 말

tool
- financials: 회사의 금액과 비율. metrics, years, quarter, basis
- overview: 항목을 정하지 않고 회사 전체를 보여 달라는 말, 회사 상태가 어떤지 묻는 말
- screen: 전체 상장사에서 순위나 조건으로 찾기. conditions, sort, order, limit, market, years
- events: 증자, 감자, 전환사채 같은 사채 발행, 자사주 공시. events, years, sort(amount, count), limit, market
- table: 배당, 직원, 주주 지분, 부문별 매출, 가동률, 수주. items
- filing: 제품, 원재료, 사업 내용, 위험, 이유와 방법처럼 글로 적힌 내용
- theme: 어떤 제품이나 업종의 회사를 찾기. topic은 질문에 적힌 낱말 그대로
- analysis: 분석이나 평가를 요청. financial(수치만), integrated(사업과 위험 포함)

metrics
revenue 매출, operating_profit 영업이익(본업으로 남긴 돈), net_income 순이익(최종 이익), total_assets 자산,
total_liabilities 부채(빚), total_equity 자본, operating_cash_flow, investing_cash_flow, financing_cash_flow,
operating_margin 영업이익률(판 금액 중 남긴 비율), net_margin, debt_ratio 부채비율, current_ratio, roe, roa, eps,
free_cash_flow

규칙
- 질문에 적힌 연도, 분기, 금액, 개수, 시장, 연결/별도를 빠뜨리지 않습니다. 적히지 않은 것은 넣지 않습니다.
- 두 해를 견주거나 늘었는지 줄었는지 물으면 years에 두 해를 모두 넣습니다.
- 두 가지를 물으면 tasks를 두 개 만들거나 metrics에 모두 넣습니다.
- quarter가 none이 아니고 전년 같은 분기와 견주면 years에 [2025, 2026]을 넣습니다.
- 3분기까지 합친 금액은 q3_ytd, 3개월 금액은 q3입니다.
- 흑자는 kind value, op gt, amount 0입니다.
- 앞 요청이 있고 말이 생략됐으면 앞 요청에서 바뀐 것만 고치고 나머지는 그대로 둡니다.
- 주가, 전망, 투자 판단, 잡담처럼 답할 수 없는 질문만 unsupported를 고르고 tasks는 비웁니다. 그 밖에는 none입니다.

예
"회사 2024년 순이익은?" → {"unsupported":"none","target":"named","tasks":[{"tool":"financials","metrics":["net_income"],"years":[2024]}]}
"회사 빚이 작년에 불었어?" → {"unsupported":"none","target":"named","tasks":[{"tool":"financials","metrics":["total_liabilities"],"years":[2024,2025]}]}
"자산 10조 넘는 코스피 회사 중 ROE 높은 데 7곳" → {"unsupported":"none","target":"all","tasks":[{"tool":"screen","conditions":[{"metric":"total_assets","kind":"value","op":"gt","amount":{"number":"10","unit":"조"}}],"sort":"roe","order":"desc","limit":7,"market":"KOSPI"}]}
"회사 연봉이랑 순이익률" → {"unsupported":"none","target":"named","tasks":[{"tool":"table","items":["salary"]},{"tool":"financials","metrics":["net_margin"]}]}"""
