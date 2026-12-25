"""주제로 기업 찾기: 주제 추출, 판정 결과 구성, 색인 검색."""
import sqlite3
from array import array
from decimal import Decimal

import pytest

from dart_agent.agent.company_discovery import (
    answer_company_discovery, answer_list_followup, expand_keywords, format_won, is_list_followup,
    judge_relation, parse_count, parse_theme,
)
from dart_agent.agent.financial_query import Company, QueryError
from dart_agent.disclosures import company_index
from dart_agent.disclosures.company_index import Candidate, CompanyIndex, Profile

ROSTER = [Company("1", "가나메모리", "000001"), Company("2", "다라장비", "000002"),
          Company("3", "나노", "000003")]
CANDIDATES = [Candidate(Profile(c.corp_code, c.corp_name, c.stock_code, "사업의 개요",
                                "본문", "https://dart/" + c.corp_code),
                        (f"{c.corp_name}는 메모리를 생산하고 있습니다.", "시장은 성장하고 있습니다."), (True, False), 1)
            for c in ROSTER]


class FakeIndex:
    def search(self, theme, *, keywords, limit, names=None):
        return CANDIDATES


class FakeRepo:
    def list_companies(self, as_of):
        return ROSTER

    def quality_statuses(self, request):
        return {}

    def financials(self, request):
        # 1번은 연결, 2번은 별도만 있고 3번은 자료 없음
        code = {"CFS": "1", "OFS": "2"}[request.financial_basis]
        if code not in {c.corp_code for c in request.companies}:
            return []
        return [{"corp_code": code, "metric_code": m, "amount": Decimal(v), "currency": "KRW",
                 "fs_div": request.financial_basis, "quality_status": "pass",
                 "rcept_no": "20260310000001", "row_sha256": "a" * 64, "source_sha256": "b" * 64}
                for m, v in (("revenue", 1_234_500_000_000), ("operating_profit", 123_450_000_000))]


@pytest.mark.parametrize("question, theme", [
    ("메모리 관련 회사들 매출이 괜찮나?", "메모리"),
    ("메모리 관련 회사는 어떤게 있어?", "메모리"),
    ("국내 이차전지 장비 만드는 업체 알려줘", "이차전지 장비 만드는"),
    ("2025년 화장품 기업 매출 비교", "화장품"),
    ("나노 소재 회사 알려줘", "나노 소재"),
    ("방산관련 실적이 어떤지", "방산"),
    ("방산관련 회사들 대표 3개 매출액", "방산"),
    ("조선업계 매출 top5", "조선"),
    ("방산주", "방산"),
    ("방산주는?", "방산"),
    ("방산주 리스트업", "방산"),
    ("2차전지 관련주 알려줘", "2차전지"),
    ("걔네 말고 타이어 회사는?", "타이어"),
    ("1위 회사는 뭐 만드는 곳이야?", None),
    ("두 번째 회사 매출은?", None),
    ("우선주는?", None),
    ("기아 최대주주 지분율은?", None),
    ("이번 주 날씨", None),
    ("맥주 매출은?", None),
    ("이익률이 높은 회사는?", None),
    ("가나메모리 회사 매출은?", None),
    ("나노 2025년 말 회사 전체 재산 규모는?", None),
    ("어떤 회사가 좋아?", None),
    ("이 회사 매출은?", None),
    ("삼성전자 2025년 매출액", None),
    ("기업은행 매출액", None),
])
def test_parse_theme(question, theme):
    assert parse_theme(question, ROSTER) == theme


def _answer(question="메모리 관련 회사 매출 괜찮나?", judge=None):
    relations = {"1": "supplier", "2": "core", "3": "none"}
    return answer_company_discovery(
        FakeRepo(), question, "메모리", ROSTER, index=FakeIndex(), expand=lambda theme: (),
        judge=judge or (lambda theme, c: (relations[c.profile.corp_code], c.sentences[0])))


def test_groups_by_relation_and_attaches_financials():
    result = _answer()
    assert [(c["corp_code"], c["relation"]) for c in result["companies"]] == [("2", "core"), ("1", "supplier")]
    assert "매출액 1조 2,345억 원 · 영업이익률 10.00% (별도)" in result["answer"]
    assert "https://dart/1" in result["answer"]
    assert "판단하지 않고" in result["answer"]


def test_large_company_added_by_size_needs_evidence(monkeypatch):
    monkeypatch.setattr("dart_agent.agent.company_discovery.BY_RELEVANCE", 1)
    result = _answer(judge=lambda theme, c: ("supplier", c.sentences[0]))
    assert [c["corp_code"] for c in result["companies"]] == ["1"]


def test_requested_count_and_list_followup():
    first = _answer("메모리 관련 회사 대표 1개 매출액")
    assert len(first["companies"]) == 1
    assert len(first["found"]) == 2
    follow = answer_list_followup(FakeRepo(), "영업이익률 순서로 보여줘 top10", "메모리", first["found"], ROSTER)
    assert len(follow["companies"]) == 2
    assert "영업이익률 높은 순 2곳" in follow["answer"]


@pytest.mark.parametrize("question, count", [("대표 3개", 3), ("top10", 10), ("상위 5곳", 5), ("매출은?", None)])
def test_parse_count(question, count):
    assert parse_count(question) == count


def test_list_followup_detection():
    assert is_list_followup("매출액 순서로 보여줘 top10")
    assert is_list_followup("이 중 이익률 높은 곳은?")
    assert not is_list_followup("오늘 날씨 어때?")


def test_keywords_drop_theme_and_add_common_word(monkeypatch):
    monkeypatch.setattr("dart_agent.agent.company_discovery._request_json", lambda *a, **k: {
        "full_name": "이차전지 제조", "other_names": ["리튬이온 배터리"], "products": ["뷰티 제품"]})
    words = expand_keywords("이차전지")
    assert words[:2] == ("2차전지", "배터리")
    assert "이차전지 제조" not in words and "제품" not in words


def test_no_evidence_means_not_related():
    blank = Candidate(CANDIDATES[0].profile, ("당사는 조선업을 합니다.",), (False,), 0)
    assert judge_relation("메모리", blank) == ("none", "")


def test_rejects_advice_other_year_and_no_match():
    for question in ("메모리 관련 종목 추천해줘", "메모리 관련 회사 2022년 매출"):
        with pytest.raises(QueryError):
            _answer(question)
    with pytest.raises(QueryError):
        _answer(judge=lambda theme, p: ("none", ""))


def test_evidence_is_copied_from_filing(monkeypatch):
    monkeypatch.setattr("dart_agent.agent.company_discovery._request_json",
                        lambda *a, **k: {"relation": "core", "evidence": 99})
    relation, evidence = judge_relation("메모리", CANDIDATES[0])
    assert relation == "core"
    assert evidence in CANDIDATES[0].sentences


def test_equipment_maker_is_not_core(monkeypatch):
    monkeypatch.setattr("dart_agent.agent.company_discovery._request_json",
                        lambda *a, **k: {"relation": "core", "evidence": 1})
    maker = Candidate(CANDIDATES[0].profile, ("당사는 메모리 검사 장비를 제조합니다.",), (True,), 1)
    assert judge_relation("메모리", maker)[0] == "supplier"
    assert judge_relation("메모리 검사 장비", maker)[0] == "core"


def test_format_won():
    assert format_won(Decimal(333_605_938_000_000)) == "333조 6,059억 원"
    assert format_won(Decimal(-5_000_000)) == "-500만 원"


def test_index_combines_meaning_and_words(tmp_path, monkeypatch):
    folder = tmp_path / "curated" / "embeddings"
    folder.mkdir(parents=True)
    db = sqlite3.connect(folder / company_index.INDEX_NAME)
    db.execute(company_index._SCHEMA)
    rows = [("a", "1", "메모리 반도체 생산", [1.0, 0.0]), ("b", "2", "화장품 판매", [0.0, 1.0])]
    db.executemany("INSERT INTO profiles VALUES (?,?,?,?,2025,?,?,?,?)",
                   [(k, c, c, c, "사업의 개요", t, "u", array("f", v).tobytes()) for k, c, t, v in rows])
    db.commit()
    db.close()

    class FakeEmbedder:
        def __init__(self, *args): pass
        def query(self, text): return array("f", [1.0, 0.0])
        def close(self): pass

    monkeypatch.setattr(company_index, "Embedder", FakeEmbedder)
    assert [c.profile.corp_code for c in CompanyIndex(tmp_path).search("메모리 관련")] == ["1", "2"]


def test_changed_companies_are_filtered(monkeypatch):
    """늘어난 회사를 물으면 줄어든 회사는 제외."""
    past = {"1": Decimal(1), "2": Decimal(9_999_999_999_999)}
    monkeypatch.setattr("dart_agent.agent.company_discovery.history_of",
                        lambda fact, basis, year, data_dir: {2025: Decimal(fact["value"]),
                                                             2024: past[fact["corp_code"]]})
    grew = _answer("메모리 관련 회사 중 작년보다 매출 늘어난 곳")
    assert [c["corp_code"] for c in grew["companies"]] == ["1"]
    assert "2곳 중 1곳" in grew["answer"]
    fell = _answer("메모리 회사 중 매출 줄어든 곳")
    assert [c["corp_code"] for c in fell["companies"]] == ["2"]


def test_condition_is_not_a_theme():
    assert parse_theme("배당 많이 주는 회사 찾아줘", ROSTER) is None
    assert parse_theme("직원 많은 회사 알려줘", ROSTER) is None


def test_broad_keywords_are_dropped(monkeypatch, tmp_path):
    monkeypatch.setattr("dart_agent.agent.company_discovery.SYNONYM_PATH", tmp_path / "none.json")
    monkeypatch.setattr("dart_agent.agent.company_discovery._request_json", lambda *a, **k: {
        "full_name": "반도체 생산", "other_names": ["공정"], "products": ["메모리", "파운드리"]})
    assert expand_keywords("반도체") == ("메모리", "파운드리")


@pytest.mark.parametrize("theme, text, expected", [
    ("방산", "전방산업인 해운산업의 영향을 받습니다", False), ("방산", "지상방산과 항공우주 사업을 합니다", True),
    ("메모리", "비메모리 반도체를 검사합니다", False), ("메모리", "비메모리 및 메모리 반도체를 공급합니다", True),
    ("마트", "스마트폰 부품을 만듭니다", False),
])
def test_theme_inside_another_word_is_not_a_mention(theme, text, expected):
    index = CompanyIndex.__new__(CompanyIndex)
    index.profiles = []
    assert index._matcher(theme, ())(text) is expected


def test_results_question_names_a_theme():
    assert parse_theme("메모리 실적은?", []) == "메모리"
    assert parse_theme("작년 실적은?", []) is None


def test_heading_of_own_facilities_is_not_a_supplier(monkeypatch):
    from dart_agent.agent import company_discovery as module
    monkeypatch.setattr(module, "_request_json", lambda *a, **k: {"relation": "core", "evidence": 1})
    own = Candidate(CANDIDATES[0].profile, ("(생산설비) 당사는 전력 공급능력을 확보하고 있습니다.",), (True,), 9)
    assert module.judge_relation("전력", own)[0] == "core"


@pytest.mark.parametrize("mentions, evidence, relation", [
    (9, "당사는 전력을 구입해 판매합니다.", "core"), (2, "당사는 전력을 구입해 판매합니다.", "supplier"),
    (9, "당사는 전력 검사 장비와 소켓을 제조합니다.", "supplier")])
def test_company_mostly_about_the_theme_is_core(mentions, evidence, relation):
    from dart_agent.agent.company_discovery import _settled
    assert _settled("supplier", evidence, Candidate(CANDIDATES[0].profile, (evidence,), (True,), mentions)) == relation


def test_ranking_leaves_out_companies_that_barely_mention_the_theme(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from dart_agent.agent import company_discovery as module
    def make(number, mentions):
        profile = CANDIDATES[0].profile.__class__(str(number), f"회사{number}", "", "사업의 개요", "", "")
        return Candidate(profile, ("당사는 반도체를 만듭니다.",), (True,), mentions, True)
    found = [make(n, 1) for n in range(module.BY_RELEVANCE)] + [make(100, 2), make(101, 2)]
    index = SimpleNamespace(search=lambda *a, **k: found, share=lambda code, mentions: 0.05 if code == "101" else 0.3)
    monkeypatch.setattr(module, "_load_index", lambda *a: index)
    monkeypatch.setattr(module, "expand_keywords", lambda theme: ())
    chosen = module.theme_candidates.__wrapped__("반도체", 2025, tmp_path)
    assert "100" in chosen and "101" not in chosen and "0" in chosen
