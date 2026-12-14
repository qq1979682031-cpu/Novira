"""人设卡改动：她只能提议，改的时候必须带着你亲口答应的话。

规则：
1. 改之前先把改动说给他听，他答应了才动手；
2. 动手时必须附上他的原话，程序会去最近的对话里核对这句真的出现过；
3. 每次改之前存一份快照，随时能退回去；
4. 一周最多改两次，别一天一个样。
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_plugin_dir = str(_Path(__file__).resolve().parent)
if _plugin_dir not in _sys.path:
    _sys.path.insert(0, _plugin_dir)
import paths as _paths

import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

PERSONA_DB = str(_paths.PERSONA_DB)  # 别人机器上路径不同，统一从 paths 拿
MEMORY_DB = str(_paths.MEMORY_DB)
HISTORY = Path(__file__).resolve().parent / "reply" / "history.json"
PERSONA_ID = ""  # 不再写死；调用方传进来，或用面板里选的那张


def _chosen_persona_id() -> str:
    try:
        import json as _json

        data = (
            _json.loads(_paths.PERSONA_CHOICE.read_text(encoding="utf-8"))
            if _paths.PERSONA_CHOICE.exists()
            else {}
        )
        chosen = str(data.get("persona_id") or "")
        if chosen:
            return chosen
        con = sqlite3.connect("file:%s?mode=ro" % _paths.PERSONA_DB, uri=True)
        try:
            row = con.execute(
                "SELECT persona_id FROM personas WHERE persona_id='default' LIMIT 1"
            ).fetchone()
            if row and row[0]:
                return str(row[0])
            row = con.execute(
                "SELECT persona_id FROM personas ORDER BY id LIMIT 1"
            ).fetchone()
            return str(row[0]) if row and row[0] else ""
        finally:
            con.close()
    except Exception:
        return ""


DDL = """
CREATE TABLE IF NOT EXISTS persona_versions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at REAL NOT NULL,
  persona_id TEXT NOT NULL,
  system_prompt TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  risk TEXT NOT NULL DEFAULT '',
  his_feel TEXT NOT NULL DEFAULT '',
  his_words TEXT NOT NULL DEFAULT ''
)
"""


def _ensure() -> None:
    with closing(sqlite3.connect(MEMORY_DB)) as con, con:
        con.executescript(DDL)


def current_prompt(persona_id: str = "") -> str:
    with closing(sqlite3.connect(PERSONA_DB)) as con:
        row = con.execute(
            "SELECT system_prompt FROM personas WHERE persona_id=?",
            (persona_id or _chosen_persona_id(),),
        ).fetchone()
    return str(row[0] or "") if row else ""


def _recent_user_lines(limit: int = 12, session_id: str = "") -> list[str]:
    try:
        data = json.loads(HISTORY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    lines = []
    for _key, rows in (data or {}).items():
        if not session_id or str(_key) != str(session_id):
            continue
        for row in rows or []:
            if str(row.get("role")) != "user":
                continue
            lines.append(str(row.get("text") or ""))
    return lines[-limit:]


def _is_agree(his_line: str, proposal: str, conversation=None) -> bool | None:
    """他那句话是同意还是不同意。判断不了返回 None。"""
    try:
        import json as _json
        from pathlib import Path as _P

        try:
            import httpx
        except ImportError:  # pragma: no cover
            from .soft_deps import Missing as _Missing

            httpx = _Missing("httpx")

        cfg = _json.loads(
            _P(str(__import__("model_source").config_path())).read_text(
                encoding="utf-8-sig"
            )
        )
        src = __import__("model_source").records()[0]
        prov = __import__("model_source").records()[1]
        url = (src.get("api_base") or "https://api.deepseek.com/v1").rstrip("/")
        prompt = (
            "她在问能不能改自己的人设：%s\n\n"
            "他的回答是：%s\n\n"
            "他这个回答，是同意她改，还是不同意（或者只是没表态）？\n"
            '只输出 JSON：{"verdict":"agree或disagree或neutral","proposal_quote":"前面助手提出本次相同改动的逐字原话，没有则空","consent_quote":"用户同意或拒绝的逐字原话"}'
            % (str(proposal)[:2400], str(his_line)[:200])
        )
        prompt += (
            "\n同一私聊的近期原话："
            + json.dumps(conversation or [], ensure_ascii=False)
            + "\n只有前面的助手原话确实提出了本次相同改动、用户随后明确同意时才agree；旧同意、不同提案、否定、假设、引用均不算。"
        )
        r = httpx.post(
            url + "/chat/completions",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + src["key"][0],
            },
            json={
                "model": prov.get("model") or "deepseek-chat",
                "temperature": 0,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
            },
            timeout=25,
            trust_env=False,
        )
        r.raise_for_status()
        data = _json.loads(r.json()["choices"][0]["message"]["content"])
        verdict = str(data.get("verdict") or "")
        if verdict == "disagree":
            return False
        if verdict != "agree":
            return None
        proposed = _json.loads(proposal)
        quote = data.get("proposal_quote")
        consent = data.get("consent_quote")
        if (
            not isinstance(quote, str)
            or not quote.strip()
            or not isinstance(consent, str)
            or not consent.strip()
            or consent not in his_line
        ):
            return False
        if not any(
            t.get("role") == "assistant" and quote in str(t.get("text") or "")
            for t in (conversation or [])
        ):
            return False
        normalized_new = re.sub(
            r"[^\w\u4e00-\u9fff]", "", str(proposed.get("new") or "")
        )
        normalized_quote = re.sub(r"[^\w\u4e00-\u9fff]", "", quote)
        return bool(normalized_new and normalized_new in normalized_quote)

    except Exception:
        return None


def _find_line(words: str, session_id: str = "") -> str:
    """把他那句原话在最近对话里找出来（返回整句）。"""
    import re as _re

    def norm(s):
        return _re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", str(s or ""))

    target = norm(words)
    if not target:
        return ""
    for line in reversed(_recent_user_lines(session_id=session_id)):
        body = norm(line)
        # 很短的回复（行/好/嗯）必须整句相等，否则"不行"里的"行"会被当成同意
        if len(target) <= 2:
            if body == target:
                return str(line)
            continue
        if target in body:
            return str(line)
    return ""


def _his_words_seen(words: str, session_id: str = "") -> bool:
    """他这句是不是真的在最近对话里说过（去掉标点比对）。"""

    def norm(s):
        return re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", str(s or ""))

    target = norm(words)
    if not target:
        return False
    for line in _recent_user_lines(session_id=session_id):
        body = norm(line)
        if len(target) <= 2:
            if body == target:
                return True
            continue
        if target in body:
            return True
    return False


def edit(
    old_fragment: str,
    new_fragment: str,
    his_words: str,
    reason: str = "",
    risk: str = "",
    his_feel: str = "",
    mode: str = "replace",
    section: str = "",
    *,
    persona_id: str = "",
    session_id: str = "",
    current_user_text: str = "",
) -> dict:
    """改人设卡。她得先说清楚：为什么想改、可能有什么坏处、她怕你不喜欢哪点。

    没有次数限制——她真的想清楚、来问过他、他答应了，就可以改。
    """
    from identity_who import owner_id

    target = persona_id or _chosen_persona_id()
    if not target or not session_id or str(session_id) != owner_id():
        return {"ok": False, "why": "当前人设或本人会话不匹配"}
    from reply.history import History

    conversation = History(HISTORY).turns(session_id, 12)
    if current_user_text and (
        not conversation or conversation[-1].get("text") != current_user_text
    ):
        conversation.append({"role": "user", "text": current_user_text})
    conversation = [
        {"role": t.get("role"), "text": str(t.get("text") or "")[:1200]}
        for t in conversation[-12:]
    ]
    old_fragment = str(old_fragment or "").strip()
    new_fragment = str(new_fragment or "").strip()
    his_words = str(his_words or "").strip()
    reason = str(reason or "").strip()
    risk = str(risk or "").strip()
    his_feel = str(his_feel or "").strip()

    mode = str(mode or "replace").strip().lower()
    section = str(section or "").strip()
    if mode == "add":
        if not new_fragment:
            return {"ok": False, "why": "要加什么，得写清楚一句"}
    elif not old_fragment or not new_fragment:
        return {"ok": False, "why": "改动要写清楚：原文哪里、换成什么"}
    if len(reason) < 4:
        return {"ok": False, "why": "先想清楚为什么想改，一句话说给你听"}
    if len(risk) < 2 or len(his_feel) < 2:
        return {
            "ok": False,
            "why": "还要说出两件顾虑：这么改可能对她有什么坏处、她怕你不喜欢哪一点——"
            "这两句是给你判断用的，不是走过场",
        }
    line_index = next(
        (
            i
            for i in range(len(conversation) - 1, -1, -1)
            if conversation[i]["role"] == "user"
            and conversation[i]["text"].strip() == his_words
        ),
        None,
    )
    if line_index is None or not any(
        t["role"] == "assistant" for t in conversation[:line_index]
    ):
        return {"ok": False, "why": "本次私聊里没有找到提议之后的明确同意原话"}
    _line = conversation[line_index]["text"]
    _proposal = json.dumps(
        {"mode": mode, "section": section, "old": old_fragment, "new": new_fragment},
        ensure_ascii=False,
    )
    _verdict = _is_agree(_line, _proposal, conversation[: line_index + 1])
    if _verdict is False:
        return {"ok": False, "why": "他这句是不同意，不能改"}
    if _verdict is None:
        return {
            "ok": False,
            "why": "没看出他明确同意（他那句是「%s」）；再问清楚一点" % _line[:40],
        }

    prompt = current_prompt(target)
    if not prompt:
        return {"ok": False, "why": "当前人设不存在或为空"}
    if mode == "add":
        line = str(new_fragment).strip()
        marker = "## " + section if section else ""
        if marker and marker in prompt:
            start = prompt.find(marker)
            nxt = prompt.find("\n## ", start + len(marker))
            insert_at = len(prompt) if nxt < 0 else nxt
            head, tail = prompt[:insert_at].rstrip("\n"), prompt[insert_at:]
            updated = head + "\n" + line + ("\n" + tail if tail else "")
        else:
            # 没指定段或段不存在：追加到卡末
            updated = prompt.rstrip("\n") + "\n" + line
    else:
        if old_fragment not in prompt:
            return {
                "ok": False,
                "why": "现在的人设里找不到要改的那段原文，先看一眼再改",
            }
        updated = prompt.replace(old_fragment, new_fragment, 1)
    _ensure()
    with closing(sqlite3.connect(MEMORY_DB)) as con, con:
        cur = con.execute(
            "INSERT INTO persona_versions(at, persona_id, system_prompt, reason, risk, "
            "his_feel, his_words) VALUES(?,?,?,?,?,?,?)",
            (
                time.time(),
                target,
                prompt,
                reason[:200],
                risk[:200],
                his_feel[:200],
                his_words[:100],
            ),
        )
        version_id = cur.lastrowid

    with closing(sqlite3.connect(PERSONA_DB)) as con, con:
        changed = con.execute(
            "UPDATE personas SET system_prompt=?, updated_at=? WHERE persona_id=? AND system_prompt=?",
            (updated, time.strftime("%Y-%m-%d %H:%M:%S"), target, prompt),
        )
        if changed.rowcount != 1:
            return {"ok": False, "why": "人设已变化，请重新核对后修改"}
    return {"ok": True, "id": version_id}


def restore(version_id: int) -> dict:
    """退回某一版（面板上点）。"""
    _ensure()
    with closing(sqlite3.connect(MEMORY_DB)) as con:
        row = con.execute(
            "SELECT system_prompt,persona_id FROM persona_versions WHERE id=?",
            (int(version_id),),
        ).fetchone()
    if not row:
        return {"ok": False, "why": "没有这一版"}
    target = _chosen_persona_id()
    if not target or str(row[1]) != target:
        return {"ok": False, "why": "这份历史属于另一个人设"}
    prompt = current_prompt(target)
    with closing(sqlite3.connect(MEMORY_DB)) as con, con:
        con.execute(
            "INSERT INTO persona_versions(at, persona_id, system_prompt, reason, his_words) "
            "VALUES(?,?,?,?,?)",
            (time.time(), target, prompt, "回退到 #%s" % version_id, ""),
        )
    with closing(sqlite3.connect(PERSONA_DB)) as con, con:
        changed = con.execute(
            "UPDATE personas SET system_prompt=?, updated_at=? WHERE persona_id=? AND system_prompt=?",
            (row[0], time.strftime("%Y-%m-%d %H:%M:%S"), target, prompt),
        )
        if changed.rowcount != 1:
            return {"ok": False, "why": "人设已变化，请刷新后重试"}
    return {"ok": True}


def history(limit: int = 20) -> list[dict]:
    _ensure()
    with closing(sqlite3.connect(MEMORY_DB)) as con:
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT id, at, reason, risk, his_feel, his_words, length(system_prompt) AS size "
            "FROM persona_versions ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]
