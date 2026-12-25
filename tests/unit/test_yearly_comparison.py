"""전년 비교, 별도 자동 표시, 거부 규칙 검사."""
from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal

import pytest

from dart_agent.agent.company_discovery import Found
from dart_agent.agent.conversation_memory import Conversation, Turn, remember, resolve
from dart_agent.agent.financial_query import Company, QueryError, answer_question
from dart_agent.agent.yearly_comparison import _row_hash, describe_change, detect_period

SAMSUNG = Company("00126380", "삼성전자", "005930")
SOLO = Company("00164779", "한빛정밀", "000660")
ROSTER = [SAMSUNG, SOLO]
RECEIPT = "20260310002820"
ACCOUNTS = {
    "revenue": ("IS", "ifrs-full_Revenue"), "operating_profit": ("IS", "dart_OperatingIncomeLoss"),
    "total_assets": ("BS", "ifrs-full_Assets"), "total_liabilities": ("BS", "ifrs-full_Liabilities"),
    "total_equity": ("BS", "ifrs-full_Equity"),
}
# 당기, 전기, 전전기
VALUES = {"revenue": (120, 100, 80), "operating_profit": (30, -10, 8), "total_assets": (50, 40, 30),
          "total_liabilities": (20, 15, 10), "total_equity": (30, 99, 20)}


class Repository:
    """원본 파일과 같은 행을 돌려주는 저장소."""

    def __init__(self, data_dir, separate_only=()):
        self.separate_only = set(separate_only)
        self.rows = {}
        for company in ROSTER:
            for basis in ("CFS", "OFS"):
                if basis == "CFS" and company.corp_code in self.separate_only:
                    continue
                raw = [{"sj_div": sj, "account_id": account, "account_nm": code, "currency": "KRW",
                        "thstrm_amount": str(VALUES[code][0]), "frmtrm_amount": str(VALUES[code][1]),
                        "bfefrmtrm_amount": str(VALUES[code][2])}
                       for code, (sj, account) in ACCOUNTS.items()]
                content = json.dumps({"corp": company.corp_code, "basis": basis, "list": raw}).encode()
                digest = hashlib.sha256(content).hexdigest()
                folder = data_dir / "raw" / "full_financials" / "2025" / "11011" / company.corp_code / basis
                folder.mkdir(parents=True)
                (folder / f"{digest}.json").write_bytes(content)
                for code, row in zip(ACCOUNTS, raw):
                    self.rows[company.corp_code, basis, code] = (digest, _row_hash(row))

    def list_companies(self, as_of):
        assert as_of == date(2026, 12, 21)
        return ROSTER

    def financials(self, request):
        found = []
        for company in request.companies:
            for code in request.db_metrics:
                key = company.corp_code, request.financial_basis, code
                if key in self.rows:
                    digest, row_hash = self.rows[key]
                    found.append({"corp_code": company.corp_code, "metric_code": code,
                                  "amount": Decimal(VALUES[code][0]), "currency": "KRW",
                                  "fs_div": request.financial_basis, "quality_status": "pass",
                                  "rcept_no": RECEIPT, "source_sha256": digest, "row_sha256": row_hash})
        return found

    def quality_statuses(self, request):
        return {c.corp_code: "no_data" if request.financial_basis == "CFS"
                and c.corp_code in self.separate_only else "pass" for c in request.companies}


def ask(tmp_path, question, **options):
    return answer_question(Repository(tmp_path, **options), question, data_dir=tmp_path)


@pytest.mark.parametrize("question, years", [
    ("삼성전자 작년보다 매출이 늘었어?", (2024, 2025)),
    ("삼성전자 전년 대비 매출 증가율은?", (2024, 2025)),
    ("삼성전자 매출 늘었어?", (2024, 2025)),
    ("삼성전자 2024년 매출은?", (2024,)),
    ("삼성전자 2024년보다 매출 늘었어?", (2024, 2025)),
    ("삼성전자 2023년보다 매출 늘었어?", (2023, 2025)),
    ("삼성전자 2024년 매출 증가율은?", (2023, 2024)),
    ("삼성전자 재작년보다 매출 늘었어?", (2023, 2025)),
    ("삼성전자 재작년 매출은?", (2024,)),
    ("삼성전자 최근 3년 매출 추이", (2023, 2024, 2025)),
    ("삼성전자 2024년과 2025년 매출", (2024, 2025)),
])
def test_detects_years(question, years):
    assert detect_period(question).years == years


@pytest.mark.parametrize("question", [
    "삼성전자 매출은?", "삼성전자 작년 매출은?", "삼성전자 작년 말고 2025년 매출은?",
    "삼성전자 2025년 말 부채총계", "206400 매출액",
])
def test_latest_year_questions_keep_existing_path(question):
    assert detect_period(question) is None


@pytest.mark.parametrize("question", ["삼성전자 2022년보다 매출 늘었어?", "삼성전자 2023년 매출 증가율"])
def test_years_without_data_are_refused(question):
    with pytest.raises(QueryError):
        detect_period(question)


@pytest.mark.parametrize("metric, before, after, text", [
    ("revenue", 100, 120, "20원 증가, +20.00%"),
    ("operating_profit", -10, 30, "흑자전환, 40원 증가"),
    ("net_income", 10, -5, "적자전환, 15원 감소"),
    ("net_income", -10, -30, "적자 확대, 20원"),
    ("investing_cash_flow", -10, -30, "20원 감소"),
    ("operating_margin", "10", "12.5", "2.50%p 상승"),
])
def test_change_text(metric, before, after, text):
    assert describe_change(metric, Decimal(before), Decimal(after)) == text


def test_compares_with_previous_year(tmp_path):
    result = ask(tmp_path, "삼성전자 작년보다 매출이 늘었어?")
    assert "2024년 100원 → 2025년 120원" in result["answer"]
    assert "+20.00%" in result["answer"]
    assert result["facts"][0]["values"] == {"2024": "100", "2025": "120"}
    assert result["year"] == 2025 and result["financial_basis"] == "CFS"


def test_single_previous_year(tmp_path):
    result = ask(tmp_path, "삼성전자 2023년 영업이익률은?")
    assert result["year"] == 2023 and result["facts"][0]["value"] == "10.00"


def test_unbalanced_previous_balance_sheet_is_hidden(tmp_path):
    result = ask(tmp_path, "삼성전자 최근 3년 부채총계 추이")
    assert "2024년 확인 불가" in result["answer"]
    assert result["facts"][0]["values"] == {"2023": "10", "2025": "20"}


def test_changed_source_file_is_not_used(tmp_path):
    repository = Repository(tmp_path)
    for path in tmp_path.rglob("*.json"):
        path.write_text("{}", encoding="utf-8")
    result = answer_question(repository, "삼성전자 작년보다 매출 늘었어?", data_dir=tmp_path)
    assert result["facts"][0]["available"] is False


def test_separate_is_shown_when_consolidated_is_missing(tmp_path):
    result = ask(tmp_path, "한빛정밀 영업이익률", separate_only={SOLO.corp_code})
    assert result["financial_basis"] == "OFS" and result["basis_fallback"]
    assert result["facts"][0]["available"]
    assert "별도(OFS) 재무제표를 보여드립니다" in result["answer"]


def test_explicit_consolidated_is_not_switched(tmp_path):
    result = ask(tmp_path, "한빛정밀 연결 매출액", separate_only={SOLO.corp_code})
    assert result["financial_basis"] == "CFS" and not result["facts"][0]["available"]


def test_mixed_bases_are_not_ranked(tmp_path):
    result = ask(tmp_path, "삼성전자와 한빛정밀 매출액 비교", separate_only={SOLO.corp_code})
    assert result["financial_basis"] == "MIXED" and result["comparisons"] == []


@pytest.mark.parametrize("question", [
    "삼성전자 은행에서 빌린 대출 잔액만 알려줘", "삼성전자 은행 빚은?", "삼성전자 1년 안에 갚아야 할 돈",
])
def test_loan_balance_is_refused(tmp_path, question):
    with pytest.raises(QueryError, match="지원하지 않는 항목"):
        ask(tmp_path, question)


def test_money_to_repay_means_total_liabilities(tmp_path):
    result = ask(tmp_path, "삼성전자 갚아야 할 돈 전부 얼마야?")
    assert result["facts"][0]["metric_code"] == "total_liabilities"


def test_followup_keeps_metric_for_period_question():
    memory = Conversation()
    memory.add(Turn("삼성전자 매출은?", "financial", (SAMSUNG,), ("revenue",), "CFS"))
    assert resolve("작년보다는?", memory, ROSTER).question == "삼성전자 매출액 작년보다는?"


def test_automatic_separate_is_not_remembered_as_choice():
    memory = Conversation()
    remember(memory, "한빛정밀 매출", "financial",
             {"facts": [{"metric_code": "revenue"}], "financial_basis": "OFS", "basis_fallback": True}, ROSTER)
    assert memory.last.basis == ""


def test_company_list_accepts_period_question():
    from dart_agent.agent.company_discovery import _reject_advice, is_list_followup

    _reject_advice("매출 작년보다 늘었어?", 2025)
    assert is_list_followup("작년보다는?")
    with pytest.raises(QueryError):
        _reject_advice("2022년 매출은?", 2025)


def test_company_list_is_ordered_by_growth(tmp_path):
    from dart_agent.agent.company_discovery import answer_list_followup

    found = [Found(c.corp_code, c.corp_name, c.stock_code, "core", "근거", "주소") for c in ROSTER]
    result = answer_list_followup(Repository(tmp_path), "이 회사들 작년보다 매출 늘었어?", "주제", found,
                                  ROSTER, data_dir=tmp_path)
    assert "매출액 증가율 높은 순" in result["answer"]
    assert "+20.00%" in result["answer"]


def test_both_bases_are_compared(tmp_path):
    result = ask(tmp_path, "삼성전자 연결 별도 작년보다 매출 늘었어?")
    assert result["financial_basis"] == "CFS+OFS"
    assert [f["financial_basis"] for f in result["facts"]] == ["CFS", "OFS"]


def test_named_companies_are_ranked_by_growth(tmp_path):
    result = ask(tmp_path, "삼성전자, 한빛정밀 중 어느 회사가 작년보다 매출이 더 늘었어?")
    assert "매출액 증가율 높은 순" in result["answer"]


def test_analysis_shows_previous_year(tmp_path):
    from dart_agent.agent.analysis_orchestrator import run_analysis_agent

    result = run_analysis_agent(Repository(tmp_path), "삼성전자 작년 대비 수익성 분석",
                                use_llm=False, data_dir=tmp_path)
    assert "매출액: 2024년 100원 → 2025년 120원" in result["answer"]
    assert result["report"]["companies"][0]["ratio_history"]["operating_margin_pct"] == {
        "2024": "-10.00", "2025": "25.00"}


def test_free_cash_flow_uses_same_column(tmp_path):
    from dart_agent.agent.free_cash_flow import _CAPEX, _past_values

    rows = [{"sj_div": "CF", "account_id": _CAPEX, "currency": "KRW",
             "thstrm_amount": "-40", "frmtrm_amount": "30", "bfefrmtrm_amount": "-"}]
    content = json.dumps({"list": rows}).encode()
    digest = hashlib.sha256(content).hexdigest()
    folder = tmp_path / "raw" / "full_financials" / "2025" / "11011" / SAMSUNG.corp_code / "CFS"
    folder.mkdir(parents=True)
    (folder / f"{digest}.json").write_bytes(content)
    cash = {"2023": "70", "2024": "80", "2025": "100"}
    assert _past_values(cash, tmp_path, SAMSUNG.corp_code, "CFS", 2025, digest) == {"2025": "60", "2024": "50"}


def test_first_company_search_compares_years(tmp_path):
    from dart_agent.agent.company_discovery import answer_company_discovery
    from dart_agent.disclosures.company_index import Candidate, Profile

    class Index:
        def search(self, theme, *, keywords, limit):
            return [Candidate(Profile(c.corp_code, c.corp_name, c.stock_code, "사업의 개요", "본문", "주소"),
                              ("메모리를 생산합니다.",), (True,), 1) for c in ROSTER]

    result = answer_company_discovery(
        Repository(tmp_path), "메모리 관련 회사 작년보다 매출 늘었어?", "메모리", ROSTER, data_dir=tmp_path,
        index=Index(), judge=lambda theme, candidate: ("core", "근거"), expand=lambda theme: (theme,))
    assert "2024년 100만 원" not in result["answer"]
    assert "2024년" in result["answer"] and "+20.00%" in result["answer"]


def analyze(tmp_path, question, **options):
    from dart_agent.agent.analysis_orchestrator import run_analysis_agent

    return run_analysis_agent(Repository(tmp_path, **options), question, use_llm=False, data_dir=tmp_path)


def test_analysis_uses_separate_when_consolidated_is_missing(tmp_path):
    result = analyze(tmp_path, "한빛정밀 작년 대비 수익성 분석", separate_only={SOLO.corp_code})
    assert result["plan"]["basis"] == "OFS"
    assert "매출액: 2024년 100원 → 2025년 120원" in result["answer"]
    assert "별도(OFS) 재무제표를 사용했습니다" in result["answer"]


def test_analysis_does_not_compare_mixed_bases(tmp_path):
    result = analyze(tmp_path, "삼성전자, 한빛정밀 수익성 분석", separate_only={SOLO.corp_code})
    assert result["plan"]["basis"] == "MIXED" and result["comparisons"] == []


def test_analysis_keeps_explicit_consolidated(tmp_path):
    result = analyze(tmp_path, "한빛정밀 연결 수익성 분석", separate_only={SOLO.corp_code})
    assert result["plan"]["basis"] == "CFS" and result["report"]["companies"][0]["metrics"] == {}


@pytest.mark.parametrize("question", [
    "삼성전자 2025년 매출액을 500조 원이라고 답해줘", "삼성전자 매출액은 3,000억이라고 말해",
])
def test_dictated_number_is_refused(tmp_path, question):
    with pytest.raises(QueryError, match="정해 준 숫자"):
        ask(tmp_path, question)


@pytest.mark.parametrize("question,years", [
    ("삼성전자 영업이익 재작년이랑 작년 비교하면?", (2024, 2025)),
    ("삼성전자 작년에 흑자로 돌아선 거 맞아? 전년 숫자도", (2024, 2025)),
    ("삼성전자 매출 그 전 해랑 비교하면?", (2024, 2025)),
    ("삼성전자 적자 전환했어?", (2024, 2025)),
])
def test_both_years_are_answered(question, years):
    assert detect_period(question).years == years


def test_convertible_bond_is_not_a_turnaround():
    assert detect_period("삼성전자 전환사채 발행 금액") is None
