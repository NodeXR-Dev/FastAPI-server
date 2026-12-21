"""Run a deterministic detector pilot. Labels are shift starts (zero based).

Usage: python -m scripts.bench_topic_tracker
The immediate-switch comparator is a simple rule, not the deployed Agent.
All rows receive the same fixed Primary stream with no embedding model.
"""

import json
from statistics import mean

# Hand-authored online streams. Only the scorer sees the event labels.
STREAMS = [
    ("AAAAABAAAAAAA", []),
    ("AAAAABBBBBBBB", [5]),
    ("AAAAABABABAAAAA", []),
    ("AAAAABBBBBBBAAAAAAA", [5, 12]),
    ("AAAAABBBAAAAABBBBB", [5, 8, 13]),
    ("AAAAABCBCBAAAA", []),
    ("AAAAAAABAAAAAAAAAAAABBBBBCCCCCCC", [20, 25]),
]


def score(detect):
    tp = fp = fn = 0
    delays = []
    for stream, expected in STREAMS:
        predicted = detect(stream)
        # Each boundary can be matched at most once, up to three turns late.
        remaining = set(expected)
        for i in predicted:
            match = next(
                (
                    j
                    for j in sorted(remaining)
                    if 0 <= i - j <= 3 and stream[i] == stream[j]
                ),
                None,
            )
            if match is None:
                fp += 1
            else:
                remaining.remove(match)
                delays.append(i - match)
                tp += 1
        fn += len(remaining)
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "f1": round(2 * tp / (2 * tp + fp + fn), 4),
        "delay_turns": mean(delays) if delays else None,
    }


def immediate(stream):
    return [i for i in range(1, len(stream)) if stream[i] != stream[i - 1]]


def tracked(stream, mode):
    from app.service.utterance.topic_tracker_service import detect_shift

    active = stream[0]
    shifts = []
    for i, label in enumerate(stream[1:], 1):
        values = [int(k == label) for k in stream[max(0, i - 15) : i + 1]]
        if active != label and detect_shift(values, mode):
            shifts.append(i)
            active = label
    return shifts


# Independent development labels. Shift tolerance is [start, start + 3].
CASES = [
    ("AABAAABBBBXAAAA", "AABAAABBBBBAAAA", [6, 11]),
    ("AAABBBABABBBBCCCC", "AAABBBABABBBBCCCC", [3, 13]),
]


def ratio(n, d):
    return round(n / d, 5) if d else None


def clusters(truth, pred):
    from itertools import combinations

    tp = fp = fn = 0
    for i, j in combinations(range(len(truth)), 2):
        same = truth[i] == truth[j]
        match = pred[i] == pred[j]
        tp += same and match
        fp += not same and match
        fn += same and not match
    prec, rec = [], []
    for t, p in zip(truth, pred, strict=True):
        both = sum(a == t and b == p for a, b in zip(truth, pred))
        prec.append(both / pred.count(p))
        rec.append(both / truth.count(t))
    a, b = mean(prec), mean(rec)
    return {
        "pair_f1": ratio(2 * tp, 2 * tp + fp + fn),
        "bcubed_f1": ratio(2 * a * b, a + b),
        "split": ratio(fn, tp + fn),
        "merge": ratio(fp, tp + fp),
    }


def detectors():
    stats = {}
    for method in ("immediate", "rule", "ewma", "adwin", "bocpd"):

        def infer(stream, mode=method):
            return immediate(stream) if mode == "immediate" else tracked(stream, mode)

        runs = [score(infer) for _ in range(3)]
        assert runs[0] == runs[1] == runs[2]
        row = runs[0]
        row["delay_seconds"] = 7 * row["delay_turns"] if row["tp"] else None
        exposure = sum((len(s) - 1) * 7 for s, _ in STREAMS)
        row["false_per_hour"] = ratio(row["fp"] * 3600, exposure)
        pk = wd = n = 0
        row["indices"] = []
        for stream, expected in STREAMS:
            predicted = infer(stream)
            row["indices"].append(predicted)
            # Fixed three-turn segmentation window. Compare segment boundaries.
            for j in range(len(stream) - 3):
                a, b = (
                    sum(j < i <= j + 3 for i in seq) for seq in (expected, predicted)
                )
                pk += bool(a) != bool(b)
                wd += a != b
                n += 1
        row.update(pk=ratio(pk, n), window_diff=ratio(wd, n))
        stats[method] = row
    return stats


def centers():
    """L0. Update with fixed assignments only after each prediction."""
    from time import perf_counter_ns

    from app.service.utterance.topic_tracker_service import blend, centroid_similarity

    results = {}
    for mode in ("mean", "ema", "dual"):
        runs = []
        for _ in range(3):
            histories = {}
            last = None
            truth = []
            pred = []
            returns = []
            spent = 0
            # Two anchors drifting in the same direction, with intervening returns.
            for topic, x, y in CENTER_STREAM:
                vec = [x, y] + [0.0] * 766
                if topic in histories:
                    start = perf_counter_ns()
                    scores = {
                        name: centroid_similarity(vec, c, v[-15:], mode)
                        for name, (c, v) in histories.items()
                    }
                    spent += perf_counter_ns() - start
                    answer = max(scores, key=scores.get)
                    if topic != last:
                        returns.append(answer != topic)
                    truth.append(topic)
                    pred.append(answer)
                    c, v = histories[topic]
                    histories[topic] = (blend(c, vec, 1 / (len(v) + 1)), v + [vec])
                else:
                    histories[topic] = (vec, [vec])
                last = topic
            runs.append(
                dict(
                    **clusters(truth, pred),
                    return_error=ratio(sum(returns), len(returns)),
                    returns=len(returns),
                    n=len(pred),
                    predictions="".join(pred),
                    score_us=round(spent / 1000 / len(pred), 3),
                )
            )
        results[mode] = runs
    return results


CENTER_STREAM = [
    ("A", 1, 0),
    ("B", 0, 1),
    ("A", 1, 0.2),
    ("A", 1, 0.5),
    ("B", -0.2, 1),
    ("A", 1, 0.8),
    ("A", 0.7, 1),
    ("B", -0.5, 1),
    ("A", 0.5, 1),
    ("B", -0.7, 1),
    ("A", 0.3, 1),
    ("A", 0.15, 1),
    ("B", -0.8, 1),
    ("A", 1, 0.2),
]


def routing(rows):
    from math import ceil

    truth = []
    pred = []
    times = []
    created = []
    shifts = []
    related = set()
    for room, (seq, labels, _) in enumerate(CASES):
        seen = set()
        for i, item in enumerate(rows[room]):
            p = item["primary"]
            truth.append((room, labels[i]))
            pred.append((room, p))
            times.append(item["ms"])
            if item.get("transition") == "pending":
                # 임시 UUID의 첫 등장은 지속 주제의 생성이 아니다. 배정은 위에서 그대로 채점한다.
                continue
            if i and p not in seen:
                created.append((room, i, p))
            seen.add(p)
            related.update((room, i, r) for r in item.get("related", []))
            if item.get("transition") == "shift":
                shifts.append((room, i, item["active"]))
    # Both scripts introduce A then B then optionally C. A one-off B at
    # meeting 0, step 2 is a valid utterance label, not a durable new topic.
    expected = [(0, 6, 1), (1, 3, 1), (1, 13, 2)]
    hits = sum(
        any(a == r and c == p and 0 <= b - i <= 3 for a, b, c in created)
        for r, i, p in expected
    )
    expected_related = {(0, 10, 0)}
    delays = []
    remaining = list(shifts)
    for room, (_, labels, boundaries) in enumerate(CASES):
        for i in boundaries:
            match = next(
                (
                    x
                    for x in remaining
                    if x[0] == room
                    and 0 <= x[1] - i <= 3
                    and x[2] == ord(labels[i]) - ord("A")
                ),
                None,
            )
            if match:
                remaining.remove(match)
                delays.append(match[1] - i)
    return dict(
        **clusters(truth, pred),
        related_f1=ratio(2 * len(related & expected_related), len(related) + 1),
        new_precision=ratio(hits, len(created)),
        new_recall=ratio(hits, len(expected)),
        false_new=len(created) - hits,
        shifts=shifts,
        shift_f1=ratio(2 * len(delays), len(shifts) + sum(len(c[2]) for c in CASES))
        if shifts
        else None,
        shift_delay_turns=mean(delays) if delays else None,
        shift_delay_s=7 * mean(delays) if delays else None,
        **{
            f"p{q}_ms": sorted(times)[ceil(q * len(times) / 100) - 1]
            for q in [50, 95, 99]
        },
    )


def summarize(folder):
    import csv
    import hashlib

    data = {
        "experiment": "NX-E02-E03-dev-v2",
        "labels": "synthetic pending review",
        "hash": hashlib.sha256(
            json.dumps([STREAMS, CASES, CENTER_STREAM]).encode()
        ).hexdigest(),
        "detector": detectors(),
        "centroid": centers(),
        "routing": {},
    }
    with (folder / "scores.csv").open("w", newline="") as out:
        writer = None
        for name in ("baseline", "immediate", "cosine", "tracked"):
            rows = json.loads((folder / f"{name}.json").read_bytes())
            runs = [routing(rows[i : i + 2]) for i in range(0, 6, 2)]
            data["routing"][name] = runs
            if writer is None:
                writer = csv.DictWriter(out, fieldnames=["method", "repeat", *runs[0]])
                writer.writeheader()
            for i, r in enumerate(runs, 1):
                writer.writerow(dict(method=name, repeat=i, **r))
    (folder / "scores.json").write_text(json.dumps(data, indent=2) + "\n")
    return data


if __name__ == "__main__":
    print(json.dumps({"detector": detectors(), "centroid": centers()}, indent=2))
