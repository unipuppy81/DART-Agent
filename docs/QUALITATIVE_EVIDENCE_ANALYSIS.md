# 사업보고서 검색 품질 및 근거 기반 종합분석 개선

## 변경 범위

1. **공시 원문 재랭킹**: 전체 원문 색인에서 `II. 사업의 내용 / 사업의 개요·주요 제품` 및 `위험관리` 등 관련 절을 먼저 선택합니다. 회사 연혁이나 자금조달 문단을 사업구조 설명으로 잘못 쓰는 일을 줄입니다.
2. **원문 인용구 검증**: 모델이 작성한 새로운 정성적 서술을 바로 사용하지 않습니다. 보고서의 정성 확인 문장은 원문 발췌 속 정확한 문자열만 인용하고 근거 ID·URL과 연결합니다.
3. **선택적 Qwen3 인용**: 모델은 최대 8개 근거에서 인용구만 추출합니다. 출처 문단에 없는 구절이면 결과를 버리고 결정적 인용 방식으로 복귀합니다. 자유로운 투자 판단이나 위험 등급은 생성하지 않습니다.
4. **기업 간 정성 비교**: 선택한 공시 문단에 나타난 사업·위험 관련 용어를 두 기업별로 표시합니다. 서로 다른 표현이 나왔다고 위험도가 높고 낮음을 판정하지 않습니다.
5. **추적·검증**: 공시 ZIP 해시, 색인 해시, 개별 문단 ID·본문 일치 여부, 인용 부분 문자열 및 근거 ID를 재검증합니다. 결과 JSON의 `audit`에 검증 건수와 실패 건수를 기록합니다.
6. **제한적 원문 색인 확대**: DB의 PASS 대상만 선택하고 API 호출은 명시적으로 허용했을 때만 진행합니다. 기본 10종목, 최대 50종목. 손상된 색인은 건너뛰지 않고 재다운로드 대상으로 표시합니다.

## 기존 환경에 한 번에 적용

압축파일의 폴더 구조를 **`C:\Projects\DART-Agent`**에 그대로 압축 해제하세요. 이미 설치된 종합 분석 Agent가 있어야 합니다. 기존 설치 스크립트를 다시 실행할 필요가 없습니다. `data/`와 PostgreSQL을 변경하는 파일은 패치에 없습니다.

이미 활성화된 **VS Code PowerShell 터미널 하나**에서 실행합니다.

```powershell
python tools/verify_integrated_analysis.py
```

위 **명령 한 번**으로 다음을 수행합니다.

- `python -m pytest -q tests/unit` 전체 실행
- 삼성전자와 SK하이닉스 2025년 PASS 재무분석 및 공시 원문 검색 실행
- 근거 인용 수 및 출처 일치 여부 확인
- `data/reports/integrated_analysis/verified_comparison.md` 생성
- `data/reports/integrated_analysis/verified_comparison.json` 생성

기존에 수집한 두 종목의 사업보고서 색인을 사용하므로 자동 다운로드하지 않습니다. Qwen3 호출 없이 먼저 기능을 테스트합니다.

### Qwen3 직접 인용 선택 확인 (선택)

```powershell
python scripts/agent/run_integrated_analysis.py "삼성전자와 SK하이닉스 2025년 사업구조 위험요인 종합 비교" --mode rules --narrative local --output data/reports/integrated_analysis/qwen_quotes.md
```

- **`--mode local`**: Qwen3가 사용할 *근거 문단 ID* 선택 (기존 기능)
- **`--narrative local`**: Qwen3가 근거에서 *정확한 인용구* 선택 (신규 기능)
- 모델이 잘못된 인용구를 만들거나 연결에 실패하면 결정적 인용 방식으로 복귀합니다.
- 두 모드는 서로 독립적이며, 동시에 사용하면 모델 호출이 최대 2회 발생할 수 있습니다. 빠른 검증에는 기본 모드를 권장합니다.

웹 채팅의 `종합 분석 Agent` 모드도 변경된 정성 확인 사항·비교·검증 결과를 자동 표시합니다. 웹 API는 `narrative_mode: "extractive" | "local"`을 지원하지만, 기존 화면은 안전한 `extractive`를 기본으로 사용합니다.

### 원문 색인 대상 확대 (선택)

먼저 다운로드 없이 목록만 확인합니다.

```powershell
python scripts/ingestion/batch_collect_filing_documents.py --limit 10
```

그 후 명시적으로 실행할 경우에만 OpenDART API를 호출합니다.

```powershell
python scripts/ingestion/batch_collect_filing_documents.py --limit 10 --execute
```

- 한 번에 최대 50종목; 1회 호출 사이 기본 1.5초 간격.
- **PASS 데이터 + 접수번호 1개로 확정된 기업만** 수집합니다.
- 이미 저장된 정상 원문 색인은 재사용합니다. 실행할 때마다 남은 종목부터 선택합니다.
- `--execute`가 없다면 API 키를 사용하지 않고 다운로드도 하지 않습니다.
- OpenDART 호출 제한에 도달하면 즉시 중단합니다. 대상 기업 전체 수집을 한 번에 실행하지 않습니다.
- 원문 파일은 `data/raw/disclosure_documents/`, 문단 색인은 `data/curated/disclosure_chunks/` 등에 저장되며, 프로젝트의 `data/.gitignore`에 의해 Git 제외됩니다.

## 분석 결과의 의미와 제한

- `정량 재무분석`: 기존 PostgreSQL의 PASS만 사용하고 Python 코드로 계산합니다.
- `사업구조·위험요인`: 원문 **발췌** 및 그 위치를 표시하며 위험도 우열이나 투자 조언을 생성하지 않습니다.
- `공통 표현`: **선택된 발췌 문단**에서 양쪽에 모두 실제로 나타난 단어입니다. 기업 전체의 사업이나 위험을 대표하는 통계가 아닙니다.
- Qwen3 인용은 **정확한 문자 일치 검증**이지 문장 의미의 독립적인 진실성 판단이 아닙니다.
- 최신 정정공시, 사업보고서의 개정 여부 및 표 내부 수치 분석은 자동으로 확인되지 않습니다.
- 데이터베이스와 금융 품질 상태의 값을 변경하지 않습니다.
- 현재 로컬 웹 서버는 운영 환경 인증·감사로그가 없어 외부 인터넷에 공개하면 안 됩니다.
