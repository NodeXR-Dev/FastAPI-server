# 방장 결정과 Reflection의 동기화

[#83](https://github.com/NodeXR-Dev/FastAPI-server/issues/83)에서 해결할 문제는 배치가 10만원을 읽은 뒤 방장이 12만원으로 변경했을 때 다음 발화와 배치 종료 후 모두 12만원을 사용하는 것이다. 변경 제안만 있거나 변경을 거절했다면 기존 10만원이 유효하다.

## 서버 호출 계약

- [실시간 결과 저장](../app/service/agent/realtime_agent_result_service.py)은 PROPOSE와 DECIDE 추론을 잠정 이력으로 남긴다. 발화자의 직책이나 문구만으로 승인하지 않는다.
- [WorkingMemoryService](../app/service/agent/working_memory_service.py)는 호출자가 제공한 SQLAlchemy Session을 사용한다. 호출자는 인증된 사용자와 방을 지정하고 각 사용자 동작마다 별도 트랜잭션을 열어 성공 시 커밋한다. 사용자 입력을 기다리는 동안 잠금을 유지하지 않는다. 현재 진입점은 서비스와 재생기다. 기존 REST, WS, Unity 계약은 유지했고 실제 방장 승인 UI와 인증된 명령 전달 경로는 후속 연동 대상이다.
- `propose`에 방 안의 발화 ID와 [Claim](../app/agent/schema/working_memory_schema.py)을 전달한다. 대상, 속성, 조건의 일치 여부는 문자열 기준이다. 단위 환산, 유의어 통합, 원문에서의 자동 수치 추출은 호출자가 별도로 검증해야 한다. 최초 버전은 0이다. `request_confirmation`과 `decide`에는 반환된 proposal_id와 직전 version을 전달한다. 각 동작의 event_id는 전송 전에 생성하고 같은 요청 재전송 시 재사용한다.
- 방과 참가자를 잠그고 가입 상태, 행위자, 순서, 예상 버전을 확인한다. PROPOSED → PENDING_CONFIRMATION → CONFIRMED 또는 REJECTED로 진행한다. `decide(approve=True/False, ...)`는 현재 방장만 실행한다. 거절과 철회는 기존 확정을 보존한다. 교체 시 새 Fact와 SOURCE 발화 링크를 저장하고 이전 Fact를 SUPERSEDED로 바꾸며 새 Fact에서 이전 Fact로 SUPERSEDES를 연결한다.
- [MemoryRetrievalService](../app/service/agent/memory_retrieval_service.py)의 `read_as_of(room_id=..., user_id=..., cutoff=..., history=False)`는 방별 이벤트 순서 seq 기준이다. cutoff 생략 시 현재를 읽고 history=True로 거절과 교체 이력도 조회한다. 유효 구간은 [seq, until)이다. 과거 시점에 미래 종료 순서를 노출하지 않는다. 같은 범위에서 방장 확정, 배치, 잠정 후보 순으로 preferred를 정한다. #79에서 명시적 결정 여부를 구별할 때 is_decision_basis를 사용한다. 기존 ACTIVE 제약은 Guard에서 계속 검색할 수 있다. #81 검색 요청 자체에 대한 승인과는 별도다.

## 배치와 복구

[스케줄러](../app/service/agent/reflection_scheduler.py)는 기본 300초 정기 실행 사이에 유휴 시 약 2초 간격으로 DB의 추가 요청을 확인한다. 처리에 걸리는 시간과 재시도 때문에 이 간격이 완료 시간을 보장하지는 않는다.

| 사유 | 대상과 조건 |
|---|---|
| 결정 변경 | 같은 범위의 기존 확정을 교체하면 모두 중요 변경으로 취급한다. 최초 승인은 정기 배치로 장기 반영한다. |
| 미해결 주제 전환 | #80의 TopicObservation 모델이 등록되면 reflection_topic_id로 이전 주제의 미처리분을 읽는다. #78 단독에는 이 신호의 생산자가 없다. |
| 정리 요청 | 자동 발화에서 지원하는 정리 문구를 감지하면 최근 주제에 배치를 요청한다. 별도의 실시간 요약 응답은 보내지 않는다. |
| 회의 종료 | 보고서 생성 전 방 전체의 남은 입력을 처리한다. 반복 실패 시 기존 보고서 생성 경로는 일부 입력이 미처리인 상태로 진행할 수 있다. |

주제별 실행에서는 관련 Fact로 주제를 특정할 수 없는 그래프 이벤트를 정기 실행 또는 종료까지 남겨 둔다. 방별 advisory lock을 공유하고 요청 완료는 처리 성공 후 기록한다. 장애 시 요청이 다시 전달되어도 처리한 입력은 제외한다.

[배치 서비스](../app/service/agent/reflection_batch_service.py)는 분석 전 입력 ID와 방의 순서를 캡처한다. 미배정 주제 라우팅을 임시 트랜잭션에서 미리 계산하고 되돌린다. 모델 호출이 끝나면 방을 잠그고 입력과 순서를 재검사한다. 충돌 시 낡은 분석을 버리고 한 번 다시 시도한다. 계속 실패하면 재처리 대상으로 남긴다. 주제 배정과 재분할, Fact, 링크, 기억, 처리 표시를 함께 커밋한다. SKIP은 배치에서 제외한다.

## PostgreSQL 적용과 복구

1. #78 스키마와 Alembic 버전 20260917_01을 확인한다. 이 변경은 기존 테이블이 필요하다. 쓰기와 스케줄러를 중단하고 백업한 뒤 복제 DB에서 먼저 검증한다.
2. `python -m alembic -c app/alembic.ini upgrade 20261219_02`로 [마이그레이션](../app/alembic/versions/20261219_02_working_memory.py)을 적용한다. memory_events와 reflection_requests를 신설한다. 기존 Fact와 SOURCE를 seq 0 배치 기록으로 옮긴다. 기존 ACTIVE를 방장 승인으로 간주하지 않는다. 기존 링크 타입을 유지하고 CONTRADICTS, CHALLENGES, SUPERSEDES를 추가한다.
3. #78로 복구하려면 쓰기를 중단한 상태로 `python -m alembic -c app/alembic.ini downgrade 20260917_01`을 실행한다. PostgreSQL enum 값은 남는다. 구버전이 읽지 못하는 링크와 이력, 요청은 nx83_links_backup, nx83_events_backup, nx83_requests_backup에 보관한다. 기존 Fact 변경은 남으며 전체 시점 복원은 별도 DB 백업을 사용한다. 재적용하면 세 백업 테이블을 복원하고 제거한다. 구버전에서 발생한 쓰기와의 충돌은 자동 조정하지 않는다.
4. #80의 20261219_01은 같은 부모에서 갈라진 별도 revision이다. 두 브랜치를 통합할 때 `python -m alembic -c app/alembic.ini heads`로 확인하고 두 head를 잇는 merge revision을 작성한 뒤 양쪽에서 upgrade를 검증한다. 이 브랜치에서는 #80의 모델만 따로 로드해 전환 요청을 두 번 조회해도 한 번만 처리되는지 확인했다.

## NX-E08-dev-v1 재현

기준 [af9397b](https://github.com/NodeXR-Dev/FastAPI-server/commit/af9397b78078ff6cdc89079c288cdcc563f64053), 구현 [29dfbae](https://github.com/NodeXR-Dev/FastAPI-server/commit/29dfbae97df574d37b0d0f8602a3cba76da3d0c6). [환경, SHA-256, 반복별 결과와 기준 재생](results/nx-e08-manifest.json) · [집계 CSV](results/nx-e08-dev-v1.csv) · [후보 원본 JSON](results/nx-e08-dev-v1.json) · [평가 코드](../scripts/meeting_replay/memory.py).

개발 환경의 테스트 의존성을 설치하고 localhost:5432에 테스트 전용 PostgreSQL과 vector 확장을 준비한다. 계정과 DB 설정은 [테스트 스크립트](../scripts/test_regression.sh)를 따른다. 별도의 Bash 셸에서 아래 명령을 실행한다.

```bash
unset NODEXR_CI_POSTGRES
bash scripts/test_regression.sh tests
export NODEXR_CI_POSTGRES=1
bash scripts/test_regression.sh tests --junitxml=regression.xml
source <(sed -n '/^export/p' scripts/test_regression.sh)
python -m scripts.meeting_replay.memory
```

결과는 artifacts/meeting-replay/memory 아래 raw.json과 metrics.csv에 저장한다. #78의 기준 승인 재생은 해당 커밋에서 같은 테스트 환경으로 `python -m scripts.meeting_replay.suite`를 실행하고 decisions.json을 확인한다. 기준은 승인을 모의 처리했다. 후보는 실제 서비스와 PostgreSQL에 승인과 거절을 저장한다. 따라서 아래 방법 간 비교와 커밋 간 검사는 구분한다.

### 경합과 실패

- 선반 예산 10,000원 확정(299초), 배치 시작(300초), 12,000원 제안(301초), 승인 또는 거절(301.5초), 이전 배치 종료(302초)를 재생했다. 기준의 후속 두 Guard 조회에서 승인 금액은 0/2, 거절 후 기존 금액은 2/2였다. 후보는 3회 반복해 각 분기에서 직후와 종료 후 직접 조회 6/6, 후속 Guard 조회 6/6이었다. 승인 없는 기존 사례는 10,000원을 유지한다.
- 거절 뒤 11,000원 주문에서 올바른 10,000원을 조회했으나 고정 응답 모델이 경고를 3회 모두 누락했다. 검색 성공만으로 실제 경고 품질을 판단할 수 없다.
- [DB 회귀](../tests/test_working_memory.py)에서 10만원 → 12만원 변경과 지연 저장, 중복 승인 경합, 비방장과 역순, 실패 시 부분 저장 방지, 재시작과 적체, 마이그레이션 왕복을 확인한다. PostgreSQL 299개에서 313개로 모두 통과했다. SQLite 298개 통과, PostgreSQL 전용 15개 제외다.

### 같은 구현에서 읽기 경로와 배치 시점 비교

L2, 실제 격리 DB와 고정 모델이다. [선반](../tests/fixtures/meeting_replay/budget.json) 315초와 [지원금 및 예산 변경](../tests/fixtures/meeting_replay/memory.json) 321초를 각각 3회 실행했다. 방법별 6회, 총 36회다. 순서와 입력을 고정하고 두 번째 반복만 방법 순서를 뒤집었다. 무작위 추출은 없다. [채점 라벨](../tests/fixtures/meeting_replay/memory.labels.json)은 사후에만 사용한다. 독립 검수 전인 합성 개발 자료다.

모든 방법에 같은 구조화 승인 이벤트를 저장한다. A, B, C는 연결된 ACTIVE SemanticMemory와 CONFIRMED Fact만 읽는다. B는 315초 안에 다섯 번 실행할 수 있도록 60초로 정했다. C는 발화마다 처리하며 별도 승인 이벤트 직후에는 다음 발화까지 기다린다. D와 E는 승인 이력을 즉시 읽는다. D-raw는 같은 출처에서 첫 금액을 파싱한다. 전부 종료 시 잔여 입력을 처리한다.

| 방식 | 금액과 원문 일치 | 현재 p95 / 미반영 | 장기 p95 / 미반영 | 모의 배치 호출/회의 | 관측 조회 p95 |
|---|---:|---:|---:|---:|---:|
| A 300초 | 9/42 | 233초 / 3 | 233초 / 3 | 2.5 | 3.83ms |
| B 60초 | 15/42 | 53초 / 0 | 53초 / 0 | 5.5 | 3.01ms |
| C 매 발화 | 30/42 | 3.5초 / 0 | 3.5초 / 0 | 9.5 | 2.55ms |
| D-raw 원문 + 300초 | 30/42 | 0초 / 3 | 233초 / 3 | 2.5 | 7.16ms |
| D 구조화 + 300초 | 42/42 | 0초 / 0 | 233초 / 3 | 2.5 | 6.67ms |
| E 구조화 + 300초 + 이벤트 | 42/42 | 0초 / 0 | 14초 / 0 | 4.5 | 6.70ms |

- 승인과 이후 발화, 종료 시점에 금액과 출처 시각이 모두 맞아야 성공이다. 원문 연결률은 단일 결과가 있을 때만 계산한다. 현재와 장기 지연은 각각 승인 12건 중 처음 관측한 건의 가상 시각 차이다. 교체 또는 종료까지 미반영이면 분위수에서 빼고 개수를 별도 표기했다. 0초는 동일 이벤트에서 관측한 경우다. 실제 처리 시간은 별도다.
- 호출은 고정 대역의 분석, 변경 기억 생성, 주제 요약 단계를 센다. 총 호출에는 실시간 대역도 포함한다. E의 6회 합계는 정기 12, 변경 6, 미해결 전환 3, 정리 요청 3, 종료 3이다. 조회 시간은 장기 기억과 미처리 조회에 해당 방법의 현재 조회를 더했다. 발화 시간에는 관측과 해당 시점의 배치도 포함한다. 실제 클라이언트 응답 시간과 API 요금은 미측정이다.
- 위반 9건, 잠정 12건, 안전 6건은 지출 문구와 첫 금액을 비교하는 단순 규칙으로 채점했다. D-raw는 10만원에서 12만원으로 바꾸는 원문의 첫 금액을 사용해 안전한 주문을 3번 경고했다. 위 경합 실험의 Guard 응답과 별도로 집계한다.
- 반복별 적중 수와 호출 수의 표준편차는 각 방법에서 0이다. 같은 두 회의를 반복했으므로 다른 회의로 일반화할 수 없다. 모든 방법에서 실행 오류, 중복, 관측 후 역전은 0건이었다. 부분 저장은 별도 오류 주입 테스트로 확인했다.
- 사전 조건은 최신 결정 일치, 정합성 위반 없음, 위반 누락 증가 없음, C보다 적은 배치 호출이다. D와 E가 개발 자료에서 이를 만족했다. E는 A보다 일치율이 78.57%p 높고 장기 미반영이 3건 줄었지만 모의 배치 호출은 80% 늘었다. 장기 반영이 중요한 경우 E를 우선 검토하고 호출 절감에는 D를 비교군으로 남긴다. 독립 라벨 검수와 실모델 비용, 실제 동시 부하, Unity 경로를 확인하기 전까지 운영 채택과 포트폴리오 성과 판정은 보류한다. 적응형 주기는 별도 실험 대상이다.

### 세 분기 통합 검증

20261219_01(Topic), _02(Working Memory), _03(Evidence)의 합류점은 20261221_01이다. 격리된 PostgreSQL에서 #78 모델의 빈 스키마에 20260917_01을 표시하고, 각 분기를 따로 올린 뒤 head로 업그레이드했다. 세 경로 모두 같은 버전에 도달했다. 운영 데이터가 있는 DB의 업그레이드 및 복구 실험은 별도다.

ACTIVE 결정은 과거와 같은 검색 문맥에 남되 위반의 근거로 채택하지 않는다. 찬반 검색에서는 양쪽 관계를 모델에 제공하고 선택한 쪽의 검증된 출처와 관계만 응답에 포함한다. 기존 budget.labels.json은 수정하지 않았다.
