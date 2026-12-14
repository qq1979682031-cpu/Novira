"""Detect unresolved Python names without importing the modules being checked."""

from __future__ import annotations

import ast
import builtins
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent

_BUILTINS = set(dir(builtins)) | {
    "__file__", "__name__", "__doc__", "__package__", "__spec__", "__loader__",
    "__builtins__", "__debug__",
}


def _bindings(node) -> set:
    names = set()
    for child in ast.walk(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(child.name)
        elif isinstance(child, ast.arg):
            names.add(child.arg)
        elif isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
            names.add(child.id)
        elif isinstance(child, (ast.Import, ast.ImportFrom)):
            for alias in child.names:
                names.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(child, ast.ExceptHandler) and child.name:
            names.add(child.name)
        elif isinstance(child, ast.Global):
            names.update(child.names)
        elif isinstance(child, ast.Nonlocal):
            names.update(child.names)
        elif isinstance(child, ast.comprehension):
            for sub in ast.walk(child.target):
                if isinstance(sub, ast.Name):
                    names.add(sub.id)
    return names


def _scopes(tree):
    found = []

    def visit(node, parent):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.Module)):
            found.append((node, _bindings(node), parent))
            for child in ast.iter_child_nodes(node):
                visit(child, node)
        else:
            for child in ast.iter_child_nodes(node):
                visit(child, parent)

    visit(tree, None)
    return found


def scan(root: Path) -> list[str]:
    problems: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in str(path):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"))
        except SyntaxError as exc:
            problems.append("%s:%s 语法错误 %s" % (path.name, exc.lineno, exc.msg))
            continue
        scopes = _scopes(tree)
        by_node = {id(node): (names, parent) for node, names, parent in scopes}
        for node, _names, _parent in scopes:
            visible = set()
            current = node
            while current is not None:
                entry = by_node.get(id(current))
                if not entry:
                    break
                visible |= entry[0]
                current = entry[1]
            visible |= _BUILTINS
            for child in ast.walk(node):
                if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
                    if child.id not in visible:
                        problems.append(
                            "%s:%s 用了没定义的 %s"
                            % (path.relative_to(root), getattr(child, "lineno", 0), child.id)
                        )
    seen = set()
    out = []
    for item in problems:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def check_undefined_names() -> dict:
    name = "没有用到没定义的名字"
    try:
        problems = scan(PLUGIN_DIR)
    except Exception as exc:  # noqa: BLE001 - 检查本身不能拖垮自检
        return {
            "name": name,
            "state": "fail",
            "detail": "扫描本身出错：" + type(exc).__name__,
            "hint": "",
        }
    if problems:
        return {
            "name": name,
            "state": "fail",
            "detail": "；".join(problems[:4]),
            "hint": "多半是改名或重构时漏了一处；补上定义或改掉引用",
        }
    return {
        "name": name,
        "state": "ok",
        "detail": "全部模块里没有裸用的未定义名字",
        "hint": "",
    }


if __name__ == "__main__":
    print(check_undefined_names())
