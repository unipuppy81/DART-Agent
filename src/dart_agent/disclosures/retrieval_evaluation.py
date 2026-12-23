"""원문 검색의 오프라인 품질 평가: 수집·DB·Ollama 호출 없이 재현 가능한 벤치마크.

초기 정답 데이터는 일부 알려진 양성 문단만 포함한다. 따라서 Hit@K, MRR,
known-positive recall만 자동 산출한다. Precision@K는 결과 전체를 사람에게
0/1로 판정받아야 산출하며, 미판정 문단을 오답으로 취급하지 않는다.
"""
from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from dart_agent.agent.integrated_analysis import _validate_index_rows, _verify_original_archive
from dart_agent.disclosures.hybrid_search import search_hybrid_chunks
from dart_agent.agent.qualitative_synthesis import rank_topic_evidence
from dart_agent.disclosures.filing_rag import (
    FilingRagError, _load_chunks, load_manifests, search_chunks,
)

METHODS = ("lexical", "section_aware")  # 기존 기본 평가 방식을 유지
AVAILABLE_METHODS = METHODS + ("hybrid",)
MAX_CASES = 500
REVIEW_FIELDS = ("case_id", "method", "rank", "chunk_id", "relevant", "seed_positive",
                 "question", "corp_name", "topic", "section_path", "file_name",
                 "paragraph_no", "excerpt")


class EvaluationError(ValueError):
    """벤치마크 정합성 또는 평가 실행 실패."""


def load_benchmark(path: Path) -> dict[str, Any]:
    """기업·공시·문단을 명시한 양성 레이블을 검증한다."""
    try:
        suite = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise EvaluationError("벤치마크 JSON 파일을 읽지 못했습니다.") from exc
    if (not isinstance(suite, dict) or suite.get("schema_version") != 1
            or suite.get("label_scope") != "known_positives_only"
            or not isinstance(suite.get("cases"), list)
            or not 1 <= len(suite["cases"]) <= MAX_CASES):
        raise EvaluationError("벤치마크 스키마 또는 정답 범위가 올바르지 않습니다.")
    seen: set[str] = set()
    for case in suite["cases"]:
        if not isinstance(case, dict):
            raise EvaluationError("벤치마크 질문은 JSON 객체여야 합니다.")
        name = str(case.get("id", ""))
        question = case.get("question")
        if (not re.fullmatch(r"[A-Za-z0-9_-]{3,64}", name) or name in seen
                or not isinstance(question, str) or not 3 <= len(question.strip()) <= 300
                or not re.fullmatch(r"\d{8}", str(case.get("corp_code", "")))
                or not re.fullmatch(r"[0-9A-Z]{6}", str(case.get("stock_code", "")))
                or not re.fullmatch(r"\d{14}", str(case.get("rcept_no", "")))
                or type(case.get("year")) is not int or not 2015 <= case["year"] <= 2100
                or case.get("topic") not in {"business", "risk"}
                or not isinstance(case.get("positives"), list)
                or not 1 <= len(case["positives"]) <= 20):
            raise EvaluationError(f"벤치마크 항목이 잘못되었거나 중복됐습니다: {name}")
        seen.add(name)
        positive_keys: set[tuple[str, int]] = set()
        for positive in case["positives"]:
            if not isinstance(positive, dict):
                raise EvaluationError(f"양성 문단 형식 오류: {name}")
            filename, pno, anchor = (positive.get("file_name"), positive.get("paragraph_no"),
                                     positive.get("anchor"))
            if (not isinstance(filename, str) or not filename or len(filename) > 240
                    or type(pno) is not int or pno <= 0 or pno > 20000
                    or not isinstance(anchor, str) or not 4 <= len(anchor) <= 120):
                raise EvaluationError(f"양성 문단 위치·원문 앵커 오류: {name}")
            key = (filename, pno)
            if key in positive_keys:
                raise EvaluationError(f"양성 문단 위치 중복: {name}")
            positive_keys.add(key)
    return suite


def _load_case_corpus(data_dir: Path, case: dict[str, Any], manifests: list[dict[str, Any]],
                      cache: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    receipt = case["rcept_no"]
    if receipt not in cache:
        matches = [m for m in manifests if (m["rcept_no"] == receipt
                   and m["corp_code"] == case["corp_code"]
                   and m["stock_code"] == case["stock_code"]
                   and m["year"] == case["year"])]
        if len(matches) != 1:
            raise EvaluationError(f"색인 없음·메타데이터 불일치: {case['id']} ({receipt})")
        manifest = matches[0]
        try:
            _verify_original_archive(data_dir, manifest)
            chunks = _load_chunks(data_dir, manifest)
            _validate_index_rows(chunks, manifest)
        except (FilingRagError, OSError, KeyError, TypeError) as exc:
            raise EvaluationError(f"색인·원본 검증 실패: {case['id']} ({receipt}): {exc}") from exc
        cache[receipt] = (manifest, chunks)
    manifest, rows = cache[receipt]
    if any(manifest[field] != case[field] for field in ("corp_code", "stock_code", "year", "rcept_no")):
        raise EvaluationError(f"기업·연도·공시 식별 불일치: {case['id']}")
    return manifest, rows


def _positive_ids(case: dict[str, Any], chunks: list[dict[str, Any]]) -> set[str]:
    by_location: dict[tuple[str, int], dict[str, Any]] = {
        (row["file_name"], row["paragraph_no"]): row for row in chunks
    }
    positives: set[str] = set()
    for entry in case["positives"]:
        key = (entry["file_name"], entry["paragraph_no"])
        found = by_location.get(key)
        if found is None or entry["anchor"] not in found["text"]:
            raise EvaluationError(f"정답 문단·원문 앵커 불일치: {case['id']} / {key[0]} 문단 {key[1]}")
        positives.add(found["chunk_id"])
    return positives


def _lexical_query(case: dict[str, Any], company: str) -> str:
    # filing_rag.search_index와 동일한 회사명/종목코드 제거 규칙.
    question = re.sub(re.escape(company), " ", case["question"], flags=re.I)
    question = re.sub(r"(?<![0-9A-Za-z])" + re.escape(case["stock_code"]) +
                      r"(?![0-9A-Za-z])", " ", question, flags=re.I)
    return question.strip()


def _search(method: str, chunks: list[dict[str, Any]], case: dict[str, Any],
            company: str, top_k: int) -> list[dict[str, Any]]:
    if method == "lexical":
        return search_chunks(chunks, _lexical_query(case, company), top_k=top_k)
    if method == "section_aware":
        return rank_topic_evidence(chunks, case["topic"], limit=top_k)
    if method == "hybrid":
        return search_hybrid_chunks(chunks, _lexical_query(case, company), topic=case["topic"], top_k=top_k)
    raise EvaluationError("알 수 없는 검색 방식입니다.")


def read_judgments(path: Path) -> dict[tuple[str, str, int], tuple[str, int]]:
    """사용자 판정 CSV. 빈 값은 판정 없음; 0과 1만 판정으로 인정."""
    try:
        with Path(path).open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if not reader.fieldnames or not set(("case_id", "method", "rank", "chunk_id", "relevant")).issubset(reader.fieldnames):
                raise EvaluationError("판정 CSV의 필수 열이 없습니다.")
            decisions: dict[tuple[str, str, int], tuple[str, int]] = {}
            for row in reader:
                label = (row.get("relevant") or "").strip()
                if label == "":
                    continue
                if label not in {"0", "1"}:
                    raise EvaluationError("판정 값은 빈칸, 0, 1만 허용합니다.")
                try:
                    rank = int(row["rank"])
                except (ValueError, TypeError) as exc:
                    raise EvaluationError("판정 CSV 순위 값이 올바르지 않습니다.") from exc
                key = (row["case_id"], row["method"], rank)
                if (not 1 <= rank <= 8 or key in decisions
                        or not re.fullmatch(r"[a-f0-9]{64}", row["chunk_id"] or "")):
                    raise EvaluationError("판정 중복·순위·문단 ID 오류")
                decisions[key] = (row["chunk_id"], int(label))
            return decisions
    except (OSError, UnicodeError) as exc:
        raise EvaluationError("판정 CSV를 읽지 못했습니다.") from exc


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def evaluate_benchmark(data_dir: Path, suite: dict[str, Any], *, top_k: int = 5,
                       methods: tuple[str, ...] = METHODS,
                       judgments: dict[tuple[str, str, int], tuple[str, int]] | None = None) -> dict[str, Any]:
    """Known-positive 지표와 사람 판정에 의한 정확도를 분리한다."""
    if not 1 <= top_k <= 8 or not methods or len(set(methods)) != len(methods) or any(m not in AVAILABLE_METHODS for m in methods):
        raise EvaluationError("검색 방식 또는 top-k 값이 올바르지 않습니다.")
    data_dir = Path(data_dir)
    manifests = load_manifests(data_dir)
    cache: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    cases: list[dict[str, Any]] = []
    expected_decision_keys: set[tuple[str, str, int]] = set()
    decisions = judgments if judgments is not None else {}
    for case in suite["cases"]:
        manifest, chunks = _load_case_corpus(data_dir, case, manifests, cache)
        if manifest["corp_name"] not in case["question"] and case["stock_code"] not in case["question"]:
            raise EvaluationError(f"질문에 기업 식별자가 없습니다: {case['id']}")
        positives = _positive_ids(case, chunks)
        for method in methods:
            try:
                retrieved = _search(method, chunks, case, manifest["corp_name"], top_k)
            except (FilingRagError, ValueError) as exc:
                raise EvaluationError(f"검색 실패: {case['id']} / {method}: {exc}") from exc
            result_rows = []
            matched: set[str] = set()
            first_rank: int | None = None
            judged_count = 0
            precision_hits = 0
            for rank, item in enumerate(retrieved, 1):
                cid = item["chunk_id"]
                is_seed = cid in positives
                if is_seed:
                    matched.add(cid)
                    if first_rank is None:
                        first_rank = rank
                key = (case["id"], method, rank)
                expected_decision_keys.add(key)
                decision = decisions.get(key)
                verdict = None
                if decision is not None:
                    if decision[0] != cid:
                        raise EvaluationError(f"판정 CSV가 현재 검색 순위와 일치하지 않습니다: {case['id']} / {method} / {rank}")
                    verdict = decision[1]
                    if is_seed and verdict == 0:
                        raise EvaluationError(f"기존 양성 정답을 0으로 판정했습니다: {case['id']} / {method} / {rank}")
                    judged_count += 1
                    precision_hits += verdict
                result_rows.append({
                    "rank": rank, "chunk_id": cid, "seed_positive": is_seed,
                    "relevant": verdict, "score": item["score"],
                    "section_path": item["section_path"], "file_name": item["file_name"],
                    "paragraph_no": item["paragraph_no"], "excerpt": item["excerpt"],
                })
            fully_judged = judged_count == len(retrieved)  # 빈 결과는 P@k=0으로 계산
            cases.append({
                "id": case["id"], "method": method, "question": case["question"],
                "cohort": case.get("cohort", "seed"),
                "company": manifest["corp_name"], "stock_code": case["stock_code"],
                "topic": case["topic"], "top_k": top_k, "gold_count": len(positives),
                "hit_at_k": first_rank is not None, "first_relevant_rank": first_rank,
                "rr_at_k": (1.0 / first_rank if first_rank else 0.0),
                "known_positive_recall_at_k": len(matched) / len(positives),
                "judged_results": judged_count, "retrieved_count": len(retrieved),
                "precision_at_k": precision_hits / top_k if fully_judged else None,
                "results": result_rows,
            })
    extra = set(decisions) - expected_decision_keys
    if extra:
        raise EvaluationError(f"판정 CSV에 현재 결과에 없는 문항·순위가 있습니다: {sorted(extra)[0]}")
    summary: dict[str, dict[str, Any]] = {}
    for method in methods:
        subset = [c for c in cases if c["method"] == method]
        precision_values = [c["precision_at_k"] for c in subset if c["precision_at_k"] is not None]
        retrieved_count = sum(c["retrieved_count"] for c in subset)
        summary[method] = {
            "cases": len(subset), "hit_rate_at_k": _mean([float(c["hit_at_k"]) for c in subset]),
            "mrr_at_k": _mean([c["rr_at_k"] for c in subset]),
            "known_positive_recall_at_k": _mean([c["known_positive_recall_at_k"] for c in subset]),
            "reviewed_precision_at_k": _mean(precision_values),
            "fully_judged_cases": len(precision_values),
            "judgment_coverage": sum(c["judged_results"] for c in subset) / retrieved_count if retrieved_count else None,
            "failures": sum(1 for c in subset if not c["hit_at_k"]),
        }
    groups: list[dict[str, Any]] = []
    partitions: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in cases:
        partitions[(row["method"], row["company"], row["topic"])].append(row)
    for (method, company, topic), subset in sorted(partitions.items()):
        groups.append({"method": method, "company": company, "topic": topic,
                       "cases": len(subset), "hit_rate_at_k": _mean([float(x["hit_at_k"]) for x in subset]),
                       "mrr_at_k": _mean([x["rr_at_k"] for x in subset])})
    cohorts: dict[str, dict[str, dict[str, float | int | None]]] = {}
    for cohort in sorted({r["cohort"] for r in cases}):
        cohorts[cohort] = {}
        for method in methods:
            subset = [r for r in cases if r["cohort"] == cohort and r["method"] == method]
            cohorts[cohort][method] = {
                "cases": len(subset),
                "hit_rate_at_k": _mean([float(x["hit_at_k"]) for x in subset]),
                "mrr_at_k": _mean([x["rr_at_k"] for x in subset]),
                "known_positive_recall_at_k": _mean([x["known_positive_recall_at_k"] for x in subset]),
            }
    return {"schema_version": 1, "label_scope": suite["label_scope"], "dataset_name": suite.get("name", ""),
            "top_k": top_k, "methods": list(methods), "case_count": len(suite["cases"]),
            "unique_indexed_receipts": len(cache), "summary": summary,
            "breakdown": groups, "cohorts": cohorts, "cases": cases,
            "notes": ["초기 정답은 알려진 양성 문단의 일부이며 전체 관련 문단 목록이 아닙니다.",
                      "Hit@K·MRR@K·known-positive Recall@K는 초기 정답 기준입니다.",
                      "Precision@K는 각 검색 결과를 사람에게 0/1로 모두 판정한 문항에서만 계산합니다.",
                      "기업 2개 초기 평가 결과를 전체 2,412개 기업의 품질로 일반화할 수 없습니다."]}


def export_review_csv(result: dict[str, Any], path: Path) -> None:
    """엑셀 검토용 CSV 생성. 기존 판정 파일을 절대 덮어쓰지 않는다."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=REVIEW_FIELDS)
        writer.writeheader()
        for case in result["cases"]:
            for row in case["results"]:
                writer.writerow({"case_id": case["id"], "method": case["method"],
                                 "rank": row["rank"], "chunk_id": row["chunk_id"],
                                 "relevant": "", "seed_positive": int(row["seed_positive"]),
                                 "question": case["question"], "corp_name": case["company"],
                                 "topic": case["topic"], "section_path": row["section_path"],
                                 "file_name": row["file_name"], "paragraph_no": row["paragraph_no"],
                                 "excerpt": row["excerpt"]})


def _pct(value: float | None) -> str:
    return "미평가" if value is None else f"{value * 100:.1f}%"


def render_markdown(result: dict[str, Any]) -> str:
    """전문 검색 품질 평가 기록: 실패 사례까지 남겨 후속 알고리즘 수정에 이용."""
    lines = ["# 사업보고서 원문 검색 품질 평가", "",
             f"- 평가 데이터: {result['dataset_name']}",
             f"- 초기 양성 정답 질문: {result['case_count']}개 / 공시 원문: {result['unique_indexed_receipts']}개",
             f"- 결과 범위: Top-{result['top_k']}",
             "- 주의: 초기 양성 정답은 부분 판정이며 정밀도(Precision)는 미판정 자료로 추정하지 않습니다.", "",
             "## 검색 방법별 지표", "",
             "| 검색 방법 | Hit@K | MRR@K | Known-positive Recall@K | 검토 완료 Precision@K | 완전 판정 문항 | 실패 문항 |",
             "|---|---:|---:|---:|---:|---:|---:|",]
    for method, score in result["summary"].items():
        lines.append(f"| {method} | {_pct(score['hit_rate_at_k'])} | {score['mrr_at_k']:.3f} | "
                     f"{_pct(score['known_positive_recall_at_k'])} | {_pct(score['reviewed_precision_at_k'])} | "
                     f"{score['fully_judged_cases']}/{score['cases']} | {score['failures']} |")
    lines += ["", "## 기업·주제별 진단", "",
              "| 방법 | 기업 | 주제 | 문항 | Hit@K | MRR@K |", "|---|---|---|---:|---:|---:|"]
    for item in result["breakdown"]:
        lines.append(f"| {item['method']} | {item['company']} | {item['topic']} | {item['cases']} | "
                     f"{_pct(item['hit_rate_at_k'])} | {item['mrr_at_k']:.3f} |")
    if "cohorts" in result:
        lines.extend(["", "## 질문 유형별 점수 (같은 원문 앵커 사용)", "",
                      "| 질문 유형 | 방법 | 문항 | Hit@K | MRR@K |", "|---|---|---:|---:|---:|"])
        for cohort, methods in result["cohorts"].items():
            for method, score in methods.items():
                lines.append(f"| {cohort} | {method} | {score['cases']} | "
                             f"{_pct(score['hit_rate_at_k'])} | {score['mrr_at_k']:.3f} |")
    lines.extend(["", "## 실패·낮은 순위 사례", ""])
    failures = sorted((row for row in result["cases"] if row["first_relevant_rank"] != 1),
                      key=lambda row: (row["hit_at_k"], -int(row["first_relevant_rank"] or 99), row["id"]))
    if not failures:
        lines.append("- 해당 없음 (모든 초기 양성 정답이 1순위).")
    for row in failures:
        rank = row["first_relevant_rank"] or "Top-K 미발견"
        lines.append(f"- **{row['id']}** ({row['method']}): {row['question']} / 첫 정답 순위: {rank}")
        for candidate in row["results"][:3]:
            verdict = "초기 양성" if candidate["seed_positive"] else "미판정"
            lines.append(f"  - {candidate['rank']}위 [{verdict}] {candidate['section_path']} / "
                         f"{candidate['file_name']} 문단 {candidate['paragraph_no']}")
    lines.extend(["", "## 판정 및 해석 제한", ""])
    lines.extend("- " + note for note in result["notes"])
    lines.append("- 새 알고리즘의 성능 개선 여부는 동일한 벤치마크·동일한 Top-K 조건으로 비교하세요.")
    return "\n".join(lines) + "\n"


def compare_search_methods(result: dict[str, Any], *, baseline: str = "lexical",
                           candidate: str = "hybrid") -> dict[str, Any]:
    """동일 문항의 순위 변화를 비교한다. 미판정 자료로 정확도 향상을 단정하지 않는다."""
    if baseline not in result["summary"] or candidate not in result["summary"]:
        raise EvaluationError("비교할 검색기가 평가 결과에 없습니다.")
    by_id = {(case["id"], case["method"]): case for case in result["cases"]}
    ids = sorted({case["id"] for case in result["cases"]})
    compared = []
    for case_id in ids:
        a, b = by_id[(case_id, baseline)], by_id[(case_id, candidate)]
        top_a = a["results"][0]["chunk_id"] if a["results"] else None
        top_b = b["results"][0]["chunk_id"] if b["results"] else None
        compared.append({
            "id": case_id, "question": a["question"], "cohort": a["cohort"],
            "baseline_first_positive_rank": a["first_relevant_rank"],
            "candidate_first_positive_rank": b["first_relevant_rank"],
            "baseline_hit": a["hit_at_k"], "candidate_hit": b["hit_at_k"],
            "delta_rr": round(b["rr_at_k"] - a["rr_at_k"], 6),
            "top1_changed": top_a != top_b,
        })
    first, second = result["summary"][baseline], result["summary"][candidate]
    hit_change = second["hit_rate_at_k"] - first["hit_rate_at_k"]
    mrr_change = second["mrr_at_k"] - first["mrr_at_k"]
    regressions = [row["id"] for row in compared if row["delta_rr"] < 0]
    improvements = [row["id"] for row in compared if row["delta_rr"] > 0]
    # 질문을 같은 근거 2종 표현으로 증식했으므로 지표가 좋아도 자동 교체하지 않는다.
    return {"baseline": baseline, "candidate": candidate, "top_k": result["top_k"],
            "hit_delta_pct_points": round(hit_change * 100, 3),
            "mrr_delta": round(mrr_change, 6), "improved_questions": improvements,
            "regressed_questions": regressions,
            "top1_changed_count": sum(row["top1_changed"] for row in compared),
            "automatic_default_switch": False, "cases": compared}


def render_comparison_markdown(comparison: dict[str, Any]) -> str:
    lines = ["# 원문 검색 기준선 대비 개선 비교", "",
             f"- 기준선: {comparison['baseline']} / 시험 검색기: {comparison['candidate']}",
             f"- Hit@{comparison['top_k']} 차이: {comparison['hit_delta_pct_points']:+.1f}%p",
             f"- MRR@{comparison['top_k']} 차이: {comparison['mrr_delta']:+.3f}",
             f"- 순위 개선 {len(comparison['improved_questions'])}건 / 악화 {len(comparison['regressed_questions'])}건",
             f"- 1위 결과 변경: {comparison['top1_changed_count']}문항", "",
             "**주의:** 같은 정답 문단을 질문 표현만 바꿔 재사용한 데이터입니다. 사람의 관련성 판정 전에는 자동으로 기본 검색기를 교체하지 않습니다.",
             "", "| 문항 | 질문 유형 | 기존 정답 순위 | 개선 정답 순위 | RR 변화 | 1위 변경 |",
             "|---|---|---:|---:|---:|---|"]
    for item in comparison["cases"]:
        lines.append(f"| {item['id']} | {item['cohort']} | "
                     f"{item['baseline_first_positive_rank'] or '미발견'} | "
                     f"{item['candidate_first_positive_rank'] or '미발견'} | "
                     f"{item['delta_rr']:+.3f} | {'예' if item['top1_changed'] else '아니오'} |")
    return "\n".join(lines) + "\n"
