"""Identify due commitments and prepare reminders from stored conversation evidence."""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

try:
    from .identity_who import archive_identity as _archive_identity
except ImportError:
    from identity_who import archive_identity as _archive_identity

DATE_RE = re.compile(r"(20\d{2})-(\d{2})-(\d{2})")
PROMISE_HINTS = ("答应", "说好", "约定", "承诺", "讲过")
MAX_OVERDUE_DAYS = 3

DDL = """
CREATE TABLE IF NOT EXISTS commitments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id INTEGER NOT NULL,
    due_date TEXT NOT NULL,
    summary TEXT NOT NULL,
    importance REAL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'pending',
    mention_count INTEGER NOT NULL DEFAULT 0,
    last_mention_at REAL DEFAULT 0,
    created_at REAL DEFAULT 0,
    UNIQUE(memory_id)
    );
"""


def _con(db_path):
    con = sqlite3.connect(db_path, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _day(value):
    try:
        return datetime.date(*[int(x) for x in value])
    except (TypeError, ValueError):
        return None


def _parse_due(text):
    """Read an unambiguous literal date; multiple dates require semantic resolution.

    Args:
        text: The source memory, unchanged.

    Returns:
        A valid literal date or None when the date role is ambiguous.
    """
    dates = list(dict.fromkeys(DATE_RE.findall(str(text or ""))))
    if len(dates) != 1 or _day(dates[0]) is None:
        return None
    return "%s-%s-%s" % dates[0]


def _summary(text):
    value = str(text or "").strip()
    value = DATE_RE.sub("", value)
    for word in ("明天", "今天", "昨天", "后天"):
        value = value.replace(word, "")
    value = re.sub(r"[（(]\s*[)）]", "", value)
    value = re.sub(r"在(?=给|要|把|会)", "", value)
    value = re.sub(r"[，,、\s]{2,}", "，", value)
    value = re.sub(r"^[，,、\s]+", "", value)
    return value[:60]


async def resolve_dates(db_path, provider, today):
    """Understand changed multi-date sources once, before scheduling reminders.

    Args:
        db_path: Current memory database.
        provider: The existing conversation provider.
        today: Current local date for interpreting the source.

    Returns:
        Number of source-bound date decisions stored. No external action is sent.
    """
    import asyncio
    import time

    if provider is None:
        return 0
    with closing(_con(db_path)) as con, con:
        con.executescript(DDL)
        con.execute(
            "CREATE TABLE IF NOT EXISTS commitment_date_decisions(memory_id INTEGER PRIMARY KEY, source_text TEXT NOT NULL, due_date TEXT, checked_at REAL NOT NULL)"
        )
        rows = con.execute(
            "SELECT m.id,m.text FROM memories m LEFT JOIN commitment_date_decisions d ON d.memory_id=m.id WHERE m.status='active' AND m.category='约定' AND m.text GLOB '*20[0-9][0-9]-[0-9][0-9]-[0-9][0-9]*20[0-9][0-9]-[0-9][0-9]-[0-9][0-9]*' AND (d.memory_id IS NULL OR d.source_text!=m.text) ORDER BY m.id DESC LIMIT 24"
        ).fetchall()
    sources = {
        r["id"]: str(r["text"])
        for r in rows
        if len(DATE_RE.findall(str(r["text"]))) > 1
    }
    sources = dict(list(sources.items())[:6])
    if not sources:
        return 0
    try:
        response = await asyncio.wait_for(
            provider.text_chat(
                contexts=[],
                system_prompt='你判断约定实际履行的日期。区分说话/记录日期与约定要做事的日期。只选原文已有的YYYY-MM-DD履约日期；没有明确履约日期就返回null。只返回JSON：{"items":[{"id":数字,"due_date":"日期或null","quote":"含履约日期的原文完整片段"}]}。不推测，不把记录日期当履约日期。',
                prompt=json.dumps(
                    {"today": today, "sources": sources}, ensure_ascii=False
                ),
            ),
            timeout=25,
        )
        data = json.loads(response.completion_text)
        stored = 0
        with closing(_con(db_path)) as con, con:
            for item in data.get("items", [])[:6]:
                if (
                    not isinstance(item, dict)
                    or type(item.get("id")) is not int
                    or item["id"] not in sources
                ):
                    continue
                text = sources[item["id"]]
                due, quote = item.get("due_date"), item.get("quote")
                if due is not None and (
                    not isinstance(due, str)
                    or not DATE_RE.fullmatch(due)
                    or not _day(due.split("-"))
                    or not isinstance(quote, str)
                    or not quote.strip()
                    or quote not in text
                    or due not in quote
                ):
                    continue
                if not con.execute(
                    "SELECT 1 FROM memories WHERE id=? AND text=? AND status='active' AND category='约定'",
                    (item["id"], text),
                ).fetchone():
                    continue
                con.execute(
                    "INSERT OR REPLACE INTO commitment_date_decisions VALUES(?,?,?,?)",
                    (item["id"], text, due, time.time()),
                )
                if due:
                    con.execute(
                        "UPDATE commitments SET due_date=? WHERE memory_id=? AND state IN ('pending','mentioned')",
                        (due, item["id"]),
                    )
                stored += 1
        return stored
    except (
        TimeoutError,
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        sqlite3.Error,
    ):
        return 0


def actionable(text):
    return not re.search(r"说话方式约定|说话方式[:：]|要求.{0,12}以后说|称呼约定|表达习惯", str(text))


def completed(summary, quote, original):
    if not actionable(summary) or not quote or quote not in original:
        return False
    if re.search(r"还没|没(?:有)?(?:做|买|去|拍|发|完成)|打算|准备|假如|如果|明天再|[?？]|[「“]",original):
        return False
    if re.search(r"别的|其他的|另一[个件份]|没能|没有|没买|没完成|没做|没去|未完成|不曾|还没",quote):
        return False
    if not (_content_chunks(summary) & _content_chunks(quote)):
        return False
    return _linked(summary, quote) and (_is_done_text(quote) or bool(
        re.search(r"已经|办妥|完成|搞定|完毕|好了|到了|完了",quote)))


def sync(db_path, today):
    """把约定类记忆同步进 commitments，返回新增条数。"""
    with closing(_con(db_path)) as con, con:
        con.executescript(DDL)
        rows = con.execute(
            "SELECT id,text,importance FROM memories "
            "WHERE status='active' AND category='约定'"
        ).fetchall()
        cols = {r[1] for r in con.execute("PRAGMA table_info(memories)")}
        excluded = {r[0] for r in con.execute("SELECT id FROM memories WHERE source='style_correction'")} if "source" in cols else set()
        added = 0
        for row in rows:
            text = str(row["text"] or "")
            if row["id"] in excluded or not actionable(text) or not any(h in text for h in PROMISE_HINTS):
                continue
            due = _parse_due(text)
            if len(DATE_RE.findall(text)) > 1:
                try:
                    resolved = con.execute(
                        "SELECT due_date FROM commitment_date_decisions WHERE memory_id=? AND source_text=?",
                        (row["id"], text),
                    ).fetchone()
                except sqlite3.Error:
                    resolved = None
                due = str(resolved[0]) if resolved and resolved[0] else None
            if not due or due < today:
                # 太老的约定不追（旧账超过三天不再提）
                old = _day(due)
                if (
                    not old
                    or (datetime.date(*map(int, today.split("-"))) - old).days
                    > MAX_OVERDUE_DAYS
                ):
                    if due:
                        continue
                if not due:
                    continue
            cur = con.execute(
                "INSERT OR IGNORE INTO commitments"
                "(memory_id,due_date,summary,importance,created_at) "
                "VALUES(?,?,?,?,?)",
                (row["id"], due, _summary(text), row["importance"] or 0, 0.0),
            )
            added += int(cur.rowcount or 0)
        return added


def due_list(db_path, today, limit=2, states=("pending",)):
    """今天到期 + 近三天过期、还没消解的。"""
    day = str(today)
    marks = ",".join("?" for _ in states)
    with closing(_con(db_path)) as con, con:
        con.executescript(DDL)
        rows = con.execute(
            "SELECT * FROM commitments WHERE state IN (%s) "
            "AND due_date <= ? ORDER BY due_date DESC, importance DESC" % marks,
            tuple(states) + (day,),
        ).fetchall()
        return [dict(r) for r in rows if actionable(r["summary"])][:limit]


def bump(db_path, commitment_id, now_ts):
    with closing(_con(db_path)) as con, con:
        con.execute(
            "UPDATE commitments SET mention_count=mention_count+1, "
            "state='mentioned', last_mention_at=? WHERE id=?",
            (now_ts, commitment_id),
        )


def fulfil(db_path, commitment_id, now_ts, note="", scope=""):
    due = ""
    with closing(_con(db_path)) as con, con:
        row = con.execute(
            "SELECT due_date FROM commitments WHERE id=?", (commitment_id,)
        ).fetchone()
        due = str(row["due_date"]) if row else ""
        con.execute(
            "UPDATE commitments SET state='fulfilled', last_mention_at=? WHERE id=?",
            (now_ts, commitment_id),
        )
    if due:
        try:
            from . import commitment_feelings as _feel

            _feel.note_recovered(db_path, commitment_id, due, now_ts, scope=scope)
        except Exception:
            pass


def release(db_path, commitment_id):
    with closing(_con(db_path)) as con, con:
        con.execute(
            "UPDATE commitments SET state='released' WHERE id=?", (commitment_id,)
        )


# 「他做到了」的说话方式。宁可窄一点：漏结只是多催一次，
# 结错等于把她该记得的事划掉了。
#
# 约定不都是买东西——答应陪她、答应写点什么、答应办件事都算。
# 所以别只认"买回来了"，通用一点的"做到了 / 搞定了 / 弄完了"也要认。
DONE_WORDS = (
    # 买到、拿到
    "买回来了",
    "买回",
    "买来了",
    "买了",
    "拿到了",
    "收到了",
    "买到了",
    "拿回来了",
    "带回来了",
    "送来了",
    "给我了",
    # 做完了
    "做到了",
    "做完了",
    "弄完了",
    "搞定了",
    "办完了",
    "办好了",
    "弄好了",
    "改好了",
    "写好了",
    "准备好了",
    "安排好了",
    "收拾好了",
    "忙完了",
    "说好了",
    # 拍、发、兑现
    "拍好了",
    "发出去了",
    "兑现",
)

# 这些词到处都有，不算"对上了同一件事"
_STOP_CHUNKS = {
    "你",
    _archive_identity().get("address", ""),
    "答应",
    "给我",
    "我要",
    "然后",
    "还是",
    "以后",
    "今天",
    "明天",
    "昨天",
    "已经",
    "一个",
    "这个",
    "那个",
    "就是",
    "可以",
}


def _content_chunks(summary, size=2):
    """把摘要切成两字片段，用来和最近的话对得上号（不靠整句匹配）。"""
    text = str(summary or "")
    chunks = set()
    for index in range(0, max(0, len(text) - size + 1)):
        part = text[index : index + size]
        if (
            re.fullmatch(r"[\u4e00-\u9fff]{%d}" % size, part)
            and part not in _STOP_CHUNKS
        ):
            chunks.add(part)
    return chunks


# 约定里常见的动作词。原来只认"摘要里的两字片段"，于是只有买东西那种
# "他说'买回来了，草莓味'"能对上（蛋糕这个词被重复了）；
# 换成"答应陪你去看电影 → 看完了"就永远对不上，因为他不重复那个名词。
VERBS = (
    "买",
    "拍",
    "写",
    "修",
    "做",
    "洗",
    "收拾",
    "带",
    "陪",
    "送",
    "拿",
    "取",
    "寄",
    "订",
    "约",
    "查",
    "问",
    "找",
    "弄",
    "办",
    "改",
    "装",
    "录",
    "剪",
    "画",
    "打印",
    "整理",
    "准备",
    "腾",
    "跑",
    "学",
    "看",
    "听",
    "读",
    "换",
)


def _linked(summary, text):
    """他说"办好了"这句话，跟这条约定是不是同一件事。

    两条路认：摘要里的实词片段出现在他话里，或者同一个动作词后面跟着完成口气
    （拍好了 / 写完了 / 修好了 / 陪你去了）。原来是"动词紧挨着了/好/完"，
    于是"带你去了"这种中间隔一个字的说法还是对不上。
    """
    chunks = _content_chunks(summary)
    if chunks and any(chunk in text for chunk in chunks):
        return True
    for verb in VERBS:
        if verb not in summary:
            continue
        start = 0
        while True:
            hit = text.find(verb, start)
            if hit < 0:
                break
            window = text[hit : hit + 4]
            if any(mark in window[1:] for mark in ("了", "好", "完", "成")):
                return True
            start = hit + 1
    return False


def _is_done_text(text):
    """这句话里有没有"已经做完了"的意思。"""
    body = str(text or "")
    if any(word in body for word in DONE_WORDS):
        return True
    for verb in VERBS + ("去", "来", "到", "回"):
        for suffix in ("了", "好", "完", "成"):
            if (verb + suffix) in body:
                return True
    return False


try:
    from . import paths as _commit_paths
except ImportError:  # 单独运行脚本时
    import paths as _commit_paths

SETTLE_CONFIG = _commit_paths.PLUGIN_DATA_DIR / "commitments_config.json"


def settle_window_seconds() -> float:
    """到期后多久内的回话算兑现。面板「情绪与约定」里可改。"""
    try:
        raw = json.loads(Path(SETTLE_CONFIG).read_text(encoding="utf-8-sig"))
        hours = float(raw.get("settle_window_hours", 6))
    except Exception:  # noqa: BLE001
        return 6 * 3600.0
    return max(1.0, min(72.0, hours)) * 3600.0


def settle_if_done(db_path, texts, now_ts, window_seconds=None, scope=""):
    """Keep the legacy synchronous entry point from inferring completion from words."""
    return []


def unit_for(store, now_ts, scope=""):
    """给提示词的一行。没有到期约定就返回 None。"""
    db_path = str(getattr(store, "db_path", "") or "")
    if not db_path:
        return None
    today = datetime.datetime.fromtimestamp(now_ts).strftime("%Y-%m-%d")
    try:
        sync(db_path, today)
        rows = due_list(db_path, today)
    except sqlite3.Error:
        return None
    if not rows:
        stale_only = []
        try:
            stale_only = due_list(db_path, today, states=("mentioned",))
        except sqlite3.Error:
            stale_only = []
        if not stale_only:
            return None
        # 只剩"提过一次还没做到"的：她自己心里那点失落也得落账，
        # 不然这条路只在还有别的待办时才走得到。
        try:
            from . import commitment_feelings as _feel

            for _row in stale_only:
                _feel.note_disappointment(
                    db_path, _row["id"], _row["due_date"], now_ts, scope=scope
                )
        except Exception:
            pass
        return {
            "kind": "commitment",
            "id": stale_only[0]["id"],
            "text": "【还没兑现的约定】\n"
            + "\n".join(
                "· %s：「%s」" % (r["due_date"][5:], r["summary"]) for r in stale_only
            )
            + "\n这些已提及一次，目前没有确认兑现的记录；这不证明对方实际没做。结合原话判断，不重复催促，也不据此指定语气。",
            "_commitment_ids": [],
        }
    lines = []
    for row in rows:
        lines.append("· %s：「%s」" % (row["due_date"][5:], row["summary"]))
    text = (
        "【还没兑现的约定】\n"
        + "\n".join(lines)
        + "\n这是到期的事。可以轻轻提一次，提过了就不再追；"
        "尚未确认兑现不等于他忘了；是否提起及怎样表达，结合当前交流理解。"
    )
    # 已经提过、他还是没做到：不再提第二次，但心里要有个数。
    stale = due_list(db_path, today, limit=2, states=("mentioned",))
    if stale:
        # 提过一次还是没做到：失望落进情绪账本（同一件事只记一次）。
        try:
            from . import commitment_feelings as _feel

            for _row in stale:
                _feel.note_disappointment(
                    db_path, _row["id"], _row["due_date"], now_ts, scope=scope
                )
        except Exception:
            pass
        text += "\n（上面这些已提及一次，目前没有确认兑现的记录；这不证明对方实际没做。结合原话判断，不重复催促，也不据此指定语气。）"
    return {
        "kind": "commitment",
        "id": rows[0]["id"],
        "text": text,
        "_commitment_ids": [r["id"] for r in rows],
    }


async def assess_completion(db_path, turns, provider, *, owner, now_ts, sent_text=None):
    """Bind semantic decisions to original user evidence or accepted outgoing text.

    Args:
        db_path: Canonical memory store.
        turns: Source-identified private dialogue, retaining each speaker.
        provider: Current conversation model.
        owner: Verified account for this private session.
        now_ts: Current processing time.
        sent_text: Accepted outgoing text; when provided only mention is evaluated.

    Returns:
        IDs updated after validating evidence and unchanged pending snapshots.
    """
    if not owner or provider is None:
        return []
    cutoff = now_ts - settle_window_seconds()
    material = []
    for item in turns or []:
        stamp = float(item.get("at") or item.get("ts") or 0)
        if not cutoff <= stamp <= now_ts + 5:
            continue
        role = item.get("role") or ("assistant" if item.get("self") else "user")
        mid = str(
            item.get("message_id")
            or item.get("user_msg_id")
            or item.get("receive_id")
            or ""
        )
        speaker = str(item.get("sender_id") or item.get("user_sender_id") or "")
        if item.get("session_kind") == "group" or (role == "user" and (not mid or speaker != str(owner))):
            continue
        text = str(
            item.get("original_text", item.get("text") or item.get("user") or "")
        ).strip()
        if text:
            material.append(
                {
                    "role": role,
                    "message_id": mid,
                    "sender_id": speaker,
                    "text": text,
                    "at": stamp,
                }
            )
    if not material and sent_text is None:
        return []
    sync(db_path, datetime.datetime.fromtimestamp(now_ts).strftime("%Y-%m-%d"))
    with closing(_con(db_path)) as con, con:
        con.executescript(DDL)
        con.execute(
            "CREATE TABLE IF NOT EXISTS commitment_evidence(id INTEGER PRIMARY KEY,commitment_id INTEGER,kind TEXT,at REAL,message_id TEXT,quote TEXT,payload TEXT)"
        )
        rows = con.execute(
            "SELECT * FROM commitments WHERE state IN ('pending','mentioned') ORDER BY due_date,id LIMIT 20"
        ).fetchall()
    rows = [r for r in rows if actionable(r["summary"])]
    snapshots = {r["id"]: dict(r) for r in rows}
    if not snapshots:
        return []
    instruction = (
        "核对这些具体约定是否已经兑现。逐条理解同一件事是否实际完成，区分否定、计划、假设、引用和已经完成；"
        "前文可解释省略指代，但不能把另一件事的完成拼过来。只承认本人真实用户消息报告的完成，不能用她自己的话作完成证据。"
        '拿不准就不选。输出 JSON：{"items":[{"id":数字,"message_id":用户消息ID,"quote":该消息中的完整完成原话}]}。'
        if sent_text is None
        else "核对已经成功发出的回复中，是否确实向对方提及了哪一件待兑现约定。理解指代，不靠关键词重合。"
        '材料里有约定不算提过；含糊或不相关不选。只输出 JSON：{"items":[{"id":数字,"quote":已发回复中的对应原话}]}。'
    )
    request = {
        "约定": [
            {"id": r["id"], "text": r["summary"], "due_date": r["due_date"]}
            for r in rows
        ],
        "对话": material,
    }
    if sent_text is not None:
        if not str(sent_text).strip():
            return []
        request["已成功发出"] = sent_text
    try:
        import asyncio

        response = await asyncio.wait_for(
            provider.text_chat(
                system_prompt=instruction,
                prompt=json.dumps(request, ensure_ascii=False),
                contexts=[],
            ),
            timeout=15,
        )
        raw = str(getattr(response, "completion_text", "") or "")
        result = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", raw))
    except Exception:
        return []
    if not isinstance(result, dict) or not isinstance(result.get("items"), list):
        return []
    changed = []
    with closing(_con(db_path)) as con, con:
        for item in result["items"]:
            if (
                not isinstance(item, dict)
                or type(item.get("id")) is not int
                or item["id"] not in snapshots
            ):
                continue
            row = snapshots[item["id"]]
            quote = item.get("quote")
            if not isinstance(quote, str) or not quote.strip():
                continue
            if sent_text is None:
                matches = [
                    t
                    for t in material
                    if t["role"] == "user"
                    and t["message_id"] == str(item.get("message_id") or "")
                    and quote in t["text"]
                ]
                if len(matches) != 1:
                    continue
                source = matches[0]
                if not completed(row["summary"], quote, source["text"]):
                    continue
                new_state = "fulfilled"
                kind = "completion"
            else:
                if quote not in sent_text or row["state"] != "pending":
                    continue
                source = {"message_id": "", "text": sent_text}
                new_state = "mentioned"
                kind = "mention"
            update = con.execute(
                "UPDATE commitments SET state=?,last_mention_at=?,mention_count=mention_count+? WHERE id=? AND state=? AND summary=? AND due_date=?",
                (
                    new_state,
                    now_ts,
                    int(kind == "mention"),
                    row["id"],
                    row["state"],
                    row["summary"],
                    row["due_date"],
                ),
            )
            if update.rowcount:
                con.execute(
                    "INSERT INTO commitment_evidence(commitment_id,kind,at,message_id,quote,payload) VALUES(?,?,?,?,?,?)",
                    (
                        row["id"],
                        kind,
                        now_ts,
                        source["message_id"],
                        quote,
                        json.dumps(source, ensure_ascii=False),
                    ),
                )
                changed.append(row["id"])
    if sent_text is None:
        try:
            from . import commitment_feelings

            for mid in changed:
                commitment_feelings.note_recovered(
                    db_path, mid, snapshots[mid]["due_date"], now_ts
                )
        except (ImportError, OSError, ValueError, sqlite3.Error):
            pass
    return changed
