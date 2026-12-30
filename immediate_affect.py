"""Fast appraisal for 你's current affect.

The memory extractor is batched and often too late for a live chart. This
module updates the current affect from the current user turn with a small,
local heuristic: no extra model call, no fact/memory writes.
"""

from __future__ import annotations

try:
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id

import datetime
import json
import math
import sqlite3
import uuid
from contextlib import closing

from . import affect_ledger as ledger

TZ = datetime.timezone(datetime.timedelta(hours=8))
DIMS = ledger.DIMS

# 情绪幅度：一次事件能推动多少。面板「情绪与约定」里可改。
DEFAULT_RATE_SCALE = 0.55


def _affect_config_path():
    from pathlib import Path

    return (
        Path(__file__).resolve().parent.parent
        / "plugin_data" / __import__("paths").PLUGIN_NAME
        / "affect_config.json"
    )


def rate_scale() -> float:
    try:
        import json

        raw = json.loads(_affect_config_path().read_text(encoding="utf-8-sig"))
        value = float(raw.get("rate_scale", DEFAULT_RATE_SCALE))
    except Exception:  # noqa: BLE001 - 读不到就用默认
        return DEFAULT_RATE_SCALE
    return max(0.05, min(2.0, value))


# baseline, ceiling, half-life in minutes, activation scale
# 第二步起由 affect_ledger 统一持有，避免两个写入口各写一套参数。
PROFILE = ledger.PROFILE


# 连着几轮好事，情绪该往上叠，而不是每轮都从同一个上限回来。
# 键是 scope，值是 (上次好事件时间, 连续次数)。
_WARM_STREAK: dict[str, tuple[float, int]] = {}


def _streak_boost(scope: str, now: float) -> float:
    last, streak = _WARM_STREAK.get(str(scope), (0.0, 0))
    if now - last <= 600:
        streak = min(5, streak + 1)
    else:
        streak = 1
    _WARM_STREAK[str(scope)] = (float(now), streak)
    return 1.0 + 0.12 * (streak - 1)


class ImmediateAffect:
    # 当场评估留下的事件，在这段时间内算"还在这股情绪里"。
    ATTENTION_SECONDS = 1800
    # 一次事件能推动多少：0.10 时一件开心事只把"喜"从 0.10 推到 0.13，
    # 半小时就退回原点，看着等于没情绪。0.55 让强事件到 0.26 左右，
    # 一小时内退回，弱事件仍由 relevance 压着。

    def __init__(self, path):
        self.path = path
        self._scope_key = ""
        self._last_trace = ""
        with closing(sqlite3.connect(path, timeout=10)) as c, c:
            c.execute("BEGIN IMMEDIATE")
            c.execute(
                """CREATE TABLE IF NOT EXISTS affect_repeat(
                scope_key TEXT NOT NULL, kind TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0, last_at REAL NOT NULL,
                PRIMARY KEY(scope_key, kind))"""
            )
            c.execute(
                """CREATE TABLE IF NOT EXISTS affect_appraisal_trace(
                id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,
                text TEXT NOT NULL, appraisal TEXT NOT NULL,
                before_json TEXT NOT NULL, after_json TEXT NOT NULL,
                speaker TEXT NOT NULL DEFAULT '',
                chat_kind TEXT NOT NULL DEFAULT '',
                sender TEXT NOT NULL DEFAULT '')"""
            )
            columns = {
                row[1] for row in c.execute("PRAGMA table_info(affect_appraisal_trace)")
            }
            for name in ("speaker", "chat_kind", "sender"):
                if name not in columns:
                    c.execute(
                        f"ALTER TABLE affect_appraisal_trace ADD COLUMN {name} TEXT NOT NULL DEFAULT ''"
                    )
        ledger.ensure(path)

    def set_scope(self, scope_key):
        """绑定 AffectState 的 scope，让重放写的是同一行 affect_current。"""
        self._scope_key = str(scope_key or "")

    def scope_key(self):
        return self._scope_key or ("owner:" + _owner_id())

    def _scope(self):
        return self.scope_key()

    @staticmethod
    def _taus(seconds=None):
        """每个维度各自的衰减时间常数（秒）。"""
        if seconds is not None:
            return {name: float(seconds) for name in DIMS}
        return {name: float(PROFILE[name][2]) * 60.0 for name in DIMS}

    @staticmethod
    def _shape(name, activation):
        base, ceiling, _, scale = PROFILE[name]
        value = max(0.0, min(1.0, float(activation or 0.0)))
        shaped = 1.0 - math.exp(-value * scale)
        return base + (ceiling - base) * shaped

    def _peek_repeat(self, kind, now):
        """只读：这条来源此前已经算过几次。不落库，避免失败调用污染次数。"""
        scope = self._scope()
        with closing(sqlite3.connect(self.path, timeout=10)) as c:
            row = c.execute(
                "SELECT count,last_at FROM affect_repeat WHERE scope_key=? AND kind=?",
                (scope, kind),
            ).fetchone()
        if not row or now - float(row[1]) > 600:
            return 0
        return int(row[0])

    def _bump_repeat(self, c, kind, now):
        """在写入事务内加一次。准入拒绝或异常时不会执行。"""
        scope = self._scope()
        row = c.execute(
            "SELECT count,last_at FROM affect_repeat WHERE scope_key=? AND kind=?",
            (scope, kind),
        ).fetchone()
        count = int(row[0]) if row and now - float(row[1]) <= 600 else 0
        count += 1
        c.execute(
            "INSERT INTO affect_repeat(scope_key,kind,count,last_at) VALUES(?,?,?,?) "
            "ON CONFLICT(scope_key,kind) DO UPDATE SET count=?,last_at=?",
            (scope, kind, count, now, count, now),
        )
        return count

    def _sensitivity(self, now):
        factor = 1.0
        hour = datetime.datetime.fromtimestamp(now, TZ).hour
        if hour >= 23 or hour < 2:
            factor *= 1.15
        elif 7 <= hour < 10:
            factor *= 0.95
        try:
            with closing(sqlite3.connect(self.path, timeout=10)) as c:
                r = c.execute(
                    "SELECT stage,closeness FROM relationship_state ORDER BY evidence_count DESC,updated_at DESC LIMIT 1"
                ).fetchone()
            if r:
                stage = str(r[0] or "early")
                closeness = max(0.0, min(1.0, float(r[1] or 0.5)))
                factor *= {"early": 0.85, "building": 1.0, "stable": 1.1}.get(
                    stage, 0.9
                )
                factor *= 0.9 + closeness * 0.2
        except (sqlite3.Error, TypeError, ValueError):
            pass
        return factor

    def _record_episode(
        self,
        c,
        *,
        scope,
        weights,
        appraisal,
        trace_text,
        event_key,
        source_ts,
        now,
        request_id,
        sources,
    ):
        """把当场评估写成一条事件。

        没有事件就只剩"数值变了"，回头问"那天为什么高兴"什么都答不上来。
        这里写的是当场判断：``topic_key`` 留空，所以不会被当成仍在生效的情绪
        拿去跟前、也不会冒充批次校验过的结论；带上消息坐标是为了事后能对上
        "因为哪句话"。
        """
        if not weights:
            return None
        try:
            existed = c.execute(
                "SELECT id FROM affect_episodes WHERE scope_key=? AND source_key=? "
                "ORDER BY id DESC LIMIT 1",
                (str(scope), str(event_key)),
            ).fetchone()
            if existed:
                return int(existed[0])
            dim = max(weights, key=lambda name: float(weights[name]))
            amount = float(weights[dim])
            intensity = (
                "strong"
                if amount >= 0.55
                else ("moderate" if amount >= 0.28 else "mild")
            )
            text = str((appraisal or {}).get("appraisal") or trace_text or "").strip()
            target = text[:60] or str(event_key)
            try:
                confidence = float((appraisal or {}).get("confidence", 0.5))
            except (TypeError, ValueError):
                confidence = 0.5
            payload = []
            for item in sources or []:
                if isinstance(item, dict) and item.get("message_id"):
                    payload.append(dict(item))
            return int(
                c.execute(
                    "INSERT INTO affect_episodes(scope_key,identity_json,emotion,target,"
                    "appraisal,intensity,confidence,context,state,topic_key,source_key,"
                    "source_version,sources_json,occurred_at,attention_until,previous_id,"
                    "recorded_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        str(scope),
                        "{}",
                        dim,
                        target,
                        text[:200],
                        intensity,
                        max(0.0, min(1.0, confidence)),
                        "actual",
                        "current",
                        "",
                        str(event_key),
                        str(request_id or ""),
                        json.dumps(payload, ensure_ascii=False),
                        float(source_ts),
                        float(source_ts) + float(self.ATTENTION_SECONDS),
                        None,
                        float(now),
                    ),
                ).lastrowid
            )
        except sqlite3.Error:
            return None

    def _apply(
        self,
        weights,
        now,
        rate=0.08,
        trace_text="",
        appraisal=None,
        *,
        event_key="",
        source_kind="appraisal",
        occurred_at=None,
        request_id="",
        repeat_kind="",
        seq=0,
        sources=None,
    ):
        """先准入，再在同一事务里写解释、换贡献、投影。

        投影时间用**源事件时间**（``occurred_at``），不是回写时刻；否则旧请求
        晚返回会显得"更新"。准入不通过时只留诊断，解释和投影都不改。
        """
        now = float(now)
        source_ts = float(occurred_at if occurred_at is not None else now)
        scope = self._scope()
        event_key = str(event_key or ("anon:%s" % uuid.uuid4().hex[:8]))
        result = {
            "event_key": event_key,
            "source_kind": str(source_kind),
            "admitted": False,
            "reason": "",
            "put": {"action": "skipped", "id": None},
            "values": {},
            "reading_id": None,
        }
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.row_factory = sqlite3.Row
            # 准入必须在一个真正的写事务里：默认模式下的 SELECT 不取写锁，
            # 两个并发请求会同时通过准入。
            if not c.in_transaction:
                c.execute("BEGIN IMMEDIATE")
            verdict = ledger.admit(
                c,
                scope=scope,
                event_key=event_key,
                source_kind=str(source_kind),
                occurred_at=source_ts,
                request_id=request_id,
                seq=seq,
            )
            if not verdict["ok"]:
                result["reason"] = verdict["reason"]
                c.execute(
                    "INSERT INTO affect_appraisal_trace(at,text,appraisal,before_json,"
                    "after_json,speaker,chat_kind,sender) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        source_ts,
                        "DROP:%s" % verdict["reason"],
                        json.dumps(appraisal or {}, ensure_ascii=False),
                        "{}",
                        "{}",
                        str((appraisal or {}).get("_speaker") or ""),
                        str((appraisal or {}).get("_chat_kind") or ""),
                        str((appraisal or {}).get("_sender") or ""),
                    ),
                )
                self._last_trace = result
                return result
            result["admitted"] = True
            result["reason"] = "ok"
            # 旧库接管必须在第一笔贡献写入之前判断，否则会被这笔写入挡住。
            try:
                ledger.ensure_legacy_snapshot(c, scope=scope, identity={}, now=now)
            except Exception:
                pass
            old_row = c.execute(
                "SELECT * FROM affect_current WHERE scope_key=?", (scope,)
            ).fetchone()
            old = (
                {name: float(old_row[name]) for name in DIMS}
                if old_row is not None
                else dict(ledger.BASELINE)
            )
            effective_rate = max(0.0, min(1.0, float(rate) * self._sensitivity(now)))
            ledger.note_event(
                c, scope=scope, event_key=event_key, occurred_at=source_ts
            )
            # 可靠解释到达：先撤回同事件的关键词暂定，避免同一贡献算两遍。
            # 合法中性（weights 为空）同样要撤，那是"暂定误判不成立"。
            if str(source_kind) in ("appraisal", "batch_card"):
                ledger.revoke(
                    c, scope=scope, event_key=event_key, source_kind="keyword"
                )
            reading_id = ledger.add_reading(
                c,
                scope=scope,
                event_key=event_key,
                source_kind=str(source_kind),
                explanation=str(trace_text or "")[:400],
                event_vars=appraisal or {},
                created_at=now,
                occurred_at=source_ts,
                request_id=request_id,
                seq=seq,
            )
            result["reading_id"] = reading_id
            put = ledger.put(
                c,
                scope=scope,
                event_key=event_key,
                source_kind=str(source_kind),
                dims=weights,
                rate=effective_rate,
                tau=self._taus(),
                target_mode="shape",
                tentative=(str(source_kind) == "keyword"),
                applied_at=source_ts,
                reading_id=reading_id,
                origin=str(trace_text or "")[:80],
                # 版本准入已经在这里判过了；同源同发生时间的新版本必须能落到贡献上，
                # 否则会出现"reading 已更新、contribution 仍引用旧版本"的错位。
                allow_same_time=True,
            )
            result["put"] = put
            result["weights"] = {k: float(v) for k, v in (weights or {}).items()}
            if str(source_kind) == "appraisal":
                result["episode_id"] = self._record_episode(
                    c,
                    scope=scope,
                    weights=weights,
                    appraisal=appraisal or {},
                    trace_text=trace_text,
                    event_key=event_key,
                    source_ts=source_ts,
                    now=now,
                    request_id=request_id,
                    sources=sources,
                )
            # 合法中性（空 dims）获准：撤回该路径上一版贡献。否则 put 对空 dims
            # 返回 ignored，投影会继续沿用旧解释的情绪。
            if not weights and str(source_kind) != "keyword":
                ledger.revoke(
                    c, scope=scope, event_key=event_key, source_kind=str(source_kind)
                )
            # 批次卡先到时，后来的一般评估/关键词不得再参与投影。
            if str(source_kind) in ("keyword", "appraisal"):
                has_batch = c.execute(
                    "SELECT 1 FROM affect_contributions WHERE scope_key=? AND event_key=? "
                    "AND source_kind LIKE 'batch_card%' AND state='active'",
                    (scope, event_key),
                ).fetchone()
                if has_batch:
                    if str(source_kind) == "keyword":
                        ledger.revoke(
                            c, scope=scope, event_key=event_key, source_kind="keyword"
                        )
                    else:
                        ledger.supersede(
                            c,
                            scope=scope,
                            event_key=event_key,
                            source_kind="appraisal",
                        )
                    result["reason"] = "batch_already_active"
            rebuilt = ledger.rebuild(c, scope=scope, identity={}, now=source_ts)
            result["values"] = rebuilt["values"]
            result["primary"] = rebuilt["primary"]
            result["applied"] = len(rebuilt["contributions"])
            # 重复计数与本次写入同事务：失败或准入拒绝时不会被先加一次。
            if repeat_kind:
                self._bump_repeat(c, str(repeat_kind), now)
            c.execute(
                "INSERT INTO affect_appraisal_trace(at,text,appraisal,before_json,"
                "after_json,speaker,chat_kind,sender) VALUES(?,?,?,?,?,?,?,?)",
                (
                    source_ts,
                    str(trace_text or "")[:500],
                    json.dumps(appraisal or {}, ensure_ascii=False),
                    json.dumps(old, ensure_ascii=False),
                    json.dumps(rebuilt["values"], ensure_ascii=False),
                    str((appraisal or {}).get("_speaker") or ""),
                    str((appraisal or {}).get("_chat_kind") or ""),
                    str((appraisal or {}).get("_sender") or ""),
                ),
            )
        self._last_trace = result
        return result

    def apply_appraisal(
        self,
        data,
        now=None,
        event_key="",
        occurred_at=None,
        request_id="",
        seq=0,
        sources=None,
    ):
        """Compute her emotions from event appraisal; the model never sets emotion values."""
        now = float(now or datetime.datetime.now(TZ).timestamp())

        def num(key, lo=0.0, hi=1.0, default=0.0):
            try:
                return max(lo, min(hi, float(data.get(key, default))))
            except (TypeError, ValueError):
                return default

        relevance = num("relevance", 0, 1)
        desirability = num("desirability", -1, 1)
        certainty = num("certainty", 0, 1)
        agency = str(data.get("agency") or "circumstance").lower()
        controllable = num("controllable", 0, 1)
        novelty = num("novelty", 0, 1, 1)
        norm = num("norm_violation", 0, 1)
        relation = num("relationship_impact", -1, 1)
        bad = max(0.0, -desirability)
        good = max(0.0, desirability)
        uncertainty = 1.0 - certainty
        weights = {
            "joy": relevance * good * (0.55 + certainty * 0.45),
            "affection": relevance * max(0.0, relation) * 0.85 + relevance * good * 0.2,
            "sadness": relevance * bad * (0.45 + (1.0 - controllable) * 0.55),
            "fear": relevance * uncertainty * bad * 0.9,
            "anger": relevance
            * bad
            * (1.0 if agency == "other" else 0.15)
            * (0.45 + controllable * 0.55),
            "aversion": relevance * norm * 0.8 + relevance * bad * 0.15,
            "desire": relevance * max(0.0, relation) * (0.55 + uncertainty * 0.25),
        }
        weights = {
            k: min(1.0, v * (0.6 + novelty * 0.4))
            for k, v in weights.items()
            if v > 0.02
        }
        # 好事连着来，就叠一点；坏事不用这个（生气不会因为连着生气就更生气得多）
        if good > 0 and bad <= 0 and weights:
            boost = _streak_boost(self._scope(), now)
            if boost > 1.0:
                weights = {
                    k: min(1.0, v * boost)
                    for k, v in weights.items()
                    if k in ("joy", "affection", "desire")
                } or weights
        # 合法中性（relevance=0）也要走一次：撤回同事件的关键词暂定，
        # 那是"暂定误判不成立"，不是"没有结果"。
        if weights:
            return self._apply(
                weights,
                now,
                rate=rate_scale() * (0.4 + relevance * 0.6),
                trace_text=str(data.get("appraisal") or ""),
                appraisal=data,
                event_key=event_key,
                source_kind="appraisal",
                occurred_at=occurred_at,
                request_id=request_id,
                seq=seq,
                sources=sources,
            )
        else:
            return self._apply(
                {},
                now,
                rate=0.10,
                trace_text="neutral:%s" % str(data.get("appraisal") or "")[:60],
                appraisal=data,
                event_key=event_key,
                source_kind="appraisal",
                occurred_at=occurred_at,
                request_id=request_id,
                seq=seq,
            )

    def apply_distribution(
        self,
        values,
        intensity=0.6,
        now=None,
        source_text="",
        event_key="",
        occurred_at=None,
        request_id="",
        seq=0,
    ):
        """Apply a model-produced activation distribution (0..1 per dimension)."""
        now = float(now or datetime.datetime.now(TZ).timestamp())
        level = max(0.0, min(1.0, float(intensity or 0.5)))
        weights = {}
        for name in DIMS:
            try:
                value = max(0.0, min(1.0, float(values.get(name, 0.0))))
            except (TypeError, ValueError):
                value = 0.0
            if value > 0:
                weights[name] = min(1.0, value * (0.20 + level * 0.30))
        if weights:
            novelty = 1.0
            kind = ""
            if source_text:
                kind = "praise" if weights.get("affection", 0) > 0.2 else "other"
                count = self._peek_repeat(kind, now)
                novelty = 1.0 / (1.0 + max(0, count) * 0.65)
                if kind == "praise" and count >= 3:
                    novelty = 0.5
            scaled = {name: value * novelty for name, value in weights.items()}
            self._apply(
                scaled,
                now,
                rate=rate_scale() * max(0.25, novelty),
                trace_text=source_text,
                appraisal={"distribution": values},
                event_key=event_key,
                source_kind="appraisal",
                occurred_at=occurred_at,
                request_id=request_id,
                repeat_kind=kind,
                seq=seq,
            )

    def apply(
        self, text, now=None, event_key="", occurred_at=None, request_id="", seq=0
    ):
        text = str(text or "")
        now = float(now or datetime.datetime.now(TZ).timestamp())
        weights = {}
        if any(
            w in text
            for w in ("喜欢", "爱你", "可爱", "乖", "棒", "好孩子", "亲亲", "抱抱")
        ):
            weights.update({"affection": 0.55, "joy": 0.38, "desire": 0.22})
        if any(
            w in text for w in ("笨", "蠢", "烦", "滚", "讨厌", "闭嘴", "没用", "丢人")
        ):
            weights.update({"aversion": 0.55, "anger": 0.45, "sadness": 0.28})
        if any(w in text for w in ("逗你", "脸红", "害羞", "难堪", "尴尬")):
            weights.update({"aversion": 0.30, "affection": 0.35})
        if any(w in text for w in ("不回", "没回", "不理", "冷落", "失踪")):
            weights.update({"fear": 0.50, "sadness": 0.35, "affection": 0.25})
        if any(w in text for w in ("对不起", "抱歉", "别生气", "哄你", "原谅")):
            weights.update({"anger": 0.10, "affection": 0.45, "sadness": 0.18})
        if any(w in text for w in ("难过", "累", "烦", "哭", "不舒服", "压力")):
            weights.update({"affection": 0.42, "fear": 0.30, "sadness": 0.22})
        if any(w in text for w in ("不许", "别碰", "不要", "边界")):
            weights.update({"aversion": 0.48, "anger": 0.30})
        if weights:
            kind = "other"
            if "affection" in weights and "joy" in weights:
                kind = "praise"
            elif "aversion" in weights and "anger" in weights:
                kind = "insult"
            elif "fear" in weights and "sadness" in weights:
                kind = "neglect"
            count = self._peek_repeat(kind, now)
            novelty = 1.0 / (1.0 + max(0, count) * 0.65)
            if kind == "praise" and count >= 3:
                weights = {"joy": 0.18, "affection": 0.12, "aversion": 0.06}
                novelty = 0.5
            scaled = {name: value * novelty for name, value in weights.items()}
            self._apply(
                scaled,
                now,
                rate=0.12 * max(0.25, novelty),
                trace_text=text,
                appraisal={"fallback": True},
                event_key=event_key,
                source_kind="keyword",
                occurred_at=occurred_at,
                request_id=request_id,
                repeat_kind=kind,
                seq=seq,
            )

    def clear_waiting(self, now=None):
        """等待结束：把这次等待里累积的每一档都撤掉，再重放。"""
        now = float(now or datetime.datetime.now(TZ).timestamp())
        scope = self._scope()
        # 不再一笔撤掉：被晾过的情绪该留一会儿，靠各自的半衰期慢慢退。
        # 只在库里标记这次等待结束了。
        with closing(sqlite3.connect(self.path, timeout=10)) as c:
            row = c.execute(
                "SELECT COUNT(*) FROM affect_contributions "
                "WHERE scope_key=? AND source_kind='waiting' AND state='active'",
                (scope,),
            ).fetchone()
        return int(row[0] or 0) if row else 0

    def waiting(self, emotion, intensity, now=None, event_key=""):
        level = max(0.0, min(1.0, float(intensity or 0.2)))
        now = float(now or datetime.datetime.now(TZ).timestamp())
        if emotion == "miss":
            weights = {"affection": 0.25 + level * 0.4, "sadness": level * 0.15}
        elif emotion == "hurt":
            weights = {"affection": 0.2, "sadness": 0.25 + level * 0.45}
        elif emotion == "worry":
            weights = {
                "fear": 0.45 + level * 0.35,
                "sadness": 0.35 + level * 0.3,
                "affection": 0.3,
            }
        elif emotion == "anxiety":
            weights = {
                "fear": 0.6 + level * 0.3,
                "sadness": 0.45 + level * 0.35,
                "affection": 0.25,
            }
        elif emotion == "anger":
            weights = {
                "anger": 0.65 + level * 0.5,
                "aversion": 0.4 + level * 0.4,
                "sadness": 0.3,
            }
        else:
            weights = {
                "sadness": 0.4 + level * 0.3,
                "anger": 0.25 + level * 0.25,
                "fear": 0.25,
            }

        LABEL = {
            "miss": "等回复时有点想念",
            "hurt": "等回复时有点委屈",
            "worry": "他还没回，心里开始挂着",
            "anxiety": "等了更久，有点发慌",
            "anger": "一直没回，火了",
        }
        self._apply(
            weights,
            now,
            rate=0.9 if emotion == "anger" else 0.42,
            trace_text=LABEL.get(emotion, "等回复时情绪在累积"),
            # 每一档单独记账：挂着、发慌、火了是三层，不该互相覆盖
            event_key=str(
                event_key or ("wait:%s:%s" % (self._scope(), emotion or "wait"))
            ),
            source_kind="waiting",
        )
