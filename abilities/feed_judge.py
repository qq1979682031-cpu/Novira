# -*- coding: utf-8 -*-
"""外部动态的判断闭环。

流程：
1. 抓取到的动态先成为持久来源任务（qzone_seen state='pending'，带完整来源）
2. 判断（模型或替身）得出 keep / discard / defer
3. keep → 保存为第三人引用（带外部资格、事务守卫、结果关联）
4. discard → 只留浏览处理结果，不建星星
5. defer → 保留任务 + 原因，由后续自动处理

预算不足 → waiting_budget，不消耗 attempt；结果未知 → unknown，不盲重发。
"""

import asyncio
import hashlib
import json
import time
import uuid

from . import feed_write

JUDGE_PROMPT = (
    "你是下面这个角色，现在在决定要不要记住别人空间里看到的一条动态。\n"
    "角色：{persona}\n\n"
    "作者：{author}\n内容：{body}\n\n"
    "值得记（keep）：包含具体的人、事、观点、约定或情绪线索，将来回忆有用。\n"
    "不值得记（discard）：日常流水、无信息量的感叹、纯转发、广告。\n"
    "拿不准（defer）：信息不全或需要更多上下文。\n"
    "只回一个词：keep / discard / defer"
)


def _sha(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8", "ignore")).hexdigest()


def _row(row, name):
    try:
        return row[name]
    except (TypeError, IndexError, KeyError):
        return None


CLAIM_TTL_SECONDS = 600


def reclaim_stale(store) -> int:
    """把确认「从未发出请求」的过期 claiming 归位。

    安全边界：只要 job 有发送痕迹（预算请求号 / 非空 result /
    unknown / done 等终态），一律不接管——宁可留着不动，也不能换编号重发。
    """
    if store is None:
        return 0
    cutoff = time.strftime(
        "%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - CLAIM_TTL_SECONDS)
    )
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        con = store._conn()
        try:
            rows = con.execute(
                "SELECT s.key AS k, s.version AS v, j.id AS jid, "
                "j.state AS jstate, j.result AS jresult, j.attempts AS at "
                "FROM qzone_seen s "
                "LEFT JOIN memory_retry_jobs j "
                "  ON j.job_key = 'qzone_judge:' || s.key || ':' || s.version "
                "WHERE s.state='claiming' AND s.last_seen_at < ?",
                (cutoff,),
            ).fetchall()
            done = 0
            for r in rows:
                # 这个连接的行可能是 tuple，按位置取，不用别名
                k, v, jid, jstate, jresult, at = (
                    r[0], r[1], r[2], r[3], r[4], r[5]
                )
                if jid is not None:
                    st8 = str(jstate or "")
                    if st8 in ("done", "exhausted", "unknown", "failed"):
                        continue
                    if str(jresult or "").strip():
                        continue
                    if int(at or 0) > 0:
                        continue
                cur = con.execute(
                    "UPDATE qzone_seen SET state='pending', last_seen_at=? "
                    "WHERE key=? AND version=? AND state='claiming'",
                    (now, k, v),
                )
                if int(cur.rowcount or 0) == 1:
                    done += 1
            con.commit()
            return done
        finally:
            con.close()
    except Exception:
        return 0


def claim_task(store, task: dict) -> str:
    """原子领取一条来源任务，返回 owner 凭据；拿不到返回空串。

    凭据要交给保存阶段，两层用同一份所有权。
    """
    if store is None:
        return ""
    key = str(task.get("key") or "")
    version = str(task.get("version") or "")
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    owner = uuid.uuid4().hex
    lease_cut = time.strftime(
        "%Y-%m-%dT%H:%M:%S",
        time.localtime(time.time() - CLAIM_TTL_SECONDS),
    )
    try:
        con = store._conn()
        try:
            cur = con.execute(
                "UPDATE qzone_seen SET state='claiming', owner=?, last_seen_at=? "
                "WHERE key=? AND version=? "
                "AND (state IN ('pending','deferred','waiting_budget') "
                "     OR (state='claiming' AND last_seen_at < ?))",
                (owner, now, key, version, lease_cut),
            )
            con.commit()
            if int(cur.rowcount or 0) == 1:
                return owner
            return ""
        finally:
            con.close()
    except Exception:
        return ""


def release_task(store, task: dict, state: str = "pending") -> None:
    """把领取放回去（处理失败或需要等下一次）。"""
    if store is None:
        return
    key = str(task.get("key") or "")
    version = str(task.get("version") or "")
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        con = store._conn()
        try:
            con.execute(
                "UPDATE qzone_seen SET state=?, last_seen_at=? "
                "WHERE key=? AND version=? AND state='claiming'",
                (state, now, key, version),
            )
            con.commit()
        finally:
            con.close()
    except Exception:
        pass


def pending_tasks(store, limit: int = 5) -> list[dict]:
    """取出待判断的来源任务（已有完整来源，未生成记忆）。"""
    try:
        con = store._conn()
        try:
            # 只取真正到期的：job 若是 pending 且 due_at 在未来，说明在退避中
            rows = con.execute(
                "SELECT s.key, s.platform, s.account, s.author, s.fid, s.version, "
                "s.state, s.detail "
                "FROM qzone_seen s "
                "LEFT JOIN memory_retry_jobs j "
                "  ON j.job_key = 'qzone_judge:' || s.key || ':' || s.version "
                "WHERE s.state IN ('pending','deferred','waiting_budget') "
                "  AND (j.id IS NULL OR (j.due_at <= ? AND j.attempts < 3) "
                "       AND (j.state IS NULL OR j.state NOT IN "
                "            ('unknown','done','exhausted','failed'))) "
                "ORDER BY s.first_seen_at LIMIT ?",
                (time.time(), int(limit)),
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return []
    out = []
    for r in rows:
        detail = {}
        raw = _row(r, "detail")
        if raw:
            try:
                detail = json.loads(raw)
            except (TypeError, ValueError):
                detail = {}
        out.append(
            {
                "key": _row(r, "key"),
                "platform": _row(r, "platform"),
                "account": _row(r, "account"),
                "author": _row(r, "author"),
                "fid": _row(r, "fid"),
                "version": _row(r, "version"),
                "state": _row(r, "state"),
                "body": str(detail.get("raw_body") or detail.get("body") or ""),
                "display_body": str(detail.get("body") or ""),
                "occurred_at": str(detail.get("occurred_at") or ""),
                "content_version": str(detail.get("content_version") or ""),
            }
        )
    return out


def current_persona() -> str:
    """读当前人格；没选或读失败返回空，由调用方按等待处理。"""
    try:
        from reply.persona_choice import system_prompt

        return str(system_prompt() or "")
    except Exception:
        return ""


def llm_endpoint() -> tuple[str, str, dict]:
    """复用 extractor 的精确配置：返回 (endpoint, model, headers)。

    不猜、不回退第一个可用 key；拿不到就返回空，由调用方等待。
    """
    try:
        # abilities 是子包，extractor 在其父级
        try:
            from ..extractor import _llm_conf
        except ImportError:
            from extractor import _llm_conf

        conf = _llm_conf()
        if not conf:
            return "", "", {}
        # _llm_conf 返回元组 (key, api_base, model)，不是 dict
        if isinstance(conf, (tuple, list)) and len(conf) >= 3:
            key, base, model = str(conf[0] or ""), str(conf[1] or ""), str(conf[2] or "")
        elif isinstance(conf, dict):
            key = str(conf.get("key") or "")
            base = str(conf.get("api_base") or conf.get("base") or "")
            model = str(conf.get("model") or "")
        else:
            return "", "", {}
        base = base.rstrip("/")
        if not base or not model or not key:
            return "", "", {}
        return (
            base + "/chat/completions",
            model,
            {"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        )
    except Exception:
        return "", "", {}


def _finish_job(store, job_key: str, state: str, result: str = "") -> None:
    """把共享队列里的 qzone_judge 任务标成终态。

    来源处理完了，job 不能一直 inflight。
    """
    if store is None or not job_key:
        return
    try:
        con = store._conn()
        try:
            # 不覆盖已经「可能已发出」的状态：unknown 一旦写下就不能被改回去
            # 只有仍处于「可被改」的状态才允许落终态；
            # 别人正在 inflight 的任务不许被旁观者改掉。
            con.execute(
                "UPDATE memory_retry_jobs SET state=?, result=?, updated_at=? "
                "WHERE job_key=? AND kind='qzone_judge' "
                "AND state IN ('pending','waiting_budget','deferred','inflight')",
                (state, str(result)[:200], time.time(), job_key),
            )
            con.commit()
        finally:
            con.close()
    except Exception:
        pass


def _admit_for(automation, task: dict, budget, gate, transport, purpose="repair", store_ref=None):
    """为单个来源任务建 HTTP 边界。

    每个任务先入 memory_retry_jobs 拿真实 job_id，预算准入用它领取。
    没有 automation/gate 时返回 None，由调用方等待。
    """
    if automation is None or budget is None or gate is None:
        return None
    try:
        key = str(task.get("key") or "")
        version = str(task.get("version") or "")
        job_key = "qzone_judge:%s:%s" % (key, version)
        job_id = automation.enqueue(
            "qzone_judge",
            {"key": key, "version": version, "author": task.get("author")},
            job_key,
        )
        if not isinstance(job_id, int):
            return None
        # 只在首次新建时设「立即可用」，不覆盖已有任务的退避
        try:
            con = store_ref._conn()
            try:
                row = con.execute(
                    "SELECT attempts FROM memory_retry_jobs WHERE id=?", (job_id,)
                ).fetchone()
                attempts = int(_row(row, "attempts") or 0) if row is not None else 0
                if attempts == 0:
                    con.execute(
                        "UPDATE memory_retry_jobs SET due_at=? "
                        "WHERE id=? AND attempts=0",
                        (time.time() - 1, job_id),
                    )
                    con.commit()
            finally:
                con.close()
        except Exception:
            pass

        # 准入要求 job 的完整快照：payload / job_key / attempts
        snap = {}
        try:
            con = store_ref._conn()
            try:
                r = con.execute(
                    "SELECT payload, job_key, attempts FROM memory_retry_jobs WHERE id=?",
                    (job_id,),
                ).fetchone()
            finally:
                con.close()
            if r is not None:
                snap = {
                    "payload": _row(r, "payload"),
                    "job_key": _row(r, "job_key"),
                    "attempts": _row(r, "attempts"),
                }
        except Exception:
            snap = {}

        def admit_prepared(estimate, maximum):
            return gate.admit(
                job_id,
                purpose,
                estimate,
                maximum,
                expected=snap or {"job_key": job_key},
            )

        from budget_http import BudgetHTTP

        return BudgetHTTP(budget, transport, "", purpose, admission=admit_prepared)
    except Exception:
        return None


def mark_waiting(store, reason: str) -> int:
    """把待处理任务标成等待，并持久记录原因。

    装配不全时用它，不再直连 provider。
    """
    if store is None:
        return 0
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    changed = 0
    try:
        con = store._conn()
        try:
            rows = con.execute(
                "SELECT key, detail FROM qzone_seen "
                "WHERE state IN ('pending','deferred')"
            ).fetchall()
            for r in rows:
                key = _row(r, "key")
                raw = _row(r, "detail")
                try:
                    d = json.loads(raw) if raw else {}
                except (TypeError, ValueError):
                    d = {}
                if not isinstance(d, dict):
                    d = {}
                d["wait_reason"] = str(reason)[:120]
                con.execute(
                    "UPDATE qzone_seen SET state='waiting_budget', last_seen_at=?, "
                    "detail=? WHERE key=?",
                    (now, json.dumps(d, ensure_ascii=False), key),
                )
                changed += 1
            con.commit()
        finally:
            con.close()
    except Exception:
        return 0
    return changed


async def judge(
    body: str,
    author: str,
    *,
    provider=None,
    http=None,
    persona: str = "",
    endpoint: str = "",
    model: str = "",
    headers: dict | None = None,
) -> tuple[str, str]:
    """得出 keep / discard / defer。

    provider.text_chat 是 async 的，必须 await。
    http 是预算/HTTP 边界：给出时走它，不再直连 provider。
    没有可用判断器时返回 defer，不默认 active。
    """
    text = str(body or "").strip()
    if not text:
        return "discard", "empty"
    if provider is None and http is None:
        return "defer", "no_judge_available"

    prompt = JUDGE_PROMPT.format(
        author=str(author or "未知"),
        body=text[:2000],
        persona=(str(persona or "").strip()[:800] or "（未提供人格）"),
    )
    try:
        if http is not None and endpoint:
            # 走预算边界的 HTTP：真实 BudgetHTTP 只接受 http/https，
            # 且它的 post 是同步方法，这里按实际形状适配。
            import inspect as _inspect
            import json as _json

            payload = {
                "model": str(model or ""),
                "messages": [
                    {"role": "system", "content": "只回一个词：keep / discard / defer"},
                    {"role": "user", "content": prompt},
                ],
                "max_tokens": 8,
            }
            # 只调用一次：先按接口形状决定同步/异步，不做「先发一次再看」。
            import asyncio as _asyncio

            _post = getattr(http, "post", None)
            if _post is None:
                raise RuntimeError("http_no_post")
            if _inspect.iscoroutinefunction(_post):
                resp = await _post(
                    endpoint, headers=headers or {}, json=payload, timeout=20
                )
            else:
                # 同步接口整体放线程里执行一次，避免阻塞事件循环
                resp = await _asyncio.to_thread(
                    lambda: _post(
                        endpoint, headers=headers or {}, json=payload, timeout=20
                    )
                )
            # 真实响应是 httpx.Response：先 raise_for_status 再 .json()
            try:
                if hasattr(resp, "raise_for_status"):
                    resp.raise_for_status()
                if hasattr(resp, "json") and not isinstance(resp, (dict, str)):
                    resp = resp.json()
            except Exception:
                raise
            answer = ""
            if isinstance(resp, dict):
                choices = resp.get("choices")
                if isinstance(choices, list) and choices:
                    msg = choices[0].get("message") if isinstance(choices[0], dict) else None
                    if isinstance(msg, dict):
                        answer = str(msg.get("content") or "")
                if not answer:
                    answer = str(resp.get("text") or resp.get("content") or "")
            elif isinstance(resp, str):
                answer = resp
            answer = answer.strip().lower()
        else:
            resp = await provider.text_chat(
                prompt=prompt, contexts=[], system_prompt="只回一个词。"
            )
            answer = str(getattr(resp, "completion_text", "") or "").strip().lower()
    except Exception as exc:
        cls = type(exc)
        name = cls.__name__
        mro = " ".join(x.__name__ for x in getattr(cls, "__mro__", []))
        # 按真实类型判断，不看名字里有没有 budget
        if "Unknown" in mro or "Unknown" in name:
            # 可能已经发出去了：不重发
            return "defer", f"unknown:{name}"
        if "Accounting" in mro or "Accounting" in name:
            # 记账失败但 sent=True：请求可能已发出，同样停止重发
            if getattr(exc, "sent", False):
                return "defer", f"unknown:{name}"
            return "defer", "waiting_budget"
        if "BudgetBlocked" in mro or "BudgetBlocked" in name:
            # receipt 里是准入层的真实原因，不能一律当额度不足
            receipt = getattr(exc, "receipt", None)
            reason = ""
            if isinstance(receipt, dict):
                reason = str(receipt.get("reason") or "")
            if not reason:
                reason = str(exc) or "budget_blocked"
            if "attempt" in reason:
                # 真的尝试耗尽：终态
                return "stop", "attempt_limit:" + reason
            if "budget" in reason or "quota" in reason:
                # 额度不足：等待，不是失败
                return "defer", "waiting_budget"
            # 其余都是「这次没资格」：别人在跑、快照变了、未到期。
            # 这些不能终结任何任务，只能安全跳过。
            return "skip", reason or "blocked"
        if "Timeout" in name or "Connect" in name:
            return "defer", f"unknown:{name}"
        return "defer", f"judge_error:{name}"

    for word in ("keep", "discard", "defer"):
        if answer.startswith(word):
            return word, "model"
    return "defer", "unclear_answer"


def apply_decision(
    store, task: dict, decision: str, *, automation=None, why: str = "",
    owner: str = "",
) -> dict:
    """把判断结果落到该来源版本上。"""
    key = str(task.get("key") or "")
    version = str(task.get("version") or "")
    now = time.strftime("%Y-%m-%dT%H:%M:%S")

    def _set_state(state: str, detail_extra: dict | None = None):
        """只改处理状态，绝不覆盖不可变来源。

        原时间、内容版本、全文、平台/账号/作者/来源标识必须原样保留，
        否则后续按空时间重算版本，来源身份就断了。
        """
        try:
            con = store._conn()
            try:
                row = con.execute(
                    "SELECT detail FROM qzone_seen WHERE key=? AND version=?",
                    (key, version),
                ).fetchone()
                kept = {}
                raw = _row(row, "detail")
                if raw:
                    try:
                        kept = json.loads(raw) or {}
                    except (TypeError, ValueError):
                        kept = {}
                if not isinstance(kept, dict):
                    kept = {}
                merged = dict(kept)
                for k, v in (detail_extra or {}).items():
                    merged[k] = v
                # 这三项是来源身份，任何分支都不许被清空
                for must in ("raw_body", "occurred_at", "content_version"):
                    if not merged.get(must) and task.get(must):
                        merged[must] = task.get(must)
                con.execute(
                    "UPDATE qzone_seen SET state=?, last_seen_at=?, detail=? "
                    "WHERE key=? AND version=? ",
                    (state, now, json.dumps(merged, ensure_ascii=False), key, version),
                )
                con.commit()
            finally:
                con.close()
        except Exception:
            pass

    job_key = "qzone_judge:%s:%s" % (key, version)

    if decision == "discard":
        # 只留浏览处理结果，不建星星
        _set_state("discarded_browse", {"decision": "discard"})
        _finish_job(store, job_key, "done", "discard")
        return {"decision": "discard", "memory_id": None}

    if decision == "skip":
        # 没取得所有权：不动来源、不动 job、不写结果。
        return {"decision": "skip", "memory_id": None, "reason": why}

    if decision == "stop":
        # 尝试耗尽：明确终态，后续不再领取
        _set_state("exhausted", {"decision": "stop", "reason": why})
        _finish_job(store, job_key, "exhausted", why)
        return {"decision": "stop", "memory_id": None, "reason": why}

    if decision == "defer":
        # 不同原因落不同持久状态，下一轮处理策略不同
        if why == "waiting_budget":
            _set_state("waiting_budget", {"decision": "defer", "reason": why})
            # job 回到 pending，等额度恢复再领
            _finish_job(store, job_key, "pending", "waiting_budget")
            return {"decision": "defer", "memory_id": None, "reason": why}
        if why.startswith("unknown:"):
            # 可能已经发出去了：不自动重发
            _set_state("unknown_request", {"decision": "defer", "reason": why})
            _finish_job(store, job_key, "unknown", why)
            return {"decision": "defer", "memory_id": None, "reason": why}
        _set_state("deferred", {"decision": "defer", "reason": why or "need_more_context"})
        # 普通 defer：推后 30 分钟再试，不是每轮都打
        try:
            con = store._conn()
            try:
                con.execute(
                    "UPDATE memory_retry_jobs SET state='pending', due_at=?, updated_at=? "
                    "WHERE job_key=? AND kind='qzone_judge'",
                    (time.time() + 1800, time.time(), job_key),
                )
                con.commit()
            finally:
                con.close()
        except Exception:
            pass
        return {"decision": "defer", "memory_id": None, "reason": why}

    job_key = "qzone_judge:%s:%s" % (key, version)

    # keep：走既有准入（含外部资格与事务守卫）
    # 用任务里保存的完整来源重建，不用摘要
    item = {
        "uin": task.get("author"),
        "tid": task.get("fid"),
        "content": task.get("body"),
        "account": task.get("account"),
        "create_time": task.get("occurred_at") or "",
        "source_id": "sha:" + _sha(task.get("body") or "")[:16],
    }
    try:
        stats = feed_write.remember(
            store,
            [item],
            account=str(task.get("account") or ""),
            automation=automation,
            owner=str(task.get("_owner") or ""),
        )
    except Exception as exc:
        _set_state("judge_failed", {"decision": "keep", "error": type(exc).__name__})
        return {"decision": "keep", "memory_id": None, "error": type(exc).__name__}
    if stats.get("written"):
        _finish_job(store, job_key, "done", "keep")
        return {"decision": "keep", "memory_id": None, "written": stats["written"]}
    _set_state("keep_rejected", {"decision": "keep", "stats": stats})
    _finish_job(store, job_key, "failed", "keep_rejected")
    return {"decision": "keep", "memory_id": None, "stats": stats}


def sweep_exhausted(store) -> int:
    """把已经超过尝试上限的遗留任务标成终态。

    pending_tasks 用 attempts<3 过滤，attempts>=3 的任务会永远隐身，
    既不被处理也不报错。这里显式收口。
    """
    if store is None:
        return 0
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    changed = 0
    try:
        con = store._conn()
        try:
            rows = con.execute(
                "SELECT j.job_key, j.attempts, s.key, s.version, s.detail "
                "FROM memory_retry_jobs j "
                "JOIN qzone_seen s "
                "  ON j.job_key = 'qzone_judge:' || s.key || ':' || s.version "
                "WHERE j.kind='qzone_judge' AND j.attempts >= 3 "
                "  AND s.state IN ('pending','deferred','waiting_budget')"
            ).fetchall()
            for r in rows:
                key = _row(r, "key")
                version = _row(r, "version")
                raw = _row(r, "detail")
                try:
                    d = json.loads(raw) if raw else {}
                except (TypeError, ValueError):
                    d = {}
                if not isinstance(d, dict):
                    d = {}
                d["decision"] = "stop"
                d["reason"] = "attempt_limit_legacy"
                con.execute(
                    "UPDATE qzone_seen SET state='exhausted', last_seen_at=?, "
                    "detail=? WHERE key=? AND version=? AND "
                    "state IN ('pending','deferred','waiting_budget')",
                    (now, json.dumps(d, ensure_ascii=False), key, version),
                )
                con.execute(
                    "UPDATE memory_retry_jobs SET state='exhausted', result=?, "
                    "updated_at=? WHERE job_key=? AND kind='qzone_judge'",
                    ("attempt_limit_legacy", time.time(), _row(r, "job_key")),
                )
                changed += 1
            con.commit()
        finally:
            con.close()
    except Exception:
        return changed
    return changed


def has_due_tasks(store) -> int:
    """还有没有需要处理的判断任务。

    包含「到期可处理」和「遗留超限待收口」两类：
    后者不需要额度或人格，也不该被调度就绪判断漏掉。
    """
    try:
        con = store._conn()
        try:
            due = con.execute(
                "SELECT COUNT(*) FROM qzone_seen s "
                "LEFT JOIN memory_retry_jobs j "
                "  ON j.job_key = 'qzone_judge:' || s.key || ':' || s.version "
                "WHERE s.state IN ('pending','deferred','waiting_budget') "
                "  AND (j.id IS NULL OR (j.due_at <= ? AND j.attempts < 3))",
                (time.time(),),
            ).fetchone()[0]
            legacy = con.execute(
                "SELECT COUNT(*) FROM qzone_seen s "
                "JOIN memory_retry_jobs j "
                "  ON j.job_key = 'qzone_judge:' || s.key || ':' || s.version "
                "WHERE j.kind='qzone_judge' AND j.attempts >= 3 "
                "  AND s.state IN ('pending','deferred','waiting_budget')",
            ).fetchone()[0]
            return int(due) + int(legacy)
        finally:
            con.close()
    except Exception:
        return 0


async def run_once(
    store, *, provider=None, automation=None, limit: int = 5,
    http=None, persona: str = "", endpoint: str = "", model: str = "",
    headers: dict | None = None, budget=None, gate=None, transport=None,
) -> dict:
    """跑一轮：取任务 → 判断 → 落结果。"""
    swept = sweep_exhausted(store)
    result = {"tasks": 0, "keep": 0, "discard": 0, "defer": 0, "stop": 0,
              "skip": 0, "errors": 0, "kept_saved": 0, "kept_failed": 0}
    reclaim_stale(store)
    for task in pending_tasks(store, limit):
        result["tasks"] += 1
        _owner = ""   # 并发保护在 feed_write 的 BEGIN IMMEDIATE + claiming 里
        try:
            # 每个任务用自己的真实 job_id 和预算准入
            _task_http = http
            if budget is not None and gate is not None and transport is not None:
                _built = _admit_for(
                    automation, task, budget, gate, transport, purpose="repair", store_ref=store
                )
                if _built is None:
                    result["defer"] = result.get("defer", 0) + 1
                    result["waiting_budget"] = result.get("waiting_budget", 0) + 1
                    continue
                _task_http = _built
            decision, why = await judge(
                task.get("body"),
                task.get("author"),
                provider=provider,
                http=_task_http,
                persona=persona,
                endpoint=endpoint,
                model=model,
                headers=headers,
            )
            outcome = await asyncio.to_thread(
                apply_decision,
                store, task, decision, automation=automation, why=why,
                owner=_owner,
            )
            result[decision] = result.get(decision, 0) + 1
            # 决定保留 ≠ 实际保存成功，分开计数
            if decision == "keep":
                if outcome.get("written"):
                    result["kept_saved"] += 1
                else:
                    result["kept_failed"] += 1
            outcome["why"] = why
        except Exception:
            result["errors"] += 1
    return result
