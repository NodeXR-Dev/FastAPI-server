from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.service.utterance.topic_tracker_service import (
    TopicTrackerService,
    Turn,
    centroid_similarity,
    cosine,
    detect_shift,
)
from scripts.bench_topic_tracker import clusters, detectors, score


@pytest.mark.parametrize("mode", ["rule", "ewma", "adwin", "bocpd"])
def test_no_singleton_and_sustained_shift(mode):
    assert not detect_shift([0] * 6 + [1], mode)
    assert detect_shift([0] * 6 + [1] * 6, mode)


def test_limits_and_recovery():
    now = datetime.now(UTC)
    topic = uuid4()

    def turn(seconds):
        return Turn(
            uuid4(),
            topic,
            topic,
            "stable",
            now - timedelta(seconds=seconds),
            [1.0, 0.0],
            1.0,
        )

    service = TopicTrackerService()
    assert len(service.window([turn(i) for i in range(30)], now)) == 15
    assert [
        x.observed_at for x in service.window([turn(121), turn(120), turn(-1)], now)
    ] == [now - timedelta(seconds=120)]


@pytest.mark.parametrize("invalid", [[0.0, 0.0], [1.0], [float("nan"), 1.0]])
def test_invalid_vector(invalid):
    with pytest.raises(ValueError):
        cosine([1.0, 0.0], invalid)


def test_centroids():
    values = [
        centroid_similarity([0.0, 1.0], [1.0, 0.0], [[0.0, 1.0]], mode)
        for mode in ("mean", "ema", "dual")
    ]
    assert values == [0.0, 1.0, 0.5]


def test_evaluator_one_to_one():
    assert score(lambda stream: [5, 5])["fp"] >= 7
    assert detectors()["rule"]["tp"] == 8
    assert clusters("AABB", "XXYY")["bcubed_f1"] == 1
    assert clusters("AABB", "XXXX")["pair_f1"] == 0.5
