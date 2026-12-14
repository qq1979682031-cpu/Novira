"""Tentative episode state, expression background and wishes; no model or sending."""

import hashlib
try:
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id
import json
import math
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from .affect_intake import bind_affect_update, prepare_affect_context
from . import affect_obs as _obs
from . import affect_ledger as ledger
from . import time_facts

# 允许她"说出口"的门槛：不是绝对数值，是这一维自己量程的百分比。
# 用绝对值不行——哀从 0.03 起步、爱从 0.2 起步，同一个阈值会让爱天天达标、哀永远不达标。
# 0.30 大致等于：哀到 0.29、爱到 0.43、喜到 0.34 这样的水平，日常真被戳到就能到。
SPEAK_UP_AT = 0.30

def speak_up_at() -> float:
    """情绪多重才允许她说出来：面板「情绪」里可调。"""
    try:
        import json as _json
        from pathlib import Path as _P

        try:
            from .conf_path import conf_file as _conf_file
        except ImportError:
            from conf_path import conf_file as _conf_file

        path = _conf_file("affect_config.json")
        data = _json.loads(path.read_text(encoding="utf-8-sig"))
        return max(0.0, min(1.0, float(data.get("speak_up_at", SPEAK_UP_AT))))
    except Exception:
        return SPEAK_UP_AT



# 给她看的时候用中文，别把内部英文维度名塞进提示词。
_EMOTION_CN = {
    "joy": "高兴",
    "anger": "生气",
    "sadness": "难受",
    "fear": "害怕",
    "affection": "亲近",
    "aversion": "抵触",
    "desire": "想要",
}


def peak_strength(dims) -> float:
    """这一组情绪里，最强的那一维占它自己量程的多少（0~1）。"""
    top = 0.0
    for name, raw in (dims or {}).items():
        if name not in ledger.DIMS:
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        base = float(ledger.BASELINE.get(name, 0.0))
        ceiling = float(ledger.PROFILE[name][1])
        span = max(1e-6, ceiling - base)
        top = max(top, (value - base) / span)
    return top


# 新装的七情起点：平静、强度很淡。不预设高兴或难过，也不留空。
AFFECT_DEFAULT = {
    "primary": "calm",
    "intensity": 0.2,
    "valence": 0.12,
    "arousal": 0.25,
    "joy": 0.1,
    "anger": 0.03,
    "sadness": 0.03,
    "fear": 0.03,
    "affection": 0.2,
    "aversion": 0.03,
    "desire": 0.1,
}


class AffectState:
    """Keep evidence-backed appraisals separate from facts and relationships."""

    def __init__(
        self,
        path,
        *,
        enabled=False,
        mode="shadow",
        attention_seconds=7200,
        mood_seconds=1800,
        wish_seconds=7200,
    ):
        self.path = str(path)
        self.enabled = enabled is True
        self.mode = mode
        self.attention_seconds = attention_seconds
        self.mood_seconds = mood_seconds
        self.wish_seconds = wish_seconds
        if mode not in ("off", "shadow", "assist"):
            raise ValueError("invalid_affect_mode")
        for window in (attention_seconds, mood_seconds, wish_seconds):
            if type(window) is not int or not 0 < window <= 86400:
                raise ValueError("invalid_attention_window")
        if not self.enabled or self.mode == "off":
            return
        with closing(sqlite3.connect(self.path)) as c, c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS affect_episodes(
              id INTEGER PRIMARY KEY, scope_key TEXT NOT NULL, identity_json TEXT NOT NULL,
              emotion TEXT NOT NULL, target TEXT NOT NULL, appraisal TEXT NOT NULL,
              intensity TEXT NOT NULL, confidence REAL NOT NULL, context TEXT NOT NULL,
              state TEXT NOT NULL, topic_key TEXT NOT NULL, source_key TEXT NOT NULL,
              source_version TEXT NOT NULL, sources_json TEXT NOT NULL,
              occurred_at REAL NOT NULL, attention_until REAL NOT NULL,
              version INTEGER NOT NULL DEFAULT 1, previous_id INTEGER,
              resolved_at REAL, reappraised_at REAL, recorded_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS affect_source_claims(
              scope_key TEXT NOT NULL, source_identity TEXT NOT NULL, emotion TEXT NOT NULL,
              source_version TEXT NOT NULL, episode_id INTEGER NOT NULL,
              PRIMARY KEY(scope_key,source_identity,emotion));
            CREATE TABLE IF NOT EXISTS affect_wishes(
              id INTEGER PRIMARY KEY, reason_episode_id INTEGER UNIQUE NOT NULL,
              scope_key TEXT NOT NULL, kind TEXT NOT NULL, target TEXT NOT NULL,
              created_at REAL NOT NULL, expires_at REAL NOT NULL, state TEXT NOT NULL,
              cancel_condition TEXT NOT NULL, contact_event_id TEXT, finished_at REAL);
            CREATE TABLE IF NOT EXISTS affect_topics(
              scope_key TEXT NOT NULL, message_id TEXT NOT NULL, topic_key TEXT NOT NULL,
              occurred_at REAL NOT NULL, content_sha256 TEXT NOT NULL,
              PRIMARY KEY(scope_key,message_id));
            CREATE TABLE IF NOT EXISTS affect_audit(
              id INTEGER PRIMARY KEY, episode_id INTEGER, action TEXT NOT NULL,
              source_key TEXT, detail TEXT NOT NULL, at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS affect_current(
              scope_key TEXT PRIMARY KEY, identity_json TEXT NOT NULL,
              primary_emotion TEXT NOT NULL, intensity REAL NOT NULL,
              valence REAL NOT NULL, arousal REAL NOT NULL,
              joy REAL NOT NULL DEFAULT 0.1, anger REAL NOT NULL DEFAULT 0.03,
              sadness REAL NOT NULL DEFAULT 0.03, fear REAL NOT NULL DEFAULT 0.03,
              affection REAL NOT NULL DEFAULT 0.2, aversion REAL NOT NULL DEFAULT 0.03,
              desire REAL NOT NULL DEFAULT 0.1,
              updated_at REAL NOT NULL, basis_episode_id INTEGER,
              version INTEGER NOT NULL DEFAULT 1);
            """)
        with closing(sqlite3.connect(self.path)) as c, c:
            existing = {
                row[1] for row in c.execute("PRAGMA table_info(affect_current)")
            }
            for name, default in (
                ("joy", 0.1),
                ("anger", 0.03),
                ("sadness", 0.03),
                ("fear", 0.03),
                ("affection", 0.2),
                ("aversion", 0.03),
                ("desire", 0.1),
            ):
                if name not in existing:
                    c.execute(
                        f"ALTER TABLE affect_current ADD COLUMN {name} REAL NOT NULL DEFAULT {default}"
                    )
        self._migrate_wishes()
        ledger.ensure(self.path)

    def _migrate_wishes(self):
        """给愿望补上「绑定的是第几版事件」。

        改口会产生新版本的事件；愿望必须记住自己绑的是哪一版，
        否则旧愿望会跟着新版本继续存活。

        回填规则（不许用当前版本猜过去）：
        - 只有能核对到创建证据的才回填：事件只有第 1 版，且愿望是在该事件
          记录时前后同一瞬间创建的——那就是它当时绑的版本；
        - 其余一律留 NULL。NULL 在读取和提交两端都会被当成"版本未知"，
          旧动机因此停止执行，而不是被当成有效。
        """
        with closing(sqlite3.connect(self.path)) as c, c:
            cols = {row[1] for row in c.execute("PRAGMA table_info(affect_wishes)")}
            if "reason_version" not in cols:
                # 可空：不能给旧行塞一个默认版本冒充证据。
                c.execute("ALTER TABLE affect_wishes ADD COLUMN reason_version INTEGER")
            c.execute(
                "UPDATE affect_wishes SET reason_version=1 "
                "WHERE reason_version IS NULL AND EXISTS("
                "SELECT 1 FROM affect_episodes e WHERE e.id=affect_wishes.reason_episode_id "
                "AND e.version=1 AND e.recorded_at IS NOT NULL "
                "AND ABS(e.recorded_at - affect_wishes.created_at) <= 1.0)"
            )

    def _mood_taus(self):
        """批次卡用 mood_seconds 作为所有维度的衰减常数（与旧实现一致）。"""
        return {name: float(self.mood_seconds) for name in ledger.DIMS}

    def ensure_baseline(self, identity):
        """Create the stable baseline current-affect row once per scope."""
        if not self.enabled or self.mode == "off":
            return
        scope = self.scope(identity)
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.execute(
                "INSERT OR IGNORE INTO affect_current(scope_key,identity_json,primary_emotion,intensity,valence,arousal,joy,anger,sadness,fear,affection,aversion,desire,updated_at,basis_episode_id,version) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,1)",
                (
                    scope,
                    json.dumps(identity),
                    "calm",
                    0.2,
                    0.12,
                    0.25,
                    0.1,
                    0.03,
                    0.03,
                    0.03,
                    0.2,
                    0.03,
                    0.1,
                    datetime.now(UTC).timestamp(),
                ),
            )

    def _baseline_unit(self):
        return [
            {
                "kind": "mood",
                "episode_ids": [],
                "tone": "steady",
                "emotions": ["calm"],
                "strength": "low",
                "valence": 0.12,
                "arousal": 0.25,
                "dimensions": {
                    "joy": 0.1,
                    "anger": 0.03,
                    "sadness": 0.03,
                    "fear": 0.03,
                    "affection": 0.2,
                    "aversion": 0.03,
                    "desire": 0.1,
                },
                "baseline": True,
                "tentative": True,
            }
        ]

    @staticmethod
    def _background_kind(selected):
        """按实际选中的结构判断背景类型，不靠"有没有 units"猜。"""
        if not selected:
            return ""
        item = selected[0] if isinstance(selected[0], dict) else {}
        if item.get("baseline") is True:
            return "baseline_fallback"
        if item.get("kind") == "episode":
            return "episode_selected"
        if item.get("kind") == "mood":
            return "mood_fresh"
        return "units_empty"

    def _empty_reason(self, technical):
        if not self.enabled or self.mode != "assist":
            return "skipped_disabled(enabled=%s mode=%s)" % (self.enabled, self.mode)
        if technical:
            return "technical_skip"
        return "no_episode_no_mood"

    @staticmethod
    def scope(identity):
        """Return a server-bound namespace, never a model supplied scope.

        Args:
            identity: Current persona id/hash, owner id and private session id.

        Returns:
            Stable digest for an exact identity.
        """
        keys = ("persona_id", "persona_sha256", "owner_id", "session_id")
        if not isinstance(identity, dict) or any(
            not isinstance(identity.get(k), str) or not identity[k] for k in keys
        ):
            raise ValueError("identity_required")
        return hashlib.sha256(
            json.dumps([identity[k] for k in keys]).encode()
        ).hexdigest()

    def prepare(self, turns, identity, *, topic_key, observed_events=(), now=None):
        """Build source context and private revision snapshots from this state store."""
        clock = datetime.now(UTC).timestamp() if now is None else now
        priors = []
        if self.enabled and self.mode != "off":
            with closing(
                sqlite3.connect(Path(self.path).as_uri() + "?mode=ro", uri=True)
            ) as c:
                c.row_factory = sqlite3.Row
                rows = c.execute(
                    "SELECT * FROM affect_episodes WHERE scope_key=? AND topic_key=? "
                    "AND state IN ('current','eased') AND attention_until>? "
                    "ORDER BY occurred_at DESC,id DESC LIMIT 8",
                    (self.scope(identity), topic_key, clock),
                ).fetchall()
            for row in rows:
                priors.append(
                    dict(
                        identity,
                        id=str(row["id"]),
                        emotion=row["emotion"],
                        target=row["target"],
                        state=row["state"],
                        occurred_at=datetime.fromtimestamp(
                            row["occurred_at"], UTC
                        ).isoformat(),
                        summary=row["appraisal"],
                        version=row["version"],
                    )
                )
        prepared = prepare_affect_context(turns, identity, observed_events, priors)
        prepared["prior_versions"] = {p["id"]: p["version"] for p in priors}
        return prepared

    def _update_current(self, c, scope, identity, item, eid, occurred, topic_key=""):
        """把本条感受写成一笔可撤销贡献，再重放当前心境。

        事件身份用**来源集合**（与关键词/评估路径同一个构造），情绪不再进事件键：
        同一件事的多种感受是同一事件下的不同分量。
        """
        weights = {"mild": 0.3, "moderate": 0.55, "strong": 0.8}
        level = weights.get(str(item.get("intensity")), 0.45)
        target = str(item.get("emotion"))
        if target not in ledger.DIMS:
            target = "joy" if target == "surprise" else "affection"
        sources = [dict(x) for x in (item.get("sources") or [])]
        event_key = ledger.event_key_for_sources(sources) or str(
            topic_key or ("episode:%s" % eid)
        )
        ledger.note_event(
            c,
            scope=scope,
            event_key=event_key,
            occurred_at=float(occurred),
            source_kind="episode",
        )
        # 每条感受一笔贡献（batch_card:<emotion>）：各分量有自己的强度、依据
        # 和版本，缓和其中一种不会带走另一种。
        kind = "batch_card:%s" % target
        ledger.revoke(c, scope=scope, event_key=event_key, source_kind="keyword")
        ledger.supersede(
            c, scope=scope, event_key=event_key, source_kind="appraisal"
        )
        reading_id = ledger.add_reading(
            c,
            scope=scope,
            event_key=event_key,
            source_kind=kind,
            target=str(item.get("target") or ""),
            explanation=str(item.get("appraisal") or ""),
            event_vars={
                "emotion": target,
                "intensity": str(item.get("intensity") or ""),
                "context": str(item.get("context") or ""),
                "transition": str(item.get("transition") or ""),
                "confidence": float(item.get("confidence") or 0.0),
            },
            confidence=float(item.get("confidence") or 0.0),
            created_at=float(occurred),
            occurred_at=float(occurred),
            request_id="%s:%s" % (str(item.get("source_version") or ""), target),
        )
        ledger.put(
            c,
            scope=scope,
            event_key=event_key,
            source_kind=kind,
            dims={target: level},
            rate=level,
            tau=self._mood_taus(),
            target_mode="shape",
            tentative=False,
            applied_at=float(occurred),
            reading_id=reading_id,
            episode_id=eid,
            origin=str(item.get("appraisal") or "")[:80],
            allow_same_time=True,
        )
        ledger.rebuild(
            c,
            scope=scope,
            identity=identity,
            now=float(occurred),
            basis_episode_id=eid,
        )

    def _settle_transition(self, c, scope, identity, prior, transition, clock):
        """缓和/释怀只落到 prior 那一种感受上，同事件的其他感受保留。"""
        try:
            sources = [dict(x) for x in json.loads(prior["sources_json"] or "[]")]
        except (TypeError, ValueError):
            sources = []
        event_key = ledger.event_key_for_sources(sources)
        if not event_key:
            return
        emotion = str(prior["emotion"] or "")
        if emotion == "surprise":
            emotion = "joy"
        if emotion not in ledger.DIMS:
            emotion = "affection"
        kind = "batch_card:%s" % emotion
        if transition == "resolve":
            ledger.revoke(c, scope=scope, event_key=event_key, source_kind=kind)
        else:
            row = c.execute(
                "SELECT dims_json FROM affect_contributions WHERE scope_key=? "
                "AND event_key=? AND source_kind=? AND state='active'",
                (scope, event_key, kind),
            ).fetchone()
            if row:
                try:
                    dims = {
                        k: float(v) * 0.5
                        for k, v in json.loads(row[0] or "{}").items()
                    }
                except (TypeError, ValueError):
                    dims = {}
                if dims:
                    ledger.put(
                        c,
                        scope=scope,
                        event_key=event_key,
                        source_kind=kind,
                        dims=dims,
                        rate=0.5,
                        tau=self._mood_taus(),
                        target_mode="shape",
                        applied_at=float(clock),
                        reading_id=None,
                        origin="ease:halved",
                    )
        ledger.rebuild(c, scope=scope, identity=identity, now=float(clock))

    def apply(
        self,
        update,
        prepared,
        identity,
        *,
        topic_key,
        now=None,
        trace="",
        batch_id="",
        session_id="",
        message_id="",
    ):
        """Bind proposals again and record source-once changes in a transaction.

        Args:
            update: Untrusted affect_update from the existing extraction response.
            prepared: Server-prepared source map and offered prior episode snapshots.
            identity: Current independently obtained runtime identity.
            topic_key: Server-assigned event/topic boundary, never model text.
            now: Optional epoch for local replay.
            trace: 调用方持有的请求标识，逐层传下来；不用实例状态。

        Returns:
            Accepted ids, per-item refusal reasons, and per-item outcomes. No memory
            or relationship edits.
        """
        result = {
            "ids": [],
            "errors": [],
            "outcomes": [],
            "enabled": self.enabled and self.mode != "off",
        }
        # 第一步观测：事务外统一落库，避免和 BEGIN IMMEDIATE 抢锁。
        obs_events = []
        if not result["enabled"]:
            _obs.note(
                self.path,
                "apply",
                "skipped_disabled",
                trace=trace,
                detail="affect_enabled=false mode=%s" % self.mode,
                now=now,
            )
            return result
        clock = datetime.now(UTC).timestamp() if now is None else now
        scope = self.scope(identity)
        if (
            prepared.get("identity") != identity
            or not isinstance(topic_key, str)
            or not topic_key
        ):
            _obs.note(
                self.path,
                "apply",
                "identity_mismatch",
                trace=trace,
                detail="runtime_identity_or_topic_mismatch",
                now=clock,
            )
            raise ValueError("runtime_identity_or_topic_mismatch")
        bound = bind_affect_update(update, prepared)
        result["errors"].extend(bound["errors"])
        for _err in bound["errors"]:
            _code = str((_err or {}).get("code") or "")
            obs_events.append(
                (
                    "validate",
                    "validate_rejected",
                    "apply_precheck:%s" % _code,
                    {"error_code": _code, "item_index": (_err or {}).get("index")},
                )
            )
        if not bound["items"] and not bound["errors"]:
            obs_events.append(("validate", "no_candidate", "no_items_no_errors", {}))
        with closing(sqlite3.connect(self.path, timeout=10)) as c:
            c.row_factory = sqlite3.Row
            c.execute("BEGIN IMMEDIATE")
            try:
                for _idx, item in enumerate(bound["items"]):
                    sources = item["sources"]
                    topic_map = prepared.get("source_topic_keys")
                    if topic_map is not None and any(
                        topic_map.get(source["ref"]) != topic_key for source in sources
                    ):
                        result["errors"].append({"code": "source_topic_mismatch"})
                        obs_events.append(
                            ("validate", "identity_mismatch", "source_topic_mismatch", {})
                        )
                        continue
                    times = [
                        datetime.fromisoformat(x["occurred_at"]).timestamp()
                        for x in sources
                    ]
                    occurred = max(times)
                    if any(t > clock + 300 for t in times):
                        result["errors"].append({"code": "future_source"})
                        obs_events.append(
                            ("validate", "future_source", "source_time_ahead", {})
                        )
                        continue
                    atoms = [x["source_identity"] for x in sources]
                    used = [
                        c.execute(
                            "SELECT * FROM affect_source_claims WHERE scope_key=? AND source_identity=? AND emotion=?",
                            (scope, atom, item["emotion"]),
                        ).fetchone()
                        for atom in atoms
                    ]
                    if any(used):
                        ids = sorted({x["episode_id"] for x in used if x})
                        code = "source_already_observed"
                        if any(
                            x and x["source_version"] != item["source_version"]
                            for x in used
                        ):
                            code = "source_reused_or_version_changed"
                        c.execute(
                            "INSERT INTO affect_audit(episode_id,action,source_key,detail,at) VALUES(?,?,?,?,?)",
                            (ids[0], code, item["source_key"], json.dumps(ids), clock),
                        )
                        result["errors"].append({"code": code, "existing_ids": ids})
                        obs_events.append(
                            (
                                "apply",
                                "source_stale",
                                "%s existing=%s" % (code, ids),
                                {"existing_ids": ids},
                            )
                        )
                        continue
                    prior = None
                    if item["prior_id"] is not None:
                        prior = c.execute(
                            "SELECT * FROM affect_episodes WHERE id=? AND scope_key=?",
                            (item["prior_id"], scope),
                        ).fetchone()
                        if (
                            not prior
                            or prior["state"] not in ("current", "eased")
                            or prior["topic_key"] != topic_key
                        ):
                            result["errors"].append(
                                {"code": "prior_not_current_in_topic"}
                            )
                            result["outcomes"].append(
                                {
                                    "item_index": _idx,
                                    "verdict": "rejected",
                                    "code": "prior_not_current_in_topic",
                                }
                            )
                            obs_events.append(
                                (
                                    "apply",
                                    "rejected",
                                    "prior_not_current_in_topic",
                                    {
                                        "item_index": _idx,
                                        "error_code": "prior_not_current_in_topic",
                                        "prior_id": item["prior_id"],
                                    },
                                )
                            )
                            continue
                        offered = next(
                            (
                                p
                                for p in prepared.get("public", {}).get("prior", [])
                                if str(p.get("id")) == str(prior["id"])
                            ),
                            None,
                        )
                        if (
                            not offered
                            or offered.get("state") != prior["state"]
                            or offered.get("target") != prior["target"]
                            or prepared.get("prior_versions", {}).get(str(prior["id"]))
                            != prior["version"]
                        ):
                            result["errors"].append({"code": "prior_snapshot_changed"})
                            result["outcomes"].append(
                                {
                                    "item_index": _idx,
                                    "verdict": "rejected",
                                    "code": "prior_snapshot_changed",
                                }
                            )
                            obs_events.append(
                                (
                                    "apply",
                                    "rejected",
                                    "prior_snapshot_changed",
                                    {
                                        "item_index": _idx,
                                        "error_code": "prior_snapshot_changed",
                                        "prior_id": prior["id"],
                                    },
                                )
                            )
                            continue
                        if (
                            item["transition"] != "reappraise"
                            and item["emotion"] != prior["emotion"]
                        ):
                            result["errors"].append(
                                {"code": "transition_emotion_mismatch"}
                            )
                            result["outcomes"].append(
                                {
                                    "item_index": _idx,
                                    "verdict": "rejected",
                                    "code": "transition_emotion_mismatch",
                                }
                            )
                            obs_events.append(
                                (
                                    "apply",
                                    "rejected",
                                    "transition_emotion_mismatch",
                                    {
                                        "item_index": _idx,
                                        "error_code": "transition_emotion_mismatch",
                                        "emotion": item["emotion"],
                                        "transition": item["transition"],
                                    },
                                )
                            )
                            continue
                        if occurred <= prior["occurred_at"]:
                            result["errors"].append({"code": "transition_not_newer"})
                            result["outcomes"].append(
                                {
                                    "item_index": _idx,
                                    "verdict": "rejected",
                                    "code": "transition_not_newer",
                                }
                            )
                            obs_events.append(
                                (
                                    "apply",
                                    "rejected",
                                    "transition_not_newer",
                                    {
                                        "item_index": _idx,
                                        "error_code": "transition_not_newer",
                                        "prior_id": prior["id"],
                                    },
                                )
                            )
                            continue
                    effective = (
                        item["confidence"] >= 0.7
                        and (
                            item["context"] == "actual"
                            or item["context"] == "joke"
                            and item["emotion"] == "joy"
                        )
                        and occurred + self.attention_seconds > clock
                        and all(t + self.attention_seconds > clock for t in times)
                    )
                    if prior and not effective:
                        result["errors"].append(
                            {"code": "uncertain_transition_observe_only"}
                        )
                        result["outcomes"].append(
                            {
                                "item_index": _idx,
                                "verdict": "rejected",
                                "code": "uncertain_transition_observe_only",
                            }
                        )
                        obs_events.append(
                            (
                                "apply",
                                "rejected",
                                "uncertain_transition_observe_only",
                                {
                                    "item_index": _idx,
                                    "error_code": "uncertain_transition_observe_only",
                                    "prior_id": prior["id"],
                                    "confidence": float(item["confidence"]),
                                },
                            )
                        )
                        continue
                    if prior and item["transition"] in ("ease", "resolve"):
                        state = "eased" if item["transition"] == "ease" else "resolved"
                        c.execute(
                            "UPDATE affect_episodes SET state=?,version=version+1,resolved_at=? WHERE id=?",
                            (
                                state,
                                occurred
                                if state == "resolved"
                                else prior["resolved_at"],
                                prior["id"],
                            ),
                        )
                        eid = prior["id"]
                        # 缓和/释怀必须落到对应贡献上，否则会继续按旧有效贡献投影。
                        self._settle_transition(
                            c, scope, identity, prior, item["transition"], clock
                        )
                    else:
                        if prior:
                            c.execute(
                                "UPDATE affect_episodes SET state='reappraised',version=version+1,reappraised_at=? WHERE id=?",
                                (occurred, prior["id"]),
                            )
                        eid = c.execute(
                            "INSERT INTO affect_episodes(scope_key,identity_json,emotion,target,appraisal,intensity,confidence,context,state,topic_key,source_key,source_version,sources_json,occurred_at,attention_until,previous_id,recorded_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                scope,
                                json.dumps(identity),
                                item["emotion"],
                                item["target"],
                                item["appraisal"],
                                item["intensity"],
                                item["confidence"],
                                item["context"],
                                "current" if effective else "observed",
                                topic_key,
                                item["source_key"],
                                item["source_version"],
                                json.dumps(sources, ensure_ascii=False),
                                occurred,
                                occurred + self.attention_seconds,
                                prior["id"] if prior else None,
                                clock,
                            ),
                        ).lastrowid
                    for atom in atoms:
                        c.execute(
                            "INSERT INTO affect_source_claims VALUES(?,?,?,?,?)",
                            (scope, atom, item["emotion"], item["source_version"], eid),
                        )
                    if (
                        item["confidence"] >= 0.7
                        and item["context"] in ("actual", "joke")
                        and item["transition"] not in ("ease", "resolve")
                    ):
                        self._update_current(
                            c, scope, identity, item, eid, clock, topic_key
                        )
                    if prior:
                        c.execute(
                            "UPDATE affect_wishes SET state='cancelled',finished_at=? WHERE reason_episode_id=? AND state IN ('pending','offered')",
                            (clock, prior["id"]),
                        )
                    wish = item.get("wish")
                    if (
                        effective
                        and wish
                        and (not prior or item["transition"] == "reappraise")
                    ):
                        c.execute(
                            "INSERT OR IGNORE INTO affect_wishes(reason_episode_id,scope_key,kind,target,created_at,expires_at,state,cancel_condition,reason_version) VALUES(?,?,?,?,?,?,'pending',?,?)",
                            (
                                eid,
                                scope,
                                wish["kind"],
                                wish["target"],
                                occurred,
                                occurred
                                + min(self.wish_seconds, self.attention_seconds),
                                "episode_resolved_or_reappraised;scope_changed;explicit_cancel;expiry",
                                self._episode_version(c, eid),
                            ),
                        )
                    c.execute(
                        "INSERT INTO affect_audit(episode_id,action,source_key,detail,at) VALUES(?,?,?,?,?)",
                        (
                            eid,
                            item["transition"] if effective else "observe_only",
                            item["source_key"],
                            json.dumps(
                                {
                                    "tentative": True,
                                    "semantic_verified": False,
                                    "proposal_key": item["proposal_key"],
                                    "appraisal": item["appraisal"],
                                    "sources": sources,
                                },
                                ensure_ascii=False,
                            ),
                            clock,
                        ),
                    )
                    obs_events.append(
                        (
                            "apply",
                            "accepted" if effective else "observed_only",
                            "emotion=%s transition=%s confidence=%.2f context=%s"
                            % (
                                item["emotion"],
                                item["transition"],
                                float(item["confidence"]),
                                item["context"],
                            ),
                            {
                                "episode_id": eid,
                                "emotion": item["emotion"],
                                "target": item["target"],
                                "transition": item["transition"],
                                "effective": bool(effective),
                                "confidence": float(item["confidence"]),
                                "prior_id": prior["id"] if prior else None,
                                "has_wish": bool(item.get("wish")),
                            },
                        )
                    )
                    result["ids"].append(eid)
                    result["outcomes"].append(
                        {
                            "item_index": _idx,
                            "verdict": "accepted" if effective else "observed",
                            "code": (
                                item["transition"]
                                if effective
                                else "observed_only"
                            ),
                            "episode_id": eid,
                            "emotion": item["emotion"],
                            "transition": item["transition"],
                        }
                    )
                c.commit()
            except Exception:
                c.rollback()
                # 回滚后不写任何"拟成功"记录，只留一条回滚标记。
                _obs.note(
                    self.path,
                    "apply",
                    "rollback",
                    trace=trace,
                    batch_id=batch_id,
                    session_id=session_id,
                    message_id=message_id,
                    detail="transaction_rolled_back items=%d" % len(bound["items"]),
                    now=clock,
                )
                raise
        for _stage, _code, _detail, _extra in obs_events:
            _obs.note(
                self.path,
                _stage,
                _code,
                detail=_detail,
                now=clock,
                trace=trace,
                batch_id=batch_id,
                session_id=session_id,
                message_id=message_id,
                extra=_extra,
            )
        return result

    def _source_excerpt(self, sources):
        """Resolve an unambiguous private source without changing the ledger.

        Args:
            sources: Coordinates saved with an emotional event.

        Returns:
            A verified original-text excerpt and its coordinates, or None.
        """
        if not isinstance(sources, list):
            return None
        try:
            with closing(
                sqlite3.connect(
                    Path(self.path).resolve().as_uri() + "?mode=ro", uri=True
                )
            ) as con:
                con.row_factory = sqlite3.Row
                for source in sources:
                    if not isinstance(source, dict):
                        continue
                    owner = str(source.get("owner_id") or "")
                    message = str(source.get("message_id") or "")
                    session = str(source.get("session_id") or "")
                    platform = str(source.get("platform") or "").lower()
                    if not all((owner, message, session, platform)):
                        continue
                    # Legacy QQ coordinates used a UMO; the intake ledger uses a peer ID.
                    if session != owner and (
                        ":FriendMessage:" not in session
                        or session.rsplit(":FriendMessage:", 1)[-1] != owner
                    ):
                        continue
                    aliases = (
                        {"qq", "aiocqhttp", "onebot", "onebot11"}
                        if platform in {"qq", "aiocqhttp", "onebot", "onebot11"}
                        else {platform}
                    )
                    rows = con.execute(
                        "SELECT source_key,platform,owner_id,session_id,session_kind,"
                        "message_id,text,text_sha256,conflict FROM source_events "
                        "WHERE owner_id=? AND message_id=?",
                        (owner, message),
                    ).fetchall()
                    matches = [
                        row
                        for row in rows
                        if str(row["platform"]).lower() in aliases
                        and row["session_kind"] == "private"
                        and str(row["session_id"]) in {session, owner}
                    ]
                    if len(matches) != 1 or matches[0]["conflict"]:
                        continue
                    row = matches[0]
                    original = str(row["text"] or "")
                    if (
                        not original
                        or hashlib.sha256(original.encode("utf-8")).hexdigest()
                        != row["text_sha256"]
                    ):
                        continue
                    return {
                        "text": original[:180],
                        "excerpted": len(original) > 180,
                        "source_key": str(row["source_key"]),
                        "message_id": message,
                        "owner_id": owner,
                        "session_id": str(row["session_id"]),
                        "platform": str(row["platform"]),
                    }
        except (OSError, sqlite3.Error, TypeError, ValueError):
            return None
        return None

    def _events_from_rows(self, rows):
        """把事件行转成注入用的结构（谁、什么感受、为什么、什么时候）。"""
        events = []
        for r in rows or []:
            try:
                _sources = json.loads(r["sources_json"] or "[]")
            except (TypeError, ValueError):
                _sources = []
            events.append(
                {
                    "id": int(r["id"]),
                    "emotion": str(r["emotion"]),
                    "target": str(r["target"]),
                    "reason": str(r["appraisal"])[:120],
                    "source_excerpt": self._source_excerpt(_sources),
                    "occurred_at": float(r["occurred_at"]),
                    # 感受成形时刻与消息发出时刻不是一回事，分开留证据。
                    "recorded_at": float(r["recorded_at"] or 0) or None,
                    # 事情本身发生的时刻：保留精度与来源时区，没有就是没有。
                    "event_time": self._declared_event_time(
                        _sources, anchor_ts=float(r["occurred_at"])
                    ),
                    # 各来源各自的时间依据：冲突时要能看出打了什么。
                    "event_time_basis": self._declared_event_basis(
                        _sources, anchor_ts=float(r["occurred_at"])
                    ),
                    "eased": str(r["state"]) == "eased",
                    "reading_version": int(r["version"]),
                    "source_refs": [
                        source.get("source_identity")
                        for source in _sources
                        if source.get("source_identity")
                    ],
                    "tentative": True,
                }
            )
        return events

    def context(self, identity, *, topic_key, technical=False, now=None):
        """两类材料：整体心境（贡献投影）与当前话题的具体事件。

        之前这里两处提前返回，把"按话题找事件"整段挡死。现在两条路都通：
        心境一定按投影读，事件只在 topic 命中且未过期时才出。

        Returns:
            最多两类材料，带可追溯 ID、有限长度原因与来源引用。
        """
        if not self.enabled or self.mode != "assist" or technical:
            return []
        clock = datetime.now(UTC).timestamp() if now is None else float(now)
        scope = self.scope(identity)
        out = []
        try:
            with closing(
                sqlite3.connect(Path(self.path).as_uri() + "?mode=ro", uri=True)
            ) as c:
                c.row_factory = sqlite3.Row
                # 1) 整体心境：用第二步的重放结果，不看单行时间戳。
                try:
                    proj = ledger.project(c, scope=scope, now=clock)
                    mood = self._mood_unit(c, scope, proj, clock)
                    if mood:
                        out.append(mood)
                except Exception:
                    pass
                # 2) 具体事件：优先认当前话题；话题对不上，就退到最近两小时内
                #    真正发生过的那件事。
                #    以前只认话题命中，实际跑起来几乎不命中——于是她手上永远
                #    只有一串数字，说出口就只能"有点沉""有点松"这种量表词。
                #    那是 AI 腔的源头：输入里只有维度，输出就只剩维度。
                events = []
                if topic_key:
                    rows = c.execute(
                        "SELECT * FROM affect_episodes WHERE scope_key=? AND topic_key=? "
                        "AND state IN ('current','eased') AND occurred_at<=? AND attention_until>? "
                        "ORDER BY occurred_at DESC,id DESC LIMIT 4",
                        (scope, str(topic_key), clock, clock),
                    ).fetchall()
                    events = self._events_from_rows(rows[:2])
                if not events:
                    rows = c.execute(
                        "SELECT * FROM affect_episodes WHERE scope_key=? "
                        "AND state IN ('current','eased') AND occurred_at<=? AND attention_until>? "
                        "ORDER BY occurred_at DESC,id DESC LIMIT 2",
                        (scope, clock, clock),
                    ).fetchall()
                    events = self._events_from_rows(rows)
                if events:
                    out.append({"kind": "episode", "events": events})
        except (sqlite3.Error, OSError):
            return out
        return out[:2]

    @staticmethod
    def _ts_of_iso(raw):
        """把来源里的 ISO 时刻换成时间戳；拿不准就 None。"""
        if raw in (None, ""):
            return None
        try:
            return datetime.fromisoformat(str(raw)).timestamp()
        except (TypeError, ValueError):
            return None

    def _event_time_candidates(self, sources, *, anchor_ts=None):
        """把每条来源的时间读成候选，保留各自出处。

        Returns:
            ``[(ref, fact)]``，按来源顺序；读不出来的不进来。
        """
        out = []
        for pos, source in enumerate(sources or []):
            if not isinstance(source, dict):
                continue
            raw = source.get("event_time")
            if raw in (None, ""):
                raw = source.get("event_occurred_at")
            if raw in (None, ""):
                continue
            anchor = anchor_ts
            if anchor is None:
                anchor = self._ts_of_iso(source.get("occurred_at"))
            # 读回不许升级来源标记：老记录没标就给明确的兼容值 legacy。
            origin = "legacy"
            if isinstance(raw, dict):
                origin = str(raw.get("origin") or "legacy")
            fact = time_facts.parse(raw, anchor_ts=anchor, origin=origin)
            if not time_facts.usable(fact):
                continue
            ref = str(source.get("ref") or source.get("source_identity") or pos)
            out.append((ref, fact))
        return out

    def _declared_event_time(self, sources, *, anchor_ts=None):
        """多个来源指向同一件事时，取唯一一致的时间事实；冲突就保持未知。

        以前这里是"遇到第一个能用的就返回"，于是把来源列表顺序（bind 阶段
        按哈希排序）变成了结论。现在：全部一致才采用，冲突一律 None，
        冲突明细由 :meth:`_declared_event_basis` 另外保留给人看。
        """
        candidates = self._event_time_candidates(sources, anchor_ts=anchor_ts)
        if not candidates:
            return None
        facts = [fact for _, fact in candidates]
        if not time_facts.one_distinct(facts):
            return None
        chosen = min(
            candidates,
            key=lambda row: (
                row[1].get("precision") != time_facts.PRECISION_MINUTE,
                row[0],
                json.dumps(row[1], sort_keys=True, ensure_ascii=False),
            ),
        )
        fact = dict(chosen[1])
        fact["basis"] = sorted({ref for ref, _ in candidates})
        return fact

    def _declared_event_basis(self, sources, *, anchor_ts=None):
        """保留每条来源各自的时间依据（冲突时给渲染层用）。"""
        return [
            {"ref": ref, "date": fact.get("date"), "clock": fact.get("clock"),
             "precision": fact.get("precision"), "origin": fact.get("origin")}
            for ref, fact in self._event_time_candidates(sources, anchor_ts=anchor_ts)
        ]

    def _declared_event_ts(self, sources, *, anchor_ts=None):
        """兼容旧调用：返回时间戳。日期精度时给的是当地零点，**不可用于渲染**。"""
        fact = self._declared_event_time(sources, anchor_ts=anchor_ts)
        if fact is None:
            return None
        ts = fact.get("ts")
        return None if ts is None else float(ts)

    def _event_time_text(self, event, clock):
        """三个时间分开写：消息何时发出、感受何时成形、事情本身何时发生。

        模型之前只看到一个绝对时刻，于是把"很久以前的事"当成刚发生的。
        事情本身只有日期时就说钟点未记录，不补 00:00；没有就直说没有。
        """
        parts = []
        sent = event.get("occurred_at")
        formed = event.get("recorded_at")
        happened = event.get("event_time")
        if not time_facts.usable(happened) and event.get("event_occurred_at") not in (
            None,
            "",
        ):
            # 兼容旧调用：传进来的可能是 epoch 或 ISO，精度由 time_facts 判。
            happened = time_facts.parse(
                event.get("event_occurred_at"), anchor_ts=sent, origin="source"
            )
        if sent is not None:
            try:
                parts.append(
                    "消息发于 " + time_facts.render_instant(clock, float(sent))
                )
            except (TypeError, ValueError):
                pass
        if formed:
            try:
                if sent is None or abs(float(formed) - float(sent)) >= 60:
                    parts.append(
                        "感受形成于 " + time_facts.render_instant(clock, float(formed))
                    )
            except (TypeError, ValueError):
                pass
        if not time_facts.usable(happened):
            basis = event.get("event_time_basis") or []
            if len(basis) > 1:
                # 来源之间时间打架：不按列表首项定案，明说矛盾并列出各自说法。
                parts.append(
                    "来源给的事情时间互相矛盾（%s），不取其中一条，当未知"
                    % "／".join(
                        "%s%s" % (
                            b.get("date") or "未知",
                            " " + str(b.get("clock")) if b.get("clock") else "",
                        )
                        for b in basis
                    )
                )
            else:
                parts.append("事情本身发生的时间未记录，不要当成刚刚")
        else:
            parts.append("事情发生在 " + time_facts.render_fact(clock, happened))
        return "；".join(parts)

    def _mood_unit(self, c, scope, proj, clock):
        """把投影结果变成心境材料，并逐项带上依据。"""
        values = dict((proj or {}).get("values") or {})
        used_ids = [row["id"] for row in (proj or {}).get("contributions") or []]
        if not values or not used_ids:
            return None
        # 情绪都回落到基线附近，就别占一行位置了：
        # 平静的时候不该白占预算，也不该让她每轮都读一串 0.03。
        # 门槛用「占自己量程的百分比」，跟说出口那条一致。
        if peak_strength(values) < 0.10:
            return None
        basis = []
        try:
            marks = ",".join("?" for _ in used_ids)
            rows = c.execute(
                "SELECT event_key,source_kind,reading_id,episode_id,applied_at "
                "FROM affect_contributions WHERE scope_key=? AND state='active' "
                "AND id IN (%s) ORDER BY applied_at DESC,id DESC" % marks,
                (scope, *used_ids),
            ).fetchall()
        except sqlite3.Error:
            rows = []
        newest = None
        for r in rows:
            try:
                t = float(r["applied_at"] or 0)
            except (TypeError, ValueError):
                continue
            if newest is None or t > newest:
                newest = t
            basis.append(
                {
                    "event_key": str(r["event_key"]),
                    "source_kind": str(r["source_kind"]),
                    "reading_id": r["reading_id"],
                    "episode_id": r["episode_id"],
                }
            )
        return {
            "kind": "mood",
            "episode_ids": [b["episode_id"] for b in basis if b["episode_id"]],
            "emotions": [str((proj or {}).get("primary") or "")],
            "strength": "high"
            if float((proj or {}).get("intensity") or 0) >= 0.7
            else "medium"
            if float((proj or {}).get("intensity") or 0) >= 0.4
            else "low",
            "dimensions": values,
            "age_seconds": None if newest is None else max(0.0, clock - newest),
            "basis": basis,
            "tentative": True,
        }

    @staticmethod
    def _episode_version(c, episode_id):
        """读事件的当前版本；读不到按第 1 版处理，不猜更高版本。"""
        try:
            row = c.execute(
                "SELECT version FROM affect_episodes WHERE id=?", (episode_id,)
            ).fetchone()
        except sqlite3.Error:
            return 1
        if not row:
            return 1
        try:
            return max(1, int(row[0]))
        except (TypeError, ValueError):
            return 1

    def wishes(self, identity, *, now=None):
        """Read optional pending motives; the existing contact policy still decides.

        Args:
            identity: Current scoped runtime identity.
            now: Optional replay clock.

        Returns:
            Pending wishes with concrete causes and cancellation boundaries.
            Only wishes still bound to the current episode version qualify:
            a revised appraisal cancels the old motive.
        """
        if not self.enabled or self.mode != "assist":
            return []
        clock = datetime.now(UTC).timestamp() if now is None else now
        with closing(
            sqlite3.connect(Path(self.path).as_uri() + "?mode=ro", uri=True)
        ) as c:
            c.row_factory = sqlite3.Row
            rows = c.execute(
                "SELECT w.*, e.version AS episode_version, e.appraisal AS reason, "
                "e.emotion AS reason_emotion, e.sources_json AS reason_sources "
                "FROM affect_wishes w JOIN affect_episodes e ON e.id=w.reason_episode_id "
                "WHERE w.scope_key=? AND w.state='pending' AND w.created_at<=? "
                "AND w.expires_at>? AND e.state IN ('current','eased') "
                "AND e.attention_until>? AND e.version=w.reason_version "
                "ORDER BY w.created_at,w.id LIMIT 10",
                (self.scope(identity), clock, clock, clock),
            ).fetchall()
        return [dict(r) for r in rows]

    def finish_wish(
        self, wish_id, identity, outcome, *, contact_event_id=None, now=None
    ):
        """Finish one existing wish without sending or recording a relationship loss.

        Args:
            wish_id: Existing server-assigned wish id.
            identity: Current runtime identity.
            outcome: offered, quiet or cancelled; none is treated as punishment.
            contact_event_id: Existing contact queue id when actually offered.
            now: Optional replay clock.

        Returns:
            Whether a still-pending scoped wish was changed.
        """
        if not self.enabled or self.mode != "assist":
            return False
        if outcome not in ("offered", "quiet", "cancelled"):
            raise ValueError("invalid_wish_outcome")
        if outcome == "offered":
            raise ValueError("contact_handoff_not_integrated")
        clock = datetime.now(UTC).timestamp() if now is None else now
        with closing(sqlite3.connect(self.path)) as c, c:
            return (
                c.execute(
                    "UPDATE affect_wishes SET state=?,contact_event_id=?,finished_at=? WHERE id=? AND scope_key=? AND state IN ('pending','offered') AND expires_at>?",
                    (
                        outcome,
                        str(contact_event_id) if contact_event_id else None,
                        clock,
                        wish_id,
                        self.scope(identity),
                        clock,
                    ),
                ).rowcount
                == 1
            )

    def bind_turn(self, turn, identity, *, now=None):
        """Bind a real message to an independent or explicitly replied-to topic.

        Args:
            turn: Server-captured private user turn; optional actual reply message id.
            identity: Current persona and private owner identity.
            now: Optional replay clock.

        Returns:
            Topic digest or None. Replays never refresh original time.
        """
        if not self.enabled or self.mode == "off":
            return None
        clock = datetime.now(UTC).timestamp() if now is None else now
        source = prepare_affect_context([turn], identity).get("sources", {}).get("u:0")
        if not source:
            return None
        occurred = datetime.fromisoformat(source["occurred_at"]).timestamp()
        if occurred > clock + 5:
            return None
        scope = self.scope(identity)
        mid = source["message_id"]
        with closing(sqlite3.connect(self.path)) as c, c:
            c.row_factory = sqlite3.Row
            c.execute("BEGIN IMMEDIATE")
            prior = c.execute(
                "SELECT * FROM affect_topics WHERE scope_key=? AND message_id=?",
                (scope, mid),
            ).fetchone()
            if prior:
                return (
                    prior["topic_key"]
                    if prior["content_sha256"] == source["content_sha256"]
                    else None
                )
            topic = hashlib.sha256(
                json.dumps([scope, mid, source["occurred_at"]]).encode()
            ).hexdigest()
            reply = turn.get("reply_to_user_msg_id")
            if isinstance(reply, str) and reply:
                parent = c.execute(
                    "SELECT * FROM affect_topics WHERE scope_key=? AND message_id=?",
                    (scope, reply),
                ).fetchone()
                if parent and 0 <= occurred - parent["occurred_at"] <= 300:
                    topic = parent["topic_key"]
            c.execute(
                "INSERT INTO affect_topics VALUES(?,?,?,?,?)",
                (scope, mid, topic, occurred, source["content_sha256"]),
            )
        return topic

    def prepare_batch(self, turns, identity, *, now=None):
        """Prepare a conservative batch using only server-bound source topics.

        Args:
            turns: Actual extraction batch, preserving its original source indices.
            identity: Current persona identity.
            now: Optional replay clock.

        Returns:
            Context and topic; unrelated source indices cannot borrow the last topic.
        """
        topics = [self.bind_turn(t, identity, now=now) for t in turns]
        topic = topics[-1] if topics else None
        if not topic:
            return None, None
        prepared = self.prepare(turns, identity, topic_key=topic, now=now)
        prepared["source_topic_keys"] = {
            f"u:{i}": key for i, key in enumerate(topics) if key
        }
        return prepared if prepared.get("sources") else None, topic

    def units(
        self,
        identity,
        *,
        topic_key,
        technical=False,
        now=None,
        trace="",
        session_id="",
        message_id="",
    ):
        """把两类材料渲染成注入单元：整体心境 + 当前话题的具体事件。

        Returns:
            最多两个 unit，各自带可追溯 ID，交给共享注入预算和最终追踪。
        """
        selected = self.context(
            identity, topic_key=topic_key, technical=technical, now=now
        )
        background = self._background_kind(selected)
        _obs.note(
            self.path,
            "inject",
            background or "units_empty",
            trace=trace,
            session_id=session_id,
            message_id=message_id,
            detail="selected=%d reason=%s"
            % (len(selected), background or self._empty_reason(technical)),
            now=now,
            extra={
                "background_kind": background or "empty",
                "topic_key": str(topic_key or "")[:32],
                "unit_kinds": [str(u.get("kind")) for u in selected],
            },
        )
        if not selected:
            return []
        # 用同一次装配的时钟渲染"距今多久"，别在渲染里再取一次现在。
        clock = datetime.now(UTC).timestamp() if now is None else float(now)
        units = []
        for item in selected:
            if item.get("kind") == "episode":
                events = item.get("events") or [item]
                ids = [event["id"] for event in events]
                header = "【暂定情绪背景·这件事】"
                unit_id = "episodes:" + ",".join(map(str, sorted(ids)))
                # Keep the trigger separate from its interpretation, without scripting a reply.
                body = "\n".join(
                    "· 当时的感受：%s；%s%s\n%s"
                    % (
                        _EMOTION_CN.get(str(event.get("emotion") or ""), "不好说"),
                        self._event_time_text(event, clock),
                        "；已经缓和了" if event.get("eased") else "",
                        (
                            "触发原话"
                            + (
                                "节选"
                                if event["source_excerpt"].get("excerpted")
                                else ""
                            )
                            + "（对方）："
                            + json.dumps(
                                event["source_excerpt"]["text"], ensure_ascii=False
                            )
                            if event.get("source_excerpt")
                            else "内部情绪解读（不是对方原话，也不是待发台词）："
                            + json.dumps(
                                str(
                                    event.get("reason")
                                    or event.get("target")
                                    or "原因未记录"
                                ),
                                ensure_ascii=False,
                            )
                        ),
                    )
                    for event in events
                )
            else:
                ids = list(item.get("episode_ids") or [])
                header = "【暂定情绪背景·整体心境】"
                unit_id = "mood:" + self.scope(identity)
                values = item.get("dimensions") or {}
                body = "本轮贡献投影：" + json.dumps(
                    values, ensure_ascii=False, separators=(",", ":")
                )
            ids = [i for i in ids if i is not None]
            text = (
                header
                + "这是她此刻的暂定感受，结合当下话题自然回应。\n"
                + body
            )
            # 这两句只对「整体心境」有意义：事件本身自带时间和原因。
            if item.get("kind") != "episode":
                # 这组数是「此刻」的，不是上一轮的延续。
                # 以前少了这句，她会顺着自己上一句"我有点沉"一直沉下去——
                # 情绪数值变了，嘴上还是老的，因为她在维持自己刚说过的话。
                text += (
                    "\n这组数是此刻的。如果它跟你上一句说的状态对不上，以此刻为准；"
                    "可以直接说状态变了，不用为了前后一致硬撑着维持前面那句话。"
                )
                # 情绪重的时候给她一个"可以说"的许可。
                # 判"重"用这一维自己量程的百分比，不是绝对数值：
                # 各维基线不同（哀 0.03、爱 0.2），同一个绝对阈值会让爱天天达标、哀永远不达标。
                if peak_strength(item.get("dimensions") or {}) >= speak_up_at():
                    text += (
                        "\n这股感受现在还挺重。你想说就可以自己说，不用等他问；"
                        "说不出口也可以让他从语气里看出来。"
                        "但别报数值，别反复说同一句，也别拿它去要东西。"
                    )
                    # 带火气 / 抵触的时候，别默认她"懂事"。
                    # 判据只看这一维现在有多重，跟人设无关：
                    # 该有脾气就有脾气，不用先替他把台阶铺好。
                    _dims = item.get("dimensions") or {}
                    try:
                        _ang = float(_dims.get("anger") or 0)
                        _avo = float(_dims.get("aversion") or 0)
                    except (TypeError, ValueError):
                        _ang, _avo = 0.0, 0.0
                    if peak_strength(_dims) >= 0.35 and max(_ang, _avo) >= 0.25:
                        text += (
                            "\n你心里有气。这一句不用先顾他的感受，也不用立刻把气咽下去——"
                            "可以说一句带刺的，说完就够；别装作没事，也别一口气翻旧账。"
                        )
            units.append(
                {
                    "kind": "affect",
                    "id": unit_id,
                    "affect_role": item.get("kind"),
                    "scope_key": self.scope(identity),
                    "affect_episode_ids": ids,
                    "snapshot": item,
                    "text": text,
                }
            )
        return units


    def offer_wish(self, wish_id, identity, prepared, *, context_message_id, now=None):
        """Atomically offer an optional reason to the existing contact queue.

        Args:
            wish_id: Real wish created by this state kernel.
            identity: Rechecked runtime identity, not model supplied.
            prepared: Same source map used to accept the episode.
            context_message_id: Actual latest user message id in this batch.
            now: Optional replay clock.

        Returns:
            Queue id, quiet, or None. This method never sends or claims delivery.
        """
        if not self.enabled or self.mode != "assist":
            return None
        if prepared.get("identity") != identity:
            raise ValueError("wish_identity_changed")
        if (
            identity.get("owner_id") != _owner_id()
            or identity.get("session_id") != _owner_id()
        ):
            raise ValueError("private_dad_only")
        clock = datetime.now(UTC).timestamp() if now is None else now
        scope = self.scope(identity)
        available = prepared.get("sources", {})
        context_source = next(
            (
                x
                for x in available.values()
                if x.get("message_id") == str(context_message_id)
            ),
            None,
        )
        if not context_source or context_source.get("kind") != "user":
            raise ValueError("actual_context_message_required")
        with closing(sqlite3.connect(self.path)) as c, c:
            c.row_factory = sqlite3.Row
            c.execute("BEGIN IMMEDIATE")
            wish = c.execute(
                "SELECT w.*,e.sources_json,e.appraisal,e.state AS episode_state,"
                "e.attention_until,e.version AS episode_version "
                "FROM affect_wishes w JOIN affect_episodes e ON e.id=w.reason_episode_id "
                "WHERE w.id=? AND w.scope_key=? AND e.scope_key=?",
                (wish_id, scope, scope),
            ).fetchone()
            # 版本要在提交这一端再核对一次：列表结果可能已经过期。
            # 版本未知（旧记录、没核对到创建证据）一律不放行。
            if (
                not wish
                or wish["state"] != "pending"
                or wish["reason_version"] is None
                or int(wish["reason_version"]) != int(wish["episode_version"])
                or wish["expires_at"] <= clock
                or wish["episode_state"] not in ("current", "eased")
                or wish["attention_until"] <= clock
            ):
                return None
            sources = json.loads(wish["sources_json"])
            for source in sources:
                current = next(
                    (
                        x
                        for x in available.values()
                        if x.get("source_identity") == source["source_identity"]
                    ),
                    None,
                )
                if not current or current["content_sha256"] != source["content_sha256"]:
                    raise ValueError("wish_sources_not_currently_bound")
            if wish["kind"] == "quiet":
                c.execute(
                    "UPDATE affect_wishes SET state='quiet',finished_at=? WHERE id=?",
                    (clock, wish_id),
                )
                return "quiet"
            if not c.execute(
                "SELECT 1 FROM sqlite_master WHERE name='contact_events'"
            ).fetchone():
                raise ValueError("contact_queue_unavailable")
            key = "affect_wish:" + scope + ":" + str(wish_id)
            payload = {
                "source_kind": "affect_wish",
                "wish_id": wish_id,
                "reason_episode_id": wish["reason_episode_id"],
                # 愿望绑定的事件版本：改口后版本会变，旧愿望由 wishes() 过滤掉。
                "reason_version": int(wish["reason_version"] or 1),
                "intent": {"share": "share", "ask": "clarify", "explore": "follow_up"}[
                    wish["kind"]
                ],
                "topic": wish["target"],
                "why_now": wish["appraisal"],
                "sources": sources,
                "status": "tentative_motive_not_action_permission",
            }
            c.execute(
                "INSERT OR IGNORE INTO contact_events(persona_id,persona_sha256,owner_id,session_id,source_key,context_message_id,payload,state,created_at,expires_at) VALUES(?,?,?,?,?,?,?,'pending',?,?)",
                (
                    identity["persona_id"],
                    identity["persona_sha256"],
                    identity["owner_id"],
                    identity["session_id"],
                    key,
                    str(context_message_id),
                    json.dumps(payload, ensure_ascii=False),
                    clock,
                    wish["expires_at"],
                ),
            )
            event = c.execute(
                "SELECT id FROM contact_events WHERE source_key=?", (key,)
            ).fetchone()[0]
            c.execute(
                "UPDATE affect_wishes SET state='offered',contact_event_id=?,finished_at=? WHERE id=?",
                (str(event), clock, wish_id),
            )
            c.execute(
                "INSERT INTO affect_audit(episode_id,action,source_key,detail,at) VALUES(?,?,?,?,?)",
                (
                    wish["reason_episode_id"],
                    "wish_offered",
                    key,
                    json.dumps({"wish_id": wish_id, "contact_event_id": event}),
                    clock,
                ),
            )
            return event
