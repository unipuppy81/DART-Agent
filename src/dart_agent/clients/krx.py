"""KRX 종목기본정보 API"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


KRX_BASE_URL = "https://data-dbg.krx.co.kr/svc/apis/sto"
ENDPOINTS = {"KOSPI": "stk_isu_base_info", "KOSDAQ": "ksq_isu_base_info"}


class KrxAPIError(RuntimeError):
    """KRX 호출·응답 오류"""


@dataclass(frozen=True)
class KrxResponse:
    """종목기본정보 응답"""

    rows: list[dict[str, Any]]
    raw_bytes: bytes


def validate_base_date(base_date: str) -> str:
    """기준일 형식 검사"""

    if len(base_date) != 8 or not base_date.isascii() or not base_date.isdigit():
        raise ValueError("기준일은 YYYYMMDD 형식이어야 합니다.")
    try:
        datetime.strptime(base_date, "%Y%m%d")
    except ValueError:
        raise ValueError("유효하지 않은 기준일입니다.") from None
    return base_date


class KrxClient:
    """KRX 인증·종목기본정보 조회"""

    def __init__(self, api_key: str) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("KRX_API_KEY가 필요합니다.")
        self._api_key = api_key.strip()
        self._session = requests.Session()
        retry = Retry(
            total=2, backoff_factor=0.6,
            status_forcelist=(500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
        )
        self._session.mount("https://", HTTPAdapter(max_retries=retry))

    def __enter__(self) -> KrxClient:
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self.close()

    def close(self) -> None:
        """세션 종료"""

        self._session.close()

    def get_listings(self, market: str, base_date: str) -> KrxResponse:
        """시장별 상장종목 조회"""

        if market not in ENDPOINTS:
            raise ValueError("시장은 KOSPI 또는 KOSDAQ이어야 합니다.")
        validate_base_date(base_date)
        try:
            response = self._session.get(
                f"{KRX_BASE_URL}/{ENDPOINTS[market]}",
                params={"basDd": base_date},
                headers={"AUTH_KEY": self._api_key, "Accept": "application/json"},
                timeout=(10, 35),
            )
        except requests.RequestException:
            raise KrxAPIError(f"KRX 네트워크 요청 실패: {market}") from None
        if response.status_code in (401, 403):
            raise KrxAPIError(f"KRX 인증 또는 서비스 승인 확인 필요: HTTP {response.status_code}")
        if response.status_code == 429:
            raise KrxAPIError("KRX 요청 한도 초과: HTTP 429")
        if not 200 <= response.status_code < 300:
            raise KrxAPIError(f"KRX HTTP 오류: {response.status_code} ({market})")
        return parse_krx_response(response.content, market)


def parse_krx_response(raw: bytes, market: str) -> KrxResponse:
    """KRX 응답 스키마 검사"""

    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        raise KrxAPIError(f"KRX JSON 파싱 실패: {market}") from None
    if not isinstance(payload, dict):
        raise KrxAPIError(f"KRX 응답 형식 오류: {market}")
    if "OutBlock_1" not in payload:
        code = payload.get("respCode") or payload.get("status") or "알 수 없음"
        raise KrxAPIError(f"KRX 종목 목록 누락: {market}, 응답 코드 {code}")
    rows = payload["OutBlock_1"]
    if not isinstance(rows, list) or not rows:
        raise KrxAPIError(f"KRX 종목 목록 비어 있음: {market}, 기준일 확인 필요")
    if not all(isinstance(row, dict) for row in rows):
        raise KrxAPIError(f"KRX 종목 목록 항목 형식 오류: {market}")
    return KrxResponse(rows=rows, raw_bytes=raw)
