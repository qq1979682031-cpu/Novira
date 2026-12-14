"""方向判定：原来在 inject_memory 内部，现在提取成公共函数。

两处共用同一份：
- main.py 的 inject_memory（旧注入路径）
- reply/pipeline.py 的新回复路径
不要各自复制，否则会漂成两套规则。

注意：query_direction 在查询没有明确方向时返回 None，
direction_ok 在 qdir 为空时返回 True（不因此判死）——这是原有行为，提取时未改。
"""

from __future__ import annotations

import re


def direction_ok(store, memory, qdir):
    """判断这条记忆在当前查询方向下还能不能用。

    读取异常一律不放行：能力缺失不等于「确认没有方向数据」。
    """
    mid = memory["id"] if isinstance(memory, dict) else memory
    try:
        ev = store.eval_of(mid) or {}
    except Exception:
        # 读不到就当不能用，不拿异常冒充「没有方向约束」
        return False
    try:
        if not (ev.get("dir_subject") or ev.get("dir_object") or ev.get("dir_action")):
            return True
        mode = store.dir_mode_for(ev)
    except Exception:
        return False
    if mode in ("descriptive", "unknown"):
        # No usable direction contract: do not turn it into a false negative.
        return True
    if mode != "constraint":
        return False
    if not qdir:
        # A query without an explicit direction must not become a hard miss.
        return True
    return (
        qdir.get("subject") == ev.get("dir_subject")
        and qdir.get("object") == ev.get("dir_object")
        and qdir.get("action") == ev.get("dir_action")
    )


def query_direction(text):
    # 只处理动作所在分句；否定、转述、代词不清一律 unknown
    text = text or ""
    clauses = [c for c in re.split(r"[，。！？；,.!?;]", text) if c.strip()]
    for clause in clauses:
        for verb, action in (
            ("答应", "promise"),
            ("承诺", "promise"),
            ("保证", "promise"),
            ("说好", "promise"),
            ("忘", "forget"),
        ):
            if verb not in clause:
                continue
            if any(
                k in clause
                for k in (
                    "没答应",
                    "不答应",
                    "没有答应",
                    "没承诺",
                    "不是答应",
                    "他说",
                    "她说",
                    "听说",
                    "据说",
                    "转述",
                )
            ):
                return None
            vi = clause.find(verb)
            before = [
                p
                for p in (
                    ("我", clause.rfind("我", 0, vi)),
                    ("你", clause.rfind("你", 0, vi)),
                )
                if p[1] >= 0
            ]
            after = [
                p
                for p in (
                    ("我", clause.find("我", vi + len(verb))),
                    ("你", clause.find("你", vi + len(verb))),
                )
                if p[1] >= 0
            ]
            if not before or not after:
                return None
            subj_pron = max(before, key=lambda x: x[1])[0]
            obj_pron = min(after, key=lambda x: x[1])[0]
            if subj_pron == obj_pron:
                return None
            _me = __import__("identity_who").self_name()
            subject = "你" if subj_pron == "我" else _me
            obj = "你" if obj_pron == "我" else _me
            if action == "promise":
                if "满足" not in clause:
                    return None
                return {
                    "subject": subject,
                    "object": obj,
                    "action": "promise_satisfy",
                }
            if "忘" in clause and any(
                k in clause for k in ("告诉你", "告诉我", "跟我说", "跟你说")
            ):
                return {
                    "subject": subject,
                    "object": obj,
                    "action": "report_forget",
                }
