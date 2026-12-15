# -*- coding: utf-8 -*-
"""审计材料：把"这一轮她到底看到了什么、判了什么"落盘，专门给审阅者看。

为什么要有：审阅者只能看代码，看不到某一轮的真实输入，于是只能推断。
这份目录就是给他对账用的。

目录结构（默认在插件数据目录下的 audit）：
    README.md                 说明
    turns/YYYY-MM-DD/        每轮：时间-会话.txt，里面是 system + 对话 + 注入材料
    decisions/日期.jsonl      每次判断：判忙、群聊、规则适用、破例…的输入与结论
    prompts/                 本轮最终提示词（截断）

保留策略：只留最近 3 天、最多 300 个回合文件，自动清理。
隐私：只写本机，不上传；里面的内容就是原本会发给模型的内容。
"""

from __future__ import annotations

import datetime
import json
import os
import time
from pathlib import Path

try:
    from . import paths as _paths
except ImportError:
    import paths as _paths

ROOT = Path(
    os.environ.get("XIAOP_AUDIT_DIR")
    or (_paths.PLUGIN_DATA_DIR / "audit")
)
KEEP_DAYS = 3
MAX_TURN_FILES = 300


def enabled() -> bool:
    return os.environ.get("XIAOP_AUDIT", "1") != "0"


def _day(ts: float | None = None) -> str:
    return datetime.date.fromtimestamp(float(ts or time.time())).isoformat()


def _prune() -> None:
    try:
        cutoff = time.time() - KEEP_DAYS * 86400
        turns = ROOT / "turns"
        if turns.is_dir():
            files = sorted(
                (p for p in turns.rglob("*.txt")), key=lambda p: p.stat().st_mtime
            )
            for p in files:
                if p.stat().st_mtime < cutoff:
                    p.unlink(missing_ok=True)
            files = sorted(
                (p for p in turns.rglob("*.txt")), key=lambda p: p.stat().st_mtime
            )
            for p in files[:-MAX_TURN_FILES]:
                p.unlink(missing_ok=True)
            for d in turns.iterdir():
                if d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
        dec = ROOT / "decisions"
        if dec.is_dir():
            for p in dec.glob("*.jsonl"):
                if p.stat().st_mtime < cutoff:
                    p.unlink(missing_ok=True)
    except OSError:
        pass


def _ensure() -> None:
    try:
        (ROOT / "turns").mkdir(parents=True, exist_ok=True)
        (ROOT / "decisions").mkdir(parents=True, exist_ok=True)
        readme = ROOT / "README.md"
        if not readme.exists():
            readme.write_text(
                "# 审计材料\n\n"
                "这份目录是给审阅者看的：某一轮她实际看到了什么、判了什么。\n\n"
                "- `turns/日期/时间-会话.txt`：那一轮的 system 提示词与对话\n"
                "- `decisions/日期.jsonl`：每次判断的输入与结论\n\n"
                "只留最近 3 天。内容与发给模型的内容一致，仅存本机。\n",
                encoding="utf-8",
            )
    except OSError:
        pass


def record_turn(
    session: str,
    system_text: str,
    messages: list,
    meta: dict | None = None,
    limit: int = 30000,
) -> str:
    """把这一轮拼给模型的东西存一份。返回文件路径，失败返回空串。"""
    if not enabled():
        return ""
    try:
        _ensure()
        now = time.time()
        folder = ROOT / "turns" / _day(now)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%H%M%S", time.localtime(now))
        safe = "".join(c for c in str(session or "unknown") if c.isalnum() or c in "-_")[:24]
        path = folder / ("%s-%s.txt" % (stamp, safe or "unknown"))

        lines = ["# 时间：%s" % time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))]
        if meta:
            for k, v in meta.items():
                lines.append("# %s：%s" % (k, str(v)[:200]))
        lines.append("")
        lines.append("## system")
        lines.append(system_text or "")
        lines.append("")
        lines.append("## messages")
        for m in messages or []:
            role = str((m or {}).get("role") or "?")
            content = str((m or {}).get("content") or "")
            lines.append("-- %s --" % role)
            lines.append(content)
            lines.append("")
        body = "\n".join(lines)
        if len(body) > limit:
            body = body[:limit] + "\n…（后文截断，共 %d 字）" % len(body)
        path.write_text(body, encoding="utf-8")
        _prune()
        return str(path)
    except Exception:
        return ""


def record_decision(kind: str, payload: dict, now: float | None = None) -> None:
    """记一次判断：谁、看了什么、结论是什么。"""
    if not enabled():
        return
    try:
        _ensure()
        now = float(now or time.time())
        path = ROOT / "decisions" / (_day(now) + ".jsonl")
        row = {
            "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
            "kind": kind,
            "payload": payload,
        }
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False)[:4000] + "\n")
    except OSError:
        pass
