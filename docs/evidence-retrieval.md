# 회의 근거 검색과 인용 검증

[#81](https://github.com/NodeXR-Dev/FastAPI-server/issues/81)의 백엔드 구현이다. [#78 기준 코드](https://github.com/NodeXR-Dev/FastAPI-server/tree/af9397b78078ff6cdc89079c288cdcc563f64053)에서 분기했다. [실험용 코드](https://github.com/NodeXR-Dev/FastAPI-server/tree/624e407b0b73536f2de5332dc560741937de9c03)와 아래 결과는 합성 개발 자료에 한정된다.

## 서버에서 호출하기

[EvidenceQuery](../app/agent/schema/evidence_schema.py)는 서버 내부 계약이다. 클라이언트가 지정한 mode, 사용자 ID나 권한을 그대로 신뢰하지 않는다. 인증 후 호출자가 정한 사용자와 판단 시각을 전달한다. 검색 승인과 설계 결정 승인은 별개다.

- 내부 검증은 `MemoryGuardGraph`가 `internal`과 `guard`로 자동 요청한다. 수신자와 인용 원문 없이 제약과 결정 후보를 돌려준다. 경고 판단은 Guard가 수행한다.
- 직접 명령은 기존 호출어 설정과 분류를 거쳐 `RationaleRecallGraph` 또는 `ConflictRecallGraph`가 처리한다. `direct`는 승인 대기 없이 요청자에게만 답한다. 두 WS 경로는 회상 가이드 세 종류를 broadcast에서 제외한다. 일반 경고와 생성 안내는 기존 전송 규칙을 유지한다.
- Agent 제안은 인증된 서버 측 호출자가 UUID를 새로 발급해 `mode="proposal"`인 질의 객체를 보관하고 [MemoryRetrievalService](../app/service/agent/memory_retrieval_service.py)의 `propose(query, expires_at=...)`를 호출한다. 해당 제안을 방장에게 보여 준 후 동일한 객체와 인증된 방장 ID로 `decide(query, leader_id=..., approve=True/False)`를 호출한다. 승인 후 해당 회상 그래프의 `await answer(query)`를 한 번 실행하고 결과를 요청자에게만 전달한다. 각 동작은 별도 트랜잭션이다. 조건부 UPDATE로 승인 소비가 먼저 커밋된다. 처리 실패 시 새 제안이 필요하다. DB에는 질의 전체의 해시만 저장하므로 재기동 후 원래 질의를 복구할 수 없으면 새 제안을 만든다.
- 이 브랜치의 제안 생성과 승인 진입점은 서비스와 [재생기](../scripts/meeting_replay/approval.py)다. 인증된 클라이언트 명령, 제안 UI와 재연결 후 재전송은 별도 통합 대상이다. 현재 WS의 사용자 ID는 기존 세션 계약을 따른다. 인증 체계를 추가하지 않았다.

## 검색 및 실패 처리

[저장소](../app/repository/evidence_search_repository.py)에서 활성 방과 JOINED 검증 후 현재 질문을 제외하고 도착 시각을 제한한다. 질문 시각이 같은 다른 원문은 선후가 불명확해 제외한다. 주제와 직전 발화 최대 3건을 어휘 질의에 사용한다. 현재 발화 임베딩을 그대로 사용한다. 기본 후보 수는 대상별·채널별 20개 이상, 코사인 하한 0.25, PostgreSQL simple FTS와 한국어 조사 접두어 보완, RRF 상수 60, 최종 K=5다. 같은 원문의 SOURCE 연결을 한 슬롯으로 합친다. `AGENT_HYBRID_SEARCH=false`로 어휘 채널만 끌 수 있다. 권한과 시점 검증은 유지한다. `AGENT_EVIDENCE_MIN_SIMILARITY`와 기존 벡터 하한 중 큰 값을 사용한다.

#80과 #83은 병합하지 않았다. 등록된 topic_observations의 중심·후보 주제와 원문 ID를 읽는다. memory_events가 있으면 시각과 선택적 memory_seq 이하의 이력을 복원한다. 명시적 확정과 잠정 원문을 구분한다. 이력이 없는 #78에서는 판단 후 변경된 Fact를 보수적으로 제외한다. 기존 ACTIVE 제약과 결정은 Guard의 검색 후보로 남는다. 이력 판정은 질문에 이전, 과거, 변경 전, 예전, 번복, 원래가 들어 있는지로 구분하며 서비스에서는 history를 명시할 수 있다. 별도 테스트에서 #80 3354e24, #83 76420f8의 ORM만 불러와 전환 두 주제와 이후 발화 제외, 순번 1과 2에서 각 10원과 20원 복원을 확인했다. 세 브랜치 전체 통합 테스트는 남아 있다.

[원문 검증](../app/agent/subgraph/recall_context.py)은 1-hop 관계, 원문 ID, 화자, 시각과 내용을 대조한다. [공용 NLI](../app/service/agent/nli_service.py)는 entailment, neutral, contradiction 라벨을 가진 검토된 로컬 모델 디렉터리를 `AGENT_NLI_LOCAL_PATH`로 받는다. 모델이 없으면 동일 문장만 지지로 처리하고 나머지는 중립이다. 모호한 연결은 기존 회상 모델이 선택한 원문과 Fact 쌍을 확인한다. 검증을 통과한 원문을 그대로 조립하고, ID 오류, 형식 오류, 이유와 결정의 연결 누락에는 답변을 보류한다. 이 정책은 암시된 이유도 놓칠 수 있다. 관련성, 자연어 추론, 개입 여부는 각각 별도 검증이 필요하다.

## DB 적용과 복구

추가 테이블은 [evidence_proposals](../app/alembic/versions/20261219_03_evidence_proposals.py) 하나다. 부모는 20260917_01이다. #80과 #83의 별도 head를 통합할 때 merge revision과 각 진입점에서의 upgrade를 검증한다. 백업과 승인 후 쓰기를 중지하고 `python -m alembic -c app/alembic.ini upgrade 20261219_03`을 실행한다. 복구 시 이전 서버로 전환하고 필요하면 제안 이력을 백업한 뒤 단독 브랜치에서만 `downgrade 20260917_01`을 수행한다. 제안 이력은 삭제된다. 실제 운영 DB는 변경하지 않았다. 기존 HNSW 설정과 발화 테이블은 변경하지 않았다.

## NX-E05 및 NX-E06 재현

[개발 환경](DEVELOPMENT.md)과 테스트 전용 localhost PostgreSQL을 사용한다. 아래 실험은 #78의 격리 스키마를 사용한다. Kiwi는 비교 스크립트에만 필요하다. 모델 호출은 없고 유료 비용은 0이다. 외부 전송은 수행하지 않는다.

```bash
python -m pip install kiwipiepy==0.26.0
source <(sed -n '/^export/p' scripts/test_regression.sh)
export NODEXR_CI_POSTGRES=1
bash scripts/test_regression.sh tests --junitxml=regression.xml
git worktree add --detach ../evidence-base af9397b
cp scripts/bench_evidence.py ../evidence-base/scripts/
cp tests/fixtures/meeting_replay/evidence*.json ../evidence-base/tests/fixtures/meeting_replay/
(cd ../evidence-base && python -m scripts.bench_evidence)
python -m scripts.bench_evidence
cp ../evidence-base/artifacts/evidence/legacy.json artifacts/evidence/
python -m scripts.bench_evidence_index
python -m scripts.summarize_evidence
```

실행 환경은 Python 3.12.16, PostgreSQL 16.2, vector 0.6.2, psycopg 3.3.10, SQLAlchemy 2.1.10, NumPy 2.5.5, Kiwi 및 모델 0.26.0, AMD EPYC 9V74, 9 vCPU, RAM 9.7 GiB다. 거절 후 검색, 잘못된 수신자, 방·시점 위반은 모두 0건이어야 한다. 반복을 독립 표본으로 세지 않는다. 개발 자료에서 순위 지표가 개선되더라도 독립 검수와 비용 검증 전에는 운영 채택을 보류한다.

## 개발 자료 결과와 채택 판단

실험 ID는 `nx-e05-e06-dev-v1`이다. 검증 수준은 격리 PostgreSQL L2다. CSV는 각 반복의 지표를 평균한 값과 표본 표준편차, 기준 대비 절대차와 상대 변화(%)를 기록한다. 기준이 0이거나 지표가 적용되지 않으면 해당 칸을 비웠다.

### NX-E05 근거와 인용

[입력](../tests/fixtures/meeting_replay/evidence.json)과 [라벨](../tests/fixtures/meeting_replay/evidence.labels.json)의 결합 SHA-256은 `628bb0cc70ebfe403ec28ca355cd0ef001bb04324f8e9c5c6d194ee6fe71e108`이다. 합성 회의 1개, 문서 12개, 고정 768차원 벡터로 8개 질문과 첫 질문의 이유 삭제본을 재생했다. 각 스키마·방식에서 첫 질문으로 예열하고 3회 중 두 번째에 방식의 순서를 뒤집었다. 라벨은 검색 결과와 별도이며 사람 검수 전이다.

| 방법 | Recall@5 ↑ | MRR ↑ | nDCG@5 ↑ | 관계 F1 ↑ | 인용 정밀도 ↑ | p95(ms) ↓ |
|---|---:|---:|---:|---:|---:|---:|
| #78 | 0.3333 | 0.3143 | 0.2652 | 0.5000 | 0.1136 | 8.00 |
| #81 벡터 | 0.8571 | 0.7071 | 0.7155 | 0.7143 | 0.6923 | 10.99 |
| #81 RRF | 0.9048 | 1.0000 | 0.9195 | 0.5263 | 0.5000 | 13.40 |

순위는 정답이 있는 7건에서 채점했고 관계는 이유 삭제본을 제외한 8건의 1-hop 연결로 micro F1을 구했다. 인용 정밀도는 전체 선택 ID 중 정답 ID의 비율이다. #78은 연결된 원문 전체, #81은 고정 어휘 선택기와 인용 검증을 거친 ID다. 두 버전의 차이는 검색부터 출처 선별까지 합친 효과다. 실제 생성 답변의 정확도는 미검증이다. 지연은 질의 9건의 nearest-rank p95(최댓값)로 워밍업과 모델 호출을 제외했다.

RRF는 A사 번호키 제외 결정, 가격과 예산 초과 이유, 예산 한도를 함께 인용했고 방수 성능을 제외했다. 이유 삭제본과 정답 없는 질문은 모두 보류했다. 반면 B사 대안에 다른 결정까지 붙었고 '도어록 탈락 사유'는 관련 근거를 찾고도 답하지 못했다. 9개 중 6개에 답했고 3개만 인용 집합이 정확했다. 벡터 단독보다 인용 정밀도가 19.23%p 낮아 RRF의 운영 채택은 보류한다.

[기준 원본](results/nx-e05-e06-dev-v1/legacy.json) · [후보 원본](results/nx-e05-e06-dev-v1/candidate.json) · [전체 12개 방법 비교](results/nx-e05-e06-dev-v1/quality.csv)

### NX-E06 필터가 있는 최근접 검색

시드 81로 만든 768차원 표 512행과 4,096행에 방 필터 약 5%와 50%를 적용했다. 같은 12개 질의와 코사인 거리로 인덱스 생성 전 Exact 상위 5개와의 교집합 크기를 Exact 반환 수로 나눴다. 빈 정답은 미정의이고 이번에는 모두 5개였다. 경계 동률은 DB 반환 순서를 따른다. 3회씩 표를 다시 만들었다. 첫 측정은 EXPLAIN ANALYZE 이후라 cold cache 결과로 볼 수 없다. 나머지 11건으로 warm p50과 p95를 구했다. 인덱스 설정별로 별도 구축한 복제본에 12건을 삽입해 쓰기 비용을 쟀다. RSS는 PostgreSQL 프로세스 전체를 한 시점에 측정했다.

| 4,096행에서 m / ef_construction / ef_search | 5% ANN Recall@5 | 5% warm p95(ms) | 50% ANN Recall@5 | 50% warm p95(ms) | 구축(s) | 쓰기 p95(ms) |
|---|---:|---:|---:|---:|---:|---:|
| Exact | 1.0000 | 1.78 | 1.0000 | 11.49 | — | 0.61 |
| 16 / 64 / 40 | 0.2833 | 3.91 | 0.4611 | 2.60 | 2.21 | 11.91 |
| 16 / 64 / 120 | 0.6111 | 5.12 | 0.7056 | 6.33 | 재사용 | 11.91 |
| 24 / 96 / 120 | 0.7778 | 5.32 | 0.9333 | 5.84 | 4.01 | 39.70 |

인덱스가 있는 36개 조건에서 주제 우선 CASE 정렬은 0개, 단순 거리 정렬은 6개가 자연스럽게 HNSW를 사용했다. 표의 HNSW 값은 순차 스캔을 비활성화하고 인덱스 사용을 확인한 결과다. 512행의 50% 조건에서는 ef_search 120에서 재현율 1.0과 p95 0.73ms를 얻었지만 5% 조건에서는 재현율이 0.8833으로 내려갔다. 4,096행의 5% 조건에서는 Exact가 더 빠르고 정확했다. 운영 규모의 전환 기준을 정할 근거가 부족해 인덱스를 유지한다.

[원본과 반환 ID](results/nx-e05-e06-dev-v1/index.json) · [실행 계획](results/nx-e05-e06-dev-v1/plans.json) · [필터와 방법별 비교](results/nx-e05-e06-dev-v1/ann.csv)

로컬 가중치와 모델별 라이선스 확인 전이므로 BGE v2-m3, 한국어 BGE, LAYA와 학습된 NLI는 미측정이다. 검토한 모델로 `NODEXR_RERANKER_DIR` 또는 `AGENT_NLI_LOCAL_PATH`를 한 번에 하나씩 설정하고 같은 개발 입력을 재생한다. 교차 인코더는 CPU에서 동작하며 모델별 점수 범위와 임계값을 먼저 확인해야 한다. 사람 검수를 마친 별도 회의와 지연·비용 예산을 확정한 뒤 독립 평가한다. 실제 Unity와 외부 API는 이 실험에서 제외했다.

## NX-E05 인용 범위 재검증 v2

단일 질의에서 서로 다른 업체나 직접 연결되지 않은 사실, 원문 단독 인용과 Fact를 섞은 선택을 보류한다. 여러 결정의 비교는 별도 검증이 필요하다. 서버의 검증과 함께 실험용 어휘 선택기도 단일 최다 일치 대상으로 제한했다. 동점이나 동의어만 있는 경우 보류할 수 있다. [같은 9건 × 3회 RRF 집계](results/nx-e05-citations-v2.json)는 두 변경의 합산 결과이며 실모델의 답변 품질을 나타내지 않는다. 원래 입력과 정답은 변경하지 않았다.
