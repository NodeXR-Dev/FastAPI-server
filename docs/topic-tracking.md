# 발화 배정과 회의 주제 전환 · #80

실험 경로는 기본으로 꺼져 있다. [기존 임계값 기록](topic-threshold-measurement.md)과 [에이전트 설계](DEVELOPMENT.md)를 함께 참고한다.

## 적용과 복구

1. 격리된 DB에서 기존 Alembic 리비전이 `20260917_01`인지 확인한 뒤 `python -m alembic -c app/alembic.ini upgrade 20261219_01`을 적용한다. 신규 테이블은 `topic_observations` 하나이며 기존 발화를 소급 분류하지 않는다.
2. `TOPIC_ROUTING_MODE=embedding`, `TOPIC_TRACKING_ENABLED=true`로 서비스와 배치 워커를 함께 시작한다. `AGENT_WAKE_WORD_REQUIRED=true`에서 일반 발화의 로컬 의도 분류와 임베딩을 병렬로 실행한다. `AGENT_GUARD_GATING_MODE=annotation`을 선택하면 분류 결과를 Guard 분기에 재사용한다. 기본 llm 게이트와 기존 llm 주제 라우터는 각각 독립적이다.
3. 비활성화할 때는 추적 설정을 false로 되돌리고 모든 워커를 재시작한다. 기존 발화와 Topic 배정은 남는다. 이전 경로에서는 보류 벡터 제외 규칙이 적용되지 않는다. 관측 이력을 보존해야 한다면 테이블을 유지한다. 백업과 별도 승인 후 `python -m alembic -c app/alembic.ini downgrade 20260917_01`을 실행하면 신규 관측 이력이 삭제된다.

## 처리 규칙

- 소속 검증 이후 순수 잡음을 건너뛴다. 추적을 켜면 기존 잡음 필터 설정과 관계없이 이 규칙을 적용한다. 직전 활성 주제의 짧은 긍정 응답은 SKIP으로 저장하고 제안·질문의 출처를 연결한다. 앞선 발화나 활성 주제가 없으면 긍정 응답을 무시한다. 명시적 반대는 일반 발화로 보낸다.
- 방 잠금 후 ACTIVE 후보를 다시 조회한다. 768차원 벡터 유사도 0.25 이상에서만 현재 중심에 0.06을 가산한다. 선택한 후보와 원점수 차이가 0.12 이내인 나머지 후보 최대 3개를 Related로 보존한다. 기존 WS 응답에는 원래대로 Primary UUID만 보낸다.
- 첫 주제는 즉시 생성한다. 이후 미배정 발화는 중심 벡터가 없는 CLOSED 행에 연결하며 관측에 provisional을 표시한다. 같은 창 안의 재등장은 임시 UUID를 재사용한다. 다음 미배정 발화와 코사인 유사도가 0.55 이상이면 후보를 ACTIVE로 승격한다. 이전에 승격한 행은 재사용하지 않는다. 과거 Primary를 다시 쓰지 않는다. `TOPIC_CONFIRM_NEW=false`로 즉시 생성을, `TOPIC_CONTEXT_RERANK=false`로 가산점 없는 배정을 비교한다.
- `TOPIC_AMBIGUITY_LLM`은 기본 false다. 승인된 평가에서만 켠다. 직전 후보와의 유사도가 [0.47, 0.55)이고 기존 평균 중심에 일치하지 않을 때 잠금 전에 두 문장을 심사한다. 시간 초과·형식 오류·후보 변경 시 승인을 무시한다.
- 최근 120초, 현재 포함 최대 16건을 사용한다. `TOPIC_CENTROID_MODE`는 mean, ema(최근 가중치 0.4), dual(두 유사도 평균)이다. `TOPIC_TRACKER_MODE`는 rule, ewma, adwin, bocpd다. 기본 rule은 같은 후보 2회로 확정한다. adwin은 제한 창의 단방향 분할 검사, bocpd는 Beta-Bernoulli 모델이며 둘 다 연속 6회면 전환한다.
- 발화와 관측을 함께 커밋한다. 같은 발화 ID로 다시 배정하면 기존 결정을 사용한다. WS 입력에 멱등 키가 없어 재전송된 동일 문장 자체를 삭제하지 않는다. 방별 seq로 복구하고 명령과 짧은 응답은 전환 판단에서 제외한다.
- #81은 권한 확인 후 `TopicRepository.search_context`에서 중심·후보 ID와 후보 원문을 읽을 수 있다. #82는 관측의 transition을 사용한다. 전환 직전 주제에 ACTIVE CONFLICT Fact가 있으면 #83용 reflection_topic_id를 남긴다. 요청 키는 utterance_id다. 후속 모듈의 소비와 추가 배치 실행은 별도 통합이 필요하다.

## NX-E02-E03-dev-v1

```bash
python -m scripts.bench_topic_tracker
NODEXR_CI_POSTGRES=1 bash scripts/test_regression.sh tests --junitxml=regression.xml
```

[측정 원본과 회의별 순서](results/nx-e02-e03-dev-v1.json) · [반복별 지표](results/nx-e02-e03-dev-v1.csv)

- L0은 7개 합성 스트림에서 발화 간격을 7초로 고정한다. 같은 대상의 전환 시작부터 3발화 뒤까지 일대일로 인정한다. Pk와 WindowDiff 창은 3이다. 중심 비교는 2개 주제의 고정 배정으로 예측 후 갱신하며 초기 2건을 제외한 12건을 채점한다. score_us는 최근 중심 재계산을 포함한 후보 채점 시간이다.
- L2는 #78의 replay와 격리 PostgreSQL에서 회의 2건, 총 32발화를 각 조건에서 3회 실행한다. 매 발화마다 세션과 서비스를 다시 만든다. 임베딩과 후속 그래프는 대역이다. baseline은 기존 경로, immediate는 문맥 재정렬과 즉시 생성, cosine은 보류와 가산점 없는 배정, tracked는 보류와 문맥 재정렬을 적용한다. baseline은 별도 중심 전환을 출력하지 않는다.
- 회의별 ID를 구별하여 전체 발화 쌍과 B-cubed를 계산한다. 과분할은 FN/(TP+FN), 과병합은 FP/(TP+FP)이다. Related의 양성은 1개다. 일시 이탈도 발화별 정답이 있지만 지속 주제 생성의 정답은 아니다. 출력 순번은 이 두 고정 회의의 주제 등장순으로 해석한다. 시간은 서비스 진입부터 반환까지, 각 반복에서 32개의 최근접 순위값이다.
- 회귀 허용 조건은 배정 pairwise F1 하락 없음과 p95 증가 25% 이하다. 보류 방식은 신규 생성 오탐을 줄였지만 첫 발화의 오배정으로 F1 조건을 충족하지 못했다. 운영 적용을 보류한다. 독립 검수셋과 실제 모델, 승인된 외부 심사 비용·효과, 대규모 방의 전체 후보 조회 비용은 미검증이다.

## NX-E02-E03-dev-v2

같은 32발화 × 3회. [수정 전](results/nx-e02-e03-before-v2.csv)과 [수정 후](results/nx-e02-e03-dev-v2.csv)를 비교한다.
배정은 첫 발화의 UUID 그대로 평가한다. 지속 주제는 pending을 제외한 최초 배정에서 집계한다. 기존 코드에서는 pending이 이전 주제여서 이 변경이 기존 생성 수를 바꾸지 않는다.
임시 행은 전환되지 않아도 발화의 FK로 남아 단발 이탈이 많으면 저장량이 증가한다. 이력 소급 수정이나 삭제는 하지 않는다. 실제 모델과 독립 자료에서 재검증하기 전 기본 설정은 꺼 둔다.
