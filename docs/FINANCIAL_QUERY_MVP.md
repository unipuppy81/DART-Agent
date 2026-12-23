# 재무 질의 한국어 재무 질의 MVP (B0 기준선)

## 범위

- 2025년 정형 재무지표 / 연간 보고서 `11011` / CFS·OFS 중 하나를 조회합니다.
- 1~2개 기업 검색: 기업명 또는 6자리 종목코드를 입력합니다.
- 9개 표준 재무지표와 영업이익률·순이익률을 지원합니다. 비율은 `Decimal`로 계산합니다.
- SQL은 `dart.financial_queryable_metrics` View에 대한 **고정 템플릿+바인딩 인자**만 사용합니다.
- `fail`, `no_data`, 미승인 `warning`은 조회하지 않습니다.
- 출처: OpenDART 접수번호, 공시 링크, 원본 행/응답 SHA-256을 응답 데이터로 제공합니다.
- 전년도 비교, 다년도 추세, 공시 본문 RAG, 자유 SQL, LLM 기반 질문 해석은 아직 구현하지 않았습니다.

## 설치

압축을 프로젝트 최상위 경로에 해제하고 `.venv` 활성화 후:

```powershell
pip install "psycopg[binary]>=3.2,<4"
# 웹 인터페이스 사용 시에만:
pip install "fastapi>=0.115,<1" "uvicorn>=0.30,<1"
```

현재 PowerShell 창에서 앞서 설정한 `DART_DATABASE_URL`을 그대로 사용합니다. 새 창을 열었다면 재설정해야 합니다. 비밀번호를 코드·Git·채팅에 기록하지 않습니다.

## 터미널 질의

```powershell
python scripts/agent/ask_financials.py "삼성전자 2025년 연결 매출액과 영업이익"
python scripts/agent/ask_financials.py "삼성전자와 SK하이닉스 2025년 연결 영업이익률 비교"
python scripts/agent/ask_financials.py "005930 2025년 별도 당기순이익"
```

## 간단 웹 UI

```powershell
python -m uvicorn apps.api.financial_app:app --host 127.0.0.1 --port 8000
```

웹 브라우저에서 `http://127.0.0.1:8000`을 열어 질문합니다.
API: `POST /api/v1/financial-ask`, 본문 `{"question":"삼성전자 2025년 연결 매출액"}`.

**주의:** 기본 `postgres` 슈퍼유저 연결은 개발용입니다. 서비스 공개 전에는 조회 View에만 SELECT를 부여한 전용 읽기 전용 DB 계정을 만들어야 합니다. `127.0.0.1`에서만 실행하고 외부 공개하지 마세요.

## 검증

```powershell
python -m pytest tests/unit/test_financial_query.py -q
```

실제 DB 연동은 사용자의 로컬 PostgreSQL에서 직접 확인해야 합니다. 데이터 원본·DB에 대한 수정 명령은 없습니다.

## 처리 원칙

- 연도 생략 시 기본 사업연도 2025년, 재무기준 생략 시 연결(CFS)을 **명시적으로 안내**합니다.
- 연결(CFS)이 없다고 별도(OFS)로 자동 대체하지 않습니다.
- 비교 대상은 같은 연도·재무기준·KRW로 한정합니다.
- 동명 기업, 다년도·혼합 기준 요청, 지표 미지원은 조회를 중단하거나 명확히 알립니다.
- 비율 계산 시 동일한 공시접수번호와 원본 해시가 확인되어야 하며, 매출액이 0원이면 계산하지 않습니다.
- **현재는 규칙 기반 자연어 파서입니다. 외부 LLM API 호출은 하지 않습니다.**
