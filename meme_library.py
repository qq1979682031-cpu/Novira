# -*- coding: utf-8 -*-
"""Manage an initially empty local sticker library.

Keep matching hashes, categories, captions, provenance and review state for each item."""

from __future__ import annotations

import hashlib
import json
import random
import sqlite3
import time
from contextlib import closing
from pathlib import Path

try:  # 插件内
    import paths as _paths

    _DATA = Path(_paths.PLUGIN_DATA_DIR)
except Exception:  # 脚本/测试环境
    _DATA = Path(__import__("tempfile").gettempdir()) / "novira_data"

DB_PATH = _DATA / "memes.db"
FILES_DIR = _DATA / "memes"

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}

# 起始主类：给空库一个能用的骨架，允许她以后增加
SEED_CATEGORIES = {
    "调侃": "调侃、整活、坏笑、吐槽、自嘲、嘴硬",
    "技术": "模型、开源、版本、token、技术梗",
    "吃饭": "吃饭、馋、好吃、投喂、想吃东西",
    "困惑": "困惑、反问、没听懂、无语、懵",
    "难过": "难过、委屈、想哭、求安慰、累",
    "工作": "上班、加班、摸鱼、崩溃、打工",
    "人像": "人物角色图，用来表示『我/你』的样子",
    "生气": "生气、抗议、拒绝、催促",
    "开心": "开心、庆祝、赞同、笑、打气",
    "睡觉": "困、睡觉、晚安、赖床、想睡",
    "亲近": "喜欢、抱抱、贴贴、撒娇、感谢",
    "打招呼": "打招呼、早晚安、在吗",
    "钱": "钱、涨价、穷、付费",
    "其他": "暂时归不进上面任何一类",
}


def _con() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute(
        "CREATE TABLE IF NOT EXISTS meme_items("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "sha256 TEXT UNIQUE,"
        "dhash TEXT,"
        "path TEXT,"
        "category TEXT,"
        "caption TEXT,"
        "tags TEXT,"
        "visible_text TEXT,"
        "source TEXT,"
        "confidence REAL DEFAULT 0,"
        "review_status TEXT DEFAULT 'ok',"
        "created_at REAL)"
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_meme_cat ON meme_items(category)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_meme_dhash ON meme_items(dhash)")
    con.execute(
        "CREATE TABLE IF NOT EXISTS meme_categories("
        "name TEXT PRIMARY KEY,"
        "description TEXT,"
        "parent TEXT,"
        "created_at REAL)"
    )
    return con


def ensure_seed(con: sqlite3.Connection) -> None:
    for name, desc in SEED_CATEGORIES.items():
        con.execute(
            "INSERT OR IGNORE INTO meme_categories(name,description,parent,created_at)"
            " VALUES(?,?,?,?)",
            (name, desc, "", time.time()),
        )
    con.commit()


def categories() -> list[dict]:
    with closing(_con()) as con:
        ensure_seed(con)
        rows = con.execute("SELECT * FROM meme_categories ORDER BY name").fetchall()
    return [dict(r) for r in rows]


def add_category(name: str, description: str = "", parent: str = "") -> None:
    if not str(name or "").strip():
        return
    with closing(_con()) as con:
        ensure_seed(con)
        con.execute(
            "INSERT OR IGNORE INTO meme_categories(name,description,parent,created_at)"
            " VALUES(?,?,?,?)",
            (str(name).strip(), str(description or ""), str(parent or ""), time.time()),
        )
        con.commit()


def _dhash(path: Path, size: int = 8) -> str:
    """感知哈希：缩成 9x8 灰度，比较相邻像素，得到 64 位指纹。失败返回空串。"""
    try:
        from PIL import Image

        with Image.open(path) as im:
            im = im.convert("L").resize((size + 1, size), Image.LANCZOS)
            pixels = list(im.getdata())
        bits = []
        for row in range(size):
            base = row * (size + 1)
            for col in range(size):
                bits.append("1" if pixels[base + col] > pixels[base + col + 1] else "0")
        return "%016x" % int("".join(bits), 2)
    except Exception:
        return ""


def _hamming(a: str, b: str) -> int:
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except (TypeError, ValueError):
        return 999


def find_duplicate(con: sqlite3.Connection, sha256: str, dhash: str, threshold: int = 5):
    """先按内容哈希，再按感知哈希。返回已有 id 或 0。"""
    row = con.execute("SELECT id FROM meme_items WHERE sha256=?", (sha256,)).fetchone()
    if row:
        return int(row["id"])
    if not dhash:
        return 0
    for cand in con.execute(
        "SELECT id,dhash FROM meme_items WHERE dhash IS NOT NULL AND dhash<>''"
    ):
        if _hamming(dhash, cand["dhash"]) <= threshold:
            return int(cand["id"])
    return 0


def add_file(
    path,
    category: str = "other",
    caption: str = "",
    tags=None,
    visible_text: str = "",
    source: str = "",
    confidence: float = 0.0,
    review_status: str = "ok",
) -> dict:
    """收一张图。返回 {id, duplicate}。重复时返回已有 id。"""
    src = Path(path)
    if not src.is_file() or src.suffix.lower() not in IMAGE_EXT:
        return {"id": 0, "duplicate": False}
    data = src.read_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    dhash = _dhash(src)
    with closing(_con()) as con:
        ensure_seed(con)
        existing = find_duplicate(con, sha256, dhash)
        if existing:
            return {"id": existing, "duplicate": True}
        # 新分类自动登记，面板里才能看见
        con.execute(
            "INSERT OR IGNORE INTO meme_categories(name,description,parent,created_at)"
            " VALUES(?,?,?,?)",
            (str(category or "其他"), "", "", time.time()),
        )
        FILES_DIR.mkdir(parents=True, exist_ok=True)
        target = FILES_DIR / (sha256[:32] + src.suffix.lower())
        if not target.exists():
            target.write_bytes(data)
        cur = con.execute(
            "INSERT INTO meme_items(sha256,dhash,path,category,caption,tags,visible_text,"
            "source,confidence,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                sha256,
                dhash,
                str(target),
                str(category or "other"),
                str(caption or ""),
                json.dumps(list(tags or []), ensure_ascii=False),
                str(visible_text or ""),
                str(source or ""),
                float(confidence or 0),
                str(review_status or "ok"),
                time.time(),
            ),
        )
        con.commit()
        return {"id": int(cur.lastrowid), "duplicate": False}


def count() -> int:
    with closing(_con()) as con:
        return int(con.execute("SELECT COUNT(*) FROM meme_items").fetchone()[0])


def search(query: str = "", category: str = "", limit: int = 8, only_ok: bool = True) -> list[dict]:
    """按她的话找图：标签最重，其次分类、图上文字、描述。"""
    raw = (
        str(query or "")
        .replace("，", " ")
        .replace("。", " ")
        .replace("、", " ")
        .replace("！", " ")
        .replace("？", " ")
    )
    words = [w for w in raw.split() if w]
    # 中文没有空格：再补 2~4 字切片，否则「被夸了很开心」这种整句一个都对不上
    grams: list[str] = []
    for chunk in words:
        text = "".join(ch for ch in chunk if not ch.isspace())
        if not text:
            continue
        for size in (4, 3, 2):
            for i in range(0, max(0, len(text) - size + 1)):
                piece = text[i : i + size]
                if piece not in grams:
                    grams.append(piece)
    words = list(dict.fromkeys(words + grams))
    with closing(_con()) as con:
        ensure_seed(con)
        rows = con.execute("SELECT * FROM meme_items").fetchall()
        desc_rows = con.execute("SELECT name,description FROM meme_categories").fetchall()
    cat_desc = {str(r["name"]): str(r["description"] or "") for r in desc_rows}
    # 她这句话在说哪个意思：分类说明里出现过的词，指向那个分类
    intended: set[str] = set()
    for name, desc in cat_desc.items():
        for w in words:
            if len(w) >= 2 and w in desc:
                intended.add(name)
                break
    scored = []
    for row in rows:
        item = dict(row)
        if only_ok and str(item.get("review_status") or "ok") in ("missing",):
            continue
        # 她的意思落在某一类，就只从那一类里挑：别的类哪怕词重合也不参与
        if intended and str(item.get("category") or "") not in intended:
            continue
        tags = str(item.get("tags") or "")
        caption = str(item.get("caption") or "")
        cat = str(item.get("category") or "")
        vt = str(item.get("visible_text") or "")
        score = 0.0
        if cat in intended:
            score += 20.0  # 整类加分：她要的就是这个意思
        if category:
            if cat == category:
                score += 6.0
            elif category in tags or category in cat:
                score += 3.0
        desc = cat_desc.get(cat, "")
        for w in words:
            weight = min(len(w), 4) / 2.0  # 长词更可信
            # 这个词出现在该分类的说明里：说明这个分类正是这个意思
            if w in desc:
                score += 2.2 * weight
            if w in tags:
                score += 4.0 * weight
            if w in vt:
                score += 3.0 * weight
            if w in caption:
                score += 2.0 * weight
            if w == cat or w in cat:
                score += 2.5 * weight
        if not words and not category:
            score = 1.0
        # 短词（一个字的"累/困/饿"）本来就加分少，阈值跟着降低
        need = 8.0 if any(len(w) >= 2 for w in words) else 3.0
        if score >= need:
            scored.append((score, item))
    scored.sort(key=lambda x: x[0], reverse=True)
    top = [item for _, item in scored[: max(1, limit)]]
    if not top and intended:
        # 词没命中任何一张，但她的话明确指向某个分类：从那一类里给她
        with closing(_con()) as con:
            for name in sorted(intended):
                row = con.execute(
                    "SELECT * FROM meme_items WHERE category=?"
                    " AND review_status NOT IN ('missing')"
                    " ORDER BY RANDOM() LIMIT 1",
                    (name,),
                ).fetchone()
                if row:
                    top.append(dict(row))
                    break
    if not top:
        # 指的这类是空的，或她的话没落在任何一类：放开分类再按词找一遍
        try:
            return search(words[0], limit=limit, only_ok=only_ok) if False else _loose(words, limit)
        except Exception:
            return top
    return top


def _loose(words: list[str], limit: int) -> list[dict]:
    """不按分类收窄，只按标签/描述/图上文字找最像的。"""
    with closing(_con()) as con:
        ensure_seed(con)
        rows = con.execute("SELECT * FROM meme_items").fetchall()
    scored = []
    for row in rows:
        item = dict(row)
        if str(item.get("review_status") or "") == "missing":
            continue
        blob = " ".join(
            str(item.get(k) or "")
            for k in ("tags", "caption", "visible_text", "category")
        )
        score = 0.0
        for w in words:
            if len(w) >= 2 and w in blob:
                score += min(len(w), 4) / 2.0 * 3.0
        if score > 0:
            scored.append((score, item))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[: max(1, limit)]]


LEGACY_MAP = {
    "teasing": "调侃", "tech": "技术", "food": "吃饭", "confused": "困惑",
    "sad": "难过", "work": "工作", "portrait": "人像", "angry": "生气",
    "happy": "开心", "sleep": "睡觉", "affection": "亲近", "greeting": "打招呼",
    "money": "钱", "other": "其他",
}


def random_by_category(category: str) -> dict | None:
    category = LEGACY_MAP.get(str(category or ""), str(category or ""))
    with closing(_con()) as con:
        row = con.execute(
            "SELECT * FROM meme_items WHERE category=?"
            " AND review_status NOT IN ('missing')"
            " ORDER BY RANDOM() LIMIT 1",
            (category,),
        ).fetchone()
    return dict(row) if row else None


def migrate_from_pack(pack_dir, source: str = "meme_manager") -> dict:
    """把 meme_manager 的包搬进来（图片 + 语义标签），去重照样过一遍。"""
    pack = Path(pack_dir)
    meta_path = pack / "semantic_metadata.json"
    if not meta_path.exists():
        return {"ok": False, "reason": "没有 semantic_metadata.json"}
    data = json.loads(meta_path.read_text(encoding="utf-8-sig"))
    images = data.get("images") or {}
    added = dup = skipped = 0
    for entry in images.values():
        rel = str(entry.get("relative_path") or "")
        if not rel:
            continue
        src = pack / rel
        if not src.is_file():
            skipped += 1
            continue
        res = add_file(
            src,
            category=str(entry.get("category") or "other"),
            caption=str(entry.get("caption") or ""),
            tags=entry.get("tags") or [],
            visible_text=str(entry.get("visible_text") or ""),
            source=source,
            confidence=float(entry.get("meme_confidence") or 0.0),
        )
        if res["duplicate"]:
            dup += 1
        elif res["id"]:
            added += 1
        else:
            skipped += 1
    return {"ok": True, "added": added, "duplicate": dup, "skipped": skipped, "total": count()}
