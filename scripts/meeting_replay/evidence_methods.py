"""NX-E05 개발용 후보. 동일한 권한·시점 필터 뒤 작은 자료에서만 형태소를 비교한다."""

import math
import os
import re
from collections import Counter
from functools import lru_cache

from sqlalchemy import Integer, String, column, func, select, values

from app.agent.schema.evidence_schema import Candidate, CitationChoice, EvidenceQuery
from app.agent.subgraph.recall_context import cite
from app.repository.evidence_search_repository import EvidenceSearchRepository, terms
from app.service.agent.evidence_ranking_service import EvidenceRankingService
from app.service.agent.memory_retrieval_service import MemoryRetrievalService


@lru_cache(maxsize=1)
def kiwi():
    from kiwipiepy import Kiwi

    return Kiwi(num_workers=1)


def tokens(text):
    return [
        w.form.lower()
        for w in kiwi().tokenize(text)
        if w.tag.startswith(("N", "V", "SL", "SN"))
        and re.fullmatch("[a-zA-Z0-9가-힣]+", w.form)
    ]


def bm25(documents, words):
    lengths = [len(d) for d in documents]
    average = sum(lengths) / len(lengths) or 1
    df = Counter(t for d in documents for t in set(d))
    result = []
    for doc in documents:
        counts = Counter(doc)
        result.append(
            sum(
                math.log(1 + (len(documents) - df[t] + 0.5) / (df[t] + 0.5))
                * counts[t]
                * 2.2
                / (counts[t] + 1.2 * (0.25 + 0.75 * len(doc) / average))
                for t in set(words)
            )
        )
    return result


class KiwiRepository(EvidenceSearchRepository):
    def __init__(self, method):
        self.method = method

    def candidates(self, db, q, *, text, topics, kind, limit, **kwargs):
        model, key, content, filters = self.scope(q, topics, kind)
        rows = db.execute(
            select(key, content, model.topic_id).where(*filters).order_by(key)
        ).all()
        words = tokens(text)
        if not rows or not words:
            return []
        docs = [tokens(r[1]) for r in rows]
        if self.method == "kiwi-bm25":
            scores = bm25(docs, words)
        else:
            table = values(
                column("ix", Integer), column("body", String), name="docs"
            ).data([(i, " ".join(d)) for i, d in enumerate(docs)])
            score = func.ts_rank_cd(
                func.to_tsvector("simple", table.c.body),
                func.to_tsquery("simple", " | ".join(words)),
            )
            scores = db.scalars(select(score).order_by(table.c.ix)).all()
        candidates = [
            Candidate(kind=kind, id=r[0], text=r[1], topic_id=r[2], score=v)
            for r, v in zip(rows, scores, strict=True)
            if v > 0
        ]
        return sorted(candidates, key=lambda c: -c.score)[:limit]


def overlap(query, documents):
    words = set(terms(query))
    return [len(words & set(terms(d))) / max(1, len(words)) for d in documents]


METHODS = [
    "vector",
    "fts",
    "kiwi-fts",
    "kiwi-bm25",
    "facts",
    "utterances",
    "rrf",
    "weighted",
    "overlap",
    "top-k",
    "no-hop",
]


@lru_cache(maxsize=1)
def local_reranker(path):
    from sentence_transformers import CrossEncoder

    model = CrossEncoder(path, local_files_only=True, device="cpu")
    return lambda query, docs: model.predict(
        [(query, d) for d in docs], show_progress_bar=False
    )


if os.getenv("NODEXR_RERANKER_DIR"):
    METHODS.append("local-cross-encoder")


def evaluate(factory, question, method, cutoff, room, user, topic, embedding):
    channels = ("lexical", "vector")
    if method == "vector":
        channels = ("vector",)
    if method in ("fts", "kiwi-bm25", "kiwi-fts"):
        channels = ("lexical",)
    targets = {"facts": ("fact",), "utterances": ("utterance",)}.get(
        method, ("fact", "utterance")
    )
    ranking = EvidenceRankingService(
        lexical_weight=2 if method == "weighted" else 1,
        reranker=(
            local_reranker(os.environ["NODEXR_RERANKER_DIR"])
            if method == "local-cross-encoder"
            else overlap
            if method == "overlap"
            else None
        ),
    )
    service = MemoryRetrievalService(
        session_factory=factory,
        channels=channels,
        targets=targets,
        search_repository=KiwiRepository(method) if method.startswith("kiwi") else None,
        ranking=ranking,
        minimum=-1 if method == "top-k" else 0.25,
        expand_links=method != "no-hop",
    )
    text, _, purpose, history = question
    q = EvidenceQuery(
        room_id=room,
        requester_id=user,
        cutoff=cutoff,
        mode="direct",
        purpose=purpose,
        history=history,
        embedding=embedding,
        text=text,
        topic_context=(topic,),
    )
    bundle = service.search(q)
    ids = [c.id.int if c.kind == "fact" else c.id.int - 200 for c in bundle.candidates]
    # 고정 선택기. 모델의 의미 판단 정확도와 분리해 인용 허용 범위를 측정한다.
    words = set(terms(text))
    chosen = {
        f.design_fact_id for f in bundle.facts if words.intersection(terms(f.content))
    }
    if purpose == "rationale" and re.search("왜|이유|사유|때문|근거", text):
        chosen = {
            link.to_fact_id
            for link in bundle.links
            if link.link_type == "RATIONALE_OF"
            and (link.from_fact_id in chosen or link.to_fact_id in chosen)
        }
    elif purpose == "conflict":
        chosen = {
            f.design_fact_id
            for f in bundle.facts
            if f.design_fact_id in chosen
            and f.fact_type in ("CONFLICT", "ARGUMENT_AGAINST", "ARGUMENT_FOR")
        }
    for link in bundle.links:
        if link.to_fact_id in chosen:
            chosen.add(link.from_fact_id)
    sources = [
        c.source.utterance_id
        for c in bundle.checks
        if c.source.design_fact_id in chosen
    ]
    sources.extend(
        u.utterance_id
        for u in bundle.raw
        if not chosen and words.intersection(terms(u.original_text))
    )
    picked = CitationChoice(
        sufficient=bool(sources), fact_ids=list(chosen), source_ids=sources
    )
    result = cite(q, bundle, picked)
    return (
        ids,
        sorted(u.int - 200 for u in result["responses"][0].source_utterance_ids),
        [
            [link.from_fact_id.int, link.to_fact_id.int, link.link_type]
            for link in bundle.links
        ],
    )
