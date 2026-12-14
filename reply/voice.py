"""Prepare voice replies using the configured speech provider and delivery preferences."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE_PATH = HERE / "voice_state.json"

# 和 local_tts 的 voice_keywords 对齐，再加用户明确点的几个
TRIGGERS = (
    "语音",
    "发语音",
    "用语音",
    "说句话",
    "说句",
    "来一句",
    "念",
    "读",
    "唱",
    "声音",
    "叫你",
    "要听",
    "想听",
    "听听",
    "叫一声",
    "叫一声听听",
)

def _cfg() -> dict:
    """语音配置（设置页「语音」分组）。读不到就用默认。"""
    import json

    try:
        return json.loads(
            (Path(__file__).resolve().parent.parent.parent.parent
             / "plugin_data" / __import__("paths").PLUGIN_NAME / "voice_config.json").read_text(
                encoding="utf-8-sig"
            )
        )
    except Exception:
        return {}


DEFAULT_COOLDOWN = 480
MAX_CHARS = 60

# 只有这些话头才值得"自己判断要不要用语音说"：
# 想听声音、让他念、哄人、道晚安这类。
# 以前没有这一层，他随便一句"你"，模型都觉得适合，于是条条语音。
SOFT_CUES = (
    "想听",
    "听你",
    "念念",
    "念给我",
    "念给",
    "叫我",
    "叫一声",
    "哄我",
    "哄哄",
    "晚安",
    "亲",
    "抱",
    "乖",
    "宝宝",
)

# 他明确点名的「用语音」：这是直接指令，不该被冷却挡住。
# 以前没有这一条，「发语音」「用语音说」撞上 10 分钟冷却会被静默降级成文字，
# 而她的回复里还在说「我这就说给你听」——看着像骗人，其实是没发出也没人告诉她。
EXPLICIT = (
    "发语音",
    "用语音",
    "语音说",
    "语音条",
    "来条语音",
    "说句语音",
    "语音",
)


# 情绪进语音的门槛：低一点，平时说话也带点她的味道。
# 这些值在 plugin_data/voice_config.json 里，面板上能调。
DEFAULT_THRESHOLDS = {
    "joy_at": 0.35,
    "sad_at": 0.30,
    "anger_at": 0.26,
    "fear_at": 0.25,
    "careful_at": 0.14,
    "shy_at": 0.40,
}


def _voice_conf_path() -> Path:
    """voice_config.json 的位置。插件里用 conf_path 统一解析，拿不到就退回绝对路径。"""
    try:
        import conf_path  # 插件根目录下的模块

        return Path(conf_path.conf_file("voice_config.json"))
    except Exception:
        return Path(__import__("paths").PLUGIN_DATA_DIR) / "voice_config.json"


def thresholds() -> dict:
    out = dict(DEFAULT_THRESHOLDS)
    try:
        raw = json.loads(_voice_conf_path().read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            for key in out:
                if key in raw:
                    try:
                        out[key] = float(raw[key])
                    except (TypeError, ValueError):
                        pass
    except Exception:
        pass
    return out


def _load() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save(state: dict) -> None:
    try:
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _cooldown_seconds() -> int:
    try:
        value = _cfg().get("cooldown_seconds", DEFAULT_COOLDOWN)
        return max(0, int(value))
    except Exception:
        return DEFAULT_COOLDOWN



def _norm(dims) -> dict:
    keys = ("joy", "anger", "sadness", "fear", "affection", "aversion", "desire")
    try:
        return {k: float((dims or {}).get(k) or 0) for k in keys}
    except (TypeError, ValueError):
        return {k: 0.0 for k in keys}


def think(text, dims=None, energy=None, hour=None, kind="private") -> dict:
    """语音这块全交给它算：她只出「说什么、什么情绪、什么精力、什么情景」。

    返回 {"tag": 标签, "where": 插在哪, "style": 表演指令}。
    情绪决定标签和位置，精力决定气口和语速，情景决定收着还是放开。
    """
    v = _norm(dims)
    parts, tag, where = [], "", "first"
    is_group = str(kind or "") == "group"

    # 一、情绪：标签 + 从哪句开始
    # 开心排在最前：高兴的时候也会亲近（爱跟着高），但念法完全不同
    th = thresholds()
    if v["joy"] >= th["joy_at"] and v["anger"] < th["anger_at"] and v["sadness"] < th["sad_at"]:
        tag = "[轻笑]"
        parts.append("她心情好，语气轻快，尾音往上带一点笑；音量别提高，语速正常")
    elif v["joy"] >= th["joy_at"]:
        tag = "[轻笑]"
        parts.append("她心情好，语气轻快，带一点笑")
    elif v["sadness"] >= th["sad_at"]:
        tag, where = "[呜咽]", "last"   # 难受通常在话尾才漏出来
        parts.append("她心里堵着，声音发闷，尾音往下；音量别提高，语速正常")
    elif v["anger"] >= th["anger_at"]:
        tag = "[闷哼]"
        parts.append("她真不高兴，话短、硬，声音压低；别提高嗓门，别拖长音")
    elif v["fear"] >= th["fear_at"]:
        tag = "[吸气]"
        parts.append("她发怵，声音发虚，气短一点；音量别提高，语速正常")
    elif v["fear"] >= th["careful_at"] or (
        (th["shy_at"] - 0.12) <= v["affection"] < th["shy_at"] and v["joy"] < th["joy_at"]
    ):
        tag = "[耳语]"
        parts.append("她在小心翼翼，声音轻，怕说错话，尾音收着；音量别提高，语速稍慢一点点")
    elif v["affection"] >= th["shy_at"] and not is_group:
        # 群里不用耳语：那是在他耳边说的东西，不该有别人听见
        tag = "[耳语]"
        parts.append("她在害羞，声音轻、软，尾音往上飘一点；音量别提高，语速正常，别拖长音")
    else:
        parts.append("自然、亲近，像日常说话")

    # 二、精力：越低越气短，不再加情绪也听得出来
    try:
        e = None if energy is None else float(energy)
    except (TypeError, ValueError):
        e = None
    if e is not None:
        if e < 20:
            tag = tag or "[打哈欠]"
            parts.append("她困得厉害，气短，尾音收着，别撑")
        elif e < 40:
            parts.append("她有点乏，说话慢半拍")
        elif e > 80:
            parts.append("她精神足，语速正常偏快")

    # 三、情景：在哪、几点，决定收着还是放开
    if kind == "group":
        parts.append("群里人多，收着点，别撒娇")
    if hour is not None:
        try:
            h = int(hour)
        except (TypeError, ValueError):
            h = None
        if h is not None and (h >= 23 or h < 6):
            parts.append("夜深了，压着声音说")

    parts.append("保持原来的音色和音量，情绪听得出来就行，别夸张")
    return {"tag": tag, "where": where, "style": "。".join(parts) + "。"}


def style_of(dims, energy=None, hour=None, kind="private") -> str:
    return think("", dims, energy, hour, kind)["style"]


def tag_of(dims, energy=None) -> str:
    return think("", dims, energy)["tag"]


# 句读：标签放在这些字符之后，表示"从下一句开始才是这个情绪"
_BREAKS = "。！？!?…；;，,"


def place_tag(text: str, tag: str, where: str = "first") -> str:
    """把声音标签放进语句间隙，而不是贴在开头。

    位置本身是有意义的：标签之后那句才带这个情绪。
    「你可不可以先别走。[呜咽]就陪我一小会儿」——哭腔从第二句起。
    where="last" 时插在最后一句之前（话尾才露出来的情绪）。
    """
    body = str(text or "").strip()
    cue = str(tag or "").strip()
    if not body or not cue:
        return body
    cuts = [i + 1 for i, ch in enumerate(body) if ch in _BREAKS and i + 1 < len(body)]
    if not cuts:
        return cue + body
    cut = cuts[-1] if (where == "last" and len(cuts) > 1) else cuts[0]
    return body[:cut] + cue + body[cut:]


def _log(msg: str) -> None:
    """语音链路的失败原因：没有它就只能说"没合成出来"。"""
    try:
        from astrbot.api import logger as _lg

        _lg.warning(f"[xiaop_memory] voice: {msg}")
    except Exception:
        pass


async def synth(context, umo: str, text: str, dims=None, energy=None, hour=None,
                kind="private") -> str:
    """合成语音：标签插在哪、怎么演，都由这里算。"""
    body = str(text or "").strip()
    if not body:
        return ""
    body = body.replace("\n", " ")[:MAX_CHARS]
    plan = think(body, dims, energy, hour, kind)
    # 不在文字里插 [耳语] 这类标签：实测那条会慢近两秒，他嫌拖。
    # 情绪只靠句尾那个字和指令传（这是他自己挑的那版）。
    body = speakable(body, dims, kind)
    style = plan["style"]
    try:
        provider = await context.get_using_tts_provider_async(umo=umo)
    except Exception as exc:  # noqa: BLE001
        _log("取 TTS provider 失败: %s: %s" % (type(exc).__name__, exc))
        return ""
    if provider is None:
        _log("没有可用的 TTS provider（浏览器设置里 provider_id 是否有效）")
        return ""
    cue = str(style or "").strip()
    original = None
    # provider 的 _instructions 只看这句话的字眼，看不到她的心境；
    # 这一轮临时换成心境提示，合成完立刻还原，不污染别的调用。
    if cue and hasattr(provider, "_instructions"):
        original = getattr(provider, "_instructions", None)
        try:
            setattr(provider, "_instructions", lambda _text, _cue=cue: _cue)
        except Exception:
            original = None
    try:
        audio = await provider.get_audio(body)
    except Exception as exc:  # noqa: BLE001
        _log(
            "合成抛异常（%s）: %s: %s"
            % (type(provider).__name__, type(exc).__name__, exc)
        )
        audio = ""
    finally:
        if original is not None:
            try:
                setattr(provider, "_instructions", original)
            except Exception:
                pass
    if not audio:
        _log("合成结果为空（provider 返回空）")
        return ""
    if isinstance(audio, bytes):
        try:
            fd, path = tempfile.mkstemp(suffix=".wav")
            with os.fdopen(fd, "wb") as fh:
                fh.write(audio)
            return path
        except OSError:
            return ""
    return str(audio)

def speakable(text: str, dims=None, kind: str = "private") -> str:
    """把情绪写进要念的文字里——但不拖长、不加叹词。

    定下来的口径（他挑的）：只动句尾那一个字，音量语速都不动。
    以前加「唔…」「……」会把一句 6 秒拖到 10 秒，听着就散了。
    """
    body = str(text or "").strip()
    if not body or str(kind or "") == "group":
        return body
    v = _norm(dims)
    th = thresholds()
    try:
        if v["fear"] >= th["fear_at"]:
            # 怕：句尾收住，不往上飘
            if body.endswith("。"):
                body = body[:-1] + "…"
        elif v["affection"] >= th["shy_at"]:
            # 软：句尾一个小小的上扬
            if body.endswith("。"):
                body = body[:-1] + "～"
        elif v["sadness"] >= th["sad_at"]:
            # 难过：句尾收住，用一个省略号，不铺开
            if body.endswith("。"):
                body = body[:-1] + "…"
    except (TypeError, ValueError):
        return body
    return body




