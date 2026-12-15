# -*- coding: utf-8 -*-
"""她自己的表情库：存、找、发，全在自己这边，不依赖别的插件。

表结构（memes.db 的 meme_items）：
    id, sha1, path, category, caption, tags, visible_text, source, created_at

用法：
    add_file(path, ...)     把一张图收进来（按 sha1 去重）
    search(query, n)        按她那句话找图
    random_by_category(cat) 按分类随机
    migrate_from_pack(dir)  把 meme_manager 的包整体搬进来（一次性）
"""

from __future__ import annotations

import hashlib
import json
import random
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

try:
    from . import paths as _paths
except ImportError:
    import paths as _paths

ROOT = Path(_paths.PLUGIN_DATA_DIR)
DB_PATH = ROOT / "memes.db"
FILES_DIR = ROOT / "memes"

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def _con() -> sqlite3.Connection:
    ROOT.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute(
        "CREATE TABLE IF NOT EXISTS meme_items("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "sha1 TEXT UNIQUE,"
        "path TEXT,"
        "category TEXT,"
        "caption TEXT,"
        "tags TEXT,"
        "visible_text TEXT,"
        "source TEXT,"
        "created_at REAL)"
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_meme_cat ON meme_items(category)")
    return con


def add_file(path, category="", caption="", tags=None, visible_text="", source="") -> int:
    """收一张图。返回 id；已存在返回已有 id。"""
    src = Path(path)
    if not src.is_file():
        return 0
    data = src.read_bytes()
    digest = hashlib.sha1(data).hexdigest()
    with closing(_con()) as con:
        row = con.execute("SELECT id FROM meme_items WHERE sha1=?", (digest,)).fetchone()
        if row:
            return int(row["id"])
        FILES_DIR.mkdir(parents=True, exist_ok=True)
        target = FILES_DIR / (digest + src.suffix.lower())
        if not target.exists():
            shutil.copyfile(src, target)
        cur = con.execute(
            "INSERT INTO meme_items(sha1,path,category,caption,tags,visible_text,source,created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (
                digest,
                str(target),
                str(category or ""),
                str(caption or ""),
                json.dumps(list(tags or []), ensure_ascii=False),
                str(visible_text or ""),
                str(source or ""),
                time.time(),
            ),
        )
        con.commit()
        return int(cur.lastrowid)


def count() -> int:
    with closing(_con()) as con:
        return int(con.execute("SELECT COUNT(*) FROM meme_items").fetchone()[0])


def search(query: str = "", category: str = "", limit: int = 8) -> list[dict]:
    """按她那句话找图：标签命中权重最高，其次分类、描述、图上文字。"""
    words = [w for w in str(query or "").replace("，", " ").replace("。", " ").split() if w]
    with closing(_con()) as con:
        rows = con.execute("SELECT * FROM meme_items").fetchall()
    scored = []
    for row in rows:
        item = dict(row)
        tags = str(item.get("tags") or "")
        caption = str(item.get("caption") or "")
        cat = str(item.get("category") or "")
        vt = str(item.get("visible_text") or "")
        score = 0.0
        if category and cat == category:
            score += 6.0
        for w in words:
            if w in tags:
                score += 4.0
            if w in caption:
                score += 2.0
            if w in vt:
                score += 3.0
            if w in cat:
                score += 2.5
        if not words and not category:
            score = 1.0
        if score > 0:
            scored.append((score, item))
    scored.sort(key=lambda x: x[0], reverse=True)
    top = [item for _, item in scored[: max(1, limit)]]
    if not top and not words and not category:
        with closing(_con()) as con:
            top = [dict(r) for r in con.execute("SELECT * FROM meme_items ORDER BY RANDOM() LIMIT ?", (limit,))]
    return top


def random_by_category(category: str) -> dict | None:
    with closing(_con()) as con:
        row = con.execute(
            "SELECT * FROM meme_items WHERE category=? ORDER BY RANDOM() LIMIT 1", (category,)
        ).fetchone()
    return dict(row) if row else None


def migrate_from_pack(pack_dir, source="meme_manager") -> dict:
    """把 meme_manager 的包搬进来：图片 + 它的语义标签一起搬。"""
    pack = Path(pack_dir)
    meta_path = pack / "semantic_metadata.json"
    if not meta_path.exists():
        return {"ok": False, "reason": "没有 semantic_metadata.json"}
    data = json.loads(meta_path.read_text(encoding="utf-8-sig"))
    images = data.get("images") or {}
    added = 0
    skipped = 0
    for entry in images.values():
        rel = str(entry.get("relative_path") or "")
        if not rel:
            continue
        src = pack / rel
        if not src.is_file() or src.suffix.lower() not in IMAGE_EXT:
            skipped += 1
            continue
        before = count()
        add_file(
            src,
            category=str(entry.get("category") or ""),
            caption=str(entry.get("caption") or ""),
            tags=entry.get("tags") or [],
            visible_text=str(entry.get("visible_text") or ""),
            source=source,
        )
        if count() > before:
            added += 1
        else:
            skipped += 1
    return {"ok": True, "added": added, "skipped": skipped, "total": count()}
