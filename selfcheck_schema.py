"""Compare declared settings and defaults with the corresponding runtime readers."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = PLUGIN_DIR / "_conf_schema.json"

# 插件配置的读取点。别的文件（reply_config.json、rhythm_config.json 之类）
# 走的是各自的 load_config，不算在这里。
READ_PATTERNS = (
    re.compile(
        r'self\.config\.get\(\s*["\'](?P<key>[A-Za-z0-9_]+)["\']\s*,\s*(?P<default>[^)\n]+)\)'
    ),
    re.compile(
        r'self\.config\.get\(\s*["\'](?P<key>[A-Za-z0-9_]+)["\']\s*\)\s*or\s+(?P<default>[^\n,)]+)'
    ),
    re.compile(r'self\.config\.get\(\s*["\'](?P<key>[A-Za-z0-9_]+)["\']\s*\)'),
    re.compile(
        r'self\._(?:bool|int|float|str)\(\s*["\'](?P<key>[A-Za-z0-9_]+)["\']\s*,\s*(?P<default>[^)\n]+)\)'
    ),
    re.compile(
        r'plugin_conf\(\)\.get\(\s*["\'](?P<key>[A-Za-z0-9_]+)["\']\s*,\s*(?P<default>[^)\n]+)\)'
    ),
    # profile.py 那类"先读整份配置再取键"的写法：_num("fam_total_1", 15)
    re.compile(
        r'_num\(\s*["\'](?P<key>[A-Za-z0-9_]+)["\']\s*,\s*(?P<default>[^)\n]+)\)'
    ),
    re.compile(
        r'_conf\(\)\.get\(\s*["\'](?P<key>[A-Za-z0-9_]+)["\']\s*,\s*(?P<default>[^)\n]+)\)'
    ),
)

READ_PATTERNS += (
    re.compile(
        r"(?:plugin|cfg|_load_config\(\))\.get\(\s*[\"'](?P<key>background_provider_id|bot_id|persona_id)[\"']"
    ),
)

_STRING = re.compile(r'^[rRbBuU]?(["\'])(?P<body>.*)\1$')


def _literal(raw):
    """把源码里的字面量转成 Python 值；不是字面量就返回哨兵。"""
    if raw is None:
        return _NOT_LITERAL
    text = raw.strip()
    if not text:
        return _NOT_LITERAL
    if text == "True":
        return True
    if text == "False":
        return False
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    match = _STRING.match(text)
    if match:
        return match.group("body")
    return _NOT_LITERAL


class _NotLiteral:
    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return "<非字面量>"


_NOT_LITERAL = _NotLiteral()


def _routing_reads(filename, text):
    """只在共存模块追踪插件配置。按实际 get 调用展开键，不从设置页推断。"""
    tree = ast.parse(text, filename)
    source, table = {
        "coexistence.py": ("config", "OPTIONS"),
        "sharing.py": ("original", "ROLES"),
    }[filename]
    parts = {}
    for stmt in tree.body:
        if (isinstance(stmt, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == table for t in stmt.targets)):
            parts = ast.literal_eval(stmt.value)

    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and call.args
                and isinstance(call.func, ast.Attribute) and call.func.attr == "get"
                and isinstance(call.func.value, ast.Name) and call.func.value.id == source):
            continue
        key = call.args[0]
        fallback = call.args[1] if len(call.args) > 1 else None
        default = fallback.value if isinstance(fallback, ast.Constant) else _NOT_LITERAL
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            yield key.value, default, call.lineno
        elif (isinstance(key, ast.BinOp) and isinstance(key.op, ast.Add)
              and isinstance(key.left, ast.Constant) and isinstance(key.left.value, str)
              and isinstance(key.right, ast.Name)):
            # uses() 按功能表取各自的默认值，resolve() 在角色循环中共用一个默认值。
            var = key.right.id
            if table == "OPTIONS":
                if var != "part":
                    continue
                per_part = fallback is not None and ast.unparse(fallback) == "OPTIONS[part][0]"
                for part, option in parts.items():
                    yield key.left.value + part, option[0] if per_part else default, call.lineno
            else:
                for loop in ast.walk(tree):
                    if (isinstance(loop, ast.For) and isinstance(loop.iter, ast.Name)
                            and loop.iter.id == table and isinstance(loop.target, ast.Name)
                            and loop.target.id == var and call in ast.walk(loop)):
                        for part in parts:
                            yield key.left.value + part, default, call.lineno
                        break


def _read_sites():
    """扫出每个键在代码里的读取点和字面量默认值。"""
    sites = {}
    for path in PLUGIN_DIR.rglob("*.py"):
        if "__pycache__" in str(path):
            continue
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        if path.parent == PLUGIN_DIR and path.name in ("coexistence.py", "sharing.py"):
            for key, default, line_no in _routing_reads(path.name, text):
                sites.setdefault(key, []).append(
                    {"where": f"{path.name}:{line_no}", "default": default}
                )
        if (
            "self.config" not in text
            and "plugin_conf()" not in text
            and "_conf()" not in text
            and "_load_config()" not in text
            and "background_provider_id" not in text
        ):
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            for pattern in READ_PATTERNS:
                for match in pattern.finditer(line):
                    key = match.group("key")
                    raw = match.groupdict().get("default")
                    sites.setdefault(key, []).append(
                        {
                            "where": "%s:%d" % (path.relative_to(PLUGIN_DIR), line_no),
                            "default": _literal(raw),
                        }
                    )
    return sites


def _same(a, b) -> bool:
    if a is _NOT_LITERAL or b is _NOT_LITERAL:
        return True  # 有一边不是字面量就不比，免得误报
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    return a == b


def _show(value) -> str:
    if value is _NOT_LITERAL:
        return "非字面量"
    return repr(value)


def check_config_mirror() -> dict:
    """设置页的默认值 / 声明情况，和代码对不对得上。"""
    name = "配置镜像"
    try:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return {
            "name": name,
            "state": "fail",
            "detail": "设置页 schema 读不了：" + type(exc).__name__,
            "hint": "看 _conf_schema.json 有没有写坏",
        }
    if not isinstance(schema, dict):
        return {"name": name, "state": "fail", "detail": "schema 不是对象", "hint": ""}

    sites = _read_sites()
    undeclared = sorted(k for k in sites if k not in schema)
    unread = sorted(k for k in schema if k not in sites)
    drifted = []
    for key, items in sites.items():
        if key not in schema:
            continue
        declared = (
            schema[key].get("default", _NOT_LITERAL)
            if isinstance(schema[key], dict)
            else _NOT_LITERAL
        )
        for item in items:
            if item["default"] is _NOT_LITERAL:
                continue
            if not _same(item["default"], declared):
                drifted.append(
                    "%s：设置页 %s，代码 %s 于 %s"
                    % (key, _show(declared), _show(item["default"]), item["where"])
                )

    problems = []
    if drifted:
        problems.append("默认值不一致 —— " + "；".join(drifted[:5]))
    if undeclared:
        problems.append("代码在读但设置页没有 —— " + "、".join(undeclared[:8]))
    if unread:
        problems.append("设置页声明但代码没读 —— " + "、".join(unread[:8]))

    detail = (
        "；".join(problems)
        if problems
        else "已找到 %d 项设置的读取位置，可核对的默认值均一致" % len(schema)
    )
    return {
        "name": name,
        "state": "fail" if problems else "ok",
        "detail": detail,
        "hint": "请检查星芽是否已完整更新。若复查仍报错，请将本项详情发给维护者，无需手动改配置。" if problems else "",
    }


def summary() -> str:
    """命令行直接看结果用。"""
    result = check_config_mirror()
    return "[%s] %s —— %s" % (result["state"], result["name"], result["detail"])


if __name__ == "__main__":
    print(summary())
