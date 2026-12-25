"""OpenDART 상세 원본을 질문에 답할 수 있는 사건 기록으로 정리."""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from dart_agent.core.hashing import sha256
from dart_agent.events.kinds import BY_CODE, is_extension
from dart_agent.ingestion.corporate_events import FOLDER

_EMPTY = frozenset({"", "-", "--", "해당사항없음", "해당사항 없음"})
_PURPOSES = {"fdpp_fclt": "시설자금", "fdpp_bsninh": "영업양수자금", "fdpp_op": "운영자금", "fdpp_dtrp": "채무상환자금",
             "fdpp_ocsa": "타법인 증권 취득자금", "fdpp_etc": "기타자금"}
_DECIDED = {"buyback": "aq_dd", "treasury_disposal": "dp_dd", "mixed_increase": "fric_bddd"}
_ONCE_A_DAY = frozenset({"buyback", "treasury_disposal"})
_BONDS = {
    "convertible_bond": ("cv_prc", "cvisstk_cnt", "cvisstk_tisstk_vs", "cvrqpd_bgd", "cvrqpd_edd"),
    "warrant_bond": ("ex_prc", "nstk_isstk_cnt", "nstk_isstk_tisstk_vs", "expd_bgd", "expd_edd"),
    "exchangeable_bond": ("ex_prc", "extg_stkcnt", "extg_tisstk_vs", "exrqpd_bgd", "exrqpd_edd"),
}


@dataclass(frozen=True)
class Event:
    """정정을 반영한 사건 하나."""

    rcept_no: str
    kind: str
    corp_code: str
    corp_name: str
    filed_on: date
    decided_on: date | None = None
    first_filed_on: date | None = None
    amount: Decimal | None = None
    shares: Decimal | None = None
    price: Decimal | None = None
    percent: Decimal | None = None
    method: str = ""
    purpose: str = ""
    start_on: date | None = None
    end_on: date | None = None
    details: dict[str, str] = field(default_factory=dict)
    issues: tuple[str, ...] = ()
    source_sha256: str = ""

    @property
    def happened_on(self) -> date:
        """결정일, 없으면 처음 공시한 날, 그것도 없으면 마지막 공시일."""
        return self.decided_on or self.first_filed_on or self.filed_on


def text_of(value: Any) -> str:
    """빈칸 표시를 제외한 한 줄 글."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return "" if text in _EMPTY else text


def number_of(value: Any) -> Decimal | None:
    """쉼표가 든 숫자. 숫자가 아니면 None."""
    text = text_of(value).replace(",", "").replace("%", "").strip()
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def date_of(value: Any) -> date | None:
    """'2026년 05월 21일' 형식의 날짜."""
    match = re.search(r"(\d{4})\D{1,3}(\d{1,2})\D{1,3}(\d{1,2})", text_of(value))
    try:
        return date(*map(int, match.groups())) if match else None
    except ValueError:
        return None


def _total(row: dict[str, Any], *names: str) -> Decimal | None:
    values = [v for v in (number_of(row.get(name)) for name in names) if v is not None]
    return sum(values, Decimal(0)) if values else None


def _day(number: str) -> date:
    return date(int(number[:4]), int(number[4:6]), int(number[6:8]))


def _offering(row: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """유상증자의 금액·주식 수·방식."""
    amount = _total(row, *(prefix + name for name in _PURPOSES))
    shares = _total(row, f"{prefix}nstk_ostk_cnt", f"{prefix}nstk_estk_cnt")
    before = _total(row, f"{prefix}bfic_tisstk_ostk", f"{prefix}bfic_tisstk_estk")
    uses = [f"{label} {number_of(row.get(prefix + name)):,}" for name, label in _PURPOSES.items()
            if number_of(row.get(prefix + name))]
    return {"amount": amount or None, "shares": shares or None, "method": text_of(row.get(f"{prefix}ic_mthn")),
            "percent": round(shares / before * 100, 2) if shares and before else None, "purpose": " · ".join(uses)}


def _free(row: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    shares = _total(row, f"{prefix}nstk_ostk_cnt", f"{prefix}nstk_estk_cnt")
    before = _total(row, f"{prefix}bfic_tisstk_ostk", f"{prefix}bfic_tisstk_estk")
    return {"shares": shares or None, "percent": round(shares / before * 100, 2) if shares and before else None}


def _values(kind: str, row: dict[str, Any]) -> dict[str, Any]:
    """종류마다 다른 항목을 같은 이름으로 정리."""
    if kind == "paid_increase":
        return _offering(row)
    if kind == "free_increase":
        return _free(row)
    if kind == "mixed_increase":
        return _offering(row, "piic_")
    if kind == "capital_reduction":
        before, after = number_of(row.get("bfcr_cpt")), number_of(row.get("atcr_cpt"))
        return {"amount": before - after if before is not None and after is not None else None,
                "shares": _total(row, "crstk_ostk_cnt", "crstk_estk_cnt"), "percent": number_of(row.get("cr_rt_ostk")),
                "method": text_of(row.get("cr_mth")), "purpose": text_of(row.get("cr_rs")),
                "start_on": date_of(row.get("cr_std"))}
    if kind in _BONDS:
        price, shares, percent, start, end = _BONDS[kind]
        uses = [f"{label} {number_of(row.get(name)):,}" for name, label in _PURPOSES.items() if number_of(row.get(name))]
        return {"amount": number_of(row.get("bd_fta")), "price": number_of(row.get(price)),
                "shares": number_of(row.get(shares)), "percent": number_of(row.get(percent)),
                "method": text_of(row.get("bdis_mthn")), "purpose": " · ".join(uses),
                "start_on": date_of(row.get(start)), "end_on": date_of(row.get(end))}
    if kind == "buyback":
        return {"amount": _total(row, "aqpln_prc_ostk", "aqpln_prc_estk"), "shares": _total(row, "aqpln_stk_ostk", "aqpln_stk_estk"),
                "method": text_of(row.get("aq_mth")), "purpose": text_of(row.get("aq_pp")),
                "start_on": date_of(row.get("aqexpd_bgd")), "end_on": date_of(row.get("aqexpd_edd"))}
    if kind == "treasury_disposal":
        ways = [label for name, label in (("dp_m_mkt", "시장 매도"), ("dp_m_ovtm", "시간외대량매매"), ("dp_m_otc", "장외처분"),
                                          ("dp_m_etc", "기타")) if number_of(row.get(name))]
        return {"amount": _total(row, "dppln_prc_ostk", "dppln_prc_estk"), "shares": _total(row, "dppln_stk_ostk", "dppln_stk_estk"),
                "price": number_of(row.get("dpstk_prc_ostk")), "method": ", ".join(ways), "purpose": text_of(row.get("dp_pp")),
                "start_on": date_of(row.get("dpprpd_bgd")), "end_on": date_of(row.get("dpprpd_edd"))}
    if kind == "trust_contract":
        return {"amount": number_of(row.get("ctr_prc")), "method": text_of(row.get("ctr_cns_int")), "purpose": text_of(row.get("ctr_pp")),
                "start_on": date_of(row.get("ctr_pd_bgd")), "end_on": date_of(row.get("ctr_pd_edd"))}
    return {"amount": number_of(row.get("ctr_prc_bfcc")), "method": text_of(row.get("cc_int")), "purpose": text_of(row.get("cc_pp")),
            "start_on": date_of(row.get("ctr_pd_bfcc_bgd")), "end_on": date_of(row.get("ctr_pd_bfcc_edd"))}


def check(kind: str, values: dict[str, Any]) -> tuple[str, ...]:
    """순위에 쓰면 안 되는 기록의 이유."""
    main = "shares" if kind == "free_increase" else "amount"
    if not values.get(main):
        # 출자전환·무상 취득은 금액 없이 주식 수만 적음. 둘 다 없으면 철회·취소된 공시
        return ("no_amount",) if values.get("shares") else ("withdrawn",)
    issues = []
    amount, shares, price = (values.get(name) for name in ("amount", "shares", "price"))
    if any(v is not None and v < 0 for v in (amount, shares, price)):
        issues.append("negative")
    # 권면총액과 '전환가액 x 전환 주식 수'가 크게 다르면 단위 오류로 의심
    if kind in _BONDS and amount and shares and price and not Decimal("0.5") < shares * price / amount < 2:
        issues.append("price_mismatch")
    if kind in ("paid_increase", "buyback", "treasury_disposal") and amount and shares and amount / shares < 10:
        issues.append("unit_price_too_low")
    return tuple(issues)


def make_event(kind: str, row: dict[str, Any], first_filed: str = "", digest: str = "") -> Event:
    """상세 한 건을 사건으로 변환."""
    values = _values(kind, row)
    known = {key: text_of(value) for key, value in row.items() if text_of(value)}
    return Event(
        rcept_no=row["rcept_no"], kind=kind, corp_code=row["corp_code"], corp_name=text_of(row["corp_name"]),
        filed_on=_day(row["rcept_no"]), decided_on=date_of(row.get(_DECIDED.get(kind, "bddd"))),
        first_filed_on=_day(first_filed) if first_filed else None, details=known, issues=check(kind, values),
        source_sha256=digest, **values)


def read_events(data_dir: Path) -> Iterator[Event]:
    """저장된 원본 전체."""
    root = Path(data_dir) / FOLDER
    for path in sorted((root / "details").glob("*/*.json")):
        raw = path.read_bytes()
        content = json.loads(raw)
        kind = content["kind"]
        if kind not in BY_CODE:
            continue
        dates_path = root / "first_dates" / kind / path.name
        dates = json.loads(dates_path.read_text(encoding="utf-8"))["dates"] if dates_path.is_file() else {}
        seen = set()
        for row in sorted(content["list"], key=lambda item: item["rcept_no"], reverse=True):
            event = make_event(kind, row, dates.get(row["rcept_no"], ""), sha256(raw))
            if kind in _ONCE_A_DAY:
                # 같은 내용을 두 번 접수한 자사주 공시는 한 건
                same = tuple(sorted((k, v) for k, v in event.details.items() if k != "rcept_no"))
                if same in seen:
                    continue
                seen.add(same)
            yield event
    yield from _extensions(root)


def _extensions(root: Path) -> Iterator[Event]:
    """상세 자료가 없는 신탁계약 연장 결정."""
    for path in sorted((root / "lists").glob("*.json")):
        raw = path.read_bytes()
        for row in json.loads(raw)["list"]:
            if is_extension(row["report_nm"]):
                yield Event(rcept_no=row["rcept_no"], kind="trust_extension", corp_code=row["corp_code"], corp_name=text_of(row["corp_name"]),
                            filed_on=_day(row["rcept_no"]), first_filed_on=_day(row["rcept_no"]), issues=("list_only",),
                            details={"corp_cls": row.get("corp_cls", ""), "report_nm": row["report_nm"].strip()}, source_sha256=sha256(raw))
