"""插件自检：把"写了但没生效"的功能自己找出来。

这个文件的存在理由很具体：有好几处功能（画像 / 昨天 / 约定 / 感受回忆 /
自由活动）一直是**静默失败**的——数据在、代码在，但一条都没进提示词，
而且没有日志。等人去翻数据库才发现。

所以这里做四层检查，任何一层不对就点名：

1. 模块层：插件根包里的一级模块能不能取到（两种取法都试）。
2. 数据层：该有的记录在不在（画像、约定、昨天的日记/记忆）。
3. 产出层：用真实的库调一次取料函数，看它到底给不给东西（只读，不写库）。
4. 装配层：最近的真实回复记录里，这些料有没有真的进过提示词；
   以及 unit_skips.jsonl 里有没有新的失败记录。

用法：
    python selfcheck.py            # 打印表格，同时写一份 json
    python selfcheck.py --json     # 只输出 json

面板：GET /api/selfcheck 也会跑同一套。
"""

from __future__ import annotations

import importlib.util
import selfcheck_static
import selfcheck_ui

import json
import os
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import paths  # noqa: E402
import novira_health as health

DB = str(paths.MEMORY_DB)
TRACE_HINT = Path(DB).with_name("memory_injection_trace.jsonl")
SKIPS = Path(paths.PLUGIN_DATA_DIR) / "unit_skips.jsonl"
REPORT = Path(paths.PLUGIN_DATA_DIR) / "selfcheck.json"

# 必须有数据的模块（缺一个就是"功能没接上"）
ROOT_MODULES = (
    "profile",
    "daynote",
    "commitments",
    "self_facts",
    "scene_rules",
    "free_time",
    "recall_feelings",
    "injection_budget",
)

# 最近多少条真实回复里找痕迹
TRACE_WINDOW = 60
# 超过这个秒数没有新回复，装配层只给 warn，不判 fail
STALE_SECONDS = 6 * 3600


def _connect():
    con = sqlite3.connect(f"file:{Path(DB).as_posix()}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _count(sql, args=()):
    try:
        with _connect() as con:
            return int(con.execute(sql, args).fetchone()[0])
    except (sqlite3.Error, OSError):
        return 0


def check_modules() -> dict:
    """模块层：两种取法都试，并记下实际用的是哪条路。"""
    root = __package__.rsplit(".", 1)[0] if __package__ else HERE.name
    missing, resolved = [], {}
    for name in ROOT_MODULES:
        for candidate in (f"{root}.{name}", name):
            try:
                __import__(candidate)
                resolved[name] = candidate
                break
            except Exception:  # noqa: BLE001 - 两条路都要试
                continue
        else:
            missing.append(name)
    if missing:
        return {
            "name": "模块能取到",
            "state": "fail",
            "detail": "取不到：" + "、".join(missing),
            "hint": "插件根包路径变了，或者这些文件不在插件目录里",
        }
    return {
        "name": "模块能取到",
        "state": "ok",
        "detail": "%d 个模块全部可达" % len(ROOT_MODULES),
        "hint": "",
    }


def check_data() -> dict:
    """数据层：这些东西本来就该有记录。"""
    facts = _count("SELECT COUNT(*) FROM profile_facts")
    commits = _count(
        "SELECT COUNT(*) FROM commitments WHERE state IN ('pending','mentioned')"
    )
    diary_yesterday = _count(
        "SELECT COUNT(*) FROM diary WHERE date=date('now','localtime','-1 day')"
    )
    mem_yesterday = _count(
        "SELECT COUNT(*) FROM memories WHERE status='active' "
        "AND substr(created_at,1,10)=date('now','localtime','-1 day')"
    )
    parts = []
    problems = []
    parts.append("画像 %d 条" % facts)
    parts.append("在等兑现的约定 %d 条" % commits)
    parts.append("昨天的日记 %d 条 / 昨天的记忆 %d 条" % (diary_yesterday, mem_yesterday))
    if facts == 0:
        problems.append("画像一条都没有")
    if diary_yesterday == 0 and mem_yesterday == 0:
        problems.append("昨天没有任何记录，她不会有『昨天』")
    state = "warn" if problems else "ok"
    return {
        "name": "该有的记录在",
        "state": state,
        "detail": "；".join(parts) + ("｜" + "，".join(problems) if problems else ""),
        "hint": "记录少不一定是故障，但为 0 就等于那条功能没东西可用",
    }


def check_units() -> dict:
    """产出层：用真实的库调一次取料函数。只读，不写库。"""
    out = []
    problems = []
    try:
        import daynote

        unit = daynote.unit_for(_store(), time.time())
        out.append("昨天：" + ("有" if unit else "空"))
        if not unit:
            problems.append("daynote 拿不到料")
    except Exception as exc:  # noqa: BLE001
        out.append("昨天：%s" % type(exc).__name__)
        problems.append("daynote 报错 " + type(exc).__name__)

    try:
        import free_time

        today = time.strftime("%Y-%m-%d")
        row = free_time.pick_old_memory(DB, today)
        out.append("旧账可选：" + ("有" if row else "无"))
        if not row:
            problems.append("翻不到旧账（记忆少于 5 天？）")
    except Exception as exc:  # noqa: BLE001
        out.append("旧账：%s" % type(exc).__name__)
        problems.append("free_time 报错 " + type(exc).__name__)

    return {
        "name": "取料函数给得出东西",
        "state": "warn" if problems else "ok",
        "detail": "；".join(out) + ("｜" + "，".join(problems) if problems else ""),
        "hint": "这一层只证明函数能取到料，不代表它进了提示词",
    }


def _store():
    from memory_store import MemoryStore

    return MemoryStore(DB)


def check_assembly() -> dict:
    """装配层：最近真实回复里，这些料进没进提示词。"""
    if not TRACE_HINT.exists():
        return {
            "name": "真的进了提示词",
            "state": "warn",
            "detail": "没有装配记录文件",
            "hint": str(TRACE_HINT),
        }
    rows = []
    try:
        with TRACE_HINT.open(encoding="utf-8", errors="replace") as fh:
            for line in fh.readlines()[-TRACE_WINDOW * 3:]:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError as exc:
        return {
            "name": "真的进了提示词",
            "state": "fail",
            "detail": "读不了装配记录：" + type(exc).__name__,
            "hint": "",
        }
    rows = [
        r
        for r in rows
        if isinstance(r, dict) and isinstance(r.get("kept"), list) and r.get("stage")
    ]
    rows = rows[-TRACE_WINDOW:]
    for row in reversed(rows):
        if row.get("voice_expected"):
            if not any(isinstance(u, dict) and u.get("id") == "voice:awareness" for u in row["kept"]):
                return {"name": "真的进了提示词", "state": "fail",
                        "detail": "最近一次需要的语音提示没有送进回复。", "hint": "检查语音提示与回复材料。"}
            break
    kinds = {}
    newest = 0.0
    for row in rows:
        newest = max(newest, float(row.get("at") or 0))
        for unit in row.get("kept") or []:
            if isinstance(unit, dict) and unit.get("kind"):
                kinds[unit["kind"]] = kinds.get(unit["kind"], 0) + 1
    if not rows:
        return {
            "name": "真的进了提示词",
            "state": "warn",
            "detail": "最近没有回复记录",
            "hint": "",
        }
    # Only hold a turn accountable for optional material it requested and had.
    optional = {"profile": "画像", "memory": "记忆", "daynote": "日记"}
    checked, absent, dropped = set(), set(), set()
    for row in reversed(rows):
        if not isinstance(row.get("requested"), list) or not isinstance(row.get("candidates"), list):
            continue
        for key in optional:
            if key not in row["requested"] or key in checked:
                continue
            if any(isinstance(u, dict) and u.get("kind") == key for u in row["kept"]):
                checked.add(key)
            elif key in row["candidates"]:
                checked.add(key)
                dropped.add(key)
            else:
                absent.add(key)
    summary = "、".join("%s %d" % (k, v) for k, v in sorted(kinds.items(), key=lambda x: -x[1]))
    notes = []
    if newest and time.time() - newest > STALE_SECONDS:
        notes.append("最近没有新对话，以下为历史记录")
    if not kinds.get("time"):
        return {"name": "真的进了提示词", "state": "fail", "detail": "近期回复都缺少时间材料｜" + summary,
                "hint": "检查时间材料装配与预算。"}
    if dropped:
        notes.append("有候选但未送入：" + "、".join(optional[k] for k in optional if k in dropped))
    if absent - checked:
        notes.append("暂无合适候选：" + "、".join(optional[k] for k in optional if k in absent - checked))
    if not checked and not absent:
        notes.append("暂无按需选材样本")
    return {"name": "真的进了提示词", "state": "warn" if dropped else "ok",
            "detail": "｜".join(notes + ["已送入 " + summary]),
            "hint": "查看注入追踪中的预算、去重与安全过滤原因。" if dropped else ""}


def check_web() -> dict:
    """联网：开关、key、今天用了几次。"""
    try:
        import websearch

        info = websearch.status()
    except Exception as exc:  # noqa: BLE001
        return {
            "name": "联网查询可用",
            "state": "warn",
            "detail": "取不到状态：" + type(exc).__name__,
            "hint": "",
        }
    detail = "今天用了 %d/%d 次" % (info["used_today"], info["daily_limit"])
    if not info["enabled"]:
        return {"name": "联网查询可用", "state": "off", "detail": "开关是关的｜" + detail, "hint": ""}
    if not info["has_key"]:
        return {
            "name": "联网查询可用",
            "state": "fail",
            "detail": "没有搜索 key｜" + detail,
            "hint": "AstrBot 的 provider_settings.websearch_deepseek_key 为空",
        }
    return {"name": "联网查询可用", "state": "ok", "detail": detail, "hint": ""}


def check_skips() -> dict:
    """跳过记录：unit_skips.jsonl 里最近 24 小时有没有新的失败。"""
    if not SKIPS.exists():
        return {
            "name": "没有静默失败",
            "state": "ok",
            "detail": "没有失败记录",
            "hint": "",
        }
    cutoff = time.time() - 86400
    bad = []
    try:
        with SKIPS.open(encoding="utf-8", errors="replace") as fh:
            for line in fh.readlines()[-200:]:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if float(item.get("at") or 0) >= cutoff:
                    bad.append(item)
    except OSError:
        pass
    if bad:
        head = "、".join("%s(%s)" % (b.get("part"), b.get("error")) for b in bad[:4])
        return {
            "name": "没有静默失败",
            "state": "fail",
            "detail": "最近 24 小时有 %d 次跳过：%s" % (len(bad), head),
            "hint": "看 unit_skips.jsonl 的 detail 字段",
        }
    return {
        "name": "没有静默失败",
        "state": "ok",
        "detail": "最近 24 小时没有跳过",
        "hint": "",
    }



# ---- 下面这些是"体检"，不是只盯着一个坑 ----

import socket
import urllib.request


check_services = health.service_check
check_semantic = health.semantic_check


def check_affect_ledger() -> dict:
    """情绪账本最近在不在写。"""
    since = time.time() - 86400
    readings = _count("SELECT COUNT(*) FROM affect_readings WHERE created_at >= ?", (since,))
    events = _count("SELECT COUNT(*) FROM affect_episodes WHERE occurred_at >= ?", (since,))
    active = _count("SELECT COUNT(*) FROM affect_contributions WHERE state='active'")
    detail = "24 小时：读数 %d 条、事件 %d 条；当前有效贡献 %d 笔" % (readings, events, active)
    if active == 0:
        return {
            "name": "情绪账本在写",
            "state": "fail",
            "detail": detail,
            "hint": "一笔有效贡献都没有，她的情绪不会动",
        }
    if readings == 0:
        return {
            "name": "情绪账本在写",
            "state": "warn",
            "detail": detail,
            "hint": "24 小时没有新读数，可能一直没聊天",
        }
    return {"name": "情绪账本在写", "state": "ok", "detail": detail, "hint": ""}


def check_energy() -> dict:
    """精力是不是贴着曲线，还是卡住了。"""
    try:
        import energy

        state = energy.read()
        target = energy.target_at()
        value = float(state.get("value") or 0)
        mode = str(state.get("mode") or "")
    except Exception as exc:  # noqa: BLE001
        return {
            "name": "精力在动",
            "state": "fail",
            "detail": "读不到精力：" + type(exc).__name__,
            "hint": "",
        }
    gap = abs(value - target)
    detail = "现在 %.1f，这段曲线的目标 %.1f，差 %.1f（%s）" % (value, target, gap, mode)
    if mode == "asleep" and value <= 0.5:
        return {"name": "精力在动", "state": "ok", "detail": detail + "｜睡着，符合预期", "hint": ""}
    if gap > 20:
        return {
            "name": "精力在动",
            "state": "warn",
            "detail": detail,
            "hint": "差得有点多：可能刚醒、刚被手动设过值，或者跟随速度太慢",
        }
    return {"name": "精力在动", "state": "ok", "detail": detail, "hint": ""}


def check_commitment_flow() -> dict:
    """约定：到期的有没有在处理，兑现过的有没有结账。"""
    today = time.strftime("%Y-%m-%d")
    due = _count(
        "SELECT COUNT(*) FROM commitments WHERE state IN ('pending','mentioned') AND due_date <= ?",
        (today,),
    )
    fulfilled = _count("SELECT COUNT(*) FROM commitments WHERE state='fulfilled'")
    detail = "今天到期未处理 %d 条；历史已兑现 %d 条" % (due, fulfilled)
    if due > 0:
        return {
            "name": "约定有在流转",
            "state": "ok",
            "detail": detail,
            "hint": "有到期的会让她提一次，提过就不再追",
        }
    return {"name": "约定有在流转", "state": "ok", "detail": detail, "hint": ""}


def check_self_activity() -> dict:
    """她一个人待着时做的事，最近有没有真发生。"""
    since = time.time() - 86400
    study = _count("SELECT COUNT(*) FROM self_study WHERE at >= ?", (since,))
    free = _count("SELECT COUNT(*) FROM free_activity WHERE at >= ?", (since,))
    detail = "24 小时：自己查了 %d 次、翻旧账 %d 次" % (study, free)
    if study == 0 and free == 0:
        return {
            "name": "独处时有事做",
            "state": "warn",
            "detail": detail,
            "hint": "可能是没醒着、精力太低，或者她挑不出话题；看 self_study_log.jsonl",
        }
    return {"name": "独处时有事做", "state": "ok", "detail": detail, "hint": ""}


def check_diary_schedule() -> dict:
    """日记是不是每天还在写。"""
    rows = _count(
        "SELECT COUNT(*) FROM diary WHERE source='nightly_reflection' AND date BETWEEN date('now','+8 hours','-2 day') AND date('now','+8 hours')"
    )
    last = ""
    try:
        with _connect() as con:
            row = con.execute("SELECT date, source FROM diary WHERE source='nightly_reflection' ORDER BY date DESC LIMIT 1").fetchone()
            if row:
                last = str(row["date"])
    except sqlite3.Error:
        pass
    if rows == 0:
        return {
            "name": "日记还在写",
            "state": "fail",
            "detail": "最近两天没有自动日记。" + ("上次自动写入于 " + last if last else "还没有自动写入记录。"),
            "hint": "查看自动日记的计划时间和模型设置。手动日记单独统计，到点自动写入成功后本项恢复。",
        }
    return {
        "name": "日记还在写",
        "state": "ok",
        "detail": "最近两天 %d 篇；最后一篇：%s" % (rows, last or "—"),
        "hint": "",
    }


def check_panel() -> dict:
    """面板接口是不是都还活着。"""
    import urllib.error

    bad = []
    for path in (
        "/api/status",
        "/api/energy",
        "/api/assembly-traces?limit=1",
        "/api/memes/items?size=1",
    ):
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(health.panel_url() + path, timeout=4) as resp:
                if resp.status != 200:
                    bad.append("%s %s" % (path, resp.status))
        except Exception as exc:  # noqa: BLE001
            bad.append("%s %s" % (path, type(exc).__name__))
    if bad:
        return {
            "name": "面板接口正常",
            "state": "fail",
            "detail": "；".join(bad),
            "hint": "请核对面板端口，确认当前打开的是星芽自带面板。",
        }
    return {"name": "面板接口正常", "state": "ok", "detail": "4 个接口都 200", "hint": ""}


def check_group_isolation() -> dict:
    """群聊里有没有混进只该私聊用的材料。"""
    if not TRACE_HINT.exists():
        return {"name": "群聊不串私聊", "state": "ok", "detail": "没有装配记录，跳过", "hint": ""}
    private_only = {"profile", "daynote", "commitment", "self", "web"}
    leaks = []
    try:
        with TRACE_HINT.open(encoding="utf-8", errors="replace") as fh:
            for line in fh.readlines()[-200:]:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if str(row.get("kind") or "") != "group":
                    continue
                for unit in row.get("kept") or []:
                    if isinstance(unit, dict) and unit.get("kind") in private_only:
                        leaks.append(unit.get("kind"))
    except OSError:
        return {"name": "群聊不串私聊", "state": "warn", "detail": "读不了装配记录", "hint": ""}
    if leaks:
        return {
            "name": "群聊不串私聊",
            "state": "fail",
            "detail": "群聊里出现了：" + "、".join(sorted(set(leaks))),
            "hint": "这些只该在私聊里出现",
        }
    return {"name": "群聊不串私聊", "state": "ok", "detail": "最近群聊没有私聊材料", "hint": ""}


def check_db() -> dict:
    """数据库能不能过完整性检查。"""
    try:
        with _connect() as con:
            status = con.execute("PRAGMA quick_check").fetchone()[0]
    except sqlite3.Error as exc:
        return {
            "name": "数据库健康",
            "state": "fail",
            "detail": "打不开：" + type(exc).__name__,
            "hint": str(exc)[:100],
        }
    size = 0
    try:
        size = Path(DB).stat().st_size // (1024 * 1024)
    except OSError:
        pass
    if str(status).lower() != "ok":
        return {
            "name": "数据库健康",
            "state": "fail",
            "detail": "quick_check = " + str(status)[:80],
            "hint": "先备份再动",
        }
    return {"name": "数据库健康", "state": "ok", "detail": "quick_check 通过，约 %d MB" % size, "hint": ""}


check_backup = health.backup_check


def check_config() -> dict:
    """配置有没有互相矛盾的。"""
    problems = []
    try:
        import energy

        cfg = energy.config()
        if not (cfg["sleepy_below"] < cfg["tired_below"] < cfg["clear_above"]):
            problems.append("精力的三条线顺序不对（困<累<精神）")
        if energy.curve_of() is None:
            problems.append("精力曲线读不到")
    except Exception as exc:  # noqa: BLE001
        problems.append("精力配置读不了：" + type(exc).__name__)
    try:
        import websearch

        info = websearch.status()
        if info["enabled"] and not info["has_key"]:
            problems.append("联网开着但没有搜索 key")
        if int(info["daily_limit"]) <= 0:
            problems.append("联网每日上限是 0")
    except Exception as exc:  # noqa: BLE001
        problems.append("联网配置读不了：" + type(exc).__name__)
    for path in (paths.MEMORY_DB,):
        if not Path(path).exists():
            problems.append("记忆库不存在")
    if problems:
        return {
            "name": "配置自洽",
            "state": "fail",
            "detail": "；".join(problems),
            "hint": "去设置页对应分类改",
        }
    return {"name": "配置自洽", "state": "ok", "detail": "没有互相矛盾的设置", "hint": ""}


def check_loop_health() -> dict:
    """后台循环还转不转。

    这一条是被逼出来的：她自己找事做，整整两天一次都没跑成，而自检全绿——
    因为当时所有检查都在核「东西在不在」，没有一条核「它还在不在转」。
    那次故障从头到尾只留下一行 warning，没人看，也没人该去看。
    """
    name = "后台任务还活着"
    try:
        import loop_health
    except Exception as exc:  # noqa: BLE001
        return {
            "name": name,
            "state": "fail",
            "detail": "心跳模块取不到：" + type(exc).__name__,
            "hint": "看 loop_health.py 能不能导入",
        }
    rows = loop_health.status()
    import coexistence
    cfg = health.config()
    if not cfg.get("enabled",True):
        return health.item(name,"off","插件已关闭")
    rows = [r for r in rows if (r["name"]!="extract" or coexistence.extracting(cfg))
            and (r["name"]!="maintenance" or cfg.get("maintenance_enabled",True))]
    if not rows:
        return health.item(name,"fail","没有已登记的后台任务","请重新加载插件。")
    problems = []
    for row in rows:
        if row["missing"]:
            problems.append("%s：从没上报过心跳" % row["label"])
            continue
        if row["stale"]:
            problems.append(
                "%s：已经 %d 分钟没动（周期 %d 分钟）"
                % (row["label"], int((row["silence"] or 0) // 60), int(row["interval"] // 60))
            )
            continue
        if row["erroring"]:
            problems.append("%s：最近一次出错 —— %s" % (row["label"], row["error"][:60]))
    if problems:
        return {
            "name": name,
            "state": "fail",
            "detail": "；".join(problems[:4]),
            "hint": "仅重新启动已退出的任务。若任务仍在运行，请检查最近一次错误。",
            "action":"loops","action_label":health.ACTIONS["loops"],"safe":False,
        }
    return {
        "name": name,
        "state": "ok",
        "detail": "%d 个循环都在走，最慢的一条每小时一次" % len(rows),
        "hint": "",
    }


def check_compat() -> dict:
    """我们依赖的 AstrBot 内部接口在这个版本还在不在。"""
    name = "接口适配"
    try:
        import sys as _sys

        # 插件目录已在 sys.path 里（HERE）；AstrBot 源码根目录要单独补
        _root = str(HERE.parent.parent.parent)
        if _root not in _sys.path:
            _sys.path.insert(0, _root)
        import compat as _compat

        rep = _compat.report()
    except Exception as exc:  # noqa: BLE001
        return {
            "name": name,
            "state": "warn",
            "detail": "读不到版本信息：" + type(exc).__name__,
            "hint": "",
        }
    if not rep["ok"]:
        return {
            "name": name,
            "state": "fail",
            "detail": "AstrBot %s 缺 %s" % (rep["version"] or "?", "、".join(rep["missing_required"])),
            "hint": "升级 AstrBot 后这些接口变了，对应功能会不可用",
        }
    if rep["missing_optional"]:
        return {
            "name": name,
            "state": "warn",
            "detail": "AstrBot %s，可选接口 %d 项不在（已退回简化路径）"
            % (rep["version"] or "?", len(rep["missing_optional"])),
            "hint": "",
        }
    return {
        "name": name,
        "state": "ok",
        "detail": "AstrBot %s，接口齐全" % (rep["version"] or "?"),
        "hint": "",
    }


def _local_checker(stem):
    """Read the installed checker on each run, even after a plugin-only reload."""
    spec = importlib.util.spec_from_file_location("xiaop_" + stem, HERE / (stem + ".py"))
    if spec is None or spec.loader is None:
        raise ImportError(stem)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_config_mirror():
    return _local_checker("selfcheck_schema").check_config_mirror()


def check_understanding():
    """Exercise routing without a model request, chat content or writes."""
    import understanding_route as route
    name = "理解与能力调度"
    assets = ("mind.html", "js/mind.js", "css/mind.css")
    missing = [p for p in assets if not (HERE / "panel" / "web" / p).is_file()]
    if missing:
        return dict(name=name, state="bad", detail="理解面板缺少文件 " + "、".join(missing),
                    hint="请重新安装完整插件包。")
    text = "测试"
    sig = route.signature(text)
    r = dict(sha=sig, prefs=route.DEFAULT, private=True, mode="fallback")
    route.accept(r, dict(understanding=text, tools=["web", "cross_chat"], archive_request=True), sig)
    route.settle(dict(route=r, meaning=text), text)
    allowed = ("look_up", "speak_aloud", "search_chat_archive", "schedule_followup")
    ok = (route.choose(r, allowed, {}, "auto") == ("look_up", "search_chat_archive", "schedule_followup")
          and route.choose(r, allowed[:2], {}, "auto") == ("look_up",)
          and route.choose(dict(mode="fallback"), allowed, {}, "auto") == allowed)
    from turn_understanding import ground
    from reply.action_status import snapshot
    ok = (ok and ground({"anchor": text, "relation": "new"}, text, [])
          and not ground({"anchor": "旧话题"}, text, [])
          and not route.needs_plan(dict(r, exchange="open"))
          and snapshot({}, {"delivery": "voice"}) == {"voice": "idle"}
          and snapshot({"receipts": {"voice": True}}) == {"voice": "accepted"})
    import inner_world
    import inner_review
    import inner_learning as practice
    first = (0, "a", "b", "user")
    later = (practice.DAY, "c", "d", "review")
    ok = (ok and practice.eligible([first, later])
          and not practice.eligible([first, (10, "c", "d", "user")])
          and not practice.eligible([first, (practice.DAY, "a", "d", "user")])
          and not practice.eligible([(0, "a", "b", "review"), later]))
    example = dict(rows=[dict(source="比赛结束",sent="开个玩笑"),dict(source="我准备了很久",sent="我知道了",scene="互动")])
    verdict = dict(mode="repair",lesson="tone",quote="开个玩笑",later=1,evidence="准备了很久",after="我知道了")
    ok = (ok and inner_review.validate(example,verdict)[0] == "反思"
          and inner_review.validate(dict(example,partial=True),verdict)[0] == "调整"
          and inner_review.validate(example,dict(verdict,evidence="编造的")) is None
          and inner_review.validate(example,dict(verdict,after="缺失"))[0] == "调整")
    trial = dict(sha=sig, prefs=route.DEFAULT, private=True, mode="fallback", _choice=True, _channel="trial", _learn=False)
    state = dict(route=trial, meaning="测试", evidence=ground({"anchor": text, "relation": "new"}, text, []))
    route.accept(trial,dict(understanding="测试",tools=[]),sig)
    inner_world.decide(state,dict(need="空间",move="留白",wish="私密样本",hold=True))
    route.settle(state,text)
    ok = (ok and trial.get("_hold") == "私密样本" and bool(inner_world.hint(state)) and "私密样本" not in inner_world.hint(state)
          and not inner_world.enabled(trial, {"interaction"})
          and not inner_world.enabled(dict(trial,private=False), set()))
    for decision, expected in (("释怀","释怀"), ("保留","保留"), ("已说","删除"), ("","")):
        probe = dict(trial, sealed=False, _seen={"1": ("demo",1,"待核","测试","收到","去看星星",1)})
        inner_world.decide(dict(state,route=probe), dict(need="互动",move="回应",note1=decision))
        ok = ok and probe.get("_updates",{}).get("1","") == expected
    import coordination
    coordinated = (coordination.conflict("asleep", False, 0) == "asleep"
                   and coordination.conflict("clear", True, 0) == "dialogue"
                   and coordination.conflict("clear", False, 10, 9) == "incoming"
                   and not coordination.conflict("disabled", False, 0))
    return dict(name=name, state="ok" if ok and coordinated else "bad",
                detail=("原话核对、内在世界边界、心事去留、自主反思依据、长期纠错、规划、工具权限、语音回执和行为协调检查通过" if ok and coordinated
                        else "行为协调测试未通过" if ok else "工具调度测试未通过"),
                hint="" if ok and coordinated else "请核对插件版本及文件是否完整。")


def check_memory_queue():
    from contextlib import closing
    queue = _local_checker("queue_health")
    name = "记忆任务核对"
    with closing(sqlite3.connect(Path(DB).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as con:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "memory_retry_jobs" not in tables:
            return health.item(name, "wait", "尚无记忆任务记录")
        if "source_tasks" not in tables:
            return health.item(name, "wait", "来源记录尚不可用，暂不能核实任务状态")
        states = queue.queue_state(con)
        counts = dict(con.execute(f"SELECT {states}, COUNT(*) FROM memory_retry_jobs j "
                                  f"WHERE {queue.ACTIVE} GROUP BY 1"))
    unknown, deferred = counts.get("unknown_request", 0), counts.get("deferred", 0)
    if unknown or deferred:
        return health.item(name, "wait", f"{deferred} 项暂存，{unknown} 项请求结果待核对" + queue.historical_note(counts),
                           "到概览 → 运行状态展开处理建议。结果未知时先核对用量，避免重复提交。")
    return health.item(name, "ok", "没有发现搁置或结果未知的记忆请求" + queue.historical_note(counts))


def check_rule_sources():
    from contextlib import closing
    scene = _local_checker("scene_rules")
    with closing(sqlite3.connect(Path(DB).resolve().as_uri()+"?mode=ro", uri=True, timeout=2)) as con:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        bad = sum(not scene.address_ok(*r) for r in con.execute(
            "SELECT scene,value,evidence FROM scene_rules WHERE kind='address'")) if "scene_rules" in tables else 0
        styles = sum(not scene.style_ok(r[0]) for r in con.execute(
            "SELECT text FROM memories WHERE status='active' AND source='style_correction'")) if "source" in {r[1] for r in con.execute("PRAGMA table_info(memories)")} else 0
    return health.item("称呼与表达依据", "ok", f"场景称呼跳过 {bad} 条，待核对表达记录 {styles} 条。历史原文保留。")


CHECKS = (
    check_rule_sources,
    check_memory_queue,
    check_compat,
    check_understanding,
    check_modules,
    check_data,
    check_units,
    check_assembly,
    check_web,
    check_skips,
    check_services,
    check_semantic,
    check_panel,
    check_affect_ledger,
    check_energy,
    check_commitment_flow,
    check_self_activity,
    check_diary_schedule,
    check_group_isolation,
    check_db,
    check_backup,
    check_config,
    check_loop_health,
    selfcheck_static.check_undefined_names,
    selfcheck_ui.check_web_ids,
    selfcheck_ui.check_interest_semantics,
    selfcheck_ui.check_sleep_log_noise,
    selfcheck_ui.check_voice_services,
    check_config_mirror,
    health.structure_check,
    health.pact_check,
    health.claims_check,
)


def _evaluate(fn):
    cfg=health.config()
    if fn in (check_affect_ledger,check_data,check_assembly,check_diary_schedule,
              check_units,check_self_activity,health.pact_check):
        import coexistence
        if fn==check_affect_ledger and not coexistence.mood_enabled(cfg):
            return health.item("情绪账本","off","情绪记录已关闭或让位")
        if fn in (check_assembly,health.pact_check) and (not cfg.get("enabled",True) or all(coexistence.final_speaker(cfg, private) == "agent" for private in (True, False))):
            return health.item("回复材料" if fn==check_assembly else "表达理解","off","当前回复由其他模块负责")
        if fn in (check_data,check_units) and not coexistence.extracting(cfg):
            return health.item("记忆积累" if fn==check_data else "历史材料","off","自动提取已关闭或让位")
        if fn == check_diary_schedule:
            import diary_auto
            if not cfg.get("enabled", True) or not diary_auto.load_config().get("enabled", True):
                return health.item("自动日记", "off", "自动写日记已关闭")
        if fn==check_diary_schedule and not _count("SELECT count(*) FROM chat_archive WHERE role='user' AND at>=? AND at<strftime('%s','now','localtime','start of day','utc')+0",(time.time()-86400*3,)):
            return health.item("日记","wait","近期没有可供整理的往日对话")
        if fn in (check_data,check_units,check_assembly,check_self_activity,check_affect_ledger):
            if not _count("SELECT COUNT(*) FROM chat_archive WHERE role='user'"):
                return health.item({check_data:"记忆积累",check_units:"历史材料",check_assembly:"回复材料",
                    check_affect_ledger:"情绪账本",check_self_activity:"独处活动"}[fn],"wait","等待首次对话")
    result=fn()
    if fn==check_data and result["state"]=="warn":
        result.update(state="wait",detail="尚未积累完整的画像和昨日记录",hint="")
    if fn==check_units and result["state"]=="warn" and "报错" not in result["detail"]:
        result.update(state="wait",detail="等待积累更多往日记录",hint="")
    if fn==check_assembly and result["state"]=="warn" and not TRACE_HINT.exists():
        result.update(state="wait",detail="等待首条回复记录",hint="")
    if fn==check_self_activity and result["state"]=="warn":
        result.update(state="wait",detail="最近一天没有主动查阅记录",hint="")
    if fn==check_affect_ledger and result["state"]=="fail" and not _count("SELECT COUNT(*) FROM affect_readings"):
        result.update(state="wait",detail="尚无情绪读数",hint="")
    return result


def run() -> dict:
    """跑完整套检查，返回结构化结果。"""
    items = []
    for fn in CHECKS:
        try:
            items.append(dict(_evaluate(fn),code=fn.__name__))
        except Exception as exc:  # noqa: BLE001 - 单项崩了不能拖垮自检
            items.append(
                {
                    "name": getattr(fn, "__name__", "check"),
                    "state": "fail",
                    "detail": "检查本身出错：" + type(exc).__name__,
                    "hint": str(exc)[:120],
                }
            )
    counts = {"ok": 0, "warn": 0, "fail": 0, "wait":0, "off":0}
    for item in items:
        counts[item["state"]] = counts.get(item["state"], 0) + 1
    report = {
        "version": health.load(HERE/"panel"/"web"/"changelog.json").get("version",""),
        "at": time.time(),
        "db": DB,
        "items": items,
        "repairs":health.history(),
        "counts": counts,
        "verdict": "fail" if counts["fail"] else ("warn" if counts["warn"] else "ok"),
    }
    try:
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        # 每次跑完留一行历史：谁跑的、什么时候、有没有问题。
        # 这样"她体检过没有"不依赖某个人手动点一下。
        fails = [it["name"] + "：" + it["detail"] for it in items if it["state"] == "fail"]
        warns = [it["name"] + "：" + it["detail"] for it in items if it["state"] == "warn"]
        with (REPORT.parent / "selfcheck_history.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "at": report["at"],
                        "verdict": report["verdict"],
                        "counts": counts,
                        "fail": fails[:6],
                        "warn": warns[:6],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    except OSError:
        pass
    return report


def render(report: dict) -> str:
    """终端里看的一行一条。"""
    mark = {"wait":"…","off":"—","ok": "✅", "warn": "⚠️", "fail": "❌"}
    lines = ["自检 %s｜总判 %s" % (
        time.strftime("%Y-%m-%d %H:%M", time.localtime(report["at"])),
        report["verdict"],
    )]
    for item in report["items"]:
        lines.append("%s %s：%s" % (mark.get(item["state"], "·"), item["name"], item["detail"]))
        if item.get("hint"):
            lines.append("    ↳ " + item["hint"])
    return "\n".join(lines)


def main(argv=None) -> int:
    report = run()
    if "--json" in (argv or sys.argv[1:]):
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(render(report))
    return 0 if report["verdict"] != "fail" else 1


if __name__ == "__main__":
    raise SystemExit(main())
