"""이유 문장의 금액·비율이 회사 전체 수치와 맞는지 확인."""
from __future__ import annotations

import re
from decimal import Decimal

_METRICS = {"revenue": r"매출액?|영업\s*수익", "operating_profit": r"영업\s*(?:이익|손실|손익)",
            "net_income": r"(?:당기\s*)?순\s*(?:이익|손실|손익)"}
_ANY_METRIC = "|".join(_METRICS.values())
_NUMBER = r"\d[\d,]*(?:\.\d+)?"
_UNITS = {"조": 10**12, "억": 10**8, "백만": 10**6, "천원": 10**3, "만": 10**4}
_AMOUNT = re.compile(rf"(?:{_NUMBER}\s*(?:조|억|백만|만|천(?=\s*원))\s*(?:{_NUMBER}\s*(?=원))?)+원?")
_RATE = re.compile(rf"({_NUMBER})\s*(?:%|퍼센트)(?!\s*p)")


def _amount(text: str) -> tuple[Decimal, Decimal]:
    """값과 적힌 가장 작은 단위."""
    total, unit = Decimal(0), Decimal(1)
    for number, name in re.findall(rf"({_NUMBER})\s*(조|억|백만|만|천)?", text):
        scale = _UNITS["천원" if name == "천" else name] if name else 1
        digits = number.replace(",", "")
        total += Decimal(digits) * scale
        unit = Decimal(scale) / 10 ** len(digits.partition(".")[2])
    return total, unit


def _segments(text: str, metric: str) -> list[str]:
    """지표 이름 뒤에서 다음 지표나 문장 끝까지."""
    found = []
    for match in re.finditer(_METRICS[metric], text):
        rest = text[match.end():]
        stop = re.search(rf"{_ANY_METRIC}|(?<!\d)\.(?!\d)", rest)
        found.append(rest[:stop.start()] if stop else rest)
    return found


def mismatched(text: str, metric: str, before: Decimal, after: Decimal) -> list[str]:
    """당기·전기·증감액·증감률 어느 것과도 맞지 않는 표기."""
    known = [abs(after), abs(before), abs(after - before)]
    rate = abs((after - before) / before * 100) if before else None
    wrong = []
    for segment in _segments(text, metric):
        amounts = [m.group() for m in _AMOUNT.finditer(segment)]
        values = [_amount(a) for a in amounts]
        # 여러 금액 중 하나라도 맞으면 회사 전체 수치에 대한 문장
        if values and not any(abs(value - k) <= max(unit, k / 100) for value, unit in values for k in known):
            wrong += amounts
        if not amounts and rate is not None:
            wrong += [f"{n}%" for n in _RATE.findall(segment) if abs(Decimal(n.replace(",", "")) - rate) > 1]
    return wrong
