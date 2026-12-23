# 종목 분석 가능 현황 — 웹 첫 화면

2025년 사업보고서, 기준일 2026-12-21, `dart.financial_quality.status = 'pass'`에 기반한 **종목별** 분류입니다.

- **분석 가능**: 연결(CFS)과 별도(OFS) 모두 PASS
- **부분 분석 가능**: 한 기준만 PASS
- **분석 불가**: 두 기준 모두 PASS 아님

기존 확인치: 1,954 / 458 / 148종목, 총 2,560종목. 화면은 이 숫자를 코드에 고정하지 않고 데이터베이스에서 조회합니다.

## 설치

1. ZIP 내부의 폴더를 `C:\Projects\DART-Agent`로 복사합니다.
2. 웹 서버 종료(`Ctrl+C`).
3. 동일한 VS Code PowerShell 터미널에서 실행:

```powershell
python tools/install_company_catalog.py
python -m pytest -q tests/unit
python scripts/agent/serve_financial_chat.py
```

4. 브라우저에서 `http://127.0.0.1:8000` 새로고침.

`apps/api/financial_app.py`만 **추가 코드 형태로** 수정하며, 백업 `financial_app.py.bak_company_catalog`를 남깁니다. 기존 채팅 기능을 삭제하지 않습니다. 재실행해도 중복 설치되지 않습니다.

## 화면

- 최초 화면 상단: 분석 가능·부분 가능·불가 종목 수, 클릭 시 상태 필터.
- 기업명/종목코드/공시회사코드 검색(서버 검색, 부분 일치), 한 페이지 20개.
- 종목별 CFS/OFS PASS 상태 표기.
- `질문에 넣기`를 선택하면 기존 질문 입력창에 종목명·연도·가능한 재무기준의 기본 질문을 채웁니다. 자동 조회는 하지 않습니다.
- `GET /api/v1/company-catalog?search=삼성&category=full&page=1`는 2025년 데이터의 종목 목록·합계·필터 결과를 반환합니다.

## 범위/제한

- **PASS는 모든 재무지표 존재를 보장하지 않습니다.** 특정 지표의 조회 가능 여부는 실제 재무분석 단계에서 확인합니다.
- 최초 기준일/연도는 현재 적재·검증된 `2026-12-21` / `2025`로 고정합니다. 다른 사업연도 데이터의 상태를 혼합하지 않습니다.
- DB는 읽기 전용이며 인덱스나 데이터 변경이 없습니다.
- DB 연결 환경변수 `DART_DATABASE_URL`이 웹 서버 터미널에 설정되어 있어야 합니다.
- 웹 서버는 로컬 전용(`127.0.0.1`)으로 유지합니다.
