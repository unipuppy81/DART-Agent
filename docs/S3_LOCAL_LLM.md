# S3 — Ollama 로컬 LLM 질문 해석

## 목적

기존 S3 재무 질의 MVP의 기본 질문 해석기를 **로컬 Ollama 모델**로 전환합니다.

- LLM: 한국어 질문을 `intent`, `companies`, `year`, `financial_basis`, `metrics`로 구조화
- DART-Agent: 스키마·기업·계정·연도·재무기준을 재검증하고 허용 SQL만 실행
- PostgreSQL: `dart.financial_queryable_metrics` View에서 조회 허용된 지표만 반환
- 답변: 기존 결정적 코드가 금액·비율·출처를 생성
- `fail`, `no_data`, 미승인 `warning` 자료는 LLM 조회에서 제외
- 질문·DB 자료를 외부 모델 API로 전송하지 않음 (로컬 Ollama 모드)
- 외부 OpenAI API 모드는 기존 호환을 위해 `--mode openai`로 별도 보존

## 코드 적용

ZIP 내부의 폴더 구조를 유지하면서 **DART-Agent 프로젝트 최상위 폴더**에 덮어씁니다.

| 파일 | 목적 |
| --- | --- |
| `src/dart_agent/agent/local_llm_financial.py` | Ollama 통신·로컬 모델 확인·기존 DSL 검증 연결 |
| `scripts/agent/check_local_llm.py` | DB 없이 로컬 모델 연결 상태 확인 |
| `scripts/agent/ask_financials.py` | 기본 모드를 로컬로 변경 (`llm`도 로컬 별칭) |
| `apps/api/financial_app.py` | 웹 질문 해석 기본값 로컬로 변경 |
| `tests/unit/test_s3_local_llm_financial.py` | 모의 서버 기반 로컬 연동·차단 테스트 |
| `docs/S3_LOCAL_LLM.md` | 설치 및 사용 설명 |

기존 수집·정제·표준화·검증 데이터 및 PostgreSQL 스키마는 변경하지 않습니다.

## 1. Ollama 설치 (Windows)

1. [Ollama Windows 공식 다운로드](https://ollama.com/download/windows)에서 설치합니다.
2. Ollama 앱을 실행합니다. 기본 로컬 API 주소는 `http://127.0.0.1:11434`입니다.
3. PowerShell에서 모델을 다운로드합니다.

```powershell
ollama pull qwen3:4b-instruct
ollama list
```

기본 모델 `qwen3:4b-instruct`의 다운로드 크기는 약 **2.5GB**입니다. 실제 메모리 요구량·추론 속도는 PC 구성에 따라 다릅니다. 로컬 GPU가 없어도 CPU로 실행할 수 있으나 느릴 수 있습니다.

## 2. 연결 상태 확인

가상환경이 활성화된 프로젝트 루트에서:

```powershell
python scripts/agent/check_local_llm.py
```

`[PASS] Ollama 연결`, `[PASS] 로컬 모델 설치`가 출력되어야 합니다. 이 검사는 모델 설치 상태만 확인하며 실제 질문의 답변 품질을 보증하지 않습니다.

오류 발생 시:

- `Ollama 서버에 연결할 수 없습니다`: Ollama 앱 실행 또는 포트 확인
- `로컬 모델 ... 설치되지 않았습니다`: `ollama pull qwen3:4b-instruct`
- 모델 응답이 완료되지 않음: 메모리, 응답 대기시간, Ollama 로그 확인

## 3. PostgreSQL 연결 및 질문 실행

새 PowerShell 터미널에서는 `.venv`와 `DART_DATABASE_URL`을 다시 설정해야 합니다.

```powershell
.\.venv\Scripts\Activate.ps1
$password = Read-Host "PostgreSQL 비밀번호" -AsSecureString
$plain = [System.Net.NetworkCredential]::new("", $password).Password
$encoded = [System.Uri]::EscapeDataString($plain)
$env:DART_DATABASE_URL = "postgresql://postgres:$encoded@localhost:5432/dart_agent"
Remove-Variable plain, password, encoded

python scripts/agent/ask_financials.py "삼성전자 2025년 연결 영업에서 벌어들인 이익은?" --mode local
```

`--mode local`이 기본값이므로 생략해도 됩니다. 기존 `--mode llm`도 **로컬** 모드로 처리합니다.

```powershell
# LLM 호출 없이 기존 규칙 기반 질의
python scripts/agent/ask_financials.py "삼성전자 2025년 연결 영업이익" --mode rules

# 기존 OpenAI API는 명시적으로 요청할 때만 사용
python scripts/agent/ask_financials.py "삼성전자 2025년 연결 영업이익" --mode openai
```

로컬 모드에서는 `OPENAI_API_KEY`가 필요하지 않고 외부 API 사용료도 없습니다.

## 4. 웹 화면

```powershell
python -m uvicorn apps.api.financial_app:app --host 127.0.0.1 --port 8000
```

`http://127.0.0.1:8000`에 접속하세요. 기본 체크된 **로컬 LLM** 해석 옵션을 해제하면 규칙 기반으로 조회합니다.

## 5. 다른 로컬 모델 사용

```powershell
ollama pull qwen3:1.7b
$env:DART_OLLAMA_MODEL = "qwen3:1.7b"
python scripts/agent/check_local_llm.py
```

`--model` 옵션으로 개별 실행에 한해서 다른 모델을 지정할 수 있습니다. 로컬 모델에서 스키마 출력의 정확도는 모델마다 달라질 수 있습니다. 공식 품질 평가는 별도로 필요합니다.

## 테스트

```powershell
python -m pytest tests/unit/test_s3_financial_query.py tests/unit/test_s3_llm_financial.py tests/unit/test_s3_local_llm_financial.py -q
```

## 제한 및 보안

- `DART_OLLAMA_URL` 설정이 가능하지만 `http`의 localhost/127.0.0.1/::1만 허용합니다. 외부 서버 접속은 차단합니다.
- 로컬 모델도 질문 해석에 실패할 수 있습니다. 해석 결과가 허용 조건과 불일치하면 SQL을 실행하지 않습니다.
- 모델이 SQL을 자유롭게 생성하지 않고 기존 허용된 조회 경로만 사용합니다.
- 숫자와 원문 링크는 모델이 생성하지 않습니다.
- S3 MVP 범위는 1개 사업연도, 최대 2개 기업, 연간 연결 또는 별도 기준입니다.
- 테스트는 모의 Ollama 응답으로 수행했습니다. 실제 사용 PC의 Ollama + PostgreSQL 통합 테스트는 별도 실행해야 합니다.
