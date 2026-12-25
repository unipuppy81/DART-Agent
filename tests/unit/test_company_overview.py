"""종목 한눈에 보기: 질문 구분, 항목별 표시, 자료가 없는 회사."""
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api"))

import financial_app as web
from dart_agent.agent import company_overview as overview, question_router as router
from dart_agent.agent.company_overview import (
    answer_overview, dividend_lines, employee_line, holder_line, intro_sentences, plan_overview,
)
from dart_agent.agent.conversation_memory import Conversation, Turn, resolve
from dart_agent.agent.financial_query import NO_REVENUE, Company, QueryError
from dart_agent.agent.screening_index import Entry
from dart_agent.disclosures.filing_rag import FilingRagError
from dart_agent.disclosures.tables import Table
from dart_agent.events.records import Event
from dart_agent.storage.postgres_events import Coverage

ROSTER = [Company("00000001", "가나전자", "000001"), Company("00000002", "다라은행", "000002"),
          Company("00000003", "마바화학", "000003"), Company("00000004", "사아건설", "000004")]
EOK = 10**8


def _entry(code, name, basis="CFS", **values):
    return Entry(f"0000000{code}", name, f"00000{code}", "KOSPI", basis, "20260310000001", "a" * 64, {
        metric: {2023 + i: Decimal(v) * (1 if metric == "eps" else EOK) for i, v in enumerate(series)}
        for metric, series in values.items()})


COMMON = {"operating_profit": (-5, -1, 30), "net_income": (10, 20, 10), "total_assets": (100, 100, 300),
          "total_liabilities": (50, 50, 200), "total_equity": (50, 50, 100)}
ENTRIES = {
    ("00000001", "CFS"): _entry(1, "가나전자", revenue=(100, 200, 300), operating_cash_flow=(10, 10, 10),
                                capex=(1, 2, 30), eps=(1, 2, 3000), **COMMON),
    ("00000002", "CFS"): _entry(2, "다라은행", operating_cash_flow=(10, 10, 10), capex=(1, 2, 3), **COMMON),
    ("00000003", "OFS"): _entry(3, "마바화학", "OFS", revenue=(1, 1, 5), **{**COMMON, "total_equity": (50, 50, -1)}),
    ("00000004", "OFS"): _entry(4, "사아건설", "OFS", revenue=(777, 777, 777), **COMMON),
}
ENTRIES["00000004", "OFS"].failed_cfs = True
STATUS = {"00000001": "pass", "00000002": "pass", "00000003": "no_data", "00000004": "fail"}
EVENT = Event("20261201000001", "buyback", "00000001", "가나전자", date(2026, 12, 1), decided_on=date(2026, 12, 1),
              amount=Decimal(30 * EOK), shares=Decimal(1000))


class Repo:
    coverage = Coverage(date(2025, 1, 1), date(2026, 12, 25))
    records = [EVENT]

    def list_companies(self, as_of):
        return ROSTER

    def passed_sources(self, as_of, year):
        return {key: "a" * 64 for key in ENTRIES}

    def quality_statuses(self, request):
        return {c.corp_code: STATUS[c.corp_code] if request.financial_basis == "CFS" else "pass"
                for c in request.companies}

    def event_coverage(self):
        return self.coverage

    def events(self, kinds, start, end, corp_codes=None):
        return [e for e in self.records if e.corp_code in corp_codes]


@pytest.fixture(autouse=True)
def _sources(monkeypatch):
    monkeypatch.setattr(overview, "load_index", lambda data_dir: ENTRIES)
    monkeypatch.setattr(overview, "load_manifests", lambda data_dir: [])
    asked = []

    def quarter(repository, question, *args, **options):
        asked.append(question)
        code = f"00{question[:6]}"
        base = {"corp_code": code, "available": True, "sources": ["https://dart.fss.or.kr/q"]}
        basis = "OFS" if code == "00000003" else "CFS"
        first = ({"metric_code": "revenue", "available": False, "reason": NO_REVENUE} if code == "00000002" else
                 {**base, "metric_code": "revenue", "values": {"2026": str(50 * EOK), "2025": str(40 * EOK)}})
        return {"financial_basis": basis, "facts": [first, {**base, "metric_code": "operating_profit",
                                                              "values": {"2026": str(-EOK)}}]}

    monkeypatch.setattr(overview, "answer_quarter", quarter)
    return asked


def _ask(question, repository=None):
    return answer_overview(repository or Repo(), question, plan_overview(question, ROSTER))


def _section(result, title):
    return next(part for part in result["answer"].split("\n[") if part.startswith(title))


@pytest.mark.parametrize("question, basis", [
    ("가나전자 한눈에 보여줘", ""), ("가나전자한눈에보여줘", ""), ("가나전자 어떤 회사인지 한눈에 볼래", ""),
    ("가나전자 요약 좀 해줘", ""), ("가나전자", ""), ("000001?", ""), ("가나전자 별도로 한눈에", "OFS"),
    ("가나전자 실적 한눈에", ""), ("가나전자 2024년 한눈에", ""),
    ("가나전자 딱 보게 정리해줘", ""), ("가나전자 소개 좀 해줘", ""), ("가나전자 어떤 회사야? 한눈에 보여줘", ""),
])
def test_whole_company_questions(question, basis):
    plan = plan_overview(question, ROSTER)
    assert plan.company == ROSTER[0] and plan.basis == basis


@pytest.mark.parametrize("question", [
    "가나전자 영업이익은?", "가나전자 배당 한눈에", "가나전자 사업 위험 요약해줘", "가나전자 종합 분석해줘",
    "한눈에 보여줘", "가나전자, 다라은행", "가나전자는 무엇을 만들어?",
    "가나전자 원재료 정리해줘", "가나전자 영업이익이 왜 변했는지 요약해줘", "가나전자는 뭐 하는 회사야?", "가나전자 매출 보여줘",
])
def test_other_questions_are_left(question):
    assert plan_overview(question, ROSTER) is None


@pytest.mark.parametrize("question", ["가나전자랑 다라은행 한눈에 보여줘", "가나전자랑 다라은행 둘 다 한눈에 보여줘", "가나전자 연결 별도 한눈에"])
def test_ambiguous_questions_are_refused(question):
    with pytest.raises(QueryError):
        plan_overview(question, ROSTER)


def test_company_answer():
    result = _ask("가나전자 한눈에 보여줘")
    results = _section(result, "최근 3년 실적")
    assert "매출액: 2023년 100억 원 → 2024년 200억 원 → 2025년 300억 원" in results
    assert "2024년 +100.00%, 2025년 +50.00%" in results
    assert "2024년 적자 축소, 2025년 흑자전환" in results
    assert "부채비율: 2023년 100.00% → 2024년 100.00% → 2025년 200.00%" in result["answer"]
    assert "2025년 -20억 원" in _section(result, "잉여현금흐름")
    assert "매출액: 50억 원 (전년 같은 분기 40억 원, +25.00%)" in _section(result, "2026년 3분기")
    assert "영업이익: -1억 원 (전년 값 없음)" in _section(result, "2026년 3분기")
    events = _section(result, "증자·사채·자사주 공시")
    assert "공시 1건: 자사주 취득 1건" in events and "20261201000001" in events and "실제로 끝났는지는" in events


def test_every_section_with_numbers_has_a_link():
    for part in _ask("가나전자 한눈에 보여줘")["answer"].split("\n[")[2:]:
        assert "https://dart.fss.or.kr/" in part or "원문이 없습니다" in part


def test_financial_company_has_no_revenue_or_free_cash_flow():
    answer = _ask("다라은행 한눈에 보여줘")["answer"]
    assert "매출액: 해당 없음" in answer and "자산총계: 2023년 100억 원" in answer
    assert "[잉여현금흐름" not in answer and "유동비율:" not in answer


def test_separate_statement_and_impaired_equity(_sources):
    answer = _ask("마바화학 한눈에 보여줘")["answer"]
    assert "연결 재무제표가 없어 별도" in answer and "최근 3년 실적 (별도)" in answer
    assert "2025년 계산 불가(자본총계가 0 이하)" in answer
    assert "별도" not in _sources[0]


def test_failed_consolidated_is_not_replaced(_sources):
    answer = _ask("사아건설 한눈에 보여줘")["answer"]
    assert "777억" not in answer and "별도로 바꿔 보여드리지 않습니다" in answer
    assert "연결" in _sources[0]
    assert "777억" in _ask("사아건설 별도로 한눈에")["answer"]


def test_short_year_has_no_growth(monkeypatch):
    monkeypatch.setattr(overview, "_short_years", lambda code: {"2024": "7~12월"})
    results = _section(_ask("가나전자 한눈에 보여줘"), "최근 3년 실적")
    assert "2024년 계산 안 함, 2025년 계산 안 함" in results and "%" not in results


def test_events_without_data_or_withdrawn():
    class Empty(Repo):
        records = []

    class Withdrawn(Repo):
        records = [Event("20261201000002", "buyback", "00000001", "가나전자", date(2026, 12, 1), issues=("withdrawn",))]

    class Missing(Repo):
        coverage = None

    assert "처음 공시한 결정이 없습니다" in _ask("가나전자", Empty())["answer"]
    withdrawn = _ask("가나전자", Withdrawn())["answer"]
    assert "처음 공시한 결정이 없습니다" in withdrawn and "1건은 뺐습니다" in withdrawn
    assert "수집한 공시 자료가 없습니다" in _ask("가나전자", Missing())["answer"]


def test_unreadable_filing_keeps_other_sections(monkeypatch):
    monkeypatch.setattr(overview, "load_manifests", lambda data_dir: [
        {"corp_code": "00000001", "year": 2025, "rcept_no": "20260310000001"}])

    def broken(*args):
        raise FilingRagError("원문을 읽지 못함")

    monkeypatch.setattr(overview, "_load_chunks", broken)
    monkeypatch.setattr(overview, "load_tables", broken)
    answer = _ask("가나전자 한눈에 보여줘")["answer"]
    assert answer.count("확인하지 못함: 원문을 읽지 못함") == 2 and "2025년 300억 원" in answer


def _chunk(text, section="II. 사업의 내용 / 1. 사업의 개요"):
    return {"section_path": section, "text": text}


def test_intro_sentence_is_quoted():
    chunks = [_chunk("시장은 빠르게 성장하고 있습니다. 매출현황은 아래와 같습니다. "
                     "당사는 반도체 장비의 제조 및 판매를 주요 사업으로 영위하고 있습니다.")]
    assert [s for s, _ in intro_sentences(chunks, "가나전자")] == [
        "당사는 반도체 장비의 제조 및 판매를 주요 사업으로 영위하고 있습니다."]
    assert intro_sentences([_chunk("당사의 사업부문별 주요 제품의 현황은 아래와 같습니다.")], "가나전자") == []


def test_heading_is_cut_from_quote():
    text = "마. 주요 사업의 내용 당사는 면직물의 제조와 판매를 주된 사업으로 하는 회사입니다."
    assert intro_sentences([_chunk(text, "I. 회사의 개요 / 1. 회사의 개요")], "가나전자")[0][0].startswith("당사는 면직물")


def _table(section, header, *rows):
    return Table("a.xml", 1, section, "", "", tuple(header), tuple(rows))


def test_filing_tables():
    dividend = _table("III. / 6. 배당에 관한 사항", ("구 분", "주식의 종류", "당기 제3기", "전기 제2기", "전전기 제1기"),
                      ("주당 현금배당금(원)", "보통주", "1,668", "-", "1,444"), ("주당 현금배당금(원)", "우선주", "-", "-", "-"))
    assert dividend_lines([dividend], 2025) == [
        "- 주당 현금배당금(보통주): 2023년 1,444원 → 2024년 표시 없음 → 2025년 1,668원"]
    staff = _table("VIII. 임원 및 직원", ("직원 사업부문", "직원 성별", "직원 직 원 수 합 계", "직원 평 균근속연수", "직원 1인평균급여액"),
                   ("성별합계", "남", "163", "3", "1"), ("합 계", "합 계", "243", "3", "1"))
    assert employee_line([staff]) == "- 직원 수: 243명"
    holders = _table("VII. 주주에 관한 사항",
                     ("성 명", "관 계", "주식의종류", "소유주식수 및 지분율 기 초 지분율", "소유주식수 및 지분율 기 말 지분율"),
                     ("홍길동", "본인", "보통주", "10.0", "11.0"), ("계", "계", "우선주", "1.0", "2.0"),
                     ("계", "계", "보통주", "20.0", "21.5"))
    assert holder_line([holders]) == "- 최대주주 지분율(기말): 홍길동 11.0%, 특수관계인 포함 21.5%(보통주)"
    assert "찾지 못함" in employee_line([]) and "찾지 못함" in holder_line([])


def test_followups_after_overview():
    memory = Conversation(turns=[Turn("가나전자 한눈에 보여줘", "overview", (ROSTER[0],))])
    assert resolve("다라은행은?", memory, ROSTER).question == "다라은행 한눈에 보여줘"
    assert resolve("영업이익은?", memory, ROSTER).question == "가나전자 영업이익은?"
    assert resolve("3분기는?", memory, ROSTER).question == "가나전자 매출액, 영업이익, 당기순이익 3분기는?"


def test_chat_route():
    class Chat(Repo):
        pass

    first = web._answer_auto(Chat(), web.ChatBody(question="가나전자 한눈에 보여줘", mode="auto"), None)
    assert first["route"] == "overview" and first["route_name"] == "종목 한눈에 보기"
    second = web._answer_auto(Chat(), web.ChatBody(question="마바화학은?", mode="auto"), first["session_id"])
    assert second["route"] == "overview" and second["resolved_question"] == "마바화학 한눈에 보여줘"


def test_model_can_choose_overview(monkeypatch):
    monkeypatch.setattr(router, "_request_json", lambda *args, **options: {"kind": "overview"})
    result = web._answer_auto(Repo(), web.ChatBody(question="가나전자 별도 자료가 궁금한데", mode="auto"), None)
    assert result["route"] == "overview"
    assert router.route_question("가나전자랑 다라은행이 궁금해", ROSTER) == "analysis"


def test_see_also_clause_is_cut_from_quote():
    text = ("당사와 연결종속회사는 자동차의 제조 및 판매 사업을 운영하는 차량부문으로 구성되어 있으며, "
            "자세한 내용은 「Ⅱ. 사업의 내용」을 참조하시기 바랍니다.")
    assert intro_sentences([_chunk(text, "I. 회사의 개요 / 1. 회사의 개요")], "가나전자")[0][0].endswith("구성되어 있으며…")


def test_eps_without_total_shows_continuing_value(monkeypatch):
    entry = _entry(1, "가나전자", revenue=(100, 200, 300), **COMMON)
    entry.values["eps"] = {2025: Decimal(3000)}
    entry.values["eps_continuing"] = {2023: Decimal(100), 2024: Decimal(200)}
    monkeypatch.setattr(overview, "load_index", lambda data_dir: {("00000001", "CFS"): entry})
    assert "2023년 합계 없음(계속영업 100원) → 2024년 합계 없음(계속영업 200원) → 2025년 3,000원" in _ask("가나전자")["answer"]


def test_company_is_remembered_after_refusal():
    with pytest.raises(QueryError) as refused:
        web._answer_auto(Repo(), web.ChatBody(question="가나전자 지금 사도 돼?", mode="auto"), None)
    result = web._answer_auto(Repo(), web.ChatBody(question="한눈에 보여줘", mode="auto"), refused.value.session_id)
    assert result["resolved_question"] == "가나전자 한눈에 보여줘"


def test_misspelled_company_is_not_replaced_by_previous_one():
    first = web._answer_auto(Repo(), web.ChatBody(question="마바화학 한눈에", mode="auto"), None)
    roster = [*ROSTER, Company("00000005", "삼성전자", "000005")]
    repository = Repo()
    repository.list_companies = lambda as_of: roster
    with pytest.raises(QueryError, match="비슷한 이름: 삼성전자"):
        web._answer_auto(repository, web.ChatBody(question="삼성전사 매출액", mode="auto"), first["session_id"])
