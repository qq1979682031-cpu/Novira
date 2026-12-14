"""从别的记忆插件里找旧记忆。

不写死某一个插件的表结构：在 plugin_data 下找 sqlite / json，
按"哪一列像正文、哪一列像时间"来认。认出来的每条给出来源、条数、样例，
用户勾了再导。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3

TEXT_COLS = (
    "text",
    "content",
    "memory",
    "body",
    "fact",
    "summary",
    "judgment",
    "value",
    "message",
    "note",
    "memo",
    "detail",
    "description",
)
TIME_COLS = (
    "created_at",
    "occurred_at",
    "timestamp",
    "time",
    "at",
    "created",
    "date",
    "ctime",
    "ts",
    "updated_at",
)
CATEGORY_COLS = ("category", "type", "kind", "memory_type", "tag", "scope")

# 看见这些名字才知道是记忆类插件，避免把聊天日志也导进来
PLUGIN_HINTS = (
    "memory",
    "mem0",
    "memoir",
    "livingmemory",
    "angel",
    "companion",
    "remember",
    "congling",
    "记忆",
)

SKIP_TABLES = ("sqlite_sequence", "messages", "chat_archive", "raw", "log")

# 表名里得有这些词，才算"记忆"；纯聊天记录不算
TABLE_HINTS = (
    "memor",
    "fact",
    "atom",
    "document",
    "note",
    "insight",
    "knowledge",
    "profile",
    "persona",
    "relation",
    "impression",
    "event",
)


def _is_memory_plugin(name: str) -> bool:
    low = name.lower()
    return any(h in low for h in PLUGIN_HINTS)


def _norm_time(value) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    if v > 1e12:  # 毫秒
        v /= 1000.0
    if v < 1e8:  # 看着像天数或毫秒误存，统一丢掉
        return 0.0
    return v


def _pick(cols, candidates):
    low = {c.lower(): c for c in cols}
    for want in candidates:
        if want in low:
            return low[want]
    for c in cols:
        for want in candidates:
            if want in c.lower():
                return c
    return None


def _scan_sqlite(path: str, plugin: str) -> list[dict]:
    out = []
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return out
    try:
        con.row_factory = sqlite3.Row
        tables = [
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        ]
        for table in tables:
            low_table = table.lower()
            if low_table in SKIP_TABLES:
                continue
            if not any(h in low_table for h in TABLE_HINTS):
                continue
            try:
                cols = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
            except sqlite3.Error:
                continue
            text_col = _pick(cols, TEXT_COLS)
            if not text_col:
                continue
            time_col = _pick(cols, TIME_COLS)
            cat_col = _pick(cols, CATEGORY_COLS)
            sel = f'"{text_col}"'
            if time_col:
                sel += f',"{time_col}"'
            if cat_col and cat_col != text_col:
                sel += f',"{cat_col}"'
            try:
                rows = con.execute(f'SELECT {sel} FROM "{table}" LIMIT 5000').fetchall()
            except sqlite3.Error:
                continue
            if not rows:
                continue
            sample = []
            for row in rows[:3]:
                t = str(row[0] or "").strip()
                if t:
                    sample.append(t[:80])
            if not sample:
                continue
            out.append(
                {
                    "id": "sqlite:%s:%s:%s" % (path, table, text_col),
                    "plugin": plugin,
                    "kind": "sqlite",
                    "path": path,
                    "table": table,
                    "text_col": text_col,
                    "time_col": time_col or "",
                    "cat_col": cat_col or "",
                    "count": len(rows),
                    "sample": sample,
                }
            )
    finally:
        con.close()
    return out


JSON_TEXT_KEYS = ("text", "content", "memory", "fact", "body", "summary", "value")


def _walk_json(node, bucket):
    if isinstance(node, dict):
        for key in JSON_TEXT_KEYS:
            val = node.get(key)
            if isinstance(val, str) and 6 <= len(val.strip()) <= 400:
                at = 0.0
                for k in TIME_COLS:
                    if k in node:
                        at = _norm_time(node.get(k))
                        if at:
                            break
                cat = ""
                for k in CATEGORY_COLS:
                    if isinstance(node.get(k), str):
                        cat = str(node.get(k))[:20]
                        break
                bucket.append({"text": val.strip(), "at": at, "category": cat})
                break
        for val in node.values():
            _walk_json(val, bucket)
    elif isinstance(node, list):
        for item in node:
            _walk_json(item, bucket)


def _scan_json(path: str, plugin: str) -> list[dict]:
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    bucket = []
    _walk_json(data, bucket)
    if not bucket:
        return []
    sample = [x["text"][:80] for x in bucket[:3]]
    return [
        {
            "id": "json:%s" % path,
            "plugin": plugin,
            "kind": "json",
            "path": path,
            "table": "",
            "text_col": "",
            "time_col": "",
            "cat_col": "",
            "count": len(bucket),
            "sample": sample,
        }
    ]


def scan(plugin_data_dir: str, plugin_dir: str) -> list[dict]:
    """扫已知的记忆类插件数据，返回可导入的来源清单。"""
    sources = []
    roots = [plugin_data_dir, plugin_dir]
    seen = set()
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for base, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in ("node_modules", "__pycache__", ".git")]
            for name in files:
                full = os.path.join(base, name)
                low = name.lower()
                if low.endswith((".db", ".sqlite", ".sqlite3")):
                    if full in seen:
                        continue
                    seen.add(full)
                    plugin = os.path.basename(base)
                    if not _is_memory_plugin(plugin) and not _is_memory_plugin(full):
                        continue
                    sources.extend(_scan_sqlite(full, plugin))
                elif low.endswith(".json") and os.path.getsize(full) < 32 * 1024 * 1024:
                    if full in seen:
                        continue
                    seen.add(full)
                    plugin = os.path.basename(base)
                    if not _is_memory_plugin(plugin) and not _is_memory_plugin(full):
                        continue
                    sources.extend(_scan_json(full, plugin))
    sources.sort(key=lambda x: -x["count"])
    return sources


def collect(source: dict) -> list[dict]:
    """按来源读出全部条目。"""
    items = []
    if source["kind"] == "sqlite":
        try:
            con = sqlite3.connect(f"file:{source['path']}?mode=ro", uri=True)
        except sqlite3.Error:
            return items
        try:
            con.row_factory = sqlite3.Row
            cols = [r[1] for r in con.execute(f'PRAGMA table_info("{source["table"]}")')]
            sel = f'"{source["text_col"]}"'
            if source["time_col"]:
                sel += f',"{source["time_col"]}"'
            if source["cat_col"] and source["cat_col"] != source["text_col"]:
                sel += f',"{source["cat_col"]}"'
            for row in con.execute(f'SELECT {sel} FROM "{source["table"]}"'):
                text = str(row[0] or "").strip()
                if len(text) < 4 or len(text) > 2000:
                    continue
                at = _norm_time(row[1]) if source["time_col"] else 0.0
                cat = str(row[2] or "").strip()[:20] if source["cat_col"] else ""
                items.append({"text": text, "at": at, "category": cat})
        except sqlite3.Error:
            pass
        finally:
            con.close()
    else:
        try:
            with open(source["path"], encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return items
        bucket = []
        _walk_json(data, bucket)
        items = bucket
    return items


GUESS = (
    ("约定", ("答应", "约定", "说好", "承诺", "保证")),
    ("偏好", ("喜欢", "讨厌", "爱", "不爱", "更愿意", "习惯")),
    ("关系", ("你", "在一起", "关系", "叫我", "名字")),
    ("经历", ("那天", "那天晚上", "后来", "记得", "那次")),
)


def guess_category(text: str, hint: str = "") -> str:
    if hint:
        for want in ("约定", "偏好", "关系", "经历", "事实", "愿望", "偏好"):
            if want in hint:
                return want
    low = str(text or "")
    for cat, words in GUESS:
        if any(w in low for w in words):
            return cat
    return "事实"


def normalize(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(text or "")).lower()
