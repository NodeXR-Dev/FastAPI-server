from collections import Counter
from uuid import UUID, uuid4

import pytest

from app.model import Edge, GraphEvent, GraphSnapshot, Node
from app.service.graph.graph_interaction_service import GraphInteractionService
from app.service.websocket.connection_manager import room_ws_manager


def send(ws, ids, kind, **payload):
    room, _, user = ids
    job = str(uuid4())
    ws.send_json(
        {
            "room_id": str(room),
            "user_id": str(user),
            "job_id": job,
            "event_type": kind,
            "payload": payload,
        }
    )
    return job


def ack(ws, ids, kind, **payload):
    job = send(ws, ids, kind, **payload)
    event = ws.receive_json()
    assert event["event_type"] == kind, event
    assert event["job_id"] == job
    assert event["room_id"] == str(ids[0])
    assert event["user_id"] == str(ids[2])
    if kind == "WS_CONNECT":
        assert event["payload"]["connected"] is True
        return
    result = event["payload"]["result"]
    assert result["job_id"] == job
    return result


def test_lazy_connection_graph_lifecycle(client, ids, sessions):
    with client.websocket_connect("/ws/rooms/event") as ws:
        part = ack(ws, ids, "NODE_CREATE", node_text="seat", node_type="PART", position=[0, 0, 0])
        prop = ack(ws, ids, "NODE_CREATE", node_text="blue", position=[1, 2, 3])
        part_id, prop_id = part["node_id"], prop["node_id"]
        send(ws, ids, "NODE_MOVE", node_id=prop_id, position=[4, 5, 6])
        send(ws, ids, "NODE_TEXT_UPDATE", node_id=prop_id, text="green")
        edge = ack(ws, ids, "EDGE_CREATE", from_node_id=part_id, to_node_id=prop_id, label="color")
        send(ws, ids, "EDGE_DELETE", edge_id=edge["edge_id"])
        send(ws, ids, "NODE_DELETE", node_id=part_id)
        # Ordered barrier for operations that intentionally do not return an ACK.
        ack(ws, ids, "WS_CONNECT")

    assert str(ids[0]) not in room_ws_manager.active_connections
    with sessions() as db:
        node = db.get(Node, UUID(prop_id))
        assert node.node_text == "green" and node.deleted_at is None
        assert (node.position_x, node.position_y, node.position_z) == (4, 5, 6)
        assert db.get(Node, UUID(part_id)).deleted_at is not None
        assert db.get(Edge, UUID(edge["edge_id"])).deleted_at is not None
        events = db.query(GraphEvent).all()
        assert Counter(e.event_type.value for e in events) == {
            "NODE_CREATE": 2,
            "NODE_MOVE": 1,
            "NODE_TEXT_UPDATE": 1,
            "EDGE_CREATE": 1,
            "EDGE_DELETE": 1,
            "NODE_DELETE": 1,
        }
        snapshots = {s.graph_snapshot_id for s in db.query(GraphSnapshot)}
        # NODE_MOVE records positions on the event without a new snapshot.
        assert len(snapshots) == 6
        assert {
            e.graph_snapshot_id for e in events if e.event_type.value != "NODE_MOVE"
        } == snapshots
        assert all(e.graph_snapshot_id is None for e in events if e.event_type.value == "NODE_MOVE")


@pytest.mark.parametrize("field", ["room_id", "user_id"])
def test_connection_identity_cannot_change(client, ids, sessions, field):
    room, other, user = ids
    with client.websocket_connect("/ws/rooms/event") as ws:
        ack(ws, ids, "WS_CONNECT")
        changed = (other, room, user) if field == "room_id" else (room, other, uuid4())
        job = send(ws, changed, "NODE_CREATE", node_text="seat", position=[0, 0, 0])
        error = ws.receive_json()
        assert error["event_type"] == "ERROR" and error["job_id"] == job
        assert error["payload"]["code"] == "WS409"
        ack(ws, ids, "WS_CONNECT")
    with sessions() as db:
        assert db.query(Node).count() == db.query(GraphEvent).count() == 0


def test_bad_position_is_client_error_and_rolls_back(client, ids, sessions):
    with client.websocket_connect("/ws/rooms/event") as ws:
        job = send(ws, ids, "NODE_CREATE", node_text="seat", position=[0, 1])
        error = ws.receive_json()
        assert error["event_type"] == "ERROR" and error["job_id"] == job
        assert error["payload"]["failed_event_type"] == "NODE_CREATE"
        ack(ws, ids, "WS_CONNECT")
    with sessions() as db:
        assert db.query(Node).count() == db.query(GraphSnapshot).count() == 0
    assert error["payload"]["code"] == "WS400"


@pytest.mark.parametrize(
    ("kind", "payload", "code"),
    [
        ("NODE_DELETE", {}, "WS400"),
        ("NODE_DELETE", {"node_id": "invalid"}, "WS400"),
        ("NODE_DELETE", {"node_id": str(uuid4())}, "WS404"),
        ("EDGE_DELETE", {"edge_id": str(uuid4())}, "WS404"),
    ],
)
def test_graph_error_preserves_job_and_connection(client, ids, kind, payload, code):
    with client.websocket_connect("/ws/rooms/event") as ws:
        job = send(ws, ids, kind, **payload)
        event = ws.receive_json()
        assert event["event_type"] == "ERROR"
        assert event["job_id"] == job
        assert event["payload"]["failed_event_type"] == kind
        assert event["payload"]["code"] == code
        ack(ws, ids, "WS_CONNECT")


def test_duplicate_edge_is_conflict_without_extra_event(client, ids, sessions):
    with client.websocket_connect("/ws/rooms/event") as ws:
        part = ack(ws, ids, "NODE_CREATE", node_text="seat", node_type="PART", position=[0, 0, 0])
        prop = ack(ws, ids, "NODE_CREATE", node_text="blue", position=[1, 2, 3])
        edge = {"from_node_id": part["node_id"], "to_node_id": prop["node_id"]}
        ack(ws, ids, "EDGE_CREATE", **edge)
        job = send(ws, ids, "EDGE_CREATE", **edge)
        error = ws.receive_json()
        assert error["job_id"] == job
        assert error["payload"]["code"] == "WS409"
    with sessions() as db:
        assert db.query(Edge).count() == 1
        assert db.query(GraphEvent).count() == db.query(GraphSnapshot).count() == 3


def test_internal_value_error_still_returns_ws500(client, ids, monkeypatch):
    async def fail(self, **kwargs):
        raise ValueError("internal failure")

    monkeypatch.setattr(GraphInteractionService, "_handle_node_move", fail)
    with client.websocket_connect("/ws/rooms/event") as ws:
        job = send(ws, ids, "NODE_MOVE", node_id=str(uuid4()), position=[1, 2, 3])
        error = ws.receive_json()
        assert error["job_id"] == job
        assert error["payload"]["code"] == "WS500"
