# DART 종합 재무·공시 분석 Agent

## 범위

- 기존 PostgreSQL에서 `PASS` 품질의 단일 사업연도 재무지표만 조회합니다.
- 정형 분석 도구에서 수익성·재무건전성·현금창출력 비율을 계산하고 기업 1~2개를 비교합니다.
- `data/manifests/disclosure_documents/`의 사업보고서 색인에서 정량 지표의 **동일 접수번호·동일 기업·동일 사업연도** 문단만 검색합니다.
- 사업구조·위험요인 관련 문단을 발췌하고, 중복 근거를 제거합니다. 공시 원본 ZIP 및 색인 SHA256, 기업·접수번호·출처 필드를 검증합니다.
- Ollama 모드는 선택 사항입니다. 모델은 허용된 **근거 문단 ID**만 선택하며 재무 금액, 새로운 사실, 위험 등급을 생성하지 않습니다.
- 원문에 해당되는 문단이 없다면 결과에 근거 없음이라고 명시합니다. 표의 재무 수치는 원문 검색에서 제외한 기존 파서 정책을 유지합니다.

## 한 번에 설치 및 테스트

ZIP을 `C:\Projects\DART-Agent`에 압축 해제합니다. 기존 `tools/install_filing_rag.py` 적용과 사업보고서 색인이 선행되어 있어야 합니다. 설치 시 기존 API/화면 백업은 Git에서 제외되는 `data/backups/integrated_analysis/`에 생성됩니다.

```powershell
python tools/install_integrated_analysis.py
python -m pytest -q tests/unit
python scripts/agent/run_integrated_analysis.py "삼성전자와 SK하이닉스 2025년 수익성 사업구조 위험요인 비교" --output data/reports/integrated_analysis/company_comparison.md
```

기존 색인: 삼성전자(005930), SK하이닉스(000660). 원문 추가 수집은 별도 수행합니다.

LLM 기반 **근거 선택만** 확인하고 싶으면 (처리가 느릴 수 있음):

```powershell
python scripts/agent/run_integrated_analysis.py "삼성전자와 SK하이닉스 2025년 수익성 사업구조 위험요인 비교" --mode local
```

상세 근거 ID와 출처 해시가 필요한 경우:

```powershell
python scripts/agent/run_integrated_analysis.py "삼성전자와 SK하이닉스 2025년 종합 분석" --output data/reports/integrated_analysis/analysis.md --json-output data/reports/integrated_analysis/analysis.json
```

웹은 검증이 끝난 뒤에만 켭니다.

```powershell
python scripts/agent/serve_financial_chat.py
```

`http://127.0.0.1:8000`의 질문 모드에서 **종합 분석 Agent**를 선택합니다.

## 판단 및 안전 제한

- 이 기능은 자동 수치 계산 + 공시 문단 발췌의 결합입니다. **자율적 위험 판정, 투자추천, 미래 실적 예측, 근거 없는 AI 요약은 하지 않습니다.**
- 사업보고서 원문과 수치가 서로 다른 접수번호면 문단을 결합하지 않습니다.
- 하나의 기업·재무제표에서 PASS 지표가 없으면 해당 회사의 공시 발췌를 포함하지 않습니다.
- 읽기 전용 데이터베이스 연결을 사용하고 원문 색인 및 재무 데이터를 수정하지 않습니다.
- 사업연도 2025/기준일 2026-12-21은 현재 데이터 기준 기본값입니다. 다른 연도 자료가 없으면 조회 불가할 수 있습니다.
- 웹 통합 분석은 요청마다 독립 실행하며, 기존 채팅 문맥을 변경하지 않습니다.
- 색인된 원문에 대한 정정·개정 여부는 별도 확인이 필요합니다.
- 웹 서버는 `127.0.0.1` 로컬 개발 환경 전용이며 인증 없이 외부 노출하지 않습니다.

## 실행 구조

1. 자연어 질의 기업명·연도·분석 관점 검증
2. PASS 재무지표 1회 조회 및 계산
3. 재무 지표 접수번호 기준으로 사업보고서 색인 찾기
4. 사업구조·위험요인 문단 검색·중복 제거
5. 선택적 Ollama 근거 ID 선택(실패 시 규칙 기반 복귀)
6. 출처 및 근거 위치가 포함된 Markdown 보고서 생성
