import asyncio
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from app.agent.schema.evidence_schema import EvidenceBundle, SourceCheck
from app.agent.graph.realtime_agent_graph import RealtimeAgentGraph
from app.agent.node.trigger_router_node import TriggerRouterNode
from app.agent.schema.realtime_agent_schema import (
    AgentResponse,
    AnnotationDraft,
    FactLinkRecord,
    FactRecord,
    GuardResult,
    GuardTriggerResult,
    MemoryRecord,
    SourceUtteranceRecord,
    TriggerResult,
    UtteranceStructureResult,
)
from app.model.enum import DialogueMove, Stance
from app.agent.subgraph.conflict_recall_graph import ConflictRecallGraph
from app.agent.subgraph.memory_guard_graph import MemoryGuardGraph
from app.agent.subgraph.rationale_recall_graph import RationaleRecallGraph
from app.repository.topic_repository import TopicMatch
from app.service.agent.asset_generation_adapter import AssetGenerationAdapter
from app.service.websocket.connection_manager import RoomConnectionManager
from app.service.agent.realtime_agent_result_service import RealtimeAgentResultService
from app.service.utterance.auto_utterance_service import AutoUtteranceService
from app.service.utterance.topic_routing_service import TopicRoutingService
from app.api import ws_room_event


class StructuredFakeLLM:
    def __init__(self, responder):
        self.responder = responder

    def with_structured_output(self, _schema):
        return RunnableLambda(self.responder)


def make_state(*, normalized_text: str = "테스트 발화") -> dict:
    return {
        "room_id": uuid4(),
        "user_id": uuid4(),
        "utterance_id": uuid4(),
        "original_text": normalized_text,
        "normalized_text": normalized_text,
        "embedding": [0.1, 0.2, 0.3],
        "topic_id": uuid4(),
        "triggers": TriggerResult(),
        "guard_result": GuardResult(),
        "guard_passed": False,
        "retrieved_facts": [],
        "retrieved_memories": [],
        "fact_links": [],
        "source_utterances": [],
        "alerts": [],
        "responses": [],
        "generation_requests": [],
        "ws_events": [],
        "errors": [],
    }


def test_topic_routes_to_similar_active_topic_and_updates_incremental_centroid():
    room_id = uuid4()
    utterance_id = uuid4()
    topic_id = uuid4()
    topic = SimpleNamespace(
        topic_id=topic_id,
        centroid_embedding=[0.2, 0.4],
    )
    topic_repository = Mock()
    topic_repository.find_most_similar_active_topic.return_value = TopicMatch(
        topic=topic,
        similarity=0.91,
    )
    topic_repository.count_linked_utterances.return_value = 3
    utterance_repository = Mock()
    service = TopicRoutingService(
        topic_repository=topic_repository,
        utterance_repository=utterance_repository,
        similarity_threshold=0.75,
    )

    result = service.route_topic(
        Mock(),
        room_id=room_id,
        utterance_id=utterance_id,
        normalized_text="의자 재질",
        embedding=[0.6, 0.0],
    )

    assert result == topic_id
    topic_repository.create.assert_not_called()
    assert topic_repository.update_centroid.call_args.kwargs["centroid_embedding"] == pytest.approx(
        [0.3, 0.3]
    )
    utterance_repository.update.assert_called_once()


def test_topic_creates_new_topic_when_similarity_is_below_threshold():
    new_topic_id = uuid4()
    topic_repository = Mock()
    topic_repository.find_most_similar_active_topic.return_value = TopicMatch(
        topic=SimpleNamespace(topic_id=uuid4()),
        similarity=0.4,
    )
    topic_repository.create.return_value = SimpleNamespace(topic_id=new_topic_id)
    utterance_repository = Mock()
    service = TopicRoutingService(
        topic_repository=topic_repository,
        utterance_repository=utterance_repository,
        similarity_threshold=0.75,
    )

    result = service.route_topic(
        Mock(),
        room_id=uuid4(),
        utterance_id=uuid4(),
        normalized_text="완전히 새로운 주제",
        embedding=[0.1, 0.9],
    )

    assert result == new_topic_id
    assert topic_repository.create.call_args.kwargs["centroid_embedding"] == [0.1, 0.9]
    topic_repository.update_centroid.assert_not_called()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("의자 다리를 좀 길게 해보죠.", TriggerResult()),
        (
            "왜 이 소재로 결정했었지?",
            TriggerResult(rationale_recall=True),
        ),
        (
            "아까 반대 의견이 뭐였지?",
            TriggerResult(conflict_recall=True),
        ),
        (
            "이걸 이미지로 만들어줘.",
            TriggerResult(asset_generation=True, asset_type="IMAGE_2D"),
        ),
        (
            "왜 알루미늄으로 정했는지 알려주고 그 기준으로 이미지 만들어줘.",
            TriggerResult(
                rationale_recall=True,
                asset_generation=True,
                asset_type="IMAGE_2D",
            ),
        ),
    ],
)
def test_trigger_router_supports_no_single_and_multi_trigger(text, expected, monkeypatch):
    # 호출어 게이팅을 끈 legacy 경로에서는 기존 다중 라벨 분류가 그대로 동작한다.
    from app.agent.node import trigger_router_node as router_module

    monkeypatch.setattr(router_module.settings, "AGENT_WAKE_WORD_REQUIRED", False)

    def classify(prompt):
        prompt_text = prompt.messages[-1].content
        if "알루미늄" in prompt_text:
            return TriggerResult(
                rationale_recall=True,
                asset_generation=True,
                asset_type="IMAGE_2D",
            )
        if "왜 이 소재" in prompt_text:
            return TriggerResult(rationale_recall=True)
        if "반대 의견" in prompt_text:
            return TriggerResult(conflict_recall=True)
        if "이미지로" in prompt_text:
            return TriggerResult(asset_generation=True, asset_type="IMAGE_2D")
        return TriggerResult()

    node = TriggerRouterNode(llm=StructuredFakeLLM(classify))
    result = asyncio.run(node.classify_triggers(make_state(normalized_text=text)))

    assert result["triggers"] == expected


def test_memory_guard_creates_alert_for_grounded_high_confidence_violation():
    fact_id = uuid4()
    retrieval_service = Mock()
    retrieval_service.search.return_value = EvidenceBundle(facts=[
        FactRecord(
            design_fact_id=fact_id,
            topic_id=uuid4(),
            fact_type="CONSTRAINT",
            status="ACTIVE",
            content="목재만 사용한다.",
        )
    ])
    llm = StructuredFakeLLM(
        lambda _prompt: GuardResult(
            violated=True,
            violation_type="CONSTRAINT",
            related_fact_ids=[fact_id],
            confidence=0.95,
            reason="플라스틱 사용은 목재 전용 제약과 충돌합니다.",
        )
    )
    graph = MemoryGuardGraph(
        retrieval_service=retrieval_service,
        llm=llm,
        alert_threshold=0.8,
    ).graph

    result = asyncio.run(
        graph.ainvoke(make_state(normalized_text="플라스틱으로 만들자."))
    )

    assert len(result["alerts"]) == 1
    assert result["alerts"][0].related_fact_id == fact_id
    assert result["alerts"][0].alert_type == "CONSTRAINT_VIOLATION"


def test_memory_guard_without_relevant_fact_does_not_call_llm_or_create_alert():
    retrieval_service = Mock()
    retrieval_service.search.return_value = EvidenceBundle(facts=[])
    llm = StructuredFakeLLM(Mock(side_effect=AssertionError("LLM should not run")))
    graph = MemoryGuardGraph(
        retrieval_service=retrieval_service,
        llm=llm,
        alert_threshold=0.8,
    ).graph

    result = asyncio.run(graph.ainvoke(make_state()))

    assert result["alerts"] == []


def test_rationale_recall_tracks_fact_links_and_source_utterance_provenance():
    decision_id = uuid4()
    rationale_id = uuid4()
    source_id = uuid4()
    decision = FactRecord(
        design_fact_id=decision_id,
        fact_type="DECISION",
        status="CONFIRMED",
        content="알루미늄을 사용한다.",
    )
    rationale = FactRecord(
        design_fact_id=rationale_id,
        fact_type="RATIONALE",
        status="ACTIVE",
        content="가볍고 재활용하기 쉽다.",
    )
    retrieval_service = Mock()
    facts, links, sources = (
        [decision, rationale],
        [
            FactLinkRecord(
                from_fact_id=rationale_id,
                to_fact_id=decision_id,
                link_type="RATIONALE_OF",
            )
        ],
        [
            SourceUtteranceRecord(
                utterance_id=source_id,
                design_fact_id=rationale_id,
                link_role="SOURCE",
                original_text="가볍고 재활용하기 쉬워요.",
            )
        ],
    )
    state = make_state(normalized_text="왜 정했지?")
    retrieval_service.search.return_value = EvidenceBundle(
        recipient_id=state["user_id"], facts=facts, links=links,
        checks=[SourceCheck(source=sources[0], verified=True, relation="support")],
    )
    answer = json.dumps(dict(sufficient=True, source_ids=[source_id], fact_ids=[decision_id, rationale_id]), default=str)
    graph = RationaleRecallGraph(
        retrieval_service=retrieval_service,
        llm=RunnableLambda(lambda _prompt: AIMessage(content=answer)),
    ).graph

    result = asyncio.run(graph.ainvoke(state))

    assert result["fact_links"][0].link_type == "RATIONALE_OF"
    assert result["responses"][0].source_utterance_ids == [source_id]
    assert set(result["responses"][0].related_fact_ids) == {decision_id, rationale_id}


def test_conflict_recall_supplies_both_sides_and_cites_only_selected_opposition():
    conflict_id = uuid4()
    for_id = uuid4()
    against_id = uuid4()
    source_id = uuid4()
    conflict = FactRecord(
        design_fact_id=conflict_id,
        fact_type="CONFLICT",
        status="ACTIVE",
        content="재료 선택 논쟁",
    )
    retrieval_service = Mock()
    facts, links, sources = (
        [
            conflict,
            FactRecord(
                design_fact_id=for_id,
                fact_type="ARGUMENT_FOR",
                status="ACTIVE",
                content="가볍다.",
            ),
            FactRecord(
                design_fact_id=against_id,
                fact_type="ARGUMENT_AGAINST",
                status="ACTIVE",
                content="비싸다.",
            ),
        ],
        [
            FactLinkRecord(
                from_fact_id=for_id,
                to_fact_id=conflict_id,
                link_type="SUPPORTS",
            ),
            FactLinkRecord(
                from_fact_id=against_id,
                to_fact_id=conflict_id,
                link_type="OPPOSES",
            ),
        ],
        [
            SourceUtteranceRecord(
                utterance_id=source_id,
                design_fact_id=against_id,
                link_role="OPPOSING_EVIDENCE",
                original_text="가격이 너무 비싸요.",
            )
        ],
    )
    state = make_state(normalized_text="반대가 뭐였지?")
    retrieval_service.search.return_value = EvidenceBundle(
        recipient_id=state["user_id"], facts=facts, links=links,
        checks=[SourceCheck(source=sources[0], verified=True, relation="oppose")],
    )
    answer = json.dumps(dict(sufficient=True, source_ids=[source_id], fact_ids=[conflict_id, against_id]), default=str)
    prompts = []

    def respond(prompt):
        prompts.append(prompt.to_string())
        return AIMessage(content=answer)

    graph = ConflictRecallGraph(
        retrieval_service=retrieval_service,
        llm=RunnableLambda(respond),
    ).graph

    result = asyncio.run(graph.ainvoke(state))

    assert len(prompts) == 1
    assert all(kind in prompts[0] for kind in ("SUPPORTS", "OPPOSES"))
    assert result["fact_links"] == [links[1]]
    assert for_id not in result["responses"][0].related_fact_ids
    assert result["responses"][0].source_utterance_ids == [source_id]


def test_parallel_branch_failure_does_not_drop_asset_generation_request():
    class TriggerStub:
        async def classify_triggers(self, _state):
            return {
                "triggers": TriggerResult(
                    rationale_recall=True,
                    asset_generation=True,
                    asset_type="IMAGE_2D",
                )
            }

    async def fail_branch(_state):
        raise RuntimeError("rationale failed")

    empty_graph = SimpleNamespace(graph=RunnableLambda(lambda _state: {}))
    failing_graph = SimpleNamespace(graph=RunnableLambda(fail_branch))
    result_service = Mock()
    result_service.persist_and_build_events = AsyncMock(
        return_value=[{"event_type": "AGENT_GUIDE"}],
    )
    graph = RealtimeAgentGraph(
        trigger_router=TriggerStub(),
        memory_guard=empty_graph,
        rationale_recall=failing_graph,
        conflict_recall=empty_graph,
        result_service=result_service,
    )
    state = make_state(normalized_text="근거를 알려주고 이미지도 만들어줘")

    result = asyncio.run(
        graph.ainvoke(
            room_id=state["room_id"],
            user_id=state["user_id"],
            utterance_id=state["utterance_id"],
            original_text=state["original_text"],
            normalized_text=state["normalized_text"],
            embedding=state["embedding"],
            topic_id=state["topic_id"],
        )
    )

    assert "rationale_recall_failed" in result["errors"]
    requests = result_service.persist_and_build_events.call_args.kwargs[
        "generation_requests"
    ]
    assert len(requests) == 1
    assert requests[0].asset_type == "IMAGE_2D"
    assert result["ws_events"] == [{"event_type": "AGENT_GUIDE"}]


def test_trigger_timeout_keeps_committed_utterance(monkeypatch):
    from app.service.utterance import auto_utterance_service as module

    monkeypatch.setattr(module, "trace", lambda *args, **kwargs: nullcontext())
    room_id = uuid4()
    user_id = uuid4()
    utterance_id = uuid4()
    topic_id = uuid4()
    db = Mock()
    room_repository = Mock()
    room_repository.find_room_by_id.return_value = SimpleNamespace(is_active=True)
    room_repository.find_joined_member_by_user_id.return_value = SimpleNamespace()
    utterance_repository = Mock()
    utterance_repository.create.return_value = SimpleNamespace(
        utterance_id=utterance_id,
    )
    graph = Mock()
    graph.ainvoke = AsyncMock(side_effect=TimeoutError("trigger timeout"))
    service = AutoUtteranceService(
        db,
        text_preprocess_service=Mock(
            utterance_preprocess=Mock(return_value="정규화 발화")
        ),
        embedding_service=Mock(embed_text=Mock(return_value=[0.1, 0.2])),
        topic_routing_service=Mock(
            route_topic=Mock(return_value=topic_id),
        ),
        utterance_repository=utterance_repository,
        room_repository=room_repository,
        realtime_agent_graph=graph,
    )

    events = asyncio.run(
        service.handle_auto_utterance(
            room_id=room_id,
            user_id=user_id,
            payload={"utterance": "원본 발화"},
        )
    )

    db.commit.assert_called_once()
    db.rollback.assert_not_called()
    assert events[0]["payload"]["utterance_id"] == str(utterance_id)
    assert events[0]["payload"]["topic_id"] == str(topic_id)


def test_asset_adapter_enqueues_existing_2d_task_without_waiting():
    task_service = Mock()
    task_service.generate_from_features = AsyncMock(return_value=None)
    adapter = AssetGenerationAdapter(
        image_2d_task_service=task_service,
        model_3d_service=Mock(),
    )
    room_id = uuid4()
    user_id = uuid4()

    async def run():
        response = await adapter.enqueue(
            room_id=room_id,
            user_id=user_id,
            request=SimpleNamespace(asset_type="IMAGE_2D", source_asset_id=None),
        )
        await asyncio.sleep(0)
        return response

    response = asyncio.run(run())

    task_service.generate_from_features.assert_awaited_once_with(
        room_id=room_id,
        user_id=user_id,
        job_id=None,
    )
    assert response == AgentResponse(
        response_type="ASSET_GENERATION",
        message="2D 이미지 생성 요청을 접수했습니다.",
    )


def test_asset_enqueue_failure_does_not_drop_recall_response():
    db = Mock()
    asset_adapter = Mock()
    asset_adapter.enqueue = AsyncMock(side_effect=RuntimeError("invalid source"))
    service = RealtimeAgentResultService(
        session_factory=Mock(return_value=db),
        agent_repository=Mock(),
        asset_adapter=asset_adapter,
    )

    events = asyncio.run(
        service.persist_and_build_events(
            room_id=uuid4(),
            user_id=uuid4(),
            utterance_id=uuid4(),
            topic_id=uuid4(),
            alerts=[],
            responses=[
                AgentResponse(
                    response_type="RATIONALE_RECALL",
                    message="저장된 근거입니다.",
                )
            ],
            generation_requests=[
                SimpleNamespace(asset_type="MODEL_3D", source_asset_id=uuid4())
            ],
        )
    )

    # Recall 응답의 guide_type은 클라이언트 스펙 이름을 따른다.
    assert [event["payload"]["guide_type"] for event in events] == [
        "DECISION_RATIONALE_RECALL",
        "ASSET_GENERATION",
    ]
    assert events[0]["payload"]["message"] == "저장된 근거입니다."
    assert events[1]["payload"]["message"] == "Asset 생성 요청을 처리하지 못했습니다."


def test_websocket_sends_all_prepared_events_only_to_request_socket(monkeypatch):
    manager = Mock()
    manager.send_personal_message = AsyncMock()
    monkeypatch.setattr(ws_room_event, "room_ws_manager", manager)
    websocket = Mock()
    events = [
        {"event_type": "UTTERANCE_CREATED"},
        {"event_type": "AGENT_GUIDE"},
    ]

    asyncio.run(
        ws_room_event.send_server_events(
            websocket=websocket,
            server_events=events,
        )
    )

    assert manager.send_personal_message.await_count == 2
    assert [
        call.args[1]
        for call in manager.send_personal_message.await_args_list
    ] == events
    assert all(
        call.args[0] is websocket
        for call in manager.send_personal_message.await_args_list
    )


def test_wake_word_service_detects_variants_and_strips_call():
    from app.service.utterance.wake_word_service import WakeWordService

    service = WakeWordService()

    match = service.detect("노드베어, 왜 알루미늄으로 정했지?")
    assert match.matched
    assert match.command_text == "왜 알루미늄으로 정했지?"

    # STT가 띄어쓰기나 표기를 흘려도 인식한다.
    assert service.detect("노드 베어야 이미지 만들어줘").command_text == "이미지 만들어줘"
    assert service.detect("노드배어 반대 의견 뭐였어?").matched

    # 문장 중간에 불러도 인식하고 나머지 문장을 유지한다.
    middle = service.detect("아 맞다 노드베어 아까 반대 의견 뭐였지?")
    assert middle.matched
    assert middle.command_text == "아 맞다 아까 반대 의견 뭐였지?"

    # 호출어가 없으면 명령이 아니다.
    assert not service.detect("알루미늄으로 하자").matched
    assert not service.detect("왜 알루미늄으로 정했지?").matched


class _FakeRouterModel:
    """with_structured_output만 흉내내는 최소 모델."""

    def __init__(self, *, command_type="RATIONALE_RECALL", memory_guard=True):
        self.command_type = command_type
        self.memory_guard = memory_guard

    def with_structured_output(self, schema):
        from app.agent.schema.realtime_agent_schema import (
            AgentCommandResult,
            GuardTriggerResult,
        )

        if schema is AgentCommandResult:
            return RunnableLambda(
                lambda _prompt: AgentCommandResult(command_type=self.command_type)
            )
        if schema is GuardTriggerResult:
            return RunnableLambda(
                lambda _prompt: GuardTriggerResult(memory_guard=self.memory_guard)
            )
        return RunnableLambda(lambda _prompt: TriggerResult())


def test_trigger_router_routes_wake_word_command_to_single_intent(monkeypatch):
    from app.agent.node import trigger_router_node as module

    monkeypatch.setattr(module.settings, "AGENT_WAKE_WORD_REQUIRED", True)
    node = module.TriggerRouterNode(
        llm=_FakeRouterModel(command_type="GENERATE_2D"),
    )
    state = make_state(normalized_text="노드베어, 콘셉트 이미지를 만들어줘")

    triggers = asyncio.run(node.classify_triggers(state))["triggers"]

    assert triggers.asset_generation is True
    assert triggers.asset_type == "IMAGE_2D"
    # 명령 발화에서는 제약 검사를 돌리지 않는다.
    assert triggers.memory_guard is False
    assert triggers.rationale_recall is False


def test_trigger_router_only_checks_guard_without_wake_word(monkeypatch):
    from app.agent.node import trigger_router_node as module

    monkeypatch.setattr(module.settings, "AGENT_WAKE_WORD_REQUIRED", True)
    node = module.TriggerRouterNode(
        llm=_FakeRouterModel(command_type="GENERATE_2D", memory_guard=True),
    )
    # 호출어 없이 생성을 요청해도 Asset 경로로 가지 않는다.
    state = make_state(normalized_text="이걸 이미지로 만들어줘")

    triggers = asyncio.run(node.classify_triggers(state))["triggers"]

    assert triggers.memory_guard is True
    assert triggers.asset_generation is False
    assert triggers.rationale_recall is False
    assert triggers.conflict_recall is False


def test_agent_command_maps_to_expected_triggers():
    from app.agent.node.trigger_router_node import TriggerRouterNode
    from app.agent.schema.realtime_agent_schema import AgentCommandResult

    asset_id = uuid4()
    cases = {
        "RATIONALE_RECALL": ("rationale_recall", "NONE"),
        "CONFLICT_RECALL": ("conflict_recall", "NONE"),
        "GENERATE_2D": ("asset_generation", "IMAGE_2D"),
        "GENERATE_3D": ("asset_generation", "MODEL_3D"),
    }
    for command_type, (flag, asset_type) in cases.items():
        triggers = TriggerRouterNode._to_triggers(
            AgentCommandResult(command_type=command_type, source_asset_id=asset_id)
        )
        assert getattr(triggers, flag) is True
        assert triggers.asset_type == asset_type
        assert triggers.memory_guard is False

    none_triggers = TriggerRouterNode._to_triggers(
        AgentCommandResult(command_type="NONE")
    )
    assert none_triggers.asset_generation is False
    assert none_triggers.rationale_recall is False
    # 3D가 아닌 명령에는 source_asset_id를 넘기지 않는다.
    assert (
        TriggerRouterNode._to_triggers(
            AgentCommandResult(command_type="GENERATE_2D", source_asset_id=asset_id)
        ).source_asset_id
        is None
    )


def test_agent_command_utterance_is_stored_as_skip(monkeypatch):
    from app.model.enum import UtteranceState
    from app.service.utterance import auto_utterance_service as module

    monkeypatch.setattr(module, "trace", lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(module.settings, "AGENT_WAKE_WORD_REQUIRED", True)
    utterance_id = uuid4()
    topic_id = uuid4()
    room_repository = Mock()
    room_repository.find_room_by_id.return_value = SimpleNamespace(is_active=True)
    room_repository.find_joined_member_by_user_id.return_value = SimpleNamespace()
    utterance_repository = Mock()
    utterance_repository.create.return_value = SimpleNamespace(
        utterance_id=utterance_id,
    )
    graph = Mock()
    graph.ainvoke = AsyncMock(return_value={"ws_events": [], "errors": []})
    service = module.AutoUtteranceService(
        Mock(),
        text_preprocess_service=Mock(
            utterance_preprocess=Mock(
                return_value="노드베어, 왜 알루미늄으로 정했지?"
            )
        ),
        embedding_service=Mock(embed_text=Mock(return_value=[0.1, 0.2])),
        topic_routing_service=Mock(route_topic=Mock(return_value=topic_id)),
        utterance_repository=utterance_repository,
        room_repository=room_repository,
        realtime_agent_graph=graph,
    )

    asyncio.run(
        service.handle_auto_utterance(
            room_id=uuid4(),
            user_id=uuid4(),
            payload={"utterance": "노드베어, 왜 알루미늄으로 정했지?"},
        )
    )

    # 명령 발화는 설계 지식으로 구조화되면 안 되므로 SKIP으로 저장한다.
    assert utterance_repository.create.call_args.kwargs["state"] is UtteranceState.SKIP
    graph_kwargs = graph.ainvoke.await_args.kwargs
    assert graph_kwargs["is_agent_command"] is True
    assert graph_kwargs["command_text"] == "왜 알루미늄으로 정했지?"


def test_noise_filter_keeps_short_but_meaningful_utterances():
    from app.service.utterance.noise_filter_service import (
        DROP,
        FULL_PROCESS,
        STORE_ONLY,
        NoiseFilterService,
    )

    service = NoiseFilterService()

    assert service.classify(normalized_text="음") == DROP
    assert service.classify(normalized_text="ㅎㅎ") == DROP
    assert service.classify(normalized_text="응") == STORE_ONLY
    assert service.classify(normalized_text="네, 좋아요.") == FULL_PROCESS
    # 짧지만 설계 의미가 있는 발화는 절대 버리지 않는다.
    for text in ("반대", "동의", "철로", "알루미늄", "싫어"):
        assert service.classify(normalized_text=text) == FULL_PROCESS
    # filler로 시작해도 내용이 붙으면 전체 처리한다.
    assert service.classify(normalized_text="응 그걸로 하자") == FULL_PROCESS
    # 직전 발화와 동일하면 재처리하지 않는다.
    assert (
        service.classify(normalized_text="모터를 빼자", previous_text="모터를 빼자.")
        == STORE_ONLY
    )


def test_async_dispatch_pushes_agent_events_without_blocking_response(monkeypatch):
    from app.service.utterance import auto_utterance_service as module

    room_id = uuid4()
    user_id = uuid4()
    graph = Mock()
    graph.ainvoke = AsyncMock(
        return_value={
            "ws_events": [{"event_type": "AGENT_GUIDE"}],
            "errors": [],
        }
    )
    ws_manager = Mock()
    ws_manager.send_to_user = AsyncMock(return_value=True)
    ws_manager.broadcast = AsyncMock(return_value=1)
    monkeypatch.setattr(module.settings, "ROOM_EVENT_BROADCAST_ENABLED", True)
    service = module.AutoUtteranceService(
        Mock(),
        realtime_agent_graph=graph,
        ws_manager=ws_manager,
    )

    asyncio.run(
        service._run_agent_and_push(
            room_id=room_id,
            user_id=user_id,
            utterance_id=uuid4(),
            original_text="원문",
            normalized_text="원문",
            embedding=[0.0] * 768,
            topic_id=uuid4(),
        )
    )

    assert graph.ainvoke.await_count == 1
    assert ws_manager.send_to_user.await_args.kwargs["user_id"] == user_id
    assert ws_manager.broadcast.await_args.kwargs["exclude_user_id"] == user_id


def test_async_dispatch_failure_does_not_propagate(monkeypatch):
    from app.service.utterance import auto_utterance_service as module

    graph = Mock()
    graph.ainvoke = AsyncMock(side_effect=RuntimeError("llm down"))
    ws_manager = Mock()
    ws_manager.send_to_user = AsyncMock()
    service = module.AutoUtteranceService(
        Mock(),
        realtime_agent_graph=graph,
        ws_manager=ws_manager,
    )

    asyncio.run(
        service._run_agent_and_push(
            room_id=uuid4(),
            user_id=uuid4(),
            utterance_id=uuid4(),
            original_text="원문",
            normalized_text="원문",
            embedding=[0.0] * 768,
            topic_id=uuid4(),
        )
    )

    assert ws_manager.send_to_user.await_count == 0


def test_websocket_broadcasts_to_other_participants_when_enabled(monkeypatch):
    room_id = uuid4()
    manager = Mock()
    manager.send_personal_message = AsyncMock()
    manager.broadcast = AsyncMock(return_value=1)
    monkeypatch.setattr(ws_room_event, "room_ws_manager", manager)
    monkeypatch.setattr(
        ws_room_event.settings,
        "ROOM_EVENT_BROADCAST_ENABLED",
        True,
    )
    websocket = Mock()
    events = [{"event_type": "UTTERANCE_CREATED", "room_id": str(room_id)}]

    asyncio.run(
        ws_room_event.send_server_events(
            websocket=websocket,
            server_events=events,
        )
    )

    assert manager.send_personal_message.await_count == 1
    assert manager.broadcast.await_count == 1
    broadcast_kwargs = manager.broadcast.await_args.kwargs
    assert broadcast_kwargs["room_id"] == room_id
    assert broadcast_kwargs["exclude_websocket"] is websocket


def test_websocket_skips_broadcast_when_room_id_is_invalid(monkeypatch):
    manager = Mock()
    manager.send_personal_message = AsyncMock()
    manager.broadcast = AsyncMock()
    monkeypatch.setattr(ws_room_event, "room_ws_manager", manager)
    monkeypatch.setattr(
        ws_room_event.settings,
        "ROOM_EVENT_BROADCAST_ENABLED",
        True,
    )

    asyncio.run(
        ws_room_event.send_server_events(
            websocket=Mock(),
            server_events=[{"event_type": "AGENT_GUIDE", "room_id": "not-a-uuid"}],
        )
    )

    assert manager.broadcast.await_count == 0


def test_connection_manager_sends_to_matching_user_without_room_multicast():
    room_id = uuid4()
    requester_id = uuid4()
    other_user_id = uuid4()
    requester_socket = Mock()
    requester_socket.send_json = AsyncMock()
    other_socket = Mock()
    other_socket.send_json = AsyncMock()
    manager = RoomConnectionManager()
    manager.register(
        room_id=room_id,
        websocket=requester_socket,
        user_id=requester_id,
    )
    manager.register(
        room_id=room_id,
        websocket=other_socket,
        user_id=other_user_id,
    )
    message = {"event_type": "2D_GENERATED", "job_id": str(uuid4())}

    sent = asyncio.run(
        manager.send_to_user(
            room_id=room_id,
            user_id=requester_id,
            message=message,
        )
    )

    assert sent is True
    requester_socket.send_json.assert_awaited_once_with(message)
    other_socket.send_json.assert_not_awaited()


@pytest.mark.parametrize(
    "move,expected_guard",
    [
        ("PROPOSE", True),
        ("DECIDE", True),
        ("AGREE", False),
        ("DISAGREE", False),
        ("INFORM", False),
        ("ASK", False),
        ("OTHER", False),
    ],
)
def test_annotation_mode_gates_memory_guard_by_dialogue_move(
    move,
    expected_guard,
    monkeypatch,
):
    """annotation 모드에서 guard 실행은 LLM 판단이 아니라 코드 규칙이 정한다."""
    from app.agent.node import trigger_router_node as router_module

    monkeypatch.setattr(router_module.settings, "AGENT_WAKE_WORD_REQUIRED", True)
    monkeypatch.setattr(
        router_module.settings, "AGENT_GUARD_GATING_MODE", "annotation"
    )

    node = TriggerRouterNode(
        llm=StructuredFakeLLM(
            lambda _prompt: UtteranceStructureResult(
                dialogue_move=move,
                stance="NEUTRAL",
                # confidence가 낮아도 게이팅은 dialogue_move만 본다.
                confidence=0.1,
            )
        )
    )
    state = make_state(normalized_text="패드 뒤에는 스프링을 넣자.")
    state["is_agent_command"] = False

    result = asyncio.run(node.classify_triggers(state))

    assert result["triggers"].memory_guard is expected_guard
    assert result["annotation"].dialogue_move == move
    assert result["annotation"].model_version == "structure-v1"


def test_annotation_mode_never_triggers_recall_or_generation(monkeypatch):
    """호출어 없는 발화는 서술 결과와 무관하게 Recall/생성을 켜지 않는다."""
    from app.agent.node import trigger_router_node as router_module

    monkeypatch.setattr(router_module.settings, "AGENT_WAKE_WORD_REQUIRED", True)
    monkeypatch.setattr(
        router_module.settings, "AGENT_GUARD_GATING_MODE", "annotation"
    )

    node = TriggerRouterNode(
        llm=StructuredFakeLLM(
            lambda _prompt: UtteranceStructureResult(dialogue_move="ASK")
        )
    )
    state = make_state(normalized_text="왜 알루미늄으로 정했지?")
    state["is_agent_command"] = False

    triggers = asyncio.run(node.classify_triggers(state))["triggers"]

    assert triggers.rationale_recall is False
    assert triggers.conflict_recall is False
    assert triggers.asset_generation is False


def test_llm_mode_keeps_guard_prompt_and_writes_no_annotation(monkeypatch):
    """기본 모드(llm)에서는 기존 경로 그대로이고 주석을 남기지 않는다."""
    from app.agent.node import trigger_router_node as router_module

    monkeypatch.setattr(router_module.settings, "AGENT_WAKE_WORD_REQUIRED", True)
    monkeypatch.setattr(router_module.settings, "AGENT_GUARD_GATING_MODE", "llm")

    node = TriggerRouterNode(
        llm=StructuredFakeLLM(lambda _prompt: GuardTriggerResult(memory_guard=True))
    )
    state = make_state(normalized_text="패드 뒤에는 스프링을 넣자.")
    state["is_agent_command"] = False

    result = asyncio.run(node.classify_triggers(state))

    assert result["triggers"].memory_guard is True
    assert "annotation" not in result


def test_annotation_failure_degrades_to_no_trigger(monkeypatch):
    """서술 LLM이 실패해도 발화 처리를 막지 않는다."""
    from app.agent.node import trigger_router_node as router_module

    monkeypatch.setattr(router_module.settings, "AGENT_WAKE_WORD_REQUIRED", True)
    monkeypatch.setattr(
        router_module.settings, "AGENT_GUARD_GATING_MODE", "annotation"
    )

    def explode(_prompt):
        raise RuntimeError("structure llm down")

    node = TriggerRouterNode(llm=StructuredFakeLLM(explode))
    state = make_state()
    state["is_agent_command"] = False

    result = asyncio.run(node.classify_triggers(state))

    assert result["triggers"] == TriggerResult()
    assert result["errors"] == ["structure_classification_failed"]
    assert "annotation" not in result


def test_annotation_is_persisted_once_per_utterance_and_schema_version():
    """같은 발화를 다시 분석하면 행이 늘지 않고 갱신된다."""
    from app.repository.agent_repository import AgentRepository

    stored = []

    class FakeQuery:
        def filter(self, *_args):
            return self

        def first(self):
            return stored[0] if stored else None

    db = Mock()
    db.query.return_value = FakeQuery()
    db.add.side_effect = lambda entity: stored.append(entity)

    repository = AgentRepository()
    utterance_id = uuid4()
    first = repository.upsert_annotation(
        db,
        utterance_id=utterance_id,
        dialogue_move=DialogueMove.PROPOSE,
        stance=Stance.FOR,
        confidence=0.9,
        model_version="structure-v1",
    )
    second = repository.upsert_annotation(
        db,
        utterance_id=utterance_id,
        dialogue_move=DialogueMove.DECIDE,
        stance=Stance.NEUTRAL,
        confidence=0.4,
        model_version="structure-v1",
    )

    assert first is second
    assert db.add.call_count == 1
    assert second.dialogue_move == DialogueMove.DECIDE
    assert second.stance == Stance.NEUTRAL


def test_llm_routing_result_is_reused_instead_of_second_structure_call(monkeypatch):
    """라우팅에서 받은 구조 서술을 재사용해 같은 발화를 두 번 분류하지 않는다."""
    from app.agent.node import trigger_router_node as router_module

    monkeypatch.setattr(router_module.settings, "AGENT_WAKE_WORD_REQUIRED", True)
    monkeypatch.setattr(
        router_module.settings, "AGENT_GUARD_GATING_MODE", "annotation"
    )

    calls = []

    def explode(_prompt):
        calls.append(1)
        raise AssertionError("구조 LLM을 다시 부르면 안 된다")

    node = TriggerRouterNode(llm=StructuredFakeLLM(explode))
    state = make_state(normalized_text="패드 뒤에는 스프링을 넣자.")
    state["is_agent_command"] = False
    state["annotation"] = AnnotationDraft(
        dialogue_move="PROPOSE",
        stance="FOR",
        confidence=0.9,
        model_version="structure-v1",
    )

    result = asyncio.run(node.classify_triggers(state))

    assert calls == []
    assert result["triggers"].memory_guard is True


def test_llm_topic_routing_falls_back_to_embedding_on_failure():
    """topic 배정은 발화 저장의 전제라 LLM이 죽어도 발화를 잃지 않는다."""
    from app.service.utterance.llm_topic_routing_service import (
        LlmTopicRoutingService,
    )

    fallback_topic_id = uuid4()
    fallback = Mock()
    fallback.route_topic.return_value = fallback_topic_id

    topic_repository = Mock()
    topic_repository.find_active_topics.return_value = [
        SimpleNamespace(topic_id=uuid4(), summary="기존 주제", centroid_embedding=None)
    ]

    def explode(_prompt):
        raise RuntimeError("llm down")

    service = LlmTopicRoutingService(
        llm=StructuredFakeLLM(explode),
        topic_repository=topic_repository,
        utterance_repository=Mock(),
        fallback_service=fallback,
    )

    outcome = asyncio.run(
        service.route(
            Mock(),
            room_id=uuid4(),
            utterance_id=uuid4(),
            normalized_text="지붕을 씌우는 건 어때?",
            embedding=[0.1, 0.2, 0.3],
            room_locked=True,
        )
    )

    assert outcome.topic_id == fallback_topic_id
    assert outcome.annotation is None
    assert outcome.route_kind == "embedding_fallback"
    assert fallback.route_topic.call_count == 1


def test_llm_topic_routing_creates_first_topic_without_calling_llm():
    """topic이 하나도 없으면 물어볼 것이 없다."""
    from app.service.utterance.llm_topic_routing_service import (
        LlmTopicRoutingService,
    )

    new_topic_id = uuid4()
    topic_repository = Mock()
    topic_repository.find_active_topics.return_value = []
    topic_repository.create.return_value = SimpleNamespace(topic_id=new_topic_id)

    def explode(_prompt):
        raise AssertionError("첫 topic에는 LLM을 부르지 않는다")

    service = LlmTopicRoutingService(
        llm=StructuredFakeLLM(explode),
        topic_repository=topic_repository,
        utterance_repository=Mock(),
        fallback_service=Mock(),
    )

    outcome = asyncio.run(
        service.route(
            Mock(),
            room_id=uuid4(),
            utterance_id=uuid4(),
            normalized_text="거치대 위치부터 정하자.",
            embedding=[0.1, 0.2, 0.3],
            room_locked=True,
        )
    )

    assert outcome.topic_id == new_topic_id
    assert outcome.route_kind == "first"


def _guide_service():
    service = RealtimeAgentResultService(
        session_factory=Mock(),
        agent_repository=Mock(),
        asset_adapter=Mock(),
    )
    service._persist_alerts = Mock(return_value=[])
    service._persist_annotation = Mock()
    return service


def test_agent_guide_evidence_follows_the_client_spec_shape():
    """클라이언트 AGENT_GUIDE 스펙의 evidence 구조를 그대로 채운다."""
    from datetime import datetime, timezone

    fact_id, memory_id, utterance_id = uuid4(), uuid4(), uuid4()
    created_at = datetime(2026, 9, 16, 4, 30, tzinfo=timezone.utc)
    service = _guide_service()

    events = asyncio.run(
        service.persist_and_build_events(
            room_id=uuid4(),
            user_id=uuid4(),
            utterance_id=uuid4(),
            topic_id=uuid4(),
            alerts=[],
            responses=[
                AgentResponse(
                    response_type="RATIONALE_RECALL",
                    message="콘센트를 쓰지 않기로 한 이유는 …",
                    related_fact_ids=[fact_id],
                    source_utterance_ids=[utterance_id],
                )
            ],
            generation_requests=[],
            current_utterance_text="왜 콘센트를 안 쓰기로 했지?",
            current_utterance_created_at=created_at,
            retrieved_facts=[
                FactRecord(
                    design_fact_id=fact_id,
                    topic_id=uuid4(),
                    fact_type="DECISION",
                    status="ACTIVE",
                    content="콘센트는 사용하지 않는다",
                    target_scope="전원부",
                    design_dimension="전원",
                )
            ],
            retrieved_memories=[
                MemoryRecord(
                    semantic_memory_id=memory_id,
                    topic_id=uuid4(),
                    memory_type="DECISION",
                    status="ACTIVE",
                    content="전원은 태양광만 쓴다",
                )
            ],
            source_utterances=[
                SourceUtteranceRecord(
                    utterance_id=utterance_id,
                    design_fact_id=fact_id,
                    link_role="SOURCE",
                    original_text="텃밭에 콘센트가 하나도 없어.",
                    user_id=uuid4(),
                    created_at=created_at,
                )
            ],
        )
    )

    evidence = events[0]["payload"]["evidence"]
    assert set(evidence) == {
        "current_utterance",
        "related_utterances",
        "related_facts",
        "related_memories",
    }
    assert evidence["current_utterance"]["text"] == "왜 콘센트를 안 쓰기로 했지?"
    assert evidence["current_utterance"]["created_at"] == created_at.isoformat()

    fact = evidence["related_facts"][0]
    assert set(fact) == {
        "design_fact_id",
        "fact_type",
        "status",
        "summary",
        "target_scope",
        "design_dimension",
    }
    assert fact["summary"] == "콘센트는 사용하지 않는다"
    assert fact["target_scope"] == "전원부"

    memory = evidence["related_memories"][0]
    assert set(memory) == {"memory_id", "memory_type", "status", "summary"}
    assert memory["memory_id"] == str(memory_id)

    utterance = evidence["related_utterances"][0]
    assert set(utterance) == {"utterance_id", "text", "user_id", "created_at"}
    assert utterance["text"] == "텃밭에 콘센트가 하나도 없어."


@pytest.mark.parametrize(
    "response_type,fact_types,expected",
    [
        ("RATIONALE_RECALL", ["DECISION"], "DECISION_RATIONALE_RECALL"),
        ("RATIONALE_RECALL", ["CONSTRAINT"], "CONSTRAINT_RATIONALE_RECALL"),
        ("RATIONALE_RECALL", ["CONSTRAINT", "DECISION"], "DECISION_RATIONALE_RECALL"),
        ("RATIONALE_RECALL", [], "DECISION_RATIONALE_RECALL"),
        ("CONFLICT_RECALL", ["CONFLICT"], "CONFLICT_RATIONALE_RECALL"),
        ("ASSET_GENERATION", [], "ASSET_GENERATION"),
    ],
)
def test_recall_response_maps_to_spec_guide_type(response_type, fact_types, expected):
    """Recall 응답은 근거 fact 종류에 따라 스펙 guide_type으로 옮겨진다."""
    service = _guide_service()
    cited = [
        FactRecord(
            design_fact_id=uuid4(),
            fact_type=fact_type,
            status="ACTIVE",
            content="근거",
        )
        for fact_type in fact_types
    ]

    guide_type = service._response_guide_type(
        AgentResponse(response_type=response_type, message="m"),
        cited,
    )

    assert guide_type == expected


def test_guard_alert_uses_spec_decision_conflict_name():
    """Guard 경고의 guide_type은 스펙 이름(DECISION_CONFLICT)을 쓴다."""
    from app.agent.subgraph.memory_guard_graph import MemoryGuardGraph

    fact_id = uuid4()
    graph = MemoryGuardGraph(
        llm=StructuredFakeLLM(lambda _p: GuardResult()),
        retrieval_service=Mock(),
    )
    state = make_state()
    state["guard_result"] = GuardResult(
        violated=True,
        violation_type="DECISION",
        related_fact_ids=[fact_id],
        confidence=0.95,
        reason="이전 결정과 충돌한다",
    )

    alerts = graph.create_alert(state)["alerts"]

    assert alerts[0].alert_type == "DECISION_CONFLICT"


def test_guard_uses_only_confirmed_decisions_as_violation_evidence():
    active,confirmed=uuid4(),uuid4()
    retrieval=Mock()
    retrieval.search.return_value.facts=[
        FactRecord(design_fact_id=uid, fact_type="DECISION",status=status,content="폭 30cm")
        for uid,status in [(active,"ACTIVE"),(confirmed,"CONFIRMED")]
    ]
    llm=StructuredFakeLLM(lambda _:GuardResult(violated=True,violation_type="DECISION",
        related_fact_ids=[active,confirmed],confidence=0.99,reason="폭 변경"))
    graph=MemoryGuardGraph(retrieval_service=retrieval,llm=llm).graph
    result=asyncio.run(graph.ainvoke(make_state()))
    assert [alert.related_fact_id for alert in result["alerts"]]==[confirmed]
