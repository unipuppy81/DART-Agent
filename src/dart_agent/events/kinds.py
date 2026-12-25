"""사건 종류와 OpenDART 주요사항보고서 항목의 대응."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class EventKind:
    """사건 종류 하나."""

    code: str
    endpoint: str
    report: str  # 공시 목록의 보고서 이름
    name: str


KINDS = (
    EventKind("paid_increase", "piicDecsn", "유상증자결정", "유상증자"),
    EventKind("free_increase", "fricDecsn", "무상증자결정", "무상증자"),
    EventKind("mixed_increase", "pifricDecsn", "유무상증자결정", "유무상증자"),
    EventKind("capital_reduction", "crDecsn", "감자결정", "감자"),
    EventKind("convertible_bond", "cvbdIsDecsn", "전환사채권발행결정", "전환사채 발행"),
    EventKind("warrant_bond", "bdwtIsDecsn", "신주인수권부사채권발행결정", "신주인수권부사채 발행"),
    EventKind("exchangeable_bond", "exbdIsDecsn", "교환사채권발행결정", "교환사채 발행"),
    EventKind("buyback", "tsstkAqDecsn", "자기주식취득결정", "자사주 취득"),
    EventKind("treasury_disposal", "tsstkDpDecsn", "자기주식처분결정", "자사주 처분"),
    EventKind("trust_contract", "tsstkAqTrctrCnsDecsn", "자기주식취득신탁계약체결결정", "자사주 신탁계약 체결"),
    EventKind("trust_termination", "tsstkAqTrctrCcDecsn", "자기주식취득신탁계약해지결정", "자사주 신탁계약 해지"),
)
# 상세 자료가 없어 공시 목록에서만 확인되는 종류
TRUST_EXTENSION = EventKind("trust_extension", "", "", "자사주 신탁계약 연장")
BY_CODE = {kind.code: kind for kind in (*KINDS, TRUST_EXTENSION)}
_BY_REPORT = {kind.report: kind for kind in KINDS}
_REPORT = re.compile(r"주요사항보고서\((.+)\)$")


def kind_of_report(report_name: str) -> EventKind | None:
    """'[기재정정]주요사항보고서(유상증자결정)'의 사건 종류."""
    match = _REPORT.search(re.sub(r"\s", "", report_name))
    return _BY_REPORT.get(match[1]) if match else None


def is_original(report_name: str) -> bool:
    """처음 낸 공시인지 확인. '[첨부추가]' 같은 표시는 처음 공시에도 붙음."""
    return not re.match(r"\[(?:기재정정|첨부정정|연장결정)\]", report_name.strip())


def is_extension(report_name: str) -> bool:
    """신탁계약 연장 결정인지 확인."""
    kind = kind_of_report(report_name)
    return bool(kind and kind.code == "trust_contract" and report_name.strip().startswith("[연장결정]"))
