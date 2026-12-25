"""OpenDART API 호출·오류 처리"""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass
from typing import Any

import requests
from defusedxml import ElementTree
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


BASE_URL = "https://opendart.fss.or.kr/api"


class DartAPIError(RuntimeError):
    """API 요청·응답 오류"""


class DartLimitError(DartAPIError):
    """API 호출 제한 오류"""


@dataclass(frozen=True)
class DartResponse:
    """재무정보 응답 원본·파싱 결과"""

    payload: dict[str, Any]
    raw_bytes: bytes


class DartClient:
    """OpenDART API 클라이언트"""

    def __init__(self, api_key: str) -> None:
        if not api_key or len(api_key.strip()) != 40:
            raise ValueError("OpenDART API 키는 40자리 문자열이어야 합니다.")
        self._api_key = api_key.strip()
        self._session = requests.Session()
        retry_policy = Retry(
            total=2,
            backoff_factor=0.6,
            status_forcelist=(500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
        )
        self._session.mount("https://", HTTPAdapter(max_retries=retry_policy))

    def close(self) -> None:
        """HTTP 세션 종료"""

        self._session.close()

    def __enter__(self) -> DartClient:
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self.close()

    def _get(self, endpoint: str, params: dict[str, str]) -> bytes:
        """인증키 노출 방지 API 요청"""

        try:
            response = self._session.get(
                f"{BASE_URL}/{endpoint}",
                params={"crtfc_key": self._api_key, **params},
                timeout=(10, 30),
            )
        except requests.RequestException as exc:
            raise DartAPIError(f"OpenDART 네트워크 요청에 실패했습니다. 엔드포인트: {endpoint}") from None
        if response.status_code == 429:
            raise DartLimitError("OpenDART HTTP 요청 제한(429)에 도달했습니다.")
        if not 200 <= response.status_code < 300:
            raise DartAPIError(
                f"OpenDART 서버가 HTTP {response.status_code}를 반환했습니다. 엔드포인트: {endpoint}"
            )
        return response.content

    def get_company_archive(self) -> bytes:
        """기업 고유번호 ZIP 조회"""

        content = self._get("corpCode.xml", {})
        if zipfile.is_zipfile(io.BytesIO(content)):
            return content
        try:
            root = ElementTree.fromstring(content)
            status = root.findtext("status") or "알 수 없음"
            message = root.findtext("message") or "설명 없음"
            self._raise_status(status, message)
        except ElementTree.ParseError:
            pass
        raise DartAPIError("기업 고유번호 응답이 정상적인 ZIP 파일이 아닙니다.")

    def get_annual_financials(self, corp_code: str, year: int) -> DartResponse:
        """사업보고서 주요계정 조회"""

        if len(corp_code) != 8 or not corp_code.isascii() or not corp_code.isdigit():
            raise ValueError("기업 고유번호는 숫자 8자리여야 합니다.")
        if not 2015 <= year <= 2100:
            raise ValueError("사업연도는 2015년부터 2100년 사이여야 합니다.")
        content = self._get(
            "fnlttSinglAcnt.json",
            {"corp_code": corp_code, "bsns_year": str(year), "reprt_code": "11011"},
        )
        try:
            payload = json.loads(content)
        except (ValueError, UnicodeDecodeError):
            raise DartAPIError("재무정보 응답 JSON을 파싱할 수 없습니다.") from None
        if not isinstance(payload, dict):
            raise DartAPIError("재무정보 응답이 JSON 객체가 아닙니다.")
        status = str(payload.get("status", "알 수 없음"))
        message = str(payload.get("message", "설명 없음"))
        if status not in ("000", "013"):
            self._raise_status(status, message)
        if status == "000" and not isinstance(payload.get("list"), list):
            raise DartAPIError("정상 응답에 재무정보 목록이 없습니다.")
        return DartResponse(payload=payload, raw_bytes=content)

    @staticmethod
    def _raise_status(status: str, message: str) -> None:
        """응답 상태코드별 오류 처리"""

        if status == "020":
            raise DartLimitError("OpenDART API 호출 한도를 초과했습니다(020). 수집을 중단합니다.")
        if status != "000":
            raise DartAPIError(f"OpenDART 응답 오류({status}): {message}")

    def get_full_financials(
        self, corp_code: str, year: int, report_code: str, financial_basis: str
    ) -> DartResponse:
        """전체 재무제표 조회"""

        if len(corp_code) != 8 or not corp_code.isascii() or not corp_code.isdigit():
            raise ValueError("기업 고유번호는 숫자 8자리여야 합니다.")
        if not 2015 <= year <= 2100:
            raise ValueError("사업연도는 2015년부터 2100년 사이여야 합니다.")
        if report_code not in ("11011", "11012", "11013", "11014"):
            raise ValueError("지원하지 않는 보고서 코드입니다.")
        if financial_basis not in ("CFS", "OFS"):
            raise ValueError("재무기준은 CFS 또는 OFS여야 합니다.")

        content = self._get(
            "fnlttSinglAcntAll.json",
            {
                "corp_code": corp_code,
                "bsns_year": str(year),
                "reprt_code": report_code,
                "fs_div": financial_basis,
            },
        )
        try:
            payload = json.loads(content)
        except (ValueError, UnicodeDecodeError):
            raise DartAPIError("전체 재무제표 응답 JSON을 파싱할 수 없습니다.") from None
        if not isinstance(payload, dict):
            raise DartAPIError("전체 재무제표 응답이 JSON 객체가 아닙니다.")
        status = str(payload.get("status", "알 수 없음"))
        message = str(payload.get("message", "설명 없음"))
        if status not in ("000", "013"):
            self._raise_status(status, message)
        if status == "000" and not isinstance(payload.get("list"), list):
            raise DartAPIError("정상 응답에 전체 재무제표 목록이 없습니다.")
        return DartResponse(payload=payload, raw_bytes=content)

    def _get_list(self, endpoint: str, params: dict[str, str]) -> dict[str, Any]:
        """목록형 응답 조회. 자료 없음(013)은 빈 목록"""

        try:
            payload = json.loads(self._get(endpoint, params))
        except (ValueError, UnicodeDecodeError):
            raise DartAPIError(f"OpenDART 응답 JSON을 파싱할 수 없습니다. 엔드포인트: {endpoint}") from None
        if not isinstance(payload, dict):
            raise DartAPIError("OpenDART 응답이 JSON 객체가 아닙니다.")
        status = str(payload.get("status", "알 수 없음"))
        if status == "013":
            return {"list": []}
        self._raise_status(status, str(payload.get("message", "설명 없음")))
        if not isinstance(payload.get("list"), list):
            raise DartAPIError("정상 응답에 목록이 없습니다.")
        return payload

    def get_filing_list(self, start: str, end: str, filing_type: str, market: str, page: int) -> dict[str, Any]:
        """기간·공시유형·시장별 공시 목록 한 쪽"""

        return self._get_list("list.json", {"bgn_de": start, "end_de": end, "pblntf_ty": filing_type,
                                            "corp_cls": market, "page_no": str(page), "page_count": "100"})

    def get_document(self, receipt_no: str) -> bytes:
        """공시 원문 ZIP"""

        content = self._get("document.xml", {"rcept_no": receipt_no})
        if not zipfile.is_zipfile(io.BytesIO(content)):
            raise DartAPIError(f"공시 원문을 받지 못했습니다. 접수번호: {receipt_no}")
        return content

    def get_event_details(self, endpoint: str, corp_code: str, start: str, end: str) -> dict[str, Any]:
        """주요사항보고서 한 종류의 상세. 기간은 최초접수일 기준"""

        return self._get_list(f"{endpoint}.json", {"corp_code": corp_code, "bgn_de": start, "end_de": end})
