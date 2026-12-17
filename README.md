# NodeXR FastAPI Server

NodeXR은 사물 제작·디자인 회의에서 발생하는 아이디어, 결정사항, 제약조건과 논쟁점을 XR 공간에서 공유하고 회의 맥락을 다시 활용하도록 돕는 AI 협업 서비스다. 이 저장소는 발화·노드 그래프·Semantic Memory·AI 가이드 및 2D/3D 생성의 백엔드 처리를 담당한다.

## 주요 기능

아래는 `develop` 브랜치의 README 및 확인한 코드에 근거한 서버 기능이다. 실제 배포·Unity 화면 동작·정량 성능을 모두 확인했다는 의미는 아니다.

- Room/User/RoomMember 기반 협업 세션 및 발화 수집
- 실시간 발화 정규화·임베딩·Topic 배정 및 다중 trigger 기반 Realtime Agent
- 과거 결정·제약·갈등 근거 검색, Memory Guard, Topic Drift 관련 가이드
- 5분 주기 Reflection Batch: 미처리 발화/그래프 이벤트를 Design Fact, Semantic Memory, Topic 요약으로 구조화
- Node/Edge 변경, Graph Snapshot 및 History 관리
- 2D 이미지·3D 모델 생성 요청과 비동기 완료 이벤트, MinIO 자산 저장
- 회의 리포트 생성 및 조회 API

## 기술 스택

| 영역 | 기술 |
|---|---|
| XR Client | Unity, Photon (프로젝트 구성) |
| Backend | Python 3.11(Docker 기준), FastAPI, Pydantic, SQLAlchemy, Alembic |
| Agent/AI | LangChain, LangGraph, OpenAI, Google GenAI, Meshy, Sentence-Transformers |
| Storage | PostgreSQL 16 + pgvector, MinIO |
| Realtime | WebSocket |
| Infra/Observability | Docker Compose, LangSmith(선택), 기존 performance tracker |

## Architecture

아래 그림은 현재 서버의 호출 흐름이다. [Agent 최종 설계](docs/DEVELOPMENT.md#agent-최종-설계)에서 실시간 판단과 5분 배치의 역할, 검색 승인 기준, 결정 변경과 2D·3D 생성 중단 흐름을 확인할 수 있다.

```mermaid
flowchart TD
    U[Unity / Photon] -->|REST / WebSocket| API[FastAPI]
    API --> P[발화 정규화 및 임베딩]
    P --> T[Topic routing 및 발화 저장]
    T --> R[RealtimeAgentGraph]
    R --> Q[근거 검색 / Memory Guard]
    R --> J[2D / 3D 생성 요청]
    R --> W[WebSocket 응답]
    W --> U
    T --> DB[(PostgreSQL / pgvector)]
    Q --> DB
    DB --> B[ReflectionBatchGraph - 기본 5분]
    B --> DB
    J --> AI[OpenAI / Gemini / Meshy]
    J --> S[(MinIO)]
    J --> W
    API --> G[Graph / Snapshot / History / Report]
    G --> DB
```

첨부된 기존 아키텍처 구상과 현재 코드의 모델은 구분한다. 확인한 `embedding_service.py`는 `jhgan/ko-sroberta-multitask`를 사용하며, 메모리 ORM의 대표 벡터는 768차원이다. 모델 전환은 검증 후 반영한다. 기존 README의 Topic threshold 예시 0.75와 현재 설정 기본값 0.25에는 차이가 있다.

## 빠른 시작

실행 전 [개발 안내](docs/DEVELOPMENT.md)에서 필수 환경 변수를 확인하고 로컬 테스트용 `.env`를 준비한다. 아래는 기존 Docker 설정과 README에서 확인한 구성에 따른 명령이며 이 문서 작성 시 실제 서버 기동은 수행하지 않았다.

```bash
docker compose up -d postgres minio
docker compose build backend
docker compose run --rm backend python -m alembic -c app/alembic.ini upgrade head
docker compose up -d backend
curl http://localhost:8000/
```

- API 문서: `http://localhost:8000/docs`
- 정상 응답 예: `{"message":"NodeXR server running"}`
- WebSocket: `/ws/rooms/event` (payload·권한은 실제 스키마 참고)
- MinIO console: `http://localhost:9001` (로컬 전용)

## 기술 고도화 및 검증

현행 시스템의 실제 문제를 baseline으로 측정하고, 대안 비교를 통해 정확도·검색 품질·응답 지연·비용·안정성을 개선한다. 아래는 연구 후보이며 구현 또는 성과를 보장하지 않는다.

- 발화 의도 분류, Topic routing/Drift 개선
- NLI·시간적 맥락 기반 논리적 모순 탐지 및 근거 검색
- Hybrid Search, reranking, 벡터 인덱스 비교
- 알림 정책 최적화, 실시간/배치 Memory trade-off
- 회의 시뮬레이션·replay 및 Agent 평가 자동화

기존 Topic threshold 실측은 [측정 기록](docs/topic-threshold-measurement.md)에 있다. 검증된 성과 및 한계는 [포트폴리오 성과 관리](docs/PORTFOLIO.md)에 정리한다. 신규 수치가 확인되지 않으면 임의로 기재하지 않는다.

## 문서

- [AI 작업 지침](AGENTS.md)
- [개발·배포 안내](docs/DEVELOPMENT.md)
- [코드 컨벤션](docs/CODE_CONVENTIONS.md)
- [도메인·데이터 규칙](docs/DOMAIN_RULES.md)
- [사용자 안내](docs/USER_GUIDE.md)
- [실험 및 정량 평가](docs/EVALUATION.md)
- [포트폴리오 성과 관리](docs/PORTFOLIO.md)
- 진행 중인 결정과 작업은 GitHub Issue/PR에서 관리한다.
