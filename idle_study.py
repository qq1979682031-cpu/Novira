"""她自己想看点东西的时候，就去看。

不是后台替她查（那是我在替她活），而是：
她闲着 → 问她自己一句「现在想看点东西吗」→ 她自己挑一条、自己说去不去
→ 去了就自己查、自己说结论 → 记成她自己的事。

限制（都是为了别打扰他、别把她累着）：
- 只在醒着、精力够的时候
- 他刚说过话（15 分钟内）不抢话题
- 每天最多 N 次，间隔至少 M 分钟
- 深夜静默时段不动
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

DEFAULTS = {
    "enabled": True,
    "min_gap_minutes": 90,
    "max_per_day": 2,
    "min_energy": 20,
    "quiet_after_message_minutes": 15,
}


if __package__:
    from . import life_events as life
else:
    import life_events as life


def _cfg_path() -> Path:
    try:
        import conf_path

        return Path(conf_path.conf_file("idle_study_config.json"))
    except Exception:
        return Path(__import__("paths").PLUGIN_DATA_DIR) / "idle_study_config.json"


def config() -> dict:
    out = dict(DEFAULTS)
    try:
        raw = json.loads(_cfg_path().read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            for key in out:
                if key in raw:
                    out[key] = raw[key]
    except (OSError, ValueError):
        pass
    return out


def _db() -> str:
    """Use the canonical memory database for idle activities."""
    import paths

    return str(paths.MEMORY_DB)


def _used_today(marker: Path) -> tuple[int, float]:
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0, 0.0
    today = time.strftime("%Y-%m-%d")
    if str(data.get("day")) != today:
        return 0, 0.0
    return int(data.get("count") or 0), float(data.get("last") or 0)


def _mark(marker: Path, count: int, last: float) -> None:
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            json.dumps(
                {"day": time.strftime("%Y-%m-%d"), "count": count, "last": last}
            ),
            encoding="utf-8",
        )
    except OSError:
        pass


def _recent_message_gap() -> float:
    """他上一次说话到现在多久（秒）。找不到就当作很久。"""
    try:
        try:
            from . import paths
        except ImportError:
            import paths
        hist = Path(paths.PLUGIN_DATA_DIR) / "history.json"
        data = json.loads(hist.read_text(encoding="utf-8"))
        latest = 0.0
        for rows in (data or {}).values():
            for row in rows or []:
                if str(row.get("role")) != "user":
                    continue
                try:
                    latest = max(latest, float(row.get("at") or row.get("ts") or 0))
                except (TypeError, ValueError):
                    continue
        return time.time() - latest if latest else 1e9
    except Exception:
        return 1e9


def _body_state(cfg) -> dict | None:
    """她现在的身体状态。睡着、或精力低到不想动，就返回 None。"""
    try:
        import energy.model as em

        st = em.read() or {}
        value = float(st.get("value") or 0)
        mode = str(st.get("mode") or "")
        if em.in_sleep():
            mode = "asleep"
        if mode == "asleep":
            return None
        if value < float(cfg.get("min_energy") or 20):
            return None
        return {"value": value, "mode": mode, "label": em.MODE_LABEL.get(mode, mode)}
    except Exception:
        return None


STUDY_COOLDOWN_HOURS = 18


def _pick_candidates(db: str) -> list[str]:
    """能继续看的话题：按想继续的程度排，但排除刚看过的，且前几名里随机。

    以前总是取权重最高的那一个，于是她一辈子在研究同一只海獭。
    """
    out = []
    try:
        import random

        import interests

        import self_study as _ss

        now = time.time()
        candidates = []
        for item in interests.open_topics(db, 24):
            topic = str(item.get("topic") or "").strip()
            if not topic or topic in out:
                continue
            last = _ss.last_studied(db, topic)
            if last and now - last < STUDY_COOLDOWN_HOURS * 3600:
                continue  # 刚看过，先放着
            candidates.append((topic, float(item.get("weight") or 0)))

        # 按权重分档：最想看的几件里随机挑，避免永远同一个
        candidates.sort(key=lambda x: -x[1])
        head = [c[0] for c in candidates[:5]]
        random.shuffle(head)
        out = head + [c[0] for c in candidates[5:]]
    except Exception:
        pass
    return out[:8]


def _llm(prompt: str) -> dict | None:
    try:
        import json as _json

        try:
            import httpx
        except ImportError:  # pragma: no cover
            from .soft_deps import Missing as _Missing

            httpx = _Missing("httpx")

        cfg = _json.loads(
            Path(str(__import__("model_source").config_path())).read_text(
                encoding="utf-8-sig"
            )
        )
        src = __import__("model_source").records()[0]
        prov = __import__("model_source").records()[1]
        url = (src.get("api_base") or "https://api.deepseek.com/v1").rstrip("/")
        r = httpx.post(
            url + "/chat/completions",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + src["key"][0],
            },
            json={
                "model": prov.get("model") or "deepseek-chat",
                "temperature": 0.7,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
            },
            timeout=40,
            trust_env=False,
        )
        r.raise_for_status()
        return _json.loads(life.meter("闲时探索", prompt, r.json()))
    except Exception:
        return None


ASK = """按上面的人设与当前状态，决定空闲时想了解什么。下面是最近还惦记着的事。

%s

你现在想去看点什么吗？像人闲着会翻翻手机那样，不想看也可以不看。
从上面挑一条，或者自己想一个题目。
只输出 JSON：{"action":"look","topic":"题目"} 或 {"action":"skip"}"""

DIGEST = """你刚自己查了「%s」，看到这些：

%s

用你自己一句话说你看到了什么（三十字以内，别像总结报告）。
只输出 JSON：{"say":"……"}"""


async def maybe_run(store, now: float | None = None, *, guard=None) -> dict | None:
    """她自己决定要不要看点东西。返回做了什么，没做返回 None。"""
    cfg = config()
    if not cfg.get("enabled", True):
        return None
    moment = float(now or time.time())
    marker = _cfg_path().with_name("idle_study_state.json")
    count, last = _used_today(marker)
    if count >= int(cfg.get("max_per_day") or 2):
        return None
    if moment - last < float(cfg.get("min_gap_minutes") or 90) * 60:
        return None
    if _recent_message_gap() < float(cfg.get("quiet_after_message_minutes") or 15) * 60:
        return None
    body = _body_state(cfg)
    if not body:
        return None

    db = str(getattr(store, "db_path", "") or _db())
    who = life.scope()
    if not all(who):
        return None
    topics = _pick_candidates(db)
    if not topics:
        return None

    listing = "\n".join("- " + t for t in topics[:6])
    state_line = "你现在精力 %d/100，%s。" % (int(body["value"]), body["label"])
    from identity_who import persona_prompt

    listing += life.next_reading(db, topics[:6], moment)
    if guard and not guard.allowed("study"):
        return None
    decision = (
        await asyncio.to_thread(
            _llm, persona_prompt() + "\n\n" + ASK % (state_line + "\n\n" + listing)
        )
        or {}
    )
    if str(decision.get("action")) != "look":
        _mark(marker, count, moment)
        return {"did": "skip"}

    if guard and not guard.allowed("study"):
        return None
    topic = str(decision.get("topic") or topics[0]).strip()[:40]
    try:
        import websearch

        items = await websearch.search(topic, count=5)
    except Exception:
        items = []
    if not items:
        _mark(marker, count, moment)
        return {"did": "no_result", "topic": topic}

    # 这些网页是不是以前就看过：全是旧的 = 没学到新东西
    try:
        import self_study as _ss

        seen = _ss.seen_urls(db, topic)
        fresh = [
            i
            for i in items
            if str(i.get("url") or "").strip()
            and str(i.get("url") or "").strip() not in seen
        ]
    except Exception:
        fresh = list(items)

    if not fresh:
        # 同一批网页又回来了：不写记忆、不涨兴趣，降权冷却
        try:
            import interests as _int

            _int.remember(db, topic, "翻来覆去还是那几篇", -0.35, moment)
        except Exception:
            pass
        _mark(marker, count, moment)
        return {"did": "nothing_new", "topic": topic}

    snippet = "\n".join(
        "- %s：%s"
        % (
            str(i.get("title") or "")[:40],
            str(i.get("content") or i.get("snippet") or "")[:100],
        )
        for i in fresh[:3]
    )
    if guard and not guard.allowed("study"):
        return None
    said = await asyncio.to_thread(_llm, DIGEST % (topic, snippet)) or {}
    if guard and not guard.allowed("study"):
        return None
    line = (
        str(said.get("say") or "").strip()
        or str(fresh[0].get("title") or "").strip()[:40]
    )
    url = str(fresh[0].get("url") or "")
    try:
        import self_study

        saved = await asyncio.to_thread(
            self_study.record_own_lookup,
            store,
            topic,
            line,
            url,
            moment,
            new_info=True,
            who=who,
            origin="idle",
        )
        if saved:
            await asyncio.to_thread(
                self_study.mark_seen,
                db,
                topic,
                [i.get("url") for i in fresh[:3]],
                moment,
            )
    except (ImportError, OSError, ValueError):
        saved = False
    if not saved:
        _mark(marker, count, moment)
        return {"did": "not_recorded", "topic": topic}
    _mark(marker, count + 1, moment)
    return {"did": "look", "topic": topic, "said": line[:60]}
