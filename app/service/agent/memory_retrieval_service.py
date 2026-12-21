from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.agent.schema.evidence_schema import (
    Candidate,
    EvidenceBundle,
    EvidenceQuery,
    SourceCheck,
)
from app.agent.schema.working_memory_schema import MemoryItem
from app.core.config import settings
from app.db.session import SessionLocal
from app.model.enum import DesignFactLinkType
from app.repository import evidence_approval_repository as approvals
from app.repository.evidence_search_repository import EvidenceSearchRepository, terms
from app.repository.memory_repository import MemoryRepository
from app.service.agent.evidence_ranking_service import EvidenceRankingService
from app.service.agent.nli_service import NliService, get_nli_service
from app.service.agent.working_memory_service import WorkingMemoryService


class MemoryRetrievalService:
    def __init__(
        self,
        *,
        session_factory: Callable[[], Session] = SessionLocal,
        repository: MemoryRepository | None = None,
        top_k: int | None = None,
        search_repository: EvidenceSearchRepository | None = None,
        ranking: EvidenceRankingService | None = None,
        nli: NliService | None = None,
        channels: tuple[str, ...] | None = None,
        targets: tuple[str, ...] = ("fact", "utterance"),
        minimum: float | None = None,
        expand_links: bool = True,
    ):
        self.session_factory = session_factory
        self.repository = repository or MemoryRepository()
        self.search_repository = search_repository or EvidenceSearchRepository()
        self.top_k = top_k or settings.AGENT_RETRIEVAL_TOP_K
        self.ranking = ranking or EvidenceRankingService()
        self.nli = nli or get_nli_service(settings.AGENT_NLI_LOCAL_PATH)
        self.targets = targets
        self.channels = channels or (
            ("lexical", "vector") if settings.AGENT_HYBRID_SEARCH else ("vector",)
        )
        self.minimum = (
            settings.AGENT_EVIDENCE_MIN_SIMILARITY if minimum is None else minimum
        )
        self.expand_links = expand_links

    def read_as_of(
        self, *, room_id: UUID, user_id: UUID, cutoff: int | None = None, history: bool = False
    ) -> list[MemoryItem]:
        with self.session_factory() as db:
            return WorkingMemoryService(db, room_id=room_id, actor_id=user_id).read_as_of(
                cutoff, history=history
            )

    def propose(self, query: EvidenceQuery, *, expires_at: datetime) -> None:
        with self.session_factory() as db, db.begin():
            approvals.propose(db, query, expires_at=expires_at)

    def decide(self, query: EvidenceQuery, *, leader_id: UUID, approve: bool) -> None:
        with self.session_factory() as db, db.begin():
            approvals.transition(
                db,
                query,
                actor_id=leader_id,
                action="approved" if approve else "rejected",
            )

    def require_recipient(self, query: EvidenceQuery) -> None:
        """모델 응답 대기 중 퇴장한 요청자에게 원문을 반환하지 않는다."""
        with self.session_factory() as db:
            approvals.require_member(db, query.room_id, query.requester_id)

    def search(self, query: EvidenceQuery) -> EvidenceBundle:
        """호출자가 구분한 검색 목적에 맞춰 승인 소비 후에만 근거를 읽는다."""
        if query.mode == "proposal":
            # 후속 모델 실패와 무관하게 같은 승인은 한 번만 소비한다.
            with self.session_factory() as db, db.begin():
                approvals.transition(
                    db, query, actor_id=query.requester_id, action="consumed"
                )
        with self.session_factory() as db:
            approvals.require_member(db, query.room_id, query.requester_id)
            topics, text = self.search_repository.context(db, query)
            snapshot = self.search_repository.snapshots(db, query)
            snapshots, snapshot_sources, blocked = (
                snapshot.facts,
                snapshot.sources,
                snapshot.blocked,
            )
            candidates = self._candidates(db, query, topics, text, snapshots, blocked)
            seeds = [c.id for c in candidates if c.kind == "fact"]
            if query.purpose == "guard":
                # 확정 이력은 임베딩이 아직 없는 배치 직후에도 사용한다.
                confirmed = [
                    uid
                    for uid, f in snapshots.items()
                    if f.status == "CONFIRMED"
                    and (not topics or f.topic_id in topics)
                    and f.fact_type in ("DECISION", "CONSTRAINT")
                ]
                seeds = list(dict.fromkeys(confirmed + seeds))[: self.top_k]
            facts, links, sources = self.repository.find_related_fact_context(
                db,
                room_id=query.room_id,
                seed_fact_ids=seeds,
                link_types=list(DesignFactLinkType)
                if self.expand_links and query.purpose != "guard"
                else [],
                cutoff=query.cutoff,
                history=query.history,
            )
            visible = {
                f.design_fact_id: snapshots.get(f.design_fact_id, f)
                for f in facts
                if f.design_fact_id not in blocked
            }
            visible.update({uid: snapshots[uid] for uid in seeds if uid in snapshots})
            for c in candidates:
                if c.kind == "fact" and c.id in visible:
                    visible[c.id].similarity = c.similarity
            if query.purpose == "guard":
                available = {(s.design_fact_id, s.utterance_id) for s in snapshot_sources}
                bases = [
                    b for uid, b in snapshot.bases.items()
                    if uid in seeds and uid in visible and b.source_ids
                    and all((uid, sid) in available for sid in b.source_ids)
                ]
                return EvidenceBundle(
                    guard_bases=bases,
                    candidates=candidates,
                    facts=[visible[i] for i in seeds if i in visible],
                )
            links = [
                link
                for link in links
                if {link.from_fact_id, link.to_fact_id} <= visible.keys()
            ]
            sources = [
                s for s in sources if s.design_fact_id not in snapshots
            ] + snapshot_sources
            sources = [s for s in sources if s.design_fact_id in visible]
            raw_ids = {c.id for c in candidates if c.kind == "utterance"}
            originals = self.search_repository.originals(
                db, query, raw_ids | {s.utterance_id for s in sources}
            )
            for uid, source in originals.items():
                source.status = snapshot.states.get(uid)
            sources = [
                s
                for s in sources
                if s.utterance_id in originals
                and (s.user_id, s.created_at, s.original_text)
                == (
                    originals[s.utterance_id].user_id,
                    originals[s.utterance_id].created_at,
                    originals[s.utterance_id].original_text,
                )
            ]
        scores = self.nli.predict_pairs(
            [(s.original_text, visible[s.design_fact_id].content) for s in sources]
        )
        checks = []
        for source, score in zip(sources, scores, strict=True):
            relation = (
                "support"
                if score.entailment >= 0.8
                else "oppose"
                if score.contradiction >= 0.8
                else "neutral"
            )
            opposition = source.link_role == "OPPOSING_EVIDENCE"
            verified = (
                relation == ("oppose" if opposition else "support")
                and source.link_role != "VIOLATION_TRIGGER"
            )
            checks.append(
                SourceCheck(source=source, relation=relation, verified=verified)
            )
        # 이미 검증에서 탈락한 연결을 독립 원문으로 우회하지 않는다.
        standalone = raw_ids - {s.utterance_id for s in sources}
        return EvidenceBundle(
            candidates=candidates,
            facts=list(visible.values()),
            links=links,
            checks=checks,
            raw=[
                originals[x]
                for x in sorted(standalone)
                if x in originals
                and (
                    query.history
                    or originals[x].status not in ("REJECTED", "SUPERSEDED", "RESOLVED")
                )
            ],
            recipient_id=query.requester_id,
        )

    def _candidates(self, db, q, topics, text, snapshots, blocked):
        kinds = ("fact",) if q.purpose == "guard" else self.targets
        lists = {"lexical": [], "vector": []}
        limit = max(20, self.top_k)
        for channel in self.channels:
            for kind in kinds:
                rows = self.search_repository.candidates(
                    db,
                    q,
                    text=text,
                    topics=topics,
                    limit=limit,
                    kind=kind,
                    channel=channel,
                    minimum=max(self.minimum, settings.AGENT_RETRIEVAL_MIN_SIMILARITY),
                )
                if kind == "fact":
                    rows = [
                        c
                        for c in rows
                        if c.id not in blocked
                        and (c.id not in snapshots or snapshots[c.id].content == c.text)
                    ]
                    if channel == "lexical":
                        present = {c.id for c in rows}
                        rows.extend(
                            Candidate(
                                kind="fact", id=uid, text=f.content, topic_id=f.topic_id
                            )
                            for uid, f in snapshots.items()
                            if uid not in present
                            and (not topics or f.topic_id in topics)
                            and set(terms(text)).intersection(terms(f.content))
                        )
                lists[channel].extend(rows)
        # 각 유형에서 얻은 후보를 공통 거리 순서로 정렬한 뒤 결합한다.
        lists["lexical"].sort(key=lambda c: (-c.score, c.kind, c.id))
        lists["vector"].sort(key=lambda c: (-c.similarity, c.kind, c.id))
        if "fact" in kinds and "utterance" in kinds:
            # 문장과 Fact가 같은 근거이면 한 슬롯만 사용한다. 원문은 연결 검증에서 다시 읽는다.
            ids = {c.id for group in lists.values() for c in group if c.kind == "fact"}
            sources = self.search_repository.source_map(db, q, ids)
            for channel, group in lists.items():
                rows = {c.id: c for c in group if c.kind == "fact"}
                lists[channel] = [
                    rows.get(sources.get(c.id), c) if c.kind == "utterance" else c
                    for c in group
                ]
        return self.ranking.rank(
            q.text, lists["lexical"], lists["vector"], top_k=self.top_k
        )
