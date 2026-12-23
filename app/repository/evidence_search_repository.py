"""모든 검색 분기에 방, 도착 시각과 이력 범위를 먼저 적용한다."""

import re
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.agent.schema.conflict_schema import GuardBasis
from app.agent.schema.evidence_schema import Candidate, EvidenceQuery, RawSource
from app.agent.schema.realtime_agent_schema import FactRecord, SourceUtteranceRecord
from app.model import Base, DesignFact, DesignFactUtteranceLink, Utterance
from app.repository.memory_repository import fact_time_filter


def terms(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9가-힣]+", text.lower())
    return list(
        dict.fromkeys(
            w
            for w in tokens
            if len(w) > 1 and w not in {"노드베어", "이유", "왜", "알려줘"}
        )
    )[:32]


def _utterances(q):
    filters = [
        Utterance.room_id == q.room_id,
        Utterance.created_at <= q.cutoff,
        Utterance.state != "SKIP",
    ]
    if q.utterance_id:
        filters.extend(
            [Utterance.utterance_id != q.utterance_id, Utterance.created_at < q.cutoff]
        )
    return filters


@dataclass
class MemorySnapshot:
    bases: dict[UUID, GuardBasis] = field(default_factory=dict)
    facts: dict[UUID, FactRecord] = field(default_factory=dict)
    sources: list[SourceUtteranceRecord] = field(default_factory=list)
    blocked: set[UUID] = field(default_factory=set)
    states: dict[UUID, str] = field(default_factory=dict)


class EvidenceSearchRepository:
    def context(self, db: Session, q: EvidenceQuery) -> tuple[tuple[UUID, ...], str]:
        ids = list(q.topic_context)
        pending = []
        if q.utterance_id:
            current = db.scalar(
                select(Utterance).where(
                    Utterance.room_id == q.room_id,
                    Utterance.utterance_id == q.utterance_id,
                    Utterance.user_id == q.requester_id,
                    Utterance.created_at <= q.cutoff,
                )
            )
            if current is None:
                raise PermissionError("unknown question")
            # #80 관측이 등록된 경우에만 보류 중인 양쪽 주제와 원문 ID를 읽는다.
            table = Base.metadata.tables.get("topic_observations")
            if table is not None:
                ctx = db.scalar(
                    select(table.c.context).where(
                        table.c.room_id == q.room_id,
                        table.c.utterance_id == q.utterance_id,
                        table.c.observed_at <= q.cutoff,
                    )
                )
                if ctx:
                    ids.extend(UUID(x) for x in ctx["search_ids"])
                    pending = [UUID(x) for x in ctx["candidate_utterance_ids"]]
        nearby = []
        if q.utterance_id and (ids or pending):
            nearby = db.scalars(
                select(Utterance.original_text)
                .where(
                    *_utterances(q),
                    or_(
                        Utterance.topic_id.in_(ids), Utterance.utterance_id.in_(pending)
                    ),
                )
                .order_by(
                    Utterance.utterance_id.in_(pending).desc(),
                    Utterance.created_at.desc(),
                    Utterance.utterance_id,
                )
                .limit(3)
            ).all()
        return tuple(dict.fromkeys(ids)), " ".join([q.text, *nearby])

    def scope(self, q: EvidenceQuery, topics: tuple[UUID, ...], kind: str):
        if kind == "fact":
            model = DesignFact
            key, content = model.design_fact_id, model.content
            filters = [model.room_id == q.room_id, *fact_time_filter(q.cutoff)]
            if not q.history:
                filters.append(model.status.in_(["ACTIVE", "CONFIRMED"]))
            if q.purpose == "guard":
                filters.append(model.fact_type.in_(["CONSTRAINT", "DECISION"]))
        else:
            model = Utterance
            key, content = model.utterance_id, model.original_text
            filters = _utterances(q)
            # 실효된 결정의 출처가 독립 원문으로 다시 들어오는 경로도 차단한다.
            if not q.history:
                filters.append(
                    ~select(DesignFactUtteranceLink.utterance_id)
                    .join(DesignFact)
                    .where(
                        DesignFactUtteranceLink.utterance_id == key,
                        DesignFact.room_id == q.room_id,
                        DesignFactUtteranceLink.created_at <= q.cutoff,
                        or_(
                            DesignFact.status.in_(
                                ["SUPERSEDED", "REJECTED", "RESOLVED"]
                            ),
                            DesignFact.updated_at > q.cutoff,
                        ),
                    )
                    .exists()
                )
        if topics:
            filters.append(model.topic_id.in_(topics))
        return model, key, content, filters

    def candidates(
        self,
        db: Session,
        q: EvidenceQuery,
        *,
        text: str,
        topics: tuple[UUID, ...],
        limit: int,
        kind: str,
        channel: str,
        minimum: float,
    ) -> list[Candidate]:
        model, key, content, filters = self.scope(q, topics, kind)
        if channel == "vector":
            if not q.embedding:
                return []
            metric = model.embedding.cosine_distance(list(q.embedding))
            filters.extend([model.embedding.isnot(None), metric <= 1.0 - minimum])
            order = [metric.asc()]
        else:
            words = terms(text)
            if not words:
                return []
            document = func.to_tsvector("simple", content)
            # 조사가 붙은 한국어 명사는 어간 접두어로도 조회한다.
            stems = [
                re.sub(r"(?<=[가-힣])(을|를|은|는|으로|에서|에)$", "", w)
                for w in terms(q.text)
            ]
            query = func.to_tsquery(
                "simple", " | ".join(words + [w + ":*" for w in stems if len(w) > 1])
            )
            filters.append(document.op("@@")(query))
            metric = func.ts_rank_cd(document, query)
            order = [metric.desc(), key]
        rows = db.execute(
            select(key, content, model.topic_id, metric)
            .where(*filters)
            .order_by(*order)
            .limit(limit)
        )
        return [
            Candidate(
                kind=kind,
                id=uid,
                text=body,
                topic_id=topic,
                score=float(value),
                similarity=1.0 - float(value) if channel == "vector" else None,
            )
            for uid, body, topic, value in rows
        ]

    def source_map(
        self, db: Session, q: EvidenceQuery, ids: set[UUID]
    ) -> dict[UUID, UUID]:
        if not ids:
            return {}
        link = DesignFactUtteranceLink
        rows = db.execute(
            select(link.utterance_id, link.design_fact_id)
            .join(Utterance)
            .where(
                *_utterances(q),
                link.design_fact_id.in_(ids),
                link.created_at <= q.cutoff,
                link.link_role == "SOURCE",
            )
            .order_by(link.design_fact_id)
        )
        return dict(rows.all())

    def originals(
        self, db: Session, q: EvidenceQuery, ids: set[UUID]
    ) -> dict[UUID, RawSource]:
        if not ids:
            return {}
        rows = db.scalars(
            select(Utterance).where(*_utterances(q), Utterance.utterance_id.in_(ids))
        )
        return {
            u.utterance_id: RawSource.model_validate(u, from_attributes=True)
            for u in rows
        }

    def snapshots(self, db: Session, q: EvidenceQuery) -> MemorySnapshot:
        """#83이 설치된 DB에서는 원본이 바뀌어도 당시의 내용과 출처만 복원한다."""
        table = Base.metadata.tables.get("memory_events")
        if table is None:
            if q.memory_seq is not None:
                raise ValueError("memory sequence unavailable")
            return MemorySnapshot()
        c = table.c
        filters = [c.room_id == q.room_id, c.created_at <= q.cutoff]
        if q.memory_seq is not None:
            filters.append(c.seq <= q.memory_seq)
        rows = (
            db.execute(
                select(table).where(*filters).order_by(c.seq.desc(), c.version.desc())
            )
            .mappings()
            .all()
        )
        horizon = rows[0]["seq"] if rows else 0
        snapshot = MemorySnapshot()
        by_id = snapshot.facts
        blocked = snapshot.blocked
        if q.memory_seq is not None:
            # 현재 ORM 행을 통해 순번 이후에 승인한 결정이 섞이지 않게 한다.
            blocked.update(
                db.scalars(
                    select(c.fact_id).where(
                        c.room_id == q.room_id,
                        c.seq > q.memory_seq,
                        c.fact_id.isnot(None),
                    )
                )
            )
        sources = []
        for row in rows:
            uid = row["fact_id"]
            status = row["status"]
            expired = row["until"] is not None and row["until"] <= horizon
            if not expired or q.history:
                for x in row["source_ids"]:
                    snapshot.states.setdefault(
                        UUID(x), "SUPERSEDED" if expired else status
                    )
            if expired or status in ("SUPERSEDED", "REJECTED", "RESOLVED"):
                if uid and uid not in by_id:
                    blocked.add(uid)
                if not q.history:
                    continue
                if expired:
                    status = "SUPERSEDED"
            if uid is None or uid in by_id:
                continue
            blocked.discard(uid)
            claim = row["claim"]
            if q.purpose == "guard" and (
                claim["kind"] not in ("CONSTRAINT", "DECISION")
                # ACTIVE 결정은 검색 문맥에만 남기고 Guard._eligible에서 제외한다.
                or status not in ("CONFIRMED", "ACTIVE")
            ):
                blocked.add(uid)
                continue
            value = claim["value"]
            if row["action"] == "approve":
                value = " ".join(
                    filter(
                        None,
                        [
                            claim["target"],
                            claim["dimension"],
                            claim.get("condition"),
                            value + claim.get("unit", ""),
                        ],
                    )
                )
            by_id[uid] = FactRecord(
                design_fact_id=uid,
                topic_id=row["topic_id"],
                fact_type=claim["kind"],
                content=value,
                status=status,
                target_scope=claim["target"],
                design_dimension=claim["dimension"],
            )
            if q.purpose == "guard":
                snapshot.bases[uid] = GuardBasis(
                    room_id=q.room_id, topic_id=row["topic_id"], fact_id=uid,
                    source_ids=row["source_ids"], version=row["version"],
                    recorded_at=row["created_at"], status=status, action=row["action"],
                    **claim,
                )
            sources.extend((uid, UUID(x)) for x in row["source_ids"])
        raw = self.originals(db, q, {x for _, x in sources})
        snapshot.sources = [
            SourceUtteranceRecord(
                **raw[x].model_dump(), design_fact_id=uid, link_role="SOURCE"
            )
            for uid, x in sources
            if x in raw
        ]
        return snapshot
