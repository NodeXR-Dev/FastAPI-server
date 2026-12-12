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
| Agent | `app/service/agent/` | RealtimeAgentGraph, ReflectionBatchGraph, routing/guard/retrieval; 세부 경로는 실제 파일 탐색 |
| Reflection scheduler | `app/service/agent/reflection_scheduler.py` | 주기, 처리 대상, 생명주기 |
| Domain model | `app/model/memory.py`, `app/model/enum.py`, `app/model/graph.py`, `app/model/room.py` | 발화, Topic, Fact, Memory, 노드/관계, room |
| Graph | `app/service/graph/`, `app/repository/graph_repository.py`, `app/converter/graph_converter.py` | graph mutation, snapshot, 조회 |
| Generation | `app/service/generation/`, `app/api/generation.py` | prompt, 2D/3D job, asset 저장 |
| Realtime delivery | `app/service/websocket/connection_manager.py`, `app/schema/websocket/` | 연결 및 이벤트 전달 |
| Report | `app/api/report.py`, `app/service/report/`, `app/templates/` | 비동기 리포트, HTML 조회 |
| Common | `app/core/`, `app/db/`, `app/alembic/` | 설정·예외·logging/performance·DB·migration |

Hot path: `UTTERANCE_CREATE` → 정규화/embedding/발화 저장 → Topic routing → trigger/guard/recall → 기존 생성 서비스 enqueue 또는 가이드 → 응답. 생성 완료 대기는 hot path와 분리한다. 세부 분기 및 응답 대상은 설정과 코드 확인이 필요하다.

Cold path: lifespan scheduler → 미처리 발화 및 GraphEvent 선택 → topic-scoped context → 구조화 출력·provenance 및 중복 검증 → 단일 서비스 transaction → 완료 상태 갱신. room 단위 advisory lock 및 rollback을 유지한다.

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
| 단위/통합/E2E | 현재 테스트 디렉터리·의존성·CI를 찾아 실제 명령 확정 | 확인 전 pytest 설정·통과 수를 단정하지 않음 |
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

## 6. CI/CD, 배포 및 장애 대응

실제 워크플로·배포 대상·승인 주체는 작업 전 저장소 설정에서 확인한다. 현재 문서는 배포 실적이나 CI 통과를 주장하지 않는다.

- 배포 전: 관련 회귀 검사, benchmark guardrail, migration, secret 관리, 외부 API 예산과 health check, 기존 이미지/DB 복구점 확인.
- 배포 후: root/REST/WS, DB/MinIO, Agent/Reflection, 생성 작업 및 보고서 smoke test; latency·error rate·backlog 관찰.
- 장애: `docker compose logs backend`, 기존 logger/performance tracker, 승인된 LangSmith trace에서 room/event/trace/job ID 및 시간·단계를 확인. embedding 다운로드 실패, DB/MinIO 연결, LLM timeout, 배치 backlog, job 오류를 구분한다.
- 오류 재현 시 비밀키·회의 원문·report 접근 UUID를 공개하지 않는다. rollback/restore는 승인된 격리 환경에서 검증 후 시행한다.
