"""지표명·회사명 인식과 지원 범위 차단."""
import pytest

from dart_agent.agent.financial_query import (
    Company, QueryError, _select_companies, _select_metrics, reject_unsupported_scope,
)

ROSTER = [Company("1", "원", "205500"), Company("2", "삼성전자", "005930"),
          Company("3", "대상", "001680"), Company("4", "SK", "034730"), Company("5", "기아", "000270")]


def names(question):
    return [c.corp_name for c in _select_companies(question, ROSTER)]


@pytest.mark.parametrize("question, expected", [
    ("매출액과 영업이익", {"revenue", "operating_profit"}),
    ("매출이 얼마야", {"revenue"}),
    ("영업 이익 알려줘", {"operating_profit"}),
    ("매출액에서 영업이익이 몇 퍼센트야?", {"operating_margin"}),
    ("순이익이 매출의 몇 %인가", {"net_margin"}),
    ("영업이익률은?", {"operating_margin"}),
    ("에이프로젠 자산총계", {"total_assets"}),
    ("매출에서 영업이익이 몇 프로야?", {"operating_margin"}),
    ("영업활동 현금흐름과 당기순이익 비교", {"operating_cash_flow", "net_income"}),
])
def test_metric_names(question, expected):
    assert set(_select_metrics(question)) == expected


@pytest.mark.parametrize("question", [
    "매출이익은?", "매출할인 규모", "총자본금은?", "법인세비용차감전 순이익은?", "지배주주지분 순이익",
    "매출에서 부채총계가 차지하는 비율",
])
def test_rejects_other_account_names(question):
    with pytest.raises(QueryError):
        _select_metrics(question)


@pytest.mark.parametrize("question", [
    "2025년 7월 매출액", "월별 영업이익", "매출액을 엔화로", "북미 매출은?", "사업부별 영업이익",
    "PER은?", "재고자산은 얼마야?", "유동비율 알려줘", "국내 시장 매출",
])
def test_rejects_unsupported_scope(question):
    with pytest.raises(QueryError):
        reject_unsupported_scope(question)


@pytest.mark.parametrize("question", [
    "2025년 12월 말 자산총계", "2025년 12월 31일 기준 부채총계", "2025년 연결 매출액", "12월 결산 기준 매출액", "코아시아매출액",
])
def test_allows_annual_questions(question):
    reject_unsupported_scope(question)


@pytest.mark.parametrize("question, expected", [
    ("삼성전자 매출액은 몇 조 원이야?", ["삼성전자"]),
    ("원 단위로 삼성전자 매출액", ["삼성전자"]),
    ("원 2025년 매출액", ["원"]),
    ("삼성전자를 대상으로 매출액 조회", ["삼성전자"]),
    ("대상의 매출액", ["대상"]),
    ("삼성전자 환위험 관리의 주된 대상은?", ["삼성전자"]),
    ("삼성전자와 대상 매출 비교", ["삼성전자", "대상"]),
    ("기아매출액", ["기아"]),
    ("SK와 삼성전자 매출액 비교", ["SK", "삼성전자"]),
])
def test_company_names(question, expected):
    assert sorted(names(question)) == sorted(expected)


def test_ascii_name_inside_word_is_ignored():
    with pytest.raises(QueryError):
        names("SKC 매출액")
