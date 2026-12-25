# DART-Agent

국내 상장사의 재무제표와 공시를 모아 검증하고, 한국어 질문에 **공시 링크가 붙은 답**을 주는 로컬 채팅 서비스입니다.

- 수치는 검증을 통과한 자료에서만 가져오고, 언어 모델이 숫자를 만들지 않습니다.
- 언어 모델은 PC에서 도는 Ollama를 씁니다. 질문 해석, 주제로 회사 찾기, 공시 내용 요약에 쓰고, 규칙으로 처리되는 질문은 모델 없이 답합니다.
- 투자 추천이나 주가 전망은 답하지 않습니다.

<!-- 녹화 뒤 추가: 10초 GIF, 영상 링크 -->

## 할 수 있는 질문

| 기능 | 예시 |
|---|---|
| 종목 한눈에 보기 | `삼성전자 한눈에 보여줘` |
| 재무 수치·비율 | `KB금융 2025년 순이익은?`, `농심 부채비율은?` |
| 전년·분기 비교 | `삼성전자 작년보다 매출이 늘었어?`, `기아 3분기 영업이익은?` |
| 순위·조건 검색 | `부채비율 100% 이하이고 매출 늘어난 코스닥 회사` |
| 주제로 회사 찾기 | `방산 관련 회사 대표 5개 매출은?` |
| 증자·사채·자사주 | `최근 유상증자한 회사`, `삼성전자 자사주 샀어?` |
| 배당·직원·주주 | `LG전자 배당금은?`, `삼성전자 직원 수는?` |
| 공시 내용 | `대성에너지 가스 요금은 왜 바뀌어?` |
| 재무 분석 | `기아 2025년 수익성과 안정성을 분석해줘` |

`영업이익은?`, `그중 부채비율 낮은 순`처럼 앞 대화에 이어서 물을 수 있습니다. 자세한 규칙은 [재무 채팅 문서](docs/FINANCIAL_CHAT.md)에 있습니다.

## 설계에서 신경 쓴 것

- **숫자는 코드가 다룹니다.** 금액과 비율은 DB 값으로 계산합니다. 공시 내용은 모델이 정리하되, 원문에 없는 숫자가 있으면 그 답을 버립니다.
- **모르면 답하지 않습니다.** 이해하지 못한 조건은 빼고 답하지 않고, 무엇을 못 읽었는지 알려줍니다.
- **근거를 함께 보여줍니다.** 수치와 공시 내용에 OpenDART 원문 링크를 붙입니다.
- **틀린 답을 정답 수보다 무겁게 봅니다.** 정답이 늘어도 틀린 답이 함께 늘면 적용하지 않습니다.

## 자료 범위

기준일 2026-12-21의 상장사 목록을 사용합니다.

| 자료 | 범위 |
|---|---|
| 연간 재무 | 2025년 사업보고서 2,482곳 (2023~2024년 금액은 같은 보고서에 실린 값) |
| 분기 재무 | 2026년 3분기보고서 2,502곳 |
| 증자·감자·사채·자사주 | 2025-01-01~2026-12-25에 처음 공시된 결정 5,003건 |

**출처:** 금융감독원 [OpenDART](https://opendart.fss.or.kr/), 금융위원회 [KRX상장종목정보](https://www.data.go.kr/data/15094775/openapi.do)(공공데이터포털, 공공누리 제1유형)를 가공했습니다. 개인이 만든 프로젝트이며 금융감독원·금융위원회·한국거래소의 공식 서비스가 아닙니다.

수집한 자료와 DB 내용은 저장소에 넣지 않습니다. 처음 설치하면 아래 순서로 직접 수집해야 합니다.

## 동작 방식

```text
OpenDART·공공데이터포털
  → 원본 저장 → 표준화·정합성 검증 → PostgreSQL (통과한 자료만 조회)
  → 공시 원문 → 문단·표 추출 → 검색 색인
                                   ↓
질문 → 방식 선택(규칙 우선, 모르는 말투만 로컬 모델) → 조회·계산 → 공시 링크와 함께 답변
```

- 연결 재무제표를 우선하고, 연결이 없는 회사만 별도를 씁니다. 연결이 검증에 실패하면 별도로 바꾸지 않습니다.
- 매출액 항목이 없는 은행·보험·증권사는 매출을 만들지 않고 `해당 없음`으로 답합니다.
- 원본 파일의 해시가 DB 기록과 다르면 그 값을 쓰지 않습니다.

## 설치

필요한 것: Python 3.11 이상, PostgreSQL, [Ollama](https://ollama.com), [OpenDART](https://opendart.fss.or.kr) 인증키

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m pip install "fastapi>=0.110,<1" "uvicorn>=0.29,<1" "psycopg[binary]>=3.2,<4" httpx
ollama pull qwen3:4b-instruct
ollama pull bge-m3
```

프로젝트 루트에 `.env` 파일을 만듭니다. 이 파일은 Git에서 제외됩니다.

```dotenv
DART_DATABASE_URL=postgresql://사용자:비밀번호@localhost:5432/dart
OPENDART_API_KEY=발급받은_키
DATA_GO_KR_API_KEY=발급받은_키
```

`DATA_GO_KR_API_KEY`는 상장종목 목록을 받을 때만 필요합니다.

## 자료 준비

`--execute`가 있는 명령은 빼고 실행하면 미리보기만 합니다. OpenDART 호출 한도가 있으므로 나눠서 실행하세요. 이미 받은 자료는 건너뜁니다.

**1. 상장사 목록**

```powershell
python scripts/ingestion/collect_public_listings.py --as-of 20261221
python scripts/processing/select_collection_companies.py --as-of 20261221 --include-provisional
```

**2. 재무제표 수집, 검증, 적재**

```powershell
python scripts/ingestion/batch_collect_full_financials.py --as-of 20261221 --year 2025 --max-companies 50 --max-api-calls 100 --execute
python scripts/processing/batch_standardize_validate.py --as-of 20261221 --year 2025 --max-companies 50 --execute
python scripts/storage/load_financial_quality_postgres.py --as-of 20261221 --year 2025 --execute
```

2026년 3분기는 세 명령에 `--year 2026 --report-code 11014`를 씁니다.

**3. 사업보고서 원문과 색인**

```powershell
python scripts/ingestion/collect_filing_archive_all.py --max-companies 100 --execute
python scripts/processing/build_company_index.py
python scripts/processing/build_screening_index.py
```

**4. 증자·사채·자사주 공시**

```powershell
python scripts/ingestion/collect_corporate_events.py --end 20261225 --execute
python scripts/storage/load_corporate_events_postgres.py --end 20261225 --execute
```

## 실행

```powershell
python scripts/agent/check_local_llm.py
python scripts/agent/serve_financial_chat.py
```

브라우저에서 `http://127.0.0.1:8000`을 엽니다. 인증 기능이 없는 로컬 전용 서버이므로 외부에 공개하지 마세요.

## 테스트와 평가

```powershell
python -m pytest -q
```

단위·통합 테스트 1,254개는 DB와 모델 없이 돌아갑니다. 실제 자료로 답변을 채점하는 스크립트는 `scripts/evaluation/`, 문항은 `benchmarks/`에 있습니다.

**이미 써 온 문항** (고친 뒤 점수)

| 평가 | 결과 |
|---|---|
| 질문 분기 | 88/88 |
| 재무 수치 답변 | 150/150 |
| 전년 비교 | 60/60 |
| 순위·조건 검색 | 73/73 |
| 증자·사채·자사주 | 80/80 |
| 공시 표 검색 | 45/45 |
| 금융회사 | 60/61 |
| 종목 한눈에 보기 | 117/120 |
| 이어지는 대화 | 46/46 |

문항과 정답은 대부분 AI가 만들었고, 틀린 문항을 보고 고친 뒤의 점수입니다.

**처음 보는 질문 40개** (한 번만 실행, AI가 채점)

| 구분 | 결과 |
|---|---|
| 답할 수 있는 질문의 정답 | 23/34 (68%) |
| 거부해야 할 질문의 거부 | 6/6 |
| 틀린 답 | 3/40 |

표본이 작아 오차가 큽니다. 이 점수를 잰 뒤 아래의 여러 단계 질문 기능을 앱에서 뺐고, 뺀 뒤에는 다시 재지 않았습니다.

## 해 봤지만 앱에 넣지 않은 것

| 실험 | 결과 | 판단 |
|---|---|---|
| 모델이 질문 해석을 모두 맡기 | 정답 35 → 39개, 틀린 답 4 → 6개 (52문항) | 틀린 답이 늘어 제외 |
| 조건으로 회사를 찾아 이유까지 답하기 | 정답 6/22, 틀린 답 10/30 | 틀린 답이 많아 제외 |
| 검색 결과 재정렬 모델 | 상위 5개 안 정답 91.9% → 91.9% (86문항) | 이득이 없어 제외 |

앞의 두 실험 코드는 `src/dart_agent/agent/interpreter/`와 `src/dart_agent/agent/research/`에 남겨 두었습니다.

## 폴더 구조

```text
apps/            API 서버와 웹 화면
src/dart_agent/  수집, 검증, 검색, 질문 처리 핵심 코드
scripts/         수집·정제·적재·평가 실행 스크립트
tests/           단위·통합 테스트
benchmarks/      평가 문항
configs/         회사 별칭, 결산월, 업종 비슷한말, 수집 정책
infrastructure/  PostgreSQL 스키마
docs/            기능별 설명
tools/           사람 판정 검색 결과 채점
data/            수집 자료 (Git 제외)
```

## 한계

- 처음 보는 말투는 답하지 못하거나 되물을 수 있습니다.
- "왜 늘었어?" 같은 질문에는 원인이 아니라 관련 문장만 보여줄 수 있습니다.
- 새 공시는 자동으로 들어오지 않습니다. 수집과 적재 명령을 다시 실행해야 합니다.
- 2025년 재무자료가 없거나, 외화로 공시하거나, 계정 표기를 읽지 못한 92곳은 연간 수치를 조회할 수 없습니다.
- 증자·사채·자사주는 회사가 결정해 공시한 계획이며, 실제로 끝났는지는 확인하지 않습니다.
- 시세, 자사주 소각, 사채 잔액 자료는 없습니다.
- 공시 표는 규칙으로 고르므로 틀린 표를 보여줄 수 있습니다. 함께 나오는 원문 링크에서 확인하세요.

## 문서

- [재무 채팅](docs/FINANCIAL_CHAT.md)
- [재무제표 일괄 수집](docs/OPENDART_BATCH_FINANCIALS.md)
- [재무 표준화](docs/FINANCIAL_STANDARDIZATION.md) · [정합성 검증](docs/FINANCIAL_VALIDATION.md)
- [PostgreSQL 품질 기준](docs/POSTGRES_QUALITY_GATE.md)
- [공시 원문 검색](docs/FILING_RAG.md)
- [로컬 언어 모델](docs/LOCAL_LLM.md)

## 라이선스

코드는 [MIT License](LICENSE)를 따릅니다. 공시 자료의 이용 조건은 OpenDART와 공공데이터포털의 약관을 확인하세요.
