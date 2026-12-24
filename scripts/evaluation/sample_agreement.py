"""AI 판정을 가린 표본 추출(make)과 사람 판정 일치율 계산(score)."""
from __future__ import annotations

import argparse
import csv
import random
import sys
from pathlib import Path

SHEET_FIELDS = ("sample_id", "question", "text", "human_label", "note", "section_path")
KEY_FIELDS = ("sample_id", "ai_label", "case_id", "chunk_id", "population")
LABELS = ("1", "0")


def draw_sample(rows: list[dict], per_label: int, seed: int) -> tuple[list[dict], list[dict]]:
    """AI 판정별로 같은 수를 뽑고 순서를 섞음. 직접 판정한 행만 대상."""
    rng = random.Random(seed)
    picked: list[tuple[dict, int]] = []
    for label in LABELS:
        pool = [r for r in rows if r["ai_label"] == label and r.get("basis", "AI 직접 판정") == "AI 직접 판정"]
        if len(pool) < per_label:
            raise ValueError(f"AI 판정 {label}인 행이 부족합니다: {len(pool)}")
        rng.shuffle(pool)
        # 문항 편중을 막기 위해 문항당 하나씩 우선 선택
        first, rest, seen = [], [], set()
        for row in pool:
            (rest if row["case_id"] in seen else first).append(row)
            seen.add(row["case_id"])
        picked += [(row, len(pool)) for row in (first + rest)[:per_label]]
    rng.shuffle(picked)
    sheet, key = [], []
    for number, (row, population) in enumerate(picked, 1):
        sample_id = f"S{number:03d}"
        sheet.append({"sample_id": sample_id, "question": row["question"], "text": row["text"],
                      "human_label": "", "note": "", "section_path": row["section_path"]})
        key.append({"sample_id": sample_id, "ai_label": row["ai_label"], "case_id": row["case_id"],
                    "chunk_id": row["chunk_id"], "population": population})
    return sheet, key


def agreement(sheet: list[dict], key: list[dict]) -> dict:
    """판정별 일치율과 모집단 비율을 반영한 일치율, Cohen's kappa."""
    human = {r["sample_id"]: r["human_label"].strip() for r in sheet}
    if any(value not in {"", *LABELS} for value in human.values()):
        raise ValueError("human_label은 빈칸, 0, 1만 허용합니다.")
    missing = [k["sample_id"] for k in key if not human.get(k["sample_id"])]
    if missing:
        raise ValueError(f"판정하지 않은 행 {len(missing)}건: {', '.join(missing[:5])}")
    total = sum({k["ai_label"]: int(k["population"]) for k in key}.values())
    cells = {(a, h): 0.0 for a in LABELS for h in LABELS}
    by_label = {}
    for label in LABELS:
        group = [k for k in key if k["ai_label"] == label]
        by_label[label] = (sum(human[k["sample_id"]] == label for k in group), len(group))
        for k in group:
            cells[label, human[k["sample_id"]]] += int(k["population"]) / total / len(group)
    observed = cells["1", "1"] + cells["0", "0"]
    expected = sum((cells[x, "1"] + cells[x, "0"]) * (cells["1", x] + cells["0", x]) for x in LABELS)
    return {"raw": sum(hit for hit, _ in by_label.values()) / len(key), "by_label": by_label,
            "weighted": observed,
            "kappa": (observed - expected) / (1 - expected) if expected < 1 else 1.0}


def _read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _write(path: Path, fields: tuple, rows: list[dict]) -> None:
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="표본 검수와 일치율")
    parser.add_argument("command", choices=("make", "score"))
    parser.add_argument("--source", type=Path,
                        default=Path("data/evaluation/filing_judgment_review_v2.csv"))
    parser.add_argument("--sheet", type=Path, default=Path("data/evaluation/filing_sample_blind.csv"))
    parser.add_argument("--key", type=Path, default=Path("data/evaluation/filing_sample_key.csv"))
    parser.add_argument("--per-label", type=int, default=20)
    parser.add_argument("--seed", type=int, default=2025)
    args = parser.parse_args(argv)
    try:
        if args.command == "make":
            if args.sheet.exists() or args.key.exists():
                raise ValueError("기존 검수표를 보호합니다. 다른 경로를 지정하세요.")
            sheet, key = draw_sample(_read(args.source), args.per_label, args.seed)
            _write(args.sheet, SHEET_FIELDS, sheet)
            _write(args.key, KEY_FIELDS, key)
            print(f"검수표: {args.sheet} ({len(sheet)}건) / 정답표: {args.key}")
            return 0
        result = agreement(_read(args.sheet), _read(args.key))
    except (OSError, ValueError, KeyError) as exc:
        print(f"실패: {exc}", file=sys.stderr)
        return 1
    for label, (hit, count) in result["by_label"].items():
        print(f"AI {label} 중 일치: {hit}/{count}")
    print(f"표본 일치율 {result['raw']:.1%} / 모집단 가중 일치율 {result['weighted']:.1%} "
          f"/ kappa {result['kappa']:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
