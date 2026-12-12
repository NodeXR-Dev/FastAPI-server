# NodeXR 포트폴리오 성과 관리

목적: NodeXR의 AI Agent 및 백엔드 기술적 고도화 과정을 취업 이력서·포트폴리오·면접에서 근거와 함께 설명한다. 기능 목록보다 문제, 원인 분석, 비교 실험, 선택 이유, 결과 및 개인 기여를 중심으로 관리한다. 미측정 결과는 빈칸 또는 미검증으로 둔다.

## 1. 성과 등록 조건

- 기존 문제를 재현하고 왜 개선이 필요한지 설명 가능해야 한다.
- baseline/candidate의 코드와 동일 비교 조건, 실제 실행 결과 및 평가 데이터·표본 수를 제시해야 한다.
- 주 지표의 개선과 비용·지연·품질 등 trade-off를 함께 확인한다. 결과가 좋지 않으면 학습한 점과 기각 이유로 남긴다.
- 개인이 설계/구현/검증한 범위와 팀 전체 성과를 구분한다. 자신의 기여는 PR/commit/Issue 등으로 검증한다.
- synthetic, offline, 실제 서버, 실제 사용자 결과를 명확히 구분한다. 서비스 운영/실사용 성과로 과장하지 않는다.
- 비밀정보·비공개 회의 원문·키·민감한 UUID URL은 공개 포트폴리오에 포함하지 않는다.

## 2. 확인된 기존 실험 기록

다음은 저장소의 기존 측정 문서에 기록된 수치이며 이번 문서 작성 중 재실행한 결과가 아니다.

### NX-H01. Topic routing threshold 조정 (2026-09-16 기록)

- 문제: threshold 0.75에서 Topic이 과도하게 분리되어 요약 및 Memory가 조각나는 현상.
- 방법: 실제 `TopicRoutingService`에 라벨이 있는 회의 2건(다주제 18발화, 단일주제 9발화)을 사용해 threshold sweep 및 pairwise F1 측정.

| 지표 | 0.75 | 0.25 | 절대 변화 |
|---|---:|---:|---:|
| 단일주제 회의 topic 수(정답 1) | 8 | 1 | -7개 |
| 단일주제 pairwise F1 | 0.054 | 1.000 | +0.946 |
| 다주제 회의 topic 수(정답 3) | 16 | 2 | -14개 |
| 다주제 pairwise F1 | 0.042 | 0.441 | +0.399 |

- 기존 기록의 선택 이유: 단일주제 회의를 하나로 유지하면서 다주제 회의의 완전 병합을 피하는 기준값. 단순히 평균 F1이나 정답 topic 수에 맞춰 선택한 것이 아니다.
- 한계: 다주제 배정 품질은 여전히 낮으며 임베딩 분리도 AUC 0.628. 평가 회의가 2건뿐이고 threshold 선택과 평가의 독립성이 확인되지 않는다. 직전 발화 유사도 신호의 개선 가능성은 주제 전환 표본 2건으로 검증되지 않았다.
- 상태: 기존 측정 기록 확인 / 독립 holdout 재검증 필요 / 개인 기여 및 실험 SHA 확인 전 이력서 최종 성과 등록 보류.
- 근거: [docs/topic-threshold-measurement.md](https://github.com/NodeXR-Dev/FastAPI-server/blob/develop/docs/topic-threshold-measurement.md), [현재 설정](https://github.com/NodeXR-Dev/FastAPI-server/blob/develop/app/core/config.py).
- 후속 실험: NX-E02/NX-E03. Topic 과분할뿐 아니라 과병합 및 실제 배정 정밀도를 독립 데이터로 비교한다.

## 3. 고도화 성과 후보 현황

| ID | 과제 | 측정할 성과 | 현재 기록 상태 |
|---|---|---|---|
| NX-E01 | 발화 의도/trigger | F1, 호출량, latency | 미측정 |
| NX-E02/03 | Topic 배정/Drift | clustering F1, 탐지 F1/지연, 과분할·과병합 | 기존 threshold 기록 외 신규 미측정 |
| NX-E04 | 논리적 모순 | precision/recall, 변경 오탐 | 미측정 |
| NX-E05/06 | Hybrid Retrieval/Index | Recall@k, nDCG, search p95, ANN recall | 미측정 |
| NX-E07 | 알림 정책 | 유효 알림, 불필요 알림/시간, 중요 알림 recall | 미측정 |
| NX-E08 | Memory 업데이트 | 최신성, fact recall, 비용, 누락 | 미측정 |
| NX-E09 | Simulation/Agent 평가 | task success, 근거 충실도, E2E 지연 | 미측정 |
| NX-E10/11 | Backend 성능·정합성 | p95, throughput, 실패 복구, invariant 위반 | 미측정 |

위 표는 신규 고도화 과제의 검증 상태다. 기존 기능의 구현 여부 또는 전 프로젝트의 과거 실험 존재 여부를 뜻하지 않는다. 전체 실험 설계는 [EVALUATION.md](EVALUATION.md)에서 관리한다.

## 4. 개별 성과 카드 템플릿

```markdown
### [성과 ID] 기술적 문제와 개선 제목
- 상태: 후보 / 검증 완료 / 제한적 근거 / 기각
- 사용자 문제 및 영향:
- 문제 재현 / 원인 분석:
- 기존 방식 / 병목:
- 고려한 대안 / 선택한 기술 / 선택 이유:
- 내가 담당한 설계·구현·검증 범위:
- 주요 구현 및 호출 흐름:
- Baseline SHA / Candidate SHA:
- 평가 데이터·표본·환경·모델·반복 횟수:

| 지표 | Baseline | After | 개선 정도 | 한계 |
|---|---:|---:|---:|---|
| ... | 미측정 | 미측정 | — | ... |

- 가드레일 및 trade-off:
- 실패한 대안과 배운 점:
- 재현 명령 / 데이터 manifest / 실험 결과 링크:
- Issue / PR / commit / 코드 위치:
- 이력서 한 문장:
- 면접에서 추가 검증할 사항:
```

## 5. 지원 직무별 성과 구성

| 방향 | 강조할 검증 근거 |
|---|---|
| AI Agent / AI Engineer | 모델·검색·orchestration 비교, LLM 호출 절감, groundedness, Agent 평가 및 시뮬레이션, 실패 복구 |
| Python/FastAPI Backend | 실시간 WS, p95/throughput, DB·vector index, async 병목, Graph/Memory 트랜잭션 정합성, job lifecycle |
| XR + AI 제품 | 회의 내 가이드의 적시성·알림 부담, 협업 그래프·2D/3D 생성의 실제 사용자 흐름, Quest 환경 연동 검증 |

## 6. 이력서 및 면접 표현 규칙

- 기본 문장 구조: `[구체적 문제]를 [기술적 선택/개선]으로 해결하고, [실험 조건]에서 [실측 결과] 확인`.
- 예: `동일한 N개 회의 replay에서 [기법] 적용 전후 [지표]를 A에서 B로 개선` (N/A/B는 실험 결과 확인 후 채운다).
- 단순 기능 구현은 구현 경험으로 쓴다. 성능 개선은 비교 측정 후 쓴다. 제한적인 실험은 제한 조건을 적는다. 팀 전체 결과를 개인의 단독 성과로 표현하지 않는다.
- 면접 준비: 왜 기존 방식이 부족했는가, 대안과 trade-off는 무엇인가, baseline/test set의 공정성은 어떻게 보장했는가, 실패 시 어떻게 복구하는가, 사용자가 체감하는 차이는 무엇인가.
