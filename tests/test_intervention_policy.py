from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.service.agent.intervention_policy_service import Context, decide


@pytest.mark.parametrize(
    "severity,context,expected",
    [
        ("high", Context(recent=True, off_topic=True), "immediate"),
        ("normal", Context(recent=True), "suppress"),
        ("normal", Context(pending=True), "bundle"),
        ("normal", Context(busy=True), "defer"),
        ("high", Context(resolved=True), "suppress"),
        ("normal", Context(off_topic=True), "defer"),
        ("normal", Context(), "immediate"),
    ],
)
def test_policy(severity, context, expected):
    candidate = SimpleNamespace(
        outcome="violation", basis=True, confidence=0.9, severity=severity
    )
    now = datetime.now(UTC)
    result = decide(candidate, context, now)
    assert result.action == expected and now <= result.due <= result.deadline
