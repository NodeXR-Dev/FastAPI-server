"""승인 여부만 다른 두 재생에서 검색과 판정 오류를 구분한다."""

import asyncio
import json
from unittest.mock import patch

from langsmith import tracing_context

from app.core.config import settings
from scripts.meeting_replay.approval import decision_pair
from scripts.meeting_replay.database import FIXED_SETTINGS, isolated_sessions
from scripts.meeting_replay.runner import Event
from scripts.meeting_replay.suite import DATA


async def measure():
    events = [Event(**e) for e in json.loads((DATA / "budget.json").read_text())]
    results = {}
    for structured in (False, True):
        with (
            patch.multiple(
                settings, **FIXED_SETTINGS, AGENT_STRUCTURED_GUARD=structured
            ),
            tracing_context(enabled=False),
        ):
            results["structured" if structured else "fixed"] = await decision_pair(
                isolated_sessions, events
            )
    return results


if __name__ == "__main__":
    print(json.dumps(asyncio.run(measure()), ensure_ascii=False, indent=2))
