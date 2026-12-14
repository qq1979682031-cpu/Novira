"""Pack complete injection units; report only IDs actually retained. No model calls."""


def pack_units(units, max_chars=2400):
    if not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars < 0:
        raise ValueError("invalid_budget")
    valid = []
    for index, u in enumerate(units):
        if not isinstance(u, dict) or not isinstance(u.get("text"), str):
            raise ValueError("invalid_unit")
        if u.get("kind") not in (
            "core",
            "behavior",
            "experience",
            "recall_hint",
            "memory",
            "person",
            "diary",
            "nudge",
            "affect",
            "relationship",
            "time",
            "recall_feeling",
            "web",
            "expression",
            "commitment",
            "profile",
            "daynote",
            "self",
            "scene",
            "pact",
        ):
            raise ValueError("invalid_kind")
        valid.append((index, u))
    priority = {
        # 时间锚点最先占预算：它只有一行，但少了它模型就分不清"现在"是哪天。
        "time": -1,
        "core": 0,
        # 带感受的回忆排在相关记忆之前：它是这件事当时的样子，比泛泛的事实更贴身。
        "recall_feeling": 4,
        # 到期约定排在很前：它是"今天该办的事"，过期就没意义了。
        # 刚查到的实时内容：回答直接依赖它，排在记忆前面。
        "web": 1,
        "expression": 2,
        "commitment": 1,
        # 画像排在前：它决定用哪种口气跟他说话。
        "profile": 2,
        # 他明确要求过的说话方式：只有一小块，但决定她别用哪些词。
        # 排在很前，是因为它不靠检索，漏一轮就等于没写。
        "pact": 1,
        "daynote": 3,
        "self": 3,
        "scene": 1,
        "behavior": 1,
        "experience": 2,
        "recall_hint": 3,
        "memory": 4,
        "person": 5,
        "diary": 7,
        # 提醒要排在后面但**不能**被挤掉：它只有一句话，却决定她会不会编。
        "nudge": 1,
        "affect": 6,
        "relationship": 2,
    }
    valid.sort(
        key=lambda x: (
            min(priority[x[1]["kind"]], 1.5)
            if x[1].get("foreground") is True
            else 2
            if x[1]["kind"] == "memory" and x[1].get("query_relevant") is True
            else priority[x[1]["kind"]],
            x[0],
        )
    )
    accepted = []
    dropped = []
    size = 0
    scene_size = 0
    scene_count = 0
    self_size = 0
    self_count = 0
    daynote_size = 0
    daynote_count = 0
    profile_size = 0
    profile_count = 0
    commitment_size = 0
    expression_size = 0
    expression_count = 0
    web_size = 0
    web_count = 0
    commitment_count = 0
    behavior_size = 0
    behavior_count = 0
    experience_size = 0
    experience_count = 0
    affect_count = 0
    affect_size = 0
    retained_refs = {}
    retained_claims = {}
    for index, u in valid:
        text = u["text"].strip()
        if not text:
            dropped.append(
                {"kind": u["kind"], "id": u.get("id"), "reason": "empty_text"}
            )
            continue
        domain = "memory" if u["kind"] in ("core", "memory") else u["kind"]
        ref = u.get("ref") or (
            f"{domain}:{u['id']}"
            if u.get("id") is not None
            else f"{domain}:unidentified:{index}"
        )
        comparison = u.get("comparison") or {}
        sources = tuple(sorted(set(u.get("source_refs") or [])))
        claim_key = None
        if sources and comparison.get("claim") and comparison.get("scope"):
            claim_key = (
                comparison["claim"],
                comparison["scope"],
                comparison.get("rendered", text),
                sources,
            )
        kept = retained_refs.get(ref)
        reason = "same_record" if kept is not None else None
        if kept is None and claim_key is not None:
            kept = retained_claims.get(claim_key)
            if kept is not None:
                reason = "literal_claim_equal_same_boundary"
        if kept is not None:
            alias = {
                "kind": u["kind"],
                "id": u.get("id"),
                "ref": ref,
                "group_ids": u.get("group_ids", []),
                "source_refs": u.get("source_refs", []),
            }
            kept.setdefault("aliases", []).append(alias)
            dropped.append(
                {
                    "kind": u["kind"],
                    "id": u.get("id"),
                    "ref": ref,
                    "reason": reason,
                    "kept_ref": kept["ref"],
                }
            )
            continue
        reason = None
        if u["kind"] == "behavior" and (
            behavior_count >= 4 or behavior_size + len(text) > 900
        ):
            reason = "behavior_cap"
        if u["kind"] == "experience" and (
            experience_count >= 4 or experience_size + len(text) > 900
        ):
            reason = "experience_cap"
        if u["kind"] == "scene" and (scene_count >= 2 or scene_size + len(text) > 400):
            reason = "scene_cap"
            dropped.append({"kind": u["kind"], "id": u.get("id"), "reason": reason})
            continue
        if u["kind"] == "self" and (self_count >= 2 or self_size + len(text) > 600):
            reason = "self_cap"
            dropped.append({"kind": u["kind"], "id": u.get("id"), "reason": reason})
            continue
        if u["kind"] == "daynote" and (
            daynote_count >= 1 or daynote_size + len(text) > 400
        ):
            reason = "daynote_cap"
            dropped.append({"kind": u["kind"], "id": u.get("id"), "reason": reason})
            continue
        if u["kind"] == "profile" and (
            profile_count >= 1 or profile_size + len(text) > 500
        ):
            reason = "profile_cap"
            dropped.append({"kind": u["kind"], "id": u.get("id"), "reason": reason})
            continue
        if u["kind"] == "web" and (web_count >= 1 or web_size + len(text) > 1200):
            reason = "web_cap"
            dropped.append({"kind": u["kind"], "id": u.get("id"), "reason": reason})
            continue
        if u["kind"] == "commitment" and (
            commitment_count >= 2 or commitment_size + len(text) > 500
        ):
            reason = "commitment_cap"
            dropped.append({"kind": u["kind"], "id": u.get("id"), "reason": reason})
            continue
        if u["kind"] == "affect" and (
            affect_count >= 3 or affect_size + len(text) > 1500
        ):
            reason = "affect_cap"
        if not reason and size + len(text) + (2 if accepted else 0) > max_chars:
            reason = "total_cap"
        if reason:
            dropped.append({"kind": u["kind"], "id": u.get("id"), "reason": reason})
            continue
        accepted.append({**u, "text": text, "ref": ref, "aliases": []})
        retained_refs[ref] = accepted[-1]
        if claim_key is not None:
            retained_claims[claim_key] = accepted[-1]
        size += len(text) + (2 if len(accepted) > 1 else 0)
        if u["kind"] == "scene":
            scene_count += 1
            scene_size += len(text)
        if u["kind"] == "self":
            self_count += 1
            self_size += len(text)
        if u["kind"] == "daynote":
            daynote_count += 1
            daynote_size += len(text)
        if u["kind"] == "profile":
            profile_count += 1
            profile_size += len(text)
        if u["kind"] == "commitment":
            commitment_count += 1
            commitment_size += len(text)
        if u["kind"] == "affect":
            affect_count += 1
            affect_size += len(text)
        if u["kind"] == "behavior":
            behavior_count += 1
            behavior_size += len(text)
        if u["kind"] == "experience":
            experience_count += 1
            experience_size += len(text)
        if u["kind"] == "web":
            web_count += 1
            web_size += len(text)
        if u["kind"] == "expression":
            expression_count += 1
            expression_size += len(text)
    return {
        "text": "\n\n".join(u["text"] for u in accepted),
        "accepted": accepted,
        "dropped": dropped,
        "chars": size,
        "max_chars": max_chars,
        "critical_overflow": any(
            u["kind"] == "core" and u["reason"] == "total_cap" for u in dropped
        ),
    }


if __name__ == "__main__":
    units = [
        {"kind": "memory", "id": 8, "text": "x" * 20},
        {"kind": "behavior", "id": 1, "text": "y" * 10},
        {"kind": "core", "id": 12, "text": "z" * 10},
    ]
    r = pack_units(units, 24)
    assert len(r["text"]) <= 24 and [x["id"] for x in r["accepted"]] == [12, 1]
    assert r["dropped"][0]["id"] == 8
    r = pack_units([{"kind": "behavior", "id": 1, "text": "a" * 401}], 1000)
    assert not r["text"] and r["dropped"][0]["reason"] == "behavior_cap"
    r = pack_units([{"kind": "core", "id": 12, "text": "a" * 25}], 24)
    assert r["critical_overflow"] and not r["text"]
    print("PASS complete units, shared cap, actual retained IDs, critical overflow")
