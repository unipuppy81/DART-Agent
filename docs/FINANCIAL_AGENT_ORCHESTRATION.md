# 재무분석 Agent: 사용 및 제한

## 작동 경로

1. 입력에서 공식 회사명/종목코드, 연도, 연결/별도를 검증하여 확정한다.
2. 질문에 수익성·재무건전성·현금흐름이 명시되면 규칙으로 분석 관점을 선택한다.
3. 명시되지 않은 포괄적 질문은 로컬 Ollama에 **분석 관점 3종만** 제안하도록 한다. 오류/무효 응답이면 전체 분석 관점으로 복귀한다.
4. 기존 `financial_analysis.analyze_financials` 도구를 **한 번** 실행한다. 기업은 최대 두 곳, 단일 사업연도만 허용한다.
5. PASS 사실만 계산·비교한다. 결측·출처 불일치·분모 0은 계산하지 않는다.
6. 계산된 수치와 공시 URL만으로 정량 보고서를 만든다. 모델이 금액·결론을 직접 생성하지 않는다.

## 적용

1. ZIP 전체를 `C:\Projects\DART-Agent`에 압축 해제한다.
2. 기존 웹 서버를 종료한다.
3. 단일 VS Code PowerShell 터미널에서 아래를 실행한다.

```powershell
python tools/install_analysis_agent.py
python -m pytest -q tests/unit
python scripts/agent/serve_financial_chat.py
```

웹 화면의 질문 해석 드롭다운에서 **재무분석 Agent**를 선택한다.

별도 CLI 확인:

```powershell
python scripts/agent/run_analysis_agent.py "삼성전자와 SK하이닉스 2025년 연결 수익성과 재무건전성 비교"
```

Markdown 보고서 저장:

```powershell
python scripts/agent/run_analysis_agent.py "삼성전자와 SK하이닉스 2025년 수익성 재무건전성 비교" --output data/reports/financial_agent/company_comparison.md
```

## 제한

- DB 연결: 기존 `DART_DATABASE_URL`. 서버와 CLI 모두 읽기 전용.
- 기존 웹 모드와 문맥 질문은 유지한다. **분석 모드가 반환한 결과는 현재 후속 질문 문맥에 저장하지 않는다.**
- 장기 추세·분기·주가·거래 추천·RAG 공시 본문 분석은 미구현.
- 비율 격차는 **퍼센트포인트(%p)**. 부채비율이 높다는 이유만으로 기업 위험 판정을 하지 않는다.
- 웹 서버는 개발용 로컬 실행만 권장한다. 인증·접근제어·감사로그 없이 공개 배포하지 않는다.
- 스키마 검증 실패나 모델 연결 장애 시 분석 관점 전체로 안전하게 복귀한다.
