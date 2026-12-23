import asyncio

from langchain_core.language_models import BaseChatModel
from langgraph.graph import END, START, StateGraph

from app.agent.llm.provider import get_agent_llm
from app.agent.prompt.memory_guard_prompt import MEMORY_GUARD_PROMPT
from app.agent.schema.evidence_schema import EvidenceQuery
from app.agent.schema.realtime_agent_schema import AlertDraft, GuardResult
from app.agent.state.realtime_agent_state import RealtimeAgentState
from app.core.config import settings
from app.core.logger import get_logger
from app.service.agent.conflict_judgement_service import ConflictJudgementService
from app.service.agent.memory_retrieval_service import MemoryRetrievalService

logger = get_logger(__name__)


class MemoryGuardGraph:
    def __init__(
        self,
        *,
        retrieval_service: MemoryRetrievalService | None = None,
        llm: BaseChatModel | None = None,
        alert_threshold: float | None = None,
    ) -> None:
        self.retrieval_service = retrieval_service or MemoryRetrievalService()
        model = llm or get_agent_llm()
        self.guard_chain = MEMORY_GUARD_PROMPT | model.with_structured_output(
            GuardResult,
        )
        self.alert_threshold = (
            settings.MEMORY_GUARD_ALERT_THRESHOLD
            if alert_threshold is None
            else alert_threshold
        )
        self.graph = self._compile()

    def _compile(self):
        builder = StateGraph(RealtimeAgentState)
        builder.add_node("retrieve_facts", self.retrieve_facts)
        builder.add_node("judge_violation", self.judge_violation)
        builder.add_node("confidence_check", self.confidence_check)
        builder.add_node("create_alert", self.create_alert)
        builder.add_edge(START, "retrieve_facts")
        builder.add_conditional_edges(
            "retrieve_facts",
            self._route_after_retrieval,
        )
        builder.add_edge("judge_violation", "confidence_check")
        builder.add_conditional_edges(
            "confidence_check",
            self._route_after_confidence,
        )
        builder.add_edge("create_alert", END)
        return builder.compile(name="MemoryGuard")

    async def retrieve_facts(self, state: RealtimeAgentState) -> dict:
        try:
            bundle = await asyncio.to_thread(
                self.retrieval_service.search, EvidenceQuery.from_state(state, "guard")
            )
            facts = bundle.facts
            logger.info(
                "[memory_guard_retrieved] room_id=%s | utterance_id=%s "
                "| fact_count=%s | top_similarity=%s | llm_skipped=%s",
                state["room_id"],
                state["utterance_id"],
                len(facts),
                max(
                    (
                        fact.similarity
                        for fact in facts
                        if fact.similarity is not None
                    ),
                    default=None,
                ),
                not facts,
            )
            if settings.AGENT_STRUCTURED_GUARD:
                return {"retrieved_facts": facts, "guard_bases": bundle.guard_bases}
            return {"retrieved_facts": facts}
        except Exception as error:
            logger.exception(
                "[memory_guard_retrieval_failed] room_id=%s | utterance_id=%s | error=%s",
                state["room_id"],
                state["utterance_id"],
                str(error),
            )
            return {"errors": ["memory_guard_retrieval_failed"]}

    @staticmethod
    def _eligible(fact) -> bool:
        # 기존 배치의 제약은 유지한다. 결정 위반에는 방장이 확정한 근거만 쓴다.
        return fact.fact_type != "DECISION" or fact.status == "CONFIRMED"

    async def judge_violation(self, state: RealtimeAgentState) -> dict:
        if settings.AGENT_STRUCTURED_GUARD:
            service = ConflictJudgementService(
                self.retrieval_service.nli, self.guard_chain, settings.AGENT_LLM_TIMEOUT_SECONDS
            )
            conflicts = await service.judge(
                EvidenceQuery.from_state(state, "guard"), state.get("guard_bases", [])
            )
            hits = [c for c in conflicts if c.outcome == "violation"]
            best = max(hits, key=lambda c: (c.severity == "high", c.confidence), default=None)
            decision = GuardResult() if not best else GuardResult(
                violated=True, violation_type=best.basis.kind, confidence=best.confidence,
                related_fact_ids=[best.basis.fact_id], reason=best.reason
            )
            return {"conflicts": list(conflicts), "guard_result": decision}
        facts_context = "\n".join(
            f"- id={fact.design_fact_id}; type={fact.fact_type}; status={fact.status}; content={fact.content}"
            for fact in state["retrieved_facts"]
            if self._eligible(fact)
        )
        try:
            result = await self.guard_chain.ainvoke(
                {
                    "normalized_text": state["normalized_text"],
                    "facts_context": facts_context,
                },
            )
            guard_result = (
                result
                if isinstance(result, GuardResult)
                else GuardResult.model_validate(result)
            )
            fact_type_by_id = {
                fact.design_fact_id: fact.fact_type
                for fact in state["retrieved_facts"]
                if self._eligible(fact)
            }
            guard_result.related_fact_ids = [
                fact_id
                for fact_id in guard_result.related_fact_ids
                if fact_type_by_id.get(fact_id) == guard_result.violation_type
            ]
            return {"guard_result": guard_result}
        except Exception as error:
            logger.exception(
                "[memory_guard_judgement_failed] room_id=%s | utterance_id=%s | error=%s",
                state["room_id"],
                state["utterance_id"],
                str(error),
            )
            return {
                "guard_result": GuardResult(),
                "errors": ["memory_guard_judgement_failed"],
            }

    def confidence_check(self, state: RealtimeAgentState) -> dict:
        if settings.AGENT_STRUCTURED_GUARD and settings.AGENT_INTERVENTION_ENABLED:
            return {"guard_passed": False}
        result = state["guard_result"]
        guard_passed = bool(
            result.violated
            and result.violation_type != "NONE"
            and result.related_fact_ids
            and result.confidence >= self.alert_threshold
        )
        logger.info(
            "[memory_guard_decision] room_id=%s | utterance_id=%s | violated=%s "
            "| violation_type=%s | confidence=%s | related_fact_count=%s "
            "| alert_created=%s",
            state["room_id"],
            state["utterance_id"],
            result.violated,
            result.violation_type,
            result.confidence,
            len(result.related_fact_ids),
            guard_passed,
        )
        return {"guard_passed": guard_passed}

    def create_alert(self, state: RealtimeAgentState) -> dict:
        result = state["guard_result"]
        alert_type = (
            "DECISION_CONFLICT"
            if result.violation_type == "DECISION"
            else "CONSTRAINT_VIOLATION"
        )
        return {
            "alerts": [
                AlertDraft(
                    alert_type=alert_type,
                    related_fact_id=fact_id,
                    confidence=result.confidence,
                    message=(
                        result.reason
                        or "기존 설계 결정 또는 제약과의 충돌을 확인해 주세요."
                    ),
                )
                for fact_id in result.related_fact_ids
            ]
        }

    @staticmethod
    def _route_after_retrieval(state: RealtimeAgentState) -> str:
        if settings.AGENT_STRUCTURED_GUARD and not state.get("errors"):
            return "judge_violation"
        eligible = any(MemoryGuardGraph._eligible(f) for f in state["retrieved_facts"])
        return "judge_violation" if eligible else END

    @staticmethod
    def _route_after_confidence(state: RealtimeAgentState) -> str:
        return "create_alert" if state["guard_passed"] else END
