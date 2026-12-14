"""Retrieve web results within the configured daily quota."""

from __future__ import annotations

import datetime
import json
import re
import time
from pathlib import Path

import paths

SEARCH_URL = "https://api.deepseek.com/v1/tools/search"
CONFIG_PATH = Path(paths.PLUGIN_DATA_DIR) / "websearch_config.json"
USAGE_PATH = Path(paths.PLUGIN_DATA_DIR) / "websearch_usage.json"
ASTRBOT_CONFIG = Path(paths.ASTROBOT_ROOT) / "data" / "cmd_config.json"

DEFAULTS = {
    "enabled": True,
    "daily_limit": 200,
    "count": 5,
    "timeout": 12,
}

# 明确在要她查
EXPLICIT = (
    "查一下", "查一查", "查查", "帮我查", "搜一下", "搜搜", "帮我搜",
    "上网查", "网上查",
    # 「上网帮我看看」这种也算要查——以前漏了，她嘴上说去搜、其实没搜
    "上网看", "上网帮", "网上看", "帮我看看", "帮我瞧瞧", "帮我找",
    "找找看", "看一下有没有", "有没有卖",
)
# 这些词配上问句，等于要实时信息
LIVE = (
    "天气",
    "气温",
    "几度",
    "下雨",
    "热搜",
    "新闻",
    "股价",
    "汇率",
    "油价",
    "票价",
    "价格",
    "多少钱",
    "几点",
    "日落",
    "日出",
    "最新",
    "更新了",
)
QUESTION = ("吗", "呢", "?", "？", "怎么样", "是多少", "多少", "查")
# 追问：要更准/更具体的数字
FOLLOWUP = ("准确", "具体", "详细", "数字", "再来", "再看", "最新", "到底", "确认")


def _read_json(path, default):
    try:
        # AstrBot 主配置带 BOM，用 utf-8-sig 读，不然整份配置会被当成读失败。
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else default
    except (OSError, ValueError):
        return default


def config() -> dict:
    data = dict(DEFAULTS)
    data.update({k: v for k, v in _read_json(CONFIG_PATH, {}).items() if k in DEFAULTS})
    return data


def _api_key() -> str:
    """从 AstrBot 主配置里取搜索 key（用户已经配好的那份）。"""
    raw = _read_json(ASTRBOT_CONFIG, {})
    settings = raw.get("provider_settings") or {}
    keys = settings.get("websearch_deepseek_key") or []
    if isinstance(keys, str):
        keys = [keys]
    for key in keys:
        if isinstance(key, str) and key.strip():
            return key.strip()
    return ""


def wants_search(text: str, recent=()) -> bool:
    """这句是不是在要"只有联网才知道"的东西。

    除了直接问，也要认"追问"：他上一句还在问天气，这句只说"想看准确一点的数字"，
    这时候不查就等于放她去编。
    """
    value = str(text or "")
    if not value.strip():
        return False
    if any(word in value for word in EXPLICIT):
        return True
    # 只要句子里出现"查/搜"就当要查——词表永远列不全（"你重新查"就漏过）。
    if "查" in value or "搜" in value:
        return True
    if any(word in value for word in LIVE) and any(mark in value for mark in QUESTION):
        return True
    # 追问：要"更准/具体/最新的数字"，而前面几轮还在聊同一件事
    if any(mark in value for mark in FOLLOWUP):
        for item in recent or ():
            prior = str(item or "")
            if any(word in prior for word in LIVE) or any(
                word in prior for word in EXPLICIT
            ):
                return True
    return False


# 检索词里这些词只会把结果带偏（"宝 帮你查一下…"会搜出一堆废页）
CLEAN_WORDS = (
    "你",
    "帮我",
    "帮忙",
    "查一下",
    "查一查",
    "查查",
    "搜一下",
    "搜搜",
    "上网查",
    "网上查",
    "看看",
    "一下",
    "帮",
    "你要",
    "吗",
    "呢",
)


def _clean_query(text: str) -> str:
    value = str(text or "")
    for word in CLEAN_WORDS:
        value = value.replace(word, " ")
    value = re.sub(r"[，,。！!？?、~～]+", " ", value)
    _addr = "|".join(__import__("identity_who").self_names() + __import__("identity_who").owner_names() + ["喂", "哎", "嗯"])
    value = re.sub(r"^(?:" + _addr + r")[\s，,]*", "", value.strip())
    value = re.sub(r"\s+", " ", value).strip()
    # 关键词顺序会影响结果：把最长的那个词挪到最前面
    # （"攻略 新时代科技困难版的" 搜得稀烂，"新时代科技困难版的 攻略" 才像话）。
    parts = [p for p in value.split(" ") if p]
    if len(parts) > 1:
        parts.sort(key=len, reverse=True)
        value = " ".join(parts)
    return value[:128] or str(text or "")[:128]


def query_for(text: str, recent=()) -> str:
    """追问时用前面那句当检索词，否则用本句；两种都要先洗掉称呼和客套。"""
    value = str(text or "")
    if any(word in value for word in EXPLICIT) or any(
        word in value for word in LIVE
    ):
        return _clean_query(value)
    for item in reversed(list(recent or ())):
        prior = str(item or "")
        if any(word in prior for word in LIVE) or any(
            word in prior for word in EXPLICIT
        ):
            return _clean_query(prior)
    return _clean_query(value)


def _today() -> str:
    return datetime.date.today().isoformat()


def _usage() -> int:
    data = _read_json(USAGE_PATH, {})
    if str(data.get("date") or "") != _today():
        return 0
    try:
        return int(data.get("count") or 0)
    except (TypeError, ValueError):
        return 0


def _bump_usage() -> None:
    try:
        USAGE_PATH.parent.mkdir(parents=True, exist_ok=True)
        USAGE_PATH.write_text(
            json.dumps({"date": _today(), "count": _usage() + 1}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass


async def search(query: str, *, count: int | None = None, timeout: float | None = None):
    """调 DeepSeek 的搜索接口。返回 [{title, url, summary}]，失败返回 None。"""
    try:
        import aiohttp
    except ImportError:  # pragma: no cover
        from .soft_deps import Missing as _Missing

        aiohttp = _Missing("aiohttp")

    cfg = config()
    key = _api_key()
    if not key:
        return None
    payload = {
        "query": str(query or "")[:128],
        "count": int(count or cfg["count"]),
        "need_content": False,
        "ori_question": str(query or "")[:128],
    }
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    try:
        timeout_obj = aiohttp.ClientTimeout(total=float(timeout or cfg["timeout"]))
        async with aiohttp.ClientSession(timeout=timeout_obj, trust_env=True) as session:
            async with session.post(SEARCH_URL, json=payload, headers=headers) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
    except Exception:  # noqa: BLE001 - 网络问题一律当"没查到"
        return None
    items = []
    this_year = datetime.date.today().year
    for row in data.get("results") or []:
        if not isinstance(row, dict):
            continue
        years = [int(y) for y in re.findall(r"(20\d{2})\s*年", str(row.get("summary") or ""))]
        if years and max(years) < this_year - 1:
            # 整段都在讲好几年前的天气，拿来答今天只会误导。
            continue
        summary = str(row.get("summary") or row.get("snippet") or "").strip()
        title = str(row.get("title") or "").strip()
        url = str(row.get("url") or "").strip()
        if not (summary or title):
            continue
        items.append({"title": title, "url": url, "summary": summary})
    return items or None


def _domain(url: str) -> str:
    match = re.match(r"https?://([^/]+)", str(url or ""))
    return match.group(1) if match else ""


NOISE = ("来源", "更新", "浏览", "点击", "版权", "责任编辑", "原标题", "分享到", "扫码", "发布时间", "字号", "打印")


def _score(line: str) -> int:
    """一句话里有多少"能用的东西"。天气要数字+单位，新闻要事实。"""
    score = len(re.findall(r"\d+", line))
    # "2026年07月27日"这种整行是日历表，不是今天的读数，要压下去。
    if re.search(r"\d{4}\s*年\s*\d{1,2}\s*月", line):
        score -= 4
    if re.search(r"℃|度|%|毫米|级风|级", line):
        score += 3
    if re.search(r"最高|最低|当前|today|今天", line):
        score += 1
    return score


def _core(items):
    """从结果里挑出最有用的那一两句，不保留整段摘要。"""
    picks = []
    for item in items[:5]:
        for sentence in re.split(r"[。\n！!]", str(item.get("summary") or "")):
            line = re.sub(r"\s+", " ", sentence).strip(" #*-")
            # "今天19:34更新" 这种尾巴先摘掉，别因为它把整句有用的读数丢掉。
            line = re.sub(r"(今天|昨天)?\s*\d{1,2}[:：]\d{2}\s*(更新|发布)", "", line).strip()
            if len(line) < 10 or any(word in line for word in NOISE):
                continue
            # 纯日期行（2017-01-04 14:42）不是内容
            if re.match(r"^\d{4}[-/年]", line):
                continue
            # 注意：**不能要求必须有数字**。天气要数字，但"XX 是什么"这类
            # 条目常常一句数字都没有，按数字过滤就把整条知识扔了
            #（"新时代科技是…整合包" 就是这么被丢的）。
            if any(line[:30] in seen for seen in picks):
                continue
            picks.append((_score(line), line[:80]))
            break
    picks.sort(key=lambda x: -x[0])
    out = []
    for _, line in picks:
        if any(line[:30] in kept for kept in out):
            continue
        out.append(line)
        if len(out) >= 2:
            break
    return out


def _leading_reading(items):
    """天气这类问题：优先拿"21 阴 …"这种开头就是读数的句子。"""
    for item in items[:5]:
        for sentence in re.split(r"[。\n！!]", str(item.get("summary") or "")):
            line = re.sub(r"\s+", " ", sentence).strip(" #*-")
            line = re.sub(r"(今天|昨天)?\s*\d{1,2}[:：]\d{2}\s*(更新|发布)", "", line).strip()
            if re.search(r"\d{4}\s*年\s*\d{1,2}\s*月", line):
                continue
            if re.match(r"^\d+(\.\d+)?\s*℃?", line) and re.search(
                r"阴|晴|多云|小雨|中雨|大雨|雪|雾|霾|风", line
            ):
                return line[:60]
    return ""


def _render(items, now_ts, query="") -> str:
    """只给核心：一句结论 + 一句补充 + 出处 + 一条约束。

    她不需要原文；把整段摘要塞进去既占预算，又容易让她把无关数字读进去。
    """
    clock = datetime.datetime.fromtimestamp(now_ts).strftime("%H:%M")
    picks = _core(items)
    weather = any(word in str(query) for word in ("天气", "气温", "几度", "下雨", "温度"))
    lead = _leading_reading(items) if weather else ""
    if lead:
        picks = [lead] + [p for p in picks if p[:20] != lead[:20]]
    if not picks:
        return _miss(now_ts, "搜到了页面，但没读到能用的数字。")
    source = _domain(items[0].get("url") or "")
    lines = ["【刚查到的（%s）】%s" % (clock, picks[0])]
    for extra in picks[1:2]:
        lines.append("· " + extra)
    if source:
        lines.append("出处：%s。只按这些答，没有的数字说没查到。" % source)
    return "\n".join(lines)


def _miss(now_ts, why: str) -> str:
    clock = datetime.datetime.fromtimestamp(now_ts).strftime("%H:%M")
    return (
        "【%s 查过，但没查到】\n"
        "%s\n"
        "这次照实说你没查到现在的内容，不要凭印象给数字或版本号。"
        % (clock, why)
    )


LOCAL_MARKS = ("附近", "周边", "旁边", "楼下", "小区", "这一带", "附近有", "最近有")


def _is_local(text: str) -> bool:
    """问的是"他身边"的东西（店、药店、超市）。"""
    value = str(text or "")
    if not any(mark in value for mark in LOCAL_MARKS):
        return False
    return any(
        w in value
        for w in ("店", "吃", "喝", "买", "超市", "药店", "银行", "外卖", "食堂", "摊")
    )


_LAST_AT = 0.0


def last_search_at() -> float:
    """最近一次真去联网的时间（她说了要查没查时要对账）。"""
    return float(_LAST_AT)


LIVE_HINT_KEYS = (
    "天气",
    "气温",
    "下雨",
    "汇率",
    "股价",
    "票价",
    "油价",
    "比分",
    "赛程",
    "新闻",
    "最新",
)


def live_data_hint(text: str, now_ts: float, kind: str = "private"):
    """他要的是"只有实时才知道"的东西：提醒她可以查，但查不查由她定。"""
    if kind == "group":
        return None
    value = str(text or "")
    if not any(k in value for k in LIVE_HINT_KEYS):
        return None
    return {
        "kind": "nudge",
        "id": "web:hint",
        "text": (
            "\n【他问的可能是实时信息（天气/价格/新闻这类）。】\n"
            "你可以用 look_up 工具去查；不确定就别凭记忆报数字。\n"
        ),
    }


async def unit_for(text: str, now_ts: float, kind: str = "private", recent=()):
    """要查就查一次，返回一个注入单元；不需要查返回 None。"""
    cfg = config()
    if not cfg["enabled"] or kind == "group":
        return None
    # 「附近的店」这类：你要的是身边的位置，我们拿不到地图/点评数据。
    # 与其答应"我去搜"，不如直接说查不到。
    if _is_local(text):
        return {
            "kind": "web",
            "id": "web:local",
            "text": (
                "\n【他要的是他身边的店/东西，你没有位置和地图数据，查不到。】\n"
                "别答应「我去搜」「稍等」；直接说查不到，让他开地图或外卖软件看一眼；"
                "能帮的是想喝什么口味、推荐什么类型。\n"
            ),
        }

    if not wants_search(text, recent):
        return None
    query = query_for(text, recent)
    if _usage() >= int(cfg["daily_limit"]):
        return {
            "kind": "web",
            "id": "web:limit",
            "text": _miss(now_ts, "今天的联网查询次数用完了。"),
        }
    _bump_usage()
    global _LAST_AT
    _LAST_AT = time.time()
    items = await search(query)
    if not items:
        return {"kind": "web", "id": "web:miss", "text": _miss(now_ts, "搜索请求没返回结果。")}
    return {"kind": "web", "id": "web:%d" % int(time.time()), "text": _render(items, now_ts, text)}


def status() -> dict:
    """给自检/面板看的一眼状态。"""
    cfg = config()
    return {
        "enabled": bool(cfg["enabled"]),
        "has_key": bool(_api_key()),
        "used_today": _usage(),
        "daily_limit": int(cfg["daily_limit"]),
    }
