"""전체 상장사 순위·조건 검색: 질문 해석, 색인, 답변, 대화 범위."""
import json
import time
from decimal import Decimal

import pytest

from dart_agent.agent import screening, screening_index
from dart_agent.agent.company_discovery import Found
from dart_agent.agent.conversation_memory import Conversation, Turn, remember
from dart_agent.agent.financial_query import Company, QueryError
from dart_agent.agent.screening import (
    Condition, answer_company_ratios, answer_screen, company_ratios, parse_screen, plan_screen,
)
from dart_agent.agent.screening_index import Entry, _row_hash, build_index, load_index, read_company, select_entries

ROSTER = [Company("1", "가나전자", "000001"), Company("2", "다라식품", "000002"),
          Company("3", "마바화학", "000003"), Company("4", "사아은행", "000004")]
EOK = 10**8


def _entry(code, name, market, basis="CFS", **values):
    """연도별 값은 2023, 2024, 2025년 순서의 억 원 단위."""
    return Entry(code, name, f"00000{code}", market, basis, "20260310000001", "a" * 64, {
        metric: {2023 + i: Decimal(v) * (1 if metric == "eps" else EOK) for i, v in enumerate(series) if v is not None}
        for metric, series in values.items()})


ENTRIES = {("1", "CFS"): _entry("1", "가나전자", "KOSPI", revenue=(100, 200, 300), operating_profit=(-5, -1, 30),
                                net_income=(-5, -2, 20), total_assets=(100, 100, 300), total_liabilities=(50, 50, 200),
                                total_equity=(50, 50, 100), eps=(1, 2, 3000)),
           ("2", "CFS"): _entry("2", "다라식품", "KOSDAQ", revenue=(500, 400, 380), operating_profit=(50, 40, 60),
                                net_income=(10, 10, 50), total_assets=(500, 500, 500), total_liabilities=(100, 100, 100),
                                total_equity=(400, 400, 400)),
           ("3", "OFS"): _entry("3", "마바화학", "KOSDAQ", "OFS", revenue=(1, 1, 5), operating_profit=(1, 1, 4),
                                net_income=(1, 1, 1), total_liabilities=(1, 1, 1), total_equity=(1, 1, -1))}


class Repo:
    def passed_sources(self, as_of, year):
        return {key: "a" * 64 for key in ENTRIES}


@pytest.fixture(autouse=True)
def _index(monkeypatch):
    monkeypatch.setattr(screening, "load_index", lambda data_dir: ENTRIES)


def _ask(question, **options):
    screen = parse_screen(question)
    return answer_screen(Repo(), question, screen, ROSTER, **options)


def _names(result):
    return [c["corp_name"] for c in result["companies"]]


@pytest.mark.parametrize("question, conditions", [
    ("부채비율 100% 이하인 회사", [Condition("debt_ratio", "value", "le", Decimal(100))]),
    ("매출 1조 5000억 이상 회사", [Condition("revenue", "value", "ge", Decimal(15 * 10**11))]),
    ("매출 100억~500억인 회사", [Condition("revenue", "value", "ge", Decimal(100 * EOK)),
                          Condition("revenue", "value", "le", Decimal(500 * EOK))]),
    ("매출 100~500억인 회사", [Condition("revenue", "value", "ge", Decimal(100 * EOK)),
                         Condition("revenue", "value", "le", Decimal(500 * EOK))]),
    ("매출과 영업이익이 모두 늘어난 회사", [Condition("revenue", "growth"), Condition("operating_profit", "growth")]),
    ("영업이익이 10% 넘게 줄어든 회사", [Condition("operating_profit", "growth", "lt", Decimal(-10))]),
    ("매출 두 배 넘게 성장한 회사", [Condition("revenue", "growth", "gt", Decimal(100))]),
    ("매출이 3년 연속 늘어난 기업", [Condition("revenue", "streak", "gt", Decimal(3))]),
    ("작년에 적자였다가 흑자로 돌아선 회사", [Condition("net_income", "turn", "gt")]),
    ("적자가 아닌 회사", [Condition("net_income", "value", "ge")]),
    ("영업손실 난 회사", [Condition("operating_profit", "value", "lt")]),
    ("영업이익 1000억 이상이고 전년보다 늘어난 회사", [Condition("operating_profit", "value", "ge", Decimal(1000 * EOK)),
                                       Condition("operating_profit", "growth")]),
])
def test_conditions(question, conditions):
    screen = parse_screen(question)
    assert list(screen.conditions) == conditions and not screen.leftover


@pytest.mark.parametrize("question, sort, by_growth, descending, limit", [
    ("영업이익 상위 20개 회사", "operating_profit", False, True, 20),
    ("부채비율 낮은 회사", "debt_ratio", False, False, 10),
    ("매출이 가장 많이 늘어난 회사", "revenue", True, True, 10),
    ("매출 증가율 높은 순으로 5개", "revenue", True, True, 5),
    ("순이익 하위 3곳", "net_income", False, False, 3),
    ("매출 1위 회사는?", "revenue", False, True, 1),
    ("돈 제일 많이 버는 회사", "operating_profit", False, True, 10),
])
def test_order(question, sort, by_growth, descending, limit):
    screen = parse_screen(question)
    assert (screen.sort, screen.by_growth, screen.descending, screen.limit) == (sort, by_growth, descending, limit)


@pytest.mark.parametrize("question", ["삼성전자 매출은?", "영업이익은?", "오늘 날씨"])
def test_plain_questions_are_not_screens(question):
    assert parse_screen(question) is None


@pytest.mark.parametrize("question, message", [
    ("매출 10% 이상인 회사", "금액으로"), ("부채비율 100억 이하 회사", "%로"), ("매출 1000 이상 회사", "단위"),
    ("매출이 5년 연속 늘어난 회사", "3개 연도"),
])
def test_wrong_unit_or_span(question, message):
    with pytest.raises(QueryError, match=message):
        parse_screen(question)


def test_ranking_uses_only_passed_companies_and_says_so():
    result = _ask("영업이익 상위 5개 회사")
    assert _names(result) == ["다라식품", "가나전자", "마바화학"]
    assert "검증을 통과하지 못한 1곳" in result["answer"]
    assert result["facts"][0]["value"] == str(60 * EOK)


def test_conditions_are_all_applied():
    result = _ask("부채비율 200% 이하이고 매출 늘어난 회사")
    assert _names(result) == ["가나전자"] and result["matched"] == 1
    assert "+50.00%" in result["answer"]


def test_ratio_ranking_drops_tiny_revenue_unless_asked():
    assert "마바화학" not in _names(_ask("영업이익률 높은 회사"))
    assert "매출 100억 원 미만(금융회사는 자산 1,000억 원 미만) 1곳" in _ask("영업이익률 높은 회사")["answer"]
    assert _names(_ask("매출 1억 이상이고 영업이익률 높은 회사"))[0] == "마바화학"


def _with_bank(monkeypatch):
    bank = _entry("4", "사아은행", "KOSPI", operating_profit=(900, 900, 1000), net_income=(700, 700, 800),
                  total_assets=(90000, 95000, 99000), total_liabilities=(80000, 85000, 89000),
                  total_equity=(10000, 10000, 10000), operating_cash_flow=(1, 1, 90000), capex=(1, 1, 1))
    entries = {**ENTRIES, ("4", "CFS"): bank}
    monkeypatch.setattr(screening, "load_index", lambda data_dir: entries)
    monkeypatch.setattr(Repo, "passed_sources", lambda self, as_of, year: {key: "a" * 64 for key in entries})


def test_bank_is_ranked_without_revenue(monkeypatch):
    _with_bank(monkeypatch)
    result = _ask("영업이익 상위 5개 회사")
    assert _names(result)[0] == "사아은행"
    assert "매출액 자료 없음" not in result["answer"] and "자산총계 9조 9,000억 원" in result["answer"]
    assert "사아은행" in _names(_ask("ROE 높은 회사")) and "사아은행" in _names(_ask("부채비율 높은 회사"))


@pytest.mark.parametrize("question", ["매출 상위 회사", "영업이익률 높은 회사"])
def test_bank_is_left_out_of_revenue_rankings_with_reason(monkeypatch, question):
    _with_bank(monkeypatch)
    result = _ask(question)
    assert "사아은행" not in _names(result) and "1곳은 매출액 항목이 없어" in result["answer"]


def test_bank_matching_a_condition_is_not_dropped(monkeypatch):
    _with_bank(monkeypatch)
    result = _ask("순이익 흑자이고 ROE 5% 이상인 회사")
    assert _names(result)[-1] == "사아은행" and "뒤에 자산순" in result["answer"]


def test_list_of_banks_is_ordered_by_assets(monkeypatch):
    _with_bank(monkeypatch)
    result = _ask("흑자인 회사", within=("4",), theme="은행")
    assert "자산총계 큰 순" in result["answer"] and _names(result) == ["사아은행"]


def test_bank_ratio_question_explains_missing_revenue(monkeypatch):
    _with_bank(monkeypatch)
    answer = answer_company_ratios(Repo(), "사아은행 영업이익률과 ROE는?", (ROSTER[3],), ("operating_margin", "roe"))["answer"]
    assert "해당 없음(매출액 항목을 쓰지 않는 금융회사)" in answer and "8.00%" in answer


def test_negative_equity_has_no_ratio():
    assert ENTRIES["3", "OFS"].get("debt_ratio", 2025) is None
    assert ENTRIES["3", "OFS"].get("roe", 2025) is None


def test_turn_and_streak():
    assert _names(_ask("영업이익 흑자전환한 회사")) == ["가나전자"]
    assert _names(_ask("매출이 3년 연속 줄어든 회사")) == ["다라식품"]


def test_unreadable_condition_is_refused():
    with pytest.raises(QueryError, match="서울"):
        plan_screen("서울에 있는 회사 매출 순위", ROSTER)
    with pytest.raises(QueryError, match="시가총액"):
        plan_screen("시가총액 상위 10개 회사", ROSTER)


@pytest.mark.parametrize("question", [
    "매출 1조 이상이 아닌 회사", "매출 100억 이상 또는 순이익 10억 이상 회사", "매출 상위 10개 중 영업이익 낮은 순",
    "매출 1조 이상 회사 말고 5천억 이상 회사", "매출 상위 10% 회사",
])
def test_misreadable_conditions_are_refused(question):
    with pytest.raises(QueryError):
        plan_screen(question, ROSTER)


@pytest.mark.parametrize("question, sort, by_growth, descending", [
    ("적자 많은 회사 10개", "net_income", False, False),
    ("영업손실 상위 10개 회사", "operating_profit", False, False),
    ("적자가 가장 큰 회사", "net_income", False, False),
    ("흑자 상위 20개 기업", "net_income", False, True),
    ("매출 늘어난 순으로 10개 회사", "revenue", True, True),
    ("매출 감소 상위 10개 회사", "revenue", True, False),
    ("매출 1조 이상 하위 10개 회사", "revenue", False, False),
    ("부채비율 좋은 회사", "debt_ratio", False, False),
    ("부채비율 나쁜 회사", "debt_ratio", False, True),
])
def test_order_from_condition(question, sort, by_growth, descending):
    screen = parse_screen(question)
    assert (screen.sort, screen.by_growth, screen.descending) == (sort, by_growth, descending) and not screen.leftover


@pytest.mark.parametrize("question, conditions", [
    ("부채비율 개선된 회사", [("debt_ratio", "growth", "lt", 0)]),
    ("부채비율 나빠진 회사", [("debt_ratio", "growth", "gt", 0)]),
    ("매출 감소율 10~20% 회사", [("revenue", "growth", "ge", -20), ("revenue", "growth", "le", -10)]),
    ("매출 감소율 10% 이하 회사", [("revenue", "growth", "ge", -10), ("revenue", "growth", "lt", 0)]),
    ("부채비율 100% 이상 3종목", [("debt_ratio", "value", "ge", 100)]),
    ("부채비율 200%를 넘지 않는 회사", [("debt_ratio", "value", "le", 200)]),
    ("작년보다 매출이 늘어난 회사", [("revenue", "growth", "gt", 0)]),
    ("매출과 영업이익 둘 다 늘어난 회사", [("revenue", "growth", "gt", 0), ("operating_profit", "growth", "gt", 0)]),
])
def test_easily_reversed_conditions(question, conditions):
    screen = parse_screen(question)
    assert [(c.metric, c.kind, c.op, int(c.number)) for c in screen.conditions] == conditions and not screen.leftover


@pytest.mark.parametrize("question", [
    "매출 1조 5000 이상 회사", "매출 500~1조 회사", "부채비율 0.5 이하 회사", "매출 상위 20프로 회사",
    "부채비율 100% 이하로 떨어진 회사", "매출 2배 이상 줄어든 회사", "매출 상위 10개 회사 중 적자인 곳",
    "매출과 영업이익 상위 10개 회사", "매출이 2023년보다 늘어난 회사", "최근 상장한 회사 매출 순위", "인도 매출 높은 회사",
    "적자 면한 회사", "흑자전환 예상 회사", "매출 100억 이상 안 되는 회사", "영업이익 흑자인 우선주 종목",
    "부채비율 100% 회사", "자본잠식 회사",
])
def test_unsupported_wording_is_refused(question):
    with pytest.raises(QueryError):
        plan_screen(question, ROSTER)


def test_long_number_does_not_hang():
    started = time.perf_counter()
    try:
        parse_screen("매출 " + "1" * 250 + " 회사 상위")
    except QueryError:
        pass
    assert time.perf_counter() - started < 1


def test_short_fiscal_year_has_no_growth(monkeypatch, tmp_path):
    path = tmp_path / "periods.json"
    path.write_text(json.dumps({"short_years": {"1": {"years": {"2024": "7~12월"}}},
                                "year_end": {"2": {"year_end": "2025-03"}}}), encoding="utf-8")
    monkeypatch.setattr(screening, "PERIOD_PATH", path)
    assert _names(_ask("매출 증가율 높은 회사")) == ["다라식품"]
    assert "3월 결산" in _ask("매출 증가율 높은 회사")["answer"]


def test_failed_consolidated_is_not_replaced_by_separate():
    entry = _entry("9", "자차", "KOSPI", "OFS", revenue=(1, 1, 1))
    entry.failed_cfs = True
    index, passed = {("9", "OFS"): entry}, {("9", "OFS"): "a" * 64}
    assert select_entries(index, passed) == [] and select_entries(index, passed, "OFS") == [entry]


def test_turn_to_loss_counts_as_large_decrease():
    entry = _entry("9", "자차", "KOSPI", operating_profit=(10, 10, -5))
    assert screening._passes(entry, Condition("operating_profit", "growth", "le", Decimal(-50)), 2025)


def test_limit_is_capped_with_notice():
    assert "최대 50곳" in _ask("매출 상위 100개 회사")["answer"]


def test_past_growth_without_data_is_refused():
    with pytest.raises(QueryError, match="이전 자료가 없어"):
        _ask("2023년 매출 증가율 상위 3개 회사")


def test_company_question_is_left_to_other_routes():
    assert plan_screen("가나전자 매출 상위인가?", ROSTER) is None


def test_theme_with_condition():
    plan = plan_screen("반도체 회사 중 부채비율 낮은 곳", ROSTER)
    assert plan.theme == "반도체" and plan.screen.sort == "debt_ratio"
    assert plan_screen("매출 늘어난 방산 회사", ROSTER) is None or plan_screen("매출 늘어난 방산 회사", ROSTER).theme == "방산"
    evidence = {"1": Found("1", "가나전자", "000001", "core", "반도체를 만듭니다.", "u")}
    result = _ask("부채비율 낮은 회사", within=("1",), theme="반도체", evidence=evidence)
    assert _names(result) == ["가나전자"] and "근거: 반도체를 만듭니다." in result["answer"]


def _remembered(question, **options):
    memory = Conversation()
    result = _ask(question, **options)
    remember(memory, question, "screen", result, ROSTER)
    return memory


def test_followup_stays_in_previous_list():
    memory = _remembered("영업이익 상위 2개 회사")
    assert plan_screen("그중 부채비율 낮은 순", ROSTER, memory).within == ("2", "1")
    assert plan_screen("부채비율 낮은 순으로", ROSTER, memory).within == ("2", "1")
    # 새로 찾는 질문은 전체에서 검색
    assert plan_screen("매출 증가율 높은 회사", ROSTER, memory).within is None


def test_followup_after_condition_covers_every_match():
    memory = _remembered("매출 1억 이상 회사 1개")
    assert set(memory.pool) == {"1", "2", "3"}


def test_followup_without_metric_keeps_the_order():
    memory = _remembered("영업이익 상위 2개 회사")
    lower = plan_screen("낮은 순으로 다시", ROSTER, memory)
    assert (lower.screen.sort, lower.screen.descending, lower.within) == ("operating_profit", False, None)
    assert plan_screen("상위 1개만", ROSTER, memory).screen.limit == 1
    assert plan_screen("2024년은?", ROSTER, memory).screen.year == 2024
    with pytest.raises(QueryError):
        plan_screen("그 회사들 말고 영업이익 높은 회사", ROSTER, memory)


def test_pool_survives_sorting_and_a_single_company():
    memory = _remembered("매출 1억 이상 회사 1개")
    question = "그중 영업이익 높은 순"
    result = _ask(question, within=plan_screen(question, ROSTER, memory).within)
    remember(memory, question, "screen", result, ROSTER)
    assert set(memory.pool) == {"1", "2", "3"}
    # 목록에 지표를 이어 물은 답변은 화면의 회사만 담음
    remember(memory, "영업이익률은?", "discovery", {**result, "found": result["found"][:1], "pool": None}, ROSTER)
    assert set(memory.pool) == {"1", "2", "3"} and memory.screened
    remember(memory, "가나전자 매출은?", "financial", {"facts": []}, ROSTER)
    assert set(plan_screen("이 중 부채비율 낮은 곳은?", ROSTER, memory).within) == {"1", "2", "3"}


def test_ranking_after_one_company_searches_the_market():
    memory = Conversation(turns=[Turn("가나전자 매출은?", "financial", (ROSTER[0],), ("revenue",))])
    assert plan_screen("영업이익 상위 20개", ROSTER, memory).within is None


def test_comparison_of_named_companies_is_not_a_market_search():
    memory = Conversation(turns=[Turn("가나전자와 다라식품 매출 비교", "financial", tuple(ROSTER[:2]), ("revenue",))])
    assert plan_screen("영업이익 높은 순으로", ROSTER, memory) is None
    assert plan_screen("둘 중 매출 높은 곳은?", ROSTER, memory) is None


def test_company_ratios():
    assert company_ratios("가나전자 부채비율은?") == ("debt_ratio",)
    assert company_ratios("가나전자 매출은?") == ()
    assert company_ratios("가나전자 부채비율이 왜 높아?") == ()
    result = answer_company_ratios(Repo(), "가나전자와 다라식품 중 부채비율 낮은 곳은?", tuple(ROSTER[:2]), ("debt_ratio",))
    assert "2025년 200.00%" in result["answer"]
    assert "낮은 순: 다라식품 25.00%, 가나전자 200.00%" in result["answer"]
    missing = answer_company_ratios(Repo(), "사아은행 ROE는?", (ROSTER[3],), ("roe",))
    assert "검증을 통과한 자료 없음" in missing["answer"]


def test_amount_and_ratio_asked_together():
    question = "가나전자 2025년 영업이익하고 부채비율"
    result = answer_company_ratios(Repo(), question, (ROSTER[0],), company_ratios(question))
    assert "영업이익: 2025년" in result["answer"] and "부채비율: 2025년 200.00%" in result["answer"]


def _rows():
    def row(statement, account_id, now, before, name="항목"):
        return {"sj_div": statement, "account_id": account_id, "account_nm": name, "account_detail": "-",
                "currency": "KRW", "thstrm_amount": now, "frmtrm_amount": before, "bfefrmtrm_amount": ""}
    return [row("IS", "ifrs-full_Revenue", "300", "200"), row("BS", "ifrs-full_CurrentAssets", "50", "40"),
            row("IS", "ifrs-full_BasicEarningsLossPerShare", "7", "6"),
            row("CIS", "ifrs-full_BasicEarningsLossPerShare", "8", "6")]


def test_read_company_checks_amount_and_ambiguity():
    rows = _rows()
    fact = {"metric_code": "revenue", "amount": 300, "row_sha256": _row_hash(rows[0])}
    values = read_company(rows, [fact], 2025)
    assert values["revenue"] == {2025: "300", 2024: "200"}
    # 당기 EPS가 둘로 갈리면 그 연도만 제외
    assert values["eps"] == {2024: "6"}
    assert "revenue" not in read_company(rows, [{**fact, "amount": 301}], 2025)


def test_index_round_trip_and_stale_source(tmp_path, monkeypatch):
    rows = _rows()
    monkeypatch.setattr(screening_index, "_source_rows", lambda *args: rows)
    fact = {"corp_code": "1", "corp_name": "가나전자", "stock_code": "000001", "fs_div": "CFS",
            "metric_code": "revenue", "amount": 300, "rcept_no": "20260310000001",
            "row_sha256": _row_hash(rows[0]), "source_sha256": "b" * 64}
    assert build_index(tmp_path, [fact], {"1": "KOSPI"}, year=2025, as_of="20261221")[0] == 1
    index = load_index(tmp_path)
    assert index["1", "CFS"].market == "KOSPI" and index["1", "CFS"].get("revenue", 2024) == 200
    assert len(select_entries(index, {("1", "CFS"): "b" * 64})) == 1
    # DB의 원본이 바뀌면 색인 값을 쓰지 않음
    assert select_entries(index, {("1", "CFS"): "c" * 64}) == []


def test_missing_index_is_explained(tmp_path):
    with pytest.raises(QueryError, match="build_screening_index"):
        load_index(tmp_path)


def test_benchmark_questions_are_readable():
    cases = json.loads(open("benchmarks/screening_cases.json", encoding="utf-8").read())
    for case in (c for group in cases.values() for c in group if not c.get("refuse")):
        screen = parse_screen(case["question"])
        assert screen and not screen.leftover, case["question"]
        assert len(screen.conditions) == len(case["conditions"]), case["question"]


@pytest.mark.parametrize("question, codes, market", [
    ("그중 코스닥만", {"1", "2", "3"}, "KOSDAQ"), ("그중 은행만 보여줘", {"4"}, ""), ("금융사만", {"4"}, ""),
])
def test_previous_list_is_narrowed(monkeypatch, question, codes, market):
    _with_bank(monkeypatch)
    memory = _remembered("매출 1억 이상 회사" if market else "영업이익 상위 5개 회사")
    plan = plan_screen(question, ROSTER, memory)
    assert set(plan.within) == codes and plan.screen.market == market


def test_unknown_narrowing_is_refused():
    memory = _remembered("영업이익 상위 5개 회사")
    with pytest.raises(QueryError, match="거르지 못합니다"):
        plan_screen("그중 반도체만 보여줘", ROSTER, memory)
    assert plan_screen("상위 1개만", ROSTER, memory).screen.limit == 1


def test_theme_list_returns_after_one_company():
    memory = _remembered("부채비율 낮은 회사", within=("1", "2"), theme="반도체")
    memory.screened = False
    remember(memory, "가나전자 매출은?", "financial", {"facts": []}, ROSTER)
    assert set(plan_screen("이 중에 매출 제일 큰 곳은?", ROSTER, memory).within) == {"1", "2"}


def test_revenue_condition_explains_missing_banks(monkeypatch):
    _with_bank(monkeypatch)
    assert "1곳은 매출액 항목이 없어 조건을 확인할 수 없습니다" in _ask("매출 100억 이상이고 순이익 1억 이상인 회사")["answer"]


@pytest.mark.parametrize("question, theme", [
    ("금융지주 순이익 순위", "금융지주"), ("은행 ROE 순위", "은행"), ("손해보험사 순이익 순위", "손해보험"),
    ("생보사 중 부채비율 낮은 곳", "생보"), ("저축은행 중 ROE 높은 곳", "저축은행"), ("은행 중 순이익 1조 넘는 곳", "은행"),
    ("금융사 중 순이익 상위 5개", "금융"), ("은행주 중 ROE 높은 곳", "은행"), ("게임사 영업이익 순위", "게임"),
])
def test_sector_wording(question, theme):
    assert plan_screen(question, ROSTER).theme == theme


def _pick(related):
    """정한 회사만 관련 있다고 보고 확인한 순서를 남김."""
    seen = []

    def pick(code):
        seen.append(code)
        company = next(c for c in ROSTER if c.corp_code == code)
        return Found(code, company.corp_name, company.stock_code, related[code], "근거 문장", "") if code in related else None
    return seen, pick


def test_theme_ranking_checks_companies_in_order_until_full():
    seen, pick = _pick({"1": "supplier", "2": "core"})
    result = _ask("영업이익 큰 순으로 1개", within=("1", "2", "3"), theme="반도체", pick=pick)
    assert _names(result) == ["다라식품"] and seen == ["2"] and result["within"] is None
    seen, pick = _pick({"1": "supplier"})
    result = _ask("영업이익 큰 순으로 2개", within=("1", "2", "3"), theme="반도체", pick=pick)
    assert _names(result) == ["가나전자"] and seen == ["2", "1", "3"]
    assert "장비·소재 등 관련" in result["answer"] and "3곳 확인해 관련 있는 1곳" in result["answer"]


def test_theme_ranking_without_related_company_is_refused():
    with pytest.raises(QueryError, match="찾지 못했습니다"):
        _ask("영업이익 큰 순으로 1개", within=("1", "2"), theme="반도체", pick=lambda code: None)


def _after(question, *, theme=""):
    """순위 답변 하나를 마친 대화."""
    memory = Conversation()
    result = _ask(question, **({"within": ("1", "2"), "theme": theme, "pick": _pick({"1": "core", "2": "core"})[1]} if theme else {}))
    remember(memory, question, "screen", {**result, **({"searched_theme": True} if theme else {})}, ROSTER)
    return memory


@pytest.mark.parametrize("question", ["코스피 기준으로 해줘", "코스피로 다시", "코스피에서는?", "코스피 회사로만 부탁해", "코스피만"])
def test_market_can_be_switched(question):
    plan = plan_screen(question, ROSTER, _after("영업이익 큰 순으로 2개", theme="반도체"))
    assert (plan.theme, plan.within, plan.screen.market, plan.screen.sort) == ("반도체", None, "KOSPI", "operating_profit")
    plan = plan_screen(question, ROSTER, _after("영업이익 상위 2개 회사"))
    assert (plan.theme, plan.screen.market, plan.screen.sort) == ("", "KOSPI", "operating_profit")


def test_sorting_again_searches_the_theme():
    memory = _after("영업이익 큰 순으로 2개", theme="반도체")
    plan = plan_screen("매출 큰 순으로", ROSTER, memory)
    assert (plan.theme, plan.within, plan.screen.sort) == ("반도체", None, "revenue")
    assert plan_screen("그중 매출 큰 순", ROSTER, memory) is None


@pytest.mark.parametrize("question, metrics", [
    ("가나전자 영업이익, 매출, 잉여현금흐름", ("operating_profit", "revenue", "free_cash_flow")),
    ("가나전자 잉여현금흐름이랑 부채비율", ("free_cash_flow", "debt_ratio")),
    ("가나전자 잉여현금흐름은?", ()), ("가나전자 매출은?", ()), ("가나전자 3분기 매출이랑 잉여현금흐름", ()),
])
def test_free_cash_flow_with_other_items(question, metrics):
    assert screening.mixed_metrics(question) == metrics


def test_every_asked_item_is_compared():
    answer = answer_company_ratios(Repo(), "가나전자, 다라식품 매출이랑 영업이익 비교", tuple(ROSTER[:2]),
                                   ("revenue", "operating_profit"))["answer"]
    assert "2025년 매출액 큰 순: 다라식품 380억 원, 가나전자 300억 원" in answer
    assert "2025년 영업이익 큰 순: 다라식품 60억 원, 가나전자 30억 원" in answer
