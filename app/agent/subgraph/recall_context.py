"""검색 결과와 인용할 근거를 분리한다. 모델은 ID를 선택하고 서버가 원문을 조립한다."""

import asyncio
import re

from langgraph.graph import END, START, StateGraph

from app.agent.llm.provider import get_agent_llm
from app.agent.schema.evidence_schema import (
    CitationChoice,
    EvidenceBundle,
    EvidenceQuery,
)
from app.agent.schema.realtime_agent_schema import AgentResponse
from app.agent.state.realtime_agent_state import RealtimeAgentState
from app.core.config import settings
from app.core.logger import get_logger
from app.service.agent.citation_scope_service import same_scope
from app.service.agent.memory_retrieval_service import MemoryRetrievalService

logger = get_logger(__name__)


def build_evidence_context(bundle: EvidenceBundle) -> str:
    return bundle.model_dump_json(exclude={"recipient_id", "cited_ids", "candidates"})


def abstain(q: EvidenceQuery) -> dict:
    return {
        "responses": [
            AgentResponse(
                response_type=q.purpose.upper() + "_RECALL",
                message="저장된 원문만으로는 근거를 확인할 수 없습니다.",
            )
        ]
    }


def cite(q: EvidenceQuery, bundle: EvidenceBundle, choice: CitationChoice) -> dict:
    """불충분하거나 잘못된 선택은 전체를 보류한다. ID 일부만 살려 답하지 않는다."""
    if q.purpose == "guard" or bundle.recipient_id != q.requester_id:
        raise PermissionError("not a user recall")
    bundle.cited_ids = []
    facts = {f.design_fact_id: f for f in bundle.facts}
    chosen = set(choice.fact_ids)
    ids = set(choice.source_ids)
    if not choice.sufficient or not ids or not chosen <= facts.keys():
        return abstain(q)
    links = [
        link for link in bundle.links if {link.from_fact_id, link.to_fact_id} <= chosen
    ]
    raw = [u for u in bundle.raw if u.utterance_id in ids]
    if not same_scope(q, [facts[uid] for uid in chosen], links, raw):
        return abstain(q)
    checked = [
        c
        for c in bundle.checks
        if c.verified
        and c.source.design_fact_id in chosen
        and c.source.utterance_id in ids
    ]
    sources = {c.source.utterance_id: c.source for c in checked}
    sources.update({u.utterance_id: u for u in bundle.raw if u.utterance_id in ids})
    if ids != sources.keys():
        return abstain(q)
    backed = {c.source.design_fact_id for c in checked}
    connected = set(backed)
    for link in links:
        pair = {link.from_fact_id, link.to_fact_id}
        if pair & backed:
            connected.update(pair)
    if chosen - connected or (
        not q.history
        and any(
            facts[i].status in {"REJECTED", "SUPERSEDED", "RESOLVED"} for i in chosen
        )
    ):
        return abstain(q)
    if q.purpose == "rationale" and re.search("왜|이유|사유|때문|근거", q.text):
        reasons = {i for i in backed if facts[i].fact_type == "RATIONALE"}
        anchors = {i for i in chosen if facts[i].fact_type in ("DECISION", "PROPOSAL")}
        if not anchors:
            anchors = {i for i in chosen if facts[i].fact_type == "CONSTRAINT"}
        # 각 이유는 실제로 선택한 결정과 직접 연결되어야 한다.
        causal = [
            link
            for link in links
            if link.from_fact_id in reasons
            and link.to_fact_id in anchors
            and link.link_type in ("RATIONALE_OF", "SUPPORTS")
        ]
        if (
            not causal
            or {link.to_fact_id for link in causal} != anchors
            or {link.from_fact_id for link in causal} != reasons
        ):
            return abstain(q)
    if q.purpose == "conflict" and not any(
        facts[i].fact_type in ("ARGUMENT_FOR", "ARGUMENT_AGAINST", "CONFLICT")
        for i in backed
    ):
        return abstain(q)
    bundle.cited_ids = list(dict.fromkeys(choice.source_ids))
    evidence = [sources[uid] for uid in bundle.cited_ids]
    # 인용 문구 자체도 검증된 원문에서만 만든다. 이전 결정은 현재로 표현하지 않는다.
    lines = []
    for uid in bundle.cited_ids:
        records = [c for c in checked if c.source.utterance_id == uid]
        labels = []
        status = getattr(sources[uid], "status", None)
        if status in ("PROPOSED", "PENDING_CONFIRMATION"):
            labels.append("미확정 제안")
        elif status in ("SUPERSEDED", "REJECTED", "RESOLVED"):
            labels.append("이전 이력")
        for c in records:
            f = facts[c.source.design_fact_id]
            if f.status in ("SUPERSEDED", "REJECTED", "RESOLVED"):
                labels.append("이전 이력")
            elif f.fact_type == "PROPOSAL":
                labels.append("제안")
            elif f.fact_type == "ARGUMENT_AGAINST" or c.relation == "oppose":
                labels.append("반대")
            elif f.fact_type == "ARGUMENT_FOR":
                labels.append("찬성")
            elif f.fact_type == "RATIONALE":
                labels.append("이유")
        lines.append(
            f"{', '.join(dict.fromkeys(labels)) or '관련 발언'} “{sources[uid].original_text}”"
        )
    response = AgentResponse(
        response_type=q.purpose.upper() + "_RECALL",
        message="\n".join(lines),
        source_utterance_ids=bundle.cited_ids,
        related_fact_ids=list(dict.fromkeys(choice.fact_ids)),
    )
    return {
        "responses": [response],
        "retrieved_facts": [facts[i] for i in response.related_fact_ids],
        "fact_links": links,
        "source_utterances": evidence,
    }


class RecallGraph:
    purpose: str
    prompt: object

    def __init__(
        self, *, retrieval_service: MemoryRetrievalService | None = None, llm=None
    ):
        self.retrieval_service = retrieval_service or MemoryRetrievalService()
        self.response_chain = self.prompt | (llm or get_agent_llm())
        builder = StateGraph(RealtimeAgentState)
        builder.add_node("recall", self.recall)
        builder.add_edge(START, "recall")
        builder.add_edge("recall", END)
        self.graph = builder.compile(name=self.purpose.title() + "Recall")

    async def recall(self, state: RealtimeAgentState) -> dict:
        if settings.AGENT_WAKE_WORD_REQUIRED and state.get("is_agent_command") is False:
            return {"errors": ["explicit_recall_required"]}
        return await self.answer(EvidenceQuery.from_state(state, self.purpose))

    async def answer(self, q: EvidenceQuery) -> dict:
        if q.purpose != self.purpose:
            raise ValueError("wrong recall path")
        try:
            bundle = await asyncio.to_thread(self.retrieval_service.search, q)
        except Exception as exc:
            logger.warning("[recall_failed] stage=search type=%s", type(exc).__name__)
            return {"errors": [self.purpose + "_retrieval_failed"]}
        if not (bundle.checks or bundle.raw):
            return abstain(q)
        try:
            result = await asyncio.wait_for(
                self.response_chain.ainvoke(
                    {
                        "normalized_text": q.text,
                        "evidence_context": build_evidence_context(bundle),
                    }
                ),
                timeout=settings.AGENT_LLM_TIMEOUT_SECONDS,
            )
            choice = CitationChoice.model_validate_json(result.content)
            # NLI 중립인 연결만 모델이 추가 확인한다. 반대 결과는 뒤집을 수 없다.
            confirmed = set(choice.confirmed_pairs)
            for check in bundle.checks:
                source = check.source
                if (
                    check.relation == "neutral"
                    and source.link_role != "VIOLATION_TRIGGER"
                    and (source.utterance_id, source.design_fact_id) in confirmed
                ):
                    check.verified = True
                    check.relation = (
                        "oppose"
                        if source.link_role == "OPPOSING_EVIDENCE"
                        else "support"
                    )
            await asyncio.to_thread(self.retrieval_service.require_recipient, q)
            return cite(q, bundle, choice)
        except PermissionError:
            return {"errors": ["recall_recipient_left"]}
        except Exception as exc:
            logger.warning("[recall_failed] stage=citation type=%s", type(exc).__name__)
            return {**abstain(q), "errors": [self.purpose + "_response_failed"]}
