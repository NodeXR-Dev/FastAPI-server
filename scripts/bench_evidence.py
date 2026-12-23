"""격리 PostgreSQL에서 768차원 고정 대역을 사용한다. 정답은 실행 뒤에만 읽는다."""

import hashlib
import json
import math
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter
from uuid import UUID

from app.model import (
    DesignFact,
    DesignFactLink,
    DesignFactUtteranceLink,
    Room,
    RoomMember,
    Topic,
    User,
    Utterance,
)
from app.service.agent.memory_retrieval_service import MemoryRetrievalService
from scripts.meeting_replay.database import isolated_sessions

DATA = Path("tests/fixtures/meeting_replay")
ROOM, USER, TOPIC = (UUID(int=i) for i in (100, 101, 102))
CUTOFF = datetime(2026, 1, 1, tzinfo=timezone.utc)


def vector(axis):
    # 유사한 부품들에 같은 축을 주고 동률을 피한다.
    values = [0.0] * 768
    values[axis] = 1.0
    return values


def seed(sessions, data, missing=False):
    with sessions.begin() as db:
        db.add(Room(room_id=ROOM, topic="잠금장치"))
        db.add(User(user_id=USER, nickname="tester"))
        db.flush()
        db.add(RoomMember(room_id=ROOM, user_id=USER, role="LEADER", state="JOINED"))
        db.add(Topic(room_id=ROOM, topic_id=TOPIC))
        db.flush()
        for i, (kind, status, text, axis) in enumerate(data["documents"], 1):
            if missing and i == 2:
                continue
            at = CUTOFF + timedelta(seconds=i - 11.5)
            embedding = vector(axis)
            embedding[9] = (12 - i) * 0.015
            db.add(
                Utterance(
                    room_id=ROOM,
                    topic_id=TOPIC,
                    user_id=USER,
                    utterance_id=UUID(int=200 + i),
                    original_text=text,
                    normalized_text=text,
                    created_at=at,
                    embedding=embedding,
                )
            )
            if kind:
                db.add(
                    DesignFact(
                        room_id=ROOM,
                        topic_id=TOPIC,
                        design_fact_id=UUID(int=i),
                        fact_type=kind,
                        status=status,
                        content=text,
                        created_at=at,
                        embedding=embedding,
                    )
                )
                db.flush()
                db.add(
                    DesignFactUtteranceLink(
                        design_fact_id=UUID(int=i),
                        utterance_id=UUID(int=200 + i),
                        link_role="SOURCE",
                        created_at=at,
                    )
                )
        for a, b, relation in data["links"]:
            if not missing or a != 2:
                db.add(
                    DesignFactLink(
                        room_id=ROOM,
                        from_fact_id=UUID(int=a),
                        to_fact_id=UUID(int=b),
                        link_type=relation,
                        created_at=CUTOFF - timedelta(milliseconds=1),
                    )
                )


def legacy(service, query):
    _, axis, kind, _ = query
    args = dict(room_id=ROOM, topic_id=TOPIC, embedding=vector(axis))
    if kind == "rationale":
        seeds, _ = service.retrieve_rationale_seeds(**args)
    else:
        seeds = service.retrieve_conflict_seeds(**args)
    _, links, sources = service.retrieve_related_context(
        room_id=ROOM,
        seed_facts=seeds,
        link_types=["RATIONALE_OF", "SUPPORTS"]
        if kind == "rationale"
        else ["SUPPORTS", "OPPOSES", "RESOLVES", "CONFLICTS_WITH"],
    )
    return (
        [f.design_fact_id.int for f in seeds],
        sorted({u.utterance_id.int - 200 for u in sources}),
        [
            [link.from_fact_id.int, link.to_fact_id.int, link.link_type]
            for link in links
        ],
    )


def scores(ids, relevant):
    if not relevant:
        return None
    hits = [int(x in relevant and x not in ids[:i]) for i, x in enumerate(ids)]
    gain = sum(h / math.log2(i + 2) for i, h in enumerate(hits))
    ideal = sum(1 / math.log2(i + 2) for i in range(min(5, len(relevant))))
    return [
        sum(hits) / len(relevant),
        1 / (hits.index(1) + 1) if any(hits) else 0,
        gain / ideal,
    ]


def run(methods, search, output):
    if os.getenv("NODEXR_CI_POSTGRES") != "1":
        raise RuntimeError("isolated PostgreSQL required")
    raw = (DATA / "evidence.json").read_bytes()
    data = json.loads(raw)
    rows = []
    for repeat in range(3):
        for missing in (False, True):
            with isolated_sessions() as sessions:
                seed(sessions, data, missing)
                service = MemoryRetrievalService(session_factory=sessions)
                for method in methods[:: (-1 if repeat == 1 else 1)]:
                    search(service, data["queries"][0], method)
                    for i, q in enumerate(
                        data["queries"][:1] if missing else data["queries"]
                    ):
                        start = perf_counter()
                        ids, cited, links = search(service, q, method)
                        rows.append(
                            dict(
                                run=repeat + 1,
                                method=method,
                                q=i,
                                missing=missing,
                                ids=ids,
                                cited=cited,
                                links=links,
                                ms=round(1000 * (perf_counter() - start), 4),
                            )
                        )
    truth = (DATA / "evidence.labels.json").read_bytes()
    labels = json.loads(truth)
    for row in rows:
        i = row["q"]
        row["metrics"] = (
            None if row["missing"] else scores(row["ids"], labels["relevant"][i])
        )
    Path(output).write_text(
        json.dumps(
            dict(
                sha=subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], text=True
                ).strip(),
                data_sha256=hashlib.sha256(raw + truth).hexdigest(),
                rows=rows,
            ),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\n"
    )


if __name__ == "__main__":
    out = Path("artifacts/evidence")
    out.mkdir(exist_ok=True, parents=True)
    if hasattr(MemoryRetrievalService, "search"):
        from scripts.meeting_replay.evidence_methods import METHODS, evaluate

        def candidate(s, q, method):
            return evaluate(
                s.session_factory, q, method, CUTOFF, ROOM, USER, TOPIC, vector(q[1])
            )

        run(METHODS, candidate, out / "candidate.json")
    else:
        run(["legacy"], lambda s, q, _: legacy(s, q), out / "legacy.json")
