"""공시 표 찾기 비교: 규칙 검색과 벡터 검색의 정답 표 순위."""
from __future__ import annotations

import argparse
import csv
from collections import Counter
from pathlib import Path

from dart_agent.disclosures.filing_rag import load_manifests
from dart_agent.disclosures.table_search import _labels, load_tables, rank_tables, spoken_item
from dart_agent.disclosures.tables import Table
from dart_agent.disclosures.vector_search import SEARCH_MODEL, Embedder, rank_by_vector

# 규칙을 만들 때 쓰지 않은 말투
SPOKEN = {
    "직원수": "{}은 규모가 몇 명짜리 회사야?", "근속": "{} 다니는 사람들은 오래 버티는 편이야?",
    "급여": "{} 들어가면 보통 얼마 받아?", "최대주주": "{}는 오너 쪽이 얼마나 쥐고 있어?",
    "소액주주": "{} 일반 투자자들 몫은 얼마나 돼?", "주당배당": "{} 한 주 들고 있으면 얼마 나와?",
    "배당성향": "{}는 이익을 주주한테 얼마나 돌려줘?", "수주잔고": "{} 아직 납품 안 한 일감은 얼마나 남았어?",
}


def table_text(table: Table) -> str:
    """임베딩할 표 설명: 제목, 머리글, 행 이름."""
    labels = dict.fromkeys(cell for row in table.rows for cell in _labels(row))
    return " ".join([table.title, table.unit, *table.header, *labels])[:800]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="공시 표 찾기 비교")
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/filing_table_questions.csv"))
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--cache", type=Path, required=True, help="임베딩 임시 저장 파일")
    args = parser.parse_args(argv)
    with args.cases.open(encoding="utf-8-sig", newline="") as file:
        cases = list(csv.DictReader(file))
    manifests = {m["rcept_no"]: m for m in load_manifests(args.data_dir)}
    embedder = Embedder(SEARCH_MODEL, args.cache)
    hits: Counter[tuple[str, str, int]] = Counter()
    totals: Counter[str] = Counter()
    try:
        for case in cases:
            tables = load_tables(args.data_dir, manifests[case["rcept_no"]])
            keys = [(t.file_name, str(t.table_no)) for t in tables]
            vectors = embedder.documents([{"section_path": t.section_path, "text": table_text(t)} for t in tables])
            answer = (case["file_name"], case["table_no"])
            asked = {"원래": case["question"]}
            if case["topic"] in SPOKEN:
                asked["다른 말투"] = SPOKEN[case["topic"]].format(case["corp_name"])
            for kind, question in asked.items():
                totals[kind] += 1
                rule = [(t.file_name, str(t.table_no))
                        for t in rank_tables(tables, question, case["corp_name"], top_k=3)]
                query = embedder.query(question.replace(case["corp_name"], " ").strip())
                found = rank_by_vector(query, vectors, [str(i) for i in range(len(tables))], top_k=3)
                vector = [keys[int(i)] for i in found]
                # 규칙이 주제를 모를 때만 모델 분류나 벡터 사용
                item = None if rule else spoken_item(question.replace(case["corp_name"], "회사"))
                picked = rule or [(t.file_name, str(t.table_no)) for t in (
                    rank_tables(tables, item, "", top_k=3) if item else [])]
                for name, ranked in (("규칙", rule), ("벡터", vector), ("규칙 없으면 벡터", rule or vector),
                                     ("규칙 없으면 모델 분류", picked)):
                    hits[kind, name, 1] += ranked[:1] == [answer]
                    hits[kind, name, 3] += answer in ranked
    finally:
        embedder.close()
    for kind, total in totals.items():
        for name in ("규칙", "벡터", "규칙 없으면 벡터", "규칙 없으면 모델 분류"):
            print(f"{kind} · {name}: 1위 {hits[kind, name, 1]}/{total}, 3위 안 {hits[kind, name, 3]}/{total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
