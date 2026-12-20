"""Offline release checks. This approximates past review findings, not Cloud's internal rules."""

from __future__ import annotations

import ast
from collections import defaultdict, deque
import json
from pathlib import Path
import re
import sys
import zipfile

BAD_NAME = re.compile(
    r"(?i)(^|/)(\.git|\.env|__pycache__|data|logs?|\.ruff_cache)(/|$)|\.(?:sqlite3?|db(?:-wal|-shm)?|pyc|pyo|log|jsonl|bak|pem|key)$|(?:^|/)(?:history|voice_state|reply_config|abilities_config|import_sources|settings_runtime|persona_choice|energy_config)\.json$"
)
SYNC = re.compile(
    r"(?:httpx|requests)(?:\.(?:Client|Session))?\.(?:post|get|patch|request|head|put|delete|send|stream)|urllib\.request\.urlopen|urllib\.request\.build_opener\.open|time\.sleep|subprocess\.(?:run|call|check_output|check_call)|socket\.create_connection"
)
EXTENSIONS = (".py", ".md", ".js", ".html", ".css", ".json", ".txt", ".yaml", ".yml")


def local_nodes(n):
    todo = list(n.body)
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(
            node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        ):
            todo.extend(ast.iter_child_nodes(node))


def aliases(nodes, mod):
    names = {}
    for n in nodes:
        if isinstance(n, ast.ImportFrom):
            base = (mod.split(".")[: -n.level] if n.level else []) + (
                [n.module] if n.module else []
            )
            for a in n.names:
                names[a.asname or a.name] = ".".join(base + [a.name])
        elif isinstance(n, ast.Import):
            for a in n.names:
                names[a.asname or a.name.split(".")[0]] = (
                    a.name if a.asname else a.name.split(".")[0]
                )
    return names


def name(node, env):
    if isinstance(node, ast.Name):
        return env.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return name(node.value, env) + "." + node.attr
    if isinstance(node, ast.Call):
        return name(node.func, env)
    return ""


def logger_issues(tree, path):
    """Check imports even in sync workers that have no async caller."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [item.name for item in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = [node.module or ""]
            if (node.level or node.module != "astrbot.api") and any(
                item.name == "logger" for item in node.names
            ):
                yield f"{path}:{node.lineno} use 'from astrbot.api import logger'"
                continue
        else:
            continue
        if any(m.split(".")[0] in ("logging", "loguru") for m in modules):
            yield f"{path}:{node.lineno} use 'from astrbot.api import logger'"


def graph(files, *, strict_network=False):
    """Trace sync paths, plus direct blocking HTTP calls in plugin workers at release."""
    findings = []
    defs = {}
    modules = {}
    imports = {}

    def collect(parent, prefix, mod):
        for node in local_nodes(parent):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                q = prefix + "." + node.name
                defs[q] = (mod, node, prefix)
                collect(node, q, mod)

    for path, body in files.items():
        if not path.endswith(".py") or path.startswith(("tests/", "tools/")):
            continue
        tree = ast.parse(body, filename=path)
        findings.extend(logger_issues(tree, path))
        mod = path[:-3].replace("/", ".")
        modules[mod] = path
        imports[mod] = aliases(local_nodes(tree), mod)
        collect(tree, mod, mod)
    edges = defaultdict(list)
    danger = {}
    roots = []
    for q, (mod, fn, parent) in defs.items():
        if isinstance(fn, ast.ClassDef):
            continue
        if isinstance(fn, ast.AsyncFunctionDef):
            roots.append(q)
        env = {
            **imports[mod],
            **aliases(local_nodes(fn), mod),
            "self": parent,
            "cls": parent,
        }
        nodes = sorted(local_nodes(fn), key=lambda x: getattr(x, "lineno", 0))
        for node in nodes:
            if isinstance(node, ast.withitem):
                target, value = node.optional_vars, node.context_expr
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                target, value = (
                    node.targets[0] if isinstance(node, ast.Assign) else node.target,
                    node.value,
                )
            else:
                continue
            if isinstance(target, ast.Name):
                val = name(value, env)
                if val and not val.endswith("Missing"):
                    env[target.id] = val
        for node in nodes:
            if not isinstance(node, ast.Call):
                continue
            call = name(node.func, env)
            place = f"{modules[mod]}:{node.lineno} {fn.name}"
            if (SYNC.fullmatch(call) or call in ("opener.open", "urlopen", "asyncio.run")
                    or call.endswith("model_http.in_worker")):
                danger.setdefault(q, []).append(place + " -> " + call)
            # Cloud also flags raw sync requests even when the immediate caller
            # offloads its work. Panel-only probes are checked by reachability.
            if strict_network and not mod.startswith("panel.") and (
                call in ("urllib.request.urlopen", "urlopen")
                or (SYNC.fullmatch(call) and call.startswith(("httpx.", "requests."))
                    and ".Client." not in call and ".Session." not in call)
            ):
                findings.append(place + " -> blocking HTTP in plugin worker: " + call)
            if call == "asyncio.to_thread" and node.args:
                target = name(node.args[0], env)
                for opt in (parent + "." + target, mod + "." + target, target):
                    if opt in defs and isinstance(defs[opt][1], ast.AsyncFunctionDef):
                        findings.append(place + " -> to_thread received coroutine " + target)
                        break
            # Dependency-injected MemoryStore instances are not module imports.
            if call.startswith("store.") or ".store." in call:
                method = call.split(".")[-1]
                candidate = "memory_store.MemoryStore." + method
                if candidate in defs:
                    call = candidate
            for dst in (q + "." + call, parent + "." + call, mod + "." + call, call):
                if dst in defs:
                    if isinstance(defs[dst][1], ast.FunctionDef):
                        edges[q].append((place, dst))
                    break
    for root in roots:
        seen = set()
        pending = deque([(root, [])])
        while pending:
            cur, stack = pending.popleft()
            if cur in seen:
                continue
            seen.add(cur)
            for d in danger.get(cur, []):
                findings.append(" -> ".join(stack + [d]))
            for loc, other in edges[cur]:
                pending.append((other, stack + [loc]))
    return findings


def check(files):
    issues = graph(files, strict_network=True)
    for path, raw in files.items():
        if (
            BAD_NAME.search(path)
            or ".." in Path(path).parts
            or Path(path).is_absolute()
        ):
            issues.append("runtime or unsafe entry: " + path)
        if path.endswith(EXTENSIONS):
            text = raw.decode("utf-8-sig")
            if re.search(
                r"(?i)sk-[a-zA-Z0-9_-]{30,}|-----BEGIN (?:RSA |OPENSSH )?PRIVATE KEY-----|[A-Z]:[\\/]Users[\\/][^\\/\s]+[\\/]",
                text,
            ):
                issues.append("possible credential or local user path: " + path)
        if path.endswith(".py") and not path.startswith(("tests/", "tools/")):
            for idx, line in enumerate(text.splitlines(), 1):
                if re.search(
                    r"gettempdir\(\).*novira_data|(?:__file__|PLUGIN_DIR|Path\.cwd\(\)).*\.(?:db|jsonl|log)['\"]",
                    line,
                ):
                    if (
                        line.strip().startswith("legacy = ")
                        and "shutil.copy2(legacy, target)" in text
                        and not re.search(
                            r"legacy\.(?:open\([\"'](?:w|a)|write_|touch)", text
                        )
                    ):
                        continue
                    issues.append(f"review persistent path: {path}:{idx}")
    meta = files["metadata.yaml"].decode("utf-8-sig")
    version = re.search(r"^version:\s*([\d.]+)", meta, re.M)[1]
    if not re.search(r"^name:\s*novira\s*$", meta, re.M):
        issues.append("invalid plugin name")
    for file in ["README.md", "CHANGELOG.md"]:
        current = re.search(
            r"\bv([0-9]+\.[0-9]+\.[0-9]+)\b", files[file].decode("utf-8-sig")
        )
        if not current or current[1] != version:
            issues.append(file + " stale")
    for file in ("panel/web/changelog.json", "panel/web/changelog.detailed.json"):
        log = json.loads(files[file])
        if log["version"] != version or log["entries"][0]["title"] != "v" + version:
            issues.append(file + " stale")
    for file in (
        "main.py",
        "_conf_schema.json",
        "panel/server.py",
        "LICENSES/three-MIT.txt",
        "THIRD_PARTY_NOTICES.md",
    ):
        if file not in files:
            issues.append("missing: " + file)
    json.loads(files["_conf_schema.json"])
    return issues


def archive(path):
    with zipfile.ZipFile(path) as z:
        if z.testzip() or len(set(z.namelist())) != len(z.namelist()):
            raise ValueError("invalid archive")
        if not all(
            n.startswith("novira/") and "\\" not in n and ".." not in n.split("/")
            for n in z.namelist()
        ):
            raise ValueError("invalid root")
        return {
            n.split("/", 1)[1]: z.read(n) for n in z.namelist() if not n.endswith("/")
        }


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    if len(sys.argv) > 1:
        files = archive(sys.argv[1])
    else:
        files = {
            x.relative_to(root).as_posix(): x.read_bytes()
            for x in root.rglob("*")
            if x.is_file() and ".git" not in x.parts and ".ruff_cache" not in x.parts
        }
    issues = check(files)
    print(f"{len(files)} files; {len(issues)} findings")
    for issue in issues:
        print(issue)
    sys.exit(bool(issues))
