import json

try:
    from .identity_who import archive_identity as _archive_identity
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import archive_identity as _archive_identity
    from identity_who import owner_id as _owner_id
import hashlib
import math
import os
import re
import sqlite3
from datetime import datetime, timedelta

try:
    import httpx
except ImportError:  # pragma: no cover
    from .soft_deps import Missing as _Missing

    httpx = _Missing("httpx")

try:
    from . import forgetting
except ImportError:
    import forgetting

# 类别 → 渲染用的 kind。名字必须跟库里 category 对得上，
# 以前「自我」落进 fact、「偏好」和「喜好」并存，都是这里没对齐。
KIND_MAP = {
    "身份": "fact",
    "自我": "self",
    "习惯": "habit",
    "关系": "relation",
    "约定": "promise",
    "喜好": "pref",
    "相处": "manner",
    "疼爱": "affection",
    "事件": "event",
    "里程碑": "event",
    "底线": "boundary",
    "情绪": "emotion",
    "其他": "fact",
}

# 模型偶尔会自己造近义词（「偏好」「边界」），写入前统一成库里的正式名。
CATEGORY_ALIAS = {
    "想要": "愿望",
    "心愿": "愿望",
    "偏好": "喜好",
    "边界": "底线",
    "承诺": "约定",
    "事实": "其他",
}


def normalize_category(value):
    """把模型给的类别名收敛到正式的那几个。"""
    name = str(value or "").strip()
    if not name:
        return "其他"
    return CATEGORY_ALIAS.get(name, name)


def _fallback_visibility(category) -> str:
    """模型没给隐私等级时按类别兜底。

    secret：只有两个人知道的（关系/疼爱/相处/约定/底线）
    public：别人听了也无妨的（事实/事件/喜好/习惯/其他）
    其余：private
    """
    name = str(category or "")
    if name in ("关系", "疼爱", "相处", "约定", "底线"):
        return "secret"
    if name in ("事实", "事件", "喜好", "习惯", "其他"):
        return "public"
    return "private"


_MEANING_SAME_ERROR = ""


_DEDUPE_LOG = ""


def _example_name() -> str:
    """示例句里用她的名字（从人设卡取，取不到用「她」）。"""
    try:
        try:
            from . import identity_who
        except ImportError:
            import identity_who  # type: ignore[no-redef]

        name = str(identity_who.self_name() or "").strip()
        return name or "她"
    except Exception:  # noqa: BLE001
        return "她"


RULE = (
    "判断两句话是不是在讲同一条规矩 / 同一件事实的另一种说法。\n"
    "换了说法、多了细节、少了修饰，都算同一条——细节在合并时会补上，不会丢。\n"
    "只有讲的是不同的事（不同的人、不同的事、不同的场景），才算两条。\n\n"
    "例子：\n"
    "A：他要求我别把他当外人，夸他的时候不用道谢。\n"
    "B：你说过不喜欢我因为生疏说谢谢，别把他当外人。\n"
    "→ true（同一条）\n\n"
    f"A：你要求{_example_name()}不要用「有点沉」这个词。\n"
    f"B：你要求{_example_name()}不要用「稳住」这个词。\n"
    "→ true（同一条规矩，不同的词，合并时两个词都会留下）\n\n"
    "A：他喜欢喝冰镇罐装可乐。\n"
    "B：他讨厌别人在他面前提工作。\n"
    "→ false（两件事）\n\n"
    "A：你在11月8号说自己是夜猫子。\n"
    "B：你在11月18号说每天都这个点睡。\n"
    "→ false（不同的事）"
)


def _meaning_same(a: str, b: str) -> bool:
    """两句是不是同一条规矩/同一件事实：让模型读意思，不靠相似度数字。"""
    global _MEANING_SAME_ERROR
    a = str(a or "").strip()
    b = str(b or "").strip()
    if not a or not b:
        return False
    try:
        import json as _json
        if __package__:
            from . import model_http
        else:
            import model_http

        prompt = (RULE + '\n\n只输出 JSON：{"same": true 或 false}\n\nA：%s\nB：%s') % (
            a[:220],
            b[:220],
        )
        result = model_http.in_worker(model_http.completion, prompt, timeout=25)
        data = _json.loads(result["choices"][0]["message"]["content"])
        _MEANING_SAME_ERROR = "same=" + str(data.get("same"))
        return bool(data.get("same"))
    except Exception as exc:  # noqa: BLE001
        _MEANING_SAME_ERROR = "%s: %s" % (type(exc).__name__, str(exc)[:160])
        return False


def dedupe_on() -> bool:
    try:
        import json as _json
        from pathlib import Path as _P

        import paths as _paths

        data = _json.loads(
            (_P(_paths.PLUGIN_DATA_DIR) / "memory_dedupe.json").read_text(
                encoding="utf-8-sig"
            )
        )
        return bool(data.get("enabled", True))
    except Exception:
        return True


def dedupe_threshold() -> float:
    try:
        import json as _json
        from pathlib import Path as _P

        import paths as _paths

        data = _json.loads(
            (_P(_paths.PLUGIN_DATA_DIR) / "memory_dedupe.json").read_text(
                encoding="utf-8-sig"
            )
        )
        return float(data.get("threshold", 0.90))
    except Exception:
        return 0.90


def semantic_url() -> str:
    try:
        import json as _json
        from pathlib import Path as _P

        import paths as _paths

        data = _json.loads(
            (_P(_paths.PLUGIN_DATA_DIR) / "memory_dedupe.json").read_text(
                encoding="utf-8-sig"
            )
        )
        return str(data.get("semantic_url") or "http://127.0.0.1:6193")
    except Exception:
        return "http://127.0.0.1:6193"


def _default_eval(category: str, source: str, text: str) -> dict:
    """没拿到评估时的默认值：先让它能用，评估回来再升级。"""
    slow = str(category or "") in (
        "性格",
        "关系",
        "约定",
        "偏好",
        "identity",
        "self",
        "身份",
    )
    retention = "slow" if slow else "fast"
    src = str(source or "")
    if src in ("manual", "user_explicit", "explicit"):
        source_type = "explicit"
    elif src in ("auto", "extract", "intake"):
        source_type = "inferred"
    else:
        source_type = "observed"
    return {
        "retention": retention,
        "state": "active",
        "reason": "写入默认可用，评估尚未参与",
        "always_inject": bool(slow),
        "source_type": source_type,
        "confidence": 0.8,
        "evidence": str(text or "")[:80],
        "wake_cues": [],
        "direction": {},
        "relation_type": "none",
        "relation_id": None,
        "relation_detail": "",
        "valid_until": None,
        "window_days": 365 if slow else 30,
        "basis": "created_at",
        "evidence_check": None,
        "dir_mode": None,
    }


class MemoryStore:
    def __init__(self, db_path: str, legacy_db: str = ""):
        self.db_path = db_path
        self.legacy_db = legacy_db
        self.eval_enabled = True
        self.last_semantic_status = "unused"
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._init()

    def _conn(self):
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        return con

    def _init(self):
        con = self._conn()
        try:
            # Readers must not stall behind a short write transaction.
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA busy_timeout=10000")
        except sqlite3.Error:
            pass
        cur = con.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                category TEXT DEFAULT '其他',
                tags TEXT DEFAULT '[]',
                importance REAL DEFAULT 0.6,
                emotion REAL DEFAULT 0.0,
                confidence REAL DEFAULT 0.8,
                source TEXT DEFAULT '',
                created_at TEXT DEFAULT '',
                last_hit_at TEXT DEFAULT '',
                hit_count INTEGER DEFAULT 0,
                protected INTEGER DEFAULT 0,
                status TEXT DEFAULT 'active',
                supersedes INTEGER DEFAULT NULL
            );
            CREATE TABLE IF NOT EXISTS pending (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                category TEXT DEFAULT '其他',
                tags TEXT DEFAULT '[]',
                importance REAL DEFAULT 0.6,
                confidence REAL DEFAULT 0.5,
                reason TEXT DEFAULT '',
                created_at TEXT DEFAULT '',
                keep INTEGER DEFAULT 1,
                payload TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS associations (
                a_id INTEGER NOT NULL,
                b_id INTEGER NOT NULL,
                weight REAL DEFAULT 0.5,
                kind TEXT DEFAULT 'related',
                reason TEXT DEFAULT '',
                PRIMARY KEY (a_id, b_id)
            );
            CREATE TABLE IF NOT EXISTS diary (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                time TEXT DEFAULT '',
                text TEXT NOT NULL,
                mood TEXT DEFAULT '',
                tags TEXT DEFAULT '[]',
                created_at TEXT DEFAULT '',
                source TEXT DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_diary_date ON diary(date);
            CREATE TABLE IF NOT EXISTS memory_eval (
                memory_id INTEGER PRIMARY KEY,
                retention TEXT DEFAULT NULL,
                always_inject INTEGER DEFAULT NULL,
                expires_at TEXT DEFAULT NULL,
                basis TEXT DEFAULT NULL,
                window_days INTEGER DEFAULT NULL,
                state TEXT DEFAULT 'active',
                source_type TEXT DEFAULT NULL,
                confidence REAL DEFAULT NULL,
                wake_cues TEXT DEFAULT '[]',
                dir_subject TEXT DEFAULT NULL,
                dir_object TEXT DEFAULT NULL,
                dir_action TEXT DEFAULT NULL,
                dir_mode TEXT DEFAULT NULL,
                review_reason TEXT DEFAULT NULL,
                evidence TEXT DEFAULT NULL,
                relation_type TEXT DEFAULT NULL,
                relation_id INTEGER DEFAULT NULL,
                relation_detail TEXT DEFAULT NULL,
                created_at TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS memory_fact_revisions (
                new_id INTEGER PRIMARY KEY,
                old_id INTEGER NOT NULL UNIQUE,
                domain TEXT NOT NULL,
                scope TEXT NOT NULL,
                topic_anchor TEXT NOT NULL,
                effective_at TEXT NOT NULL,
                source_json TEXT NOT NULL,
                old_snapshot TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                memory_id INTEGER,
                event TEXT,
                at TEXT,
                detail TEXT
            );
            CREATE TABLE IF NOT EXISTS cleanup_source_map (
                source_id INTEGER PRIMARY KEY,
                canonical_id INTEGER NOT NULL,
                group_id INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_evidence_check (
                memory_id INTEGER PRIMARY KEY,
                details TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_retention_policy (
                memory_id INTEGER PRIMARY KEY,
                kind TEXT NOT NULL,
                evaluation TEXT NOT NULL,
                confirmed_at TEXT DEFAULT '',
                history_until TEXT DEFAULT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_repeat_evidence (
                canonical_id INTEGER NOT NULL,
                platform TEXT NOT NULL,
                session_id TEXT NOT NULL,
                message_id TEXT NOT NULL,
                sender_id TEXT DEFAULT '',
                occurred_at TEXT DEFAULT '',
                quote TEXT DEFAULT '',
                relation TEXT DEFAULT 'same_fact',
                eligible INTEGER DEFAULT 1,
                created_at TEXT DEFAULT '',
                PRIMARY KEY (canonical_id, platform, session_id, message_id)
            );
            CREATE TABLE IF NOT EXISTS memory_repeat_stats (
                canonical_id INTEGER PRIMARY KEY,
                base_importance REAL DEFAULT 0.6,
                confirmed_count INTEGER DEFAULT 0,
                repeat_boost REAL DEFAULT 0.0,
                effective_importance REAL DEFAULT 0.6,
                updated_at TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS memory_split_containers (
                source_id INTEGER PRIMARY KEY,
                created_at TEXT,
                source_hash TEXT,
                source_eval_snapshot TEXT
            );
            CREATE TABLE IF NOT EXISTS memory_invalid_candidates (
                memory_id INTEGER PRIMARY KEY,
                text TEXT NOT NULL,
                category TEXT,
                original_eval TEXT NOT NULL,
                evidence TEXT,
                evidence_check TEXT,
                failure_reason TEXT,
                created_at TEXT
            );
            CREATE TABLE IF NOT EXISTS memory_fragments (
                fragment_id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id INTEGER NOT NULL,
                fragment_key TEXT NOT NULL,
                text TEXT NOT NULL,
                category TEXT,
                tags TEXT,
                importance REAL,
                source_quote TEXT,
                source_start INTEGER,
                source_end INTEGER,
                draft_eval TEXT,
                evidence_check TEXT,
                state TEXT NOT NULL DEFAULT 'draft',
                child_id INTEGER,
                review_reason TEXT,
                source_hash TEXT,
                source_eval_snapshot TEXT,
                created_at TEXT,
                updated_at TEXT,
                UNIQUE(source_id, fragment_key)
            );
            CREATE TABLE IF NOT EXISTS behavior_shadow_log (
                id INTEGER PRIMARY KEY,
                phase TEXT NOT NULL,
                owner TEXT,
                scope TEXT,
                request_key TEXT DEFAULT '',
                refs TEXT DEFAULT '',
                payload TEXT,
                at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS qzone_seen (
                key TEXT PRIMARY KEY, platform TEXT, account TEXT, author TEXT,
                fid TEXT, text_sha256 TEXT, version TEXT, state TEXT,
                first_seen_at TEXT, last_seen_at TEXT, detail TEXT
            );
            CREATE TABLE IF NOT EXISTS memory_group_members (
                group_key TEXT NOT NULL,
                memory_id INTEGER NOT NULL,
                is_primary INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                PRIMARY KEY(group_key, memory_id)
            );
            -- 头像库。字段以 abilities/avatar_pool.py 里那批 SQL 为准，别处没有第二份定义。
            CREATE TABLE IF NOT EXISTS qq_avatar_pool (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                persona_id TEXT NOT NULL DEFAULT '',
                path TEXT NOT NULL DEFAULT '',
                sha1 TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'user_upload',
                trusted INTEGER NOT NULL DEFAULT 1,
                added_by TEXT DEFAULT '',
                added_at INTEGER NOT NULL DEFAULT 0,
                last_used_at INTEGER NOT NULL DEFAULT 0,
                use_count INTEGER NOT NULL DEFAULT 0,
                tags TEXT NOT NULL DEFAULT '[]',
                note TEXT DEFAULT ''
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_avatar_persona_sha
                ON qq_avatar_pool(persona_id, sha1);
            CREATE INDEX IF NOT EXISTS idx_avatar_persona_trusted
                ON qq_avatar_pool(persona_id, trusted);
            """
        )
        try:
            cur.execute("ALTER TABLE associations ADD COLUMN reason TEXT DEFAULT ''")
        except sqlite3.OperationalError:
            pass
        try:
            cur.execute("ALTER TABLE pending ADD COLUMN keep INTEGER DEFAULT 1")
        except sqlite3.OperationalError:
            pass
        try:
            cur.execute("ALTER TABLE pending ADD COLUMN payload TEXT DEFAULT ''")
        except sqlite3.OperationalError:
            pass
        try:
            cur.execute("ALTER TABLE memory_eval ADD COLUMN basis TEXT DEFAULT NULL")
            cur.execute(
                "ALTER TABLE memory_eval ADD COLUMN window_days INTEGER DEFAULT NULL"
            )
        except sqlite3.OperationalError:
            pass
        for col, decl in (
            ("evidence", "TEXT DEFAULT NULL"),
            ("relation_type", "TEXT DEFAULT NULL"),
            ("relation_id", "INTEGER DEFAULT NULL"),
            ("relation_detail", "TEXT DEFAULT NULL"),
            ("dir_mode", "TEXT DEFAULT NULL"),
        ):
            try:
                cur.execute(f"ALTER TABLE memory_eval ADD COLUMN {col} {decl}")
            except sqlite3.OperationalError:
                pass
        # 这几列在旧库里是后来手工加上去的，CREATE 语句里没有。
        # 不补的话，别人第一次装、第一次写记忆就会报 no column named kind。
        for col, decl in (
            ("kind", "TEXT DEFAULT NULL"),
            ("mem_level", "TEXT DEFAULT NULL"),
            ("visibility", "TEXT DEFAULT 'private'"),
            ("event_key", "TEXT DEFAULT NULL"),
            ("group_id", "INTEGER DEFAULT NULL"),
            ("subject_id", "TEXT DEFAULT NULL"),
            ("evidence_id", "TEXT DEFAULT NULL"),
        ):
            try:
                cur.execute(f"ALTER TABLE memories ADD COLUMN {col} {decl}")
            except sqlite3.OperationalError:
                pass
        forgetting.ensure_schema(con)
        con.execute(
            "CREATE TABLE IF NOT EXISTS memory_restatement ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "memory_id INTEGER NOT NULL,"
            "text TEXT NOT NULL,"
            "at TEXT NOT NULL,"
            "source TEXT DEFAULT '')"
        )
        con.commit()
        con.close()
        self._seed_from_legacy()
        self._seed_strength()

    def _seed_strength(self):
        """给还没有遗忘强度的记忆补一份记录，新写入的不重复处理。"""
        try:
            con = self._conn()
            missing = con.execute(
                "SELECT m.id FROM memories m LEFT JOIN memory_strength s ON s.memory_id=m.id "
                "WHERE s.memory_id IS NULL AND m.status='active'"
            ).fetchall()
            for row in missing:
                forgetting.seed(con, row["id"])
            con.commit()
            con.close()
        except Exception:
            pass

    def _seed_from_legacy(self):
        if not self.legacy_db or not os.path.exists(self.legacy_db):
            return
        con = self._conn()
        cur = con.cursor()
        cur.execute("SELECT COUNT(*) FROM memories")
        if cur.fetchone()[0] > 0:
            con.close()
            return
        try:
            src = sqlite3.connect(self.legacy_db)
            src.row_factory = sqlite3.Row
            rows = src.execute(
                "SELECT text, level_tags FROM mem_atom WHERE protect=1 AND mem_level=0"
            ).fetchall()
            src.close()
        except Exception:
            con.close()
            return
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        for row in rows:
            try:
                tags = json.loads(row["level_tags"] or "[]")
            except Exception:
                tags = []
            category = "其他"
            for key, name in (
                ("identity", "身份"),
                ("promise", "约定"),
                ("milestone", "里程碑"),
                ("taboo", "底线"),
                ("preference", "喜好"),
            ):
                if key in tags:
                    category = name
                    break
            cur.execute(
                "INSERT INTO memories(text, category, tags, importance, source, created_at, protected, status) "
                "VALUES (?, ?, ?, ?, ?, ?, 1, 'active')",
                (
                    row["text"],
                    category,
                    json.dumps(tags, ensure_ascii=False),
                    1.0,
                    "legacy_import",
                    now,
                ),
            )
        con.commit()
        con.close()

    def core(self):
        con = self._conn()
        if not self.eval_enabled:
            rows = con.execute(
                "SELECT m.id, m.text, m.category FROM memories m "
                "LEFT JOIN memory_eval e ON e.memory_id=m.id "
                "WHERE m.status='active' AND m.protected=1 "
                "AND (e.state IS NULL OR e.state NOT IN ('review','archived','pending_eval','split_container')) "
                "AND NOT EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) ORDER BY m.id"
            ).fetchall()
            con.close()
            return [dict(r) for r in rows]
        rows = con.execute(
            "SELECT m.id, m.text, m.category, e.always_inject, e.state "
            "FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id "
            "WHERE m.status='active' AND (e.state IS NULL OR e.state IN ('active','recovered')) "
            "AND (e.always_inject=1 OR (e.always_inject IS NULL AND m.protected=1)) "
            "AND NOT EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) "
            "ORDER BY m.id"
        ).fetchall()
        con.close()
        return [dict(r) for r in rows]

    def recall(self, keywords, limit=5):
        if not keywords:
            return []
        con = self._conn()
        if not self.eval_enabled:
            rows = con.execute(
                "SELECT m.id, m.text, m.category, m.tags, COALESCE(rs.effective_importance,m.importance) AS importance, m.protected, "
                "m.kind, m.mem_level, m.group_id, m.subject_id, m.evidence_id, m.confidence "
                "FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id "
                "LEFT JOIN memory_repeat_stats rs ON rs.canonical_id=m.id "
                "WHERE m.status='active' AND (e.state IS NULL OR e.state NOT IN ('review','archived','pending_eval','split_container')) "
                "AND NOT EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) "
                "ORDER BY m.protected DESC, m.importance DESC, m.id DESC"
            ).fetchall()
            con.close()
            scored = []
            for row in rows:
                hay = (
                    (row["text"] or "")
                    + " "
                    + (row["tags"] or "")
                    + " "
                    + (row["category"] or "")
                )
                score = sum(1 for kw in keywords if kw and kw in hay)
                if score:
                    scored.append(
                        (score, row["protected"], row["importance"], dict(row))
                    )
            scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
            return [x[3] for x in scored[:limit]]
        rows = con.execute(
            "SELECT m.id, m.text, m.category, m.tags, COALESCE(rs.effective_importance,m.importance) AS importance, m.protected, "
            "m.kind, m.mem_level, m.group_id, m.subject_id, m.evidence_id, m.confidence, "
            "e.state, e.retention, e.always_inject, e.expires_at, e.wake_cues "
            "FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id "
            "LEFT JOIN memory_repeat_stats rs ON rs.canonical_id=m.id "
            "WHERE m.status='active' AND (e.state IS NULL OR e.state NOT IN ('review','archived','pending_eval','split_container')) "
            "AND NOT EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) "
            "ORDER BY m.protected DESC, m.importance DESC, m.id DESC"
        ).fetchall()
        policies = {}
        rates = {}
        for row in rows:
            ev = con.execute(
                "SELECT * FROM memory_eval WHERE memory_id=?", (row["id"],)
            ).fetchone()
            if ev:
                values = dict(ev)
                values["policy_kind"] = self.retention_policy(con, row["id"], values)[
                    "kind"
                ]
                policies[row["id"]] = self.retention_strength(values)
            strength = forgetting.load(con, row["id"])
            if strength and float(strength["half_life"] or 0) > 0:
                rates[row["id"]] = forgetting.retention_now(
                    strength["half_life"],
                    forgetting.parse_time(strength["last_recall_at"]),
                )
            else:
                rates[row["id"]] = 1.0
        con.close()
        qtext = " ".join(keywords or [])
        scored = []
        for row in rows:
            hay = (
                (row["text"] or "")
                + " "
                + (row["tags"] or "")
                + " "
                + (row["category"] or "")
            )
            score = sum(1 for kw in keywords if kw and kw in hay)
            try:
                cues = json.loads(row["wake_cues"] or "[]")
            except Exception:
                cues = []
            cue_hit = any(str(c) and str(c) in qtext for c in cues)
            if score and cue_hit:
                score += 2
            if score:
                item = dict(row)
                item["historical"] = row["state"] == "recovered"
                item["wake_cue_hit"] = cue_hit
                item["keyword_score"] = score
                item["retention_strength"] = policies.get(row["id"], 1.0)
                item["rate"] = rates.get(row["id"], 1.0)
                if not self.injectable(row["id"]):
                    continue
                scored.append(
                    (
                        score,
                        row["protected"],
                        row["importance"] * (0.45 + 0.55 * item["rate"]),
                        item,
                    )
                )
        scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
        return [x[3] for x in scored[:limit]]

    def semantic_search(self, query, url="http://127.0.0.1:6192", top_k=8, timeout=1.5):
        """调用本地 BGE 服务；失败返回空，由关键词兜底。"""
        self.last_semantic_status = "ok"
        try:
            if __package__:
                from . import model_http
            else:
                import model_http
            result = model_http.in_worker(
                model_http.post_json, f"{url.rstrip('/')}/search",
                payload={"query": query, "top_k": top_k}, timeout=timeout, trust_env=True,
            )
            return result.get("results") or []
        except httpx.TimeoutException:
            self.last_semantic_status = "timeout"
            return []
        except Exception:
            self.last_semantic_status = "error"
            return []

    def injectable(self, memory_id, *, con=None):
        own_connection = con is None
        if own_connection:
            con = self._conn()
        query = ("SELECT m.status, m.mem_level, m.protected, m.category, {} e.* FROM memories m "
                 "LEFT JOIN memory_eval e ON e.memory_id=m.id WHERE m.id=?")
        try:
            row = con.execute(query.format("m.source AS origin_kind, m.text AS original_rule,"), (memory_id,)).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such column: m." not in str(exc):
                raise
            row = con.execute(query.format("NULL AS origin_kind,"), (memory_id,)).fetchone()
        historical = None
        if row and row["state"] == "recovered":
            historical = self.retention_policy(con, memory_id, dict(row)).get(
                "history_until"
            )
        strength = forgetting.load(con, memory_id)
        if own_connection:
            con.close()
        if not row:
            return False
        if row["origin_kind"] == "style_correction":
            if __package__:
                from .scene_rules import style_ok
            else:
                from scene_rules import style_ok
            if not style_ok(row["original_rule"], dict(row).get("evidence")):
                return False
        # core / 永久保留的记忆即使被归档，也要能被检索和带出：
        # 归档只说明它不进默认池，不说明"她该忘掉谁是谁"。
        _pinned_core = row["status"] == "archived" and (
            row["mem_level"] == "core"
            or row["protected"] == 1
            or str(row["category"] or "") in ("约定", "底线", "关系", "身份")
        )
        if self._short_expired(row):
            return False
        if _pinned_core:
            # 约定 / 底线 / 身份这类长期有效的记忆：只要没被删，就一直能想起来。
            # 后面的"遗忘曲线、评估状态"只用来管普通记忆。
            return True
        if row["status"] != "active":
            return False
        if row["state"] == "recovered" and historical:
            if (
                datetime.fromisoformat(historical).astimezone()
                <= datetime.now().astimezone()
            ):
                return False
        if self.is_split_container(memory_id, con=None if own_connection else con):
            return False
        return self._active_eligible(row, strength)

    @staticmethod
    def _short_expired(row):
        if row["retention"] != "short":
            return False
        try:
            expiry = datetime.fromisoformat(row["expires_at"])
            return expiry <= datetime.now(expiry.tzinfo)
        except (IndexError, KeyError, ValueError, TypeError):
            return True

    @staticmethod
    def _active_eligible(row, strength, *, floor=None, minimum=None):
        if MemoryStore._short_expired(row):
            return False
        # 遗忘曲线：淡到硬下限才算想不起来。到期日不再是闸门，
        # 一条记忆能不能被带出来看它现在还清不清楚。
        if strength and float(strength["half_life"] or 0) > 0:
            rate = forgetting.retention_now(
                strength["half_life"],
                forgetting.parse_time(strength["last_recall_at"]),
                minimum=minimum,
            )
            if rate < (forgetting.hard_floor() if floor is None else floor):
                return False
        return row["state"] is None or row["state"] not in (
            "review",
            "archived",
            "pending_eval",
            "split_container",
        )

    def overview_rows(self, con):
        """Read the dashboard's active pool in one pass, retaining special recovery checks."""
        floor, minimum = forgetting.hard_floor(), forgetting.min_half_life()
        cols = {x[1] for x in con.execute("PRAGMA table_info(memory_eval)")}
        expiry = "e.expires_at" if "expires_at" in cols else "NULL"
        memory_cols = {x[1] for x in con.execute("PRAGMA table_info(memories)")}
        source = "m.source" if "source" in memory_cols else "NULL"
        rows = con.execute(
            f"SELECT {source} AS origin_kind, m.id, m.protected, m.mem_level, e.state, e.retention, e.always_inject, {expiry} AS expires_at, "
            "COALESCE(s.confirmed_count, 0) AS repeat_count, f.half_life, f.last_recall_at "
            "FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id "
            "LEFT JOIN memory_strength f ON f.memory_id=m.id "
            "LEFT JOIN memory_repeat_stats s ON s.canonical_id=m.id "
            "WHERE m.status='active' AND NOT EXISTS "
            "(SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id)"
        )
        for row in rows:
            if row["state"] == "recovered" or row["origin_kind"] == "style_correction":
                if self.injectable(row["id"], con=con):
                    yield row
            elif self._active_eligible(row, row, floor=floor, minimum=minimum):
                yield row

    def rate_of(self, memory_id):
        """这条记忆现在还剩多少。None 表示永久。"""
        con = self._conn()
        try:
            item = forgetting.load(con, memory_id)
        finally:
            con.close()
        if not item:
            return 1.0
        if float(item["half_life"] or 0) <= 0:
            return 1.0
        return forgetting.retention_now(
            item["half_life"], forgetting.parse_time(item["last_recall_at"])
        )

    def note_recall(self, memory_id, strong=False):
        """想起来一次，让它更难忘。strong 指对方重新确认了同一件事。"""
        con = self._conn()
        try:
            return forgetting.recall(con, memory_id, strong=strong)
        except Exception:
            return None
        finally:
            con.close()

    def forgetting_detail(self, memory_id):
        con = self._conn()
        try:
            detail = forgetting.detail(con, memory_id)
            if detail is None:
                # 老数据或手动写入的可能还没有强度记录，现补一份
                if forgetting.seed(con, memory_id):
                    con.commit()
                    detail = forgetting.detail(con, memory_id)
            return detail
        finally:
            con.close()

    @staticmethod
    def classify_dir_mode(action):
        action = str(action or "")
        if action in ("promise_satisfy", "report_forget", "promise", "forget"):
            return "constraint"
        if action.startswith(
            ("request_", "express_", "prefer_", "describe_", "state_", "ask_")
        ):
            return "descriptive"
        return "unknown"

    def dir_mode_for(self, ev):
        action_mode = self.classify_dir_mode((ev or {}).get("dir_action"))
        explicit = (ev or {}).get("dir_mode")
        # 确定性动作优先：敏感动作不能被显式 descriptive 降级。
        if action_mode == "constraint":
            return "constraint"
        if action_mode == "descriptive":
            if explicit == "constraint":
                return "constraint"
            return "descriptive"
        # 未知动作只有在显式 constraint 时才按约束处理；不能靠 descriptive 放行。
        if explicit == "constraint":
            return "constraint"
        return "unknown"

    def is_split_container(self, memory_id, *, con=None):
        own_connection = con is None
        if own_connection:
            con = self._conn()
        marked = con.execute(
            "SELECT 1 FROM memory_split_containers WHERE source_id=?", (memory_id,)
        ).fetchone()
        row = con.execute(
            "SELECT state FROM memory_eval WHERE memory_id=?", (memory_id,)
        ).fetchone()
        if own_connection:
            con.close()
        return bool(marked or (row and row["state"] == "split_container"))

    def eval_of(self, memory_id, *, con=None):
        own_connection = con is None
        if own_connection:
            con = self._conn()
        row = con.execute(
            "SELECT * FROM memory_eval WHERE memory_id=?", (memory_id,)
        ).fetchone()
        if own_connection:
            con.close()
        return dict(row) if row else None

    def set_eval(
        self,
        memory_id,
        retention=None,
        always_inject=None,
        expires_at=None,
        state="active",
        source_type=None,
        confidence=None,
        wake_cues=None,
        dir_subject=None,
        dir_object=None,
        dir_action=None,
        review_reason=None,
        basis=None,
        window_days=None,
        dir_mode=None,
    ):
        if retention is not None and retention not in ("core", "slow", "fast", "short"):
            raise ValueError("invalid retention")
        if isinstance(always_inject, str):
            v = always_inject.strip().lower()
            if v in ("true", "1", "yes"):
                always_inject = 1
            elif v in ("false", "0", "no", ""):
                always_inject = 0
            else:
                raise ValueError("invalid always_inject")
        if window_days is not None:
            window_days = int(window_days)
            if window_days <= 0:
                raise ValueError("invalid window_days")
        if state in ("review", "archived", "pending_eval"):
            always_inject = 0
        if source_type in ("inferred", "unknown"):
            always_inject = 0
            if state == "active":
                state = "review"
        if state == "active":
            if self.is_split_container(memory_id):
                raise ValueError("split container cannot be activated as a whole")
        computed_mode = None
        if dir_action or dir_mode:
            computed_mode = self.dir_mode_for(
                {"dir_action": dir_action, "dir_mode": dir_mode}
            )
        con = self._conn()
        con.execute(
            "INSERT INTO memory_eval(memory_id,retention,always_inject,expires_at,basis,window_days,state,source_type,confidence,"
            "wake_cues,dir_subject,dir_object,dir_action,dir_mode,review_reason,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(memory_id) DO UPDATE SET retention=excluded.retention, always_inject=excluded.always_inject, "
            "expires_at=excluded.expires_at, basis=excluded.basis, window_days=excluded.window_days, "
            "state=excluded.state, source_type=excluded.source_type, "
            "confidence=excluded.confidence, wake_cues=excluded.wake_cues, dir_subject=excluded.dir_subject, "
            "dir_object=excluded.dir_object, dir_action=excluded.dir_action, dir_mode=excluded.dir_mode, "
            "review_reason=excluded.review_reason",
            (
                memory_id,
                retention,
                always_inject,
                expires_at,
                basis,
                window_days,
                state,
                source_type,
                confidence,
                json.dumps(wake_cues or [], ensure_ascii=False),
                dir_subject,
                dir_object,
                dir_action,
                computed_mode,
                review_reason,
                datetime.now().strftime("%Y-%m-%d %H:%M"),
            ),
        )
        self.write_retention_policy(
            con, memory_id, {"valid_until": expires_at}, expires_at
        )
        con.commit()
        con.close()

    def validate_eval(self, raw):
        """严格校验评估契约；不按类别替模型判断。"""
        if not isinstance(raw, dict):
            return None
        retention = raw.get("retention")
        if retention not in ("core", "slow", "fast", "short"):
            return None
        state = raw.get("state") or "active"
        if state not in ("active", "review", "archived"):
            return None
        source_type = str(raw.get("source_type") or "unknown")
        if source_type not in ("explicit", "inferred", "quoted", "unknown"):
            source_type = "unknown"
        relation_type = str(raw.get("relation_type") or "none")
        if relation_type not in (
            "none",
            "repeat",
            "supplement",
            "revision",
            "conflict",
            "insufficient",
        ):
            relation_type = "insufficient"
        if relation_type in ("conflict", "insufficient") or source_type in (
            "inferred",
            "unknown",
        ):
            state = "review"
        valid_until = raw.get("valid_until")
        window_days = raw.get("window_days")
        if retention == "short":
            if not valid_until:
                return None
            try:
                datetime.fromisoformat(str(valid_until))
            except ValueError:
                return None
        elif retention in ("slow", "fast"):
            if window_days is None and not valid_until:
                return None
        if window_days is not None:
            try:
                window_days = int(window_days)
            except (TypeError, ValueError):
                return None
            if window_days <= 0 or window_days > 3650:
                return None
        try:
            confidence = float(raw.get("confidence") or 0.0)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
            return None
        raw_always = raw.get("always_inject")
        if isinstance(raw_always, str):
            raw_always = raw_always.strip().lower()
            if raw_always in ("true", "1", "yes"):
                always = True
            elif raw_always in ("false", "0", "no", ""):
                always = False
            else:
                return None
        elif isinstance(raw_always, (bool, int)):
            always = bool(raw_always)
        elif raw_always is None:
            always = False
        else:
            return None
        # 冲突/推测/复核项禁止自动常驻和自动激活
        if (
            state == "review"
            or relation_type in ("conflict", "insufficient")
            or source_type in ("inferred", "unknown")
        ):
            always = False
        relation_id = raw.get("relation_id")
        if relation_id is not None:
            try:
                relation_id = int(relation_id)
                if relation_id <= 0:
                    relation_id = None
            except (TypeError, ValueError):
                relation_id = None
        direction = raw.get("direction") or {}
        if not isinstance(direction, dict):
            # direction 字段存在但类型错误：不丢弃、不猜测，进复核
            state = "review"
            always = False
            direction = {}
        direction = {
            k: str(direction.get(k))[:40]
            for k in ("subject", "object", "action")
            if direction.get(k)
        }
        wake = raw.get("wake_cues") or []
        if not isinstance(wake, list):
            wake = []
        raw_cand = raw.get("candidate_ids")
        if raw_cand is not None and not isinstance(raw_cand, list):
            return None
        if not isinstance(raw_cand, list):
            raw_cand = []
        cand = []
        for x in raw_cand:
            try:
                xi = int(x)
                if xi > 0:
                    cand.append(xi)
            except (TypeError, ValueError):
                continue
        return {
            "retention": retention,
            "always_inject": 1 if always else 0,
            "state": state,
            "source_type": source_type,
            "confidence": confidence,
            "evidence": str(raw.get("evidence") or ""),
            "reason": str(raw.get("reason") or "")[:500],
            "wake_cues": [str(x)[:80] for x in wake[:12]],
            "direction": direction,
            "relation_type": relation_type,
            "relation_id": relation_id,
            "relation_detail": str(raw.get("relation_detail") or "")[:300],
            "valid_until": str(valid_until) if valid_until else None,
            "window_days": window_days,
            "basis": raw.get("basis")
            or ("valid_until" if valid_until else "created_at"),
            "fact_revision": raw.get("fact_revision"),
            **({"visibility": raw["visibility"]} if raw.get("visibility") in ("public", "private", "secret") else {}),
            "candidate_ids": cand,
            "dir_mode": self.dir_mode_for(
                {
                    "dir_action": (direction or {}).get("action"),
                    "dir_mode": raw.get("dir_mode"),
                }
            ),
            "evidence_check": raw.get("evidence_check")
            if isinstance(raw.get("evidence_check"), dict)
            else None,
        }

    # 这几类是关系根基、承诺和身份，写进去就该比流水账活得久。
    # 模型常把「想做的事」当成「有截止时间的事」判成 short/fast，
    # 结果一句约定几天就淡没了。这里兜底抬档，不靠模型自己守规矩。
    FLOOR_CATEGORIES = ("约定", "底线", "关系", "身份", "自我", "习惯")
    FLOOR_WINDOW_DAYS = 180

    def absorb_repeat(self, memory_id, text, source="repeat", visibility=None):
        """把又一次表达挂到已有记忆上，而不是新增一条。

        Args:
            memory_id: 原来那条记忆。
            text: 这次说的原话（存着，能翻出他具体怎么说的）。
            source: 来源标记。

        Returns:
            被加强的记忆 id；原条目不可用时返回 None，由调用方照常新增。
        """
        con = self._conn()
        try:
            row = con.execute(
                "SELECT id,text FROM memories WHERE id=? AND status='active'",
                (memory_id,),
            ).fetchone()
            if not row:
                return None
            now = datetime.now()
            if visibility:
                try:
                    from .memory_safety import tighten
                except ImportError:
                    from memory_safety import tighten
                tighten(con, memory_id, visibility)
            con.execute(
                "UPDATE memories SET last_hit_at=?, hit_count=COALESCE(hit_count,0)+1 WHERE id=?",
                (now.strftime("%Y-%m-%d %H:%M"), memory_id),
            )
            con.execute(
                "INSERT INTO memory_restatement(memory_id,text,at,source) VALUES(?,?,?,?)",
                (
                    memory_id,
                    str(text or "")[:2000],
                    now.isoformat(timespec="seconds"),
                    str(source or "repeat"),
                ),
            )
            con.execute(
                "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                (
                    memory_id,
                    "restated",
                    now.isoformat(timespec="seconds"),
                    json.dumps({"said": str(text or "")[:60]}, ensure_ascii=False),
                ),
            )
            con.commit()
        finally:
            con.close()
        # 提一次就算想起来一次：这条会更难忘
        try:
            self.note_recall(memory_id, strong=True)
        except Exception:
            pass
        return memory_id

    def restatement_count(self, memory_id):
        con = self._conn()
        try:
            return con.execute(
                "SELECT COUNT(*) FROM memory_restatement WHERE memory_id=?",
                (memory_id,),
            ).fetchone()[0]
        except sqlite3.Error:
            return 0
        finally:
            con.close()

    # 永久不是随便发的档。只有三种情况配得上：
    # 她是谁（身份）、不能碰的雷（底线）、对方用不可逆的话要求她永远记住。
    # 其余一律降成有限的长期——永久应该极少，不然等于没有优先级。
    CORE_CATEGORIES = ("身份", "底线")
    CORE_MARKERS = ("永远", "一辈子", "不管怎样", "无论", "绝不", "再也不")

    def cap_core(self, ev, category, text=""):
        """挡住不该有的永久。模型爱给 core，这里兜住。

        Args:
            ev: 已校验的评估。
            category: 记忆类别。
            text: 原文。

        Returns:
            (评估, 是否保留永久)。
        """
        if not ev or ev.get("retention") != "core":
            return ev, False
        if str(category or "").strip() in self.CORE_CATEGORIES:
            return ev, True
        if any(m in str(text or "") for m in self.CORE_MARKERS):
            return ev, True
        capped = dict(ev)
        capped["retention"] = "slow"
        capped["window_days"] = max(int(capped.get("window_days") or 0), 365)
        capped["always_inject"] = 0
        capped["basis"] = f"{capped.get('basis') or 'unknown'}|core_capped"
        return capped, False

    def raise_retention_floor(self, ev, category, text=""):
        """重要类别不允许被判得太短。

        Args:
            ev: 已校验的评估。
            category: 记忆类别。
            text: 原文，仅用于留痕。

        Returns:
            (评估, 是否抬过档)。抬档只抬不降，且只在 short/fast 上生效。
        """
        if not ev or ev.get("retention") not in ("short", "fast"):
            return ev, False
        if str(category or "").strip() not in self.FLOOR_CATEGORIES:
            return ev, False
        # 真有一次性的截止安排就放行，比如「明天一起去吃饭」。
        valid_until = ev.get("valid_until")
        if valid_until:
            try:
                deadline = datetime.fromisoformat(str(valid_until))
                if ev["retention"] == "short" or deadline <= datetime.now(deadline.tzinfo) + timedelta(days=7):
                    return ev, False
            except (ValueError, TypeError):
                pass
        raised = dict(ev)
        raised["retention"] = "slow"
        raised["window_days"] = max(
            int(raised.get("window_days") or 0), self.FLOOR_WINDOW_DAYS
        )
        raised["valid_until"] = None
        raised["always_inject"] = 0
        raised["basis"] = f"{raised.get('basis') or 'unknown'}|category_floor"
        return raised, True

    def add(
        self,
        text,
        category="其他",
        tags=None,
        importance=0.6,
        source="manual",
        protected=0,
        status="active",
        eval_result=None,
        valid_until=None,
        intake_payload=None,
        pending_source=None,
        revision_context=None,
        pre_commit=None,
    ):
        """同一事务写 memories + memory_eval；存储层不做类别判断。

        pre_commit(con) 在提交前执行，抛异常则整笔回滚。
        外部可以用它校验领取凭据、写来源关联，保证与记忆保存原子。
        """
        category = normalize_category(category)
        # 入库这一道门：意思一样的，不再新存一条。
        # 以前只有字面查重、而且那个函数没人调用，所以同一件事能存三五条。
        try:
            # 批量导入的旧记忆用字面去重就够了，不能每条都问一次模型
            _bulk_import = str(source or "").startswith("import:")
            raw = eval_result or {}
            # Automatic intake already reconciles exact duplicates and bound repeats.
            # Never bypass review, revision or expiry by fuzzy-merging before validation.
            if status == "active" and not protected and not _bulk_import and not (
                intake_payload is not None or revision_context or raw.get("state") == "review"
                or raw.get("retention") == "short" or raw.get("visibility") in ("secret", "private")
            ):
                _dup = self._dedupe_before_insert(text, category)
                _DEDUPE_LOG = "checked dup=%s for %s" % (_dup, str(text)[:20])
                if _dup:
                    self.absorb_into(_dup, text, source="dedupe")
                    return _dup
        except Exception as exc:  # noqa: BLE001
            _DEDUPE_LOG = "%s: %s" % (type(exc).__name__, str(exc)[:120])
        invalid_reason = None
        raw_eval = eval_result
        if eval_result is None:
            ev = None
        else:
            try:
                ev = self.validate_eval(eval_result)
            except Exception:
                ev = None
            if ev is None:
                invalid_reason = "validate_eval_failed"
                raw = eval_result if isinstance(eval_result, dict) else {}
                ev = _default_eval(category, source, text)
                ev.update(
                    {
                        "reason": "评估结果无效，先用默认值",
                        "evidence": str(raw.get("evidence") or ""),
                        "direction": raw.get("direction")
                        if isinstance(raw.get("direction"), dict)
                        else {},
                        "evidence_check": raw.get("evidence_check")
                        if isinstance(raw.get("evidence_check"), dict)
                        else None,
                        "dir_mode": raw.get("dir_mode"),
                    }
                )
                if intake_payload is not None or source in ("auto", "auto_repair"):
                    ev.update(state="review", always_inject=False, reason="评估字段不完整，暂不用于回复")
        if ev is None:
            ev = _default_eval(category, source, text)
            ev.update(
                {
                    "reason": "尚无评估结果，先用默认值",
                }
            )
        if ev.get("relation_type") == "revision":
            ev["always_inject"] = 0
            if not revision_context or not self.eval_enabled:
                ev["state"] = "review"
                ev["reason"] = ev.get("reason") or "明确改口缺少本轮原话与旧事实快照，不自动覆盖"
        # 同一件事又被说了一次：不新建条目，让原来那条更牢。
        # 抽取那边早就判了 repeat，但这里以前没接，所以每次重复表达
        # 都变成一条新记忆，说九次就堆九条。现在改成挂回原条目。
        if (
            ev
            and ev.get("relation_type") == "repeat"
            and ev.get("relation_id") in ev.get("candidate_ids", [])
            and ev.get("relation_id")
            and ev.get("state") == "active"
        ):
            try:
                adopted = self.absorb_repeat(
                    int(ev["relation_id"]), text, source=source, visibility=(eval_result or {}).get("visibility")
                )
            except Exception:
                adopted = None
            if adopted:
                return adopted
        ev, kept_core = self.cap_core(ev, category, text)
        ev, raised_retention = self.raise_retention_floor(ev, category, text)
        retention = ev["retention"]
        state = ev["state"]
        if ev.get("relation_id"):
            cand = set(ev.get("candidate_ids") or [])
            con0 = self._conn()
            exists = con0.execute(
                "SELECT 1 FROM memories WHERE id=? AND status='active'",
                (ev["relation_id"],),
            ).fetchone()
            con0.close()
            if ev["relation_id"] not in cand:
                ev["state"] = "review"
                ev["always_inject"] = 0
                ev["relation_detail"] = (
                    ev.get("relation_detail") or ""
                ) + "；引用不在本次候选集，待人工确认"
                state = "review"
            elif not exists:
                ev["state"] = "review"
                ev["always_inject"] = 0
                ev["relation_detail"] = (
                    ev.get("relation_detail") or ""
                ) + "；引用的旧记忆不存在或已归档，待复核"
                state = "review"
        expires_at = None
        if ev.get("valid_until"):
            expires_at = ev["valid_until"]
        elif retention in ("slow", "fast") and ev.get("window_days"):
            expires_at = (
                datetime.now() + timedelta(days=int(ev["window_days"]))
            ).isoformat(timespec="seconds")
        con = self._conn()
        try:
            cur = con.cursor()
            if pending_source is not None or revision_context:
                con.execute("BEGIN IMMEDIATE")
            if pending_source is not None:
                prior = con.execute(
                    "SELECT payload,text FROM pending WHERE id=?",
                    (pending_source["id"],),
                ).fetchone()
                if (
                    not prior
                    or prior["payload"] != pending_source["payload"]
                    or prior["text"] != text
                ):
                    raise ValueError("pending_source_changed")
            kind_value = KIND_MAP.get(str(category or ""), "fact")
            mem_level = (
                ev.get("retention")
                if ev.get("retention") in ("core", "slow", "fast", "short")
                else "unknown"
            )
            confidence_value = ev.get("confidence")
            subject_value = str(ev.get("dir_subject") or "") or None
            cur.execute(
                "INSERT INTO memories(text, category, tags, importance, source, created_at, protected, status, kind, mem_level, subject_id, confidence) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    text,
                    category,
                    json.dumps(tags or [], ensure_ascii=False),
                    importance,
                    source,
                    datetime.now().strftime("%Y-%m-%d %H:%M"),
                    protected,
                    status,
                    kind_value,
                    mem_level,
                    subject_value,
                    confidence_value,
                ),
            )
            rid = cur.lastrowid
            con.execute("UPDATE memories SET group_id=? WHERE id=?", (rid, rid))
            # 隐私分级：public/private/secret，决定这条能不能在群里聊。
            # 走单独 UPDATE，不改 INSERT 的列清单（validate_eval 会丢掉不认识的字段）。
            try:
                _vis = str((eval_result or {}).get("visibility") or "").strip().lower()
            except Exception:
                _vis = ""
            if _vis not in ("public", "private", "secret"):
                _vis = _fallback_visibility(category)
            con.execute("UPDATE memories SET visibility=? WHERE id=?", (_vis, rid))
            if not self.eval_enabled:
                con.commit()
                return rid
            d = ev.get("direction") or {}
            con.execute(
                "INSERT INTO memory_eval(memory_id,retention,always_inject,expires_at,basis,window_days,state,"
                "source_type,confidence,evidence,review_reason,wake_cues,dir_subject,dir_object,dir_action,dir_mode,"
                "relation_type,relation_id,relation_detail,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rid,
                    retention,
                    ev.get("always_inject"),
                    expires_at,
                    ev.get("basis"),
                    ev.get("window_days"),
                    state,
                    ev.get("source_type"),
                    ev.get("confidence"),
                    ev.get("evidence"),
                    ev.get("reason"),
                    json.dumps(ev.get("wake_cues") or [], ensure_ascii=False),
                    d.get("subject"),
                    d.get("object"),
                    d.get("action"),
                    ev.get("dir_mode"),
                    ev.get("relation_type"),
                    ev.get("relation_id"),
                    ev.get("relation_detail"),
                    datetime.now().strftime("%Y-%m-%d %H:%M"),
                ),
            )
            self.write_retention_policy(con, rid, ev, expires_at)
            if (raw_eval or {}).get("retention") == "core" and not kept_core:
                con.execute(
                    "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                    (
                        rid,
                        "core_capped",
                        datetime.now().isoformat(timespec="seconds"),
                        json.dumps(
                            {
                                "category": category,
                                "to": retention,
                                "text": str(text)[:40],
                            },
                            ensure_ascii=False,
                        ),
                    ),
                )
            if raised_retention:
                con.execute(
                    "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                    (
                        rid,
                        "retention_raised",
                        datetime.now().isoformat(timespec="seconds"),
                        json.dumps(
                            {
                                "category": category,
                                "from": (raw_eval or {}).get("retention")
                                if isinstance(raw_eval, dict)
                                else None,
                                "to": retention,
                                "text": str(text)[:40],
                            },
                            ensure_ascii=False,
                        ),
                    ),
                )
            if invalid_reason:
                raw = raw_eval if isinstance(raw_eval, dict) else {}
                con.execute(
                    "INSERT INTO memory_invalid_candidates(memory_id,text,category,original_eval,evidence,evidence_check,failure_reason,created_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (
                        rid,
                        text,
                        category,
                        json.dumps(raw, ensure_ascii=False),
                        str(raw.get("evidence") or ""),
                        json.dumps(raw.get("evidence_check"), ensure_ascii=False)
                        if isinstance(raw.get("evidence_check"), dict)
                        else None,
                        invalid_reason,
                        datetime.now().strftime("%Y-%m-%d %H:%M"),
                    ),
                )
            if ev.get("evidence_check"):
                con.execute(
                    "INSERT INTO memory_evidence_check(memory_id,details) VALUES(?,?)",
                    (rid, json.dumps(ev["evidence_check"], ensure_ascii=False)),
                )
            if revision_context and state == "active":
                self.apply_fact_revision(con, rid, revision_context)
            if intake_payload is not None:
                con.execute(
                    "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                    (
                        rid,
                        "automatic_intake",
                        datetime.now().astimezone().isoformat(),
                        json.dumps(intake_payload, ensure_ascii=False),
                    ),
                )
            if pending_source is not None:
                con.execute("DELETE FROM pending WHERE id=?", (pending_source["id"],))
            if pre_commit is not None:
                # 守卫抛异常 → 整笔回滚，调用方拿到异常就不会有记忆。
                # 把 rid 一并交给守卫，让它能在同一事务里写来源关联。
                pre_commit(con, rid)
            con.commit()
            # 新记忆当场算好遗忘强度，不然要等下次启动才补，
            # 这中间它会被当成永久（rate 恒为 1）。
            try:
                forgetting.seed(con, rid, force=True)
                con.commit()
            except Exception:
                pass
            return rid
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def lock(self, memory_id, locked=True):
        con = self._conn()
        cur = con.cursor()
        cur.execute(
            "UPDATE memories SET protected=?, importance=? WHERE id=?",
            (1 if locked else 0, 1.0 if locked else 0.6, memory_id),
        )
        # 锁定=长期保留，不等于每轮常驻
        row = con.execute(
            "SELECT retention FROM memory_eval WHERE memory_id=?", (memory_id,)
        ).fetchone()
        if row:
            retention = (
                "core"
                if locked
                else ("slow" if row["retention"] == "core" else row["retention"])
            )
            con.execute(
                "UPDATE memory_eval SET retention=?, always_inject=0 WHERE memory_id=?",
                (retention, memory_id),
            )
        con.commit()
        changed = cur.rowcount
        con.close()
        return changed

    def quote_candidates(self, query, limit=10):
        """Rank active memories by overlap between query and stored source quote."""
        text = str(query or "")
        if not text:
            return []
        con = self._conn()
        try:
            rows = con.execute(
                "SELECT m.id,m.text,m.tags,e.evidence,c.details FROM memories m "
                "LEFT JOIN memory_eval e ON e.memory_id=m.id "
                "LEFT JOIN memory_evidence_check c ON c.memory_id=m.id "
                "WHERE m.status='active' AND (e.state IS NULL OR e.state NOT IN ('review','archived','pending_eval','split_container'))"
            ).fetchall()
        finally:
            con.close()
        scored = []
        for row in rows:
            details = {}
            if row["details"]:
                try:
                    details = json.loads(row["details"])
                except (TypeError, ValueError):
                    details = {}
            quote = str(
                details.get("original_quote")
                or details.get("quote")
                or row["evidence"]
                or ""
            )
            hay = str(row["text"] or "") + " " + str(row["tags"] or "") + " " + quote
            terms = re.findall(r"[\u4e00-\u9fff]{2,6}|[A-Za-z]{2,}", text)
            matched = [term for term in set(terms) if term in hay]
            if matched:
                score = (
                    max(len(term) for term in matched),
                    sum(len(term) for term in matched),
                )
                scored.append((score, row["id"], dict(row)))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [x[2] for x in scored[:limit]]

    def exact_quote(self, memory_id):
        """Return the best stored source quote for a memory, or empty text."""
        con = self._conn()
        try:
            row = con.execute(
                "SELECT details FROM memory_evidence_check WHERE memory_id=?",
                (memory_id,),
            ).fetchone()
            ev = con.execute(
                "SELECT evidence FROM memory_eval WHERE memory_id=?",
                (memory_id,),
            ).fetchone()
        finally:
            con.close()
        details = {}
        if row and row["details"]:
            try:
                details = json.loads(row["details"])
            except (TypeError, ValueError):
                details = {}
        for key in ("original_quote", "quote"):
            value = str(details.get(key) or "").strip()
            if value:
                return value
        matches = details.get("matches") or []
        if isinstance(matches, list):
            for item in matches:
                value = str((item or {}).get("quote") or "").strip()
                if value:
                    return value
        return str((ev["evidence"] if ev else "") or "").strip()

    def get(self, memory_id):
        con = self._conn()
        row = con.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
        if row:
            st = con.execute(
                "SELECT * FROM memory_repeat_stats WHERE canonical_id=?", (memory_id,)
            ).fetchone()
            item = dict(row)
            item["base_importance"] = (
                st["base_importance"] if st else item.get("importance")
            )
            item["repeat_count"] = st["confirmed_count"] if st else 0
            item["repeat_boost"] = st["repeat_boost"] if st else 0.0
            item["effective_importance"] = (
                st["effective_importance"] if st else item.get("importance")
            )
            con.close()
            return item
        con.close()
        return None

    def write_retention_policy(self, con, memory_id, raw, expires):
        """Record deadline provenance in the caller's evaluation transaction.

        Args:
            con: Existing transaction connection; never committed here.
            memory_id: Canonical memory identifier.
            raw: Validated evaluation, retaining its original valid_until.
            expires: Actual stored deadline, or None for core.
        """
        ev = con.execute(
            "SELECT * FROM memory_eval WHERE memory_id=?", (memory_id,)
        ).fetchone()
        if not ev:
            return
        snapshot = {
            k: ev[k]
            for k in ("retention", "window_days", "expires_at", "basis", "evidence")
        }
        kind = "unknown"
        if ev["retention"] == "core":
            kind = "core"
        elif raw.get("valid_until") or ev["retention"] == "short":
            kind = "hard"
        elif ev["retention"] in ("slow", "fast") and raw.get("window_days") and expires:
            kind = "window"
        con.execute(
            "INSERT INTO memory_retention_policy(memory_id,kind,evaluation) VALUES(?,?,?) "
            "ON CONFLICT(memory_id) DO UPDATE SET kind=excluded.kind,evaluation=excluded.evaluation,"
            "confirmed_at='',history_until=NULL",
            (memory_id, kind, json.dumps(snapshot, sort_keys=True, ensure_ascii=False)),
        )

    def retention_policy(self, con, memory_id, evaluation):
        """Read a receipt only when it still describes the current evaluation.

        Args:
            con: Caller-owned connection, including a read-only connection.
            memory_id: Memory identifier.
            evaluation: Current evaluation fields.

        Returns:
            Proven policy receipt, or an unknown policy without invented dates.
        """
        try:
            row = con.execute(
                "SELECT * FROM memory_retention_policy WHERE memory_id=?", (memory_id,)
            ).fetchone()
        except sqlite3.OperationalError:
            return {"kind": "unknown"}
        if row:
            snapshot = {
                k: evaluation.get(k)
                for k in ("retention", "window_days", "expires_at", "basis", "evidence")
            }
            if json.loads(row["evaluation"]) == snapshot:
                return dict(row)
        return {"kind": "unknown"}

    def retention_strength(self, evaluation, now=None):
        """Describe gradual window aging without altering facts or importance.

        Args:
            evaluation: Evaluation with a proven window policy_kind.
            now: Optional aware clock for deterministic local checks.

        Returns:
            Strength from zero to one; unknown or hard policies are unchanged.
        """
        if (
            evaluation.get("retention") == "core"
            or evaluation.get("policy_kind") != "window"
        ):
            return 1.0
        try:
            deadline = datetime.fromisoformat(evaluation["expires_at"]).astimezone()
            current = now or datetime.now().astimezone()
            days = float(evaluation["window_days"])
            remaining = max(
                0.0, min(1.0, (deadline - current).total_seconds() / (days * 86400))
            )
            return round(
                remaining ** (2 if evaluation.get("retention") == "fast" else 1), 6
            )
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            return 1.0

    def record_repeat_evidence(
        self,
        canonical_id,
        platform,
        session_id,
        message_id,
        sender_id="",
        occurred_at="",
        quote="",
        relation="same_fact",
        eligible=None,
    ):
        """Reinforce independent verified user expressions, never model reads.

        Args:
            canonical_id: Existing approved canonical memory.
            platform: Verified source platform, qq or wechat.
            session_id: Verified private owner session.
            message_id: Independent source message identifier.
            sender_id: Verified owner sender, not an assistant.
            occurred_at: Actual source time, not the replay time.
            quote: Verified user quotation; semantic checks remain upstream.
            relation: Same-claim classification already checked upstream.
            eligible: False may restrict eligibility, never elevate it.

        Returns:
            Current repetition statistics and eligibility of this input.
        """
        con = self._conn()
        try:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT id,status,importance FROM memories WHERE id=?", (canonical_id,)
            ).fetchone()
            if not row:
                return None
            ev_row = con.execute(
                "SELECT * FROM memory_eval WHERE memory_id=?", (canonical_id,)
            ).fetchone()
            ev = dict(ev_row) if ev_row else {}
            container = con.execute(
                "SELECT 1 FROM memory_split_containers WHERE source_id=?",
                (canonical_id,),
            ).fetchone()
            approved = (
                row["status"] == "active"
                and ev.get("state") == "active"
                and not container
            )
            now = datetime.now().astimezone()
            try:
                source_time = datetime.fromisoformat(str(occurred_at)).astimezone()
            except (ValueError, TypeError):
                source_time = None
            owner = _owner_id() if str(platform) == "qq" else None
            if str(platform) == "wechat":
                owner = _archive_identity().get("wechat_owner")
            source_valid = bool(
                owner
                and str(session_id) == owner
                and str(sender_id) == owner
                and str(message_id).strip()
                and str(quote).strip()
                and relation == "same_fact"
                and source_time
                and source_time <= now + timedelta(minutes=5)
            )
            is_eligible = bool(approved and eligible is not False and source_valid)
            cur = con.execute(
                "INSERT OR IGNORE INTO memory_repeat_evidence"
                "(canonical_id,platform,session_id,message_id,sender_id,occurred_at,quote,relation,eligible,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    canonical_id,
                    str(platform),
                    str(session_id),
                    str(message_id),
                    str(sender_id),
                    str(occurred_at),
                    str(quote),
                    str(relation),
                    int(is_eligible),
                    now.isoformat(timespec="seconds"),
                ),
            )
            inserted = cur.rowcount == 1
            count = (
                con.execute(
                    "SELECT COUNT(*) FROM memory_repeat_evidence WHERE canonical_id=? AND eligible=1",
                    (canonical_id,),
                ).fetchone()[0]
                if approved
                else 0
            )
            base = float(row["importance"] or 0.0)
            boost = min(0.9, (count // 10) * 0.1)
            effective = min(1.0, round(base + boost, 2))
            con.execute(
                "INSERT INTO memory_repeat_stats VALUES(?,?,?,?,?,?) ON CONFLICT(canonical_id) DO UPDATE SET "
                "base_importance=excluded.base_importance,confirmed_count=excluded.confirmed_count,"
                "repeat_boost=excluded.repeat_boost,effective_importance=excluded.effective_importance,updated_at=excluded.updated_at",
                (
                    canonical_id,
                    base,
                    count,
                    boost,
                    effective,
                    now.isoformat(timespec="seconds"),
                ),
            )
            policy = self.retention_policy(con, canonical_id, ev)
            # Only a newly recorded, independently verified expression may renew.
            if inserted and is_eligible and policy["kind"] == "window":
                deadline = datetime.fromisoformat(ev["expires_at"]).astimezone()
                renewed = source_time + timedelta(days=int(ev["window_days"]))
                if renewed > deadline:
                    stamp = renewed.isoformat(timespec="seconds")
                    con.execute(
                        "UPDATE memory_eval SET expires_at=? WHERE memory_id=?",
                        (stamp, canonical_id),
                    )
                    self.write_retention_policy(
                        con, canonical_id, {"window_days": ev["window_days"]}, stamp
                    )
                    con.execute(
                        "UPDATE memory_retention_policy SET confirmed_at=? WHERE memory_id=?",
                        (source_time.isoformat(), canonical_id),
                    )
                    con.execute(
                        "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                        (
                            canonical_id,
                            "repeat_window_renewed",
                            now.isoformat(),
                            json.dumps(
                                {
                                    "old": ev["expires_at"],
                                    "new": stamp,
                                    "message_id": str(message_id),
                                }
                            ),
                        ),
                    )
                    ev["expires_at"] = stamp
            if (
                inserted
                and is_eligible
                and ev.get("retention") == "slow"
                and policy["kind"] == "window"
                and boost > 0
                and effective >= 1.0
            ):
                con.execute(
                    "UPDATE memory_eval SET retention='core',expires_at=NULL,window_days=NULL,always_inject=0,"
                    "basis='repeat_boost' WHERE memory_id=?",
                    (canonical_id,),
                )
                self.write_retention_policy(
                    con, canonical_id, {"retention": "core"}, None
                )
                con.execute(
                    "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                    (
                        canonical_id,
                        "repeat_promoted_core",
                        now.isoformat(),
                        json.dumps(
                            {
                                "base": base,
                                "count": count,
                                "boost": boost,
                                "effective": effective,
                            }
                        ),
                    ),
                )
            # 对方重新确认了同一件事：这是真正的间隔重复。
            # 整条曲线能撑住就靠这一步，别的都只是让它掉得慢一点。
            if inserted and is_eligible:
                try:
                    forgetting.recall(con, canonical_id, strong=True, at=source_time)
                except Exception:
                    pass
            con.commit()
            return {
                "canonical_id": canonical_id,
                "count": count,
                "base": base,
                "boost": boost,
                "effective": effective,
                "eligible": is_eligible,
            }
        finally:
            con.close()

    def repeat_stats(self, memory_id):
        con = self._conn()
        row = con.execute(
            "SELECT * FROM memory_repeat_stats WHERE canonical_id=?", (memory_id,)
        ).fetchone()
        con.close()
        return (
            dict(row)
            if row
            else {"canonical_id": memory_id, "confirmed_count": 0, "repeat_boost": 0.0}
        )

    def search_text(self, query, limit=5):
        con = self._conn()
        rows = con.execute(
            "SELECT m.id, m.text, m.category FROM memories m "
            "LEFT JOIN memory_eval e ON e.memory_id=m.id "
            # core / 永久保留的记忆就算被归档也要能检索到：
            # 归档只说明"不进默认池"，不说明"她该忘掉谁是谁"。
            "WHERE (m.status='active' "
            "OR (m.status='archived' AND (m.protected=1 OR m.mem_level='core' "
            "OR m.category IN ('约定','底线','关系','身份')))) "
            "AND m.text LIKE ? "
            "AND NOT EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) "
            "ORDER BY m.protected DESC, m.importance DESC",
            (f"%{query}%",),
        ).fetchall()
        con.close()
        out = []
        for row in rows:
            if self.injectable(row["id"]):
                out.append(dict(row))
            if len(out) >= limit:
                break
        return out

    def hidden_group_members(self, ids) -> set:
        """这些 id 里，被标成"同组非代表"的那些（不进提示词，但原文还在）。"""
        ids = [int(i) for i in (ids or []) if i]
        if not ids:
            return set()
        marks = ",".join("?" * len(ids))
        try:
            con = self._conn()
            rows = con.execute(
                "SELECT memory_id FROM memory_group_members "
                "WHERE is_primary=0 AND memory_id IN (%s)" % marks,
                ids,
            ).fetchall()
            con.close()
            return {int(r[0]) for r in rows}
        except sqlite3.Error:
            return set()

    def _text_of(self, memory_id) -> str:
        """取某条记忆的原文。"""
        try:
            con = self._conn()
            row = con.execute(
                "SELECT text FROM memories WHERE id=?", (int(memory_id),)
            ).fetchone()
            con.close()
            return str(row["text"] or "") if row else ""
        except Exception:
            return ""

    def _dedupe_before_insert(self, text, category):
        """入库这道门：意思一样的，不新存，直接并进已有那条。

        候选两路取并集：
          A. 语义检索最像的 3 条
          B. 字面重合最高的 2 条（刚存进去的那条往往在这里，语义索引还没更新）
        然后逐条问模型"这是不是同一件具体事"；是就合，拿不准就不合。
        """
        global _DEDUPE_LOG
        body = str(text or "").strip()
        if not body or len(body) < 6:
            return None
        if not dedupe_on():
            return None

        def _grams(s):
            s = "".join(ch for ch in str(s or "") if ch.strip())
            return {s[i : i + 2] for i in range(max(0, len(s) - 1))}

        mine = _grams(body)

        # 1) 字面完全一样 / 互为子串
        try:
            hit = self.similar_memory_id(body)
            if hit:
                _DEDUPE_LOG = "literal #%s" % hit
                return hit
        except Exception:
            pass

        sem = {}
        try:
            for item in (
                self.semantic_search(body, url=semantic_url(), top_k=5, timeout=8.0)
                or []
            ):
                try:
                    mid = int(item.get("id") or 0)
                    score = float(item.get("score") or 0)
                except (TypeError, ValueError):
                    continue
                if mid:
                    sem[mid] = max(sem.get(mid, 0.0), score)
        except Exception:
            pass

        ov = {}
        try:
            con = self._conn()
            rows = con.execute(
                "SELECT id, text FROM memories WHERE status='active' "
                "ORDER BY id DESC LIMIT 40"
            ).fetchall()
            con.close()
            for row in rows:
                mid = int(row["id"])
                other = _grams(row["text"])
                if mine and other:
                    ov[mid] = len(mine & other) / max(1, min(len(mine), len(other)))
        except Exception:
            pass

        picked = []
        for mid, _score in sorted(sem.items(), key=lambda kv: -kv[1])[:3]:
            if mid not in picked:
                picked.append(mid)
        for mid, _score in sorted(ov.items(), key=lambda kv: -kv[1])[:2]:
            if mid not in picked:
                picked.append(mid)
        _DEDUPE_LOG = "cands=%s" % [
            (mid, round(sem.get(mid, 0), 2), round(ov.get(mid, 0), 2)) for mid in picked
        ]
        if not picked:
            return None

        for mid in picked:
            try:
                if not self.injectable(mid):
                    continue
            except Exception:
                continue
            other_text = self._text_of(mid)
            if not other_text:
                continue
            # 字面高度重合（>=0.7）直接算同一条，省一次调用
            if ov.get(mid, 0) >= 0.7:
                _DEDUPE_LOG += " → #%s 字面高度重合，合" % mid
                return mid
            if _meaning_same(body, other_text):
                _DEDUPE_LOG += " → #%s 模型判同一件事，合" % mid
                return mid
        return None

    def absorb_into(self, memory_id, text, source="dedupe"):
        """把新说的内容并进已有那条：多出来的信息补上，不重复堆。

        以前是直接拼一句，结果"不喜欢说谢谢"会写两遍。
        现在先看新的意思有没有被原文盖住：盖住就只加一次"被重复提到"。
        """
        body = str(text or "").strip()
        if not memory_id or not body:
            return False

        def grams(s):
            s = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", str(s or ""))
            return {s[i : i + 2] for i in range(max(0, len(s) - 1))}

        con = self._conn()
        try:
            row = con.execute(
                "SELECT text FROM memories WHERE id=?", (int(memory_id),)
            ).fetchone()
            if not row:
                return False
            old = str(row["text"] or "")
            g_new, g_old = grams(body), grams(old)
            covered = (
                len(g_new & g_old) / max(1, min(len(g_new), len(g_old))) >= 0.95
                if g_new and g_old
                else False
            )
            if not covered:
                con.execute(
                    "UPDATE memories SET text=?, importance=min(0.95, importance+0.02) "
                    "WHERE id=?",
                    (
                        (old.rstrip("。") + "；" + body.lstrip("。"))[:400],
                        int(memory_id),
                    ),
                )
            else:
                con.execute(
                    "UPDATE memories SET importance=min(0.95, importance+0.01) WHERE id=?",
                    (int(memory_id),),
                )
            # 记一次"这条又被提到过"
            try:
                con.execute(
                    "INSERT INTO memory_repeat_stats"
                    "(canonical_id, base_importance, confirmed_count, repeat_boost, "
                    "effective_importance, updated_at) "
                    "VALUES(?,?,1,0,?,strftime('%s','now')) "
                    "ON CONFLICT(canonical_id) DO UPDATE SET "
                    "confirmed_count=confirmed_count+1, updated_at=strftime('%s','now')",
                    (int(memory_id), 0.6, 0.6),
                )
            except sqlite3.Error:
                pass
            con.commit()
            return True
        except Exception:
            return False
        finally:
            try:
                con.close()
            except Exception:
                pass

    def similar_memory_id(self, text: str):
        norm = "".join((text or "").split())
        if not norm:
            return None
        con = self._conn()
        rows = con.execute(
            "SELECT id,text FROM memories WHERE status='active'"
        ).fetchall()
        con.close()
        for row in rows:
            other = "".join((row["text"] or "").split())
            if norm == other or (len(norm) > 8 and (norm in other or other in norm)):
                return row["id"]
        return None

    def exists_similar(self, text: str) -> bool:
        return self.similar_memory_id(text) is not None

    def add_pending(
        self,
        text,
        category="其他",
        tags=None,
        importance=0.6,
        confidence=0.5,
        reason="",
        payload=None,
    ):
        """入队时连同评估、逐字证据和原消息上下文一起保存，旧pending仍兼容。"""
        con = self._conn()
        cur = con.cursor()
        cur.execute(
            "INSERT INTO pending(text, category, tags, importance, confidence, reason, created_at, payload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                text,
                category,
                json.dumps(tags or [], ensure_ascii=False),
                importance,
                confidence,
                reason,
                datetime.now().strftime("%Y-%m-%d %H:%M"),
                json.dumps(payload or {}, ensure_ascii=False) if payload else "",
            ),
        )
        con.commit()
        rid = cur.lastrowid
        con.close()
        return rid

    def list_pending(self, limit=20):
        con = self._conn()
        rows = con.execute(
            "SELECT id, text, category, importance, confidence, reason, created_at, "
            "CASE WHEN payload IS NOT NULL AND payload<>'' THEN 1 ELSE 0 END AS has_payload "
            "FROM pending ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        con.close()
        return [dict(r) for r in rows]

    def list_eval_review(self, limit=20):
        con = self._conn()
        rows = con.execute(
            "SELECT m.id,m.text,m.category,e.retention,e.state,e.source_type,e.evidence,e.review_reason,e.confidence, "
            "CASE WHEN EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) THEN '拆分容器，待片段处理' "
            "WHEN e.state IN ('pending_eval','review') THEN '待核对内容或证据' "
            "WHEN e.state='split_container' THEN '拆分容器，待片段处理' "
            "ELSE '缺少淡忘期限，需确认起算依据与窗口' END AS review_issue "
            "FROM memories m JOIN memory_eval e ON e.memory_id=m.id "
            "WHERE m.status='active' AND (e.state IN ('pending_eval','review','split_container') OR "
            "EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) OR "
            "(e.state IN ('pending_eval','review','split_container'))) "
            "ORDER BY CASE WHEN (e.state IN ('pending_eval','review','split_container') OR EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id)) THEN 0 ELSE 1 END,m.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        con.close()
        return [dict(r) for r in rows]

    def review_duplicate_of(self, card):
        """仅复用同内容、同证据、同来源校验的复核项；事件不按字面去重。"""
        if card.get("category") in ("事件", "里程碑"):
            return None
        # 与add实际保存的状态对齐：无效或缺失评估会落pending_eval，
        # 同时不把未通过契约的证据伪装成已校验的内容。
        try:
            ev = self.validate_eval(card.get("eval"))
        except Exception:
            ev = None
        if ev is None:
            raw = card.get("eval") if isinstance(card.get("eval"), dict) else {}
            ev = {
                "state": "pending_eval",
                "evidence": str(raw.get("evidence") or ""),
                "evidence_check": raw.get("evidence_check")
                if isinstance(raw.get("evidence_check"), dict)
                else None,
            }
        if ev.get("state") not in ("review", "pending_eval"):
            return None
        check = ev.get("evidence_check") or {}

        def signature(value):
            return {
                k: value.get(k)
                for k in ("claim_owner", "declared_role", "issues", "quote_match")
            }

        con = self._conn()
        try:
            rows = con.execute(
                "SELECT m.id,c.details FROM memories m JOIN memory_eval e ON e.memory_id=m.id "
                "LEFT JOIN memory_evidence_check c ON c.memory_id=m.id "
                "WHERE m.source='auto' AND m.text=? AND m.category=? AND e.evidence=? "
                "AND (e.state IN ('review','pending_eval') OR "
                "(e.state='archived' AND EXISTS (SELECT 1 FROM memory_audit a "
                "WHERE a.memory_id=m.id AND a.event='eval_rejected'))) ORDER BY m.id",
                (
                    card["text"],
                    card.get("category") or "其他",
                    ev.get("evidence") or "",
                ),
            ).fetchall()
            for row in rows:
                prior = json.loads(row["details"] or "{}")
                if signature(prior) == signature(check):
                    return row["id"]
            return None
        finally:
            con.close()

    def record_review_repeat(self, memory_id, evidence_check):
        con = self._conn()
        try:
            con.execute(
                "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                (
                    memory_id,
                    "review_repeat_seen",
                    datetime.now().isoformat(timespec="seconds"),
                    json.dumps(evidence_check or {}, ensure_ascii=False),
                ),
            )
            con.commit()
        finally:
            con.close()

    def approve_eval(self, memory_id, eval_result, candidate_ids=None):
        ev = self.validate_eval(eval_result)
        if ev is None or ev.get("relation_type") == "revision":
            return None
        cand = set(candidate_ids or ev.get("candidate_ids") or [])
        if ev.get("relation_id"):
            if ev["relation_id"] not in cand:
                con = self._conn()
                con.execute(
                    "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES (?,?,?,?)",
                    (
                        memory_id,
                        "eval_approve_rejected_relation",
                        datetime.now().isoformat(timespec="seconds"),
                        f"relation_id={ev['relation_id']},candidates={sorted(cand)}",
                    ),
                )
                con.commit()
                con.close()
                return None
            con = self._conn()
            exists = con.execute(
                "SELECT 1 FROM memories WHERE id=? AND status='active'",
                (ev["relation_id"],),
            ).fetchone()
            con.close()
            if not exists:
                return None
        con = self._conn()
        try:
            row = con.execute(
                "SELECT id,status FROM memories WHERE id=?", (memory_id,)
            ).fetchone()
            if not row or row["status"] != "active":
                return None
            marked = con.execute(
                "SELECT 1 FROM memory_split_containers WHERE source_id=?", (memory_id,)
            ).fetchone()
            if marked and ev["state"] == "active":
                con.execute(
                    "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES (?,?,?,?)",
                    (
                        memory_id,
                        "split_container_approve_blocked",
                        datetime.now().isoformat(timespec="seconds"),
                        "拆分容器不能整条激活；请逐片段批准",
                    ),
                )
                con.commit()
                return None
            old_eval = con.execute(
                "SELECT evidence FROM memory_eval WHERE memory_id=?", (memory_id,)
            ).fetchone()
            if old_eval is None:
                return None
            expires = ev.get("valid_until")
            if (
                not expires
                and ev["retention"] in ("slow", "fast")
                and ev.get("window_days")
            ):
                expires = (
                    datetime.now() + timedelta(days=int(ev["window_days"]))
                ).isoformat(timespec="seconds")
            d = ev.get("direction") or {}
            con.execute(
                "UPDATE memory_eval SET retention=?,always_inject=?,expires_at=?,basis=?,window_days=?,state=?,"
                "source_type=?,confidence=?,evidence=?,review_reason=?,wake_cues=?,dir_subject=?,dir_object=?,"
                "dir_action=?,dir_mode=?,relation_type=?,relation_id=?,relation_detail=? WHERE memory_id=?",
                (
                    ev["retention"],
                    ev["always_inject"],
                    expires,
                    ev.get("basis"),
                    ev.get("window_days"),
                    ev["state"],
                    ev["source_type"],
                    ev["confidence"],
                    ev["evidence"],
                    ev.get("reason"),
                    json.dumps(ev.get("wake_cues") or [], ensure_ascii=False),
                    d.get("subject"),
                    d.get("object"),
                    d.get("action"),
                    ev.get("dir_mode"),
                    ev.get("relation_type"),
                    ev.get("relation_id"),
                    ev.get("relation_detail"),
                    memory_id,
                ),
            )
            self.write_retention_policy(con, memory_id, ev, expires)
            evidence_check = ev.get("evidence_check")
            if evidence_check and evidence_check.get("quote") == ev["evidence"]:
                con.execute(
                    "INSERT INTO memory_evidence_check(memory_id,details) VALUES(?,?) "
                    "ON CONFLICT(memory_id) DO UPDATE SET details=excluded.details",
                    (memory_id, json.dumps(evidence_check, ensure_ascii=False)),
                )
            else:
                con.execute(
                    "DELETE FROM memory_evidence_check WHERE memory_id=?", (memory_id,)
                )
                con.execute(
                    "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                    (
                        memory_id,
                        "evidence_check_invalidated",
                        datetime.now().isoformat(timespec="seconds"),
                        "重新批准未提供匹配当前引文的新检查；旧检查失效，未声明新引文已经验证",
                    ),
                )
            con.execute(
                "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES (?,?,?,?)",
                (
                    memory_id,
                    "eval_approved",
                    datetime.now().isoformat(timespec="seconds"),
                    f"state={ev['state']},retention={ev['retention']}",
                ),
            )
            con.commit()
            return ev
        finally:
            con.close()

    def reject_eval(self, memory_id, reason="manual_reject"):
        con = self._conn()
        con.execute("UPDATE memories SET status='archived' WHERE id=?", (memory_id,))
        con.execute(
            "UPDATE memory_eval SET state='archived',always_inject=0,review_reason=? WHERE memory_id=?",
            (str(reason)[:300], memory_id),
        )
        con.execute(
            "UPDATE memory_repeat_evidence SET eligible=0 WHERE canonical_id=?",
            (memory_id,),
        )
        con.execute(
            "UPDATE memory_repeat_stats SET confirmed_count=0,repeat_boost=0,effective_importance=base_importance WHERE canonical_id=?",
            (memory_id,),
        )
        con.execute(
            "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES (?,?,?,?)",
            (
                memory_id,
                "eval_rejected",
                datetime.now().isoformat(timespec="seconds"),
                str(reason)[:300],
            ),
        )
        con.commit()
        con.close()

    def audit_for(self, memory_id=None, limit=20):
        con = self._conn()
        if memory_id:
            rows = con.execute(
                "SELECT * FROM memory_audit WHERE memory_id=? ORDER BY id DESC LIMIT ?",
                (memory_id, limit),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM memory_audit ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        con.close()
        return [dict(r) for r in rows]

    @staticmethod
    def confirmation_visibility(payload, category, text, evaluation=None):
        """Confirming a fact never grants permission to share it."""
        if __package__:
            from .memory_safety import restrict, _CONFIDENTIAL
        else:
            from memory_safety import restrict, _CONFIDENTIAL
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                payload = {}
        payload = payload if isinstance(payload, dict) else {}
        level = restrict("private", _fallback_visibility(category))
        for source in (payload, payload.get("eval"), evaluation):
            if isinstance(source, dict):
                for field in ("visibility", "scene_visibility"):
                    level = restrict(level, source.get(field))
        return "secret" if _CONFIDENTIAL.search(text) else level

    @staticmethod
    def restrict_confirmed(con, mid, level):
        if __package__:
            from .memory_safety import tighten
        else:
            from memory_safety import tighten
        tighten(con, mid, level)

    def approve_pending(self, pending_id, eval_result=None):
        con = self._conn()
        row = con.execute("SELECT * FROM pending WHERE id=?", (pending_id,)).fetchone()
        con.close()
        if not row:
            return None
        payload = {}
        raw_payload = row["payload"] if "payload" in row.keys() else ""
        if raw_payload:
            try:
                payload = json.loads(raw_payload)
            except Exception:
                payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if eval_result is None and isinstance(payload.get("eval"), dict):
            eval_result = payload["eval"]
        checked = None
        if isinstance(eval_result, dict):
            checked = self.validate_eval(eval_result)
            if checked is not None:
                check = (
                    checked.get("evidence_check") or payload.get("evidence_check") or {}
                )
                # 缺逐字引文/说话人/匹配时，不允许自动变成 explicit 高置信；降为待核。
                if not check or not check.get("quote_match") or check.get("issues"):
                    checked["state"] = "pending_eval"
                    checked["always_inject"] = False
                    checked["source_type"] = "unknown"
                    checked["reason"] = (
                        str(checked.get("reason") or "")
                        + "；入队证据不完整或来源未通过校验，待核"
                    )[:500]
        if checked is None:
            checked = _default_eval(row["category"], "pending", row["text"])
            if eval_result is not None:
                checked.update(state="review", always_inject=False)
        checked["visibility"] = self.confirmation_visibility(
            payload, row["category"], row["text"], eval_result)
        mid = self.add(
            row["text"],
            category=row["category"],
            tags=json.loads(row["tags"] or "[]"),
            importance=row["importance"],
            source="pending",
            eval_result=checked,
        )
        try:
            check = (
                (checked or {}).get("evidence_check")
                or payload.get("evidence_check")
                or {}
            )
            source_turns = payload.get("source_turns") or []
            for m in check.get("matches") or []:
                if m.get("role") != "user":
                    continue
                idx = m.get("turn")
                if not isinstance(idx, int) or idx < 0 or idx >= len(source_turns):
                    continue
                turn = source_turns[idx]
                msg_id = turn.get("user_msg_id")
                if msg_id:
                    self.record_repeat_evidence(
                        mid,
                        "qq",
                        turn.get("session_id") or _owner_id(),
                        str(msg_id),
                        turn.get("user_sender_id") or _owner_id(),
                        turn.get("captured_at") or "",
                        str(check.get("quote") or ""),
                    )
        except Exception:
            pass
        con = self._conn()
        try:
            con.execute(
                "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                (
                    mid,
                    "pending_payload_consumed",
                    datetime.now().isoformat(timespec="seconds"),
                    json.dumps(
                        {
                            "pending_id": pending_id,
                            "had_payload": bool(payload),
                            "evidence_kept": bool(
                                checked and checked.get("evidence_check")
                            ),
                            "state": (checked or {}).get("state") or "pending_eval",
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            con.execute("DELETE FROM pending WHERE id=?", (pending_id,))
            con.commit()
        finally:
            con.close()
        return mid

    def reject_pending(self, pending_id):
        con = self._conn()
        cur = con.cursor()
        cur.execute("DELETE FROM pending WHERE id=?", (pending_id,))
        con.commit()
        changed = cur.rowcount
        con.close()
        return changed

    def expire_pending(self, days=7):
        from datetime import timedelta

        cutoff = (datetime.now() - timedelta(days=int(days))).strftime("%Y-%m-%d %H:%M")
        con = self._conn()
        cur = con.cursor()
        # 待整理默认 keep=1，旧 7 天清理不再直接删；只有明确 keep=0 的才清
        cur.execute("DELETE FROM pending WHERE created_at < ? AND keep=0", (cutoff,))
        con.commit()
        changed = cur.rowcount
        con.close()
        return changed

    def archive(self, memory_id):
        """Archive an unlocked entry and invalidate its reinforcement atomically.

        Args:
            memory_id: Existing memory identifier.

        Returns:
            Number of changed active entries.
        """
        con = self._conn()
        try:
            con.execute("BEGIN IMMEDIATE")
            cur = con.execute(
                "UPDATE memories SET status='archived' WHERE id=? AND protected=0 AND status='active' AND COALESCE(category,'') NOT IN ('约定','底线','关系','身份')",
                (memory_id,),
            )
            changed = cur.rowcount
            if changed:
                con.execute(
                    "UPDATE memory_eval SET state='archived',always_inject=0 WHERE memory_id=?",
                    (memory_id,),
                )
                con.execute(
                    "UPDATE memory_repeat_evidence SET eligible=0 WHERE canonical_id=?",
                    (memory_id,),
                )
                con.execute(
                    "UPDATE memory_repeat_stats SET confirmed_count=0,repeat_boost=0,effective_importance=base_importance WHERE canonical_id=?",
                    (memory_id,),
                )
                con.execute(
                    "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                    (
                        memory_id,
                        "manual_archived",
                        datetime.now().astimezone().isoformat(),
                        "Reinforcement invalidated; original text retained",
                    ),
                )
            con.commit()
            return changed
        finally:
            con.close()

    def recover(self, memory_id, history_days=7):
        """Temporarily recall an expired approved entry as history, never a live task.

        Args:
            memory_id: Previously approved memory archived by expiry maintenance.
            history_days: Bounded historical recall window, one to thirty days.

        Returns:
            Whether an expired entry was restored; rejects other archived sources.
        """
        if (
            isinstance(history_days, bool)
            or not isinstance(history_days, int)
            or not 1 <= history_days <= 30
        ):
            raise ValueError("invalid historical window")
        con = self._conn()
        try:
            con.execute("BEGIN IMMEDIATE")
            ev = con.execute(
                "SELECT * FROM memory_eval WHERE memory_id=?", (memory_id,)
            ).fetchone()
            row = con.execute(
                "SELECT status FROM memories WHERE id=?", (memory_id,)
            ).fetchone()
            last = con.execute(
                "SELECT event FROM memory_audit WHERE memory_id=? AND event IN "
                "('retention_expired','retention_history_expired','manual_archived','eval_rejected','automatic_review_discarded') "
                "ORDER BY id DESC LIMIT 1",
                (memory_id,),
            ).fetchone()
            container = con.execute(
                "SELECT 1 FROM memory_split_containers WHERE source_id=?", (memory_id,)
            ).fetchone()
            if (
                not ev
                or not row
                or row["status"] != "archived"
                or ev["state"] != "archived"
                or not last
                or last["event"]
                not in ("retention_expired", "retention_history_expired")
                or container
            ):
                return False
            now = datetime.now().astimezone()
            until = (now + timedelta(days=history_days)).isoformat(timespec="seconds")
            con.execute("UPDATE memories SET status='active' WHERE id=?", (memory_id,))
            con.execute(
                "UPDATE memory_eval SET state='recovered',always_inject=0 WHERE memory_id=?",
                (memory_id,),
            )
            # Preserve the original deadline; only historical availability changes.
            self.write_retention_policy(
                con, memory_id, {"valid_until": ev["expires_at"]}, ev["expires_at"]
            )
            con.execute(
                "UPDATE memory_retention_policy SET history_until=? WHERE memory_id=?",
                (until, memory_id),
            )
            con.execute(
                "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                (
                    memory_id,
                    "history_recovered",
                    now.isoformat(),
                    json.dumps(
                        {
                            "history_until": until,
                            "original_expires_at": ev["expires_at"],
                        }
                    ),
                ),
            )
            con.commit()
            return True
        finally:
            con.close()

    def update(
        self, memory_id, text=None, category=None, importance=None, protected=None
    ):
        con = self._conn()
        cur = con.cursor()
        row = cur.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
        if not row:
            con.close()
            return None
        cur.execute(
            "UPDATE memories SET text=?, category=?, importance=?, protected=? WHERE id=?",
            (
                text if text is not None else row["text"],
                category if category is not None else row["category"],
                importance if importance is not None else row["importance"],
                1 if (protected if protected is not None else row["protected"]) else 0,
                memory_id,
            ),
        )
        con.commit()
        con.close()
        return memory_id

    def delete(self, memory_id):
        con = self._conn()
        cur = con.cursor()
        cur.execute(
            "DELETE FROM associations WHERE a_id=? OR b_id=?", (memory_id, memory_id)
        )
        cur.execute("DELETE FROM memories WHERE id=?", (memory_id,))
        con.commit()
        changed = cur.rowcount
        con.close()
        return changed

    def episodes(self, limit=20):
        con = self._conn()
        rows = con.execute(
            "SELECT m.id, m.text, m.created_at FROM memories m "
            "LEFT JOIN memory_eval e ON e.memory_id=m.id "
            "WHERE m.status='active' AND m.protected=0 AND m.category='事件' "
            "AND (e.retention IS NULL OR e.retention NOT IN ('core','review')) "
            "AND (e.state IS NULL OR e.state='active') "
            "ORDER BY m.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        con.close()
        return [dict(r) for r in rows]

    def mark_consolidated(self, ids):
        if not ids:
            return []
        con = self._conn()
        eligible = []
        for mid in ids:
            row = con.execute(
                "SELECT m.status, e.retention, e.state FROM memories m "
                "LEFT JOIN memory_eval e ON e.memory_id=m.id WHERE m.id=?",
                (mid,),
            ).fetchone()
            if not row or row["status"] != "active":
                continue
            if row["retention"] in ("core", "review") or row["state"] in (
                "review",
                "archived",
                "recovered",
            ):
                con.execute(
                    "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES (?,?,?,?)",
                    (
                        mid,
                        "consolidate_skipped",
                        datetime.now().isoformat(timespec="seconds"),
                        f"retention={row['retention']},state={row['state']}",
                    ),
                )
                continue
            eligible.append(mid)
        con.executemany(
            "UPDATE memories SET status='consolidated' WHERE id=?",
            [(i,) for i in eligible],
        )
        con.commit()
        con.close()
        return eligible

    def decay(self, archive_days=90, min_hits=3, meme_days=365):
        from datetime import timedelta

        now = datetime.now()
        con = self._conn()
        if not self.eval_enabled:
            rows = con.execute(
                "SELECT m.id, m.category, m.created_at, m.last_hit_at, m.hit_count FROM memories m "
                "LEFT JOIN memory_eval e ON e.memory_id=m.id "
                "WHERE m.status='active' AND m.protected=0 "
                "AND (e.state IS NULL OR e.state NOT IN ('review','archived','pending_eval','split_container')) "
                "AND NOT EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id)"
            ).fetchall()
            archived = 0
            for row in rows:
                stamp = row["last_hit_at"] or row["created_at"]
                try:
                    dt = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
                except Exception:
                    continue
                is_meme = (row["category"] or "") == "梗"
                days = int(meme_days) if is_meme else int(archive_days)
                need_hits = 0 if is_meme else int(min_hits)
                if (
                    dt < now - timedelta(days=days)
                    and int(row["hit_count"] or 0) < need_hits
                ):
                    con.execute(
                        "UPDATE memories SET status='archived' WHERE id=?", (row["id"],)
                    )
                    archived += 1
            con.commit()
            con.close()
            return archived
        rows = con.execute(
            "SELECT m.id, m.category, m.created_at, m.last_hit_at, m.hit_count, m.importance, m.protected, "
            "e.retention, e.state, e.expires_at "
            "FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id "
            "WHERE m.status='active'"
        ).fetchall()
        archived = 0
        for row in rows:
            retention = row["retention"]
            state = row["state"]
            valid_eval = state is not None and retention is not None
            # 不完整评估：保守保留并留痕，不套旧规则
            if (state is not None or retention is not None) and not valid_eval:
                con.execute(
                    "INSERT INTO memory_audit(memory_id,event,at,detail) SELECT ?,?,?,? WHERE NOT EXISTS "
                    "(SELECT 1 FROM memory_audit WHERE memory_id=? AND event=? AND detail=?)",
                    (
                        row["id"],
                        "eval_incomplete_skipped",
                        now.isoformat(timespec="seconds"),
                        f"retention={retention},state={state}",
                        row["id"],
                        "eval_incomplete_skipped",
                        f"retention={retention},state={state}",
                    ),
                )
                continue
            if valid_eval:
                if state == "recovered":
                    ev = dict(
                        con.execute(
                            "SELECT * FROM memory_eval WHERE memory_id=?", (row["id"],)
                        ).fetchone()
                    )
                    until = self.retention_policy(con, row["id"], ev).get(
                        "history_until"
                    )
                    if (
                        until
                        and datetime.fromisoformat(until).astimezone()
                        <= now.astimezone()
                    ):
                        con.execute(
                            "UPDATE memories SET status='archived' WHERE id=?",
                            (row["id"],),
                        )
                        con.execute(
                            "UPDATE memory_eval SET state='archived',always_inject=0 WHERE memory_id=?",
                            (row["id"],),
                        )
                        con.execute(
                            "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                            (
                                row["id"],
                                "retention_history_expired",
                                now.isoformat(),
                                until,
                            ),
                        )
                        archived += 1
                    continue
                if retention == "core" or state in (
                    "review",
                    "archived",
                    "pending_eval",
                    "split_container",
                ):
                    continue
                # 遗忘曲线：不再看到期日，看现在还剩下多少。
                # 淡到硬下限才归档，中间的过程是连续的。
                strength = forgetting.load(con, row["id"])
                if strength is None:
                    strength = forgetting.seed(con, row["id"])
                if not strength or float(strength["half_life"] or 0) <= 0:
                    # 永久档或者没有强度记录，不动
                    continue
                rate = forgetting.retention_now(
                    strength["half_life"],
                    forgetting.parse_time(strength["last_recall_at"]),
                    now,
                )
                if rate >= forgetting.hard_floor():
                    continue
                con.execute(
                    "UPDATE memories SET status='archived' WHERE id=?",
                    (row["id"],),
                )
                con.execute(
                    "UPDATE memory_eval SET state='archived',always_inject=0 WHERE memory_id=?",
                    (row["id"],),
                )
                con.execute(
                    "UPDATE memory_repeat_evidence SET eligible=0 WHERE canonical_id=?",
                    (row["id"],),
                )
                con.execute(
                    "UPDATE memory_repeat_stats SET confirmed_count=0,repeat_boost=0,effective_importance=base_importance WHERE canonical_id=?",
                    (row["id"],),
                )
                con.execute(
                    "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                    (
                        row["id"],
                        "forgot",
                        now.isoformat(),
                        json.dumps(
                            {
                                "rate": rate,
                                "half_life_days": round(
                                    float(strength["half_life"]), 1
                                ),
                                "last_recall_at": strength["last_recall_at"],
                            },
                            ensure_ascii=False,
                        ),
                    ),
                )
                archived += 1
                continue
            # 无评估：旧规则，protected=1 仍不动
            if row["protected"]:
                continue
            stamp = row["last_hit_at"] or row["created_at"]
            try:
                dt = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
            except Exception:
                continue
            is_meme = (row["category"] or "") == "梗"
            days = int(meme_days) if is_meme else int(archive_days)
            need_hits = 0 if is_meme else int(min_hits)
            if (
                dt < now - timedelta(days=days)
                and int(row["hit_count"] or 0) < need_hits
            ):
                con.execute(
                    "UPDATE memories SET status='archived' WHERE id=?", (row["id"],)
                )
                archived += 1
        con.commit()
        con.close()
        return archived

    def find_conflict(self, text: str, evaluation=None):
        """只接受有候选集约束的显式冲突判断；共享四个字或出现否定词不证明冲突。

        无语义判断的手动写入仍由 add() 隔离到 pending_eval，绝不凭本函数自动激活。
        """
        ev = self.validate_eval(evaluation)
        if not ev or ev.get("relation_type") != "conflict":
            return None
        mid = ev.get("relation_id")
        if not mid or mid not in ev.get("candidate_ids", []):
            return None
        row = self.get(mid)
        return row if row and self.injectable(mid) else None

    def link(self, a_id, b_id, kind="related", weight=0.5, reason=""):
        if a_id == b_id:
            return
        con = self._conn()
        con.execute(
            "INSERT INTO associations(a_id, b_id, weight, kind, reason) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(a_id, b_id) DO UPDATE SET weight=excluded.weight, kind=excluded.kind, reason=excluded.reason",
            (a_id, b_id, weight, kind, reason),
        )
        con.commit()
        con.close()

    def auto_link(self, memory_id, limit=3):
        con = self._conn()
        row = con.execute(
            "SELECT category FROM memories WHERE id=?", (memory_id,)
        ).fetchone()
        if not row:
            con.close()
            return
        rows = con.execute(
            "SELECT id FROM memories WHERE status='active' AND id!=? AND category=? "
            "ORDER BY id DESC LIMIT ?",
            (memory_id, row["category"], limit),
        ).fetchall()
        try:
            for other in rows:
                con.execute(
                    "INSERT OR IGNORE INTO associations(a_id,b_id,weight,kind,reason) VALUES(?,?,0.4,'same_category','')",
                    (memory_id, other["id"]),
                )
            con.commit()
        finally:
            con.close()

    def related(self, ids, limit=5):
        if not ids:
            return []
        # 审核合并的来源边只作可追溯投影，不改写原始关联。
        # 对端也经过映射和当前状态检查，防止旧来源或review绕回注入。
        con = self._conn()
        try:
            mapping = {
                r["source_id"]: r["canonical_id"]
                for r in con.execute("SELECT * FROM cleanup_source_map")
            }
            bases = set(ids)
            for i in ids:
                try:
                    fr = con.execute(
                        "SELECT source_id FROM memory_fragments WHERE child_id=?", (i,)
                    ).fetchone()
                    if fr:
                        bases.add(fr["source_id"])
                except sqlite3.OperationalError:
                    pass
            roots = {self._cleanup_root(i, mapping) for i in bases} - {None}
            seeds = (
                roots
                | {i for i in mapping if self._cleanup_root(i, mapping) in roots}
                | bases
            )
            if not seeds:
                return []
            q = ",".join("?" * len(seeds))
            edges = con.execute(
                f"SELECT a_id,b_id FROM associations WHERE a_id IN ({q}) OR b_id IN ({q})",
                tuple(seeds) * 2,
            ).fetchall()
            targets = set()
            for edge in edges:
                for node in (edge["a_id"], edge["b_id"]):
                    root = self._cleanup_root(node, mapping)
                    if root is not None and root not in roots:
                        targets.add(root)
            try:
                fq = ",".join("?" * len(targets))
                for r in con.execute(
                    f"SELECT child_id FROM memory_fragments WHERE source_id IN ({fq}) "
                    "AND state='active' AND child_id IS NOT NULL",
                    tuple(targets),
                ):
                    targets.add(r["child_id"])
            except sqlite3.OperationalError:
                pass
            if not targets:
                return []
            q = ",".join("?" * len(targets))
            rows = con.execute(
                "SELECT m.id,m.text,m.category FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id "
                f"WHERE m.id IN ({q}) AND m.status='active' "
                "AND (e.state IS NULL OR e.state NOT IN ('review','archived','pending_eval','split_container')) "
                "AND NOT EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) "
                "ORDER BY m.id LIMIT ?",
                tuple(targets) + (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            con.close()

    @staticmethod
    def _cleanup_root(memory_id, mapping):
        seen = set()
        while memory_id in mapping:
            if memory_id in seen:
                return None
            seen.add(memory_id)
            memory_id = mapping[memory_id]
        return memory_id

    def cleanup_sources(self, memory_id, *, con=None):
        own_connection = con is None
        if own_connection:
            con = self._conn()
        mapping = {
            r["source_id"]: r["canonical_id"]
            for r in con.execute("SELECT * FROM cleanup_source_map")
        }
        try:
            fr = con.execute(
                "SELECT source_id FROM memory_fragments WHERE child_id=?", (memory_id,)
            ).fetchone()
        except sqlite3.OperationalError:
            fr = None
        if own_connection:
            con.close()
        if fr:
            source_id = fr["source_id"]
            root = self._cleanup_root(source_id, mapping)
            return sorted(
                (
                    {source_id}
                    | {
                        i
                        for i in mapping
                        if root is not None and self._cleanup_root(i, mapping) == root
                    }
                )
            )
        root = self._cleanup_root(memory_id, mapping)
        result = set(
            i
            for i in mapping
            if root is not None and self._cleanup_root(i, mapping) == root
        )
        try:
            con2 = self._conn() if own_connection else con
            has = con2.execute(
                "SELECT 1 FROM memory_fragments WHERE source_id=? LIMIT 1", (memory_id,)
            ).fetchone()
            if own_connection:
                con2.close()
            if has:
                result.add(memory_id)
        except sqlite3.OperationalError:
            pass
        return sorted(result)

    def _related_legacy_unused(self, ids, limit=5):
        """旧实现仅供差异核对；所有调用改走related。"""
        if not ids:
            return []
        q = ",".join("?" * len(ids))
        con = self._conn()
        if not self.eval_enabled:
            rows = con.execute(
                f"SELECT m.id, m.text, m.category FROM memories m "
                f"LEFT JOIN memory_eval e ON e.memory_id=m.id "
                f"WHERE m.status='active' AND (e.state IS NULL OR e.state NOT IN ('review','archived','pending_eval','split_container')) "
                f"AND NOT EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) "
                f"AND m.id IN ("
                f"SELECT CASE WHEN a_id IN ({q}) THEN b_id ELSE a_id END FROM associations "
                f"WHERE a_id IN ({q}) OR b_id IN ({q})) LIMIT ?",
                tuple(ids) * 3 + (limit,),
            ).fetchall()
            con.close()
            return [dict(r) for r in rows]
        rows = con.execute(
            f"SELECT m.id, m.text, m.category FROM memories m "
            f"LEFT JOIN memory_eval e ON e.memory_id=m.id "
            f"WHERE m.status='active' AND (e.state IS NULL OR e.state NOT IN ('review','archived','pending_eval','split_container')) "
            f"AND m.id IN ("
            f"SELECT CASE WHEN a_id IN ({q}) THEN b_id ELSE a_id END FROM associations "
            f"WHERE a_id IN ({q}) OR b_id IN ({q})) LIMIT ?",
            tuple(ids) * 3 + (limit,),
        ).fetchall()
        con.close()
        return [dict(r) for r in rows]

    def graph(self):
        con = self._conn()
        nodes = con.execute(
            "SELECT m.id, m.text, m.category, COALESCE(s.effective_importance,m.importance) AS importance, "
            "m.importance AS base_importance, COALESCE(s.confirmed_count,0) AS repeat_count, "
            "COALESCE(s.repeat_boost,0) AS repeat_boost, COALESCE(s.effective_importance,m.importance) AS effective_importance, "
            "m.protected, m.status, m.kind, m.mem_level, m.group_id FROM memories m LEFT JOIN memory_repeat_stats s ON s.canonical_id=m.id "
            "WHERE m.status IN ('active','consolidated')"
        ).fetchall()
        edges = con.execute(
            "SELECT a_id, b_id, weight, kind, reason FROM associations "
            "WHERE a_id IN (SELECT id FROM memories WHERE status IN ('active','consolidated')) "
            "AND b_id IN (SELECT id FROM memories WHERE status IN ('active','consolidated'))"
        ).fetchall()
        con.close()
        return {
            "nodes": [dict(n) for n in nodes],
            "edges": [dict(e) for e in edges],
        }

    def backfill_links(self):
        con = self._conn()
        rows = con.execute("SELECT id FROM memories WHERE status='active'").fetchall()
        con.close()
        for row in rows:
            self.auto_link(row["id"])

    def clear_kind(self, kind):
        con = self._conn()
        con.execute("DELETE FROM associations WHERE kind=?", (kind,))
        con.commit()
        con.close()

    def rebuild_same_category(self):
        self.clear_kind("same_category")
        con = self._conn()
        rows = con.execute("SELECT id FROM memories WHERE status='active'").fetchall()
        con.close()
        for row in rows:
            self.auto_link(row["id"])

    def semantic_candidates(self, memory_id, limit=8):
        con = self._conn()
        target = con.execute(
            "SELECT id, text, category FROM memories WHERE id=?", (memory_id,)
        ).fetchone()
        rows = con.execute(
            "SELECT id, text, category FROM memories WHERE status='active' AND id!=? LIMIT 200",
            (memory_id,),
        ).fetchall()
        con.close()
        if not target:
            return []
        base = set(
            (target["text"] or "")[i : i + 2]
            for i in range(max(0, len(target["text"] or "") - 1))
        )
        scored = []
        for row in rows:
            text = row["text"] or ""
            grams = set(text[i : i + 2] for i in range(max(0, len(text) - 1)))
            score = len(base & grams)
            if row["category"] == target["category"]:
                score += 1
            if score:
                scored.append((score, dict(row)))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [dict(x[1]) for x in scored[:limit]]

    def add_diary(self, date, text, time="", mood="", tags=None, source="agent"):
        """Save a complete diary entry, reusing an identical entry from its writer.

        Args:
            date: Explicit ISO calendar day.
            text: Complete reflection text.
            time: Optional display time.
            mood: Optional mood label, not a permanent personal fact.
            tags: Optional diary tags.
            source: Diary writer namespace.

        Returns:
            Existing or newly saved entry identifier.

        Raises:
            ValueError: If the day or complete text is invalid.
        """
        day = datetime.strptime(str(date), "%Y-%m-%d").strftime("%Y-%m-%d")
        text = str(text or "").strip()
        if day != date or not text or len(text) > 16000:
            raise ValueError("invalid_diary")
        con = self._conn()
        try:
            with con:
                con.execute("BEGIN IMMEDIATE")
                prior = con.execute(
                    "SELECT id FROM diary WHERE date=? AND text=? AND source=? ORDER BY id LIMIT 1",
                    (date, text, source),
                ).fetchone()
                if prior:
                    return prior[0]
                cur = con.execute(
                    "INSERT INTO diary(date,time,text,mood,tags,created_at,source) VALUES(?,?,?,?,?,?,?)",
                    (
                        date,
                        time,
                        text,
                        mood,
                        json.dumps(tags or [], ensure_ascii=False),
                        datetime.now().strftime("%Y-%m-%d %H:%M"),
                        source,
                    ),
                )
                return cur.lastrowid
        finally:
            con.close()

    def diary_by_dates(self, dates):
        if not dates:
            return []
        q = ",".join("?" * len(dates))
        con = self._conn()
        rows = con.execute(
            f"SELECT id, date, time, text, mood, tags, source, created_at FROM diary WHERE date IN ({q}) "
            "ORDER BY date, time",
            tuple(dates),
        ).fetchall()
        con.close()
        return [dict(r) for r in rows]

    def search_diary(self, query, limit=5):
        like = f"%{query}%"
        con = self._conn()
        rows = con.execute(
            "SELECT id, date, time, text, mood, tags FROM diary "
            "WHERE text LIKE ? OR date LIKE ? ORDER BY date DESC, time DESC LIMIT ?",
            (like, like, limit),
        ).fetchall()
        con.close()
        return [dict(r) for r in rows]

    def diary_dates(self):
        con = self._conn()
        rows = con.execute(
            "SELECT date, COUNT(*) AS n FROM diary GROUP BY date ORDER BY date"
        ).fetchall()
        con.close()
        return [dict(r) for r in rows]

    def diary_recent(self, limit=5):
        con = self._conn()
        rows = con.execute(
            "SELECT id, date, time, text, mood, tags FROM diary "
            "ORDER BY date DESC, time DESC LIMIT ?",
            (limit,),
        ).fetchall()
        con.close()
        return [dict(r) for r in rows]

    def import_diary(self, entries):
        added = 0
        con = self._conn()
        for e in entries:
            date = str(e.get("date") or "")
            text = str(e.get("text") or "").strip()
            if not date or not text:
                continue
            exists = con.execute(
                "SELECT 1 FROM diary WHERE date=? AND text=? LIMIT 1", (date, text)
            ).fetchone()
            if exists:
                continue
            con.execute(
                "INSERT INTO diary(date, time, text, source) VALUES (?, ?, ?, 'import')",
                (date, str(e.get("time") or ""), text),
            )
            added += 1
        con.commit()
        con.close()
        return added

    def touch(self, ids):
        if not ids:
            return
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        con = self._conn()
        con.executemany(
            "UPDATE memories SET hit_count=hit_count+1, last_hit_at=? WHERE id=?",
            [(now, i) for i in ids],
        )
        con.commit()
        con.close()

    def timeline(self, limit=30, strict=True):
        con = self._conn()
        if strict:
            rows = con.execute(
                "SELECT m.id, m.text, m.category, m.created_at, m.protected "
                "FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id "
                "WHERE m.status='active' "
                "AND NOT EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) "
                "ORDER BY m.created_at DESC"
            ).fetchall()
            con.close()
            out = []
            for row in rows:
                if self.injectable(row["id"]):
                    out.append(dict(row))
                if len(out) >= limit:
                    break
            return out
        rows = con.execute(
            "SELECT id, text, category, created_at, protected FROM memories "
            "WHERE status IN ('active','consolidated') ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        con.close()
        return [dict(r) for r in rows]

    def revision_snapshot(self, memory_id, connection=None):
        """Return a stable fact snapshot, excluding retrieval touch counters.

        Args:
            memory_id: Existing canonical fact identifier.
            connection: Optional transaction connection owned by the caller.

        Returns:
            Source and evaluation fingerprint, or None for a missing record.
        """
        con = connection or self._conn()
        try:
            row = con.execute(
                "SELECT * FROM memories WHERE id=?", (memory_id,)
            ).fetchone()
            if not row:
                return None
            memory = dict(row)
            for field in ("last_hit_at", "hit_count"):
                memory.pop(field, None)
            evaluation = con.execute(
                "SELECT * FROM memory_eval WHERE memory_id=?", (memory_id,)
            ).fetchone()
            evidence = con.execute(
                "SELECT details FROM memory_evidence_check WHERE memory_id=?",
                (memory_id,),
            ).fetchone()
            snapshot = {
                "memory": memory,
                "eval": dict(evaluation) if evaluation else {},
                "evidence_check": json.loads(evidence[0]) if evidence else {},
            }
            snapshot["fingerprint"] = hashlib.sha256(
                json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode()
            ).hexdigest()
            return snapshot
        finally:
            if connection is None:
                con.close()

    def recommendation_contested(self, mid):
        """Do not promote an older recommendation during an unresolved correction."""
        con = self._conn()
        try:
            rows = con.execute(
                "SELECT c.details FROM memory_eval e JOIN memories m ON m.id=e.memory_id "
                "JOIN memory_evidence_check c ON c.memory_id=m.id "
                "WHERE e.relation_id=? AND e.relation_type='revision' AND e.state='review' "
                "AND m.status='active' AND (e.expires_at IS NULL OR julianday(e.expires_at)>julianday(?))",
                (mid, datetime.now().astimezone().isoformat()),
            ).fetchall()
            if not rows:
                return False
            current = self.revision_snapshot(mid, con)
            if not current:
                return False
            for row in rows:
                detail = json.loads(row[0] or "{}")
                if (detail.get("contested_recommendation") == current["fingerprint"]
                        and detail.get("binding") == "server_original_message_v1"
                        and detail.get("quote_match") and not detail.get("issues")):
                    return True
            return False
        finally:
            con.close()

    def context_for_extract(self, turns, limit=8):
        """Offer bounded relevant old facts and server-owned revision snapshots.

        Args:
            turns: Actual extraction source turns.
            limit: Shared old-memory context limit; never exceeds eight.

        Returns:
            Relevant candidates followed by recent facts, without a model call.
        """
        import jieba

        limit = max(1, min(8, int(limit)))
        text = " ".join(str(t.get("user") or "") for t in turns)[-3000:]
        stop = {
            "你",
                    "现在",
            "以前",
            "原来",
            "以后",
            "喜欢",
            "不喜欢",
            "知道",
            "事情",
            "这个",
            "那个",
            "记得",
            "不是",
        }
        words = list(
            dict.fromkeys(
                w for w in jieba.cut(text) if len(w.strip()) >= 2 and w not in stop
            )
        )[:32]
        candidates = self.recall(words, limit=6) if words else []
        candidates += self.recent_for_extract(limit)
        result, seen = [], set()
        for memory in candidates:
            mid = memory["id"]
            if mid in seen or not self.injectable(mid):
                continue
            seen.add(mid)
            snapshot = self.revision_snapshot(mid)
            if snapshot:
                result.append(
                    {
                        "id": mid,
                        "text": memory["text"],
                        "category": memory["category"],
                        "revision_snapshot": snapshot,
                    }
                )
            if len(result) >= limit:
                break
        return result

    def apply_fact_revision(self, con, new_id, context):
        """Replace one current fact atomically while retaining its old evidence.

        Args:
            con: Caller-owned immediate write transaction.
            new_id: Already inserted and source-verified new fact.
            context: Server-prepared scope, source and old-snapshot context.

        Raises:
            ValueError: Source or target no longer matches the validated context.
        """
        old_id = context["old_id"]
        old = self.revision_snapshot(old_id, con)
        new = self.revision_snapshot(new_id, con)
        if (
            not old
            or old["fingerprint"] != context["expected"]
            or not new
            or new_id == old_id
        ):
            raise ValueError("revision_target_changed")
        source = context["source"]
        check = new["evidence_check"]
        ev = new["eval"]
        if (
            context.get("kind") != "replace_current"
            or ev.get("state") != "active"
            or ev.get("relation_type") != "revision"
            or ev.get("relation_id") != old_id
            or check.get("binding") != "server_original_message_v1"
            or check.get("claim_owner") != "user"
            or not check.get("quote_match")
            or check.get("issues")
            or not any(
                m.get("role") == "user"
                and str(m.get("user_msg_id")) == source["message_id"]
                and str(m.get("session_id")) == source["session_id"]
                and source["quote"] in str(m.get("quote") or "")
                for m in check.get("matches", [])
            )
        ):
            raise ValueError("revision_source_changed")
        old_ev, memory = old["eval"], old["memory"]
        if (
            memory["status"] != "active"
            or old_ev.get("state") != "active"
            or old_ev.get("always_inject")
            or memory["category"] in ("身份", "关系", "自我", "事件", "里程碑")
            or con.execute(
                "SELECT 1 FROM memory_split_containers WHERE source_id=?", (old_id,)
            ).fetchone()
        ):
            raise ValueError("revision_target_not_current")
        expiry = old_ev.get("expires_at")
        if (
            expiry
            and datetime.fromisoformat(expiry).astimezone()
            <= datetime.now().astimezone()
        ):
            raise ValueError("revision_target_expired")
        stats = con.execute(
            "SELECT * FROM memory_repeat_stats WHERE canonical_id=?", (old_id,)
        ).fetchone()
        old["repeat_stats_before"] = dict(stats) if stats else None
        now = datetime.now().astimezone().isoformat()
        con.execute(
            "INSERT INTO memory_fact_revisions(new_id,old_id,domain,scope,topic_anchor,effective_at,source_json,old_snapshot,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                new_id,
                old_id,
                context["domain"],
                context["scope"],
                context["topic_anchor"],
                context["effective_at"],
                json.dumps(source, ensure_ascii=False),
                json.dumps(old, ensure_ascii=False),
                now,
            ),
        )
        from .memory_safety import tighten
        tighten(con, new_id, memory.get("visibility"))
        con.execute("UPDATE memories SET status='superseded' WHERE id=?", (old_id,))
        con.execute(
            "UPDATE memory_eval SET state='archived',always_inject=0 WHERE memory_id=?",
            (old_id,),
        )
        con.execute("UPDATE memories SET supersedes=? WHERE id=?", (old_id, new_id))
        con.execute(
            "UPDATE memory_eval SET always_inject=0 WHERE memory_id=?", (new_id,)
        )
        con.execute(
            "UPDATE memory_repeat_evidence SET eligible=0 WHERE canonical_id=?",
            (old_id,),
        )
        con.execute(
            "UPDATE memory_repeat_stats SET confirmed_count=0,repeat_boost=0,effective_importance=base_importance,updated_at=? WHERE canonical_id=?",
            (now, old_id),
        )
        for mid, event in (
            (old_id, "fact_superseded"),
            (new_id, "fact_revision_applied"),
        ):
            con.execute(
                "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                (
                    mid,
                    event,
                    now,
                    json.dumps(
                        {"context": context, "old": old, "new_id": new_id},
                        ensure_ascii=False,
                    ),
                ),
            )

    def fact_versions(self, memory_id=None, topic="", limit=5):
        """Read confirmed revision history without reviving superseded facts.

        Args:
            memory_id: Optional fact identifier.
            topic: Literal object cue for an explicit historical query.
            limit: Maximum history links to return.

        Returns:
            Confirmed old/new versions, newest first, labeled by effective time.
        """
        if memory_id is None and not str(topic).strip():
            return []
        con = self._conn()
        try:
            rows = con.execute(
                "SELECT r.*,n.text AS current_text FROM memory_fact_revisions r JOIN memories n ON n.id=r.new_id ORDER BY r.effective_at DESC,r.new_id DESC"
            ).fetchall()
            found, linked = [], {memory_id} if memory_id is not None else set()
            for row in rows:
                r = dict(row)
                if (
                    memory_id is not None
                    and r["new_id"] not in linked
                    and r["old_id"] not in linked
                ):
                    continue
                if (
                    topic
                    and str(topic).strip() not in r["topic_anchor"]
                    and r["topic_anchor"] not in str(topic)
                ):
                    continue
                linked.update((r["old_id"], r["new_id"]))
                old = json.loads(r.pop("old_snapshot"))
                r["old_text"] = old["memory"]["text"]
                found.append(r)
                if len(found) >= max(1, min(5, int(limit))):
                    break
            return found
        finally:
            con.close()

    def fact_history_note(self, memory_id, query):
        """Add historical context only when the current query asks for it.

        Args:
            memory_id: Current injected fact identifier.
            query: Actual current user query.

        Returns:
            Bounded labeled history, packed within the same injection unit.
        """
        if not any(
            w in query
            for w in ("以前", "原来", "之前", "当时", "曾经", "历史", "改口前")
        ):
            return ""
        rows = self.fact_versions(memory_id=memory_id, limit=2)
        return "".join(
            f"；[此前历史，非当前认识；{r['effective_at']}改口] {r['old_text']}"
            for r in rows
            if r["topic_anchor"] in query
        )

    def recent_for_extract(self, limit=8):
        con = self._conn()
        rows = con.execute(
            "SELECT m.id,m.text,m.category FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id "
            "WHERE m.status='active' AND (e.state IS NULL OR e.state NOT IN ('review','archived','pending_eval','split_container')) "
            "AND NOT EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) "
            "ORDER BY m.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        con.close()
        return [dict(r) for r in rows]

    def event_candidates(self):
        """Read admitted event sources without using insertion time as event time.

        Returns:
            At most 1000 eligible event records with existing source evidence.
        """
        con = self._conn()
        try:
            rows = con.execute(
                "SELECT m.*,e.state AS event_eval_state,e.retention AS event_retention,c.details AS event_evidence_json FROM memories m "
                "JOIN memory_eval e ON e.memory_id=m.id "
                "LEFT JOIN memory_evidence_check c ON c.memory_id=m.id "
                "WHERE m.status='active' AND e.state IN ('active','recovered') "
                "AND m.category IN ('事件','里程碑') "
                "AND NOT EXISTS (SELECT 1 FROM memory_split_containers s WHERE s.source_id=m.id) "
                "ORDER BY m.id DESC LIMIT 1000"
            ).fetchall()
        finally:
            con.close()
        result = []
        for row in rows:
            item = dict(row)
            item["historical"] = item.pop("event_eval_state") == "recovered"
            item["retention"] = item.pop("event_retention")
            raw = item.pop("event_evidence_json")
            try:
                item["event_evidence"] = json.loads(raw or "{}")
            except (ValueError, TypeError):
                item["event_evidence"] = {}
            if self.injectable(item["id"]):
                result.append(item)
        return result

    def old_candidates(self, keywords, days=7, limit=1):
        from datetime import timedelta

        cutoff = (datetime.now() - timedelta(days=int(days))).strftime("%Y-%m-%d %H:%M")
        con = self._conn()
        if not self.eval_enabled:
            rows = con.execute(
                "SELECT m.id, m.text, m.category, m.last_hit_at FROM memories m "
                "LEFT JOIN memory_eval e ON e.memory_id=m.id "
                "WHERE m.status='active' AND m.protected=0 "
                "AND (e.state IS NULL OR e.state NOT IN ('review','archived','pending_eval','split_container')) "
                "AND NOT EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) "
                "AND (m.last_hit_at='' OR m.last_hit_at < ?) "
                "ORDER BY m.importance DESC, m.hit_count ASC LIMIT 60",
                (cutoff,),
            ).fetchall()
            con.close()
            picked = []
            for row in rows:
                if self.is_relevant(dict(row), keywords):
                    picked.append(dict(row))
                if len(picked) >= limit:
                    break
            return picked
        rows = con.execute(
            "SELECT m.id, m.text, m.category, m.last_hit_at, e.state "
            "FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id "
            "WHERE m.status='active' AND m.protected=0 "
            "AND (e.state IS NULL OR e.state IN ('active','recovered')) "
            "AND NOT EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) "
            "AND (e.retention IS NULL OR e.retention NOT IN ('core','review')) "
            "AND (m.last_hit_at='' OR m.last_hit_at < ?) "
            "ORDER BY m.importance DESC, m.hit_count ASC LIMIT 60",
            (cutoff,),
        ).fetchall()
        con.close()
        picked = []
        for row in rows:
            if self.is_relevant(dict(row), keywords):
                item = dict(row)
                item["historical"] = row["state"] == "recovered"
                picked.append(item)
            if len(picked) >= limit:
                break
        return picked

    def person_events(self, name, limit=5, session_id=_owner_id()):
        """只读检索本人私聊中原消息里明确出现该名字的句子；不跨群、不推断。"""
        name = str(name or "").strip()
        if not name or not self.legacy_db or not os.path.exists(self.legacy_db):
            return []
        escaped = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        try:
            con = sqlite3.connect(f"file:{self.legacy_db}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT id, msg_id, sender_id, session_id, session_kind, sender_name, ts, text FROM msg_archive "
                "WHERE sender_id=_owner_id() AND session_kind='private' "
                "AND session_id=? AND text LIKE ? ESCAPE '\\' "
                "ORDER BY ts DESC LIMIT ?",
                (
                    str(session_id or _owner_id()),
                    f"%{escaped}%",
                    max(1, min(int(limit or 5), 20)),
                ),
            ).fetchall()
            con.close()
            return [dict(r) for r in rows]
        except Exception:
            return []

    def quoted_recall_terms(self):
        """Read quoted anchors from eligible records without changing recall scores.

        Returns:
            Explicit quoted phrases, excluding greetings and unqualified sources.
        """
        con = self._conn()
        try:
            rows = con.execute(
                "SELECT m.text FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id "
                "WHERE m.status='active' AND (e.state IS NULL OR e.state IN ('active','recovered')) "
                "AND NOT EXISTS(SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id)"
            ).fetchall()
        finally:
            con.close()
        phrases = set()
        for row in rows:
            phrases.update(
                re.findall(r"[“\"‘]([^”\"’]{2,12})[”\"’]", row["text"] or "")
            )
        phrases -= {
            "今天",
            "昨天",
            "明天",
            "前天",
            "后天",
            "这个",
            "那个",
            "什么",
            "这里",
            "那里",
            "现在",
            "以前",
            "以后",
            "好的",
            "嗯嗯",
        }
        return sorted(phrases)

    def person_candidates(self):
        """从本人私聊原消息里的“叫X/兄弟叫X”抽取有出处的人名，供裸名识别。"""
        if not self.legacy_db or not os.path.exists(self.legacy_db):
            return {}
        out = {}
        try:
            con = sqlite3.connect(f"file:{self.legacy_db}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT id,text FROM msg_archive WHERE sender_id=_owner_id() "
                "AND session_kind='private' AND session_id=_owner_id() AND text LIKE '%叫%' ORDER BY ts DESC"
            ).fetchall()
            con.close()
        except Exception:
            return {}
        for row in rows:
            text = str(row["text"] or "")
            for name in re.findall(
                r"(?:兄弟|朋友|同事|同学|室友|邻居|妈妈|姐姐|哥哥|妹妹|弟弟)(?:的名字)?(?:叫做|名叫|叫)[\s“\"]*([\u4e00-\u9fa5]{2,6})(?=[\s，。！？、,.!?；;”\"]|$)",
                text,
            ):
                if name not in {"什么", "那个", "这个", "你"}:
                    out.setdefault(name, row["id"])
        return out

    @staticmethod
    def recall_eligible(memory, query):
        """Keep unverified historical summaries out of ordinary personal answers.

        Args:
            memory: Existing record, never modified by this policy.
            query: Actual query including a resolved explicit topic if available.

        Returns:
            Whether the record can answer this request. Explicit archive lookup
            may return the record with its original unverified scope intact.
        """
        if not str(memory.get("source") or "").startswith("quoted_self_record:"):
            return True
        return any(
            word in str(query or "")
            for word in (
                "旧摘要",
                "存档",
                "档案",
                "原记录",
                "清单",
                "那封信",
                "写过的信",
                "旧版",
            )
        )

    def is_relevant(self, item, keywords):
        hay = (item.get("text") or "") + " " + (item.get("category") or "")
        terms = list(dict.fromkeys(k for k in (keywords or []) if k))
        return bool(terms) and sum(k in hay for k in terms) >= (
            1 if len(terms) == 1 else 2
        )
