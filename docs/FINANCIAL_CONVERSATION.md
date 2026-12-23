# 재무 채팅 문맥 유지

- 기존 `/api/v1/financial-ask` API 유지.
- 신규 `/api/v1/financial-chat` API가 성공한 조회 결과의 기업 코드, 사업연도, 연결/별도 기준을 서버 메모리에 보관.
- `그럼 영업이익은?`, `매출액은?` 같은 후속 질문에 생략 조건을 복원.
- 명시적 기업·연도·재무기준을 우선하며 모호한 신규 질문에 임의 적용하지 않음.
- 실제 조회는 기존 `answer_question` / `answer_with_local_llm`을 사용하고 `PassOnlyFinancialRepository`의 PASS 전용 정책을 계속 적용.
- `새 대화`를 누르면 브라우저의 세션 ID를 버림. 서버 저장 컨텍스트는 2시간 후 만료되며 최대 128개 보관.
- 브라우저 새로고침 또는 서버 재시작 시 대화 문맥 초기화. 채팅 원문·DB 암호는 세션에 저장하지 않음.
- 서버는 로컬 127.0.0.1 전용으로 사용. 외부 공개 시 세션 인증과 영구 기록 저장을 별도로 설계해야 함.

## 실행

```powershell
python -m pytest -q tests/unit
python scripts/agent/serve_financial_chat.py
```

웹에서 `삼성전자 2025년 연결 매출액은?`을 질문한 뒤 `그럼 영업이익은?`을 질문합니다.

## 변경 파일

- `src/dart_agent/agent/conversation_context.py` 신규
- `apps/api/financial_app.py` 수정
- `apps/web/index.html` 수정
- `tests/unit/test_conversation_context.py` 신규
