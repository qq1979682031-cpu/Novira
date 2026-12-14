"""Read-only event disambiguation using source-grounded dates, never insert time."""

from __future__ import annotations

import calendar
import datetime as dt
import math
import re

import jieba

_TZ = dt.timezone(dt.timedelta(hours=8))
_STOP = {
    "你",
    "记得",
    "记不记得",
    "还记得",
    "之前",
    "以前",
    "过去",
    "那次",
    "哪次",
    "那天",
    "哪天",
    "一次",
    "那回",
    "当时",
    "时候",
    "发生",
    "事情",
    "什么",
    "怎么",
    "怎么样",
    "那个",
    "我们",
    "我和",
    "一起",
    "今天",
    "昨天",
    "前天",
    "大前天",
    "上个月",
    "这个月",
    "本月",
    "上月",
    "去年",
    "今年",
    "上周",
    "这周",
    "上次",
    "最近",
    "最后",
    "那一次",
    "哪一次",
    "记得吗",
    "感觉",
    "计划",
    "打算",
    "准备",
    "想去",
    "第一次",
    "最近一次",
    "到底",
    "不是",
    "知道",
    "能不能",
    "有没有",
    "就是",
    "哪一",
}


def event_window(text, now):
    """Resolve date constraints without inventing an omitted month or year.

    Args:
        text: Query or a single source quote.
        now: Actual query time or that quote's source message time.

    Returns:
        Start/end dates, optional month/day pattern, and a validity reason.
        Missing years remain patterns rather than silently choosing last year.
    """
    text = str(text or "")
    now = now.astimezone(_TZ) if now.tzinfo else now.replace(tzinfo=_TZ)
    result = {"start": None, "end": None, "pattern": None, "reason": "unspecified"}
    windows = []
    try:
        dates = list(
            re.finditer(
                r"(?<!\d)(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})(?:[号日])?", text
            )
        )
        scrubbed = text
        for match in dates:
            day = dt.date(*map(int, match.groups()))
            windows.append((day, day))
            scrubbed = scrubbed.replace(match.group(), "")
        relative = re.findall(r"大前天|前天|昨天|今天|明天|后天", scrubbed)
        for word in relative:
            day = now.date() + dt.timedelta(
                days={
                    "大前天": -3,
                    "前天": -2,
                    "昨天": -1,
                    "今天": 0,
                    "明天": 1,
                    "后天": 2,
                }[word]
            )
            windows.append((day, day))
        for word in re.findall(r"上个月|上月|这个月|本月|下个月", scrubbed):
            offset = -1 if word in ("上个月", "上月") else 1 if word == "下个月" else 0
            number = now.year * 12 + now.month - 1 + offset
            year, month = divmod(number, 12)
            month += 1
            windows.append(
                (
                    dt.date(year, month, 1),
                    dt.date(year, month, calendar.monthrange(year, month)[1]),
                )
            )
        weekday = re.findall(
            r"(上|这|本|下)?(?:周|星期)([一二三四五六日天])?", scrubbed
        )
        for prefix, name in weekday:
            start = (
                now.date()
                - dt.timedelta(days=now.weekday())
                + dt.timedelta(
                    days={"上": -7, "这": 0, "本": 0, "下": 7, "": 0}[prefix]
                )
            )
            if name:
                day = start + dt.timedelta(
                    days={
                        "一": 0,
                        "二": 1,
                        "三": 2,
                        "四": 3,
                        "五": 4,
                        "六": 5,
                        "日": 6,
                        "天": 6,
                    }[name]
                )
                windows.append((day, day))
            else:
                windows.append((start, start + dt.timedelta(days=6)))
        md = re.search(r"(?<!\d)(\d{1,2})月(\d{1,2})[号日]", scrubbed)
        bare_day = (
            re.search(r"(?<!\d)(\d{1,2})[号日](?!\d)", scrubbed) if not md else None
        )
        if md:
            month, day = map(int, md.groups())
            dt.date(2000, month, day)
            if "今年" in scrubbed or "去年" in scrubbed:
                date = dt.date(now.year - int("去年" in scrubbed), month, day)
                windows.append((date, date))
            else:
                result["pattern"] = (month, day)
        elif bare_day:
            day = int(bare_day[1])
            if not 1 <= day <= 31:
                raise ValueError("invalid day")
            result["pattern"] = (None, day)
        if windows:
            start, end = max(w[0] for w in windows), min(w[1] for w in windows)
            if start > end:
                result["reason"] = "multiple_or_conflicting_times"
                return result
            result.update(start=start, end=end, reason="bounded")
            if result["pattern"]:
                month, day = result["pattern"]
                valid = any(
                    (not month or (start + dt.timedelta(days=i)).month == month)
                    and (start + dt.timedelta(days=i)).day == day
                    for i in range((end - start).days + 1)
                )
                if not valid:
                    result.update(start=None, end=None, reason="invalid_date")
        elif result["pattern"]:
            result["reason"] = "partial_date"
    except (ValueError, OverflowError):
        result.update(start=None, end=None, pattern=None, reason="invalid_date")
    return result


def event_frame(memory):
    """Extract an event date only when a source quote itself locates the event.

    Args:
        memory: Admitted event with its actual evidence_check attached.

    Returns:
        Source-grounded date or unknown; original report time is kept separate.
        Quote matching does not establish semantic entailment or completion.
    """
    check = memory.get("event_evidence")
    check = check if isinstance(check, dict) else {}
    result = {
        "date": None,
        "reported_at": None,
        "reason": "event_time_unknown",
        "source_keys": [],
        "claim_status": "unknown",
    }
    if check.get("quote_match") is not True or check.get("issues"):
        return result
    matches = check.get("matches")
    matches = (
        [m for m in matches if isinstance(m, dict)] if isinstance(matches, list) else []
    )
    found = set()
    for match in matches:
        if match.get("role") not in ("user", "assistant"):
            continue
        quote = match.get("quote") or (
            check.get("quote") if len(matches) == 1 else None
        )
        stamp = (
            match.get("occurred_at")
            or match.get("message_time")
            or match.get("captured_at")
        )
        if not quote or not stamp:
            continue
        try:
            stamp = dt.datetime.fromisoformat(str(stamp)).astimezone(_TZ)
        except (TypeError, ValueError):
            continue
        result["reported_at"] = stamp.isoformat()
        result["source_keys"].append(
            str(
                match.get("message_id")
                or match.get("user_msg_id")
                or match.get("archive_id")
                or ""
            )
        )
        # Multiple time references cannot safely be assigned to one event by regex.
        references = re.findall(
            r"20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}|\d{1,2}月\d{1,2}[号日]|大前天|前天|昨天|今天|明天|后天|上个月|下个月|上周|这周|下周",
            quote,
        )
        if len(set(references)) != 1:
            continue
        # Quoted, hypothetical or explicitly uncertain timing is not an event date.
        if any(
            w in quote
            for w in (
                "假如",
                "假设",
                "如果",
                "比如",
                "举例",
                "哪天",
                "哪一天",
                "什么时候",
                "不记得",
                "记不清",
                "可能是",
                "好像是",
                "说起",
                "提起",
                "上回",
                "上次",
                "曾经",
                "以前",
                "那次",
            )
        ) or re.search(r"[“\"‘].*(?:昨天|今天|明天|20\d{2}).*[”\"’]", quote):
            continue
        if re.search(
            r"(?:打算|计划|准备|想|要|会)(?:去|来|吃|睡|修|做|见|陪)", quote
        ) or any(
            word in quote
            for word in (
                "打算",
                "计划",
                "准备去",
                "想去",
                "会去",
                "要去",
                "明天",
                "后天",
            )
        ):
            result["claim_status"] = "planned"
        window = event_window(quote, stamp)
        date = window["start"]
        if date and date == window["end"] and window["reason"] == "bounded":
            normalized_dates = re.findall(
                r"(?<!\d)20\d{2}-\d{2}-\d{2}", str(memory.get("text") or "")
            )
            if normalized_dates and any(
                d != date.isoformat() for d in normalized_dates
            ):
                continue
            found.add(date)
    if len(found) == 1:
        result.update(date=next(iter(found)), reason="source_quote_date")
    elif len(found) > 1:
        result["reason"] = "conflicting_source_dates"
    return result


def select_event(
    text,
    records,
    history=(),
    now=None,
    people=(),
    semantic_hits=(),
    semantic_min=0.58,
    semantic_margin=0.02,
):
    """Choose one grounded event or request a discriminating detail.

    Args:
        text: Actual current user query, not a model-provided search command.
        records: Bounded admitted event records; never raw pending sources.
        history: Same-session actual prior user (text, timestamp) pairs.
        now: Current aware timestamp for query-relative dates.
        people: Names already backed by the same private source scope.
        semantic_hits: Original unfiltered local search ranking for this query.
        semantic_min: Existing configured absolute score threshold.
        semantic_margin: Existing configured margin against the raw runner-up.

    Returns:
        State, candidate IDs, resolved hits and bounded clarification text.
        Ambiguous candidates are not injected, touched, or credited as recall.
    """
    now = now or dt.datetime.now(_TZ)
    text = str(text or "").strip()
    result = {
        "state": "unused",
        "hits": [],
        "candidate_ids": [],
        "note": "",
        "context_used": False,
        "semantic_query": "",
        "semantic_used": False,
    }
    markers = r"那次|哪次|那天|哪天|那回|上次|第一次|最近一次|最后一次"
    window = event_window(text, now)
    dated = window["reason"] != "unspecified"
    recalled = bool(re.search(markers, text)) or (
        dated
        and bool(
            re.search(
                r"记得|记不记得|回忆|那|吃[的了过]|去[的了过]|聊[的了过]|说[的了过]|发生|睡[的了过]|修好|做[的了过]",
                text,
            )
        )
    )
    if not recalled or any(
        word in text
        for word in (
            "日记",
            "改口",
            "偏好变化",
            "那句话",
            "那个词",
            "那个称呼",
            "上次提起",
            "上次提到",
            "上次说起",
        )
    ):
        return result
    if len(records) >= 1000:
        return {
            **result,
            "state": "clarify",
            "note": "事件候选超过本轮完整核对范围，需要更具体线索，不能把部分记录当作全部经历。",
        }
    if window["reason"] in ("invalid_date", "multiple_or_conflicting_times"):
        return {
            **result,
            "state": "clarify",
            "note": "这句里的日期无效或有多种时间，先确认具体哪一天，不猜。",
        }
    query = text
    stripped = re.sub(
        r"20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}|\d{1,2}[月号日]|(?:上|下|这|本)?(?:周|星期)[一二三四五六日天]?|大前天|前天|昨天|今天|明天|后天|上个月|下个月|这个月|本月|上月",
        "",
        text,
    )
    for name in people:
        if name:
            stripped = stripped.replace(str(name), " ")
    anchors = [
        w
        for w in jieba.cut(stripped)
        if len(w.strip()) >= 2 and w not in _STOP and not w.isdigit()
    ]
    if not anchors:
        for prior, timestamp in reversed(history):
            if not 0 <= now.timestamp() - timestamp <= 300:
                continue
            clean = re.sub(r"[\s，。！？、,.!?~…]+", "", str(prior or ""))
            if clean in (
                "嗯",
                "嗯嗯",
                "好",
                "好的",
                "对",
                "对的",
                "是的",
                "哦",
                "知道了",
            ):
                continue
            prior_time = dt.datetime.fromtimestamp(timestamp, _TZ)
            prior_window = event_window(prior, prior_time)
            if (
                not re.search(markers, str(prior))
                and prior_window["reason"] == "unspecified"
            ):
                break
            if window["reason"] == "unspecified":
                window = dict(prior_window)
            elif window["reason"] == "partial_date" and prior_window["start"]:
                window = {**prior_window, "pattern": window["pattern"]}
            query = str(prior) + " " + text
            result["context_used"] = True
            break
        stripped = re.sub(
            r"20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}|\d{1,2}[月号日]|(?:上|下|这|本)?(?:周|星期)[一二三四五六日天]?|大前天|前天|昨天|今天|明天|后天|上个月|下个月|这个月|本月|上月",
            "",
            query,
        )
        for name in people:
            if name:
                stripped = stripped.replace(str(name), " ")
        anchors = [
            w
            for w in jieba.cut(stripped)
            if len(w.strip()) >= 2 and w not in _STOP and not w.isdigit()
        ]
    # A semantic paraphrase cannot replace concrete numbers or quoted names.
    explicit_details = re.findall(r"\d+(?:\.\d+)?", stripped)
    explicit_details.extend(re.findall(r"[“‘\"]([^”’\"]{2,80})[”’\"]", query))
    anchors = list(dict.fromkeys(anchors))[:12]
    explicit_people = [str(name) for name in people if name and str(name) in query]
    anchors = list(dict.fromkeys(anchors + explicit_people))
    if not anchors:
        return {
            **result,
            "state": "clarify",
            "note": "还缺具体是哪件事的线索，问一个对象或地点，不凭‘那次’猜测。",
        }
    dated = window["reason"] != "unspecified"
    # Preserve the global competitor: filtering to events first would inflate confidence.
    semantic_ids = set()
    try:
        ranked = sorted(
            [(int(item["id"]), float(item["score"])) for item in semantic_hits],
            key=lambda item: item[1],
            reverse=True,
        )
        valid = (
            bool(ranked)
            and all(
                mid > 0 and math.isfinite(score) and -1 <= score <= 1
                for mid, score in ranked
            )
            and len({mid for mid, _ in ranked}) == len(ranked)
        )
        if (
            valid
            and ranked[0][1] >= semantic_min
            and (len(ranked) == 1 or ranked[0][1] - ranked[1][1] >= semantic_margin)
            and ranked[0][0] in {m["id"] for m in records}
        ):
            semantic_ids = {mid for mid, score in ranked if score >= semantic_min}
    except (KeyError, TypeError, ValueError, OverflowError):
        semantic_ids = set()
    candidates = []
    negative_details = [
        part
        for part in re.findall(
            r"(?:没有|并非|不是|没|不|未)(?:(?![的了过那这，。！？\s])[\u4e00-\u9fa5]){1,5}",
            text,
        )
        if not any(word in part for word in ("记得", "知道", "记清", "想起"))
    ]
    for memory in records:
        body = str(memory.get("text") or "")
        # A participant/action cue refines the topic but cannot be inferred.
        check = memory.get("event_evidence")
        check = check if isinstance(check, dict) else {}
        matches = check.get("matches")
        matches = (
            [m for m in matches if isinstance(m, dict)]
            if isinstance(matches, list)
            else []
        )
        quotes = " ".join(str(m.get("quote") or "") for m in matches) or str(
            check.get("quote") or ""
        )
        content = body + " " + quotes
        matched = [a for a in anchors if a in content]
        semantic_match = (
            memory["id"] in semantic_ids
            and check.get("quote_match") is True
            and not check.get("issues")
        )
        if (
            (not matched and not semantic_match)
            or any(part not in content for part in negative_details)
            or any(name not in content for name in explicit_people)
            or any(detail not in content for detail in explicit_details)
        ):
            continue
        frame = event_frame(memory)
        date = frame["date"]
        if date and window["start"] and not window["start"] <= date <= window["end"]:
            continue
        pattern = window["pattern"]
        if (
            date
            and pattern
            and ((pattern[0] and date.month != pattern[0]) or date.day != pattern[1])
        ):
            continue
        candidates.append(
            (memory, frame, len(anchors) if semantic_match else len(matched))
        )
        if semantic_match:
            result["semantic_used"] = True
    if candidates:
        # Matching more words is not proof that the unmatched details are true.
        complete = [c for c in candidates if c[2] == len(anchors)]
        if not complete:
            result.update(
                state="clarify",
                semantic_query=query,
                candidate_ids=[m["id"] for m, _, _ in candidates],
                note="只找到部分相符线索，还不足以确认同一次经历；先问一个具体区别，不把词语相似当成已经想起。",
            )
            return result
        candidates = complete
    if candidates and "第一次" in text:
        first = [c for c in candidates if "第一次" in str(c[0].get("text") or "")]
        if not first:
            result.update(
                state="clarify",
                candidate_ids=[m["id"] for m, _, _ in candidates],
                note="记录没有确认这是第一次；不能把最早保存的记录当作人生第一次，先确认是否指那次经历。",
            )
            return result
        candidates = first
    latest_requested = any(word in text for word in ("上次", "最近一次", "最后一次"))
    if candidates and latest_requested:
        if any(
            not frame["date"] or frame["date"] > now.date()
            for _, frame, _ in candidates
        ):
            result.update(
                state="clarify",
                candidate_ids=[m["id"] for m, _, _ in candidates],
                note="相关记录的发生日期不完整或涉及未来计划，不能断定哪次是上次；先确认一个具体线索。",
            )
            return result
        latest = max(frame["date"] for _, frame, _ in candidates)
        candidates = [c for c in candidates if c[1]["date"] == latest]
    result["candidate_ids"] = [m["id"] for m, _, _ in candidates]
    if len(candidates) == 1:
        memory, frame, _ = candidates[0]
        if frame["claim_status"] == "planned" and not any(
            w in text for w in ("计划", "打算", "准备", "想去", "说过")
        ):
            result.update(
                state="clarify",
                note="相关原话是计划或打算，尚不能证明那次实际发生；先确认是否成行，不把说会做当作做过。",
            )
        elif dated and not frame["date"]:
            result.update(
                state="clarify",
                note="找到相关记录，但只有说起它的时间，事情发生日期未核实；先确认时间，不把入库/说话日期当事件日期。",
            )
        else:
            hit = dict(memory)
            hit["event_time_note"] = (
                f"[事件日期：{frame['date'].isoformat()}；据原话定位] "
                if frame["date"]
                else "[事件发生日期未核实] "
            )
            if frame["claim_status"] == "planned":
                hit["event_time_note"] = (
                    f"[当时计划；不证明已完成；涉及日期：{frame['date'] or '未核实'}] "
                )
            if latest_requested:
                hit["event_time_note"] += "[当前可查记录中最近的一次] "
            result.update(state="selected", hits=[hit])
    elif len(candidates) > 1:
        dates = sorted(
            {frame["date"].isoformat() for _, frame, _ in candidates if frame["date"]}
        )
        distinction = " / ".join(dates[:3])
        result.update(
            state="clarify",
            note=f"有{len(candidates)}条经历符合线索，不能确定哪一次。"
            + (f"记录日期有{distinction}。" if distinction else "")
            + "自然问一个日期、地点、同行者或当次细节；不要假装已选定，也不要把几次经历拼成一次。",
        )
    else:
        result.update(
            state="not_found",
            semantic_query=query,
            note="未在当前可用事件记录中找到符合线索的那次经历；可以问一个具体细节，不能说你从没提过，也不要用无关旧事补位。",
        )
    return result
