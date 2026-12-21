# NodeXR 개발·배포 안내

기준: `NodeXR-Dev/FastAPI-server`의 `develop` 브랜치에서 확인한 README, AGENTS.md, Dockerfile, docker-compose.yml, requirements.txt, app/core/config.py, app/main.py 및 관련 코드. 2026-12-12 문서 초안이며 서버 기동·테스트·벤치마크는 이 작성 과정에서 실행하지 않았다. 이후 작업 시 실제 SHA와 현재 코드로 갱신한다.

## 1. 개발 환경과 실행

- Dockerfile은 Python 3.11-slim, CPU용 PyTorch, `jhgan/ko-sroberta-multitask` 사전 로드를 사용한다. Docker Compose는 PostgreSQL 16(pgvector) 및 MinIO를 포함한다. Unity/Photon 버전과 실제 배포 환경은 클라이언트 저장소/배포 설정에서 확인한다.
- `requirements.txt`에 대부분의 버전 pin이 없다. 실험에서는 Python, pip freeze, 모델 revision, Docker 이미지 ID, CPU/GPU/RAM, OS를 기록한다. 기존 환경을 임의 업데이트하지 않는다.
- 필수 환경 변수는 `app/core/config.py`가 기준이다. 확인한 브랜치에 `.env.example`은 없었다. 실제 코드에서 required/default 여부를 확인하고 `.env`에 로컬 전용 값을 설정한다.

| 구분 | 설정 항목 |
|---|---|
| DB | `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `DATABASE_URL`, `DB_ECHO` |
| Storage | `MINIO_ENDPOINT`, `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY`, `MINIO_BUCKET_2D_ASSETS`, `MINIO_SECURE`, `MINIO_PUBLIC_BASE_URL` |
| AI | `OPENAI_API_KEY`, `GEMINI_API_KEY`, `MESHY_API_KEY`, 모델명 및 timeout |
| Agent | `AGENT_LLM_MODEL`, `TOPIC_ROUTING_MODE`, `TOPIC_SIMILARITY_THRESHOLD`, `AGENT_RETRIEVAL_TOP_K`, `AGENT_GUARD_GATING_MODE`, `AGENT_WAKE_WORD_REQUIRED` 등 |
| Reflection | `REFLECTION_BATCH_ENABLED`, `REFLECTION_BATCH_INTERVAL_SECONDS`, batch size/timeout/backoff 관련 설정 |
| Trace | `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`, `LANGSMITH_ENDPOINT` |

Compose 내부의 DB/MinIO 호스트는 서비스명 `postgres`, `minio`이며 호스트 실행 시 주소가 달라진다. DB URL driver 및 credential 일치 여부는 `app/db/session.py` 및 Compose를 확인한다. 외부 API의 실제 호출에는 승인된 키가 필요하다. 개발 기본 credential을 배포에 사용하지 않는다. `.env` 및 로그를 커밋하지 않는다.

```bash
docker compose up -d postgres minio
docker compose build backend
docker compose run --rm backend python -m alembic -c app/alembic.ini upgrade head
docker compose up -d backend
docker compose ps
docker compose logs --tail=100 backend
curl http://localhost:8000/
```

위 명령은 확인된 구성에 맞춘 실행안이다. 실제 로컬 실행 여부는 별도 기록한다. 기존 README의 직접 실행 migration 명령은 `PYTHONPATH=. alembic -c app/alembic.ini upgrade head`이다. DB가 ready인지 먼저 확인하고 테스트 환경에서 수행한다. 현재 Dockerfile의 `--reload`는 개발용이며 운영 적용 전에 제거 여부를 검토한다.

## 2. 구조와 호출 흐름

| 영역 | 코드 위치 | 책임 |
|---|---|---|
| 진입점 | `app/main.py`, `app/api/ws_room_event.py`, `app/api/` | lifespan, router, REST/WS 이벤트 |
| Utterance | `app/service/utterance/`, `app/repository/utterance_repository.py` | 정규화, embedding, 저장 |
| Agent | [RealtimeAgentGraph](../app/agent/graph/realtime_agent_graph.py), [ReflectionBatchGraph](../app/agent/graph/reflection_batch_graph.py), `app/service/agent/` | 실시간 분기, 근거 조회, 결과 처리, 배치 실행 |
| Reflection scheduler | `app/service/agent/reflection_scheduler.py` | 주기, 처리 대상, 생명주기 |
| Domain model | `app/model/memory.py`, `app/model/enum.py`, `app/model/graph.py`, `app/model/room.py` | 발화, Topic, Fact, Memory, 노드/관계, room |
| Graph | `app/service/graph/`, `app/repository/graph_repository.py`, `app/converter/graph_converter.py` | graph mutation, snapshot, 조회 |
| Generation | `app/service/generation/`, `app/api/generation.py` | prompt, 2D/3D job, asset 저장 |
| Realtime delivery | `app/service/websocket/connection_manager.py`, `app/schema/websocket/` | 연결 및 이벤트 전달 |
| Report | `app/api/report.py`, `app/service/report/`, `app/templates/` | 비동기 리포트, HTML 조회 |
| Common | `app/core/`, `app/db/`, `app/alembic/` | 설정·예외·logging/performance·DB·migration |

### 현재 Agent 호출 흐름

- **실시간** — [WebSocket](../app/api/ws_room_event.py)이 `UTTERANCE_CREATE`를 받으면 [AutoUtteranceService](../app/service/utterance/auto_utterance_service.py)가 권한 확인, 정규화, 임베딩, 발화 저장과 Topic 배정을 거쳐 커밋한다. 이후 RealtimeAgentGraph가 조건에 따라 Memory Guard, 결정 근거 조회, 갈등 조회, 생성 요청을 실행하고 결과를 모은다. 기본 설정에서 잡음 필터는 판정만 기록하고, 호출어 유무에 따라 명령 처리와 일반 발화 검증을 구분한다.
- **배치** — [ReflectionScheduler](../app/service/agent/reflection_scheduler.py)가 방 단위 잠금을 획득하면 ReflectionBatchGraph가 미처리 발화와 그래프 이벤트를 읽고 관련 맥락을 조회한다. 분석 결과의 출처와 중복을 검증한 뒤 Fact, 관계, Memory, Topic 요약과 입력 처리 상태를 한 트랜잭션에서 기록한다.

### Agent 최종 설계

2026-12-16에 정한 구현 목표다. 위의 현행 경로와 [도메인 규칙](DOMAIN_RULES.md)은 `develop`의 [5435fa9](https://github.com/NodeXR-Dev/FastAPI-server/tree/5435fa9c41dcffdb6319b9350df5a9193aeac4ed)을 기준으로 한다. 아래 상태명과 취소 API는 설계안이며, 모델과 알고리즘은 비교 실험 후 선택한다.

중앙 **LangGraph Orchestrator**가 한 발화에서 필요한 작업을 선택하고 전문 모듈의 결과를 모은다(D09). 실시간 경로는 다음 발화에 필요한 맥락을 즉시 갱신하고, Reflection Agent는 누적된 근거와 상태를 재검증한다. 방장의 최신 확정은 두 경로 모두에서 우선한다.

```mermaid
flowchart TD
    U["Unity XR · 음성 인식 결과"] --> F["FastAPI · 권한 확인 및 발화 전처리"]
    F --> I["Intent Classifier · 의도와 입장"]
    F --> E["Embedding · 유사 Topic 검색"]
    I --> T["Topic Router / Tracker · 배정과 전환 판단"]
    E --> T
    T --> O["LangGraph Orchestrator"]
    O --> W["Working Memory Manager · 최신 주장과 결정 후보"]
    W --> R["Evidence Retriever · 근거 조회와 검증"]
    R --> G["Memory Guard · 충돌 후보 판별"]
    G --> P["Intervention Policy · 개입 시점 선택"]
    P --> A["Unity · WebSocket"]
    R --> D["직접 요청 또는 방장 승인 후 답변"]
    D --> A
    O -->|생성 요청| X["Tool Executor · 2D / 3D 작업 시작"]
    X --> J["Generation Job · Gemini / Meshy"]
    J --> A
```

#### 발화에서 회의 맥락까지 (D01)

- **Preprocessing**은 STT 텍스트를 정규화하고 직전 발화와 함께 판단한다. 의미 없는 잡음은 저장과 모델 호출을 건너뛴다. “응”, “네”, “좋아”는 직전 제안이나 결정 질문에 대한 응답이면 해당 주장에 연결한다. 단순 맞장구로 새 Topic을 만들거나 결정을 확정하지 않는다.
- **Intent Classifier**는 발화 행위와 입장, 대상 주장을 추정한다. Orchestrator가 실행할 작업은 별도로 선택한다. 의도 분류와 임베딩 계산은 병렬로 진행한다.
- **Topic Router**는 계층 없는 Topic 후보를 임베딩으로 찾고 주제 하나(Primary)와 관련 주제들(Related)을 배정한다. 의도 분류와 후보 재정렬에 LAYA를 각각 검증한다.
- **Topic Tracker**는 발화 수와 경과 시간을 함께 제한한 구간에서 주제별 비율, 중심 벡터와의 유사도, 전환 지속성을 본다. 회의의 중심 주제 하나와 보조 주제를 추적한다. 새 주제는 발화 수와 응집도를 확인하고 모호할 때만 LLM을 사용한다. 중심 벡터는 누적 평균·EMA·Dual Centroid를, 전환 감지는 규칙·EWMA와 히스테리시스·ADWIN·BOCPD를 비교한다([#80](https://github.com/NodeXR-Dev/FastAPI-server/issues/80)).

#### 누가 어떤 근거를 볼 수 있는가 (D02, D06)

모든 경로에서 현재 회의의 접근 가능한 데이터만 사용한다. 판단 시점 이후의 발화는 제외한다.

| 목적 | 실행 조건 | 결과 사용 |
|---|---|---|
| Memory Guard의 내부 검증 | 자동 조회 | 충돌 판별에 사용한다. 조회만으로 과거 자료를 사용자에게 보내지 않는다. |
| 사용자가 직접 요청한 근거 검색 | 즉시 실행 | 결정·갈등의 근거와 원문 출처를 요청자에게 제시한다. |
| Agent가 먼저 제안한 사용자용 검색 | 방장 승인 후 실행 | 승인한 검색의 결과를 권한 범위에서 제시한다. |

**Evidence Retriever**는 Topic과 주변 발화로 질의를 만든다. Design Fact와 원본 발화를 어휘 검색과 벡터 검색으로 찾고, 역순위 융합(RRF)으로 순위를 합친 뒤 재정렬과 상위 K개·최소 점수 조건을 적용한다. Fact Graph에서 인접 관계를 한 단계(1-hop) 따라가 원문을 대조한다. 근거가 부족하면 같은 회의 안에서 후보를 넓히거나 판단을 보류한다([#81](https://github.com/NodeXR-Dev/FastAPI-server/issues/81)).

검색과 모순 탐지가 공유하는 **자연어 추론(NLI) 모델**는 문장 쌍의 함의·중립·모순을 추정한다. 검색은 출처와 실제 지지·반박 관계를 검증하고, **Memory Guard**는 대상·속성·조건·수치·단위·시점과 유효한 결정 상태를 대조한다. 명시적 규칙으로 판단하기 어려울 때 LLM을 사용한다. 단순 대안, 명시적 결정 변경, 논리적 모순, 결정·제약 위반을 구분한다([#79](https://github.com/NodeXR-Dev/FastAPI-server/issues/79)).

**Intervention Policy**는 충돌 후보의 신뢰도와 심각도, 발화 빈도, 주제, 미해결 논쟁, 최근 알림과 사용자 반응을 보고 즉시 알림·보류·묶음·생략 중 하나를 선택한다. 경고를 보내도 결정 상태는 바뀌지 않는다. 규칙으로 시작해 알림 부담과 중요 경고 누락을 측정하고, 이후 Contextual Bandit과 강화학습을 검토한다([#82](https://github.com/NodeXR-Dev/FastAPI-server/issues/82)).

#### 기억 갱신과 결정 확정 (D03, D04, D05, D10)

PostgreSQL과 pgvector를 우선 사용한다. [방장 승인 서비스, 배치 재시도와 DB 적용·복구 절차](working-memory.md)를 참고한다. 원본, 실시간 판단, 장기 기억은 서로 다른 역할을 맡는다([#83](https://github.com/NodeXR-Dev/FastAPI-server/issues/83)).

```mermaid
flowchart TD
    R["Raw Memory · 발화 원문과 그래프 이벤트"] -->|실시간| W["Working Memory · 최신 주장과 결정 후보"]
    W --> H["방장 확인 · 합의 후보 승인 또는 거절"]
    H --> W
    R -->|미처리 입력| B["Reflection Agent · 5분 주기와 중요 이벤트"]
    W --> B
    B -->|중복 및 출처 검증| S["Semantic Memory · 결정과 제약 및 Topic 요약"]
    B -->|주장과 원문 연결| G["Fact Graph · 관계 테이블"]
```

- **실시간 상태**는 제안(`PROPOSED`) → 합의 후보(`PENDING_CONFIRMATION`) → 방장 승인(`CONFIRMED`) 또는 거절(`REJECTED`)로 전이한다. 철회한 제안도 `REJECTED`로 남긴다. 잠정 상태는 검색할 수 있고, 결정 위반의 기준에는 현재 유효한 `CONFIRMED`만 사용한다.
- **충돌 처리**는 같은 대상과 조건에서 방장의 최신 확정 → 배치 검증 결과 → 실시간 잠정 추론 순으로 적용한다. 새 결정이 승인되면 이전 결정은 `SUPERSEDED`로 남긴다. 배치가 뒤늦게 끝나도 더 최근의 확정을 덮어쓰지 않는다.
- **Reflection Agent**는 기본 5분마다 미처리 입력을 처리한다. 미해결 논쟁을 남긴 주제 전환이 확정되거나, 중요한 결정 변경이 확정되거나, 회의가 종료되거나, 사용자가 정리를 요청하면 관련 Topic의 미처리 입력을 추가로 처리한다. 정기 실행과 추가 실행에 같은 방 단위 잠금과 트랜잭션 규칙을 적용한다([NX-R05](DOMAIN_RULES.md#nx-r05-실시간reflection-배치)).
- **Fact Graph**는 지지(`SUPPORTS`), 모순(`CONTRADICTS`), 이의 제기(`CHALLENGES`), 대체(`SUPERSEDES`), 제약(`CONSTRAINS`), 원문 출처(`SOURCE_OF`)를 구분한다. 구현 시 기존 [상태·관계 enum](../app/model/enum.py)과 [Fact 및 발화 연결 모델](../app/model/memory.py)에 대응시킬 항목을 검토한다.

다음 발화에서는 Working Memory와 장기 기억을 함께 조회하고 Fact Graph로 원문을 확인한다. 예를 들어 방장이 의자 폭을 30cm로 확정하면 다음 배치 전에도 그 결정을 조회한다. “50cm도 검토하자”는 대안이고, “50cm로 그대로 제작해”는 충돌 후보다. 방장이 50cm로 변경을 승인하면 30cm는 이력으로만 검색한다. 이전 배치가 늦게 끝나도 50cm가 현재 기준이다.

#### 2D·3D 생성과 실행 중단 (D08)

**Tool Executor**는 유효한 생성 요청을 즉시 실행한다. 같은 발화에서 필요한 Memory Guard와 생성 작업은 병렬로 진행한다. Unity는 작업별 `job_id`를 받아 **실행 중단** 버튼을 활성화한다.

1. 생성 작업은 `PENDING` → `RUNNING` → `COMPLETED` 또는 `FAILED`로 진행한다. 정상 완료 시 자산을 MinIO에 저장하고 기존 `2D_GENERATED` 또는 `3D_GENERATED` 이벤트에 같은 `job_id`를 담는다.
2. 중단 버튼을 누르면 Unity가 `POST /api/generations/{job_id}/cancel`에 `room_id`와 `user_id`를 보낸다. 서버는 사용자 권한과 작업 소속을 확인하고 대기·실행 중인 작업을 `CANCEL_REQUESTED`로 전환한다.
3. **Cancellation Handler**는 지원되는 외부 API의 취소를 시도한다. 외부 연산을 멈출 수 없어도 취소가 접수된 작업의 결과 반영을 차단하고 `CANCELLED`로 종료한다. 늦게 도착한 결과로 기존 이미지·모델·Graph Snapshot을 덮어쓰거나 완료 이벤트를 보내지 않는다.
4. 시작·진행·취소·실패를 알리는 WS 이벤트 설계안은 `GENERATION_STARTED`, `GENERATION_PROGRESS`, `GENERATION_CANCELLED`, `GENERATION_FAILED`다. 취소와 완료가 겹쳐도 한 작업에 하나의 최종 상태만 남도록 검증한다.

현재 [REST 생성 경로](../app/api/generation.py)는 요청의 `job_id`를 전달하지만 [Agent 생성 어댑터](../app/service/agent/asset_generation_adapter.py)는 두 작업 모두 `job_id=None`으로 시작한다. 중단 기능을 구현하려면 Agent 경로에서도 작업 ID를 발급해 Unity에 전달하고, 기존 [WS 계약](../app/schema/websocket/ws_event.py)과의 호환성을 확인해야 한다.

#### 회의 재생과 평가 (D07)

첫 단계는 가상 시계로 발화와 그래프 이벤트를 순서대로 재생하는 **Open-loop** 평가다. Agent의 응답이 다음 입력을 바꾸지 않도록 고정하고 실제 서비스 계층을 호출한다. 정답과 미래 입력을 숨긴 채 모듈 출력, 실행 경로, 중간 상태, 최종 기억, 전체 작업 성공 여부를 대조한다. 자동 채점 결과는 사람이 검토한다.

결정 변경 직후의 잘못된 경고, 승인 전 검색 결과 노출, 취소 뒤 늦게 도착한 생성 결과를 회귀 시나리오에 포함한다. JSON/CSV에 결과를 남기고 GitHub Actions에서 회귀를 확인한다. LangSmith에는 승인된 비식별 자료만 사용한다. 사용자 반응에 따라 다음 발화가 달라지는 Closed-loop 평가는 후속 단계다. 지표와 실험 조건은 [평가 지침](EVALUATION.md)과 [#78](https://github.com/NodeXR-Dev/FastAPI-server/issues/78)을 따른다.

## 3. 확인된 설정과 문서 차이

| 항목 | 확인한 코드 기본값/구현 | 주의 |
|---|---|---|
| Embedding | `jhgan/ko-sroberta-multitask` / 대표 ORM Vector(768) | `EMBEDDING_DIM` 설정은 1536. 실제 사용처·DB schema 검증 필요 |
| Topic routing | `embedding`, threshold `0.25` | 기존 README의 0.75는 현재 기본값 아님 |
| Retrieval | top-k 5 | 실제 배포 설정 override 확인 |
| Guard | threshold 0.8, gating mode `llm` | annotation mode와 별도 실험 가능 |
| Wake word | 기본 true (`노드베어`) | 호출형 recall/generation 적용 범위 코드 확인 |
| Reflection | 300초, 최대 발화/그래프 이벤트 각각 200, batch LLM timeout 60초 | backlog가 있어 최근 5분보다 오래된 입력도 처리 |
| Async / broadcast | 기본 false | 실제 Unity/배포 설정에 따라 결과 범위 다름 |
| Meshy | poll timeout 900초, target polycount 30000 | job 완결 및 retry 정책 별도 확인 |
| Trace | LangSmith 기본 off | 외부 전송 및 trace payload 비식별 검토 |

설정값은 실험 조건이지 실측값이 아니다. 과거 아키텍처의 E5-small/KLUE RoBERTa-small과 현재 적용 모델을 혼동하지 않는다.

## 4. 테스트 및 정량 검증

| 검사 | 명령/방법 | 상태 |
|---|---|---|
| Python syntax | `python -m compileall -q app` | 사용 가능 후보, 작성 시 미실행 |
| 단위/통합 | `bash scripts/test_regression.sh tests` | 신규 REST·WS 시나리오만 실행하려면 마지막 인자를 `tests/regression`으로 바꾼다. |
| Topic threshold | `DB_ECHO=False PYTHONPATH=. venv/bin/python scripts/sweep_topic_threshold.py` | 기존 측정 문서에 기록된 명령, 이번 미실행 |
| Migration | `PYTHONPATH=. alembic -c app/alembic.ini upgrade head` | README에 기록, 격리 DB에서 검증 |
| Build | `docker compose build backend` | Dockerfile/Compose 기반, 이번 미실행 |
| Smoke | `curl http://localhost:8000/` | root route 확인, 실제 기동 후 실행 |

- `git status`, `git rev-parse HEAD`, `git ls-files`로 대상과 기존 test/CI/benchmark를 먼저 조사한다. 실패 유형별 테스트, real DB/pgvector integration, WS replay, 실제 Unity 연동을 구분한다.
- 새 benchmark는 기존 스크립트와 테스트 구조를 우선 재사용한다. baseline/candidate 별도 checkout, 격리 DB, 동일 dataset·환경으로 실행한다. 정량 검증 절차/지표는 [EVALUATION.md](EVALUATION.md)에 따른다.
- 단위 테스트는 외부 API mock, 품질 검증은 고정 모델 또는 승인된 실 API, E2E는 실제 연동 조건을 명시한다. p95 등 수치를 실제 실행 없이 작성하지 않는다.

## 5. 데이터·호환성

- DB migration은 모델과 기존 Alembic revision을 확인해 새 revision으로 관리한다. 운영 DB에 바로 적용하지 않는다. backup/restore 검증 및 다운타임/rollback 범위를 명시한다.
- 임베딩 모델 변경 시 vector dimension, model version, normalization, cosine distance, 인덱스 및 재임베딩 절차를 검증한다. 현재 `EMBEDDING_DIM`과 ORM 불일치가 실제 오류인지 별도 재현할 것.
- WS event 및 REST schema는 Unity 계약을 확인하고 필요 시 이전 버전 호환 경로를 마련한다. 동일 room 및 데이터 권한, graph snapshot consistency를 회귀 검증한다.

### 회귀 테스트 실행 환경

Python 3.12 가상환경에서 `python -m pip install -r requirements.txt pytest==9.2.0`을 실행한다. CPU 환경에서는 먼저 워크플로와 동일하게 CPU용 torch를 설치한다. 테스트 스크립트는 더미 키를 사용하고 모델 다운로드와 LangSmith 추적을 끈다.

로컬 기본값은 테스트별 임시 SQLite다. `.github/workflows/regression.yml`은 develop, main 대상 PR에서 PostgreSQL 16과 pgvector를 띄우고 `NODEXR_CI_POSTGRES=1`로 테스트별 스키마를 사용한다. 실패해도 JUnit XML을 업로드한다. 실패 재현에는 `bash scripts/test_regression.sh tests/regression -k unavailable_parent`처럼 pytest 인자를 붙인다. Unity 기기, 실제 모델 출력, MinIO 네트워크 동작은 별도 검증 대상이다.

## 6. CI/CD, 배포 및 장애 대응

실제 워크플로·배포 대상·승인 주체는 작업 전 저장소 설정에서 확인한다. 현재 문서는 배포 실적이나 CI 통과를 주장하지 않는다.

- 배포 전: 관련 회귀 검사, benchmark guardrail, migration, secret 관리, 외부 API 예산과 health check, 기존 이미지/DB 복구점 확인.
- 배포 후: root/REST/WS, DB/MinIO, Agent/Reflection, 생성 작업 및 보고서 smoke test; latency·error rate·backlog 관찰.
- 장애: `docker compose logs backend`, 기존 logger/performance tracker, 승인된 LangSmith trace에서 room/event/trace/job ID 및 시간·단계를 확인. embedding 다운로드 실패, DB/MinIO 연결, LLM timeout, 배치 backlog, job 오류를 구분한다.
- 오류 재현 시 비밀키·회의 원문·report 접근 UUID를 공개하지 않는다. rollback/restore는 승인된 격리 환경에서 검증 후 시행한다.

## 회의 근거 검색 개발 및 검증

[서비스 호출과 마이그레이션, NX-E05·NX-E06 재현 절차](evidence-retrieval.md)를 참고한다. 검색 제안 테이블을 사용하는 브랜치는 #80과 #83의 Alembic head 통합이 필요하다.
