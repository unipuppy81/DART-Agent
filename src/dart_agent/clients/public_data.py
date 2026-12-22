"""공공데이터포털 상장종목 API"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry



LISTINGS_URL = "https://apis.data.go.kr/1160100/GetKrxListedInfoService_V3/getItemInfo_V3"


class PublicDataAPIError(RuntimeError):
    """공공데이터포털 요청·응답 오류"""


def validate_base_date(base_date: str) -> str:
    """기준일 형식 확인"""

    if len(base_date) != 8 or not base_date.isascii() or not base_date.isdigit():
        raise ValueError("기준일은 YYYYMMDD 형식이어야 합니다.")
    try:
        datetime.strptime(base_date, "%Y%m%d")
    except ValueError:
        raise ValueError("유효하지 않은 기준일입니다.") from None
    return base_date


@dataclass(frozen=True)
class PublicListingPage:
    """상장종목 목록 페이지"""

    page_number: int
    total_count: int
    rows: list[dict[str, Any]]
    raw_bytes: bytes


def parse_public_listing_page(raw: bytes, expected_page: int) -> PublicListingPage:
    """JSON 응답·페이지 정보 검증"""

    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        raise PublicDataAPIError("공공데이터포털 JSON 응답 파싱 실패") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("response"), dict):
        raise PublicDataAPIError("공공데이터포털 응답 구조 오류")
    response = payload["response"]
    header = response.get("header")
    if not isinstance(header, dict):
        raise PublicDataAPIError("공공데이터포털 응답 헤더 누락")
    result_code = str(header.get("resultCode", "")).strip()
    if result_code not in ("00", "0", "000"):
        reason = str(header.get("resultMsg", "응답 오류"))[:120]
        raise PublicDataAPIError(f"공공데이터포털 응답 오류: 코드 {result_code or '없음'}, {reason}")

    body = response.get("body")
    if not isinstance(body, dict):
        raise PublicDataAPIError("공공데이터포털 응답 본문 누락")
    try:
        total_count = int(body["totalCount"])
    except (KeyError, TypeError, ValueError):
        raise PublicDataAPIError("공공데이터포털 전체 건수 오류") from None
    if not 0 < total_count <= 1_000_000:
        raise PublicDataAPIError("해당 기준일에 유효한 상장종목 데이터 없음")
    if "pageNo" in body:
        try:
            actual_page = int(body["pageNo"])
        except (ValueError, TypeError):
            raise PublicDataAPIError("공공데이터포털 페이지 번호 형식 오류") from None
        if actual_page != expected_page:
            raise PublicDataAPIError("공공데이터포털 페이지 번호 불일치")

    items = body.get("items")
    if isinstance(items, dict):
        rows = items.get("item", [])
    elif isinstance(items, list):
        rows = items
    else:
        rows = []
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        raise PublicDataAPIError("공공데이터포털 종목 행 누락 또는 형식 오류")
    return PublicListingPage(expected_page, total_count, rows, raw)


class PublicDataClient:
    """공공데이터포털 인증·페이지 조회"""

    def __init__(self, api_key: str) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("DATA_GO_KR_API_KEY가 필요합니다.")
        self._api_key = api_key.strip()
        self._session = requests.Session()
        retry = Retry(
            total=2, backoff_factor=0.6,
            status_forcelist=(500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
        )
        self._session.mount("https://", HTTPAdapter(max_retries=retry))

    def __enter__(self) -> PublicDataClient:
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self.close()

    def close(self) -> None:
        """연결 종료"""

        self._session.close()

    def get_page(self, base_date: str, page_number: int, page_size: int = 1000) -> PublicListingPage:
        """종목 정보 한 페이지 조회"""

        validate_base_date(base_date)
        if page_number < 1 or not 1 <= page_size <= 10000:
            raise ValueError("페이지 번호 또는 페이지 크기 오류")
        try:
            response = self._session.get(
                LISTINGS_URL,
                params={
                    "serviceKey": self._api_key,
                    "resultType": "json",
                    "basDt": base_date,
                    "pageNo": page_number,
                    "numOfRows": page_size,
                },
                timeout=(10, 35),
            )
        except requests.RequestException:
            # 요청 URL에 포함된 인증키가 오류 메시지에 노출되지 않도록 처리
            raise PublicDataAPIError("공공데이터포털 네트워크 요청 실패") from None
        if response.status_code in (401, 403):
            raise PublicDataAPIError(f"공공데이터포털 인증 또는 활용신청 확인 필요: HTTP {response.status_code}")
        if response.status_code == 429:
            raise PublicDataAPIError("공공데이터포털 호출 한도 초과: HTTP 429")
        if not 200 <= response.status_code < 300:
            raise PublicDataAPIError(f"공공데이터포털 HTTP 오류: {response.status_code}")
        return parse_public_listing_page(response.content, page_number)
