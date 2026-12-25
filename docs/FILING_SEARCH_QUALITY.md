# 사업보고서 검색 품질 평가 체계

## 목적

공시 색인 검색 결과가 질문과 관련된 근거 문단을 얼마나 잘 찾는지 **로컬에서 수치화**합니다. 수집·DB·Ollama·외부 네트워크 호출이 없습니다.

- `lexical`: 현재 `filing_rag.search_chunks`의 문단·섹션 토큰 검색.
- `section_aware`: 종합분석 Agent가 쓰는 `qualitative_synthesis.rank_topic_evidence`의 주제별 섹션 우선 검색.
- 같은 질문·동일한 사업보고서·동일한 Top-K를 기준으로 두 검색 방법을 비교합니다.

## 1회 실행 (프로젝트 루트의 PowerShell)

```powershell
python -m pytest -q
python scripts/evaluation/evaluate_filing_search.py --review-out data/evaluation/filing_search_review.csv
```

위 두 명령은 **전체 단위 테스트 → 색인 2개에 대한 12문항 평가 → Markdown·JSON 보고서 생성**까지 실행합니다.

- `data/reports/filing_search_quality/evaluation.md`: 검색 성능 표 및 실패·순위 하락 사례.
- `data/reports/filing_search_quality/evaluation.json`: 문항별 점수·검색된 문단·분류 정보.
- `data/evaluation/filing_search_review.csv`: 검색 결과를 직접 판정할 때 사용할 CSV. 이미 있으면 덮어쓰지 않으므로 `--review-out`을 빼고 실행합니다.

별도로 검색 품질만 다시 측정:

```powershell
python scripts/evaluation/evaluate_filing_search.py
```

상위 3문단 기준 평가:

```powershell
python scripts/evaluation/evaluate_filing_search.py --top-k 3
```

## 평가 지표

| 지표 | 정의 | 초기 데이터에서 계산 가능 여부 |
|---|---|---|
| Hit@K | Top-K에 확인된 양성 정답이 하나 이상 있는 질문 비율 | 가능 |
| MRR@K | 첫 양성 정답 순위의 역수 평균 | 가능 |
| Known-positive Recall@K | 사전 등록된 양성 문단 중 Top-K에 등장한 비율, 질문별 평균 | 가능 |
| Precision@K | 실제로 관련된 Top-K 문단 수 / K | **사람이 결과 전체를 판정한 질문만 가능** |

초기 정답 파일 `benchmarks/filing_search_seed.json`에는 실제 검색 로그로 확인한 삼성전자·SK하이닉스의 **양성 문단 12건**만 등록돼 있습니다. 유사한 다른 문단이 자동으로 오답이라는 뜻이 아닙니다. 따라서 초기 `Precision@K`는 **미평가**로 표시합니다. 인용한 문단의 존재 및 색인 해시를 검증하며, 위치나 앵커가 어긋나면 평가를 중단합니다. 초기 결과를 전체 기업의 품질로 일반화할 수 없습니다.

## 사람이 정밀도(Precision@K)를 판정하는 방법

1. `data/evaluation/filing_search_review.csv`를 Excel에서 엽니다.
2. 각 행의 `question`과 `excerpt`를 비교하여 `relevant` 열에 **1(관련) 또는 0(무관)**을 입력합니다. 미검토 행은 빈칸으로 둡니다.
3. 기존 CSV를 저장한 후 다음을 실행합니다.

```powershell
python scripts/evaluation/evaluate_filing_search.py --judgments data/evaluation/filing_search_review.csv
```

모든 검색 결과가 판정된 문항에 대해서만 `Precision@K` 평균이 산출됩니다. 미판정 문단은 0점 처리하지 않습니다. 검토 CSV의 순위·청크 ID가 현재 색인과 달라졌다면 결과를 거부합니다. 다른 `--top-k` 또는 검색 알고리즘을 사용했다면 **검토 CSV를 새로 생성·검토**해야 합니다.

`--review-out`으로 새 판정 파일 생성 (기존 파일을 덮어쓰지 않음):

```powershell
python scripts/evaluation/evaluate_filing_search.py --top-k 3 --review-out data/evaluation/review_top3.csv
```

## 새 기업·질문 평가 데이터 추가

`benchmarks/filing_search_seed.json`의 `cases`에 질문 ID, 기업코드·종목코드·공시 접수번호, 연도, 주제(`business`/`risk`), 실제 관련 문단의 `file_name`·`paragraph_no`·원문 `anchor`를 추가하세요. **정답 문단을 질문만으로 자동 생성하면 평가가 자기충족적이므로 사람이 확인해야 합니다.**

실제 공시 색인이 없거나 원문 ZIP, 문단 해시, 정답 앵커가 맞지 않으면 평가가 실패합니다. 보고서가 만들어지지 않은 경우 색인을 다시 수집한 후 확인하세요.

## 평가에서 검증하지 않는 것

- 생성형 AI의 자유 서술 사실성, 투자 판단, 정정공시 반영 여부
- 사업보고서 전체 문단의 완전한 정답 목록
- 두 기업 이외의 검색 성능이나 실제 프로덕션 검색 속도

수집 기업을 확대하기 전 이 벤치마크를 기준선으로 유지하고, 이후 기업별로 사람이 판정한 질문 세트를 추가해 성능 변화를 비교합니다.
