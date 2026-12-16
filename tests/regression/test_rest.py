from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from app.model import Asset, Feature, GraphSnapshot, Room
from app.model.enum import AssetType


def success(response, code):
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["isSuccess"] is True
    assert data["code"] == code
    return data["result"]


def create_room(client, password=""):
    body = {"nickname": "host", "room_topic": "chair", "password": password}
    return success(client.post("/api/rooms/generate", json=body), "ROOM200")["room_id"]


def test_room_membership_and_reentry(client, sessions):
    room = create_room(client)
    guest = {"room_id": room, "nickname": "guest"}
    first = success(client.post("/api/rooms/enter", json=guest), "ROOM203")
    rooms = success(client.get("/api/rooms/list"), "ROOM201")["rooms"]
    assert [r["room_id"] for r in rooms] == [room]
    assert {u["nickname"] for u in rooms[0]["users"]} == {"host", "guest"}
    assert client.patch("/api/rooms/exit", json=guest).json()["result"] == first
    info = success(client.get(f"/api/rooms/{room}/info"), "ROOM202")
    assert [(u["nickname"], u["leader"]) for u in info["users"]] == [("host", True)]
    with sessions() as db:
        assert db.get(Room, UUID(room)).is_active
    assert success(client.post("/api/rooms/enter", json=guest), "ROOM204") == first


def test_last_exit_deactivates_room(client, sessions):
    room = create_room(client)
    response = client.patch("/api/rooms/exit", json={"room_id": room, "nickname": "host"})
    with sessions() as db:
        assert not db.get(Room, UUID(room)).is_active
    success(response, "ROOM205")


def test_private_room_rejects_wrong_password_without_join(client):
    room = create_room(client, "test-password")
    body = {"room_id": room, "nickname": "guest", "password": "wrong"}
    denied = client.post("/api/rooms/enter", json=body)
    assert denied.status_code == 401
    assert denied.json()["code"] == "ROOM401"
    body["password"] = "test-password"
    success(client.post("/api/rooms/enter", json=body), "ROOM203")


@pytest.mark.parametrize(
    "path,body",
    [
        ("rooms/generate", {"nickname": "  ", "room_topic": "chair"}),
        ("utterances", {"room_id": str(uuid4()), "user_id": str(uuid4()), "utterance": " "}),
        (
            "features/generate",
            {
                "room_id": str(uuid4()),
                "user_id": str(uuid4()),
                "job_id": str(uuid4()),
                "feature_text": "!!!",
            },
        ),
    ],
)
def test_invalid_text_returns_json_error(client, path, body):
    response = client.post(f"/api/{path}", json=body)
    assert response.status_code == 422
    assert response.json()["code"] == "COMMON422"
    assert response.json()["isSuccess"] is False
    error = response.json()["result"][0]
    assert error["loc"][0] == "body"
    assert error["type"] and error["msg"]
    assert "ctx" not in error and "input" not in error


def test_features_are_room_scoped_and_delete_is_persistent(client, sessions, ids):
    room, other, _ = ids
    key = uuid4()
    with sessions.begin() as db:
        db.add(Feature(feature_id=key, room_id=room, feature_text="fold"))
    body = {"room_id": str(other), "feature_id": str(key)}
    assert success(client.get(f"/api/features/{other}"), "FEATURE203")["features"] == []
    assert (
        client.patch("/api/features/modify", json=dict(body, feature_text="X")).status_code == 404
    )
    assert client.request("DELETE", "/api/features/delete", json=body).status_code == 404
    body["room_id"] = str(room)
    assert (
        client.get(f"/api/features/{room}").json()["result"]["features"][0]["feature_text"]
        == "fold"
    )
    updated = client.patch("/api/features/modify", json=dict(body, feature_text=" tilt "))
    assert success(updated, "FEATURE201")["feature_text"] == "tilt"
    assert (
        client.get(f"/api/features/{room}").json()["result"]["features"][0]["feature_text"]
        == "tilt"
    )
    success(client.request("DELETE", "/api/features/delete", json=body), "FEATURE202")
    assert success(client.get(f"/api/features/{room}"), "FEATURE203")["features"] == []
    assert client.request("DELETE", "/api/features/delete", json=body).status_code == 404


def test_history_includes_eventless_snapshots_in_time_order(client, sessions, ids):
    room, other, _ = ids
    now = datetime.now(UTC)
    with sessions.begin() as db:
        for i, (owner, version, data) in enumerate(
            [
                (room, 8, '{"_generation_context":{},"room_id":"private"}'),
                (other, 9, "{}"),
                (room, 10, "broken"),
                (room, None, "{}"),
            ]
        ):
            db.add(
                GraphSnapshot(
                    room_id=owner,
                    version=version,
                    snapshot_data=data,
                    created_at=now + timedelta(seconds=i),
                )
            )
    result = success(client.get(f"/api/history/{room}"), "HISTORY200")
    assert result["room_id"] == str(room)
    assert result["history"] == [
        {"graph_version": n, "core_2d_image": None, "sub_graphs": []} for n in (8, 2)
    ]


@pytest.mark.parametrize(
    ("data", "version", "expected"),
    [
        ('{"graph_version":null}', 7, 7),
        ('{"graph_version":null}', None, 1),
        ('{"graph_version":0}', 7, 0),
    ],
)
def test_history_version_priority(client, sessions, ids, data, version, expected):
    room, _, _ = ids
    with sessions.begin() as db:
        db.add(GraphSnapshot(room_id=room, version=version, snapshot_data=data))
    result = success(client.get(f"/api/history/{room}"), "HISTORY200")
    assert result["history"][0]["graph_version"] == expected


def test_latest_3d_after_reconnect_filters_room_and_type(client, sessions, ids):
    room, other, _ = ids
    path = f"/api/3d/latest/{room}"
    assert success(client.get(path), "3D200") == dict.fromkeys(
        ["asset_id", "model_url", "mime_type"]
    )
    now = datetime.now(UTC)
    keys = [uuid4() for _ in range(4)]
    with sessions.begin() as db:
        for i, owner in enumerate([room, room, other, room]):
            db.add(
                Asset(
                    room_id=owner,
                    asset_id=keys[i],
                    file_url=f"https://test.invalid/{i}",
                    asset_type=AssetType.IMAGE_2D if i == 3 else AssetType.MODEL_3D,
                    created_at=now + timedelta(seconds=i),
                )
            )
    assert success(client.get(path), "3D200") == {
        "asset_id": str(keys[1]),
        "model_url": "https://test.invalid/1",
        "mime_type": "model/gltf-binary",
    }
