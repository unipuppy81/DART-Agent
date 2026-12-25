"""조회 도구. 회사는 번호로만 가리키고 수치는 코드가 읽음."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from dart_agent.agent.financial_query import Company, QueryError, answer_question
from dart_agent.agent.research.screen_direct import read_screen, understood
from dart_agent.agent.research.verify import mismatched
from dart_agent.agent.screening import answer_screen
from dart_agent.disclosures.filing_answer import answer_from_filing
from dart_agent.disclosures.filing_rag import FilingRagError
from dart_agent.disclosures.vector_search import combined_retriever

MAX_COMPANIES = 3
REASON_METRICS = {"revenue": "매출액", "operating_profit": "영업이익", "net_income": "당기순이익"}
YEAR = 2025
_WHY = re.compile(r"이유|왜|원인|배경|때문|까닭")


@dataclass
class Reason:
    company: Company
    metric: str
    before: Decimal
    after: Decimal
    text: str = ""
    quotes: tuple[dict[str, Any], ...] = ()
    warning: str = ""


@dataclass
class State:
    """도구가 모은 결과."""

    companies: list[Company] = field(default_factory=list)
    question: str = ""
    # 검색에 쓴 조건 표현
    understood: str = ""
    screen: dict[str, Any] | None = None
    figures: list[str] = field(default_factory=list)
    reasons: list[Reason] = field(default_factory=list)


@dataclass
class Tools:
    repository: Any
    roster: list[Company]
    question: str
    state: State = field(default_factory=State)
    as_of: str = "20261221"
    data_dir: Path = Path("data")
    explain: Callable[..., dict[str, Any]] = answer_from_filing
    read: Callable[[str], Any] = read_screen

    def _company(self, number: Any) -> Company:
        if type(number) is not int or not 1 <= number <= len(self.state.companies):
            raise QueryError(f"회사 번호는 1~{len(self.state.companies)}입니다. 회사가 없으면 screen을 먼저 쓰세요.")
        return self.state.companies[number - 1]

    def screen(self, args: dict[str, Any]) -> str:
        if self.state.screen:
            raise QueryError("screen은 한 번만 씁니다.")
        screen = self.read(self.question)
        self.state.understood = understood(screen)
        result = answer_screen(self.repository, self.question, screen, self.roster, as_of=self.as_of,
                               data_dir=self.data_dir)
        self.state.screen = result
        by_code = {c.corp_code: c for c in self.roster}
        self.state.companies = [by_code[c["corp_code"]] for c in result["companies"]][:MAX_COMPANIES]
        return "찾은 회사: " + ", ".join(f"{i}번" for i in range(1, len(self.state.companies) + 1))

    def _values(self, company: Company, metric: str) -> tuple[Decimal, Decimal]:
        asked = f"{company.corp_name} {YEAR - 1}년 {YEAR}년 {REASON_METRICS[metric]}"
        fact = answer_question(self.repository, asked, as_of=self.as_of)["facts"][0]
        values = fact.get("values") or {}
        if not {str(YEAR - 1), str(YEAR)} <= set(values):
            raise QueryError(f"{REASON_METRICS[metric]}의 두 해 값이 없습니다.")
        return Decimal(values[str(YEAR - 1)]), Decimal(values[str(YEAR)])

    def financials(self, args: dict[str, Any]) -> str:
        company, metric = self._company(args.get("company")), args.get("metric")
        if metric not in REASON_METRICS:
            raise QueryError(f"metric은 {', '.join(REASON_METRICS)} 중 하나입니다.")
        before, after = self._values(company, metric)
        line = (f"{company.corp_name} {REASON_METRICS[metric]}: {YEAR - 1}년 {before:,.0f}원 → "
                f"{YEAR}년 {after:,.0f}원")
        if line not in self.state.figures:
            self.state.figures.append(line)
        return f"{args['company']}번 {REASON_METRICS[metric]} {'증가' if after > before else '감소'}"

    def find_reason(self, args: dict[str, Any]) -> str:
        company, metric = self._company(args.get("company")), args.get("metric")
        if metric not in REASON_METRICS:
            raise QueryError(f"metric은 {', '.join(REASON_METRICS)} 중 하나입니다.")
        if any(r.company == company and r.metric == metric for r in self.state.reasons):
            raise QueryError("이미 찾은 이유입니다. 다른 회사를 고르거나 finish 하세요.")
        # 늘었는지 줄었는지는 모델이 아니라 수치로 정함
        before, after = self._values(company, metric)
        word = "늘어난" if after > before else "줄어든"
        asked = f"{company.corp_name} {YEAR}년 {REASON_METRICS[metric]}이 {word} 이유가 뭐야?"
        reason = Reason(company, metric, before, after)
        try:
            found = self.explain(self.data_dir, asked, year=YEAR, retriever=combined_retriever(self.data_dir))
        except FilingRagError as exc:
            found = {"answered": False, "answer": str(exc)}
        if found.get("answered"):
            reason.text = found["short_answer"]
            reason.quotes = tuple(found["evidence"])
            text = " ".join([reason.text, *(q["quote"] for q in reason.quotes)])
            if wrong := mismatched(text, metric, before, after):
                reason.warning = (f"회사 전체 수치와 맞지 않는 표기({', '.join(dict.fromkeys(wrong))})가 있어 "
                                  "일부 사업이나 다른 회사의 설명일 수 있습니다.")
        self.state.reasons.append(reason)
        return f"{args['company']}번 이유 {'찾음' if reason.text else '찾지 못함'}"
