"""기존 예제의 발화만 가져온다. 원본 스크립트의 실 API 실행 함수는 호출하지 않는다."""

from scripts.meeting_replay.runner import Event


def legacy_events(name: str) -> list[Event]:
    if name == "dummy":
        from scripts.run_dummy_agent_meeting import SCENARIO

        return [
            Event(i * 10000, "utterance", "designer", s.utterance)
            for i, s in enumerate(SCENARIO)
        ]
    if name == "invention":
        from scripts.run_middle_school_invention_meeting import (
            INITIAL_STEPS,
            REMAINING_STEPS,
        )

        rows = [
            (s.timestamp, s.speaker, s.utterance)
            for s in (*INITIAL_STEPS, *REMAINING_STEPS)
        ]
    elif name == "garden":
        from scripts.run_long_meeting_scenario import BLOCKS

        rows = [(s.at, s.speaker, s.text) for _, block in BLOCKS for s in block]
    else:
        raise ValueError("unknown meeting")
    speakers = {}
    events = []
    for stamp, person, text in rows:
        m, s = map(int, stamp.split(":"))
        speaker = speakers.setdefault(person, f"speaker-{len(speakers)}")
        events.append(Event((m * 60 + s) * 1000, "utterance", speaker, text))
    return events


async def check_garden():
    """기존 수동 move 라벨을 사용해 규칙이 새로운 표현에서도 동작하는지 확인한다."""
    from scripts.meeting_replay.evaluation import classification, digest
    from scripts.meeting_replay.intent import RuleIntent
    from scripts.run_long_meeting_scenario import BLOCKS

    events = legacy_events("garden")
    rule = RuleIntent()
    predictions = []
    for i, event in enumerate(events):
        rule.seq = i
        predictions.append((await rule(event.text)).dialogue_move)
    truth = [s.move for _, block in BLOCKS for s in block]
    return {
        "level": "L0",
        "meeting": "garden",
        "method": "rules",
        "split": "legacy-dev",
        "dataset": digest(
            [
                [e.at_ms, e.actor, e.text, label]
                for e, label in zip(events, truth, strict=True)
            ]
        ),
        "prediction": predictions,
        "expected": truth,
        "move": classification(list(zip(truth, predictions, strict=True))),
    }
