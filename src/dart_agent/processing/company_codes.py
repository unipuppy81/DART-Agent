"""기업 고유번호 목록 파싱"""

from __future__ import annotations

import io
import re
import zipfile

from defusedxml import ElementTree


COMPANY_COLUMNS = (
    "corp_code", "corp_name", "corp_eng_name", "stock_code", "modify_date",
)


def parse_companies(archive: bytes) -> list[dict[str, str]]:
    """기업 목록 파싱·고유번호 검증"""

    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        xml_members = [info for info in zipped.infolist() if info.filename.lower().endswith(".xml")]
        if len(xml_members) != 1:
            raise ValueError("기업 목록 ZIP에는 XML 파일이 정확히 한 개 있어야 합니다.")
        if xml_members[0].file_size > 100_000_000:
            raise ValueError("기업 목록 XML의 크기가 허용 범위를 초과했습니다.")
        with zipped.open(xml_members[0]) as source:
            xml_content = source.read(100_000_001)
        if len(xml_content) > 100_000_000:
            raise ValueError("기업 목록 XML이 허용 크기를 초과했습니다.")
    root = ElementTree.fromstring(xml_content)
    companies: dict[str, dict[str, str]] = {}
    for element in root.findall(".//list"):
        corp_code = (element.findtext("corp_code") or "").strip()
        stock_code = (element.findtext("stock_code") or "").strip()
        if not re.fullmatch(r"[0-9]{8}", corp_code):
            raise ValueError(f"잘못된 기업 고유번호가 발견되었습니다: {corp_code!r}")
        if stock_code and not re.fullmatch(r"[0-9A-Z]{6}", stock_code):
            raise ValueError(f"기업 {corp_code}의 종목코드 형식이 올바르지 않습니다.")
        record = {
            "corp_code": corp_code,
            "corp_name": (element.findtext("corp_name") or "").strip(),
            "corp_eng_name": (element.findtext("corp_eng_name") or "").strip(),
            "stock_code": stock_code,
            "modify_date": (element.findtext("modify_date") or "").strip(),
        }
        if corp_code in companies and record != companies[corp_code]:
            raise ValueError(f"중복 기업 고유번호에 서로 다른 정보가 존재합니다: {corp_code}")
        companies[corp_code] = record
    if not companies:
        raise ValueError("기업 고유번호 목록이 비어 있습니다.")
    return [companies[key] for key in sorted(companies)]


