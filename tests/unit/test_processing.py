"""실제 API 키 없이 기업 목록과 재무 정제 규칙을 검사합니다."""

import io
import json
import zipfile

import pytest

from dart_agent.core.hashing import sha256
from dart_agent.processing.amounts import normalize_amount
from dart_agent.processing.company_codes import parse_companies
from dart_agent.processing.major_accounts import normalize_financials
from dart_agent.storage.files import save_original, write_csv


def _make_archive() -> bytes:
    """테스트용 기업 고유번호 ZIP 파일을 생성합니다."""

    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<result><list><corp_code>00126380</corp_code><corp_name>삼성전자</corp_name>'
        '<corp_eng_name>Samsung Electronics</corp_eng_name><stock_code>005930</stock_code>'
        '<modify_date>20250301</modify_date></list>'
        '<list><corp_code>12345678</corp_code><corp_name>비상장 테스트</corp_name>'
        '<stock_code></stock_code><modify_date>20250301</modify_date></list></result>'
    ).encode("utf-8")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("CORPCODE.xml", xml)
    return buffer.getvalue()


def test_parse_companies_preserves_leading_zeroes() -> None:
    """고유번호와 종목코드의 앞자리 0을 보존해야 합니다."""

    companies = parse_companies(_make_archive())
    assert companies[0]["corp_code"] == "00126380"
    assert companies[0]["stock_code"] == "005930"
    assert companies[1]["stock_code"] == ""


@pytest.mark.parametrize(
    ("raw", "expected", "valid"),
    [
        ("1,000", "1000", True),
        ("(1,230)", "-1230", True),
        ("0", "0", True),
        ("", "", True),
        ("-", "", True),
        ("잘못된 금액", "", False),
    ],
)
def test_amount_normalization(raw: str, expected: str, valid: bool) -> None:
    """결측과 숫자 0, 오류값을 구분해야 합니다."""

    assert normalize_amount(raw) == (expected, valid)


def test_financial_flags_and_duplicate_rows() -> None:
    """중복 및 잘못된 금액은 검증된 결과에서 제외해야 합니다."""

    company = {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}
    good = {
        "bsns_year": "2025", "reprt_code": "11011", "rcept_no": "20260312000001",
        "fs_div": "CFS", "sj_div": "IS", "account_nm": "매출액",
        "thstrm_amount": "1,000", "currency": "KRW", "ord": "1",
    }
    invalid = {**good, "ord": "2", "thstrm_amount": "오류"}
    staging, curated = normalize_financials([good, good, invalid], company, 2025, "abc")
    assert len(staging) == 3
    assert len(curated) == 1
    assert staging[0]["thstrm_amount"] == "1000"
    assert "thstrm_add_amount" in staging[0]["missing_amount_fields"]
    assert "duplicate_row" in staging[1]["quality_flags"]
    assert "invalid_thstrm_amount" in staging[2]["quality_flags"]


def test_original_save_is_idempotent(tmp_path) -> None:
    """원본이 같으면 재실행해도 새 파일을 만들지 않아야 합니다."""

    original = json.dumps({"status": "000"}).encode("utf-8")
    first, digest1 = save_original(tmp_path, "financials/2025/11011/00126380", original, "json")
    second, digest2 = save_original(tmp_path, "financials/2025/11011/00126380", original, "json")
    assert first == second
    assert digest1 == digest2 == sha256(original)
    assert len(list(first.parent.glob("*.json"))) == 1


def test_duplicate_except_ord_preserves_staging() -> None:
    """ord만 다른 동일 계정은 정제 데이터에서만 통합"""

    company = {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}
    common = {
        "rcept_no": "20260310002820", "reprt_code": "11011", "bsns_year": "2025",
        "corp_code": "00126380", "stock_code": "005930", "fs_div": "CFS",
        "fs_nm": "연결재무제표", "sj_div": "IS", "sj_nm": "손익계산서",
        "account_nm": "당기순이익(손실)", "thstrm_nm": "제 57 기",
        "thstrm_dt": "2025.01.01 ~ 2025.12.31",
        "thstrm_amount": "45,206,805,000,000",
        "frmtrm_nm": "제 56 기", "frmtrm_dt": "2024.01.01 ~ 2024.12.31",
        "frmtrm_amount": "34,451,351,000,000",
        "bfefrmtrm_nm": "제 55 기", "bfefrmtrm_dt": "2023.01.01 ~ 2023.12.31",
        "bfefrmtrm_amount": "15,487,100,000,000", "currency": "KRW",
    }
    cfs_first = {**common, "ord": "29"}
    cfs_second = {**common, "ord": "61"}
    ofs_common = {
        **common, "fs_div": "OFS", "fs_nm": "재무제표",
        "thstrm_amount": "33,686,601,000,000",
        "frmtrm_amount": "23,582,565,000,000",
        "bfefrmtrm_amount": "25,397,099,000,000",
    }
    ofs_first = {**ofs_common, "ord": "30"}
    ofs_second = {**ofs_common, "ord": "62"}

    staging, curated = normalize_financials(
        [cfs_first, cfs_second, ofs_first, ofs_second], company, 2025, "source_hash"
    )
    assert len(staging) == 4
    assert len(curated) == 2
    assert [row["fs_div"] for row in curated] == ["CFS", "OFS"]
    assert staging[0]["quality_flags"] == ""
    assert staging[1]["quality_flags"] == "duplicate_except_ord"
    assert staging[3]["quality_flags"] == "duplicate_except_ord"
    assert staging[0]["row_sha256"] != staging[1]["row_sha256"]


def test_differences_other_than_ord_are_preserved() -> None:
    """금액·기간·재무기준·계정 상세 차이는 중복 제거 제외"""

    company = {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}
    common = {
        "rcept_no": "20260310002820", "reprt_code": "11011", "bsns_year": "2025",
        "fs_div": "CFS", "sj_div": "IS", "account_nm": "당기순이익(손실)",
        "thstrm_amount": "100", "currency": "KRW", "ord": "29",
    }
    raw_rows = [
        common,
        {**common, "ord": "61", "thstrm_amount": "101"},
        {**common, "ord": "62", "thstrm_dt": "2025.04.01 ~ 2025.12.31"},
        {**common, "ord": "63", "account_detail": "지배기업 소유주"},
        {**common, "ord": "64", "fs_div": "OFS"},
        {**common, "ord": "65", "rcept_no": "20260310002821"},
    ]
    staging, curated = normalize_financials(raw_rows, company, 2025, "source_hash")
    assert len(staging) == len(curated) == len(raw_rows)
    assert all(row["quality_flags"] == "" for row in staging)


def test_exact_duplicate_is_excluded() -> None:
    """동일한 원본 행은 정제 데이터에서 한 번만 사용"""

    company = {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}
    row = {
        "rcept_no": "20260310002820", "reprt_code": "11011", "bsns_year": "2025",
        "fs_div": "CFS", "sj_div": "IS", "account_nm": "매출액",
        "thstrm_amount": "100", "currency": "KRW", "ord": "1",
    }
    staging, curated = normalize_financials([row, row], company, 2025, "source_hash")
    assert len(staging) == 2
    assert len(curated) == 1
    assert staging[1]["quality_flags"] == "duplicate_row"


def test_alphanumeric_stock_code() -> None:
    """영문 포함 종목코드와 8자리 기업 고유번호 검증"""

    xml = (
        '<result><list><corp_code>01933981</corp_code>'
        '<corp_name>비엔케이제3호스팩</corp_name><stock_code>0068Y0</stock_code>'
        '<modify_date>20251121</modify_date></list></result>'
    ).encode("utf-8")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("CORPCODE.xml", xml)
    companies = parse_companies(buffer.getvalue())
    assert companies[0]["corp_code"] == "01933981"
    assert companies[0]["stock_code"] == "0068Y0"
