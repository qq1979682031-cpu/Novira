import sys as _sys
from pathlib import Path as _Path

_plugin_dir = str(_Path(__file__).resolve().parent)
for _up in (0, 1):
    _cand = str(_Path(_plugin_dir).parents[_up - 1]) if _up else _plugin_dir
    if (_Path(_cand) / "paths.py").exists():
        _plugin_dir = _cand
        break
if _plugin_dir not in _sys.path:
    _sys.path.insert(0, _plugin_dir)

try:
    from .identity_who import localize as _localize
except ImportError:
    from identity_who import localize as _localize
import paths as _paths

import json

try:
    import httpx
except ImportError:  # pragma: no cover
    from .soft_deps import Missing as _Missing

    httpx = _Missing("httpx")


def _conf():
    """Keep model and credential source paired for memory linking."""
    from model_source import resolve

    try:
        return resolve()
    except (OSError, ValueError, KeyError, TypeError):
        return "", "", ""


def find_links(text: str, candidates: list[dict], max_links: int = 2) -> list[dict]:
    if not candidates:
        return []
    key, base, model = _conf()
    if not key:
        return []
    lines = "\n".join(f"#{c['id']} [{c['category']}] {c['text']}" for c in candidates)
    prompt = (
        "你是这个角色的记忆联想器。下面是一条新记忆，以及一些旧记忆。\n"
        f"新记忆：{text}\n\n旧记忆：\n{lines}\n\n"
        "请找出和新记忆真正相关、以后可能互相想起的旧记忆，最多 2 条。"
        '只输出 JSON 数组，元素是 {"id": 编号, "reason": "为什么相关，20字以内"}；'
        "没有相关的就输出 []。不要解释。"
    )
    prompt = _localize(prompt)
    try:
        r = httpx.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 200,
                "temperature": 0.2,
            },
            timeout=45,
        )
        r.raise_for_status()
        content = (r.json()["choices"][0]["message"]["content"] or "").strip()
        start, end = content.find("["), content.rfind("]")
        if start < 0 or end < start:
            return []
        data = json.loads(content[start : end + 1])
        out = []
        for item in data[:max_links]:
            if isinstance(item, dict) and item.get("id"):
                out.append(
                    {
                        "id": int(item["id"]),
                        "reason": str(item.get("reason") or "")[:80],
                    }
                )
        return out
    except Exception:
        return []
