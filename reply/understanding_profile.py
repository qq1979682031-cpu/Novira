# -*- coding: utf-8 -*-
"""判定卡：人设卡载入时生成一次，判断类调用只用它。

为什么：
- 每次判断都塞 1073 字人设，浪费、也稀释判断本身
- 判定范围其实只取决于"她是什么样的人"这几条

做法：
- 人设卡 → 模型读一遍 → 生成一份 300 字左右的"判定卡"
  （她遇到什么会怎么判：分寸、边界、语气、什么该接什么该躲）
- 存 plugin_data/understanding_profile.json，按人设卡内容的指纹缓存
- 人设卡变了（内容指纹变了）才重新生成
- 不同用户载入自己的机器人人设卡 → 各自生成自己的判定卡
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import time

try:
    from .. import paths as _paths
except ImportError:
    try:
        from . import paths as _paths
    except ImportError:
        import paths as _paths

DATA = pathlib.Path(_paths.PLUGIN_DATA_DIR)

FILE = DATA / "understanding_profile.json"

INSTRUCTION = (
    "下面是一个角色的人设卡。你要为她写一份「判定卡」，给她之后做判断时用。\n"
    "判定卡要写清：她是什么样的人、遇到事情会怎么判断、什么会接什么会躲、"
    "分寸在哪、语气和表达是什么样、关系与年龄等身份边界、哪些是她的底线。\n"
    "用第二人称写给她（用「你」），不超过 300 字，只写判断相关，不要复述外貌和经历。\n"
    "只输出判定卡正文，不要标题、不要解释。"
)


def _fingerprint(persona_text: str) -> str:
    return hashlib.sha256(str(persona_text or "").encode("utf-8")).hexdigest()[:32]


def cached(persona_text: str) -> str:
    """人设卡没变就用缓存。"""
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if data.get("fingerprint") != _fingerprint(persona_text):
        return ""
    return str(data.get("profile") or "")


async def build(persona_text: str, provider) -> str:
    """Generate a source-versioned card with a cross-process lease.

    Args:
        persona_text: Full selected persona at request admission.
        provider: Runtime-owned conversation provider.

    Returns:
        Valid generated card, or empty when failed, superseded or already running.
    """
    import asyncio
    import os
    import uuid

    body = str(persona_text or "").strip()
    if not body or provider is None:
        return ""
    FILE.parent.mkdir(parents=True, exist_ok=True)
    lease = FILE.with_suffix(".lock")
    try:
        if lease.exists() and time.time() - lease.stat().st_mtime > 300:
            lease.unlink(missing_ok=True)
        fd = os.open(lease, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
    except OSError:
        return ""
    try:
        admitted_card = FILE.read_bytes() if FILE.exists() else None
        response = await asyncio.wait_for(
            provider.text_chat(
                prompt=INSTRUCTION + "\n\n人设卡：\n" + body,
                contexts=[],
                system_prompt="仅从角色原设定提炼判断、关系边界和表达要点，不添加新设定。",
            ),
            timeout=90,
        )
        card = str(getattr(response, "completion_text", "") or "").strip()[:1200]
        if not 20 <= len(card) <= 1200 or card.startswith(("{", "[", "```")):
            return ""
        from . import persona_choice

        if (
            persona_choice.system_prompt().strip() != body
            or (FILE.read_bytes() if FILE.exists() else None) != admitted_card
        ):
            return ""
        target = FILE.with_name(FILE.name + "." + uuid.uuid4().hex + ".tmp")
        target.write_text(
            json.dumps(
                {
                    "fingerprint": _fingerprint(body),
                    "profile": card,
                    "built_at": time.time(),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        commit_lock = FILE.with_suffix(".commit.lock")
        try:
            if commit_lock.exists() and time.time() - commit_lock.stat().st_mtime > 30:
                commit_lock.unlink(missing_ok=True)
            commit_fd = os.open(commit_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:
            target.unlink(missing_ok=True)
            return ""
        try:
            os.close(commit_fd)
            if (FILE.read_bytes() if FILE.exists() else None) != admitted_card:
                target.unlink(missing_ok=True)
                return ""
            os.replace(target, FILE)
        finally:
            commit_lock.unlink(missing_ok=True)
        return card
    except Exception:
        return ""
    finally:
        lease.unlink(missing_ok=True)


def load_fingerprint() -> str:
    try:
        return str(
            json.loads(FILE.read_text(encoding="utf-8")).get("fingerprint") or ""
        )
    except (OSError, ValueError):
        return ""
