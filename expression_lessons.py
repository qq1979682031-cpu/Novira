"""她学到的东西 → 候选表达规则 → 人工采纳后才生效。

为什么要人审：自动提炼出来的规则会悄悄改她的说话方式，出错了很难发现。
所以这里只产出**候选**，不进提示词；只有你在面板上点了"采纳"，
才会作为表达约束注入，而且同时最多 5 条、每轮最多带 2 条。

状态：pending（待你看）/ active（已采纳）/ rejected（丢掉）
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import sqlite3
import urllib.request
from contextlib import closing
from pathlib import Path

try:  # 正常当包的一部分加载
    from . import paths, websearch
except ImportError:  # AstrBot 把插件根目录直接放进 sys.path 时
    import paths  # type: ignore[no-redef]
    import websearch  # type: ignore[no-redef]

DDL = """
CREATE TABLE IF NOT EXISTS expression_lessons(
  id INTEGER PRIMARY KEY,
  at REAL NOT NULL,
  topic TEXT NOT NULL,
  lesson TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  source TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  when_text TEXT NOT NULL DEFAULT '',
  lkind TEXT NOT NULL DEFAULT 'talk',
  signals TEXT NOT NULL DEFAULT ''
)
"""

# 上限和注入量都从插件配置读，别写死
try:  # 正常当包的一部分加载
    from . import paths as _paths
except ImportError:  # AstrBot 把插件根目录直接放进 sys.path 时
    import paths as _paths  # type: ignore[no-redef]


def _limit(key: str, default: int) -> int:
    try:
        import json as _json

        with open(_paths.PLUGIN_CONFIG, encoding="utf-8-sig") as fh:
            raw = _json.load(fh) or {}
        value = int(raw.get(key) or default)
        return value if value > 0 else default
    except Exception:  # noqa: BLE001
        return default


_MAX_ACTIVE_OVERRIDE = 0
_INJECT_CHARS_OVERRIDE = 0


def set_limits(max_active_value: int = 0, inject_chars_value: int = 0) -> None:
    """插件启动时把面板里的配置交给这里。"""
    global _MAX_ACTIVE_OVERRIDE, _INJECT_CHARS_OVERRIDE
    try:
        _MAX_ACTIVE_OVERRIDE = int(max_active_value or 0)
        _INJECT_CHARS_OVERRIDE = int(inject_chars_value or 0)
    except (TypeError, ValueError):
        pass


def max_active() -> int:
    return _MAX_ACTIVE_OVERRIDE or _limit("lesson_max_active", 30)


def inject_chars() -> int:
    return _INJECT_CHARS_OVERRIDE or _limit("lesson_inject_chars", 600)
# 两次提炼之间至少隔 6 小时，别把队列刷爆
MIN_EXTRACT_GAP = 6 * 3600

# Authored teaching examples, not imported conversations or persona memories.
# Selection is made by the existing semantic appraisal, never by trigger words.
REFERENCES = {
    "reconnect": {
        "when": "对方回来、应声或接上先前邀约，前文问题已经得到回应",
        "context": "乙正在整理桌子；甲先前去忙了，刚回来发来一句：回来啦。",
        "reply": "来啦，我桌子还没收拾完呢。",
        "why": "乙应了一声，随口说自己眼前的事，没有另外评价甲的到来。",
    },
    "affection": {
        "when": "纯粹参与亲近、接玩笑或表达陪伴，没有尚待回答的具体事实问题",
        "context": "乙说今天想多跟你待会儿；甲回应：那我今天归你了。",
        "reply": "那不许反悔。",
        "why": "乙顺着玩笑说自己的任性，亲近已经在话里；没有另作感受说明。",
    },
    "listen": {
        "when": "对方正在倾诉或吐槽，当前没有提出解决问题的请求",
        "context": "甲说：今天方案改了五遍，最后又要第一版，真烦。",
        "reply": "改了一天又绕回去，换我也要烦死了。",
        "why": "乙跟着抱怨这件具体的事，两人就在聊这件事。",
    },
    "answer": {
        "when": "明确问事实、个人习惯偏好、求助或纠正错误；即使语气亲近也需要实际答案",
        "context": "甲说：电脑连上 Wi-Fi，却所有网页都打不开，该先查哪里？",
        "reply": "先用手机连同一个 Wi-Fi 试试。手机也打不开，就查路由器或宽带；手机正常，再看电脑有没有开代理。",
        "why": "甲问的是实际问题，乙给出了能用的步骤，事情说清楚。",
    },
    "stance": {
        "when": "人物有自己的愿望、不同意见或拒绝，当前需要表达这个立场",
        "context": "甲让乙整晚盯着手机等自己，乙现在很困。",
        "reply": "才不要，我也要睡觉。醒了再找你。",
        "why": "乙有自己的意愿，直接拒绝，也愿意醒来再聊。",
    },
    "feelings": {
        "when": "本人本轮明确问人物自己的感受或内心想法",
        "context": "两人刚聊得很开心；甲问：你现在什么感觉？",
        "reply": "开心啊，还想跟你再聊会儿。",
        "why": "甲特意问感受，乙用平时说话的口气回答开心，也说了自己的愿望。",
    },
}


def _con(db):
    con = sqlite3.connect(str(db), timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _ensure(db):
    with closing(_con(db)) as con, con:
        con.executescript(DDL)
    # 老库补列
    with closing(_con(db)) as con, con:
        cols = {r[1] for r in con.execute("PRAGMA table_info(expression_lessons)")}
        if "when_text" not in cols:
            con.execute(
                "ALTER TABLE expression_lessons ADD COLUMN when_text TEXT NOT NULL DEFAULT ''"
            )
        if "lkind" not in cols:
            con.execute(
                "ALTER TABLE expression_lessons ADD COLUMN lkind TEXT NOT NULL DEFAULT 'talk'"
            )
        if "signals" not in cols:
            con.execute(
                "ALTER TABLE expression_lessons ADD COLUMN signals TEXT NOT NULL DEFAULT ''"
            )

def pending(db):
    _ensure(db)
    with closing(_con(db)) as con:
        return [
            dict(r)
            for r in con.execute(
                "SELECT * FROM expression_lessons WHERE status='pending' ORDER BY id DESC"
            )
        ]


def active(db):
    _ensure(db)
    with closing(_con(db)) as con:
        return [
            dict(r)
            for r in con.execute(
                "SELECT * FROM expression_lessons WHERE status='active' ORDER BY id DESC"
            )
        ]


def approve(db, lesson_id):
    _ensure(db)
    mid = int(lesson_id)
    with closing(_con(db)) as con, con:
        con.execute(
            "UPDATE expression_lessons SET status='active',"
            " note=CASE WHEN note LIKE '超过上限%' THEN '' ELSE note END"
            " WHERE id=?",
            (mid,),
        )
        # 超上限就挤掉别的、最老的那条，回到待审，不删。
        # 关键：不能挤刚刚采纳的这条——否则老 id 点一下就又被弹回待审。
        rows = con.execute(
            "SELECT id FROM expression_lessons WHERE status='active' AND id<>?"
            " ORDER BY id DESC",
            (mid,),
        ).fetchall()
        # rows 是"除了它自己以外的 active"，从最新排到最老；超出的从头数
        active_total = len(rows) + 1
        overflow = active_total - max_active()
        if overflow > 0:
            for row in rows[-overflow:]:
                con.execute(
                    "UPDATE expression_lessons SET status='pending',"
                    " note='超过上限，自动退回待审' WHERE id=?",
                    (row[0],),
                )


def reject(db, lesson_id):
    _ensure(db)
    with closing(_con(db)) as con, con:
        con.execute(
            "UPDATE expression_lessons SET status='rejected' WHERE id=?",
            (int(lesson_id),),
        )


def _pick_source(items, lesson, picked=None):
    """这条 lesson 到底是从哪一条看来的。

    以前写法是 `topic = items[0]["topic"]`——提炼时把最近三条一起喂给模型，
    署名却只认最新那条。于是"为你好"那条被记到「海獭睡觉牵手」头上，
    页面上看着就是张冠李戴。

    现在优先用模型自报的序号；它没报或报错，就按字面重合找最像的那条；
    实在对不上就不署名（宁可不写，也不写错的）。
    """
    items = list(items or [])
    if not items:
        return ""
    try:
        idx = int(picked)
    except (TypeError, ValueError):
        idx = 0
    if 1 <= idx <= len(items):
        topic = str(items[idx - 1].get("topic") or "").strip()
        if topic:
            return topic
    body = str(lesson or "")
    if not body:
        return ""
    best, best_score = "", 0
    for item in items:
        line = str(item.get("line") or "")
        score = len(set(body) & set(line))
        if score > best_score:
            best, best_score = str(item.get("topic") or "").strip(), score
    # 至少重合 4 个字才算"看得出是这条"，否则不署名
    return best if best_score >= 4 else ""


def add(db, topic, lesson, source="", note="", when_text="", lkind="talk", signals=""):
    _ensure(db)
    lesson = re.sub(r"\s+", " ", str(lesson or "")).strip()
    if not (6 <= len(lesson) <= 120):
        return None
    with closing(_con(db)) as con, con:
        dup = con.execute(
            "SELECT id FROM expression_lessons WHERE lesson=? AND status!='rejected'",
            (lesson,),
        ).fetchone()
        if dup:
            return None
        cur = con.execute(
            "INSERT INTO expression_lessons"
            "(at,topic,lesson,status,source,note,when_text,lkind,signals) "
            "VALUES(?,?,?,'pending',?,?,?,?,?)",
            (
                datetime.datetime.now().timestamp(),
                str(topic or "")[:60],
                lesson,
                str(source)[:40],
                str(note)[:100],
                str(when_text or "")[:80],
                "life" if str(lkind or "") == "life" else "talk",
                str(signals or "")[:120],
            ),
        )
        return int(cur.lastrowid)


def _bigrams(text: str) -> set:
    s = "".join(ch for ch in str(text or "") if ch.strip())
    return {s[i : i + 2] for i in range(max(0, len(s) - 1))}


def _match_active(db, text: str, limit: int = 2, max_chars: int = 200):
    """只挑"这句话的场景对得上"的对话类做法；生活类不进来。"""
    from_spec = _bigrams(text)
    if not from_spec:
        return []
    signals = (
        "生气",
        "火气",
        "骂",
        "诋毁",
        "骂人",
        "难过",
        "哭",
        "烦",
        "委屈",
        "冷嘲",
        "怼",
        "累",
        "倾诉",
        "诉苦",
        "不行",
        "贬低",
        "阴阳",
        "看不起",
        "羞辱",
        "笑话",
        "没用",
    )
    out = []
    used = 0
    for row in active(db):
        if str(row.get("lkind") or "talk") != "talk":
            continue
        lesson = str(row.get("lesson") or "").strip()
        when = str(row.get("when_text") or "").strip()
        if not lesson:
            continue
        stored = [
            w.strip() for w in str(row.get("signals") or "").split(",") if w.strip()
        ]
        hit = bool(stored) and any(w in text for w in stored)
        if not hit and not stored:
            hit = len(from_spec & _bigrams(lesson + " " + when)) >= 2
            if not hit:
                hit = any(word in when and word in text for word in signals)
        if not hit:
            continue
        if used + len(lesson) > max_chars:
            break
        out.append(row)
        used += len(lesson) + 1
        if len(out) >= limit:
            break
    return out


def unit_for(store, *, understanding=None, current_text=""):
    """Combine approved lessons with one source-bound contextual reference.

    Args:
        store: Current memory store; approved lessons retain their old limits.
        understanding: Existing appraisal for this exact owner-private turn.
        current_text: Exact current message used to reject stale selections.

    Returns:
        One complete budgeted expression unit, or None. Teaching examples are
        separate from historical facts and never become ready-made replies.
    """
    db = str(getattr(store, "db_path", "") or "")
    rows = _match_active(db, str(current_text or "")) if db else []
    pieces = []
    decision = (
        understanding.get("expression") if isinstance(understanding, dict) else None
    )
    reference = None
    if (
        isinstance(understanding, dict)
        and understanding.get("owner_private") is True
        and isinstance(decision, dict)
        and decision.get("text_sha")
        == hashlib.sha256(str(current_text).encode("utf-8")).hexdigest()[:16]
        and isinstance(decision.get("reference"), str)
    ):
        key = decision["reference"]
        reference = REFERENCES.get(key)
        if key == "feelings" and decision.get("feelings_asked") is not True:
            reference = None
    if reference:
        pieces.append(
            "【当前交流的表达参考·教学示例】\n"
            "以下甲乙是虚构示例，不是你们的经历或本轮回复。只参考怎样参与互动；人物关系、事实、立场及有效表达要求按当前材料，自己生成适合眼前原话的话，不套用示例。\n"
            + "前后文："
            + reference["context"]
            + "\n乙接话："
            + reference["reply"]
            + "\n适用理由："
            + reference["why"]
        )
    if not pieces:
        return None
    return {
        "kind": "expression",
        "id": "expr:active",
        "text": "\n\n".join(pieces),
        "reference": decision["reference"] if reference else "",
        "example": {"context": reference["context"], "reply": reference["reply"]}
        if reference
        else None,
    }


def _chat_provider():
    """Use the same selected text model as background extraction."""
    try:
        from model_source import resolve

        key, base, model = resolve()
        return {"key": key, "base": base, "model": model}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _last_extract_at(db):
    _ensure(db)
    with closing(_con(db)) as con:
        row = con.execute("SELECT MAX(at) FROM expression_lessons").fetchone()
    return float(row[0] or 0) if row else 0.0


def _recent_study(db, limit=3):
    with closing(_con(db)) as con:
        try:
            return [
                dict(r)
                for r in con.execute(
                    "SELECT topic, line, at FROM self_study ORDER BY id DESC LIMIT ?",
                    (limit,),
                )
            ]
        except sqlite3.Error:
            return []


def _ask_lesson(items):
    """让模型从她看过的东西里提炼一条"可执行的表达习惯"；提炼不出就返回空。

    返回 ``{"lesson": str, "from": int}``，``from`` 是取材那条的序号（从 1 起）。
    """
    cfg = _chat_provider()
    if not cfg or not items:
        return {}
    listing = "\n".join(
        "%d. 「%s」%s" % (pos, i["topic"], str(i["line"])[:80])
        for pos, i in enumerate(items, 1)
    )
    prompt = (
        "下面是她自己查过的东西。从中提炼一条她以后能照着做的规则，不超过 40 字。\n"
        "同时写清楚：\n"
        "1. when＝什么情况下这条才用得上。要写具体信号，例如「对方在生气、骂人、语气冲的时候」；"
        "不要写成「需要的时候」。\n"
        "2. signals＝3 到 6 个具体的触发词：对方说话时真的会出现的词，"
        '例如「骂」「诋毁」「不行」「诉苦」「烦」。单个词，不要句子。\n'
        "3. kind＝talk 还是 life。"
        "talk 是跟别人说话时的做法（对方难过、被诋毁、对方生气……）；"
        "life 是她自己过日子的习惯（给自己留时间、休息、收拾房间……）。\n"
        "如果没有可执行的规则，就输出空 lesson。"
        "另外写清楚这条是从第几条里得来的（from 就是上面的编号）。"
        '只输出 JSON：{"lesson": "...", "when": "...", "signals": ["骂"], "kind": "talk", "from": 1}\n\n'
        + listing
    )
    body = json.dumps(
        {
            "model": cfg["model"],
            "temperature": 0.4,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        cfg["base"].rstrip("/") + "/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + cfg["key"],
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        raw = data["choices"][0]["message"]["content"]
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            return {}
        parsed = json.loads(match.group(0))
        lesson = str(parsed.get("lesson") or "").strip()
        if not lesson:
            return {}
        raw_signals = parsed.get("signals") or []
        if isinstance(raw_signals, str):
            raw_signals = [raw_signals]
        signals = [
            str(x).strip()[:6]
            for x in raw_signals
            if str(x).strip() and len(str(x).strip()) <= 8
        ][:6]
        return {
            "lesson": lesson,
            "from": parsed.get("from"),
            "signals": ",".join(signals),
            "when": str(parsed.get("when") or "").strip()[:80],
            "kind": "life" if str(parsed.get("kind") or "").strip() == "life" else "talk",
        }
    except Exception:  # noqa: BLE001
        return {}


def maybe_extract(store):
    """有新材料、且隔够时间，就提炼一条候选（不生效）。"""
    db = str(getattr(store, "db_path", "") or "")
    if not db:
        return None
    now = datetime.datetime.now().timestamp()
    if now - _last_extract_at(db) < MIN_EXTRACT_GAP:
        return None
    items = _recent_study(db)
    if not items:
        return None
    asked = _ask_lesson(items)
    lesson = str(asked.get("lesson") or "").strip()
    if not lesson:
        return None
    topic = _pick_source(items, lesson, asked.get("from"))
    return add(
        db,
        topic,
        lesson,
        source="auto",
        note="来自她自己看过的东西",
        when_text=asked.get("when") or "",
        lkind=asked.get("kind") or "talk",
        signals=asked.get("signals") or "",
    )
