"""발화 검색만 채점한다. 질문 시점 전까지의 원문 이외에는 순위 계산에 넣지 않는다."""

import argparse
import json
import math
import re
from functools import lru_cache
from pathlib import Path
from statistics import mean
from uuid import UUID

from scripts.korean_meetings import DATA, fingerprint


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]


def validate_sources(n, ids, total):
    if (
        type(n) is not int
        or n < 2
        or n > total
        or not isinstance(ids, list)
        or not all(type(i) is int and 0 < i < n for i in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("invalid or future evidence")


def load_split(split="dev", reviewed=None):
    if split not in {"dev", "test"}:
        raise ValueError("invalid split")
    if split == "test" and not reviewed:
        raise ValueError("held-out split requires human review")
    inputs = read_rows(DATA / f"{split}.inputs.jsonl")
    drafts = read_rows(DATA / f"{split}.drafts.jsonl")
    labels = read_rows(Path(reviewed)) if reviewed else drafts
    for raw, mark, draft in zip(inputs, labels, drafts, strict=True):
        if mark["id"] != raw["id"] or mark["input_sha256"] != fingerprint(raw):
            raise ValueError("mismatched meeting")
        if reviewed and (
            mark["review"] != "approved"
            or not mark.get("reviewer")
            or not mark.get("reviewed_at")
        ):
            raise ValueError("pending review")
        if [q[0] for q in mark["queries"]] != [q[0] for q in draft["queries"]]:
            raise ValueError("missing, added or reordered questions")
        for n, ids in mark["queries"]:
            validate_sources(n, ids, len(raw["turns"]))
    return inputs, labels


def whitespace(text):
    return re.findall("[가-힣0-9a-z]+", text.lower())


def rank(query, prefix, tokenize, bm25, radius=0):
    terms = [tokenize(t["text"]) for t in prefix]
    # 질의 도착 전까지 관측한 발화만 사용한다. 한 윈도우의 대표 ID는 중앙 발화다.
    passages = [
        [term for line in terms[max(0, i - radius) : i + radius + 1] for term in line]
        for i in range(len(terms))
    ]
    scores = bm25(passages, tokenize(query))
    return [
        i + 1
        for i in sorted(range(len(scores)), key=lambda i: (-scores[i], i))
        if scores[i] > 0
    ][:20]


def encode_local(path):
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(str(path), device="cpu", local_files_only=True)
    if model.get_sentence_embedding_dimension() != 768:
        raise ValueError("expected 768-dimensional server embeddings")

    @lru_cache(maxsize=4000)
    def embed(text):
        return model.encode(text, normalize_embeddings=True, show_progress_bar=False)

    return embed


def fuse(query, prefix, kw, vec, rerank=None):
    from app.agent.schema.evidence_schema import Candidate
    from app.service.agent.evidence_ranking_service import EvidenceRankingService

    def rows(ids):
        return [
            Candidate(
                kind="utterance",
                id=UUID(int=i),
                text=prefix[i - 1]["text"],
                topic_id=None,
            )
            for i in ids
        ]

    return [
        item.id.int
        for item in EvidenceRankingService(reranker=rerank).rank(
            query, rows(kw), rows(vec), top_k=5
        )
    ]


def metrics(ids, gold):
    positions = [i for i, uid in enumerate(ids[:5], 1) if uid in gold]
    if not gold:
        return {"has_candidates": bool(ids)}
    return {
        "recall5": len(positions) / len(gold),
        "mrr5": 1 / positions[0] if positions else 0,
        "ndcg5": sum(1 / math.log2(i + 1) for i in positions)
        / sum(1 / math.log2(i + 1) for i in range(1, min(len(gold), 5) + 1)),
    }


def retrieve(turns, n, tokenize, bm25, embed, rerank):
    query = turns[n - 1]["text"]
    prefix = turns[: n - 1]
    kw = rank(query, prefix, tokenize, bm25)
    methods = {
        "whitespace_bm25": rank(query, prefix, whitespace, bm25),
        "kiwi_bm25": kw,
        "kiwi_window1": rank(query, prefix, tokenize, bm25, 1),
        "kiwi_window2": rank(query, prefix, tokenize, bm25, 2),
    }
    if embed:
        vec = sorted(
            range(1, n),
            key=lambda i: -float(embed(query) @ embed(prefix[i - 1]["text"])),
        )[:20]
        methods.update(dense=vec, rrf=fuse(query, prefix, kw, vec))
        if rerank:
            methods["rrf_rerank"] = fuse(query, prefix, kw, vec, rerank)
    return methods


def measure(split="dev", reviewed=None, encoder=None, reranker=None):
    inputs, labels = load_split(split, reviewed)
    if reranker and not encoder:
        raise ValueError("supply an embedding model for hybrid reranking")
    from scripts.meeting_replay.evidence_methods import bm25, local_reranker, tokens

    tokenize = lru_cache(maxsize=4000)(tokens)
    embed = encode_local(encoder) if encoder else None
    rerank = local_reranker(str(reranker)) if reranker else None
    results = {}
    for raw, label in zip(inputs, labels, strict=True):
        for n, ids in label["queries"]:
            methods = retrieve(raw["turns"][:n], n, tokenize, bm25, embed, rerank)
            for name, order in methods.items():
                results.setdefault(name, []).append(
                    {
                        "room": raw["id"],
                        "question": n,
                        "top5": order[:5],
                        **metrics(order, ids),
                    }
                )
    summary = {
        k: {
            m: round(mean(row[m] for row in rows if m in row), 6)
            for m in ("recall5", "mrr5", "ndcg5", "has_candidates")
            if any(m in row for row in rows)
        }
        for k, rows in results.items()
    }
    return {
        "split": split,
        "labels": "reviewed" if reviewed else "draft",
        "input_digest": fingerprint(inputs),
        "label_digest": fingerprint(labels),
        "questions": sum(len(label["queries"]) for label in labels),
        "answerable": sum(bool(ids) for label in labels for _, ids in label["queries"]),
        "encoder": encoder.name if encoder else None,
        "reranker": reranker.name if reranker else None,
        "summary": summary,
        "rows": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--reviewed", type=Path)
    parser.add_argument("--encoder", type=Path)
    parser.add_argument("--reranker", type=Path)
    args = parser.parse_args()
    print(json.dumps(measure(**vars(args)), ensure_ascii=False, indent=2))
