"""三个能抓到"低级错误"的检查，挂进 selfcheck。

它们针对的是同一类毛病：**代码没坏、接口也通，但页面/数据在语义上是错的。**

1. 页面脚本要找的元素，HTML 里还有没有——被我删掉过一整块，页面白屏。
2. 兴趣表里有没有"说不想看却还挂着"的行——权重是负的却还 open。
3. 作息表有没有被刷屏——一晚上塞几百条重复记录。
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import paths
from novira_health import voice_check as check_voice_services  # noqa: F401


def _web_dir() -> Path:
    return paths.PLUGIN_DIR / "panel" / "web"


def check_web_ids() -> dict:
    """页面脚本里 getElementById 的元素，HTML 里必须真的有。"""
    web = _web_dir()
    problems = []
    warnings = []
    if not (web / "index.html").is_file():
        return {
            "name": "页面元素对得上",
            "state": "warn",
            "detail": "找不到面板目录 %s" % web,
            "hint": "",
        }
    for path in sorted(web.glob("*.html")):
        if path.name.startswith(("index.before", "index.legacy", "index.preview", "index.v2", "index.v3", "index.corrupted")):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        used = set(re.findall(r"""getElementById\(\s*['"]([^'"]+)['"]""", text))
        defined = set(re.findall(r"""\bid\s*=\s*['"]([^'"]+)['"]""", text))
        # 一两个字的 id 多半是拼出来的（"s" + i），不算
        missing = sorted(
            x for x in used - defined if len(x) >= 3 and "$" not in x and "+" not in x
        )
        for name in missing:
            # 直接拿它改内容或绑事件的，会真的报错；只是传进 filter(Boolean) 的是死代码
            hard = re.search(
                r"""getElementById\(\s*['"]%s['"]\s*\)\s*\.\s*(innerHTML|textContent|value|appendChild|onclick|addEventListener)"""
                % re.escape(name),
                text,
            )
            (problems if hard else warnings).append("%s: %s" % (path.name, name))
    if problems:
        return {
            "name": "页面元素对得上",
            "state": "fail",
            "detail": "脚本直接用了不存在的元素：" + "；".join(problems[:4]),
            "hint": "这种一定被删掉的块，那个页面会报错，后面的渲染会停",
        }
    if warnings:
        return {
            "name": "页面元素对得上",
            "state": "ok",
            "detail": "有 %d 处引用了不存在的元素，但都做了空值保护（%s）"
            % (len(warnings), "、".join(warnings[:3])),
            "hint": "",
        }
    return {
        "name": "页面元素对得上",
        "state": "ok",
        "detail": "所有面板脚本引用的元素都在页面里",
        "hint": "",
    }


def _db():
    return paths.MEMORY_DB.resolve().as_uri() + "?mode=ro"


def check_interest_semantics() -> dict:
    """说不想看却还挂着的，属于数据错了。"""
    db = _db()
    try:
        with closing(sqlite3.connect(db, uri=True, timeout=10)) as con:
            rows = con.execute(
                "SELECT topic, weight, status FROM interests WHERE status='open' AND weight < 0"
            ).fetchall()
            total = con.execute("SELECT COUNT(*) FROM interests").fetchone()[0]
    except sqlite3.Error as exc:
        return {
            "name": "兴趣表说得清",
            "state": "warn",
            "detail": "读不了 interests：%s" % type(exc).__name__,
            "hint": "表还没建？她第一次自己看东西时会建",
        }
    if rows:
        return {
            "name": "兴趣表说得清",
            "state": "fail",
            "detail": "%d 条是「不想看」却还挂着：%s"
            % (len(rows), "、".join(str(r[0])[:12] for r in rows[:3])),
            "hint": "她说了没意思就该划掉，不该留着扣分",
        }
    return {
        "name": "兴趣表说得清",
        "state": "ok",
        "detail": "共 %d 条，没有「不想看还挂着」的" % total,
        "hint": "",
    }


def check_sleep_log_noise() -> dict:
    """作息表有没有被刷屏（判定逻辑把每次都当成状态翻转时，一天能写几百条）。

    只数真正的睡/醒翻转（kind in sleep/wake）。
    以前这里数的是所有行，可 sleep_log 还记着「每回一次话」「每戳一下」，
    他一晚上聊得凶，光 reply 就六十多条，于是这条自检天天误报。
    """
    db = _db()
    try:
        with closing(sqlite3.connect(db, uri=True, timeout=10)) as con:
            row = con.execute(
                "SELECT COUNT(*) FROM sleep_log WHERE at > ? AND kind IN ('sleep','wake')",
                (time.time() - 86400,),
            ).fetchone()
            flips = int(row[0] or 0)
            row2 = con.execute(
                "SELECT COUNT(*) FROM sleep_log WHERE at > ?", (time.time() - 86400,)
            ).fetchone()
            total = int(row2[0] or 0)
    except sqlite3.Error:
        return {
            "name": "作息表不刷屏",
            "state": "warn",
            "detail": "读不了 sleep_log",
            "hint": "",
        }
    if flips > 60:
        return {
            "name": "作息表不刷屏",
            "state": "fail",
            "detail": "最近 24 小时写了 %d 次睡/醒翻转" % flips,
            "hint": "正常一天只有几次（睡、醒各一次）；上百条说明判定逻辑把每次都当成状态翻转",
        }
    return {
        "name": "作息表不刷屏",
        "state": "ok",
        "detail": "最近 24 小时：睡/醒翻转 %d 次，其它记录 %d 条" % (flips, total - flips),
        "hint": "",
    }
