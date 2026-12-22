"""정합성 검증 실행·파일 보존 테스트"""

import json

from dart_agent.core.hashing import sha256
from dart_agent.financial.standardization import STANDARD_COLUMNS, standardize_annual_financials
from dart_agent.financial.validation_job import run
from dart_agent.processing.full_financials import FULL_FINANCIAL_COLUMNS
from dart_agent.storage.files import write_csv


COMPANY = {"corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930"}


def test_validation_cli_preserves_input_and_writes_report(tmp_path):
    """원본·정제본 유지 및 연결·별도 보고서 생성"""

    data = tmp_path / "data"
    master = data / "curated" / "companies.csv"
    write_csv(master, tuple(COMPANY), [COMPANY])

    payload = b'{"status":"000","list":[]}'
    digest = sha256(payload)
    files = []
    for basis in ("CFS", "OFS"):
        records = []
        for index, (account_id, account_nm, amount) in enumerate((
            ("ifrs-full_Assets", "자산총계", "1000"),
            ("ifrs-full_Liabilities", "부채총계", "400"),
            ("ifrs-full_Equity", "자본총계", "600"),
        )):
            records.append({
                **COMPANY, "bsns_year": "2025", "reprt_code": "11011",
                "rcept_no": "20260310002820", "fs_div": basis, "sj_div": "BS",
                "account_id": account_id, "account_nm": account_nm,
                "account_detail": "-", "thstrm_nm": "제 57 기",
                "thstrm_amount": amount, "currency": "KRW",
                "source_sha256": digest, "row_sha256": f"{basis}-{index}", "quality_flags": "",
            })
        standard, _ = standardize_annual_financials(
            records, company=COMPANY, year=2025, report_code="11011", financial_basis=basis
        )
        relative = f"2025/11011/{COMPANY['corp_code']}/{basis}.csv"
        full_path = data / "curated" / "full_financials" / relative
        standard_path = data / "curated" / "standardized_financials" / relative
        write_csv(full_path, FULL_FINANCIAL_COLUMNS, records)
        write_csv(standard_path, STANDARD_COLUMNS, standard)
        raw = (data / "raw" / "full_financials" / "2025" / "11011"
               / COMPANY["corp_code"] / basis / f"{digest}.json")
        raw.parent.mkdir(parents=True)
        raw.write_bytes(payload)
        files.extend((full_path, standard_path, raw))

    before = {path: path.read_bytes() for path in files}
    result = run(["--year", "2025", "--stock-codes", "005930", "--data-dir", str(data)])
    assert result == 0
    assert all(path.read_bytes() == initial for path, initial in before.items())

    for basis in ("CFS", "OFS"):
        report_file = (data / "manifests" / "financial_validation" / "2025"
                       / "11011" / COMPANY["corp_code"] / f"{basis}.json")
        report = json.loads(report_file.read_text(encoding="utf-8"))
        assert report["status"] == "warning"
        assert report["balance_sheet"]["status"] == "matched"
        assert report["error_count"] == 0
        assert "revenue" in report["missing_metrics"]
