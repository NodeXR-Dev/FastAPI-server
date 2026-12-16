from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.api.utterance import button_utterance_service
from app.model import GraphSnapshot, Node, Utterance
from app.model.enum import NodeType
from app.schema.generation.node_keyword_response import KeywordExtractResult


@pytest.fixture
def services(monkeypatch):
    keywords = Mock(return_value=KeywordExtractResult(nodes=[{"node_text": "seat"}]))
    background = Mock()
    monkeypatch.setattr(button_utterance_service.keyword_service, "keyword_extract", keywords)
    monkeypatch.setattr(
        button_utterance_service, "update_utterance_normalized_and_embedding_background", background
    )
    return keywords, background


def body(ids):
    return {"room_id": str(ids[0]), "user_id": str(ids[2]), "utterance": "좌석을 추가해요"}


def test_button_persists_graph_and_schedules_embedding(client, ids, sessions, services):
    keywords, background = services
    response = client.post("/api/utterances", json=body(ids))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["code"] == "BTUTT200"
    assert data["result"]["room_id"] == str(ids[0])
    keywords.assert_called_once()
    background.assert_called_once()
    with sessions() as db:
        assert db.query(Node).one().node_text == "seat"
        assert db.query(GraphSnapshot).one().version == data["result"]["graph_version"]
        assert db.query(Utterance).one().utterance_id == background.call_args.kwargs["utterance_id"]


@pytest.mark.parametrize("case", ["missing", "other_room", "deleted"])
def test_unavailable_parent_stops_before_extraction(case, client, ids, sessions, services):
    keywords, background = services
    key = uuid4()
    if case != "missing":
        with sessions.begin() as db:
            db.add(
                Node(
                    node_id=key,
                    room_id=ids[1] if case == "other_room" else ids[0],
                    node_type=NodeType.PROPERTY,
                    node_text="parent",
                    deleted_at=datetime.now(UTC) if case == "deleted" else None,
                )
            )
    response = client.post("/api/utterances", json=dict(body(ids), parent_node_id=str(key)))
    keywords.assert_not_called()
    background.assert_not_called()
    assert response.status_code == 404
    with sessions() as db:
        assert db.query(Utterance).count() == db.query(GraphSnapshot).count() == 0
