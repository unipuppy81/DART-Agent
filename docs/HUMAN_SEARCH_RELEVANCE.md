# 인간 판정 기반 공시 검색 평가

- 최종 표본: 46개 질문-문단 쌍. 적합 41, 부분 적합 1, 부적합 4.
- 최초 사용자 46건 모두 적합 판정. 이후 6건 재검토 결과는 사용자 보고에 따른 다수 검토자 동의로 기록. 독립적인 검토자별 원본 투표 기록은 없습니다.
- `benchmarks/filing_search_human_judgments.csv`: 판정이 이뤄진 문단 ID, 질문, 원문 발췌 및 판정 출처.
- `tools/evaluate_human_search.py`: 기존 평가 CSV의 `(case_id, chunk_id)`를 키로 판정을 연결. 검색 순위가 달라도 재사용 가능.
- 미검토 문단을 오답으로 처리하지 않음. 부분 적합은 적합에 포함하지 않음.
- 모든 Top-5 문단이 판정된 질문에 대해서만 Precision@5 산출.
- 평가지표는 이 부분 표본의 검토 결과로만 해석하며, 24개 질문 전체의 정확도를 대표하지 않음.

```powershell
python tools/evaluate_human_search.py
python -m pytest -q tests/unit/test_human_search_evaluation.py
```

주의: 기존 검색 기본값은 변경하지 않음. 본 평가 결과만으로 기본값 전환을 확정하지 않음.
