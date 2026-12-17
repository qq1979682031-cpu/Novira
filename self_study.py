"""Schedule topic exploration and record the resulting observations."""

from __future__ import annotations

import asyncio
import datetime
import json
import re
import sqlite3
import time
import urllib.request
from contextlib import closing
from pathlib import Path

try:  # 正常当包的一部分加载
    from . import paths, websearch
except ImportError:  # AstrBot 把插件根目录直接放进 sys.path 时
    import paths  # type: ignore[no-redef]
    import websearch  # type: ignore[no-redef]

SOURCE = "self_study"
DDL = """
CREATE TABLE IF NOT EXISTS self_study(
  id INTEGER PRIMARY KEY,
  at REAL NOT NULL,
  day TEXT NOT NULL,
  topic TEXT NOT NULL,
  line TEXT NOT NULL,
  url TEXT NOT NULL DEFAULT ''
)
"""

# 这些都能在面板「上网与自理」里改，改完下一次就生效。
CONFIG_PATH = Path(paths.PLUGIN_DATA_DIR) / "self_study_config.json"
DEFAULTS = {
    "enabled": True,
    # 后台每半小时"替她"查一次：这是我在替她做事，不是她自己在做。
    # 默认关掉；她要查就自己调工具（look_up），结论由她自己说出来。
    "min_gap_minutes": 30,
    "min_energy": 40,
}


def config() -> dict:
    out = dict(DEFAULTS)
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            out.update({k: v for k, v in data.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return out


# 这一段现在不再靠关键词触发了（见 unit_for 的说明）。
# 留着只是为了别的地方还能 import 到，不影响行为。
ASK_WORDS = (
    "你今天干嘛",
    "今天干什么",
    "今天做什么",
    "在忙什么",
    "忙什么呢",
    "自己干嘛",
    "自己做什么",
    "看什么了",
    "学了什么",
    "学东西",
    "今天做什么了",
)


def _con(db_path):
    con = sqlite3.connect(db_path, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _log(entry):
    """把每次"想做/做成/没做成"记一行，方便查她到底有没有在动。"""
    try:
        import time as _time

        target = Path(paths.PLUGIN_DATA_DIR) / "self_study_log.jsonl"
        legacy = Path(__file__).resolve().parent / "self_study_log.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() and legacy.exists():
            try:
                import shutil

                shutil.copy2(legacy, target)
            except OSError:
                pass
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 - 记账失败不影响她做事
        pass


def _awake(now_ts):
    """按她的精力判断现在能不能做事：睡着=不能，太累=不能。

    读不到精力就当作清醒（宁可做，也别因为读不到就整天不动）。
    """
    try:
        try:
            from . import energy
        except ImportError:
            import energy  # type: ignore[no-redef]

        state = energy.read(now_ts)
        return str(state.get("mode") or "") != "asleep", float(state.get("value") or 0)
    except Exception:  # noqa: BLE001 - 精力模块出问题不该让她整天不动
        return True, 100.0


def _today(now_ts) -> str:
    return datetime.datetime.fromtimestamp(now_ts).strftime("%Y-%m-%d")


def _used_today(db_path, today) -> int:
    with closing(_con(db_path)) as con, con:
        con.executescript(DDL)
        row = con.execute(
            "SELECT COUNT(*) FROM self_study WHERE day=?", (today,)
        ).fetchone()
    return int(row[0]) if row else 0


def _today_counts(db_path, today) -> dict:
    """今天每个话题看过几次。

    拦「今天搜过一模一样的词」和让她知道「这个今天已经看过了」都靠它。
    """
    with closing(_con(db_path)) as con, con:
        con.executescript(DDL)
        rows = con.execute(
            "SELECT topic, COUNT(*) FROM self_study WHERE day=? GROUP BY topic",
            (today,),
        ).fetchall()
    out = {}
    for topic, n in rows or ():
        key = str(topic or "").strip()
        if key:
            out[key] = int(n or 0)
    return out


def _last_at(db_path) -> float:
    with closing(_con(db_path)) as con, con:
        con.executescript(DDL)
        row = con.execute("SELECT MAX(at) FROM self_study").fetchone()
    return float(row[0] or 0) if row else 0.0


def _recent_topics(db_path, limit=8):
    with closing(_con(db_path)) as con, con:
        con.executescript(DDL)
        rows = con.execute(
            "SELECT topic FROM self_study ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return {str(r[0]) for r in rows}


# 这些标签是"流程词"，不是能查的东西
STOP_TAGS = {
    "记忆",
    "约定",
    "许可",
    "授权",
    "权限",
    "自主",
    "坦诚",
    "夸奖",
    "懂事",
    "值得",
    "关心",
    "分享",
    "用心",
    "记录",
    "重要",
    "上网",
    "同意",
    "试探",
}


def _pick_topic(db_path, now_ts):
    """从你们最近聊过的事里挑一个标签当话题。

    用记忆的标签，不用整句：整句话拿去搜只会搜出一堆无关页面
    （之前拿她的原话直接去搜，搜回来一整篇不相关的新闻）。
    """
    with closing(_con(db_path)) as con, con:
        con.executescript(DDL)
        rows = con.execute(
            "SELECT tags FROM memories WHERE status='active' "
            "AND category NOT IN ('底线','约定') ORDER BY id DESC LIMIT 60"
        ).fetchall()
    used = _recent_topics(db_path)
    for row in rows:
        try:
            tags = json.loads(row["tags"] or "[]")
        except (TypeError, ValueError):
            tags = []
        for tag in tags if isinstance(tags, list) else []:
            text = str(tag or "").strip()
            if not (2 <= len(text) <= 6):
                continue
            if text in STOP_TAGS or text in used:
                continue
            if re.search(r"\d", text):
                continue
            return text
    return ""


def _last_try_path() -> Path:
    return Path(paths.PLUGIN_DATA_DIR) / "self_study_last_try.json"


def _last_try() -> float:
    """上一次问过"要不要看"的时刻。

    她这次说"不想看"也算一次尝试，不然下一分钟又问她一遍，
    一天能烧掉几百次模型调用。
    """
    try:
        raw = json.loads(_last_try_path().read_text(encoding="utf-8-sig"))
        return float(raw.get("at") or 0)
    except (OSError, ValueError, TypeError):
        return 0.0


def _mark_try(now_ts, why: str = "") -> None:
    try:
        path = _last_try_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"at": float(now_ts), "why": str(why)[:80]}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass


def _human_gap_seconds(now_ts) -> float:
    """他最后一次说话是多久以前。给她当"要不要自己玩"的信号。"""
    try:
        hist = json.loads(
            (Path(paths.PLUGIN_DATA_DIR) / "history.json").read_text(encoding="utf-8-sig")
        )
    except (OSError, ValueError):
        return 0.0
    latest = 0.0
    for turns in (hist or {}).values():
        for turn in turns or []:
            if not isinstance(turn, dict):
                continue
            # history.json 里是 role/at；assistant 的那些是她说的话，不算"他多久没说话"
            if str(turn.get("role") or "") == "assistant" or turn.get("self"):
                continue
            try:
                ts = float(turn.get("at") or turn.get("ts") or 0)
            except (TypeError, ValueError):
                continue
            latest = max(latest, ts)
    if not latest:
        return 0.0
    return max(0.0, float(now_ts) - latest)


def _llm_json(prompt: str, timeout: float = 30.0):
    """问一次模型要 JSON。拿不到就返回 {}，绝不抛。"""
    cfg = _chat_provider()
    if not cfg:
        return {}
    from identity_who import persona_prompt

    prompt = persona_prompt() + "\n\n" + prompt
    body = json.dumps(
        {
            "model": cfg["model"],
            "temperature": 0.8,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        cfg["base"].rstrip("/") + "/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + cfg["key"],
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        raw = data["choices"][0]["message"]["content"]
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            return {}
        value = json.loads(match.group(0))
        return value if isinstance(value, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _chunks(text, size=2):
    body = str(text or "")
    return {body[i : i + size] for i in range(0, max(0, len(body) - size + 1))}


def _same_thing(a, b) -> bool:
    """两句话是不是在说同一样东西：两字片段重合 ≥2 就算。"""
    ca, cb = _chunks(a), _chunks(b)
    if not ca or not cb:
        return False
    return len(ca & cb) >= 2


def _repeat_of(query, counts, limit=2):
    """这个检索词，是不是今天已经翻过好几遍的那个东西。

    以前只比整串：「建兰水晶龙 叶型 辨别」和「建兰水晶龙 叶型特征 鉴别」
    字面不一样，就当成两件不同的事放过去了——于是一天能搜八遍同一株花。

    现在按「跟这次的词像不像」把今天搜过的算在一起：两条各搜一次，
    加起来就是两次，够数就该拦。两件事本身各不相干也不影响判断。
    """
    total = 0
    hit = ""
    for topic, times in (counts or {}).items():
        if _same_thing(query, str(topic)):
            total += int(times or 0)
            if not hit:
                hit = str(topic)
    return hit if total >= int(limit) else ""


def _fatigue_words(db_path, look_back=40, limit=3):
    """这几天她反复在看的那些东西。看腻了该换，但以前没人提醒过她。"""
    with closing(_con(db_path)) as con, con:
        con.executescript(DDL)
        rows = con.execute(
            "SELECT topic FROM self_study ORDER BY at DESC LIMIT ?", (int(look_back),)
        ).fetchall()
    topics = [str(r[0] or "").strip() for r in rows if str(r[0] or "").strip()]
    if len(topics) < 6:
        return []
    groups = []
    used = set()
    for i, topic in enumerate(topics):
        if i in used:
            continue
        members = {topic}
        used.add(i)
        for j in range(i + 1, len(topics)):
            if j in used:
                continue
            if _same_thing(topic, topics[j]):
                members.add(topics[j])
                used.add(j)
        groups.append((sorted(members), len(members)))
    groups.sort(key=lambda item: item[1], reverse=True)
    return [group[0][0] for group in groups if group[1] >= 3][: int(limit)]


def _revive_topics(db_path, now_ts, quiet_days=3, limit=2):
    """以前看过、当时说没意思、后来再没提过的。

    划掉就永不再出现太狠了——人是会回头的。放够久就重新摆在边上，
    看不看由她自己定。
    """
    with closing(_con(db_path)) as con, con:
        con.executescript(DDL)
        rows = con.execute(
            "SELECT topic, note, last_at FROM interests WHERE status='dropped' "
            "AND (? - last_at) >= ? ORDER BY last_at ASC LIMIT ?",
            (float(now_ts), float(quiet_days) * 86400.0, int(limit)),
        ).fetchall()
    return [{"topic": str(r["topic"]), "note": str(r["note"] or "")[:40]} for r in rows]


def _ask_plan(
    store,
    now_ts,
    energy_value,
    own: list,
    seen: list,
    counts=None,
    seeds=None,
    fatigue=None,
    revive=None,
    unseen=None,
) -> dict:
    """让她自己决定：现在想看点什么，还是不想看。

    以前这里只问"从最近聊过的事里挑一件"，所以她看的东西永远绕着你转。
    现在把三样都摆在她面前：自己惦记的、最近看过的、你多久没说话；
    看小说、刷贴吧、怪冷知识，都算"看"。

    counts 是今天每个话题看过几次。今天已经看过两次的就不再摆出来——
    一个下午连看十三遍同一株兰花，那不是兴趣，是卡住了。
    """
    counts = counts or {}
    gap = _human_gap_seconds(now_ts)
    if gap >= 86400 * 2:
        gap_text = "他两天没跟你说话了"
    elif gap >= 3600:
        gap_text = "他上次说话是 %.1f 小时前" % (gap / 3600.0)
    else:
        gap_text = "他刚刚还在说话"

    stamp = datetime.datetime.fromtimestamp(now_ts)
    week = "一二三四五六日"[stamp.weekday()]
    # 不再按"今天看过几次"筛她：看不看、看几遍，是她的事。
    # 她看乏了会说「没意思」，那条就被划掉了；还想看就留着。
    # 这里只把最久没看的摆前面，让她自己轮着来。
    own_now = sorted(own, key=lambda x: float(x.get("last_at") or 0))
    unseen_set = {str(x) for x in (unseen or [])}
    own_text = (
        "\n".join(
            "- %s%s"
            % (
                str(item.get("topic")),
                (
                    "（今天已经看过 %d 次）" % counts[str(item.get("topic"))]
                    if counts.get(str(item.get("topic")))
                    else (
                        "（**一次都没看过**）"
                        if str(item.get("topic")) in unseen_set
                        else ""
                    )
                ),
            )
            for item in own_now
        )
        or "（暂时没有，想到什么就看什么）"
    )
    # 他点名让她去看、她却一次没打开的：单独提出来，别混在候选里被忽略
    asked_text = ""
    for item in own:
        topic = str(item.get("topic"))
        note = str(item.get("note") or "")
        if topic in unseen_set and any(
            w in note for w in ("让你", "去搜搜", "去看看", "搜搜看")
        ):
            asked_text = (
                "\n他特意让你去看的，你到现在一次都没打开过：%s\n"
                "（这不是打听他，是他让你去看的东西。这次优先看它。）\n" % topic
            )
            break
    seen_text = (
        "\n".join(
            "- %s：%s" % (str(item.get("topic")), str(item.get("line"))[:40])
            for item in seen
        )
        or "（今天还没看什么）"
    )
    bored = [t for t, n in (counts or {}).items() if n]
    bored_text = (
        "今天已经搜过这些词，别再搜一模一样的：" + "、".join(bored[:6]) + "\n"
        if bored
        else ""
    )
    seeds_text = (
        "\n".join("- " + str(s) for s in (seeds or [])[:3]) or "（这会儿没想起什么）"
    )
    fatigue_text = "、".join(fatigue) if fatigue else ""
    revive_text = (
        "、".join(
            "%s（当时觉得：%s）" % (item.get("topic"), item.get("note") or "没意思")
            for item in (revive or [])
        )
        if revive
        else ""
    )

    prompt = (
        "现在是 %s，周%s。你精力 %d/100。%s。\n"
        "你手上自己惦记着：\n%s\n"
        "%s"
        "这几天你反复在看：%s\n"
        "你最近想到过的（只是提醒你脑子里冒出过什么，不是让你去打听你）：\n%s\n"
        "之前看过、当时觉得没意思的：%s\n"
        "你今天已经看过：\n%s\n"
        "%s\n"
        "接下来这一会儿，你想不想自己看点什么？可以继续你惦记着的，"
        "也可以突然想到个新东西——小说、贴吧里的闲话、动物的冷知识、怪地方、老电影、手工，"
        "什么有意思看什么。前几天老盯着的那一样，这次就换换。"
        "不想看也完全可以，没人催你。\n"
        '只输出 JSON：{"want": true 或 false, "query": "想搜的话搜什么（4-24 字）", '
        '"why": "一句话说说为什么"}'
    ) % (
        stamp.strftime("%H:%M"),
        week,
        int(energy_value),
        gap_text,
        own_text,
        asked_text,
        fatigue_text or "（没有反复盯着的东西）",
        seeds_text,
        revive_text or "（没有）",
        seen_text,
        bored_text,
    )
    plan = _llm_json(prompt)
    want = bool(plan.get("want"))
    query = str(plan.get("query") or "").strip()[:24]
    if want and not query:
        want = False
    return {"want": want, "query": query, "why": str(plan.get("why") or "")[:80]}


def _say_in_own_words(topic: str, items: list) -> dict:
    """看完让她用自己的话说一句，并自己判断还想不想继续。

    返回 {"say": "她的话", "keep": bool}。拿不到就用原文顶一下。
    """
    lines = []
    for item in items[:4]:
        title = str(item.get("title") or "").strip()
        text = str(item.get("text") or item.get("snippet") or "").strip()
        core = websearch._core([item]) or ""
        body = str(core or text or title)[:120]
        if body:
            lines.append("- " + body)
    if not lines:
        return {"say": "", "keep": False}
    prompt = (
        "你刚才自己搜了「%s」，看到这些：\n%s\n\n"
        "用你自己的话说一句：你看到了什么，有没有意思。20~40 字，像随口说的，"
        "不要总结成条目，不要说“根据资料”。\n"
        "再自己判断一下：还想不想接着看这个？\n"
        '只输出 JSON：{"say": "你的话", "keep": true 或 false}'
    ) % (topic, "\n".join(lines))
    data = _llm_json(prompt)
    say = str(data.get("say") or "").strip().strip("“”\"'")
    keep = bool(data.get("keep"))
    if not say:
        say = _pick_line(websearch._core(items))
    return {"say": say[:90], "keep": keep}


async def tick(store, now_ts):
    """她自己的那点时间：想看就看，不想看就不看。

    没有每日配额，也没有"每次必须查到一条"。只留一个最小间隔防刷。
    """
    db_path = str(getattr(store, "db_path", "") or "")
    if not db_path:
        return None
    cfg = config()
    if not cfg.get("enabled", True):
        return None
    awake, energy_value = _awake(now_ts)
    if not awake or energy_value < float(cfg.get("min_energy") or 0):
        return None
    today = _today(now_ts)
    gap = max(60.0, float(cfg.get("min_gap_minutes") or 30) * 60.0)
    if now_ts - max(_last_at(db_path), _last_try()) < gap:
        return None

    log = {"at": float(now_ts), "energy": energy_value, "tries": []}
    try:
        import interests as _interests
    except ImportError:
        from . import interests as _interests  # type: ignore[no-redef]

    # 他让她「自己去搜搜」的东西，先捡进兴趣表；不然她嘴上答应、一次也不搜。
    try:
        await asyncio.to_thread(_interests.harvest, db_path, now_ts)
    except Exception:
        pass
    own = _interests.open_topics(db_path, 6)
    seen = _interests.day_summary(db_path, now_ts, 3)

    counts = _today_counts(db_path, today)
    # 想法的来源不能只有「搜索记录表」：把最近她脑子里冒出过的东西、
    # 反复盯着的、以及很久没碰的旧兴趣一起摆过去，让她自己挑。
    seeds = _seed_lines(db_path, 5)
    fatigue = _fatigue_words(db_path)
    revive = _revive_topics(db_path, now_ts)
    # 哪些是「她一次都没打开过」的：他点名让她去看的那类，常常就卡在这儿
    unseen = []
    try:
        with closing(_con(db_path)) as con:
            _studied = [
                str(r[0] or "")
                for r in con.execute(
                    "SELECT topic FROM self_study WHERE at >= ? ORDER BY at DESC LIMIT 300",
                    (float(now_ts) - 30 * 86400,),
                ).fetchall()
            ]
        for _item in own:
            _topic = str(_item.get("topic") or "")
            if _topic and not any(_same_thing(_topic, s) for s in _studied):
                unseen.append(_topic)
    except Exception:
        unseen = []

    # 他点名让她看的那种，超过 12 小时还没看，就别再问"想不想"了：
    # 直接去看，看完再回来。自己不主动，最后就变成"你讲给我听"。
    _forced = None
    try:
        _asked = pending_asked(db_path, now_ts)
        if _asked:
            _best = max(
                (
                    float(x.get("last_at") or 0)
                    for x in own
                    if str(x.get("topic")) in _asked
                ),
                default=0.0,
            )
            if now_ts - _best >= 12 * 3600:
                _forced = _asked[0]
    except Exception:
        _forced = None

    if _forced:
        log["tries"].append({"topic": _forced, "why": "他让我去看的，拖太久了"})
        plan = {"want": True, "query": _forced, "why": "他点名让我去看的，不能再拖"}
    else:
        plan = await asyncio.to_thread(
            _ask_plan,
            store,
            now_ts,
            energy_value,
            own,
            seen,
            counts,
            seeds=seeds,
            fatigue=fatigue,
            revive=revive,
            unseen=unseen,
        )
    if not plan.get("want"):
        log["tries"].append(
            {"topic": "", "why": "她这次不想看", "why2": plan.get("why", "")}
        )
        _mark_try(now_ts, "declined")
        _log(log)
        return None

    topic = plan["query"]

    # 三天内翻过的同一件事就别再搜了：今天两遍、昨天前天翻过的都算。
    # （这段以前写在算出 topic 之前，引用了还没定义的东西，报错被吞，等于没跑）
    try:
        with closing(_con(db_path)) as con:
            _rows = con.execute(
                "SELECT topic FROM self_study WHERE at >= ? ORDER BY at DESC LIMIT 60",
                (float(now_ts) - 3 * 86400,),
            ).fetchall()
        for (_old,) in _rows:
            if _same_thing(str(topic), str(_old or "")):
                log["tries"].append(
                    {"topic": topic, "why": "三天内翻过：%s" % str(_old)[:20]}
                )
                _mark_try(now_ts, "seen_recently")
                _log(log)
                return None
    except Exception:
        pass

    # 同一件事今天已经翻过两遍。
    # 以前是「同一个词搜过就算」，换个说法就绕过去了，所以她一天能搜八遍同一株花。
    same = _repeat_of(str(topic), counts, limit=2)
    if same:
        log["tries"].append(
            {
                "topic": topic,
                "why": "同一件事今天翻过两遍：%s" % same,
                "why2": plan.get("why", ""),
            }
        )
        _mark_try(now_ts, "same_thing")
        _log(log)
        return None

    items = await websearch.search(str(topic), count=4)
    if not items:
        log["tries"].append({"topic": topic, "why": "no_result"})
        _mark_try(now_ts, "no_result")
        _log(log)
        return None

    # 先看这些网页是不是以前就看过的：全是旧的 = 没学到新东西
    try:
        _seen = seen_urls(db_path, topic)
        _fresh = [
            i
            for i in items
            if str(i.get("url") or "").strip()
            and str(i.get("url") or "").strip() not in _seen
        ]
    except Exception:
        _fresh = list(items)
    if not _fresh:
        log["tries"].append({"topic": topic, "why": "还是那几篇旧的"})
        _mark_try(now_ts, "nothing_new")
        _log(log)
        try:
            _interests.remember(
                db_path, topic, "翻来覆去还是那几篇", -0.35, float(now_ts)
            )
        except Exception:
            pass
        return None

    mark_seen(db_path, topic, [str(i.get("url") or "") for i in _fresh[:5]], now_ts)
    items = _fresh + [i for i in items if i not in _fresh]

    said = await asyncio.to_thread(_say_in_own_words, topic, items)
    line = str(said.get("say") or "").strip()
    if not line:
        log["tries"].append({"topic": topic, "why": "no_usable_line"})
        _mark_try(now_ts, "no_usable_line")
        _log(log)
        return None

    url = str(items[0].get("url") or "")[:200]
    with closing(_con(db_path)) as con, con:
        con.executescript(DDL)
        # 同一个网址 10 分钟内只记一次：两个入口同时开工时不重复
        dup = con.execute(
            "SELECT 1 FROM self_study WHERE url=? AND at > ? LIMIT 1",
            (url, float(now_ts) - 600),
        ).fetchone()
        if dup:
            log["tries"].append({"topic": topic, "why": "刚记过同一篇"})
            _mark_try(now_ts, "duplicate_recent")
            _log(log)
            return None
        con.execute(
            "INSERT INTO self_study(at,day,topic,line,url) VALUES(?,?,?,?,?)",
            (float(now_ts), today, topic, line, url),
        )
    # 这件事要变成她自己的记忆：以后聊到"你让我看的那件事"，
    # 她是"想起来了"，不是凭空编一句"记着呢没空"。
    try:
        await asyncio.to_thread(remember, store, topic, line, url, now_ts)
    except Exception:
        pass
    # 兴趣由她自己加、自己划：还想看就 +0.4，看乏了 -0.6
    _interests.remember(
        db_path,
        topic,
        line,
        0.4 if said.get("keep") else -0.6,
        float(now_ts),
    )
    _mark_try(now_ts, "ok")
    log["tries"].append(
        {
            "topic": topic,
            "why": "ok",
            "keep": bool(said.get("keep")),
            "plan": plan.get("why", ""),
        }
    )
    _log(log)
    return {"topic": topic, "line": line}


def _pick_line(candidates):
    """从候选句里挑一句像"讲事情"的，不像统计报表或目录条目。"""
    best, best_score = "", 0
    for line in candidates:
        text = str(line or "").strip()
        if not (12 <= len(text) <= 80):
            continue
        score = 0
        digits = len(re.findall(r"\d", text))
        if digits >= 3:
            score -= 3
        if re.match(r"^[（(]?\d", text):
            score -= 2
        if re.search(r"是|指|可以|怎么|方法|好处|区别|意思", text):
            score += 2
        if re.search(r"万|亿|同比|增长|参与人数|建成|场", text):
            score -= 3
        if score > best_score:
            best, best_score = text, score
    if best:
        return best[:80]
    # 兜底：候选全被否掉时，取第一句不像日期的正文
    for line in candidates:
        text = str(line or "").strip()
        if 12 <= len(text) <= 80 and not re.match(r"^\d{4}[-/年]", text):
            return text[:80]
    return ""


def _seen_ddl(con):
    con.execute(
        "CREATE TABLE IF NOT EXISTS study_seen("
        "topic TEXT NOT NULL, url TEXT NOT NULL, title TEXT, at REAL NOT NULL, "
        "PRIMARY KEY(topic, url))"
    )


def seen_urls(db_path: str, topic: str) -> set:
    """这个话题此前看过哪些网页。"""
    if not db_path or not topic:
        return set()
    try:
        with closing(_con(db_path)) as con, con:
            _seen_ddl(con)
            rows = con.execute(
                "SELECT url FROM study_seen WHERE topic=?", (str(topic)[:40],)
            ).fetchall()
        return {str(r[0] or "") for r in rows}
    except Exception:
        return set()


def mark_seen(db_path: str, topic: str, urls, now_ts=None) -> None:
    """把这些网页记成看过。"""
    if not db_path or not topic:
        return
    now = float(now_ts or time.time())
    try:
        with closing(_con(db_path)) as con, con:
            _seen_ddl(con)
            for url in urls:
                text = str(url or "").strip()[:300]
                if not text:
                    continue
                con.execute(
                    "INSERT OR IGNORE INTO study_seen(topic,url,at) VALUES(?,?,?)",
                    (str(topic)[:40], text, now),
                )
    except Exception:
        pass


def last_studied(db_path: str, topic: str) -> float:
    """这个话题最近一次是什么时候看的。"""
    if not db_path or not topic:
        return 0.0
    try:
        with closing(_con(db_path)) as con, con:
            con.executescript(DDL)
            row = con.execute(
                "SELECT MAX(at) FROM self_study WHERE topic=?", (str(topic)[:40],)
            ).fetchone()
        return float(row[0] or 0) if row else 0.0
    except Exception:
        return 0.0


def remember(
    store, topic: str, line: str, url: str = "", now_ts: float | None = None
) -> bool:
    """把"我今天自己查过什么"写进记忆。

    以前这件事只写进 self_study 表，聊天时她看不到——
    他问「我不是让你去看吗」，她只能编一句「记着呢没空」。
    写进记忆以后，这条会跟别的记忆一样被检索到，她自己知道。
    """
    body = str(line or "").strip()
    topic = str(topic or "").strip()
    if not body or topic is None:
        return False
    # 短一点更好被检索到：检索是按命中词数和长度排序的，
    # 一条上百字的长记忆会输给短句。
    _me = "她"
    try:
        _me = __import__("identity_who").self_name() or _me
    except Exception:
        pass
    text = "%s查过「%s」：%s" % (_me, topic[:18], body[:40])
    try:
        store.add(
            text,
            category="自我",
            tags=["自己查的"],
            importance=0.72,
            source="self_study",
            status="active",
            # 没有评估行的记忆会被判 pending_eval，永远进不了检索。
            # 这是她自己查到的、来源明确的事，直接给 slow 档。
            eval_result={
                "retention": "slow",
                "state": "active",
                "reason": "她自己查到的",
                "source_type": "explicit",
                "always_inject": False,
                # 少了这两个，validate_eval 会判无效 → 记忆变成"待评估"：
                # 检索不到，面板也确认不了（409）
                "window_days": 180,
                "confidence": 0.8,
            },
        )
        return True
    except Exception:
        return False


def record_own_lookup(
    store,
    topic: str,
    line: str,
    url: str = "",
    now_ts: float | None = None,
    new_info: bool = True,
) -> bool:
    """她自己查完一件事：表格 + 兴趣 + 记忆，一次落全。

    topic 是她查的题目，line 是她自己说出来的那句结论（不是别人总结的）。
    """
    topic = str(topic or "").strip()
    body = str(line or "").strip()
    if not topic or not body:
        return False
    now = float(now_ts or time.time())
    db_path = str(getattr(store, "db_path", "") or "")
    ok = False

    # 1) 记进"她自己查过什么"那张表（月度/近况都读这张）
    if db_path:
        try:
            with closing(_con(db_path)) as con, con:
                con.executescript(DDL)
                con.execute(
                    "INSERT INTO self_study(at,day,topic,line,url) VALUES(?,?,?,?,?)",
                    (
                        now,
                        datetime.date.fromtimestamp(now).isoformat(),
                        topic[:40],
                        body[:200],
                        str(url or "")[:200],
                    ),
                )
            ok = True
        except Exception:
            pass

        # 2) 兴趣跟着长：她自己查的，记 +0.4
        try:
            try:
                from . import interests as _interests
            except ImportError:
                import interests as _interests

            # 有新东西才算还想看；重复看到同一批就降权
            _interests.remember(db_path, topic, body, 0.4 if new_info else -0.35, now)
        except Exception:
            pass

    # 3) 写进她的记忆（用她自己的原话）
    try:
        ok = remember(store, topic, body, url, now) or ok
    except Exception:
        pass
    return ok


def pending_asked(db_path: str, now_ts: float) -> list:
    """他点名让她看、她还没看的那些话题。"""
    try:
        try:
            from . import interests as _interests
        except ImportError:
            import interests as _interests

        with closing(_con(db_path)) as con:
            studied = [
                str(r[0])
                for r in con.execute(
                    "SELECT topic FROM self_study WHERE at >= ? LIMIT 200",
                    (float(now_ts) - 30 * 86400,),
                ).fetchall()
            ]
        out = []
        for item in _interests.open_topics(db_path, 8):
            topic = str(item.get("topic") or "")
            note = str(item.get("note") or "")
            if not topic or not any(w in note for w in ("让你", "去搜搜", "去看看")):
                continue
            if any(w in note for w in ("搜出来", "看到", "搜到")):
                continue
            if any(_same_thing(topic, s) for s in studied):
                continue
            out.append(topic)
        return out
    except Exception:
        return []


def context_unit(db_path: str, now_ts: float) -> dict | None:
    """她自己的事，每轮都摆着：最近看过什么、还记得什么结论、还惦记什么。

    这些不是"等他提到才检索出来的记忆"——是她本来就该知道的。
    一个人读过的东西、正在惦记的事，不会因为没人问就当没发生过。
    """
    if not db_path:
        return None

    rows = []
    try:
        with closing(_con(db_path)) as con:
            rows = con.execute(
                "SELECT topic, line FROM self_study WHERE at >= ? ORDER BY at DESC LIMIT 8",
                (float(now_ts) - 30 * 86400,),
            ).fetchall()
    except sqlite3.Error:
        rows = []

    open_topics = []
    try:
        try:
            from . import interests as _interests
        except ImportError:
            import interests as _interests

        for item in _interests.open_topics(db_path, 6):
            topic = str(item.get("topic") or "").strip()
            if topic:
                open_topics.append(topic)
    except Exception:
        open_topics = []

    if not rows and not open_topics:
        return None

    lines = ["【你自己这些天的事（不用等他提，你本来就知道）】"]
    if rows:
        lines.append("你看过、也记得结论的：")
        for topic, line in rows[:6]:
            lines.append("- %s：%s" % (str(topic)[:20], str(line)[:44]))
    shown_topics = [str(topic) for topic, _line in rows[:6]]
    wish = [
        topic
        for topic in open_topics
        if not any(_same_thing(topic, s) for s in shown_topics)
    ]
    if wish:
        lines.append("你还惦记着、想再看的：" + "、".join(wish[:3]))
    lines.append(
        "这些是你自己的事，可以自然提起来，也可以只放在心里；别当成别人告诉你的。"
    )
    return {"kind": "nudge", "id": "self_knowledge", "text": "\n".join(lines)}


def _seed_lines(db_path, limit=5):
    """「你最近想到过什么」——种子要来自她自己，不是来自一张搜索记录表。

    三个来源：她自己记下的事、她自己写的日记、她一个人时做过的事。
    关系类记忆和带「你」的行一律不进：那些是两个人的私事，
    摆进搜索提示词里，她就又变成绕着你转了。
    """
    out = []
    for text in _recent_memories(db_path, limit):
        out.append(str(text))
    if len(out) < limit:
        with closing(_con(db_path)) as con, con:
            con.executescript(DDL)
            try:
                rows = con.execute(
                    "SELECT text FROM diary ORDER BY id DESC LIMIT 10"
                ).fetchall()
            except sqlite3.Error:
                rows = []
        for row in rows:
            text = re.sub(r"\s+", " ", str(row["text"] or "")).strip()
            if not text or "你" in text:
                continue
            out.append("（她自己写的）" + text[:50])
            if len(out) >= limit:
                break
    if len(out) < limit:
        with closing(_con(db_path)) as con, con:
            con.executescript(DDL)
            try:
                rows = con.execute(
                    "SELECT text FROM free_activity ORDER BY id DESC LIMIT 6"
                ).fetchall()
            except sqlite3.Error:
                rows = []
        for row in rows:
            text = re.sub(r"\s+", " ", str(row["text"] or "")).strip()
            if not text or "你" in text:
                continue
            out.append("（她一个人时）" + text[:50])
            if len(out) >= limit:
                break
    if len(out) < limit:
        # 还不够就用她自己记过的标签：短词，适合当"想到点什么"的引子，
        # 也不会把整段私事带进搜索词。
        with closing(_con(db_path)) as con, con:
            con.executescript(DDL)
            try:
                rows = con.execute(
                    "SELECT tags FROM memories WHERE status='active' "
                    "AND category IN ('喜好','习惯','事实','自我','事件') "
                    "ORDER BY id DESC LIMIT 40"
                ).fetchall()
            except sqlite3.Error:
                rows = []
        for row in rows:
            try:
                tags = json.loads(row["tags"] or "[]")
            except (TypeError, ValueError):
                tags = []
            for tag in tags if isinstance(tags, list) else []:
                text = str(tag or "").strip()
                if not (2 <= len(text) <= 8) or text in STOP_TAGS or "你" in text:
                    continue
                item = "（她记过的词）" + text
                if item in out:
                    continue
                out.append(item)
                if len(out) >= limit:
                    break
            if len(out) >= limit:
                break
    seen = set()
    unique = []
    for item in out:
        if item in seen:
            continue
        seen.add(item)
        unique.append(item)
    return unique[:limit]


def _recent_memories(db_path, limit=10):
    """最近她脑子里有的东西，拿来当「想到点什么」的种子。

    只取喜好、习惯、事实、自我、事件这几类。关系、疼爱、约定、底线那些
    是两个人的事：摆进来她就会去查你们的关系，而不是查她自己想看的东西——
    以前「看的东西永远绕着你转」就是这么来的。带「你」的行也直接跳过，
    免得私事被当成搜索词。
    """
    with closing(_con(db_path)) as con, con:
        rows = con.execute(
            "SELECT text FROM memories WHERE status='active' "
            "AND category IN ('喜好','习惯','事实','自我','事件') "
            "ORDER BY id DESC LIMIT ?",
            (int(limit) * 3,),
        ).fetchall()
    out = []
    for row in rows:
        text = re.sub(r"\s+", " ", str(row["text"] or "")).strip()
        if not text or "你" in text:
            continue
        out.append(text[:60])
        if len(out) >= int(limit):
            break
    return out


def _ask_query(memories):
    """让模型给一个"她真想查、且查得到"的具体话题。

    抽象词（学习、兴趣）搜出来全是废页；具体东西（草莓蛋糕怎么做、联盟改版）
    才查得到东西。这一步只产出检索词，不产出结论。
    """
    cfg = _chat_provider()
    if not cfg or not memories:
        return ""
    prompt = (
        "下面是她最近和你聊过的事。挑一件她可能想自己多了解一点的，"
        "写成一个具体、网上查得到的检索词（8-16 字）。"
        "必须是具体东西：食物、游戏、动物、地方、手工、某个技能怎么做，"
        "像“草莓蛋糕怎么做”“我的世界红石怎么用”。"
        "绝对不要抽象词（喜欢什么、兴趣、感情、人生）——那些搜出来全是废话。"
        '只输出 JSON：{"query": "..."}\n\n' + "\n".join("- " + m for m in memories)
    )
    body = json.dumps(
        {
            "model": cfg["model"],
            "temperature": 0.7,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        cfg["base"].rstrip("/") + "/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + cfg["key"],
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        raw = data["choices"][0]["message"]["content"]
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            return ""
        query = str(json.loads(match.group(0)).get("query") or "").strip()
        return query[:24] if 4 <= len(query) <= 24 else ""
    except Exception:  # noqa: BLE001 - 挑不出就退回标签
        return ""


def _chat_provider():
    """Use the same selected text model as background extraction."""
    try:
        from model_source import resolve

        key, base, model = resolve()
        return {"key": key, "base": base, "model": model}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def asked(text) -> bool:
    value = str(text or "")
    return any(word in value for word in ASK_WORDS)


def unit_for(store, text, now_ts):
    """她今天自己做过的事：常驻一小段，不再看主人怎么问。

    以前这里要求"用户说到特定词"才注入，结果这个单元上线到现在一次都没触发过
    （注入追踪里最近 40 次请求出现 0 次）。于是他问「你今天无聊的时候有没有自己
    上网学东西」，她手上一条材料都没有，就顺着编了三件——水晶龙、矿石、章鱼心脏。

    改成每天常驻：只列**今天**真做过的（自己查的题 + 自由活动），最多 3 条。
    字数在 200 以内，跟"昨天"那种材料一个量级。
    """
    db_path = str(getattr(store, "db_path", "") or "")
    if not db_path:
        return None
    day = datetime.datetime.fromtimestamp(float(now_ts)).strftime("%Y-%m-%d")
    rows = []
    try:
        with closing(_con(db_path)) as con:
            con.executescript(DDL)
            for row in con.execute(
                "SELECT topic, line, at FROM self_study WHERE day=? "
                "ORDER BY at DESC LIMIT 4",
                (day,),
            ):
                rows.append(
                    {
                        "topic": str(row["topic"]),
                        "line": str(row["line"]),
                        "at": row["at"],
                    }
                )
            # "翻旧账 / 重读旧日记 / 记今天一件事"也算她自己做的事
            try:
                for row in con.execute(
                    "SELECT kind, text, at FROM free_activity WHERE day=? "
                    "ORDER BY at DESC LIMIT 2",
                    (day,),
                ):
                    rows.append(
                        {
                            "topic": str(row["kind"]),
                            "line": str(row["text"]),
                            "at": row["at"],
                        }
                    )
            except sqlite3.Error:
                pass
    except sqlite3.Error:
        return None

    rows.sort(key=lambda r: float(r["at"]), reverse=True)
    rows = rows[:3]

    if not rows:
        return {
            "kind": "self",
            "id": "self2:none",
            "text": "【我今天自己做的事】\n今天还没自己查过什么，也没翻过旧账。"
            "被问到就照实说今天没做什么，别编。",
        }

    acts = ("翻旧账", "重读旧日记", "记今天一件事")
    lines = []
    for row in rows:
        clock = datetime.datetime.fromtimestamp(float(row["at"])).strftime("%H:%M")
        topic = str(row["topic"])
        body = str(row["line"]).split("\n")[0][:80]
        if topic in acts:
            lines.append("· %s %s：%s" % (clock, topic, body))
        else:
            lines.append("· %s 自己查了「%s」：%s" % (clock, topic, body))
    return {
        "kind": "self",
        "id": "self2:today",
        "text": "【我今天自己做的事（就这些，真做过的）】\n"
        + "\n".join(lines)
        + "\n被问到今天做了什么、学了什么，只能从上面这几件里挑；"
        "上面没写的，就是没做过，不许补充细节。",
    }
