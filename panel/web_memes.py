# -*- coding: utf-8 -*-
"""面板加"表情库"一栏：列表、搜索、分类筛选、看图。

路由：
  /memes                     页面
  /api/memes/items           列表（query/category/page）
  /api/memes/stats           分类统计
  /api/memes/img/{id}        取图
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi import Request, Response
from fastapi.responses import FileResponse

import paths

MEME_DB = paths.PLUGIN_DATA_DIR / "memes.db"
MEME_PAGE = Path(__file__).resolve().parent / "web" / "memes.html"


def _known_cat(con, name: str) -> str:
    """分类不在表里就建一行，不让新意思被塞进"其他"。"""
    name = str(name or "其他").strip()[:20] or "其他"
    try:
        con.execute(
            "INSERT OR IGNORE INTO meme_categories(name,description,parent,created_at)"
            " VALUES(?,?,?,strftime('%s','now'))",
            (name, "", ""),
        )
    except Exception:
        pass
    return name


def _clean_tags(raw) -> list:
    """去掉内部前缀（category:xxx）和重复项，只留能看的词。"""
    import json as _json

    try:
        items = _json.loads(raw) if isinstance(raw, str) else list(raw or [])
    except Exception:
        items = []
    out = []
    for it in items:
        word = str(it).strip()
        if not word or word.startswith("category:"):
            continue
        if word not in out:
            out.append(word)
    return out[:8]


def _con():
    con = sqlite3.connect(MEME_DB)
    con.row_factory = sqlite3.Row
    return con


def register(app) -> None:
    @app.get("/memes")
    def memes_page():
        return FileResponse(str(MEME_PAGE), headers={"Cache-Control": "no-store"})

    @app.get("/api/memes/stats")
    def memes_stats():
        try:
            con = _con()
            rows = con.execute(
                "SELECT category, COUNT(*) c FROM meme_items GROUP BY category ORDER BY c DESC"
            ).fetchall()
            total = con.execute("SELECT COUNT(*) FROM meme_items").fetchone()[0]
            tagged = con.execute(
                "SELECT COUNT(*) FROM meme_items WHERE review_status='semantic_v1'"
            ).fetchone()[0]
            con.close()
            return {
                "total": total,
                "tagged": tagged,
                "categories": [{"name": r["category"], "count": r["c"]} for r in rows],
            }
        except Exception as exc:  # noqa: BLE001
            return {"error": type(exc).__name__, "total": 0, "categories": []}

    @app.get("/api/memes/items")
    def memes_items(query: str = "", category: str = "", page: int = 1, size: int = 60):
        size = max(1, min(120, int(size)))
        page = max(1, int(page))
        sql = "SELECT id, category, caption, tags, path, review_status FROM meme_items WHERE 1=1"
        args: list = []
        if category:
            sql += " AND category=?"
            args.append(category)
        if query:
            sql += " AND (caption LIKE ? OR tags LIKE ?)"
            like = "%" + query + "%"
            args.extend([like, like])
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        args.extend([size, (page - 1) * size])
        try:
            con = _con()
            rows = con.execute(sql, args).fetchall()
            con.close()
            return {
                "page": page,
                "items": [
                    {
                        "id": r["id"],
                        "category": r["category"],
                        "caption": r["caption"],
                        "tags": _clean_tags(r["tags"]),
                        "tagged": r["review_status"] == "semantic_v1",
                    }
                    for r in rows
                ],
            }
        except Exception as exc:  # noqa: BLE001
            return {"error": type(exc).__name__, "items": []}

    @app.post("/api/memes/update")
    async def memes_update(request: Request):
        import json as _json

        body = await request.json()
        item_id = int(body.get("id") or 0)
        tags = body.get("tags")
        if isinstance(tags, str):
            tags = [x for x in tags.replace("，", " ").replace(",", " ").split() if x]
        try:
            con = _con()
            con.execute(
                "UPDATE meme_items SET category=?, caption=?, tags=? WHERE id=?",
                (
                    str(body.get("category") or "other"),
                    str(body.get("caption") or "")[:200],
                    _json.dumps(tags or [], ensure_ascii=False),
                    item_id,
                ),
            )
            con.commit()
            con.close()
            return {"ok": True, "id": item_id}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": type(exc).__name__}

    @app.post("/api/memes/delete")
    async def memes_delete(request: Request):
        body = await request.json()
        item_id = int(body.get("id") or 0)
        try:
            con = _con()
            row = con.execute(
                "SELECT path FROM meme_items WHERE id=?", (item_id,)
            ).fetchone()
            con.execute("DELETE FROM meme_items WHERE id=?", (item_id,))
            con.commit()
            con.close()
            if row:
                p = Path(str(row["path"]))
                try:
                    if p.exists():
                        p.unlink()
                except OSError:
                    pass
            return {"ok": True, "id": item_id}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": type(exc).__name__}

    @app.post("/api/memes/retag")
    async def memes_retag(request: Request):
        """重新让模型判断这一张想表达什么。"""
        import base64 as _b64
        import json as _json

        import httpx as _httpx

        body = await request.json()
        item_id = int(body.get("id") or 0)
        con = _con()
        row = con.execute(
            "SELECT path FROM meme_items WHERE id=?", (item_id,)
        ).fetchone()
        if not row:
            con.close()
            return {"ok": False, "error": "not_found"}
        path = Path(str(row["path"]))
        if not path.exists():
            con.close()
            return {"ok": False, "error": "missing_file"}
        try:
            from model_source import resolve as _resolve
            _key, _base, _model = _resolve()
            url = str(_base or "").rstrip("/") + "/chat/completions"
            mime = "image/gif" if path.suffix.lower() == ".gif" else "image/png"
            b64 = _b64.b64encode(path.read_bytes()).decode()
            prompt = (
                "这是聊天里用的表情包。判断它想表达什么，输出 JSON："
                '{"category":"teasing","tags":["6个中文表达词写情绪和场合"],'
                '"caption":"一句话：这张想表达什么、什么场合适合发"}'
            )
            payload = {
                "model": _model or "deepseek-chat",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {
                                "type": "image_url",
                                "image_url": {"url": "data:%s;base64,%s" % (mime, b64)},
                            },
                        ],
                    }
                ],
            }
            async with _httpx.AsyncClient(timeout=120, trust_env=False) as client:
                r = await client.post(
                    url,
                    headers={"Authorization": "Bearer " + str(_key or "")},
                    json=payload,
                )
            text = r.json()["choices"][0]["message"]["content"]
            data = _json.loads(text[text.find("{") : text.rfind("}") + 1])
            con.execute(
                "UPDATE meme_items SET category=?, caption=?, tags=?, review_status='semantic_v1' WHERE id=?",
                (
                    str(data.get("category") or "other"),
                    str(data.get("caption") or "")[:200],
                    _json.dumps(data.get("tags") or [], ensure_ascii=False),
                    item_id,
                ),
            )
            con.commit()
            con.close()
            return {"ok": True, "data": data}
        except Exception as exc:  # noqa: BLE001
            con.close()
            return {"ok": False, "error": type(exc).__name__}

    @app.get("/api/memes/img/{item_id}")
    def memes_img(item_id: int):
        try:
            con = _con()
            row = con.execute(
                "SELECT path FROM meme_items WHERE id=?", (item_id,)
            ).fetchone()
            con.close()
            if not row:
                return Response(status_code=404)
            path = Path(str(row["path"]))
            if not path.exists():
                return Response(status_code=404)
            return FileResponse(str(path), headers={"Cache-Control": "max-age=86400"})
        except Exception:  # noqa: BLE001
            return Response(status_code=500)
