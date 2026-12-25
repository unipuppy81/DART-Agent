"""3분기 재무제표 표준화·검증 테스트"""

import hashlib
import json

import pytest

from dart_agent.agent.conversation_memory import Conversation, remember, resolve
from dart_agent.agent.financial_query import Company, QueryError, answer_question
from dart_agent.agent.quarterly import Quarter, detect_quarter
from dart_agent.agent.yearly_comparison import _row_hash
from dart_agent.financial.standardization import STANDARD_COLUMNS, standardize_annual_financials
from dart_agent.financial.validation import validate_annual_financials
from dart_agent.storage.files import write_csv
from dart_agent.storage.postgres_quality import _read_metrics


COMPANY = {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}
ACCOUNTS = (
    ("BS", "ifrs-full_Assets", "자산총계", "1000", ""),
    ("BS", "ifrs-full_Liabilities", "부채총계", "400", ""),
    ("BS", "ifrs-full_Equity", "자본총계", "600", ""),
    ("IS", "ifrs-full_Revenue", "매출액", "300", "800"),
    ("IS", "dart_OperatingIncomeLoss", "영업이익", "70", "200"),
    ("IS", "ifrs-full_ProfitLoss", "당기순이익", "50", "150"),
    ("CF", "ifrs-full_CashFlowsFromUsedInOperatingActivities", "영업활동현금흐름", "300", ""),
    ("CF", "ifrs-full_CashFlowsFromUsedInInvestingActivities", "투자활동현금흐름", "-100", ""),
    ("CF", "ifrs-full_CashFlowsFromUsedInFinancingActivities", "재무활동현금흐름", "-50", ""),
)
ARGS = {"company": COMPANY, "year": 2026, "report_code": "11014", "financial_basis": "CFS"}


def _source():
    """3분기 연결재무제표 모의 데이터"""

    return [{
        **COMPANY, "bsns_year": "2026", "reprt_code": "11014", "rcept_no": "20261114000001",
        "fs_div": "CFS", "sj_div": statement, "account_id": account_id, "account_nm": name,
        "account_detail": "-", "thstrm_nm": "제 58 기 3분기" + ("말" if statement == "BS" else ""),
        "thstrm_amount": amount, "thstrm_add_amount": cumulative, "currency": "KRW",
        "source_sha256": "abc123", "row_sha256": f"row-{i}", "quality_flags": "",
    } for i, (statement, account_id, name, amount, cumulative) in enumerate(ACCOUNTS)]


def _run(source):
    """표준화 후 검증"""

    rows, _ = standardize_annual_financials(source, **ARGS)
    return rows, validate_annual_financials(source, rows, **ARGS)


def _amounts(rows, metric):
    return {row["period_basis"]: row["amount"] for row in rows if row["metric_code"] == metric}


def test_periods_by_statement():
    """손익은 3개월·누적, 현금흐름은 누적, 재무상태는 분기말"""

    rows, report = _run(_source())
    assert report["status"] == "pass"
    assert _amounts(rows, "revenue") == {"quarter": "300", "cumulative": "800"}
    assert _amounts(rows, "operating_cash_flow") == {"cumulative": "300"}
    assert _amounts(rows, "total_assets") == {"period_end": "1000"}


def test_forged_cumulative_fails():
    """누적 금액 변조 탐지"""

    source = _source()
    rows, _ = _run(source)
    next(row for row in rows
         if row["metric_code"] == "revenue" and row["period_basis"] == "cumulative")["amount"] = "801"
    report = validate_annual_financials(source, rows, **ARGS)
    assert "amount_mismatch" in {item["code"] for item in report["issues"]}


def test_missing_cumulative_warns():
    """누적 금액 부재는 경고"""

    source = _source()
    source[3]["thstrm_add_amount"] = ""
    rows, report = _run(source)
    assert report["status"] == "warning"
    assert _amounts(rows, "revenue") == {"quarter": "300"}
    assert "period_amount_missing" in {item["code"] for item in report["issues"]}


def test_quarter_above_cumulative_warns():
    """3개월 매출이 누적보다 크면 경고"""

    source = _source()
    source[3]["thstrm_amount"] = "900"
    _, report = _run(source)
    assert "quarter_exceeds_cumulative" in {item["code"] for item in report["issues"]}


def test_loader_keeps_both_periods(tmp_path):
    """적재 대상에 3개월·누적 지표를 모두 포함"""

    rows, _ = _run(_source())
    path = tmp_path / "metrics.csv"
    write_csv(path, STANDARD_COLUMNS, rows)
    metrics = _read_metrics(path, COMPANY, 2026, "11014", "CFS", "abc123")
    assert [m["period_basis"] for m in metrics if m["metric_code"] == "revenue"] == [
        "quarter", "cumulative"]
    with pytest.raises(ValueError, match="reprt_code|period_basis"):
        _read_metrics(path, COMPANY, 2026, "11011", "CFS", "abc123")


@pytest.mark.parametrize("question,expected", [
    ("삼성전자 3분기 매출은?", Quarter(False, False, False)),
    ("삼성전자 3분기 누적 영업이익", Quarter(True, False, False)),
    ("삼성전자 1~9월 매출", Quarter(True, False, False)),
    ("삼성전자 3Q 매출이 작년보다 늘었어?", Quarter(False, True, False)),
    ("삼성전자 3분기 매출 전년 동기 대비", Quarter(False, True, False)),
    ("삼성전자 작년 3분기 매출은?", Quarter(False, False, True)),
    ("삼성전자 2025년 3분기 매출은?", Quarter(False, False, True)),
    ("삼성전자 지난 분기 매출은?", Quarter(False, False, False)),
    ("삼성전자 매출은?", None),
])
def test_detect_quarter(question, expected):
    assert detect_quarter(question) == expected


@pytest.mark.parametrize("question", [
    "삼성전자 1분기 매출", "삼성전자 상반기 매출", "삼성전자 3분기 매출 전분기 대비",
    "삼성전자 2024년 3분기 매출", "삼성전자 분기별 매출",
])
def test_other_quarters_rejected(question):
    with pytest.raises(QueryError, match="분기"):
        detect_quarter(question)


class _Repository:
    """3분기 지표를 돌려주는 저장소"""

    def __init__(self, data_dir):
        raw = []
        for row in _source():
            raw.append({**row, "frmtrm_amount": "500" if row["sj_div"] == "BS" else "200",
                        "frmtrm_q_amount": "200", "frmtrm_add_amount": "600"})
        content = json.dumps({"list": raw}, ensure_ascii=False).encode("utf-8")
        self.digest = hashlib.sha256(content).hexdigest()
        folder = data_dir / "raw" / "full_financials" / "2026" / "11014" / COMPANY["corp_code"] / "CFS"
        folder.mkdir(parents=True)
        (folder / f"{self.digest}.json").write_bytes(content)
        self.raw = raw

    def list_companies(self, as_of):
        return [Company(**COMPANY)]

    def quality_statuses(self, request):
        return {COMPANY["corp_code"]: "pass"}

    def financials(self, request):
        assert request.report_code == "11014"
        rows, _ = standardize_annual_financials(_source(), **ARGS)
        by_account = {row["account_id"]: _row_hash(row) for row in self.raw}
        return [{**row, "quality_status": "pass", "rcept_no": "20261114000001",
                 "row_sha256": by_account[row["account_id"]], "source_sha256": self.digest}
                for row in rows if row["metric_code"] in request.db_metrics]


def _ask(tmp_path, question):
    return answer_question(_Repository(tmp_path), question, data_dir=tmp_path)


def test_quarter_and_cumulative_answers(tmp_path):
    assert "매출액: 300원" in _ask(tmp_path / "a", "삼성전자 3분기 매출은?")["answer"]
    assert "매출액: 800원" in _ask(tmp_path / "b", "삼성전자 3분기 누적 매출은?")["answer"]


def test_same_quarter_comparison(tmp_path):
    answer = _ask(tmp_path / "a", "삼성전자 3분기 매출이 작년보다 늘었어?")["answer"]
    assert "2025년 200원 → 2026년 300원" in answer and "+50.00%" in answer
    answer = _ask(tmp_path / "b", "삼성전자 3분기 누적 매출 전년 대비")["answer"]
    assert "2025년 600원 → 2026년 800원" in answer


def test_balance_compares_with_year_end(tmp_path):
    answer = _ask(tmp_path / "a", "삼성전자 3분기 자산총계 작년보다 늘었어?")["answer"]
    assert "2025년 말 500원 → 2026년 3분기 말 1,000원" not in answer  # 전년 말 대차 불일치
    assert "확인 불가" in answer
    with_prior = _ask(tmp_path / "b", "삼성전자 작년 3분기 자산총계")["answer"]
    assert "조회 불가" in with_prior


def test_cash_flow_is_cumulative(tmp_path):
    answer = _ask(tmp_path, "삼성전자 3분기 영업활동현금흐름")["answer"]
    assert "영업활동현금흐름(3분기 누적): 300원" in answer


def test_followup_keeps_quarter():
    roster = [Company(**COMPANY)]
    memory = Conversation()
    remember(memory, "삼성전자 3분기 매출은?", "financial",
             {"facts": [{"metric_code": "revenue"}], "financial_basis": "CFS"}, roster)
    assert resolve("영업이익은?", memory, roster).question == "삼성전자 3분기 영업이익은?"
    assert resolve("작년보다는?", memory, roster).question == "삼성전자 3분기 매출액 작년보다는?"
    assert resolve("연간은?", memory, roster).question == "삼성전자 매출액"


def test_separate_basis_is_not_read_as_each_quarter():
    assert detect_quarter("가나전자 3분기 별도 매출액") is not None
