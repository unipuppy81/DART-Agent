# 재무분석 Agent — 첫 구현

## 범위

- 1~2개 기업의 2025년 또는 지정 사업연도 재무지표 분석
- `PostgresFinancialRepository` → `answer_question`을 통해 기존 조회 로직 재사용
- PASS 상태인 지표만 보고서에 포함
- 영업이익률·순이익률·부채비율·영업현금흐름/순이익 비율은 Decimal로 계산
- 다른 공시 접수번호·원본 해시끼리 비율 계산 금지
- 결측·검증 제외 항목은 수치 생성 대신 계산 불가 표시
- PostgreSQL 읽기 전용, 공시 원문 RAG·시장 전망·매매추천 없음

## 실행

```powershell
python scripts/agent/analyze_financials.py 삼성전자 SK하이닉스 --year 2025 --basis CFS
```

기존 VS Code PowerShell 터미널에서 `DART_DATABASE_URL`이 설정되어 있어야 합니다.

## 검증

```powershell
python -m pytest -q tests/unit/test_financial_analysis.py
python -m pytest -q tests/unit
```

## 후속 구현

1. 분석 결과 JSON 구조를 웹 채팅 API에 연동
2. 사용자의 분석 의도를 허용된 분석 계획으로 변환
3. 분석 결과와 수치 근거를 시각화
4. OpenDART 공시 본문 RAG 통합
