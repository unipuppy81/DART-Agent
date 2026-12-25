"""공시 표 추출 테스트"""
import io
import zipfile

import pytest

from dart_agent.agent.question_router import route_by_rule
from dart_agent.disclosures.table_search import (
    describe_row, focus_columns, rank_tables, select_rows, table_topic,
)
from dart_agent.disclosures.tables import Table, expand, extract_tables, in_scope, parse_document


DOCUMENT = """<DOCUMENT><SECTION-1><TITLE>II. 사업의 내용</TITLE>
<SECTION-2><TITLE>2. 주요 제품 및 서비스</TITLE>
<P><SPAN USERMARK="F-14 B">가. 주요 제품 매출</SPAN><SPAN>당사는 여러 제품을 만듭니다.</SPAN></P>
<TABLE BORDER="0"><TBODY><TR><TD>(단위 : 억원, %)</TD></TR></TBODY></TABLE>
<TABLE BORDER="1"><THEAD>
<TR><TH ROWSPAN="2">부문</TH><TH COLSPAN="2">제57기</TH></TR>
<TR><TH>매출액</TH><TH>비중</TH></TR></THEAD><TBODY>
<TR><TD ROWSPAN="2">DX</TD><TD>1,000</TD><TD>60.0%</TD></TR>
<TR><TD>500</TD><TD>30.0%</TD></TR>
<TR><TD>SDC</TD><TD>100</TD><TD>10.0%</TD></TR>
</TBODY></TABLE>
<TABLE BORDER="0"><TBODY><TR><TD>※ 각주입니다.</TD></TR></TBODY></TABLE>
</SECTION-2></SECTION-1>
<SECTION-1><TITLE>III. 재무에 관한 사항</TITLE>
<SECTION-2><TITLE>3. 연결재무제표 주석</TITLE>
<TABLE BORDER="1"><TBODY><TR><TD>구분</TD><TD>금액</TD></TR><TR><TD>자산</TD><TD>1</TD></TR></TBODY></TABLE>
</SECTION-2></SECTION-1></DOCUMENT>"""


def _zip(text):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("report.xml", text.encode("utf-8"))
    return buffer.getvalue()


def test_expand_fills_merged_cells():
    rows = [[("a", 2, 1), ("b", 1, 2)], [("c", 1, 1), ("d", 1, 1)]]
    assert expand(rows) == [["a", "b", "b"], ["a", "c", "d"]]


def test_table_keeps_title_unit_and_merged_header():
    table = parse_document(DOCUMENT)[0]
    assert table.title == "가. 주요 제품 매출"
    assert table.unit == "(단위 : 억원, %)"
    assert table.header == ("부문", "제57기 매출액", "제57기 비중")
    assert table.rows == (("DX", "1,000", "60.0%"), ("DX", "500", "30.0%"), ("SDC", "100", "10.0%"))
    assert table.section_path == "II. 사업의 내용 / 2. 주요 제품 및 서비스"


def test_inner_title_keeps_section_name():
    document = ("<DOCUMENT><SECTION-1><TITLE>VII. 주주에 관한 사항</TITLE>"
                "<TITLE>소액주주현황</TITLE><TABLE><TBODY><TR><TD>구분</TD><TD>비율</TD></TR>"
                "<TR><TD>소액주주</TD><TD>30</TD></TR></TBODY></TABLE></SECTION-1></DOCUMENT>")
    table = parse_document(document)[0]
    assert table.section_path == "VII. 주주에 관한 사항"
    assert table.title == "소액주주현황"


def test_financial_statement_notes_are_excluded():
    tables = extract_tables(_zip(DOCUMENT))
    assert [t.table_no for t in tables] == [1]
    assert not in_scope("(첨부)연 결 재 무 제 표 / 주석")
    assert in_scope("III. 재무에 관한 사항 / 6. 배당에 관한 사항")


# 공시 표 검색 테스트

def _table(number, title, header, rows, section="II. 사업의 내용"):
    return Table("report.xml", number, section, title, "", header, rows)


TABLES = [
    _table(1, "가. 매출유형별 실적", ("구분", "비율"), (("합 계", "100%"),)),
    _table(2, "나. 주요 제품 매출", ("부문", "비율"), (("가구", "50.8%"), ("건자재", "49.2%"))),
    _table(3, "라. 주요배당지표", ("구분", "종류", "당기"),
           (("주당 현금배당금(원)", "보통주", "100"), ("(연결)현금배당성향(%)", "(연결)현금배당성향(%)", "16.2")),
           "III. 재무에 관한 사항 / 6. 배당에 관한 사항"),
]


@pytest.mark.parametrize("question,topic", [
    ("삼성전자 직원 수는?", "직원"),
    ("삼성전자 평균 연봉이 어떻게 돼?", "직원"),
    ("삼성전자 소액주주 비율", "소액주주"),
    ("삼성전자 대주주 지분이 얼마야?", "최대주주"),
    ("삼성전자 지역별 매출", "매출구성"),
    ("삼성전자 매출은?", None),
    ("삼성전자 영업이익률", None),
    ("삼성전자 매출 대비 영업 이익 비율은?", None),
    ("삼성전자 대표이사 연봉", None),
    ("삼성전자 자회사 지분율", None),
])
def test_table_topic(question, topic):
    found = table_topic(question)
    assert (found.name if found else None) == topic


def test_table_with_named_row_ranks_first():
    found = rank_tables(TABLES, "한샘 가구 매출 비율은?", "한샘")
    assert found[0].table_no == 2
    assert select_rows(found[0], "한샘 가구 매출 비율은?", "한샘") == [("가구", "50.8%")]


def test_dividend_rows_follow_question():
    assert select_rows(TABLES[2], "회사 배당금은 얼마야?")[0][2] == "100"
    assert select_rows(TABLES[2], "회사 배당성향은?")[0][2] == "16.2"
    assert describe_row(TABLES[2], TABLES[2].rows[0]) == "구분: 주당 현금배당금(원) | 종류: 보통주 | 당기: 100"


def test_long_header_and_blank_cells_are_shortened():
    table = _table(4, "직원", ("직원 성별", "직원 직 원 수", "직원 근속", "비고"), (("남", "10", "3.5", "-"),))
    assert describe_row(table, table.rows[0]) == "성별: 남 | 직 원 수: 10 | 근속: 3.5"


def test_employee_table_shows_asked_columns():
    table = _table(5, "직원 현황", ("사업부문", "성별", "직원 직 원 수 합 계", "직원 평 균근속연수", "직원 1인평균급여액"),
                   (("합 계", "합 계", "100", "3.5", "50"),))
    assert focus_columns(table, "회사 직원 수는?") == [0, 1, 2]
    assert focus_columns(table, "회사 직원 근속연수는?") == [0, 1, 3]
    assert focus_columns(table, "회사 직원 평균 연봉은?") == [0, 1, 4]
    assert focus_columns(table, "회사 배당금은?") is None


def test_route_to_table_but_reasons_to_filing():
    assert route_by_rule("삼성전자 배당금은?") == "table"
    assert route_by_rule("삼성전자 배당이 왜 줄었어?") == "filing"
    assert route_by_rule("삼성전자 매출은?") == "financial"


@pytest.mark.parametrize("question,topic", [
    ("삼성전자는 사람이 몇 명이나 일해?", "직원"),
    ("삼성전자 월급은 얼마나 줘?", "직원"),
    ("삼성전자 주주가 몇 명이야?", "소액주주"),
    ("삼성전자 외국인 지분율은?", None),
])
def test_spoken_table_questions(question, topic):
    found = table_topic(question)
    assert (found.name if found else None) == topic


def test_shareholder_count_is_not_stock_price():
    from dart_agent.agent.llm_financial import UNSUPPORTED

    assert not UNSUPPORTED.search("삼성전자 주주가 몇 명이야?")
    assert UNSUPPORTED.search("삼성전자 주가 알려줘")
    assert route_by_rule("삼성전자 주주가 몇 명이야?") == "table"


@pytest.mark.parametrize("question, item, answered, shown", [
    ("가나전자 매출은 유럽에서 얼마나 나와?", "지역별 매출 비중", False, ""),
    ("가나전자 매출은 어느 나라에서 나와?", "지역별 매출 비중", True, "수 출"),
    ("가나전자 매출에서 냉장고가 얼마나 돼?", "제품별 매출 비중", True, "냉장고"),
    ("가나전자 매출에서 원전이 얼마나 돼?", "제품별 매출 비중", True, "세탁기"),
])
def test_sales_breakdown_uses_a_table_that_has_the_answer(monkeypatch, tmp_path, question, item, answered, shown):
    from dart_agent.disclosures import table_search as module
    tables = [_table(1, "매출실적", ("구분", "매출액"), (("내 수", "10"), ("수 출", "20")), "II. 사업의 내용 / 4. 매출 및 수주상황"),
              _table(2, "주요 제품 매출", ("매출유형", "품목", "매출액", "비율"),
                     (("제품", "냉장고", "20", "67%"), ("상품", "세탁기", "10", "33%")), "II. 사업의 내용 / 2. 주요 제품 및 서비스")]
    monkeypatch.setattr(module, "load_manifests", lambda path: [])
    monkeypatch.setattr(module, "_company", lambda *a: {"corp_name": "가나전자", "rcept_no": "20260301000001"})
    monkeypatch.setattr(module, "load_tables", lambda *a: tables)
    result = module.answer_from_tables(tmp_path, question, item=item)
    assert result["answered"] is answered and shown in result["answer"]
