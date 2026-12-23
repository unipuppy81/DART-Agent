# 로컬 DART 재무 채팅

기존 CLI 질의 로직을 재사용하는 FastAPI 웹 UI입니다. 로컬 PC에서만 접속할 수 있도록 `127.0.0.1:8000`에 바인딩합니다.

## 설치와 실행 (VS Code PowerShell 터미널 하나)

기존 `(.venv)` 환경에서 프로젝트 루트(`C:\Projects\DART-Agent`) 기준:

```powershell
python -m pip install "fastapi>=0.110,<1" "uvicorn>=0.29,<1" "psycopg[binary]>=3.2,<4"
python scripts/agent/check_local_llm.py
python scripts/agent/serve_financial_chat.py
```

브라우저에서 `http://127.0.0.1:8000`을 엽니다. 서버를 종료하려면 **Ctrl+C**를 누릅니다.

`DART_DATABASE_URL`은 현재 터미널 환경변수 또는 프로젝트 루트 `.env`에 미리 설정해야 합니다. 비밀번호를 코드나 Git에 올리지 마세요.

## 범위

- 기본 모드: Ollama `qwen3:4b-instruct` (로컬 설치 필요)
- 대체 모드: 규칙 기반 해석
- 재무 데이터: 2025년, 기준일 `20261221`, CFS/OFS, 최대 5개 기업
- PostgreSQL의 검증된 재무지표만 조회. 웹 응답에서는 `quality_status == "pass"`인 수치만 통과시킵니다.
- 평가 당시 PASS 4,366개는 **작업/재무제표 단위**이고, 실제 지표 행 수와 다릅니다.
- 품질 상태 `warning`, `fail`, `no_data`는 지표 조회에서 제외.
- 자유 SQL, 증권 시세, 재무 예측, 거래 추천 지원 안 함.
- 채팅 화면은 질문과 답을 보여주지만 **문맥 저장이나 멀티턴 이해는 지원하지 않음**.

## 간단한 진단

```powershell
python -m pytest -q tests/unit/test_financial_chat_web.py
```

페이지를 열 수 없으면 터미널의 서버 오류, 8000 포트 충돌, `DART_DATABASE_URL` 및 Ollama 실행 상태를 점검하세요.
