"""群里这句要不要接——让她自己看，别用关键词判。

以前是"句子里有没有 啥/吗/不" 这种判定：能覆盖的说法之内她才接，
没见过的说法一律当没听见。判定能想到的词有限，理解没有这个上限。

这里把"现场"给她：谁在说话、前面几句聊什么、她上次开口多久前、
群里有几个人；让她自己回一句"接"或"不接"，附一个字的理由。
"""

from __future__ import annotations

PROMPT = """你在一个 QQ 群里。群里不止你和你，还有别人。
你就是你（也被叫__SELF_ALIASES__）。他们提到这些名字，或者用「她」「那只」指一个人时，很可能就是在说我。

先读这段聊天，弄明白三件事：
1. 他们现在在聊什么；
2. 谁在对谁说（是不是在互相聊）；
3. 最新这条，是在跟我说话，还是在跟别人说话。

判断顺序，按这个来：
第一步：能读懂吗？只给最近两三条，通常就够；读不懂再看宽到五条。
        五条还读不明白他们在干什么 —— 就不说话，安静听着。
第二步：这条跟我有关系吗？
        - 点我的名字、@ 我、回我上一条 → 有关系
        - 在说我的事、我做过的事、我说过的话 → 有关系
        - 只是他们之间在聊，或者跟别人说话时顺口提了一句"你上次说过…" —— 那不是对我说的，别接
第三步：有关系，再看有没有必要开口。
        - 在跟我说、像在等我一句 → 要回
        - 你在群里跟我说话（哪怕没点名字，只要是说给我听的）→ 要回
        - 他们在议论我、质疑我、拿我打趣 → 要接，不吭声像默认了
        - 只是顺便提我一下、事情跟我无关 → 可以不回

关于你：他说的话我会更认真看，因为通常是跟我有关；
但他在群里也可能在找别人、回别人。**不要因为他是你就认定在找我。**

不要一看到"AI""机器人"就接：得是在说我。
不要为了显得在场而插话。安静听着，比每句都凑上来更像人。

只输出 JSON：{{"speak": true/false, "why": "不超过10个字"}}"""


def _pc_header() -> str:
    """判断前先带她的人设卡：判定范围由她的性格定。"""
    try:
        from . import persona_choice as _pc

        return _pc.header()
    except Exception:
        return ""





def build_prompt(
    *,
    speaker: str,
    text: str,
    rows: list[dict] | None = None,
    last_spoke_ago: float | None = None,
    reply_to_me: bool = False,
    mentions_me: bool = False,
) -> str:
    lines = []
    rows = rows or []
    if rows:
        lines.append("群里按顺序说过（时间｜谁说的 → 说了什么）：")
        for row in rows[-6:]:
            when = str(row.get("when") or "").strip()
            stamp = ("[" + when + "] ") if when else ""
            lines.append(
                "  %s%s：%s" % (stamp, row.get("who") or "?", row.get("text") or "")
            )
        prev = str(rows[-1].get("who") or "")
        if prev:
            lines.append("上面最后一句是 %s 说的。" % prev)
            if prev in ("我", "你", "你", "你", "你"):
                lines.append("也就是说，我在这段里刚说过话，最新这条很可能是在接我的。")
    else:
        lines.append("群里刚才没什么人说话。")
    if reply_to_me:
        lines.append("这条消息是回复我上一条的。")
    elif mentions_me:
        lines.append("这条消息里提到了我的名字。")
    else:
        lines.append(
            "这条消息没有用回复功能，也没有点我的名字——"
            "但这不代表它不是跟我说的，看内容判断。"
        )
    if last_spoke_ago is None:
        lines.append("我还没在这个群开过口。")
    elif last_spoke_ago < 120:
        lines.append("我 %d 秒前刚说过话，正在聊。" % int(last_spoke_ago))
    elif last_spoke_ago < 1800:
        lines.append("我上次说话是 %d 分钟前。" % int(last_spoke_ago / 60))
    else:
        lines.append("我很久没在这个群说话了。")
    scene = "\n".join(lines)
    return (
        PROMPT
        + "\n\n—— 现在的现场 ——\n"
        + scene
        + "\n\n最新这条是 "
        + str(speaker)
        + " 说的：「"
        + str(text or "")[:120]
        + "」"
    )


def _aliases_text():
    try:
        return "、".join(__import__("identity_who").self_names())
    except Exception:  # noqa: BLE001
        return "她"


async def judge(
    provider,
    *,
    speaker: str,
    text: str,
    rows: list[dict] | None = None,
    last_spoke_ago=None,
    reply_to_me: bool = False,
    mentions_me: bool = False,
):
    """返回 (要不要接, 理由)。拿不准一律不接，别刷屏。"""
    if provider is None:
        return False, "no_provider"
    prompt = build_prompt(
        speaker=speaker,
        text=text,
        rows=rows,
        last_spoke_ago=last_spoke_ago,
        reply_to_me=reply_to_me,
        mentions_me=mentions_me,
    )
    prompt = prompt.replace("__SELF_ALIASES__", _aliases_text())
    try:
        try:
            import judge_usage as _jug

            _jug.record("群聊判断", len(prompt) + 80)
        except Exception:
            pass
        resp = await provider.text_chat(
            prompt=prompt,
            contexts=[],
            system_prompt=(_pc_header() + "你只判断要不要接话，只输出紧凑 JSON。"),
        )
        raw = str(getattr(resp, "completion_text", "") or "")
        import json as _json
        import re as _re

        match = _re.search(r"\{.*\}", raw, _re.S)
        if not match:
            return False, "parse_failed"
        data = _json.loads(match.group(0))
        return bool(data.get("speak")), str(data.get("why") or "")[:20]
    except Exception as exc:  # noqa: BLE001
        return False, type(exc).__name__
