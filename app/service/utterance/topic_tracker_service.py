"""Online focus tracking. Inputs are the bounded prefix available at this turn."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite, log, sqrt
from statistics import fmean
from uuid import UUID


def cosine(left, right) -> float:
    if len(left) != len(right) or not len(left):
        raise ValueError("incompatible embedding dimensions")
    a = sum(float(x) ** 2 for x in left)
    b = sum(float(y) ** 2 for y in right)
    if not isfinite(a * b) or not a or not b:
        raise ValueError("embedding must have a finite positive norm")
    return sum(float(x) * float(y) for x, y in zip(left, right)) / sqrt(a * b)


def blend(previous, current, weight: float) -> list[float]:
    return [
        (1 - weight) * float(x) + weight * float(y)
        for x, y in zip(previous, current, strict=True)
    ]


def recent_center(vectors):
    center = vectors[0]
    for vector in vectors[1:]:
        center = blend(center, vector, 0.4)
    return center


def centroid_similarity(embedding, centroid, recent, mode: str) -> float:
    """Dual keeps an independent short-term view without overwriting batch centroids."""
    if mode not in {"mean", "ema", "dual"}:
        raise ValueError("unknown topic centroid mode")
    long_term = cosine(embedding, centroid)
    if not recent or mode == "mean":
        return long_term
    short_term = cosine(embedding, recent_center(recent))
    return short_term if mode == "ema" else (long_term + short_term) / 2


def _adwin_change(values: list[int], delta: float = 0.1) -> bool:
    # Bounded ADWIN-style one-sided cut test for a Bernoulli series.
    # Scan all cuts in our short window instead of compressing them into buckets.
    for split in range(2, len(values) - 1):
        before, after = values[:split], values[split:]
        width = 1 / len(before) + 1 / len(after)
        if fmean(after) - fmean(before) > sqrt(0.5 * width * log(4 / delta)):
            return True
    return False


def _bocpd_change(values: list[int], hazard: float = 0.1) -> bool:
    # Constant-hazard BOCPD with Beta(1,1) / Bernoulli predictive probabilities.
    # A run length counts samples in the current segment, including the last one.
    posterior = [1.0]
    for i, value in enumerate(values):
        prior_reset = hazard * 0.5
        masses = [0.0, prior_reset]
        successes = 0
        for length, mass in enumerate(posterior):
            if length:
                successes += values[i - length]
            p = (successes + 1) / (length + 2)
            growth = mass * (p if value else 1 - p) * (1 - hazard)
            if length:
                masses.append(growth)
            else:
                masses[1] += growth
        total = sum(masses)
        posterior = [mass / total for mass in masses]
    return len(values) >= 5 and sum(posterior[1:4]) > 0.5


def detect_shift(values: list[int], mode: str) -> bool:
    """Confirm persistence only after consecutive evidence for the same topic."""
    if mode not in {"rule", "ewma", "adwin", "bocpd"}:
        raise ValueError("unknown topic tracker mode")
    if values[-2:] != [1, 1]:
        return False
    if mode == "rule":
        return True
    if mode == "ewma":
        signal, high = 0.0, False
        for value in values:
            signal = 0.4 * value + 0.6 * signal
            if signal >= 0.75:
                high = True
            elif signal < 0.35:
                high = False
        return high
    # A long, uninterrupted run after restart has no pre-change sample.
    if values[-6:] == [1] * 6:
        return True
    return _adwin_change(values) if mode == "adwin" else _bocpd_change(values)


@dataclass(frozen=True)
class Turn:
    utterance_id: UUID
    primary_id: UUID
    active_id: UUID
    transition: str
    observed_at: datetime
    embedding: list[float]
    similarity: float


class TopicTrackerService:
    window_size = 16
    max_gap = timedelta(seconds=120)

    def __init__(self, mode: str = "rule"):
        self.mode = mode

    def window(self, turns: list[Turn], now: datetime) -> list[Turn]:
        return [
            turn
            for turn in turns[-(self.window_size - 1) :]
            if now - self.max_gap <= turn.observed_at <= now
        ]

    def advance(
        self,
        turns: list[Turn],
        *,
        primary_id: UUID,
        previous_id: UUID | None,
        related_ids: list[UUID],
        candidate_utterance_ids: list[UUID],
        pending: bool,
        similarity: float,
    ) -> dict:
        active = previous_id or primary_id
        candidate = None
        transition = "stable"
        labels = [t.primary_id for t in turns if t.transition != "pending"]
        if pending:
            transition = "pending"
        elif primary_id != active:
            # A provisional turn interrupts persistence, even though its primary is temporary.
            current = [
                int(t.transition != "pending" and t.primary_id == primary_id)
                for t in turns
            ] + [1]
            # A cohesive second utterance can promote a provisional new topic.
            if candidate_utterance_ids:
                current[-2] = 1
            if detect_shift(current, self.mode):
                transition, active = "shift", primary_id
            else:
                candidate = primary_id
                transition = "parallel" if sum(current[-5:]) > 1 else "drift"
        elif turns and turns[-1].transition in {"drift", "parallel", "pending"}:
            transition = "return"
        secondary = Counter(label for label in labels + [primary_id] if label != active)
        return {
            "primary_id": primary_id,
            "active_id": active,
            "previous_id": previous_id,
            "related_ids": related_ids,
            "secondary_ids": [k for k, _ in secondary.most_common(3)],
            "candidate_id": candidate,
            "candidate_utterance_ids": candidate_utterance_ids,
            "transition": transition,
            "similarity": similarity,
            "focus_ratio": ([*labels, primary_id].count(active) / (len(labels) + 1)),
            "similarity_delta": similarity - turns[-1].similarity if turns else 0.0,
        }
