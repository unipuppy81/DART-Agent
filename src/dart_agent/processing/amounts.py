"""금액 정규화"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any


def normalize_amount(value: Any) -> tuple[str, bool]:
    """금액 정규화·결측 처리

    반환값: (정규화 금액, 형식 유효 여부)
    """

    if value is None:
        return "", True
    if not isinstance(value, (str, int, Decimal)):
        return "", False
    raw = str(value).strip().replace(",", "")
    if raw in ("", "-", "—"):
        return "", True
    if raw.startswith("(") and raw.endswith(")"):
        raw = "-" + raw[1:-1].strip()
    if not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", raw):
        return "", False
    try:
        number = Decimal(raw)
    except InvalidOperation:
        return "", False
    return format(number, "f"), True


