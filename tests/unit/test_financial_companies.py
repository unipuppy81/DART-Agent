"""매출액 항목을 쓰지 않는 금융회사의 경로별 답변."""
import hashlib
import json
from decimal import Decimal

import pytest

from apps.api import financial_app
from dart_agent.agent.analysis_orchestrator import run_analysis_agent
from dart_agent.agent.company_discovery import parse_theme, sector_pattern
from dart_agent.agent.company_discovery import Found, answer_company_discovery, answer_list_followup
from dart_agent.agent.conversation_memory import Conversation, Turn, resolve
from dart_agent.agent.financial_analysis import analyze_financials, format_analysis
from dart_agent.agent.financial_query import (
    NO_REVENUE, Company, QueryError, answer_question, companies_without_revenue,
)
from dart_agent.agent.integrated_analysis import run_integrated_analysis
from dart_agent.agent.local_llm_financial import answer_with_local_llm
from dart_agent.agent.yearly_comparison import _row_hash
from dart_agent.disclosures.company_index import Candidate, Profile

ACCOUNTS = {
    "revenue": ("IS", "ifrs-full_Revenue"), "operating_profit": ("IS", "dart_OperatingIncomeLoss"),
    "net_income": ("IS", "ifrs-full_ProfitLoss"), "total_assets": ("BS", "ifrs-full_Assets"),
    "total_liabilities": ("BS", "ifrs-full_Liabilities"), "total_equity": ("BS", "ifrs-full_Equity"),
    "operating_cash_flow": ("CF", "ifrs-full_CashFlowsFromUsedInOperatingActivities"),
}
KB, SHINHAN, SAMSUNG, KIWOOM, BAD = (
    Company("00000001", "KB금융", "105560"), Company("00000002", "신한지주", "055550"),
    Company("00000003", "삼성전자", "005930"), Company("00000004", "키움증권", "039490"),
    Company("00000005", "불량상사", "000050"))
ROSTER = [KB, SHINHAN, SAMSUNG, KIWOOM, BAD]
# 매출액, 영업이익, 순이익, 자산, 부채, 자본, 영업현금흐름
VALUES = {KB: (None, 80, 60, 9000, 8400, 600, 50), SHINHAN: (None, 70, 50, 9500, 8900, 600, 40),
          SAMSUNG: (300, 40, 30, 500, 100, 400, 60), KIWOOM: (100, 20, 10, 700, 600, 100, 5)}
ANNUAL, QUARTER = "20260310000001", "20261114000001"


class Repository:
    """매출액 행이 없는 pass 회사가 섞인 저장소."""

    def __init__(self, data_dir):
        self.rows = {}
        for year, report in ((2025, "11011"), (2026, "11014")):
            for company, values in VALUES.items():
                amounts = {m: v for m, v in zip(ACCOUNTS, values) if v is not None}
                raw = [{"sj_div": ACCOUNTS[m][0], "account_id": ACCOUNTS[m][1], "account_nm": m, "currency": "KRW",
                        "thstrm_amount": str(v), "thstrm_add_amount": str(v * 3),
                        "frmtrm_amount": str(v // 2), "frmtrm_q_amount": str(v // 2),
                        "frmtrm_add_amount": str(v), "bfefrmtrm_amount": str(v // 4)}
                       for m, v in amounts.items()]
                content = json.dumps({"corp": company.corp_code, "list": raw}).encode()
                digest = hashlib.sha256(content).hexdigest()
                folder = data_dir / "raw" / "full_financials" / str(year) / report / company.corp_code / "CFS"
                folder.mkdir(parents=True)
                (folder / f"{digest}.json").write_bytes(content)
                for metric, row in zip(amounts, raw):
                    self.rows[company.corp_code, report, metric] = (amounts[metric], digest, _row_hash(row))

    def list_companies(self, as_of):
        return ROSTER

    def quality_statuses(self, request):
        return {c.corp_code: "fail" if c == BAD else "pass" for c in request.companies
                } if request.financial_basis == "CFS" else {}

    def financials(self, request):
        found = []
        for company in request.companies:
            for metric in request.db_metrics:
                row = self.rows.get((company.corp_code, request.report_code, metric))
                if not row or request.financial_basis != "CFS":
                    continue
                statement = ACCOUNTS[metric][0]
                periods = [("quarter", 1), ("cumulative", 3)] if statement == "IS" else [
                    ("period_end" if statement == "BS" else "cumulative", 1)]
                if request.report_code == "11011":
                    periods = periods[:1]
                found += [{"corp_code": company.corp_code, "metric_code": metric, "amount": Decimal(row[0] * times),
                           "currency": "KRW", "fs_div": "CFS", "quality_status": "pass", "period_basis": basis,
                           "rcept_no": ANNUAL if request.report_code == "11011" else QUARTER,
                           "source_sha256": row[1], "row_sha256": row[2]} for basis, times in periods]
        return found


@pytest.fixture
def repo(tmp_path):
    return Repository(tmp_path)


def ask(repo, tmp_path, question):
    return answer_question(repo, question, data_dir=tmp_path)


@pytest.mark.parametrize("question, name", [
    ("KB금융 매출액은?", "매출액"), ("KB금융 영업이익률은?", "영업이익률"), ("KB금융 순이익률은?", "순이익률"),
    ("KB금융 작년보다 매출액 늘었어?", "매출액"), ("KB금융 2024년 매출액은?", "매출액"),
    ("KB금융 3분기 매출액은?", "매출액"), ("KB금융 3분기 매출액 작년보다 늘었어?", "매출액"),
])
def test_revenue_question_explains_and_suggests(repo, tmp_path, question, name):
    result = ask(repo, tmp_path, question)
    assert f"- {name}: 해당 없음 ({NO_REVENUE})" in result["answer"]
    assert result["answer"].count("안내: 매출액 대신 영업이익, 당기순이익, 자산총계") == 1
    assert "조회 불가" not in result["answer"] and "3분기 누적'으로" not in result["answer"]
    assert not any(f["available"] for f in result["facts"])


def test_other_metrics_are_answered_together(repo, tmp_path):
    answer = ask(repo, tmp_path, "KB금융 매출액, 영업이익, 영업이익률, 자산총계는?")["answer"]
    assert "- 매출액: 해당 없음" in answer and "- 영업이익률: 해당 없음" in answer
    assert "- 영업이익: 80원" in answer and "- 자산총계: 9,000원" in answer
    assert "안내:" not in answer
    answer = ask(repo, tmp_path, "KB금융 작년보다 매출액, 영업이익 늘었어?")["answer"]
    assert "- 매출액: 해당 없음" in answer and "2024년 40원 → 2025년 80원" in answer
    answer = ask(repo, tmp_path, "KB금융 3분기 매출액, 영업이익은?")["answer"]
    assert "- 매출액: 해당 없음" in answer and "- 영업이익: 80원" in answer and "3분기 누적'으로" in answer


def test_local_mode_uses_same_answer(repo, tmp_path):
    answer = answer_with_local_llm(repo, "KB금융 매출액은?", data_dir=tmp_path)["answer"]
    assert "해당 없음" in answer


def test_failed_company_keeps_reason(repo, tmp_path):
    result = ask(repo, tmp_path, "불량상사 매출액은?")
    assert "- 매출액: 조회 불가 (품질검증 실패로 조회 제외)" in result["answer"]
    assert "안내:" not in result["answer"]


def test_two_company_comparison(repo, tmp_path):
    result = ask(repo, tmp_path, "KB금융과 삼성전자 매출액, 영업이익 비교")
    assert f"- 매출액: {NO_REVENUE}(KB금융)가 있어 비교할 수 없습니다." in result["answer"]
    assert "- 영업이익: KB금융이 삼성전자보다 40원 높습니다." in result["answer"]
    within = ask(repo, tmp_path, "KB금융 매출액과 영업이익 중 뭐가 더 커?")["answer"]
    assert f"- {NO_REVENUE}라 비교할 수 없습니다." in within


def test_ranking_keeps_companies_with_values(repo, tmp_path):
    result = ask(repo, tmp_path, "KB금융, 삼성전자, 키움증권 매출액 순위")
    assert "1위 삼성전자(005930): 300원" in result["answer"] and "2위 키움증권" in result["answer"]
    assert f"순위에서 뺀 회사: KB금융 ({NO_REVENUE})" in result["answer"]
    assert result["rankings"][0]["excluded"] == [KB.corp_code]
    alone = ask(repo, tmp_path, "KB금융, 신한지주, 삼성전자 매출액 순위")
    assert "순위를 매기지 않습니다" in alone["answer"] and alone["rankings"][0]["status"] == "unavailable"
    failed = ask(repo, tmp_path, "불량상사, 삼성전자, 키움증권 매출액 순위")["answer"]
    assert "일부 기업의 승인된 수치가 없어 전체 순위를 산출할 수 없습니다." in failed


@pytest.mark.parametrize("period", ["작년보다", "3분기 작년보다"])
def test_growth_ranking_shows_excluded(repo, tmp_path, period):
    answer = ask(repo, tmp_path, f"KB금융, 삼성전자, 키움증권 {period} 매출액 누가 더 늘었어?")["answer"]
    assert "1위" in answer and "2위" in answer
    assert f"순위에서 뺀 회사: KB금융 ({NO_REVENUE})" in answer
    none = ask(repo, tmp_path, f"KB금융, 신한지주 {period} 매출액 누가 더 늘었어?")["answer"]
    assert "증가율" not in none and none.count("해당 없음") == 2


def test_cross_basis(repo, tmp_path):
    result = ask(repo, tmp_path, "KB금융 연결과 별도 매출액 비교")
    assert "- 연결(CFS) 매출액: 해당 없음" in result["answer"]
    assert "차이를 계산할 수 없습니다" in result["answer"] and "안내:" not in result["answer"]
    assert result["comparisons"][0]["status"] == "unavailable"


def test_analysis_skips_general_company_ratios(repo, tmp_path):
    result = run_analysis_agent(repo, "KB금융 재무 분석해줘", use_llm=False, data_dir=tmp_path)
    answer = result["answer"]
    assert f"- 매출액·영업이익률·순이익률: 해당 없음 ({NO_REVENUE})" in answer
    assert "계산 불가" not in answer and "결측 지표" not in answer
    assert "- 부채비율: 1400.00%\n  ※ 은행·보험·증권은 업종 특성상 부채비율이 높아" in answer
    assert "- 영업이익: 80원" in answer
    trend = run_analysis_agent(repo, "KB금융 최근 3년 수익성 분석", use_llm=False, data_dir=tmp_path)["answer"]
    assert "2025년 80원" in trend and "영업이익률: 2023년" not in trend


def test_analysis_comparison(repo, tmp_path):
    mixed = run_analysis_agent(repo, "KB금융과 삼성전자 재무 분석", use_llm=False, data_dir=tmp_path)
    assert {c["status"] for c in mixed["comparisons"]} == {"unavailable"}
    assert "- 부채비율: 업종 특성이 다른 금융회사(KB금융)가 있어 비교하지 않음" in mixed["answer"]
    both = run_analysis_agent(repo, "KB금융과 신한지주 재무 분석", use_llm=False, data_dir=tmp_path)
    assert "- 부채비율: 신한지주 수치가 더 높음" in both["answer"]
    assert f"- 영업이익률: {NO_REVENUE}(KB금융, 신한지주)가 있어 비교하지 않음" in both["answer"]


def test_securities_with_revenue_are_unchanged(repo, tmp_path):
    answer = run_analysis_agent(repo, "키움증권 재무 분석", use_llm=False, data_dir=tmp_path)["answer"]
    assert "- 영업이익률: 20.00%" in answer and "※" not in answer and "해당 없음" not in answer
    assert "- 매출액: 100원" in ask(repo, tmp_path, "키움증권 매출액은?")["answer"]


def test_fixed_report_and_integrated(repo, tmp_path):
    text = format_analysis(analyze_financials(repo, ["KB금융"]))
    assert "해당 없음" in text and "누락 지표" not in text and "계산 불가" not in text
    answer = run_integrated_analysis(repo, "KB금융 사업과 재무 종합 분석", data_dir=tmp_path)["answer"]
    assert "해당 없음" in answer and "※ 은행·보험·증권은" in answer


class Index:
    def __init__(self, companies):
        self.companies = companies

    def search(self, theme, *, keywords, limit, names=None):
        return [Candidate(Profile(c.corp_code, c.corp_name, c.stock_code, "사업의 개요", "본문", "https://dart/"),
                          (f"{c.corp_name}는 {theme}업을 합니다.",), (True,), 1) for c in self.companies]


def discover(repo, tmp_path, companies, question="은행 관련 회사 알려줘", theme="은행"):
    return answer_company_discovery(
        repo, question, theme, ROSTER, index=Index(companies), expand=lambda theme: (), data_dir=tmp_path,
        judge=lambda theme, c: ("core", c.sentences[0]))


def names(result):
    return [c["corp_name"] for c in result["companies"]]


def test_discovery_sorts_by_assets_when_most_lack_revenue(repo, tmp_path):
    result = discover(repo, tmp_path, [SAMSUNG, KB, SHINHAN])
    assert names(result) == ["신한지주", "KB금융", "삼성전자"]
    assert "자산총계 큰 순" in result["answer"].splitlines()[0]
    assert "매출 대신 자산총계가 큰 순서로 정렬" in result["answer"]
    assert "매출액 해당 없음" in result["answer"] and "검증된 자료 없음" not in result["answer"]


def test_discovery_keeps_revenue_order_when_some_lack_it(repo, tmp_path):
    result = discover(repo, tmp_path, [KB, KIWOOM, SAMSUNG], theme="핀테크")
    assert names(result) == ["삼성전자", "키움증권", "KB금융"]
    assert "매출 큰 순" in result["answer"].splitlines()[0]
    assert f"{NO_REVENUE}(KB금융)는 매출 순서를 매길 수 없어 뒤에 두었습니다." in result["answer"]
    plain = discover(repo, tmp_path, [KIWOOM, SAMSUNG])["answer"]
    assert "금융회사" not in plain and "자산총계" not in plain


def test_sector_is_chosen_by_company_name(repo, tmp_path):
    result = discover(repo, tmp_path, [SAMSUNG, KIWOOM, KB])
    assert names(result)[0] == "KB금융" and "계열사 등으로 관련된 회사" in result["answer"]
    assert names(discover(repo, tmp_path, [KB, KIWOOM], theme="증권사"))[0] == "키움증권"


@pytest.mark.parametrize("theme, inside, outside", [
    ("은행", ["기업은행", "KB금융", "케이뱅크", "하나금융지주"], ["인포뱅크", "포스뱅크", "한국금융지주", "메리츠금융지주", "한화"]),
    ("보험사", ["삼성생명", "현대해상", "코리안리"], ["JW생명과학", "삼성카드"]),
    ("증권", ["NH투자증권"], ["KB금융"]),
])
def test_sector_names(theme, inside, outside):
    pattern = sector_pattern(theme)
    assert all(pattern.search(n) for n in inside) and not any(pattern.search(n) for n in outside)
    assert sector_pattern("반도체") is None


@pytest.mark.parametrize("question, theme", [
    ("증권사 알려줘", "증권"), ("보험회사 찾아줘", "보험"), ("게임사 찾아줘", "게임"),
])
def test_industry_suffix_is_read_as_company(question, theme):
    assert parse_theme(question, ROSTER) == theme


def test_large_financial_company_is_still_judged(repo, tmp_path, monkeypatch):
    monkeypatch.setattr("dart_agent.agent.company_discovery.BY_RELEVANCE", 1)
    monkeypatch.setattr("dart_agent.agent.company_discovery.BY_SIZE", 1)
    assert set(names(discover(repo, tmp_path, [KIWOOM, SAMSUNG, KB]))) == {"키움증권", "삼성전자", "KB금융"}


def test_discovery_growth_condition(repo, tmp_path):
    result = discover(repo, tmp_path, [KB, KIWOOM, SAMSUNG], "핀테크 회사 중 작년보다 매출 늘어난 곳", "핀테크")
    assert names(result) == ["삼성전자", "키움증권"]
    assert f"{NO_REVENUE}(KB금융)는 확인할 수 없습니다." in result["answer"]
    with pytest.raises(QueryError, match="영업이익이나 당기순이익으로"):
        discover(repo, tmp_path, [KB, SHINHAN], "은행 회사 중 작년보다 매출 늘어난 곳")
    past = discover(repo, tmp_path, [KB, SHINHAN], "은행 회사 작년보다 어때?")["answer"]
    assert "자산총계 2024년" in past


def follow(repo, tmp_path, companies, question):
    every = [Found(c.corp_code, c.corp_name, c.stock_code, "core", "", "https://dart/") for c in companies]
    return answer_list_followup(repo, question, "은행", every, ROSTER, data_dir=tmp_path)


@pytest.mark.parametrize("question, title", [
    ("매출액 순으로 보여줘", "매출액 높은 순"), ("영업이익률 높은 순으로", "영업이익률 높은 순"),
])
def test_list_followup(repo, tmp_path, question, title):
    some = follow(repo, tmp_path, [KB, KIWOOM, SAMSUNG], question)
    assert title in some["answer"] and names(some)[-1] == "KB금융" and len(names(some)) == 3
    assert "순서를 매길 수 없어 뒤에 두었습니다." in some["answer"]
    most = follow(repo, tmp_path, [KB, SHINHAN, KIWOOM], question)
    assert names(most) == ["신한지주", "KB금융", "키움증권"]
    assert "대신 자산총계로 정렬했습니다." in most["answer"]


def test_list_followup_with_other_metric(repo, tmp_path):
    result = follow(repo, tmp_path, [KB, SHINHAN, KIWOOM], "영업이익 높은 순")
    assert names(result) == ["KB금융", "신한지주", "키움증권"] and "금융회사" not in result["answer"]
    growth = follow(repo, tmp_path, [KB, KIWOOM, SAMSUNG], "작년보다 매출 많이 늘어난 순서")
    assert names(growth)[-1] == "KB금융" and "뒤에 두었습니다" in growth["answer"]


def test_company_name_only_after_list(repo):
    memory = Conversation(theme="은행", on_list=True, turns=[Turn("은행 회사", "discovery", ())])

    def lacking(companies):
        return companies_without_revenue(repo, companies, as_of="20261221", year=2025)

    assert resolve("KB금융은?", memory, ROSTER, lacking).question == "KB금융 영업이익, 당기순이익, 자산총계는?"
    assert resolve("삼성전자는?", memory, ROSTER, lacking).question == "삼성전자 매출액, 영업이익률은?"


def test_chat_company_switch(repo, monkeypatch):
    monkeypatch.setattr(financial_app, "plan_screen", lambda *args, **options: None)
    first = financial_app._answer_auto(repo, financial_app.ChatBody(question="삼성전자 매출액은?", mode="auto"), None)
    body = financial_app.ChatBody(question="KB금융은?", mode="auto")
    result = financial_app._answer_auto(repo, body, first["session_id"])
    assert result["resolved_question"] == "KB금융 매출액은?"
    assert "해당 없음" in result["answer"] and "안내:" in result["answer"]
