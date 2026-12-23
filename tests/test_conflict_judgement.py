import asyncio
import os
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.agent.schema.conflict_schema import GuardBasis
from app.service.agent.conflict_judgement_service import (
    ConflictJudgementService,
    compare_constraints,
)
from app.service.agent.nli_service import NliService


@pytest.mark.parametrize(
    "a,b,op,expected",
    [
        ("0.5kg", "500g", "이하", False),
        ("0.5kg", "500g", "미만", True),
        ("30cm", "300mm", "이상", False),
        ("30cm", "300mm", "초과", True),
        ("1.2만원", "11,000원", "이하", False),
        ("30cm", "300g", "동일", None),
        ("1kg", "10~20kg", "미만", None),
        ("1kg", "10", "이하", None),
    ],
)
def test_compare(a, b, op, expected):
    assert compare_constraints(a, b, op) is expected


def judge(text, chain=None, **kwargs):
    q = SimpleNamespace(
        room_id=uuid4(),
        cutoff=datetime.now(UTC),
        utterance_id=uuid4(),
        topic_context=(uuid4(),),
        text=text,
    )
    b = GuardBasis(
        room_id=q.room_id,
        topic_id=q.topic_context[0],
        fact_id=uuid4(),
        source_ids=[uuid4()],
        version=3,
        recorded_at=q.cutoff,
        kind="DECISION",
        status="CONFIRMED",
        action="approve",
        target="선반",
        dimension="폭",
        value="30",
        unit="cm",
    ).model_copy(update=kwargs)
    service = ConflictJudgementService(NliService(), chain, 0.2)
    return asyncio.run(service.judge(q, [b]))[0]


@pytest.mark.parametrize(
    "text,outcome",
    [
        ("선반 폭 50cm로 제작하세요", "violation"),
        ("선반 폭 300mm로 제작하세요", "clear"),
        ("선반 폭 50cm로 제작하는 대안도 검토해 볼까요?", "abstain"),
        ("다리 폭 50cm로 제작하세요", "abstain"),
        ("예전 선반 폭 50cm로 제작했어", "abstain"),
        ("선반 높이 50cm로 제작하세요", "abstain"),
        ("선반 폭은 50cm로 제작하지 않습니다", "abstain"),
    ],
)
def test_scope(text, outcome):
    assert judge(text).outcome == outcome


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "ACTIVE"},
        {"room_id": uuid4()},
        {"source_ids": ()},
        {"status": "SUPERSEDED"},
        {"action": "batch"},
        {"topic_id": uuid4()},
    ],
)
def test_no_authority(changes):
    assert judge("선반 폭 50cm로 제작하세요", **changes).outcome == "no_evidence"


def test_unknown_condition_and_invalid_model_id():
    assert judge("선반 폭 50cm로 제작하세요", condition="야외").outcome == "abstain"
    chain = AsyncMock()
    chain.ainvoke.return_value = {
        "violated": True,
        "violation_type": "DECISION",
        "confidence": 1,
        "related_fact_ids": [uuid4()],
    }
    assert (
        judge(
            "선반 재료 금속으로 제작하세요",
            chain,
            dimension="재료",
            value="목재",
            unit="",
        ).outcome
        == "abstain"
    )
    chain.ainvoke.assert_awaited_once()


@pytest.mark.skipif(os.getenv("NODEXR_CI_POSTGRES") != "1", reason="pgvector")
def test_approval_changes_verdict():
    from scripts.bench_guard_replay import measure

    runs = asyncio.run(measure())
    for row in runs["structured"]:
        assert not row["failed_steps"]
        assert row["retrieved"] == [[row["expected_limit"]]] * 2
        assert row["warnings"] == row["expected_warnings"]


def test_other_product_does_not_inherit_the_budget():
    assert (
        judge(
            "책상은 12000원짜리 합판으로 제작하세요",
            dimension="제작 예산",
            kind="CONSTRAINT",
            value="10000",
            unit="원",
        ).outcome
        == "abstain"
    )


@pytest.mark.parametrize(
    "text,expected",
    [
        ("그냥 27000원짜리로 주문하죠.", "violation"),
        ("바로 32,000원짜리로 발주하세요.", "violation"),
        ("우선 2만원짜리로 주문해 주세요.", "clear"),
        ("일단 21,000원짜리로 발주하는 건 어때요?", "abstain"),
        ("그냥 21,000원짜리 책상으로 주문하죠.", "abstain"),
        ("그냥 21,000원짜리로 주문하지 마세요.", "abstain"),
        ("그냥 21,000원짜리로 주문하죠. 배송비 포함이에요.", "abstain"),
        ("그냥 21,000원짜리로 주문하죠라고 했어요.", "abstain"),
    ],
)
def test_implicit_budget_order(text, expected):
    assert (
        judge(
            text, dimension="제작 예산", kind="CONSTRAINT", value="20000", unit="원"
        ).outcome
        == expected
    )
