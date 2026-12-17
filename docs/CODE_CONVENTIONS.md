# NodeXR FastAPI 코드 컨벤션

새 기능을 어디에 두고 어떤 이름을 붙일지, 리뷰에서 무엇을 확인할지 정리한다. [기준 코드](https://github.com/NodeXR-Dev/FastAPI-server/tree/afa99728e3d3cbb95ccc3c720dd84fc2ed7ef50c)는 2026-12-17에 확인한 `develop`이다.

**현행**은 실제 코드에서 확인한 구조와 사례다. **권장**은 새 코드와 수정하는 범위에 적용할 기준이다. 기존 파일을 일괄 개명하거나 Unity가 사용하는 필드를 바꾸지 않는다. 도메인 제약은 [도메인 규칙](DOMAIN_RULES.md), 개발 환경과 설계안은 [개발 안내](DEVELOPMENT.md)에서 관리한다.

## 1. 변경할 위치 찾기

### 현행 디렉토리

아래 경로는 저장소 루트 기준이다. 서버 코드는 [app/](../app/)에 모여 있다. 새 파일을 만들기 전에 같은 기능을 처리하는 모듈부터 확인한다.

| 경로 | 역할과 예시 |
|---|---|
| [app/main.py](../app/main.py) | FastAPI 진입점. 라우터와 예외 핸들러를 등록하고 시작 시 임베딩 모델을 로드한다. 배치 스케줄러는 서버 시작·종료에 맞춰 실행하고 중지한다. |
| [app/api/](../app/api/) | REST 요청을 받고 의존성을 주입해 서비스를 호출한다. `ws_room_event.py`는 WS 연결을 등록하고 이벤트를 분기한다. 최종 URL은 `main.py`와 라우터의 경로를 합쳐 확인한다. |
| [app/schema/](../app/schema/) | Pydantic 요청·응답과 기능별 데이터 형식. [websocket/](../app/schema/websocket/)에 공통 이벤트가 있고, [graph/](../app/schema/graph/), [generation/](../app/schema/generation/), [utterance/](../app/schema/utterance/), [agent/](../app/schema/agent/), [report/](../app/schema/report/)에 각 payload가 있다. [room/](../app/schema/room/), [feature/](../app/schema/feature/), [history/](../app/schema/history/)에는 해당 기능의 요청·응답을 둔다. |
| [app/service/](../app/service/) | 업무 규칙, 여러 저장소를 묶는 처리, 외부 호출과 작업 실행을 담당한다. 아래 표에서 기능별 위치를 찾는다. |
| [app/repository/](../app/repository/) | SQLAlchemy 조회와 저장, 회의실 범위와 삭제 상태 필터. `GraphRepository`는 스냅샷 구성과 이벤트 저장도 맡는다. |
| [app/model/](../app/model/) | 테이블, 관계, 제약을 정의하는 ORM과 `enum.py`의 상태·타입. 모델 등록은 `__init__.py`도 확인한다. |
| [app/converter/](../app/converter/) | `GraphConverter`가 조회한 노드와 엣지를 응답 구조로 변환한다. |
| [app/core/](../app/core/) | 설정, 검증, 보안, 로깅, 성능 측정, MinIO 초기화와 WS 공통 도구. [response/](../app/core/response/)에 응답 코드, HTTP·WS 응답 함수와 예외 처리가 있다. |
| [app/db/](../app/db/) | ORM Base, 엔진, 세션 팩토리와 `get_db`, DB 초기화. |
| [app/alembic/](../app/alembic/) | 마이그레이션 환경과 생성 템플릿. [versions/](../app/alembic/versions/)에 변경 이력을 쌓는다. 설정은 [app/alembic.ini](../app/alembic.ini)에 있다. |
| [app/templates/](../app/templates/), [app/static/](../app/static/) | 회의록 HTML과 조회 실패 화면, 브라우저용 WS·2D 테스트 페이지를 각각 보관한다. |
| [tests/](../tests/) | 기능별 테스트. [fixtures/](../tests/fixtures/)는 재사용 입력, [regression/](../tests/regression/)은 실제 라우터와 격리 DB를 사용하는 회귀 시나리오다. |
| [scripts/](../scripts/), [docs/](./) | 테스트 실행, 회의 시나리오, 벤치마크·분석 스크립트와 개발·도메인·평가 문서를 각각 관리한다. |
| [.github/](../.github/) | [ISSUE_TEMPLATE/](../.github/ISSUE_TEMPLATE/)에 협업 양식, [workflows/](../.github/workflows/)에 GitHub Actions 회귀 테스트 정의가 있다. |
| 저장소 루트 | `requirements.txt`와 Docker·Compose·Caddy 설정, `seed_demo.py` 등 개발용 진입 스크립트가 있다. |

### 현행 서비스 구분

| `app/service/` 하위 경로 | 맡은 일 |
|---|---|
| [room/](../app/service/room/) | 회의실 생성, 입장·퇴장, 멤버 상태와 접근 조건 |
| [feature/](../app/service/feature/) | 대화에서 기능 목록 추출, 목록 조회·수정·삭제 |
| [utterance/](../app/service/utterance/) | 자동 발화와 버튼 발화 처리, 전처리, 잡음·호출어 판정, 임베딩, Topic 배정과 키워드 추출 |
| [graph/](../app/service/graph/) | 추출 결과로 그래프 구성, 노드·엣지 변경, 파트 노드·레퍼런스 처리, 재입장 시 그래프 복원 |
| [history/](../app/service/history/) | 스냅샷을 시간순 이력으로 변환하고 누락된 버전 값을 보완 |
| [generation/](../app/service/generation/) | 2D 생성·색상 변경, 3D 생성, 프롬프트 입력 구성, 외부 API 클라이언트와 자산 저장 |
| [agent/](../app/service/agent/) | 근거 검색, 실시간 판단 결과 처리, 배치 스케줄링·검증·저장, 생성 서비스 연결 |
| [report/](../app/service/report/) | 리포트 조회, 회의록 생성 작업, 결정 과정 구성, 기여도 계산과 그래프 배치 |
| [websocket/](../app/service/websocket/) | `connection_manager.py`에서 연결 등록·해제와 메시지 전달을 관리 |

### 현행 Agent 코드 구분

[app/agent/](../app/agent/)는 LangGraph 실행 흐름과 내부 데이터 형식을 관리한다. [app/ai/](../app/ai/)에는 키워드 추출과 이미지 생성 등 개별 기능에서 쓰는 프롬프트가 있다.

| 바꾸려는 내용 | 위치 | 대표 파일 |
|---|---|---|
| 실시간·배치 처리 순서와 분기 | [app/agent/graph/](../app/agent/graph/) | `realtime_agent_graph.py`, `reflection_batch_graph.py` |
| 한 단계의 모델 호출·판단 | [app/agent/node/](../app/agent/node/) | `trigger_router_node.py` |
| 근거 회상·충돌 점검의 세부 흐름과 공통 맥락 | [app/agent/subgraph/](../app/agent/subgraph/) | `memory_guard_graph.py`, `recall_context.py` |
| 그래프 단계 사이에 전달하는 상태 | [app/agent/state/](../app/agent/state/) | `realtime_agent_state.py`의 `RealtimeAgentState` |
| 모델 출력과 내부 결과 검증 | [app/agent/schema/](../app/agent/schema/) | `realtime_agent_schema.py`의 `TriggerResult` |
| Agent 모델 초기화 | [app/agent/llm/](../app/agent/llm/) | `provider.py`의 `get_agent_llm`, `get_batch_llm` |
| Trigger, Topic, Memory Guard, 배치, 회의록 프롬프트 | [app/agent/prompt/](../app/agent/prompt/) | `trigger_prompt.py`, `topic_prompt.py` |
| 키워드·기능 추출, 기능 기반 이미지·색상 변경 프롬프트 | [app/ai/prompts/](../app/ai/prompts/) | `keyword_prompt.py`, `color_change_prompt.py` |

**권장** — 예를 들어 가이드 판단 기준을 바꿀 때는 `app/agent/`에서 판단 단계와 출력 형식을 찾는다. 결과 저장은 `app/service/agent/`, Unity가 받는 필드는 [app/schema/agent/](../app/schema/agent/)에서 확인한다. 모델 출력 필드를 추가해도 클라이언트에 자동으로 노출하지 않는다.

## 2. 파일명과 식별자

**현행** — Python 파일·패키지·함수·변수는 `snake_case`, 클래스는 `PascalCase`, 상수·설정 키·열거형 멤버는 `UPPER_SNAKE_CASE`를 주로 쓴다.

| 대상 | 이름 패턴 | 저장소 예시 |
|---|---|---|
| REST, WS 진입점 | `<기능>.py`, `ws_<대상>.py` | `part_node.py`, `ws_room_event.py` |
| 서비스, 저장소, 변환기 | `*_service.py`, `*_repository.py`, `*_converter.py` | `part_node_service.py` → `PartNodeService`, `graph_repository.py` → `GraphRepository`, `graph_converter.py` → `GraphConverter` |
| 외부 연동, 입력 구성, 작업 실행 | `*_client.py`, `*_builder.py`, `*_task_service.py` | `gemini_image_client.py`, `prompt_context_builder.py`, `image_2d_generation_task_service.py` |
| ORM | 도메인 단위 파일에 관련 엔티티를 묶음 | `model/graph.py`의 `Node`, `Edge`, `SubGraph` |
| REST 스키마 | `request.py`, `response.py` 또는 `<대상>_request.py`, `<대상>_response.py` | `schema/graph/part_node_request.py` → `CreatePartNodeRequest`, `part_node_response.py` → `PartNodeResponse` |
| WS 스키마 | `ws_event_<대상>_payload.py`, `*Payload`, `*WSEvent` | `ws_event_node_payload.py` → `NodeCreatePayload`, `ws_event.py` → `NodeCreateWSEvent` |
| Agent 모듈 | `<기능>_graph.py`, `*_node.py`, `*_state.py`, `*_schema.py`, `*_prompt.py` | `reflection_batch_graph.py` → `ReflectionBatchGraph` |
| 마이그레이션 | `YYYYMMDD_NN_<변경내용>.py` | [20260917_01_meeting_reports.py](../app/alembic/versions/20260917_01_meeting_reports.py) |
| 테스트 | `test_<기능>.py`, `test_<조건과 기대 동작>` | [test_graph_ws.py](../tests/regression/test_graph_ws.py)의 `test_duplicate_edge_is_conflict_without_extra_event` |

**권장**

- 함수명은 동작과 대상을 드러낸다. 조회 실패 시 `None`을 반환하는 `find_active_node_by_id`와 예외를 발생시키는 `_get_active_node_or_raise`처럼 호출자가 실패 방식을 예상할 수 있게 한다.
- 내부 보조 함수에는 `_`를 붙인다. 참·거짓은 `is_active`처럼 조건으로 읽히게 쓰고, 시간은 `elapsed_ms`, `AGENT_LLM_TIMEOUT_SECONDS`처럼 단위를 표시한다.
- `room_id`, `node_id`처럼 타입이 같은 인자를 여럿 받으면 `*` 뒤에 선언해 키워드로 전달한다. 공개 함수의 인자와 반환형을 적고, 값이 없을 수 있으면 `UUID | None`처럼 표현한다.
- 들여쓰기는 공백 4칸으로 맞춘다. 표준 라이브러리, 외부 패키지, `app.*` 절대 import를 빈 줄로 구분한다. 긴 호출은 인자별로 줄을 나누고 마지막 인자에도 쉼표를 둔다.
- 새 마이그레이션은 현재 head를 확인한 후 `revision`과 `down_revision`을 연결한다. 적용된 파일의 내용을 덮어쓰지 않는다.

## 3. 공통 로직과 트랜잭션

### 현행 예시 — 노드 텍스트 수정

| 진입점 | 입력과 검증 | 공통 호출 |
|---|---|---|
| [PATCH /api/part_node/modify](../app/api/part_node.py) | [PartNodeService](../app/service/graph/part_node_service.py)가 활성 회의실과 PART 타입을 확인한다. | `part_node_id`를 `node_id`로, `part_node_text`를 `text`로 전달한다. |
| [WS /ws/rooms/event](../app/api/ws_room_event.py)의 `NODE_TEXT_UPDATE` | `_handle_node_text_update`가 `payload.node_id`를 파싱하고 공백뿐인 `payload.text`를 거른다. | `node_id`와 `text`를 그대로 전달한다. |

두 경로 모두 [GraphInteractionService.update_node_text](../app/service/graph/graph_interaction_service.py)를 호출한다. 이 메서드는 같은 회의실의 삭제되지 않은 노드를 찾고 REFERENCE 타입의 직접 수정을 차단한다. 텍스트 변경을 `flush`한 뒤 스냅샷과 이벤트를 저장하고 `commit`한다. 중간에 실패하면 `rollback`한다.

**권장** — 입력 필드 이름과 전송 방식이 다르면 각 진입점에서 맞춘다. 두 경로에 모두 적용할 변경 규칙은 공통 메서드에 둔다. 재입장 화면에 필요한 조회 항목은 [GraphRestoreService](../app/service/graph/graph_restore_service.py)부터 확인한다. 생성용 스냅샷 범위까지 바뀌지 않도록 두 경로를 따로 테스트한다.

### 현행 세션 경계와 권장 사항

- **REST** — [get_db](../app/db/session.py)는 예외 시 롤백하고 세션을 닫는다. 성공 시 자동 커밋하지 않는다. [그래프 기반 2D 생성](../app/api/generation.py)은 라우터에서 입력 스냅샷을 커밋한 뒤 백그라운드 작업을 등록하는 사례다.
- **WS** — [ws_db_session](../app/core/ws_utils.py)은 정상 종료 시 커밋한다. 일부 서비스는 내부에서 먼저 커밋하므로 외부 롤백으로 이미 저장된 변경까지 취소할 수 없다.
- **권장** — 새 쓰기 작업에서는 하나의 업무 단위를 어디서 커밋할지 정한다. 후속 조회에 변경분이 필요하면 `flush`하고, 중간 저장소 호출에서 임의로 커밋하지 않는다. 백그라운드 작업은 [2D 작업 서비스](../app/service/generation/image_2d_generation_task_service.py)처럼 별도 세션을 열고 닫는다. 저장 후 WS 전송 실패도 별도로 처리한다.

## 4. 주석, docstring, 로그

**현행** — [그래프 변경 서비스](../app/service/graph/graph_interaction_service.py)는 이벤트별 구분 주석을, [그래프 저장소](../app/repository/graph_repository.py)는 이력 조회 조건을 설명하는 docstring을 쓴다. 한국어와 영어가 함께 쓰인다.

**권장**

- **주석**은 조건을 바꾸면 깨지는 동작이나 예외를 해당 줄 바로 위에 적는다. 새 설명은 한국어를 기본으로 하고 식별자·이벤트명은 원문을 유지한다.
- **Docstring**은 호출자가 알아야 할 반환 조건, 부작용, 예외나 트랜잭션 범위가 있을 때 쓴다. 첫 줄에 동작을 요약하고 필요한 제약만 덧붙인다.
- **구분 주석**은 기존 파일에서 여러 이벤트를 나눌 때 유지한다. 한 함수에 단계별 구분선이 계속 늘어나면 보조 함수로 분리한다.
- **TODO**에는 남은 이유와 제거 조건을 적고 관련 이슈가 있으면 연결한다. 사용하지 않는 코드와 변경 이력은 Git에 맡긴다.

아래는 [HistoryService](../app/service/history/history_service.py)의 버전 보완 규칙을 설명하는 주석 예시다.

```python
# Unity 타임라인에는 눈금 값이 필요하다. DB 버전도 비어 있으면 표시 순번을 쓴다.
if history_item.get("graph_version") is None:
    history_item["graph_version"] = (
        graph_snapshot.version if graph_snapshot.version is not None else len(history) + 1
    )
```

다음은 `find_history_snapshots_by_room_id`에 붙일 수 있는 docstring 예시다.

```python
"""회의실의 스냅샷을 생성 시각 순으로 반환한다.

버튼 발화는 이벤트 없이 스냅샷만 남길 수 있다.
이벤트와 내부 조인하면 해당 시점의 그래프가 이력에서 빠진다.
"""
```

로그에는 [get_logger(__name__)](../app/core/logger.py)를 사용한다. 필요한 식별자, 처리 단계, 소요 시간과 오류 유형만 남긴다. 발화 원문, 노드 텍스트, 인증 정보, 전체 payload와 벡터는 기록하지 않는다.

## 5. 응답과 오류 처리

| 구분 | 현행 동작 | 변경 시 권장 사항 |
|---|---|---|
| REST JSON | [공통 응답 함수](../app/core/response/response.py)가 `isSuccess`, `code`, `message`, `result`를 구성한다. | [ResponseCode](../app/core/response/code.py)와 기존 예외 클래스를 재사용한다. HTML·파일 응답의 형식은 유지한다. |
| WS | 첫 유효 메시지로 연결을 등록할 수 있다. `WS_CONNECT`, `NODE_CREATE`, `EDGE_CREATE`가 현재 `ACK_REQUIRED_EVENTS`에 들어 있다. | [이벤트 스키마](../app/schema/websocket/ws_event.py), 라우터 분기, [응답 함수](../app/core/response/ws_response.py)를 함께 확인한다. 예상 가능한 입력·충돌 오류와 서버 내부 오류를 구분한다. |
| 작업 추적 | `get_raw_job_id`는 최상위 `job_id`를 먼저 읽고 없으면 `payload.job_id`를 확인한다. [Agent 생성 어댑터](../app/service/agent/asset_generation_adapter.py)는 현재 `job_id=None`을 전달한다. | 유효한 ID를 받은 작업은 성공·오류 응답에서 같은 ID가 유지되는지 검증한다. 필수 여부는 요청 경로별로 확인한다. |

## 6. 테스트와 PR 점검

**현행** — [파트 노드 테스트](../tests/test_part_node_api.py)는 공통 서비스 위임과 롤백을 확인한다. [WS 회귀 테스트](../tests/regression/test_graph_ws.py)는 실제 메시지를 보내 응답과 DB 상태를 검사한다. [회귀 테스트 설정](../tests/regression/conftest.py)은 일부 라우터만 등록하므로 새 경로를 테스트할 때 등록 목록을 확인한다.

[개발 환경](DEVELOPMENT.md)을 준비한 뒤 저장소 루트에서 변경 범위에 맞게 실행한다.

```bash
# 파트 노드와 WS 그래프 변경을 함께 확인
bash scripts/test_regression.sh tests/test_part_node_api.py tests/regression/test_graph_ws.py

# 전체 테스트
bash scripts/test_regression.sh tests
```

**권장 체크리스트**

- [ ] 공통 업무 규칙을 한 곳에서 처리하고, 회의실 범위·권한·삭제 상태를 확인했는가?
- [ ] Unity 요청·응답 필드, 이벤트명, `job_id`와 오류 코드의 호환성을 확인했는가?
- [ ] 정상·경계·실패 사례에서 응답과 저장 결과를 함께 확인했는가? 중복 요청과 롤백이 관련되면 해당 사례도 포함했는가?
- [ ] 단위 테스트에서 외부 API와 스토리지를 대역으로 격리했는가? DB에 따라 달라지는 동작은 [PostgreSQL 회귀 CI](../.github/workflows/regression.yml)에서 확인했는가?
- [ ] 변경한 규칙에 맞춰 주석과 문서를 갱신했는가? 성능·품질을 비교할 때는 [평가 지침](EVALUATION.md)에 따라 실험 조건과 결과를 남겼는가?
