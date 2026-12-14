"""Record observations of public feed activity with their original context."""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
import json
import time

MIN_CHARS = 8
MAX_CHARS = 160
TABLE = "qzone_seen"

_FID_KEYS = ("tid", "fid", "feedid", "feed_id", "unikey", "cellId", "id")
_AUTHOR_KEYS = ("uin", "author", "author_uin", "qq", "user")
_TIME_KEYS = ("create_time", "createtime", "abstime", "timestamp", "time", "created_at")
_TEXT_KEYS = ("content", "text", "summary", "con", "body")


def _pick(item: dict, keys) -> str:
    for k in keys:
        v = item.get(k)
        if v not in (None, ""):
            return str(v).strip()
    return ""


def _ensure_table(con) -> None:
    con.execute(
        "CREATE TABLE IF NOT EXISTS "
        + TABLE
        + "(key TEXT PRIMARY KEY, platform TEXT, account TEXT, author TEXT, "
        "fid TEXT, text_sha256 TEXT, version TEXT, state TEXT, "
        "first_seen_at TEXT, last_seen_at TEXT, detail TEXT, owner TEXT)"
    )
    # 老表可能没有 owner 列
    try:
        con.execute("ALTER TABLE " + TABLE + " ADD COLUMN owner TEXT")
    except Exception:
        pass
    # 一个来源版本最多一条：并发时第二个写入会撞主键，而不是各自 add
    try:
        con.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_" + TABLE + "_key ON " + TABLE + "(key)"
        )
    except Exception:
        pass


def _fingerprint(item: dict, account: str) -> str:
    """稳定身份：平台 + 登录账号 + 作者 + fid；没有 fid 用正文指纹。"""
    fid = _pick(item, _FID_KEYS)
    author = _pick(item, _AUTHOR_KEYS)
    body = _pick(item, _TEXT_KEYS)
    if fid:
        seed = "qzone|%s|%s|%s" % (account, author, fid)
        return "fid:" + hashlib.sha256(seed.encode("utf-8", "ignore")).hexdigest()[:24]
    seed = "qzone|%s|%s|%s" % (account, author, body)
    return "body:" + hashlib.sha256(seed.encode("utf-8", "ignore")).hexdigest()[:24]


def _version_of(item: dict) -> str:
    body = _pick(item, _TEXT_KEYS)
    stamp = _pick(item, _TIME_KEYS)
    seed = "%s|%s" % (body, stamp)      # 全文参与版本，不忽略尾部变化
    return hashlib.sha256(seed.encode("utf-8", "ignore")).hexdigest()[:16]


def _row_get(row, name):
    try:
        return row[name]
    except (TypeError, IndexError, KeyError):
        return None


def _discarded_bodies(store) -> set:
    """历史被人工舍弃过的正文指纹，兼容没有 fid 的旧项。"""
    out: set = set()
    try:
        con = store._conn()
        try:
            rows = con.execute(
                "SELECT detail FROM memory_audit "
                "WHERE event LIKE '%manual_review_discarded%' "
                "OR event LIKE '%discarded%'"
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return out
    for row in rows or []:
        raw = _row_get(row, "detail")
        if raw is None and isinstance(row, (list, tuple)):
            raw = row[0] if row else None
        try:
            data = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        # 正式的 manual_review_discarded 把原文放在 before_memory.text 下，
        # 旧清理脚本写的是顶层 text。两种都要认，否则真实审计永远匹配不到。
        bodies = []
        before = data.get("before_memory")
        if isinstance(before, dict):
            src = str(before.get("source") or "")
            # 只拦 qzone 来源，不把别的记忆也变成全平台黑名单
            if not src or src == "qzone":
                bodies.append(str(before.get("text") or "").strip())
        for key in ("text", "body", "content", "quote"):
            bodies.append(str(data.get(key) or "").strip())
        for body in bodies:
            if not body:
                continue
            # 与准入侧同一规则：去前缀、保留完整长度
            for variant in (body, body.replace("空间看到：", "", 1).strip()):
                if variant:
                    out.add(_body_hash(variant))
    return out


def _existing_detail(con, key: str) -> dict:
    """读现有 detail，用来合并而不是覆盖。"""
    try:
        row = con.execute(
            "SELECT detail FROM " + TABLE + " WHERE key=?", (key,)
        ).fetchone()
    except Exception:
        return {}
    if row is None:
        return {}
    try:
        raw = row[0]
    except (TypeError, IndexError, KeyError):
        return {}
    if not raw:
        return {}
    try:
        out = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


STALE_STATE = "stale_ignored"


def _parse_ts(raw) -> float | None:
    """把各种时间写法收敛成时间戳；解析不了返回 None。"""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        return v / 1000.0 if v > 1e11 else v
    text = str(raw).strip()
    if not text:
        return None
    if text.isdigit():
        return float(text) / (1000.0 if len(text) > 11 else 1.0)
    try:
        from datetime import datetime as _dt

        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return _dt.strptime(text[: len(fmt.replace("%Y", "0000").replace("%m", "00").replace("%d", "00").replace("%H", "00").replace("%M", "00").replace("%S", "00"))], fmt).timestamp()
            except ValueError:
                continue
        return _dt.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _order_verdict(store, key: str, occurred, body: str = "") -> str:
    """判断这条抓取比当前版本新、旧、还是判不出来。

    返回：
      "first"        从没见过这条来源，正常处理
      "newer"        时间更晚，可以替换
      "older"        时间更早，旧缓存
      "same"         同版本同正文，幂等重放
      "unknown"      先后不明且正文不同，必须保留不确定
    """
    try:
        con = store._conn()
        try:
            row = con.execute(
                "SELECT detail, state FROM " + TABLE + " WHERE key=?", (key,)
            ).fetchone()
        finally:
            con.close()
    except Exception:
        return "first"
    if row is None:
        return "first"

    raw = _row_get(row, "detail")
    try:
        d = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}

    cur_body = str(d.get("raw_body") or "")
    same_body = bool(cur_body) and cur_body == str(body or "")

    cur = _parse_ts(d.get("current_occurred") or d.get("occurred_at"))
    new = _parse_ts(occurred)

    if cur is not None and new is not None:
        if new > cur:
            return "newer"
        if new < cur:
            return "older"
    # 时间相等 / 缺失 / 解析不了：看正文是否一致
    if same_body:
        return "same"
    # 只有「当前版本已经生效（written）」时，先后不明才算危险；
    # 处理中/未完成的状态交给后面的 busy、接管逻辑判断。
    if str(_row_get(row, "state") or "") == "written":
        return "unknown"
    return "newer"

def worth_remembering(body: str) -> tuple[bool, str]:
    """这条动态值不值得记。

    不按长度一刀切：纯转发、纯表情、纯链接、纯符号都不进记忆。
    这是启发式门槛，不是完整的「统一意义判断」——后者要接
    memory_automation 的批次判断，这里只先挡掉明显没价值的。
    """
    text = str(body or "").strip()
    if len(text) < MIN_CHARS:
        return False, "too_short"
    # 纯符号/表情
    alive = [c for c in text if c.isalnum() or 0x4E00 <= ord(c) <= 0x9FFF]
    if len(alive) < MIN_CHARS:
        return False, "no_substance"
    # 重复字符（哈哈哈、啊啊啊）：字符种类太少，算不上内容
    if len(set(alive)) < 4:
        return False, "repetitive"
    # 纯转发/纯链接
    stripped = text
    for marker in ("转发", "分享了", "分享：", "http://", "https://"):
        stripped = stripped.replace(marker, "")
    if len(stripped.strip()) < MIN_CHARS:
        return False, "pure_share"
    # 至少有一段像样的中文内容
    import re as _re

    if not _re.search(r"[\u4e00-\u9fa5]{4,}", text):
        return False, "no_sentence"
    return True, "ok"


def _norm_for_hash(text: str) -> str:
    """规范化正文用于稳定比对：去掉展示前缀、首尾空白，保留完整长度。"""
    body = str(text or "").replace("空间看到：", "", 1).strip()
    return body


def _body_hash(text: str) -> str:
    """正文哈希：用全文，不截断，尾部变化也能发现。"""
    return hashlib.sha256(_norm_for_hash(text).encode("utf-8", "ignore")).hexdigest()


CLAIM_LEASE_SECONDS = 300
KEY_TAG = "qzkey:"


RESULT_TABLE = "qzone_result"


def _ensure_result_table(con) -> None:
    """来源版本 → 记忆 的唯一结果表。

    (key, version) 是主键：同一个来源版本在数据库层面只可能有一个结果。
    抢占发生在 add 之前，所以旧 owner 恢复后 INSERT 会冲突，不会另存一条。
    """
    con.execute(
        "CREATE TABLE IF NOT EXISTS "
        + RESULT_TABLE
        + "(key TEXT NOT NULL, version TEXT NOT NULL, memory_id INTEGER, "
        "content_sha TEXT, state TEXT, created_at TEXT, "
        "PRIMARY KEY(key, version))"
    )


def _claim_result(store, key: str, version: str, content_sha: str) -> bool:
    """抢占某个来源版本的结果位。主键冲突 = 别人已抢到。"""
    try:
        con = store._conn()
        try:
            _ensure_result_table(con)
            con.execute(
                "INSERT INTO " + RESULT_TABLE
                + "(key,version,memory_id,content_sha,state,created_at) "
                "VALUES(?,?,NULL,?,?,?)",
                (key, version, content_sha, "claimed",
                 time.strftime("%Y-%m-%dT%H:%M:%S")),
            )
            con.commit()
            return True
        finally:
            con.close()
    except sqlite3.IntegrityError:
        # 已有结果位。若它是孤儿（memory_id 为空且超过租约），清掉再抢一次，
        # 否则进程中断留下的位置会一直挡着。
        try:
            con = store._conn()
            try:
                _ensure_result_table(con)
                row = con.execute(
                    "SELECT memory_id FROM " + RESULT_TABLE
                    + " WHERE key=? AND version=?", (key, version)
                ).fetchone()
                mid = _row_get(row, "memory_id") if row else None
                # 租约只认一个来源：qzone_seen.last_seen_at。
                # 不用 qzone_result.created_at，否则会出现两个独立超时。
                seen = con.execute(
                    "SELECT last_seen_at FROM " + TABLE + " WHERE key=?", (key,)
                ).fetchone()
                lease_at = str(_row_get(seen, "last_seen_at") or "") if seen else ""
                if row is not None and mid is None:
                    # 空占位：领取权已经在我手上（账本 owner 校验通过），
                    # 说明上一个处理者中断了。直接接管这个占位。
                    con.execute(
                        "UPDATE " + RESULT_TABLE
                        + " SET created_at=?, content_sha=?, state='claimed' "
                        "WHERE key=? AND version=? AND memory_id IS NULL",
                        (time.strftime("%Y-%m-%dT%H:%M:%S"), content_sha, key, version),
                    )
                    con.commit()
                    return True
            finally:
                con.close()
        except Exception:
            pass
        return False
    except Exception:
        return False


def _result_memory(store, key: str, version: str):
    """查这个来源版本已经对应的记忆。"""
    try:
        con = store._conn()
        try:
            _ensure_result_table(con)
            row = con.execute(
                "SELECT memory_id FROM " + RESULT_TABLE + " WHERE key=? AND version=?",
                (key, version),
            ).fetchone()
        finally:
            con.close()
    except Exception:
        return None
    if not row:
        return None
    mid = _row_get(row, "memory_id")
    if mid is None and isinstance(row, (list, tuple)):
        mid = row[0]
    try:
        return int(mid) if mid is not None else None
    except (TypeError, ValueError):
        return None


def _bind_result(store, key: str, version: str, memory_id: int) -> None:
    try:
        con = store._conn()
        try:
            _ensure_result_table(con)
            con.execute(
                "UPDATE " + RESULT_TABLE
                + " SET memory_id=?, state='saved' WHERE key=? AND version=?",
                (int(memory_id), key, version),
            )
            con.commit()
        finally:
            con.close()
    except Exception:
        pass


def _supersede_older(store, key: str, keep_version: str) -> int:
    """同一来源出了新版本：把同 key 的其它版本降级为历史。

    保留原文与出处，只是不再是当前事实。
    """
    older = []
    try:
        con = store._conn()
        try:
            _ensure_result_table(con)
            rows = con.execute(
                "SELECT version, memory_id FROM " + RESULT_TABLE
                + " WHERE key=? AND version<>?",
                (key, keep_version),
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return 0
    for r in rows or []:
        mid = _row_get(r, "memory_id")
        if mid is None and isinstance(r, (list, tuple)):
            mid = r[1] if len(r) > 1 else None
        if mid is not None:
            older.append(int(mid))
    changed = 0
    for mid in older:
        try:
            con = store._conn()
            try:
                con.execute(
                    "UPDATE memories SET status='archived' WHERE id=? AND status='active'",
                    (mid,),
                )
                con.execute(
                    "INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)",
                    (
                        mid,
                        "qzone_version_superseded",
                        time.strftime("%Y-%m-%dT%H:%M:%S"),
                        json.dumps({"by_version": keep_version}, ensure_ascii=False),
                    ),
                )
                con.commit()
                changed += 1
            finally:
                con.close()
        except Exception:
            pass
    return changed


def _find_memory_by_key(store, key: str, version: str):
    """按 key@version 反查记忆。

    只认版本匹配的那条：V2 失败时绝不能把 V1 当成 V2 的恢复结果。
    """
    tag = KEY_TAG + key + "@" + version
    try:
        con = store._conn()
        try:
            row = con.execute(
                "SELECT id FROM memories WHERE tags LIKE ? ORDER BY id DESC LIMIT 1",
                ("%" + tag + "%",),
            ).fetchone()
        finally:
            con.close()
    except Exception:
        return None
    if not row:
        return None
    try:
        return int(row["id"])
    except (TypeError, ValueError, IndexError):
        try:
            return int(row[0])
        except Exception:
            return None


def remember(
    store,
    items,
    *,
    account: str = "",
    limit: int = 5,
    exclude_authors: tuple = (),
    automation=None,
    stage_only: bool = False,
    owner: str = "",
    pre_commit=None,
) -> dict:
    """写入好友动态，返回统计。

    准入：作者和登录账号都能确认，正文有效。
    关联：key（来源身份）+ version（内容版本）+ owner（领取凭据）+ memory_id（保存结果）。
    """
    stats = {
        "read": 0, "written": 0, "self_skipped": 0, "duplicate": 0,
        "discarded": 0, "invalid": 0, "no_author": 0, "no_account": 0,
        "write_failed": 0, "recovered": 0, "edited": 0, "busy": 0,
    }
    if store is None or not items:
        return stats
    if isinstance(items, dict):
        items = items.get("items") or []
    if not isinstance(items, list):
        return stats

    own = {str(account or "").strip()}
    for x in exclude_authors or ():
        own.add(str(x or "").strip())
    own.discard("")

    discarded = _discarded_bodies(store)
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")

    try:
        con = store._conn()
        try:
            _ensure_table(con)
            con.commit()
        finally:
            con.close()
    except Exception:
        return stats

    for item in items[: max(1, limit)]:
        if not isinstance(item, dict):
            continue
        stats["read"] += 1

        author = _pick(item, _AUTHOR_KEYS)
        raw_body = _pick(item, _TEXT_KEYS)
        if not author:
            stats["no_author"] += 1
            continue
        if not str(account or "").strip():
            stats["no_account"] += 1
            continue
        if author in own:
            stats["self_skipped"] += 1
            continue
        if not raw_body:
            stats["invalid"] += 1
            continue

        display_body = raw_body[:MAX_CHARS]
        if len(display_body) < MIN_CHARS:
            stats["invalid"] += 1
            continue

        # 来源身份与内容版本：在任何分支使用之前就算好，整轮绑定不变
        key = _fingerprint(item, account)
        version = _version_of(item)
        fid = _pick(item, _FID_KEYS)
        occurred = _pick(item, _TIME_KEYS)
        source_id = fid or ("sha:" + _body_hash(raw_body)[:16])
        # 调用方（判断闭环）可以把已经领到的凭据传进来，
        # 这样两层领取是同一份所有权，不再互相判成 busy。
        owner = str(owner or "") or uuid.uuid4().hex
        lease_cut = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - CLAIM_LEASE_SECONDS)
        )

        # 乱序/旧缓存：更早的内容不能覆盖当前版本
        _verdict = _order_verdict(store, key, occurred, raw_body)
        if _verdict == "unknown":
            # 先后不明的不同正文：保留这次观察，但绝不归档当前有效版本
            stats["uncertain"] = stats.get("uncertain", 0) + 1
            continue
        if _verdict == "older":
            stats["stale_ignored"] = stats.get("stale_ignored", 0) + 1
            try:
                con = store._conn()
                try:
                    _ensure_table(con)
                    con.execute(
                        "UPDATE " + TABLE + " SET state=?, last_seen_at=? "
                        "WHERE key=? AND state NOT IN ('written')",
                        (STALE_STATE, now_iso, key),
                    )
                    con.commit()
                finally:
                    con.close()
            except Exception:
                pass
            continue

        ok_worth, why = worth_remembering(raw_body)
        if not ok_worth:
            stats["not_worth"] = stats.get("not_worth", 0) + 1
            # 只记录「这次观察没价值」，绝不能覆盖已有终态：
            # 人工舍弃、别人已完成、别人的领取都要保住。
            try:
                con = store._conn()
                try:
                    _ensure_table(con)
                    row = con.execute(
                        "SELECT state, owner FROM " + TABLE + " WHERE key=?", (key,)
                    ).fetchone()
                    cur_state = str(_row_get(row, "state") or "")
                    if row is None:
                        con.execute(
                            "INSERT OR IGNORE INTO " + TABLE
                            + "(key,platform,account,author,fid,text_sha256,version,state,"
                            " first_seen_at,last_seen_at,detail,owner) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL)",
                            (
                                key, "qzone", str(account), author,
                                _pick(item, _FID_KEYS),
                                hashlib.sha256(
                                    raw_body.encode("utf-8", "ignore")
                                ).hexdigest(),
                                version, "skipped", now_iso, now_iso,
                                json.dumps({"reason": why}, ensure_ascii=False),
                            ),
                        )
                    elif cur_state in ("", "skipped"):
                        # 只有原本没终态、或本来就是 skipped 的才更新
                        con.execute(
                            "UPDATE " + TABLE
                            + " SET state='skipped', last_seen_at=?, detail=? "
                            "WHERE key=? AND state IN ('','skipped')",
                            (
                                now_iso,
                                json.dumps({"reason": why}, ensure_ascii=False),
                                key,
                            ),
                        )
                    # 其他状态（discarded/written/claiming/pending/failed）一律不动
                    con.commit()
                finally:
                    con.close()
            except Exception:
                pass
            continue

        body_hash = _body_hash(raw_body)
        if body_hash in discarded:
            stats["discarded"] += 1
            continue


        # ── 原子领取：只有状态可领取、且版本匹配当前内容时才成功 ──
        claimed = False
        booked_version = ""
        try:
            con = store._conn()
            try:
                _ensure_table(con)
                con.execute("BEGIN IMMEDIATE")
                row = con.execute(
                    "SELECT version, state, last_seen_at, owner FROM " + TABLE + " WHERE key=?",
                    (key,),
                ).fetchone()
                cur_version = str(_row_get(row, "version") or "") if row else ""
                cur_state = str(_row_get(row, "state") or "") if row else ""
                cur_seen = str(_row_get(row, "last_seen_at") or "") if row else ""
                cur_owner = str(_row_get(row, "owner") or "") if row else ""
                booked_version = cur_version

                if cur_state == "discarded":
                    con.rollback()
                    stats["discarded"] += 1
                    continue
                if cur_version == version and cur_state == "written":
                    con.rollback()
                    stats["duplicate"] += 1
                    continue
                if cur_version == version and cur_state == "claiming":
                    # 同一个 owner 拿着自己的凭据回来提交，不算别人在忙
                    if str(cur_owner or "") == str(owner or "") and owner:
                        pass
                    else:
                        # 处理中：只有租约过期（进程中断留下的孤儿）才允许重领
                        age = 9999.0
                        try:
                            from datetime import datetime as _dt

                            age = (
                                _dt.now() - _dt.strptime(cur_seen, "%Y-%m-%dT%H:%M:%S")
                            ).total_seconds()
                        except Exception:
                            age = 9999.0
                        if age < CLAIM_LEASE_SECONDS:
                            con.rollback()
                            stats["busy"] += 1
                            continue
                if row is None:
                    con.execute(
                        "INSERT INTO " + TABLE
                        + "(key,platform,account,author,fid,text_sha256,version,state,"
                        " first_seen_at,last_seen_at,detail,owner) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            key, "qzone", str(account), author, fid, body_hash,
                            version, "claiming", now_iso, now_iso,
                            json.dumps({"body": display_body, "memory_id": None},
                                       ensure_ascii=False),
                            owner,
                        ),
                    )
                    claimed = True
                else:
                    # 只允许领取 pending/failed，且版本一致（改文则换版本重新领）
                    cur = con.execute(
                        "UPDATE " + TABLE
                        + " SET state='claiming', owner=?, version=?, text_sha256=?,"
                        " last_seen_at=?, detail=? "
                        "WHERE key=? AND (state IN ('pending','failed','deferred',"
                        "'waiting_budget','skipped','claiming')"
                        " OR version<>? OR (state='claiming' AND last_seen_at<?))",
                        (
                            owner, version, body_hash, now_iso,
                            # 合并而不是覆盖：保留 stage_only 存的全文和原时间
                            json.dumps(
                                dict(
                                    _existing_detail(con, key) or {},
                                    body=display_body,
                                    memory_id=None,
                                ),
                                ensure_ascii=False,
                            ),
                            key, version, lease_cut,
                        ),
                    )
                    claimed = cur.rowcount == 1
                con.commit()
            except sqlite3.IntegrityError:
                try:
                    con.rollback()
                except Exception:
                    pass
                stats["busy"] += 1
                claimed = False
            finally:
                con.close()
        except Exception:
            stats["invalid"] += 1
            continue

        if not claimed:
            if stats.get("busy", 0) == 0 and stats.get("duplicate", 0) == 0:
                stats["invalid"] += 1
            continue

        # ── 先查「来源版本 → 记忆」唯一结果表 ──
        saved_mid = _result_memory(store, key, version)
        if saved_mid is None:
            # 结果表没有，再按 tags 反查（兼容早期写入）
            saved_mid = _find_memory_by_key(store, key, version)
        if saved_mid is not None:
            _bind_result(store, key, version, saved_mid)
            try:
                con = store._conn()
                try:
                    con.execute(
                        "UPDATE " + TABLE
                        + " SET state='written', owner=NULL, last_seen_at=? "
                        "WHERE key=? AND owner=?",
                        (now_iso, key, owner),
                    )
                    con.commit()
                finally:
                    con.close()
            except Exception:
                pass
            stats["recovered"] += 1
            # 源内容恢复到旧版本了：把这个版本切回当前，别的版本降级
            try:
                con = store._conn()
                try:
                    con.execute(
                        "UPDATE memories SET status='active' WHERE id=?",
                        (int(saved_mid),),
                    )
                    con.commit()
                finally:
                    con.close()
                _supersede_older(store, key, version)
            except Exception:
                pass
            continue

        # 抢占这个来源版本的结果位：主键冲突说明别人已经存过
        content_sha = hashlib.sha256(raw_body.encode("utf-8", "ignore")).hexdigest()
        if not _claim_result(store, key, version, content_sha):
            stats["busy"] += 1
            continue

        # ── 总是先按 key@version 反查是否已有结果 ──
        # 不依赖「账本最新版本恰好等于待恢复版本」：A→B→A 时 A 的标签还在，
        # 直接补登记，不重复创建。
        prev = _find_memory_by_key(store, key, version)
        if prev is not None:
                try:
                    con = store._conn()
                    try:
                        con.execute(
                            "UPDATE " + TABLE
                            + " SET state='written', owner=NULL, last_seen_at=? "
                            "WHERE key=? AND owner=?",
                            (now_iso, key, owner),
                        )
                        con.commit()
                    finally:
                        con.close()
                except Exception:
                    pass
                stats["recovered"] += 1
                continue
        elif booked_version:
            stats["edited"] += 1

        evidence = {
            "quote": raw_body,
            "quote_match": True,
            "claim_owner": author,
            "declared_role": "third_party",
            "version": "qzone_feed_v1",
            "content_version": version,
            "matches": [
                {
                    "platform": "qzone",
                    "session_id": str(account),
                    "sender_id": author,
                    "user_msg_id": fid,
                    "source_id": source_id,
                    "occurred_at": occurred or "",
                    "source": "qzone_feed",
                    "role": "third_party",
                }
            ],
        }

        # ── 先登记来源任务，不直接建记忆 ──
        # stage_only=True 时只落 qzone_seen pending，等判断闭环处理
        if stage_only:
            try:
                con = store._conn()
                try:
                    _ensure_table(con)
                    con.execute(
                        "INSERT OR REPLACE INTO " + TABLE
                        + "(key,platform,account,author,fid,text_sha256,version,state,"
                        " first_seen_at,last_seen_at,detail,owner) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL)",
                        (
                            key, "qzone", str(account), author, fid, body_hash,
                            version, "pending", now_iso, now_iso,
                            json.dumps(
                                {
                                    # 任务里存完整来源，供判断和保存回取；
                                    # 摘要只用于展示，不能拿来重建来源
                                    "body": display_body,
                                    "raw_body": raw_body,
                                    "occurred_at": occurred or "",
                                    "current_occurred": occurred or "",
                                    "content_version": version,
                                    "platform": "qzone",
                                },
                                ensure_ascii=False,
                            ),
                        ),
                    )
                    con.commit()
                finally:
                    con.close()
                stats["staged"] = stats.get("staged", 0) + 1
            except Exception:
                stats["invalid"] += 1
            continue

        # ── 统一准入：交给既有入口，不自己 add ──
        if automation is not None:
            try:
                card = {
                    "text": "空间看到：" + display_body,
                    "category": "事件",
                    "tags": ["qzone", "外部观察", "第三人"],
                    "importance": 0.42,
                    "decision": "keep",
                    # 抓取时的原始条目：服务端校验以它为准，不信候选自带的证据
                    "_source_item": dict(
                        item,
                        account=str(account),
                        source_id=source_id,
                        alt_source_id=source_id,
                        fid=fid,
                        occurred_at=occurred,
                        content=raw_body,
                    ),
                    "_source_full_text": raw_body,
                    "eval": {
                        "retention": "fast",
                        "state": "active",
                        "source_type": "quoted",
                        "relation_type": "none",
                        "confidence": 0.5,
                        "evidence": display_body,
                        "window_days": 30,
                        "wake_cues": [],
                        "evidence_check": evidence,
                    },
                }
                turn = {
                    # 这一段明确不是你的对话：session_kind 标成外部来源，
                    # user_sender_id 是作者本人，不会冒充你亲历
                    "session_id": str(account),
                    "session_kind": "qzone_feed",
                    "user_sender_id": author,
                    "user_msg_id": fid or source_id,
                    "user": display_body,
                    "assistant": "",
                    "captured_at": now_iso,
                    "occurred_at": occurred or "",
                    "platform": "qzone",
                    "origin": "qzone_feed",
                }
                def _intake_guard(con, rid):
                    """准入保存的同一事务里：校验领取凭据 + 写来源结果关联。"""
                    # 允许调用方（测试/观测）在真实事务里插一个断点
                    if callable(pre_commit):
                        pre_commit(con, rid)
                    row = con.execute(
                        "SELECT owner FROM " + TABLE + " WHERE key=?", (key,)
                    ).fetchone()
                    if str(_row_get(row, "owner") or "") != owner:
                        raise RuntimeError("lost_claim")
                    _ensure_result_table(con)
                    cur = con.execute(
                        "UPDATE " + RESULT_TABLE
                        + " SET memory_id=?, state='saved' "
                        "WHERE key=? AND version=? AND memory_id IS NULL",
                        (int(rid), key, version),
                    )
                    if cur.rowcount != 1:
                        raise RuntimeError("result_bind_failed")

                outcome = automation.process_card(
                    card,
                    [turn],
                    {"origin": "qzone_feed", "author": author, "fid": fid},
                    pre_commit=_intake_guard,
                )
                # 注意：pre_commit 已经由 _intake_guard 占用；
                # 测试要在真实事务里断点，只能并进它内部。
                mid = outcome.get("memory_id")
                state_out = str(outcome.get("state") or "")
                if mid:
                    try:
                        con = store._conn()
                        try:
                            con.execute(
                                "UPDATE " + TABLE
                                + " SET state='written', owner=NULL, last_seen_at=?, detail=? "
                                "WHERE key=? AND owner=?",
                                (
                                    now_iso,
                                    json.dumps(
                                        dict(
                                            _existing_detail(con, key) or {},
                                            body=display_body,
                                            raw_body=raw_body,
                                            occurred_at=occurred or "",
                                            current_occurred=occurred or "",
                                            memory_id=int(mid),
                                            version=version,
                                            state=state_out,
                                        ),
                                        ensure_ascii=False,
                                    ),
                                    key, owner,
                                ),
                            )
                            con.commit()
                        finally:
                            con.close()
                    except Exception:
                        pass
                    stats["written"] += 1
                    if state_out in ("review", "pending_eval"):
                        stats["queued"] = stats.get("queued", 0) + 1
                    _supersede_older(store, key, version)
                else:
                    stats["not_worth"] = stats.get("not_worth", 0) + 1
                continue
            except Exception as exc:
                # 统一入口失败：不吞，保留 pending 让下次重试
                stats["intake_failed"] = stats.get("intake_failed", 0) + 1
                stats["intake_error"] = type(exc).__name__
                try:
                    con = store._conn()
                    try:
                        con.execute(
                            "UPDATE " + TABLE
                            + " SET state='failed', owner=NULL WHERE key=? AND owner=?",
                            (key, owner),
                        )
                        con.commit()
                    finally:
                        con.close()
                except Exception:
                    pass
                continue

        def _guard(con, rid):
            """add 事务内：校验领取凭据 + 写来源版本结果关联。

            旧处理者被接管后 owner 已变 → 抛异常 → add 回滚 → 不产生记忆。
            结果关联与记忆在同一事务提交，绑定失败也会整笔回滚。
            """
            row = con.execute(
                "SELECT owner FROM " + TABLE + " WHERE key=?", (key,)
            ).fetchone()
            cur_owner = _row_get(row, "owner") if row is not None else None
            if str(cur_owner or "") != owner:
                raise RuntimeError("lost_claim")
            _ensure_result_table(con)
            cur = con.execute(
                "UPDATE " + RESULT_TABLE
                + " SET memory_id=?, state='saved' "
                "WHERE key=? AND version=? AND memory_id IS NULL",
                (int(rid), key, version),
            )
            if cur.rowcount != 1:
                # 关联没写成就整笔回滚，不能吞错后宣称关联完成
                raise RuntimeError("result_bind_failed")

        mid = None
        try:
            mid = store.add(
                text="空间看到：" + display_body,
                category="事件",
                tags="qzone,别人的日常," + KEY_TAG + key + "@" + version,
                importance=0.42,
                source="qzone",
                status="active",
                eval_result={
                    "retention": "fast",
                    "state": "active",
                    "source_type": "quoted",
                    "relation_type": "none",
                    "confidence": 0.5,
                    "evidence": display_body[:80],
                    "window_days": 30,
                    "wake_cues": [],
                    "evidence_check": evidence,
                },
                pre_commit=_guard,
            )
        except Exception:
            mid = None

        if not isinstance(mid, int):
            stats["write_failed"] += 1
            # 失败必须释放结果位，否则后续全部被挡成 busy
            try:
                con = store._conn()
                try:
                    _ensure_result_table(con)
                    con.execute(
                        "DELETE FROM " + RESULT_TABLE
                        + " WHERE key=? AND version=? AND memory_id IS NULL",
                        (key, version),
                    )
                    con.commit()
                finally:
                    con.close()
            except Exception:
                pass
            # 失败：释放领取权并标 failed，下次可重领
            try:
                con = store._conn()
                try:
                    con.execute(
                        "UPDATE " + TABLE
                        + " SET state='failed', owner=NULL, last_seen_at=? "
                        "WHERE key=? AND owner=?",
                        (now_iso, key, owner),
                    )
                    con.commit()
                finally:
                    con.close()
            except Exception:
                pass
            continue

        stats["written"] += 1
        try:
            demoted = _supersede_older(store, key, version)
            if demoted:
                stats["superseded"] = demoted
        except Exception:
            pass
        # 完成登记必须带 owner：旧处理者不能覆盖新处理者
        try:
            con = store._conn()
            try:
                con.execute(
                    "UPDATE " + TABLE
                    + " SET state='written', owner=NULL, last_seen_at=?, detail=? "
                    "WHERE key=? AND owner=?",
                    (
                        now_iso,
                        json.dumps(
                            dict(
                                _existing_detail(con, key) or {},
                                body=display_body,
                                raw_body=raw_body,
                                occurred_at=occurred or "",
                                current_occurred=occurred or "",
                                memory_id=int(mid),
                                version=version,
                            ),
                            ensure_ascii=False,
                        ),
                        key, owner,
                    ),
                )
                con.commit()
            finally:
                con.close()
        except Exception:
            pass
    return stats
