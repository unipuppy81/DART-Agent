# DART-Agent 사업 근거 선택·수집 운영 확장

## 목적

- 종합 분석에서 일반적인 `사업구조` 질문의 근거가 `기타 참고사항`의 시장 동향·분기 실적으로 치우치는 회귀를 완화한다.
- 검색 품질 벤치마크의 기본 하이브리드 검색과 기존 `lexical` 복귀 옵션은 그대로 유지한다.
- 사업보고서 수집을 정해진 회차·요청량만큼 이어서 실행한다. 실행 중 API 제한/실패가 발생하면 정지한다.
- 보고서 끝에 계산된 재무비율 격차와 근거 확보 상태를 설명하는 **결정적 사실 요약**을 추가한다. AI의 추론적 위험도 판단이 아니다.

## 적용

ZIP을 `C:\Projects\DART-Agent`에 덮어쓰기 압축 해제한다. 설치 스크립트는 필요 없다.

```powershell
python tools/verify_filing_operations_upgrade.py
```

위 검증은 전체 단위 테스트, 실제 DB·사업보고서 종합분석, 다운로드 없는 수집 미리보기를 실행한다.

## 연속 수집

대상 미리보기(다운로드 없음):

```powershell
python scripts/ingestion/run_filing_collection_batches.py --batches 3 --batch-size 100
```

수집 진행(기존 정상 색인 재사용, **최대 300개 대상**):

```powershell
python scripts/ingestion/run_filing_collection_batches.py --batches 3 --batch-size 100 --execute
```

- 기존 단일 수집 명령과 동일한 `.env`의 `DART_DATABASE_URL`, `OPENDART_API_KEY` 사용.
- 각 회차마다 DB의 PASS 목록과 로컬 색인을 다시 확인한다.
- 별도 `--execute` 지정 없이는 원문 다운로드를 시작하지 않는다.
- 최대 회차 10, 회차당 최대 500, 전체 계획 최대 2,500 (단일 호출 계획 상한).
- 실패, API 사용량 제한, 자식 프로세스 실행 오류 발생 시 이후 회차를 중단한다.
- 실행 이력: `data/operations/filing_collection/batch_sessions.jsonl` 및 기존 기업별 수집 이력.
- 진행 중 Ctrl+C로 중단할 수 있으며 이후 재실행 시 정상 색인을 제외하고 이어서 수집한다.
- 일부 실패로 종료된 회차는 다음 실행에서 재시도할 수 있다. 영구 오류 기업은 반복 실패할 수 있으므로 기록 확인이 필요하다.

## 종합분석 검증

```powershell
python scripts/agent/run_integrated_analysis.py "삼성전자와 SK하이닉스의 2025년 연결 수익성, 재무건전성, 사업구조, 위험요인 종합 비교" --search-method hybrid --output data/reports/integrated_analysis/evidence_upgrade.md --json-output data/reports/integrated_analysis/evidence_upgrade.json
```

기존 방식과 비교가 필요하면 `--search-method lexical`을 사용한다.

## 범위 및 제한

- `사업구조`에 해당하는 일반 질문에 한해, 공시의 **사업의 개요**와 **주요 제품 및 서비스** 위치를 우선한다. 질문이 원재료/공급사 등 구체적일 때는 적용하지 않는다.
- 기준 검색 순위 후보 외의 원문을 생성하지 않는다. 사업의 개요가 없는 회사에는 억지로 추가하지 않는다.
- 기본 웹·CLI 재무 수치, PASS 검증, 공시 원본 해시 검사, 기존 인간 평가 46건은 변경하지 않는다.
- 문장별 자유 생성과 신규 사실에 대한 LLM 의미 검증은 아직 구현하지 않았다. Qwen3는 기존과 동일하게 근거 ID/실제 원문 인용만 선택한다.
- 일괄 수집은 로컬 터미널에서 동기적으로 진행한다. 자동 스케줄링/24시간 백그라운드 실행 기능이 아니다.
