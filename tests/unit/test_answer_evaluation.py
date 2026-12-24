from dart_agent.agent.answer_evaluation import extract_truth, grade, percentile, summarize

RECEIPT = "20260310000001"


def _row(sj, account, amount):
    return {"sj_div": sj, "account_id": account, "thstrm_amount": amount, "rcept_no": RECEIPT}


def _case():
    return {"year": 2025, "basis": "CFS",
            "expected": [{"corp_code": "1", "metric": "revenue", "value": "100", "rcept_no": RECEIPT}]}


def _body(value="100", basis="CFS", answer=RECEIPT):
    return {"year": 2025, "financial_basis": basis, "answer": answer,
            "facts": [{"corp_code": "1", "metric_code": "revenue", "available": True,
                       "value": value, "sources": [f"https://dart.fss.or.kr/?rcpNo={RECEIPT}"]}]}


def test_truth_skips_conflicting_values_and_computes_margin():
    truth = extract_truth([
        _row("IS", "ifrs-full_Revenue", "200"), _row("CIS", "dart_OperatingIncomeLoss", "50"),
        _row("BS", "ifrs-full_Assets", "1"), _row("BS", "ifrs-full_Assets", "2"),
    ])
    assert "total_assets" not in truth
    assert float(truth["operating_margin"]["value"]) == 25.0


def test_grade_requires_value_basis_and_link():
    assert grade(_case(), 200, _body())["correct"]
    assert not grade(_case(), 200, _body(value="101"))["correct"]
    assert not grade(_case(), 200, _body(basis="OFS"))["identified"]
    assert not grade(_case(), 200, _body(answer="링크 없음"))["linked"]
    assert grade({}, 200, _body(answer=f"https://dart.fss.or.kr/?rcpNo={RECEIPT}"))["linked"]


def test_server_error_is_not_counted_as_refusal():
    results = [{"category": "reject", "seconds": 1.0, **grade({}, status, {})}
               for status in (400, 503)]
    assert summarize(results)["거부 성공률"] == (0.5, 1, 2)


def test_percentile_uses_nearest_rank():
    assert percentile([float(n) for n in range(1, 101)]) == 95.0
