"""선택한 근거가 한 대상의 한 결정에 직접 연결되는지 검사한다."""

import re

from app.repository.evidence_search_repository import terms


def _entities(text):
    # 명시적으로 다른 업체의 결정을 같은 부품명만으로 인용하지 않는다.
    return set(re.findall(r"(?<![a-z0-9])([a-z0-9]+)사", text.lower()))


def compatible(text, content):
    asked, found = _entities(text), _entities(content)
    return not asked or not found or bool(asked & found)


def same_scope(query, facts, links, raw):
    """여러 독립 결정을 한 답변으로 섞는 경우 재선택 없이 보류한다."""
    if not all(compatible(query.text, f.content) for f in facts):
        return False
    if not all(compatible(query.text, s.original_text) for s in raw):
        return False
    if raw and facts:
        return False
    if len(facts) < 2:
        return True
    ids = {f.design_fact_id for f in facts}
    # 한 개의 직접 연결 중심이 있어야 한다. 그룹 사이의 다단계 연결은 허용하지 않는다.
    adjacent = {uid: {uid} for uid in ids}
    for link in links:
        a, b = link.from_fact_id, link.to_fact_id
        if a in ids and b in ids:
            adjacent[a].add(b)
            adjacent[b].add(a)
    return any(group == ids for group in adjacent.values())


def lexical_selection(q, bundle):
    """대역 선택기용 단일 대상. 동점으로 구분할 수 없으면 보류한다."""
    words = set(terms(q.text))
    scores = {
        f.design_fact_id: len(words.intersection(terms(f.content)))
        for f in bundle.facts
        if compatible(q.text, f.content)
    }
    reason = bool(re.search("왜|이유|사유|때문|근거", q.text))
    if reason or q.purpose == "conflict":
        kinds = {"OPPOSES", "SUPPORTS"} if q.purpose == "conflict" else {"RATIONALE_OF"}
        anchors = {}
        for link in bundle.links:
            a, b = link.from_fact_id, link.to_fact_id
            if link.link_type in kinds and a in scores and b in scores:
                anchors[b] = max(anchors.get(b, 0), scores[a], scores[b])
        scores = anchors
    top = max(scores.values(), default=0)
    selected = {uid for uid, score in scores.items() if score == top and score}
    if len(selected) != 1:
        return set()
    anchor = next(iter(selected))
    if reason or q.purpose == "conflict":
        selected.update(
            l.from_fact_id
            for l in bundle.links
            if l.to_fact_id == anchor and l.link_type in kinds | {"CONSTRAINS"}
        )
    return selected
