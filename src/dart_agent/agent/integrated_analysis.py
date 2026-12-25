"""PASS 재무분석과 동일 접수번호 사업보고서의 근거 문단을 결합한다.

LLM은 허용된 근거 ID만 선택할 수 있다. 수치 계산과 공시 주장 생성은 맡기지 않는다.
"""
from __future__ import annotations

import json
import hashlib
import re
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable

from dart_agent.agent.analysis_orchestrator import run_analysis_agent
from dart_agent.agent.financial_query import FinancialRepository, QueryError
from dart_agent.disclosures.filing_rag import (
    FilingRagError, SOURCE_URL, _load_chunks, load_manifests,
)
from dart_agent.agent.qualitative_synthesis import (
    rank_topic_evidence, ollama_literal_quotes, build_literal_claims,
    build_qualitative_comparisons, audit_claims,
)

TOPICS = {
    "business": {
        "name": "사업구조",
        "terms": ("사업구조", "주요 사업", "사업 내용", "사업의 내용", "주요 제품", "생산설비", "사업 부문", "사업부문", "사업 현황"),
        "query": "사업 개요 사업부문 제품 생산 판매 주요 영업",
        "section": ("사업의 내용", "사업의 개요", "주요 제품", "사업부문", "사업 부문"),
        "text": ("사업", "생산", "판매", "제품", "서비스", "영위"),
    },
    "risk": {
        "name": "위험요인",
        "terms": ("위험요인", "위험 요인", "위험관리", "리스크", "시장위험", "유동성위험", "신용위험", "환율 위험", "원재료 위험", "환율 변동"),
        "query": "위험관리 시장위험 신용위험 유동성위험 환율 원재료 위험요인",
        "section": ("위험관리", "위험 요인", "재무위험", "리스크", "위험요인"),
        "text": ("위험", "변동", "유동성", "신용위험", "환율", "원재료 가격", "공급 차질"),
    },
}

_MAX_PER_GROUP = 2
_CANDIDATES_PER_GROUP = 5
_MAX_LLM_CHOICES = 8
_LLM_SCHEMA = {
    "type": "object",
    "properties": {"evidence_ids": {"type": "array", "items": {"type": "string"},
                                 "minItems": 1, "maxItems": _MAX_LLM_CHOICES}},
    "required": ["evidence_ids"], "additionalProperties": False,
}


def _topics(question: str) -> tuple[str, ...]:
    selected = tuple(code for code, topic in TOPICS.items()
                     if any(word in question for word in topic["terms"]))
    return selected or tuple(TOPICS)


def _normalize(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold()


def _equivalent(a: str, b: str) -> bool:
    left, right = _normalize(a), _normalize(b)
    if not left or not right:
        return False
    if left == right or (min(len(left), len(right)) >= 60 and
                         (left in right or right in left)):
        return True
    return SequenceMatcher(None, left[:350], right[:350], autojunk=True).ratio() >= 0.86


def _find_evidence(chunks: list[dict[str, Any]], topic_key: str, *,
                   limit: int = _CANDIDATES_PER_GROUP, question: str = "",
                   search_method: str = "hybrid") -> list[dict[str, Any]]:
    """하이브리드 검색 후보 + 섹션 근거 필터. 부족하면 검증된 기존 검색으로 보완.

    일반 검색으로 즉시 복귀 가능하며 정량 수치나 검증 절차는 변경하지 않는다.
    """
    if search_method not in {"lexical", "hybrid"}:
        raise QueryError("공시 검색 방식이 올바르지 않습니다.")
    baseline = rank_topic_evidence(chunks, topic_key, limit=8)
    if search_method == "lexical" or not question.strip():
        return baseline[:limit]
    from dart_agent.disclosures.hybrid_search import search_hybrid_chunks
    from dart_agent.agent.qualitative_synthesis import _section_weight
    from dart_agent.agent.evidence_policy import prioritize_evidence
    ranked = search_hybrid_chunks(chunks, question, topic=topic_key, top_k=8)
    ordered = prioritize_evidence([*ranked, *baseline], topic_key, question)
    result: list[dict[str, Any]] = []
    for item in ordered:
        if _section_weight(topic_key, item["section_path"]) < 0:
            continue
        if any(_equivalent(item["excerpt"], prev["excerpt"]) for prev in result):
            continue
        result.append(dict(item))
        if len(result) >= limit:
            break
    return result


def _verify_original_archive(data_dir: Path, manifest: dict[str, Any]) -> None:
    """공시 원본 ZIP이 현재 색인 근거와 동일한지 SHA256으로 확인."""
    path = (data_dir / "raw" / "disclosure_documents" / manifest["rcept_no"] /
            (manifest["source_sha256"] + ".zip"))
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
    except OSError as exc:
        raise FilingRagError("공시 원본 ZIP 파일이 없습니다.") from None
    if digest.hexdigest() != manifest["source_sha256"]:
        raise FilingRagError("공시 원본 ZIP의 SHA256 검증에 실패했습니다.")


def _validate_index_rows(rows: list[dict[str, Any]], manifest: dict[str, Any]) -> None:
    """색인 문단의 출처 필드뿐 아니라 텍스트에 연결된 청크 해시도 재검증."""
    if manifest.get("source_url") != SOURCE_URL.format(manifest["rcept_no"]):
        raise FilingRagError("공시 출처 URL 검증에 실패했습니다.")
    if manifest.get("status") != "indexed":
        raise FilingRagError("완료되지 않은 색인입니다.")
    known: set[str] = set()
    for row in rows:
        for key in ("corp_code", "stock_code", "year", "rcept_no", "source_sha256", "parser_version"):
            if row.get(key) != manifest.get(key):
                raise FilingRagError("공시 색인 기업·연도·출처 일치 검증에 실패했습니다.")
        if row.get("source_url") != manifest.get("source_url"):
            raise FilingRagError("공시 원문 링크가 일치하지 않습니다.")
        filename, body, pno = row.get("file_name"), row.get("text"), row.get("paragraph_no")
        if (not isinstance(filename, str) or not isinstance(body, str)
                or type(pno) is not int or pno <= 0 or not 24 <= len(body) <= 950):
            raise FilingRagError("공시 문단 형식이 올바르지 않습니다.")
        uid = f"{manifest['rcept_no']}:{manifest['source_sha256']}:{filename}:{pno}:{body}"
        expected = hashlib.sha256(uid.encode("utf-8")).hexdigest()
        if row.get("chunk_id") != expected or expected in known:
            raise FilingRagError("공시 문단 식별 해시 검증에 실패했습니다.")
        known.add(expected)


def _llm_choose_evidence(candidates: list[dict[str, Any]], *,
                         transport_get: Callable[..., Any] | None = None,
                         transport_post: Callable[..., Any] | None = None) -> list[str] | None:
    """Qwen은 미리 검색한 문단 ID만 고른다. 서술적 문장을 받지 않는다."""
    if not candidates:
        return []
    try:
        from dart_agent.agent.local_llm_financial import check_local_model
        endpoint, model = check_local_model(transport_get=transport_get)
        if transport_post is None:
            import requests
            transport_post = requests.post
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": (
                    "사업보고서 근거 선택기입니다. 제공된 문단 중 질문에 관련된 evidence_id만 고르세요. "
                    "기업·주제별 최대 2개입니다. 새 주장·수치·문장·존재하지 않는 ID를 만들지 마세요. "
                    "JSON 스키마 외 응답을 하지 마세요.")},
                {"role": "user", "content": json.dumps([
                    {"evidence_id": item["evidence_id"], "company": item["corp_name"],
                     "topic": item["topic_name"], "text": item["excerpt"][:240]}
                    for item in candidates
                ], ensure_ascii=False)},
            ],
            "format": _LLM_SCHEMA, "stream": False, "think": False,
            "options": {"temperature": 0, "num_predict": 150}, "keep_alive": "5m",
        }
        response = transport_post(endpoint + "/api/chat", json=payload, timeout=(3, 75))
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict) or body.get("done") is not True or body.get("done_reason") == "length":
            return None
        parsed = json.loads(body["message"]["content"])
        if not isinstance(parsed, dict) or set(parsed) != {"evidence_ids"}:
            return None
        ids = parsed["evidence_ids"]
        if (not isinstance(ids, list) or not 1 <= len(ids) <= _MAX_LLM_CHOICES
                or any(type(value) is not str for value in ids) or len(ids) != len(set(ids))):
            return None
        known = {c["evidence_id"]: c for c in candidates}
        if any(value not in known for value in ids):
            return None
        counts = Counter((known[value]["corp_code"], known[value]["topic"]) for value in ids)
        if any(n > _MAX_PER_GROUP for n in counts.values()):
            return None
        return ids
    except Exception:
        # 모델 장애 시에도 근거 없는 문장을 생성하지 않는다.
        return None


def render_integrated_report(result: dict[str, Any]) -> str:
    """정량 답변과 실제 색인에서 검증한 발췌문만 출력한다."""
    lines = ["# DART 기업 종합 분석", "", "## 1. 정량 재무분석", "", result["financial"]["answer"],
             "", "## 2. 사업보고서 원문 근거", "",
             "아래 내용은 사업보고서에서 추출한 원문 발췌이며, 위험도 평가나 투자 판단이 아닙니다."]
    for company in result["coverage"]:
        lines.extend(["", f"### {company['corp_name']}({company['stock_code']})"])
        if company["status"] != "indexed":
            lines.append("- 원문 근거 조회 불가: " + company["reason"])
            continue
        matched = [r for r in result["evidence"] if r["corp_code"] == company["corp_code"]]
        for topic in result["topics"]:
            lines.append("- " + TOPICS[topic]["name"] + ":")
            matching = [r for r in matched if r["topic"] == topic]
            if not matching:
                lines.append("  - 검색 근거 없음 (공시 원문에서 확인되지 않았습니다).")
                continue
            for row in matching:
                lines.append(f"  - [근거 {row['evidence_id']}] {row['excerpt']}")
                lines.append(f"    - 위치: {row['section_path']} / {row['file_name']} 문단 {row['paragraph_no']}")
                lines.append("    - 공시: " + row["source_url"])
    lines += ["", "## 3. 근거에 연결된 정성 확인 사항", "",
              "아래 확인 문장은 공시 원문에서 실제로 발견된 구절만 인용합니다. AI가 새 사실을 작성하지 않습니다."]
    if not result["claims"]:
        lines.append("- 인용 가능한 근거 없음")
    for item in result["claims"]:
        lines.append(f"- [검증 {item['claim_id']}] {item['statement']} [근거 {item['evidence_id']}]")
        lines.append(f"  - 공시: {item['source_url']}")
    lines += ["", "## 4. 기업 간 공시 표현 비교", "",
              "선택된 공시 발췌에 실제로 등장하는 표현만 비교합니다. 문단에 없는 내용은 기업에 없다는 의미가 아닙니다."]
    if not result["qualitative_comparisons"]:
        lines.append("- 두 기업 간 정성 비교 대상이 없습니다.")
    for item in result["qualitative_comparisons"]:
        lines.append(f"- {TOPICS[item['topic']]['name']}: ")
        if item["status"] != "compared":
            lines.append("  - 한쪽 이상의 인용 근거가 부족해 비교를 보류합니다.")
            continue
        a = ", ".join(item["first_mentions"]) or "분류된 표현 없음"
        b = ", ".join(item["second_mentions"]) or "분류된 표현 없음"
        lines.append(f"  - {item['first_company']}: {a} (근거: {', '.join(item['first_evidence_ids'])})")
        lines.append(f"  - {item['second_company']}: {b} (근거: {', '.join(item['second_evidence_ids'])})")
        if item["shared_mentions"]:
            lines.append("  - 두 기업의 선택 문단에 공통으로 등장: " + ", ".join(item["shared_mentions"]))
    lines += ["", "## 5. 출처·주장 검증", "",
              f"- 실제 인용구 검증: {result['audit']['checked_claims']}건 / 미지원 {result['audit']['unsupported_claims']}건",
              f"- 정성 인용 방식: {result['quote_mode']}",
              "- 주제별 문단은 관련 공시 섹션만 선별하고 유사 중복을 제거했습니다.",
              "", "## 6. 분석 제한", "",
              "- 재무 수치·재무비율은 PASS 데이터만 사용하며 Python으로 계산했습니다.",
              "- 공시 문단은 재무 수치에 사용된 접수번호와 일치하는 사업보고서에서만 검색했습니다.",
              "- 공시 발췌는 해당 기업의 위험 수준, 인과관계 또는 향후 실적을 확정하지 않습니다.",
              "- 문단 검색은 전문 의미 이해를 보장하지 않으며 정정공시·최신성은 별도 확인이 필요합니다.",
              "- 사업보고서가 색인되지 않았거나 출처가 일치하지 않으면 정성 근거를 생략합니다.",
              "- 선택된 문단의 특정 표현을 위험도 우열·경쟁력 우위·사업 전체의 사실로 일반화하지 않습니다."]
    lines += ["", "## 7. 검증 사실 요약", "", "이 항목은 검증된 재무비율·원문 근거 개수만 기술하며, 위험 등급·사업 경쟁력·인과관계는 판단하지 않습니다."]
    lines += ["- " + entry for entry in result.get("verified_summary", [])] or ["- 요약할 사실 없음"]
    return "\n".join(lines) + "\n"


def run_integrated_analysis(repository: FinancialRepository, question: str, *,
                            data_dir: Path = Path("data"), as_of: str = "20261221",
                            default_year: int = 2025, use_llm: bool = False,
                            narrative_mode: str = "extractive", search_method: str = "hybrid",
                            transport_get: Callable[..., Any] | None = None,
                            transport_post: Callable[..., Any] | None = None) -> dict[str, Any]:
    """재무 조회 1회 + 검증된 공시 색인 검색 + 선택적 Ollama 근거 선택 1회를 실행."""
    if search_method not in {"lexical", "hybrid"}:
        raise QueryError("공시 검색 방식이 올바르지 않습니다.")
    if narrative_mode not in {"extractive", "local"}:
        raise QueryError("정성 인용 모드가 올바르지 않습니다.")
    question = question.strip()
    if not 3 <= len(question) <= 300:
        raise QueryError("질문은 3~300자여야 합니다.")
    # 복합 질의에서는 '공시 본문'이라는 표현을 허용하지만, 예측·투자 추천 등
    # 다른 제한은 기존 재무분석 계획 검증을 그대로 통과해야 한다.
    financial_question = re.sub(r"공시\s*본문", "공시 근거", question)
    financial = run_analysis_agent(repository, financial_question, as_of=as_of,
                                   default_year=default_year, use_llm=False, data_dir=Path(data_dir))
    year = financial["plan"]["year"]
    selected_topics = _topics(question)
    manifests = load_manifests(Path(data_dir))
    coverage: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    index_reads = 0
    for company in financial["report"]["companies"]:
        record = {"corp_code": company["corp_code"], "corp_name": company["corp_name"],
                  "stock_code": company["stock_code"], "status": "", "reason": "", "rcept_no": None}
        receipts = {str(m["receipt"]) for m in company["metrics"].values() if m.get("receipt")}
        if not receipts:
            record.update(status="pass_unavailable", reason="해당 재무기준의 PASS 지표가 없습니다.")
        elif len(receipts) != 1:
            record.update(status="ambiguous_receipt", reason="재무 수치의 원본 공시 접수번호가 서로 다릅니다.")
        else:
            receipt = next(iter(receipts))
            record["rcept_no"] = receipt
            matched = [m for m in manifests if (m["corp_code"] == company["corp_code"]
                        and m["stock_code"] == company["stock_code"] and m["year"] == year
                        and m["rcept_no"] == receipt)]
            if len(matched) != 1:
                record.update(status="not_indexed", reason=(
                    f"접수번호 {receipt} 사업보고서 색인이 없습니다. 원문 수집 명령을 실행하세요."))
            else:
                try:
                    _verify_original_archive(Path(data_dir), matched[0])
                    rows = _load_chunks(Path(data_dir), matched[0])
                    _validate_index_rows(rows, matched[0])
                    index_reads += 1
                    record["status"] = "indexed"
                    for topic in selected_topics:
                        for found in _find_evidence(rows, topic, question=question.replace(company["corp_name"], " "),
                                                    search_method=search_method):
                            candidates.append({**found, "corp_code": company["corp_code"],
                                               "corp_name": company["corp_name"], "stock_code": company["stock_code"],
                                               "topic": topic, "topic_name": TOPICS[topic]["name"]})
                except (FilingRagError, OSError, KeyError, TypeError) as exc:
                    record.update(status="invalid_index", reason="원문 색인 검증에 실패했습니다. 재색인하세요.")
                    candidates = [row for row in candidates if row["corp_code"] != company["corp_code"]]
        coverage.append(record)

    # 예측 가능한 후보 ID를 할당한다. 다른 기업·주제의 ID는 변경할 수 없다.
    for idx, item in enumerate(candidates, 1):
        item["evidence_id"] = f"E{idx:02d}"
    counts: Counter[tuple[str, str]] = Counter()
    fallback_ids: list[str] = []
    for item in candidates:
        key = (item["corp_code"], item["topic"])
        if counts[key] < _MAX_PER_GROUP:
            fallback_ids.append(item["evidence_id"])
            counts[key] += 1

    llm_ids = None
    if use_llm and candidates:
        llm_ids = _llm_choose_evidence(candidates, transport_get=transport_get,
                                       transport_post=transport_post)
    # 누락된 기업·주제의 근거는 기본 검색 결과로 채워 빠짐 없이 제공한다.
    chosen = list(llm_ids) if llm_ids is not None else list(fallback_ids)
    known = {item["evidence_id"]: item for item in candidates}
    chosen_counts = Counter((known[i]["corp_code"], known[i]["topic"]) for i in chosen)
    for evidence_id in fallback_ids:
        item = known[evidence_id]
        key = (item["corp_code"], item["topic"])
        if chosen_counts[key] == 0:
            chosen.append(evidence_id)
            chosen_counts[key] += 1
    selected = [item for item in candidates if item["evidence_id"] in chosen]
    quotes = None
    if narrative_mode == "local" and selected:
        quotes = ollama_literal_quotes(selected, transport_get=transport_get,
                                       transport_post=transport_post)
    claims = build_literal_claims(selected, quotes=quotes)
    qualitative_comparisons = build_qualitative_comparisons(coverage, selected, list(selected_topics))
    audit = audit_claims(selected, claims)
    if not audit["all_supported"]:
        raise FilingRagError("인용문 검증에 실패했습니다. 정성 결과를 생성하지 않습니다.")
    result = {
        "question": question, "plan": financial["plan"], "financial": financial,
        "topics": list(selected_topics), "coverage": coverage, "evidence": selected,
        "search_method": search_method,
        "claims": claims, "qualitative_comparisons": qualitative_comparisons, "audit": audit,
        "quote_mode": "ollama_verified_quote" if quotes else "deterministic_literal_quote",
        "llm_evidence_selection": "ollama" if llm_ids is not None else ("fallback" if use_llm and candidates else "rules"),
        "execution": ["기업·분석 관점 확정", "PASS 재무 수치 1회 조회", "공시 접수번호·색인 해시 검증",
                      "사업·위험 문단 검색", "중복 근거 제거", "근거 기반 보고서 작성"],
        "tool_calls": {"financial_analysis": 1, "filing_index_reads": index_reads,
                       "llm_evidence_selection": int(bool(use_llm and candidates)),
                       "llm_quote_selection": int(bool(narrative_mode == "local" and selected))},
        "generated_qualitative_claims": False,
    }
    from dart_agent.agent.evidence_summary import make_summary
    result["verified_summary"] = make_summary(financial, selected)
    result["answer"] = render_integrated_report(result)
    return result
