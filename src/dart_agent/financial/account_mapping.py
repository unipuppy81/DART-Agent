"""재무계정 공통 매핑 규칙"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Mapping


MAPPING_VERSION = "2.0.0"
UNCLASSIFIED_IDS = frozenset({"", "-표준계정코드 미사용-"})


@dataclass(frozen=True)
class MetricRule:
    """표준지표별 식별 규칙"""

    code: str
    name: str
    statement_types: tuple[str, ...]
    account_ids: tuple[str, ...]
    account_names: tuple[str, ...]


METRIC_RULES = (
    MetricRule("revenue", "매출액", ("IS", "CIS"),
               ("ifrs-full_Revenue", "ifrs_Revenue", "ifrs-full_RevenueFromContractsWithCustomers", "ifrs_RevenueFromContractsWithCustomers"),
               ("매출액", "수익(매출액)")),
    MetricRule("operating_profit", "영업이익", ("IS", "CIS"),
               ("dart_OperatingIncomeLoss", "ifrs-full_ProfitLossFromOperatingActivities", "ifrs_ProfitLossFromOperatingActivities"),
               ("영업이익", "영업이익(손실)", "영업손익")),
    MetricRule("net_income", "당기순이익", ("IS", "CIS"),
               ("ifrs-full_ProfitLoss", "ifrs_ProfitLoss"),
               ("당기순이익", "당기순이익(손실)")),
    MetricRule("total_assets", "자산총계", ("BS",),
               ("ifrs-full_Assets", "ifrs_Assets"), ("자산총계",)),
    MetricRule("total_liabilities", "부채총계", ("BS",),
               ("ifrs-full_Liabilities", "ifrs_Liabilities"), ("부채총계",)),
    MetricRule("total_equity", "자본총계", ("BS",),
               ("ifrs-full_Equity", "ifrs_Equity"), ("자본총계",)),
    MetricRule("operating_cash_flow", "영업활동현금흐름", ("CF",),
               ("ifrs-full_CashFlowsFromUsedInOperatingActivities", "ifrs_CashFlowsFromUsedInOperatingActivities"),
               ("영업활동현금흐름", "영업활동으로인한현금흐름", "영업활동으로 인한 현금흐름")),
    MetricRule("investing_cash_flow", "투자활동현금흐름", ("CF",),
               ("ifrs-full_CashFlowsFromUsedInInvestingActivities", "ifrs_CashFlowsFromUsedInInvestingActivities"),
               ("투자활동현금흐름", "투자활동으로인한현금흐름", "투자활동으로 인한 현금흐름")),
    MetricRule("financing_cash_flow", "재무활동현금흐름", ("CF",),
               ("ifrs-full_CashFlowsFromUsedInFinancingActivities", "ifrs_CashFlowsFromUsedInFinancingActivities"),
               ("재무활동현금흐름", "재무활동으로인한현금흐름", "재무활동으로 인한 현금흐름")),
)


# 표준 식별자가 다른 지표에 중복 지정되지 않았는지 확인
_ID_TO_METRIC = {account_id: rule.code for rule in METRIC_RULES for account_id in rule.account_ids}
if len(_ID_TO_METRIC) != sum(len(rule.account_ids) for rule in METRIC_RULES):
    raise ValueError("서로 다른 지표에 중복 등록된 표준 계정ID")


def normalize_account_name(name: str) -> str:
    """앞자리 번호·공백·기호 정리"""

    value = unicodedata.normalize("NFKC", name or "").strip()
    value = re.sub(r"^(?:(?:[IVXLCDM]{1,8}|\d{1,3})\s*[.)·:]\s*)", "", value, flags=re.IGNORECASE)
    return re.sub(r"[\s\(\)\[\]·]+", "", value)


def match_metric(row: Mapping[str, str], rule: MetricRule) -> str | None:
    """계정ID 우선, 미분류 계정만 이름으로 매핑"""

    if (row.get("sj_div") not in rule.statement_types
            or (row.get("account_detail") or "").strip() not in ("", "-")):
        return None

    account_id = (row.get("account_id") or "").strip()
    if account_id in rule.account_ids:
        return "account_id"
    if account_id not in UNCLASSIFIED_IDS:
        return None

    name = normalize_account_name(row.get("account_nm") or "")
    if name and name in {normalize_account_name(alias) for alias in rule.account_names}:
        return "account_name_fallback"
    return None
