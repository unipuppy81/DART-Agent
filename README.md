# DART-Agent

LLM 기반 국내 기업 공시 및 재무 분석 시스템

## 현재 구현 범위

- OpenDART 기업 목록 및 주요 재무계정 수집
- 전체 재무제표(CFS/OFS) 수집·정제
- 연간 핵심 재무지표 9개 표준화
- 원본/중간/정제 데이터와 수집 이력 분리

## 개발 환경

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

`.env`의 `OPENDART_API_KEY`에 개인 인증키 설정. `.env`와 `data/`의 수집 파일은 Git에 등록하지 않음.

## 실행

프로젝트 루트에서 실행.

```powershell
python scripts/ingestion/collect_major_accounts.py --year 2025 --stock-codes 005930 066570 000660
python scripts/ingestion/collect_full_financials.py --year 2025 --stock-codes 005930 066570 000660
python scripts/processing/standardize_financials.py --year 2025 --stock-codes 005930 066570 000660
python -m pytest -q
```

기존 `dart-ingest` 명령은 유지.

## 폴더 구성

- `src/dart_agent/`: 재사용 가능한 클라이언트·수집·정제·재무 로직
- `scripts/`: 수집·정제 작업의 실행 진입점
- `tests/`: 단위·통합 테스트
- `data/`: RAW/STAGING/CURATED/manifest 저장
- `docs/`: 기능 및 구조 문서

상세 구조 및 로컬 전환 방법: [docs/PROJECT_STRUCTURE.md](docs/PROJECT_STRUCTURE.md)
