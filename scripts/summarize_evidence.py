"""두 checkout에서 수집한 개발 자료를 방법별로 비교한다."""

import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean, stdev

from scripts.bench_evidence_index import percentile

OUT = Path("artifacts/evidence")
DATA = Path("tests/fixtures/meeting_replay")


def quality(rows, labels):
    metrics = [r["metrics"] for r in rows if r["metrics"]]
    recall, mrr, ndcg = map(mean, zip(*metrics))
    correct = total = answered = exact = tp = predicted = gold = 0
    for row in rows:
        i = row["q"]
        truth = set(labels["citations"][i]) if not row["missing"] else set()
        cited = set(row["cited"])
        correct += len(truth & cited)
        total += len(cited)
        answered += bool(cited)
        exact += bool(cited) and cited == truth
        if not row["missing"]:
            links = {tuple(x) for x in row["links"]}
            required = {tuple(x) for x in labels["relations"][i]}
            tp += len(links & required)
            predicted += len(links)
            gold += len(required)
    return dict(
        recall5=recall,
        mrr=mrr,
        ndcg5=ndcg,
        relation_f1=2 * tp / (predicted + gold),
        citation_precision=correct / total if total else None,
        answered=answered,
        exact_citations=exact,
        irrelevant_citations=total - correct,
        negative_answers=sum(bool(r["cited"]) for r in rows if not r["metrics"]),
        future_hits=sum(12 in r["ids"] or 12 in r["cited"] for r in rows),
        p95_ms=percentile([r["ms"] for r in rows], 0.95),
    )


def compare(path, groups):
    with path.open("w", newline="") as fp:
        writer = csv.writer(fp, lineterminator="\n")
        writer.writerow(
            [
                "group",
                "method",
                "metric",
                "baseline",
                "value",
                "sd",
                "delta",
                "relative_pct",
            ]
        )
        for key, methods in groups.items():
            baseline = next(iter(methods.values()))
            for name, rows in methods.items():
                for stat in rows[0]:
                    vals = [r[stat] for r in rows]
                    ref = [r.get(stat) for r in baseline]
                    value = mean(vals) if None not in vals else None
                    base = mean(ref) if None not in ref else None
                    delta = value - base if None not in (value, base) else None
                    numbers = [
                        base,
                        value,
                        stdev(vals) if value is not None else None,
                        delta,
                        100 * delta / base if base and delta is not None else None,
                    ]
                    writer.writerow(
                        [
                            key,
                            name,
                            stat,
                            *[round(v, 6) if v is not None else "" for v in numbers],
                        ]
                    )


if __name__ == "__main__":
    labels = (DATA / "evidence.labels.json").read_bytes()
    digest = hashlib.sha256((DATA / "evidence.json").read_bytes() + labels).hexdigest()
    grouped = defaultdict(list)
    for name in ("legacy", "candidate"):
        results = json.loads((OUT / f"{name}.json").read_bytes())
        if results["data_sha256"] != digest:
            raise ValueError("fixture mismatch")
        for r in results["rows"]:
            grouped[r["method"], r["run"]].append(r)
    retrieval = defaultdict(list)
    for (method, run), rows in grouped.items():
        retrieval[method].append(quality(rows, json.loads(labels)))
    compare(OUT / "quality.csv", {"dev": retrieval})
    bench = defaultdict(lambda: defaultdict(list))
    for r in json.loads((OUT / "index.json").read_bytes())["rows"]:
        key = f"{r['n']}-{r['selectivity']}%"
        bench[key][r["method"]].append(
            {
                k: r.get(k)
                for k in (
                    "recall",
                    "first_ms",
                    "warm_p50_ms",
                    "warm_p95_ms",
                    "build_s",
                    "disk_mb",
                    "backend_rss_mb",
                    "write_p95_ms",
                )
            }
        )
    compare(OUT / "ann.csv", bench)
