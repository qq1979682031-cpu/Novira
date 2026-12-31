"""Summarize recent conversation patterns separately for each speaker and platform."""

from __future__ import annotations
try:
    from .identity_who import archive_identity as _archive_identity
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import archive_identity as _archive_identity
    from identity_who import owner_id as _owner_id

import datetime
import re
import sqlite3
from collections import Counter
from contextlib import closing

WINDOW_DAYS = 3
MIN_HITS = 3
SLOT_LIMIT = 180

DDL = """
CREATE TABLE IF NOT EXISTS profile_facts (
    subject_key TEXT NOT NULL,
    slot TEXT NOT NULL,
    value TEXT NOT NULL,
    evidence TEXT DEFAULT '',
    confidence REAL DEFAULT 0,
    updated_at REAL DEFAULT 0,
    manual INTEGER DEFAULT 0,
    PRIMARY KEY(subject_key, slot)
);
CREATE TABLE IF NOT EXISTS profile_blocked (
    subject_key TEXT PRIMARY KEY,
    at REAL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS profile_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_key TEXT, slot TEXT,
    old_value TEXT, new_value TEXT,
    reason TEXT, at REAL
);
"""

STOP = set(
    "的了是在我你他她它们这那就都也很还又不没和跟把被给让对说吗呢吧啊呀哦嗯"
    "什么怎么这个那个一下一个可以不是没有自己现在时候知道觉得"
)
HOUR_BANDS = ((0, 6, "凌晨"), (6, 12, "上午"), (12, 18, "下午"), (18, 24, "晚上"))

# 称呼、泛词不算口头禅：它们说明不了"他怎么说话"。
ADDRESS = set()


def _address_words() -> set:
    """哪些词算"叫她"：从人设卡取她怎么称呼主人。"""
    global ADDRESS
    if not ADDRESS:
        try:
            import identity_who as _w

            ADDRESS = set(_w.owner_names()) | {"你"}
        except Exception:  # noqa: BLE001
            ADDRESS = {"你"}
    return ADDRESS


def _con(db):
    con = sqlite3.connect(db, timeout=10)
    con.row_factory = sqlite3.Row
    return con


# 平台名在不同入口叫得不一样：AstrBot 事件里是 aiocqhttp，别处是 qq。
# 不归一化的话，同一个人会裂成两张画像卡（真实发生过：129 条 和 115 条两张）。
PLATFORM_ALIAS = {
    "aiocqhttp": "qq",
    "onebot": "qq",
    "onebot11": "qq",
    "qq": "qq",
}


def subject_key(platform, sender_id):
    name = str(platform or "qq").strip().lower()
    name = PLATFORM_ALIAS.get(name, name) or "qq"
    return "%s:%s" % (name, str(sender_id or "").strip())


def _band(hour):
    for lo, hi, name in HOUR_BANDS:
        if lo <= hour < hi:
            return name
    return "深夜"


def _ts_of(raw):
    """真实库里的 occurred_at 是 ISO 文本（带时区），测试里是数字，两种都要认。"""
    if isinstance(raw, (int, float)):
        return float(raw)
    value = str(raw or "").strip()
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M"):
        try:
            parsed = datetime.datetime.strptime(value, fmt)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=datetime.timezone.utc)
            return parsed.timestamp()
        except ValueError:
            continue
    return None


def _recent_user_messages(db, session_id, since):
    with closing(_con(db)) as con:
        try:
            rows = con.execute(
                "SELECT text, occurred_at FROM source_events "
                "WHERE session_id=? AND status IN ('ok','complete')",
                (str(session_id),),
            ).fetchall()
        except sqlite3.Error:
            return []
    out = []
    for row in rows:
        ts = _ts_of(row["occurred_at"])
        if ts is not None and ts >= since:
            out.append({"text": row["text"], "occurred_at": ts})
    out.sort(key=lambda x: x["occurred_at"])
    return out


def learn_schedule(db, session_id, now_ts):
    """作息：最近三天他几点最常出现，以及几点说睡。"""
    since = now_ts - WINDOW_DAYS * 86400
    rows = _recent_user_messages(db, session_id, since)
    if len(rows) < MIN_HITS:
        return None
    counter = Counter()
    for row in rows:
        try:
            hour = datetime.datetime.fromtimestamp(row["occurred_at"]).hour
        except (TypeError, ValueError, OSError):
            continue
        counter[_band(hour)] += 1
    if not counter:
        return None
    band, n = counter.most_common(1)[0]
    if n < MIN_HITS:
        return None
    return {
        "value": "最近三天主要在%s说话（%d 条）" % (band, n),
        "evidence": "最近三天共 %d 条消息，%s 占 %d 条" % (len(rows), band, n),
        "confidence": min(1.0, n / 10.0),
    }


def learn_catchphrase(db, session_id, now_ts):
    """口头禅：最近三天他说得最多的短词（≥3 次）。"""
    since = now_ts - WINDOW_DAYS * 86400
    rows = _recent_user_messages(db, session_id, since)
    if len(rows) < MIN_HITS:
        return None
    counter = Counter()
    for row in rows:
        text = str(row["text"] or "")
        for tok in re.findall(r"[\u4e00-\u9fa5]{1,3}|[a-zA-Z]{2,6}", text):
            if tok in STOP or tok.lower() in ADDRESS:
                continue
            counter[tok] += 1
    hits = [(w, n) for w, n in counter.most_common(12) if n >= MIN_HITS]
    if not hits:
        return None
    words = [w for w, _ in hits[:3]]
    return {
        "value": "常说的词：" + "、".join(words),
        "evidence": "最近三天：" + "、".join("%s×%d" % (w, n) for w, n in hits[:3]),
        "confidence": min(1.0, hits[0][1] / 8.0),
    }


def _clip_clause(text, limit=30):
    """把一句话截到 limit 以内，但只切在标点上。

    硬切 text[:26] 会切出"…玩游戏，有"这种残字；
    这里去掉日期前缀，再找最后一个标点收尾。
    """
    value = re.sub(r"\s+", "", str(text or ""))
    value = re.sub(r"\d{4}-\d{2}-\d{2}", "", value).strip()
    alias = _archive_identity().get("address")
    names = "你|" + re.escape(alias) if alias else "你"
    value = re.sub(r"^(" + names + r")(在|说|让|要求)?", "", value).strip()
    if len(value) <= limit:
        return value
    cut = value[:limit]
    for mark in ("，", "。", "；", "！", "？", "、"):
        pos = cut.rfind(mark)
        if pos >= limit // 2:
            return cut[:pos].rstrip("，。；！？、")
    return cut.rstrip("，。；！？、")


def learn_taboo(db, session_id, now_ts):
    """雷点：最近三天的底线类记忆，最多两条。"""
    with closing(_con(db)) as con:
        try:
            rows = con.execute(
                "SELECT id,text FROM memories WHERE status='active' "
                "AND category='底线' AND created_at>=? AND (subject_id IS NULL OR subject_id='' OR subject_id=?) "
                "ORDER BY id DESC LIMIT 2",
                (datetime.datetime.fromtimestamp(now_ts-3*86400).strftime("%Y-%m-%d %H:%M"),str(session_id)),
            ).fetchall()
        except sqlite3.Error:
            return None
    if not rows:
        return None
    parts = []
    for row in rows:
        clause = _clip_clause(row["text"]).rstrip("，。；！？、")
        if clause and clause not in parts:
            parts.append(clause)
    if not parts:
        return None
    return {
        "value": "；".join(parts)[:SLOT_LIMIT],
        "evidence": "依据记忆 #" + "、#".join(str(r["id"]) for r in rows),
        "confidence": 0.8,
    }


BUSY_WORDS = ("在忙", "上班", "加班", "工作", "开会", "出门", "在弄", "在写",
              "在改", "在带", "在路上", "在吃饭", "在睡", "出差")


def learn_busy(db, session_id, now_ts):
    """在忙什么：只取"他"的事，而且必须真的提到在做什么。宁缺毋滥。"""
    since = (now_ts - 2 * 86400)
    stamp = datetime.datetime.fromtimestamp(since).strftime("%Y-%m-%d")
    with closing(_con(db)) as con:
        try:
            rows = con.execute(
                "SELECT id,text FROM memories WHERE status='active' "
                "AND category IN ('事件','自我') AND substr(created_at,1,10)>=? "
                "ORDER BY id DESC LIMIT 20",
                (stamp,),
            ).fetchall()
        except sqlite3.Error:
            return None
    for row in rows:
        text = re.sub(r"\s+", "", str(row["text"] or ""))
        if "你" not in text:
            continue
        if not any(w in text for w in BUSY_WORDS):
            continue
        return {
            "value": text[:44],
            "evidence": "依据记忆 #%s" % row["id"],
            "confidence": 0.6,
        }
    return None


def learn_style(db, session_id, now_ts):
    """喜欢她怎么说话：从底线/约定/相处里找带"说、叫、别"的那条。"""
    with closing(_con(db)) as con:
        try:
            rows = con.execute(
                "SELECT id,text FROM memories WHERE status='active' "
                "AND category IN ('底线','约定','相处','喜好') AND source='style_correction' "
                "AND (subject_id IS NULL OR subject_id='' OR subject_id=?) "
                "AND (text LIKE '%说话%' OR text LIKE '%语气%' "
                "OR text LIKE '%称呼%' OR text LIKE '%怎么叫%' "
                "OR text LIKE '%别用%' OR text LIKE '%不要用%') "
                "ORDER BY id DESC LIMIT 10", (str(session_id),)
            ).fetchall()
        except sqlite3.Error:
            return None
    for row in rows:
        text = re.sub(r"\s+", "", str(row["text"] or ""))
        if not re.search("以后|每次|今后|平时|一直|长期",text):
            continue
        return {
            "value": text[:46],
            "evidence": "依据记忆 #%s" % row["id"],
            "confidence": 0.7,
        }
    return None


def refresh(db, key, session_id, now_ts, manual_slots=()):
    """重算画像。手工改过的槽位不动。"""
    if is_blocked(db, key):
        return {}
    results = {}
    # 只有"这个人自己的证据"（作息 / 口头禅）存在，才继续补其它槽位。
    # 否则换个人来也会被安上同一份雷点与喜好——那就成了认错人。
    for slot, fn in (("作息", learn_schedule), ("口头禅", learn_catchphrase)):
        got = fn(db, session_id, now_ts)
        if got:
            results[slot] = got
    if not results:
        return {}
    if str(key) == _owner_key():
        for slot, fn in (("在忙什么", learn_busy), ("喜欢她怎么说", learn_style)):
            got = fn(db, session_id, now_ts)
            if got:
                results[slot] = got
        # 雷点是从记忆里取的通则，不是"他自己"的证据；没有个人证据就不写，
        # 否则换个人来也会被安上同一份雷点——那就成了"认错人"。
        if results:
            got = learn_taboo(db, session_id, now_ts)
            if got:
                results["雷点"] = got
    with closing(_con(db)) as con, con:
        con.executescript(DDL)
        for slot, got in results.items():
            old = con.execute(
                "SELECT value, manual FROM profile_facts WHERE subject_key=? AND slot=?",
                (key, slot),
            ).fetchone()
            if old and (old["manual"] or old["value"] == got["value"]):
                continue
            con.execute(
                "INSERT INTO profile_facts"
                "(subject_key,slot,value,evidence,confidence,updated_at,manual) "
                "VALUES(?,?,?,?,?,?,0) ON CONFLICT(subject_key,slot) DO UPDATE SET "
                "value=excluded.value, evidence=excluded.evidence, "
                "confidence=excluded.confidence, updated_at=excluded.updated_at",
                (key, slot, got["value"], got["evidence"], got["confidence"], now_ts),
            )
            if old:
                con.execute(
                    "INSERT INTO profile_history"
                    "(subject_key,slot,old_value,new_value,reason,at) VALUES(?,?,?,?,?,?)",
                    (key, slot, old["value"], got["value"], "自动整理", now_ts),
                )
    return results


def _conf() -> dict:
    """插件配置（读不到就当空）。熟悉度门槛和主人号都从这儿来。"""
    try:
        import json as _json
        from pathlib import Path as _P

        return _json.loads(
            (_P(str(__import__("paths").PLUGIN_CONFIG))).read_text(
                encoding="utf-8-sig"
            )
        )
    except Exception:
        return {}


def _num(key: str, default: int) -> int:
    try:
        value = int(_conf().get(key, default))
        return max(0, value)
    except (TypeError, ValueError):
        return default


def _owner_key() -> str:
    """配置里的主人是谁。读不到就按本机那位的号。"""
    try:
        import json as _json
        from pathlib import Path as _P

        cfg = _json.loads(
            (_P(str(__import__("paths").PLUGIN_CONFIG))).read_text(
                encoding="utf-8-sig"
            )
        )
        oid = str(cfg.get("owner_id") or "").strip()
        if oid:
            return "qq:" + oid
    except Exception:
        pass
    return "qq:" + _owner_id()


def familiarity(db, key):
    """这个人跟我们熟到什么程度：靠他自己的记忆条数和相处天数算，0-5 档。

    主人直接满档：他是你，是她从第一天起就认得的人——
    熟悉度量的是"她多熟这个人"，不是"存了多少条记录"。
    别人按长期相处的量级往上爬：15/60/150/300/800 条，且天数也要够。
    """
    if _conf().get("owner_always_close", True) is not False and str(key) == _owner_key():
        with closing(_con(db)) as con:
            try:
                total = con.execute(
                    "SELECT COUNT(*) FROM memories WHERE status='active' AND subject_id=?",
                    (key,),
                ).fetchone()[0]
                days = con.execute(
                    "SELECT COUNT(DISTINCT substr(created_at,1,10)) FROM memories "
                    "WHERE status='active' AND subject_id=? "
                    "AND created_at >= date('now','localtime','-30 day')",
                    (key,),
                ).fetchone()[0]
            except sqlite3.Error:
                total, days = 0, 0
        return {"stage": 5, "evidence": int(total or 0), "days": int(days or 0)}
    with closing(_con(db)) as con:
        try:
            total = con.execute(
                "SELECT COUNT(*) FROM memories WHERE status='active' AND subject_id=?",
                (key,),
            ).fetchone()[0]
            days = con.execute(
                "SELECT COUNT(DISTINCT substr(created_at,1,10)) FROM memories "
                "WHERE status='active' AND subject_id=? "
                "AND created_at >= date('now','localtime','-30 day')",
                (key,),
            ).fetchone()[0]
        except sqlite3.Error:
            return {"stage": 0, "evidence": 0, "days": 0}
    total, days = int(total or 0), int(days or 0)
    # (条数门槛, 至少相处天数, 档位)——都可在设置里改
    ladder = (
        (_num("fam_total_5", 800), _num("fam_days_5", 21), 5),
        (_num("fam_total_4", 300), _num("fam_days_4", 10), 4),
        (_num("fam_total_3", 150), _num("fam_days_3", 7), 3),
        (_num("fam_total_2", 60), _num("fam_days_2", 3), 2),
        (_num("fam_total_1", 15), _num("fam_days_1", 1), 1),
    )
    stage = 0
    for need_total, need_days, level in ladder:
        if total >= need_total and days >= need_days:
            stage = level
            break
    return {"stage": stage, "evidence": total, "days": days}


def facts(db, key):
    with closing(_con(db)) as con:
        try:
            rows = con.execute(
                "SELECT slot,value,evidence,manual FROM profile_facts "
                "WHERE subject_key=? ORDER BY updated_at DESC",
                (key,),
            ).fetchall()
        except sqlite3.Error:
            return []
    return [dict(r) for r in rows]


def set_manual(db, key, slot, value, now_ts, reason="你改的"):
    with closing(_con(db)) as con, con:
        con.executescript(DDL)
        old = con.execute(
            "SELECT value FROM profile_facts WHERE subject_key=? AND slot=?", (key, slot)
        ).fetchone()
        con.execute(
            "INSERT INTO profile_facts"
            "(subject_key,slot,value,evidence,confidence,updated_at,manual) "
            "VALUES(?,?,?,?,?,?,1) ON CONFLICT(subject_key,slot) DO UPDATE SET "
            "value=excluded.value, manual=1, updated_at=excluded.updated_at",
            (key, slot, value, reason, 1.0, now_ts),
        )
        con.execute(
            "INSERT INTO profile_history"
            "(subject_key,slot,old_value,new_value,reason,at) VALUES(?,?,?,?,?,?)",
            (key, slot, (old["value"] if old else ""), value, reason, now_ts),
        )


def is_blocked(db, key):
    with closing(_con(db)) as con:
        try:
            return bool(
                con.execute(
                    "SELECT 1 FROM profile_blocked WHERE subject_key=?", (key,)
                ).fetchone()
            )
        except sqlite3.Error:
            return False


def forget(db, key, now_ts=0.0):
    """删画像 = 拉黑：全部硬删除，并留墓碑，防止被转述重建。"""
    with closing(_con(db)) as con, con:
        con.executescript(DDL)
        con.execute("DELETE FROM profile_facts WHERE subject_key=?", (key,))
        con.execute(
            "INSERT OR REPLACE INTO profile_blocked(subject_key,at) VALUES(?,?)",
            (key, now_ts),
        )
        con.execute(
            "INSERT INTO profile_history(subject_key,slot,old_value,new_value,reason,at) "
            "VALUES(?,?,?,?,?,?)",
            (key, "", "", "", "硬删除（拉黑）", 0),
        )


def ensure_person(db, key, name="", now_ts=0.0) -> None:
    """保证这个人在画像里有一张卡。

    群里第一次见的人也要落一张——不然她在群里遇到陌生人，
    手里只有"你"这一个身份可套，就会把谁都当成你。
    """
    if not db or not key:
        return
    try:
        with closing(_con(db)) as con, con:
            con.executescript(DDL)
            row = con.execute(
                "SELECT 1 FROM profile_facts WHERE subject_key=? LIMIT 1", (key,)
            ).fetchone()
            if row:
                return
            con.execute(
                "INSERT INTO profile_facts"
                "(subject_key,slot,value,evidence,confidence,updated_at,manual) "
                "VALUES(?,?,?,?,?,?,1)",
                (
                    str(key),
                    "备注",
                    ("群里认识：" + str(name)[:20]) if name else "群里见过，还不了解",
                    "群里第一次说话",
                    0.3,
                    float(now_ts or 0),
                ),
            )
    except sqlite3.Error:
        pass


def unit_for(store, platform, sender_id, now_ts):
    """给提示词的一段画像。说话人对不上就不带。"""
    db = str(getattr(store, "db_path", "") or "")
    if not db or not sender_id:
        return None
    key = subject_key(platform, sender_id)
    if is_blocked(db, key):
        return None
    try:
        fresh = refresh(db, key, sender_id, now_ts)
        rows = [r for r in facts(db, key) if r.get("manual") or r["slot"] not in
                ("在忙什么","喜欢她怎么说","雷点") or r["slot"] in fresh]
    except sqlite3.Error:
        return None
    if not rows:
        return None
    # A remembered arrangement is not an observation of the current activity.
    rows = [
        {
            **row,
            "display_slot": (
                "曾提过的忙碌安排（按原时间理解，不代表此刻）"
                if row["slot"] == "在忙什么" and not row.get("manual")
                else row["slot"]
            ),
        }
        for row in rows
    ]
    lines = [f"· {row['display_slot']}：{row['value']}" for row in rows]
    return {
        "kind": "profile",
        "id": key,
        "text": "【我对这个人的印象（最近）】\n" + "\n".join(lines),
        "profile_rows": rows,
    }
