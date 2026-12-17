# NodeXR AI 작업 지침

이 문서는 NodeXR의 AI Agent 및 백엔드 개발·검증·협업에 적용한다. 최우선 목적은 XR 협업의 사용자 가치를 개선하고, 기술적 선택과 성과를 재현 가능한 증거로 남겨 취업 이력서·포트폴리오에서 설명할 수 있도록 하는 것이다. 수치 개선을 만들기 위한 불필요한 기능·기술 도입은 하지 않는다.

## 1. 프로젝트 이해와 문서 관리

- 프로젝트: 실시간 XR 디자인·사물 제작 회의에서 발화, 결정, 제약, 논쟁 및 노드 그래프를 구조화하고 필요한 시점에 AI 가이드와 시각화 결과를 제공하는 협업 서비스.
- 주요 사용자: XR 환경에서 공동으로 아이디어를 발전시키고 설계 결정을 내리는 팀.
- 핵심 흐름: Unity/Photon → FastAPI REST/WebSocket → 발화 정규화·임베딩·Topic 배정 → RealtimeAgentGraph → 검색·가이드·생성 요청 → DB/MinIO 및 WebSocket 결과 전달. ReflectionBatchGraph는 미처리 발화·그래프 이벤트를 주기적으로 구조화한다.
- 주요 기술: Python/FastAPI, SQLAlchemy/Alembic, LangChain/LangGraph, PostgreSQL/pgvector, Sentence-Transformers, OpenAI/Google GenAI/Meshy, MinIO, Docker Compose, LangSmith(선택).
- 대상 저장소: `NodeXR-Dev/FastAPI-server`. Unity 클라이언트와의 데이터 계약을 보존한다. 작업할 실제 브랜치·커밋은 매번 확인한다.
- 구현 여부는 코드·설정·테스트로 판단한다. README, 그림, 계획, 과거 측정 기록과 현재 실행값을 혼동하지 않는다. 기술 도입 후보는 완료된 기능으로 쓰지 않는다.

| 문서 | 책임 |
|---|---|
| `README.md` | 서비스 개요, 기술 스택, 실제 기능, 시작 방법 |
| `docs/DEVELOPMENT.md` | 구조·실행·테스트·배포·장애 대응 |
| [docs/CODE_CONVENTIONS.md](docs/CODE_CONVENTIONS.md) | 디렉토리별 역할, 파일명, 주석, 코드 리뷰 기준 |
| `docs/DOMAIN_RULES.md` | 데이터 정의, 불변조건, Agent·Graph 계약 |
| `docs/USER_GUIDE.md` | 확인된 사용자 흐름과 제한 |
| `docs/EVALUATION.md` | 정량 검증 방법, 공통 데이터셋·지표·실험 규칙 |
| `docs/PORTFOLIO.md` | 검증된 성과의 요약과 원본 증거 링크 |
| Issue / PR | 개별 문제, 가설, 대안, 결정 및 검증 이력 |

동일 설명은 한 곳에서 관리하고 링크한다. 기존 실험 문서(예: `docs/topic-threshold-measurement.md`)와 원본 결과를 삭제하거나 근거 없이 덮어쓰지 않는다.

## 2. 변경 판단과 기술적 의사결정

- 실제 사용자 문제, 현재 호출 흐름, 데이터 모델, 병목, 실패 사례를 먼저 확인한다. 재현되지 않은 병목은 가설로 표기한다.
- 문제에 맞는 가장 단순한 baseline과 개선 후보를 비교한다. 모델·프레임워크·인덱스 도입 자체는 성과가 아니다.
- 품질, 지연, 비용, 정합성, 유지보수 복잡도의 trade-off를 기록한다. 부작용이 크면 개선안을 채택하지 않아도 된다.
- 기존 모듈과 책임을 재사용한다. 동일한 Graph 변경을 REST와 WebSocket에 각각 구현하지 않는다. 요청과 무관한 리팩터링·이름 변경·의존성 추가를 피한다.
- API/WS 이벤트, schema, enum, DB 및 Unity 계약 변경은 영향·마이그레이션·롤백을 확인한다. 호환성을 깨거나 외부 전송·운영 데이터를 수정하는 결정은 승인 범위 내에서만 수행한다.
- 사용자 요청을 벗어난 기술 도입, 배포, 병합, 유료 실험은 임의 수행하지 않는다. 단, 승인된 범위의 로컬 정량 검증은 별도 지시 없이 수행한다.

## 3. 작업 순서 (고도화 작업 필수)

1. **현재 상태 확인**: 브랜치/SHA, 작업 트리, 관련 Issue/PR, 코드/테스트, 기존 평가 결과, 실제 설정과 모델 버전 확인. 다른 사람의 변경을 덮어쓰지 않는다.
2. **문제 재현**: 사용자 시나리오, 기대/실제 동작, 대표 입력과 실패 사례, 현재 처리 비용·병목을 기록한다.
3. **가설 및 실험 설계**: 개선 후보와 단순 대안, 주 지표, 가드레일 지표, 데이터셋, 표본 수, 반복 횟수, 판정 기준을 구현 전에 정의한다. `docs/EVALUATION.md`를 따른다.
4. **Baseline 측정**: 수정 전 커밋·환경·입력으로 실행하고 원본 결과를 저장한다. 기존 결과는 조건이 일치할 때만 재사용한다. 신규 기능은 무개입/단순 규칙/현행 기능 중 의미 있는 비교군을 정한다.
5. **구현**: 최소 변경, 기존 레이어·오류 처리·계약 유지. 중요한 설계 이유와 예외를 주석에 남긴다.
6. **검증 및 비교**: 정적 검사 → 관련 단위 테스트 → 통합/E2E → 동일 조건 benchmark. 필요 시 ablation, 부하·동시성·실패 복구 검증. 실패 결과도 저장한다.
7. **분석 및 기록**: 전후 수치, 단위, 표본 수, 절대/상대 변화, 가드레일, 한계, 채택 여부를 Issue/PR에 남긴다. 검증된 주요 성과만 `docs/PORTFOLIO.md`에 링크한다.
8. **마무리**: 문서 갱신, 실행하지 못한 검사와 이유, 재현 명령, 남은 위험 보고. 요청 없이 병합·배포하지 않는다.

단순 문구·주석 변경은 비례적으로 간소화한다. 다만 수치 검증이 가능한 변경에 대해서는 사용자가 별도로 요청하지 않아도 baseline 및 비교 실험을 반드시 수행한다.

## 4. 정량 검증 강제 규칙

- 기능 테스트 통과와 성능/품질 개선 입증은 별개다. 정량 측정 가능하면 실제 실행한다. 계획이나 지표 제안만으로 완료 처리하지 않는다.
- Baseline 없는 개선율, 측정하지 않은 지연/정확도, 임의 생성한 결과·로그·표본 수를 작성하지 않는다. Baseline 누락 시 Git의 수정 전 커밋에서 별도 환경으로 재현하고, 불가능하면 개선율은 미검증으로 둔다.
- 동일 회의 데이터·정답·시드·모델 버전·설정·하드웨어·부하 조건을 유지한다. 실험 변수만 바꾸며 의도된 모델 교체는 기록한다.
- 평가 라벨을 현재 구현의 출력으로 만들지 않는다. 회의 단위로 train/dev/test를 분리하고, 튜닝 데이터로 최종 개선을 입증하지 않는다. 테스트셋을 보고 임계값을 바꾸면 새로운 독립 평가셋을 사용한다.
- 시뮬레이션, offline replay, mock, 실 API, 실제 Unity/Quest, 실사용자 결과를 구분한다. 모의 측정으로 실제 서비스 성과를 주장하지 않는다.
- 정확도뿐 아니라 희소 클래스의 precision/recall/F1, 오탐, 누락, 지연(p50/p95/p99), 비용과 실패율 등 영향을 받는 지표를 함께 측정한다.
- 반복 실험과 표본 수, 분산/불확실성을 함께 남긴다. 한 번의 성공 사례로 일반화하지 않는다. 실패·타임아웃·abstain은 제외하지 않고 집계 정책을 공개한다.
- 비용·API 키·데이터·장비 제약으로 측정 불가하면 가능한 offline/격리 검증을 먼저 수행한다. 막힌 지표, 시도한 명령, 원인, 필요한 조건을 명시하고 `미검증`으로 표시한다. 정량 성과로 등록하지 않는다.

## 5. NodeXR 구조 및 코드 원칙

| 레이어 | 책임 |
|---|---|
| `app/api` | REST/WS 입력·검증·의존성·서비스 호출·응답 |
| `app/service` | 업무 규칙·Agent orchestration·트랜잭션·외부 연동 |
| `app/repository` | SQLAlchemy 조회·저장·활성/삭제 상태 필터 |
| `app/model`, `app/schema` | ORM/enum 및 REST·WS 데이터 계약(별도 유지) |
| `app/converter` | Entity/graph 변환 |
| `app/core`, `app/db` | 설정·응답/예외·로깅·성능·DB 세션 |
| `app/alembic` | 스키마 변경 이력 |

- API에 SQL/복잡한 graph mutation을 넣지 않는다. 기존 서비스/저장소의 commit·flush·refresh·rollback 책임을 확인한다.
- Graph 수정 전 `app/model/graph.py`, `app/model/enum.py`, `app/repository/graph_repository.py`, `app/service/graph/graph_build_service.py`, `graph_interaction_service.py`, `app/api/ws_room_event.py`, `app/schema/graph`, `app/schema/websocket`, `app/converter/graph_converter.py`를 관련 범위에서 확인한다.
- Agent 작업 전 `app/service/agent`, `app/service/utterance`, `app/model/memory.py`, `app/model/enum.py`, `app/core/config.py`, WS 진입점 및 관련 테스트를 확인한다.
- 방/권한은 room model/repository/service, `app/api/room.py`, `app/core/security.py`, `validators.py`를 확인한다. 오류는 기존 `app/core/response`의 HTTP/WS wrapper 및 코드 체계를 유지한다.
- Graph/Part Node, 발화 상태, 출처 연결, 배치 원자성은 `docs/DOMAIN_RULES.md`를 따른다. 노드/엣지/스냅샷/생성 상태/이벤트 영향을 함께 검증한다.
- 단순 CRUD에는 외부 AI 호출을 추가하지 않는다. 신규 Part Node 테이블·ORM, 임의 WS 이벤트, edge label 재활용, hard delete는 기존 계약을 바꾸지 않는 한 금지한다.
- 외부 모델 응답은 신뢰하지 않는다. schema 검증, 근거 검증, room/권한 검사, timeout, 제한 재시도 및 오류 응답을 적용한다. 장기 생성 작업과 실시간 응답 시간을 분리한다.
- async 함수의 동기 DB·CPU·네트워크 블로킹, 재접속, 중복 이벤트, 동시 쓰기, lock 및 실패 후 재처리를 검토한다. 변경 전후 부하·정합성을 검증한다.
- 임베딩 변경은 차원, 전처리, 유사도 함수, 저장 벡터 재생성, 인덱스, 마이그레이션과 롤백을 함께 검토한다. 서로 다른 모델 공간의 벡터를 혼용하지 않는다.

## 6. Agent 고도화 연구 원칙

고도화 후보는 `docs/EVALUATION.md`에 정의한다. LAYA 의도 분류/Topic reranking, 순차적 Topic Drift, NLI와 시간 맥락 모순 판별, Hybrid Search와 reranking/HNSW, 알림 정책(규칙→필요 시 RL), 실시간/배치 Memory, Meeting Simulation 및 LangSmith 평가를 한 번에 도입하지 않는다. 현재 구현과 가장 단순한 대안에서 시작하여 한 변수씩 검증한다. LAYA의 정확한 모델/논문/코드 및 라이선스는 사용 전 확인한다.

- 모델의 classification confidence를 사실 여부로 취급하지 않는다. 발화 의도, stance, trigger, 논리적 모순, 결정 변경은 별개로 평가한다.
- 가이드는 회의 흐름을 방해하지 않아야 한다. precision/recall과 함께 불필요·중복 알림, 탐지 지연을 측정한다.
- RAG 검색 성능과 최종 응답의 근거 충실도를 분리 평가한다. 같은 room, 시간 범위, fact 상태를 보존한다.
- 평가 도중 미래 발화나 정답 정보를 Agent에 제공하지 않는다. 실제 시간순 replay로 online 성능을 검증한다.

## 7. 테스트·CI/CD·보안

- 실제 명령은 `docs/DEVELOPMENT.md`와 저장소 설정에서 확인한다. 실행하지 않은 테스트를 통과로 표시하지 않는다.
- 정상/경계/실패·권한·회귀 사례를 테스트한다. 새 구현의 출력으로 기대값을 정하지 않는다. 실패한 테스트는 원인 확인 없이 삭제/완화하지 않는다.
- CRUD unit test는 OpenAI/Gemini/Meshy/MinIO 등 외부 네트워크를 mock/fake로 격리한다. DB·pgvector·WebSocket 의미 검증은 실제 테스트 인프라로 별도 수행한다.
- 반복 요청·타임아웃·partial failure·rollback·duplicate publish·cross-room 조회 및 배치 충돌을 필요한 경우 검사한다.
- `app/core/logger.py`, `app/core/performance.py`와 기존 tracing을 우선 활용한다. 로그에는 필요한 ID·stage·duration만 남기고 비밀키, 원문 회의 발화, 개인 식별 정보, 불필요한 벡터는 제외한다. LangSmith 외부 전송도 사전 검토하며 승인된 비식별 데이터만 사용한다.
- 빠른 검사부터 실행하고 비용 높은 API 및 전체 빌드는 필요한 범위에 제한한다. 실패·timeout을 성공으로 숨기지 않는다. CI 필수 검증과 배포 승인·복구 절차를 우회하지 않는다.
- 운영 데이터 변경, 마이그레이션, 데이터 삭제, 외부 전송, 강제 푸시, 병합 및 배포는 별도 승인 없이 수행하지 않는다.

## 8. GitHub 협업

- 기존 팀 브랜치/커밋/PR 규칙을 먼저 확인한다. 확인되지 않은 AI 표기 방식은 강제하지 않는다.
- Issue: 문제/영향 → 재현·baseline → 가설·대안 → 실험 계획 → 완료 기준.
- PR: 변경 목적 → 실제 호출 흐름/계약 영향 → baseline SHA vs candidate SHA → 테스트·벤치마크 → 원본 근거 → trade-off·미검증 사항.
- 실험 자료와 로그는 재현 가능하게 보존하되 비밀·실제 회의 데이터·대용량 원본은 승인된 저장소/접근 제어를 사용한다. 원본 결과와 요약을 연결한다.
- 보호 브랜치 직접 푸시·기록 삭제·강제 푸시·임의 브랜치 삭제를 하지 않는다.

## 9. 작업 완료 보고 (필수 형식)

- 문제 및 사용자 영향 / 원인(확인된 사실과 가설 구분)
- 수정 내용 / 주요 파일 / 실제 호출 흐름 / API·DB 계약 영향
- 비교 조건: baseline/candidate SHA, 데이터셋·표본 수, 환경, 모델·설정, 반복 수, 원본 위치

| 지표(단위·방향) | Baseline | After | 변화(절대/상대) | 판정 |
|---|---:|---:|---:|---|
| 주 지표 | 미측정 | 미측정 | — | 미검증 |
| 가드레일 | 미측정 | 미측정 | — | 미검증 |

- 실행 명령·통과/실패·실험 ID / 미실행 검사와 이유 / 잔여 위험·채택 여부
- 포트폴리오 후보: 문제 → 기술적 선택 → 검증된 결과 → 한계, 증거 링크. 실제 성과가 없으면 작성 보류.

정량 검증이 정말 적용되지 않는 문서 변경 등은 그 이유만 간단히 명시한다. 미검증 고도화는 구현 완료와 성과 검증 완료를 구분해 보고한다.
