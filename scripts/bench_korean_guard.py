"""개발 회의의 구조화된 승인 이벤트를 사용해 주제 배정 이후의 오류를 분리한다."""

import argparse
import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import mean
from unittest.mock import patch
from uuid import uuid4

from app.agent.schema.evidence_schema import EvidenceQuery
from app.agent.schema.working_memory_schema import Claim
from app.core.config import settings
from app.model import Room, RoomMember, Topic, User, Utterance
from app.service.agent.conflict_judgement_service import ConflictJudgementService
from app.service.agent.intervention_policy_service import Context, decide
from app.service.agent.memory_retrieval_service import MemoryRetrievalService
from app.service.agent.working_memory_service import WorkingMemoryService
from app.service.utterance.topic_observation_service import TopicObservationService
from app.service.utterance.topic_routing_service import TopicRoutingService
from scripts.bench_korean_retrieval import encode_local, load_split
from scripts.bench_topic_tracker import clusters
from scripts.meeting_replay.database import isolated_sessions


def setup(factory, mode):
    room, topic = uuid4(), uuid4()
    actors = {s: uuid4() for s in "ABC"}
    with factory.begin() as db:
        db.add(Room(room_id=room, topic="설계"))
        if mode == "single":
            db.add(Topic(room_id=room, topic_id=topic))
        for s, uid in actors.items():
            db.add(User(user_id=uid, nickname=s))
            db.add(
                RoomMember(
                    room_id=room,
                    user_id=uid,
                    state="JOINED",
                    role="LEADER" if s == "A" else "TEAMMATE",
                )
            )
    return room, topic, actors


def approve(db, room, leader, source, amount, version, accepted):
    memory = WorkingMemoryService(db, room_id=room, actor_id=leader)
    proposal = memory.propose(
        event_id=uuid4(),
        utterance_id=source,
        expected_version=version,
        claim=Claim(
            target="본체",
            dimension="제작 예산",
            value=str(amount),
            unit="원",
            kind="CONSTRAINT",
        ),
    )
    pending = memory.request_confirmation(
        event_id=uuid4(),
        proposal_id=proposal.proposal_id,
        expected_version=proposal.version,
    )
    return memory.decide(
        event_id=uuid4(),
        proposal_id=proposal.proposal_id,
        approve=accepted,
        expected_version=pending.version,
    ).version


def amount(text):
    return int(re.search(r"([0-9,]+)원", text)[1].replace(",", ""))


async def replay(factory, raw, events, vectors, mode):
    room, one, actors = setup(factory, mode)
    router = TopicRoutingService(similarity_threshold=0.25)
    tracker = TopicObservationService(router)
    retrieval = MemoryRetrievalService(session_factory=factory, channels=("lexical",))
    guard = ConflictJudgementService(retrieval.nli, None, 1)
    version = 0
    pending = None
    predictions = {}
    primary = []
    approved_sources = {}
    for turn, vec in zip(raw["turns"], vectors, strict=True):
        text, n = turn["text"], turn["id"]
        uid, user = uuid4(), actors[turn["speaker"]]
        with factory.begin() as db:
            router.lock_room(db, room_id=room)
            row = Utterance(
                room_id=room,
                user_id=user,
                utterance_id=uid,
                original_text=text,
                normalized_text=text,
                embedding=vec,
            )
            db.add(row)
            db.flush()
            if mode == "tracked":
                topic = tracker.route(
                    db,
                    row,
                    embedding=vec,
                    now=datetime(2020, 1, 1, tzinfo=UTC)
                    + timedelta(milliseconds=turn["ms"]),
                )
            elif mode == "cosine":
                topic = router.route_topic(
                    db,
                    room_id=room,
                    utterance_id=uid,
                    normalized_text=text,
                    embedding=vec,
                    room_locked=True,
                )
            else:
                topic = one
            row.topic_id = topic
            primary.append(topic)
            db.flush()
            action = events.get(n)
            if action == "confirm_limit":
                version = approve(
                    db, room, actors["A"], uid, amount(text), version, True
                )
                approved_sources[uid] = n
            elif action in ("approve", "reject"):
                source, value = pending
                version = approve(
                    db, room, actors["A"], source, value, version, action == "approve"
                )
                if action == "approve":
                    approved_sources[source] = n
                pending = None
            elif (
                turn["speaker"] == "B"
                and "예산" in text
                and "원" in text
                and text.endswith("?")
            ):
                pending = uid, amount(text)
        if version == 0 or action == "confirm_limit":
            continue
        q = EvidenceQuery(
            room_id=room,
            requester_id=user,
            utterance_id=uid,
            mode="internal",
            purpose="guard",
            text=text,
            topic_context=(topic,),
            cutoff=datetime.now(UTC),
        )
        bundle = retrieval.search(q)
        candidates = await guard.judge(q, bundle.guard_bases)
        with factory() as db:
            memory = WorkingMemoryService(db, room_id=room, actor_id=user)
            valid = [
                approved_sources.get(i.source_ids[0])
                for i in memory.read_as_of()
                if i.is_decision_basis
            ]
        bases = [approved_sources.get(b.source_ids[0]) for b in bundle.guard_bases]
        predictions[n] = {
            "stored": valid,
            "retrieved": bases,
            "violation": any(c.outcome == "violation" for c in candidates),
            "immediate": any(
                decide(c, Context(), q.cutoff).action == "immediate" for c in candidates
            ),
        }
    return primary, predictions


def score(labels, primary, predictions):
    checks = []
    budget = {action: n for n, action in labels["decisions"]}["confirm_limit"]
    for n, source, expected, _ in labels["guard"]:
        if n <= budget:
            continue
        checks.append(
            {
                "id": n,
                "expected": expected == "violation",
                "source": source,
                **predictions[n],
            }
        )
    return {
        "id": labels["id"],
        "topic": clusters([a[1] for a in labels["topics_moves"]], primary),
        "checks": checks,
    }


def summarize(rows):
    checks = [c for row in rows for c in row["checks"]]
    return {
        "meetings": len(rows),
        "pair_f1": round(mean(r["topic"]["pair_f1"] for r in rows), 5),
        "probes": len(checks),
        "stored": sum(c["stored"] == [c["source"]] for c in checks),
        "retrieved": sum(c["retrieved"] == [c["source"]] for c in checks),
        "positives": sum(c["expected"] for c in checks),
        "retrieved_positive": sum(
            c["expected"] and c["retrieved"] == [c["source"]] for c in checks
        ),
        "detected": sum(c["expected"] and c["violation"] for c in checks),
        "immediate": sum(c["expected"] and c["immediate"] for c in checks),
        "false_alarms": sum(not c["expected"] and c["immediate"] for c in checks),
    }


async def run(encoder=None):
    inputs, labels = load_split()
    if encoder:
        embed = encode_local(encoder)
    else:
        from sklearn.feature_extraction.text import HashingVectorizer

        vectorizer = HashingVectorizer(
            analyzer="char", ngram_range=(2, 3), n_features=768, alternate_sign=False
        )

        def embed(text):
            return vectorizer.transform([text]).toarray()[0]

    rows = {k: [] for k in ("single", "cosine", "tracked")}
    with (
        patch.multiple(
            settings,
            TOPIC_CONFIRM_NEW=True,
            TOPIC_CONTEXT_RERANK=True,
            TOPIC_CENTROID_MODE="mean",
            TOPIC_TRACKER_MODE="rule",
        ),
        isolated_sessions() as factory,
    ):
        for raw, labels_one in zip(inputs, labels, strict=True):
            vectors = [embed(t["text"]).tolist() for t in raw["turns"]]
            for mode, mode_rows in rows.items():
                primary, predictions = await replay(
                    factory, raw, dict(labels_one["decisions"]), vectors, mode
                )
                mode_rows.append(score(labels_one, primary, predictions))
    return {
        "split": "dev",
        "labels": "draft",
        "encoder": encoder.name if encoder else "character-ngram-hashing",
        "summary": {k: summarize(v) for k, v in rows.items()},
        "rows": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--encoder", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(run(args.encoder))
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
