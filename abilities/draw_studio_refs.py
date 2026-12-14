"""Message-bound references and an explicitly saved private face anchor."""

import asyncio
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path

from astrbot.api.message_components import Image, Reply

from .draw_studio_service import read_reference


def explicit_anchor_request(text):
    """Recognize an explicit persistence request independently of generation.

    Args:
        text: Actual user message text.

    Returns:
        Whether the user asked to save or designate a face reference.
    """
    return not re.search(r"不要|别保存|不设置|不更换|先不", text) and bool(
        re.search(
            r"(?:保存|存为|设为|设置|换成|作为|这是|这张是|以后.*用).*?(?:锚定|参考|固定脸)|(?:锚定|脸部参考).*?(?:换成|保存|设为|存下)",
            text,
        )
    )


DAD_WORDS = re.compile(
    r"(?:这|这张|这就是|这是我|这张是).{0,6}(?:你|你他爸|我爸)|你.{0,4}(?:的照片|的图|本人|参考|锚定)"
)
SELF_WORDS = re.compile(
    r"(?:这|这张|这就是).{0,6}(?:我自己|我本人|我的脸|你|你)|(?:我的|自己的).{0,4}(?:参考|锚定|脸)"
)


def explicit_people_request(text):
    """图上这个人是谁——主人自己发的图，只按说的话判断，不猜脸。"""
    body = str(text or "")
    if not body:
        return ""
    if DAD_WORDS.search(body):
        return "dad"
    if SELF_WORDS.search(body):
        return "xiaop"
    return ""


class ReferenceStore:
    """Keep anchor images separate from persona and conversation memories."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.manifest = self.root / "anchor.json"
        # 参考图库：一张锚定图不够用了。她手上有谁的图、哪来的、什么时候的，
        # 是一本账，不是一格抽屉。
        self.library_path = self.root / "library.json"
        self._migrated = False

    # ---------------------------------------------------------------- 图库
    def _load_library(self):
        self._migrate()
        try:
            value = json.loads(self.library_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"v": 2, "entries": []}
        if not isinstance(value, dict) or not isinstance(value.get("entries"), list):
            return {"v": 2, "entries": []}
        return {"v": 2, "entries": [e for e in value["entries"] if isinstance(e, dict)]}

    def _save_library(self, data):
        temporary = self.library_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        os.replace(temporary, self.library_path)

    def _migrate(self):
        """老的那张锚定图并进图库，别让它凭空消失。"""
        if self._migrated or self.library_path.exists():
            self._migrated = True
            return
        self._migrated = True
        entries = []
        try:
            if self.manifest.exists():
                old = json.loads(self.manifest.read_text(encoding="utf-8"))
                for item in old.get("images") or []:
                    name = str(item.get("name") or "")
                    if not name:
                        continue
                    entries.append(
                        {
                            "id": "ref_" + uuid.uuid4().hex[:8],
                            "owner": "xiaop",
                            "label": "我的脸（锚定）",
                            "name": name,
                            "sha256": str(item.get("sha256") or ""),
                            "at": time.time(),
                            "source_message_id": str(old.get("message_id") or ""),
                            "note": "从旧锚定迁过来的",
                            "active": True,
                        }
                    )
        except (OSError, ValueError):
            entries = []
        if entries:
            self._save_library({"v": 2, "entries": entries})

    def add(self, paths, owner, label, message_id):
        """存进图库。不覆盖旧的：同一张脸可以有多张、多个时间。

        Args:
            paths: 已经校验过的本地图片路径。
            owner: ``xiaop`` 是她自己，``dad`` 是主人。
            label: 给人看的说明，比如"黑皮衣那张"。
            message_id: 这批图来自哪条消息。

        Returns:
            新增的条目列表。
        """
        data = self._load_library()
        added = []
        for path in paths or []:
            raw, mime = read_reference(path)
            digest = hashlib.sha256(raw).hexdigest()
            suffix = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[
                mime
            ]
            name = digest + "." + suffix
            target = self.root / name
            if not target.exists():
                target.write_bytes(raw)
            entry = {
                "id": "ref_" + uuid.uuid4().hex[:8],
                "owner": str(owner or "xiaop"),
                "label": str(label or "")[:40],
                "name": name,
                "sha256": digest,
                "at": time.time(),
                "source_message_id": str(message_id or ""),
                "note": "",
                "active": True,
            }
            data["entries"].append(entry)
            added.append(entry)
        if added:
            self._save_library(data)
        return added

    def active(self):
        """现在还在用的参考图条目。"""
        data = self._load_library()
        return [e for e in data["entries"] if e.get("active", True)]

    def paths_for(self, ids):
        """按 id 取图和主人。id 不认识就跳过，不猜。"""
        wanted = [str(x).strip() for x in (ids or []) if str(x).strip()]
        if not wanted:
            return [], []
        by_id = {str(e.get("id")): e for e in self.active()}
        paths, owners = [], []
        for ref_id in wanted:
            entry = by_id.get(ref_id)
            if not entry:
                continue
            path = (self.root / str(entry.get("name"))).resolve()
            if path.parent != self.root.resolve() or not path.exists():
                continue
            paths.append(path)
            owners.append(str(entry.get("owner") or "xiaop"))
        return paths, owners

    def describe(self, limit=8):
        """给她看的一行清单：手上有哪些参考图、是谁、什么时候的。"""
        rows = []
        for entry in sorted(self.active(), key=lambda e: -float(e.get("at") or 0))[
            :limit
        ]:
            stamp = time.strftime(
                "%m-%d %H:%M", time.localtime(float(entry.get("at") or 0))
            )
            who = "我" if str(entry.get("owner")) == "xiaop" else "你"
            rows.append(
                "· %s｜%s｜%s%s"
                % (
                    entry.get("id"),
                    who,
                    entry.get("label") or "没写说明",
                    "（%s 存的）" % stamp if entry.get("at") else "",
                )
            )
        return "\n".join(rows)

    def retire(self, ref_id):
        data = self._load_library()
        hit = 0
        for entry in data["entries"]:
            if str(entry.get("id")) == str(ref_id):
                entry["active"] = False
                hit += 1
        if hit:
            self._save_library(data)
        return hit

    def anchor(self):
        """她自己那张锚定图（最新一张 owner=xiaop）。"""
        mine = [
            e
            for e in self.active()
            if str(e.get("owner")) == "xiaop" and str(e.get("name"))
        ]
        if not mine:
            return []
        newest = max(mine, key=lambda e: float(e.get("at") or 0))
        path = (self.root / str(newest["name"])).resolve()
        if path.parent != self.root.resolve() or not path.exists():
            return []
        return [path]

    async def attachments(self, event):
        """Resolve only actual current or explicitly quoted message images.

        Args:
            event: Authenticated private user event.

        Returns:
            Up to three validated local image paths.
        """
        parts = getattr(event.message_obj, "message", None) or []
        images = [part for part in parts if isinstance(part, Image)]
        if not images:
            for part in parts:
                if isinstance(part, Reply):
                    images.extend(
                        item for item in (part.chain or []) if isinstance(item, Image)
                    )
        if len(images) > 3:
            raise ValueError("too_many_references")
        paths = []
        for image in images:
            path = await asyncio.wait_for(image.convert_to_file_path(), timeout=30)
            await asyncio.to_thread(read_reference, path)
            paths.append(Path(path))
        return paths

    def save(self, paths, message_id, generated_request_key=None):
        """Replace the face anchor only after all supplied files validate.

        Args:
            paths: Real message attachment paths.
            message_id: Actual private user message identity.
            generated_request_key: Original delivered image identity, when applicable.

        Returns:
            Number of saved reference images.
        """
        if not paths or len(paths) > 3 or not message_id:
            raise ValueError("missing_reference")
        entries = []
        for path in paths:
            data, mime = read_reference(path)
            digest = hashlib.sha256(data).hexdigest()
            suffix = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[
                mime
            ]
            name = digest + "." + suffix
            (self.root / name).write_bytes(data)
            entries.append({"name": name, "sha256": digest})
        temporary = self.manifest.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {
                    "message_id": message_id,
                    "images": entries,
                    "generated_request_key": generated_request_key,
                }
            ),
            encoding="utf-8",
        )
        os.replace(temporary, self.manifest)
        # 老锚定照旧写，同时进图库：以后画双人时才找得到"她那张"。
        try:
            self.add(paths, "xiaop", "我的脸（锚定）", message_id)
        except (OSError, ValueError, KeyError):
            pass
        return len(entries)

    def remove_old(self):
        """Remove old anchor copies only after validating the current anchor.

        Returns:
            Number of obsolete reference files removed; generated originals stay intact.
        """
        keep = set(self.load())
        if not keep:
            raise ValueError("no_current_anchor")
        removed = 0
        for path in self.root.iterdir():
            if (
                re.fullmatch(r"[0-9a-f]{64}\.(?:png|jpg|webp)", path.name)
                and path.resolve() not in keep
            ):
                if path.is_symlink() or path.resolve().parent != self.root.resolve():
                    continue
                path.unlink()
                removed += 1
        return removed

    def load(self):
        """Return the verified persisted anchor; never silently skip a broken file.

        Returns:
            Saved paths or an empty list when no anchor was supplied.
        """
        from_library = self.anchor()
        if from_library:
            for path in from_library:
                read_reference(path)
            return from_library
        if not self.manifest.exists():
            return []
        value = json.loads(self.manifest.read_text(encoding="utf-8"))
        entries = value["images"]
        if not 1 <= len(entries) <= 3:
            raise ValueError("invalid_anchor")
        paths = []
        for entry in entries:
            path = (self.root / entry["name"]).resolve()
            if path.parent != self.root.resolve():
                raise ValueError("invalid_anchor_path")
            data, _ = read_reference(path)
            if hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise ValueError("anchor_changed")
            paths.append(path)
        return paths
