# 사업보고서 검색 개선과 평가 확장

## 원칙

- 기존 `lexical` 일반 검색은 **기본값 그대로 유지**한다. 종합 재무·공시 분석 Agent도 변경하지 않는다.
- 새 `hybrid`는 일반 검색 상위 8문단의 **순위만** 질문별 섹션 맥락으로 재정렬한다. 위험관리 주석이나 원재료 문단을 강제로 제외하지 않는다.
- 기존 `section_aware`는 종합 분석의 비교 대상 검색기로 남긴다. 주제만 보며 질문의 세부 키워드를 반영하지 못한다.
- 원본 ZIP/청크 해시 검증, 공시 접수번호 분리, 출처 링크를 유지한다.
- 평가 대상 12개 정답 문단은 그대로이며 **24개 질문은 독립적인 정답 24건이 아니다**. 초기 12개 + 같은 정답을 찾는 표현 변형 12개이다.
- 신규 10개 기업은 **정답 판정을 하지 않은 탐색 평가**로 분리한다. 해당 기업에는 Hit@5, MRR, Precision 등의 정확도 지표를 계산하지 않는다.

## 최초 또는 반복 통합 검증 (PowerShell)

프로젝트 루트에서 실행:

```powershell
python -m pytest -q
python scripts/evaluation/evaluate_filing_search.py --benchmark benchmarks/filing_search_extended.json --methods lexical section_aware hybrid --output-dir data/reports/filing_search_quality/extended
python scripts/evaluation/probe_filing_search.py --output-dir data/reports/filing_search_quality/probes
```

작업:

1. 전체 테스트 실행
2. 24개 질문에 대해 `lexical`, `section_aware`, `hybrid` 검색 비교
3. 신규 수집 기업 10곳에 대해 정답 미판정 사업·위험 관련 질문 탐색

서버, PostgreSQL, Ollama, OpenDART API를 호출하지 않는다. 기존 수집 원문 색인만 사용한다.

## 생성 파일

- `data/reports/filing_search_quality/extended/evaluation.md` — 24문항·세 검색기 성능 표
- `data/reports/filing_search_quality/extended/comparison.md` — 일반 vs 하이브리드의 문항별 순위 변동·개선·악화
- `data/reports/filing_search_quality/extended/evaluation.json` 및 `comparison.json` — 상세 결과
- `data/reports/filing_search_quality/probes/probes.md` — 새 기업별 검색 문단 및 섹션
- `data/evaluation/filing_search_review_extended.csv` — 24문항 결과의 사람 판정용 CSV
- `data/evaluation/filing_search_probe_review.csv` — 새 10개 기업 문단의 사람 판정용 CSV

판정용 CSV는 `--review-out 경로`를 붙였을 때만 만들며, 이미 있는 파일은 덮어쓰지 않는다. 보고서 JSON/Markdown은 재실행 시 갱신된다.

## 일반 검색과 개선 검색을 터미널에서 비교

```powershell
python scripts/agent/search_filing_documents.py "SK하이닉스 2025년 300mm 웨이퍼 원재료 공급사" --top-k 5
python scripts/agent/search_filing_documents.py "SK하이닉스 2025년 300mm 웨이퍼 원재료 공급사" --top-k 5 --method hybrid --topic business
```

위험요인은 `--topic risk`를 사용한다.

## 결과 해석과 이후 결정

- `Hit@5`와 `MRR@5`는 *등록된 양성 문단*을 기준으로 한다. 원문 전체의 정밀도는 아니다.
- `Precision@5`는 미판정 문단을 오답 처리하지 않으므로 사람의 0/1 판정이 완료될 때까지 **미평가**이다.
- 알고리즘을 새로 평가하면 순위와 청크 ID가 달라질 수 있으므로 예전 판정 CSV와 섞지 않는다.
- 두 기업의 표현 변경 질문만으로는 대규모 수집 대상 전체 품질 개선을 확정할 수 없다.
- 신규 10개 기업의 CSV를 사람이 판정해 다음 버전의 **독립 정답셋**으로 확장한 뒤 기본 검색기 변경을 결정한다.
- 하이브리드가 점수에서 뒤처져도 실사용 기본 검색은 이미 `lexical`로 유지되므로 기존 기능이 자동 악화되지 않는다.
