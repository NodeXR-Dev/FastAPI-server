# NodeXR 도메인·데이터 규칙

확인된 모델·enum·기존 AGENTS/README의 계약과 고도화 시 보존할 검증 원칙을 구분한다. 새 정책의 정확한 구현 조건은 Issue에서 결정하고 코드·테스트로 확인한 뒤 본 문서에 반영한다.

## 1. 용어 및 데이터 정의

| 용어 | 의미 / 주요 값 |
|---|---|
| Room / User / RoomMember | 회의 세션·사용자·소속; role `LEADER`, `TEAMMATE`; state `JOINED`, `LEFT` |
| Utterance | `utterance_id`, room/user, original/normalized text, topic, vector, state, created_at |
| UtteranceAnnotation | dialogue_move, stance, target_fact_id(선택), confidence, model_version; 발화 서술과 Agent 실행 결정 구분 |
| DialogueMove | `PROPOSE`, `DECIDE`, `ASK`, `AGREE`, `DISAGREE`, `INFORM`, `OTHER` |
| Stance | `FOR`, `AGAINST`, `NEUTRAL` |
| Topic | room 내 대화 주제, centroid, summary, `ACTIVE`/`CLOSED` |
| DesignFact | `PROPOSAL`, `DECISION`, `CONSTRAINT`, `CONFLICT`, `ARGUMENT_FOR`, `ARGUMENT_AGAINST`, `RATIONALE`, `ISSUE` |
| DesignFactStatus | `ACTIVE`, `CONFIRMED`, `RESOLVED`, `REJECTED`, `SUPERSEDED` |
| SemanticMemory | `SUMMARY`, `DECISION`, `CONSTRAINT`, `CONFLICT`, `RATIONALE`; `ACTIVE`, `RESOLVED`, `SUPERSEDED` |
| Provenance | Fact/Memory의 출처 발화 및 관계. source/support/opposition/confirmation 등 역할 구분 |
| Node/Edge | 설계 구조 그래프; node type `PROPERTY`, `REFERENCE`, `PART` |
| GraphSnapshot/Event | DB 그래프 상태와 변경 이력 |
| Agent Guide | `AGENT_GUIDE` WS 이벤트의 가이드. 유형은 실제 `AlertType` 사용 |
| Asset / Job | `IMAGE_2D`, `MODEL_3D`, `REFERENCE`; 생성 결과 및 `job_id` 연결 |
| MeetingReport | `PENDING`, `GENERATING`, `COMPLETED`, `FAILED` 상태 |

출처: `app/model/enum.py`, `app/model/memory.py`, 기존 README. 상세 컬럼·nullable·제약·state transition은 관련 ORM/마이그레이션/서비스에서 확인한다.

## 2. 핵심 처리 규칙

### NX-R01. 회의 및 권한

- 모든 조회·수정·검색·이벤트·생성 요청은 요청 room과 사용자 소속/권한을 검증해야 한다. 다른 room의 발화, fact, 노드, 자산, 리포트를 섞지 않는다.
- 저장 ID 및 timestamp는 기존 UUID와 timezone-aware UTC 규칙을 따른다. 클라이언트 표시 시간과 서버 이벤트 순서를 구분한다.
- 회원 상태 및 room 활성 여부에 따른 오류·권한 규칙은 실제 room 서비스와 스키마를 따른다.
- 검증: cross-room 요청, 없는 room, 탈퇴/권한 없는 사용자, reconnect.

### NX-R02. 발화 및 Topic

- 원본 발화와 정규화 결과를 구분한다. 빈 발화, 잡음, 짧은 반응, 중복 발화는 정의된 정책에 따라 처리하고 원본과 처리 상태를 추적한다.
- 현행 ORM의 발화·Topic centroid 벡터는 768차원이다. 모델 변경 시 dimension과 모델 버전을 검증하고 다른 공간의 벡터를 혼용하지 않는다.
- Topic 배정과 Topic Drift(문맥 이탈·전환 감지)는 별개다. 새로운 주제가 등장했다고 무조건 논리적 모순이나 유해한 이탈로 판단하지 않는다.
- 현행 routing은 embedding 기본 모드이며 LLM 모드 설정도 존재한다. threshold의 최적값은 실험으로 판단한다.
- 예시: 동일 설계 대상을 다른 표현으로 말하는 경우와 실제 설계 대상이 전환되는 경우를 구분한다. 짧은 맞장구는 새 주제의 확실한 근거가 아니다.
- 검증 위치: `app/service/utterance/`, `app/service/agent/`, `app/model/memory.py`, `app/core/config.py`.

### NX-R03. 의도·Trigger·논리적 모순

- 발화 의도/stance는 분류이고 trigger는 Agent 행동 선택이다. 현행 annotation schema와 기존 multi-trigger 계약을 유지한다.
- 명시적 생성/근거 요청과 자동 가이드를 구분한다. `AGENT_WAKE_WORD_REQUIRED` 적용 범위는 기존 코드에 따른다.
- 다른 의견, 대안 제안, 과거 결정의 명시적 변경, 같은 조건에서의 모순 및 확정 제약 위반을 구분한다. 시점·대상·수치·단위·조건·fact 상태를 고려한다. 확신이 부족하면 단정적 알림을 하지 않는 정책을 실험한다.
- 예시(평가용): '빨간색도 고려해보자'는 이전 파란색 제안과 다를 뿐 확정 결정의 모순으로 단정하지 않는다. '최종 폭은 30cm로 확정' 뒤 동일 조건의 '폭 50cm로 그대로 제작'은 후보 충돌이다. '폭을 50cm로 변경하기로 합의'는 결정 변경/상태 전이를 별도로 판단한다.
- NLI·LAYA·RL 등은 도입 후보이며 기존 확정 구현으로 간주하지 않는다.

### NX-R04. 검색 및 근거 추적

- 검색 결과는 같은 room의 관련 fact/memory와 출처 발화·관계를 연결한다. 현재 시점 이후의 데이터 또는 다른 회의 데이터는 검색 대상이 아니다.
- fact의 상태와 질문의 시간 범위에 따라 현재 유효한 주장과 과거 이력을 구분한다. 단순 높은 embedding similarity를 진실 또는 논리적 함의로 취급하지 않는다.
- 근거 없는 답변은 확정된 회의 결정으로 표현하지 않는다. 근거 ID를 통해 원문까지 추적할 수 있어야 한다. 검색 후보와 최종 사용 근거를 별도 추적한다.
- 검증: 실제 relevant evidence가 top-k에 포함되는지, 서로 다른 사실의 잘못된 연결, superseded/rejected fact 사용, cross-room leakage.

### NX-R05. 실시간·Reflection 배치

- [방장 결정 이력](working-memory.md)은 같은 방, 대상, 속성, 조건에서 명시적 승인만 현재 결정으로 사용한다. 이전 배치가 늦게 끝나도 현재 결정을 되돌릴 수 없다.

- 발화 상태 enum은 `NOREFLECT`, `REFLECT`, `SKIP`이다. 배치 대상은 최근 5분에 한정되지 않고 미처리 발화·`processed_at`이 없는 그래프 이벤트다.
- 기본 간격은 300초이며 이는 실행 설정이지 모든 memory의 최대 갱신 지연 보장이 아니다.
- 기존 room 단위 PostgreSQL advisory lock으로 중복 배치를 방지한다. Fact/Link/Memory/Topic 기록이 모두 성공한 transaction에서만 완료 상태를 갱신한다.
- 구조화 결과는 provenance와 관계 규칙, fact 중복을 검증한다. 실패 시 부분 저장·처리 완료 표시를 금지하고 재처리 가능성을 보존한다.
- 예외: API timeout, 잘못된 JSON, batch backlog, concurrent scheduler, 서버 재시작, 중간 DB 실패.
- 검증: 동일 batch 재처리, lock 충돌, 원자성, fact 출처 정확성, 최신성/누락률.

### NX-R06. Graph / Part Node / Snapshot

- Node/Edge는 기존 ORM·enum·repository를 재사용한다. Part Node 별도 모델/테이블을 만들지 않는다. 모든 endpoint는 같은 room에 속하고 active 상태여야 한다.
- parent-child type 규칙 및 edge label의 기존 의미를 유지한다. 중복 edge, 임의 node type/ID/room 변경을 금지한다. `used_in_generation`은 edge label로 표현하지 않는다.
- [파트 노드 생성](../app/service/graph/part_node_service.py)은 부모와 서브그래프가 없는 독립 `NodeType.PART`를 만든다. 노드, 스냅샷, 이벤트를 한 트랜잭션으로 저장한다. 이후 PROPERTY와 연결할 때 해당 서브그래프에 편입한다([회귀 사례](../tests/test_part_node_api.py)).
- 읽기: active + 해당 room + 실제 Part 타입. PATCH: 전달한 mutable 필드만 변경하고 생략 필드를 null로 덮어쓰지 않는다. 삭제: 기존 soft-delete 및 descendant/connected edge cascade 규칙 적용.
- mutation 후 DB 기반 snapshot을 기존 builder로 생성하고, pending 변경 조회에 필요한 flush를 수행한다. Property의 생성 상태와 필요한 부모 반영을 기존 규칙대로 유지한다.
- Node/Edge/required snapshot은 중간 실패 시 원자적으로 rollback한다. 이벤트 준비/전달 시점은 기존 구현을 확인하고 유령 이벤트·누락·중복 방지를 별도로 검증한다. DB transaction이 네트워크 전달까지 원자적으로 보장한다고 가정하지 않는다.
- REST와 WS는 공통 서비스를 사용하며, 단순 graph CRUD에 AI 생성을 끼워 넣지 않는다.
- 검증: 생성/조회/PATCH/삭제, 없는·삭제된·타 room parent, 금지 parent type, immutable 필드, descendant/edge 삭제, snapshot 일치, rollback, 필요한 이벤트 1회 전달.
- 위치: `app/model/graph.py`, `app/repository/graph_repository.py`, `app/service/graph/`, `app/api/ws_room_event.py`, `app/schema/graph/`.

### NX-R07. 가이드 및 생성 결과 전달

- 실제 `AlertType`/`AlertStatus`와 WS payload를 사용한다. 현재 status enum: `PENDING`, `SHOWN`, `DISMISSED`, `RESOLVED`. 알림 생성·전송·사용자 확인을 구분하며 전송 성공만으로 유용성을 판단하지 않는다.
- 2D/3D 생성 요청은 장기 job 결과와 실시간 Agent 경로를 구분한다. `job_id`로 완료/실패를 추적하고 외부 응답과 asset 저장이 성공했는지 검증한다.
- REST/WS 기존 응답 wrapper와 오류 체계, response 대상 및 설정을 유지한다. 기본 broadcast 설정은 false이므로 모든 사용자 동시 수신을 보장하지 않는다.
- 중복 요청, timeout, 외부 API 실패, MinIO 저장 실패, 지연·순서 역전·재접속을 검증한다. 미정의 재시도 및 보상 정책은 Issue에서 확정한다.

## 3. 데이터 생명주기 및 보안

발화 수집 → 구조화·관계/근거 연결 → Memory/Graph 저장 및 조회 → 필요한 시점의 가이드/리포트. Fact의 상태 변화는 과거 주장을 현재 확정 사실로 잘못 사용하지 않도록 해야 한다. 보존기간·원본 발화 삭제·내보내기·백업 복구 정책은 확인된 팀 결정에 따르며 현재 문서가 새 정책을 임의 지정하지 않는다.

- 실사용 회의 데이터의 저장/재사용/외부 LLM·tracing 전송은 권한과 목적을 확인한다. 평가 데이터는 synthetic 또는 승인된 비식별 자료를 사용한다.
- 리포트 HTML API는 확인한 코드에서 UUID URL 접근 방식 및 noindex/no-referrer/no-store를 사용한다. URL 자체를 민감정보처럼 보호하며 향후 접근 제어 강화는 별도 결정한다.
- 데이터 및 enum 변경은 버전·migration·기존 자료 보존·rollback 및 Unity 계약을 검증한다.

## 회의 근거 검색

[검색과 인용 규칙](evidence-retrieval.md)에 따라 현재 방과 판단 시점의 원문만 사용한다. 내부 검증 결과는 직접 노출하지 않는다. 직접 요청은 요청자에게만 답하고 Agent가 제안한 검색은 해당 방장의 제안별 승인을 한 번만 사용한다. 설계 결정 확정과 검색 승인은 분리한다.
