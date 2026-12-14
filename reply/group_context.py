"""把「刚在群里发生的事」接进私聊。

问题：群里的对话和私聊是两个窗口，她记性再好也想不起来刚才群里说了什么——
因为群消息只落在 source_events（原始流水），从来没进过她的上下文。

这个模块只做一件事：私聊时，如果最近这段时间群里确实有人说过话，
就把那几条（谁说的 + 说了什么）当成"刚刚群里发生的"给她带上。
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing

WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _when_label(ts: float, now: float) -> str:
    """把时间戳写成"今天 11:16""昨天 22:03""周四 05:25"。"""
    try:
        import datetime as _dt

        moment = _dt.datetime.fromtimestamp(float(ts))
        today = _dt.datetime.fromtimestamp(float(now)).date()
        day = moment.date()
        clock = moment.strftime("%H:%M")
        if day == today:
            return "今天 " + clock
        if (today - day).days == 1:
            return "昨天 " + clock
        return WEEKDAY_CN[moment.weekday()] + " " + clock
    except Exception:
        return ""


WINDOW_SECONDS = 2 * 3600  # 两小时内的群消息才算"刚刚"
def _max_lines() -> int:
    import json
    from pathlib import Path as _P

    try:
        p = _P(__file__).resolve().parent.parent.parent.parent / "plugin_data" / __import__("paths").PLUGIN_NAME / "reply_config.json"
        return max(1, min(30, int(json.loads(p.read_text(encoding="utf-8-sig")).get("group_context_lines", 6))))
    except Exception:
        return 6


MAX_LINES = 6


def _mask(qq: str) -> str:
    """提示词里不给她完整 QQ 号：她照着念就等于当众把号报出来了。

    只留尾号四位，够她分人；要完整号得他明确要求。
    """
    body = str(qq or "")
    if len(body) <= 4:
        return body
    return "尾号" + body[-4:]


def _label(speaker_id: str, owner_id: str) -> str:
    sid = str(speaker_id or "")
    if sid and sid == str(owner_id or ""):
        return "你"
    return "群里的人"
    sid = str(speaker_id or "")
    if sid and sid == str(owner_id or ""):
        return "你"
    return "群里的人"


def speaker(store, *, sender_id: str, group_id: str, owner_id: str = "") -> dict | None:
    """群里这个人是第一次见，还是已经认识——按他说过的话认。

    以前群里谁说话都当你：因为没有"这个人是谁"这一维。
    现在至少给两层：昵称 + 他在这个群里说过的话。
    """
    db = str(getattr(store, "db_path", "") or "")
    sid = str(sender_id or "")
    if not db or not sid:
        return None
    try:
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            # 老库还没补 sender_name 列时退化成空昵称，不能因为少了列就整条不出
            cols = {row[1] for row in con.execute("PRAGMA table_info(source_events)")}
            name_col = "sender_name" if "sender_name" in cols else "''"
            rows = con.execute(
                "SELECT %s AS sender_name, text, occurred_at FROM source_events "
                "WHERE session_kind='group' AND owner_id=? AND session_id=? "
                "ORDER BY occurred_at DESC LIMIT 6" % name_col,
                (sid, str(group_id or "")),
            ).fetchall()
    except sqlite3.Error:
        return None
    if sid == str(owner_id or ""):
        return {
            "kind": "nudge",
            "id": "group_speaker",
            "text": "【群里谁在说话】这句是你本人。"
        }
    name = ""
    said = []
    for row in rows:
        name = name or str(row["sender_name"] or "")
        body = str(row["text"] or "").strip().replace("\n", " ")
        if body:
            said.append(body[:40])
    # 群里见过的人也要在画像里留一张卡，不然她只有"你"一个身份可套
    card_lines = []
    try:
        import profile as _profile

        key = _profile.subject_key("qq", sid)
        _profile.ensure_person(db, key, name)
        # 按号只算他自己的话；攒够了才写成槽位
        try:
            from .group_profile import build as _build_group_profile

            slots = _build_group_profile(db, sid, time.time(), name)
            for slot, value in (slots or {}).items():
                _profile.set_manual(db, key, slot, value, time.time(), reason="群里自己攒的")
        except Exception:
            pass
        for fact in _profile.facts(db, key) or []:
            card_lines.append("· %s：%s" % (fact["slot"], fact["value"]))
    except Exception:
        card_lines = []
    if not rows:
        text = (
            "【群里谁在说话】这句是一个还叫不出名字的群友——你第一次见他，"
            "还不知道他是谁。别叫你，也别把关于你的事说给他听；"
            "先按普通群友对待，他说了什么就记着。"
            "（他说你是AI/机器人时不用客气，怼回去。）"
        )
    else:
        text = (
            "【群里谁在说话】这是群友%s，不是你。"
            "他在群里说过这些：%s。按普通群友对待，别叫你；"
            "他说你是AI/机器人时不用客气，怼回去。"
            % ("「%s」" % name if name else "（还没名字）", "；".join(said[:4]))
        )
    if card_lines:
        text += "\n（画像里对这个人的印象：" + "；".join(card_lines[:4]) + "）"
    return {"kind": "nudge", "id": "group_speaker", "text": text}


def recent_rows(store, *, owner_id: str = "", me_id: str = "", now: float | None = None, limit: int = 6):
    """最近几条群消息，带上"谁说的"，给判断用。

    光给"说过什么"不够——他担心的是分不清"他们在互相聊"和"在跟我说"。
    所以这条给出顺序和说话人，让她自己看出谁对谁说。
    """
    db = str(getattr(store, "db_path", "") or "")
    if not db:
        return []
    ts = float(now if now is not None else time.time())
    try:
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT owner_id, sender_name, text, occurred_at FROM source_events "
                "WHERE session_kind='group' AND occurred_at>=? "
                "ORDER BY occurred_at DESC LIMIT ?",
                (ts - WINDOW_SECONDS, limit),
            ).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for row in reversed(rows):
        sid = str(row["owner_id"] or "")
        try:
            name = str(row["sender_name"] or "").strip()
        except (KeyError, IndexError):
            name = ""
        if sid and sid == str(owner_id or ""):
            who = "你"
        elif sid and sid == str(me_id or ""):
            who = "我"
        elif name:
            who = name
        else:
            who = "一个群友"
        body = str(row["text"] or "").strip().replace("\n", " ")
        if body:
            out.append(
                {
                    "who": who,
                    "text": body[:60],
                    "when": _when_label(float(row["occurred_at"] or 0), ts),
                }
            )
    return out


def recent(store, *, owner_id: str = "", now: float | None = None) -> dict | None:
    """最近群里说过的话；没有就返回 None。"""
    db = str(getattr(store, "db_path", "") or "")
    if not db:
        return None
    ts = float(now if now is not None else time.time())
    since = ts - WINDOW_SECONDS
    try:
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT owner_id, session_id, text, occurred_at FROM source_events "
                "WHERE session_kind='group' AND occurred_at>=? "
                "ORDER BY occurred_at DESC LIMIT ?",
                (since, MAX_LINES),
            ).fetchall()
    except sqlite3.Error:
        return None
    if not rows:
        return None
    lines = []
    for row in reversed(rows):
        body = str(row["text"] or "").strip().replace("\n", " ")
        if not body:
            continue
        lines.append("- %s：%s" % (_label(row["owner_id"], owner_id), body[:60]))
    if not lines:
        return None
    return {
        "kind": "nudge",
        "id": "group_recent",
        "text": (
            "【刚刚群里说过的话】这台机器上有个群，最近这些是在群里说的：\n"
            + "\n".join(lines)
            + "\n（这是群聊窗口里的事，不是私聊。他问起群里的事，就照这个答；"
            "别把群里的话当成私聊里说的。）"
        ),
    }
