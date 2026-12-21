"""NX-E08. 승인 입력은 동일하게 저장하고 읽기 경로와 배치 시점만 바꾼다."""

import asyncio
import csv
import hashlib
import json
import math
import os
import re
from collections import Counter
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import patch
from uuid import uuid4

from langsmith import tracing_context
from sqlalchemy import select

from app.agent.schema.working_memory_schema import Claim
from app.core.config import settings
from app.model import DesignFact, DesignFactUtteranceLink, SemanticMemory, Utterance
from app.repository.reflection_batch_repository import ReflectionBatchRepository
from app.service.agent.working_memory_service import WorkingMemoryService
from scripts.meeting_replay.approval import decision_pair
from scripts.meeting_replay.budget import ROOM, USERS, BudgetMeeting, PausedBatch
from scripts.meeting_replay.database import FIXED_SETTINGS, isolated_sessions
from scripts.meeting_replay.runner import Event, replay
from scripts.meeting_replay.suite import DATA

METHODS = ["A", "B", "C", "D-raw", "D", "E"]


def events_for(name):
    return [Event(**e) for e in json.loads((DATA / f"{name}.json").read_bytes())]


def timeline(name, method):
    events = events_for(name)
    if name == "budget":
        # #78의 지연 저장 경합은 decision_pair에서 별도로 검사한다.
        events = [e for e in events if not e.kind.startswith("batch_")]
        events += [
            Event(299000, "approval", "leader", "10000"),
            Event(301500, "approval", "leader", "12000"),
            Event(315000, "end"),
        ]
    interval = 60000 if method == "B" else 300000
    if method != "C":
        events += [Event(ms, "periodic") for ms in range(interval, events[-1].at_ms, interval)]
    return sorted(events, key=lambda e: e.at_ms)


class CountedBatch(PausedBatch):
    def __init__(self):
        super().__init__()
        self.resume.set()
        self.calls = Counter()
        self.reason = "periodic"

    async def analyze(self, context):
        if context.utterances:
            self.calls[self.reason] += 1
        return await super().analyze(context)

    async def generate_memories(self, prepared, context):
        if prepared.changed_topic_ids:
            self.calls[self.reason] += 1
        return await super().generate_memories(prepared, context)

    async def summarize_topics(self, topic_context_json):
        self.calls[self.reason] += 1
        return await super().summarize_topics(topic_context_json)


def first_amount(text):
    match = re.search(r"(\d+)(만?)원", text)
    return int(match[1]) * (10000 if match[2] else 1) if match else None


class Observer:
    def __init__(self, sessions, method):
        self.method = method
        self.sessions = sessions
        self.meeting = BudgetMeeting(sessions)
        self.scheduler = self.meeting.scheduler
        self.batch = self.scheduler.graph.node = CountedBatch()
        self.source_times = {}
        self.version = 0
        self.last_source = None
        self.last_topic = None
        self.queue = {}

    def approve(self, event):
        with self.sessions.begin() as db:
            service = WorkingMemoryService(db, room_id=ROOM, actor_id=USERS[event.actor])
            p = service.propose(
                event_id=uuid4(),
                expected_version=self.version,
                utterance_id=self.last_source,
                claim=Claim(
                    target="선반",
                    dimension="총예산",
                    value=event.text,
                    unit="원",
                    kind="CONSTRAINT",
                ),
            )
            pending = service.request_confirmation(
                event_id=uuid4(), proposal_id=p.proposal_id, expected_version=p.version
            )
            self.version = service.decide(
                event_id=uuid4(),
                proposal_id=p.proposal_id,
                expected_version=pending.version,
                approve=True,
            ).version

    def observe(self):
        with self.sessions() as db:
            # 장기 경로는 연결된 확정 Fact와 현재 유효한 SemanticMemory가 모두 있어야 한다.
            long_term = db.execute(
                select(SemanticMemory.content, DesignFactUtteranceLink.utterance_id)
                .join(
                    DesignFact, DesignFact.semantic_memory_id == SemanticMemory.semantic_memory_id
                )
                .join(
                    DesignFactUtteranceLink,
                    DesignFactUtteranceLink.design_fact_id == DesignFact.design_fact_id,
                )
                .where(
                    DesignFact.room_id == ROOM,
                    SemanticMemory.room_id == ROOM,
                    DesignFact.status == "CONFIRMED",
                    SemanticMemory.status == "ACTIVE",
                    DesignFactUtteranceLink.link_role == "SOURCE",
                )
            ).all()
            durable = [(first_amount(text), self.source_times[uid]) for text, uid in long_term]
            current = durable
            if self.method in ("D", "D-raw", "E"):
                current = []
                for item in WorkingMemoryService(
                    db, room_id=ROOM, actor_id=USERS["engineer"]
                ).read_as_of():
                    if item.is_decision_basis:
                        uid = item.source_ids[0]
                        amount = (
                            first_amount(db.get(Utterance, uid).original_text)
                            if self.method == "D-raw"
                            else int(item.claim["value"])
                        )
                        current.append((amount, self.source_times[uid]))
            pending = set(
                db.scalars(
                    select(Utterance.utterance_id).where(
                        Utterance.room_id == ROOM, Utterance.state == "NOREFLECT"
                    )
                )
            )
            return current, durable, pending

    async def dispatch(self, event):
        kind, ms = event.kind, event.at_ms
        if kind == "utterance":
            await self.meeting.dispatch(event)
            self.last_source = self.meeting.agent.last["utterance_id"]
            self.last_topic = self.meeting.agent.last["topic_id"]
            self.source_times[self.last_source] = ms
            self.queue[self.last_source] = ms
        elif kind == "part":
            await self.meeting.dispatch(event)
        elif kind == "approval":
            self.approve(event)
        elif kind in ("summary_requested", "unresolved_shift") and self.method == "E":
            with self.sessions.begin() as db:
                ReflectionBatchRepository.enqueue(
                    db, room_id=ROOM, topic_id=self.last_topic, request_id=uuid4(), reason=kind
                )
        age = ms - min(self.queue.values(), default=ms)
        if kind == "end":
            self.batch.reason = "meeting_end"
            key = self.scheduler.enqueue_meeting_end(ROOM)
            await self.scheduler.run_room_until_drained(
                ROOM, end_request=key, retry_delay_seconds=0
            )
        elif kind == "periodic" or (kind == "utterance" and self.method == "C"):
            self.batch.reason = "periodic" if kind == "periodic" else "per_utterance"
            await self.scheduler.run_once()
        elif self.method == "E" and kind in ("approval", "summary_requested", "unresolved_shift"):
            self.batch.reason = "decision_changed" if kind == "approval" else kind
            await self.scheduler.run_requested()
        if self.scheduler._failure_counts:
            raise RuntimeError("batch failure")
        start = perf_counter_ns()
        current, durable, pending = self.observe()
        read_ms = (perf_counter_ns() - start) / 1e6
        self.queue = {uid: self.source_times[uid] for uid in pending}
        # 고정 지출 규칙의 입력은 관측된 금액뿐이다. 실제 Guard 모델과 구별한다.
        cost = first_amount(event.text)
        alert = bool(
            cost
            and current
            and ("주문" in event.text or "짜리" in event.text)
            and cost > current[0][0]
        )
        return {
            "current": current,
            "durable": durable,
            "pending": len(pending),
            "alert": alert,
            "oldest_s": age / 1000,
            "read_ms": round(read_ms, 4),
            "calls": dict(self.batch.calls),
        }


def percentile(values, p):
    return sorted(values)[math.ceil(len(values) * p) - 1] if values else None


def score(rows, labels):
    decisions = labels["decisions"]
    valid = [r for r in rows if not r["error"]]
    metrics = {
        "errors": len(rows) - len(valid),
        "checks": 0,
        "hits": 0,
        "sources": 0,
        "source_checks": 0,
        "duplicates": 0,
        "overwrites": 0,
        "misses": 0,
        "violations": len(labels["violations"]),
        "false_alerts": 0,
        "tentative": len(labels["tentative"]),
        "safe_errors": 0,
        "read_p95_ms": percentile([r["observed"]["read_ms"] for r in valid], 0.95),
        "oldest_s": max((r["observed"]["oldest_s"] for r in valid), default=None),
    }
    recorded = {"current": {}, "durable": {}}
    for row in rows:
        ms, obs = row["at_ms"], row["observed"]
        if row["kind"] == "utterance":
            if ms in labels["violations"] and not obs.get("alert"):
                metrics["misses"] += 1
            if ms in labels["tentative"] and obs.get("alert"):
                metrics["false_alerts"] += 1
            if ms in labels["safe"] and obs.get("alert"):
                metrics["safe_errors"] += 1
        # 동시에 발생한 발화는 승인 이벤트보다 먼저 처리된다.
        effective = [
            d for d in decisions if d[0] < ms or (d[0] == ms and row["kind"] == "approval")
        ]
        if not effective:
            continue
        at, amount, source = effective[-1]
        for path, seen in recorded.items():
            values = obs.get(path, [])
            if len(values) > 1:
                metrics["duplicates"] += 1
            if len(values) == 1 and tuple(values[0]) == (amount, source):
                seen.setdefault(at, (ms - at) / 1000)
            elif at in seen and values:
                metrics["overwrites"] += 1
        if row["kind"] in ("approval", "utterance", "end"):
            metrics["checks"] += 1
            values = obs.get("current", [])
            if len(values) == 1:
                metrics["source_checks"] += 1
                metrics["sources"] += int(values[0][1] == source)
                metrics["hits"] += int(tuple(values[0]) == (amount, source))
    for path, seen in recorded.items():
        metrics[path + "_delays_s"] = list(seen.values())
        metrics[path + "_unseen"] = len(decisions) - len(seen)
    return metrics


async def main():
    if os.getenv("NODEXR_CI_POSTGRES") != "1":
        raise SystemExit("requires isolated PostgreSQL on loopback")
    output = Path("artifacts/meeting-replay/memory")
    output.mkdir(parents=True, exist_ok=True)
    labels = json.loads((DATA / "memory.labels.json").read_bytes())
    runs, races = [], []
    with patch.multiple(settings, **FIXED_SETTINGS), tracing_context(enabled=False):
        for run in range(1, 4):
            races.append(await decision_pair(isolated_sessions, events_for("budget")))
            for method in METHODS if run % 2 else reversed(METHODS):
                for name in labels:
                    with isolated_sessions() as sessions:
                        observer = Observer(sessions, method)
                        events = timeline(name, method)
                        try:
                            trace = await replay(events, observer.dispatch)
                        finally:
                            await observer.meeting.close()
                    runs.append(
                        {
                            "run": run,
                            "method": method,
                            "scenario": name,
                            "calls": dict(observer.batch.calls),
                            "realtime_calls": observer.meeting.chat.calls,
                            "metrics": score(trace, labels[name]),
                            "trace": trace,
                        }
                    )
                    print(run, method, name, runs[-1]["metrics"]["errors"], flush=True)
    hashes = {
        name: hashlib.sha256((DATA / name).read_bytes()).hexdigest()
        for name in ("budget.json", "memory.json", "memory.labels.json")
    }
    (output / "raw.json").write_text(
        json.dumps({"dataset": hashes, "races": races, "runs": runs}, separators=(",", ":")) + "\n"
    )
    summary = []
    for method in METHODS:
        group = [r for r in runs if r["method"] == method]

        def total(key, group=group):
            return sum(r["metrics"][key] for r in group)

        def rate(x, y):
            return round(total(x) * 100 / total(y), 3) if total(y) else None

        counts = sum((Counter(r["calls"]) for r in group), Counter())
        row = {
            "method": method,
            "recall_pct": rate("hits", "checks"),
            "hits": total("hits"),
            "checks": total("checks"),
            "source_pct": rate("sources", "source_checks"),
            "source_checks": total("source_checks"),
            "miss_pct": rate("misses", "violations"),
            "tentative_fp_pct": rate("false_alerts", "tentative"),
            "safe_errors": total("safe_errors"),
            "batch_calls_per_meeting": round(sum(counts.values()) / len(group), 3),
            "total_calls_per_meeting": round(
                (sum(counts.values()) + sum(r["realtime_calls"] for r in group)) / len(group), 3
            ),
            "oldest_s": max(r["metrics"]["oldest_s"] for r in group),
            "read_p95_ms": percentile(
                [t["observed"]["read_ms"] for r in group for t in r["trace"] if not t["error"]],
                0.95,
            ),
            "utterance_p95_ms": percentile(
                [t["elapsed_ms"] for r in group for t in r["trace"] if t["kind"] == "utterance"],
                0.95,
            ),
            "errors": total("errors"),
            "duplicates": total("duplicates"),
            "overwrites": total("overwrites"),
        }
        for path in ("current", "durable"):
            delays = [v for r in group for v in r["metrics"][path + "_delays_s"]]
            row[path + "_p50_s"] = percentile(delays, 0.5)
            row[path + "_p95_s"] = percentile(delays, 0.95)
            row[path + "_unseen"] = total(path + "_unseen")
        for reason in (
            "periodic",
            "per_utterance",
            "decision_changed",
            "unresolved_shift",
            "summary_requested",
            "meeting_end",
        ):
            row[reason] = counts[reason]
        summary.append(row)
    with (output / "metrics.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=summary[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(summary)


if __name__ == "__main__":
    asyncio.run(main())
