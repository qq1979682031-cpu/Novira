# -*- coding: utf-8 -*-
"""她说话的样子：从她自己的历史里统计，写成她自己的一份认知。

不是"限制句长"，是让她知道：我平时说话是短的、爱用这些语气词、
很少写排比。这份东西会进她的提示词，语气再飘的时候有个参照。
"""

from __future__ import annotations

import json
import re
import sqlite3
import time

try:
    from . import paths as _paths
except ImportError:
    import paths as _paths

PROFILE = _paths.PLUGIN_DATA_DIR / "style_profile.json"
REFRESH_HOURS = 24

PARTICLES = ("呀", "嘛", "呢", "啦", "啊", "嘛", "哦", "哈", "诶", "嗷")


def _db() -> str:
    return str(_paths.MEMORY_DB)


def build(limit: int = 400) -> dict:
    """看她最近的 400 句，算出她的语感。"""
    texts: list[str] = []
    try:
        con = sqlite3.connect("file:%s?mode=ro" % _db(), uri=True)
        rows = con.execute(
            "select text from chat_archive where role='assistant' "
            "order by at desc limit ?",
            (int(limit),),
        ).fetchall()
        con.close()
        texts = [str(r[0] or "").strip() for r in rows if str(r[0] or "").strip()]
    except sqlite3.Error:
        texts = []
    if not texts:
        return {}

    lens = sorted(len(t) for t in texts)
    n = len(lens)

    def pct(p):
        return lens[min(n - 1, int(n * p))]

    particles = {p: sum(1 for t in texts if p in t) for p in set(PARTICLES)}
    top_particles = [p for p, c in sorted(particles.items(), key=lambda x: -x[1]) if c][:3]

    # 她自己的短句（最能代表"她自然的说法"）
    short = [
        t
        for t in texts
        if 4 <= len(t) <= 18 and "\n" not in t and not re.search(r"因为|所以|其实", t)
    ][:3]

    # 长句占比：40 字以上的
    long_ratio = sum(1 for x in lens if x > 40) / n

    data = {
        "at": time.time(),
        "n": n,
        "median": pct(0.5),
        "p80": pct(0.8),
        "long_ratio": round(long_ratio, 2),
        "particles": top_particles,
        "samples": short,
    }
    try:
        PROFILE.parent.mkdir(parents=True, exist_ok=True)
        PROFILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return data


def load() -> dict:
    try:
        return json.loads(PROFILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def refresh_if_stale() -> dict:
    data = load()
    if not data or time.time() - float(data.get("at") or 0) > REFRESH_HOURS * 3600:
        return build()
    return data


def summary() -> str:
    """给她自己看的一句话：我平时说话什么样。"""
    data = refresh_if_stale()
    if not data:
        return ""
    parts = [
        "你平时一条话多在 %d 字上下，四成以下会超过 40 字" % int(data.get("median") or 0)
    ]
    if data.get("long_ratio", 0) >= 0.4:
        parts.append("可你最近长句偏多了")
    particles = "".join(data.get("particles") or [])
    if particles:
        parts.append("常带「%s」这种语气词" % particles)
    samples = data.get("samples") or []
    if samples:
        parts.append("你最自然的说法像：「%s」" % "」「".join(samples))
    return "（你自己的说话习惯：" + "；".join(parts) + "）"
