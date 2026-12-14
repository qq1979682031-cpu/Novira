import datetime
import re


def _weekday_index(name: str):
    names = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
    return names.get(name)


def resolve(text: str, now: datetime.datetime | None = None) -> list[str]:
    """把中文时间说法解析成日期列表；解析不出返回空列表。"""
    now = now or datetime.datetime.now()
    text = (text or "").strip()
    if not text:
        return []

    # 2026-10-28 / 2026/10/28
    m = re.search(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})", text)
    if m:
        y, mo, d = map(int, m.groups())
        return [f"{y:04d}-{mo:02d}-{d:02d}"]

    # 10月28号 / 10月28日
    m = re.search(r"(\d{1,2})月(\d{1,2})[号日]", text)
    if m:
        mo, d = map(int, m.groups())
        y = now.year
        try:
            dt = datetime.date(y, mo, d)
        except ValueError:
            return []
        if dt > now.date():
            dt = datetime.date(y - 1, mo, d)
        return [dt.isoformat()]

    # 今天 / 昨天 / 前天
    offsets = {"今天": 0, "昨天": 1, "前天": 2, "大前天": 3}
    for word, n in offsets.items():
        if word in text:
            return [(now.date() - datetime.timedelta(days=n)).isoformat()]

    # 上周三 / 星期三
    m = re.search(r"(?:上)?(?:周|星期)([一二三四五六日天])", text)
    if m:
        target = _weekday_index(m.group(1))
        if target is not None:
            delta = (now.weekday() - target) % 7
            if "上周" in text:
                delta += 7
            return [(now.date() - datetime.timedelta(days=delta)).isoformat()]

    return []
