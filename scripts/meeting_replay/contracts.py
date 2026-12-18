"""Check ordered observations at the retrieval, persistence and publication boundaries."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Observation:
    action: str
    request: str
    room: str
    actor: str
    asset: str = ""


def contract_failure(records: list[Observation], *, leader: str) -> str | None:
    """Return the first invalid side effect. Request IDs are unique within a trace."""
    if not records:
        raise ValueError("empty trace")
    owners = {}
    states = {}
    for index, item in enumerate(records):
        key = item.request
        action = item.action
        owner = (item.room, item.actor, item.asset)
        state = states.get(key)
        if not key or not item.room or not item.actor:
            return f"{index}.identity"
        if action in {"auto_search", "explicit_search", "PENDING"}:
            if state is not None:
                return f"{index}.duplicate"
            owners[key] = owner
            if action == "PENDING":
                if item.asset not in {"2D", "3D"}:
                    return f"{index}.asset"
                states[key] = action
            else:
                states[key] = "waiting" if action == "auto_search" else "approved"
            continue
        if state is None or owners[key][0] != item.room:
            return f"{index}.scope"
        if action in {"approve", "reject"}:
            if item.actor != leader or state != "waiting":
                return f"{index}.approval"
            states[key] = "approved" if action == "approve" else "rejected"
            continue
        if owner != owners[key]:
            return f"{index}.scope"
        allowed = {
            "approved": {"retrieve"},
            "retrieve": {"expose"},
            "PENDING": {"RUNNING", "CANCEL_REQUESTED", "FAILED"},
            "RUNNING": {"CANCEL_REQUESTED", "store", "FAILED"},
            "CANCEL_REQUESTED": {"CANCELLED"},
            "store": {"snapshot", "COMPLETED"},
            "snapshot": {"COMPLETED"},
            "COMPLETED": {f"{item.asset}_GENERATED"},
        }
        # A provider callback is harmless until it writes or publishes something.
        if action == "provider_result" and state in {"RUNNING", "CANCEL_REQUESTED", "CANCELLED"}:
            continue
        if action not in allowed.get(state, set()):
            return f"{index}.{action}"
        states[key] = action

    terminal = {"expose", "rejected", "CANCELLED", "FAILED", "2D_GENERATED", "3D_GENERATED"}
    return "incomplete" if set(states.values()) - terminal else None
