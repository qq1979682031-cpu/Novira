"""Local health checks and bounded, explicit repair actions."""

from __future__ import annotations

import json
import os
import sqlite3
import time
import socket
import subprocess
import threading
import uuid
import urllib.request
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

try:
    from . import paths
except ImportError:
    import paths

ROOT = paths.PLUGIN_DATA_DIR
HISTORY = ROOT / "repair_history.jsonl"
LOCK = threading.Lock()
VOICE = {
    9997: ("breeze_tts", "语音合成"),
    9999: ("stt_server", "语音转写"),
}
ACTIONS = {
    "backup": "创建并校验备份",
    "voice": "启动缺失的语音服务",
    "semantic": "启动语义检索",
    "schema": "备份后补建辅助表",
    "loops": "恢复已停止的任务",
    "pact": "重新生成表达理解",
}
SAFE = {"backup", "voice", "semantic"}


def load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def config():
    return load(paths.PLUGIN_CONFIG)


def astr():
    return load(paths.ASTROBOT_ROOT / "data/cmd_config.json")


def panel_url():
    port = int(os.environ.get("NEBULA_PORT") or config().get("panel_port") or 3220)
    return f"http://127.0.0.1:{port}"


def semantic_url():
    return str(config().get("semantic_url") or "http://127.0.0.1:6193").rstrip("/")


def item(name, state, detail, hint="", action=None):
    result = dict(name=name, state=state, detail=detail, hint=hint)
    if action and state in ("warn", "fail"):
        result.update(action=action, action_label=ACTIONS[action], safe=action in SAFE)
    return result


def service_check():
    name = "机器人连接端口"
    ports = {
        int(p["ws_reverse_port"])
        for p in astr().get("platform", [])
        if p.get("enable") and p.get("type") == "aiocqhttp" and p.get("ws_reverse_port")
    }
    if not ports:
        return item(name, "off", "没有启用需要检查的 OneBot 反向连接端口")
    down = [str(port) for port in sorted(ports) if not online(port)]
    if down:
        return item(
            name,
            "fail",
            "未监听端口 " + "、".join(down),
            "请在 AstrBot 的机器人设置中核对连接方式和端口。",
        )
    return item(name, "ok", f"{len(ports)} 个已配置端口正在监听")


def online(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.6):
            return True
    except OSError:
        return False


def probe(url, semantic=False):
    if urlsplit(url).scheme not in ("http", "https"):
        return False
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url + "/health", timeout=2) as resp:
            if resp.status != 200:
                return False
            if not semantic:
                return True
            data = json.loads(resp.read(65536))
            if not isinstance(data, dict) or not data.get(
                "ok", data.get("status") in ("ok", "healthy")
            ):
                return False
            if data.get("db") and urlsplit(url).hostname in (
                "localhost",
                "127.0.0.1",
                "::1",
            ):
                return Path(data["db"]).resolve() == paths.MEMORY_DB.resolve()
            return True
    except (OSError, ValueError, TypeError):
        return False


def semantic_check():
    name = "语义检索"
    if not config().get("semantic_enabled", True):
        return item(name, "off", "已关闭语义检索")
    url = semantic_url()
    if probe(url, True):
        return item(name, "ok", "已配置的检索服务健康检查通过")
    local = url in ("http://127.0.0.1:6193", "http://localhost:6193")
    return item(
        name,
        "fail",
        "检索服务没有通过检查",
        "请核对语义服务地址和使用的记忆库。",
        "semantic" if local and not online(6193) else None,
    )


def voice_ports():
    cfg, host = config(), astr()
    if cfg.get("coexist_mode") != "完整模式" and not cfg.get("coexist_voice", True):
        return []
    ports = (
        [9997]
        if host.get("provider_tts_settings", {}).get("enable", True)
        else []
    )
    if host.get("provider_stt_settings", {}).get("enable", False):
        ports.append(9999)
    return ports


def voice_check():
    name = "配套语音服务"
    ports = voice_ports()
    if not ports:
        return item(name, "off", "当前没有启用配套语音服务")
    missing = [p for p in ports if not probe("http://127.0.0.1:%d" % p)]
    if not missing:
        return item(name, "ok", "、".join(VOICE[p][1] for p in ports) + "可用")
    return item(
        name,
        "fail",
        "未响应的服务有 " + "、".join(VOICE[p][1] for p in missing),
        "请检查配套语音服务是否已安装。已占用的端口不会被强制重启。",
        "voice" if any(not online(p) for p in missing) else None,
    )


def read_db(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=4)


def tables(path):
    with closing(read_db(path)) as con:
        return {
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }


def backup_check():
    root = paths.backup_dir()
    latest = max(
        root.glob("memory_*.db"), key=lambda p: p.stat().st_mtime, default=None
    )
    if not latest:
        return item(
            "记忆备份",
            "warn",
            "尚未找到本安装的备份",
            "建议先创建一份可用的记忆库副本。",
            "backup",
        )
    try:
        with closing(read_db(latest)) as con:
            if con.execute("PRAGMA quick_check").fetchone()[
                0
            ] != "ok" or "memories" not in tables(latest):
                raise sqlite3.DatabaseError
    except sqlite3.Error:
        return item(
            "记忆备份",
            "fail",
            "最新备份未通过完整性检查",
            "保留原文件，再创建一份新备份。",
            "backup",
        )
    age = (time.time() - latest.stat().st_mtime) / 86400
    return item(
        "记忆备份",
        "warn" if age > 7 else "ok",
        f"最近一次备份在 {max(0, age):.1f} 天前，已通过完整性检查",
        "建议至少每周备份一次。" if age > 7 else "",
        "backup",
    )


def backup():
    root = paths.backup_dir()
    root.mkdir(parents=True, exist_ok=True)
    out = root / (
        "memory_" + time.strftime("%Y%m%d-%H%M%S") + "_" + uuid.uuid4().hex[:8] + ".db"
    )
    tmp = out.with_suffix(".partial")
    try:
        with (
            closing(read_db(paths.MEMORY_DB)) as src,
            closing(sqlite3.connect(tmp)) as dst,
        ):
            src.backup(dst)
            if dst.execute("PRAGMA quick_check").fetchone()[
                0
            ] != "ok" or "memories" not in tables(tmp):
                raise sqlite3.DatabaseError
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return out


def structure_check():
    have = tables(paths.MEMORY_DB)
    if "memories" not in have:
        return item(
            "记忆库结构",
            "fail",
            "未找到主记忆表",
            "先确认正在使用哪个数据库。请勿新建空库覆盖。",
        )
    missing = {
        "memory_eval",
        "memory_audit",
        "memory_fact_revisions",
        "memory_evidence_check",
    } - have
    if missing:
        return item(
            "记忆库结构",
            "fail",
            f"缺少 {len(missing)} 张辅助表",
            "可补建缺失表，无法找回已丢失的历史内容。",
            "schema",
        )
    return item("记忆库结构", "ok", "核心记忆表和辅助表已就绪")


def pact_check():
    data = load(ROOT / "speech_understanding.json")
    n = int(data.get("fail_count", 0))
    if n:
        return item(
            "表达理解",
            "fail" if n >= 3 else "warn",
            f"已连续失败 {n} 次",
            "重试会使用当前模型，可能产生用量。原有的规则和记忆会保留。",
            "pact",
        )
    if not data.get("built_at"):
        return item("表达理解", "wait", "尚未生成表达偏好，等待人设和相关反馈")
    import speech_pact as pact

    snap, _ = pact._inputs(str(paths.MEMORY_DB))
    if data.get("basis") != pact._basis(snap, data.get("source_versions", {})):
        return item(
            "表达理解",
            "warn",
            "已有理解需要更新",
            "后台将重新核对，手动重试可能产生模型用量。",
            "pact",
        )
    if (data.get("meaning") or data.get("wording_boundaries")) and not pact.collect(
        str(paths.MEMORY_DB), time.time()
    ):
        return item(
            "表达理解",
            "warn",
            "已生成的理解未通过来源核对",
            "请重新核对表达要求，可能产生模型用量。",
            "pact",
        )
    if data.get("input_version") != pact._snapshot_digest(snap):
        return item("表达理解", "wait", "已有理解可用，正在等待核对新增资料")
    return item("表达理解", "ok", "表达要求已同步，最近一次生成成功")


def claims_check():
    from collections import deque

    path = ROOT / "reply_receipts.jsonl"
    if not path.exists():
        return item("动作核对", "wait", "暂无动作核对记录")
    with path.open(encoding="utf8", errors="replace") as f:
        tail = list(deque(f, maxlen=50))
    recent = []
    for line in tail:
        try:
            row = json.loads(line)
            if row.get("at", 0) > time.time() - 86400 and row.get("event") in (
                "claim_check_unavailable",
                "claim_checked",
            ):
                recent.append(row["event"])
        except (ValueError, AttributeError, TypeError):
            pass
    if not recent:
        return item("动作核对", "wait", "最近一天暂无需要核对的回复")
    if recent[-1] == "claim_check_unavailable":
        return item(
            "动作核对",
            "fail" if recent[-3:] == ["claim_check_unavailable"] * 3 else "warn",
            "最近一次动作核对未返回有效判断",
            "请检查当前模型连接和响应时间，再观察下一次动作核对。",
        )
    return item("动作核对", "ok", "最近一次动作核对已完成")


def recover_tasks(plugin):
    """Run on the bot event loop. Only restart a terminated task already owned by this instance."""
    import asyncio

    req = ROOT / "recover_loops.json"
    if not req.exists():
        return
    stamp = load(req)
    req.unlink(missing_ok=True)
    if time.time() - float(stamp.get("at", 0)) > 90 or not plugin._bool(
        "enabled", True
    ):
        return
    from loop_health import EXPECTED
    import coexistence

    for key in EXPECTED:
        name = "maint" if key == "maintenance" else key
        attr = "_" + name + "_task"
        task = getattr(plugin, attr, None)
        if task is None or not task.done():
            continue
        if key == "extract" and not coexistence.extracting(plugin.config):
            continue
        if key == "maintenance" and not plugin._bool("maintenance_enabled", True):
            continue
        factory = getattr(plugin, "_" + key + "_loop", None)
        if factory:
            setattr(plugin, attr, asyncio.create_task(factory()))


def launch(service):
    if os.name != "nt":
        return False
    return (
        subprocess.run(
            [
                str(Path(os.environ["SystemRoot"]) / "System32/schtasks.exe"),
                "/Run",
                "/TN",
                "XiaoP-Service-" + service,
            ],
            timeout=6,
            creationflags=subprocess.CREATE_NO_WINDOW,
            capture_output=True,
        ).returncode
        == 0
    )


def apply_action(action):
    if action == "backup":
        backup()
    elif action == "schema":
        backup()
        from memory_store import MemoryStore

        MemoryStore(str(paths.MEMORY_DB))
    elif action in ("voice", "semantic"):
        tasks = (
            {p: VOICE[p][0] for p in voice_ports()}
            if action == "voice"
            else {6193: "memory_search"}
        )
        for port, name in tasks.items():
            if not online(port):
                launch(name)
    elif action in ("loops", "pact"):
        target = ROOT / (
            "recover_loops.json" if action == "loops" else "retry_speech.json"
        )
        if target.exists() and time.time() - target.stat().st_mtime < 60:
            return
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps({"at": time.time()}), encoding="utf8")
        os.replace(tmp, target)
    else:
        raise ValueError


def run_repair(checker, action, confirm):
    if action not in {*ACTIONS, "safe"} or (
        action not in SAFE | {"safe"} and confirm is not True
    ):
        raise ValueError("invalid_action")
    if not LOCK.acquire(blocking=False):
        return {"ok": False, "reason": "正在处理上一次请求，请稍后重新检查。"}
    try:
        results = []
        for key in sorted(SAFE) if action == "safe" else [action]:
            check = {
                "backup": backup_check,
                "schema": structure_check,
                "voice": voice_check,
                "semantic": semantic_check,
                "pact": pact_check,
                "loops": checker.check_loop_health,
            }[key]
            before = check()
            if before.get("action") != key:
                continue
            state = "failed"
            try:
                apply_action(key)
                deadline = time.monotonic() + (
                    {"voice": 40, "semantic": 40, "loops": 14, "pact": 15}.get(key, 0)
                )
                while True:
                    after = check()
                    if after["state"] == "ok":
                        state = "ok"
                        break
                    if time.monotonic() >= deadline:
                        if key in ("loops", "pact"):
                            state = "pending"
                        break
                    time.sleep(1)
            except Exception:
                state = "failed"
            record = dict(at=time.time(), action=key, label=ACTIONS[key], outcome=state)
            results.append(record)
            ROOT.mkdir(parents=True, exist_ok=True)
            with HISTORY.open("a", encoding="utf8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        return {"ok": True, "results": results}
    finally:
        LOCK.release()


def history():
    from collections import deque

    try:
        with HISTORY.open(encoding="utf8") as f:
            return [json.loads(line) for line in reversed(deque(f, maxlen=12))]
    except (ValueError, OSError):
        return []
