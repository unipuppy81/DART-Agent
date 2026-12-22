# 프로젝트 구조 및 전환 가이드

## 디렉터리 책임

```text
DART-Agent/
├── scripts/
│   ├── ingestion/
│   │   ├── collect_major_accounts.py
│   │   └── collect_full_financials.py
│   └── processing/
│       └── standardize_financials.py
├── src/dart_agent/
│   ├── clients/               # OpenDART API 연결
│   ├── core/                  # 공통 해시 처리
│   ├── ingestion/             # 수집·캐시·실행 흐름
│   ├── processing/            # 기업 목록·재무정보 파싱과 정제
│   ├── financial/             # 계정 매핑·표준화
│   └── storage/               # 원본·CSV·manifest 저장
├── tests/
│   ├── unit/
│   └── integration/
├── data/                      # 기존 로컬 데이터 유지
├── docs/
└── pyproject.toml
```

향후 RAG, Agent, API, 평가 기능은 구현 시 `src/`, `apps/`, `configs/`, `infrastructure/`에 역할에 맞게 추가. 빈 폴더는 미리 만들지 않음.

## 로컬 전환

기존 `src/`, `scripts/`, `tests/`에 직접 작성한 변경사항이 없는지 확인하고 전환.

1. 작업 중인 VS Code 터미널에서 `DART-Agent` 루트 위치 확인
2. `src/`, `scripts/`, `tests/` 세 폴더를 **별도 백업 위치로 복사**
3. 기존 세 폴더를 이름 변경한 후 압축 파일의 새 폴더를 프로젝트 루트에 배치
4. `docs/`, `README.md`, `pyproject.toml`, `.env.example` 교체
5. 기존 `.env`, `.venv`, `.git`, `data/`는 유지
6. `python -m pip install -e ".[dev]"` 후 `python -m pytest -q` 실행
7. 실행 경로 확인 후 기존 백업 폴더 정리

사용자 데이터·인증키·Git 이력은 아카이브에 포함하지 않음.

## 경로 변경

| 이전 | 변경 |
|---|---|
| `scripts/collect_and_clean_opendart.py` | `scripts/ingestion/collect_major_accounts.py` |
| `scripts/data_processing/collect_full_financials.py` | `scripts/ingestion/collect_full_financials.py` |
| `scripts/data_processing/standardize_financials.py` | `scripts/processing/standardize_financials.py` |
| `src/dart_agent/api.py` | `src/dart_agent/clients/opendart.py` |
| `src/dart_agent/cli.py` | `src/dart_agent/ingestion/major_accounts.py` + `ingestion/companies.py` |
| `src/dart_agent/full_financial_cli.py` | `src/dart_agent/ingestion/full_financials.py` |
| `src/dart_agent/processing.py` | `src/dart_agent/processing/` 하위 모듈 |
| `src/dart_agent/full_financials.py` | `src/dart_agent/processing/full_financials.py` |
| `src/dart_agent/storage.py` | `src/dart_agent/storage/files.py` |
| `src/dart_agent/financial/standardization_cli.py` | `src/dart_agent/financial/standardization_job.py` |

기존 생성 데이터 경로는 변경하지 않음.

## 구조 원칙

- API 연동, 검증, 표준화, 저장 로직은 `src/`에서 관리
- 명령행 실행 진입점은 `scripts/`에서 관리
- 장기 운영 배치에서도 동일 로직을 재사용
- 공통 기능은 실제로 공유될 때만 `core/`에 추가
- 모든 코드 주석과 docstring은 짧은 한국어로 작성
