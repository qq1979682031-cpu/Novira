"""统一算"插件数据目录"，别再出现两边指向不同文件的情况。

优先用 paths.PLUGIN_DATA_DIR；但它依赖导入方式，按包导入时可能算错。
所以按候选项找"真实存在的那个目录"，找不到才回落到第一个。
"""

from __future__ import annotations

from pathlib import Path


def data_dir() -> Path:
    candidates = []
    try:
        import paths as _paths

        candidates.append(Path(_paths.PLUGIN_DATA_DIR))
    except Exception:
        pass
    here = Path(__file__).resolve()
    # 插件目录 = .../data/plugins/xiaop_memory
    plugin_dir = here.parent
    candidates.append(plugin_dir.parent.parent / "plugin_data" / __import__("paths").PLUGIN_NAME)
    candidates.append(plugin_dir.parent / "plugin_data" / __import__("paths").PLUGIN_NAME)
    candidates.append(plugin_dir / "plugin_data" / __import__("paths").PLUGIN_NAME)
    for cand in candidates:
        try:
            if cand.is_dir():
                return cand
        except OSError:
            continue
    return candidates[0] if candidates else plugin_dir


def conf_file(name: str) -> Path:
    return data_dir() / name
