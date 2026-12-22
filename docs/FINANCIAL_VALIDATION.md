# 재무지표 정합성 검증

## 목적

`standardized_financials`의 지표가 원본 정제본과 같은 기업·사업연도·접수번호·연결/별도 기준에 속하는지 확인.

## 검사 항목

- 기업 고유번호, 종목코드, 사업연도, 보고서 코드, CFS/OFS 일치
- 통화(KRW), 공시 접수번호 및 원본 버전 일관성
- 표준 지표 중복 및 미등록 지표 탐지
- 표준 금액과 전체 재무제표 금액 일치
- `row_sha256`를 통한 원본 행 연결
- 현재 계정 매핑 규칙과 저장된 표준화 결과 일치
- 당기 기간 표기(`thstrm_nm`) 일관성
- 자산총계 = 부채총계 + 자본총계 (원 단위, 차이 0 기준)
- RAW JSON 파일 존재 및 SHA-256 해시 일치
- 누락 지표: 경고, 계정 매핑 충돌: 오류

## 실행

```powershell
python scripts/processing/validate_financials.py --year 2025 --stock-codes 005930 066570 000660
```

원본 JSON 파일을 보유하지 않은 이관 환경에 한하여 해시 검사 생략:

```powershell
python scripts/processing/validate_financials.py --year 2025 --stock-codes 005930 --skip-raw-check
```

## 결과

- 보고서: `data/manifests/financial_validation/{연도}/11011/{corp_code}/{CFS|OFS}.json`
- `pass`: 오류·경고 없음
- `warning`: 누락 등 확인 필요, 명령 정상 종료
- `fail`: 정합성 오류, 명령 종료 코드 1

## 제한 사항

- 현재 검증 대상: 연간 사업보고서(`11011`), KRW, 핵심 재무지표 9개
- `thstrm_nm`의 **기간 표기 일관성**만 검증하며, 실제 회계 시작일·종료일은 확인하지 않음
- 현금흐름의 기초·기말 현금 조정 항목은 검증 범위 밖
- 공식 공시 원문과 실제 숫자를 독립 대조하는 감사 절차는 별도 필요
- 검사 결과는 오류 진단용이며 검증 통과 여부만으로 완전한 회계 정확성을 보장하지 않음
- RAW·STAGING·CURATED의 CSV는 읽기만 하며 변경하지 않음
