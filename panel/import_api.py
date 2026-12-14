"""记忆导入：扫描别的插件 → 预演 → 导入 → 撤销。"""

import datetime
import json
import os
import sqlite3
import time
from contextlib import closing

from fastapi import HTTPException

import importers as _importers


def _plugin_dirs():
    """返回 (plugin_data 目录, plugins 目录)。"""
    try:
        import paths as _paths

        pdir = str(getattr(_paths, "PLUGIN_DATA_DIR", "") or "")
        if pdir and os.path.isdir(pdir):
            return pdir, os.path.dirname(os.path.abspath(pdir))
    except Exception:  # noqa: BLE001
        pass
    _plugin_root = os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))
    )
    _data_root = os.path.dirname(os.path.dirname(_plugin_root))
    candidates = [os.path.join(_data_root, "data")]
    for root in candidates:
        pdir = os.path.join(root, "plugin_data")
        if os.path.isdir(pdir):
            return pdir, os.path.join(root, "plugins")
    return "", ""


def register(app, store, memory_db_path):
    sources_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "import_sources.json"
    )

    def _save_sources(sources):
        try:
            with open(sources_path, "w", encoding="utf-8") as fh:
                json.dump(sources, fh, ensure_ascii=False)
        except OSError:
            pass

    def _load_sources():
        try:
            with open(sources_path, encoding="utf-8") as fh:
                return json.load(fh) or []
        except (OSError, ValueError):
            return []

    @app.get("/api/import/scan")
    def import_scan(refresh: int = 1):
        cached = _load_sources()
        if cached and not refresh:
            return {"ok": True, "sources": cached}
        pdir, plugdir = _plugin_dirs()
        sources = _importers.scan(pdir, plugdir)
        _save_sources(sources)
        return {"ok": True, "sources": sources}

    def _first_look():
        """第一次启动时扫一次，让人打开页面就能看见（只读）。"""
        import threading
        import time as _time

        def _job():
            _time.sleep(6)
            try:
                if _load_sources():
                    return
                pdir, plugdir = _plugin_dirs()
                _save_sources(_importers.scan(pdir, plugdir))
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=_job, name="import-first-look", daemon=True).start()

    _first_look()

    def _exist_texts():
        seen = set()
        try:
            with closing(sqlite3.connect(f"file:{memory_db_path}?mode=ro", uri=True)) as con:
                for (text,) in con.execute("SELECT text FROM memories"):
                    seen.add(_importers.normalize(text))
        except sqlite3.Error:
            pass
        return seen

    def _pick(ids):
        want = set(ids or [])
        return [s for s in _load_sources() if s["id"] in want]

    def _gather(ids):
        items = []
        for src in _pick(ids):
            for it in _importers.collect(src):
                it["plugin"] = src["plugin"]
                items.append(it)
        return items

    @app.post("/api/import/preview")
    def import_preview(payload: dict):
        items = _gather(payload.get("ids") or [])
        seen = _exist_texts()
        fresh, dup, bad = [], 0, 0
        for it in items:
            key = _importers.normalize(it["text"])
            if not key:
                bad += 1
                continue
            if key in seen:
                dup += 1
                continue
            seen.add(key)
            fresh.append(it)
        return {
            "ok": True,
            "total": len(items),
            "will_import": len(fresh),
            "duplicated": dup,
            "invalid": bad,
            "sample": [
                {
                    "text": it["text"][:140],
                    "time": datetime.datetime.fromtimestamp(it["at"]).strftime(
                        "%Y-%m-%d"
                    )
                    if it["at"]
                    else "",
                    "category": _importers.guess_category(it["text"], it["category"]),
                }
                for it in fresh[:8]
            ],
        }

    @app.post("/api/import/run")
    def import_run(payload: dict):
        ids = payload.get("ids") or []
        items = _gather(ids)
        if not items:
            raise HTTPException(400, "没有可导入的条目")
        seen = _exist_texts()
        batch = "b" + time.strftime("%Y%m%d%H%M%S")
        done = 0
        skipped = 0
        failed = 0
        for it in items:
            key = _importers.normalize(it["text"])
            if not key or key in seen:
                skipped += 1
                continue
            tag = "import:%s:%s" % (it["plugin"], batch)
            try:
                mid = store.add(
                    it["text"][:1000],
                    category=_importers.guess_category(it["text"], it["category"]),
                    importance=0.6,
                    source=tag,
                )
            except Exception:  # noqa: BLE001
                failed += 1
                continue
            if mid and it.get("at"):
                try:
                    stamp = datetime.datetime.fromtimestamp(it["at"]).strftime(
                        "%Y-%m-%d %H:%M"
                    )
                    with closing(sqlite3.connect(memory_db_path)) as con:
                        con.execute(
                            "UPDATE memories SET created_at=? WHERE id=?", (stamp, mid)
                        )
                        con.commit()
                except (sqlite3.Error, ValueError):
                    pass
            seen.add(key)
            done += 1
        return {
            "ok": True,
            "batch": batch,
            "imported": done,
            "skipped": skipped,
            "failed": failed,
        }

    @app.get("/api/import/batches")
    def import_batches():
        out = []
        try:
            with closing(sqlite3.connect(f"file:{memory_db_path}?mode=ro", uri=True)) as con:
                rows = con.execute(
                    "SELECT source, COUNT(*) FROM memories "
                    "WHERE source LIKE 'import:%' GROUP BY source ORDER BY source DESC"
                ).fetchall()
        except sqlite3.Error:
            rows = []
        for source, n in rows:
            parts = str(source).split(":")
            out.append(
                {
                    "source": source,
                    "plugin": parts[1] if len(parts) > 1 else "?",
                    "batch": parts[2] if len(parts) > 2 else "",
                    "count": n,
                }
            )
        return {"ok": True, "batches": out}

    @app.post("/api/import/rollback")
    def import_rollback(payload: dict):
        source = str(payload.get("source") or "")
        if not source.startswith("import:"):
            raise HTTPException(400, "只能撤销导入的记忆")
        try:
            with closing(sqlite3.connect(memory_db_path)) as con:
                cur = con.execute("DELETE FROM memories WHERE source=?", (source,))
                try:
                    con.execute(
                        "DELETE FROM memory_eval WHERE memory_id NOT IN "
                        "(SELECT id FROM memories)"
                    )
                except sqlite3.Error:
                    pass
                con.commit()
                n = cur.rowcount
        except sqlite3.Error as exc:
            raise HTTPException(500, "撤销失败：%s" % type(exc).__name__)
        return {"ok": True, "removed": n}
