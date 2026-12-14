"""Persist only the emotion presentation for storage-restricted plugin frames."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

_view_lock = threading.Lock()


def preference(design: str | None = None, *, data_dir: Path | None = None) -> dict:
    """Read or atomically save a validated display-only preference.

    Args:
        design: Presentation to save, or None to read the existing choice.
        data_dir: Explicit directory for isolated tests, otherwise plugin data.

    Returns:
        The saved presentation or an explicit read/write error.
    """
    allowed = ("orbital", "spectrum", "constellation")
    if design is not None and design not in allowed:
        return {"ok": False, "error": "展示样式无效"}
    if data_dir is None:
        from . import paths

        data_dir = paths.PLUGIN_DATA_DIR
    target = Path(data_dir) / "emotion_view.json"
    if design is None:
        try:
            with _view_lock:
                saved = json.loads(target.read_text(encoding="utf-8"))
            if saved.get("design") not in allowed:
                raise ValueError("invalid_design")
            return {"ok": True, "design": saved["design"]}
        except FileNotFoundError:
            return {"ok": True, "design": "constellation"}
        except (OSError, ValueError, AttributeError):
            return {"ok": False, "error": "外观偏好读取失败"}
    temporary = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix="emotion-view-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            json.dump({"design": design}, stream)
            stream.write("\n")
        with _view_lock:
            os.replace(temporary, target)
        return {"ok": True, "design": design}
    except OSError:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        return {"ok": False, "error": "外观偏好保存失败"}
