import asyncio
import json
import re
import os
import pathlib
import sqlite3
import subprocess
import sys
import datetime
import threading
import time
import uuid
from pathlib import Path
from contextlib import closing

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal

_PANEL_DIR = os.path.dirname(os.path.abspath(__file__))
PLUGIN_DIR = os.environ.get("NEBULA_PLUGIN_DIR") or os.path.dirname(_PANEL_DIR)
DB = os.environ.get("NEBULA_DB", "")
CONGLING = os.environ.get("NEBULA_CONGLING_DB", "")
WEB = os.environ.get(
    "NEBULA_WEB", os.path.join(os.path.dirname(__file__), "web", "index.html")
)
PENDING_WEB = os.path.join(os.path.dirname(__file__), "web", "pending.html")
BEHAVIOR_WEB = os.path.join(os.path.dirname(__file__), "web", "behavior.html")
EFFECTS_WEB = os.path.join(os.path.dirname(__file__), "web", "effects.html")
OVERVIEW_WEB = os.path.join(os.path.dirname(__file__), "web", "overview.html")
# Behavior mode follows plugin configuration, including changes made in settings.
QQ_DB = os.environ.get("NEBULA_QQ_DB", "")
WX_DB = os.environ.get("NEBULA_WX_DB", "")
sys.path.insert(0, PLUGIN_DIR)
sys.path.insert(0, os.path.dirname(__file__))
import paths as _canonical_paths
from identity_who import (
    owner_id as _current_owner,
    bot_id as _current_bot,
    message_archive as _message_archive,
)

if not DB:
    DB = str(_canonical_paths.MEMORY_DB)
if not QQ_DB:
    QQ_DB = str(_message_archive() or "")
from memory_store import MemoryStore  # noqa: E402
from behavior_learning import BehaviorLearning  # noqa: E402
from experience_learning import ExperienceLearning  # noqa: E402
from budget_status import read_budget_status  # noqa: E402
from waiting_affect import WaitingAffect  # noqa: E402

store = MemoryStore(DB, CONGLING)
behavior = BehaviorLearning(DB)
if os.environ.get("NEBULA_BACKFILL", "0") != "0":
    store.backfill_links()

app = FastAPI(title="星芽 · Novira")

import web_memes  # 表情库页面

web_memes.register(app)
import meme_library as _panel_memes

_panel_memes.categories()
if __package__ and __package__.endswith(".panel"):
    from . import web_understanding
else:
    import web_understanding

web_understanding.register(app)


class _NoCacheStatic(StaticFiles):
    """静态文件不缓存：改完刷新就生效。"""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-store"
        return resp


app.mount(
    "/web",
    _NoCacheStatic(directory=str(Path(__file__).parent / "web")),
    name="web",
)


@app.middleware("http")
async def no_store_web_assets(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith(("/web/", "/api/")):
        response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_methods=["*"],
    allow_headers=["*"],
)


# Loopback has same-origin access; remote clients authenticate all private routes.
import secrets as _access_secrets
import hmac as _access_hmac
from urllib.parse import urlsplit as _access_urlsplit


def _panel_password() -> str:
    """面板密码：设置里填了就用它；没填返回空。"""
    try:
        import paths as _paths

        with open(_paths.PLUGIN_CONFIG, encoding="utf-8-sig") as fh:
            cfg = json.load(fh) or {}
        return str(cfg.get("panel_password") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _panel_secret():
    """Load or atomically create the local panel access secret."""
    target = _canonical_paths.PLUGIN_DATA_DIR / "panel_access.key"
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        value = target.read_text(encoding="utf-8").strip()
        if len(value) < 32:
            raise ValueError("panel_access_key_invalid")
        return value
    except FileNotFoundError:
        value = _access_secrets.token_urlsafe(32)
        try:
            with target.open("x", encoding="utf-8") as stream:
                stream.write(value)
        except FileExistsError:
            return target.read_text(encoding="utf-8").strip()
        return value


@app.middleware("http")
async def panel_access_boundary(request, call_next):
    origin = request.headers.get("origin")
    public_asset = request.url.path.startswith("/web/") and request.method in (
        "GET",
        "HEAD",
    )
    if public_asset:
        response = await call_next(request)
        response.headers["Access-Control-Allow-Origin"] = "*"
        return response
    # Opaque frames may preflight headers, but private data still needs a signed session.
    if request.method == "OPTIONS" and origin == "null":
        return Response(
            status_code=204,
            headers={
                "Access-Control-Allow-Origin": "null",
                "Access-Control-Allow-Methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type,X-Nebula-Embed",
                "Vary": "Origin",
            },
        )
    from panel_embed import valid as valid_embed

    embed_token = request.headers.get("x-nebula-embed", "")
    if not embed_token and request.method == "GET":
        embed_token = request.query_params.get("__nebula_embed", "")
    if embed_token and valid_embed(embed_token) and origin in (None, "null"):
        if request.url.path == "/login":
            return Response(
                "请在独立本机页面管理访问码", status_code=403, media_type="text/plain"
            )
        response = await call_next(request)
        if "text/html" in response.headers.get("content-type", ""):
            body = b"".join([part async for part in response.body_iterator])
            bootstrap = (
                "<script>window.__nebulaEmbedToken="
                + json.dumps(embed_token)
                + ";</script><script src='/web/js/embedded-panel.js'></script>"
            ).encode()
            head = re.search(rb"<head\b[^>]*>", body, flags=re.IGNORECASE)
            if head is not None:
                body = body[: head.end()] + bootstrap + body[head.end() :]
            else:
                # Older pages omit head tags; the browser still creates a head for them.
                # Initialize authentication before any of their scripts can fetch data.
                html_tag = re.search(rb"<html\b[^>]*>", body, flags=re.IGNORECASE)
                if html_tag is not None:
                    at = html_tag.end()
                    body = body[:at] + b"<head>" + bootstrap + b"</head>" + body[at:]
                else:
                    body = bootstrap + body
            headers = dict(response.headers)
            headers.pop("content-length", None)
            response = Response(body, status_code=response.status_code, headers=headers)
        response.headers["Access-Control-Allow-Origin"] = "null"
        response.headers["Vary"] = "Origin"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response
    if origin and _access_urlsplit(origin).netloc != request.url.netloc:
        return Response("跨站访问已拒绝", status_code=403)
    local = bool(request.client and request.client.host in ("127.0.0.1", "::1"))
    if local and request.url.hostname not in ("127.0.0.1", "localhost", "::1"):
        return Response("本机访问地址不正确", status_code=403)
    if request.headers.get("sec-fetch-site") == "cross-site":
        return Response("跨站访问已拒绝", status_code=403)
    public = request.url.path in ("/login", "/health") or request.url.path.startswith(
        "/web/"
    )
    if not local and not public:
        supplied = request.headers.get("authorization", "").removeprefix(
            "Bearer "
        ) or request.cookies.get("nebula_access", "")
        expected = _panel_password() or _panel_secret()
        if not supplied or not _access_hmac.compare_digest(supplied, expected):
            if request.url.path.startswith("/api/"):
                if not _panel_password():
                    return Response(
                        "面板还没设置密码，远程访问已关闭。请在 AstrBot 所在电脑上："
                        "面板 → 设置 → 联网与面板 → 设置「面板密码」",
                        status_code=403,
                    )
                return Response("需要先登录面板", status_code=403)
            if not _panel_password():
                return Response(
                    "面板还没设置密码，远程访问已关闭。<br>"
                    "请在 AstrBot 所在电脑上打开面板：设置 → 联网与面板 → 设置「面板密码」。",
                    status_code=403,
                    media_type="text/html; charset=utf-8",
                )
            return RedirectResponse("/login", status_code=303)
    return await call_next(request)


@app.get("/login")
def panel_login_page():
    login_file = os.path.join(os.path.dirname(__file__), "web", "login.html")
    if os.path.isfile(login_file):
        # Only validated visual enums go into the login page, never a session or private API.
        look = appearance_get()
        template = Path(login_file).read_text(encoding="utf-8")
        html = template.replace(
            '<body class="novira-login">',
            f'<body class="novira-login" data-sky="{look["theme"]}" data-light="{look["light"]}">',
            1,
        )
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})
    return HTMLResponse(
        '<meta charset="utf-8"><title>访问星芽</title><main style="max-width:420px;margin:12vh auto;font:16px/1.8 system-ui"><h1>访问星芽</h1><p>在运行机器上打开 /access 查看访问码。</p><form id="login"><input id="code" type="password" placeholder="访问码" autocomplete="current-password" required><button>进入</button></form><p id="status"></p><script>document.querySelector("form").onsubmit=async e=>{e.preventDefault();const r=await fetch("/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({code:document.querySelector("#code").value})});if(r.ok)location.href="/";else document.querySelector("#status").textContent="访问码不正确"}</script></main>'
    )


@app.post("/login")
async def panel_login(request: Request):
    payload = await request.json()
    supplied = str(payload.get("password") or payload.get("code") or "")
    expected = _panel_password() or _panel_secret()
    if not _access_hmac.compare_digest(supplied, expected):
        return Response("密码不正确", status_code=403)
    response = Response(status_code=204)
    response.set_cookie(
        "nebula_access",
        expected,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
    )
    return response


@app.get("/api/panel-access")
def panel_access_details(request: Request):
    if (
        not request.client
        or request.client.host not in ("127.0.0.1", "::1")
        or request.url.hostname not in ("127.0.0.1", "localhost", "::1")
    ):
        raise HTTPException(403, "请在运行机器上查看访问码")
    return {
        "code": _panel_secret(),
        "remote_access_enabled": os.environ.get("NEBULA_HOST", "127.0.0.1")
        == "0.0.0.0",
    }


@app.get("/access")
def panel_access_page():
    # 访问保护页已下线，认证统一走「面板密码」
    return RedirectResponse("/settings", status_code=303)


class MemoryIn(BaseModel):
    text: str
    category: str = "其他"
    importance: float = 0.6
    protected: bool = False


class MemoryPatch(BaseModel):
    text: str | None = None
    category: str | None = None
    importance: float | None = None
    protected: bool | None = None


@app.get("/")
def index():
    return FileResponse(WEB, headers={"Cache-Control": "no-store"})


@app.get("/preview")
def preview_page():
    return FileResponse(
        str(Path(WEB).with_name("index.v2.html")), headers={"Cache-Control": "no-store"}
    )


@app.get("/pending")
def pending_page():
    return FileResponse(PENDING_WEB, headers={"Cache-Control": "no-store"})


def _plugin_version():
    """版本号只有一个来源：插件目录的 metadata.yaml。

    别处都不再写第二份数字，免得改了这里忘了那里。
    """
    try:
        with open(os.path.join(PLUGIN_DIR, "metadata.yaml"), encoding="utf-8") as fh:
            for line in fh:
                if line.strip().startswith("version:"):
                    return line.split(":", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return "unknown"


def _node_view(n, con=None):
    """默认图只显示可注入记忆；历史/来源另走 /api/sources。"""
    mid = int(n.get("id"))
    if not store.injectable(mid, con=con):
        return None
    ev = store.eval_of(mid, con=con) or {}
    text = str(n.get("text") or "")
    source_type = str(ev.get("source_type") or "unknown")
    retention = ev.get("retention")
    core_retention = retention == "core"
    slow_retention = retention == "slow"
    always = bool(ev.get("always_inject"))
    evidence_unverified = source_type != "explicit" or not bool(ev.get("evidence"))
    legacy_summary = any(k in text for k in ("旧摘要", "旧摘要存档", "原回合未核实"))
    if always:
        usage = "每轮常驻" + (" · core" if core_retention else "")
    elif core_retention:
        usage = "core 长久保留"
    elif slow_retention:
        usage = "slow 慢淡"
    else:
        usage = "按需检索" if ev else "未评估"
    return {
        "id": mid,
        "text": text,
        "category": n.get("category") or "其他",
        "kind": n.get("kind"),
        "mem_level": n.get("mem_level"),
        "group_id": n.get("group_id"),
        "subject_id": n.get("subject_id"),
        "confidence": n.get("confidence"),
        "importance": n.get("importance"),
        "base_importance": n.get("base_importance"),
        "repeat_boost": n.get("repeat_boost", 0),
        "repeat_count": n.get("repeat_count", 0),
        "effective_importance": n.get("effective_importance"),
        "protected": bool(n.get("protected")),
        "status": n.get("status"),
        "state": ev.get("state"),
        "retention": retention,
        "always_inject": always,
        "core_retention": core_retention,
        "slow_retention": slow_retention,
        "long_term": core_retention or slow_retention,
        "expires_at": ev.get("expires_at"),
        "basis": ev.get("basis"),
        "source_type": source_type,
        "evidence_present": bool(ev.get("evidence")),
        "evidence_unverified": evidence_unverified,
        "legacy_summary": legacy_summary,
        "summary_unverified": legacy_summary,
        "source_ids": store.cleanup_sources(mid, con=con),
        "container": store.is_split_container(mid, con=con),
        "usage": usage,
    }


def _attach_forgetting(nodes):
    """把「这条现在还记不记得住」贴到每个节点上。

    一次查完整张强度表再分发，不逐条连库——图谱是整页渲染的。
    """
    from forgetting import days_until, hard_floor, parse_time, retention_now, soft_floor

    if not nodes:
        return
    now = datetime.datetime.now()
    con = store._conn()
    try:
        rows = con.execute(
            "SELECT memory_id, half_life, last_recall_at, strong_recalls, weak_recalls "
            "FROM memory_strength"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        con.close()
    table = {int(r["memory_id"]): r for r in rows}
    for n in nodes:
        row = table.get(int(n["id"]))
        if n.get("core_retention") or (not n.get("retention") and n.get("protected")):
            n["rate"] = 1.0
            n["permanent"] = True
            n["half_life_days"] = None
            n["days_to_fade"] = None
            n["days_to_forget"] = None
            n["recalls"] = {"strong": 0, "weak": 0}
            n["forgetting"] = "永久"
            n["usage"] = (
                "每轮常驻 · 永久" if n.get("always_inject") else "永久保留，不会淡"
            )
            continue
        if not row or float(row["half_life"] or 0) <= 0:
            n.update(
                rate=None,
                permanent=False,
                half_life_days=None,
                days_to_fade=None,
                days_to_forget=None,
                recalls={"strong": 0, "weak": 0},
                forgetting="待计算",
                usage="按已保存期限使用 · 尚无有效衰减曲线",
            )
            continue
        last = parse_time(row["last_recall_at"])
        rate = retention_now(row["half_life"], last, now) if last else 1.0
        passed = (now - last).total_seconds() / 86400.0 if last else 0.0
        n["rate"] = rate
        n["permanent"] = False
        n["half_life_days"] = round(float(row["half_life"]), 1)
        n["days_to_fade"] = (
            None
            if rate <= soft_floor()
            else round(days_until(row["half_life"], soft_floor(), passed) or 0, 1)
        )
        n["days_to_forget"] = (
            None
            if rate <= hard_floor()
            else round(days_until(row["half_life"], hard_floor(), passed) or 0, 1)
        )
        n["recalls"] = {
            "strong": row["strong_recalls"],
            "weak": row["weak_recalls"],
        }
        if rate >= 0.9:
            n["forgetting"] = "很清楚"
        elif rate >= 0.6:
            n["forgetting"] = "还清楚"
        elif rate >= 0.3:
            n["forgetting"] = "有点淡"
        elif rate >= soft_floor():
            n["forgetting"] = "快忘了"
        else:
            n["forgetting"] = "已淡出"
        if n.get("always_inject"):
            n["usage"] = f"每轮常驻 · {n['forgetting']}"
        else:
            n["usage"] = f"{n['forgetting']} · 还剩 {round(rate * 100)}%"


def _graph_filtered(kind="", level=""):
    raw = store.graph()
    con = store._conn()
    try:
        con.execute("BEGIN")
        nodes = [x for x in (_node_view(n, con=con) for n in raw["nodes"]) if x]
    finally:
        con.close()
    _attach_forgetting(nodes)
    if kind:
        nodes = [n for n in nodes if n.get("kind") == kind]
    if level:
        nodes = [n for n in nodes if (n.get("mem_level") or "unknown") == level]
    ids = {n["id"] for n in nodes}
    edges = [e for e in raw["edges"] if e["a_id"] in ids and e["b_id"] in ids]
    return {"nodes": nodes, "edges": edges}


@app.get("/behavior")
def behavior_page():
    return FileResponse(BEHAVIOR_WEB, headers={"Cache-Control": "no-store"})


def _verify_source(source):
    try:
        platform = str(source.get("platform") or "")
        quote = str(source.get("quote") or "")
        mid = str(source.get("message_id") or "")
        declared_speaker = str(source.get("speaker") or "")
        if not quote or not mid or declared_speaker not in ("user", "assistant"):
            return False
        if platform == "qq":
            con = sqlite3.connect(f"file:{QQ_DB}?mode=ro", uri=True)
            row = con.execute(
                "SELECT is_group,session_id,timestamp,data FROM messages WHERE message_hash=?",
                (int(mid),),
            ).fetchone()
            con.close()
            if not row or int(row[0]) != 0 or str(row[1]) != _current_owner():
                return False
            data = json.loads(row[3])
            sender = str((data.get("sender") or {}).get("user_id") or "")
            if declared_speaker == "user" and sender != _current_owner():
                return False
            if declared_speaker == "assistant" and sender != _current_bot():
                return False
            if quote not in str(data.get("raw_message") or ""):
                return False
            declared_time = str(source.get("occurred_at") or "")
            if declared_time:
                try:
                    declared = datetime.datetime.fromisoformat(declared_time)
                except ValueError:
                    return False
                raw_ts = int(row[2])
                # 有的库存毫秒、有的存秒，先归一到秒
                if raw_ts > 100000000000:
                    raw_ts = raw_ts // 1000
                actual = datetime.datetime.fromtimestamp(
                    raw_ts, datetime.timezone(datetime.timedelta(hours=8))
                )
                # 两边不是同一个时钟：一边是消息对象带毫秒，一边是客户端落库那一刻，
                # 差几秒很正常。真正确定身份的是 message_hash、发送人和原话；
                # 这里只挡住「差了很远」的情况，不再要求精确到秒。
                if abs((declared - actual).total_seconds()) > 120:
                    return False
            return True
        if platform == "wechat":
            # 未完成 sender/legacy-context/时间校验，行为批准暂不支持
            return False
    except Exception:
        return False
    return False


def _behavior_mode():
    """Read the plugin mode instead of a separate panel startup flag.

    Returns:
        The configured mode, or the schema default for a fresh installation.
    """
    config_path = Path(
        os.environ.get("NEBULA_PLUGIN_CONF", str(_canonical_paths.PLUGIN_CONFIG))
    )
    try:
        config = (
            json.loads(config_path.read_text(encoding="utf-8-sig"))
            if config_path.exists()
            else {}
        )
        schema = json.loads(
            (Path(PLUGIN_DIR) / "_conf_schema.json").read_text(encoding="utf-8-sig")
        )
        mode = config.get("behavior_mode", schema["behavior_mode"]["default"])
        if config.get("enabled", True) is not True:
            return "off"
        return mode if mode in ("off", "shadow", "assist") else "off"
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return "off"


def _behavior_items():
    if _behavior_mode() == "off":
        return []
    with behavior.connect() as con:
        rows = con.execute(
            "SELECT id,owner,scope,state,payload,created_at FROM behavior_corrections ORDER BY id DESC"
        ).fetchall()
        replacements = dict(
            con.execute(
                "SELECT draft_id,replaces_id FROM behavior_revisions"
            ).fetchall()
        )
    out = []
    for r in rows:
        p = json.loads(r["payload"])
        out.append(
            {
                "id": r["id"],
                "owner": r["owner"],
                "scope": r["scope"],
                "state": r["state"],
                "created_at": r["created_at"],
                "payload": p,
                "replaces_id": replacements.get(r["id"]),
            }
        )
    return out


@app.get("/api/behavior")
def behavior_list():
    items = _behavior_items()
    try:
        from behavior_understanding import context, identity_key
        from identity_who import persona_id, persona_prompt

        notes = context(
            DB,
            owner="dad",
            scope="private",
            identity=identity_key(_current_owner(), persona_id(), persona_prompt()),
        )
        learned = {row["id"]: row["understanding"] for row in notes["rules"]}
        for item in items:
            item["understanding"] = learned.get(item["id"], "")
    except (ImportError, OSError, ValueError, sqlite3.Error):
        pass
    return {"items": items, "mode": _behavior_mode()}


_BEHAVIOR_ERRORS = {
    "replacement_not_bound": "这条修改未关联原要求，请从原要求重新修改，已有要求不会被替换。",
    "invalid_supersession": "要替换的旧要求已失效或不属于当前会话，请刷新后重新选择。",
    "not_reviewable": "这条要求的状态已变化，请刷新页面后查看。",
    "not_editable": "这条要求已结束，无法继续修改。",
    "revision_not_pending": "相同的修改已有处理结果，请刷新后查看。",
    "not_withdrawable": "这条要求已不在生效状态，请刷新后查看。",
    "not_rejectable": "这条要求已处理，请刷新后查看。",
    "unverified_source": "未能核对到这条要求的原话，请先查看来源。",
    "explicit_review_required": "请填写本次操作的说明。",
}


class BehaviorAction(BaseModel):
    note: str = ""
    reviewer: str = "dad"


@app.post("/api/behavior/{cid}/approve")
def behavior_approve(cid: int, body: BehaviorAction):
    if _behavior_mode() == "off":
        raise HTTPException(409, "behavior mode off")
    item = next((x for x in _behavior_items() if x["id"] == cid), None)
    if not item:
        raise HTTPException(404, "not found")
    if item["payload"].get("intent") not in (
        "recall_basis",
        "personal_fact",
        "self_check",
    ):
        raise HTTPException(409, "intent 不在三场景白名单，拒绝启用")
    if not _verify_source(item["payload"].get("source") or {}):
        raise HTTPException(409, "来源校验失败，拒绝启用")
    try:
        behavior.approve(
            cid,
            _verify_source,
            body.reviewer or "dad",
            body.note or "网页确认",
        )
    except ValueError as exc:
        raise HTTPException(
            409, _BEHAVIOR_ERRORS.get(str(exc), "操作未完成，请刷新后重试。")
        )
    return {"ok": True, "id": cid}


@app.post("/api/behavior/{cid}/withdraw")
def behavior_withdraw(cid: int, body: BehaviorAction):
    if _behavior_mode() == "off":
        raise HTTPException(409, "behavior mode off")
    try:
        behavior.withdraw(cid, body.reviewer or "dad", body.note or "网页撤回")
    except ValueError as exc:
        raise HTTPException(
            409, _BEHAVIOR_ERRORS.get(str(exc), "操作未完成，请刷新后重试。")
        )
    return {"ok": True, "id": cid}


class BehaviorRevise(BaseModel):
    intent: str = ""
    applies_when: str = ""
    does_not_mean: str = ""
    success_check: str = ""
    desired_change: str = ""
    note: str = ""


@app.post("/api/behavior/{cid}/reject")
def behavior_reject(cid: int, body: BehaviorAction):
    if _behavior_mode() == "off":
        raise HTTPException(409, "behavior mode off")
    try:
        behavior.reject(cid, body.reviewer or "dad", body.note or "网页拒绝")
    except ValueError as exc:
        raise HTTPException(
            409, _BEHAVIOR_ERRORS.get(str(exc), "操作未完成，请刷新后重试。")
        )
    return {"ok": True, "id": cid}


@app.post("/api/behavior/{cid}/revise")
def behavior_revise(cid: int, body: BehaviorRevise):
    if _behavior_mode() == "off":
        raise HTTPException(409, "behavior mode off")
    item = next((x for x in _behavior_items() if x["id"] == cid), None)
    if not item:
        raise HTTPException(404, "not found")
    try:
        nid = behavior.revise(
            cid,
            {
                key: getattr(body, key)
                for key in (
                    "intent",
                    "applies_when",
                    "does_not_mean",
                    "success_check",
                    "desired_change",
                )
            },
            "dad",
            body.note or "网页修改",
        )
    except ValueError as exc:
        raise HTTPException(
            409, _BEHAVIOR_ERRORS.get(str(exc), "操作未完成，请刷新后重试。")
        )
    return {"ok": True, "id": nid, "state": "review"}


@app.get("/api/graph")
def graph(kind: str = "", level: str = ""):
    return _graph_filtered(kind, level)


@app.get("/overview")
def overview_page():
    return FileResponse(OVERVIEW_WEB, headers={"Cache-Control": "no-store"})


@app.get("/affect")
def affect_page():
    """这个独立页已经被主界面的「情绪」取代，转到那边去。"""
    return RedirectResponse("/?view=mood", status_code=307)


@app.get("/effects")
def effects_page():
    """Show real appearance preferences at the existing panel entry."""
    return FileResponse(EFFECTS_WEB)


class AppearanceSettings(BaseModel):
    theme: Literal["dust", "galaxy", "nebula", "constellation"] = "dust"
    motion: bool = True
    light: Literal["night", "dawn", "day", "dusk", "auto"] = "night"


@app.get("/api/appearance")
def appearance_get():
    """Read isolated display preferences without touching conversation data.

    Returns:
        Valid display settings, or explicit read failure with safe defaults.
    """
    target = _canonical_paths.PLUGIN_DATA_DIR / "appearance.json"
    try:
        return {
            "ok": True,
            **AppearanceSettings.model_validate_json(
                target.read_text(encoding="utf-8-sig")
            ).model_dump(),
        }
    except FileNotFoundError:
        return {"ok": True, **AppearanceSettings().model_dump()}
    except (OSError, ValueError):
        return {
            "ok": False,
            "error": "外观配置读取失败，可重新选择并保存。",
            **AppearanceSettings().model_dump(),
        }


@app.put("/api/appearance")
def appearance_save(body: AppearanceSettings):
    """Atomically save only validated display preferences.

    Args:
        body: Theme, light and background motion selected by the panel user.

    Returns:
        Persisted display settings. No memory or runtime configuration is written.
    """
    import tempfile

    target = _canonical_paths.PLUGIN_DATA_DIR / "appearance.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix="appearance-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            json.dump(body.model_dump(), stream, ensure_ascii=False)
            stream.write("\n")
        os.replace(temporary, target)
    except OSError:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise HTTPException(500, "外观保存失败，请重试。")
    return {"ok": True, **body.model_dump()}


@app.get("/api/affect")
def affect_state():
    dims = ("joy", "anger", "sadness", "fear", "affection", "aversion", "desire")
    baseline = dict(zip(dims, (0.1, 0.03, 0.03, 0.03, 0.2, 0.03, 0.1)))
    with closing(sqlite3.connect(DB)) as con:
        con.row_factory = sqlite3.Row
        try:
            row = con.execute(
                "SELECT * FROM affect_current ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
        except sqlite3.Error:
            row = None
    if not row:
        return {
            "available": False,
            "baseline": baseline,
            "dimensions": baseline,
            "primary_emotion": "calm",
            "intensity": 0.2,
            "updated_at": None,
        }
    dimensions = {name: float(row[name]) for name in dims}
    return {
        "available": True,
        "baseline": baseline,
        "dimensions": dimensions,
        "primary_emotion": row["primary_emotion"],
        "intensity": float(row["intensity"]),
        "valence": float(row["valence"]),
        "arousal": float(row["arousal"]),
        "updated_at": datetime.datetime.fromtimestamp(
            float(row["updated_at"])
        ).isoformat(timespec="seconds"),
    }


@app.get("/api/affect/trace")
def affect_trace():
    with closing(sqlite3.connect(DB)) as con:
        con.row_factory = sqlite3.Row
        try:
            rows = con.execute(
                "SELECT at,text,appraisal,before_json,after_json,speaker,chat_kind "
                "FROM affect_appraisal_trace ORDER BY id DESC LIMIT 20"
            ).fetchall()
        except sqlite3.Error:
            rows = []
    items = []
    for row in rows:
        items.append(
            {
                "at": datetime.datetime.fromtimestamp(float(row["at"])).isoformat(
                    timespec="seconds"
                ),
                "text": row["text"],
                "appraisal": json.loads(row["appraisal"] or "{}"),
                "before": json.loads(row["before_json"] or "{}"),
                "after": json.loads(row["after_json"] or "{}"),
                "speaker": (row["speaker"] or "") if "speaker" in row.keys() else "",
                "chat_kind": (row["chat_kind"] or "")
                if "chat_kind" in row.keys()
                else "",
                "sender": (row["sender"] or "") if "sender" in row.keys() else "",
            }
        )
    return {"items": items}


@app.post("/api/affect/waiting/note")
def affect_waiting_note(payload: dict):
    scope = str(payload.get("scope_key") or ("owner:" + _current_owner()))
    text = str(payload.get("text") or "")
    target = str(payload.get("target") or "")
    if not text.strip():
        raise HTTPException(status_code=400, detail="text required")
    row_id = WaitingAffect(DB).note(scope, text, target=target)
    return {"ok": True, "id": row_id}


@app.get("/api/affect/waiting")
def affect_waiting_state():
    row = WaitingAffect(DB).current(("owner:" + _current_owner()))
    return {"available": bool(row), "row": dict(row) if row else None}


@app.get("/api/overview")
def overview():
    from collections import Counter

    snapshot = stats()
    nodes = _graph_filtered()["nodes"]
    kinds = dict(Counter(n.get("kind") or "unknown" for n in nodes))
    levels = dict(
        Counter(n.get("retention") or n.get("mem_level") or "unknown" for n in nodes)
    )
    evidence = sum(bool(n.get("evidence_present")) for n in nodes)
    return {
        "total": snapshot["total_memories"],
        "active": len(nodes),
        "kinds": kinds,
        "levels": levels,
        "groups": len({n.get("group_id") for n in nodes if n.get("group_id")}),
        "duplicates": sum(
            bool(n.get("group_id") and n["group_id"] != n["id"]) for n in nodes
        ),
        "evidence": evidence,
        "evidence_missing": len(nodes) - evidence,
        "pending": snapshot["pending"],
        "review": snapshot["review"],
        "updated_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }


@app.get("/api/memory/list")
def memory_list(kind: str = "", level: str = "", status: str = "", limit: int = 200, offset: int = 0):
    where = []
    args = []
    if kind in (
        "fact",
        "self",
        "habit",
        "manner",
        "affection",
        "event",
        "pref",
        "promise",
        "boundary",
        "relation",
        "emotion",
    ):
        where.append("m.kind=?")
        args.append(kind)
    if level in ("core", "slow", "fast", "short", "unknown"):
        where.append("COALESCE(e.retention,m.mem_level,'unknown')=?")
        args.append(level)
    if status in ("active", "archived", "consolidated"):
        where.append("m.status=?")
        args.append(status)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    limit = max(1, min(500, int(limit)))
    offset = max(0, offset)
    items = []
    more = False
    with closing(sqlite3.connect(DB)) as con:
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT m.id,m.text,m.category,m.kind,m.mem_level,m.group_id,m.importance,"
            "m.source,m.created_at,m.status,e.state,e.retention "
            "FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id"
            + clause
            + " ORDER BY julianday(m.created_at) DESC,m.id DESC",
            tuple(args),
        )
        # Offset counts visible memories. Filtering after SQL pagination loses rows.
        for row in rows:
            if status == "active" and not store.injectable(row["id"], con=con):
                continue
            if offset:
                offset -= 1
                continue
            if len(items) == limit:
                more = True
                break
            item = dict(row)
            item["mem_level"] = item.get("retention") or item.get("mem_level")
            items.append(item)
    return {"items": items, "count": len(items), "has_more": more}


@app.get("/api/relationship")
def relationship_state():
    with closing(sqlite3.connect(DB)) as con:
        con.row_factory = sqlite3.Row
        try:
            row = con.execute(
                "SELECT * FROM relationship_state ORDER BY evidence_count DESC, updated_at DESC LIMIT 1"
            ).fetchone()
            events = [
                dict(r)
                for r in con.execute(
                    "SELECT source_memory_id,summary,closeness,delta,created_at FROM relationship_events ORDER BY id DESC LIMIT 10"
                )
            ]
        except sqlite3.Error:
            row = None
            events = []
    if not row:
        return {"available": False}
    return {
        "available": True,
        "address": row["address"],
        "closeness": float(row["closeness"]),
        "stage": row["stage"],
        "trend": row["trend"],
        "evidence_count": row["evidence_count"],
        "boundaries": row["boundaries"],
        "summary": row["summary"],
        "updated_at": row["updated_at"],
        "source_memory_id": row["source_memory_id"],
        "events": events,
    }


@app.get("/api/stats")
def stats():
    con = store._conn()
    try:
        total = con.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        pending = con.execute("SELECT COUNT(*) FROM pending").fetchone()[0]
        review = con.execute(
            "SELECT COUNT(*) FROM memories m JOIN memory_eval e ON e.memory_id=m.id "
            "WHERE m.status='active' AND (e.state IN ('pending_eval','review','split_container') "
            "OR EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) "
            "OR (0))"
        ).fetchone()[0]
        detail_rows = con.execute(
            "SELECT e.state,COUNT(*) AS n FROM memories m JOIN memory_eval e ON e.memory_id=m.id "
            "WHERE m.status='active' AND (e.state IN ('pending_eval','review','split_container') "
            "OR EXISTS (SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) "
            "OR (0)) "
            "GROUP BY e.state"
        ).fetchall()
        review_detail = {str(r["state"]): r["n"] for r in detail_rows}
        restored_sources = con.execute(
            "SELECT COUNT(*) FROM memory_audit WHERE event='restore_consolidated_source'"
        ).fetchone()[0]
        available = set()
        protected = always = core = permanent = slow = repeat = 0
        for row in store.overview_rows(con):
            mid = int(row["id"])
            available.add(mid)
            protected += bool(row["protected"])
            always += bool(row["always_inject"])
            retention = row["retention"]
            core += retention == "core"
            permanent += row["mem_level"] == "core" or retention == "core"
            slow += retention == "slow"
            repeat += int(row["repeat_count"] or 0) > 0
        edges = 0
        if available:
            for edge in con.execute("SELECT a_id, b_id FROM associations").fetchall():
                if int(edge["a_id"]) in available and int(edge["b_id"]) in available:
                    edges += 1
    finally:
        con.close()
    return {
        "nodes": len(available),
        "edges": edges,
        "protected": protected,
        "active": len(available),
        "always_inject": always,
        "core": core,
        "permanent": permanent,
        "slow": slow,
        "long_term": core + slow,
        "repeat": repeat,
        "pending": pending,
        "review": review,
        "review_detail": review_detail,
        "restored_sources": restored_sources,
        "total_memories": total,
        "diary": len(store.diary_dates()),
    }


@app.get("/api/sources")
def sources():
    out = []
    con = store._conn()
    try:
        # 一次把评估表读进内存：逐条查询会让 800+ 条慢到几秒
        evals = {
            int(r["memory_id"]): dict(r)
            for r in con.execute("SELECT * FROM memory_eval")
        }
        raw_rows = con.execute(
            "SELECT id,text,status,category,created_at,protected FROM memories ORDER BY julianday(created_at) DESC,id DESC"
        ).fetchall()
        frag_map = {}
        try:
            for f in con.execute(
                "SELECT source_id, fragment_id, fragment_key, state, child_id FROM memory_fragments"
            ):
                frag_map.setdefault(int(f[0]), []).append(
                    {
                        "fragment_id": f[1],
                        "fragment_key": f[2],
                        "state": f[3],
                        "child_id": f[4],
                    }
                )
        except sqlite3.OperationalError:
            frag_map = {}
        for raw in raw_rows:
            n = dict(raw)
            mid = int(n.get("id"))
            ev = evals.get(mid) or {}
            frags = frag_map.get(mid, [])
            text = str(n.get("text") or "")
            source_type = str(ev.get("source_type") or "unknown")
            evidence_unverified = source_type != "explicit" or not bool(
                ev.get("evidence")
            )
            legacy_summary = any(
                k in text for k in ("旧摘要", "旧摘要存档", "原回合未核实")
            )
            out.append(
                {
                    "id": mid,
                    "created_at": n.get("created_at"),
                    "text": text,
                    "status": n.get("status"),
                    "state": ev.get("state"),
                    "retention": ev.get("retention"),
                    "core_retention": ev.get("retention") == "core",
                    "slow_retention": ev.get("retention") == "slow",
                    "always_inject": bool(ev.get("always_inject")),
                    "source_type": source_type,
                    "source_ids": [],
                    "container": store.is_split_container(mid),
                    "fragments": frags,
                    "history_only": not store.injectable(mid),
                    "protected": bool(n.get("protected")),
                    "deletable": str(n.get("status")) != "locked",
                    "evidence_unverified": evidence_unverified,
                    "legacy_summary": legacy_summary,
                    "summary_unverified": legacy_summary,
                }
            )
    finally:
        con.close()
    return {"items": out, "count": len(out)}


@app.get("/api/diary")
def diary_index():
    dates = store.diary_dates()
    recent = store.diary_recent(50)
    return {"dates": dates, "entries": recent}


from diary_manual import ManualDiary

manual_diary = ManualDiary(DB)


class DiaryNow(BaseModel):
    request_id: str


@app.post("/api/diary-now")
def diary_now(body: DiaryNow):
    try:
        return manual_diary.start(body.request_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc))


@app.get("/api/diary-now/{request_id}")
def diary_now_status(request_id: str):
    try:
        return manual_diary.status(request_id)
    except ValueError:
        raise HTTPException(422, "无效任务编号")


@app.get("/api/diary/{date}")
def diary_day(date: str):
    return {"entries": store.diary_by_dates([date])}


@app.get("/api/pending")
def pending():
    return {"items": store.list_pending(1000), "count": len(store.list_pending(1000))}


@app.get("/api/review")
def review():
    items = store.list_eval_review(1000)
    return {"items": items, "count": len(items)}


@app.post("/api/pending/{pid}/approve")
def approve(pid: int):
    mid = store.approve_pending(pid)
    if not mid:
        raise HTTPException(404, "not found")
    store.auto_link(mid)
    ev = store.eval_of(mid) or {}
    enabled = store.injectable(mid)
    return {
        "id": mid,
        "state": ev.get("state") or "pending_eval",
        "enabled": enabled,
        "text": "已写入长期记忆并启用" if enabled else "已进入待评估，尚未启用",
    }


@app.post("/api/pending/{pid}/reject")
def reject_post(pid: int):
    print(f"POST reject pending {pid}", flush=True)
    if not store.reject_pending(pid):
        raise HTTPException(404, "not found")
    return {"ok": True}


@app.delete("/api/pending/{pid}")
def reject(pid: int):
    print(f"DELETE pending {pid}", flush=True)
    if not store.reject_pending(pid):
        raise HTTPException(404, "not found")
    return {"ok": True}


@app.post("/api/memory")
def add(item: MemoryIn):
    mid = store.add(
        item.text.strip(),
        category=item.category or "其他",
        importance=max(0.0, min(1.0, item.importance)),
        source="web",
        protected=1 if item.protected else 0,
    )
    store.auto_link(mid)
    ev = store.eval_of(mid) or {}
    enabled = store.injectable(mid)
    return {
        "id": mid,
        "state": ev.get("state") or "pending_eval",
        "enabled": enabled,
        "text": "已写入长期记忆并启用" if enabled else "已写入待评估，尚未启用",
    }


@app.patch("/api/memory/{mid}")
def edit(mid: int, item: MemoryPatch):
    if store.eval_of(mid):
        raise HTTPException(409, "已有评估/来源保护的记忆只读；请走复核流程")
    changed = store.update(
        mid,
        text=item.text.strip() if item.text is not None else None,
        category=item.category,
        importance=item.importance,
        protected=item.protected,
    )
    if not changed:
        raise HTTPException(404, "not found")
    return {"ok": True}


@app.delete("/api/memory/{mid}")
def remove(mid: int, force: int = 0):
    """删一条记忆。锁定的、长期保留的不能删；其余可以删。"""
    row = store.get(mid)
    if not row:
        raise HTTPException(404, "not found")
    if (
        int(row.get("protected") or 0) or str(row.get("status")) == "locked"
    ) and not force:
        raise HTTPException(
            409, "这条是锁定/长期保留的记忆；确认要删就在面板里再点一次确认"
        )
    if not store.delete(mid):
        raise HTTPException(404, "not found")
    return {"ok": True}


@app.post("/api/memory/{mid}/archive")
def archive_memory(mid: int):
    """归档：藏起来不再进提示词，但还找得回来。"""
    row = store.get(mid)
    if not row:
        raise HTTPException(404, "not found")
    if int(row.get("protected") or 0):
        raise HTTPException(409, "长期保留的记忆不能归档")
    if not store.archive(mid):
        raise HTTPException(409, "没归档成（可能已经是归档状态）")
    return {"ok": True}


from nebula_ui_api import build_router

app.include_router(build_router(store))


@app.get("/learning")
def learning_page():
    """Serve the interaction learning view.

    Returns:
        Local learning page without model calls.
    """
    return FileResponse(
        Path(__file__).parent / "web" / "learning.html",
        headers={"Cache-Control": "no-store"},
    )


def _learning_target(config):
    import hashlib
    from identity_who import persona_id
    pid = str(config.get("experience_persona_id") or persona_id() or "")
    owner = _current_owner()
    if not pid or not owner or not _co.learning(config):
        return None
    with closing(sqlite3.connect(Path(PERSONA_DB).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        row = conn.execute("SELECT system_prompt FROM personas WHERE persona_id=?", (pid,)).fetchone()
    if not row or not str(row[0] or "").strip():
        return None
    return dict(owner_id=owner, session_id=owner, persona_id=pid,
                persona_sha256=hashlib.sha256(row[0].strip().encode()).hexdigest())


@app.post("/api/learning/reuse")
def learning_reuse(body: dict):
    config = json.loads(_canonical_paths.PLUGIN_CONFIG.read_text(encoding="utf-8-sig"))
    target = _learning_target(config)
    if not target:
        raise HTTPException(409, "当前人设或相处学习不可用")
    try:
        ExperienceLearning(DB).set_reuse(target, body.get("id"), body.get("token"), body.get("enabled"))
    except ValueError:
        raise HTTPException(409, "人设或记录已变化，请刷新后重新选择") from None
    return {"ok": True}


@app.get("/api/learning")
def learning_list():
    """Read interpretation versions and witnessed feedback without writing.

    Returns:
        Bounded source-linked interpretations and conservative progress.
    """
    from contextlib import contextmanager

    class ReadLearning(ExperienceLearning):
        @contextmanager
        def connection(self):
            """Read performance records without initializing or modifying tables.

            Yields:
                Read-only named-row SQLite connection.
            """
            with closing(
                sqlite3.connect(Path(DB).as_uri() + "?mode=ro", uri=True)
            ) as con:
                con.row_factory = sqlite3.Row
                yield con

    reader = ReadLearning(DB)
    config_path = _canonical_paths.PLUGIN_CONFIG
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    from identity_who import persona_id

    persona = str(config.get("experience_persona_id") or persona_id())
    with reader.connection() as con:
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE name='shared_experiences'"
        ).fetchone():
            return {"enabled": False, "items": []}
        rows = con.execute(
            "SELECT id,state,revision,previous_id,payload,created_at,persona_sha256 FROM shared_experiences "
            "WHERE owner_id=? AND session_id=? AND persona_id=? ORDER BY id DESC LIMIT 100",
            (_current_owner(), _current_owner(), persona),
        ).fetchall()
        ready = bool(
            con.execute(
                "SELECT 1 FROM sqlite_master WHERE name='experience_feedback_checks'"
            ).fetchone()
        )
    try:
        target = _learning_target(config)
        options = reader.reuse_options(target)
    except (OSError, sqlite3.Error, ValueError):
        target, options = None, {}
    items = []
    for row in rows:
        payload = json.loads(row["payload"])
        if payload.get("learning_origin") != "dedicated_source_bound":
            continue
        item = {
            k: row[k] for k in ("id", "state", "revision", "previous_id", "created_at")
        }
        if target and row["persona_sha256"] != target["persona_sha256"]:
            item["historical"] = True
            option = options.get(row["id"])
            if option:
                item["reuse"] = {k: option[k] for k in ("approved", "token")}
        item["payload"] = {
            k: payload.get(k)
            for k in (
                "topic",
                "situation",
                "understanding",
                "scope",
                "uncertainty",
                "learning_kind",
                "relationship_context",
                "learning_applicability",
                "sources",
                "confidence",
            )
        }
        item["progress"] = (
            reader.progress(row["id"])
            if ready
            else {
                "status": "observing",
                "feedback": {"supports": 0, "contradicts": 0, "uncertain": 0},
                "delivery": {},
                "stable_change_verified": False,
            }
        )
        items.append(item)
    return {
        "enabled": bool(
            _co.learning(config)
        ),
        "items": items,
        "read_only": not bool(options),
        "automatic": True,
    }


@app.get("/health")
def service_health():
    """Expose non-sensitive runtime identity for local recovery checks.

    Returns:
        Database path and startup flags; no memory or persona content.
    """
    return {
        "ok": True,
        "service": "xiaop-nebula",
        "db": str(Path(DB).resolve()),
        "behavior_mode": _behavior_mode(),
        "startup_backfill": os.environ.get("NEBULA_BACKFILL", "0") != "0",
    }


@app.get("/api/budget")
def budget_summary():
    """Read safe memory-budget metadata without creating or modifying tables."""
    path = Path(os.environ.get("NEBULA_CONFIG", str(_canonical_paths.PLUGIN_CONFIG)))
    config = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
    data = read_budget_status(DB, config)
    import judge_usage

    data["auxiliary_usage"] = judge_usage.today()
    data["known_total_tokens"] = (
        data["known_tokens"] + data["auxiliary_usage"]["known_tokens"]
    )
    return data


@app.get("/budget")
def budget_page():
    """Display the read-only memory budget page."""
    return FileResponse(
        Path(__file__).parent / "web" / "budget.html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/injection-trace")
def injection_trace_summary(limit: int = 10):
    """Return bounded metadata from framework-hook observations, never prompt text."""
    from injection_trace import read_traces

    return read_traces(Path(DB).with_name("memory_injection_trace.jsonl"), limit)


TRACE_WEB = os.path.join(os.path.dirname(__file__), "web", "trace.html")


def _assembly_traces(limit=30):
    """读普通回复入口的装配留痕（只含 ID/字数/淘汰原因，无正文）。"""
    path = os.path.join(os.path.dirname(DB), "memory_injection_trace.jsonl")
    rows = []
    if not os.path.exists(path):
        return rows
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            tail = fh.readlines()[-max(1, int(limit) * 3) :]
    except OSError:
        return rows
    for line in reversed(tail):
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if item.get("stage") in (None, "ordinary_reply"):
            rows.append(item)
        if len(rows) >= int(limit):
            break
    return rows


@app.get("/api/assembly-traces")
def api_assembly_traces(limit: int = 30):
    return {"traces": _assembly_traces(limit)}


@app.get("/trace")
def trace_page():
    return FileResponse(TRACE_WEB, headers={"Cache-Control": "no-store"})


# ---- 运行状态（/status 页面用） ----

STATUS_WEB = os.path.join(os.path.dirname(__file__), "web", "status.html")
PLUGIN_DATA = os.environ.get("XIAOP_PLUGIN_DATA", str(_canonical_paths.PLUGIN_DATA_DIR))


def _read_json(path, default=None):
    # AstrBot / 编辑器写出来的 JSON 常常带 BOM，用 utf-8 读会直接抛异常，
    # 结果就是"配置明明是对的，程序却当成空对象"（情绪注入一直显示 0 就是这么来的）。
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return json.load(fh)
    except Exception:
        return {} if default is None else default


def _ago(ts):
    try:
        delta = int(datetime.datetime.now().timestamp() - float(ts))
    except (TypeError, ValueError):
        return "—"
    if delta < 0:
        return "—"
    if delta < 60:
        return f"{delta} 秒前"
    if delta < 3600:
        return f"{delta // 60} 分钟前"
    if delta < 86400:
        return f"{delta // 3600} 小时前"
    return f"{delta // 86400} 天前"


from archive_counts import ArchiveCounts
from web_runtime import message_counts

_archive_counts = ArchiveCounts(message_counts)


def _runtime_status():
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    routing = _read_json(PLUGIN_CONF, {})
    master_enabled = routing.get("enabled", True) is True
    # 回复
    hist = _read_json(os.path.join(PLUGIN_DATA, "history.json"), {})
    try:
        from reply import config as _reply_cfg

        cfg = _reply_cfg.load_config()
    except Exception:  # noqa: BLE001
        cfg = _read_json(os.path.join(PLUGIN_DATA, "reply_config.json"), {})
    turns = [t for v in hist.values() for t in v if isinstance(t, dict)]
    today = datetime.date.today().isoformat()
    today_turns = 0
    today_chars = 0
    last_at = 0.0
    for t in turns:
        ts = t.get("at")
        if not isinstance(ts, (int, float)):
            continue
        last_at = max(last_at, float(ts))
        if datetime.datetime.fromtimestamp(float(ts)).date().isoformat() == today:
            today_turns += 1
            today_chars += len(str(t.get("text") or ""))
    count_source = "保留上下文"
    archived_total = len(turns)
    try:
        counts = _archive_counts.get(QQ_DB, _current_owner(), _current_bot())
        if counts is None:
            count_source = "暂用保留上下文，QQ 归档统计尚未就绪"
        else:
            archived_total, today_turns, last_at, today_chars = (
                counts["total"],
                counts["today"],
                counts["last"],
                counts["chars"],
            )
            count_source = "QQ私聊归档（双方消息，含非文字）"
    except (OSError, sqlite3.Error, ValueError, TypeError):
        pass
    reply = {
        "enabled": master_enabled and bool(cfg.get("reply_enabled")) and _co.final_speaker(routing) == "star",
        "last_at": (
            datetime.datetime.fromtimestamp(last_at).strftime("%H:%M:%S")
            if last_at
            else "—"
        ),
        "today_turns": today_turns,
        "total_turns": archived_total,
        "count_source": count_source,
        "today_chars": today_chars,
        "avg_chars": (round(today_chars / today_turns) if today_turns else 0),
        "note": f"{count_source}；气泡上限 私聊 {cfg.get('max_bubbles_private', '—')} / 群聊 {cfg.get('max_bubbles_group', '—')}",
    }

    # 情绪
    affect = {}
    try:
        con = store._conn()
        con.row_factory = sqlite3.Row
        row = con.execute(
            "SELECT * FROM affect_current ORDER BY updated_at DESC LIMIT 1"
        ).fetchone()
        if row:
            ts = row["updated_at"]
            affect = {
                "primary": row["primary_emotion"],
                "intensity": round(float(row["intensity"] or 0), 3),
                "updated_at": datetime.datetime.fromtimestamp(float(ts)).strftime(
                    "%H:%M:%S"
                ),
                "age": _ago(ts),
                "note": "情绪只在明确事件时更新，闲聊保持上一个状态",
            }
        today_changes = 0
        last_event = "—"
        for tr in con.execute(
            "SELECT at, text FROM affect_appraisal_trace ORDER BY at DESC LIMIT 30"
        ).fetchall():
            at = tr["at"]
            try:
                stamp = (
                    datetime.datetime.fromtimestamp(float(at))
                    if str(at).replace(".", "").isdigit()
                    else datetime.datetime.fromisoformat(str(at))
                )
            except (ValueError, TypeError):
                continue
            if last_event == "—" and tr["text"]:
                last_event = str(tr["text"])[:14]
            if stamp.date().isoformat() == datetime.date.today().isoformat():
                today_changes += 1
        affect["today_changes"] = today_changes
        affect["last_event"] = last_event
        affect["total"] = con.execute(
            "SELECT COUNT(*) FROM affect_appraisal_trace"
        ).fetchone()[0]
        con.close()
    except Exception as exc:
        affect = {"primary": "—", "note": f"读取失败：{type(exc).__name__}"}

    # 主动
    from proactive.config import live_file, load_live_config

    live_cfg = load_live_config(os.path.join(PLUGIN_DATA, "live_config.json"))
    live_state = _read_json(live_file(live_cfg, "live_state_path", PLUGIN_DATA), {})
    owner = str(_current_owner() or "")
    sess = (live_state.get("sessions") or {}).get(owner) or {}
    last_text = ""
    try:
        with open(live_file(live_cfg, "live_log_path", PLUGIN_DATA), encoding="utf-8") as fh:
            for line in fh:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(item, dict) and owner and str(item.get("session_id")) == owner
                        and item.get("sent") and item.get("text")):
                    last_text = str(item["text"])[:28]
    except OSError:
        pass
    nxt = sess.get("next_ok_at") or 0
    proactive = {
        "enabled": master_enabled
        and bool(live_cfg.get("enabled"))
        and bool(live_cfg.get("send_enabled"))
        and _co.uses(routing, "proactive"),
        "sent_today": (sess.get("sent_today", 0)
                       if sess.get("day") == datetime.date.today().isoformat() else 0),
        "cap": live_cfg.get("per_session_cap") or "不限",
        "unanswered": sess.get("unanswered", 0),
        "threshold": live_cfg.get("score_threshold", "—"),
        "cooldown": live_cfg.get("cooldown_minutes", "—"),
        "next_ok": (
            datetime.datetime.fromtimestamp(float(nxt)).strftime("%H:%M")
            if nxt and float(nxt) > datetime.datetime.now().timestamp()
            else "现在"
        ),
        "last_text": last_text or "—",
        "note": f"意愿与静音条件共同决定；未回复累计 {live_cfg.get('unanswered_limit', 5)} 次暂停",
    }

    # Voice is sent through the private-chat tool; legacy keyword state is unused.
    _tts_label = _tts_provider_label() if _co.uses(routing, "voice") else ""
    voice = {
        # 状态栏只看这一项：能不能出声
        "ok": bool(_tts_label) and "读不到" not in str(_tts_label),
        "status": "正常"
        if (_tts_label and "读不到" not in str(_tts_label))
        else "不可用",
        "decision": "理解对话后自行决定",
        "scope": "仅限与本人私聊",
        "cooldown": "无固定间隔",
        "provider": _tts_label,
        "note": "由她调用语音工具合成并发送。",
    }

    # 能力层
    ab_cfg = _read_json(
        os.path.join(PLUGIN_DATA, "abilities_config.json"), {}
    )
    ab_kv = _read_json(os.path.join(PLUGIN_DATA, "abilities_kv.json"), {})
    qq = ab_cfg.get("qq_extra") or {}
    auth = ab_kv.get("qzone:auth") or {}
    abilities = {
        "enabled": master_enabled and bool(ab_cfg.get("enabled")),
        "qzone_ok": bool(auth.get("cookies")),
        "auth_note": "本地凭据已保存，未进行联网验证"
        if auth.get("cookies")
        else "本地未发现缓存凭据，可由连接端获取",
        "uin": (
            re.search(r"uin=o?(\d+)", str(auth.get("cookies") or "")) or [None, "—"]
        )[1],
        "signature": bool(qq.get("signature_auto_update")),
        "poke": bool(qq.get("poke_enabled")),
        "profile": bool(qq.get("profile_card_enabled")),
        "note": "空间、签名、戳一戳走统一调度，单能力失败不影响聊天",
    }

    overview = stats()
    queue = {
        "pending": overview.get("pending"),
        "review": overview.get("review"),
        "total": overview.get("active"),
        "note": "数量按当前可用条件统计",
    }

    # 日记
    diary = {}
    try:
        con = store._conn()
        row = con.execute("SELECT max(date) FROM diary").fetchone()
        con.close()
        last_date = row[0] if row and row[0] else "—"
    except Exception:
        last_date = "—"
    import diary_auto

    cfg_diary = _read_json(str(diary_auto.config_path()), {})
    auto = master_enabled and cfg_diary.get("enabled", True) is True
    now_dt = datetime.datetime.now(diary_auto.TZ)
    run_at = datetime.datetime.combine(now_dt.date(), diary_auto.scheduled_time(cfg_diary), diary_auto.TZ)
    if now_dt >= run_at:
        run_at += datetime.timedelta(days=1)
    diary = {
        "next_run": run_at.strftime("%Y-%m-%d %H:%M") if auto else "已关闭",
        "last_date": last_date,
        "note": "星芽按北京时间自动写日记，手动写日记独立计次。" if auto else "自动日记已关闭",
    }

    return {
        "now": now,
        "version": _plugin_version(),
        "reply": reply,
        "affect": affect,
        "proactive": proactive,
        "voice": voice,
        "abilities": abilities,
        "queue": queue,
        "diary": diary,
        **_extra_runtime_status(),
    }


def _extra_runtime_status():
    from web_runtime import runtime_status

    return runtime_status(DB, PLUGIN_CONF, PLUGIN_DATA)


@app.get("/status")
def status_page():
    return FileResponse(STATUS_WEB)


WISHES_WEB = os.path.join(os.path.dirname(__file__), "web", "wishes.html")


def _wish_rows(limit=50):
    """她的愿望——就是记忆里 category=愿望 的那些，不是另建的表。"""
    try:
        con = sqlite3.connect("file:%s?mode=ro" % str(DB).replace("\\", "/"), uri=True)
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT id, text, tags, importance, created_at, status "
            "FROM memories WHERE status='active' AND category='愿望' "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            tags = str(r["tags"] or "")
            state = "已实现" if "已实现" in tags else "还想要"
            out.append(
                {
                    "id": r["id"],
                    "text": r["text"],
                    "state": state,
                    "importance": r["importance"],
                    "at": r["created_at"],
                }
            )
        con.close()
        return out
    except Exception:
        return []


def _recall_rows(limit=50):
    """只读：回想记录（表在首次回想后才建）。"""
    rows = []
    if not os.path.exists(DB):
        return rows
    with closing(sqlite3.connect(DB)) as con:
        con.row_factory = sqlite3.Row
        try:
            cur = con.execute(
                "SELECT id,episode_id,episode_version,snapshot_json,at "
                "FROM recall_feelings ORDER BY id DESC LIMIT ?",
                (int(limit),),
            )
        except sqlite3.Error:
            return rows
        for row in cur:
            item = dict(row)
            try:
                snap = json.loads(item.pop("snapshot_json") or "{}")
            except (TypeError, ValueError):
                snap = {}
            item["original_emotion"] = snap.get("original_emotion") or ""
            item["current_intensity"] = snap.get("current_intensity")
            item["triggered_by"] = snap.get("triggered_by") or ""
            item["delivery_verified"] = snap.get("delivery_verified")
            try:
                item["at"] = datetime.datetime.fromtimestamp(
                    float(item["at"] or 0)
                ).strftime("%m-%d %H:%M")
            except (TypeError, ValueError, OSError):
                item["at"] = ""
            rows.append(item)
    return rows


def _recall_table_present():
    """回想表是惰性建的：没回想过的库确实没有这张表。"""
    if not os.path.exists(DB):
        return False
    try:
        with closing(sqlite3.connect(DB)) as con:
            return bool(
                con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='recall_feelings'"
                ).fetchone()
            )
    except sqlite3.Error:
        return False


@app.get("/api/persona-history")
def api_persona_history(limit: int = 20):
    """她改过自己人设的版本记录（含他当时答应的原话）。"""
    try:
        import sys as _sys

        if PLUGIN_DIR not in _sys.path:
            _sys.path.insert(0, PLUGIN_DIR)
        import persona_edit as _pe

        return {"versions": _pe.history(limit)}
    except Exception as exc:  # noqa: BLE001
        return {"versions": [], "error": type(exc).__name__}


@app.post("/api/persona-restore")
def api_persona_restore(body: dict):
    """退回某一版。"""
    try:
        import sys as _sys

        if PLUGIN_DIR not in _sys.path:
            _sys.path.insert(0, PLUGIN_DIR)
        import persona_edit as _pe

        return _pe.restore(int(body.get("id") or 0))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "why": type(exc).__name__}


@app.get("/api/wishes")
def api_wishes(limit: int = 50):
    return {"wishes": _wish_rows(limit)}


@app.get("/api/commitments")
def api_commitments():
    with closing(
        sqlite3.connect(Path(DB).resolve().as_uri() + "?mode=ro", uri=True)
    ) as con:
        con.row_factory = sqlite3.Row
        if not con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='commitments'"
        ).fetchone():
            return {"commitments": []}
        rows = con.execute(
            """SELECT id, summary AS text, state, due_date
               FROM commitments
               ORDER BY CASE
                   WHEN state IN ('pending', 'mentioned') THEN 0
                   ELSE 1
               END,
               CASE WHEN state IN ('pending', 'mentioned') THEN due_date END,
               last_mention_at DESC, id DESC"""
        ).fetchall()
        result = [dict(row, evidence=[]) for row in rows]
        if con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='commitment_evidence'"
        ).fetchone():
            by_id = {row["id"]: row for row in result}
            for evidence in con.execute(
                "SELECT commitment_id,kind,at,message_id,quote FROM commitment_evidence ORDER BY id DESC"
            ):
                item = by_id.get(evidence["commitment_id"])
                if item is not None and len(item["evidence"]) < 5:
                    item["evidence"].append(dict(evidence))
    return {"commitments": result}


@app.get("/api/recall-feelings")
def api_recall_feelings(limit: int = 50):
    return {"recalls": _recall_rows(limit), "table_present": _recall_table_present()}


@app.get("/wishes")
def wishes_page():
    return FileResponse(WISHES_WEB, headers={"Cache-Control": "no-store"})


PROFILE_WEB = os.path.join(os.path.dirname(__file__), "web", "profile.html")


def _profile_mod():
    import sys as _sys

    if PLUGIN_DIR not in _sys.path:
        _sys.path.insert(0, PLUGIN_DIR)
    import importlib

    return importlib.import_module("profile")


@app.get("/profile")
def profile_page():
    return FileResponse(PROFILE_WEB, headers={"Cache-Control": "no-store"})


@app.get("/api/profile")
def api_profile(key: str = ""):
    key = key or ("qq:" + _current_owner())
    mod = _profile_mod()
    # 打开页面时先按当前对话算一遍，否则没聊过就显示"还没有画像"，
    # 看起来像坏了。算不出来才显示空。
    try:
        session_id = key.split(":", 1)[-1]
        mod.refresh(DB, key, session_id, datetime.datetime.now().timestamp())
    except Exception:
        pass
    facts = mod.facts(DB, key)
    return {
        "key": key,
        "blocked": mod.is_blocked(DB, key),
        "facts": facts,
    }


@app.get("/api/profile/list")
def api_profile_list():
    """一个人一张卡片：列出所有建过档的人。"""
    mod = _profile_mod()
    with closing(sqlite3.connect(DB)) as con:
        con.row_factory = sqlite3.Row
        try:
            keys = [
                r["subject_key"]
                for r in con.execute(
                    "SELECT DISTINCT subject_key FROM profile_facts ORDER BY subject_key"
                )
            ]
        except sqlite3.Error:
            keys = []
    out = []
    for key in keys:
        out.append(
            {
                "key": key,
                "blocked": mod.is_blocked(DB, key),
                "familiarity": mod.familiarity(DB, key),
                "facts": mod.facts(DB, key),
            }
        )
    return {"people": out}


@app.post("/api/profile")
def api_profile_set(payload: dict):
    mod = _profile_mod()
    key = str(payload.get("key") or ("qq:" + _current_owner()))
    slot = str(payload.get("slot") or "").strip()
    value = str(payload.get("value") or "").strip()
    if not slot or not value:
        raise HTTPException(status_code=400, detail="slot 和 value 都要有")
    mod.set_manual(
        DB, key, slot, value, datetime.datetime.now().timestamp(), "后台改的"
    )
    return {"ok": True, "key": key, "slot": slot, "value": value}


@app.post("/api/profile/forget")
def api_profile_forget(payload: dict):
    mod = _profile_mod()
    key = str(payload.get("key") or ("qq:" + _current_owner()))
    mod.forget(DB, key, datetime.datetime.now().timestamp())
    return {"ok": True, "key": key, "blocked": True}


def _breeze_config_path() -> str:
    """Breeze 的 tts_config.json 放哪：环境变量 > 插件配置 > 旧路径 > 插件数据目录。"""
    import os as _os

    env = _os.environ.get("BREEZE_TTS_CONFIG")
    if env:
        return env
    try:
        import paths as _paths

        cfg = {}
        try:
            with open(_paths.PLUGIN_CONFIG, encoding="utf-8-sig") as fh:
                cfg = json.load(fh) or {}
        except (OSError, ValueError):
            cfg = {}
        raw = str(cfg.get("breeze_tts_config") or "").strip()
        if raw:
            return raw
        return str(_paths.PLUGIN_DATA_DIR / "tts_config.json")
    except Exception:  # noqa: BLE001
        try:
            import paths as _p2

            return str(_p2.PLUGIN_DATA_DIR / "tts_config.json")
        except Exception:  # noqa: BLE001
            return "tts_config.json"


def _breeze_key() -> str:
    import json as _json
    import os as _os

    path = _breeze_config_path()
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return str((_json.load(fh) or {}).get("api_key") or "").strip()
    except (OSError, ValueError):
        return ""


def _breeze(method: str, path: str, *, data=None, headers=None, timeout=30):
    import urllib.request as _urq

    key = _breeze_key()
    if not key:
        raise HTTPException(400, "还没配 API key")
    hdrs = {"xi-api-key": key}
    hdrs.update(headers or {})
    req = _urq.Request(
        "https://api.breeze.blue" + path, data=data, headers=hdrs, method=method
    )
    opener = _urq.build_opener(_urq.ProxyHandler({}))
    return opener.open(req, timeout=timeout)


@app.get("/api/voice/list")
def api_voice_list():
    """Breeze 账号下的音色列表——他上传克隆出来的也在里面。"""
    try:
        with _breeze("GET", "/v1/voices") as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, "拿不到音色列表：" + type(exc).__name__)
    items = []
    for v in data.get("voices") or []:
        items.append(
            {
                "id": str(v.get("voice_id") or ""),
                "name": str(v.get("name") or ""),
                "origin": str(v.get("origin") or ""),
                "preview": str(v.get("preview_url") or ""),
            }
        )
    return {"ok": True, "voices": items}


@app.post("/api/voice/upload")
async def api_voice_upload(request: Request):
    """上传一段参考音色，让 Breeze 克隆出一个新音色，并直接设成当前音色。"""
    import httpx as _httpx

    form = await request.form()
    upload = form.get("file")
    name = str(form.get("name") or "").strip() or "新音色"
    if upload is None:
        raise HTTPException(400, "没收到音频文件")
    raw = await upload.read()
    if not raw:
        raise HTTPException(400, "文件是空的")
    if len(raw) > 10 * 1024 * 1024:
        raise HTTPException(400, "文件超过 10MB")
    key = _breeze_key()
    if not key:
        raise HTTPException(400, "还没配 API key")
    boundary = "----xiaop" + uuid.uuid4().hex
    filename = getattr(upload, "filename", None) or "sample.mp3"

    def part(name_, value, extra=""):
        head = '--%s\r\nContent-Disposition: form-data; name="%s"%s\r\n\r\n' % (
            boundary,
            name_,
            extra,
        )
        return (
            head.encode("utf-8")
            + (value if isinstance(value, bytes) else str(value).encode("utf-8"))
            + b"\r\n"
        )

    body = b"".join(
        [
            part("name", name),
            part(
                "files",
                raw,
                '; filename="%s"\r\nContent-Type: audio/mpeg' % filename,
            ),
            ("--%s--\r\n" % boundary).encode("utf-8"),
        ]
    )
    async def _breeze_post(url, content, headers):
        async with _httpx.AsyncClient(timeout=120, trust_env=False) as client:
            resp = await client.post(url, content=content, headers=headers)
        if resp.status_code >= 400:
            raise HTTPException(502, resp.text[:300])
        return resp.json()

    try:
        info = await _breeze_post(
            "https://api.breeze.blue/v1/voices/add",
            body,
            {
                "xi-api-key": key,
                "Content-Type": "multipart/form-data; boundary=" + boundary,
            },
        )
    except HTTPException as exc:
        raise HTTPException(502, "上传没成：" + str(exc.detail))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, "上传没成：" + type(exc).__name__)
    voice_id = str(
        info.get("voice_id")
        or info.get("id")
        or (info.get("voice") or {}).get("voice_id")
        or ""
    ).strip()
    # 上传只拿到"生成的音色"（gvi_），必须再存一次才变成能用的音色（voc_）。
    # 少这一步的后果是：页面显示成功，合成时报 Voice not found。
    generated = str(info.get("generated_voice_id") or "").strip()
    if not voice_id and generated:
        save_body = json.dumps(
            {"generated_voice_id": generated, "voice_name": name}
        ).encode("utf-8")
        try:
            saved = await _breeze_post(
                "https://api.breeze.blue/v1/text-to-voice",
                save_body,
                {"xi-api-key": key, "Content-Type": "application/json"},
            )
            voice_id = str(saved.get("voice_id") or "").strip()
        except HTTPException as exc:
            raise HTTPException(502, "音色保存没成：" + str(exc.detail))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, "音色保存没成：" + type(exc).__name__)
    if not voice_id.startswith("voc_"):
        raise HTTPException(
            502, "Breeze 没返回音色 ID：" + json.dumps(info, ensure_ascii=False)[:200]
        )
    try:
        api_voice_save({"voice": voice_id})
    except HTTPException:
        raise
    return {"ok": True, "voice": voice_id, "name": name}


@app.get("/api/voice/config")
def api_voice_config():
    """语音服务现在用的是哪份 key、哪只音色，从哪读的。"""
    import json as _json
    import os as _os
    import urllib.request as _urq

    path = _breeze_config_path()
    data = {}
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = _json.load(fh) or {}
    except (OSError, ValueError):
        data = {}
    key_value = str(data.get("api_key") or "")
    health = {}
    try:
        opener = _urq.build_opener(_urq.ProxyHandler({}))
        with opener.open("http://127.0.0.1:9997/health", timeout=3) as resp:
            health = _json.loads(resp.read(4096))
    except Exception as exc:  # noqa: BLE001
        health = {"ok": False, "error": type(exc).__name__}
    return {
        "ok": True,
        "path": path,
        "exists": os.path.exists(path),
        "api_key_set": bool(key_value),
        "api_key_hint": (key_value[:4] + "…" + key_value[-4:])
        if len(key_value) > 8
        else "",
        "voice": str(data.get("voice") or ""),
        "language": str(data.get("language") or "zh"),
        "output_format": str(data.get("output_format") or "mp3_24000_128"),
        "service": health,
    }


@app.post("/api/voice/config")
def api_voice_save(payload: dict):
    """写回 tts_config.json。key 留空表示不改。"""
    import json as _json
    import os as _os

    path = _breeze_config_path()
    data = {}
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = _json.load(fh) or {}
    except (OSError, ValueError):
        data = {}
    voice = str(payload.get("voice") or "").strip()
    if voice and not voice.startswith("voc_"):
        raise HTTPException(400, "音色 ID 要以 voc_ 开头")
    if voice:
        data["voice"] = voice
    key_value = str(payload.get("api_key") or "").strip()
    if key_value:
        data["api_key"] = key_value
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        raise HTTPException(400, "目录不存在：" + folder)
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    except OSError as exc:
        raise HTTPException(500, "写不进去：" + type(exc).__name__)
    return {"ok": True, "path": path}


@app.get("/api/voice/sample")
def api_voice_sample(voice: str = "", text: str = ""):
    """用指定音色合成一句，直接回音频——页面上点一下就能听见。"""
    import urllib.error as _urlerr
    import urllib.request as _urq

    line = str(text or "我在呢。").strip()[:60]
    body = json.dumps(
        {
            "model": "breeze-tts-2",
            "voice": str(voice or "").strip(),
            "input": line,
            "response_format": "mp3_24000_128",
        }
    ).encode("utf-8")
    req = _urq.Request(
        "http://127.0.0.1:9997/v1/audio/speech",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": "Bearer x"},
        method="POST",
    )
    opener = _urq.build_opener(_urq.ProxyHandler({}))
    try:
        with opener.open(req, timeout=90) as resp:
            audio = resp.read()
    except _urlerr.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(300).decode("utf-8", "replace")
        except Exception:
            detail = ""
        raise HTTPException(exc.code, "合成失败：" + (detail or "HTTP %s" % exc.code))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, "合成失败：" + type(exc).__name__)
    return Response(content=audio, media_type="audio/mpeg")


@app.post("/api/voice/test")
def api_voice_test(payload: dict):
    """用现在的配置合成一句，确认真的能出声。"""
    import urllib.request as _urq

    text = str(payload.get("text") or "我在。").strip()[:60]
    body = json.dumps(
        {
            "model": "breeze-tts-2",
            "voice": "",
            "input": "[轻笑]" + text,
            "response_format": "wav",
        }
    ).encode("utf-8")
    req = _urq.Request(
        "http://127.0.0.1:9997/v1/audio/speech",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": "Bearer x"},
        method="POST",
    )
    try:
        opener = _urq.build_opener(_urq.ProxyHandler({}))
        with opener.open(req, timeout=60) as resp:
            size = len(resp.read())
        return {"ok": True, "bytes": size, "text": text}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": "%s: %s" % (type(exc).__name__, str(exc)[:200])}


def _tts_provider_label() -> str:
    """现在真正在用的 TTS 是哪一家——别再写死一句话糊弄人。"""
    import json as _json

    path = str(_canonical_paths.ASTROBOT_ROOT / "data/cmd_config.json")
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = _json.load(fh)
    except (OSError, ValueError):
        return "读不到 AstrBot 配置"
    want = ""
    try:
        want = str(((data.get("provider_tts_settings") or {}).get("provider_id")) or "")
    except AttributeError:
        want = ""
    found = []

    def walk(node):
        if isinstance(node, dict):
            if "id" in node and "type" in node:
                found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    for item in found:
        if str(item.get("id")) == want and want:
            return "%s（%s / %s）" % (
                want,
                item.get("provider_type") or item.get("type") or "tts",
                item.get("model") or "—",
            )
    return want or "未配置"


@app.get("/api/status")
def api_status():
    return _runtime_status()


@app.get("/api/runtime-evidence")
def api_runtime_evidence():
    """Read witnessed outcomes without sending, generating or changing data."""
    return _evidence.collect(DB, PLUGIN_DIR, PLUGIN_DATA)


@app.get("/api/recent")
def api_recent(limit: int = 6):
    """最近几轮真实对话，给概览页用。"""
    hist = _read_json(os.path.join(PLUGIN_DATA, "history.json"), {})
    rows = []
    for turns in hist.values():
        for item in turns or []:
            if isinstance(item, dict) and item.get("text"):
                rows.append(item)
    rows.sort(key=lambda x: float(x.get("at") or 0))
    return {"turns": rows[-max(1, min(20, limit)) :]}


DIARY_WEB = os.path.join(os.path.dirname(__file__), "web", "diary.html")


@app.get("/diary")
def diary_page():
    return FileResponse(DIARY_WEB, headers={"Cache-Control": "no-store"})


AFFECT_DIMS = ("joy", "anger", "sadness", "fear", "affection", "aversion", "desire")


class AffectAdjust(BaseModel):
    dimensions: dict[str, float]


@app.post("/api/affect/adjust")
def affect_adjust(body: AffectAdjust):
    """手动拉七情，用于试她的不同状态。写入前先存一份原值快照。"""
    dims = {}
    for name in AFFECT_DIMS:
        if name not in body.dimensions:
            raise HTTPException(400, f"缺少维度 {name}")
        try:
            value = float(body.dimensions[name])
        except (TypeError, ValueError):
            raise HTTPException(400, f"{name} 不是数字")
        if not 0.0 <= value <= 1.0:
            raise HTTPException(400, f"{name} 超出 0~1")
        dims[name] = round(value, 4)

    with closing(sqlite3.connect(DB)) as con:
        con.row_factory = sqlite3.Row
        before = con.execute(
            "SELECT * FROM affect_current ORDER BY updated_at DESC LIMIT 1"
        ).fetchone()
        before_dims = {n: float(before[n]) for n in AFFECT_DIMS} if before else None

    primary = max(dims, key=lambda k: dims[k])
    intensity = dims[primary]
    positive = (dims["joy"] + dims["affection"] + dims["desire"]) / 3
    negative = (dims["anger"] + dims["sadness"] + dims["fear"] + dims["aversion"]) / 4
    valence = round(positive - negative, 4)
    arousal = round(intensity, 4)

    import time as _time

    now_ts = _time.time()
    scope = str(before["scope_key"]) if before else ("owner:" + _current_owner())

    # 写进真正的账本，而不是只改 affect_current。
    # 以前这里只 UPDATE affect_current，可提示词里的心境是从「贡献重放」算的，
    # 于是滑杆拖了半天，她一点感觉都没有——面板显示的和实际用的是两套数。
    # 现在把这次调整写成一条 absolute 贡献：之后真实事件会从这儿接着走，
    # 也会按各自的时间常数慢慢退回基线。
    try:
        import affect_ledger as _ledger

        with closing(sqlite3.connect(DB)) as con:
            con.row_factory = sqlite3.Row
            # 上一次手动调整先撤掉，反复拖不会叠加。
            # 注意：不能用 ledger.revoke(prefix=True)——它的 prefix 只作用在 source_kind 上，
            # event_key 仍然要求完全相等，所以传 "manual:" 一条也撤不掉（之前就这么漏的）。
            con.execute(
                "UPDATE affect_contributions SET state='revoked' "
                "WHERE scope_key=? AND source_kind='manual' AND state='active'",
                (scope,),
            )
            _ledger.put(
                con,
                scope=scope,
                event_key="manual:%d" % int(now_ts),
                source_kind="manual",
                dims=dims,
                rate=1.0,
                tau={},
                target_mode="absolute",
                tentative=False,
                applied_at=now_ts,
                origin="面板手动调整",
            )
            projected = _ledger.rebuild(
                con, scope=scope, identity=None, now=now_ts, write=True
            )
            con.commit()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, "手动调整没写进情绪账本：" + type(exc).__name__)

    values = projected.get("values") or dims
    return {
        "ok": True,
        "dimensions": values,
        "primary_emotion": projected.get("primary") or primary,
        "intensity": float(projected.get("intensity") or intensity),
        "valence": valence,
        "arousal": arousal,
        "before": before_dims,
    }


CHANGELOG_WEB = os.path.join(os.path.dirname(__file__), "web", "changelog.html")


@app.get("/changelog")
def changelog_page():
    return FileResponse(CHANGELOG_WEB, headers={"Cache-Control": "no-store"})


PERSONA_DB = str(_canonical_paths.PERSONA_DB)
PERSONA_CHOICE = str(_canonical_paths.PERSONA_CHOICE)


def _persona_display_name(prompt: str, persona_id: str) -> str:
    """从任意格式的人设里猜出她叫什么。

    人设格式千奇百怪，按靠谱程度依次试：
    1. 一级标题（# 名字）——最可能是名字
    2. 二级及以下标题（排除「## 身份」「## 性格」这类小节名）
    3. 正文自述：你是某某 / 你的名字是某某 / 名字：某某
    4. 都失败就用 persona_id
    """
    text = (prompt or "").strip()
    if not text:
        return persona_id or "她"

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    SECTION_WORDS = {
        "身份",
        "性格",
        "设定",
        "背景",
        "外貌",
        "关系",
        "说话方式",
        "说话风格",
        "示例",
        "规则",
        "能力",
        "喜好",
        "禁忌",
        "世界观",
        "简介",
        "角色",
        "人设",
        "角色设定",
        "角色简介",
        "基本信息",
        "基础设定",
        "对话示例",
        "系统提示",
        "persona",
        "character",
        "profile",
        "system",
        "identity",
        "personality",
    }

    def clean_title(raw: str) -> str:
        for sep in ("（", "(", "：", ":", " - ", "—", "|", "｜"):
            if sep in raw:
                raw = raw.split(sep)[0]
        return raw.strip(" 　*_`")

    # 1) 一级标题
    PREFIX_WORDS = ("名称", "名字", "角色名", "姓名", "人名")
    for line in lines[:6]:
        if not line.startswith("# ") or line.startswith("## "):
            continue
        body = line[1:].strip()
        # 「# 名称：星芽」这种，名字在冒号后面
        for word in PREFIX_WORDS:
            if body.startswith(word):
                rest = body[len(word) :].lstrip(" 　:：-—")
                body = rest or body
                break
        raw = clean_title(body)
        if 1 <= len(raw) <= 12 and not re.search(r"[，。！？,.]", raw):
            return raw

    # 2) 更深的标题，但要排除小节名
    for line in lines[:8]:
        if not line.startswith("#"):
            continue
        raw = clean_title(line.lstrip("#").strip())
        if not (1 <= len(raw) <= 12):
            continue
        if raw.lower() in SECTION_WORDS or raw in SECTION_WORDS:
            continue
        if re.search(r"[，。！？,.]", raw):
            continue
        return raw

    # 3) 正文自述
    patterns = (
        r"你的名字(?:是|叫)[「“\"']?([^\s，。,.！!？?、；;「」“”\"']{1,10})",
        r"你(?:叫|名叫)[「“\"']?([^\s，。,.！!？?、；;「」“”\"']{1,10})",
        r"^你(?:是|就是)[「“\"']?([^\s，。,.！!？?、；;「」“”\"']{1,10})",
        r"名字[：:]\s*([^\s，。,.！!？?、；;]{1,10})",
        r"我叫([^\s，。,.！!？?、；;]{1,10})",
    )
    for pattern in patterns:
        m = re.search(pattern, text[:1500], flags=re.M)
        if m:
            candidate = m.group(1).strip(" 　*_`「」“”")
            if 1 <= len(candidate) <= 10:
                return candidate

    return persona_id or "她"


# 强信号词各算 2 分，只用「她/他」太容易被"你"带偏，各算 0.5
FEMALE_STRONG = re.compile(
    r"女儿|女孩|少女|姑娘|闺女|姐妹|姐姐|妹妹|小龙娘|母|妈妈|女性"
)
MALE_STRONG = re.compile(r"儿子|男孩|少年|小伙|兄弟|哥哥|弟弟|男性|父亲")
FEMALE_WEAK = re.compile(r"她")
MALE_WEAK = re.compile(r"他")


def _persona_gender(prompt: str) -> str:
    """从人设里猜性别，证据不明显就返回 unknown。

    先看「你是……」这句自我介绍；「他」多半指主人，不参与男性计分；
    引号里的「哥哥」「爸爸」这类称呼也不算她/他的性别。
    """
    text = (prompt or "")[:1600]
    if not text:
        return "unknown"
    clean = re.sub(r"[「『\"“][^」』\"”]*[」』\"”]", "", text)
    for m in re.finditer(r"你是[^。\n！？]{0,40}", clean):
        seg = m.group(0)
        if FEMALE_STRONG.search(seg):
            return "female"
        if MALE_STRONG.search(seg):
            return "male"
    female = len(FEMALE_STRONG.findall(clean)) * 2 + len(FEMALE_WEAK.findall(clean)) * 0.5
    male = len(MALE_STRONG.findall(clean)) * 2
    if female >= 2 and female > male * 1.5:
        return "female"
    if male >= 2 and male > female * 1.5:
        return "male"
    return "unknown"


def _persona_list():
    try:
        with closing(sqlite3.connect("file:%s?mode=ro" % PERSONA_DB, uri=True)) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT persona_id, system_prompt, updated_at FROM personas ORDER BY id"
            ).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for row in rows:
        prompt = str(row["system_prompt"] or "")
        out.append(
            {
                "persona_id": row["persona_id"],
                "chars": len(prompt),
                "updated_at": str(row["updated_at"] or ""),
                "preview": prompt[:200],
                "content": prompt,
                "builtin": row["persona_id"] == "default"
                or "helpful and friendly assistant" in prompt,
            }
        )
    return out


def _persona_current():
    try:
        with open(PERSONA_CHOICE, encoding="utf-8") as fh:
            return str(json.load(fh).get("persona_id") or "")
    except (OSError, ValueError):
        return ""


class PersonaSwitch(BaseModel):
    persona_id: str


@app.get("/api/persona")
def persona_state():
    items = _persona_list()
    current = _persona_current()
    detail = ""
    if current:
        try:
            with closing(
                sqlite3.connect("file:%s?mode=ro" % PERSONA_DB, uri=True)
            ) as con:
                row = con.execute(
                    "SELECT system_prompt FROM personas WHERE persona_id=?", (current,)
                ).fetchone()
            detail = str(row[0] or "") if row else ""
        except sqlite3.Error:
            detail = ""
    name = _persona_display_name(detail, current)
    gender = _persona_gender(detail)
    return {
        "items": items,
        "current": current,
        "detail": detail,
        "name": name,
        "gender": gender,
    }


@app.post("/api/persona/switch")
def persona_switch(body: PersonaSwitch):
    valid = {item["persona_id"] for item in _persona_list()}
    if body.persona_id not in valid:
        raise HTTPException(400, "没有这个人格")
    os.makedirs(os.path.dirname(PERSONA_CHOICE), exist_ok=True)
    with open(PERSONA_CHOICE, "w", encoding="utf-8") as fh:
        json.dump({"persona_id": body.persona_id}, fh, ensure_ascii=False)
    return {"ok": True, "current": body.persona_id}


PERSONA_WEB = os.path.join(os.path.dirname(__file__), "web", "persona.html")


@app.get("/persona")
def persona_page():
    return FileResponse(PERSONA_WEB, headers={"Cache-Control": "no-store"})


PLUGIN_CONF = os.environ.get("NEBULA_PLUGIN_CONF", str(_canonical_paths.PLUGIN_CONFIG))

SETTINGS_FILES = {
    "group": PLUGIN_CONF,
    "reply": os.path.join(PLUGIN_DATA, "reply_config.json"),
    "proactive": os.path.join(PLUGIN_DATA, "live_config.json"),
    "abilities": os.path.join(PLUGIN_DATA, "abilities_config.json"),
    "plugin": PLUGIN_CONF,
    "energy": os.path.join(PLUGIN_DATA, "energy_config.json"),
    "prompt": os.path.join(PLUGIN_DATA, "prompt_config.json"),
    "diary": str(__import__("diary_manual").diary_paths(DB)[1]),
    "forgetting": os.path.join(PLUGIN_DATA, "forgetting_config.json"),
    "websearch": os.path.join(PLUGIN_DATA, "websearch_config.json"),
    "study": os.path.join(PLUGIN_DATA, "self_study_config.json"),
    "idle_study": os.path.join(PLUGIN_DATA, "idle_study_config.json"),
    "dedupe": os.path.join(PLUGIN_DATA, "memory_dedupe.json"),
    "category_guard": os.path.join(PLUGIN_DATA, "category_guard.json"),
    "affect_recall": os.path.join(PLUGIN_DATA, "affect_recall.json"),
    "rhythm": os.path.join(PLUGIN_DATA, "rhythm_config.json"),
    "affect": os.path.join(PLUGIN_DATA, "affect_config.json"),
    "commitments": os.path.join(PLUGIN_DATA, "commitments_config.json"),
    "voice": os.path.join(PLUGIN_DATA, "voice_config.json"),
}

try:
    import forgetting as _forgetting_mod

    if _forgetting_mod.config_path():
        SETTINGS_FILES["forgetting"] = _forgetting_mod.config_path()
    # 第一次打开设置页时，先把默认值落成文件，否则全是空值
    if not os.path.exists(SETTINGS_FILES["forgetting"]):
        _forgetting_mod.save_config({})
except Exception:
    pass


def _b(file, path, label, note=""):
    return {"file": file, "path": path, "label": label, "type": "bool", "note": note}


def _i(file, path, label, lo=None, hi=None, note=""):
    return {
        "file": file,
        "path": path,
        "label": label,
        "type": "int",
        "min": lo,
        "max": hi,
        "note": note,
    }


def _f(file, path, label, lo=None, hi=None, step=0.01, note=""):
    return {
        "file": file,
        "path": path,
        "label": label,
        "type": "float",
        "min": lo,
        "max": hi,
        "step": step,
        "note": note,
    }


def _s(file, path, label, note="", allow_empty=False):
    item = {"file": file, "path": path, "label": label, "type": "str", "note": note}
    if allow_empty:
        item["allow_empty"] = True
    return item


def _e(file, path, label, options, note=""):
    return {
        "file": file,
        "path": path,
        "label": label,
        "type": "enum",
        "options": options,
        "note": note,
    }


if __package__ and __package__.endswith(".panel"):
    from .. import coexistence as _co, sharing as _sharing
    from . import runtime_evidence as _evidence
else:
    import coexistence as _co
    import sharing as _sharing
    import runtime_evidence as _evidence

SETTINGS_CATEGORIES = [
    {
        "key": "identity",
        "title": "身份：她认谁是自己人",
        "note": "填本人的 QQ 号。填了才知道谁是自己人；不填就谁都不算。",
        "items": [
            _s(
                "plugin",
                "owner_id",
                "本人 QQ 号",
                note="只有这个号能翻私密记忆、改人设、发空间。留空等于没认人。",
                allow_empty=True,
            ),
            _s(
                "plugin",
                "owner_label",
                "她怎么称呼本人",
                note="比如「你」或「你」。留空就按「对方」处理，人设里写了称呼会盖过这里。",
                allow_empty=True,
            ),
            _s(
                "plugin",
                "owner_label_group",
                "群聊里怎么称呼本人",
                note="私聊和群聊可以分开；留空跟随上面的称呼。群聊优先使用这里的叫法。",
                allow_empty=True,
            ),
        ],
    },
    {
        "key": "coexistence",
        "title": "功能分工",
        "note": "完整模式由星芽完整负责；自由组合的私聊、群聊最终说话者可以单独覆盖。外部对话限本人私聊，需对方经过 AstrBot 的标准对话流程。",
        "items": [
            _e("plugin", "coexist_mode", "工作模式", list(_co.MODES), "保存后约 2 秒生效。其他栏目的开关仍然有效。"),
            _e("plugin", "final_speaker_private", "私聊最终说话者", list(_co.FINAL_OPTIONS), "关闭组织回复时交给 AstrBot。选择 Agent 后，可由星芽提供表达指导，仍由 Agent 生成和发送。"),
            _e("plugin", "final_speaker_group", "群聊最终说话者", list(_co.FINAL_OPTIONS), "自动跟随工作模式；选星芽后，群聊会按星芽的点名和理解后决定规则处理。"),
            *[_b("plugin", "coexist_" + key, *_co.OPTIONS[key][1:])
              for key in _co.OPTIONS if key != "learning"],
            _e("plugin", "coexist_learning_mode", "相处学习", ["沿用旧设置", "开启", "关闭"],
               "沿用时，提取记忆或旧版独立学习开启即可参与。仍需开启经验与对话学习。"),
            _e("plugin", "coexist_sleep_mode", "作息与睡眠", ["跟随精力", "独立开启", "关闭"],
               "控制睡眠静默和睡醒记录。仍遵守原有作息总开关。"),
            *[_s("plugin", "coexist_policy_" + key, _co.OPTIONS[key][1]) for key in _sharing.ROLES],
        ],
    },
    {
        "key": "memory",
        "title": "记忆",
        "note": "她记住什么、每轮带多少进来。",
        "items": [
            _b("plugin", "enabled", "插件总开关"),
            _b("plugin", "inject_core", "每轮带上身份与人物背景"),
            _b("dedupe", "enabled", "入库去重：意思一样的只留一条"),
            _b("category_guard", "enabled", "入库时复核分类（分错了寿命就错）"),
            _f(
                "dedupe",
                "threshold",
                "相似度到多少就算同一条",
                0.5,
                1,
                0.01,
                "只当线索用：够高就直接合，不够高还会让模型读一遍再决定",
            ),
            _b("plugin", "inject_recall", "按话题检索相关记忆"),
            _i("prompt", "memory_top", "检索候选数（最终相关记忆最多带 6 条）", 3, 30),
            _b("plugin", "semantic_enabled", "用语义检索（BGE）"),
            _s("plugin", "semantic_url", "语义服务地址", "默认本机 6193"),
            _f("plugin", "semantic_min_score", "语义最低分", 0, 1, 0.01),
            _f("plugin", "semantic_margin", "与次优的差距", 0, 1, 0.01),
            _b("plugin", "eval_enabled", "入库前做质量评估"),
            _b(
                "plugin",
                "proactive_recall",
                "兼容工具链路允许旧事联想",
                "普通私聊按当前话题检索，不随机追加旧事",
            ),
            _i("plugin", "proactive_days", "往回翻几天", 1, 90),
            _i("plugin", "meme_archive_days", "表情包保留多少天", 1, 3650),
            _i(
                "plugin",
                "lesson_max_active",
                "最多保留几条她采纳的做法",
                1,
                200,
                note="满了会挤掉最老的，刚采纳的不会被挤。默认 30。",
            ),
            _i(
                "plugin",
                "lesson_inject_chars",
                "每轮最多带多少字",
                100,
                3000,
                note="已采纳的做法会一起带上，超过这个字数就先不带最老的。默认 600。",
            ),
            _b(
                "plugin",
                "recall_rerank",
                "回答前先挑相关记忆",
                note="开启后：候选多或你在问记不记得时，多一次小判断，只把真正相关的放进提示词。",
            ),
            _e(
                "plugin",
                "recall_rerank_trigger",
                "什么时候挑",
                [
                    ("auto", "自动（记忆多或问记不记得时）"),
                    ("always", "每次都挑"),
                    ("off", "关掉"),
                ],
            ),
        ],
    },
    {
        "key": "voice",
        "title": "语音",
        "note": "她说话的语气：情绪到多少才换念法。值越低越容易听出情绪。",
        "items": [
            _f("voice", "shy_at", "多亲近算害羞（越低越容易软）", 0.1, 1, 0.01),
            _f("voice", "joy_at", "多高兴算开心", 0.1, 1, 0.01),
            _f("voice", "sad_at", "多难过算难过", 0.1, 1, 0.01),
            _f("voice", "anger_at", "多气算生气", 0.1, 1, 0.01),
            _f("voice", "fear_at", "多怕算发怵", 0.1, 1, 0.01),
            _f(
                "voice",
                "careful_at",
                "多怕算小心翼翼",
                0.05,
                1,
                0.01,
                "比重发怵低；轻微不安、怕说错话时用这个",
            ),
        ],
    },
    {
        "key": "commitments",
        "title": "约定与兑现",
        "note": "你答应过的事。到期没做到，她会记着；你办到了就结掉。",
        "items": [
            _f(
                "commitments",
                "settle_window_hours",
                "核对约定时回看最近几小时的对话",
                1,
                48,
                1,
                "核对时提供这段近期对话帮助理解；是否兑现由实际完成情况决定，不以这个值设置兑现截止期限。",
            ),
        ],
    },
    {
        "key": "forgetting",
        "title": "遗忘",
        "note": "记忆怎么变淡。寿命主要看类别——身份、底线记很久，某天发生的事几周就糊；改了之后新记忆按新值算，老记忆可以在下面按类别重算。",
        "items": [
            _f(
                "forgetting",
                "soft_floor",
                "淡出线（低于就不再主动提）",
                0.02,
                0.6,
                0.01,
            ),
            _f("forgetting", "hard_floor", "归档线（低于就归档）", 0.01, 0.3, 0.01),
            _f(
                "forgetting",
                "base_half_life.slow",
                "档位微调：慢忘基线（天）",
                1,
                365,
                1,
                "只在类别没设的时候兜底；现在寿命由下面的类别值决定",
            ),
            _f(
                "forgetting", "base_half_life.fast", "快忘：基线半衰期（天）", 1, 120, 1
            ),
            _f(
                "forgetting",
                "base_half_life.short",
                "短期：基线半衰期（天）",
                0.5,
                30,
                0.5,
            ),
            _f(
                "forgetting",
                "max_half_life",
                "半衰期上限（天）",
                30,
                3650,
                10,
                "被反复确认的记忆最多能撑到多少天",
            ),
            _f("forgetting", "strong_recall", "被重新确认时乘几倍", 1, 3, 0.05),
            _f("forgetting", "weak_recall", "被翻出来放进对话时乘几倍", 1, 1.5, 0.01),
            _f(
                "forgetting",
                "weak_cooldown_hours",
                "弱回顾冷却（小时）",
                1,
                72,
                1,
                "同一条记忆隔多久才再算一次被想起",
            ),
            _f("forgetting", "category_factor.关系", "类别加成：关系", 0.5, 3, 0.05),
            _f(
                "forgetting",
                "category_base.身份",
                "身份：基础半衰期（天）",
                1,
                3650,
                1,
                "这类事大概多少天忘一半；按人记这类东西的实际速度定的",
            ),
            _f("forgetting", "category_cap.身份", "身份：最长能撑多少天", 1, 3650, 1),
            _f(
                "forgetting",
                "category_base.底线",
                "底线：基础半衰期（天）",
                1,
                3650,
                1,
                "这类事大概多少天忘一半；按人记这类东西的实际速度定的",
            ),
            _f("forgetting", "category_cap.底线", "底线：最长能撑多少天", 1, 3650, 1),
            _f(
                "forgetting",
                "category_base.约定",
                "约定：基础半衰期（天）",
                1,
                3650,
                1,
                "这类事大概多少天忘一半；按人记这类东西的实际速度定的",
            ),
            _f("forgetting", "category_cap.约定", "约定：最长能撑多少天", 1, 3650, 1),
            _f(
                "forgetting",
                "category_base.关系",
                "关系：基础半衰期（天）",
                1,
                3650,
                1,
                "这类事大概多少天忘一半；按人记这类东西的实际速度定的",
            ),
            _f("forgetting", "category_cap.关系", "关系：最长能撑多少天", 1, 3650, 1),
            _f(
                "forgetting",
                "category_base.自我",
                "自我：基础半衰期（天）",
                1,
                3650,
                1,
                "这类事大概多少天忘一半；按人记这类东西的实际速度定的",
            ),
            _f("forgetting", "category_cap.自我", "自我：最长能撑多少天", 1, 3650, 1),
            _f(
                "forgetting",
                "category_base.习惯",
                "习惯：基础半衰期（天）",
                1,
                3650,
                1,
                "这类事大概多少天忘一半；按人记这类东西的实际速度定的",
            ),
            _f("forgetting", "category_cap.习惯", "习惯：最长能撑多少天", 1, 3650, 1),
            _f(
                "forgetting",
                "category_base.相处",
                "相处：基础半衰期（天）",
                1,
                3650,
                1,
                "这类事大概多少天忘一半；按人记这类东西的实际速度定的",
            ),
            _f("forgetting", "category_cap.相处", "相处：最长能撑多少天", 1, 3650, 1),
            _f(
                "forgetting",
                "category_base.疼爱",
                "疼爱：基础半衰期（天）",
                1,
                3650,
                1,
                "这类事大概多少天忘一半；按人记这类东西的实际速度定的",
            ),
            _f("forgetting", "category_cap.疼爱", "疼爱：最长能撑多少天", 1, 3650, 1),
            _f(
                "forgetting",
                "category_base.喜好",
                "喜好：基础半衰期（天）",
                1,
                3650,
                1,
                "这类事大概多少天忘一半；按人记这类东西的实际速度定的",
            ),
            _f("forgetting", "category_cap.喜好", "喜好：最长能撑多少天", 1, 3650, 1),
            _f(
                "forgetting",
                "category_base.事件",
                "事件：基础半衰期（天）",
                1,
                3650,
                1,
                "这类事大概多少天忘一半；按人记这类东西的实际速度定的",
            ),
            _f("forgetting", "category_cap.事件", "事件：最长能撑多少天", 1, 3650, 1),
            _f(
                "forgetting",
                "category_base.其他",
                "其他：基础半衰期（天）",
                1,
                3650,
                1,
                "这类事大概多少天忘一半；按人记这类东西的实际速度定的",
            ),
            _f("forgetting", "category_cap.其他", "其他：最长能撑多少天", 1, 3650, 1),
            _f("forgetting", "category_factor.底线", "类别加成：底线", 0.5, 3, 0.05),
            _f("forgetting", "category_factor.约定", "类别加成：约定", 0.5, 3, 0.05),
            _f("forgetting", "category_factor.自我", "类别加成：自我", 0.5, 3, 0.05),
            _f("forgetting", "category_factor.身份", "类别加成：身份", 0.5, 3, 0.05),
            _f("forgetting", "category_factor.习惯", "类别加成：习惯", 0.5, 3, 0.05),
            _f("forgetting", "category_factor.相处", "类别加成：相处", 0.5, 3, 0.05),
            _f("forgetting", "category_factor.疼爱", "类别加成：疼爱", 0.5, 3, 0.05),
        ],
    },
    {
        "key": "extract",
        "title": "记忆提取",
        "note": "从对话里抽记忆的节奏与后台任务。",
        "items": [
            _b("plugin", "auto_extract", "自动提取记忆"),
            _i("plugin", "extract_min_turns", "攒几轮提取一次", 1, 20),
            _i("plugin", "extract_idle_seconds", "空闲多久强制提取（秒）", 30, 3600),
            _b("plugin", "automatic_memory_processing", "自动整理重复与过期"),
            _i("plugin", "automatic_repair_daily_limit", "每天自动修复上限", 0, 24),
            _b("plugin", "dialogue_learning_enabled", "从对话里学相处方式"),
            _i("plugin", "dialogue_learning_daily_limit", "每天学习上限", 0, 24),
            _b("plugin", "source_ledger_enabled", "记录每条记忆的来源"),
        ],
    },
    {
        "key": "affect",
        "title": "情绪",
        "note": "七情怎么算、衰减多快、会不会影响说话；答应过的事多久内算兑现。",
        "items": [
            _e(
                "plugin",
                "affect_mode",
                "情绪模式",
                ["off", "shadow", "assist"],
                "assist 才会真的影响语气；shadow 只记录",
            ),
            _e(
                "plugin",
                "behavior_mode",
                "已确认调整的运行模式",
                ["off", "shadow", "assist"],
            ),
            _b("plugin", "experience_enabled", "记录相处经验"),
            _s(
                "plugin",
                "experience_persona_id",
                "相处理解身份覆盖（留空跟随当前人设）",
                allow_empty=True,
            ),
            _b("plugin", "contact_events_enabled", "记录互动事件"),
            _f("affect", "rate_scale", "情绪幅度（越大越容易被推动）", 0.1, 1.5, 0.05),
            _f("affect", "tau_joy", "喜：半衰期（分钟）", 1, 1440, 5),
            _f("affect", "tau_anger", "怒：半衰期（分钟）", 1, 1440, 5),
            _f("affect", "tau_sadness", "哀：半衰期（分钟）", 1, 2880, 5),
            _f("affect", "tau_fear", "惧：半衰期（分钟）", 1, 1440, 5),
            _f("affect", "tau_affection", "爱：半衰期（分钟）", 1, 2880, 10),
            _f("affect", "tau_aversion", "恶：半衰期（分钟）", 1, 1440, 5),
            _f("affect", "tau_desire", "欲：半衰期（分钟）", 1, 1440, 5),
            _f(
                "affect",
                "speak_up_at",
                "多重才允许她说出口",
                0,
                1,
                0.01,
                "按各维自己量程算；越低越容易说",
            ),
            _b(
                "affect_recall",
                "enabled",
                "心情会影响她先想起什么",
                "生气时更容易想起让她气的事，心里软时更容易想起暖的事；只调先后，不改内容",
            ),
            _f("affect_recall", "strength", "影响强度（1 = 默认）", 0, 2, 0.1),
            _f(
                "affect",
                "proactive_anger_gate",
                "火气到多少就不主动找你",
                0,
                1,
                0.05,
                "醒来那句、睡前那句不受这条限制",
            ),
        ],
    },
    {
        "key": "time",
        "title": "时间",
        "note": "她怎么知道“现在几点、上一轮隔了多久”。",
        "items": [
            _i(
                "plugin",
                "time_gap_hint_seconds",
                "长间隔提示阈值（秒）",
                60,
                604800,
                "隔多久算“隔了较长时间”。只影响措辞提醒，不影响能不能接旧话题；"
                "默认 7200 秒（两小时）。",
            ),
        ],
    },
    {
        "key": "group",
        "title": "群聊",
        "note": "她在群里什么时候接话、叫她什么算点名、群里的话记不记。",
        "items": [
            _e(
                "plugin",
                "group_reply_mode",
                "什么时候接话",
                ["mention", "ask", "smart", "understand"],
                "mention＝只认 @ 和名字（最安静）。"
                "ask＝问句也接（句末问号或含「吗/什么/怎么/为什么/哪/谁」）。"
                "smart＝问句，或者 5 分钟内刚接过话也接。"
                "understand＝理解后决定：把现场交给她，跟人设走，可能话多也可能话少。",
            ),
            _s(
                "plugin",
                "group_names",
                "叫她什么算点名，逗号隔开（留空只认 @）",
                "例：小芽,芽芽",
            ),
            _b(
                "plugin",
                "group_record_enabled",
                "记录群消息",
                "打开后记“谁在哪个群说了什么”，她才能分得清是谁说的。",
            ),
        ],
    },
    {
        "key": "reply",
        "title": "回复",
        "note": "一次回几条、要不要引用、多快回。",
        "items": [
            _e(
                "prompt",
                "persona",
                "人设给多少",
                ["full", "brief", "off"],
                "full＝整张卡；brief＝要点；off＝不给",
            ),
            _e("prompt", "affect", "心情给多少", ["full", "basic", "off"], ""),
            _e("prompt", "energy", "身体状态给多少", ["full", "basic", "off"], ""),
            _e("prompt", "rules", "相处要求给多少", ["full", "brief", "off"], ""),
            _b("prompt", "clean_emoji", "清掉 emoji"),
            _b("prompt", "clean_kaomoji", "清掉颜文字"),
            _b("reply", "reply_enabled", "文字回复总开关"),
            _b(
                "reply",
                "unified_speech",
                "统一说话层（所有最终说话者共用星芽规则）",
            ),
            _b(
                "reply",
                "unified_speech_agent",
                "AstrBot Agent 接收统一说话层",
                "关闭后 Agent 不接收星芽核心提示词和共享材料，星芽自己的回复不受影响。",
            ),
            _s(
                "reply",
                "unified_speech_exclude",
                "不接收统一说话层的插件 ID（逗号分隔，留空都不排除）",
                "按 AstrBot ProviderRequest 的插件 ID 匹配；普通 AstrBot Agent 可用上面的单独开关控制。",
            ),
            _b("reply", "group_reply_enabled", "群里也回（被 @ 或叫名字时）"),
            _i("reply", "max_bubbles_private", "私聊最多分几条", 1, 10),
            _i("reply", "max_bubbles_group", "群聊最多分几条", 1, 10),
            _i("reply", "group_context_lines", "群里给她看最近几句", 1, 30),
            _i("reply", "image_pool_keep", "记住你最近发过几张图", 1, 50),
            _f("reply", "quote_probability", "引用概率", 0, 1),
            _i("prompt", "history_turns", "普通回复带几轮上下文", 4, 60),
            _f(
                "reply",
                "private_quiet_seconds",
                "私聊连发合并等待（秒，0=立即回）",
                0,
                15,
                0.5,
                "0 关闭合并。开启后最长等 15 秒，首条起 15 秒内补发的纯文字，未发送且未执行工具时最多再合并一次。",
            ),
            _i("reply", "llm_timeout", "模型超时（秒）", 5, 120),
            _b("reply", "selftest_on_start", "启动时自检一次"),
        ],
    },
    {
        "key": "proactive",
        "title": "主动消息",
        "note": "她什么时候自己来找你。",
        "items": [
            _b("proactive", "enabled", "主动消息总开关"),
            _b(
                "plugin",
                "busy_pause_proactive",
                "忙的时候别主动找你",
                "你说了在忙，主动消息和追问一起停，到点自动恢复",
            ),
            _b("proactive", "send_enabled", "真的发出去（关掉只记录）"),
            _f(
                "proactive",
                "score_threshold",
                "分数阈值",
                0,
                100,
                1,
                "越高越少；35 约等于空闲两小时",
            ),
            _i("proactive", "cooldown_minutes", "两次之间至少隔（分钟）", 0, 720),
            _i("proactive", "idle_min_minutes", "至少多久没说话才考虑", 10, 1440),
            _i("proactive", "idle_max_hours", "最多参考多少小时不说话", 1, 720),
            _i("proactive", "unanswered_limit", "连续没回几次就停", 1, 20),
            _i("proactive", "daily_cap", "每天上限（0 = 不限）", 0, 100),
            _i("proactive", "per_session_cap", "单会话上限（0 = 不限）", 0, 100),
            _s(
                "proactive",
                "quiet_hours",
                "静音时段（留空跟随精力作息）",
                note="__QUIET_STATUS__",
                allow_empty=True,
            ),
            _s(
                "proactive",
                "active_hours",
                "仅在此时段活跃（留空不限）",
                allow_empty=True,
            ),
            _i("proactive", "min_affinity_stage", "最低好感档位", 0, 6),
            _i("proactive", "energy_min", "最低精力", 0, 100),
            _b("proactive", "respect_night", "夜间压低意愿"),
            _b("proactive", "promise_nudge", "有没兑现的事时提醒"),
            _b("proactive", "allow_group", "群里也主动说话"),
            _i("proactive", "tick_seconds", "多久检查一次（秒）", 30, 600),
            _i(
                "proactive",
                "wait_max_attempts",
                "没回时最多追问几次",
                1,
                10,
                "不含第一条主动消息",
            ),
            _i(
                "proactive",
                "wait_interval_seconds",
                "追问间隔（秒）",
                120,
                7200,
                "深夜会自动缩短到七成",
            ),
            _s(
                "proactive",
                "wait_targets",
                "追问对象（QQ 号，逗号分隔）",
                "留空则跟随主动消息白名单",
            ),
        ],
    },
    {
        "key": "abilities",
        "title": "空间与能力",
        "note": "发说说、逛空间、签名、戳一戳。",
        "items": [
            _b("abilities", "enabled", "能力层总开关"),
            _i("abilities", "min_gap_minutes", "两次动作至少隔（分钟）", 10, 720),
            _b("abilities", "qq_extra.qzone_auto_post", "自己发空间说说"),
            _b("abilities", "qq_extra.qzone_write_confirm", "发之前先问我"),
            _i(
                "abilities",
                "qq_extra.qzone_daily_min",
                "每日说说上限的下界",
                0,
                10,
                "系统在上下界之间选出当天最多能发几条。她可以一条也不发。",
            ),
            _i("abilities", "qq_extra.qzone_daily_max", "每日说说上限的上界", 0, 10),
            _f(
                "abilities",
                "qq_extra.qzone_post_chance",
                "到点后真发的概率",
                0,
                1,
                0.05,
            ),
            _b("abilities", "qq_extra.qzone_read_others", "允许读取别人空间"),
            _b("abilities", "qq_extra.qzone_feed_browse", "自动浏览空间"),
            _b("abilities", "qq_extra.qzone_allow_write", "允许空间写操作"),
            _b("abilities", "qq_extra.qzone_feed_like", "允许点赞"),
            _b("abilities", "qq_extra.qzone_feed_reply", "允许评论"),
            _b("abilities", "qq_extra.signature_auto_update", "自动改签名"),
            _i(
                "abilities",
                "qq_extra.signature_interval_hours",
                "自动改签名间隔（小时）",
                1,
                168,
                "到这个间隔就让她判断要不要更新。她可以保留原签名。更新可能显示在 QQ 空间动态里。",
            ),
            _b("abilities", "qq_extra.poke_enabled", "戳一戳会回应"),
            _b("abilities", "qq_extra.poke_antipoke", "被戳时反戳回去"),
            _b(
                "abilities",
                "qq_extra.poke_talk_when_no_antipoke",
                "没反戳时也说一句",
                "关掉后只有反戳成功才会说话。",
            ),
            _f("abilities", "qq_extra.poke_talk_probability", "被戳时说话的概率", 0, 1, 0.05),
            _f(
                "abilities",
                "qq_extra.poke_follow_probability",
                "别人互相戳时跟着戳的概率",
                0,
                1,
                0.05,
            ),
            _i("abilities", "qq_extra.poke_cooldown_seconds", "同一人连续戳的冷却（秒）", 0, 300),
            _b("abilities", "qq_extra.poke_notice_in_prompt", "回应时知道这是戳一戳"),
            _b("abilities", "qq_extra.profile_card_enabled", "看资料卡"),
        ],
    },
    {
        "key": "diary",
        "title": "日记",
        "note": "自动日记由星芽插件内部每天到点写；手动写是额外一篇，两者独立。",
        "items": [
            _b("diary", "enabled", "启用自动写日记"),
            _s("diary", "at", "每天写日记时间（HH:MM）", "例：23:30"),
            _i("diary", "max_material_chars", "日记素材字符上限", 1000, 100000),
            _b("plugin", "inject_diary", "兼容工具链路问起时带上日记"),
            _b("plugin", "diary_nudge", "到点提醒她写"),
        ],
    },
    {
        "key": "energy",
        "title": "精力",
        "note": "她这一天的体力。低了不容易主动找你，说话也会短。",
        "items": [
            _i(
                "energy",
                "curve_shift",
                "作息曲线整体平移（小时）",
                -6,
                6,
                "正数＝整体往后推。改不了就用作息卡。",
            ),
            _b("energy", "enabled", "启用精力系统"),
            _f("energy", "talk_cost", "每聊一句掉多少", 0, 5, 0.1),
            _f("energy", "recover_rate", "恢复速度", 0.01, 1, 0.01, "越大越快回到曲线"),
            _f("energy", "tired_below", "低于这个算累", 0, 100, 1),
            _f("energy", "sleepy_below", "低于这个算困", 0, 100, 1),
            _f("energy", "clear_above", "高于这个算精神", 0, 100, 1),
            _b("energy", "sleep_zero", "睡觉时精力强制归零（关掉就只按曲线走）"),
            _f(
                "rhythm",
                "wake_on_message_hours",
                "睡满几小时就算她醒了",
                0,
                12,
                0.5,
                "你熬夜到六点她也跟着睡；睡满这个时间，你一说话她就醒，不再硬等钟点",
            ),
            _f(
                "rhythm",
                "wake_residual_silence",
                "醒后仍不接话的概率",
                0,
                0.5,
                0.01,
                "0 = 一定回；0.1 = 十次里大概一次还在迷糊，过一会儿再回",
            ),
            _f("rhythm", "p_silent_soon", "刚睡下时不理你的概率", 0, 1, 0.05),
            _f("rhythm", "p_silent_mid", "睡中间不理你的概率", 0, 1, 0.05),
            _f("rhythm", "p_silent_near", "快起床时不理你的概率", 0, 1, 0.05),
            _f("rhythm", "p_silent_decay", "连着不理时概率打几折", 0.1, 1, 0.05),
            _i("rhythm", "silent_max_streak", "最多连几次不理，超过必回", 0, 10),
            _f("rhythm", "p_silent_floor", "概率下限（再低也不低于这个）", 0, 1, 0.01),
            _f("rhythm", "p_silent_cap", "概率上限", 0, 1, 0.05),
        ],
    },
    {
        "key": "web",
        "title": "上网与自理",
        "note": "她能不能自己上网查东西；她一个人待着时多久做一次自己的事。",
        "items": [
            _i("websearch", "timeout", "搜索超时（秒）", 3, 60),
            _b("study", "enabled", "允许她自学"),
            _i("study", "min_gap_minutes", "自学两次至少隔多久（分钟）", 5, 240),
            _i("study", "min_energy", "精力低于这个值就不自学", 0, 100),
            _b("websearch", "enabled", "允许联网查询"),
            _i("websearch", "daily_limit", "每天最多查几次", 1, 1000),
            _i("websearch", "count", "每次取几条结果", 1, 10),
            _b("study", "enabled", "允许她自己找事做"),
            _i("study", "min_gap_minutes", "两次之间至少隔几分钟", 5, 240),
            _i("study", "min_energy", "精力低于这个就不做事", 0, 100),
            _b("idle_study", "enabled", "她自己决定要看点东西时，真的去看"),
            _i("idle_study", "max_per_day", "每天最多自己看几次", 0, 10),
            _i("idle_study", "min_gap_minutes", "两次之间至少隔几分钟", 30, 720),
            _i("idle_study", "min_energy", "精力低于这个就不看", 0, 100),
            _i(
                "idle_study",
                "quiet_after_message_minutes",
                "你刚说完话多少分钟内不自己去玩",
                0,
                120,
            ),
        ],
    },
    {
        "key": "panel",
        "title": "面板",
        "note": "自带面板：本机怎么打开、要不要允许别人访问、要不要密码。",
        "items": [
            _b(
                "plugin",
                "panel_lan",
                "允许局域网访问面板",
                "打开后同网络的手机/电脑也能打开面板；改完要重启面板才生效。"
                "默认只允许本机访问。",
            ),
            _b(
                "plugin",
                "panel_enabled",
                "插件启动时顺带运行面板",
                "关掉后插件不再自己起面板，需要你手动运行。",
            ),
            _i(
                "plugin",
                "panel_port",
                "面板端口",
                1024,
                65535,
                note="默认 3220；改完要重启 AstrBot 才生效。",
            ),
            _s(
                "plugin",
                "panel_password",
                "面板密码",
                note="留空＝只允许本机打开面板。设了密码，别人用网址访问要先输密码。",
                allow_empty=True,
            ),
            _s(
                "plugin",
                "panel_public_url",
                "面板对外地址",
                note="填了会显示在「面板地址」里，比如 https://你的域名 或 http://公网IP:3220。",
                allow_empty=True,
            ),
        ],
    },
    {
        "key": "rhythm",
        "title": "她的作息",
        "note": "醒来睡前要不要说一声；睡着时要不要偶尔装没听见；很久没动静她会不会来问你。",
        "items": [
            _b("rhythm", "wake_greeting_enabled", "醒来主动说一句"),
            _b("rhythm", "sleep_greeting_enabled", "睡前主动说一句"),
            _i(
                "rhythm",
                "sleep_notice_minutes",
                "睡前提前几分钟说",
                5,
                120,
            ),
            _i(
                "rhythm",
                "greeting_jitter_minutes",
                "睡前那句前后浮动（分钟）",
                0,
                45,
                "每天在这个范围内随机挪，别像定点闹钟；0 = 固定不动",
            ),
            _i(
                "rhythm",
                "wake_greeting_jitter_minutes",
                "醒来那句往后浮动（分钟）",
                0,
                45,
                "醒来后过几分才开口，每天不一样；0 = 一醒就说",
            ),
            _b("rhythm", "sleep_silence_enabled", "睡着时可能不回消息"),
            _b("rhythm", "poke_enabled", "很久没动静时来问一句"),
            _i("rhythm", "poke_after_hours", "多久没动静才来问（小时）", 1, 72),
            _i("rhythm", "poke_min_gap_minutes", "两次来问至少隔几分钟", 10, 1440),
        ],
    },
    {
        "key": "budget",
        "title": "后台用量",
        "note": "抽记忆、学相处、修记忆都花 token，这里是闸门。",
        "items": [
            _b("plugin", "budget_enabled", "启用用量限制"),
            _i("plugin", "budget_daily_tokens", "每天 token 上限", 0, 10000000),
            _i("plugin", "budget_daily_calls", "每天调用次数上限", 0, 1000),
            _i("plugin", "budget_extract_calls", "提取可用次数", 0, 1000),
            _i("plugin", "budget_learning_calls", "学习可用次数", 0, 1000),
            _i("plugin", "budget_repair_calls", "修复可用次数", 0, 1000),
            _i("plugin", "budget_story_calls", "故事可用次数", 0, 1000),
            _s("plugin", "bot_id", "机器人 QQ 账号", allow_empty=True),
            _s("plugin", "background_provider_id", "后台文本模型", allow_empty=True),
            _b("plugin", "diag_enabled", "记录诊断信息"),
        ],
    },
    {
        "key": "profile",
        "title": "画像",
        "note": "她多熟一个人：主人直接满档，其他人按「记忆条数 + 相处天数」往上爬。",
        "items": [
            _b(
                "plugin",
                "owner_always_close",
                "主人直接算满熟悉度",
                "关掉后主人也按下面的条数爬。主人默认按已最熟悉处理。",
            ),
            _i("plugin", "fam_total_1", "1 级：至少几条记忆", 0, 100000),
            _i("plugin", "fam_days_1", "1 级：至少相处几天", 0, 3650),
            _i("plugin", "fam_total_2", "2 级：至少几条记忆", 0, 100000),
            _i("plugin", "fam_days_2", "2 级：至少相处几天", 0, 3650),
            _i("plugin", "fam_total_3", "3 级：至少几条记忆", 0, 100000),
            _i("plugin", "fam_days_3", "3 级：至少相处几天", 0, 3650),
            _i("plugin", "fam_total_4", "4 级：至少几条记忆", 0, 100000),
            _i("plugin", "fam_days_4", "4 级：至少相处几天", 0, 3650),
            _i("plugin", "fam_total_5", "5 级：至少几条记忆", 0, 100000),
            _i("plugin", "fam_days_5", "5 级：至少相处几天", 0, 3650),
        ],
    },
]


def _dig_get(data, path):
    node = data
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def _dig_set(data, path, value):
    keys = path.split(".")
    node = data
    for key in keys[:-1]:
        nxt = node.get(key)
        if not isinstance(nxt, dict):
            nxt = {}
            node[key] = nxt
        node = nxt
    node[keys[-1]] = value


def _load_settings():
    out = {}
    for key, path in SETTINGS_FILES.items():
        try:
            with open(path, encoding="utf-8-sig") as fh:
                out[key] = json.load(fh)
        except (OSError, ValueError):
            out[key] = {}
    from reply.config import DEFAULTS as reply_defaults
    from proactive.config import LIVE_DEFAULTS as proactive_defaults
    from energy.model import DEFAULTS as energy_defaults

    for key, defaults in [
        ("reply", reply_defaults),
        ("proactive", proactive_defaults),
        ("energy", energy_defaults),
    ]:
        out[key] = {**defaults, **out[key]}
    schema = _read_json(os.path.join(PLUGIN_DIR, "_conf_schema.json"), {})
    defaults = {
        k: v["default"]
        for k, v in schema.items()
        if isinstance(v, dict) and "default" in v
    }
    out["plugin"] = {**defaults, **out["plugin"]}
    from reply import prompt_profile

    out["prompt"] = prompt_profile.config()
    # 遗忘配置以模块那份为准：它会用默认值补齐后来新增的参数项，
    # 否则老配置文件里没有的新项，在设置页上是空格子。
    try:
        import forgetting as _fg

        out["forgetting"] = _fg.config()
    except Exception:
        pass
    import importlib

    for key, module_name, attribute in [
        ("abilities", "abilities.runtime", "DEFAULTS"),
        ("websearch", "websearch", "DEFAULTS"),
        ("study", "self_study", "DEFAULTS"),
        ("idle_study", "idle_study", "DEFAULTS"),
        ("rhythm", "sleep_cycle", "DEFAULTS"),
        ("affect", "affect_cfg", "DEFAULTS"),
        ("voice", "reply.voice", "DEFAULT_THRESHOLDS"),
    ]:
        if module_name == "abilities.runtime":
            import importlib.util

            spec = importlib.util.spec_from_file_location(
                "_nebula_abilities_defaults", Path(PLUGIN_DIR) / "abilities/runtime.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        else:
            module = importlib.import_module(module_name)
        defaults = getattr(module, attribute)
        current = out.get(key) or {}
        merged = {**defaults, **current}
        for name, value in defaults.items():
            if isinstance(value, dict):
                merged[name] = {**value, **(current.get(name) or {})}
        out[key] = merged
    out["commitments"] = {"settle_window_hours": 6, **out.get("commitments", {})}
    out["dedupe"] = {"enabled": True, "threshold": 0.90, **out.get("dedupe", {})}
    out["category_guard"] = {"enabled": True, **out.get("category_guard", {})}
    out["affect_recall"] = {
        "enabled": True,
        "strength": 1.0,
        **out.get("affect_recall", {}),
    }
    out["diary"] = {
        "enabled": True,
        "at": "23:30",
        "max_material_chars": 60000,
        **out.get("diary", {}),
    }
    out["group"] = {**out["plugin"], **out.get("group", {})}
    return out


class SettingsSave(BaseModel):
    values: list[dict]


@app.get("/api/capabilities")
def capability_map():
    return {
        "chat": [
            "look_up",
            "xiaop_draw_image",
            "xiaop_list_references",
            "speak_aloud",
            "mark_busy",
            "send_meme",
            "save_meme",
            "meme_check",
        ],
        "background": [
            "memory_extract",
            "dialogue_learning",
            "proactive",
            "signature",
            "qzone",
        ],
        "panel": [
            "memory_review",
            "memory_lock",
            "persona_switch",
            "diary_write",
            "avatar_configuration",
        ],
    }


@app.get("/api/settings")
def settings_get():
    data = _load_settings()
    data["plugin"] = _sharing.panel_config(data.get("plugin") or {})
    # 动态说明在这里生成——settings_get 不走 _setting_specs，
    # 所以占位必须在本函数替换，且每次请求重新算，不缓存。
    status = ""
    if any(
        it.get("note") == "__QUIET_STATUS__"
        for cat in SETTINGS_CATEGORIES
        for it in cat["items"]
    ):
        status = _quiet_status_note()
    out = []
    for cat in SETTINGS_CATEGORIES:
        items = []
        for item in cat["items"]:
            value = _dig_get(data.get(item["file"], {}), item["path"])
            shown = dict(item)
            if shown.get("note") == "__QUIET_STATUS__":
                shown["note"] = status
            if item["path"] == "background_provider_id":
                shown["type"] = "enum"
                shown["options"] = [{"value": "", "label": "跟随当前对话模型"}]
                try:
                    from model_source import config_path

                    providers = json.loads(
                        config_path().read_text(encoding="utf-8-sig")
                    ).get("provider", [])
                    shown["options"] += [
                        {"value": str(p["id"]), "label": str(p.get("name") or p["id"])}
                        for p in providers
                        if p.get("provider_source_id") and p.get("model")
                    ]
                except (OSError, ValueError, KeyError):
                    pass
            items.append({**shown, "value": value})
        out.append({**cat, "items": items})
    from web_runtime import settings_ack

    effect = {
        "plugin": "运行插件约2秒读取，已发出的请求沿用发起时参数",
        "reply": "下一条回复读取；启动自检在下一次启动执行",
        "proactive": "下一次主动检查读取，不会因保存而强制发消息",
        "abilities": "权限约2秒读取，自动动作仍按调度间隔运行",
        "energy": "下一次体力更新或回复读取，当前数值在精力页调整",
        "prompt": "下一条普通回复读取，与聊天偏好共用一份配置",
        "forgetting": "下次衰减计算读取，不自动重算既有半衰期",
        "diary": "下一次日记任务读取，不会因保存而额外生成",
    }
    for cat in out:
        if cat["key"] == "coexistence":
            continue
        for item in cat["items"]:
            item["note"] = " · ".join(
                filter(None, [item.get("note"), effect.get(item["file"])])
            )
    runtime = settings_ack(PLUGIN_CONF, PLUGIN_DATA)
    if runtime["matched"]:
        ack = _read_json(os.path.join(PLUGIN_DATA, "settings_runtime.json"), {})
        runtime["sharing"] = ack.get("coexist_providers", {})
    plugin = data.get("plugin", {})
    warnings = {}
    if not _co.mood_enabled({**plugin, "coexist_mode": "完整模式"}):
        warnings["mood"] = "情绪总开关已关闭"
    if not data.get("energy", {}).get("enabled", True):
        warnings["energy"] = "精力总开关已关闭"
        warnings["sleep_mode"] = "作息需要启用精力服务"
    if not plugin.get("auto_extract", True):
        warnings["record"] = "记忆自动提取已关闭"
    if not data.get("reply", {}).get("group_reply_enabled"):
        warnings["group"] = "群聊回复未开启"
    if not all(data.get("proactive", {}).get(k) for k in ("enabled", "send_enabled")):
        warnings["proactive"] = "主动消息或实际发送未开启"
    if _tts_provider_label() in ("未配置", "读不到 AstrBot 配置"):
        warnings["voice"] = "未检测到默认语音服务，请检查会话配置"
    if not plugin.get("experience_enabled", True) or not plugin.get("dialogue_learning_enabled", True):
        warnings["learning_mode"] = "需开启经验与对话学习"
    runtime["combination"] = {"warnings": warnings, "enabled": bool(plugin.get("enabled", True)),
                              "reply": bool(data.get("reply", {}).get("reply_enabled"))}
    return {"categories": out, "runtime": runtime}


def _quiet_status_note() -> str:
    """把当前静音的实际模式、时段和依据拼成一句，显示在设置项下面。"""
    try:
        import sys as _sys

        if PLUGIN_DIR not in _sys.path:
            _sys.path.insert(0, PLUGIN_DIR)
        from proactive.quiet import describe as _describe

        cfg = _load_settings().get("proactive") or {}
        info = _describe(cfg.get("quiet_hours") or "")
        mode = "手动" if info.get("source") == "manual" else "自动"
        # 这句以前算了却没用上：面板只说"是什么时段"，不说"现在到底静不静"。
        now = "现在静音中" if info.get("active_now") else "现在不在静音"
        return "%s｜%s｜%s｜%s" % (
            mode,
            info.get("spec") or "-",
            info.get("reason") or "",
            now,
        )
    except Exception:
        return ""


def _setting_specs():
    """file::path → 这一项的声明（类型、上下限），用来挡住非法值。"""
    out = {}
    for cat in SETTINGS_CATEGORIES:
        for item in cat["items"]:
            if item.get("note") == "__QUIET_STATUS__":
                item = dict(item)
                item["note"] = _quiet_status_note()
            out[f"{item['file']}::{item['path']}"] = item
    return out


def _clean_value(item, value):
    """把提交上来的值收敛成合法值；判不了就返回 (None, 原因) 拒绝写入。

    空输入框会被前端读成 0，直接写进去会变成「加成 0」这种致命值。
    """
    import math

    if not item:
        return None, "未开放的设置项"
    if item.get("path", "").startswith("coexist_policy_"):
        return (value, "") if _sharing.valid_policy(value) else (None, "无效的分工设置")
    kind = item.get("type")
    if kind == "enum":
        return (value, "") if value in item.get("options", []) else (None, "无效选项")
    if kind == "str":
        if not isinstance(value, str):
            return None, "需要文本"
        if not value.strip() and not item.get("allow_empty"):
            return None, "空值"
        return value.strip(), ""
    if kind == "bool":
        if isinstance(value, bool):
            return value, ""
        if isinstance(value, str) and value.lower() in ("true", "1", "yes"):
            return True, ""
        if isinstance(value, str) and value.lower() in ("false", "0", "no", ""):
            return False, ""
        return None, "不是开关值"
    # 有些字段「空」是有意义的值（例如 quiet_hours 留空 = 跟随精力作息），
    # 只有显式声明 allow_empty 的才放行，其他字段的空值保护不动。
    if value is None or (isinstance(value, str) and not value.strip()):
        if (item or {}).get("allow_empty") and isinstance(value, str):
            return "", ""
        return None, "空值"
    if isinstance(value, bool):
        return None, "需要数字"
    try:
        number = float(value)
    except (TypeError, ValueError):
        if kind == "str":
            return str(value), ""
        return None, "不是数字"
    if not math.isfinite(number):
        return None, "需要有限数字"
    if kind == "int":
        if not number.is_integer():
            return None, "需要整数"
        number = int(number)
    lo, hi = (item or {}).get("min"), (item or {}).get("max")
    if lo is not None and number < lo:
        return None, f"低于下限 {lo}"
    if hi is not None and number > hi:
        return None, f"高于上限 {hi}"
    return number, ""


def _write_settings_atomic(path, data):
    import tempfile

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=target.parent,
        prefix=target.name,
        suffix=".tmp",
        delete=False,
    ) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        name = f.name
    try:
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)


import threading

_settings_lock = threading.Lock()


@app.post("/api/settings")
def settings_save(body: SettingsSave):
    with _settings_lock:
        return _save_settings(body)


def _save_settings(body: SettingsSave):
    import copy

    data = copy.deepcopy(_load_settings())
    original = copy.deepcopy(data)
    specs = _setting_specs()
    touched = set()
    changed = 0
    accepted = []
    rejected = []
    for entry in body.values:
        file_key = str(entry.get("file") or "")
        path = str(entry.get("path") or "")
        if file_key not in SETTINGS_FILES or not path:
            rejected.append(f"{file_key}::{path}: 未开放的设置项")
            continue
        spec = specs.get(f"{file_key}::{path}")
        value, reason = _clean_value(spec, entry.get("value"))
        if value is None:
            rejected.append(f"{path}: {reason}")
            continue
        # 静音时段：非法格式必须拒绝，不能存成全天静音
        if (
            path in ("quiet_hours", "active_hours")
            and isinstance(value, str)
            and value.strip()
        ):
            try:
                import sys as _sys

                _sys.path.insert(0, PLUGIN_DIR)
                from proactive.quiet import is_valid_spec as _valid

                if not _valid(value):
                    rejected.append(f"{path}: 时间格式不对，应写成 23:00-07:00")
                    continue
            except (ImportError, ValueError, TypeError):
                rejected.append(f"{path}: 时间校验不可用")
                continue
        if (file_key == "plugin" and path.startswith(("coexist_", "final_speaker_"))
                and _co.external(data.get("plugin", {}))):
            data["plugin"] = _sharing.panel_config(data["plugin"])
            touched.add("plugin")
        accepted.append(f"{file_key}::{path}")
        if _dig_get(data.get(file_key, {}), path) == value:
            continue
        _dig_set(data.setdefault(file_key, {}), path, value)
        touched.add(file_key)
        changed += 1
    checks = {
        "energy": lambda d: (
            float(d["sleepy_below"]) < float(d["tired_below"]) < float(d["clear_above"])
        ),
        "forgetting": lambda d: float(d["hard_floor"]) < float(d["soft_floor"]),
        "abilities": lambda d: (
            int(d.get("qq_extra", {}).get("qzone_daily_min", 0))
            <= int(d.get("qq_extra", {}).get("qzone_daily_max", 10))
        ),
    }
    for file_key in list(touched):
        try:
            valid = file_key not in checks or checks[file_key](data[file_key])
        except (ValueError, TypeError, KeyError):
            valid = False
        if not valid:
            touched.remove(file_key)
            accepted = [key for key in accepted if not key.startswith(file_key + "::")]
            rejected.append(file_key + ": 阈值顺序或上下限矛盾，该栏目未保存")
    changed = sum(
        1
        for key in set(accepted)
        for file_key, path in [key.split("::", 1)]
        if file_key in touched
        and _dig_get(original.get(file_key, {}), path) != _dig_get(data[file_key], path)
    )
    for file_key in touched:
        _write_settings_atomic(SETTINGS_FILES[file_key], data[file_key])
    # 每次真的改了值都留一条流水。之前"设置对不上"只能靠猜——没日志，
    # 分不清是页面没刷新、还是值被别的脚本覆盖了。
    try:
        _changes = []
        seen = set()
        for entry in body.values:
            file_key = str(entry.get("file") or "")
            path = str(entry.get("path") or "")
            tag = f"{file_key}::{path}"
            if tag in seen or tag not in accepted or file_key not in touched:
                continue
            seen.add(tag)
            old = _dig_get(original.get(file_key, {}), path)
            new = _dig_get(data.get(file_key, {}), path)
            if old != new:
                _changes.append(
                    {"file": file_key, "path": path, "old": old, "new": new}
                )
        if _changes:
            import datetime as _dt

            _log_path = os.path.join(PLUGIN_DATA, "settings_change.jsonl")
            with open(_log_path, "a", encoding="utf-8") as _fh:
                for _c in _changes:
                    _c["at"] = _dt.datetime.now().isoformat(timespec="seconds")
                    _c["source"] = "web"
                    _fh.write(json.dumps(_c, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return {
        "ok": True,
        "changed": changed,
        "rejected": rejected,
        "accepted": accepted,
        "effect": "设置已保存，运行模块将于下一次回复或调度读取。",
    }


# ── 记忆星图（拾光 3.0 模板 + 实时数据）──────────────────────
STARMAP_TPL = os.path.join(os.path.dirname(__file__), "web", "starmap.html")

# 我们的类别 → 星图的配色分类
_STARMAP_CAT = {
    "身份": "stable_profile",
    "底线": "stable_profile",
    "约定": "stable_profile",
    "关系": "emotion",
    "疼爱": "emotion",
    "自我": "emotion",
    "相处": "other",
    "习惯": "other",
    "喜好": "other",
    "事件": "event",
    "其他": "event",
}


def _starmap_payload():
    """把可用记忆整理成星图要的结构。

    重要度混合了「原有重要度」和「现在还记得多少」，
    快忘掉的星会因此变暗、沉到盘面下方。
    """
    from forgetting import detail as _fdetail
    from memory_store import KIND_MAP

    con = store._conn()
    out = []
    try:
        rows = con.execute(
            "SELECT id,text,category,importance,created_at FROM memories "
            "WHERE status='active' ORDER BY id"
        ).fetchall()
        for r in rows:
            if not store.injectable(r["id"]):
                continue
            info = None
            try:
                info = _fdetail(con, r["id"])
            except Exception:
                info = None
            rate = (info or {}).get("retention")
            current = store.get(r["id"]) or {}
            imp = float(current.get("effective_importance", r["importance"]) or 0.5)
            if rate is not None:
                imp = imp * 0.7 + float(rate) * 0.3
            stamp = str(r["created_at"] or "")
            if len(stamp) == 16:
                stamp = stamp.replace(" ", "T") + ":00"
            evaluation = store.eval_of(r["id"]) or {}
            locked = evaluation.get("retention") == "core" or (
                not evaluation and current.get("protected")
            )
            kind = KIND_MAP.get(r["category"], "fact")
            out.append(
                {
                    "id": str(r["id"]),
                    "text": r["text"],
                    "imp": round(max(0.0, min(1.0, imp)), 3),
                    "rate": None if rate is None else round(float(rate), 4),
                    "at": stamp,
                    "cat": kind,
                    "tags": [r["category"] or "其他"],
                    "related": [],
                    "key": r["category"] or "",
                    "locked": locked,
                }
            )
    finally:
        con.close()
    import hashlib

    signature = hashlib.sha256(
        json.dumps(out, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    try:
        import sys as _sys

        if PLUGIN_DIR not in _sys.path:
            _sys.path.insert(0, PLUGIN_DIR)

        from identity_who import owner_label as _ol, persona_name as _pn

        _self, _user = _pn() or "我", _ol() or "他"
    except Exception:
        _self, _user = "我", "他"
    return {"self": _self, "user": _user, "memories": out, "signature": signature}


@app.get("/api/starmap")
def starmap_data():
    return _starmap_payload()


@app.get("/starmap")
def starmap_page():
    """每次打开都重新读库，记忆一变星图就跟着变。"""
    try:
        with open(STARMAP_TPL, encoding="utf-8") as fh:
            tpl = fh.read()
    except OSError:
        raise HTTPException(500, "星图模板缺失")
    payload = json.dumps(_starmap_payload(), ensure_ascii=False)
    payload = payload.replace("</", "<\\/")
    html = tpl.replace("/*__DATA__*/ null", payload)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


SETTINGS_WEB = os.path.join(os.path.dirname(__file__), "web", "settings.html")


@app.get("/settings")
def settings_page():
    return FileResponse(SETTINGS_WEB, headers={"Cache-Control": "no-store"})


def _energy_state():
    try:
        import energy as energy_mod

        state = energy_mod.read()
        return {
            "ok": True,
            "value": round(float(state["value"]), 1),
            "mode": state["mode"],
            "label": energy_mod.MODE_LABEL.get(state["mode"], "还好"),
            "updated_at": datetime.datetime.fromtimestamp(
                float(state["updated_at"])
            ).strftime("%H:%M:%S"),
            "hint": energy_mod.hint_text(state["value"]),
            "target": round(energy_mod.target_at(), 1),
            "talk_cost": energy_mod.config().get("talk_cost", 0.2),
            "last_talk": (
                datetime.datetime.fromtimestamp(float(state["last_talk_at"])).strftime(
                    "%m-%d %H:%M"
                )
                if state.get("last_talk_at")
                else "—"
            ),
            "curve": energy_mod.curve_points(),
            "schedule": energy_mod.schedule_of(),
            "editable": energy_mod.curve_of(),
        }
    except Exception as exc:
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}


class EnergySet(BaseModel):
    value: float


@app.get("/api/energy")
def energy_state():
    return _energy_state()


@app.post("/api/energy/set")
def energy_set(body: EnergySet):
    try:
        import energy as energy_mod

        value = max(0.0, min(100.0, float(body.value)))
        now = datetime.datetime.now().timestamp()
        state = energy_mod.read()
        energy_mod.write(value, now, state["last_talk_at"])
        return _energy_state()
    except Exception as exc:
        raise HTTPException(500, str(exc))


ENERGY_WEB = os.path.join(os.path.dirname(__file__), "web", "energy.html")


@app.get("/energy")
def energy_page():
    return FileResponse(ENERGY_WEB, headers={"Cache-Control": "no-store"})


# ---- 自检：查"写了但没生效"的功能 ----

SELFCHECK_WEB = os.path.join(os.path.dirname(__file__), "web", "selfcheck.html")


def _diagnostics():
    import importlib.util
    spec=importlib.util.spec_from_file_location("xiaop_selfcheck",os.path.join(PLUGIN_DIR,"selfcheck.py"))
    if spec is None or spec.loader is None:
        raise ImportError("selfcheck_not_found")
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@app.post("/api/selfcheck/repair")
def repair_selfcheck(request: Request, payload: dict):
    local = bool(request.client and request.client.host in ("127.0.0.1","::1"))
    if (not local or request.url.hostname not in ("127.0.0.1","localhost","::1")
            or not request.headers.get("content-type","").startswith("application/json")):
        raise HTTPException(403,"请在本机星芽面板中操作")
    import novira_health
    try:
        return novira_health.run_repair(_diagnostics(),payload.get("action"),payload.get("confirm"))
    except (ValueError,TypeError):
        raise HTTPException(400,"请核对操作并确认")
    except Exception:
        return {"ok":False,"reason":"操作未完成，请重新检查并查看诊断报告。"}


_selfcheck_lock = threading.Lock()
_selfcheck_cache = {"at": 0.0, "report": None, "running": False}


@app.get("/api/selfcheck")
def api_selfcheck():
    now = time.time()
    if _selfcheck_cache.get("report") is not None and now - _selfcheck_cache.get("at", 0) < 20:
        return {"ok": True, **_selfcheck_cache["report"], "cached": True}
    if not _selfcheck_lock.acquire(blocking=False):
        cached = _selfcheck_cache.get("report")
        if cached is not None:
            return {"ok": True, **cached, "cached": True, "running": True}
        return {"ok": False, "reason": "自检正在进行，请稍候", "running": True}
    try:
        _selfcheck_cache["running"] = True
        report = _diagnostics().run()
        _selfcheck_cache.update(at=time.time(), report=report, running=False)
        return {"ok": True, **report}
    except Exception as exc:  # noqa: BLE001 - 页面要有话说，不能 500
        _selfcheck_cache["running"] = False
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    finally:
        _selfcheck_cache["running"] = False
        _selfcheck_lock.release()


# ---- 表达习惯（她学到的 → 候选 → 人工采纳） ----


@app.get("/api/interests")
def api_interests():
    """她自己惦记着要看的东西。"""
    try:
        import sys as _sys

        if PLUGIN_DIR not in _sys.path:
            _sys.path.insert(0, PLUGIN_DIR)
        from interests import open_topics

        rows = open_topics(DB, 30)
        import time as _time

        now = _time.time()
        today = _time.strftime("%Y-%m-%d", _time.localtime(now))
        return {
            "ok": True,
            "interests": [
                {
                    "topic": r.get("topic"),
                    "note": r.get("note"),
                    "weight": r.get("weight"),
                    "at": r.get("at"),
                    "last_at": r.get("last_at"),
                    # 今天「又看过」也算今天的痕迹（以前只认第一次记下那天，
                    # 所以复习旧话题在页面上完全看不见）
                    "is_new": bool(r.get("last_at") or r.get("at"))
                    and _time.strftime(
                        "%Y-%m-%d",
                        _time.localtime(float(r.get("last_at") or r.get("at"))),
                    )
                    == today,
                }
                for r in rows
            ],
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}", "interests": []}


@app.post("/api/interests/remove")
def api_interests_remove(payload: dict):
    """不让她再翻这个（软删除，权重压到负，她自己的记录仍留着）。"""
    try:
        import sys as _sys

        if PLUGIN_DIR not in _sys.path:
            _sys.path.insert(0, PLUGIN_DIR)
        import sqlite3
        from contextlib import closing

        topic = str(payload.get("topic") or "").strip()
        if not topic:
            raise HTTPException(400, "缺少 topic")
        with closing(sqlite3.connect(DB)) as con, con:
            con.execute(
                "UPDATE interests SET status='dropped', weight=-1 WHERE topic=?",
                (topic,),
            )
        return {"ok": True, "topic": topic}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}


LESSONS_WEB = os.path.join(os.path.dirname(__file__), "web", "lessons.html")


@app.get("/api/lessons")
def api_lessons():
    try:
        from expression_lessons import active, pending

        return {
            "ok": True,
            "pending": pending(DB),
            "active": active(DB),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "reason": f"{type(exc).__name__}: {exc}",
            "pending": [],
            "active": [],
        }


@app.post("/api/lessons/approve")
def api_lessons_approve(payload: dict):
    from expression_lessons import approve

    lesson_id = int(payload.get("id") or 0)
    if lesson_id <= 0:
        raise HTTPException(400, "缺少 id")
    approve(DB, lesson_id)
    return {"ok": True}


@app.post("/api/lessons/reject")
def api_lessons_reject(payload: dict):
    from expression_lessons import reject

    lesson_id = int(payload.get("id") or 0)
    if lesson_id <= 0:
        raise HTTPException(400, "缺少 id")
    reject(DB, lesson_id)
    return {"ok": True}


@app.get("/lessons")
def lessons_page():
    return FileResponse(LESSONS_WEB, headers={"Cache-Control": "no-store"})


@app.get("/selfcheck")
def selfcheck_page():
    return FileResponse(SELFCHECK_WEB, headers={"Cache-Control": "no-store"})


class EnergyCurve(BaseModel):
    points: list[float]


@app.post("/api/energy/curve")
def energy_curve(body: EnergyCurve):
    try:
        import energy as energy_mod

        if len(body.points) != 24:
            raise HTTPException(400, "曲线必须是 24 个点")
        energy_mod.set_curve(body.points)
        return _energy_state()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, str(exc))


class EnergySchedule(BaseModel):
    mode: str = "custom"
    wake: int = 8
    sleep: int = 23
    nap_start: int = 13
    nap_len: int = 1


@app.get("/api/energy/schedule")
def energy_schedule_get():
    try:
        import energy as energy_mod

        return {
            "ok": True,
            "schedule": energy_mod.schedule_of(),
            "presets": energy_mod.SCHEDULE_PRESETS,
        }
    except Exception as exc:
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}


@app.post("/api/energy/schedule")
def energy_schedule_set(body: EnergySchedule):
    try:
        import energy as energy_mod

        result = energy_mod.apply_schedule(
            {
                "wake": int(body.wake) % 24,
                "sleep": int(body.sleep) % 24,
                "nap_start": int(body.nap_start) % 24,
                "nap_len": max(0, min(4, int(body.nap_len))),
            },
            body.mode or "custom",
        )
        state = _energy_state()
        state["schedule"] = result["schedule"]
        return state
    except Exception as exc:
        raise HTTPException(500, str(exc))


def _prompt_profile(preview=None):
    """按真实数据算，不用拍脑袋的常数。"""
    from reply import prompt_profile as pp
    from reply import shadow

    cfg = dict(preview or pp.config())
    routing = _read_json(PLUGIN_CONF, {})
    if _sharing.needs_view(routing):
        from web_runtime import settings_ack
        if settings_ack(PLUGIN_CONF, PLUGIN_DATA).get("matched"):
            view = _read_json(os.path.join(PLUGIN_DATA, "settings_runtime.json"), {}).get("coexist_providers")
            if view:
                routing = _sharing.apply_view(routing, view)
    off = _co.disabled(routing)
    persona_len = len(pp.trim_persona(shadow.persona_text(), cfg["persona"]))
    rules_len = len(pp.rules_block(cfg["rules"], shadow.persona_text()[:1500]))
    from reply.speech_choice import INSTRUCTION
    rules_len += len(INSTRUCTION)

    # 情绪段：拿真实的七情 + 精力提示按模式组装
    mood = ""
    try:
        from reply.persona import mood_text

        if "mood" not in off and cfg["affect"] != "off":
            mood = mood_text(limit=1 if cfg["affect"] == "basic" else 3)
    except Exception:
        mood = ""
    if _read_json(PLUGIN_CONF, {}).get("affect_mode", "assist") != "assist":
        mood = ""
    energy_hint = ""
    energy_mode = "normal"
    if "energy" not in off:
        try:
            import energy as energy_mod

            state = energy_mod.read()
            energy_hint = energy_mod.hint_text(state["value"])
            energy_mode = state["mode"]
        except Exception:
            pass
    affect_len = len(mood)
    energy_len = len(
        pp.affect_block("", energy_hint, energy_mode, cfg.get("energy", "basic"))
    )

    # Read cached understanding only; a preview must never call a model.
    expression = {
        "available": False,
        "meaning_chars": 0,
        "wording_chars": 0,
        "chars": 0,
        "tokens": 0,
    }
    if "interaction" not in off:
        try:
            import speech_pact

            unit = speech_pact.unit_for(store, datetime.datetime.now().timestamp())
            if unit:
                meaning_chars = (
                    len(unit.get("meaning_text", "")) + 3 if unit.get("meaning_text") else 0
                )
                wording_chars = (
                    len(unit.get("wording_constraints", "")) + 2
                    if unit.get("wording_constraints")
                    else 0
                )
                expression.update(
                    available=True,
                    meaning_chars=meaning_chars,
                    wording_chars=wording_chars,
                    chars=meaning_chars + wording_chars,
                )
                expression["tokens"] = round(expression["chars"] * 0.59)
        except (OSError, ValueError, TypeError, sqlite3.Error):
            pass
    rules_len += expression["wording_chars"]

    # Memory preview remains a configuration estimate, not a fabricated request.
    memory_len = 0
    if "memory" not in off:
        try:
            con = store._conn()
            rows = con.execute(
                "SELECT length(text) FROM memories WHERE status='active' "
                + ("AND source!='style_correction' " if expression["available"] else "")
                + "ORDER BY importance DESC, id DESC LIMIT ?",
                (cfg["memory_top"],),
            ).fetchall()
            con.close()
            memory_len = sum(int(r[0] or 0) + 3 for r in rows)
        except Exception:
            memory_len = cfg["memory_top"] * 50

    memory_len += expression["meaning_chars"]

    # 历史段：读真实对话记录里最近 N 轮
    history_len = 0
    if "history" not in off and _co.final_speaker(routing) == "star":
        try:
            hist = _read_json(os.path.join(PLUGIN_DATA, "history.json"), {})
            rows = []
            for turns in hist.values():
                rows.extend(turns or [])
            rows.sort(key=lambda x: float(x.get("at") or 0))
            picked = rows[-cfg["history_turns"] * 2 :]
            history_len = sum(len(str(r.get("text") or "")) + 4 for r in picked)
        except Exception:
            history_len = cfg["history_turns"] * 18
    if "compose" in off:
        persona_len = rules_len = 0
    parts = {
        "persona": persona_len,
        "affect": affect_len,
        "energy": energy_len,
        "memory": memory_len,
        "history": history_len,
        "rules": rules_len,
        "other": 0,
    }
    last = _read_json(os.path.join(PLUGIN_DATA, "last_prompt_composition.json"), {}) or {}
    return {
        "config": cfg,
        "sample_kind": "configuration_preview_estimate",
        "shared_reply": _co.final_speaker(routing) == "agent",
        "expression": expression,
        "judge_usage": __import__("judge_usage").today(),
        "last_request": last,
        "last_request_tokens": round((last.get("total") or 0) * 0.59),
        "parts": parts,
        **pp.estimate(parts),
        "tokens_source": "estimate",
        "labels": {
            "persona": pp.PERSONA_LABEL,
            "affect": pp.AFFECT_LABEL,
            "energy": pp.ENERGY_LABEL,
        },
    }


class PromptProfile(BaseModel):
    persona: Literal["full", "compact", "minimal"] | None = None
    affect: Literal["off", "basic", "detailed"] | None = None
    energy: Literal["off", "basic", "detailed"] | None = None
    clean_emoji: bool | None = None
    clean_kaomoji: bool | None = None
    rules: Literal["full", "brief"] | None = None
    memory_top: int | None = Field(default=None, ge=3, le=30)
    history_turns: int | None = Field(default=None, ge=4, le=60)


@app.get("/api/prompt")
def prompt_get():
    try:
        data = {"ok": True, **_prompt_profile()}
        return data
    except Exception as exc:
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}


@app.post("/api/prompt/preview")
def prompt_preview(body: PromptProfile):
    from reply import prompt_profile as pp

    cfg = pp.config()
    cfg.update({k: v for k, v in body.model_dump().items() if v is not None})
    return {"ok": True, **_prompt_profile(cfg)}


@app.post("/api/prompt")
def prompt_set(body: PromptProfile):
    try:
        from reply import prompt_profile as pp

        values = {k: v for k, v in body.model_dump().items() if v is not None}
        pp.save(values)
        return {"ok": True, **_prompt_profile()}
    except Exception as exc:
        raise HTTPException(500, str(exc))


PROMPT_WEB = os.path.join(os.path.dirname(__file__), "web", "prompt.html")


@app.get("/prompt")
def prompt_page():
    return FileResponse(PROMPT_WEB, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- Breeze 每日领取
def _breeze_dir():
    """领取脚本目录：环境变量 > 插件数据目录/breeze > 本机旧安装目录。"""
    cands = [
        os.environ.get("NEBULA_BREEZE_DIR") or "",
        os.path.join(PLUGIN_DATA, "breeze"),
        r"C:\\AstrBotDeploy\\breeze",
    ]
    for d in cands:
        if d and os.path.isfile(os.path.join(d, "breeze_claim.py")):
            return d
    return os.path.join(PLUGIN_DATA, "breeze")

_BREEZE_DIR = _breeze_dir()
_BREEZE_SCRIPT = os.path.join(_BREEZE_DIR, "breeze_claim.py")
_BREEZE_STATE = os.path.join(_BREEZE_DIR, "state.json")
_BREEZE_LOG = os.path.join(_BREEZE_DIR, "claim_log.txt")
_BREEZE_PY = sys.executable


def _breeze_state():
    data = {}
    try:
        with open(_BREEZE_STATE, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        data = {}
    try:
        with open(_BREEZE_LOG, "rb") as fh:
            fh.seek(max(0, os.fstat(fh.fileno()).st_size - 32768))
            lines = fh.read().decode("utf-8", errors="replace").splitlines()[-16:]
    except Exception:
        lines = []
    history, last_receipt = _evidence.breeze_history(lines)
    return {
        "ok": True,
        "installed": os.path.exists(_BREEZE_SCRIPT),
        "state": _evidence.breeze_state(data),
        "last_receipt": last_receipt,
        "log": history,
    }


@app.get("/api/breeze/status")
def breeze_status():
    return _breeze_state()


@app.post("/api/breeze/claim")
def breeze_claim():
    if not os.path.exists(_BREEZE_SCRIPT):
        return {"ok": False, "reason": "没有安装领取脚本"}
    try:
        proc = subprocess.run(
            [_BREEZE_PY, _BREEZE_SCRIPT],
            capture_output=True,
            text=True,
            timeout=180,
            cwd=_BREEZE_DIR,
        )
        result = _breeze_state()
        state = result["state"]
        result["ok"] = proc.returncode == 0 and state.get("claimed_today") is True
        if not result["ok"]:
            result["reason"] = state.get("error") or "尚未确认领取成功，请先核对领取状态"
        return result
    except Exception as exc:
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}


@app.post("/api/breeze/login")
def breeze_login():
    """打开一个正常窗口让人登录；登录完关掉窗口即可。"""
    if not os.path.exists(_BREEZE_SCRIPT):
        return {"ok": False, "reason": "没有安装领取脚本"}
    try:
        subprocess.Popen(
            [_BREEZE_PY, _BREEZE_SCRIPT, "--login"],
            cwd=_BREEZE_DIR,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return {"ok": True, "hint": "已打开登录窗口，登录完把它关掉就行"}
    except Exception as exc:
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}


_DASH_CACHE = {"at": 0.0, "data": None}


def _forgetting_overview():
    """遗忘曲线总览：她还记得多清楚，哪些快淡出去了。"""
    from collections import Counter
    from forgetting import soft_floor, hard_floor

    con = store._conn()
    try:
        rows = con.execute(
            "SELECT m.id, m.text, m.category, m.kind, m.mem_level, m.group_id, "
            "m.subject_id, m.confidence, m.importance, m.importance AS base_importance, "
            "COALESCE(s.repeat_boost, 0) AS repeat_boost, "
            "COALESCE(s.confirmed_count, 0) AS repeat_count, "
            "COALESCE(s.effective_importance, m.importance) AS effective_importance, "
            "m.protected, m.status "
            "FROM memories m LEFT JOIN memory_repeat_stats s ON s.canonical_id = m.id "
            "WHERE m.status IN ('active', 'consolidated')"
        ).fetchall()
        nodes = [_node_view(dict(row), con=con) for row in rows]
        nodes = [node for node in nodes if node]
    finally:
        con.close()
    _attach_forgetting(nodes)
    buckets = Counter(n.get("forgetting") or "待计算" for n in nodes)
    fading = []
    for n in nodes:
        if n.get("rate") is None or n.get("permanent"):
            continue
        fading.append(
            {
                "id": n["id"],
                "category": n["category"],
                "text": n["text"][:60],
                "rate": n["rate"],
                "half_life_days": n.get("half_life_days"),
                "days_to_fade": n.get("days_to_fade"),
                "days_to_forget": n.get("days_to_forget"),
            }
        )
    fading.sort(key=lambda n: n["rate"])
    soon = [
        n for n in fading if n["days_to_fade"] is not None and n["days_to_fade"] <= 30
    ]
    return {
        "total": len(nodes),
        "buckets": dict(buckets),
        "floors": {"fade": soft_floor(), "forget": hard_floor()},
        "next_30d": len(soon),
        "fading": soon[:12],
        "closest_to_forgetting": fading[:12],
    }


@app.get("/api/forgetting")
def api_forgetting():
    return _forgetting_overview()


@app.get("/api/forgetting/{memory_id}")
def api_forgetting_one(memory_id: int):
    detail = store.forgetting_detail(memory_id)
    if not detail:
        raise HTTPException(404, "这条没有遗忘记录")
    return detail


@app.get("/api/dashboard")
def dashboard():
    """首页要的所有东西，一次拿完，别让前端发七八个请求。"""
    import time as _time

    now = _time.time()

    out = {"ok": True}
    try:
        out["status"] = _runtime_status()
    except Exception:
        out["status"] = {}
    try:
        out["prompt"] = _prompt_profile()
    except Exception:
        out["prompt"] = {}
    try:
        out["energy"] = _energy_state()
    except Exception:
        out["energy"] = {}
    try:
        out["persona"] = _persona_brief()
    except Exception:
        out["persona"] = {}
    try:
        out["forgetting"] = _forgetting_overview()
    except Exception:
        out["forgetting"] = {}
    try:
        hist = _read_json(os.path.join(PLUGIN_DATA, "history.json"), {})
        rows = []
        for turns in hist.values():
            rows.extend(turns or [])
        rows.sort(key=lambda x: float(x.get("at") or 0))
        out["recent"] = rows[-6:]
    except Exception:
        out["recent"] = []
    _DASH_CACHE["at"] = now
    _DASH_CACHE["data"] = out
    return out


def _persona_brief():
    items = _persona_list()
    current = _persona_current()
    detail = ""
    if current:
        try:
            with closing(
                sqlite3.connect("file:%s?mode=ro" % PERSONA_DB, uri=True)
            ) as con:
                row = con.execute(
                    "SELECT system_prompt FROM personas WHERE persona_id=?", (current,)
                ).fetchone()
            detail = str(row[0] or "") if row else ""
        except sqlite3.Error:
            detail = ""
    return {
        "current": current,
        "name": _persona_display_name(detail, current),
        "gender": _persona_gender(detail),
        "items": items,
    }


# ---------------------------------------------------------------- 画室
STUDIO_WEB = os.path.join(os.path.dirname(__file__), "web", "studio.html")
def _thumb_data_url(path: str, size: int = 360) -> str:
    """把图片压成内嵌的小图，页面不用再发请求。"""
    try:
        import base64
        import io

        from PIL import Image

        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((size, size))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=80, optimize=True)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:  # noqa: BLE001
        return ""
STUDIO_ROOT = os.path.join(PLUGIN_DATA, "draw_studio")


def _studio_images_dir() -> str:
    return os.path.join(STUDIO_ROOT, "images")


@app.get("/studio")
def studio_page():
    return FileResponse(STUDIO_WEB, headers={"Cache-Control": "no-store"})


@app.get("/api/studio/items")
def studio_items():
    """画过的图：时间 + 提示词 + 可访问地址。"""
    images_dir = os.path.realpath(os.path.join(STUDIO_ROOT, "images"))
    items = []
    prompts = {}
    db = os.path.join(images_dir, "requests.db")
    if os.path.exists(db):
        try:
            with closing(sqlite3.connect(db)) as con:
                con.row_factory = sqlite3.Row
                for row in con.execute(
                    "SELECT path, prompt_text FROM jobs "
                    "WHERE state='generated' AND path IS NOT NULL"
                ):
                    name = os.path.basename(str(row["path"] or ""))
                    if name:
                        prompts[name] = str(row["prompt_text"] or "")
        except sqlite3.Error:
            pass
    if os.path.isdir(images_dir):
        for name in os.listdir(images_dir):
            if not name.lower().endswith(".png"):
                continue
            full = os.path.join(images_dir, name)
            try:
                at = os.path.getmtime(full)
            except OSError:
                continue
            items.append(
                {
                    "name": name,
                    "url": "/api/studio/file?name=" + name,
                    "time": datetime.datetime.fromtimestamp(at).strftime(
                        "%Y-%m-%d %H:%M"
                    ),
                    "prompt": prompts.get(name, ""),
                    "thumb": _thumb_data_url(full) if len(items) < 60 else "",
                }
            )
    items.sort(key=lambda x: x.get("time") or "", reverse=True)
    return {"ok": True, "count": len(items), "items": items}


@app.get("/api/studio/file")
def studio_file(name: str, w: int = 0):
    """读画室里的图；给了 w 就返回缩略图（缓存），否则原图。"""
    images_dir = os.path.realpath(os.path.join(STUDIO_ROOT, "images"))
    target = os.path.realpath(os.path.join(images_dir, os.path.basename(name)))
    if not target.startswith(images_dir) or not os.path.isfile(target):
        raise HTTPException(404, "not found")
    if not w or w <= 0:
        return FileResponse(target, headers={"Cache-Control": "no-store"})
    size = max(120, min(1200, int(w)))
    thumbs = os.path.join(STUDIO_ROOT, "thumbs")
    try:
        os.makedirs(thumbs, exist_ok=True)
    except OSError:
        return FileResponse(target, headers={"Cache-Control": "no-store"})
    cached = os.path.join(thumbs, "%s-%d.jpg" % (os.path.splitext(os.path.basename(name))[0], size))
    if not os.path.isfile(cached):
        try:
            from PIL import Image

            with Image.open(target) as im:
                im = im.convert("RGB")
                im.thumbnail((size, size))
                im.save(cached, "JPEG", quality=82, optimize=True)
        except Exception:  # noqa: BLE001
            return FileResponse(target, headers={"Cache-Control": "no-store"})
    return FileResponse(cached, headers={"Cache-Control": "no-store"})


@app.get("/api/studio/anchor")
def studio_anchor():
    """她的人脸锚图：按参考库登记的她那张来（没有就空）。"""
    refs = os.path.join(STUDIO_ROOT, "references")
    name = ""
    try:
        with open(os.path.join(refs, "library.json"), encoding="utf-8") as fh:
            lib = json.load(fh)
        entries = [
            e
            for e in (lib.get("entries") or [])
            if str(e.get("owner") or "") == "xiaop" and e.get("active", True)
        ]
        if entries:
            newest = max(entries, key=lambda e: float(e.get("at") or 0))
            name = str(newest.get("name") or "")
    except (OSError, ValueError):
        name = ""
    if not name or not os.path.isfile(os.path.join(refs, name)):
        name = ""
    if not name:
        return {"ok": True, "url": ""}
    return {
        "ok": True,
        "url": "/api/studio/anchor/file?name=" + name,
        "thumb": _thumb_data_url(os.path.join(refs, name), 200),
    }


@app.get("/api/studio/anchor/file")
def studio_anchor_file(name: str, w: int = 0):
    refs = os.path.realpath(os.path.join(STUDIO_ROOT, "references"))
    target = os.path.realpath(os.path.join(refs, os.path.basename(name)))
    if not target.startswith(refs) or not os.path.isfile(target):
        raise HTTPException(404, "not found")
    if not w or w <= 0:
        return FileResponse(target, headers={"Cache-Control": "no-store"})
    size = max(80, min(600, int(w)))
    thumbs = os.path.join(STUDIO_ROOT, "thumbs")
    try:
        os.makedirs(thumbs, exist_ok=True)
    except OSError:
        return FileResponse(target, headers={"Cache-Control": "no-store"})
    cached = os.path.join(
        thumbs,
        "anchor-%s-%d.jpg"
        % (os.path.splitext(os.path.basename(name))[0], size),
    )
    if not os.path.isfile(cached):
        try:
            from PIL import Image

            with Image.open(target) as im:
                im = im.convert("RGB")
                im.thumbnail((size, size))
                im.save(cached, "JPEG", quality=84, optimize=True)
        except Exception:  # noqa: BLE001
            return FileResponse(target, headers={"Cache-Control": "no-store"})
    return FileResponse(cached, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- 画室配置
DRAW_STUDIO_DIR = os.path.join(PLUGIN_DATA, "draw_studio")
DRAW_CONFIG_KEYS = (
    "draw_enabled",
    "draw_api_key",
    "draw_base_url",
    "draw_model",
    "draw_proxy",
)


def _draw_cfg_path() -> str:
    return PLUGIN_CONF


def _draw_read() -> dict:
    try:
        with open(_draw_cfg_path(), encoding="utf-8-sig") as fh:
            return json.load(fh) or {}
    except (OSError, ValueError):
        return {}


@app.get("/api/studio/config")
def studio_config_get(reveal: int = 0):
    cfg = _draw_read()
    key = str(cfg.get("draw_api_key") or "")
    return {
        "ok": True,
        "full_key": key if reveal else "",
        "enabled": bool(cfg.get("draw_enabled", True)),
        "base_url": str(cfg.get("draw_base_url") or "https://api.openai.com/v1"),
        "model": str(cfg.get("draw_model") or "gpt-image-2.5-flare"),
        "proxy": str(cfg.get("draw_proxy") or ""),
        "has_key": bool(key),
        "key_tail": ("…" + key[-4:]) if len(key) >= 4 else "",
    }


@app.post("/api/studio/config")
def studio_config_set(payload: dict):
    cfg = _draw_read()
    if "enabled" in payload:
        cfg["draw_enabled"] = bool(payload.get("enabled"))
    if "base_url" in payload:
        cfg["draw_base_url"] = str(payload.get("base_url") or "").strip()
    if "model" in payload:
        cfg["draw_model"] = str(payload.get("model") or "").strip()
    if "proxy" in payload:
        cfg["draw_proxy"] = str(payload.get("proxy") or "").strip()
    key = payload.get("api_key")
    if isinstance(key, str) and key.strip():
        cfg["draw_api_key"] = key.strip()
    elif payload.get("clear_key"):
        cfg["draw_api_key"] = ""
    try:
        tmp = _draw_cfg_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, _draw_cfg_path())
    except OSError as exc:
        raise HTTPException(500, "配置写不进去：%s" % type(exc).__name__)
    return {"ok": True}


@app.delete("/api/studio/anchor")
def studio_anchor_clear():
    """取消人脸参考图：把 xiaop 名下正在用的锚定条目停用。"""
    refs = os.path.join(STUDIO_ROOT, "references")
    lib_path = os.path.join(refs, "library.json")
    cleared = 0
    try:
        with open(lib_path, encoding="utf-8") as fh:
            lib = json.load(fh)
        for e in lib.get("entries") or []:
            if str(e.get("owner") or "") == "xiaop" and e.get("active", True):
                e["active"] = False
                cleared += 1
        if cleared:
            with open(lib_path, "w", encoding="utf-8") as fh:
                json.dump(lib, fh, ensure_ascii=False, indent=1)
    except (OSError, ValueError):
        pass
    return {"ok": True, "cleared": cleared}


@app.post("/api/studio/anchor")
async def studio_anchor_upload(request: Request):
    """上传一张图当她的人脸锚图。"""
    form = await request.form()
    upload = form.get("file")
    if upload is None:
        raise HTTPException(400, "没有收到图片")
    raw = await upload.read()
    if not raw:
        raise HTTPException(400, "图片是空的")
    try:
        import hashlib

        from PIL import Image

        import io

        with Image.open(io.BytesIO(raw)) as im:
            im.verify()
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "这不是有效的图片")
    digest = hashlib.sha256(raw).hexdigest()
    refs = os.path.join(DRAW_STUDIO_DIR, "references")
    os.makedirs(refs, exist_ok=True)
    name = digest + ".png"
    with open(os.path.join(refs, name), "wb") as fh:
        fh.write(raw)
    lib_path = os.path.join(refs, "library.json")
    try:
        with open(lib_path, encoding="utf-8") as fh:
            lib = json.load(fh)
        if not isinstance(lib, dict):
            lib = {}
    except (OSError, ValueError):
        lib = {}
    entries = [e for e in (lib.get("entries") or []) if isinstance(e, dict)]
    for e in entries:
        if str(e.get("owner")) == "xiaop":
            e["active"] = False
    entries.append(
        {
            "id": "ref_" + digest[:8],
            "owner": "xiaop",
            "label": "我的脸（锚定）",
            "name": name,
            "sha256": digest,
            "at": datetime.datetime.now().timestamp(),
            "source_message_id": "panel",
            "note": "画室页上传",
            "active": True,
        }
    )
    lib["v"] = 2
    lib["entries"] = entries
    try:
        with open(lib_path, "w", encoding="utf-8") as fh:
            json.dump(lib, fh, ensure_ascii=False, indent=1)
    except OSError as exc:
        raise HTTPException(500, "参考库写不进去：%s" % type(exc).__name__)
    cfg = _draw_read()
    cfg["draw_face_ref"] = os.path.join(refs, name)
    try:
        with open(_draw_cfg_path(), "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return {"ok": True, "name": name}


@app.post("/api/studio/delete")
def studio_delete(payload: dict):
    """删掉一张：文件、账本记录、缩略图缓存。"""
    name = os.path.basename(str((payload or {}).get("name") or ""))
    if not name:
        raise HTTPException(400, "缺少文件名")
    images = os.path.realpath(os.path.join(STUDIO_ROOT, "images"))
    target = os.path.realpath(os.path.join(images, name))
    if not target.startswith(images):
        raise HTTPException(400, "非法路径")
    removed = False
    if os.path.isfile(target):
        try:
            os.remove(target)
            removed = True
        except OSError as exc:
            raise HTTPException(500, "删不掉：%s" % type(exc).__name__)
    db = os.path.join(images, "requests.db")
    if os.path.exists(db):
        try:
            with closing(sqlite3.connect(db)) as con:
                con.execute("DELETE FROM jobs WHERE path LIKE ?", ("%" + name,))
                con.commit()
        except sqlite3.Error:
            pass
    stem = os.path.splitext(name)[0]
    thumbs = os.path.join(STUDIO_ROOT, "thumbs")
    if os.path.isdir(thumbs):
        for f in os.listdir(thumbs):
            if f.startswith(stem):
                try:
                    os.remove(os.path.join(thumbs, f))
                except OSError:
                    pass
    return {"ok": True, "removed": removed}


# ---------------------------------------------------------------- 记忆导入
try:
    import import_api as _import_api

    _import_api.register(app, store, DB)
    print("[panel] 记忆导入接口已挂载")
except Exception as _exc:  # noqa: BLE001
    print("[panel] 记忆导入不可用：%s" % type(_exc).__name__)


IMPORT_WEB = os.path.join(os.path.dirname(__file__), "web", "import.html")


@app.get("/import")
def import_page():
    return FileResponse(IMPORT_WEB, headers={"Cache-Control": "no-store"})


def _panel_host() -> str:
    """默认只监听本机；设置里打开「允许局域网访问」就绑 0.0.0.0。"""
    try:
        import paths as _paths

        with open(_paths.PLUGIN_CONFIG, encoding="utf-8-sig") as fh:
            cfg = json.load(fh) or {}
        if bool(cfg.get("panel_lan")):
            return "0.0.0.0"
    except Exception:  # noqa: BLE001
        pass
    return "127.0.0.1"


@app.get("/api/memory/export")
def memory_export():
    """把记忆、评估、学到的东西导出成一个 JSON，换机器/备份用。"""
    import datetime as _dt

    payload = {"exported_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "tables": {}}
    try:
        with closing(sqlite3.connect(f"file:{DB}?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            for table in (
                "memories",
                "memory_eval",
                "expression_lessons",
                "commitments",
                "diary",
            ):
                try:
                    rows = [dict(r) for r in con.execute("SELECT * FROM %s" % table)]
                except sqlite3.Error:
                    continue
                payload["tables"][table] = rows
    except sqlite3.Error as exc:
        raise HTTPException(500, "导出失败：%s" % type(exc).__name__)
    name = "novira_" + _dt.datetime.now().strftime("%Y%m%d_%H%M") + ".json"
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=1),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="%s"' % name},
    )


_SEM_CACHE = {"at": 0.0, "value": None}


def _semantic_state() -> dict:
    """语义检索服务状态：给前端显示用，不阻塞请求。"""
    import time as _t
    import urllib.request as _u

    now = _t.time()
    if _SEM_CACHE["value"] is not None and now - _SEM_CACHE["at"] < 30:
        return _SEM_CACHE["value"]

    def _conf() -> dict:
        try:
            import paths as _p

            with open(_p.PLUGIN_CONFIG, encoding="utf-8-sig") as fh:
                return json.load(fh) or {}
        except Exception:  # noqa: BLE001
            return {}

    cfg = _conf()
    url = str(cfg.get("semantic_url") or "http://127.0.0.1:6193")
    enabled = bool(cfg.get("semantic_enabled", True))
    out = {"enabled": enabled, "url": url, "reachable": False, "count": 0}
    try:
        with _u.urlopen(url.rstrip("/") + "/health", timeout=0.6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out["reachable"] = bool(data.get("ok"))
        out["count"] = int(data.get("count") or 0)
    except Exception:  # noqa: BLE001
        pass
    _SEM_CACHE.update({"at": now, "value": out})
    return out


@app.get("/api/panel/info")
def panel_info():
    """面板地址、局域网开关、有没有设密码——给设置页显示可复制网址用。"""
    import socket

    port = int(os.environ.get("NEBULA_PORT", "3220") or 3220)
    lan = []
    # 1 先问系统：默认路由走哪张网卡，那个地址才是别人能连到的
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("223.5.5.5", 80))
            ip = probe.getsockname()[0]
            if ip and not ip.startswith("127."):
                lan.append(ip)
        finally:
            probe.close()
    except Exception:  # noqa: BLE001
        pass
    # 2 再补上其它网卡的地址（多网卡/特殊网络时有用）
    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in lan:
                lan.append(ip)
    except Exception:  # noqa: BLE001
        pass
    cfg = {}
    try:
        import paths as _paths

        with open(_paths.PLUGIN_CONFIG, encoding="utf-8-sig") as fh:
            cfg = json.load(fh) or {}
    except Exception:  # noqa: BLE001
        cfg = {}
    return {
        "semantic": _semantic_state(),
        "ok": True,
        "port": port,
        "local": "http://127.0.0.1:%d" % port,
        "lan": ["http://%s:%d" % (ip, port) for ip in lan],
        "lan_enabled": bool(cfg.get("panel_lan")),
        "password_set": bool(str(cfg.get("panel_password") or "").strip()),
        "public_url": str(cfg.get("panel_public_url") or "").strip(),
        "public_hint": "云端部署时，把上面的 IP 换成服务器公网 IP 即可",
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        # Bind locally unless remote access is explicitly configured.
        host=os.environ.get("NEBULA_HOST") or _panel_host(),
        port=int(os.environ.get("NEBULA_PORT", "3220")),
        log_level="warning",
    )
