"""后台循环的心跳记录。

为什么要这个：自检原来只核「东西在不在」——模块能不能取到、表里有没有记录、
提示词里有没有料、端口通不通。全都不核「这些后台循环还转不转」。

于是自学整整两天一次都没跑成，自检还报全部正常。因为那个异常被循环自己的
except 吞成了一行日志，外部一点痕迹都没有。

现在每个循环每转一圈就在这里盖个章，出异常盖另一枚。自检只做一件事：
拿当前时间减去最后一次盖章。太久没盖 = 停了；最近盖的是错章 = 坏了。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

# 这些循环必须活着。名字要和 main.py 里 beat() 用的一致；
# 漏登记或改名字，自检会直接报「从没上报过」，不会静默放过。
EXPECTED = {
    "reply_shadow": {"label": "影子回复记录", "interval": 60},
    "proactive": {"label": "主动消息", "interval": 60},
    "study": {"label": "她自己找事做", "interval": 1800},
    "energy": {"label": "精力", "interval": 900},
    "waiting": {"label": "追问", "interval": 60},
    "extract": {"label": "记忆抽取", "interval": 30},
    "maintenance": {"label": "维护与归档", "interval": 3600},
    "abilities": {"label": "说说/签名/空间", "interval": 900},
}

# 多久没盖章算停：至少 3 个周期，且不少于 15 分钟，避免慢循环误报。
MIN_STALE = 900


def _path() -> Path:
    try:
        import paths as _paths

        folder = Path(_paths.PLUGIN_DATA_DIR)
    except Exception:  # noqa: BLE001
        folder = Path(__file__).resolve().parent / "data"
    return folder / "loop_health.json"


def _read() -> dict:
    path = _path()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(data: dict) -> None:
    path = _path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _update(name: str, **fields) -> None:
    data = _read()
    loops = data.get("loops")
    if not isinstance(loops, dict):
        loops = {}
    entry = loops.get(name)
    if not isinstance(entry, dict):
        entry = {}
    entry.update(fields)
    entry["at"] = time.time()
    loops[name] = entry
    data["loops"] = loops
    _write(data)


def beat(name: str, interval: float = 0) -> None:
    """转完一圈。"""
    _update(name, last_ok=time.time(), interval=float(interval or 0), error="")


def fail(name: str, exc: BaseException) -> None:
    """这一圈出错了。"""
    _update(
        name,
        last_fail=time.time(),
        error=("%s: %s" % (type(exc).__name__, str(exc)[:160])).strip(),
    )


def stale_after(interval: float) -> float:
    return max(MIN_STALE, float(interval or 0) * 3)


def status(now: float | None = None) -> list[dict]:
    """每个预期循环现在的状态。"""
    moment = float(now) if now is not None else time.time()
    loops = _read().get("loops") or {}
    out = []
    for name, meta in EXPECTED.items():
        interval = float(meta.get("interval") or 0)
        entry = loops.get(name) if isinstance(loops.get(name), dict) else {}
        last_ok = float(entry.get("last_ok") or 0)
        last_fail = float(entry.get("last_fail") or 0)
        limit = stale_after(interval)
        out.append(
            {
                "name": name,
                "label": meta.get("label") or name,
                "interval": interval,
                "last_ok": last_ok,
                "last_fail": last_fail,
                "silence": (moment - last_ok) if last_ok else None,
                "limit": limit,
                "missing": last_ok <= 0,
                "stale": bool(last_ok) and (moment - last_ok) > limit,
                "erroring": last_fail > last_ok,
                "error": str(entry.get("error") or ""),
            }
        )
    return out
