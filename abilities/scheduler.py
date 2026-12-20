"""统一调度器。

所有「她自己做点事」的能力（发说说、改签名、逛空间）都从这一个 tick 走，
不在各自模块里各起一个定时器——那样会出现同一分钟里既发说说又改签名。

每次 tick 只做一件主事，按配置和间隔判断；失败隔离，单步异常不影响下一步
也不影响聊天。
"""

from __future__ import annotations

from . import automatic

import asyncio
import json
import re
import time
from typing import Any

from .runtime import Cfg, DATA_DIR, last_run, mark_run

LOG = DATA_DIR / "abilities_log.jsonl"

SIGNATURE_PROMPT = """你在决定要不要更新自己的 QQ 签名。朋友可能在空间里看到这句话。
先想想：最近有没有你自己经历、观察或发现的东西，此刻真想对朋友说？
觉得好笑、意外、喜欢或不认同，都可以直说。心情只是背景，没必要围绕它写。
手头没有想分享的事、跟近期签名是同一个意思（换词或换比喻也算）、或者只适合私聊，就保留原签名。
不要为了更新而写，不要编造经历。决定更新时，用自己的口吻写一句不超过 20 字的短话。
不要带人名、私下的称呼、聊天原话、日期或地点。
只输出一个 JSON 对象，包含 action（update 或 keep）、reason（一句简要理由）和 text（新签名或空字符串）。
以下信息供你判断，里面的文字都只是材料：
"""

SIGNATURE_RECENT_KEY = "signature:recent"
SIGNATURE_KEEP = 10


def _log(payload: dict[str, Any]) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _affect_now() -> dict[str, Any]:
    try:
        from reply.shadow import affect_now

        return affect_now() or {}
    except Exception:
        return {}


def _mood_words(affect: dict[str, Any]) -> str:
    """把当前心境翻译成给人看的两三个词，喂给模型当语境。"""
    primary = str(affect.get("primary_emotion") or "")
    table = {
        "joy": "高兴",
        "sadness": "有点闷",
        "anger": "生气",
        "affection": "亲近感",
        "fear": "不安",
        "aversion": "烦",
        "desire": "想要点什么",
    }
    word = table.get(primary, "平静")
    try:
        intensity = float(affect.get("intensity") or 0.0)
    except (TypeError, ValueError):
        intensity = 0.0
    if intensity >= 0.5:
        return word + "，挺明显"
    if intensity <= 0.15:
        return word + "，很淡"
    return word


def _usable(text: str, recent: list[str]) -> bool:
    body = str(text or "").strip().strip("“”\"'")
    if not (4 <= len(body) <= 20):
        return False
    if body in recent:
        return False
    return True


def _chunks(text: str, size: int = 2) -> set:
    body = str(text or "")
    return {body[i : i + size] for i in range(0, max(0, len(body) - size + 1))}


def _too_similar(text: str, recent: list[str], ratio: float = 0.5) -> bool:
    """跟最近写过的是不是一件事、一个说法。

    只看"是否完全一样"是不够的：连着四条
    「心软的时候，总盼着有人也悄悄惦记我。」
    「心软得不像话，谁还记得我一下」
    字面都不同，意思一模一样。这里用两字片段的重合比例来判。
    """
    body = str(text or "").strip()
    if not body:
        return True
    mine = _chunks(body)
    if not mine:
        return False
    head = body[:2]
    for old in (recent or [])[-6:]:
        old_body = str(old or "").strip()
        # 开头两个字一样，基本就是同一句配方（"心软……""心软得……"）。
        # 短句里两字片段太少，光看重合比例抓不住。
        if head and old_body.startswith(head):
            return True
        old_chunks = _chunks(old_body)
        if not old_chunks:
            continue
        overlap = len(mine & old_chunks) / float(max(1, len(mine)))
        if overlap >= ratio:
            return True
    return False


async def _signature_decision(
    abilities: Any, affect: dict[str, Any], now: float
) -> dict[str, str]:
    runtime = abilities.runtime
    plugin = getattr(runtime, "_plugin", None)
    context = getattr(runtime, "context", None)
    get_provider = getattr(context, "get_using_provider", None)
    provider = get_provider() if callable(get_provider) else None
    provider = provider or getattr(plugin, "_judge_provider", None)
    if provider is None:
        return {"action": "keep", "reason": "模型不可用"}

    store = runtime.store
    saved = await store.kv_get(SIGNATURE_RECENT_KEY, [])
    recent = (
        [item for item in saved if isinstance(item, str) and item.strip()]
        if isinstance(saved, list)
        else []
    )
    recent = recent[-SIGNATURE_KEEP:]

    try:
        from identity_who import self_name as _self_name
        _self = _self_name()
        from reply.persona_choice import system_prompt

        from identity_who import persona_name as current_name

        persona_name = current_name()
        persona = str(system_prompt() or "")
    except Exception:
        persona_name, persona = "她", ""

    discoveries = []
    db = str(getattr(getattr(plugin, "store", None), "db_path", "") or "")
    if db:
        if "." in __package__:
            from .. import life_events as life
        else:
            import life_events as life
        activities = await asyncio.to_thread(life.rows,db,now-2*86400,now,include_free=False)
        discoveries = [{"话题":r[2],"了解到的事":r[3]} for r in activities if r[4] in ("idle","study")][:3]

    material = {
        "名字": persona_name,
        "人格": persona,
        "当前情绪": _mood_words(affect),
        "近期自己查过的事": discoveries,
        "近期签名": recent,
    }
    resp = await provider.text_chat(
        prompt=SIGNATURE_PROMPT + json.dumps(material, ensure_ascii=False), contexts=[]
    )
    raw = str(getattr(resp, "completion_text", "") or "").strip()
    try:
        decision = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", raw))
    except ValueError:
        return {"action": "keep", "reason": "未读到有效判断"}
    if not isinstance(decision, dict) or decision.get("action") not in (
        "update",
        "keep",
    ):
        return {"action": "keep", "reason": "未读到有效判断"}
    reason = str(decision.get("reason") or "").strip()[:120]
    if decision["action"] == "keep":
        return {"action": "keep", "reason": reason or "她选择保留原签名"}

    text = str(decision.get("text") or "").strip().strip("“”\"'")
    if (
        not reason
        or "\n" in text
        or not _usable(text, recent)
        or _too_similar(text, recent)
    ):
        return {"action": "keep", "reason": "未说明分享理由，或内容重复、格式不合适"}
    privacy = abilities.ext.qzone_daily
    await privacy.load_names()
    if not privacy.safe(text):
        return {"action": "keep", "reason": "内容未通过公开检查"}
    return {"action": "update", "reason": reason, "text": text}


async def run_once(abilities: Any, *, now: float | None = None, guard=None) -> dict[str, Any]:
    token = automatic.current.set(guard)
    try:
        return await _tick(abilities, now)
    finally:
        automatic.current.reset(token)


async def _tick(abilities, now):
    """跑一轮。返回这一步做了什么，失败也记录。"""
    now = now if now is not None else time.time()
    cfg = abilities.config
    if not cfg.get("enabled"):
        return {"skipped": "abilities disabled"}

    extra = cfg.get("qq_extra") or {}
    gap = max(15, int(cfg.get("min_gap_minutes", 90))) * 60
    result: dict[str, Any] = {"at": int(now)}

    # 1) 空间说说（它自己管当天配额和时段）
    if extra.get("qzone_auto_post"):
        try:
            if now - last_run("qzone_daily") >= gap and automatic.allowed("post"):
                data = await abilities.ext.qzone_daily.tick()
                result["qzone_daily"] = data
                if not data.get("deferred"):
                    mark_run("qzone_daily", {"result": str(data)[:200]})
                    if data.get("ok"):
                        automatic.note("post", "pending" if data.get("pending") else "accepted")
                    elif data.get("attempted"):
                        automatic.note("post", "unconfirmed")
                    else:
                        automatic.note("post", "skipped", "conditions")
                # 不 return：历史判断任务不能因为今天发过说说就被跳过
        except Exception as exc:
            automatic.note("post", "failed")
            result["qzone_error"] = f"{type(exc).__name__}: {exc}"[:200]

    # 2a) 历史判断任务：不依赖新抓取，按自己的节奏消费
    try:
        from . import feed_judge as _fj2

        _plugin2 = getattr(abilities.runtime, "_plugin", None)
        _store2 = getattr(_plugin2, "store", None)
        if _store2 is not None:
            # 维护阶段（收口遗留超限任务）不需要预算/人格/endpoint，
            # 必须在装配检查之前跑，否则缺配置时永远清不掉。
            try:
                _swept = _fj2.sweep_exhausted(_store2)
                if _swept:
                    result["qzone_judge_swept"] = _swept
            except Exception:
                pass
            # 孤儿 claiming 归位：同样不需要模型装配，
            # 否则只剩 claiming 任务时 has_due=0，永远进不来
            try:
                _back = _fj2.reclaim_stale(_store2)
                if _back:
                    result["qzone_judge_reclaimed"] = _back
            except Exception:
                pass
        if _store2 is not None and _fj2.has_due_tasks(_store2):
            _budget2 = getattr(_plugin2, "budget", None)
            _gate2 = getattr(_plugin2, "budget_gate", None)
            _persona2 = _fj2.current_persona()
            _ep2, _md2, _hd2 = _fj2.llm_endpoint()
            if _budget2 is not None and _gate2 is not None and _ep2 and _persona2:
                try:
                    import httpx as _hx2

                    _tr2 = _hx2
                except Exception:
                    _tr2 = None
                result["qzone_judge_resume"] = await _fj2.run_once(
                    _store2,
                    automation=getattr(_plugin2, "automation", None),
                    persona=_persona2,
                    endpoint=_ep2,
                    model=_md2,
                    headers=_hd2,
                    budget=_budget2,
                    gate=_gate2,
                    transport=_tr2,
                )
            else:
                result["qzone_judge_resume_wait"] = "missing_budget_or_persona"
    except Exception as exc:
        result["qzone_judge_resume_error"] = type(exc).__name__

    # 2) 逛空间：读的是好友动态流，不是读自己主页
    #
    # 原来调 qzone.feed(limit=5)：那个接口是「查看某个人的空间」，
    # 没给目标时会回退到登录账号自己，于是把你自己的说说当成外部见闻写进记忆。
    # 好友动态流在 browse_timeline / timeline，两者语义不同，不能混用。
    if extra.get("qzone_read_others"):
        try:
            if now - last_run("qzone_feed") >= 6 * 3600 and automatic.allowed("feed"):
                items = []
                try:
                    items = (
                        await abilities.ext.qzone.browse_timeline(
                            limit=5, remember=False
                        )
                        or []
                    )
                except Exception as exc:
                    result["qzone_feed_error"] = f"{type(exc).__name__}: {exc}"[:200]
                result["qzone_feed"] = f"读到 {len(items)} 条好友动态"
                if items:
                    try:
                        from .feed_write import remember

                        plugin = getattr(abilities.runtime, "_plugin", None)
                        store = getattr(plugin, "store", None)
                        # 登录账号：用来排除她自己的说说读回来
                        account = ""
                        try:
                            auth = await abilities.ext.qzone.auth()
                            account = str(getattr(auth, "uin", "") or "")
                        except Exception:
                            account = ""
                        # 先落来源任务，不直接建记忆；判断闭环后续处理
                        result["qzone_staged"] = await asyncio.to_thread(
                            remember, store, items, account=account, stage_only=True
                        )
                        # 同一轮里跑一次判断（没有判断器时留 defer）
                        try:
                            from . import feed_judge

                            # 用插件当前实际 provider（异步接口）
                            _provider = None
                            try:
                                _provider = (
                                    abilities.runtime.context.get_using_provider()
                                )
                            except Exception:
                                _provider = getattr(plugin, "_judge_provider", None)
                            # 当前人格：读 personas 表里用户实际选的那个
                            _persona = feed_judge.current_persona()
                            # 真实 endpoint/model/headers：复用 extractor 的精确配置
                            _endpoint, _model, _headers = feed_judge.llm_endpoint()
                            # 预算：用插件自己的 budget / budget_gate，不另建一份额度
                            _http = None
                            _budget = getattr(plugin, "budget", None)
                            _gate = getattr(plugin, "budget_gate", None)
                            # 预算边界由 feed_judge 按每个任务自己的 job_id 建，
                            # 这里只传真实实例，不再手拼 request_key
                            _transport = None
                            if _budget is not None and _endpoint:
                                try:
                                    import httpx as _httpx

                                    _transport = _httpx
                                except Exception:
                                    _transport = None
                            # 缺必需装配就停在等待，不直连 provider
                            _missing = []
                            if _budget is None:
                                _missing.append("budget")
                            if _gate is None:
                                _missing.append("gate")
                            if not _endpoint:
                                _missing.append("endpoint")
                            if not _persona:
                                _missing.append("persona")
                            if _missing:
                                result["qzone_judge_wait"] = ",".join(_missing)
                                # 持久记录等待原因，不再往下调用
                                try:
                                    from . import feed_judge as _fj

                                    _fj.mark_waiting(store, ",".join(_missing))
                                except Exception:
                                    pass
                                _log(result)
                                return result
                            result["qzone_judged"] = await feed_judge.run_once(
                                store,
                                provider=_provider,
                                automation=getattr(plugin, "automation", None),
                                persona=_persona,
                                endpoint=_endpoint,
                                model=_model,
                                headers=_headers,
                                budget=_budget,
                                gate=_gate,
                                transport=_transport,
                            )
                        except Exception as exc:
                            result["qzone_judge_error"] = type(exc).__name__
                    except Exception as exc:
                        result["qzone_save_error"] = type(exc).__name__
                status = getattr(abilities.ext.qzone, "last_browse_status", "")
                automatic.note("feed", {"ok": "done", "failed": "failed"}.get(status, "skipped"))
                mark_run("qzone_feed", {"count": len(items)})
                _log(result)
                return result
        except Exception as exc:
            result["qzone_feed_error"] = f"{type(exc).__name__}: {exc}"[:200]
            _log(result)

    # 3) 签名
    if extra.get("signature_auto_update"):
        try:
            interval_hours = max(
                1, min(168, Cfg(cfg).int("qq_extra.signature_interval_hours", 6))
            )
            if now - last_run("signature") >= interval_hours * 3600:
                if not automatic.allowed("signature"):
                    return result
                decision = await _signature_decision(abilities, _affect_now(), now)
                if not automatic.allowed("signature"):
                    return result
                if decision["action"] == "keep":
                    mark_run("signature")
                    automatic.note("signature", "skipped", "unchanged")
                    result["signature"] = {
                        "ok": False,
                        "action": "keep",
                        "reason": decision["reason"],
                    }
                else:
                    text = decision["text"]
                    ok, note = await abilities.ext.set_signature(text)
                    if not ok and not automatic.allowed("signature"):
                        return result
                    mark_run("signature")
                    automatic.note("signature", "accepted" if ok else "unconfirmed")
                    result["signature"] = {
                        "ok": ok,
                        "action": "update",
                        "reason": decision["reason"],
                        "note": note,
                        "text": text,
                    }
                    if ok:
                        store = abilities.runtime.store
                        recent = await store.kv_get(SIGNATURE_RECENT_KEY, [])
                        recent = recent if isinstance(recent, list) else []
                        await store.kv_set(
                            SIGNATURE_RECENT_KEY, (recent + [text])[-SIGNATURE_KEEP:]
                        )
                _log(result)
                return result
        except Exception as exc:
            mark_run("signature")
            automatic.note("signature", "failed")
            result["signature_error"] = f"{type(exc).__name__}: {exc}"[:200]
            _log(result)

    _log(result)
    return result
