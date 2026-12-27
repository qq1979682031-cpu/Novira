# -*- coding: utf-8 -*-
"""面板：判定卡（理解模块的底座）。

看、改、重建。改完立刻用于之后的所有判断；重建会按当前人设卡重新生成。
"""

from __future__ import annotations

import json
import pathlib
import time

from fastapi import Request
from fastapi.responses import FileResponse

import paths

DATA = paths.PLUGIN_DATA_DIR
FILE = DATA / "understanding_profile.json"
PAGE = pathlib.Path(__file__).resolve().parent / "web" / "understanding.html"


def _read() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def register(app) -> None:
    from fastapi import HTTPException
    if __package__ and __package__.endswith(".panel"):
        from .. import understanding_route as routing
    else:
        import understanding_route as routing

    @app.get("/api/mind/activity")
    def mind_activity():
        if __package__ and __package__.endswith(".panel"):
            from .. import coordination
        else:
            import coordination
        import identity_who
        from fastapi.responses import JSONResponse
        data = coordination.snapshot(routing.scope(), identity_who.owner_id(), paths.MEMORY_DB, time.time())
        return JSONResponse(data, headers={"Cache-Control": "private, no-store"})

    @app.get("/mind-state")
    @app.get("/mind-actions")
    @app.get("/mind")
    @app.get("/mind-tools")
    @app.get("/mind-history")
    @app.get("/mind-settings")
    def mind_page():
        return FileResponse(str(PAGE.with_name("mind.html")), headers={"Cache-Control": "no-store"})

    @app.get("/api/mind/inner")
    def inner_diagnostic(scope: str, ident: str):
        if __package__ and __package__.endswith(".panel"):
            from .. import inner_world
        else:
            import inner_world
        from fastapi.responses import JSONResponse
        return JSONResponse({"item": inner_world.inspect_note(scope, ident)},
                            headers={"Cache-Control":"private, no-store"})

    @app.get("/api/mind")
    def mind_overview():
        from fastapi.responses import JSONResponse
        key = routing.scope()
        return JSONResponse(dict(routing.overview(key), scope=key),
                            headers={"Cache-Control": "private, no-store"})

    @app.post("/api/mind")
    def mind_settings(body: dict):
        key = routing.scope()
        if body.get("scope") != key:
            raise HTTPException(409, "当前角色已切换，请刷新")
        try:
            return {"preferences": routing.configure(key, body.get("changes", {}),
                                                      body.get("clear") is True)}
        except ValueError as exc:
            raise HTTPException(400, "设置格式有误") from exc

    @app.get("/understanding")
    def understanding_page():
        return FileResponse(str(PAGE), headers={"Cache-Control": "no-store"})

    @app.get("/api/understanding")
    def understanding_get():
        d = _read()
        import hashlib
        from reply.persona_choice import system_prompt

        current = system_prompt().strip()
        matches = bool(
            current
            and d.get("fingerprint")
            == hashlib.sha256(current.encode()).hexdigest()[:32]
        )
        if not matches:
            d = {}
        return {
            "profile": d.get("profile") or "",
            "fingerprint": d.get("fingerprint") or "",
            "built_at": d.get("built_at") or 0,
            "has_card": bool(d.get("profile")),
        }

    @app.post("/api/understanding/save")
    async def understanding_save(request: Request):
        body = await request.json()
        text = str(body.get("profile") or "").strip()
        if not text:
            return {"ok": False, "error": "empty"}
        d = _read()
        d["profile"] = text[:1200]
        d["built_at"] = time.time()
        import hashlib
        from reply.persona_choice import system_prompt

        d["fingerprint"] = hashlib.sha256(system_prompt().strip().encode()).hexdigest()[
            :32
        ]
        try:
            FILE.parent.mkdir(parents=True, exist_ok=True)
            import os
            import uuid

            commit_lock = FILE.with_suffix(".commit.lock")
            if commit_lock.exists() and time.time() - commit_lock.stat().st_mtime > 30:
                commit_lock.unlink(missing_ok=True)
            fd = os.open(commit_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.close(fd)
                temporary = FILE.with_name(FILE.name + "." + uuid.uuid4().hex + ".tmp")
                temporary.write_text(
                    json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                os.replace(temporary, FILE)
            finally:
                commit_lock.unlink(missing_ok=True)
        except OSError as exc:
            return {"ok": False, "error": type(exc).__name__}
        return {"ok": True, "chars": len(d["profile"])}

    @app.post("/api/understanding/rebuild")
    async def understanding_rebuild():
        """Queue the currently selected card for the running plugin to build."""
        import hashlib
        import uuid
        from reply.persona_choice import (
            current_choice,
            default_persona_id,
            system_prompt,
        )

        selected = current_choice() or default_persona_id()
        persona = system_prompt(selected).strip()
        if not persona:
            return {"ok": False, "error": "no_persona"}
        DATA.mkdir(parents=True, exist_ok=True)
        request = {
            "persona_id": selected,
            "fingerprint": hashlib.sha256(persona.encode()).hexdigest()[:32],
            "nonce": uuid.uuid4().hex,
            "requested_at": time.time(),
        }
        import os

        target = DATA / "understanding_request.json"
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(request), encoding="utf-8")
        os.replace(temporary, target)
        return {
            "ok": True,
            "queued": True,
            "profile": _read().get("profile", ""),
            "message": "已交给运行中的插件生成，可稍后刷新查看。",
        }
