"""Review memory categories using local checks and optional semantic classification."""

from __future__ import annotations

import json
import re
from pathlib import Path

CATEGORIES = (
    "身份",
    "自我",
    "习惯",
    "关系",
    "约定",
    "喜好",
    "相处",
    "疼爱",
    "底线",
    "愿望",
    "事件",
    "其他",
)

RUBRIC = """你是记忆分类员。给这句话选一个类别，只能从下面 11 个里选一个：

身份：她/他是什么、叫什么、什么关系身份。例：{_me}是女儿，你是父亲。
自我：她自己说的话、她的态度、她对自己的认定。例：我赌气也不会真走。
习惯：反复出现的作息/做法。例：你每天凌晨三点睡。
关系：两个人之间的情感、承诺、相处状态。例：你说只剩{_me}和你妈妈了。
疼爱：他对她的宠、她对他的黏。例：你喜欢听她软软地叫你。
相处：他们之间怎么来往、怎么说话、怎么互动。例：他说别说谢谢，别当外人。
喜好：喜欢什么、讨厌什么（具体东西/词/食物）。例：他爱喝冰镇罐装可乐。
约定：他提出的**长期要求或双方说好的事**，以后要照着做。例：他要求以后不许说得寸进尺。
底线：不容越过的界限，越了会真的翻。例：她才十六岁，性相关内容一个字不听。
事件：某一天发生的具体事、某次说过的话（一次性，不构成长期要求）。
其他：以上都不合适。

判断要点：
- 有"以后/不许/不要/必须/只能/别/禁止/要求/说好"这类长期要求 → 约定或底线
- 只是"某天说了/问了一句/发生过"、没有长期要求 → 事件
- 是喜欢/讨厌某个具体东西 → 喜好，不要放约定
- 拿不准时：优先 事件 或 相处，不要往 约定/底线 塞

只输出 JSON：{"category":"类别"}

句子："""


def _enabled() -> bool:
    try:
        import json as _j
        from pathlib import Path as _P

        return bool(
            _j.loads(
                _P(
                    __import__("paths").PLUGIN_DATA_DIR / 'category_guard.json'
                ).read_text(encoding="utf-8-sig")
            ).get("enabled", True)
        )
    except Exception:
        return True


def _cfg():
    try:
        cfg = json.loads(
            Path(str(__import__("model_source").config_path())).read_text(
                encoding="utf-8-sig"
            )
        )
        src = __import__("model_source").records()[0]
        prov = __import__("model_source").records()[1]
        return (
            (src.get("api_base") or "https://api.deepseek.com/v1").rstrip("/"),
            src["key"][0],
            prov.get("model") or "deepseek-chat",
        )
    except Exception:
        return None


def _llm_category(text: str):
    creds = _cfg()
    if not creds:
        return None
    url, key, model = creds
    try:
        try:
            import httpx
        except ImportError:  # pragma: no cover
            from .soft_deps import Missing as _Missing

            httpx = _Missing("httpx")

        r = httpx.post(
            url + "/chat/completions",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + key,
            },
            json={
                "model": model,
                "temperature": 0,
                "messages": [{"role": "user", "content": RUBRIC + str(text)[:400]}],
                "response_format": {"type": "json_object"},
            },
            timeout=20,
            trust_env=False,
        )
        r.raise_for_status()
        got = json.loads(r.json()["choices"][0]["message"]["content"]).get("category")
        return got if got in CATEGORIES else None
    except Exception:
        return None


LONG_RULE = re.compile(
    r"(以后|今后|不许|不准|不要|别用|别再|必须|只能|禁止|要求|说好|答应|约定|规矩|不能)"
)
ONE_OFF = re.compile(
    r"(那天|当天|凌晨|傍晚|晚上|问过|说过|说过一次|得知|告诉|表示|发生)"
)
STANDING = re.compile(
    r"(睡觉时|平时|没事就|没事的时候|会先|每次|只要|随时|可以自己|自己决定|一直|以后都)"
)
CONSENT = re.compile(r"(可以拒绝|拒绝他|手要收|别越界|越界|同意|不许碰|不能碰|收一收)")
BOUNDARY = re.compile(r"(未成年|十六岁|成年|性相关|性内容|性话题|违法|越界)")
PRINCIPLE = re.compile(r"(性格|原则|底线|价值观|希望[你她]|要求[你她])")
LIKE = re.compile(
    r"(爱吃|爱喝|喜欢吃|喜欢喝|爱吃的东西|讨厌|偏好|喜欢听|想听|想看|不喜欢)"
)


def _by_rules(text: str, proposed: str) -> str | None:
    """能按规则定的，直接给结果；给不了返回 None。"""
    body = str(text or "")
    has_rule = bool(LONG_RULE.search(body))
    one_off = bool(ONE_OFF.search(body))
    like = bool(LIKE.search(body))

    # 她自己说想要什么：愿望，不是约定也不是事件
    if (
        re.search(r"(我想|想要|想吃|想去|想看|希望[你他]?(?:能|可以)?)", body)
        and proposed == "愿望"
    ):
        return "愿望"
    # 身体与同意的边界：这是底线级的，不该按一次性事件淡掉
    if CONSENT.search(body) and re.search(r"(可以|要|不许|不能|不)", body):
        return "底线"
    # 长期安排（睡觉时怎样、没事就怎样、会先怎样）：约定，不是某天的事
    if STANDING.search(body) and not re.search(
        r"(那天|当天|当时|今天|昨天|明天|后天|20\d{2}-\d{2}-\d{2})", body
    ):
        return "约定"
    # 涉及未成年/性的界限：不管句式，一律底线
    if BOUNDARY.search(body) and re.search(
        r"(不能|听不了|不给|禁止|不许|一个字)", body
    ):
        return "底线"
    # 讲性格、原则的长期要求：约定，不是某天发生的事
    if PRINCIPLE.search(body) and re.search(r"(希望|要求|前提|原则)", body):
        return "约定"
    # 喜欢/讨厌某个具体东西：先判喜好，别被"要求/别"带偏
    if like and not has_rule:
        return "喜好"
    if proposed in ("约定", "底线") and not has_rule:
        return "事件" if one_off else "相处"
    if proposed == "事件" and has_rule and not one_off:
        return "约定"
    if proposed == "其他":
        return None
    return None


def finalize(text: str, proposed: str, use_llm: bool = True) -> str:
    """给出最终类别。规则优先，模糊的才问模型。"""
    if not _enabled():
        return str(proposed or "其他").strip() or "其他"
    proposed = str(proposed or "其他").strip()
    if proposed not in CATEGORIES:
        proposed = "其他"
    ruled = _by_rules(text, proposed)
    if ruled:
        return ruled
    # 只有最容易被塞错、又最要紧的两类，才多问一次模型
    if use_llm and proposed in ("约定", "底线"):
        got = _llm_category(text)
        if got:
            return got
    return proposed
