"""把自带面板代理到 AstrBot 后台同源路径下。

买家在别的电脑打开后台时，浏览器访问不到 127.0.0.1:3220。
这里注册一个插件扩展路由，由 AstrBot 服务端去取面板内容再返回，
浏览器只跟后台同源通信，不用开任何端口。
"""

from __future__ import annotations

import os

PANEL_BASE = os.environ.get("NEBULA_PANEL_BASE", "http://127.0.0.1:3220")


def _relativize(text: str) -> str:
    """"/web/..." "/api/..." → "web/..." "api/..."（配合 <base> 用）。"""
    for src, dst in (
        ('"/web/', '"web/'),
        ("'/web/", "'web/"),
        ('"/api/', '"api/'),
        ("'/api/", "'api/"),
        ('(/web/', '(web/'),
        ('(/api/', '(api/'),
        ("`/web/", "`web/"),
        ("`/api/", "`api/"),
    ):
        text = text.replace(src, dst)
    return text


def _inject_base(html: str, base_href: str) -> str:
    if "<base " in html:
        return html
    tag = '<base href="%s">' % base_href
    lower = html.lower()
    pos = lower.find("<head>")
    if pos >= 0:
        return html[: pos + 6] + tag + html[pos + 6 :]
    return tag + html


async def _forward(method: str, tail: str = ""):
    import httpx
    from fastapi.responses import Response

    from astrbot.api.web import request as _req

    if not tail:
        path = str(getattr(_req, "path", "") or "")
        tail = path.split("/xiaop_panel", 1)[-1].lstrip("/")
    query = ""
    try:
        raw_query = str(getattr(_req, "query_string", "") or "")
        if not raw_query:
            q = getattr(_req, "query", None) or {}
            items = []
            for k, v in (q.items() if hasattr(q, "items") else []):
                items.append("%s=%s" % (k, v))
            raw_query = "&".join(items)
        query = ("?" + raw_query) if raw_query else ""
    except Exception:  # noqa: BLE001
        query = ""

    body = b""
    if method in ("POST", "PUT", "PATCH", "DELETE"):
        try:
            body = await _req.body()
        except Exception:  # noqa: BLE001
            body = b""

    headers = {}
    try:
        ct = getattr(_req, "content_type", None)
        if ct:
            headers["content-type"] = str(ct)
        accept = None
        try:
            accept = _req.headers.get("accept")
        except Exception:  # noqa: BLE001
            accept = None
        if accept:
            headers["accept"] = accept
    except Exception:  # noqa: BLE001
        pass

    url = PANEL_BASE.rstrip("/") + "/" + tail + query
    try:
        async with httpx.AsyncClient(timeout=20.0, trust_env=False) as client:
            resp = await client.request(method, url, content=body, headers=headers)
    except Exception as exc:  # noqa: BLE001
        return Response(
            content=("面板没有响应（%s）。请确认占位服务在 %s 上运行。")
            % (type(exc).__name__, PANEL_BASE),
            status_code=502,
            media_type="text/plain; charset=utf-8",
        )

    ctype = resp.headers.get("content-type", "application/octet-stream")
    content = resp.content
    try:
        text_types = ("text/html", "text/css", "javascript", "text/javascript",
                      "application/json")
        if any(x in ctype for x in text_types):
            body = content.decode("utf-8", "replace")
            if "text/css" in ctype:
                # 样式表里的 url() 是相对 css 文件自己解析的
                body = body.replace("/web/", "../")
            else:
                body = _relativize(body)
            if "text/html" in ctype:
                full = str(getattr(_req, "path", "") or "/")
                base_href = full if full.endswith("/") else full.rsplit("/", 1)[0] + "/"
                body = _inject_base(body, base_href)
            content = body.encode("utf-8")
    except Exception:  # noqa: BLE001
        pass
    return Response(
        content=content,
        status_code=resp.status_code,
        media_type=ctype.split(";")[0],
        headers={"Cache-Control": "no-store"},
    )


async def proxy_get(rest: str = ""):
    return await _forward("GET", rest)


async def proxy_post(rest: str = ""):
    return await _forward("POST", rest)


async def proxy_put(rest: str = ""):
    return await _forward("PUT", rest)


async def proxy_patch(rest: str = ""):
    return await _forward("PATCH", rest)


async def proxy_delete(rest: str = ""):
    return await _forward("DELETE", rest)


def register(context, plugin_name: str = "xiaop_memory") -> bool:
    """注册代理路由；AstrBot 不支持就返回 False。"""
    reg = getattr(context, "register_web_api", None)
    if not callable(reg):
        return False
    route = "/%s/xiaop_panel/<path:rest>" % str(plugin_name or "xiaop_memory")
    for methods, handler, desc in (
        (["GET", "HEAD"], proxy_get, "星芽面板（代理·读）"),
        (["POST"], proxy_post, "星芽面板（代理·写）"),
        (["PUT"], proxy_put, "星芽面板（代理·改）"),
        (["PATCH"], proxy_patch, "星芽面板（代理·补）"),
        (["DELETE"], proxy_delete, "星芽面板（代理·删）"),
    ):
        try:
            reg(route, handler, methods, desc)
        except Exception:  # noqa: BLE001
            return False
    return True
