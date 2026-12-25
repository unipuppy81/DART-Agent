"""증자·감자·사채·자기주식 사건: 수집, 정리, 질문 해석, 답변, 이어 묻기."""
import io
import json
import zipfile
from datetime import date
from decimal import Decimal

import pytest

from dart_agent.agent.conversation_memory import Conversation, Turn, remember
from dart_agent.agent.event_search import (
    answer_company_events, answer_event_search, describe, plan_events, read_kinds, read_period,
)
from dart_agent.agent.financial_query import Company, QueryError
from dart_agent.clients.opendart import DartLimitError
from dart_agent.events.kinds import is_original, kind_of_report
from dart_agent.events.records import date_of, make_event, number_of, read_events
from dart_agent.ingestion.corporate_events import Collector, collect, first_submitted, quarters
from dart_agent.storage.postgres_events import Coverage

ROSTER = [Company("00000001", "가나전자", "000001"), Company("00000002", "다라바이오", "000002"),
          Company("00000003", "마바화학", "000003")]
COVERAGE = Coverage(date(2025, 1, 1), date(2026, 12, 25))
BOND = {"rcept_no": "20261201000001", "corp_cls": "K", "corp_code": "00000002", "corp_name": "다라바이오", "bddd": "2026년 11월 20일",
        "bd_fta": "10,000,000,000", "bdis_mthn": "사모", "cv_prc": "5,000", "cvisstk_cnt": "2,000,000", "cvisstk_tisstk_vs": "15.65",
        "cvrqpd_bgd": "2027년 11월 28일", "cvrqpd_edd": "2031년 10월 28일", "fdpp_op": "6,000,000,000", "fdpp_etc": "4,000,000,000"}
PAID = {"rcept_no": "20261110000009", "corp_cls": "K", "corp_code": "00000002", "corp_name": "다라바이오", "nstk_ostk_cnt": "1,000,000",
        "nstk_estk_cnt": "-", "bfic_tisstk_ostk": "10,000,000", "ic_mthn": "제3자배정증자", "fdpp_op": "3,000,000,000"}
BUY = {"rcept_no": "20261215000456", "corp_cls": "Y", "corp_code": "00000001", "corp_name": "가나전자", "aqpln_stk_ostk": "100,000",
       "aqpln_stk_estk": "-", "aqpln_prc_ostk": "30,000,000,000", "aqexpd_bgd": "2026년 12월 16일", "aqexpd_edd": "2027년 03월 15일",
       "aq_pp": "주주가치 제고", "aq_mth": "장내매수", "aq_dd": "2026년 12월 15일"}
SMALL = {**BUY, "rcept_no": "20260105000001", "corp_code": "00000003", "corp_name": "마바화학", "aqpln_prc_ostk": "2,000,000,000",
         "aq_dd": "2026년 01월 05일"}
EMPTY = {**PAID, "rcept_no": "20261120000001", "corp_code": "00000003", "corp_name": "마바화학", "nstk_ostk_cnt": "-", "fdpp_op": "-"}


class Repo:
    records = [make_event("convertible_bond", BOND), make_event("paid_increase", PAID, "20260901"), make_event("buyback", BUY),
               make_event("buyback", SMALL), make_event("paid_increase", EMPTY)]

    def events(self, kinds, start, end, corp_codes=None):
        found = [e for e in self.records if e.kind in kinds and start <= e.happened_on <= end
                 and (corp_codes is None or e.corp_code in corp_codes)]
        return sorted(found, key=lambda e: e.happened_on, reverse=True)


def _plan(question, memory=None):
    return plan_events(question, ROSTER, COVERAGE, memory)


def _search(question, memory=None):
    return answer_event_search(Repo(), question, _plan(question, memory), ROSTER, COVERAGE)


def _names(result):
    return [c["corp_name"] for c in result["companies"]]


def test_report_names():
    assert kind_of_report("[기재정정]주요사항보고서(유상증자결정)").code == "paid_increase"
    assert kind_of_report("주요사항보고서(자기주식취득 신탁계약 체결 결정)").code == "trust_contract"
    # 회사가 이미 발행한 사채를 되사거나 파는 공시는 다른 사건
    assert kind_of_report("주요사항보고서(자기전환사채매도결정)") is None


def test_values():
    assert (number_of("1,234"), number_of("-"), number_of("해당사항없음"), number_of("")) == (Decimal(1234), None, None, None)
    assert date_of("2026년 05월 21일") == date(2026, 5, 21) and date_of("미정") is None


def test_records_use_the_right_items():
    bond, paid, buy = Repo.records[:3]
    assert (bond.amount, bond.price, bond.shares, bond.percent) == (10**10, 5000, 2 * 10**6, Decimal("15.65"))
    assert bond.happened_on == date(2026, 11, 20) and not bond.issues
    # 유상증자는 결정일이 없어 처음 공시한 날을 사용
    assert (paid.amount, paid.percent, paid.happened_on) == (3 * 10**9, 10, date(2026, 9, 1))
    assert (buy.amount, buy.shares, buy.end_on) == (3 * 10**10, 100000, date(2027, 3, 15))


def test_empty_and_inconsistent_records_are_flagged():
    assert Repo.records[4].issues == ("withdrawn",) and "철회" in describe(Repo.records[4])[0]
    # 출자전환처럼 주식 수만 적힌 공시는 철회가 아님
    debt_swap = make_event("paid_increase", {**PAID, "fdpp_op": "-"})
    assert debt_swap.issues == ("no_amount",) and "금액이 적혀 있지 않습니다" in " ".join(describe(debt_swap))
    assert make_event("convertible_bond", {**BOND, "bd_fta": "10,000,000"}).issues == ("price_mismatch",)


def test_capital_reduction_amount_is_the_decrease():
    event = make_event("capital_reduction", {"rcept_no": "20260301000001", "corp_code": "1", "corp_name": "가", "bfcr_cpt": "500", "atcr_cpt": "100",
                                             "cr_rt_ostk": "80", "crstk_ostk_cnt": "8", "crstk_estk_cnt": "-"})
    assert (event.amount, event.percent, event.shares) == (400, 80, 8)


@pytest.mark.parametrize("question, kinds", [
    ("가나전자 자사주 샀어?", ("buyback", "trust_contract")), ("자사주 판 회사", ("treasury_disposal",)),
    ("자사주 신탁 해지한 회사", ("trust_termination",)), ("CB 발행한 회사", ("convertible_bond",)),
    ("유상증자한 회사", ("paid_increase", "mixed_increase")), ("감자한 회사", ("capital_reduction",)),
    ("감자 관련 회사", ()), ("감자칩 만드는 회사", ()), ("영업이익 상위 회사", ()),
])
def test_kinds(question, kinds):
    assert read_kinds(question)[0] == kinds


@pytest.mark.parametrize("text, start, end", [
    ("최근 한 달", date(2026, 11, 26), date(2026, 12, 25)), ("최근 1년", date(2025, 12, 26), date(2026, 12, 25)),
    ("2026년 3월에", date(2026, 3, 1), date(2026, 3, 31)), ("작년", date(2025, 1, 1), date(2025, 12, 31)),
    ("올해 상반기", date(2026, 1, 1), date(2026, 6, 30)), ("작년 4분기", date(2025, 10, 1), date(2025, 12, 31)),
    ("지난달", date(2026, 11, 1), date(2026, 11, 30)), ("이번 달", date(2026, 12, 1), date(2026, 12, 25)),
    ("2026년 이후", date(2026, 1, 1), date(2026, 12, 25)), ("2024년에", date(2024, 1, 1), date(2024, 12, 31)),
])
def test_periods(text, start, end):
    assert read_period(text, COVERAGE.end_on)[:2] == (start, end)


@pytest.mark.parametrize("question", [
    "자사주 소각한 회사", "2024년에 유상증자한 회사", "유상증자 안 한 회사", "유상증자 호재인 회사", "서울에 있는 전환사채 발행 회사",
    "전환사채 잔액 많은 회사",
])
def test_unreadable_questions_are_refused(question):
    with pytest.raises(QueryError):
        _plan(question)


def test_remaining_balance_is_not_answered_with_debt():
    with pytest.raises(QueryError, match="남은 금액"):
        _plan("다라바이오 전환사채 잔액은?")
    assert _plan("다라바이오 자사주 보유 비율은?") is None


def test_missing_data_is_not_reported_as_no_event():
    with pytest.raises(QueryError, match="아직 없습니다"):
        plan_events("최근 유상증자한 회사", ROSTER, None)


def test_company_answer():
    plan = _plan("다라바이오 전환사채 발행했어?")
    answer = answer_company_events(Repo(), "", plan, COVERAGE)["answer"]
    assert "2026-11-20 결정" in answer and "100억 원" in answer and "전환가 5,000원" in answer
    assert "(주식 총수의 15.65%)" in answer
    assert "운영자금 60억 원" in answer and "실제로 끝났는지" in answer
    none = answer_company_events(Repo(), "", _plan("가나전자 전환사채 발행했어?"), COVERAGE)["answer"]
    assert "2025-01-01~2026-12-25에 결정 공시가 없습니다" in none


def test_market_answer_orders_and_filters():
    assert _names(_search("올해 자사주 많이 산 회사")) == ["가나전자", "마바화학"]
    assert _names(_search("최근 자사주 산 회사")) == ["가나전자"]
    assert _names(_search("자사주 100억 이상 산 회사")) == ["가나전자"]
    assert _names(_search("올해 유상증자한 코스닥 회사 금액 큰 순")) == ["다라바이오"]
    with pytest.raises(QueryError, match="없습니다"):
        _search("올해 전환사채 발행한 코스피 회사")


def test_withdrawn_event_is_not_counted(monkeypatch):
    assert _names(_search("올해 유상증자한 회사")) == ["다라바이오"]
    swap = make_event("paid_increase", {**PAID, "rcept_no": "20261121000001", "corp_code": "00000003", "fdpp_op": "-"})
    monkeypatch.setattr(Repo, "records", [*Repo.records, swap])
    assert set(_names(_search("올해 유상증자한 회사"))) == {"다라바이오", "마바화학"}
    result = _search("올해 유상증자 많이 한 회사")
    assert _names(result) == ["다라바이오"] and "1곳은 순서에서 뺐습니다" in result["answer"]


def test_renewed_trust_contracts_are_explained(monkeypatch):
    row = {"corp_cls": "K", "corp_code": "00000001", "corp_name": "가나전자", "ctr_prc": "10,000,000,000"}
    trusts = [make_event("trust_contract", {**row, "rcept_no": f"2026{m:02d}01000001", "bddd": f"2026년 {m}월 1일"}) for m in (2, 5, 8)]
    monkeypatch.setattr(Repo, "records", trusts)
    answer = answer_company_events(Repo(), "", _plan("가나전자 자사주 신탁계약"), COVERAGE)["answer"]
    assert "합계 300억 원(가장 큰 계약 100억 원)" in answer and "실제 산 금액보다 클 수 있습니다" in answer
    assert "실제 산 금액보다 클 수 있습니다" in _search("올해 자사주 많이 산 회사")["answer"]


def test_reverse_and_partial_readings_are_refused():
    for question in ("유상증자 없는 회사 알려줘", "전환가 1000원 이하 CB 회사", "유상증자가 뭐야", "어제 뉴스 유상증자 주가 오른 회사"):
        with pytest.raises(QueryError):
            _plan(question)
    assert _plan("가나전자 자사주 몇 주 갖고 있어?") is None
    assert _plan("가나전자 증자 후 자본총계 얼마야") is None


def test_reduction_kinds_are_told_apart(monkeypatch):
    row = {"corp_cls": "K", "corp_name": "가", "bfcr_cpt": "500", "atcr_cpt": "100", "crstk_ostk_cnt": "8", "bddd": "2026년 12월 1일"}
    monkeypatch.setattr(Repo, "records", [
        make_event("capital_reduction", {**row, "rcept_no": "20261201000001", "corp_code": "00000001", "cr_mth": "무상병합", "cr_rs": "결손금 보전"}),
        make_event("capital_reduction", {**row, "rcept_no": "20261201000002", "corp_code": "00000002", "cr_mth": "자기주식 소각", "cr_rs": "주주가치"})])
    assert _names(_search("무상감자한 회사")) == ["가나전자"] and len(_names(_search("감자한 회사"))) == 2
    with pytest.raises(QueryError, match="없습니다"):
        _search("유상감자 한 회사")


def test_conditions_on_events():
    assert _plan("자사주 100억 넘게 산 회사").strict and _plan("유상증자 100억에서 300억 사이 회사").high == 300 * 10**8
    assert _plan("작년이랑 올해 유상증자한 회사").start.year == 2025 and _plan("작년이랑 올해 유상증자한 회사").end.year == 2026
    assert _plan("전환사채 3번 이상 발행한 회사").times == 3
    assert len(_plan("자사주 처분하고 교환사채 발행한 회사").every) == 2 and not _plan("CB나 BW 발행한 회사").every
    assert _plan("운영자금 목적 유상증자 회사").fund == "운영"
    # '2025년 순손실'의 연도는 실적 연도
    assert _plan("2025년 순손실 난 회사 중 교환사채 발행한 곳").period == "최근 1년"


def test_first_place_means_largest():
    plan = _plan("코스닥에서 전환사채 규모 1위는?")
    assert (plan.sort, plan.limit) == ("amount", 1)


def test_company_followups():
    memory = Conversation()
    question = "가나전자 자사주 샀어?"
    plan = _plan(question)
    remember(memory, question, "event", {**answer_company_events(Repo(), question, plan, COVERAGE), "event_plan": plan}, ROSTER)
    assert _plan("그럼 처분은?", memory).kinds == ("treasury_disposal",)
    assert _plan("작년에는?", memory).end == date(2025, 12, 31)
    assert _plan("다라바이오는?", memory).companies == (ROSTER[1],)
    assert _plan("영업이익은?", memory) is None


def test_ordinal_company_after_a_list():
    memory = Conversation()
    question = "올해 자사주 많이 산 회사"
    plan = _plan(question)
    remember(memory, question, "event", {**answer_event_search(Repo(), question, plan, ROSTER, COVERAGE), "event_plan": plan}, ROSTER)
    assert _plan("2위 회사 자사주 내역", memory).companies == (ROSTER[2],)
    assert _plan("전환사채는?", memory).period == "2026년" and _plan("전환사채는?", memory).within is None
    assert _plan("100억 이상만", memory).low == 10**10


def test_first_date_is_read_from_the_corrected_document():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as files:
        files.writestr("a.xml", "<P>2. 정정대상 공시서류의 최초제출일 :</P><P>2025년 12월 15일</P>")
    assert first_submitted(buffer.getvalue()) == "20251215"
    assert is_original("[첨부추가]주요사항보고서(유상증자결정)") and not is_original("[기재정정]주요사항보고서(유상증자결정)")


def test_financial_condition_is_kept_for_the_ranking():
    plan = _plan("전환사채 발행한 코스닥 회사 중 부채비율 낮은 곳 5개")
    assert (plan.screen.sort, plan.screen.descending, plan.screen.limit, plan.market) == ("debt_ratio", False, 5, "KOSDAQ")
    assert _plan("반도체 회사 중 전환사채 발행한 곳").theme == "반도체"


def test_followups():
    memory = Conversation(turns=[Turn("다라바이오 매출은?", "financial", (ROSTER[1],), ("revenue",))])
    assert _plan("전환사채는?", memory).companies == (ROSTER[1],)
    assert _plan("최근 유상증자한 회사", memory).companies == ()
    question = "올해 자사주 산 회사"
    plan = _plan(question)
    remember(memory, question, "event", {**answer_event_search(Repo(), question, plan, ROSTER, COVERAGE), "event_plan": plan}, ROSTER)
    again = _plan("금액 큰 순으로", memory)
    assert (again.kinds, again.sort, again.period) == (plan.kinds, "amount", "2026년")
    assert _plan("그중 유상증자한 곳은?", memory).within == memory.pool
    assert _plan("부채비율 낮은 순으로", memory) is None


class Client:
    """목록 한 쪽과 상세를 돌려주는 가짜 API."""

    def __init__(self):
        self.calls = []

    def get_filing_list(self, start, end, filing_type, market, page):
        self.calls.append(("list", start, market, page))
        rows = [{"corp_code": "00000002", "report_nm": "[기재정정]주요사항보고서(유상증자결정)", "rcept_no": "20260110000009"},
                {"corp_code": "00000002", "report_nm": "주요사항보고서(유상증자결정)", "rcept_no": "20260105000001"},
                {"corp_code": "99999999", "report_nm": "주요사항보고서(유상증자결정)", "rcept_no": "20260106000001"}]
        return {"list": rows if market == "K" else [], "total_page": 1}

    def get_event_details(self, endpoint, corp_code, start, end):
        self.calls.append(("detail", endpoint, corp_code, start))
        return {"list": [{**PAID, "rcept_no": "20260110000009"}]}


def test_collection_is_resumable_and_keeps_first_date(tmp_path):
    client = Client()
    span = (date(2026, 1, 1), date(2026, 3, 31))
    run = lambda c: collect([Collector(c, tmp_path, sleep=lambda s: None)], {"00000002"}, *span)  # noqa: E731
    assert run(client)["details"] == 1
    event = next(read_events(tmp_path))
    assert event.first_filed_on == date(2026, 1, 5) and event.filed_on == date(2026, 1, 10) and len(event.source_sha256) == 64
    again = Client()
    assert run(again)["skipped"] == 1 and not again.calls


def test_call_limit_stops_collection(tmp_path):
    with pytest.raises(DartLimitError):
        collect([Collector(Client(), tmp_path, max_calls=1, sleep=lambda s: None)], {"00000002"}, date(2026, 1, 1), date(2026, 3, 31))


def test_quarters_stay_within_the_list_limit():
    assert quarters(date(2025, 11, 15), date(2026, 2, 3)) == [("20251115", "20251231"), ("20260101", "20260203")]


def test_raw_file_is_not_changed(tmp_path):
    collect([Collector(Client(), tmp_path, sleep=lambda s: None)], {"00000002"}, date(2026, 1, 1), date(2026, 3, 31))
    saved = json.loads((tmp_path / "raw/corporate_events/details/paid_increase/00000002.json").read_text(encoding="utf-8"))
    assert saved["list"][0]["fdpp_op"] == "3,000,000,000"
