"""새로 수집된 기업에 대한 레이블 없는 탐색; 정답률로 오인하지 않는다."""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

from dart_agent.agent.integrated_analysis import _validate_index_rows, _verify_original_archive
from dart_agent.disclosures.filing_rag import FilingRagError, _load_chunks, load_manifests, search_chunks
from dart_agent.disclosures.hybrid_search import search_hybrid_chunks


class ProbeError(ValueError):
    """질문 형식·원본 검증 오류."""


def load_probes(path: Path) -> dict[str, Any]:
    try:
        suite = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ProbeError("탐색 질문 JSON을 읽지 못했습니다.") from exc
    if (not isinstance(suite, dict) or suite.get("schema_version") != 1
            or suite.get("label_scope") != "unlabeled_probes"
            or not isinstance(suite.get("companies"), list)
            or not 1 <= len(suite["companies"]) <= 50):
        raise ProbeError("레이블 없는 탐색 질문 형식이 올바르지 않습니다.")
    codes = set()
    for c in suite["companies"]:
        if (not isinstance(c, dict)
                or not re.fullmatch(r"[0-9A-Z]{6}", str(c.get("stock_code", "")))
                or not isinstance(c.get("corp_name"), str)
                or not 2 <= len(c["corp_name"]) <= 80
                or type(c.get("year")) is not int or not 2015 <= c["year"] <= 2100
                or c["stock_code"] in codes):
            raise ProbeError("탐색 기업 입력 또는 중복 종목코드 오류")
        codes.add(c["stock_code"])
    return suite


def run_probes(data_dir: Path, suite: dict[str, Any], *, top_k: int = 5) -> dict[str, Any]:
    if not 1 <= top_k <= 8:
        raise ProbeError("Top-K는 1~8이어야 합니다.")
    manifests = load_manifests(Path(data_dir))
    out: list[dict[str, Any]] = []
    skips: list[dict[str, str]] = []
    for company in suite["companies"]:
        stock, name, year = company["stock_code"], company["corp_name"], company["year"]
        found = [m for m in manifests if m["stock_code"] == stock and m["year"] == year
                 and m["corp_name"] == name and m.get("status") == "indexed"]
        if len(found) != 1:
            skips.append({"stock_code": stock, "corp_name": name,
                          "reason": "색인 누락 또는 동일 기업 여러 공시로 식별 불가"})
            continue
        manifest = found[0]
        try:
            _verify_original_archive(Path(data_dir), manifest)
            chunks = _load_chunks(Path(data_dir), manifest)
            _validate_index_rows(chunks, manifest)
        except (FilingRagError, KeyError, OSError, ValueError) as exc:
            skips.append({"stock_code": stock, "corp_name": name, "reason": "원본·색인 검증 실패"})
            continue
        for topic, query in (("business", "주요 사업 제품 사업의 개요"),
                             ("risk", "위험관리 시장위험 환율 신용위험 유동성위험")):
            for method in ("lexical", "hybrid"):
                if method == "lexical":
                    matches = search_chunks(chunks, query, top_k=top_k)
                else:
                    matches = search_hybrid_chunks(chunks, query, topic=topic, top_k=top_k)
                out.append({"stock_code": stock, "corp_name": name, "year": year,
                            "rcept_no": manifest["rcept_no"], "topic": topic,
                            "question": f"{name} {year}년 {query}", "method": method,
                            "retrieved_count": len(matches), "results": matches})
    return {"schema_version": 1, "label_scope": "unlabeled_probes", "requested_companies": len(suite["companies"]),
            "indexed_companies": len({row["stock_code"] for row in out}), "skipped": skips,
            "queries": len(out), "results": out, "warning": "정답 문단을 판정하지 않았으므로 Hit/MRR/Precision 점수가 아닙니다."}


def export_probe_review(result: dict[str, Any], path: Path) -> None:
    """검토용 별도 CSV. 이미 작성한 0/1 판정을 덮어쓰지 않는다."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        cols = ("stock_code", "corp_name", "topic", "method", "rank", "chunk_id", "relevant",
                "question", "section_path", "file_name", "paragraph_no", "excerpt", "source_url")
        writer = csv.DictWriter(stream, fieldnames=cols)
        writer.writeheader()
        for item in result["results"]:
            for rank, row in enumerate(item["results"], 1):
                writer.writerow({"stock_code": item["stock_code"], "corp_name": item["corp_name"],
                                 "topic": item["topic"], "method": item["method"], "rank": rank,
                                 "chunk_id": row["chunk_id"], "relevant": "", "question": item["question"],
                                 "section_path": row["section_path"], "file_name": row["file_name"],
                                 "paragraph_no": row["paragraph_no"], "excerpt": row["excerpt"],
                                 "source_url": row["source_url"]})


def probe_markdown(result: dict[str, Any]) -> str:
    lines = ["# 신규 색인 기업 검색 탐색 (미판정)", "",
             f"- 요청 기업: {result['requested_companies']} / 확인 색인: {result['indexed_companies']}",
             f"- 질문×방법 실행: {result['queries']}건", "",
             "**주의:** 관련성 정답 레이블이 없습니다. 검색 결과 개수·섹션은 정확도가 아닙니다.", "",
             "| 기업 | 주제 | 방법 | 반환 문단 | 1위 섹션 |", "|---|---|---|---:|---|"]
    for item in result["results"]:
        section = item["results"][0]["section_path"].replace("|", "/") if item["results"] else "—"
        lines.append(f"| {item['corp_name']} | {item['topic']} | {item['method']} | {item['retrieved_count']} | {section} |")
    if result["skipped"]:
        lines.extend(["", "## 검사되지 않은 기업", ""])
        lines.extend(f"- {item['stock_code']} {item['corp_name']}: {item['reason']}" for item in result["skipped"])
    lines.extend(["", "검토용 CSV의 relevant 열에 사람의 0/1 판정을 추가한 후 정식 벤치마크 정답셋으로 승격해야 점수를 산출할 수 있습니다.", ""])
    return "\n".join(lines)
