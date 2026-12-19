# NodeXR 실험 및 정량 평가 지침

이 문서는 고도화 작업의 필수 평가 기준이다. 실제 수치로 확인 가능한 변경은 Baseline과 Candidate를 모두 실행한다. 아래는 제안된 평가 방법과 연구 후보이며 신규 기술 도입 또는 개선 완료를 의미하지 않는다.

## 1. 공통 실험 프로토콜

1. 문제 재현: 실제 사용자 영향, 실패 예시, 현재 동작/병목을 수집한다.
2. 실험 등록: ID, 가설, 주 지표(1~2개), 가드레일, 개선 방향, 최소 허용 기준, 비교군, 표본 및 예산을 구현 전에 정한다. 절대 목표값은 pilot과 사용자 요구를 바탕으로 정하며 임의 수치를 성과로 적지 않는다.
3. Baseline 확보: 현재 작업 시작 SHA, 설정/모델, dataset version/hash, DB 초기 상태와 실행 명령을 보존한다. 이미 변경했다면 이전 commit을 격리 환경에서 실행한다. 예전 baseline은 조건이 동일한 경우만 재사용한다.
4. 동일 조건 비교: 동일 입력 순서/seed, 초기 DB, 장비, concurrency, 외부 API 조건에서 baseline/candidate를 비교한다. 워밍업 및 cold/warm cache를 분리한다. LLM 모델/온도/버전 및 retry 정책을 기록한다.
5. 실제 실행: 필요한 기능 테스트와 benchmark/replay를 실행한다. 성능 시험은 가급적 독립 반복 3회 이상(비용 제약 시 실제 횟수와 한계 표시), LLM 비결정성은 반복/분산을 확인한다. 작은 표본에서 p99나 유의성을 과장하지 않는다.
6. 분석: 전후 값, 표본 수, 실패율, 차이, 불확실성, subgroup, trade-off를 정리한다. 가능한 회의 단위 paired 비교 및 bootstrap CI 등을 사용한다. 결과가 나빠도 기록한다.
7. 채택: 사전 정의한 주 지표 및 가드레일로 채택/보류/기각한다. 회귀가 있으면 채택 이유와 보완책을 기록한다. 변경 조건이 다르면 직접 개선율을 주장하지 않는다.

검증 수준: L0(단위/mock), L1(offline 모델/검색), L2(실제 서버 replay/DB 통합), L3(실 API E2E/Unity·Quest), L4(동의받은 실사용자 평가). 결과마다 실제 수행한 수준을 기록하며 L4가 아닌 실험을 사용자 만족도나 실제 운영 성과로 과장하지 않는다.

## 2. 고도화 과제별 비교 실험

| 과제 | Baseline → Candidate 비교안 | 주 지표 | 가드레일 / 추가 지표 |
|---|---|---|---|
| NX-E01 발화 의도/trigger | 현행 LLM structured output·gating → 단순 경량 분류기 → LAYA 후보 | Macro-F1, trigger별 precision/recall | p95, LLM 호출/발화, abstain, 희소 trigger 누락 |
| NX-E02 Topic 배정 | 현행 cosine centroid/threshold 0.25(실행 설정 확인) → embedding retrieval + context reranking → LAYA reranker | pairwise F1, B-cubed F1 | topic 과분할/과병합, NEW topic recall, p95 |
| NX-E03 Topic Drift | 현재 drift 규칙 → 최근 window 및 유사도 변화 → 전환 지속성·순차적 clustering | 전환 event F1, 탐지 지연 | false alerts/hour, 복귀·짧은 반응 오류, p95 |
| NX-E04 모순 탐지 | 현행 Memory Guard → NLI → NLI + 시간/대상/조건/fact 상태 검증 | contradiction F1, precision | 결정 변경 오탐, 제약 위반 recall, 탐지 지연, token/비용 |
| NX-E05 주장·근거 검색 | 현행 vector top-k → lexical + vector(Hybrid) → rerank + fact/source linkage | Recall@k, MRR 또는 nDCG@k | p95, 근거 인용 정확도, room/time leakage, token |
| NX-E06 벡터 인덱스 | exact search → HNSW 등 후보(현행 index 확인) | ANN Recall@k, p95 search latency | build 시간, 디스크/RAM, write latency, filtered recall |
| NX-E07 알림 정책 | 현행 alert threshold → cooldown/중요도/최근 발화 기반 점수 → contextual bandit/RL(필요 시) | timely alert F1, 불필요 알림/시간 | 중요 알림 recall, 반복 알림률, 지연, feedback 비용 |
| NX-E08 Memory 갱신 | 300초 batch → shorter batch → per utterance → 중요 이벤트 즉시 + batch | fact recall, freshness p95 | 근거 정확도, LLM 호출/회의, 비용, backlog, 중복·정합성 |
| NX-E09 Agent 종합 평가 | 현행 전체 pipeline → 채택된 모듈 통합 | task success, grounded response rate | E2E p95, 오류/timeout, token/회의, alert burden |
| NX-E10 실시간 백엔드 | 현행 WS/async 경로 → 병목에 따른 개선 | E2E p95, throughput | p99, event 누락/중복·순서, CPU/RAM, error rate |
| NX-E11 Graph/장기 job | 현행 snapshot·생성 job → 측정된 병목의 최적화/복구 개선 | mutation p95 또는 job success/recovery | snapshot 일치, 동시성, 중복 생성, 오류/비용 |

각 항목은 독립적인 Issue/실험으로 관리한다. 여러 개선을 결합하기 전 개별 비교를 실행한다. 전체 조합은 ablation(예: retrieval only / + rerank / + temporal filter)으로 기여를 분리한다. 현재 적용 여부가 불확실한 모델/인덱스/룰은 코드와 실제 DB에서 먼저 확인한다.

### 과제별 핵심 설계 주의점

- **의도/Topic:** 실제 `DialogueMove`와 multi-trigger taxonomy를 분리한다. LAYA는 사용자가 제안한 후보로, 정확한 논문/모델/입출력/라이선스·언어 적합성을 확인한 뒤 실험한다. Topic ID를 정답 ID와 단순 일치 비교하지 않고 clustering 지표를 사용한다. 현재 topic 유지, 복귀, 새 topic, noise를 분리한다.
- **Topic Drift:** 현재 주제에서 잠깐 벗어나거나 여러 주제를 병행하는 상황과 실제 전환을 구분한다. 정답 전환 시점을 사람이 라벨링하고 허용 시간/발화 window와 one-to-one matching을 사전에 정한다. window와 hysteresis는 dev에서 조정한다.
- **모순 탐지:** NLI 단독은 상태 변경/부정/조건·수치 차이를 놓칠 수 있다. 동일 주체·속성·조건·시점 및 현재 유효한 fact를 후보로 삼고 NLI/규칙/LLM 조합을 비교한다. contradiction, 다른 의견, 결정 번복, 불명확을 구분한 challenge set을 만든다.
- **검색:** lexical 방식은 한국어 토큰화/형태소 및 실제 PG FTS 설정을 검증한다. vector-only, lexical-only, fusion(예: RRF), rerank를 분리 비교한다. HNSW는 DB 규모를 단계적으로 증가시키고 exact 결과 대비 recall 및 latency를 측정한다. 인덱스의 존재만으로 개선을 주장하지 않는다.
- **알림 정책:** 처음부터 RL을 필수화하지 않는다. 규칙 baseline과 offline replay를 먼저 구축한다. 보상은 적시 유효 알림, 누락, 오탐, 반복 부담에 근거하며 중요 알림 recall을 보호한다. 실제 사용자 feedback이 없으면 synthetic reward/환경 결과로만 표시한다. 정책 학습용과 평가용 회의를 분리하며 안전한 규칙으로 fallback할 수 있게 한다.
- **Memory:** 동일 회의 스트림과 종료 시점으로 비교한다. 배치 간격과 실제 저장 완료 지연을 구분한다. 즉시 구조화로 context가 부족해 발생하는 오분류/중복도 측정한다. 실패/재시작 뒤 backfill 및 5분 이상 backlog를 재현한다.
- **종합 Agent:** 개별 모델 F1과 전체 사용자 작업 성공률은 다르다. retrieval, decision, generation dispatch, persistence, WS 전달 단계별 tracing을 연결해 오류 전파를 확인한다.

## 3. Meeting Simulation Environment / Replay

### NX-E09 고정 응답 회귀

[선반 예산 시나리오](../tests/fixtures/meeting_replay/budget.json)는 한국어 합성 개발용 회의 1건이다. 3명이 315초 동안 발화 6개와 부품 생성, 배치 시작 및 종료를 진행한다. [기대 상태](../tests/fixtures/meeting_replay/budget.labels.json)는 입력과 분리했다. 사람이 검수하기 전까지 모델 품질 평가나 학습에는 사용하지 않는다.

테스트 전용 로컬 PostgreSQL과 pgvector가 필요하다. [기존 CI](../.github/workflows/regression.yml)와 같은 127.0.0.1:5432의 test DB에서 test 계정으로만 실행한다. 실행마다 임시 스키마를 만들고 정리한다. 환경 변수가 없으면 DB 재생을 건너뛰고 단위 검사만 실행한다.

```bash
NODEXR_CI_POSTGRES=1 bash scripts/test_regression.sh tests/test_meeting_replay.py tests/regression/test_budget_replay.py --junitxml=regression.xml
```

- [재생기](../scripts/meeting_replay/runner.py)는 현재 이벤트만 순서대로 넘긴다. 같은 시각에는 파일 순서를 따른다. 가상 시각은 입력 순서를 정하며 DB 서버 시각은 바꾸지 않는다. 단계별 처리 시간에는 관측용 DB 조회가 포함된다. 실패와 시간 초과도 기록한다.
- [서비스 연결](../scripts/meeting_replay/budget.py)은 실제 AutoUtteranceService, RealtimeAgentGraph, GraphInteractionService, ReflectionScheduler.run_once 및 PostgreSQL 검색과 저장을 실행한다. 외부 모델은 고정 응답으로 대체한다. 배치가 입력을 읽은 뒤 다음 발화를 커밋하고 배치를 재개한다. 다른 방에는 같은 벡터의 제약을 둔다.
- [회귀 검사](../tests/regression/test_budget_replay.py)는 배치가 읽은 예산 10,000원과 이후 방장이 발화한 12,000원을 구분한다. 전자는 현행 배치의 저장 기준이다. 후자는 #83의 최신성 비교용으로 별도 집계하며 방장 승인 API는 호출하지 않는다. 고정 Guard 응답으로 실제 오경고율을 추정할 수 없다.
- 결과는 `artifacts/meeting-replay/run-{1,2,3}/trace.json`과 `cases.csv`에 저장한다. 최초 불일치 위치는 0부터 시작하는 이벤트 번호와 필드명이다. 관측 기록의 9개 필드를 하나씩 바꿔 기존 필수 Fact 유형과 가이드 검사에 대조한다. 기준은 오류 9종 검출과 위치 일치, 정상 오판 0건, 시간과 임의 ID를 제외한 상태 해시 3회 일치다. [초기 실행 원본](results/nx-e09-budget-v1.json)에 개발 중 실패한 대역 2건도 분리했다.
- WebSocket 검사는 마지막 발화에서 생성된 응답과 가이드를 실제 `send_server_events`와 연결 관리자에 전달한다. 소켓만 대역으로 교체한다. 브로드캐스트를 끄면 요청자만, 켜면 같은 방 3명만 이벤트별 1회씩 받아야 한다. 요청자 중복과 다른 방 수신을 관측값에 따로 주입해 최초 불일치 수신자를 검사한다. 이 두 검사는 초기 9종 실험과 분리한다.
- [검색 승인 및 생성 중단 검사](../scripts/meeting_replay/contracts.py)는 합성 상태 기록을 검사한다. 기존 Agent 생성 어댑터의 작업 ID 전달 여부는 JUnit의 `job_id_present`로 측정한다. 취소 API, 실제 사용자 권한, 외부 서비스 및 Unity 연동은 별도 검증이 필요하다.

### 추가 시나리오 및 평가 원칙

- **Fixture**: 회의별 ID, 발화별 timestamp/순서, speaker role, text, intent/trigger, topic label, 전환 지점, fact 상태/근거, 기대 alert와 graph event를 저장한다. 정답은 Agent 입력으로 전달하지 않는다.
- **Scenario**: 단일/다주제, 짧은 맞장구, 반복·복귀, 모순 vs 의견차, 결정 변경, 조건/단위/숫자 변경, 장시간 미해결 갈등, 무관 근거, 기억 지연, 다양한 발화 속도·동시 room·재접속, API 실패를 포함한다.
- **Driver**: 고정 synthetic/비식별 회의 로그를 시간순 재생한다. 실제 service 또는 WS 진입점 경로를 사용하고 구현과 다른 복제 알고리즘만으로 성과를 판단하지 않는다. 시간 가속 시 실제 latency 측정과 구분한다. 실험마다 isolated DB/room을 초기화한다.
- **Labels**: 실제 사용자 의도 및 근거를 독립적인 라벨링 지침으로 작성한다. 가능하면 2인 이상 라벨링, 불일치 조정 및 agreement를 기록한다. LLM 생성 로그/라벨은 사람 검수 및 별도 synthetic 태그를 남긴다.
- **Split**: 회의 단위 train/dev/test 분리. 동일 템플릿·paraphrase·프로젝트 주제가 split에 누출되지 않도록 검사한다. 표본 수, 회의 길이, 클래스 분포, 실제/합성 비율을 보고한다.
- **Levels**: 고정 로그 offline replay → 실제 FastAPI/DB/WS → 승인된 실 API 및 Unity E2E. 순수 replay는 interaction feedback 효과를 평가할 수 없다. 대화형 시뮬레이터에서 feedback을 모형화한 경우 실제 사용성 평가와 구분한다.
- **LangSmith**: 기존 선택적 tracing 활용. dataset/run ID, commit, 모델 설정을 연결하고 단계별 latency, 오류, tool 호출, token을 분석한다. 정답은 evaluator 전용이다. LLM-as-judge는 기준·버전·사람 평가와의 일치도를 기록하고 단독 절대 정답으로 취급하지 않는다. 민감 회의 원문/trace 전송은 승인 범위에서만 수행한다.

권장 fixture/결과 구조(신규 제안, 실제 생성된 디렉터리가 아님):

```text
eval/
  datasets/                 # synthetic 또는 승인된 비식별 fixture
  manifests/                # split, dataset hash, schema/version
  runners/                  # replay/benchmark 실행 코드
  metrics/                  # 독립 평가 함수 및 단위 테스트
  results/<experiment_id>/  # manifest.json, metrics.json, per_case.jsonl
```

기존 `scripts/` 또는 평가 구조가 있으면 재사용한다. 대용량/민감 자료는 git에 직접 넣지 않고 승인된 저장소에 보관하며 manifest와 hash로 참조한다. 새 runner/metric은 정답·극단값·빈 데이터에 대한 자체 테스트를 작성한다.

## 4. 지표 정의

| 지표 | 산정 기준 |
|---|---|
| Precision / Recall / F1 | TP/(TP+FP), TP/(TP+FN), 2PR/(P+R). 클래스별 및 macro 평균; 0분모 규칙 명시 |
| Pairwise F1 / B-cubed F1 | 동일 topic이어야 하는 발화 쌍의 분류 F1 / 각 발화 기준 정답·예측 cluster 교집합 precision·recall 평균 |
| Drift event F1 | 사전 허용 window 내 GT 전환과 예측을 1:1 대응한 TP/FP/FN의 F1; 중복 전환 별도 FP |
| Detection delay | 정답 event 시점 → 최초 매칭 alert/전환 감지; 미탐은 recall에서 반영, 지연 집계 대상 수 명시 |
| Recall@k / MRR / nDCG@k | query별 relevant 전체 중 top-k에 검색된 비율 / 최초 relevant 순위의 역수 평균 / 관련도 등급을 사용한 정규화 DCG; no-answer query 별도 집계 |
| ANN Recall@k | 후보 index top-k와 동일 filter exact top-k의 교집합 / exact 결과 수; 동률 처리 명시 |
| Grounded response rate | 응답 중 모든 핵심 주장에 유효한 source evidence가 연결되고 근거 내용과 일치하는 비율; assertion 단위 정밀도도 별도 기록 |
| False alerts/hour | 관측 회의 시간당 오탐 수(중복·불필요 알림을 별도 또는 정의된 기준으로 집계) |
| Task success | 사전 정의한 모든 필수 완료 조건을 충족한 시나리오 수 / 전체 시나리오 수; 실패/timeout 포함 |
| Freshness | source 발화/사건 발생 → 관련 fact/memory가 저장되어 조회 가능한 시점. 미저장은 누락률에 포함 |
| E2E latency p50/p95/p99 | 요청 시작 → 해당 결과 수신의 시간 분포(ms), ACK·Agent guide·job completion을 분리; timeout/실패 비율 함께 표시 |
| Throughput / Error rate | 완료 요청 또는 발화 수 / 측정 시간, 실패 수 / 전체 요청 수; 동시성·입력 속도 명시 |
| Cost / token | 입력·출력 token, LLM 호출 수 및 API 단가 기준 실제 또는 추정 비용 / 발화·회의. 단가 날짜·통화, 추정 여부 기록 |
| 정합성 | duplicate/missing event, cross-room leak, orphan edge, snapshot mismatch, partial commit, stale state 등 위반 수와 전체 검사 수 |

정확도(accuracy)만으로 클래스 불균형을 숨기지 않는다. F1/recall의 0~1 수치와 %를 혼용하지 않는다. 예: F1 0.60→0.75는 +0.15(15%p), 상대 +25%이다. 지연 200→150ms는 -50ms, 상대 25% 감소다. Baseline이 0이면 상대 변화율은 N/A다. 이 숫자들은 계산 예시이며 NodeXR 성과가 아니다.

## 5. 결과 저장 및 완료 판정

각 실행에 최소 다음 정보를 저장한다: experiment/run ID, 날짜, baseline/candidate SHA(미커밋 변경 hash 포함), dataset hash/version, split, sample count(회의/발화/query), model revision, 설정 diff, hardware/software, seed/반복/부하, 실제 명령, raw predictions+labels 또는 비식별 ID, stage timing, metric summary, error/timeout, 증거 위치, 비용, 제한. 기존 experiment 문서를 우선 사용한다.

실험 보고 템플릿:

```markdown
# NX-E__ : 제목
- 상태: 계획 / 실행 / 미검증 / 채택 / 기각
- 문제 및 재현: ...
- 가설 / 대안 / 선택 이유: ...
- 주 지표와 사전 성공 기준 / guardrail: ...
- baseline SHA / candidate SHA: ...
- 데이터셋·표본·split / 환경·모델·설정 / 반복: ...
- 실행 명령 / run ID / 원본 결과 링크: ...

| 지표(단위) | Baseline | Candidate | 절대 변화 | 상대 변화 | 판정 |
|---|---:|---:|---:|---:|---|
| ... | 미측정 | 미측정 | — | — | 미검증 |

- 테스트·회귀·실패 분석 / subgroup / 불확실성: ...
- trade-off / 한계 / 채택 여부: ...
- 재현 방법 및 PR: ...
- 이력서 활용 가능 여부: ...
```

측정할 수 있는 실험을 실행하지 않았다면 완료로 표기하지 않는다. 실제 외부 호출/장비가 차단된 경우 offline 평가 및 mock 회귀는 실행하되 그 수준을 명시하고, 미검증 지표의 후속 조건을 기록한다. 주요 성과 요약은 [PORTFOLIO.md](PORTFOLIO.md)에 등록한다.

## 6. NX-E09-suite-v2 회의 비교 실행

[실행 도구](../scripts/run_agent_replay.py)와 [PostgreSQL 회귀 테스트](../tests/regression/test_replay_suite.py)는 같은 재생기를 사용한다. Python 3.12와 로컬 테스트 DB가 필요하다. 앞의 고정 응답 회귀와 같은 계정·포트를 사용하며 매 실행마다 격리 스키마를 생성하고 정리한다. 운영 DB와 실제 회의 로그는 사용하지 않는다.

```bash
NODEXR_CI_POSTGRES=1 python -m scripts.run_agent_replay --repeats 3
NODEXR_CI_POSTGRES=1 bash scripts/test_regression.sh tests --junitxml=regression.xml
```

### 비교 조건

- 한국어 합성 개발 회의 두 건을 방법별로 세 번씩 재생한다. 선반은 3명, 315초, 6발화이고 소프트웨어는 3명, 321초, 10발화다. 두 번째 반복은 방법 순서를 뒤집는다. 난수로 생성한 DB 키는 최초 관측 순번으로 바꾸고 시각과 파일 순서를 고정한다. 반복 횟수를 독립 회의 수로 해석하지 않는다.
- `fixed`는 기존 Guard 분기와 고정 응답 대역이다. 의도·입장 출력이 없으면 F1을 비워 둔다. `rules`는 [경량 규칙](../scripts/meeting_replay/intent.py)을 임베딩과 병렬 실행해 기존 annotation 분기에 넘긴다. 모델 호출 대역과 임베딩, DB 초기 상태는 회의별로 동일하다. 분류기 미주입 시 기존 앱 동작을 유지한다.
- [선반 추가 목표](../tests/fixtures/meeting_replay/budget.intent.json)는 변경 직후 12,000원과 변경 발화의 출처를 찾는지 점검한다. 1차 회귀가 검사하는 배치 저장값 10,000원과 구별한다. 별도 `decisions.json`은 배치 도중 승인과 거절을 모의 입력으로 주입한다. 현재 이 신호는 [#83 승인 서비스](working-memory.md)를 통해 격리 DB에 기록된다. 경고도 고정 모델 출력이므로 실제 오경고율을 추론할 수 없다.
- [소프트웨어 회의](../tests/fixtures/meeting_replay/software.json)는 단독 맞장구, 제안·결정 질문에 대한 단답, 동일 시각의 두 발화, STT 띄어쓰기 오류와 주제 복귀를 포함한다. [별도 라벨](../tests/fixtures/meeting_replay/software.labels.json)은 실행 종료 후에만 채점에 사용한다. 기존 텃밭 회의 43발화는 라벨을 제거한 채 규칙에 전달하고 원래 move와 사후 대조한다. 튜닝이나 모델 채택 근거가 되는 독립 평가셋은 아직 없다.
- 결정 승인·거절 검사에서 제안의 수명주기, 회의 멤버 조회와 근거 검색은 실제 PostgreSQL 경로다. #81의 검색 요청 승인 검사는 여전히 대역을 쓴다. `recipients`는 모의 노출 대상이다. 실제 WS 수신자 회귀는 기존 `test_budget_guide_delivery_to_same_room_once`에서 별도로 수행한다.
- `generation.json`의 dispatch는 실제 LangGraph와 Agent 어댑터에 Guard 및 생성 분기를 함께 주입한다. 100ms 동안 Guard를 보류하고 생성 호출과 작업 ID를 관측한다. races는 2D·3D별 A 취소 → B 완료 → A 지연 도착과 같은 시각의 두 가지 종료 순서를 메모리 대역으로 검사한다. `contracts_ok`는 이 검사 환경의 실행 상태다. 실제 작업 등록·취소 API 및 Unity 검증은 별도 생성 기능 PR에서 진행한다.

### 결과 읽기

기본 디렉토리는 `artifacts/meeting-replay/suite/`이다. CI에서는 기존 `regression-results`에 포함한다. `--output`으로 실행별 경로를 분리할 수 있다.

| 결과 | 읽는 방법 |
|---|---|
| `summary.json`, `metrics.csv` | 회의·방법·반복별 행을 기록한다. `task_success`는 내부 분류와 분기 점수를 제외한 필수 결과가 전부 일치해야 참이다. 시간 초과와 실행 실패도 전체 분모에 남긴다. |
| 회의별 JSON | 최초 모듈 불일치와 최초 과제 실패, 상태 해시, 설정, 분기별 P/R, 발화 행위·입장 Macro-F1, 출처 순번, 처리 시간을 기록한다. 최종 DB 일치와 검색 결과 일치를 분리한다. |
| `faults.json` | CI에서 정상 관측값에 종류·화자·순서·타입 오류 6종을 하나씩 주입한다. 정확한 위치 6/6, 정상 오판 0건, 동일 조건 상태 해시 3회 일치를 요구한다. |
| `garden.json`, `decisions.json`, `generation.json` | 규칙 분류의 다른 회의 적용 결과, 승인 전후 차이, 작업 실행 시점과 종료 경합을 따로 확인한다. |

F1은 정답에 나타난 클래스별 산술평균이다. 분모가 없는 정밀도·재현율은 null로 기록한다. 발화 p95는 가상 회의 시간을 제외하고 DB 관측까지 포함한 실제 처리 시간의 최근접 순위값이다. 작은 표본에서는 최댓값에 해당한다. 모델 대역을 사용하므로 실제 토큰 비용과 서비스 성능으로 해석하지 않는다.

### 검수 및 외부 연결

합성 자료의 라벨 검수 상태는 pending이다. 로컬 터미널에서 `--preview-reviews`로 응답과 근거, 검수 ID를 확인한다. 승인한 외부 심사만 전용 `NODEXR_JUDGE_KEY`와 `--approved-judge-model 모델명`으로 실행한다. 모델의 예비 판정을 사람이 확인하고 각 ID에 대해 모든 핵심 주장이 근거와 일치하면 true, 하나라도 일치하지 않으면 false로 JSON 객체에 기록한다. 다음 실행에 `--reviews 파일경로`를 지정한다. 입력·라벨·방법·응답·근거가 바뀌면 이전 검수 ID는 거부된다. 검수 완료 응답만 근거 충실도 분모에 들어간다. 검수가 없으면 null이며, 미응답과 실패는 별도로 센다.

`--publish-approved-summary`는 승인된 경우에만 LangSmith로 집계 필드를 전송한다. 기본 실행과 CI는 외부 심사 및 전송을 하지 않는다. 검수되지 않은 성과와 실제 사용자 효과는 포트폴리오에 등록하지 않는다.

[2차 로컬 측정 조건과 실패 기록](results/nx-e09-suite-v2.json) · [회의별 반복 측정값 12건](results/nx-e09-suite-v2.csv)
