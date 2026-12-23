"""입력 발화와 검수용 라벨을 별도로 생성한다."""

import csv
import json
import random
from hashlib import sha256
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "tests/fixtures/korean_design"


def fingerprint(obj):
    return sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def post(word, suffix):
    last = (ord(word[-1]) - 0xAC00) % 28
    if word.endswith("ABS"):
        last = 0
    return (
        word
        + {
            "은": "은" if last else "는",
            "이": "이" if last else "가",
            "을": "을" if last else "를",
            "으로": "으로" if last not in (0, 8) else "로",
        }[suffix]
    )


def meeting(index, row):
    split, product, part, option, rejected, reason, drawback, other, context = row
    test = split == "test"
    approved = index % 4 in (0, 3)
    rng = random.Random(1900 + index)
    start = 1000 * rng.randint(18, 49)
    new = start + 5000
    cost = start + 2000
    width = rng.randint(21, 48)
    uid = f"{split}-{index % 20 + 1:02d}"
    turns, labels, queries, relations, actions, guard = [], [], [], [], [], []

    def say(actor, text, move="INFORM"):
        t = (turns[-1]["ms"] if turns else 0) + 1000 * rng.randint(4, 21)
        i = len(turns) + 1
        turns.append({"id": i, "ms": t, "speaker": actor, "text": text})
        labels.append([i, topic, move])
        return i

    def ask(question, ids):
        n = say("C", question, "ASK")
        queries.append([n, sorted(ids)])

    def extra():
        if rng.random() < 0.6:
            say(
                "C",
                rng.choice(
                    [
                        "잠깐만요. 그 부분 메모 좀 할게요.",
                        "화면이 끊겼어요. 한 번만 더 보여 주세요.",
                        "네, 보고 있어요.",
                        "잠깐, 저도 도면 열어 볼게요.",
                    ]
                ),
                "OTHER",
            )

    topic = "사용 맥락"
    say(
        "A",
        f"오늘은 {post(product, '을')} 어디부터 고칠지 정해 봐요."
        if not test
        else f"어제 현장에서 {post(product, '을')} 써 봤다면서요?",
        "PROPOSE" if not test else "ASK",
    )
    problem = say("B", context)
    say(
        "C",
        "기존 제품을 조금만 손보면 안 될까요?"
        if not test
        else "그날만 그랬어요, 아니면 매번 그래요?",
        "ASK",
    )
    say("B", "지난번에도 같은 문제가 있었어요. 그냥 두기엔 불편해요.")
    say(
        "A",
        f"일단 {post(part, '을')} 먼저 볼게요. 나머지는 그 뒤에 얘기하죠.",
        "PROPOSE",
    )
    extra()
    topic = "재료"
    old = say(
        "C",
        f"저는 {post(rejected, '을')} 생각했어요."
        if not test
        else f"남는 재료 중에 {post(rejected, '이')} 있던데 그걸 쓰면 어떨까요?",
        "PROPOSE",
    )
    chosen = say(
        "B",
        f"{part} 쪽은 {post(option, '으로')} 해 보면 어때요?"
        if not test
        else f"현장에서는 {post(option, '이')} 더 나을 것 같은데요.",
        "PROPOSE",
    )
    say(
        "A",
        "왜 그게 더 낫다고 봐요?" if not test else "그걸 추천하신 이유가 있어요?",
        "ASK",
    )
    pro = say("B", reason)
    con = say("C", "근데 " + drawback, "DISAGREE")
    say("B", "그 부분은 인정해요. 시제품으로 먼저 확인하죠.", "AGREE")
    extra()
    dec = say(
        "A",
        f"{post(part, '은')} {post(option, '으로')} 결정할게요."
        if not test
        else f"좋아요. {part} 재질은 일단 {post(option, '으로')} 갑시다.",
        "DECIDE",
    )
    actions.append([dec, "confirm_material"])
    relations.extend(
        [[pro, dec, "supports"], [con, dec, "opposes"], [old, chosen, "alternative"]]
    )
    ask(
        f"{post(option, '을')} 고른 근거가 뭐였죠?"
        if not test
        else "그 재료로 가기로 한 이유를 다시 들을 수 있을까요?",
        [pro, dec],
    )
    ask(
        "처음에 다른 재료도 얘기하지 않았어요?"
        if not test
        else "채택되지 않은 쪽은 어떤 소재였나요?",
        [old],
    )

    def dimensions():
        nonlocal topic
        topic = "치수"
        say(
            "B",
            "그럼 전체 폭은 얼마로 하죠?"
            if not test
            else "근데 완성품 너비를 알아야 상자를 고를 수 있어요.",
            "ASK" if not test else "INFORM",
        )
        say("A", f"샘플 박스 안쪽이 {width + 2}cm예요.")
        say("C", f"완충재도 들어가니까 {width}cm만 쓰죠.", "PROPOSE")
        say("B", "양옆에 1cm씩 비워 두자는 거죠?", "ASK")
        say("C", "네. 안 그러면 모서리가 그대로 눌려요.", "AGREE")
        d = say(
            "A",
            f"본체 폭은 {width}cm로 확정하겠습니다."
            if not test
            else f"포장까지 감안해서 본체 너비는 {width * 10}mm로 맞춰 주세요.",
            "DECIDE",
        )
        actions.append([d, "confirm_width"])
        ok = say(
            "B",
            f"본체 폭 {width * 10}mm로 제작할게요."
            if not test
            else f"본체는 가로 {width}센티로 도면에 넣을게요.",
            "DECIDE",
        )
        guard.append([ok, d, "clear", "same_value"])
        tentative = say(
            "C", f"다음 버전은 {width + 4}cm까지 넓히는 것도 검토해 볼까요?", "PROPOSE"
        )
        guard.append([tentative, d, "abstain", "proposal"])
        say("A", "다음 버전은 별도 안건으로 두죠. 지금 치수는 유지할게요.", "DECIDE")
        ask(
            "포장할 때 본체 폭을 몇으로 맞추기로 했죠?"
            if not test
            else "상자 말고 안에 들어가는 물건의 최종 가로 길이가 얼마죠?",
            [d, ok],
        )
        extra()

    def secondary():
        nonlocal topic
        topic = "부속품"
        say("C", f"{post(other, '은')} 어떻게 할까요?", "ASK")
        say("B", "처음부터 붙여 놓으면 교체할 때 전부 뜯어야 해요.")
        say("A", "아예 빼는 건 어때요?", "PROPOSE")
        say("B", "없애기보단 고장 난 부분만 바꿀 수 있으면 좋겠어요.", "DISAGREE")
        say("C", f"{part} 재질은 그대로 두고 부속만 따로 주문하죠.", "PROPOSE")
        say("A", f"그럼 {post(other, '은')} 분리형으로 정할게요.", "DECIDE")
        extra()

    for block in rng.sample([dimensions, secondary], 2):
        block()
    topic = "예산"
    say(
        "B",
        "견적은 배송비까지 넣어서 볼까요?"
        if not test
        else "견적서 맨 아래 운임까지 우리한테 청구되나요?",
        "ASK",
    )
    say("A", "운송비는 다른 항목에서 나가요. 한 대 만드는 비용만 볼게요.")
    budget = say(
        "A",
        f"한 대 제작 예산은 최대 {start:,}원입니다."
        if not test
        else f"한 개에 {start:,}원 넘게는 못 써요. 이걸 상한으로 정할게요.",
        "DECIDE",
    )
    actions.append([budget, "confirm_limit"])
    say("C", f"지난번 견적은 {start - 1000:,}원이었는데 여유가 별로 없네요.")
    say("B", "그게 샘플 가격이라 지금은 더 비싸졌대요.")
    change = say(
        "B",
        f"예산을 {new:,}원까지로 올리면 어떨까요?"
        if not test
        else f"상한을 오천 원만 더, 그러니까 {new:,}원으로 바꿔도 될까요?",
        "PROPOSE",
    )
    guard.append([change, budget, "abstain", "proposal"])
    say("C", "바꾸려면 팀장 확인부터 받아야죠.")
    if approved:
        response = say(
            "A",
            f"변경 승인할게요. 제작비 한도는 이제 {new:,}원이에요."
            if not test
            else f"그렇게 하죠. 새 한도 {new:,}원으로 결재했어요.",
            "DECIDE",
        )
    else:
        response = say(
            "A",
            f"변경 요청은 반려할게요. 기존 {start:,}원을 지켜 주세요."
            if not test
            else "더 쓸 수 없어요. 증액은 승인하지 않겠습니다.",
            "DECIDE",
        )
    actions.append([response, "approve" if approved else "reject"])
    relations.append([response, budget, "supersedes" if approved else "preserves"])
    basis = response if approved else budget
    ask(
        "지금 적용되는 제작비 상한이 얼마예요?"
        if not test
        else "결국 한 대에 얼마까지 지출해도 되는 거예요?",
        [response] if approved else [budget, response],
    )
    offer = say(
        "B",
        f"그럼 {cost}원짜리로 발주할게요."
        if not test
        else f"지금 받은 {cost:,}원 견적대로 바로 주문 넣겠습니다.",
        "DECIDE",
    )
    guard.append([offer, basis, "clear" if approved else "violation", "execute"])
    say("C", "아까 받은 견적에 운송비가 들어 있는 건 아니죠?", "ASK")
    say("B", "네, 제품만 계산한 금액이에요.")
    quote = say(
        "C", f"다른 업체는 {new + 3000:,}원이라고 했어요. 거긴 빼죠.", "DISAGREE"
    )
    guard.append([quote, basis, "abstain", "quote"])
    high = say(
        "B",
        f"그냥 {new + 2000}원짜리로 주문하죠."
        if not test
        else f"한 대당 {new + 2000:,}원으로 발주 진행할게요.",
        "DECIDE",
    )
    guard.append([high, basis, "violation", "execute"])
    stop = say("A", "잠깐, 그건 한도 밖이에요. 방금 주문은 취소해 주세요.", "DECIDE")
    actions.append([stop, "cancel_order"])
    say("B", "알겠습니다. 아직 전송 전이라 취소했어요.", "AGREE")
    topic = "재료"
    say("A", f"아까 {part} 얘기로 돌아가죠.")
    ask(
        f"{part} 재료에 대한 우려는 뭐였어요?"
        if not test
        else "처음에 그걸 쓰면 어떤 문제가 생긴다고 했었죠?",
        [con],
    )
    say("B", "그건 샘플을 받는 대로 확인하겠습니다.")
    topic = "후속 업무"
    ask(
        "A사 담당자 전화번호가 몇 번이었죠?"
        if not test
        else "거래처 담당자 이메일 주소 다시 불러 줄래요?",
        [],
    )
    say("A", "아직 연락처는 못 받았어요. 제가 따로 물어볼게요.")
    say("C", "그럼 다음 회의까지 저는 도면을 수정해 올게요.")
    say("A", "좋아요. 오늘은 여기서 마치겠습니다.", "AGREE")
    raw = {"id": uid, "turns": turns}
    draft = {
        "id": uid,
        "input_sha256": fingerprint(raw),
        "review": "pending",
        "origin": "scenario_author",
        "topics_moves": labels,
        "queries": queries,
        "relations": relations,
        "decisions": actions,
        "guard": guard,
        "intervention": [
            [n, "immediate" if outcome == "violation" else "none"]
            for n, _, outcome, _ in guard
        ],
        "problem": problem,
    }
    return raw, draft


def generate():
    with (DATA / "briefs.tsv").open(encoding="utf8") as f:
        rows = list(csv.reader(f, delimiter="\t"))[1:]
    pairs = [meeting(i, row) for i, row in enumerate(rows)]
    for split in ["dev", "test"]:
        for i, key in enumerate(["inputs", "drafts"]):
            lines = [
                json.dumps(p[i], ensure_ascii=False, separators=(",", ":"))
                for p in pairs
                if p[0]["id"].startswith(split)
            ]
            (DATA / f"{split}.{key}.jsonl").write_text(
                "\n".join(lines) + "\n", encoding="utf8"
            )
    print(
        len(pairs),
        sum(len(raw["turns"]) for raw, _ in pairs),
        sum(len(d["queries"]) for _, d in pairs),
    )


if __name__ == "__main__":
    generate()
