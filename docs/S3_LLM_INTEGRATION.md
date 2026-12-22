> **현재 기본 모드는 로컬 Ollama입니다.** 최신 설정은 [S3_LOCAL_LLM.md](S3_LOCAL_LLM.md)를 참고하세요. 아래 문서는 선택적 OpenAI API 호환 모드에 대한 초기 기록입니다.

# S3: LLM 질문 해석 연동 (기존 SQL MVP 확장)

## 범위

- LLM은 한국어 질문을 구조화된 질의 조건(`intent`, `companies`, `year`, `financial_basis`, `metrics`)으로만 변환합니다.
- LLM이 임의 SQL, 계산값, 답변 숫자, 원문 링크를 만들지 않습니다.
- 생성된 조건을 로컬 기업 목록과 지표 허용 목록, 질문에 나온 연도·재무기준·기업명과 대조합니다.
- 기존 PostgreSQL `dart.financial_queryable_metrics` View에서 읽기 전용으로 조회합니다.
- 금액 출력·출처 링크·비율 계산은 기존 결정적 코드가 수행합니다.
- 기본 `rules` 모드는 LLM 비용 없이 기존 그대로 작동합니다.
- `llm` 모드는 OpenAI API로 질문 원문을 전송하고 사용량에 따라 요금이 발생할 수 있습니다.

## 적용

ZIP을 프로젝트 루트에 압축 해제합니다. 기존 S3 MVP 파일 3개가 교체되며, 기존 수집 데이터와 DB는 변경하지 않습니다.

- `src/dart_agent/agent/llm_financial.py`: 신규 구조화 해석기
- `src/dart_agent/agent/financial_query.py`: 이미 검증된 요청을 받도록 선택적 인자 추가
- `scripts/agent/ask_financials.py`: `--mode llm` 지원
- `apps/api/financial_app.py`: `mode=llm` 지원 및 로컬 화면 체크박스
- `tests/unit/test_s3_llm_financial.py`: 단위 테스트

`requests`는 프로젝트의 기존 의존성입니다. 별도 LLM SDK 설치 없이 HTTPS Responses API를 사용합니다.

## PowerShell 실행

기존 DB 환경변수가 설정된 **같은 터미널**에서 다음 명령을 실행하세요.

```powershell
# API 키는 사용자 PC에서 입력. 채팅, Git에 키를 공유하지 않습니다.
$secureKey = Read-Host "OpenAI API Key" -AsSecureString
$env:OPENAI_API_KEY = [System.Net.NetworkCredential]::new("", $secureKey).Password
Remove-Variable secureKey

# LLM 질문 해석 + 품질 게이트 SQL 조회
python scripts/agent/ask_financials.py "삼성전자 2025년 연결 영업에서 벌어들인 이익은?" --mode llm

# 기존 규칙 기반 조회는 그대로 지원
python scripts/agent/ask_financials.py "삼성전자 2025년 연결 영업이익" --mode rules
```

기본 모델은 `gpt-6-luna`입니다. 필요하면 `$env:DART_LLM_MODEL = "gpt-6-luna"` 또는 CLI의 `--model`로 변경할 수 있습니다. 모델 접근권한은 OpenAI 프로젝트별로 다를 수 있습니다.

로컬 웹 UI를 사용한다면 기존 실행 명령으로 접속한 후 **'LLM 질문 해석 사용'**을 선택하세요.

```powershell
python -m uvicorn apps.api.financial_app:app --host 127.0.0.1 --port 8000
```

## 테스트

```powershell
python -m pytest tests/unit/test_s3_financial_query.py tests/unit/test_s3_llm_financial.py -q
```

## 운영 제한

- 한 번에 최대 2개 회사, 1개 사업연도, 연결 **또는** 별도 연간 재무제표만 지원합니다.
- 다른 연도·재무기준·기업 선택, 계정명 추가/누락은 서버 검증에서 차단합니다.
- `fail`, `no_data`, 미승인 `warning`은 기존 DB View에서 제외됩니다.
- 모델 응답이 실패하거나 해석이 모호하면 자동 추측하지 않고 오류를 표시합니다.
- 외부 LLM에 DB 내용과 인증정보는 전송하지 않으며 질문 원문만 전달합니다.
- 공시본문 해석, 다년도 추세, 투자 판단, 자유 SQL은 지원하지 않습니다.

## 아직 수행하지 않은 검증

- 실제 OpenAI API의 유효한 사용자 키로 원격 호출한 통합 테스트
- 사용자 컴퓨터의 실제 PostgreSQL에서 이 버전의 자연어 해석–SQL 전체 경로 테스트
- 다양한 질의 표현에 대한 정확도/지연/호출 비용 평가
