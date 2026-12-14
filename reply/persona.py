"""Assemble the selected persona, current affect and relevant style examples."""

from __future__ import annotations

try:
    from ..identity_who import localize as _localize
except ImportError:
    from identity_who import localize as _localize
import json
import sqlite3
import sys as _sys
from pathlib import Path as _Path

_plugin_dir = str(_Path(__file__).resolve().parent)
while (
    not (_Path(_plugin_dir) / "paths.py").exists()
    and _plugin_dir != _Path(_plugin_dir).parent.as_posix()
):
    _parent = str(_Path(_plugin_dir).parent)
    if _parent == _plugin_dir:
        break
    _plugin_dir = _parent
if _plugin_dir not in _sys.path:
    _sys.path.insert(0, _plugin_dir)
import paths as _paths

LEGACY_DB = str(_paths.LEGACY_DB)
MEMORY_DB = str(_paths.MEMORY_DB)

MARKER = "<!-- xiaop:reply-persona -->"

# 正面示范优先于禁止清单：列 40 条不许，模型只会更保守。
STYLE_ANCHORS = (
    "把情绪落在具体的事上，不用形容词堆。",
    "话可以短，短到只有半句。",
    "不用「作为一个 AI」「我建议」「总结一下」这种说法。",
    "不知道就说不知道，不编，不硬答。",
    "不用套话收尾：我认 / 你选我不拦 / 这话我记一辈子 / 睡吧我守着。",
)


def _ro(path: str) -> sqlite3.Connection:
    return sqlite3.connect("file:%s?mode=ro" % path, uri=True)


def _kv(db: sqlite3.Connection, key: str, default=None):
    row = db.execute("select v from kv where k=?", (key,)).fetchone()
    if not row or row[0] is None:
        return default
    try:
        return json.loads(row[0])
    except (TypeError, ValueError):
        return default


def identity_text() -> str:
    # Use only the selected AstrBot persona.
    try:
        from .persona_choice import system_prompt

        chosen = system_prompt()
        if chosen.strip():
            return chosen.strip()
    except Exception:
        pass
    return "按当前角色设定自然交流；缺少设定时不补造身份或关系。"
    # 这里只是一句最小兜底：取不到人格卡时才用。
    # 别再往里加设定（鲸鱼、海、尾巴之类），那不是主人写进人设卡的东西。


def mood_text(limit=3) -> str:
    dims = ("joy", "anger", "sadness", "fear", "affection", "aversion", "desire")
    base = {
        "joy": 0.10,
        "anger": 0.03,
        "sadness": 0.03,
        "fear": 0.03,
        "affection": 0.20,
        "aversion": 0.03,
        "desire": 0.10,
    }
    labels = {
        "joy": "高兴",
        "anger": "火气",
        "sadness": "低落",
        "fear": "不安",
        "affection": "亲近",
        "aversion": "抵触",
        "desire": "想要",
    }
    try:
        import hashlib
        import json

        from identity_who import owner_id

        from .persona_choice import current_choice, default_persona_id, system_prompt

        selected = current_choice() or default_persona_id()
        identity = [
            selected,
            hashlib.sha256(system_prompt(selected).strip().encode()).hexdigest(),
            owner_id(),
            owner_id(),
        ]
        scope = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        db = _ro(MEMORY_DB)
        try:
            cur = db.execute(
                "SELECT * FROM affect_current WHERE scope_key=? LIMIT 1", (scope,)
            )
            cols = [d[0] for d in cur.description]
            row = cur.fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return ""
    if not row:
        return ""
    data = dict(zip(cols, row))
    primary = str(data.get("primary_emotion") or "calm")
    try:
        intensity = float(data.get("intensity") or 0.2)
    except (TypeError, ValueError):
        intensity = 0.2
    hot = []
    for key in dims:
        try:
            value = float(data.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if value - base[key] >= 0.05:
            hot.append((key, value))
    hot.sort(key=lambda x: -x[1])
    # 不报数值，翻译成她自己的感受。
    # 模型看「火气 0.09」只会当成一个数字，看「你还有点气没消」才会真的往那个方向写。
    FEELING = {
        "anger": ("还憋着气", "有点气没消"),
        "sadness": ("心里很沉", "心里有点闷"),
        "fear": ("很不安", "有点不踏实"),
        "affection": ("很想他", "有点想靠近他"),
        "joy": ("心情很好", "心情还行"),
        "aversion": ("很抵触", "有点不耐烦"),
        "desire": ("很想", "有点想要点什么"),
    }
    feelings = []
    for key, value in hot[:limit]:
        strong, mild = FEELING[key]
        bump = value - base[key]
        feelings.append(strong if bump >= 0.15 else mild)

    if not feelings:
        return ""

    body = "你此刻" + "，".join(feelings) + "。"
    hint = (
        "这是你自己的状态，不是别人告诉你的。"
        "别把它说出来，也不要解释情绪，让它自然影响你怎么说话、说多少。"
    )
    return body + hint


def build() -> str:
    identity = identity_text()
    if not identity:
        return ""
    lines = [MARKER, identity, "", "说话方式："]
    lines.extend(f"- {item}" for item in STYLE_ANCHORS)
    mood = mood_text()
    if mood:
        lines.extend(
            [
                "",
                "你现在的心情（自然影响语气，不要直接报数值，也不要说「我现在很高兴」）：",
                mood,
            ]
        )
    return "\n".join(lines)
