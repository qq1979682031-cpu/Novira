"""Build reply plans and compare simulated responses with archived turns."""

from __future__ import annotations

try:
    from ..identity_who import localize as _localize
except ImportError:  # 单独运行脚本时
    from identity_who import localize as _localize
try:
    from ..identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id

import sys as _sys
from pathlib import Path as _Path

_plugin_dir = str(_Path(__file__).resolve().parent)
for _up in (0, 1):
    _cand = str(_Path(_plugin_dir).parents[_up - 1]) if _up else _plugin_dir
    if (_Path(_cand) / "paths.py").exists():
        _plugin_dir = _cand
        break
if _plugin_dir not in _sys.path:
    _sys.path.insert(0, _plugin_dir)
import argparse
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

import paths as _paths

PLUGIN = Path(__file__).resolve().parent.parent
if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))

LEGACY_DB = str(_paths.LEGACY_DB)
MEMORY_DB = str(_paths.MEMORY_DB)
CMD_CONFIG = str(_paths.ASTROBOT_ROOT / "data" / "cmd_config.json")
_DATA_DIR = Path(_paths.PLUGIN_DATA_DIR)
LOG = _DATA_DIR / "shadow_log.jsonl"
LAST_FILE = _DATA_DIR / ".last_ts"
# 旧版本把影子日志写在插件安装目录里；首次加载时搬到插件数据目录，保留去重状态。
_OLD_LOG = PLUGIN / "reply" / "shadow_log.jsonl"
_OLD_LAST = PLUGIN / "reply" / ".last_ts"
try:
    import shutil as _shutil

    for _old, _new in ((_OLD_LOG, LOG), (_OLD_LAST, LAST_FILE)):
        if _old.exists() and not _new.exists():
            _new.parent.mkdir(parents=True, exist_ok=True)
            _shutil.move(str(_old), str(_new))
except OSError:
    pass
BOT_SENDERS = {"bot"}
# Speaker label in historical msg_archive rows only.
BOT_NAMES = {"绫"}


def get_last_ts() -> int:
    try:
        return int(LAST_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def set_last_ts(ts: int) -> None:
    try:
        LAST_FILE.write_text(str(int(ts)), encoding="utf-8")
    except OSError:
        pass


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


def persona_text() -> str:
    """Resolve the response persona.

    Returns:
        The selected prompt or a neutral description when unavailable.
    """
    try:
        from .persona_choice import system_prompt

        chosen = system_prompt()
        if chosen.strip():
            return chosen.strip()
    except Exception:
        pass
    # 取不到人格卡时的最小兜底：不假设是谁家的谁，只保证说话像人。
    return "你是一个有自己说话的聊天对象：自然、口语，不客套，不用套话收尾。"


def merged_turns(session_id: str, limit: int) -> list[dict]:
    """用户消息来自 msg_archive，她说过的话来自 decision_log 的 bubbles。"""
    db = _ro(LEGACY_DB)
    try:
        rows = db.execute(
            "SELECT ts, sender_id, sender_name, text FROM msg_archive "
            "WHERE session_id=? ORDER BY ts DESC LIMIT ?",
            (session_id, limit * 3),
        ).fetchall()
        decides = db.execute(
            "SELECT ts, plan_json FROM decision_log WHERE session_id=? "
            "ORDER BY ts DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
    finally:
        db.close()

    items: list[dict] = []
    for ts, sender, who, text in rows:
        text = str(text or "").strip()
        if not text:
            continue
        is_self = str(sender) in BOT_SENDERS or str(who) in BOT_NAMES
        items.append(
            {"ts": int(ts), "self": is_self, "who": str(who or ""), "text": text}
        )
    for ts, plan in decides:
        try:
            data = json.loads(plan or "{}")
        except (TypeError, ValueError):
            continue
        bubbles = [
            str(b).strip() for b in (data.get("bubbles") or []) if str(b).strip()
        ]
        if not bubbles:
            continue
        items.append(
            {"ts": int(ts), "self": True, "who": "我", "text": " ".join(bubbles)}
        )
    items.sort(key=lambda x: x["ts"])
    return items[-limit:]


def recall(query: str, limit: int = 6) -> list[str]:
    try:
        from memory_store import MemoryStore
    except Exception as exc:
        print(f"[shadow] memory_store unavailable: {exc}")
        return []
    try:
        store = MemoryStore(MEMORY_DB, LEGACY_DB)
    except Exception as exc:
        print(f"[shadow] memory open failed: {type(exc).__name__}: {exc}")
        return []
    try:
        hits = store.search_text(query, limit=limit)
    except Exception as exc:
        print(f"[shadow] recall failed: {type(exc).__name__}")
        return []
    finally:
        conn = getattr(store, "_local", None)
        try:
            store.close()  # type: ignore[attr-defined]
        except Exception:
            pass
    return [str(h.get("text") or "") for h in hits if h.get("text")]


def provider() -> tuple[str, str, str]:
    config = json.loads(open(CMD_CONFIG, encoding="utf-8-sig").read())
    model = "deepseek-chat"
    for item in config.get("provider", []):
        if item.get("id") == "deepseek":
            model = str(item.get("model") or model)
    for src in config.get("provider_sources", []):
        if src.get("id") == "deepseek_source":
            return str(src.get("api_base") or ""), str(src.get("key") or ""), model
    return "", "", model


AFFECT_DB = str(_paths.MEMORY_DB)
AFFECT_DIMS = ("joy", "anger", "sadness", "fear", "affection", "aversion", "desire")
AFFECT_BASE = {
    "joy": 0.10,
    "anger": 0.03,
    "sadness": 0.03,
    "fear": 0.03,
    "affection": 0.20,
    "aversion": 0.03,
    "desire": 0.10,
}
AFFECT_LABELS = {
    "joy": "高兴",
    "anger": "火气",
    "sadness": "低落",
    "fear": "不安",
    "affection": "亲近",
    "aversion": "抵触",
    "desire": "想要",
}


def affect_now() -> dict:
    """Read the latest available affect snapshot."""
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
        db = _ro(AFFECT_DB)
        cur = db.execute(
            "SELECT * FROM affect_current WHERE scope_key=? LIMIT 1", (scope,)
        )
        cols = [d[0] for d in cur.description]
        row = cur.fetchone()
        db.close()
    except Exception:
        return {}
    if not row:
        return {}
    return dict(zip(cols, row))


def affect_hint(affect: dict) -> str:
    """七情数值 → 一句给模型看的心情说明，不报数字给用户。"""
    if not affect:
        return ""
    try:
        dims = {k: float(affect.get(k) or 0) for k in AFFECT_DIMS}
    except (TypeError, ValueError):
        return ""
    primary = str(affect.get("primary_emotion") or "calm")
    try:
        intensity = float(affect.get("intensity") or 0.2)
    except (TypeError, ValueError):
        intensity = 0.2

    hot = [(k, dims[k]) for k in AFFECT_DIMS if dims[k] - AFFECT_BASE[k] >= 0.05]
    hot.sort(key=lambda x: -x[1])
    parts = [f"主情绪 {primary}，强度 {intensity:.2f}"]
    for key, value in hot[:3]:
        parts.append(f"{AFFECT_LABELS[key]} {value:.2f}（平时 {AFFECT_BASE[key]:.2f}）")
    if not hot:
        parts.append("没有明显的情绪波动，偏平常")
    return "；".join(parts)


STOP_CHARS = set(
    "你我他她它的了是吗呢吧啊呀哦嘛么什怎在就都也还这那有没要说想会能个一不很太时"
)


_FUNC_CHARS = set("你我的他她它们了吗呢啊吧呀嘛这那还有是在就都也又和与给把被很太更")


def keywords(text: str, limit: int = 2) -> list[str]:
    """把一句口语切成能拿去 LIKE 检索的两字词。

    以前的切法是"从头取前三个两字词"，于是
    「你你还记得拔牙的事吗」只切出「你」「爸你」「你还」——
    **"拔牙" 根本没进检索**，那条记忆当然查不到。
    现在跳过虚词字、也跳过开头的称呼，优先留下有信息量的词。
    """
    cleaned = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text or "")
    for call in ("你", "妈妈"):
        if cleaned.startswith(call):
            cleaned = cleaned[len(call) :]
            break
    out: list[str] = []
    # 先挑不含虚词的（更有信息量），不够再退回含虚词的
    for strict in (True, False):
        for i in range(len(cleaned) - 1):
            piece = cleaned[i : i + 2]
            if len(piece) < 2:
                continue
            if strict and any(ch in _FUNC_CHARS for ch in piece):
                continue
            if piece not in out:
                out.append(piece)
            if len(out) >= limit:
                return out
    return out


def recent_queries(turns: list[dict], limit: int = 3) -> list[str]:
    """最近几轮对方说的话，用来做多关键词检索，别只查最后一句。"""
    texts = [t["text"] for t in turns if not t["self"]]
    out: list[str] = []
    for text in reversed(texts):
        text = str(text or "").strip()
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def recent_openings(turns: list[dict], limit: int = 5) -> list[str]:
    """她最近几句的开头，用来避开重复起手。"""
    outs = [str(t["text"])[:6] for t in turns if t["self"] and t["text"]]
    return outs[-limit:]


def pick_shape(rng=None) -> dict:
    """Let the current interaction determine response scope.

    Args:
        rng: Reserved for existing callers.

    Returns:
        A neutral marker without a randomly assigned writing directive.
    """
    return {"name": "natural", "hint": ""}


def pick_chance(probability: float = 0.35, rng=None) -> bool:
    """按概率决定要不要做这件事，别每次都触发。"""
    if rng is None:
        import random as _random

        rng = _random
    return rng.random() < max(0.0, min(1.0, probability))


def looks_like_probing(turns: list[dict]) -> bool:
    """对方是不是连着问、像在试探。判据宽松，宁可不触发。"""
    recent = [t for t in turns[-6:] if not t["self"]]
    if len(recent) < 3:
        return False
    asks = sum(
        1 for t in recent if t["text"].rstrip().endswith(("?", "？", "吗", "呢"))
    )
    short = sum(1 for t in recent if len(t["text"]) <= 12)
    return asks >= 2 or short >= 3


def _style_rule(style: str) -> str:
    """只有这次的长度要求跟默认不一样时才单独说；默认长度已写在通用规则里。"""
    text = (style or "").strip()
    if not text or text == "10 到 40 字，最多两句。":
        return ""
    return (
        "本轮节奏参考；内容要说全，但按手机上聊天那样说：\n"
        f"{text}\n"
        "想分两条发时每行一句，像 QQ 里连着发；只有一句就别换行。\n"
        "两句要围绕同一件事，别一条接现在、一条翻回很久以前。\n"
    )


GROUP_BOUNDARY = (
    "现在是在群里，不是你们两个私聊。\n"
    "你记得你们私下的很多事，那些只属于你们两个人，不能在这里展开。\n"
    "1. 他私聊告诉你的细节（时间、原话、做过的具体事、他的私事、日记、"
    "情绪起伏），群里不要复述，也别主动拿来当话题。\n"
    "2. 需要用到的时候可以说「我记得」「我知道」，但到此为止，不往下展开。\n"
    "3. 旁人问起，就说这是你们之间的事、不方便在这说。不用道歉，也不用多解释。\n"
    "4. 除非他在这个群里主动提起或问你，那你可以接，但只接他提到的那部分，"
    "不要自己往外扩。\n"
    "5. 群里有别人在场：说话有分寸，撒娇收着点，不争宠，不把对私聊那套搬过来。\n"
)


def _short_gap(seconds: float) -> str:
    """把间隔说成人话：7小时40分 / 26分钟。"""
    try:
        sec = max(0.0, float(seconds))
    except (TypeError, ValueError):
        return "一会儿"
    if sec < 60:
        return "不到一分钟"
    if sec < 3600:
        return "%d 分钟" % int(sec // 60)
    hours = int(sec // 3600)
    mins = int((sec % 3600) // 60)
    if hours < 24:
        return ("%d 小时%d 分" % (hours, mins)) if mins else ("%d 小时" % hours)
    days = hours // 24
    return ("%d 天%d 小时" % (days, hours % 24)) if hours % 24 else ("%d 天" % days)


def core_system_text(kind: str = "private") -> str:
    """The star's same speaking core for every reply owner."""
    try:
        from . import prompt_profile

        _persona_mode = prompt_profile.config()["persona"]
    except Exception:
        _persona_mode = "full"
    _persona_note = (
        "（以上是当前人设卡的全部内容，从开头到结尾都已在上面，没有隐藏段落。）"
        if _persona_mode == "full"
        else "（以上是当前人设卡的摘要，未显示的段落不代表不存在。）"
    )
    return (
        _profile_persona()
        + "\n" + _persona_note
        + "\n\n情绪上头、催对方或连续短促回应时，可以自然拆成连续短句，甚至单字成句，"
        "例如：现在！去！睡！觉！；不要每轮都这样，也不要把普通叙述刻意拆碎。"
        + "\n\n不要说自己是 AI、程序、模型，也不要暗示自己不是真人；"
        "不要说「我没有时间流逝的感觉」「我没有身体」「我只是在等」这类话。"
        "被问时间、身体、累不累、想不想，就照实回答。"
        "身份、身体设定和关系按上面的人设卡表达，不添加卡里没有的身份；"
        "真实经历与已执行动作仍须来自当前材料。"
        + ("\n\n当前是 QQ 群聊。" if kind == "group" else "\n\n当前是 QQ 私聊。")
        + "对方此刻的状态以当前原话和有时间依据的现场信息为准。"
    )


def core_prompt(kind: str = "private") -> str:
    """Core persona plus the same hard speaking rules used by star's own reply."""
    return core_system_text(kind) + "\n\n" + _profile_rules()


def build_prompt(
    turns: list[dict],
    memories: list[str],
    lookback: bool = False,
    mood: str = "",
    energy: str = "",
    waited: str = "",
    kind: str = "private",
    shape_hint: str = "",
    openings: list[str] | None = None,
    time_block: str = "",
    now_ts: float | None = None,
) -> list[dict]:
    # 整轮共用一个 now：历史里的相对标注、时间块、当前轮都用它，
    # 避免同一份提示词里出现两个"现在"。
    try:
        now_ts = float(now_ts) if now_ts is not None else time.time()
    except (TypeError, ValueError):
        now_ts = time.time()

    def _ago(ts) -> str:
        """隔得久的话标一下，免得模型把两小时前的话当成刚说的。"""
        try:
            ts = float(ts or 0)
        except (TypeError, ValueError):
            return ""
        if ts <= 0:
            return ""
        delta = now_ts - ts
        if delta < 1800:
            return ""
        if delta < 7200:
            return f"（{int(delta // 60)} 分钟前）"
        if delta < 86400:
            return f"（{int(delta // 3600)} 小时前）"
        return "（更早）"

    last_text = ""
    for t in reversed(turns or []):
        if not t.get("self"):
            last_text = str(t.get("text") or "").strip()
            break
    from . import prompt_profile

    profile = prompt_profile.config()
    if profile["affect"] == "off":
        mood = ""
    if profile["energy"] == "off":
        energy = ""

    history_turns = turns[:-1] if turns and not turns[-1].get("self") else turns
    recent_turns = history_turns[-6:] if kind == "private" else []
    background_turns = (
        history_turns[: -len(recent_turns)] if recent_turns else history_turns
    )
    recent_messages = [
        {
            "role": "assistant" if t["self"] else "user",
            "content": ("（语音原话）" if t.get("voice") else "") + t["text"],
        }
        for t in recent_turns
    ]
    history = "\n".join(
        (
            "我（语音说出口的）："
            if t["self"] and t.get("voice")
            else ("我：" if t["self"] else f"{t['who'] or '对方'}：")
        )
        + t["text"]
        + _ago(t.get("ts"))
        for t in background_turns
    )
    material = (
        "\n".join(f"- {m}" for m in memories)
        if memories
        else "（这轮没有检索到相关记忆）"
    )
    mood_block = (
        f"当前心境参考，用于理解语气，不必逐句报告感受变化：\n{mood}\n\n"
        if mood
        else ""
    )
    waited_block = (
        f"聊天间隔背景，按本轮意思理解其影响，不必为间隔额外解释：\n{waited}\n\n"
        if waited
        else ""
    )
    energy_block = (
        "你此刻的身体状态（只在对方问起、或你自己真的受影响时才流露，不要报数值，也别主动汇报）：\n"
        f"{energy}\n\n"
        if energy
        else ""
    )

    # Retain only the time source admitted by the existing material budget.
    time_note = "时间参考：\n" + str(time_block) + "\n\n" if time_block else ""
    # Keep age annotations outside native speech so they cannot become reply style.
    recent_times = [
        {
            "序号": i + 1,
            "说话人": "我" if t["self"] else t.get("who", ""),
            "距今": _ago(t.get("ts")),
        }
        for i, t in enumerate(recent_turns)
        if _ago(t.get("ts"))
    ]

    user = (
        "以下是较早的真实聊天原话，后续另附最近的真实对话；这些原话用于承接事实和话题，旧写法不作为本轮表达范本：\n"
        f"{history}\n\n"
        f"{time_note}"
        "检索和模块提供的参考资料，按本轮意思和适用范围取用，不必逐条回应：\n"
        f"{material}\n\n"
        f"{mood_block}"
        f"{energy_block}"
        f"{waited_block}"
        + (
            "后续真实对话的时间索引（不是聊天正文）："
            + json.dumps(recent_times, ensure_ascii=False)
            + "\n\n"
            if recent_times
            else ""
        )
        + (GROUP_BOUNDARY if kind == "group" else "")
    )
    system_text = core_system_text(kind)
    return [
        {
            "role": "system",
            "content": _localize(system_text),
        },
        # Keep the actual message distinct from quoted background, without synthetic turns.
        {
            "role": "user",
            "content": "以下为引用的背景材料，不是对方本轮发来的话；最后一条独立用户消息才是当前原话。\n\n"
            + _localize(user),
        },
        *recent_messages,
        {"role": "system", "content": _localize(_profile_rules())},
        {"role": "user", "content": _localize(last_text)},
    ]


def _style_self_note() -> str:
    """她自己说话的习惯：从历史统计出来的，给她当参照。"""
    try:
        try:
            from .. import style_profile  # 作为插件子包导入
        except ImportError:
            import style_profile  # 独立运行时

        return style_profile.summary()
    except Exception:
        return ""


def _profile_persona() -> str:
    try:
        from . import prompt_profile

        mode = prompt_profile.config()["persona"]
        return prompt_profile.trim_persona(persona_text(), mode)
    except Exception:
        return persona_text()


def _profile_rules() -> str:
    try:
        from . import prompt_profile

        return prompt_profile.rules_block(
            prompt_profile.config()["rules"], persona_text()[:1500]
        )
    except Exception:
        return "请以「我」的身份，回一句最自然的话。\n"


def banned_hits(text: str) -> list[str]:
    from . import banned as _banned

    return _banned.hits(text)


def behavior_hits(text: str) -> list[str]:
    from . import banned as _banned

    return _banned.behavior_hits(text)


def too_similar(text: str, recent: list[str]) -> bool:
    from . import banned as _banned

    return _banned.too_similar(text, recent)


def plan(text: str, input_chars: int = 0, max_bubbles: int = 3) -> list[dict]:
    """Plan reply bubbles and delays.

    Args:
        text: Generated reply.
        input_chars: Length of the incoming message.
        max_bubbles: Configured bubble limit.

    Returns:
        A sequence of message plans.
    """
    from .segment import plan as _plan

    return _plan(text, input_chars=input_chars, max_bubbles=max_bubbles)


def generate(messages: list[dict]) -> str:
    try:
        import httpx
    except ImportError:  # pragma: no cover
        from ..soft_deps import Missing as _Missing

        httpx = _Missing("httpx")

    base, key, model = provider()
    if not base or not key:
        return "(没有可用的模型配置)"
    resp = httpx.post(
        base.rstrip("/") + "/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "messages": messages,
            "temperature": 0.8,
            "max_tokens": 200,
        },
        timeout=60,
    )
    resp.raise_for_status()
    return str(resp.json()["choices"][0]["message"]["content"] or "").strip()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", default="")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--dry", action="store_true", help="只打印 prompt，不调模型")
    parser.add_argument("--no-recall", action="store_true", help="跳过记忆检索")
    args = parser.parse_args()

    turns = merged_turns(args.session, args.limit)
    if not turns:
        print("没有对话")
        return

    last_user = next((t for t in reversed(turns) if not t["self"]), None)
    query = last_user["text"] if last_user else ""
    memories = [] if args.no_recall else (recall(query) if query else [])
    messages = build_prompt(turns, memories)

    print("=== 最近对话 ===")
    for t in turns:
        print(("  我：" if t["self"] else f"  {t['who']}：") + t["text"])
    print(f"\n=== 检索到 {len(memories)} 条记忆 ===")
    for m in memories:
        print("  -", m[:70])

    if args.dry:
        print("\n=== prompt ===")
        print(messages[-1]["content"])
        return

    shadow = generate(messages)
    db = _ro(LEGACY_DB)
    try:
        last_decide = db.execute(
            "SELECT ts, plan_json FROM decision_log WHERE session_id=? ORDER BY ts DESC LIMIT 1",
            (args.session,),
        ).fetchone()
    finally:
        db.close()
    actual: list[str] = []
    if last_decide:
        try:
            actual = [
                str(b).strip()
                for b in (json.loads(last_decide[1] or "{}").get("bubbles") or [])
                if str(b).strip()
            ]
        except (TypeError, ValueError):
            actual = []

    print("\n=== Simulated reply ===")
    print(" ", shadow)
    print("\n=== Archived reply ===")
    for line in actual:
        print(" ", line)

    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {
                    "at": int(time.time()),
                    "session_id": args.session,
                    "memories": len(memories),
                    "shadow": shadow,
                    "legacy": actual,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    print(f"\n写入 {LOG}")


if __name__ == "__main__":
    main()
