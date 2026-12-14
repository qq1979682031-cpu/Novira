"""她自己的画室。

不绑任何外部插件：填了 API 并能用，就能画；没填或没开，就画不了，
而且画不了不影响别的功能。

配置（xiaop_memory_config.json）：
  draw_enabled   bool   画室开关
  draw_api_key   str    API Key（空 = 不能画）
  draw_base_url  str    接口地址，默认 https://api.openai.com/v1
  draw_model     str    模型名，默认 gpt-image-1
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from pathlib import Path

try:
    from .. import paths as _paths
except ImportError:  # pragma: no cover - 直接以顶层模块加载时
    import paths as _paths  # type: ignore

DEFAULTS = {
    "draw_enabled": True,
    "draw_api_key": "",
    "draw_base_url": "https://api.openai.com/v1",
    "draw_model": "gpt-image-1",
    "draw_size": "1024x1024",
    "draw_timeout": 240,
    "draw_face_ref": "",
    "draw_proxy": "",
}


def _config_path() -> Path:
    return Path(_paths.PLUGIN_CONFIG)


def config(overrides=None) -> dict:
    data = dict(DEFAULTS)
    try:
        raw = json.loads(_config_path().read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            for key in DEFAULTS:
                if raw.get(key) not in (None, ""):
                    data[key] = raw[key]
                elif key in raw:
                    data[key] = raw[key]
    except (OSError, ValueError):
        pass
    if isinstance(overrides, dict):
        for key in DEFAULTS:
            if overrides.get(key) not in (None, ""):
                data[key] = overrides[key]
            elif key in overrides and key == "draw_enabled":
                data[key] = overrides[key]
    # 环境变量优先（方便部署时不写进配置文件）
    env_key = os.environ.get("XIAOP_DRAW_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if env_key:
        data["draw_api_key"] = env_key
    return data


def out_dir() -> Path:
    path = Path(_paths.PLUGIN_DATA_DIR) / "draw"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return path


def status(overrides=None) -> dict:
    """能不能画、为什么不能。"""
    cfg = config(overrides)
    has_key = bool(str(cfg.get("draw_api_key") or "").strip())
    enabled = bool(cfg.get("draw_enabled"))
    if not enabled:
        return {"ready": False, "reason": "画室开关是关的", "enabled": False, "has_key": has_key}
    if not has_key:
        return {"ready": False, "reason": "还没填画图的 API Key", "enabled": True, "has_key": False}
    return {
        "ready": True,
        "reason": "",
        "enabled": True,
        "has_key": True,
        "model": cfg.get("draw_model"),
    }



def _proxy(overrides=None) -> str:
    """系统代理：配置 > 环境变量 > urllib > Windows 注册表。"""
    try:
        cfg = config(overrides)
        fixed = str(cfg.get("draw_proxy") or "").strip()
        if fixed:
            return fixed if fixed.startswith("http") else "http://" + fixed
    except Exception:  # noqa: BLE001
        pass
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        value = os.environ.get(key)
        if value and str(value).strip():
            return str(value).strip()
    try:
        import urllib.request

        proxies = urllib.request.getproxies()
        for key in ("https", "all", "http"):
            value = proxies.get(key)
            if value:
                if not str(value).startswith("http"):
                    value = "http://" + str(value)
                return str(value)
    except Exception:  # noqa: BLE001
        pass
    try:  # 最后兜底：直接读注册表（AstrBot 进程里 urllib 有时拿不到）
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
        if enabled and server:
            server = str(server)
            if "=" in server:
                server = server.split("=")[-1]
            return server if server.startswith("http") else "http://" + server
    except Exception:  # noqa: BLE001
        pass
    return ""



SELF_HINTS = (
    "自拍",
    "画你",
    "你的样子",
    "你自己",
    "你本人",
    "照一张你",
    "拍一张你",
    "你的脸",
)

# 她的外形特征：提示词里出现这些，基本就是在画她自己
CHARACTER_HINTS = (
    "龙娘",
    "小龙娘",
    "龙角",
    "小龙角",
    "尖耳",
    "精灵耳",
    "银白",
    "白发",
    "白色长发",
    "琥珀",
    "龙尾",
    "珍珠白",
    "龙鳞",
)


def face_reference(overrides=None) -> str:
    """她的人脸锚图路径（没配就是空）。"""
    cfg = config(overrides)
    path = str(cfg.get("draw_face_ref") or "").strip()
    return path if path and Path(path).is_file() else ""


# 画的是"人形角色"：这些人称/名词出现就算她
PERSON_HINTS = (
    "我",
    "自己",
    "她",
    "少女",
    "女孩",
    "女仆",
    "姑娘",
    "角色",
    "人像",
    "肖像",
    "娘",
    "龙娘",
)

# 明显不是她：这些东西出现且没有人的词，就不塞锚图
NOT_HER_HINTS = (
    "猫",
    "狗",
    "兔子",
    "风景",
    "山",
    "海",
    "建筑",
    "城市",
    "花",
    "食物",
    "蛋糕",
    "汽车",
    "机器人",
    "机甲",
)


PUNCT = "，。、；：（）()「」\"' "
def _card_appearance_words() -> set:
    """从人设卡里抽外形相关的二字词（自动，不写死角色）。"""
    try:
        import identity_who

        card = str(identity_who.persona_prompt() or "")
    except Exception:  # noqa: BLE001
        return set()
    if not card:
        return set()
    words = set()
    for line in card.splitlines():
        low = line.strip()
        if not low or low.startswith("#"):
            continue
        # 只取描述外形的段落/句子
        if not any(k in low for k in ("发", "眼", "角", "耳", "尾", "鳞", "肤", "身", "高", "穿", "外形", "样子")):
            continue
        clean = "".join(ch for ch in low if ch not in PUNCT)
        for i in range(len(clean) - 1):
            words.add(clean[i : i + 2])
    return words


def _manual_hints() -> tuple:
    """用户手动补充的外形关键词（配置 draw_self_hints，逗号分隔）。"""
    try:
        raw = str(config().get("draw_self_hints") or "")
    except Exception:  # noqa: BLE001
        return ()
    return tuple(x.strip() for x in raw.replace("，", ",").split(",") if x.strip())


def looks_like_self_portrait(prompt: str) -> bool:
    text = str(prompt or "")
    if any(hint in text for hint in SELF_HINTS):
        return True

    extra = _manual_hints()
    if extra and sum(1 for hint in extra if hint in text) >= 1:
        return True

    # 和她人设卡里的外形描述对得上：命中的二字词数量
    card_words = _card_appearance_words()
    if card_words:
        hit = 0
        for i in range(len(text) - 1):
            if text[i : i + 2] in card_words:
                hit += 1
                if hit >= 2:
                    return True

    if any(hint in text for hint in PERSON_HINTS):
        return True
    if any(hint in text for hint in NOT_HER_HINTS):
        return False
    return False



def studio_root() -> str:
    """画室的落地目录（图片、参考库都在这下面）。"""
    path = Path(_paths.PLUGIN_DATA_DIR) / "draw_studio"
    for sub in ("images", "references"):
        try:
            (path / sub).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return str(path)


def studio_key_file(overrides=None) -> str:
    """把配置里的 Key 写成原服务认的 env 文件，返回路径。"""
    key = str(config(overrides).get("draw_api_key") or "").strip()
    path = Path(studio_root()) / "key.env"
    try:
        if key:
            path.write_text("OPENAI_API_KEY=%s\n" % key, encoding="utf-8")
        elif not path.exists():
            path.write_text("OPENAI_API_KEY=\n", encoding="utf-8")
    except OSError:
        pass
    return str(path)



# 会改变人脸、但有时确实想要的风格词
STYLE_WORDS = (
    "Q版",
    "q版",
    "简笔",
    "卡通",
    "动漫",
    "二次元",
    "像素",
    "涂鸦",
    "漫画风",
    "手绘",
    "水彩",
    "厚涂",
)


def wants_style(text: str) -> bool:
    """这句话里有没有明确点风格。"""
    raw = str(text or "")
    return any(word in raw for word in STYLE_WORDS)


def strip_style(prompt: str) -> str:
    """把风格词拿掉，只留画面内容。"""
    text = str(prompt or "")
    for word in STYLE_WORDS:
        text = text.replace(word, "")
        text = text.replace(word.upper(), "")
    return " ".join(text.split())

def _client():
    try:
        import httpx
    except ImportError:  # pragma: no cover
        return None
    return httpx


async def generate(prompt: str, overrides=None, references=None) -> dict:
    """按描述画一张。返回 {ok, path} 或 {ok: False, reason}。

    不抛异常：画不了就返回原因，聊天照常。
    """
    st = status(overrides)
    if not st["ready"]:
        return {"ok": False, "reason": st["reason"]}

    text = str(prompt or "").strip()
    if not text:
        return {"ok": False, "reason": "没有描述，画不了"}
    if len(text) > 4000:
        text = text[:4000]

    cfg = config(overrides)
    httpx = _client()
    if httpx is None:
        return {"ok": False, "reason": "这个环境没有网络组件（httpx），画不了"}

    base = str(cfg.get("draw_base_url") or "").rstrip("/")
    url = base + "/images/generations"
    payload = {
        "model": str(cfg.get("draw_model") or DEFAULTS["draw_model"]),
        "prompt": text,
        "size": str(cfg.get("draw_size") or DEFAULTS["draw_size"]),
        "n": 1,
    }
    headers = {"Authorization": "Bearer " + str(cfg["draw_api_key"]).strip()}
    timeout = float(cfg.get("draw_timeout") or 240)

    # 有参考图：走 edits，把图一起传
    files = []
    for path in list(references or [])[:3]:
        try:
            raw_ref = Path(str(path)).read_bytes()
        except OSError:
            continue
        if raw_ref:
            files.append(("image[]", (Path(str(path)).name, raw_ref, "image/png")))
    if files:
        url = base + "/images/edits"
        payload.pop("n", None)

    _px = _proxy(overrides) or None
    _errors = []
    response = None
    # 两条路都试：系统代理 → 直连
    for _attempt_px in ([_px, None] if _px else [None]):
        try:
            async with httpx.AsyncClient(
                timeout=timeout, trust_env=False, proxy=_attempt_px
            ) as client:
                if files:
                    response = await client.post(
                        url,
                        data={k: str(v) for k, v in payload.items()},
                        files=files,
                        headers=headers,
                    )
                else:
                    response = await client.post(
                        url, json=payload, headers=headers
                    )
            break
        except Exception as exc:  # noqa: BLE001
            _errors.append(
                "%s %s: %s"
                % (
                    "代理" if _attempt_px else "直连",
                    type(exc).__name__,
                    str(exc)[:80],
                )
            )
            response = None
            continue
    if response is None:
        try:
            import logging as _logging

            _logging.getLogger("xiaop_memory").warning(
                "[xiaop_memory] 画图连不上（%s）；代理=%r"
                % ("；".join(_errors) or "未知", _px)
            )
        except Exception:  # noqa: BLE001
            pass
        return {
            "ok": False,
            "reason": "连不上画图服务（%s）" % ("；".join(_errors) or "未知"),
        }

    if response.status_code != 200:
        detail = ""
        try:
            body = response.json()
            err = body.get("error") if isinstance(body, dict) else None
            if isinstance(err, dict):
                detail = str(err.get("message") or err.get("code") or "")[:120]
        except (ValueError, TypeError):
            detail = str(response.text or "")[:120]
        return {
            "ok": False,
            "reason": "画图服务拒绝了（%s）%s" % (response.status_code, detail).strip(),
        }

    try:
        data = response.json()
        item = (data.get("data") or [{}])[0]
    except (ValueError, TypeError, IndexError, AttributeError):
        return {"ok": False, "reason": "画图服务返回的内容看不懂"}

    raw = b""
    if item.get("b64_json"):
        try:
            raw = base64.b64decode(item["b64_json"])
        except (ValueError, TypeError):
            raw = b""
    if not raw and item.get("url"):
        try:
            async with httpx.AsyncClient(
                timeout=timeout, trust_env=False, proxy=_px
            ) as client:
                got = await client.get(str(item["url"]))
            if got.status_code == 200:
                raw = got.content
        except Exception:  # noqa: BLE001
            raw = b""
    if not raw:
        return {"ok": False, "reason": "画好了但没拿到图片内容"}

    name = hashlib.sha256(raw).hexdigest()[:16]
    path = out_dir() / ("%s-%s.png" % (time.strftime("%Y%m%d-%H%M%S"), name))
    try:
        path.write_bytes(raw)
    except OSError as exc:
        return {"ok": False, "reason": "图存不下来（%s）" % type(exc).__name__}

    return {"ok": True, "path": str(path), "prompt": text}
