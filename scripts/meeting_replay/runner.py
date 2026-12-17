"""Open-loop replay. Only the evaluator sees labels, after the adapter has returned."""

import asyncio
import csv
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from time import perf_counter_ns


@dataclass(frozen=True)
class Event:
    at_ms: int
    kind: str
    actor: str = ""
    text: str = ""

    def __post_init__(self):
        if type(self.at_ms) is not int or self.at_ms < 0 or not self.kind:
            raise ValueError("invalid event time or kind")


async def replay(
    events: Sequence[Event],
    dispatch: Callable[[Event], Awaitable[dict]],
    *,
    timeout_s: float = 10,
) -> list[dict]:
    if not events or any(a.at_ms > b.at_ms for a, b in pairwise(events)):
        raise ValueError("expected a nonempty chronological timeline")

    rows = []
    for event in events:
        start = perf_counter_ns()
        try:
            async with asyncio.timeout(timeout_s):
                observed = await dispatch(event)
            error = None
        except Exception as exc:  # noqa: BLE001 - record all adapter failures for scoring
            # Keep failed steps in the denominator. Exception text may contain SQL or speech.
            error = type(exc).__name__
            observed = {}
        rows.append(
            {
                "at_ms": event.at_ms,
                "kind": event.kind,
                "elapsed_ms": round((perf_counter_ns() - start) / 1e6, 4),
                "error": error,
                "observed": observed,
            }
        )
    return rows


def first_failure(rows: list[dict], labels: list[dict]) -> str | None:
    if not labels or any("at_ms" not in label or len(label) < 2 for label in labels):
        raise ValueError("every step needs a timestamp and an independent check")
    for index, label in enumerate(labels):
        if index >= len(rows) or rows[index]["at_ms"] != label["at_ms"]:
            return f"{index}.timeline"
        row = rows[index]
        if row["error"]:
            return f"{index}.error"
        observed = row["observed"]
        for field, expected in label.items():
            if field == "at_ms":
                continue
            if field not in observed or observed[field] != expected:
                return f"{index}.{field}"
    return None if len(rows) == len(labels) else f"{len(labels)}.timeline"


def write_results(directory: Path, result: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "trace.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    with (directory / "cases.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream, lineterminator="\n", fieldnames=["injected", "baseline", "candidate"]
        )
        writer.writeheader()
        writer.writerows(result["cases"])
