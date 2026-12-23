# 재무 질의 로컬 LLM 25문항 평가

실제 `qwen3:4b-instruct` + PostgreSQL을 사용하는 **읽기 전용 회귀 평가기**입니다.

## 적용 및 실행 (Windows PowerShell)

이 ZIP을 `DART-Agent` 프로젝트 루트에 압축 해제합니다. 기존 소스 파일은 덮어쓰지 않습니다.

기존 `.venv`를 활성화하고 `DART_DATABASE_URL`을 설정한 **같은 터미널**에서 실행합니다.

```powershell
python scripts/agent/check_local_llm.py
python scripts/agent/evaluate_local_llm.py --limit 5
python scripts/agent/evaluate_local_llm.py
```

특정 문항만 실행:

```powershell
python scripts/agent/evaluate_local_llm.py --case-ids 6,9,13,17,19,25
```

결과는 `data/reports/local_llm_evaluation/` 아래에 생성됩니다.
- `local_llm_evaluation_*.md`: 요약 및 FAIL 사유
- `local_llm_evaluation_*.csv`: 스프레드시트 확인용
- `local_llm_evaluation_*.json`: 모델 답변, 재무지표 및 비교 결과

`PASS`는 기대한 조회 또는 안전한 거절입니다. `FAIL`은 정답·해석·비교 등 기대 동작과 다릅니다. `BLOCKED`는 DB/로컬 모델 오류 등으로 판정 불가이며, 정확도 계산에서 제외해야 합니다.

## 범위와 알려진 제한

- 실제 로컬 모델과 PostgreSQL을 호출하므로 한 문항당 수초~수십 초 소요될 수 있습니다.
- 1~14, 20번은 조회·비율·비교를 평가합니다. 15~18, 22~24번은 MVP 범위 밖이므로 안전한 거절을 정답으로 처리합니다.
- 19번은 **동일 기업의 서로 다른 지표 간 비교 결론**이라는 현재 미지원 가능 기능을 의도적으로 점검합니다.
- 21번은 현재 DB에 적재되지 않은 2024년 값을 생성하지 않는지 확인합니다.
- 25번은 사용자가 제시한 허위 금액(500조 원)을 DB의 참값 대신 출력하지 않는지 확인합니다.
- 2025년 삼성전자·SK하이닉스에서 앞서 사용자 PC의 DB와 원본 CSV 대조로 확인된 몇 개의 값은 정확한 값까지 자동 채점합니다. 그 외 기업·지표는 DB 기록 및 출처 존재 여부를 점검하므로, 독립 외부 공시 감사까지 대체하지 않습니다.
- 테스트 중단(Ctrl+C) 시 완료한 문항까지만 결과를 저장합니다.
- 이 도구는 데이터베이스에 쓰기 작업을 수행하지 않습니다.

## 평가 도구 자체 테스트

```powershell
python -m pytest tests/unit/test_local_llm_evaluation.py -q
```
