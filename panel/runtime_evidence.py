"""Read bounded local evidence without executing plugin work or changing data."""

import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

ZONE = dt.timezone(dt.timedelta(hours=8))
_TASK_CACHE = {"at": 0, "data": None}


def read_json(path):
    """Read a local JSON object, returning no credentials to callers."""
    try:
        result = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return result if isinstance(result, dict) else {}
    except (OSError, ValueError):
        return {}


def tail_json(path, limit=1500):
    """Read complete records from a bounded file tail."""
    try:
        with Path(path).open("rb") as stream:
            size = stream.seek(0, 2)
            start = max(0, size - 1024 * 1024)
            stream.seek(start)
            if start:
                stream.readline()
            lines = stream.read().splitlines()[-limit:]
        rows = []
        for line in lines:
            try:
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
            except (ValueError, UnicodeError):
                continue
        return rows
    except OSError:
        return []


def stamp(value):
    """Normalize a recorded time without inventing a missing timestamp."""
    try:
        if isinstance(value, (int, float)) or str(value).replace(".", "", 1).isdigit():
            return float(value)
        date = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return date.replace(tzinfo=ZONE).timestamp() if date.tzinfo is None else date.timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return 0.0


def clean(value):
    """Bound display text and redact common credential representations."""
    text = str(value or "")
    text = re.sub(r"(?i)(bearer\s+|sk-)[A-Za-z0-9._-]+", "[已隐藏]", text)
    text = re.sub(r"(?i)((?:api[_-]?key|access_token|token|cookie|skey|p_skey)\s*[:=]\s*)[^\s,;]+", r"\1[已隐藏]", text)
    return text[:220]


def record(key, title, state="unknown", headline="暂无执行记录", detail="", at=None, source="", link="", now=None):
    """Describe the exact evidence level independently of feature switches."""
    timestamp = stamp(at)
    current = time.time() if now is None else now
    old = bool(timestamp and current - timestamp > 36 * 3600)
    return {"key": key, "title": title, "state": state, "headline": clean(headline),
            "detail": clean(detail), "at": timestamp or None, "source": source,
            "link": link, "stale": old}


def ability_result(key, title, rows, field, error_field, now):
    """Keep explicit decisions, pending approval and execution failures distinct."""
    matches = [row for row in rows if field in row or error_field in row]
    if not matches:
        return record(key, title, detail="未找到这项能力的处理记录；不能据此判断有没有运行。", source="能力执行记录", now=now)
    latest = max(matches, key=lambda row: stamp(row.get("at")))
    if error_field in latest:
        return record(key, title, "failed", "最近一次执行报错", latest[error_field], latest.get("at"), "能力执行记录", now=now)
    result = latest[field]
    if not isinstance(result, dict):
        return record(key, title, "recorded", "有浏览记录", "记录仅证明已取到动态，不证明已评论或发布。", latest.get("at"), "能力执行记录", now=now)
    reason = result.get("reason") or result.get("note") or ""
    if result.get("action") == "keep":
        state, headline = "choice", "她决定保留原签名"
    elif result.get("pending") is True:
        state, headline = "waiting", "内容已准备，等待你确认"
    elif result.get("ok") is True:
        state, headline = "done", "更新已成功" if key == "signature" else "已发布成功"
    elif reason in {"今天配额已满", "自动说说关着", "没有可用素材，本轮不发", "这次抽签没中，跳过", "内容里带隐私，拦下了"} or str(reason).startswith("还没到今天的时段"):
        state, headline = "waiting", "本轮没有发布"
    elif reason == "本轮未选出要发布的说说":
        state, headline = "recorded", "本轮未形成发布内容"
        reason = "记录没有区分主动放弃和生成问题，暂不能判定原因。"
    else:
        state, headline = "failed" if result.get("ok") is False else "unknown", "本次未完成"
    return record(key, title, state, headline, reason, latest.get("at"), "能力执行记录", "/settings", now)


def diary_task(now):
    """Inspect the actual Windows task registration, never start or modify it."""
    if os.name != "nt":
        return {"checked": False, "reason": "此环境无法核验 Windows 定时任务。"}
    if now - _TASK_CACHE["at"] < 30 and _TASK_CACHE["data"] is not None:
        return _TASK_CACHE["data"]
    command = (
        "$ErrorActionPreference='Stop'; "
        "$t = Get-ScheduledTask -TaskName 'NoviraDiary' -ErrorAction SilentlyContinue; "
        "if (-not $t) { $t = Get-ScheduledTask -TaskName 'XiaoP-NightlyDiary' -ErrorAction SilentlyContinue }; "
        "if (-not $t) { $t = Get-ScheduledTask -ErrorAction SilentlyContinue | "
        "Where-Object { (($_.Actions | ForEach-Object { [string]$_.Execute + ' ' + [string]$_.Arguments }) -join ' ') -match '生成日记|nightly_diary' } | "
        "Select-Object -First 1 }; "
        "if (-not $t) { throw 'no diary task' }; "
        "$i=$t|Get-ScheduledTaskInfo; "
        "[pscustomobject]@{state=[string]$t.State;last_result=$i.LastTaskResult;last_run=$i.LastRunTime.ToString('o');next_run=$i.NextRunTime.ToString('o');name=[string]$t.TaskName}|ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command], capture_output=True, timeout=4, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
        data = json.loads(result.stdout.decode("utf-8-sig")) if result.returncode == 0 else {}
        data = {"checked": True, **data} if data else {"checked": False, "reason": "未能读取定时任务登记，日记落库记录仍可查看。"}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        data = {"checked": False, "reason": "定时任务核验未完成，不能确认下次是否会执行。"}
    _TASK_CACHE.update(at=now, data=data)
    return data


def collect(db, plugin_dir, data_dir, now=None, check_task=True):
    """Collect witnessed outcomes and waiting work using read-only sources.

    Args:
        db: Existing memory database path.
        plugin_dir: Plugin source directory.
        data_dir: Plugin runtime data directory.
        now: Optional clock value for deterministic validation.
        check_task: Whether to inspect the registered diary task.

    Returns:
        Sanitized records, loop evidence and current waiting counts.
    """
    current = time.time() if now is None else now
    plugin, data = Path(plugin_dir), Path(data_dir)
    items, alerts, gaps = [], [], []
    loop_data = read_json(data / "loop_health.json").get("loops", {})
    names = {"reply_shadow": "回复检查", "proactive": "主动消息", "study": "自主查阅", "energy": "精力更新", "waiting": "等待与追问", "extract": "记忆提取", "maintenance": "记忆维护", "abilities": "空间与签名"}
    loops = []
    for key, label in names.items():
        value = loop_data.get(key) or {}
        last = stamp(value.get("last_ok"))
        age = current - last if last else None
        interval = max(1, float(value.get("interval") or 60))
        state = "failed" if value.get("error") else "recent" if age is not None and -60 <= age <= max(120, interval * 3) else "unknown"
        loops.append({"key": key, "title": label, "state": state, "at": last or None, "interval": interval, "reason": clean(value.get("error"))})
        if state != "recent":
            alerts.append({"state": state, "title": label + ("最近检查报错" if state == "failed" else "未见近期检查记录"), "detail": clean(value.get("error")) or "这不是业务失败结论，请结合该项最近一次结果查看。", "link": "/selfcheck"})
    history = read_json(plugin / "reply/history.json")
    sent = [turn for turns in history.values() if isinstance(turns, list) for turn in turns if isinstance(turn, dict) and turn.get("role") == "assistant" and turn.get("text")]
    latest = max(sent, key=lambda row: stamp(row.get("at")), default={})
    items.append(record("reply", "聊天回复", "recorded" if latest else "unknown", "最近有回复留档" if latest else "暂无回复记录", "回复文本已留在历史中；单靠历史记录不能确认完整发送链路或对方已读。" if latest else "对话总数不能替代发送结果。", latest.get("at"), "回复历史记录", "/trace", current))
    ability_rows = tail_json(data / "abilities_log.jsonl", limit=10000)
    items.append(ability_result("qzone", "空间说说", ability_rows, "qzone_daily", "qzone_error", current))
    items.append(ability_result("signature", "QQ 签名", ability_rows, "signature", "signature_error", current))
    items.append(ability_result("browse", "浏览空间", ability_rows, "qzone_feed", "qzone_feed_error", current))
    proactive_config = read_json(plugin / "proactive/live_config.json")
    log_path = Path(proactive_config.get("live_log_path") or "live_log.jsonl")
    if not log_path.is_absolute():
        log_path = plugin / "proactive" / log_path
    proactive_rows = tail_json(log_path)
    latest = max((row for row in proactive_rows if "sent" in row), key=lambda row: stamp(row.get("at")), default={})
    state = "done" if latest.get("sent") is True else "waiting" if latest.get("eligible") is False else "unknown"
    headline = "已主动发出消息" if state == "done" else "本轮条件未满足" if state == "waiting" else "尚无可确认的发送结果"
    items.append(record("proactive", "主动联系", state, headline, latest.get("reason") or "未找到明确的发送结果。", latest.get("at"), "主动联系处理记录", "/status", current))
    task = diary_task(current) if check_task else {"checked": False, "reason": "本次未核验任务登记。"}
    try:
        with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as con:
            con.row_factory = sqlite3.Row

            def rows(sql):
                try:
                    return [dict(row) for row in con.execute(sql).fetchall()]
                except sqlite3.Error:
                    gaps.append("部分数据库记录不可读，相关项目不作正常运行判断。")
                    return []

            memory = rows("SELECT id,created_at FROM memories WHERE source='auto' ORDER BY id DESC LIMIT 1")
            one = memory[0] if memory else {}
            jobs = rows("SELECT j.state,COUNT(*) AS n FROM memory_retry_jobs j WHERE NOT EXISTS (SELECT 1 FROM source_tasks t WHERE t.task_key=j.ledger_task_key AND t.status IN ('done','skipped','failed','cancelled','superseded')) GROUP BY j.state")
            items.append(record("memory", "记忆提取与保存", "done" if one else "unknown", "有自动记忆落库" if one else "暂无自动入库记录", "最近保存的记忆 #" + str(one["id"]) + "；只证明这一条已保存，不代表每句都应记住。" if one else "没有记录不能推断提取成功或失败。", one.get("created_at"), "自动记忆记录", "/overview", current))
            for group in jobs:
                if group["state"] in {"deferred", "unknown_request"} and group["n"]:
                    pending = rows("SELECT j.id,j.kind,j.state,j.updated_at,j.budget_reason,j.budget_next_at,j.due_at FROM memory_retry_jobs j WHERE j.state='" + group["state"] + "' AND NOT EXISTS (SELECT 1 FROM source_tasks t WHERE t.task_key=j.ledger_task_key AND t.status IN ('done','skipped','failed','cancelled','superseded')) ORDER BY j.updated_at DESC LIMIT 50")
                    evidence = [{"id": row["id"], "kind": clean(row["kind"]), "reason": clean(row.get("budget_reason")) or "任务记录没有说明具体原因", "at": stamp(row.get("updated_at")) or None, "due_at": stamp(row.get("budget_next_at") or row.get("due_at")) or None} for row in pending]
                    alerts.append({"state": "unknown" if group["state"] == "unknown_request" else "waiting", "title": f"记忆任务有 {group['n']} 项" + ("结果未知" if group["state"] == "unknown_request" else "延期等待"), "detail": "结果未知的请求应先核对，不能直接认定失败或自动重发。" if group["state"] == "unknown_request" else "展开可看每项的记录原因和原计划时间；原计划不代表届时一定会执行。", "link": "/budget", "records": evidence})
            learning = rows("SELECT state,decision,reason,updated_at FROM dialogue_learning_jobs ORDER BY updated_at DESC LIMIT 1")
            one = learning[0] if learning else {}
            state = "done" if one.get("state") == "complete" else "waiting" if one.get("state") in {"deferred", "pending", "queued"} else "unknown"
            items.append(record("learning", "相处理解", state, "本轮理解处理已完成" if state == "done" else "理解记录待核对", "本轮没有需要新增的理解。" if one.get("reason") == "no_learning_signal" else one.get("reason") or "没有足够记录判断；完成处理也不代表已经学会。", one.get("updated_at"), "相处学习任务", "/learning", current))
            study = rows("SELECT topic,at FROM self_study ORDER BY id DESC LIMIT 1")
            one = study[0] if study else {}
            items.append(record("study", "自主查阅", "recorded" if one else "unknown", "有查阅后留下的记录" if one else "暂无查阅记录", one.get("topic") or "没有记录时不推断她最近查过东西。", one.get("at"), "自主学习落库记录", "/lessons", current))
            promises = rows("SELECT state,COUNT(*) AS n FROM commitments GROUP BY state")
            counts = {row["state"]: row["n"] for row in promises}
            open_count = sum(counts.get(key, 0) for key in ["pending", "mentioned"])
            newest = rows("SELECT state,last_mention_at FROM commitments ORDER BY last_mention_at DESC,id DESC LIMIT 1")
            at = newest[0].get("last_mention_at") if newest else None
            items.append(record("commitments", "约定跟进", "waiting" if open_count else "recorded" if counts else "unknown", f"{open_count} 项约定待跟进" if open_count else "目前没有待跟进约定" if counts else "暂无约定记录", f"已完成 {counts.get('fulfilled', 0)} 项；此处按约定库状态展示，不代表提醒任务已成功发送。", at, "约定状态记录", "/wishes", current))
            runs = rows("SELECT r.status,r.started_at,r.finished_at,r.error,d.id AS saved FROM diary_schedule_runs r LEFT JOIN diary d ON d.id=r.diary_id ORDER BY r.date DESC LIMIT 1")
            one = runs[0] if runs else {}
            complete = one.get("status") == "complete" and one.get("saved") is not None
            state = "done" if complete else "failed" if one.get("status") in {"failed", "error"} else "unknown"
            note = "有执行结束记录，并核对到日记已写入。" if complete else one.get("error") or "没有可确认的日记落库结果。"
            if task.get("checked"):
                note += " 定时任务：" + {"Ready": "已登记待运行", "Running": "运行中", "Disabled": "已禁用"}.get(task.get("state"), "状态待核对") + "。"
                next_at = stamp(task.get("next_run"))
                if next_at > current:
                    note += " 下次计划 " + dt.datetime.fromtimestamp(next_at, ZONE).strftime("%m-%d %H:%M") + "。"
            else:
                note += " " + task.get("reason", "")
            items.append(record("diary", "每日日记", state, "最近一篇已写入" if complete else "最近执行结果待核对", note, one.get("finished_at") or one.get("started_at"), "日记执行记录与落库核对", "/diary", current))
            if task.get("checked") and task.get("state") == "Disabled":
                alerts.append({"state": "failed", "title": "日记定时任务已禁用", "detail": "已写入的历史日记仍保留，但不能据此期待下一次自动执行。", "link": "/diary"})
    except (sqlite3.Error, OSError, ValueError):
        gaps.append("记忆数据库暂时不可读；未取得的数据不会显示为成功。")
    for item in items:
        if item["state"] == "failed" and not item["stale"]:
            alerts.append({"state": "failed", "title": item["title"] + "最近执行未完成", "detail": item["detail"], "link": item["link"]})
    timeline = sorted((item for item in items if item["at"]), key=lambda row: row["at"], reverse=True)
    return {"ok": True, "as_of": current, "items": items, "loops": loops, "attention": alerts[:12], "timeline": timeline[:8], "gaps": sorted(set(gaps)), "diary_task": task,
            "scope": "只读取已有记录；后台检查成功不等于业务完成，记录较旧也不等于运行失败。"}
