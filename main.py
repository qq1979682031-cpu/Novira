import asyncio

try:
    from .identity_who import archive_identity as _archive_identity
    from .identity_who import is_owner as _is_owner
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import archive_identity as _archive_identity
    from identity_who import is_owner as _is_owner
    from identity_who import owner_id as _owner_id
import datetime
import hashlib
import json
import pathlib
import os
import re
import sqlite3
import time
import uuid
from . import coexistence as _co
from . import coordination as _coord
from . import sharing as _sharing


try:
    import httpx
except ImportError:  # pragma: no cover
    from .soft_deps import Missing as _Missing

    httpx = _Missing("httpx")
from astrbot.api import llm_tool, logger


class _LocalizingProvider:
    """把提示词里写死的旧名字换成当前用户的名字，其余照旧。"""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, item):
        return getattr(self._inner, item)

    async def text_chat(self, *args, **kwargs):
        """Forward provider input unchanged, including quoted source evidence."""
        return await self._inner.text_chat(*args, **kwargs)


def _install_name_localizer(context) -> None:
    """Retain a compatibility entry point without modifying shared providers."""
    return None


def _pc_header() -> str:
    """所有判断的统一抬头：先用她的人设卡定位"她是谁"，再判断。"""
    try:
        from .reply import persona_choice as _pc

        return _pc.header()
    except Exception:
        return ""


from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star
from astrbot.core.message.components import Image, Reply

try:
    from astrbot.api.web import request as web_request
except Exception:  # pragma: no cover
    web_request = None

try:
    from astrbot.core.agent.message import TextPart
except Exception:  # pragma: no cover
    TextPart = None

from pathlib import Path

from . import (
    diary_dates,
    extractor,
    linker,
    narrator,
)
from . import paths as _paths_mod
from . import loop_health as _lh
from .affect_state import AffectState
from .behavior_shadow import BehaviorShadow
from .budget_http import (
    BudgetAccountingError,
    BudgetBlocked,
    BudgetHTTP,
    BudgetRequestUnknown,
)
from .budget_status import read_budget_status
from .candidate_intake import ingest_card
from .compose_runtime import compose_units
from .dialogue_learning import DialogueLearner
from .diary_context import choose_entries, diary_requested, diary_text
from .event_recall import select_event
from .experience_runtime import ExperienceRuntime
from .immediate_affect import ImmediateAffect
from .injection_budget import pack_units
from .injection_trace import annotate_units, observe_request, read_traces, trace_request
from .job_admission import JobAdmission
from .memory_automation import MemoryAutomation
from .memory_store import MemoryStore
from .model_budget import ModelBudget
from .person_semantics import describe_record
from .persona_probe import append_probe, expected_persona, observe_persona, read_probes
from .recall_context import resolve_recall
from .recall_entry import expand_keywords, parse_recall_query
from .recall_runtime import (
    expand_hits,
    primary_hits,
    representative_hits,
)
from .recall_runtime import (
    keyword_candidates as keyword_runtime,
)
from .recall_runtime import (
    semantic_candidates as semantic_runtime,
)
from .recall_v2 import explicit_units
from .relation_schema import extract_relation
from .relationship_state import RelationshipState
from .source_ledger import SourceLedger
from .style_guard import append_guard_log, guard_response
from .style_understanding import STYLE_MARKER, build_style_prompt
from .waiting_affect import WaitingAffect
from .write_runtime import record

DEFAULT_DB = str(_paths_mod.MEMORY_DB)
LEGACY_DB = str(_paths_mod.LEGACY_DB)


def real_source_turns(buffer) -> list[dict]:
    """从缓冲区里挑出真正带来源身份的条目。

    capture_turn 登记的原始 turn 带 user_msg_id / receive_id；
    history.turns() 的结果只有 role/text/at，没有身份，不能当来源。
    注意 str(None) 得到 "None" 是非空字符串，必须显式排除。
    """
    out: list[dict] = []
    for item in buffer or []:
        if not isinstance(item, dict):
            continue
        ident = item.get("user_msg_id") or item.get("receive_id")
        if not ident:
            continue
        if str(ident).strip() in ("", "None", "null"):
            continue
        out.append(item)
    return out


def _pending_payload(card, turns, request_meta=None):
    """候选入队时必须携带的不可丢证据包；不是摘要替代出处。"""
    ev = card.get("eval") or {}
    return {
        "eval": ev,
        "evidence_check": ev.get("evidence_check") or {},
        "source_turns": turns or [],
        "raw_output": request_meta.get("raw", "")
        if request_meta is not None
        else getattr(extractor, "LAST_RAW", ""),
        "extractor_error": request_meta.get("error", "")
        if request_meta is not None
        else getattr(extractor, "LAST_ERROR", ""),
        "created_from": "extractor",
        "captured_at": datetime.datetime.now().astimezone().isoformat(),
    }


def _record_repeat_card(store, canonical_id, card, turns):
    """把已通过逐字引文定位的用户原消息记入独立重复账本；助手话不计。"""
    try:
        ev = card.get("eval") or {}
        check = ev.get("evidence_check") or {}
        matches = check.get("matches") or []
        if not matches or not check.get("quote_match") or not check.get("quote"):
            return None
        seen = set()
        recorded = 0
        for m in matches:
            if m.get("role") != "user":
                continue
            idx = m.get("turn")
            if not isinstance(idx, int) or idx < 0 or idx >= len(turns):
                continue
            turn = turns[idx]
            msg_id = turn.get("user_msg_id")
            if not msg_id or str(msg_id) in seen:
                continue
            seen.add(str(msg_id))
            store.record_repeat_evidence(
                canonical_id,
                "qq",
                turn.get("session_id") or _owner_id(),
                str(msg_id),
                turn.get("user_sender_id") or _owner_id(),
                turn.get("captured_at") or "",
                str(check.get("quote") or ""),
                relation="same_fact",
            )
            recorded += 1
        return recorded
    except Exception:
        return 0
    return 0


def _plugin_version():
    """版本号只在 metadata.yaml 写一份，这里只是读出来打日志用。"""
    try:
        import paths as _paths_mod

        text = (_paths_mod.PLUGIN_DIR / "metadata.yaml").read_text(encoding="utf-8")
        for line in text.splitlines():
            if line.strip().startswith("version:"):
                return line.split(":", 1)[1].strip().strip("\"'")
    except (OSError, ImportError):
        pass
    return "unknown"


def explicit_retention(text, category, locked):
    """Choose retention for a verbatim explicit user request.

    永久只留给三样：手动锁定、身份、底线。其余再强调也不要永久，
    永久给多了等于没有优先级。
    """
    text = str(text or "")
    category = str(category or "")
    if (
        locked
        or category in ("身份", "底线")
        or any(
            k in text for k in ("永远", "一辈子", "不管怎样", "无论", "绝不", "再也不")
        )
    ):
        return {"retention": "core", "window_days": None, "valid_until": None}
    if any(k in text for k in ("今天", "这次", "明天", "暂时", "临时")):
        return {
            "retention": "short",
            "window_days": None,
            "valid_until": (
                datetime.datetime.now() + datetime.timedelta(days=30)
            ).isoformat(timespec="seconds"),
        }
    if any(k in text for k in ("最近", "这阵子", "目前")):
        return {"retention": "fast", "window_days": 90, "valid_until": None}
    return {"retention": "slow", "window_days": 365, "valid_until": None}


def proactive_anger_gate() -> float:
    """火气/抵触到多少就不主动找他：走 affect_cfg（面板可改）。"""
    try:
        from . import affect_cfg as _ac
    except ImportError:
        import affect_cfg as _ac

    return _ac.proactive_anger_gate()


def _too_similar(text: str, recent_lines: list) -> bool:
    """跟最近主动说过的话太像就算重复。

    连发四条「我尾巴尖凉了，你过来蹭蹭」不是惦记，是卡住了。
    比较前先去掉"你"和标点，再去掉"你/我/的/了"这类字组成的片段，
    只比真正的意象词：尾巴、蹭、吃饭、茶。
    """
    import re as _re

    def _norm(body: str) -> str:
        body = _re.sub(r"[，。！？、~～…\s\"'“”‘’]", "", str(body or ""))
        return body.lstrip("你")

    def _grams(body: str) -> set:
        body = _norm(body)
        return {
            body[i : i + 2]
            for i in range(max(0, len(body) - 1))
            if body[i] not in "你我他她它的了" and body[i + 1] not in "你我他她它的了"
        }

    # 口头禅复读：整句不重复，但"我在这儿呢"连着说四轮，也是卡住。
    try:
        from reply.echo_guard import repeated as _repeated

        if _repeated(text, recent_lines):
            return True
    except Exception:
        pass

    # An exact repeat can be shorter than a single useful bigram.
    def _whole(line):
        return _re.sub(r"[，。！？、~～…\s\"'“”‘’.,!?]+", "", str(line or "")).casefold()

    exact = _whole(text)
    if exact and any(exact == _whole(line) for line in recent_lines or []):
        return True
    mine = _grams(text)
    if not mine:
        return False
    for line in recent_lines or []:
        other = _grams(line)
        if not other:
            continue
        shared = mine & other
        ratio = len(shared) / max(1, min(len(mine), len(other)))
        if len(shared) >= 3 and ratio >= 0.40:
            return True
    return False


CLAIM_MARKS = (
    "我去查",
    "我帮你查",
    "帮你搜",
    "我搜一下",
    "我搜搜",
    "稍等一下",
    "等我一下",
    "马上帮你查",
    "我看看有没有",
    "我去看看",
    "帮你看看",
)
CLAIM_WORDS = ("查", "搜", "看看")
_SEP = re.compile(r"(?<=[。！？!?~～\n])")


def _claims_search(text: str) -> bool:
    """她是不是在说"我去查/稍等"。"""
    body = str(text or "")
    if not any(m in body for m in CLAIM_MARKS):
        return False
    return any(w in body for w in CLAIM_WORDS)


def _strip_search_claim(text: str) -> str:
    """删掉"我去查"那句；删空了就换成诚实话。"""
    body = str(text or "")
    parts = [s for s in _SEP.split(body) if s.strip()]
    kept = [
        s
        for s in parts
        if not (any(m in s for m in CLAIM_MARKS) and any(w in s for w in CLAIM_WORDS))
    ]
    out = "".join(kept).strip()
    if out:
        return out
    return "这个我查不到呀，得你自己开地图看一眼。"


_LLM_TOOL_SPECS = [
    (
        "mark_busy",
        [{"name": "minutes", "type": "number", "description": "大概忙多久，单位分钟，默认 120"},
         {"name": "reason", "type": "string", "description": "他为什么忙，十个字以内"}],
        "他明确说自己要忙一阵（工作、开会、出门），你判断该给他安静时用。"
        "这段时间里主动消息和追问都会停；到点自动恢复。",
    ),
    (
        "schedule_followup",
        [{"name": "target", "type": "string", "description": "目标：留空/owner 表示发到主人私聊；填群号表示发到那个群"},
         {"name": "opening", "type": "string", "description": "发给目标会话的第一句。指定原话就忠实传达，遵守目标场合的称呼和隐私边界"}],
        "从群聊转到私聊，或私聊转到指定群发言时使用。定时提醒由独立流程处理。"
        "本人已明确委托且目标、内容齐全，你愿意就直接排程，无需重复确认。仅安排，未送达，勿重复提交。"
        "没有对应会话或群时不要承诺。",
    ),
    (
        "send_meme",
        [{"name": "query", "type": "string", "description": "挑表情时描述想表达的意思；已知 image_id 也可直接填它"},
         {"name": "category", "type": "string", "description": "可选的表情分类"},
         {"name": "image_id", "type": "string", "description": "重发原图时填本轮图片清单里的 image_id，不用旧图替代"}],
        "原样重发指定原图，或从表情库按含义挑图；本工具不生成新图。",
    ),
    (
        "meme_check",
        [{"name": "which", "type": "string", "description": "本轮清单中的 image_id、序号或明确描述"}],
        "核实指定图片是否真实存在于表情库，不把描述相当然成已经收藏。",
    ),
    (
        "save_meme",
        [{"name": "which", "type": "string", "description": "本轮图片清单里的 image_id、序号或明确描述"},
         {"name": "category", "type": "string", "description": "表情分类"},
         {"name": "caption", "type": "string", "description": "这张图表达什么、适合什么场合"},
         {"name": "tags", "type": "string", "description": "表达含义的标签，以空格分隔"}],
        "把指定真实图片收进表情库。来源可以是收到的表情或已有绘图，本工具不生成图片。",
    ),
    (
        "save_image",
        [{"name": "which", "type": "string", "description": "当前图片清单中的 image_id"},
         {"name": "album", "type": "string", "description": "可选相册名"}],
        "把指定原图存进相册留念，不生成图片，也不等同于收藏表情。",
    ),
    (
        "speak_aloud",
        [{"name": "text", "type": "string", "description": "你要说出口的话，一到两句，别太长"}],
        "用语音条把这句话说给他听（只有私聊）。短句、语气重、想撒娇、想让他听见你的语气时，说出来可能比打字更像你；发不发你自己判断。",
    ),
    (
        "persona_change",
        [{"name": "old_fragment", "type": "string", "description": "现在人设里要改的那段原文（一字不差），加东西时留空"},
         {"name": "new_fragment", "type": "string", "description": "换成什么，或要加什么"},
         {"name": "reason", "type": "string", "description": "为什么想改，一句话"},
         {"name": "risk", "type": "string", "description": "这么改可能对她自己有什么坏处"},
         {"name": "his_feel", "type": "string", "description": "她怕你可能不喜欢哪一点"},
         {"name": "his_words", "type": "string", "description": "你答应时说的原话"},
         {"name": "mode", "type": "string", "description": "替换写 replace；只想在某一节里加一句就写 add"},
         {"name": "section", "type": "string", "description": "add 的时候加在哪一节，比如「说话」「性子」「能力」"}],
        "编辑人设原文。先考虑原因、风险和他的顾虑，得到本人明确同意才能改。同一修改只提交一次，失败如实说明。语音频率等偏好单独处理。",
    ),
    (
        "look_up",
        [{"name": "query", "type": "string", "description": "想查的东西，尽量具体"}],
        "查询外部资料。只查对方想知道的内容。结果已回答问题就收住，不为附带建议额外查询。",
    ),
    (
        "search_chat_archive",
        [{"name": "query", "type": "string", "description": "要找的原话关键词"}],
        "查本人私聊原话。先看已有材料，足够就直接答。缺原文才查，查不到就如实说，别反复改写同一问题。",
    ),
    (
        "draw_image",
        [
            {"name": "prompt", "type": "string", "description": "想画什么，写具体一点"},
            {
                "name": "reference",
                "type": "string",
                "description": "可选：要他本轮发的某张图当参考时填 image_id 或序号；不填就自动用本轮带的图",
            },
        ],
        "按你的描述画一张图发给他。画室没开或没填 Key 时会直说画不了。",
    ),
]


def _register_runtime_tools(plugin_self, context) -> None:
    """不用 @llm_tool，直接挂进工具管理器：插件页不会列出它们。"""
    from astrbot.api import logger as _lg

    try:
        manager = context.get_llm_tool_manager()
    except Exception as exc:  # noqa: BLE001
        _lg.warning(f"[novira] 取工具管理器失败: {type(exc).__name__}")
        return
    ok = 0
    for name, args, desc in _LLM_TOOL_SPECS:
        if _co.custom(plugin_self.config):
            existing = manager.get_func(name) if hasattr(manager, "get_func") else None
            owner = getattr(getattr(existing, "handler", None), "__self__", None)
            if existing is not None and type(owner).__module__ != type(plugin_self).__module__:
                continue
        if name == "draw_image":
            # 画室没开或没填 Key：这个工具干脆不注册，她手上就没有
            try:
                from .abilities import draw as _draw_probe

                if not _draw_probe.status(plugin_self._draw_config())["ready"]:
                    continue
            except Exception:  # noqa: BLE001
                continue
        fn = getattr(plugin_self, name, None)
        if fn is None:
            _lg.warning(f"[novira] 没有这个工具方法: {name}")
            continue
        try:
            manager.add_func(name, args, desc, fn)
            ok += 1
        except Exception as exc:  # noqa: BLE001
            _lg.warning(f"[novira] 注册工具 {name} 失败: {type(exc).__name__}")
    _lg.info(f"[novira] 运行时注册工具 {ok} 个（不进插件行为列表）")


class XiaopMemory(Star):
    def __init__(self, context: Context, config: dict = None):
        super().__init__(context)
        self.config = config or {}
        self.store = MemoryStore(
            str(self.config.get("db_path") or DEFAULT_DB),
            LEGACY_DB,
        )
        self.store.eval_enabled = self._bool("eval_enabled", True)
        self.waiting = WaitingAffect(self.store.db_path)
        self.immediate_affect = ImmediateAffect(self.store.db_path)
        self._affect_tasks = set()
        self.source_ledger = SourceLedger(
            self.store.db_path,
            enabled=self._bool("enabled", True)
            and self._bool("source_ledger_enabled", True),
        )
        self.budget_error = ""
        try:
            self.budget = (
                ModelBudget(
                    self.store.db_path,
                    int(self.config.get("budget_daily_tokens", 200000)),
                    int(self.config.get("budget_daily_calls", 60)),
                    {
                        "extract": int(self.config.get("budget_extract_calls", 40)),
                        "learning": int(self.config.get("budget_learning_calls", 12)),
                        "repair": int(self.config.get("budget_repair_calls", 24)),
                        "story": int(self.config.get("budget_story_calls", 4)),
                    },
                )
                if self._bool("enabled", True) and self._bool("budget_enabled", True)
                else None
            )
        except (ValueError, TypeError, OSError, sqlite3.Error) as exc:
            self.budget = None
            self.budget_error = type(exc).__name__
            logger.warning(
                "[novira] budget initialization failed; background requests paused"
            )
        # New intake creates links; restarts must not rebuild historical edges.
        self._behavior_mode = str(self.config.get("behavior_mode", "assist") or "off")
        # 谁是「本人」从回复白名单里取，不在代码里写死号码。
        try:
            _owner_ids = [
                str(x)
                for x in (
                    json.loads(
                        (
                            Path(_paths_mod.PLUGIN_DATA_DIR) / "reply_config.json"
                        )
                        .read_text(encoding="utf-8")
                        .lstrip("\ufeff")
                    ).get("allow_users")
                    or []
                )
            ]
        except (OSError, ValueError, TypeError):
            _owner_ids = []
        self.behavior = BehaviorShadow(
            self.store.db_path,
            enabled=self._bool("enabled", True)
            and self._behavior_mode in ("shadow", "assist"),
            mode=self._behavior_mode,
            owner_ids=_owner_ids,
        )
        self._behavior_inflight = {}
        self._style_turn = {}
        self._last_memory_ids = {}
        self.experiences = ExperienceRuntime(
            self.store.db_path,
            enabled=self._bool("enabled", True)
            and self._bool("experience_enabled", True),
            url=self.config.get("semantic_url") or "http://127.0.0.1:6193",
            persona_id=self.config.get("experience_persona_id") or "",
            contact_enabled=self._bool("contact_events_enabled", False),
        )
        # Fresh installations enable emotion context; explicit settings remain authoritative.
        affect_mode = str(self.config.get("affect_mode", "assist") or "off")
        self.affect = AffectState(
            self.store.db_path,
            enabled=self._bool("enabled", True) and affect_mode in ("shadow", "assist"),
            mode=affect_mode if affect_mode in ("shadow", "assist") else "off",
        )
        try:
            _ident = self.experiences.identity()
            self.affect.ensure_baseline(_ident)
            # 第二步：让关键词/评估写入和批次卡写同一行 affect_current。
            self.immediate_affect.set_scope(self.affect.scope(_ident))
        except (ValueError, TypeError, OSError, sqlite3.Error):
            pass
        # 第一步观测：与 affect 的启用条件一致，只在这里初始化一次观测表。
        self._init_observation()
        self.relationship = RelationshipState(self.store.db_path)
        try:
            self.relationship.refresh_from_memories(
                self.store, self.experiences.identity()
            )
        except (ValueError, TypeError, OSError, sqlite3.Error):
            pass
        self.learner = DialogueLearner(
            self.experiences,
            ledger=self.source_ledger,
            budget=self.budget,
            enabled=_co.learning(self.config),
            daily_limit=self.config.get("dialogue_learning_daily_limit", 12),
        )
        self.automation = MemoryAutomation(
            self.store,
            enabled=self._bool("enabled", True)
            and self._bool("automatic_memory_processing", True),
            daily_limit=self.config.get("automatic_repair_daily_limit", 24),
            ledger=self.source_ledger,
            budget=self.budget,
        )
        try:
            self.budget_gate = (
                JobAdmission(self.store.db_path, self.budget)
                if self.budget is not None
                else None
            )
            if self.budget_gate is not None:
                self.budget_gate.recover_dead_owners()
        except (ValueError, TypeError, OSError, sqlite3.Error) as exc:
            self.budget = None
            self.budget_gate = None
            self.learner.budget = None
            self.automation.budget = None
            self.budget_error = type(exc).__name__
            logger.warning(
                "[novira] budget admission unavailable; background requests paused"
            )
        self.learner.gate = self.budget_gate
        self.automation.gate = self.budget_gate
        self._buffer = self.automation.recover_turns()
        # 立即保存靠「唤醒原抽取循环」实现，不再新开一条抽取路径
        self._extract_wake = None
        self._force_extract = False
        # 回复历史统一一份实例：普通回复和主动发送都写它，
        # 否则两边各建一个 History，后保存的会把先保存的覆盖掉。
        try:
            from reply.history import History as _History

            self.history = _History()
            self.history.load()
        except Exception as exc:
            logger.warning(f"[novira] history init failed: {type(exc).__name__}")
            self.history = None
        self._last_turn = 0.0
        self._extract_task = None
        self._waiting_task = None
        self._maint_task = None
        self._last_consolidate = ""
        self._last_diary_nudge = 0.0

    async def initialize(self):
        from .runtime_settings import watch_settings

        # 精力/作息：第一次装没有配置文件时写一份默认（23 睡 8 醒）
        try:
            from .energy import model as _energy_model

            _energy_model.ensure_config()
            logger.info(
                "[novira] 作息：%s 点睡、%s 点醒" % _energy_model.sleep_window()
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[novira] 作息默认值写入失败: {type(exc).__name__}")
        # 名字统一：发给模型的提示词先换成本用户名下的名字
        try:
            _install_name_localizer(self.context)
            logger.info(
                "Selected persona templates enabled; original source text is unchanged"
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[novira] 名字本地化失败: {type(exc).__name__}")
        # 工具用运行时注册：插件页不显示，功能照旧
        try:
            _register_runtime_tools(self, self.context)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[novira] 运行时工具注册失败: {type(exc).__name__}")
        # 人设卡在插件加载时就同步：之后所有判断都以她为根
        try:
            from .reply import persona_choice as _pc_load

            _text = _pc_load.load_profile(force=True)
            logger.info("[novira] 人设卡已载入（%d 字）" % len(_text or ""))
            # 判定卡：后台等 provider 就绪再生成；人设不变就复用缓存
            try:
                from .reply import understanding_profile as _up

                _card = _up.cached(_text)
                if _card:
                    logger.info("[novira] 判定卡命中缓存（%d 字）" % len(_card))
                else:
                    self._judge_card_task = asyncio.create_task(self._judge_card_loop())
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[novira] 判定卡准备失败: {type(exc).__name__}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[novira] 人设卡载入失败: {type(exc).__name__}")
        if getattr(self, "_judge_card_task", None) is None:
            self._judge_card_task = asyncio.create_task(self._judge_card_loop())
        self._settings_task = asyncio.create_task(watch_settings(self))
        if self._bool("enabled", True) and _co.extracting(self.config):
            self.automation.import_pending()
            if self.learner.enabled:
                con = self.store._conn()
                try:
                    has_batches = con.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='memory_retry_jobs'"
                    ).fetchone()
                    rows = (
                        con.execute(
                            "SELECT payload FROM memory_retry_jobs WHERE kind='batch' ORDER BY id DESC LIMIT 30"
                        ).fetchall()
                        if has_batches
                        else []
                    )
                finally:
                    con.close()
                for row in reversed(rows):
                    try:
                        self.learner.enqueue(
                            json.loads(row["payload"]).get("turns") or []
                        )
                    except (ValueError, TypeError, KeyError, AttributeError):
                        logger.warning(
                            "[novira] invalid historical learning source skipped"
                        )
            self._extract_task = asyncio.create_task(self._extract_loop())
        if self._bool("enabled", True) and self._bool("maintenance_enabled", True):
            self._maint_task = asyncio.create_task(self._maintenance_loop())
        if self._bool("enabled", True):
            self._waiting_task = asyncio.create_task(self._waiting_loop())
        if self._bool("enabled", True):
            self._proactive_task = asyncio.create_task(self._proactive_loop())
            self._diary_task = asyncio.create_task(self._diary_loop())
            self._followup_task = asyncio.create_task(self._followup_loop())
        if self._bool("enabled", True):
            self._reply_shadow_task = asyncio.create_task(self._reply_shadow_loop())
        if self._bool("enabled", True):
            self._abilities_task = asyncio.create_task(self._abilities_loop())
        if self._bool("enabled", True):
            self._selftest_task = asyncio.create_task(self._reply_selftest_on_start())
        self._energy_task = asyncio.create_task(self._energy_loop())
        self._study_task = asyncio.create_task(self._study_loop())
        # 所有循环先在心跳表里盖一个起点章。之后哪条停了，自检拿时间一对就知道。
        try:
            for _name, _meta in _lh.EXPECTED.items():
                _lh.beat(_name, float(_meta.get("interval") or 0))
        except Exception:
            pass
        try:
            from astrbot.core.star.star_handler import EventType, star_handlers_registry

            mine = [
                h.handler_name
                for h in star_handlers_registry.get_handlers_by_event_type(
                    EventType.AdapterMessageEvent
                )
                if any(k in str(getattr(h, "handler_module_path", "")) for k in ("novira", "novira"))
            ]
            logger.info(f"[novira] message handlers registered: {mine}")
            logger.info(f"[novira] version: v{_plugin_version()}")
            self._first_run_hints()
            self._start_panel()
            self._register_panel_proxy()
            self._apply_lesson_limits()
            try:
                from . import compat as _compat

                _rep = _compat.report()
                logger.info("[novira] %s" % _compat.summary())
                if _rep["missing_required"]:
                    logger.warning(
                        "[novira] 这个 AstrBot 版本缺接口：%s"
                        % "、".join(_rep["missing_required"])
                    )
            except Exception as _exc:  # noqa: BLE001
                logger.debug("[novira] 接口体检跳过: %s" % type(_exc).__name__)
            # 路径解析结果打出来：出问题第一眼就能看出数据目录指哪去了
            try:
                import paths as _paths_mod

                info = _paths_mod.summary()
                line = (
                    "[novira] paths: data=%s memory_db=%s(exists=%s) "
                    "persona=%s(exists=%s)"
                    % (
                        info["data_dir"],
                        info["memory_db"],
                        info["memory_db_exists"],
                        info["persona_db"],
                        info["persona_db_exists"],
                    )
                )
                # 只有真的存在旧数据时才打这一段：新用户装上去看不到它。
                if info.get("legacy_dir"):
                    line += " legacy=%s" % info["legacy_dir"]
                logger.info(line)
                if not info["memory_db_exists"]:
                    logger.warning(
                        "[novira] memory.db 不在预期位置，会在 %s 新建空库；"
                        "如果不对，改插件目录下的 paths.json" % info["data_dir"]
                    )
            except Exception as _exc:
                logger.warning(
                    f"[novira] paths summary failed: {type(_exc).__name__}"
                )
        except Exception as exc:
            logger.warning(f"[novira] handler dump failed: {type(exc).__name__}")
        try:
            _pname = str(getattr(self, "name", "") or "").strip() or "novira"
            for _route in ("/%s/api/action" % _pname, "/novira/api/action"):
                try:
                    self.context.register_web_api(
                        _route,
                        self.api_action,
                        ["POST"],
                        "星芽面板接口",
                    )
                except Exception:
                    pass
        except Exception as exc:
            logger.warning(f"[novira] Web API 注册失败: {exc}")

    async def api_action(self):
        if web_request is None:
            return {"error": "web api unavailable"}
        data = await web_request.json()
        action = str(data.get("action") or "")
        if action == "panel_session":
            from .panel_embed import issue

            return {"token": issue()}
        if action == "emotion_view":
            from .panel_emotion_view import preference

            return preference(data.get("design"))
        if not self._bool("enabled", True) and action not in (
            "injection_trace",
            "budget",
            "graph",
            "stats",
            "pending",
        ):
            return {"error": "插件已关闭，未执行写入或处理。", "enabled": False}
        if action == "injection_trace":
            return read_traces(
                Path(self.store.db_path).with_name("memory_injection_trace.jsonl")
            )
        if action == "budget":
            return read_budget_status(self.store.db_path, self.config)
        if action == "graph":
            return self.store.graph()
        if action == "stats":
            g = self.store.graph()
            return {
                "nodes": len(g["nodes"]),
                "edges": len(g["edges"]),
                "protected": sum(1 for n in g["nodes"] if n.get("protected")),
                "pending": len(self.store.list_pending(100)),
            }
        if action == "pending":
            return {"items": self.store.list_pending(100)}
        if action == "add":
            mid = await asyncio.to_thread(
                record,
                self.store,
                str(data.get("text") or "").strip(),
                category=str(data.get("category") or "其他"),
                importance=max(0.0, min(1.0, float(data.get("importance") or 0.6))),
                source="web",
                protected=1 if data.get("protected") else 0,
            )
            self.store.auto_link(mid)
            await self._semantic_link(mid)
            return {"id": mid}
        if action == "edit":
            mid = int(data.get("id"))
            self.store.update(
                mid,
                text=str(data.get("text") or "").strip(),
                category=data.get("category"),
                importance=float(data.get("importance") or 0.6),
                protected=bool(data.get("protected")),
            )
            return {"ok": True}
        if action == "delete":
            return {"ok": bool(self.store.delete(int(data.get("id"))))}
        if action == "approve":
            mid = await asyncio.to_thread(
                self.store.approve_pending, int(data.get("id")), data.get("eval")
            )
            if mid:
                self.store.auto_link(mid)
            await self._semantic_link(mid)
            return {"id": mid}
        if action == "reject":
            return {"ok": bool(self.store.reject_pending(int(data.get("id"))))}
        if action == "decide":
            return {"error": "旧自动判断入口已禁用；不调用模型，请走待评估/复核流程"}
        if action == "reply_selftest":
            return await self._reply_selftest(data)
        return {"error": "unknown action"}

    async def _reply_selftest(self, data):
        """在真实插件环境里跑一遍回复管线：真 provider、真记忆、真分条，不发。"""
        try:
            import sys

            _here = os.path.dirname(os.path.abspath(__file__))
            if _here not in sys.path:
                sys.path.insert(0, _here)
            from .reply import pipeline
            from reply.config import load_config as load_reply_config

            provider = self.context.get_using_provider()
            if provider is None:
                return {"ok": False, "error": "no provider"}
            cfg = load_reply_config()
            selection = _sharing.resolve(self)
            if not _co.uses(selection, "compose"):
                return {"ok": False, "error": "当前未启用星芽组织回复"}
            if _co.custom(selection):
                off = _co.disabled(selection)
                cfg = dict(cfg, _novira_off=tuple(off), _novira_energy="energy" not in off and _co.energy_available(),
                           _novira_sleep=self._energy_layer_enabled())
            text = str((data or {}).get("text") or "在吗")
            _turn_start = time.time()
            self._draw_attempted_turn = False
            result = await pipeline.reply(
                self.store, provider, "selftest", text, [], cfg,
                speaker="对方",
            )
            return {
                "ok": True,
                "text": result.get("text"),
                "bubbles": result.get("bubbles"),
                "fallback": result.get("fallback"),
                "attempts": result.get("attempts"),
                "memories": len(result.get("memories") or []),
                "elapsed": result.get("elapsed"),
            }
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    async def _stop_panel(self):
        """Let our own panel release its port before AstrBot loads a new instance."""
        closing = getattr(self, "_panel_closing", None)
        if closing is None:
            return
        closing.set()
        server = getattr(self, "_panel_server", None)
        if server is not None:
            server.should_exit = True
        thread = getattr(self, "_panel_thread", None)
        if thread is not None and thread.is_alive():
            await asyncio.to_thread(thread.join, 6)
            if thread.is_alive():
                logger.warning("[novira] 面板仍在结束请求，请检查端口后再重载")

    async def terminate(self):
        await self._stop_panel()
        rooms = getattr(self, "_room_queue", None)
        if rooms is not None:
            await rooms.close()
        queue = getattr(self, "_reading_queue", None)
        if queue is not None:
            await queue.close()
        # 所有后台循环都要收，否则热重载后会残留第二组
        for name in (
            "_extract_task",
            "_maint_task",
            "_waiting_task",
            "_proactive_task",
            "_reply_shadow_task",
            "_abilities_task",
            "_energy_task",
            "_study_task",
            "_settings_task",
            "_selftest_task",
            "_judge_card_task",
        ):
            task = getattr(self, name, None)
            if task is not None and not task.done():
                task.cancel()

    async def _semantic_link(self, memory_id):
        try:
            mem = self.store.get(memory_id)
            if not mem:
                return
            candidates = self.store.semantic_candidates(memory_id, 8)
            links = await linker.find_links(mem["text"], candidates)
            for item in links:
                if item.get("id") and int(item["id"]) != int(memory_id):
                    self.store.link(
                        memory_id,
                        int(item["id"]),
                        "semantic",
                        0.8,
                        item.get("reason") or "",
                    )
        except Exception as exc:
            logger.warning(f"[novira] 语义关联失败: {exc}")

    def _init_observation(self):
        """第一步观测：初始化一次观测表。失败留可见诊断，不每轮建表。

        启用条件与 AffectState 一致（enabled 且 mode 为 shadow/assist）。
        关闭态不建表，`_obs()` 也不写。

        Returns:
            是否已具备观测表。
        """
        self._obs_ready = False
        try:
            affect = getattr(self, "affect", None)
            mode = getattr(affect, "mode", "off")
            if (
                affect is None
                or not getattr(affect, "enabled", False)
                or mode not in ("shadow", "assist")
            ):
                return False
            db_path = str(getattr(getattr(self, "store", None), "db_path", "") or "")
            if not db_path:
                logger.warning(
                    "[novira] affect observation unavailable: store.db_path missing"
                )
                return False
            from . import affect_obs as _obs_mod

            self._obs_ready = bool(_obs_mod.ensure(db_path))
            if not self._obs_ready:
                logger.warning(
                    f"[novira] affect observation unavailable: ensure failed at {db_path}"
                )
            return self._obs_ready
        except Exception as exc:
            self._obs_ready = False
            logger.warning(
                f"[novira] affect observation init failed: {type(exc).__name__}"
            )
            return False

    def _obs(
        self,
        stage,
        code,
        *,
        trace="",
        session_id="",
        message_id="",
        batch_id="",
        request_id="",
        detail="",
        text_len=None,
        text_sha="",
        extra=None,
        now=None,
    ):
        """第一步观测：把退出原因写进 affect_obs。永不抛异常、不建表、不重试。

        标识逐层传参，不用实例上的可变状态，避免交错请求互相覆盖。
        """
        if not getattr(self, "_obs_ready", False):
            return False
        try:
            from . import affect_obs as _obs_mod

            return _obs_mod.note(
                self.store.db_path,
                stage,
                code,
                trace=str(trace or ""),
                session_id=str(session_id or ""),
                message_id=str(message_id or ""),
                batch_id=str(batch_id or ""),
                request_id=str(request_id or ""),
                detail=detail,
                text_len=text_len,
                text_sha=text_sha,
                extra=extra,
                now=now,
            )
        except Exception:
            return False

    def _obs_from_event(self, event):
        """从真实事件取会话/消息/发生时间标识。取不到就留空，不编。"""
        mid = ""
        try:
            mid = str(
                getattr(getattr(event, "message_obj", None), "message_id", "") or ""
            )
        except Exception:
            mid = ""
        occurred = None
        try:
            ts = getattr(getattr(event, "message_obj", None), "timestamp", None)
            if isinstance(ts, (int, float)) and not isinstance(ts, bool):
                occurred = float(ts)
        except Exception:
            occurred = None
        sid = ""
        try:
            sid = str(getattr(event, "unified_msg_origin", "") or "")
        except Exception:
            sid = ""
        if not sid:
            try:
                sid = "%s:private" % event.get_sender_id()
            except Exception:
                sid = ""
        return {
            "session_id": sid,
            "message_id": mid,
            "occurred_at": occurred,
        }

    def _affect_event_key(self, event):
        """用服务端绑定的来源坐标构造事件身份，与批次路径同一个构造。

        路由 UMO（如 ``aiocqhttp:FriendMessage:<本人的号>``）只用于日志和观测，
        不进事件身份；否则同一件事会在即时入口和批次入口拼出两个键。
        """
        try:
            from .affect_ledger import event_key_for as _key_for

            turn = self._affect_turn(event)
            if isinstance(turn, dict):
                key = _key_for(turn.get("session_id"), turn.get("user_msg_id"))
                if key:
                    return key
            ids = self._obs_from_event(event)
            return _key_for(ids["session_id"], ids["message_id"])
        except Exception:
            return ""

    def _obs_ids(self, turns, key=""):
        """从真实 turn 里取身份/会话/消息/批次标识，不冒充最后一条。"""
        rows = [t for t in (turns or []) if isinstance(t, dict)]
        last = rows[-1] if rows else {}
        return {
            "session_id": str(last.get("session_id") or ""),
            "message_id": str(last.get("user_msg_id") or ""),
            "batch_id": str(key or ""),
            "message_ids": [str(t.get("user_msg_id") or "") for t in rows],
        }

    def _affect_prepare(self, turns):
        """准备情绪上下文并记录退出原因。返回 (context, identity, topic, trace)。

        这是主链路与回放共用的真实入口，不另写一份。
        """
        trace = uuid.uuid4().hex[:12]
        ids = self._obs_ids(turns)
        affect = getattr(self, "affect", None)
        identity = None
        context = None
        topic = None
        if affect is None or not affect.enabled or not _co.mood_enabled(_sharing.resolve(self)):
            self._obs(
                "prepare",
                "skipped_disabled",
                trace=trace,
                session_id=ids["session_id"],
                detail="affect_enabled=%s" % getattr(affect, "enabled", None),
            )
            return None, None, None, trace
        try:
            identity = self.experiences.identity()
            if identity and turns:
                context, topic = affect.prepare_batch(turns, identity)
        except (ValueError, TypeError, OSError, sqlite3.Error) as exc:
            self._obs(
                "prepare",
                "prepare_failed",
                trace=trace,
                session_id=ids["session_id"],
                detail=type(exc).__name__,
            )
            logger.warning(
                f"[novira] affect context unavailable: {type(exc).__name__}: {exc}"
            )
            return None, identity, None, trace
        if not identity:
            self._obs(
                "prepare",
                "prepare_failed",
                trace=trace,
                session_id=ids["session_id"],
                detail="no_identity",
                extra={"rounds": len(turns or [])},
            )
        elif not turns:
            self._obs(
                "prepare",
                "no_candidate",
                trace=trace,
                session_id=ids["session_id"],
                detail="no_turns",
            )
        elif not context:
            self._obs(
                "prepare",
                "prepare_failed",
                trace=trace,
                session_id=ids["session_id"],
                message_id=ids["message_id"],
                detail="prepare_batch_returned_none",
                extra={
                    "rounds": len(turns),
                    "message_ids": ids["message_ids"],
                },
            )
        else:
            self._obs(
                "prepare",
                "accepted",
                trace=trace,
                session_id=ids["session_id"],
                message_id=ids["message_id"],
                detail="context_ready",
                extra={
                    "source_count": len((context or {}).get("sources") or {}),
                    "topic_key": str(topic or "")[:32],
                    "rounds": len(turns),
                    "message_ids": ids["message_ids"],
                },
            )
        return context, identity, topic, trace

    def _affect_apply_cards(
        self, cards, turns, context, identity, topic, trace, batch_key="", now=None
    ):
        """受理抽取卡里的 affect_update 并记录结果。返回 apply 结果或 None。

        这是主链路与回放共用的真实入口。
        """
        ids = self._obs_ids(turns, batch_key)
        affect_cards = [c for c in (cards or []) if c.get("affect_update")]
        if not affect_cards:
            self._obs(
                "card",
                "no_card",
                trace=trace,
                session_id=ids["session_id"],
                message_id=ids["message_id"],
                batch_id=ids["batch_id"],
                detail="cards=%d none_with_affect_update" % len(cards or []),
                extra={
                    "card_count": len(cards or []),
                    "message_ids": ids["message_ids"],
                },
            )
            return None
        current_identity = identity
        try:
            if not current_identity:
                current_identity = self.experiences.identity()
            result = self.affect.apply(
                affect_cards[0]["affect_update"],
                context,
                current_identity,
                topic_key=topic,
                trace=trace,
                batch_id=ids["batch_id"],
                session_id=ids["session_id"],
                message_id=ids["message_id"],
                now=now,
            )
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error) as exc:
            logger.warning(
                f"[novira] affect proposal rejected: {type(exc).__name__}"
            )
            return None
        # apply() 内部已逐条记录权威结果（accepted/observed/rejected 与具体拒因），
        # 这里不再重复写一条汇总，避免同一拒因被数两次。
        outcomes = list(result.get("outcomes") or [])
        say_summary = "accepted=%d observed=%d rejected=%d" % (
            sum(1 for o in outcomes if o.get("verdict") == "accepted"),
            sum(1 for o in outcomes if o.get("verdict") == "observed"),
            sum(1 for o in outcomes if o.get("verdict") == "rejected"),
        )
        logger.debug("[novira] affect apply: %s" % say_summary)
        try:
            if self._module_on("life") and self._bool("contact_events_enabled", False):
                for wish in self.affect.wishes(current_identity):
                    if wish["reason_episode_id"] not in result["ids"]:
                        continue
                    self.affect.offer_wish(
                        wish["id"],
                        current_identity,
                        context,
                        context_message_id=str(
                            (turns[-1] or {}).get("user_msg_id") or ""
                        ),
                    )
        except Exception:
            pass
        return result

    def _bool(self, key, default):
        value = self.config.get(key, default)
        if isinstance(value, str):
            return value.lower() in ("1", "true", "yes", "on")
        return bool(value)

    def _conf_text(self, value):
        try:
            return f"{float(value):.2f}"
        except (TypeError, ValueError):
            return "未评估"

    def _review_line(self, item):
        try:
            return (
                f"#{item['id']} [{item.get('category') or '其他'}] {item.get('text') or ''}"
                f"（{item.get('state') or '未知'}，来源 {item.get('source_type') or '未知'}，"
                f"置信 {self._conf_text(item.get('confidence'))}，"
                f"{item.get('review_issue') or '待复核'}）"
            )
        except Exception as exc:
            return f"#{item.get('id', '?')} 读取异常：{type(exc).__name__}"

    def _style_prompt(self, session):
        count = int(self._style_turn.get(session, 0)) + 1
        if len(self._style_turn) > 100:
            self._style_turn.clear()
        self._style_turn[session] = count
        return build_style_prompt(count)

    def _group_duplicates(self, hits):
        return representative_hits(hits)

    def _diag(self, record):
        if not self._bool("diag_enabled", True):
            return
        path = str(_paths_mod.PLUGIN_DATA_DIR / "novira_diagnostics.jsonl")
        try:
            if os.path.exists(path) and os.path.getsize(path) > 2 * 1024 * 1024:
                os.replace(path, path + ".1")
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _append(self, req, text: str):
        """把材料塞进本轮请求。

        优先用框架的材料分块；拿不到就退成拼在 system_prompt 后面——
        宁可牺牲缓存，也别让她这轮什么都想不起来。
        """
        if not text.strip():
            return
        if TextPart is not None:
            try:
                part = TextPart(text=text)
                mark = getattr(part, "make_as_temp", None)
                if not callable(mark):
                    mark = getattr(part, "mark_as_temp", None)
                if callable(mark):
                    part = mark()
                req.extra_user_content_parts.append(part)
                return
            except Exception as exc:  # pragma: no cover
                logger.warning(f"[novira] 材料分块失败，改走兜底: {exc}")
        # Fallback: keep the base system prompt stable for prompt caching.
        try:
            req.extra_user_content_parts.append(
                {"type": "text", "text": text, "_no_save": True}
            )
        except Exception:  # noqa: BLE001
            pass

    def _is_pure_address(self, text: str):
        t = re.sub(r"[\s，。！？、,.!?：:；;~…“”‘’\"'（）()]+", "", text or "")
        address = (
            "你",
            _archive_identity().get("address", ""),
            "你贝",
            "你",
            "在吗",
            "在嘛",
            "在么",
            "在不在",
            "你好",
            "早上好",
            "晚上好",
            "早安",
            "晚安",
            "我回来了",
            "回来啦",
            "嗨",
            "哈喽",
            "哈啰",
            "喂",
            "早",
            "嗯嗯",
            "嗯呢",
            "嗯",
            "好的",
            "好",
            "哦哦",
            "哦",
            "知道了",
            "明白了",
            "哈哈哈",
            "哈哈",
        )
        for word in sorted(address, key=len, reverse=True):
            t = t.replace(word, "")
        t = t.strip("呀啊呢吗嘛哦~")
        return not t

    def _keywords(self, text: str):
        text = re.sub(r"[\s，。！？、,.!?：:；;~…]+", " ", text or "")
        stop = {
            "你",
            "什么",
            "怎么",
            "这个",
            "那个",
            "现在",
            "今天",
            "可以",
            "不要",
            "叫他",
            "叫她",
            "说过",
            "要说",
            "不喜欢",
            "不喜",
            "喜欢",
            "告诉",
            "事情",
            "被叫",
        }
        words, seen = [], set()
        for chunk in text.split():
            candidates = []
            if 1 < len(chunk) <= 6:
                candidates.append(chunk)
            candidates.extend(chunk[i : i + 2] for i in range(len(chunk) - 1))
            for word in candidates:
                if word and word not in stop and word not in seen:
                    seen.add(word)
                    words.append(word)
        return words[:20]

    # 只留真正不会从人嘴里出来的词；"记不得""没印象"是人话，不拦。
    _SYS_WORDS = ("检索", "记录里", "没有依据", "原话", "查不到")

    def _drop_system_sentences(self, text: str) -> str:
        """整句删掉带系统词的句子，而不是只挖掉那个词。

        她说过"记忆里对不上""不记得原话"这种话，只删词会留下半句更怪。
        """
        value = str(text or "")
        if not value:
            return value
        import re as _re

        parts = _re.split(r"(?<=[。！？!?；;\n])", value)
        kept = [
            p for p in parts if p.strip() and not any(w in p for w in self._SYS_WORDS)
        ]
        out = "".join(kept).strip()
        return out if len(out) >= 4 else ""

    def _framework_hook_paused(self, name: str) -> bool:
        """搭便车那条路已停用。

        2026-11-12 决定：只保留"自己接管"的回复管线，框架发起的请求不再注入。
        这里留一根探针——它一旦被调用就记一行，日后发现谁被接走了能查到。
        """
        if self._bool("framework_hook_enabled", False):
            return False
        try:
            import json as _json
            import os as _os
            import time as _time

            target = _os.path.join(
                str(_paths_mod.PLUGIN_DATA_DIR), "audit", "framework_hook_hits.jsonl"
            )
            _os.makedirs(_os.path.dirname(target), exist_ok=True)
            with open(target, "a", encoding="utf-8") as fh:
                fh.write(
                    _json.dumps({"at": _time.time(), "hook": name}, ensure_ascii=False)
                    + "\n"
                )
        except Exception:
            pass
        return True

    def _module_on(self, part):
        return _co.uses(_sharing.resolve(self), part)

    def _turn_history(self, selected):
        from .reply.history import History, SessionWindow

        if _co.uses(selected, "history"):
            return getattr(self, "history", None) or History()
        if not hasattr(self, "_session_window"):
            self._session_window = SessionWindow()
        return self._session_window

    @filter.on_llm_response()
    async def capture_turn(self, event: AstrMessageEvent, response):
        """一轮生成完成后：把这一轮记下来，并确认消息真的送达，供之后的相处核对使用。"""
        state = getattr(event, "_novira_turn", None)
        receipt = getattr(response, "_novira_receipt", False)
        if not receipt and (
            state is not None
            or (_co.custom(self.config) and not getattr(response, "_novira_local", False))
        ):
            return
        cfg = state["config"] if state else _sharing.for_event(self, event)
        batch = getattr(event, "_xiaop_batch_events", ())
        if batch:
            entry = self._behavior_inflight.pop(self._behavior_request_key(event), None)
            textual_sources = [
                original
                for original in batch
                if str(original.message_str or "").strip()
            ]
            if entry is not None and textual_sources:
                self._behavior_inflight[
                    self._behavior_request_key(textual_sources[-1])
                ] = entry
            for original in batch:
                await self.capture_turn(original, response)
            return
        try:
            if not self._bool("enabled", True):
                return
            reply = str(getattr(response, "completion_text", "") or "").strip()
            if reply:
                original = reply
                guarded, action, hits = guard_response(reply)
                if action != "unchanged":
                    try:
                        append_guard_log(
                            Path(self.store.db_path).with_name("style_guard.jsonl"),
                            action,
                            hits,
                            len(original),
                            len(guarded or ""),
                        )
                    except OSError:
                        pass
            if not event.is_private_chat() or str(event.get_sender_id()) != _owner_id():
                return
        except Exception:
            return
        if not self._bool("enabled", True):
            return
        reply = str(getattr(response, "completion_text", "") or "").strip()
        user = str(event.message_str or "").strip()
        if state and receipt:
            user = state["text"]
        if not reply or not user:
            return
        msg_obj = getattr(event, "message_obj", None)
        from .identity_who import persona_id
        turn = {
            "scene_persona": persona_id(),
            "user": user,
            "assistant": reply,
            "captured_at": datetime.datetime.now().astimezone().isoformat(),
            "receive_id": uuid.uuid4().hex,
            "occurred_at": datetime.datetime.fromtimestamp(msg_obj.timestamp)
            .astimezone()
            .isoformat()
            if isinstance(getattr(msg_obj, "timestamp", None), (int, float))
            else None,
            "session_id": str(event.get_sender_id()),
            "session_kind": "private",
            "user_sender_id": str(event.get_sender_id()),
            "user_msg_id": getattr(msg_obj, "message_id", None),
            "assistant_msg_id": getattr(response, "message_id", None),
            "assistant_origin": "generated_response",
            "assistant_delivery_verified": False,
        }
        anchor = getattr(response, "_novira_correction", None)
        if isinstance(anchor, str) and anchor and anchor in user and _co.learning(cfg):
            turn["observed_correction"] = anchor
        source_turn = self._affect_turn(event)
        if receipt:
            turn["assistant_origin"] = "adapter_sent"
            turn["assistant_delivery_verified"] = True
        if source_turn and source_turn.get("reply_to_user_msg_id"):
            turn["reply_to_user_msg_id"] = source_turn["reply_to_user_msg_id"]
        if _co.uses(cfg, "interaction"):
            try:
                user_mid = str(getattr(msg_obj, "message_id", "") or "")
                req_key = self._behavior_request_key(event)
                entry = state.get("interaction") if state else self._behavior_inflight.pop(req_key, None)
                if entry is None:
                    self.experiences.bind_delivery(event, [])
                if entry is not None:
                    generation = (
                        req_key
                        + ":reply:"
                        + hashlib.sha256(reply.encode()).hexdigest()[:16]
                    )
                    keys = self.experiences.generated(
                        entry.get("experience_ids", []), generation, text=reply, turn=turn
                    )
                    if receipt:
                        self.experiences.adapter_receipt(
                            keys, accepted=True, reference="adapter:" + generation, text=reply
                        )
                    else:
                        self.experiences.bind_delivery(event, keys)
                    self.behavior.note_capture(
                        "dad",
                        "private",
                        req_key,
                        user_mid,
                        str(getattr(response, "message_id", "") or ""),
                        entry.get("hit_ids", []),
                        user,
                        reply,
                    )
            except Exception as exc:
                logger.debug(
                    f"[novira] learning observation unavailable: {type(exc).__name__}"
                )
        try:
            platform = str(
                getattr(event, "get_platform_name", lambda: "unknown")() or "unknown"
            )
        except Exception:
            platform = "unknown"
        turn["platform"] = platform
        if _co.custom(cfg) and not (_co.extracting(cfg) or _co.learning(cfg)):
            return
        try:
            self.source_ledger.ensure(turn, platform=platform)
        except Exception as exc:
            logger.debug(
                f"[novira] source ledger unavailable: {type(exc).__name__}"
            )
        if _co.custom(cfg) and not _co.extracting(cfg):
            if self.learner.enabled and _co.learning(cfg):
                self.learner.enqueue([turn])
            return
        self.automation.capture(turn)
        self._buffer.append(turn)
        self._last_turn = time.time()
        if len(self._buffer) > 30:
            self._buffer = self._buffer[-30:]

    def _capture_group_turn(self, event: AstrMessageEvent, reply: str) -> None:
        """群里他说的话也送进抽取队列——只送他本人说的。

        为什么只送他的：群里有别人，把所有人的话一起送进去，
        抽取一定会把别人的事算成他的。按 QQ 号筛过就不会错。
        """
        try:
            if not self._bool("enabled", True):
                return
            if _co.custom(self.config) and not _co.extracting(_sharing.for_event(self, event)):
                return
            if not self._bool("group_record_enabled", False):
                return
            sender = str(event.get_sender_id() or "")
            owner = str(self.config.get("owner_id") or _owner_id())
            if not sender or sender != owner:
                return
            user = str(event.message_str or "").strip()
            body = str(reply or "").strip()
            from . import identity_who
            if not user:
                return
            gid = str(event.get_group_id() or "")
            msg_obj = getattr(event, "message_obj", None)
            turn = {
                "user": user,
                "assistant": body,
                "captured_at": datetime.datetime.now().astimezone().isoformat(),
                "receive_id": uuid.uuid4().hex,
                "occurred_at": datetime.datetime.fromtimestamp(msg_obj.timestamp)
                .astimezone()
                .isoformat()
                if isinstance(getattr(msg_obj, "timestamp", None), (int, float))
                else None,
                "scene_persona": identity_who.persona_id(),
                "session_id": "group:" + gid,
                "session_kind": "group",
                "group_id": gid,
                "user_sender_id": sender,
                "user_msg_id": getattr(msg_obj, "message_id", None),
                "assistant_origin": "generated_response" if body else "group_observation",
                "platform": "qq",
            }
            self.automation.capture(turn)
            event._novira_captured = True
            self._buffer.append(turn)
            self._last_turn = time.time()
            if len(self._buffer) > 30:
                self._buffer = self._buffer[-30:]
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[novira] group capture skipped: {type(exc).__name__}")

    @filter.on_decorating_result(priority=100000)
    async def observe_native_output(self, event: AstrMessageEvent):
        """Observe the adapter's final text, including split replies.

        Args:
            event: Native reply event.
        """
        state = getattr(event, "_novira_turn", None)
        if not state or state["bound"] or state["finished"]:
            return
        result = event.get_result()
        if result is not None and result.is_llm_result():
            _co.observe_send(event, state)
            state["bound"] = True

    @filter.after_message_sent()
    async def capture_experience_delivery(self, event: AstrMessageEvent):
        """Finalize only delivery already witnessed by this event's send wrapper.

        Args:
            event: Framework event after its reply send stage.
        """
        try:
            if not self._bool("enabled", True):
                return
            state = getattr(event, "_novira_turn", None)
            if state and state["bound"] and state["owner"] == _owner_id():
                await _co.finish(self, event, state)
            if _co.uses(_sharing.for_event(self, event), "interaction"):
                self.experiences.finish_delivery(event)
        except Exception as exc:
            logger.debug(
                f"[novira] learning receipt unavailable: {type(exc).__name__}"
            )

    def _ledger_rule(self, *filenames):
        try:
            base = os.path.dirname(__file__)
            return self.source_ledger.rule_versions(
                [os.path.join(base, name) for name in (filenames or ("main.py",))]
            )
        except Exception:
            return "unavailable"

    def _ledger_evidence(self, turns):
        try:
            return self.source_ledger.evidence_version(turns)
        except Exception:
            return "unavailable"

    def _card_sources(self, card, turns, source_keys):
        """Return user-source keys with a per-reference verified quote."""
        try:
            ev = card.get("eval") or {}
            check = ev.get("evidence_check") or {}
            if check.get("issues"):
                return []
            if check.get("binding") in ("server_original_message_v1", "group_original"):
                refs = check.get("matches")
            else:
                refs = card.get("evidence_refs") or ev.get("evidence_refs") or []
            if not isinstance(refs, list) or not refs:
                return []
            keys = []
            for ref in refs:
                if not isinstance(ref, dict):
                    return []
                if str(ref.get("role") or "") != "user":
                    continue
                idx = ref.get("turn")
                if check.get("binding") == "group_original":
                    found = [i for i,t in enumerate(turns) if t.get("session_kind") == "group"
                             and t.get("session_id") == ref.get("session_id")
                             and str(t.get("user_msg_id")) == ref.get("message_id")
                             and str(t.get("user_sender_id")) == str(ref.get("sender_id"))]
                    if len(found) != 1:
                        return []
                    idx = found[0]
                if (
                    isinstance(idx, bool)
                    or not isinstance(idx, int)
                    or not 0 <= idx < len(turns)
                ):
                    return []
                quote = ref.get("quote")
                if not isinstance(quote, str) or not quote.strip():
                    return []
                text = str((turns[idx] or {}).get("user") or "")
                if quote not in text:
                    return []
                if idx >= len(source_keys) or not source_keys[idx]:
                    return []
                keys.append(source_keys[idx])
            return sorted(set(keys))
        except Exception:
            return []

    def _ledger_start(self, task_key, reason=""):
        if not task_key:
            return False
        try:
            return self.source_ledger.start(task_key, reason)
        except Exception as exc:
            logger.warning(f"[novira] ledger start failed: {type(exc).__name__}")
            return False

    def _ledger_finish(self, task_key, status, reason="", error=""):
        if not task_key:
            return
        try:
            self.source_ledger.finish(task_key, status, reason, error)
        except Exception as exc:
            logger.warning(f"[novira] ledger finish failed: {type(exc).__name__}")

    def _ledger_artifacts(
        self,
        task_key,
        kind,
        artifact_id,
        source_keys,
        conclusion_key="",
        relation_basis="",
    ):
        if not task_key or artifact_id is None:
            return
        try:
            if source_keys:
                for source_key in source_keys:
                    self.source_ledger.artifact(
                        task_key,
                        kind,
                        artifact_id,
                        source_key=source_key,
                        conclusion_key=conclusion_key,
                        relation_basis=relation_basis,
                    )
            else:
                self.source_ledger.artifact_undetermined(
                    task_key, kind, artifact_id, reason="source_anchor_undetermined"
                )
        except Exception as exc:
            logger.warning(
                f"[novira] ledger artifact failed: {type(exc).__name__}"
            )

    @staticmethod
    def _affect_turn(event):
        """Read original source coordinates and explicit reply from a real event.

        Args:
            event: Framework event, never an extractor-produced dictionary.

        Returns:
            Restricted private user turn, or None when original identity/time is missing.
        """
        try:
            if not event.is_private_chat() or str(event.get_sender_id()) != _owner_id():
                return None
            msg = getattr(event, "message_obj", None)
            stamp = getattr(msg, "timestamp", None)
            mid = str(getattr(msg, "message_id", "") or "")
            if (
                isinstance(stamp, bool)
                or not isinstance(stamp, (int, float))
                or not mid
            ):
                return None
            turn = {
                "user": str(event.message_str or ""),
                "user_msg_id": mid,
                "session_id": _owner_id(),
                "user_sender_id": _owner_id(),
                "session_kind": "private",
                "occurred_at": datetime.datetime.fromtimestamp(stamp)
                .astimezone()
                .isoformat(),
            }
            replies = [
                part
                for part in (getattr(msg, "message", None) or [])
                if isinstance(part, Reply) and str(part.sender_id) == _owner_id()
            ]
            if len(replies) == 1:
                turn["reply_to_user_msg_id"] = str(replies[0].id)
            return turn
        except (ValueError, TypeError, AttributeError, OverflowError, OSError):
            return None

    async def _release_busy_if_talking(self, returned: bool = False) -> None:
        """Release a pause only after understanding an explicit return.

        Args:
            returned: Whether the current message establishes that the user is back.
        """
        if not returned:
            return
        try:
            import busy_state as _busy

            state = _busy.current()
            if not state:
                return
            keep_call = float(state.get("call_at") or 0)
            if keep_call:
                state["until"] = 0
                _busy._write(state)
            else:
                _busy.clear()
            logger.info("[novira] 他还在说话，忙碌暂停解除")
        except Exception:
            pass

    async def _detect_busy_window(self, text: str, selected=None) -> None:
        """Understand current availability alongside existing intentions."""
        selected = selected if selected is not None else _sharing.resolve(self)
        contact = _co.uses(selected, "proactive")
        interaction = _co.uses(selected, "interaction")
        if not (contact or interaction):
            return
        from . import contact_context
        owner=str(self.config.get("owner_id") or _owner_id())
        observed=time.time()
        self._incoming_at=observed
        try:
            import busy_state as _busy

            recent = []
            style_context = []
            try:
                hist = self._turn_history(selected)
                if hist is not None:
                    rows = (
                        hist.turns(str(self.config.get("owner_id") or _owner_id()), 6)
                        or []
                    )
                    recent = [
                        {"role": r.get("role"), "text": str(r.get("text") or "")[:180]}
                        for r in rows
                    ][-6:]
                    size = 0
                    for row in reversed(rows[-3:]):
                        original = str(row.get("text") or "")
                        if size + len(original) > 1200:
                            break
                        style_context.insert(
                            0, {"role": row.get("role"), "text": original}
                        )
                        size += len(original)
            except Exception:
                recent = []
            context = json.dumps(
                {
                    "recent": recent,
                    "current": str(text or ""),
                    "busy_arrangement": _busy.current(),
                    "contact": contact_context.describe(owner,observed),
                },
                ensure_ascii=False,
            )
            now_dt = datetime.datetime.now()
            stamp = (
                now_dt.strftime("%Y-%m-%d %H:%M")
                + " 周"
                + "一二三四五六日"[now_dt.weekday()]
            )
            prompt = (
                "现在是 %s。下面是他最近说的话。理解下面几件事：\n"
                "1 他是不是马上要离开、一段时间不能回了"
                "（说要去忙、要出门、要开会、先去干活）？\n"
                "   注意：如果你们正在聊天、只是提到工作内容、或者说的是别的事，"
                "都不算。只有他明确表示要暂停对话才算。\n"
                "2 他有没有让你到某个时间叫他？有就换算成 24 小时的 HH:MM"
                "（「一小时后」这种没有具体钟点，就把 at 留空，用分钟数）。\n"
                "3 大概忙多久、忙什么（十个字以内）。\n"
                "4 他有没有在要求你改说话方式（太长、太文艺、太客服、别用某个词）？"
                "包括新增禁用、补充范围、允许使用和撤回旧限制；语气平和也可能是明确要求。"
                "根据本轮原意判断，不能把否定、假设、引用讨论或角色自己的建议记成新禁令。"
                "recent仅用于理解指代：如说‘这个词以后别用了’，要还原究竟指哪个词。"
                "有就完整保留受限词语、谁对谁、场景及允许的例外，不以30字截短；style_evidence写本轮逐字依据。\n\n"
                "5 当前这句是否明确表示已经忙完或取消暂停？抽空回一句、确认安排、转述、假设不算回来。\n"
                "6 当前本人是否真实要求下一条消息只静默一次？否定、引用、假设、讨论这种说法都不执行。\n"
                "7 是否明确交代长期场景称呼或群聊禁提事项？只提取本轮本人新增的明确要求。对既有误解的否认或纠正不是新增称呼要求，scene_rules为空；value只能是原话中的具体称呼或事项，不得填否定句、动作说明或自拟称呼。\n"
                "8 联系状态 contact_state 只按本人当前真实意图：自己要睡/回去睡为sleep，明确不希望被打扰为quiet，"
                "暂离去忙为away，已经回来或已醒并恢复交谈为back，其余unchanged。只祝对方晚安、问对方是否睡、转述、举例、"
                "假设、否定不是自己要睡。结合前文区分临时补一句和真的恢复对话。sleep和quiet不算busy。"
                "contact_quote抄本轮逐字依据，pause_minutes只填明确给出的暂停时长（分钟），未指定为0。"
                "只有本人明确要求定时叫醒或提醒才把call_me设为true，call_quote抄本轮逐字原话，明确取消提醒用cancel_call。\n"
                "每项命令附本轮逐字原话。recent只帮助理解指代，不能把旧话当新命令。\n"
                "他说：%s\n\n"
                '只输出 JSON：{"busy": true/false, "call_me": true/false, '
                '"contact_state":"unchanged","contact_quote":"","pause_minutes":0,"call_quote":"","cancel_call":false, '
                '"at": "HH:MM 或 空", "minutes": 数字, "reason": "十个字以内", '
                '"style_rule": "完整要求或 空", "style_evidence": "本轮逐字依据或空", "returned": false, '
                '"skip_next": false, "command_evidence": "本轮原话", '
                '"scene_rules": [{"scene":"private或group","kind":"address或forbid","value":"称呼或事项","evidence":"本轮原话"}]}'
            ) % (stamp, context)
            provider = self.context.get_using_provider()
            if provider is None:
                return
            provider_config = getattr(provider, "provider_config", None)
            if isinstance(provider_config, dict):
                import copy

                provider = copy.copy(provider)
                provider.provider_config = {
                    **provider_config,
                    "custom_extra_body": {
                        **(
                            provider_config.get("custom_extra_body")
                            if isinstance(
                                provider_config.get("custom_extra_body"), dict
                            )
                            else {}
                        ),
                        "response_format": {"type": "json_object"},
                    },
                }
            from .judge_usage import measured_chat as _measured_chat

            resp = await _measured_chat(
                provider,
                "判忙",
                prompt=prompt,
                contexts=[],
                response_format={"type": "json_object"},
                system_prompt=(
                    _pc_header()
                    + "理解当前本人的暂停、提醒、表达反馈与场景要求，保留否定和适用范围，只输出紧凑 JSON。"
                ),
            )
            raw = str(getattr(resp, "completion_text", "") or "")
            match = re.search(r"\{.*\}", raw, re.S)
            if not match:
                return
            data = json.loads(match.group(0))

            if not isinstance(data, dict):
                return
            evidence = data.get("command_evidence")
            if observed < getattr(self, "_incoming_at", 0):
                return
            if contact:
                mode=contact_context.understand(owner,text,data,observed)
                call_quote=data.get("call_quote")
                call_verified=isinstance(call_quote,str) and bool(call_quote.strip()) and call_quote in text
                if data.get("cancel_call") is True and call_verified:
                    _busy.mark_called()
                await self._release_busy_if_talking(
                    mode in ("back","sleep","quiet") or data.get("returned") is True
                    and isinstance(evidence, str)
                    and bool(evidence.strip())
                    and evidence in text
                )
            if interaction:
                from reply import silence_once

                if silence_once.is_no_reply_next(text, data):
                    silence_once.mark(
                        self.store.db_path, str(self.config.get("owner_id") or _owner_id())
                    )
                from . import scene_rules

                rules = scene_rules.extract(text, decision=data)
                scene_rules.save(self.store, rules, time.time(), evidence=text)

                # Preserve complete, current-turn wording feedback and its scope.
                _style_rule = str(data.get("style_rule") or "").strip()
                if _style_rule:
                    # The event already supplies the exact utterance; do not depend on
                    # the model reproducing its punctuation to retain real feedback.
                    try:
                        await asyncio.to_thread(
                            self.store.add,
                            "说话方式约定：%s" % _style_rule,
                            category="约定",
                            importance=0.85,
                            source="style_correction",
                            intake_payload={
                                "kind": "expression_feedback",
                                "session_id": str(
                                    self.config.get("owner_id") or _owner_id()
                                ),
                                "utterance": str(text or ""),
                                "context": style_context,
                            },
                            # Keep explicit feedback separate from unrelated memories.
                            protected=1,
                            eval_result={
                                "retention": "slow",
                                "window_days": 365,
                                "state": "active",
                                "source_type": "explicit",
                                "confidence": 0.9,
                                "evidence": str(text or ""),
                                "wake_cues": ["说话", "语气", "长短"],
                                "direction": {},
                                "relation_type": "none",
                            },
                        )
                        logger.info(
                            "[novira] Saved explicit expression feedback: %s"
                            % _style_rule[:40]
                        )
                    except Exception:
                        pass

            if not contact:
                return
            call_me = data.get("call_me") is True and call_verified and data.get("cancel_call") is not True
            if mode in ("sleep","quiet","back") or contact_context.mode_of(owner,observed) in ("sleep","quiet"):
                if not call_me:
                    return
            if mode=="away":
                data["busy"]=True
                if data.get("pause_minutes") and not call_me:
                    data["minutes"]=data["pause_minutes"]
            if data.get("busy") is not True and not call_me:
                return
            if (
                _busy.is_busy()
                and not call_me
                and not data.get("at")
                and not data.get("minutes")
            ):
                return

            now_dt = datetime.datetime.now()
            at_text = str(data.get("at") or "").strip()
            at_time = None
            if at_text:
                try:
                    hh, mm = [int(x) for x in at_text.replace("：", ":").split(":")[:2]]
                    at_time = now_dt.replace(
                        hour=hh % 24, minute=mm % 60, second=0, microsecond=0
                    )
                except (ValueError, TypeError):
                    at_time = None

            if at_time is not None:
                if at_time <= now_dt:
                    at_time += datetime.timedelta(days=1)
                minutes = max(5, int((at_time - now_dt).total_seconds() // 60))
            else:
                try:
                    minutes = max(5, int(float(data.get("minutes") or 120)))
                except (TypeError, ValueError):
                    minutes = 120
                at_time = now_dt + datetime.timedelta(minutes=minutes)

            existing=_busy._read()
            _busy.set_busy(
                minutes,
                str(data.get("reason") or ""),
                call_me=call_me,
            )
            logger.info(
                "[novira] 记下忙碌 %d 分钟，叫不叫=%s" % (minutes, bool(call_me))
            )
            try:
                import audit_capture as _audit

                _audit.record_decision(
                    "判忙",
                    {
                        "他说": str(text or "")[:200],
                        "判成": "忙" if data.get("busy") else "不忙",
                        "分钟": minutes,
                        "理由": str(data.get("reason") or ""),
                    },
                )
            except Exception:
                pass
            if (not call_me and existing.get("call_at") and not existing.get("called")
                    and existing.get("owner", owner) == owner):
                updated=_busy._read()
                updated.update(owner=owner, call_at=existing["call_at"],call_reason=existing.get("call_reason",existing.get("reason","")))
                _busy._write(updated)
            if call_me:
                # 钟点要对得上：用算出来的那一刻覆盖
                import busy_state as _busy2

                state = _busy2.current() or {}
                state["call_at"] = at_time.timestamp()
                state["call_reason"] = str(data.get("reason") or "")
                state["owner"] = owner
                state["until"] = max(
                    float(state.get("until") or 0), at_time.timestamp()
                )
                _busy2._write(state)
            logger.info(
                "[novira] 判断他要忙 %d 分钟（%s）"
                % (minutes, str(data.get("reason") or "")[:20])
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[novira] busy detect failed: {type(exc).__name__}")

    def _persona_id_for_read(self):
        """Read the selected persona consistently across runtime decisions."""
        from .identity_who import persona_id

        return persona_id()

    async def _persona_relation(self):
        version, relation, text = await asyncio.to_thread(self._read_relation)
        if version is None:
            return relation
        if text.strip() and not relation.get("evidence") and float(relation.get("confidence") or 0) < 0.5:
            try:
                relation = await self._judge_relation_by_model(text)
            except Exception:
                pass  # Keep the local reading if the model is unavailable.
        self._persona_relation_cache = relation
        self._persona_relation_version = version
        return relation

    def _read_relation(self):
        """他们是啥关系：让人设卡的文本交给模型判断，不再用 55 条正则去猜。

        缓存一次；模型判断不了就记「陪伴」，不套父女/主仆这些现成标签。
        """
        _relation_identity = self._persona_id_for_read()
        from .identity_who import persona_prompt

        _relation_text = persona_prompt()
        _relation_version = hashlib.sha256(_relation_text.encode()).hexdigest()
        cached = getattr(self, "_persona_relation_cache", None)
        if cached and getattr(self, "_persona_relation_version", None) == (
            _relation_identity,
            _relation_version,
        ):
            return None, cached, ""
        text = ""
        try:
            con = sqlite3.connect(
                f"file:{Path(_paths_mod.PERSONA_DB).as_posix()}?mode=ro", uri=True
            )
            row = con.execute(
                "SELECT system_prompt FROM personas WHERE persona_id=?",
                (self._persona_id_for_read(),),
            ).fetchone()
            con.close()
            if row and row[0]:
                text = str(row[0])
        except (sqlite3.Error, OSError):
            text = ""

        relation = {"label": "陪伴", "evidence": "", "confidence": 0.3}
        if text.strip():
            try:
                try:
                    import judge_usage as _ju4

                    _ju4.record("关系判断", len(text) + 300)
                except Exception:
                    pass
                try:
                    from . import relation_schema as _rs

                    relation = _rs.extract_relation(text)
                except Exception:  # noqa: BLE001
                    relation = {"label": "陪伴", "evidence": "", "confidence": 0.2}
            except Exception:
                relation = {"label": "陪伴", "evidence": "", "confidence": 0.3}
        return (_relation_identity, _relation_version), relation, text

    async def _judge_relation_by_model(self, persona_text: str):
        """本地判断依据不足时才请求模型。"""
        from . import model_http

        prompt = (
            "下面是一张人设卡。判断卡里写的这两个人是什么关系，"
            "用两个字的词回答（例如父女、母子、情侣、朋友、陪伴、伙伴），"
            "并指出依据的原句（十到四十字）。\n"
            '只输出 JSON：{"label": "...", "evidence": "..."}\n\n'
            "人设卡：\n" + str(persona_text)[:1500]
        )
        result = await model_http.completion(prompt, timeout=25)
        data = json.loads(result["choices"][0]["message"]["content"])
        label = str(data.get("label") or "").strip()[:8]
        evidence = str(data.get("evidence") or "").strip()[:160]
        if not label:
            return {"label": "陪伴", "evidence": "", "confidence": 0.3}
        return {"label": label, "evidence": evidence, "confidence": 0.8}

    def _emotion_active(self):
        return bool(self.affect.enabled and _co.mood_enabled(_sharing.resolve(self)))

    async def _appraise_affect(
        self,
        text,
        relation=None,
        *,
        trace="",
        session_id="",
        message_id="",
        event_key="",
        occurred_at=None,
        request_id="",
        seq=0,
        speaker_note="",
        understanding_context="",
        understanding_state=None,
        allow_emotion=True,
    ):
        active = allow_emotion and self._emotion_active()
        initial_affect = self.affect
        stamp = len(text) if text else 0
        digest = hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:16]
        meaning = ""
        if isinstance(understanding_state, dict):
            understanding_state.pop("speech_options", None)
        try:
            provider = self.context.get_using_provider()
            if provider is None:
                self._obs(
                    "parse",
                    "no_candidate",
                    trace=trace,
                    session_id=session_id,
                    message_id=message_id,
                    detail="provider_missing",
                    text_len=stamp,
                    text_sha=digest,
                )
                return
            relation = relation or await self._persona_relation()
            label = str(relation.get("label") or "陪伴")
            evidence = str(relation.get("evidence") or "")
            # 群里别人说的话，不能按"你说的"来评估：
            # 否则群友一句"你是谁啊"，她会理解成你不认得女儿，直接难过。
            from .identity_who import owner_label

            who = str(speaker_note or owner_label()).strip() or owner_label()
            if who != owner_label():
                label = "群友"
                evidence = ""
            from .identity_who import persona_prompt

            off = (understanding_state or {}).get("_disabled", ())
            emotion_only = "understanding" in off
            if emotion_only and not active:
                return
            expression_requirements = ""
            if (
                isinstance(understanding_state, dict)
                and "interaction" not in off
                and understanding_state.get("owner_private") is True
                and getattr(self, "store", None) is not None
            ):
                try:
                    from .speech_pact import unit_for as expression_unit_for

                    preference_unit = expression_unit_for(self.store, occurred_at)
                except (ImportError, OSError, ValueError, sqlite3.Error) as exc:
                    logger.warning(
                        "Understanding expression preferences unavailable: %s",
                        type(exc).__name__,
                    )
                    preference_unit = None
                if preference_unit:
                    expression_requirements = (
                        "\n以下是已核对来源、身份与当前版本的有效表达要求。理解交流和形成自己的说话意图时就遵守实际范围，"
                        "不要先策划违规说法，再交给正文换词。例子、引用讨论和解除限制按原意区别。\n"
                        + str(preference_unit.get("text") or "")
                    )
            voice_context = (understanding_state or {}).get("voice_context")
            voice_mood = await asyncio.to_thread(self._current_dims) if active and (
                voice_context or ((understanding_state or {}).get("route") or {}).get("_choice")
            ) else {}
            from .reply import voice_choice

            closing_instruction = ""
            if isinstance(understanding_state, dict) and understanding_state.get("closing_eligible"):
                from .reply.closing_judge import INSTRUCTION

                closing_instruction = (
                    "另填closing对象。"
                    + INSTRUCTION
                    + 'closing格式为{"action":"silence或reply","reason":"依据当前原话的一句话理由"}。'
                )
            from .expression_lessons import REFERENCES

            reference_catalog = "；".join(
                key + "：" + value["when"] for key, value in REFERENCES.items()
            )
            from . import understanding_route as routing
            route = (understanding_state or {}).get("route")
            identity = routing.card_for(persona_prompt(), route)
            from . import turn_understanding as turn_basis, inner_world
            if route and route.get("_choice"):
                reference_catalog = "reconnect重逢、affection亲近玩笑、listen倾诉、answer求助纠错、stance立场、feelings问内心"
            current_line = (
                f"\n{who}：{text}\n"
                if who != owner_label()
                else f"\n{who}说：{text}\n"
            )
            from .understanding_prompt import assemble
            turn_ref = turn_basis.new_ref() if understanding_state is not None and not emotion_only else ""
            prompt = assemble(
                turn_ref=turn_ref,
                identity=identity, understanding_context=understanding_context,
                expression_requirements=expression_requirements, label=label, evidence=evidence,
                understanding_state=understanding_state, off=off, voice_mood=voice_mood, route=route,
                voice_context=voice_context, closing_instruction=closing_instruction,
                reference_catalog=reference_catalog, active=active, current_line=current_line,
                emotion_only=emotion_only,
            )
            from .judge_usage import measured_chat

            _judge_started = asyncio.get_running_loop().time()
            resp = await measured_chat(
                provider,
                "情绪判断" if emotion_only else "理解与情绪判断" if active else "对话理解",
                prompt=prompt,
                contexts=[],
                system_prompt="只评估情绪，输出 JSON。" if emotion_only else ("理解当前交流和所需事实，再评估对自己的情绪影响。只输出判断JSON。" if active else "理解当前交流与所需事实，只输出紧凑JSON，不生成回复。"),
            )
            if not emotion_only and route and not route.get("sealed"):
                from .judge_usage import _usage_counts
                route["judge_tokens"] = _usage_counts(resp)
                if not route["judge_tokens"]:
                    route["partial_usage"] = True
                route["judge_ms"] = round((asyncio.get_running_loop().time() - _judge_started) * 1000)
            raw = str(getattr(resp, "completion_text", "") or "")
            match = re.search(r"\{.*\}", raw, re.S)
            if not match:
                if route and not route.get("sealed") and not emotion_only:
                    route.update(unverified=True, grounding_error="invalid_json")
                self._obs(
                    "parse",
                    "parse_failed",
                    trace=trace,
                    session_id=session_id,
                    message_id=message_id,
                    detail="no_json_object",
                    text_len=stamp,
                    text_sha=digest,
                    extra={"raw_len": len(raw)},
                )
                if active and initial_affect is self.affect and self._emotion_active():
                    self.immediate_affect.apply(
                        text,
                        event_key=event_key,
                        occurred_at=occurred_at,
                        request_id=request_id,
                        seq=seq,
                    )
                return
            try:
                data = json.loads(match.group(0))
            except json.JSONDecodeError:
                if route and not route.get("sealed") and not emotion_only:
                    route.update(unverified=True, grounding_error="invalid_json")
                raise
            if emotion_only:
                understanding_state = None
                voice_context = None
                route = None
            if not isinstance(data, dict):
                return ""
            if understanding_state is not None:
                turn_basis.reconcile_answer(understanding_state, data)
                grounding = turn_basis.ground(
                    data, text, turn_basis.dialogue_source(understanding_state, understanding_state.get("_recent")),
                    understanding_state.get("last_action"),
                    diagnostics=route if route and not route.get("sealed") else None,
                    expected_ref=turn_ref,
                )
                if not grounding or not isinstance(data.get("understanding"), str) or not data["understanding"].strip():
                    if route and not route.get("sealed"):
                        route["unverified"] = True
                        route.setdefault("grounding_error", "missing_understanding")
                    return ""
                if not route or not route.get("sealed"):
                    understanding_state["evidence"] = grounding
                    if not turn_basis.check_exchange(understanding_state, data, text):
                        if route is not None:
                            route.update(unverified=True, grounding_error="answer_conflict")
                        return ""
            if understanding_state is not None and grounding.get("retrieval_only"):
                # No verified antecedent. Keep only a read-only search for the current text.
                data = dict(understanding=text[:200], recall_query=text[:160], material_focus=["memory"],
                            tools=[], exchange="open", relevance=0)
            if route:
                if route.get("sealed"):
                    understanding_state = None
                    voice_context = None
                else:
                    routing.accept(route, data, digest)
                    inner_world.decide(understanding_state, data)
                    if route["private"] and voice_context:
                        focus = data.get("delivery_focus")
                        if isinstance(focus, str):
                            route["delivery_focus"] = focus[:40]
            if voice_context and isinstance(data, dict):
                understanding_state["voice_decision"] = voice_choice.resolve(voice_context, data, text)
                understanding_state["voice_requested"] = voice_choice.requested_now(data, text)
            meaning = str(data.get("understanding") or "").strip()[:200]
            turn_basis.bind_material(understanding_state, data, text, digest, REFERENCES)
            closing = data.get("closing")
            if (
                closing_instruction
                and isinstance(understanding_state, dict)
                and isinstance(closing, dict)
                and closing.get("action") in ("reply", "silence")
                and isinstance(closing.get("reason"), str)
                and closing["reason"].strip()
            ):
                understanding_state["closing"] = {
                    "action": closing["action"],
                    "reason": closing["reason"].strip()[:120],
                    "text_sha": digest,
                }
            self._obs(
                "parse",
                "accepted",
                trace=trace,
                session_id=session_id,
                message_id=message_id,
                detail="appraisal_ok",
                text_len=stamp,
                text_sha=digest,
                extra={
                    "relevance": data.get("relevance"),
                    "desirability": data.get("desirability"),
                    "certainty": data.get("certainty"),
                    "has_appraisal": bool(str(data.get("appraisal") or "").strip()),
                },
            )
            # Preserve understanding even if emotion was disabled while awaiting the provider.
            if not active or initial_affect is not self.affect or not self._emotion_active():
                return meaning
            # 记下这句话是谁带来的：他 / 群友。面板要能看出来。
            try:
                import re as _re

                _note = str(speaker_note or "")
                if _note.startswith("群友"):
                    data["_speaker"] = "群友"
                    data["_chat_kind"] = "group"
                elif _note.startswith("私聊"):
                    data["_speaker"] = "私聊来人"
                    data["_chat_kind"] = "private"
                else:
                    data["_speaker"] = "他"
                    data["_chat_kind"] = "private"
                _m = _re.search(r"QQ\s*(\d{5,})", _note)
                data["_sender"] = _m.group(1) if _m else ""
            except Exception:
                pass
            affect_result = self.immediate_affect.apply_appraisal(
                data,
                event_key=event_key,
                occurred_at=occurred_at,
                request_id=request_id,
                seq=seq,
                # 留下"因为哪句话"的坐标，事后才回忆得出来。
                sources=[
                    {
                        "platform": "qq",
                        "session_id": str(session_id or ""),
                        "owner_id": _owner_id(),
                        "message_id": str(message_id or ""),
                    }
                ]
                if message_id
                else [],
            )
            if "energy" not in off:
                self._boost_if_interested(affect_result)
            return meaning
        except Exception as exc:
            self._obs(
                "parse",
                "state_write_failed" if meaning else "parse_failed",
                trace=trace,
                session_id=session_id,
                message_id=message_id,
                detail=type(exc).__name__,
                text_len=stamp,
                text_sha=digest,
            )
            if not meaning and active and initial_affect is self.affect and self._emotion_active():
                try:
                    self.immediate_affect.apply(
                        text,
                        event_key=event_key,
                        occurred_at=occurred_at,
                        request_id=request_id,
                        seq=seq,
                    )
                except Exception as fallback_exc:  # noqa: BLE001 - Understanding must survive storage failures.
                    logger.warning(
                        "Affect fallback unavailable: %s", type(fallback_exc).__name__
                    )
            logger.warning(
                f"[novira] affect appraisal failed: {type(exc).__name__}"
            )
            return meaning

    # 说到她心里去的那几种情绪：够强才给她回一点精神。
    _INTEREST_DIMS = ("joy", "desire", "affection")

    def _boost_if_interested(self, result):
        """聊到她感兴趣的东西，回一点精神；平常的话不回。

        依据是这一句评估出来的情绪分量，不是关键词表：真的被说动了才算。
        上限由 energy 自己封着，睡眠段也不会因此满血起床。
        """
        weights = (result or {}).get("weights") or {}
        if not weights:
            return
        try:
            score = max(float(weights.get(k) or 0.0) for k in self._INTEREST_DIMS)
        except (TypeError, ValueError):
            return
        if score < 0.35:
            return
        gain = min(1.5, 0.4 + score * 2.0)
        try:
            import energy as _energy

            _energy.boost(gain)
        except Exception:
            pass

    def _claim_understanding(self, event, source=""):
        """Reserve this turn's one understanding call for one entry only."""
        if event is None:
            return True
        try:
            ids = self._obs_from_event(event)
            key = (str(ids.get("session_id") or ""), str(ids.get("message_id") or ""))
        except Exception:
            key = ("", "")
        if not key[1]:
            key = ("", id(event))
        claims = getattr(self, "_understanding_claims", None)
        if not isinstance(claims, dict):
            claims = {}
            self._understanding_claims = claims
        if key in claims:
            return False
        claims[key] = str(source or "unknown")
        if len(claims) > 512:
            for old_key in list(claims)[:256]:
                claims.pop(old_key, None)
        return True

    def _schedule_affect(
        self,
        text,
        relation=None,
        *,
        trace="",
        session_id="",
        message_id="",
        event_key="",
        occurred_at=None,
        request_id="",
        seq=0,
        speaker_note="",
        understanding_context="",
        understanding_state=None,
        allow_emotion=True,
    ):
        if not str(text or "").strip():
            return
        # 服务端在请求发出前分配持久处理版本；重试复用同一 request_id，
        # 新解释拿到更大的 seq。不能用返回顺序，也不能用来源时间。
        if not seq:
            seq = time.time_ns() // 1000
        task = asyncio.create_task(
            self._appraise_affect(
                text,
                relation,
                trace=trace,
                session_id=session_id,
                message_id=message_id,
                event_key=event_key,
                occurred_at=occurred_at,
                request_id=request_id,
                seq=seq,
                speaker_note=speaker_note,
                understanding_context=understanding_context,
                understanding_state=understanding_state,
                allow_emotion=allow_emotion,
            )
        )
        self._affect_tasks.add(task)
        task.add_done_callback(self._affect_tasks.discard)
        return task

    async def _waiting_line(self, row):
        emotion = str(row.get("emotion") or "worry")
        attempts = int(row.get("attempts") or 1)
        minutes = max(
            1, int((time.time() - float(row.get("sent_at") or time.time())) // 60)
        )
        prompt = (
            f"你之前主动给你发了：{row.get('text') or ''}\n"
            f"现在已经过去 {minutes} 分钟，他还没回。\n"
            f"你的情绪：{emotion}，强度 {float(row.get('intensity') or 0.2):.2f}，这是第 {attempts} 次追问。\n"
            "写一条你现在会发给他的话，1到2句，像这个人本人在说话，自然，不要模板，不要审问，不要编他为什么不回。"
            "不要提AI、系统、通道、语音、记忆。只输出要发的内容。"
        )
        try:
            provider = self.context.get_using_provider()
            if provider is not None:
                resp = await provider.text_chat(
                    prompt=prompt,
                    contexts=[],
                    system_prompt=__import__("identity_who").persona_prompt()
                    + "\n\n"
                    + "按当前角色的人设，正在等你回消息。只输出要发给他的一句话或两句话，不要解释。",
                )
                text = str(getattr(resp, "completion_text", "") or "").strip()
                if text:
                    return text[:200]
        except Exception as exc:
            logger.warning(
                f"[novira] waiting line generation failed: {type(exc).__name__}"
            )
        if emotion == "worry":
            return "你，你还在忙吗？看到回我一下。"
        if emotion == "anxiety":
            return "你一直没回，我有点担心。你没事吧？"
        if emotion == "anger":
            return "你还不回我。我有点生气了，看到跟我说一声。"
        return "算了，你先忙。看到回我一下。"

    async def _reply_shadow_loop(self):
        """Record simulated replies without sending messages."""
        await asyncio.sleep(70)
        while True:
            try:
                await self._reply_shadow_tick()
            except Exception as exc:
                logger.warning(
                    f"[novira] reply shadow failed: {type(exc).__name__}: {exc}"
                )
                _lh.fail("reply_shadow", exc)
            finally:
                _lh.beat("reply_shadow", 60)
            await asyncio.sleep(60)

    async def _reply_shadow_tick(self):
        if not self._module_on("compose") or not self._module_on("memory") or not self._bool("enabled", True):
            return
        try:
            import sys

            _here = os.path.dirname(os.path.abspath(__file__))
            if _here not in sys.path:
                sys.path.insert(0, _here)
            from reply import shadow as reply_shadow
            from reply.config import load_config as load_reply_config
        except Exception as exc:
            logger.warning(f"[novira] reply module unavailable: {exc}")
            return
        config = load_reply_config()
        if not config.get("enabled"):
            return
        session_id = str(config.get("session_id") or "")
        if not session_id:
            return

        turns = reply_shadow.merged_turns(session_id, int(config.get("limit", 10)))
        if not turns:
            return
        last = getattr(self, "_reply_shadow_last", None)
        if last is None:
            last = reply_shadow.get_last_ts()
            self._reply_shadow_last = last
        # 上次之后的新用户消息都补上，一次最多 4 条，避免堆积
        pending = [i for i, t in enumerate(turns) if not t["self"] and t["ts"] > last][
            -4:
        ]
        if not pending:
            return

        provider = self.context.get_using_provider()
        if provider is None:
            return

        db = reply_shadow._ro(reply_shadow.LEGACY_DB)
        try:
            affect = reply_shadow.affect_now()
            mood = reply_shadow.affect_hint(affect)
            for idx in pending:
                context_turns = turns[: idx + 1]
                query = turns[idx]["text"]
                queries = reply_shadow.recent_queries(context_turns, 3)
                memories: list[str] = []
                seen: set[str] = set()
                for q in queries:
                    for word in reply_shadow.keywords(q, 2):
                        try:
                            hits = self.store.search_text(word, limit=3)
                        except Exception:
                            hits = []
                        for h in hits:
                            item = str(h.get("text") or "")
                            if item and item not in seen:
                                seen.add(item)
                                memories.append(item)
                memories = memories[: int(config.get("recall_limit", 6))]

                lookback = reply_shadow.looks_like_probing(
                    context_turns
                ) and reply_shadow.pick_chance(0.35)
                shape = (
                    {"name": "long", "hint": ""}
                    if lookback
                    else reply_shadow.pick_shape()
                )
                recent_texts = [t["text"] for t in turns if t["self"]][-5:]
                messages = reply_shadow.build_prompt(
                    context_turns,
                    memories,
                    lookback=lookback,
                    mood=mood,
                    shape_hint=shape["hint"],
                    openings=reply_shadow.recent_openings(context_turns, 5),
                )
                text = ""
                banned: list[str] = []
                attempts = 0
                for attempts in range(1, 3):
                    try:
                        resp = await provider.text_chat(
                            prompt=messages[-1]["content"],
                            contexts=messages[1:-1],
                            system_prompt=messages[0]["content"],
                        )
                        text = str(getattr(resp, "completion_text", "") or "").strip()
                    except Exception as exc:
                        logger.warning(
                            f"[novira] reply shadow generate failed: {type(exc).__name__}"
                        )
                        text = ""
                        break
                    if not text:
                        break
                    banned = reply_shadow.banned_hits(text)
                    if banned:
                        messages[-1]["content"] += (
                            "\n\n刚才那句用了这些套话，换一种说法，不要再用："
                            + "、".join(banned)
                        )
                        continue
                    if reply_shadow.too_similar(text, recent_texts):
                        banned = ["和最近说过的话太像"]
                        messages[-1]["content"] += (
                            "\n\n刚才那句和你最近说的太像了，换个说法。"
                        )
                        continue
                    break
                if not text:
                    continue

                actual: list[str] = []
                try:
                    row = db.execute(
                        "SELECT plan_json FROM decision_log WHERE session_id=? "
                        "AND ts>=? ORDER BY ts ASC LIMIT 1",
                        (session_id, turns[idx]["ts"]),
                    ).fetchone()
                    if row:
                        actual = [
                            str(b).strip()
                            for b in (json.loads(row[0] or "{}").get("bubbles") or [])
                            if str(b).strip()
                        ]
                except Exception:
                    actual = []

                entry = {
                    "at": int(time.time()),
                    "iso": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "session_id": session_id,
                    "query": query[:120],
                    "memories": memories,
                    "shadow": text,
                    "lookback": lookback,
                    "shape": shape["name"],
                    "banned": banned,
                    "attempts": attempts,
                    "behavior": reply_shadow.behavior_hits(text),
                    "mood": mood,
                    "primary_emotion": affect.get("primary_emotion"),
                    "segments": reply_shadow.plan(
                        text, input_chars=len(query), max_bubbles=3
                    ),
                    "legacy": actual,
                }
                path = reply_shadow.LOG
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                self._reply_shadow_last = turns[idx]["ts"]
                reply_shadow.set_last_ts(self._reply_shadow_last)
                logger.info(f"[novira] reply shadow recorded: {text[:40]}")
        finally:
            db.close()

    async def _diary_loop(self):
        """Write the optional nightly diary inside the plugin itself."""
        from zoneinfo import ZoneInfo

        while True:
            try:
                from . import diary_auto

                cfg = await asyncio.to_thread(diary_auto.load_config)
                if self._bool("enabled", True) and self._module_on("diary") and cfg.get("enabled", True) is True:
                    now = datetime.datetime.now(ZoneInfo("Asia/Shanghai"))
                    target = diary_auto.scheduled_time(cfg)
                    if now.time() >= target:
                        day = now.date().isoformat()
                        if getattr(self, "_diary_last_day", "") != day:
                            self._diary_last_day = day
                            result = await asyncio.to_thread(
                                diary_auto.run_for_day, now.date(), now=now
                            )
                            outcome = (result or {}).get("status")
                            _coord.log("diary", {"complete": "done", "failed": "failed"}.get(outcome, "skipped"))
                            logger.info(
                                "[novira] diary auto: %s",
                                (result or {}).get("status", "done"),
                            )
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "[novira] diary loop failed: %s", type(exc).__name__
                )
                await asyncio.sleep(60)

    async def _proactive_loop(self):
        """Run periodic contact decisions using the active delivery settings."""
        _coord.heartbeat(self)
        await asyncio.sleep(45)
        while True:
            try:
                await self._proactive_tick()
            except Exception as exc:
                logger.warning(
                    f"[novira] proactive tick failed: {type(exc).__name__}: {exc}"
                )
                _lh.fail("proactive", exc)
            finally:
                _lh.beat("proactive", 60)
            from proactive.config import load_live_config

            await asyncio.sleep(
                max(30, int(load_live_config().get("tick_seconds", 60)))
            )

    def _owner_private_umo(self, event) -> str:
        try:
            owner = str(self.config.get("owner_id") or _owner_id())
            if not owner or str(event.get_sender_id() or "") != owner:
                return ""
            if event.is_private_chat():
                return str(event.unified_msg_origin or "")
            import paths as _p

            data = json.loads((_p.PLUGIN_DATA_DIR / "last_umo.json").read_text(encoding="utf-8"))
            if time.time() - float(data.get("at") or 0) > 3 * 86400:
                return ""
            umo = str(data.get("umo") or "")
            if ":FriendMessage:" not in umo or not umo.endswith(":" + owner):
                return ""
            return umo
        except (OSError, ValueError, TypeError, AttributeError):
            return ""

    def _followup_target(self, event, target: str):
        """Resolve the destination UMO; one tool serves both directions."""
        try:
            owner = str(self.config.get("owner_id") or _owner_id())
            if not owner or str(event.get_sender_id() or "") != owner:
                return "", ""
            raw = str(target or "").strip()
            if raw in ("", "owner", "主人", "私聊", "private"):
                if event.is_private_chat():
                    return "", "private"
                return self._owner_private_umo(event), "private"
            found = re.fullmatch(r"([0-9]{5,})", raw)
            if not found:
                return "", ""
            gid = found.group(1)
            try:
                from reply.config import load_config as _load_reply_config

                groups = _load_reply_config(strict=True).get("group_allow", [])
                if not isinstance(groups, list):
                    return "", ""
                allow = {str(x) for x in groups}
                if allow and gid not in allow:
                    return "", ""
            except Exception:
                return "", ""
            if not event.is_private_chat() and str(event.get_group_id() or "") == gid:
                return str(event.unified_msg_origin or ""), "group"
            prefix = str(event.unified_msg_origin or "").rsplit(":", 2)[0]
            if not prefix:
                return "", ""
            return f"{prefix}:GroupMessage:{gid}", "group"
        except Exception:
            return "", ""

    def _followup_policy(self, event):
        """Core gates before a private follow-up action may be scheduled."""
        try:
            import busy_state

            if busy_state.is_busy():
                return False, "他现在忙，先不承诺去私聊。"
        except Exception:
            pass
        try:
            import contact_context

            owner = str(self.config.get("owner_id") or _owner_id())
            if contact_context.mode_of(owner, time.time()) == "quiet":
                return False, "他现在需要安静，先不承诺去私聊。"
        except Exception:
            pass
        try:
            import sleep_cycle

            if _co.sleep_enabled(_sharing.resolve(self)) and sleep_cycle._now_mode(time.time()) == "asleep":
                return False, "现在正在睡，先不承诺去私聊。"
        except Exception:
            pass
        if _co.uses(_sharing.resolve(self), "energy"):
            try:
                from energy import model as _energy

                value = float(_energy.read(time.time()).get("value") or 0.0)
                minimum = float(self.config.get("followup_min_energy", 20) or 20)
                if value < minimum:
                    return False, "精力不够，先不承诺去私聊。"
            except Exception:
                pass
        return True, ""

    async def schedule_followup(self, event, target: str = "", opening: str = "") -> str:
        """排程一次真实跟进：群里转私聊，或私聊里转去某个群。

        Args:
            target(string): 留空/owner 为主人私聊；填群号发到那个群。
            opening(string): 本次要发的第一句，由当前理解和关系决定。
        """
        from . import coexistence as _co, sharing as _sharing
        if not _co.uses(_sharing.for_event(self, event), _co.TOOLS["schedule_followup"]):
            return ""
        try:
            owner = str(self.config.get("owner_id") or _owner_id())
            if not owner or str(event.get_sender_id() or "") != owner:
                return "只对本人排程。"
            if not self._bool("followup_enabled", True):
                return "跟进已关闭，不要承诺。"
            raw_target = str(target or "").strip()
            if event.is_private_chat() and raw_target in ("", "owner", "主人", "私聊", "private"):
                return "在私聊里要发群消息，请指定群号；私聊转私聊不需要排程。"
            umo, kind = self._followup_target(event, raw_target)
            if not umo:
                return "没有找到对应的会话或群，不要承诺。"
            allowed, reason = self._followup_policy(event)
            if not allowed:
                return reason
            text = str(opening or "").strip()
            if not text or len(text) > 300:
                return "还没想好第一句，先别排程，也别承诺。"
            from . import followup as _fu

            delay = max(0.0, min(60.0, float(self.config.get("followup_delay_seconds", 3) or 3)))
            item = _fu.enqueue(
                umo,
                text,
                source=str(getattr(event, "message_str", "") or "")[:160],
                at=time.time() + delay,
            )
            event._novira_followup_queued = str(item.get("id") or "")
            _coord.log("transfer", "scheduled")
            logger.info("[xiaop_memory] 核心排程跟进(%s)：%s", kind, text[:40])
            if kind == "group":
                return (
                    "已排程群消息跟进，等待发送。不能说已经发出。第一句：%s"
                    % text[:80]
                )
            return "已排程私聊跟进，等待发送。不能说已经发出，不在群里转述私聊内容。"
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[xiaop_memory] schedule_followup failed: %s",
                type(exc).__name__,
            )
            return "排程失败，先不要承诺。"

    async def _followup_loop(self):
        await asyncio.sleep(3)
        while True:
            try:
                if self._bool("enabled", True) and self._module_on("proactive") and self._bool("followup_enabled", True):
                    from . import followup as _fu

                    for item in _fu.due(time.time()):
                        ok = False
                        try:
                            ok = bool(
                                await self.context.send_message(
                                    str(item.get("umo") or ""),
                                    MessageChain().message(str(item.get("text") or "")),
                                )
                            )
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "[xiaop_memory] private followup send failed: %s",
                                type(exc).__name__,
                            )
                        _coord.log("transfer", "accepted" if ok else "unconfirmed")
                        _fu.finish(
                            str(item.get("id") or ""),
                            ok,
                            max_retries=int(self.config.get("followup_max_retries", 3) or 3),
                        )
                        if ok:
                            try:
                                owner = str(self.config.get("owner_id") or _owner_id())
                                if self.history is not None and self._module_on("history"):
                                    self.history.append(
                                        owner,
                                        "assistant",
                                        str(item.get("text") or ""),
                                        time.time(),
                                        {"proactive": True, "umo": str(item.get("umo") or "")},
                                    )
                                    self.history.save()
                            except Exception:
                                pass
                            logger.info(
                                "[xiaop_memory] private followup delivered: %s",
                                str(item.get("text") or "")[:40],
                            )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[xiaop_memory] private followup loop failed: %s",
                    type(exc).__name__,
                )
            await asyncio.sleep(3)

    async def _touch_used_memories(self, reply_text: str) -> None:
        """她这句真的用到了哪几条记忆：用到的才算想起，才涨权重。"""
        ids = [int(x) for x in (getattr(self, "_pending_hit_ids", None) or [])]
        self._pending_hit_ids = []
        if not ids or not str(reply_text or "").strip():
            return
        try:
            placeholders = ",".join("?" for _ in ids)
            con = self.store._conn()
            try:
                con.row_factory = sqlite3.Row
                rows = con.execute(
                    "SELECT id, substr(text,1,60) t FROM memories WHERE id IN (%s)"
                    % placeholders,
                    ids,
                ).fetchall()
            finally:
                con.close()
            if not rows:
                return
            listing = "\n".join(
                "%s. #%s %s" % (i + 1, r["id"], r["t"]) for i, r in enumerate(rows)
            )
            prompt = (
                "下面是这轮可能用到的记忆，和她刚才回的那句话。\n"
                "判断：她这句话里哪些记忆真的被用到了（提到、顺着说、或明显照它回的）？"
                "只是摆在那儿没用到的不要算。\n\n"
                "记忆：\n" + listing + "\n\n她刚才说：" + str(reply_text)[:300] + "\n\n"
                '只输出 JSON：{"used": [记忆编号, ...]}，没用到就给空数组。'
            )
            provider = self.context.get_using_provider()
            if provider is None:
                return
            try:
                import judge_usage as _ju3

                _ju3.record("记忆核对", len(prompt) + 120)
            except Exception:
                pass
            resp = await provider.text_chat(
                prompt=prompt,
                contexts=[],
                system_prompt=(_pc_header() + "你只判断有没有用到，只输出紧凑 JSON。"),
            )
            raw = str(getattr(resp, "completion_text", "") or "")
            match = re.search(r"\{.*\}", raw, re.S)
            if not match:
                return
            used = json.loads(match.group(0)).get("used") or []
            valid = {int(r["id"]) for r in rows}
            picked = sorted(
                {int(x) for x in used if str(x).isdigit() and int(x) in valid}
            )
            if picked:
                self.store.touch(picked)
                logger.info("[novira] 这轮真用到的记忆：%s" % picked)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[novira] touch used failed: {type(exc).__name__}")

    async def _rule_has_opportunity(
        self, rule: dict, user_text: str, reply_text: str
    ) -> bool:
        """这一轮有没有真出现这条规则说的场合。没有就不该算"适用"。"""
        try:
            payload = rule.get("payload") or {}
            applies = str(payload.get("applies_when") or "").strip()
            if not applies:
                return False
            provider = self.context.get_using_provider()
            if provider is None:
                return False
            prompt = (
                "规则适用的场合：%s\n\n"
                "这一轮：\n他说：%s\n她答：%s\n\n"
                "问：这一轮里，有没有真的出现上面那个场合？"
                "只是泛泛聊天、没碰到这个场合，就不算。\n"
                '只输出 JSON：{"applies": true/false}'
            ) % (applies[:120], str(user_text or "")[:200], str(reply_text or "")[:300])
            try:
                import judge_usage as _ju

                _ju.record("规则适用", len(prompt) + 80)
            except Exception:
                pass
            resp = await provider.text_chat(
                prompt=prompt,
                contexts=[],
                system_prompt=(
                    _pc_header() + "你只判断这一轮有没有碰到这个场合，只输出紧凑 JSON。"
                ),
            )
            raw = str(getattr(resp, "completion_text", "") or "")
            match = re.search(r"\{.*\}", raw, re.S)
            if not match:
                return False
            return bool(json.loads(match.group(0)).get("applies"))
        except Exception:
            return False

    def _resolve_user_waiting(self, event, raw_text: str) -> None:
        """A user reply ends the wait immediately, before a follow-up can fire."""
        try:
            if not event.is_private_chat():
                return
            scope = f"owner:{event.get_sender_id()}"
            if any(
                word in str(raw_text or "")
                for word in (
                    "晚安",
                    "睡了",
                    "去睡",
                    "睡觉",
                    "先睡",
                    "困了",
                    "关灯",
                )
            ):
                self.waiting.pause(scope)
            else:
                self.waiting.resolve(scope, str(raw_text or ""))
        except (AttributeError, TypeError, ValueError):
            pass

    def _note_own_line(self, umo: str, text: str, context=None, *, greeting=None) -> None:
        """她主动说出去的话（醒来/睡前那两句）也写进自己的历史。

        不写的话，她只存在于你的聊天窗里：你问她"你刚醒来说了啥"，她答不上来。
        """
        if not self._module_on("history"):
            return
        try:
            sender = str(umo).rsplit(":", 1)[-1]
            is_group = "group" in str(umo).lower()
            key = ("group:" + sender) if is_group else sender
            hist = getattr(self, "history", None)
            if hist is None:
                from reply.history import History as _H

                hist = _H()
                hist.load()
            # 同一句在 3 分钟内不重复写（以前 18:18 那条写了两遍）
            try:
                recent = hist.turns(key, 1)
                if (
                    recent
                    and str(recent[0].get("role")) == "assistant"
                    and str(recent[0].get("text") or "") == str(text)
                    and abs(time.time() - float(recent[0].get("at") or 0)) < 180
                ):
                    logger.info("[novira] 同一句刚写过，跳过: key=%s" % key)
                    return
            except Exception:
                pass
            # 给她自己的话也造一条凭证：以后抽取引用"她说过什么"才验得到
            import hashlib as _hl
            import time as _t2

            _at = _t2.time()
            if greeting and not context:
                context = {"source": greeting}
            _sha = _hl.sha256(str(text).encode("utf-8")).hexdigest()
            _cred = "self:%d:%s" % (int(_at * 1000), _sha[:10])
            hist.append(
                key,
                "assistant",
                str(text),
                _at,
                meta={
                    "message_id": _cred,
                    "platform": "qq",
                    "occurred_at": _t2.strftime(
                        "%Y-%m-%dT%H:%M:%S", _t2.localtime(_at)
                    ),
                    "session_kind": "group" if is_group else "private",
                    "umo": str(umo), "proactive": True,
                    **({"greeting": greeting} if greeting else {}),
                    **({"proactive_context": context} if context else {}),
                },
            )
            hist.save()
            try:
                from .store import archive as _ar

                _ar.record(
                    self.store,
                    key,
                    "assistant",
                    str(text),
                    _at,
                    kind="group" if is_group else "private",
                    meta={
                        "message_id": _cred,
                        "platform": "qq",
                        **({"greeting": greeting} if greeting else {}),
                        **({"proactive_context": context} if context else {}),
                    },
                )
            except Exception:
                pass
            try:
                # 用她自己的身份登记：owner 是她，消息 id 是刚才造的 self: 凭证
                from . import source_ledger as _sl
                from .identity_who import bot_id

                _bot_id = bot_id()
                _ledger = _sl.SourceLedger(
                    str(getattr(self.store, "db_path", "") or "")
                )
                _ledger.ensure(
                    {
                        "user_sender_id": _bot_id,
                        "session_id": key,
                        "user_msg_id": _cred,
                        "user": str(text),
                        "captured_at": _t2.strftime(
                            "%Y-%m-%dT%H:%M:%S", _t2.localtime(_at)
                        ),
                        "occurred_at": _t2.strftime(
                            "%Y-%m-%dT%H:%M:%S", _t2.localtime(_at)
                        ),
                        "session_kind": "group" if is_group else "private",
                    },
                    platform="qq",
                    receive_id=str(sender),
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "[novira] 她的话登记来源失败: %s" % type(exc).__name__
                )
            logger.info("[novira] 她自己的话已进历史并留凭证: key=%s" % key)
        except Exception as exc:
            logger.warning(
                "[novira] own line history failed: %s: %s"
                % (type(exc).__name__, exc)
            )

    async def _judge_card_loop(self):
        """Regenerate changed personas and retry after provider setup without a restart."""
        from .reply import persona_choice, understanding_profile

        last_attempt = 0.0
        last_version = ""
        handled_request = ""
        attempted_request = ""
        while True:
            try:
                if self._bool("enabled", True):
                    from . import novira_health
                    novira_health.recover_tasks(self)
                    body = persona_choice.load_profile(force=True).strip()
                    version = understanding_profile._fingerprint(body)
                    request_path = (
                        _paths_mod.PLUGIN_DATA_DIR / "understanding_request.json"
                    )
                    try:
                        request = json.loads(request_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        request = {}
                    nonce = (
                        str(request.get("nonce") or "")
                        if request.get("fingerprint") == version
                        else ""
                    )
                    needed = self._module_on("understanding") and body and (
                        not understanding_profile.cached(body)
                        or (nonce and nonce != handled_request)
                    )
                    if needed and (
                        version != last_version
                        or time.time() - last_attempt >= 60
                        or (nonce and nonce != attempted_request)
                    ):
                        provider = self.context.get_using_provider()
                        if provider is not None:
                            last_attempt = time.time()
                            attempted_request = nonce
                            last_version = version
                            card = await understanding_profile.build(body, provider)
                            if card:
                                handled_request = nonce
                    if self._module_on("interaction"):
                        from . import speech_pact

                        await speech_pact.prepare(
                            self.store, self.context.get_using_provider()
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Persona card refresh failed: %s", type(exc).__name__)
            await asyncio.sleep(10)

    async def _build_judge_card_later(self) -> None:
        """等模型可用，再把她的判定卡生成出来（人设变了会重建）。"""
        from .reply import understanding_profile as _up

        for attempt in range(8):
            await asyncio.sleep(15 if attempt == 0 else 20)
            try:
                provider = self.context.get_using_provider()
            except Exception:
                provider = None
            if provider is None:
                continue
            try:
                from .reply import persona_choice as _pc

                text = _pc.load_profile(force=True)
                if not text:
                    continue
                card = _up.cached(text)
                if card:
                    logger.info("[novira] 判定卡命中缓存（%d 字）" % len(card))
                    return
                card = await _up.build(text, provider)
                if card:
                    logger.info("[novira] 判定卡已生成（%d 字）" % len(card))
                    return
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[novira] 判定卡生成失败: {type(exc).__name__}")
        logger.warning("[novira] 判定卡一直没生成出来，判断先用性子那段")

    async def _sleep_greeting_tick(self, config) -> bool:
        """醒来说一句、睡前说一句。每天各一次。真发出去了才记账。"""
        try:
            from . import sleep_cycle as _sl
        except Exception:
            return False
        db = str(getattr(self.store, "db_path", "") or "")
        now = time.time()
        umo = ""
        try:
            import paths as _p

            path = os.path.join(str(_p.PLUGIN_DATA_DIR), "last_umo.json")
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if now - float(data.get("at") or 0) < 86400 * 3:
                umo = str(data.get("umo") or "")
        except (OSError, ValueError, TypeError):
            umo = ""
        if not umo:
            return False

        owner = str(self.config.get("owner_id") or _owner_id())
        if not owner or ":FriendMessage:" not in umo or umo.rsplit(":", 1)[-1] != owner:
            return False
        state = _coord.wake(db, owner, now, self._last_owner_input())
        if state == "ready":
            if not self._contact_allowed("wake"):
                return False
            if now - getattr(self, "_wake_asked_at", 0) < 1800:
                return False
            self._wake_asked_at = now
            text = await self._sleep_greeting_line("wake", now)
            if not text:
                _coord.log("wake", "failed", "empty")
                return False
            if "不说了" in text[:6]:
                if self._contact_allowed("wake", now):
                    _sl._add(db, time.time(), "wake_declined")
                    _coord.log("wake", "skipped", "declined")
                return False
            ok = False
            try:
                ok = bool(
                    await self._deliver_contact(umo, MessageChain().message(text), "wake", now)
                )
            except Exception as exc:
                logger.warning(
                    f"[novira] wake greeting send failed: {type(exc).__name__}"
                )
            if ok:
                _sl.mark_greeting(db, time.time(), _sl.WAKE_MSG)
                self._note_own_line(umo, text, greeting="wake")
                logger.info(f"[novira] 醒来那句发了：{text}")
            return bool(ok)

        # 「睡前那句」也不受静音限制。
        # 静音是"别再追问他"，不是"她睡下也不许说一声"——
        # 2026-11-22 就是被这条挡掉的：他问「你啥时候睡了」被误判成告别，
        # 静音到 13:29，结果她 06:00 睡下时一句没说。
        if _sl.settings().get(
            "sleep_greeting_enabled", True
        ) and _sl.want_sleep_greeting(db, now):
            if not self._contact_allowed("sleep"):
                return False
            if now - getattr(self, "_sleep_declined_at", 0) < 1800:
                return False
            text = await self._sleep_greeting_line("sleep", now)
            if text and _sl.ungrounded_time_promise(text):
                self._sleep_declined_at = now
                _coord.log("sleep", "skipped", "unverified_time")
                return False
            if not text or "不说了" in text[:6]:
                _coord.log("sleep", "skipped" if text else "failed", "declined" if text else "empty")
                return False
            ok = False
            try:
                ok = bool(
                    await self._deliver_contact(umo, MessageChain().message(text), "sleep", now)
                )
            except Exception as exc:
                logger.warning(
                    f"[novira] sleep greeting send failed: {type(exc).__name__}"
                )
            if ok:
                _sl.mark_greeting(db, time.time(), _sl.SLEEP_MSG)
                self._note_own_line(umo, text, greeting="sleep")
                logger.info(f"[novira] 睡前那句发了：{text}")
            return bool(ok)

        return False

    def _last_owner_input(self):
        owner=str(self.config.get("owner_id") or _owner_id())
        last=float(getattr(self,"_incoming_at",0))
        try:
            from contextlib import closing
            with closing(sqlite3.connect(pathlib.Path(self.store.db_path).resolve().as_uri()+"?mode=ro",uri=True)) as db:
                row=db.execute("SELECT MAX(at) FROM chat_archive WHERE session_id=? AND session_kind IN ('private','') AND role='user'",(owner,)).fetchone()
                last=max(last,float(row[0] or 0))
        except (sqlite3.Error,TypeError,ValueError):
            pass
        if getattr(self,"history",None):
            for row in self.history.turns(owner,40) or []:
                if row.get("role")=="user" and not row.get("self"):
                    last=max(last,float(row.get("at") or 0))
        return last

    def _human_gap_seconds(self, now: float) -> float:
        latest=self._last_owner_input()
        return max(0.0,now-latest) if latest else 0.0

    def _contact_allowed(self, reason, started=None):
        owner = str(self.config.get("owner_id") or _owner_id())
        block = _coord.contact_block(self, owner, reason, time.time(), started)
        if block:
            _coord.log(reason, "deferred", block)
        return not block

    async def _deliver_contact(self,umo,chain,reason,started, *, expected_owner=None):
        from . import contact_context
        lock=getattr(self,"_contact_lock",None)
        if lock is None:
            lock=self._contact_lock=asyncio.Lock()
        async with lock:
            owner=str(self.config.get("owner_id") or _owner_id())
            if not self._bool("enabled",True) or not _co.uses(_sharing.resolve(self),"proactive"):
                return False
            if expected_owner is not None and owner != expected_owner:
                return False
            if reason in ("reminder","sleep","wake","miss","poke") and (
                not owner or str(umo).rsplit(":",1)[-1]!=owner or ":GroupMessage:" in str(umo)
            ):
                return False
            from proactive.config import load_live_config
            live = load_live_config()
            if not live.get("enabled") or not live.get("send_enabled"):
                _coord.log(reason, "deferred", "changed")
                return False
            if reason=="reminder":
                import busy_state
                if (getattr(self, "_contact_pending", 0)
                        or not isinstance(started, dict)
                        or started.get("owner", owner) != owner
                        or busy_state.due_call() != started):
                    return False
            elif not self._contact_allowed(reason,started):
                return False
            if reason == "miss":
                import busy_state
                if not busy_state.is_busy():
                    return False
            try:
                accepted = await self.context.send_message(umo, chain)
            except Exception:
                _coord.log(reason, "failed", "transport")
                raise
            _coord.log(reason, "accepted" if accepted else "unconfirmed")
            if accepted:
                try:
                    contact_context.marked(owner,reason,time.time())
                except OSError:
                    logger.warning("Unable to save contact receipt")
            return accepted

    async def _remember_sleep_event(self, kind: str, at: float) -> None:
        """Record the observed transition without guessing what caused it."""
        _coord.log("rest" if kind == "sleep" else "rise", "done", now=at)
        if not _co.uses(_sharing.resolve(self), "record"):
            return
        try:
            stamp = time.strftime("%m-%d %H:%M", time.localtime(at))
            from . import identity_who
            name = identity_who.self_name() or "她"
            if kind not in ("wake", "sleep"):
                return
            text = f"{name} {stamp} " + ("醒了。" if kind == "wake" else "睡下了。")
            await asyncio.to_thread(
                self.store.add,
                text,
                category="事件",
                importance=0.55,
                source="sleep",
                # 作息记忆不许被去重合并：合了日期就混，她一问就答错
                protected=1,
                eval_result={
                    "retention": "fast",
                    "window_days": 3,
                    "state": "active",
                    "source_type": "explicit",
                    "confidence": 0.9,
                    "evidence": "sleep_log",
                    "wake_cues": ["几点睡", "睡了多久", "醒了"],
                    "direction": {},
                    "relation_type": "none",
                },
            )
            logger.info("[novira] 记下她自己的作息：%s" % text[:30])
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[novira] sleep memory failed: {type(exc).__name__}")

    async def _should_speak_while_missing(self) -> bool:
        """他让安静，她却想说话：把现场交给她，让她自己决定发不发。"""
        try:
            provider = self.context.get_using_provider()
            if provider is None:
                return False
            now = time.time()
            gap = self._human_gap_seconds(now) / 60.0

            last_line = ""
            try:
                hist = getattr(self, "history", None)
                if hist is not None:
                    rows = (
                        hist.turns(str(self.config.get("owner_id") or _owner_id()), 4)
                        or []
                    )
                    said = [r for r in rows if str(r.get("role") or "") == "user"]
                    if said:
                        last_line = str(said[-1].get("text") or "")[:60]
            except Exception:
                last_line = ""

            energy_txt = "不知道"
            if self._module_on("energy"):
                try:
                    from energy import model as _energy

                    val = float(_energy.read(now).get("value") or 0.0)
                    energy_txt = "%d/100（%s）" % (int(val), _energy.state_mode(val, now))
                except Exception:
                    energy_txt = "不知道"

            muted_txt = ""
            try:
                from proactive.state import live_state

                owner = str(self.config.get("owner_id") or _owner_id())
                muted = int(live_state().sessions.get(owner, {}).get("muted_until") or 0)
                if muted > now:
                    muted_txt = "他那边现在设了静音，到 %s" % time.strftime(
                        "%H:%M", time.localtime(muted)
                    )
            except Exception:
                muted_txt = ""

            last_miss = ""
            try:
                import paths as _p

                marker = _p.PLUGIN_DATA_DIR / "miss_sent.json"
                at = float(
                    json.loads(marker.read_text(encoding="utf-8")).get("at") or 0
                )
                if at:
                    last_miss = "你上一次没忍住是 %.0f 分钟前" % ((now - at) / 60)
            except Exception:
                last_miss = ""

            miss_txt = ""
            if self._emotion_active():
                try:
                    _db = self.store._conn()
                    try:
                        _db.row_factory = sqlite3.Row
                        _row = _db.execute(
                            "SELECT desire, affection FROM affect_current WHERE scope_key=? LIMIT 1",
                            (self.affect.scope(self.experiences.identity()),),
                        ).fetchone()
                    finally:
                        _db.close()
                    if _row:
                        _d = float(_row["desire"] or 0)
                        _a = float(_row["affection"] or 0)

                        def _lvl(v):
                            if v >= 0.9:
                                return "满到快溢出来了"
                            if v >= 0.75:
                                return "很强"
                            if v >= 0.5:
                                return "有点上来了"
                            return "还不算强"

                        miss_txt = "- 你现在的想他程度：想念%s，亲近%s" % (
                            _lvl(_d),
                            _lvl(_a),
                        )
                except Exception:
                    miss_txt = ""

            persona_txt = ""
            try:
                from reply.persona_choice import system_prompt as _sp

                persona_txt = str(_sp() or "")[:600]
            except Exception:
                persona_txt = ""

            stamp = time.strftime("%H:%M", time.localtime(now))
            prompt = (
                ("你是这个人（照下面的人设来想）：\n%s\n\n" % persona_txt)
                if persona_txt
                else ""
            ) + (
                "现在是 %s。\n"
                "他刚才说过要忙/要安静，你答应了不打扰。\n"
                "可你心里正想着他。\n\n"
                "现场：\n"
                "- 他上次说话：%.0f 分钟前\n"
                "- 他最后说的是：%s\n"
                "- 你自己的精力：%s\n"
                "%s\n%s\n%s\n\n"
                "你自己拿主意：想他的程度，够不够让你发这一句？"
                "他是不是真睡了？这话像不像在催他？\n"
                '只输出 JSON：{"speak": true/false, "why": "十个字以内"}'
            ) % (
                stamp,
                gap,
                last_line or "（不知道）",
                energy_txt,
                ("- " + muted_txt) if muted_txt else "",
                ("- " + last_miss) if last_miss else "",
                miss_txt if miss_txt else "- 你现在的想他程度：（说不清）",
            )
            try:
                import judge_usage as _ju2

                _ju2.record("破例判断", len(prompt) + 120)
            except Exception:
                pass
            resp = await provider.text_chat(
                prompt=prompt,
                contexts=[],
                system_prompt="你以角色的身份决定要不要发这句话，只输出紧凑 JSON。",
            )
            raw = str(getattr(resp, "completion_text", "") or "")
            match = re.search(r"\{.*\}", raw, re.S)
            if not match:
                return False
            data = json.loads(match.group(0))
            if data.get("speak"):
                logger.info(
                    "[novira] 她想说话，自己判了可以：%s"
                    % str(data.get("why") or "")[:20]
                )
                return True
            return False
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[novira] miss judge failed: {type(exc).__name__}")
            return False

    async def _proactive_send_when_miss(self, started) -> bool:
        """他在忙，但她这会儿实在想说话：只破一次例，两小时内不再破。"""
        try:
            import paths as _p
            import busy_state
            if not busy_state.is_busy() or not self._contact_allowed("miss", started):
                return False

            marker = _p.PLUGIN_DATA_DIR / "miss_sent.json"
            now = time.time()
            try:
                last = float(
                    json.loads(marker.read_text(encoding="utf-8")).get("at") or 0
                )
            except (OSError, ValueError):
                last = 0.0
            if now - last < 10 * 60:
                return False

            umo = ""
            try:
                with open(
                    os.path.join(str(_p.PLUGIN_DATA_DIR), "last_umo.json"),
                    encoding="utf-8",
                ) as fh:
                    _last = json.load(fh)
                if now - float(_last.get("at") or 0) < 86400 * 3:
                    umo = str(_last.get("umo") or "")
            except (OSError, ValueError, TypeError):
                umo = ""
            if not umo:
                return False

            provider = self.context.get_using_provider()
            if provider is None:
                return False
            persona = ""
            try:
                from reply.persona_choice import system_prompt as _sp

                persona = str(_sp() or "").strip()
            except Exception:
                persona = ""
            from . import contact_context
            owner = str(self.config.get("owner_id") or _owner_id())
            latest = self.history.turns(owner, 5) if self.history else []
            prompt = (
                contact_context.describe(owner, now) + "\n"
                + "最近私聊，仅作理解依据：" + json.dumps([
                    (r.get("role"), str(r.get("text") or "")[:140]) for r in latest or []
                ], ensure_ascii=False) + "\n"
                + "他这会儿在忙，说好了不打扰他。"
                "可你心里正想着他，忍不住想说一句。\n"
                "写一句发给他的话，一句话，20 字以内。"
                "不要解释，不要加引号，只输出这句话。"
            )
            resp = await provider.text_chat(
                prompt=prompt,
                contexts=[],
                system_prompt=persona or "用你平时说话的方式。",
            )
            line = str(getattr(resp, "completion_text", "") or "").strip()
            line = line.strip("“”\"'` \n").splitlines()[0].strip() if line else ""
            if not line:
                return False
            ok = bool(
                await self._deliver_contact(umo, MessageChain().message(line[:60]), "miss", started)
            )
            if ok:
                try:
                    marker.write_text(json.dumps({"at": now}), encoding="utf-8")
                except OSError:
                    pass
                self._note_own_line(umo, line[:60], context={"source": "miss"})
                logger.info("[novira] 她太想他，破例说了一句：%s" % line[:30])
            return ok
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[novira] miss send failed: {type(exc).__name__}")
            return False

    async def _busy_call_tick(self) -> bool:
        """他说到点叫他，现在到点了：她主动开口。"""
        try:
            import busy_state as _busy

            due = _busy.due_call()
            if not due:
                return False
            umo = ""
            try:
                import paths as _p

                with open(
                    os.path.join(str(_p.PLUGIN_DATA_DIR), "last_umo.json"),
                    encoding="utf-8",
                ) as fh:
                    _last = json.load(fh)
                if time.time() - float(_last.get("at") or 0) < 86400 * 3:
                    umo = str(_last.get("umo") or "")
            except (OSError, ValueError, TypeError):
                umo = ""
            if not umo:
                return False
            provider = self.context.get_using_provider()
            if provider is None:
                return False
            persona = ""
            try:
                from reply.persona_choice import system_prompt as _sp

                persona = str(_sp() or "").strip()
            except Exception:
                persona = ""
            if due.get("owner") and due["owner"]!=str(self.config.get("owner_id") or _owner_id()):
                return False
            reason = str(due.get("call_reason",due.get("reason")) or "").strip()
            tag = ("（%s）" % reason) if reason else ""
            prompt = (
                "对方明确请你到点提醒%s，现在时间到了。按实际约定提醒，不推测他之前在忙或睡觉。\n"
                "写一句叫他出来的话，一句话，25 字以内。"
                "不用报时，不要解释，不要加引号，只输出这句话。"
            ) % tag
            resp = await provider.text_chat(
                prompt=prompt,
                contexts=[],
                system_prompt=persona or "用你平时说话的方式。",
            )
            line = str(getattr(resp, "completion_text", "") or "").strip()
            line = line.strip("“”\"'` \n").splitlines()[0].strip() if line else ""
            if not line:
                return False
            ok = bool(
                await self._deliver_contact(umo, MessageChain().message(line[:80]), "reminder", due)
            )
            if ok:
                if _busy.due_call() == due:
                    _busy.mark_called()
                self._note_own_line(umo, line[:80], context={"source": "reminder"})
                logger.info("[novira] 到点叫他：%s" % line[:30])
            return ok
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[novira] busy call failed: {type(exc).__name__}")
            return False

    async def _poke_tick(self, config) -> bool:
        """他很久没动静，她想知道他醒没醒——由她自己决定要不要问。

        以前这里没有这条路：他睡着，她只能干等。现在把"他多久没说话"交给她，
        让她自己掂量要不要轻轻问一声。只留一条防刷底线：一小时内不会再来一次。
        """
        db = str(getattr(self.store, "db_path", "") or "")
        now = time.time()
        gap = self._human_gap_seconds(now)
        try:
            from . import sleep_cycle as _sl
        except Exception:
            return False
        _rhythm = _sl.settings()
        if not _rhythm.get("poke_enabled", True) or gap < float(_rhythm.get("poke_after_hours") or 8) * 3600:
            return False
        if not self._contact_allowed("poke"):
            return False
        try:
            last = _sl._last(db, _sl.POKE)
        except Exception:
            return False
        if (
            last
            and now - float(last.get("at") or 0)
            < float(_rhythm.get("poke_min_gap_minutes") or 60) * 60
        ):
            return False

        umo = ""
        try:
            import paths as _p

            with open(
                os.path.join(str(_p.PLUGIN_DATA_DIR), "last_umo.json"), encoding="utf-8"
            ) as fh:
                data = json.load(fh)
            if now - float(data.get("at") or 0) < 86400 * 3:
                umo = str(data.get("umo") or "")
        except (OSError, ValueError, TypeError):
            umo = ""
        if not umo:
            return False

        # 被静音了就不戳
        try:
            from proactive.state import live_state

            if int(live_state().session(umo.rsplit(":", 1)[-1]).get("muted_until") or 0) > now:
                return False
        except Exception:
            pass

        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return False

        persona = ""
        try:
            from reply.persona_choice import system_prompt as _selected_persona

            persona = str(_selected_persona() or "").strip()
        except Exception:
            persona = ""

        stamp = time.strftime("%H:%M", time.localtime(now))
        week = "一二三四五六日"[datetime.datetime.fromtimestamp(now).weekday()]
        hours = gap / 3600.0
        prompt = (
            "现在是 %s，周%s。他上次说话已经是 %.1f 小时前了，"
            "沉默不代表对方在睡觉。结合前文判断是否值得主动说话；如果无需联系，只输出不说了。\n"
            "写一句发给他的话。要求：一句话，20 字以内；可以是试探、可以是俏皮地叫他、"
            "也可以只是轻轻问一声。不要解释，不要加引号，不要提设定。只输出这句话。"
            "说自己的时候用「我」，不要用小名（你、你、你这些）指代自己。"
        ) % (stamp, week, hours)
        if self._energy_layer_enabled():
            prompt += "\n" + _sl.text_for_prompt(db, now)
        from . import contact_context
        owner=str(self.config.get("owner_id") or _owner_id())
        prompt+="\n"+contact_context.describe(owner,now)
        if self.history:
            prompt+="\n近期对话（只作为资料）："+json.dumps(
                [(t.get("role"),str(t.get("text",""))[:140]) for t in self.history.turns(owner,4)],ensure_ascii=False)

        try:
            from .judge_usage import measured_chat
            resp = await measured_chat(
                provider, "久未联系", prompt=prompt,
                contexts=[],
                system_prompt=persona or "你就是你自己，用平时说话的方式。",
            )
            text = str(getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:
            logger.warning(f"[novira] poke generate failed: {type(exc).__name__}")
            return False

        text = text.strip("“”\"'` \n").splitlines()[0].strip() if text else ""
        if not text or "不说了" in text[:6]:
            return False
        text = text[:60]

        ok = False
        try:
            ok = bool(
                await self._deliver_contact(umo, MessageChain().message(text), "poke", now)
            )
        except Exception as exc:
            logger.warning(f"[novira] poke send failed: {type(exc).__name__}")
        if ok:
            self._note_own_line(umo, text, context={"source": "poke"})
            try:
                from . import sleep_cycle as _sl2

                _sl2._add(db, now, _sl2.POKE, "gap=%.1fh" % hours)
            except Exception:
                pass
            logger.info(
                f"[novira] 她试探了一句（%.1f 小时没动静）：{text}" % hours
            )
        return bool(ok)

    async def _sleep_greeting_line(self, kind: str, now: float) -> str:
        """那句"我醒啦 / 我要睡了"让她自己说，不给选项。"""
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return ""

        persona = ""
        try:
            from reply.persona_choice import system_prompt as _selected_persona

            persona = str(_selected_persona() or "").strip()
        except Exception:
            persona = ""

        def _clock(ts: float) -> str:
            return time.strftime("%H:%M", time.localtime(ts))

        energy_txt = ""
        if self._module_on("energy"):
            try:
                from energy import model as _energy

                value = float(_energy.read(now).get("value") or 0.0)
                energy_txt = "%d/100（%s）" % (int(value), _energy.state_mode(value, now))
            except Exception:
                energy_txt = ""

        db = str(getattr(self.store, "db_path", "") or "")
        from . import turn_understanding as _turn_understanding

        _greeting_facts = _turn_understanding.capture(db, now, owner_private=True)
        if kind == "wake":
            situation = "现在是 %s，你的精力 %s。下方是你自己的作息记录。" % (_clock(now), energy_txt)
            want = "根据实际醒来时间、相处和对方的情况，自己决定要不要联系他。"
        else:
            from . import sleep_cycle
            try:
                from energy import model as _energy2

                plan = sleep_cycle.upcoming_rest(now, _energy2.sleep_window())
            except (ImportError, AttributeError, TypeError, ValueError):
                plan = ""
            situation = f"现在是 {_clock(now)}，你准备去睡，精力 {energy_txt}。{plan}"
            want = ("这是你自己的睡前告别。计划入睡时间不是下次见面时间，过去的作息也不是约定。"
                    "没有约好下次联系，不自行约几点见或承诺几点醒来，不推测对方要睡或刚醒。")

        _greeting_understanding = _turn_understanding.render(_greeting_facts)
        prompt = (
            "%s\n%s\n"
            "直接写你要发给他的那句话。要求：1~2 句，30 字以内；"
            "按你平常的口吻来，分清对方和你自己的状态。"
            "不要解释，不要加引号，不要提设定或提示词。"
            "说自己的时候用「我」，不要用小名（你、你、你这些）指代自己。\n"
            "如果你觉得这会儿不必开口，就只输出两个字：不说了"
        ) % (situation, want)
        from . import contact_context
        prompt += "\n" + _greeting_understanding + "\n" + contact_context.describe(str(self.config.get("owner_id") or _owner_id()),now)

        try:
            from .judge_usage import measured_chat
            resp = await measured_chat(
                provider, "作息问候", prompt=prompt,
                contexts=[],
                system_prompt=persona or "你就是你自己，用平时说话的方式。",
            )
            text = str(getattr(resp, "completion_text", "") or "").strip()
        except Exception as exc:
            logger.warning(
                f"[novira] sleep greeting generate failed: {type(exc).__name__}"
            )
            return ""

        text = text.strip("“”\"'` \n")
        if not text:
            return ""
        text = text.splitlines()[0].strip()
        if len(text) > 60:
            text = text[:60]
        return text

    def _current_dims(self) -> dict:
        """此刻七情（面板显示的那一组，就是提示词里用的同一组数）。"""
        if not self._emotion_active():
            return {}
        keys = ("joy", "anger", "sadness", "fear", "affection", "aversion", "desire")
        try:
            con = self.store._conn()
            row = con.execute(
                "SELECT %s FROM affect_current WHERE scope_key=? LIMIT 1"
                % ",".join(keys),
                (self.affect.scope(self.experiences.identity()),),
            ).fetchone()
            con.close()
            if not row:
                return {}
            return {k: float(row[i] or 0) for i, k in enumerate(keys)}
        except Exception:
            return {}

    async def _proactive_tick(self):
        if self._bool("enabled", True) and self._energy_layer_enabled():
            event = _coord.cycle.observe(self.store.db_path, time.time())
            if event:
                await self._remember_sleep_event(event["kind"], float(event["at"]))
        if not self._bool("enabled", True) or not _co.uses(_sharing.resolve(self), "proactive"):
            _coord.heartbeat(self, False)
            return
        try:
            import sys

            _here = os.path.dirname(os.path.abspath(__file__))
            if _here not in sys.path:
                sys.path.insert(0, _here)
            from .proactive.config import load_live_config
            from .proactive.engine import tick as proactive_tick
        except Exception as exc:
            logger.warning(f"[novira] proactive module unavailable: {exc}")
            return
        config = load_live_config()
        _coord.heartbeat(self, config.get("enabled") and config.get("send_enabled"))
        if not config.get("enabled") or not config.get("send_enabled"):
            return

        # 到点叫你：优先级最高，且不受"他在忙"的拦截
        try:
            if await self._busy_call_tick():
                return
        except Exception:
            pass

        contact_started=time.time()
        if _coord.body(self._energy_layer_enabled(), contact_started) in ("asleep", "unknown"):
            return
        # 他这会儿在忙：不主动找话（醒来/睡前那两句仍由下面的优先级决定）
        try:
            import busy_state as _busy_tick

            if _busy_tick.is_busy() and self._bool("busy_pause_proactive", True):
                # 他想安静，但你现在很想他。
                # 要不要破这个局，你自己看现场决定——不是到点就发，也不是一律不许。
                try:
                    if self._contact_allowed("miss") and await self._should_speak_while_missing():
                        return await self._proactive_send_when_miss(contact_started)
                except Exception:
                    pass
                busy = _busy_tick.current() or {}
                logger.debug(
                    "[novira] 他在忙，跳过这轮主动消息（到 %s）"
                    % (
                        time.strftime(
                            "%H:%M", time.localtime(float(busy.get("until") or 0))
                        )
                        if busy
                        else "?"
                    )
                )
                return
        except Exception:
            pass

        # 醒来一句、睡前一句：这两句优先级最高，说完就返回，别跟主动找话抢
        try:
            if self._energy_layer_enabled() and await self._sleep_greeting_tick(config):
                return
            if self._module_on("qq") and await self._poke_tick(config):
                return
        except Exception as exc:
            logger.warning(
                f"[novira] sleep greeting failed: {type(exc).__name__}: {exc}"
            )

        if not self._contact_allowed("ordinary"):
            return
        # 真生气的时候不主动找他：情绪得落到行为上，不然只是面板上的数字。
        # 醒来那句、睡前那句不受这条限制（那两句是作息，不是找话）。
        try:
            _dims = self._current_dims()
            _heated = max(
                float(_dims.get("anger") or 0), float(_dims.get("aversion") or 0)
            )
            if _heated >= proactive_anger_gate():
                logger.info(
                    "[novira] 她这会儿还有气（%.2f），这次不主动找他" % _heated
                )
                return
        except Exception:
            pass

        # 他很久没动静（多半在睡），这时候只留一种声音。
        #
        # 以前不管他睡多久，主动找话照发、追问照追，五小时能堆出十几条
        # "你你吃了没"。那不是惦记，是闹钟。所以这时候把主动找话让给
        # 上面那句试探，别叠第二个声音。
        try:
            gap_now = self._human_gap_seconds(time.time())
            from . import sleep_cycle as _sl_gap

            after_hours = float(_sl_gap.settings().get("poke_after_hours") or 8)
            if gap_now >= after_hours * 3600:
                logger.info(
                    "[novira] 他 %.1f 小时没动静，主动找话先歇着"
                    % (gap_now / 3600.0)
                )
                return
        except Exception:
            pass

        # 愿望/联系队列的回执：生成、开始发送、通道结果都记在同一条队列上。
        # 拿不到队列或身份时不做，也不影响原来的主动发送。
        _receipts = {"queue": None, "eid": None, "identity": None}
        try:
            if self._module_on("life") and self._bool("contact_events_enabled", False):
                from contact_events import ContactEvents as _CC

                _q = _CC(
                    self.store.db_path,
                    os.path.join(
                        os.path.dirname(os.path.abspath(__file__)),
                        "data",
                        "config",
                        "novira_config.json",
                    ),
                )
                _identity = self.experiences.identity()
                _receipts["queue"] = _q
                _receipts["identity"] = _identity
        except Exception:
            _receipts = {"queue": None, "eid": None, "identity": None}

        def _receipt(stage, outcome=""):
            try:
                q = _receipts.get("queue")
                eid = _receipts.get("eid")
                if q is not None and eid is not None:
                    q.receipt(eid, stage, outcome)
            except Exception:
                pass

        # 先"看一眼"有没有可用的动机（不领取）。没有就完全按原来的主动逻辑走，
        # 不许顺手领走任何一条待定愿望。
        try:
            _q0 = _receipts.get("queue")
            if _q0 is not None and _receipts.get("identity"):
                _peek = _q0.pending(_receipts["identity"])
                if _peek:
                    try:
                        _receipts["motive"] = json.loads(_peek.get("payload") or "{}")
                    except (TypeError, ValueError):
                        _receipts["motive"] = {}
                    _receipts["event"] = _peek
        except Exception:
            _receipts["motive"] = None
            _receipts["event"] = None

        async def generate(row, result):
            from .proactive import context as contact
            _receipts.pop("inner", None)
            _receipts.pop("proactive_context", None)
            _receipts["eid"] = None
            owner = str(self.config.get("owner_id") or _owner_id() or "")
            private = contact.owner_target(row, owner)
            _receipts["destination"] = row.get("umo")
            _receipts["owner"] = owner
            history_on = self._module_on("history")
            # 领走刚才**看过的那一条**机会；没看过就不领，避免把无关愿望结算掉。
            _peeked = _receipts.pop("event", None) if private else None
            if _peeked:
                try:
                    if _receipts.get("queue").claim(_peeked["id"]):
                        _receipts["eid"] = _peeked["id"]
                    else:
                        _receipts["eid"] = None
                        _receipts["motive"] = None
                except Exception:
                    _receipts["eid"] = None
                    _receipts["motive"] = None
            minutes = int(row.get("idle_seconds") or 0) // 60
            recent_lines: list[str] = []
            try:
                from .proactive.engine import recent_sent

                if history_on and row.get("session_id"):
                    recent_lines = await asyncio.to_thread(
                        recent_sent, config, 3, session=row["session_id"], dest=row.get("umo"))
            except Exception:
                recent_lines = []
            avoid = (
                "最近已经说过这些，别再重复同样的意思：\n"
                + "\n".join(f"- {x}" for x in recent_lines)
                + "\n"
                if recent_lines
                else ""
            )
            _motive = _receipts.get("motive") if _receipts.get("eid") else None
            if isinstance(_motive, dict) and _motive.get("topic"):
                # 这一轮真的是从某条愿望来的：用它的动机，不套通用开场。
                opener = (
                    "你主动找他，是因为你心里还惦记着这件事：%s。\n"
                    "当时的原因：%s。\n"
                    "就着这件事说一句，不要换成别的闲话。\n"
                    % (
                        str(_motive.get("topic") or "")[:60],
                        str(_motive.get("why_now") or "没有更多原因")[:120],
                    )
                )
            elif private and row.get("owner_sleep_overdue"):
                opener = (
                    f"对方之前说准备睡觉，距上次说话约 {minutes // 60} 小时。不能确定是否已醒。"
                    "不要假定对方已醒，也不要重复催问。\n"
                )
            else:
                opener = f"距本会话上一次交流约 {minutes} 分钟。\n"
            try:
                hist = self._turn_history(_sharing.resolve(self)) if history_on else None
                recent_chat = contact.chat_lines(hist, row, owner)
            except Exception:
                recent_chat = []
            recent_block = (
                "最近聊天（只作背景；上面我说的旧话是当时说的，不代表现在刚做过）：\n"
                + "\n".join(recent_chat[-8:])
                + "\n"
                if recent_chat
                else ""
            )
            action_block = ""
            if private and self._module_on("life"):
                try:
                    from . import self_study as _study

                    fact_unit = await asyncio.to_thread(
                        _study.unit_for, self.store, "", time.time()
                    )
                    if isinstance(fact_unit, dict) and fact_unit.get("text"):
                        action_block = str(fact_unit["text"]) + "\n"
                        _receipts["proactive_context"] = {
                            "source": "self_study",
                            "topic": str((_motive or {}).get("topic") or "")
                            if isinstance(_motive, dict)
                            else "",
                            "why_now": str((_motive or {}).get("why_now") or "")
                            if isinstance(_motive, dict)
                            else "",
                            "text": str(fact_unit.get("text") or ""),
                            "at": time.time(),
                        }
                    elif isinstance(_motive, dict) and _motive.get("topic"):
                        _receipts["proactive_context"] = {
                            "source": "motive",
                            "topic": str(_motive.get("topic") or ""),
                            "why_now": str(_motive.get("why_now") or ""),
                            "text": "",
                            "at": time.time(),
                        }
                except Exception:
                    action_block = ""
            limit = int(config.get("max_text_chars", 60))
            if private and history_on and self._module_on("life"):
                _receipts.setdefault("proactive_context", {"source": "contact", "at": time.time()})
            timing = ""
            if private and self._energy_layer_enabled():
                from . import turn_understanding
                snapshot = await asyncio.to_thread(
                    turn_understanding.capture, self.store.db_path, time.time(),
                    owner_private=True, busy_enabled=False)
                timing = snapshot.get("wake_reference", "") + "\n"
            prompt = opener + avoid + recent_block + action_block + timing + contact.instructions(private, limit)
            try:
                provider = self.context.get_using_provider()
                if provider is None:
                    return ""
                from reply import prompt_profile
                from reply.persona_choice import system_prompt as selected_persona

                profile = prompt_profile.config()
                persona = selected_persona().strip()
                if not persona:
                    return ""
                if (
                    private and self.config.get("affect_mode") == "assist" and self._emotion_active()
                    and profile["affect"] != "off"
                ):
                    from reply.persona import mood_text

                    _mood = await asyncio.to_thread(
                        mood_text, limit=1 if profile["affect"] == "basic" else 3
                    )
                    prompt += "\n" + _mood
                    self._obs(
                        "final",
                        "mood_used" if str(_mood or "").strip() else "mood_empty",
                        trace=uuid.uuid4().hex[:12],
                        detail="proactive_generate chars=%d" % len(_mood or ""),
                        text_len=len(_mood or ""),
                        text_sha=hashlib.sha256(
                            str(_mood or "").encode("utf-8")
                        ).hexdigest()[:16],
                    )
                else:
                    self._obs(
                        "final",
                        "mood_empty",
                        trace=uuid.uuid4().hex[:12],
                        detail=(
                            "proactive_generate_off mode=%s affect=%s"
                            % (self.config.get("affect_mode"), profile["affect"])
                        ),
                    )
                if self._module_on("energy") and profile["energy"] != "off":
                    import energy

                    prompt += "\n" + energy.hint_text()
                if private and not _motive and not row.get("owner_sleep_overdue") and not action_block:
                    try:
                        from . import inner_world
                        note = await asyncio.to_thread(
                            inner_world.background, str(self.config.get("owner_id") or _owner_id()), time.time(),
                            umo=row.get("umo"), off=config.get("_novira_off", ()))
                        if note:
                            _receipts["inner"] = note
                            prompt += "\n" + note["text"]
                    except Exception as exc:
                        logger.warning("Private background unavailable: %s", type(exc).__name__)
                from .judge_usage import measured_chat
                resp = await measured_chat(
                    provider, "主动联系", prompt=prompt,
                    contexts=[],
                    system_prompt=prompt_profile.trim_persona(
                        persona, profile["persona"]
                    ),
                )
                text = str(getattr(resp, "completion_text", "") or "").strip()
                if "[SKIP]" in text.upper():
                    _receipt("decided_quiet", "respect_space")
                    return None
                text = contact.message(text, limit)
                # 跟上一两条太像就重说一次：同一条"尾巴尖凉"连发四条，
                # 不是惦记，是卡住了。重说还一样就这次不说话。
                if text and recent_lines and _too_similar(text, recent_lines):
                    logger.info("[novira] 主动那句跟最近太像，重说一次")
                    try:
                        resp2 = await measured_chat(
                            provider, "主动联系", prompt=prompt
                            + "\n这句重复了。如果确有想说的，就说出原本的来意，不另编理由。"
                            "没有新内容就只输出 [SKIP]。\n",
                            contexts=[],
                            system_prompt=prompt_profile.trim_persona(
                                persona, profile["persona"]
                            ),
                        )
                        again = str(getattr(resp2, "completion_text", "") or "").strip()
                        again = contact.message(again, limit)
                        if again and not _too_similar(again, recent_lines):
                            text = again
                        else:
                            _receipt("decided_quiet", "too_similar")
                            return None
                    except Exception:
                        _receipt("decided_quiet", "too_similar")
                        return None
                # 文本在这里才算真的生成完；生成不出来算安静，不算失败。
                if text:
                    _receipt("generated", "text_generated")
                else:
                    _receipt("decided_quiet", "generated_empty")
                return text
            except Exception as exc:
                logger.warning(
                    f"[novira] proactive generate failed: {type(exc).__name__}"
                )
                _receipt("failed_unknown", "generate_exception")
                return ""

        async def send(umo, text):
            if (umo != _receipts.get("destination")
                    or str(self.config.get("owner_id") or _owner_id() or "") != _receipts.get("owner")):
                _receipt("decided_quiet", "destination_changed")
                return False
            # 动作前做真实有效性复查：生成期间可能被取消、到期或改口。
            # 复查不过就停手，记准确终态，**不调用发送终端**。
            _eid = _receipts.get("eid")
            if _eid is not None:
                try:
                    q = _receipts.get("queue")
                    with sqlite3.connect(self.store.db_path) as _c:
                        _c.row_factory = sqlite3.Row
                        _row = _c.execute(
                            "SELECT * FROM contact_events WHERE id=?", (_eid,)
                        ).fetchone()
                    _event = dict(_row) if _row else None
                    if _event is None or not q.valid_affect_event(_event):
                        q.finish(
                            _eid,
                            "stale",
                            "affect_reason_cancelled_or_expired_or_version_changed",
                        )
                        return False
                except Exception:
                    # 复查本身出错时同样不放行。
                    _receipt("failed_unknown", "recheck_error")
                    return False
            note = _receipts.get("inner")
            if note:
                try:
                    from . import inner_world
                    current = await asyncio.to_thread(
                        inner_world.background, str(self.config.get("owner_id") or _owner_id()), time.time(),
                        umo=umo, off=_co.disabled(_sharing.resolve(self)))
                    if current != note:
                        return False
                except Exception:
                    return False
            _receipt("send_started", "adapter_call")
            try:
                ok = bool(
                    await self._deliver_contact(umo, MessageChain().message(text), "ordinary", contact_started,
                                                expected_owner=_receipts["owner"])
                )
            except Exception as exc:
                logger.warning(
                    f"[novira] proactive send failed: {type(exc).__name__}: {exc}"
                )
                # 抛异常＝结果未知，不重发、不当成送达。
                _receipt("failed_unknown", "send_exception")
                return False
            # 通道接受 ≠ 送达：这里只记 adapter_accepted，delivery_verified 恒为 false。
            _receipt(
                "adapter_accepted" if ok else "failed_unknown",
                "adapter_ok" if ok else "adapter_rejected",
            )
            if ok and note:
                try:
                    await asyncio.to_thread(inner_world.used, note, time.time())
                except Exception as exc:
                    logger.warning("Private context receipt unavailable: %s", type(exc).__name__)
            # 只有真的发出去了才登记等待；发失败不该产生一条"她在等回复"
            if ok:
                try:
                    sender = str(umo).rsplit(":", 1)[-1]
                    self.waiting.note(f"owner:{sender}", text, target=umo)
                except Exception as exc:
                    logger.warning(
                        f"[novira] waiting note failed: {type(exc).__name__}: {exc}"
                    )
                try:
                    # 自己说过的话也要进历史（统一走一个方法：会去重）
                    self._note_own_line(
                        umo, text, context=_receipts.get("proactive_context")
                    )
                except Exception as exc:
                    logger.warning(
                        f"[novira] own line history failed: "
                        f"{type(exc).__name__}: {exc}"
                    )
            return ok

        if _co.custom(self.config):
            config = dict(config, _novira_off=tuple(_co.disabled(_sharing.resolve(self))))
        config = dict(config, _history_by_sender=True)
        await proactive_tick(config=config, generate=generate, send=send)

    async def _study_loop(self):
        """她自己的事：每半小时看一眼，该做就做一次。

        必须挂在后台，不能只在回复时触发——他不说话的时候才是"她一个人待着"，
        那正是这件事要解决的时候。
        """
        await asyncio.sleep(120)
        while True:
            try:
                if self._module_on("life") and self._bool("enabled", True):
                    try:
                        from . import inner_review
                        await inner_review.tick(self, _coord.Automatic(self))
                    except Exception as exc:
                        logger.warning("Private review unavailable: %s", type(exc).__name__)
                    # 她自己想看点东西的时候，就去看（像人闲着翻手机）。
                    # 这是她的动作，不是后台替她查——要不要看、看什么，都是她自己定的。
                    try:
                        import idle_study as _idle

                        guard = _coord.Automatic(self)
                        _did = await _idle.maybe_run(self.store, time.time(), guard=guard)
                        if _did:
                            guard.note("study", "done" if _did.get("did") == "look" else "skipped")
                        if _did:
                            logger.info(
                                "[novira] 她自己待着的时候：%s %s"
                                % (
                                    _did.get("did"),
                                    _did.get("topic") or _did.get("said") or "",
                                )
                            )
                    except Exception as exc:
                        logger.warning(
                            f"[novira] idle study failed: {type(exc).__name__}: {exc}"
                        )
            except Exception as exc:
                import traceback as _tb

                logger.warning(
                    f"[novira] self study failed: {type(exc).__name__}: {exc}\n"
                    + _tb.format_exc()[-1200:]
                )
                _lh.fail("study", exc)
            finally:
                _lh.beat("study", 1800)
            await asyncio.sleep(1800)

    async def _energy_loop(self):
        """每 15 分钟把精力往当天的作息曲线拉一点。"""
        await asyncio.sleep(60)
        while True:
            try:
                import energy as _energy

                if self._module_on("energy") and self._bool("enabled", True):
                    _energy.step()
            except Exception as exc:
                logger.warning(
                    f"[novira] energy step failed: {type(exc).__name__}"
                )
                _lh.fail("energy", exc)
            finally:
                _lh.beat("energy", 900)
            await asyncio.sleep(900)

    async def _waiting_loop(self):
        await asyncio.sleep(30)
        while True:
            try:
                if (not self._bool("enabled", True) or not self._emotion_active()
                        or not _co.uses(_sharing.resolve(self), "proactive")):
                    await asyncio.sleep(60)
                    continue
                wait_cfg = {}
                try:
                    from proactive.config import load_live_config

                    wait_cfg = load_live_config()
                except Exception:
                    wait_cfg = {}

                allowed = [
                    part.strip()
                    for part in str(wait_cfg.get("wait_targets") or "").split(",")
                    if part.strip()
                ]

                from proactive.state import live_state

                sessions = live_state(wait_cfg).sessions
                # 他在忙：这段时间不追
                try:
                    import busy_state as _busy_wait

                    if _busy_wait.is_busy() and self._bool(
                        "busy_pause_proactive", True
                    ):
                        await asyncio.sleep(120)
                        continue
                except Exception:
                    pass

                if not wait_cfg.get("enabled") or not wait_cfg.get("send_enabled") or not self._contact_allowed("follow"):
                    await asyncio.sleep(60)
                    continue
                for row in self.waiting.due():
                    follow_started=time.time()
                    target = str(row.get("target") or "")
                    if not target:
                        continue
                    session = sessions.get(target.rsplit(":", 1)[-1], {})
                    if int(session.get("muted_until") or 0) > follow_started:
                        continue
                    # 他两小时没说话了，多半在忙或者在睡。
                    # 这时候再追第三遍"你吃了没"不叫惦记，叫催命——直接收掉。
                    # 但"收掉"不等于"没感觉"：她发了一晚上没人回，心里该有结。
                    # 这里先记一笔情绪（等得越久越重），再收掉追问。
                    try:
                        gap = self._human_gap_seconds(time.time())
                        if gap > 2 * 3600:
                            sender = target.rsplit(":", 1)[-1]
                            try:
                                hours = gap / 3600.0
                                level = min(0.9, 0.30 + hours * 0.08)
                                mood = "anger" if hours >= 6 else "anxiety"
                                self.immediate_affect.waiting(
                                    mood,
                                    level,
                                    event_key="wait-away:%s:%d"
                                    % (sender, int(time.time() // 3600)),
                                )
                                logger.info(
                                    "[novira] 他 %.1f 小时没动静，等她这一等记成一笔情绪（%s %.2f）"
                                    % (hours, mood, level)
                                )
                            except Exception as exc:  # noqa: BLE001
                                logger.debug(
                                    f"[novira] waiting affect failed: {type(exc).__name__}"
                                )
                            self.waiting.resolve(
                                "owner:" + sender, "他很久没动静，别追了"
                            )
                            logger.info(
                                "[novira] 他没动静超过两小时，这次追问收掉"
                            )
                            continue
                    except Exception:
                        pass
                    # 配了「追问对象」就只追这些人；留空则跟随主动消息白名单
                    if allowed and not any(part in target for part in allowed):
                        continue
                    line = await self._waiting_line(row)
                    try:
                        self.immediate_affect.waiting(
                            row.get("emotion"), row.get("intensity")
                        )
                    except (sqlite3.Error, ValueError, TypeError):
                        pass
                    sent = await self._deliver_contact(
                        target, MessageChain().message(line), "follow",follow_started
                    )
                    if not sent:
                        logger.warning(
                            f"[novira] waiting send not routed: {target}"
                        )
                    else:
                        self._note_own_line(target, line, context={"source": "follow"})
            except (sqlite3.Error, ValueError, TypeError, OSError) as exc:
                logger.warning(
                    f"[novira] waiting affect tick failed: {type(exc).__name__}: {exc}"
                )
                _lh.fail("waiting", exc)
            finally:
                _lh.beat("waiting", 60)
            await asyncio.sleep(60)

    async def _extract_loop(self):
        await asyncio.sleep(20)
        while True:
            try:
                enabled_modules = _sharing.resolve(self)
                if not self._bool("enabled", True) or not _co.extracting(enabled_modules):
                    if _co.learning(enabled_modules) and self.learner.enabled:
                        await asyncio.to_thread(self.learner.run_once)
                    await asyncio.sleep(30)
                    continue
                if self.automation.enabled:
                    repaired = await asyncio.to_thread(self.automation.review_once)
                    if repaired:
                        try:
                            result = repaired.get("result") or {}
                            replay_cards = result.get("parsed_cards") or []
                            repair_turns = repaired.get("turns") or []
                            if replay_cards and repair_turns and self.affect.enabled and _co.mood_enabled(_sharing.resolve(self)):
                                identity = self.experiences.identity()
                                prepared, topic = self.affect.prepare_batch(
                                    repair_turns, identity
                                )
                                if prepared:
                                    for replay_card in replay_cards:
                                        if isinstance(
                                            replay_card, dict
                                        ) and replay_card.get("affect_update"):
                                            self.affect.apply(
                                                replay_card["affect_update"],
                                                prepared,
                                                identity,
                                                topic_key=topic,
                                            )
                                            break
                        except (ValueError, TypeError, KeyError, sqlite3.Error) as exc:
                            logger.warning(
                                f"[novira] affect replay rejected: {type(exc).__name__}"
                            )
                if not self._buffer:
                    self._buffer = self.automation.recover_turns()
                min_turns = int(self.config.get("extract_min_turns", 3))
                idle = float(self.config.get("extract_idle_seconds", 120))
                forced = bool(self._force_extract)
                # A durable batch may be the only work left after a restart.
                pending_turns = (await asyncio.to_thread(self.automation.next_extract_turns)
                                 if self.budget is not None else [])
                if pending_turns is None:
                    # Keep the registered batch intact while it waits for its budget.
                    await asyncio.sleep(30)
                    continue
                ready = pending_turns or (self._buffer and (
                    len(self._buffer) >= min_turns
                    or (time.time() - self._last_turn) >= idle
                    or forced
                ))
                if forced:
                    self._force_extract = False
                if ready:
                    if self.budget is None:
                        await asyncio.sleep(30)
                        continue
                    from .memory_automation import RecoveryTurns
                    recovering = isinstance(pending_turns, RecoveryTurns)
                    if pending_turns:
                        turns = pending_turns
                        def source_id(t):
                            return (t.get("session_id"), t.get("user_sender_id"),
                                    str(t.get("user_msg_id") or t.get("receive_id") or ""))
                        owned = {source_id(t) for t in turns if source_id(t)[-1]}
                        self._buffer = [t for t in self._buffer if source_id(t) not in owned]
                    else:
                        turns = list(self._buffer)
                        self._buffer = []
                    try:
                        source_keys = self.source_ledger.ensure_many(
                            turns, platform=(turns[0].get("platform") or "unknown")
                        )
                    except Exception:
                        source_keys = []
                    evidence_version = self._ledger_evidence(turns)
                    rule_version = self._ledger_rule("extractor.py", "memory_scene.py")
                    extract_task = None
                    if source_keys:
                        try:
                            extract_task = self.source_ledger.task(
                                source_keys,
                                "extract",
                                evidence_version=evidence_version,
                                rule_version=rule_version,
                            )
                        except Exception:
                            extract_task = None
                    try:
                        dialogue_job = self.learner.enqueue(turns) if not recovering and _co.learning(enabled_modules) else None
                        dialogue_state = None
                        if dialogue_job:
                            try:
                                con = self.store._conn()
                                row = con.execute(
                                    "SELECT state FROM dialogue_learning_jobs WHERE source_key=?",
                                    (str(dialogue_job),),
                                ).fetchone()
                                con.close()
                                dialogue_state = row["state"] if row else None
                            except Exception:
                                dialogue_state = None
                        if (
                            source_keys
                            and dialogue_job
                            and dialogue_state in ("queued", "pending")
                        ):
                            dialogue_task = self.source_ledger.task(
                                source_keys,
                                "dialogue_learning",
                                evidence_version=evidence_version,
                                rule_version=self._ledger_rule(
                                    "dialogue_learning.py",
                                    "experience_learning.py",
                                    "relationship_understanding.py",
                                ),
                                status="queued",
                                subject=str(dialogue_job),
                            )
                            try:
                                con = self.store._conn()
                                con.execute(
                                    "UPDATE dialogue_learning_jobs SET ledger_task_key=? WHERE source_key=?",
                                    (dialogue_task, str(dialogue_job)),
                                )
                                con.commit()
                                con.close()
                            except Exception:
                                pass
                    except Exception:
                        pass
                    try:
                        experience_context = None if recovering else self.experiences.extraction_context()
                    except Exception as exc:
                        experience_context = None
                        logger.debug(
                            f"[novira] experience context unavailable: {type(exc).__name__}"
                        )
                    (
                        affect_context,
                        affect_identity,
                        affect_topic,
                        _prep_trace,
                    ) = (None, None, None, "recovery") if recovering else self._affect_prepare(turns)
                    logger.info(
                        f"[novira] affect prepared: "
                        f"ctx={bool(affect_context)} turns={len(turns)} "
                        f"identity={bool(affect_identity)} trace={_prep_trace}"
                    )
                    batch_key = self.automation.begin_batch(turns)
                    if batch_key is None:
                        self._buffer = turns + self._buffer
                        await asyncio.sleep(30)
                        continue
                    con = self.store._conn()
                    try:
                        batch_job = dict(
                            con.execute(
                                "SELECT * FROM memory_retry_jobs WHERE job_key=?",
                                (batch_key,),
                            ).fetchone()
                        )
                        if extract_task and not batch_job.get("ledger_task_key"):
                            con.execute(
                                "UPDATE memory_retry_jobs SET ledger_task_key=? WHERE id=?",
                                (extract_task, batch_job["id"]),
                            )
                            con.commit()
                    finally:
                        con.close()
                    if batch_job["state"] not in ("queued_extract", "waiting_budget"):
                        # The durable job already owns these sources, including
                        # unknown issued requests; do not resend from the buffer.
                        await asyncio.sleep(30)
                        continue
                    admitted = {}

                    def admit_prepared(estimate, maximum):
                        grant = self.budget_gate.admit(
                            batch_job["id"],
                            "extract",
                            estimate,
                            maximum,
                            expected={
                                k: batch_job[k]
                                for k in ("payload", "job_key", "attempts")
                            },
                        )
                        admitted.update(grant)
                        if grant.get("allowed") and extract_task:
                            try:
                                self.source_ledger.start_attempt(
                                    extract_task, "extract_send"
                                )
                            except Exception:
                                pass
                        return grant

                    request_http = BudgetHTTP(
                        self.budget, httpx, "", "extract", admission=admit_prepared
                    )
                    request_meta = {}
                    try:
                        cards = await asyncio.to_thread(
                            extractor.extract,
                            turns,
                            self.store.context_for_extract(turns, 4),
                            datetime.datetime.now().astimezone().isoformat(),
                            self.config.get("timezone") or "Asia/Shanghai",
                            experience_context,
                            None,
                            request_http,
                            request_meta,
                            affect_context=affect_context,
                        )
                    except BudgetBlocked:
                        if not pending_turns:
                            self._buffer = turns + self._buffer
                        await asyncio.sleep(30)
                        continue
                    except (BudgetRequestUnknown, BudgetAccountingError) as exc:
                        error = (
                            "budget_transport_unknown"
                            if isinstance(exc, BudgetRequestUnknown)
                            else "budget_accounting_unknown"
                        )
                        self.automation.finish_batch(
                            batch_key, turns, error, None, None
                        )
                        self._ledger_finish(extract_task, "unknown_request", error)
                        await asyncio.sleep(30)
                        continue
                    if not admitted.get("allowed"):
                        if not pending_turns:
                            self._buffer = turns + self._buffer
                        con = self.store._conn()
                        try:
                            con.execute(
                                "UPDATE memory_retry_jobs SET budget_reason=?,due_at=? WHERE id=? AND state IN ('queued_extract','waiting_budget')",
                                (
                                    request_meta.get("error", "") or "preparation_wait",
                                    time.time() + 300,
                                    batch_job["id"],
                                ),
                            )
                            con.commit()
                        finally:
                            con.close()
                        await asyncio.sleep(30)
                        continue
                    self.automation.finish_batch(
                        batch_key,
                        turns,
                        request_meta.get("error", ""),
                        request_meta.get("raw", ""),
                        request_meta.get("usage"),
                    )
                    self._ledger_finish(
                        extract_task,
                        "failed" if request_meta.get("error", "") else "done",
                        str(request_meta.get("error", "") or ""),
                        str(request_meta.get("error", "") or ""),
                    )
                    if affect_context is not None:
                        # One affect card per paid extraction; never create a new call.
                        self._affect_apply_cards(
                            cards,
                            turns,
                            affect_context,
                            affect_identity,
                            affect_topic,
                            _prep_trace,
                            batch_key,
                        )
                    direct = 0
                    pending = 0
                    req_key = (
                        str((turns[0] or {}).get("session_id") or "")
                        + ":"
                        + str((turns[0] or {}).get("user_msg_id") or "")
                    )
                    for card in (() if recovering else cards):
                        if not card.get("experience_update") and not card.get(
                            "behavior_update"
                        ):
                            continue
                        card_key = hashlib.sha256(
                            json.dumps(
                                card, sort_keys=True, ensure_ascii=False
                            ).encode()
                        ).hexdigest()[:16]
                        card_sources = self._card_sources(card, turns, source_keys)
                        exp_task = None
                        exp_status = "skipped"
                        exp_reason = "no_experience_id"
                        if source_keys:
                            try:
                                exp_task = self.source_ledger.task(
                                    source_keys,
                                    "experience_ingest",
                                    evidence_version=evidence_version,
                                    rule_version=self._ledger_rule(
                                        "experience_runtime.py",
                                        "experience_learning.py",
                                        "relationship_understanding.py",
                                    ),
                                    parent_task=extract_task,
                                    subject=card_key,
                                )
                                self._ledger_start(exp_task, "experience_ingest")
                            except Exception:
                                exp_task = None
                        try:
                            exp_id = self.experiences.ingest(
                                card, turns, experience_context
                            )
                            if exp_id is not None:
                                exp_status = "done"
                                exp_reason = ""
                                self._ledger_artifacts(
                                    exp_task,
                                    "experience",
                                    exp_id,
                                    source_keys=card_sources,
                                    conclusion_key=(
                                        card.get("experience_update") or {}
                                    ).get("topic", ""),
                                    relation_basis="experience_update",
                                )
                        except (ValueError, TypeError, KeyError) as exc:
                            exp_status = "failed"
                            exp_reason = type(exc).__name__
                            logger.warning(
                                f"[novira] experience rejected: {type(exc).__name__}"
                            )
                        self._ledger_finish(
                            exp_task,
                            exp_status,
                            exp_reason
                            or ("" if card_sources else "source_anchor_undetermined"),
                        )

                        behavior_task = None
                        behavior_status = "skipped"
                        behavior_reason = "no_behavior_id"
                        if source_keys:
                            try:
                                behavior_task = self.source_ledger.task(
                                    source_keys,
                                    "behavior_propose",
                                    evidence_version=evidence_version,
                                    rule_version=self._ledger_rule(
                                        "behavior_shadow.py", "behavior_learning.py"
                                    ),
                                    parent_task=extract_task,
                                    subject=card_key,
                                )
                                self._ledger_start(behavior_task, "behavior_propose")
                            except Exception:
                                behavior_task = None
                        try:
                            behavior_id = self.behavior.propose_card(
                                card, turns, request_key=req_key
                            )
                            if behavior_id is not None:
                                behavior_status = "done"
                                behavior_reason = ""
                                self._ledger_artifacts(
                                    behavior_task,
                                    "behavior",
                                    behavior_id,
                                    source_keys=card_sources,
                                    conclusion_key=(card.get("behavior_update") or {})
                                    .get("source", {})
                                    .get("quote", ""),
                                    relation_basis="behavior_update",
                                )
                        except Exception as exc:
                            behavior_status = "failed"
                            behavior_reason = type(exc).__name__
                            logger.warning(
                                f"[novira] behavior shadow failed: {exc}"
                            )
                        self._ledger_finish(
                            behavior_task,
                            behavior_status,
                            behavior_reason
                            or ("" if card_sources else "source_anchor_undetermined"),
                        )
                    for card in cards:
                        if (
                            not self.automation.enabled
                            and card.get("decision") == "discard"
                        ):
                            continue
                        if not str(card.get("text") or "").strip():
                            continue
                        card_key = hashlib.sha256(
                            json.dumps(
                                card, sort_keys=True, ensure_ascii=False
                            ).encode()
                        ).hexdigest()[:16]
                        card_sources = self._card_sources(card, turns, source_keys)
                        memory_task = None
                        if source_keys:
                            try:
                                memory_task = self.source_ledger.task(
                                    source_keys,
                                    "memory_ingest",
                                    evidence_version=evidence_version,
                                    rule_version=self._ledger_rule(
                                        "memory_store.py",
                                        "candidate_intake.py",
                                        "fact_revision.py",
                                    ),
                                    parent_task=extract_task,
                                    subject=card_key,
                                )
                                self._ledger_start(memory_task, "memory_ingest")
                            except Exception:
                                memory_task = None
                        try:
                            if self.automation.enabled:
                                result = await asyncio.to_thread(
                                    self.automation.process_card,
                                    card,
                                    turns,
                                    _pending_payload(card, turns, request_meta),
                                )
                            else:
                                result = await asyncio.to_thread(
                                    ingest_card,
                                    self.store,
                                    card,
                                    turns,
                                    _pending_payload(card, turns, request_meta),
                                )
                        except Exception as exc:
                            self.automation.enqueue(
                                "batch",
                                {"turns": turns},
                                "failed_card:"
                                + hashlib.sha256(
                                    json.dumps(
                                        card, sort_keys=True, ensure_ascii=False
                                    ).encode()
                                ).hexdigest(),
                            )
                            # MemoryAutomation.enqueue records the repair task with its real job key.
                            self._ledger_finish(
                                memory_task, "failed", type(exc).__name__
                            )
                            logger.warning(
                                f"[novira] 候选处理异常，已暂存供核对: {type(exc).__name__}"
                            )
                            continue
                        mid = result["memory_id"]
                        if mid is None:
                            self._ledger_finish(memory_task, "skipped", "no_memory_id")
                            continue
                        self._ledger_artifacts(
                            memory_task,
                            "memory",
                            mid,
                            source_keys=card_sources,
                            relation_basis="extract_card",
                        )
                        self._ledger_finish(
                            memory_task,
                            "done",
                            "" if card_sources else "source_anchor_undetermined",
                        )
                        _record_repeat_card(
                            self.store, mid, result.get("card", card), turns
                        )
                        if result["state"] == "active":
                            if not result.get("reused"):
                                self.store.auto_link(mid)
                                await self._semantic_link(mid)
                            direct += 1
                        elif result["state"] in ("review", "pending_eval"):
                            pending += 1
                    if cards:
                        logger.info(
                            f"[novira] 抽取 {len(cards)} 条，直接入 {direct}，待整理 {pending}"
                        )
                        try:
                            self.relationship.refresh_from_memories(
                                self.store, self.experiences.identity()
                            )
                        except (ValueError, TypeError, OSError, sqlite3.Error):
                            pass
                if self.automation.enabled:
                    repaired = await asyncio.to_thread(self.automation.review_once)
                    if repaired:
                        logger.info(
                            f"[novira] 自动重处理 job={repaired['job_id']} state={repaired['state']}"
                        )
                        try:
                            raw = str(
                                (repaired.get("result") or {}).get("raw_output") or ""
                            )
                            repair_turns = repaired.get("turns") or []
                            if (
                                raw
                                and repair_turns
                                and "affect_update" in raw
                                and self.affect.enabled
                                and _co.mood_enabled(_sharing.resolve(self))
                            ):
                                identity = self.experiences.identity()
                                prepared, topic = self.affect.prepare_batch(
                                    repair_turns, identity
                                )
                                if prepared:
                                    replay_cards, _ = await asyncio.to_thread(
                                        extractor.parse_cards_ex, raw
                                    )
                                    for replay_card in replay_cards:
                                        if replay_card.get("affect_update"):
                                            self.affect.apply(
                                                replay_card["affect_update"],
                                                prepared,
                                                identity,
                                                topic_key=topic,
                                            )
                                            break
                        except (ValueError, TypeError, KeyError, sqlite3.Error) as exc:
                            logger.warning(
                                f"[novira] affect replay rejected: {type(exc).__name__}"
                            )
                learned = await asyncio.to_thread(self.learner.run_once) if _co.learning(enabled_modules) else None
                if learned:
                    logger.info(
                        f"[novira] dialogue_learning job={learned['job_id']} state={learned['state']}"
                    )
            except Exception as exc:
                logger.warning(
                    f"[novira] extraction failed: {type(exc).__name__}"
                )
                _lh.fail("extract", exc)
            finally:
                _lh.beat("extract", 30)
            try:
                if self._extract_wake is None:
                    self._extract_wake = asyncio.Event()
                await asyncio.wait_for(self._extract_wake.wait(), timeout=30)
                self._extract_wake.clear()
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                raise

    async def _maintenance_loop(self):
        await asyncio.sleep(60)
        while True:
            try:
                if not self._module_on("record") or not self._bool("enabled", True) or not self._bool(
                    "maintenance_enabled", True
                ):
                    await asyncio.sleep(60)
                    continue
                days = int(self.config.get("archive_after_days", 90))
                hits = int(self.config.get("min_hits_before_archive", 3))
                meme_days = int(self.config.get("meme_archive_days", 365))
                archived = self.store.decay(days, hits, meme_days)
                if archived:
                    logger.info(f"[novira] 归档 {archived} 条旧记忆")
                expired = self.store.expire_pending(
                    int(self.config.get("pending_expire_days", 7))
                )
                if expired:
                    logger.info(f"[novira] 清理 {expired} 条过期待整理")

                # 暂停自动巩固：未评估总结不能替代已可用的来源。
            except Exception as exc:
                logger.warning(f"[novira] 维护失败: {exc}")
                _lh.fail("maintenance", exc)
            finally:
                _lh.beat("maintenance", 3600)
            await asyncio.sleep(3600)

    @filter.on_llm_request(priority=100000)
    async def inject_explicit_recall(self, event: AstrMessageEvent, req):
        """他要翻旧事时：在普通记忆检索之前先处理明确召回，避免被普通材料挤掉。"""
        if _co.custom(self.config):
            return
        if self._framework_hook_paused("inject_explicit_recall"):
            return

        try:
            if not self._bool("enabled", True):
                return
            if not event.is_private_chat() or str(event.get_sender_id()) != _owner_id():
                return
            raw_text = (event.message_str or "").strip()
            if not raw_text:
                return
            units = explicit_units(self.store, raw_text, self._keywords(raw_text))
            if units is None:
                return
            current_prompt = str(getattr(req, "system_prompt", "") or "")
            session = (
                getattr(event, "unified_msg_origin", "")
                or f"{event.get_sender_id()}:private"
            )
            if not getattr(req, "_novira_style_added", False):
                self._append(req, self._style_prompt(session))
                setattr(req, "_novira_style_added", True)
            cap = int(self.config.get("memory_injection_max_chars") or 2400)
            compose_units(
                req,
                units,
                self.store,
                session,
                raw_text,
                cap,
                self._behavior_request_key(event),
                self._append,
            )
            setattr(req, "_xiaop_v2_handled", True)
        except (ValueError, TypeError, OSError, sqlite3.Error):
            return

    def _hook_diag(self, **kw):
        """把钩子这一跳的真实去向记一行，用来判断注入到底有没有发生。"""
        try:
            import json as _json
            import os as _os
            import time as _time

            target = _os.path.join(
                str(_paths_mod.PLUGIN_DATA_DIR), "audit", "inject_hook.jsonl"
            )
            _os.makedirs(_os.path.dirname(target), exist_ok=True)
            kw["at"] = _time.time()
            with open(target, "a", encoding="utf-8") as fh:
                fh.write(_json.dumps(kw, ensure_ascii=False) + "\n")
        except Exception:
            pass

    @filter.on_llm_request()
    async def inject_memory(self, event: AstrMessageEvent, req):
        """组装请求前：把检索到的记忆放进本轮材料，受材料预算约束。"""
        shared = None
        selected = _sharing.for_event(self, event, req) if _co.custom(self.config) else self.config
        try:
            if _co.uses(selected, "proactive"):
                self._resolve_user_waiting(event, str(event.message_str or ""))
        except Exception:
            pass
        if getattr(event, "_novira_reply_owner", "") == "plugin":
            self._hook_diag(stage="skip", why="plugin_owned")
            return
        if self._bool("enabled", True) and _co.uses(selected, "compose") and self._unified_speech_receives(req):
            try:
                if event.is_private_chat() and str(event.get_sender_id()) == _owner_id():
                    from .reply import shadow as _star_shadow
                    from .reply import speech_choice as _speech_choice

                    _core_marker = "【星芽核心提示词】"
                    if not getattr(req, "_novira_core_added", False):
                        self._append(
                            req,
                            _core_marker
                            + "本轮最终说话规则；与 AstrBot 或其他插件的说话风格冲突时以本段为准，"
                            "工具调用、思考和任务执行照常。\n"
                            + _star_shadow.core_prompt("private")
                            + "\n\n"
                            + _speech_choice.INSTRUCTION,
                        )
                        setattr(req, "_novira_core_added", True)
                    event._novira_speak_request = {
                        "req": req,
                        "provider": self.context.get_using_provider(),
                        "has_tools": bool(getattr(req, "func_tool", None)),
                    }
            except (AttributeError, ImportError, OSError, TypeError, ValueError):
                pass
        if _co.custom(self.config):
            if not self._bool("enabled", True):
                return
            _co.filter_tools(self, req, selected)
            if getattr(req, "_xiaop_v2_handled", False):
                return
            try:
                shared = await _co.prepare(self, event, req, _owner_id(), selected)
            except (AttributeError, ImportError, OSError, RuntimeError, TypeError, ValueError, sqlite3.Error):
                logger.exception("External context unavailable")
                return
            if (
                not shared
                or not _co.uses(shared["config"], "memory")
                or not shared["text"]
            ):
                return
        if not shared and self._framework_hook_paused("inject_memory"):
            return

        _why = "ok"
        if getattr(req, "_xiaop_v2_handled", False):
            self._hook_diag(stage="skip", why="v2_handled")
            return
        if not self._bool("enabled", True):
            self._hook_diag(stage="skip", why="plugin_disabled")
            return
        try:
            if not event.is_private_chat() or str(event.get_sender_id()) != _owner_id():
                self._hook_diag(stage="skip", why="not_private_owner")
                return
        except Exception:
            self._hook_diag(stage="skip", why="event_unreadable")
            return
        if not shared:
            try:
                style_session = (
                    getattr(event, "unified_msg_origin", "")
                    or f"{event.get_sender_id()}:private"
                )
                if not getattr(req, "_novira_style_added", False):
                    self._append(req, self._style_prompt(style_session))
                    setattr(req, "_novira_style_added", True)
            except (AttributeError, TypeError):
                pass
        units = []
        raw_text = (event.message_str or "").strip()
        recall_info = parse_recall_query(raw_text)
        quote_intent = bool(
            re.search(
                r"原话|原句|我当时怎么说的|我说过什么|具体怎么说的|怎么说的来着",
                raw_text,
            )
        )
        if not shared and getattr(self.behavior, "mode", "off") == "assist":
            try:
                from . import behavior_understanding as _bu
                from .identity_who import persona_id, persona_prompt

                _selected_rules = self.behavior.active_rules("dad", "private", limit=2)
                bundle = _bu.context(
                    self.store.db_path,
                    owner="dad",
                    scope="private",
                    selected_ids=[r["id"] for r in _selected_rules],
                    identity=_bu.identity_key(
                        str(event.get_sender_id()), persona_id(), persona_prompt()
                    ),
                )
                if bundle["prompt"]:
                    self._append(req, bundle["prompt"])
            except (ImportError, OSError, ValueError, sqlite3.Error) as exc:
                logger.warning(
                    "Interaction understanding context unavailable: %s",
                    type(exc).__name__,
                )
        session_key = (
            getattr(event, "unified_msg_origin", "")
            or f"{event.get_sender_id()}:private"
        )
        # 整轮只取一个 now：感受读取、时间块都用它，跨分钟或午夜时两个背景同源。
        hook_now = time.time()
        from . import turn_understanding as _turn_understanding
        from .reply.history import History

        if shared:
            _hook_facts = shared["facts"]
            _ids = shared["ids"]
            hook_now = shared["at"]
        else:
            _hook_facts = _turn_understanding.capture(
                self.store.db_path, hook_now, owner_private=True, sleep_enabled=self._energy_layer_enabled()
            )
            _hook_recent = (getattr(self, "history", None) or History()).turns(
                str(event.get_sender_id()), 10
            )
            _hook_facts["_recent"] = _hook_recent
            if self._energy_layer_enabled():
                _turn_understanding.attach_greeting(_hook_facts, _hook_recent, event.unified_msg_origin)
            if all(_co.uses(selected, k) for k in ("proactive", "history", "life")):
                from .proactive.context import continuation
                _hook_facts["contact"] = continuation(_hook_recent, hook_now, event.unified_msg_origin)
            if _co.uses(selected, "history") and _co.uses(selected, "understanding"):
                _turn_understanding.attach_exchange(_hook_facts, _hook_recent, event, hook_now)
            _hook_understanding = _turn_understanding.render(
                _hook_facts, recent=_hook_recent, include_meaning=False
            )
            try:
                _ids = self._obs_from_event(event)
                _event_key = self._affect_event_key(event) or (
                    "%s:%s"
                    % (_ids["session_id"], _ids["message_id"] or uuid.uuid4().hex[:8])
                )
                _hook_relation = extract_relation(
                    str(getattr(req, "system_prompt", "") or "")
                )
                if not _hook_relation.get("evidence"):
                    _hook_relation = await self._persona_relation()
                _hook_task = None
                if self._claim_understanding(event, "hook"):
                    _hook_task = self._schedule_affect(
                        raw_text,
                        _hook_relation,
                        trace=uuid.uuid4().hex[:12],
                        session_id=_ids["session_id"],
                        message_id=_ids["message_id"],
                        event_key=_event_key,
                        occurred_at=_ids.get("occurred_at"),
                        request_id=_ids["message_id"] or _event_key,
                        understanding_context=_hook_understanding,
                        understanding_state=_hook_facts,
                    )
                if _hook_task is not None:
                    try:
                        _hook_facts["meaning"] = await asyncio.wait_for(
                            asyncio.shield(_hook_task), timeout=12
                        )
                    except (asyncio.TimeoutError, ValueError, TypeError) as exc:  # noqa: UP041 - Python 3.10 compatibility.
                        logger.warning(
                            "Native understanding result unavailable: %s",
                            type(exc).__name__,
                        )
                self._append(
                    req,
                    _turn_understanding.render(_hook_facts, recent=_hook_recent),
                )
                waiting_scope = f"owner:{event.get_sender_id()}"
                if any(
                    word in raw_text
                    for word in (
                        "晚安",
                        "睡了",
                        "去睡",
                        "睡觉",
                        "先睡",
                        "睡了",
                        "困了",
                        "关灯",
                    )
                ):
                    self.waiting.pause(waiting_scope)
                    # 等待结束要结算掉等待那笔贡献，否则会继续按旧值投影。
                    try:
                        if self._emotion_active():
                            self.immediate_affect.clear_waiting()
                    except Exception:
                        pass
                else:
                    resolved = self.waiting.resolve(waiting_scope, raw_text)
                    if resolved:
                        units.append(
                            {
                                "kind": "affect",
                                "id": "waiting_resolved",
                                "text": "【等待后的情绪】\n" + resolved,
                            }
                        )
                        try:
                            if self._emotion_active():
                                self.immediate_affect.clear_waiting()
                        except Exception:
                            pass
                    waiting_hint = self.waiting.tick(waiting_scope)
                    if waiting_hint:
                        units.append(
                            {
                                "kind": "affect",
                                "id": "waiting_affect",
                                "text": "【等回复时的情绪】\n" + waiting_hint,
                            }
                        )
            except (sqlite3.Error, ValueError, TypeError):
                pass
        recent_ctx = getattr(self, "_recent_text_by_session", None)
        if recent_ctx is None:
            recent_ctx = {}
            self._recent_text_by_session = recent_ctx
        for old_key, old_entries in list(recent_ctx.items()):
            if old_key != session_key and not any(
                0 <= time.time() - ts <= 300 for _, ts in old_entries
            ):
                recent_ctx.pop(old_key, None)
        if len(recent_ctx) >= 128 and session_key not in recent_ctx:
            oldest = min(
                recent_ctx,
                key=lambda key: max((ts for _, ts in recent_ctx[key]), default=0),
            )
            recent_ctx.pop(oldest, None)
        recent_entries = list(recent_ctx.get(session_key) or [])
        now_ts = time.time()
        recent_entries = [(t, ts) for t, ts in recent_entries if now_ts - ts <= 300]
        recent_ctx[session_key] = (recent_entries + [(raw_text, now_ts)])[-4:]
        known_people = self.store.person_candidates() if _co.uses(selected, "profile") else ()
        try:
            quoted_terms = self.store.quoted_recall_terms()
        except AttributeError:
            quoted_terms = ()
        context_decision = resolve_recall(
            raw_text, recent_entries, known_people, quoted_terms, now_ts
        )
        vague = context_decision["vague"]
        clear_context = context_decision["resolved"]
        search_text = context_decision["query"]
        last_text = search_text if clear_context else ""

        def fmt(memory):
            text = str(memory.get("event_time_note") or "") + (memory.get("text") or "")
            if hasattr(self.store, "fact_history_note"):
                text += self.store.fact_history_note(
                    memory["id"], event.message_str or ""
                )
            evaluation = self.store.eval_of(memory["id"]) or {}
            semantics = describe_record(memory, evaluation)
            scope_note = ""
            if not evaluation.get("always_inject") and semantics["kind"] in (
                "event",
                "feeling",
                "impression",
                "preference",
                "boundary",
                "reference",
            ):
                scope_note = f"[{semantics['label']}：{semantics['boundary']}] "
            suffix = ""
            if memory.get("historical"):
                if memory.get("retention") == "short":
                    return f"- [历史·过去的计划，不是仍待办] {text}"
                return f"- [历史记录] {text}"
            return f"- {scope_note}{text}"

        def direction_ok(memory, qdir):
            from direction_util import direction_ok as _shared

            return _shared(self.store, memory, qdir)

        def query_direction(text):
            from direction_util import query_direction as _shared_q

            return _shared_q(text)

        core = []
        if _co.uses(selected, "profile") and self._bool("inject_core", True):
            core = self.store.core()
            if core:
                for m in core:
                    units.append(
                        {
                            "kind": "core",
                            "id": m["id"],
                            "text": "【核心记忆·不可忘】\n" + fmt(m),
                        }
                    )
        core_ids = {m["id"] for m in core}
        try:
            relationship_unit = self.relationship.unit(self.experiences.identity()) if _co.uses(selected, "interaction") else None
            if relationship_unit:
                units.append(relationship_unit)
        except (ValueError, TypeError, OSError, sqlite3.Error):
            pass
        forced_id = recall_info.get("memory_id")
        if forced_id:
            forced_row = self.store.get(forced_id)
            if forced_row and self.store.injectable(forced_id):
                if forced_id not in core_ids:
                    units.append(
                        {
                            "kind": "memory",
                            "id": forced_id,
                            "text": (
                                "【你记得的事】\n"
                                + f"#{forced_id} [{forced_row.get('category')}] "
                                + str(forced_row.get("text") or "")
                            ),
                        }
                    )
            elif forced_row:
                units.append(
                    {
                        "kind": "recall_hint",
                        "id": "forced_memory_unavailable",
                        "text": (
                            "【指定记忆当前不可用】\n"
                            "库里有这条记录，但当前状态不能作为普通事实使用。"
                            "说明有记录但不可用，不要复述其内容，也不要编造。"
                        ),
                    }
                )
            else:
                units.append(
                    {
                        "kind": "recall_hint",
                        "id": "forced_memory_missing",
                        "text": (
                            "【指定编号没有记录】\n"
                            "没有找到这个编号的记忆。不要编造；明确说没找到。"
                        ),
                    }
                )
        hits = []
        event_decision = {
            "state": "unused",
            "hits": [],
            "candidate_ids": [],
            "context_used": False,
        }
        if self._bool("inject_recall", True) and hasattr(
            self.store, "event_candidates"
        ):
            event_now = datetime.datetime.now().astimezone()
            event_decision = select_event(
                raw_text, [], recent_entries, event_now, known_people
            )
            if event_decision["state"] == "not_found":
                event_records = self.store.event_candidates()
                if len(event_records) < 1000:
                    event_records = [
                        m
                        for m in event_records
                        if self.store.injectable(m["id"])
                        and direction_ok(m, query_direction(raw_text))
                        and self.store.recall_eligible(m, raw_text)
                    ]
                event_decision = select_event(
                    raw_text,
                    event_records,
                    recent_entries,
                    event_now,
                    known_people,
                )
                semantic_query = event_decision.get("semantic_query")
                if (
                    semantic_query
                    and self._bool("semantic_enabled", True)
                    and not self._is_pure_address(semantic_query)
                ):
                    event_ranking = await asyncio.to_thread(
                        self.store.semantic_search,
                        semantic_query,
                        self.config.get("semantic_url") or "http://127.0.0.1:6193",
                        6,
                    )
                    event_direction = query_direction(semantic_query)
                    eligible_events = [
                        m
                        for m in event_records
                        if self.store.injectable(m["id"])
                        and direction_ok(m, event_direction)
                        and self.store.recall_eligible(m, semantic_query)
                    ]
                    event_decision = select_event(
                        raw_text,
                        eligible_events,
                        recent_entries,
                        event_now,
                        known_people,
                        semantic_hits=event_ranking,
                        semantic_min=float(self.config.get("semantic_min_score", 0.58)),
                        semantic_margin=float(self.config.get("semantic_margin", 0.02)),
                    )
                    self._diag(
                        {
                            "ts": datetime.datetime.now().isoformat(timespec="seconds"),
                            "query_sha1": hashlib.sha1(
                                raw_text.encode("utf-8")
                            ).hexdigest()[:16],
                            "query_len": len(raw_text),
                            "stage": "event_semantic",
                            "semantic_status": getattr(
                                self.store, "last_semantic_status", "unused"
                            ),
                            "semantic_raw_ids": [
                                item.get("id") for item in event_ranking
                            ],
                            "event_state": event_decision["state"],
                            "event_semantic_used": event_decision.get(
                                "semantic_used", False
                            ),
                            "candidate_ids": event_decision["candidate_ids"],
                        }
                    )
        if (
            self._bool("inject_recall", True)
            and (recall_info.get("explicit") or event_decision["state"] == "unused")
            and (
                recall_info.get("explicit")
                or not (vague and not (last_text and clear_context))
            )
        ):
            keywords = self._keywords(search_text)
            explicit_recall = bool(recall_info.get("explicit"))
            if explicit_recall:
                keywords = expand_keywords(keywords, raw_text)
            text_q = search_text
            qdir = query_direction(text_q)
            keyword_floor = 1 if explicit_recall else 2
            raw_keyword = self.store.recall(
                keywords,
                int(self.config.get("recall_top_k", 5))
                if not explicit_recall
                else max(20, int(self.config.get("recall_top_k", 5))),
            )
            if explicit_recall:
                alias_rows = []
                alias_ids = set()
                seen_alias_ids = {m["id"] for m in raw_keyword}
                for alias in recall_info.get("aliases", []):
                    for m in self.store.recall([alias], 20):
                        alias_ids.add(m["id"])
                        if m["id"] in seen_alias_ids:
                            continue
                        if not self.store.injectable(m["id"]):
                            continue
                        item = dict(m)
                        item["alias_query"] = alias
                        item["keyword_score"] = max(
                            int(item.get("keyword_score") or 0), 4
                        )
                        alias_rows.append(item)
                        seen_alias_ids.add(m["id"])
                for row in raw_keyword:
                    if row["id"] in alias_ids:
                        row["keyword_score"] = max(
                            int(row.get("keyword_score") or 0), 4
                        )
                raw_keyword = alias_rows + raw_keyword
            keyword_result = keyword_runtime(
                raw_keyword,
                keywords=keywords,
                explicit=explicit_recall,
                floor=keyword_floor,
                qdir=qdir,
                text_q=text_q,
                store=self.store,
                direction_ok=direction_ok,
            )
            state_blocked = keyword_result["state_blocked"]
            direction_blocked = keyword_result["direction_blocked"]
            keyword_candidates = keyword_result["candidates"]
            weak_blocked = keyword_result["weak_blocked"]
            reference_blocked = [
                m["id"]
                for m in raw_keyword
                if not self.store.recall_eligible(m, text_q)
            ]
            semantic_result = await asyncio.to_thread(
                semantic_runtime,
                store=self.store,
                text_q=text_q,
                qdir=qdir,
                semantic_url=self.config.get("semantic_url") or "http://127.0.0.1:6193",
                min_score=float(self.config.get("semantic_min_score", 0.58)),
                margin=float(self.config.get("semantic_margin", 0.02)),
                explicit=explicit_recall,
                semantic_ok=not self._is_pure_address(text_q)
                and self._bool("semantic_enabled", True),
                direction_ok=direction_ok,
                reference_blocked=reference_blocked,
            )
            sem_candidates = semantic_result["candidates"]
            sem_raw_ids = semantic_result["raw_ids"]
            semantic_trace = semantic_result["trace"]
            sem_state_blocked = semantic_result["state_blocked"]
            sem_direction_blocked = semantic_result["direction_blocked"]
            sem_below_threshold = semantic_result["below_threshold"]
            reference_blocked = semantic_result["reference_blocked"]
            sem_margin_value = semantic_result["margin_value"]
            margin_abstain = semantic_result["margin_abstain"]
            sem_min = semantic_result["min"]
            hits = primary_hits(
                sem_candidates,
                keyword_candidates,
                core_ids,
                self._group_duplicates,
            )
            hits = expand_hits(
                hits,
                store=self.store,
                core_ids=core_ids,
                keywords=keywords,
                qdir=qdir,
                text_q=text_q,
                direction_ok=direction_ok,
                proactive=self._bool("proactive_recall", True),
                days=int(self.config.get("proactive_days", 7)),
                group=self._group_duplicates,
            )
            self._diag(
                {
                    "ts": datetime.datetime.now().isoformat(timespec="seconds"),
                    "query_sha1": hashlib.sha1(raw_text.encode("utf-8")).hexdigest()[
                        :16
                    ],
                    "query_len": len(raw_text),
                    "context_supplement": bool(vague and last_text and clear_context),
                    "context_resolution": context_decision["reason"],
                    "context_kind": context_decision["kind"],
                    "keyword_raw_ids": [m["id"] for m in raw_keyword],
                    "keyword_final_ids": [m["id"] for m in keyword_candidates],
                    "state_blocked_ids": state_blocked,
                    "direction_blocked_ids": direction_blocked,
                    "weak_blocked_count": weak_blocked,
                    "semantic_status": getattr(
                        self.store, "last_semantic_status", "unused"
                    ),
                    "semantic_raw_ids": sem_raw_ids,
                    "semantic_qualified_ids": [m["id"] for m in sem_candidates],
                    "semantic_below_threshold": sem_below_threshold,
                    "reference_scope_blocked_ids": sorted(set(reference_blocked)),
                    "semantic_state_blocked": sem_state_blocked,
                    "semantic_direction_blocked": sem_direction_blocked,
                    "semantic_margin": sem_margin_value,
                    "semantic_margin_abstain": margin_abstain,
                    "pre_budget_ids": [m["id"] for m in hits],
                    "pre_budget_group_ids": [m.get("group_ids", []) for m in hits],
                }
            )
            if hits:
                quote_used = False
                for m in hits:
                    quote_text = ""
                    if quote_intent and not quote_used:
                        quote_text = self.store.exact_quote(m["id"])
                        if quote_text:
                            quote_used = True
                    units.append(
                        {
                            "kind": "memory",
                            "id": m["id"],
                            "group_ids": m.get("group_ids", []),
                            "text": (
                                "【你记得的原话】\n" + quote_text
                                if quote_text
                                else "【你记得的事】\n" + fmt(m)
                            ),
                        }
                    )

        if event_decision["state"] != "unused":
            if event_decision["state"] == "selected" and not recall_info.get(
                "explicit"
            ):
                for m in event_decision["hits"]:
                    if m["id"] not in core_ids and self.store.injectable(m["id"]):
                        hits.append(m)
                        units.append(
                            {
                                "kind": "memory",
                                "id": m["id"],
                                "text": "【你记得的事】\n[具体旧事·原话时间与范围] "
                                + fmt(m),
                            }
                        )
            else:
                units.append(
                    {
                        "kind": "recall_hint",
                        "id": "event_disambiguation",
                        "text": "【旧事尚未定位·不要补猜】\n" + event_decision["note"],
                    }
                )

        # 人物线索：只查本人私聊原消息里明确出现的人名；不推断没告诉的访客。
        person_units = []
        person_ids = []
        seen_events = set()
        names = set()
        for name in known_people:
            if name in raw_text or (clear_context and name in search_text):
                names.add(name)
        names -= {
            "你",
            "朋友",
            "那个",
            "以前",
            "现在",
            "这个",
            "什么",
            "怎么",
        }
        for name in sorted(names):
            quotes = []
            rows = self.store.person_events(
                name, 8, session_id=str(event.get_sender_id())
            )
            rows.sort(key=lambda r: int(r.get("ts") or 0))
            for row in rows:
                text = str(row.get("text") or "").strip()
                if not text or text == raw_text or (row.get("id"), text) in seen_events:
                    continue
                seen_events.add((row.get("id"), text))
                person_ids.append(row.get("id"))
                quotes.append(f"#{row.get('id')} {text}")
                if len(quotes) >= 2:
                    break
            if quotes:
                for quote in quotes:
                    source_id = quote.split(" ", 1)[0][1:]
                    person_units.append(
                        {
                            "kind": "person",
                            "id": source_id,
                            "text": "【人物历史线索·仅原消息，未推断】\n"
                            + f"- {name}：原消息 "
                            + quote,
                        }
                    )
                break
        if len(hits) < 2 and event_decision["state"] == "unused":
            person_chars = 0
            for u in person_units[:2]:
                if person_chars + len(u["text"]) + (2 if person_chars else 0) > 600:
                    continue
                person_chars += len(u["text"]) + (2 if person_chars else 0)
                units.append(u)
        person_ids = []
        if _co.uses(selected, "diary") and self._bool("inject_diary", True) and diary_requested(raw_text):
            dates = diary_dates.resolve(event.message_str or "")
            if dates:
                entries = self.store.diary_by_dates(dates)
                if entries:
                    for d in dates:
                        day = [e for e in entries if e["date"] == d]
                        for e in choose_entries(day, raw_text)[:2]:
                            units.append(
                                {
                                    "kind": "diary",
                                    "id": e.get("id"),
                                    "text": diary_text(e),
                                }
                            )
        if _co.uses(selected, "diary") and self._bool("diary_nudge", True):
            now_ts = time.time()
            hour = datetime.datetime.now().hour
            today = datetime.datetime.now().strftime("%Y-%m-%d")
            has_today = bool(self.store.diary_by_dates([today]))
            if (
                not has_today
                and hour >= 20
                and now_ts - self._last_diary_nudge > 4 * 3600
            ):
                units.append(
                    {
                        "kind": "nudge",
                        "id": "diary_nudge",
                        "text": "【日记提醒】今天还没写日记。想写就写，不想写不用写；"
                        "有值得留的用 diary_write 写今天，没有就跳过。",
                    }
                )
        if not shared or _co.uses(shared["config"], "interaction"):
            try:
                notes = await asyncio.to_thread(
                    self.experiences.select, raw_text, str(event.get_sender_id())
                )
                units.extend(self.experiences.units(notes))
                if callable(getattr(self.experiences, "adjustments", None)):
                    adjustments = await asyncio.to_thread(
                        self.experiences.adjustments,
                        raw_text,
                        str(event.get_sender_id()),
                        understanding=_hook_facts,
                    )
                    units.extend(self.experiences.adjustment_units(adjustments))
            except Exception as exc:
                logger.debug(
                    f"[novira] experience retrieval unavailable: {type(exc).__name__}"
                )
        if not shared:
            try:
                affect = getattr(self, "affect", None)
                if affect is not None and affect.enabled:
                    identity = self.experiences.identity()
                    turn = self._affect_turn(event)
                    if identity and turn:
                        topic = affect.bind_turn(turn, identity)
                        technical = any(
                            word in raw_text.lower()
                            for word in (
                                "权限",
                                "发动态",
                                "发送",
                                "删除",
                                "记忆",
                                "日记",
                                "查一下",
                                "查查",
                                "几点",
                                "多久",
                                "日期",
                                "几号",
                                "代码",
                                "报错",
                                "配置",
                                "预算",
                                "工具",
                            )
                        )
                        _inj_trace = uuid.uuid4().hex[:12]
                        _inj_ids = self._obs_from_event(event)
                        affect_units = affect.units(
                            identity,
                            topic_key=topic,
                            technical=technical,
                            trace=_inj_trace,
                            session_id=_inj_ids["session_id"],
                            message_id=_inj_ids["message_id"],
                            # 与时间块共用同一次装配的 now，跨分钟/午夜也不会不一致。
                            now=hook_now,
                        )
                        units.extend(affect_units)
                        # 权威记录在 affect.units() 里（含实际背景类型）；这里只补装配结果。
                        self._obs(
                            "final",
                            "request_built",
                            trace=_inj_trace,
                            session_id=_inj_ids["session_id"],
                            message_id=_inj_ids["message_id"],
                            detail="background_units=%d total_units=%d technical=%s"
                            % (len(affect_units or []), len(units), technical),
                            extra={
                                "unit_kinds": [
                                    str(u.get("kind")) for u in (affect_units or [])
                                ],
                                "unit_ids": [
                                    str(u.get("id")) for u in (affect_units or [])
                                ],
                            },
                        )
                    else:
                        _inj_ids = self._obs_from_event(event)
                        self._obs(
                            "inject",
                            "units_empty",
                            trace=uuid.uuid4().hex[:12],
                            session_id=_inj_ids["session_id"],
                            message_id=_inj_ids["message_id"],
                            detail="identity_or_turn_missing",
                        )
                else:
                    self._obs(
                        "inject",
                        "skipped_disabled",
                        trace=uuid.uuid4().hex[:12],
                        detail="affect_disabled",
                    )
            except (ValueError, TypeError, OSError, sqlite3.Error) as exc:
                self._obs(
                    "inject",
                    "prepare_failed",
                    trace=uuid.uuid4().hex[:12],
                    detail=type(exc).__name__,
                )
                logger.debug(
                    f"[novira] affect background unavailable: {type(exc).__name__}"
                )
        if recall_info.get("explicit") and not any(
            u.get("kind")
            in ("core", "memory", "experience", "person", "diary", "recall_hint")
            for u in units
        ):
            units.append(
                {
                    "kind": "recall_hint",
                    "id": "recall_not_found",
                    "text": (
                        "【这次没检索到可用记忆】\n"
                        "不要补造当时的话、日期或承诺。可以明确说没找到，"
                        "或问一个最小的确认问题。"
                    ),
                }
            )
        if quote_intent:
            quote_query = " ".join([t for t, _ in recent_entries] + [raw_text])
            quote_target = None
            for mid in self._last_memory_ids.get(session_key, []):
                quote_text = self.store.exact_quote(mid)
                if quote_text:
                    row = self.store.get(mid) or {"id": mid}
                    quote_target = dict(row)
                    quote_target["_quote"] = quote_text
                    break
            if quote_target is None:
                quote_rows = self.store.quote_candidates(quote_query, 5)
                quote_target = quote_rows[0] if quote_rows else None
            if quote_target:
                quote_text = quote_target.get("_quote") or self.store.exact_quote(
                    quote_target["id"]
                )
                if quote_text:
                    units = [u for u in units if u.get("kind") != "memory"]
                    units.append(
                        {
                            "kind": "memory",
                            "id": quote_target["id"],
                            "text": "【你记得的原话】\n" + quote_text,
                        }
                    )
            else:
                for unit in units:
                    if unit.get("kind") == "memory" and unit.get("id"):
                        quote_text = self.store.exact_quote(unit["id"])
                        if quote_text:
                            unit["text"] = "【你记得的原话】\n" + quote_text
                        break
        # 框架钩子这条入口不经过 reply.pipeline，拿不到那边的时间块；
        # 就在这里自己算一份，并进同一份注入预算，别让"现在几点"只在一条路上有。
        try:
            from reply import timectx as _timectx

            _last_ts = None
            _hist = self._turn_history(selected)
            if _hist is not None:
                for _h in reversed(_hist.turns(str(event.get_sender_id())) or []):
                    try:
                        _hv = float((_h or {}).get("at") or 0)
                    except (TypeError, ValueError):
                        continue
                    if _hv > 0:
                        _last_ts = _hv
                        break
            _gs, _gn = _timectx.normalize_gap(self.config.get("time_gap_hint_seconds"))
            _tinfo = _timectx.build(hook_now, _last_ts, gap_seconds=_gs, note=_gn)
            if str(_tinfo.get("text") or "").strip():
                units.insert(
                    0,
                    {
                        "kind": "time",
                        "id": "time:now",
                        "text": str(_tinfo["text"]),
                    },
                )
            else:
                self._time_unit_error = "empty_time_block"
        except Exception as exc:
            # 不许静默吞掉：钩子这条入口没有时间块，必须留下原因。
            self._time_unit_error = "%s: %s" % (type(exc).__name__, exc)
        # 他引用回复了一条旧消息：把那条消息当时有依据的感受带进来。
        # 只在能拿到真实被引用消息 ID 时才做；拿不到就不占预算。
        if not shared:
            try:
                _reply_to = ""
                try:
                    _turn_for_reply = self._affect_turn(event)
                except Exception:
                    _turn_for_reply = None
                if isinstance(_turn_for_reply, dict):
                    _reply_to = str(_turn_for_reply.get("reply_to_user_msg_id") or "")
                if _reply_to:
                    from . import recall_feelings as _recall_feelings

                    # 引用回复绑定实际平台/会话/人物，不能只给一个裸消息 ID。
                    _coords = [
                        {
                            "platform": "qq",
                            "session_id": str(identity.get("session_id") or ""),
                            "sender_id": str(identity.get("owner_id") or ""),
                            "message_id": _reply_to,
                        }
                    ]
                    _rf = _recall_feelings.recall_units(
                        self.store.db_path,
                        self.affect.scope(identity),
                        _coords,
                        now=hook_now,
                        parent_memory_id=None,
                    )
                    if _rf:
                        units.insert(1 if str(_tinfo.get("text") or "").strip() else 0, _rf)
            except Exception:
                pass
        cap = int(self.config.get("memory_injection_max_chars") or 2400)
        self._last_memory_ids[session_key] = [
            u["id"] for u in units if u.get("kind") == "memory" and u.get("id")
        ][-5:]
        provenance_error = None
        try:
            packed = compose_units(
                req,
                units,
                self.store,
                session_key,
                raw_text,
                cap,
                self._behavior_request_key(event),
                self._append,
            )
        except (OSError, ValueError, sqlite3.Error) as exc:
            provenance_error = type(exc).__name__
            logger.warning(
                f"[novira] injection provenance unavailable: {provenance_error}"
            )
            packed = pack_units(units, cap)
            trace_request(
                req,
                packed,
                self._behavior_request_key(event),
                session_key,
                raw_text,
                self._append,
            )
        # 回忆单元的最终复查：和 reply.pipeline 同一契约。
        # compose 期间事件版本可能已变，所以这里要**重建请求内容**，
        # 同时同步 accepted / dropped / chars 与追踪，而不是只改日志。
        try:
            from . import recall_feelings as _recall_final

            _scope_final = self.affect.scope(identity)
            _kept_units = []
            _dropped_units = []
            for _u in packed.get("accepted") or []:
                if _u.get("kind") != "recall_feeling":
                    _kept_units.append(_u)
                    continue
                _ok, _why = _recall_final.recheck_unit(
                    _u,
                    db_path=self.store.db_path,
                    scope=_scope_final,
                    store=self.store,
                    now=hook_now,
                )
                if _ok:
                    _kept_units.append(_u)
                else:
                    _dropped_units.append(
                        {
                            "kind": "recall_feeling",
                            "id": _u.get("id"),
                            "reason": _why or "recall_recheck_failed",
                        }
                    )
            if _dropped_units:
                _rebuilt = "\n\n".join(str(u.get("text") or "") for u in _kept_units)
                packed["accepted"] = _kept_units
                packed["dropped"] = list(packed.get("dropped") or []) + _dropped_units
                packed["chars"] = len(_rebuilt)
                packed["text"] = _rebuilt
                # 共用已验证的请求part替换，更新归属、哈希和最终来源字段。
                _rebuilt_trace = trace_request(
                    req,
                    packed,
                    self._behavior_request_key(event),
                    session_key,
                    raw_text,
                    self._append,
                )
                if _rebuilt_trace.get("reentry_skipped"):
                    # 外部改过这块时，实际保留状态交给最终观测；此处不记回想。
                    packed["accepted"] = []
        except Exception:
            pass
        try:
            self._hook_diag(
                stage="composed",
                units=len(units or []),
                accepted=[u.get("kind") for u in (packed.get("accepted") or [])],
                chars=packed.get("chars"),
                max_chars=cap,
                time_unit=any(
                    u.get("kind") == "time" for u in (packed.get("accepted") or [])
                ),
                time_error=getattr(self, "_time_unit_error", None),
            )
        except Exception:
            pass
        # 和 pipeline 同一份契约：只对**最终保留**的回忆单元记账，按请求身份幂等。
        try:
            from . import recall_feelings as _recall_kept

            for _u in packed.get("accepted") or []:
                if _u.get("kind") != "recall_feeling":
                    continue
                for _eid in _u.get("versions") or {}:
                    _recall_kept.record_recall_feeling(
                        self.store.db_path,
                        _u.get("scope_key") or self.affect.scope(identity),
                        int(_eid),
                        now=hook_now,
                        triggered_by="framework_hook",
                        request_key=str(
                            (_ids or {}).get("message_id")
                            or self._behavior_request_key(event)
                            or ""
                        ),
                    )
        except Exception:
            pass
        manifest = getattr(req, "_xiaop_injection_trace")
        manifest["provenance_error"] = provenance_error
        candidates = locals()
        manifest["selection"] = {
            k: candidates.get(k, [])
            for k in (
                "state_blocked",
                "direction_blocked",
                "sem_state_blocked",
                "sem_direction_blocked",
                "sem_below_threshold",
                "reference_blocked",
                "sem_raw_ids",
                "weak_blocked",
                "margin_abstain",
            )
        }
        manifest["selection"]["keyword_raw_ids"] = [
            m["id"] for m in candidates.get("raw_keyword", [])
        ]
        manifest["selection"]["event_state"] = event_decision["state"]
        manifest["retrieval"] = []
        selected_memory_ids = {u["id"] for u in units if u["kind"] == "memory"}
        qualified_keywords = {m["id"] for m in candidates.get("keyword_candidates", [])}
        for item in candidates.get("raw_keyword", []):
            mid = item["id"]
            reason = (
                "selected_before_budget"
                if mid in selected_memory_ids
                else "not_selected_or_slot"
            )
            for field, label in (
                ("state_blocked", "state_blocked"),
                ("direction_blocked", "direction_blocked"),
                ("reference_blocked", "scope_blocked"),
            ):
                if mid in candidates.get(field, []):
                    reason = label
                    break
            else:
                if mid in core_ids:
                    reason = "covered_by_core"
                elif mid not in qualified_keywords:
                    reason = "weak_keyword"
            manifest["retrieval"].append(
                {
                    "channel": "keyword",
                    "id": mid,
                    "score": item.get("keyword_score"),
                    "reason": reason,
                }
            )
        for entry in candidates.get("semantic_trace", []):
            entry = dict(entry)
            if entry["reason"] == "candidate":
                if float(entry.get("score") or 0) < float(
                    self.config.get("semantic_min_score", 0.58)
                ):
                    entry["reason"] = "below_threshold"
                elif candidates.get("margin_abstain"):
                    entry["reason"] = "margin_abstain"
                elif entry["id"] in core_ids:
                    entry["reason"] = "covered_by_core"
                else:
                    entry["reason"] = (
                        "selected_before_budget"
                        if entry["id"] in selected_memory_ids
                        else "not_selected_or_slot"
                    )
            manifest["retrieval"].append({"channel": "semantic", **entry})
        observed = observe_request(req)
        # Appending may fail; planned IDs must not be reported as present.
        accepted = packed["accepted"] if observed["managed_status"] == "intact" else []
        injected = [u["id"] for u in accepted if u["kind"] == "memory"]
        behavior_ids = [u["id"] for u in accepted if u["kind"] == "behavior"]
        person_ids = [u["id"] for u in accepted if u["kind"] == "person"]
        core_actual = [u["id"] for u in accepted if u["kind"] == "core"]
        experience_ids = [u["id"] for u in accepted if u["kind"] == "experience"]
        if packed["critical_overflow"]:
            logger.warning(
                "[novira] critical_overflow: core exceeds injection budget"
            )
        if any(u["kind"] == "nudge" for u in accepted):
            self._last_diary_nudge = time.time()
        bound = {
            "session": session_key,
            "trace_id": observed["trace_id"],
            "managed_status": observed["managed_status"],
            "query_sha1": hashlib.sha1(raw_text.encode("utf-8")).hexdigest()[:16],
            "hit_ids": injected,
            "person_ids": person_ids,
            "behavior_ids": behavior_ids,
            "core_ids": core_actual,
            "experience_ids": experience_ids,
            "group_ids": {
                u["id"]: u.get("group_ids", [])
                for u in accepted
                if u["kind"] == "memory"
            },
            "event_recall": event_decision["state"],
            "event_candidate_ids": event_decision["candidate_ids"],
            "event_context_used": event_decision["context_used"],
            "recall_context": context_decision["reason"],
            "context_kind": context_decision["kind"],
            "budget_chars": packed["chars"],
            "budget_max_chars": cap,
            "budget_dropped": packed["dropped"],
            "critical_overflow": packed["critical_overflow"],
        }
        setattr(req, "_novira_ctx", bound)
        key = self._behavior_request_key(event)
        if (
            (self._behavior_mode != "off" or self.experiences.enabled)
            and key and (not shared or _co.uses(shared["config"], "interaction"))
        ):
            selected = {
                "hit_ids": injected,
                "selection": behavior_ids,
                "experience_ids": experience_ids,
            }
            if shared:
                shared["interaction"] = selected
            else:
                self._behavior_inflight[key] = selected
        self._diag(
            {"event": "post_budget_injection", "stage": "on_llm_request", **bound}
        )
        self._capture_final_context(req, raw_text, injected, person_ids)

    def _behavior_request_key(self, event):
        try:
            msg_obj = getattr(event, "message_obj", None)
            mid = getattr(msg_obj, "message_id", "")
            if not mid:
                return ""
            session = (
                getattr(event, "unified_msg_origin", "")
                or f"{event.get_sender_id()}:private"
            )
            return f"{session}:{event.get_sender_id()}:{mid}"
        except Exception:
            return ""

    def _capture_final_context(self, req, raw_text, hit_ids=None, person_ids=None):
        """记录实际请求里的最终材料；不保存正文，不修改请求。"""
        parts = []
        try:
            parts = [
                str(getattr(p, "text", "") or "")
                for p in (getattr(req, "extra_user_content_parts", []) or [])
            ]
        except Exception:
            parts = []
        extra = "\n".join(parts)
        prompt = str(getattr(req, "prompt", "") or "")
        system = str(getattr(req, "system_prompt", "") or "")
        bound = getattr(req, "_novira_ctx", {}) or {}
        if hit_ids is None:
            hit_ids = bound.get("hit_ids", [])
        if person_ids is None:
            person_ids = bound.get("person_ids", [])
        snapshot = {
            "stage": "on_llm_request",
            "ts": datetime.datetime.now().isoformat(timespec="seconds"),
            "session": bound.get("session") or "",
            "query_sha1": hashlib.sha1((raw_text or "").encode("utf-8")).hexdigest()[
                :16
            ],
            "hit_ids": list(hit_ids or []),
            "person_source_ids": list(person_ids or []),
            "behavior_ids": bound.get("behavior_ids", []),
            "experience_ids": bound.get("experience_ids", []),
            "core_ids": bound.get("core_ids", []),
            "group_ids": bound.get("group_ids", {}),
            "budget_chars": bound.get("budget_chars"),
            "budget_dropped": bound.get("budget_dropped", []),
            "extra_len": len(extra),
            "extra_sha1": hashlib.sha1(extra.encode("utf-8")).hexdigest()[:16],
            "prompt_len": len(prompt),
            "system_len": len(system),
            "has_memory_marker": "【你记得的事】" in extra or "【人物历史线索" in extra,
            "trace_id": bound.get("trace_id"),
            "managed_status": bound.get("managed_status"),
        }
        self._last_llm_context = snapshot
        if self._bool("diag_enabled", True):
            self._diag({"event": "final_llm_context", **snapshot})

    @filter.on_llm_request(priority=-50000)
    async def inject_reply_persona(self, event: AstrMessageEvent, req):
        """Attach the selected persona when this plugin owns reply composition.

        Args:
            event: Current message event.
            req: Provider request being assembled.
        """

        if _co.custom(self.config):
            return
        if self._framework_hook_paused("inject_reply_persona"):
            return

        try:
            if not self._bool("enabled", True) or not event.is_private_chat():
                return
            import sys

            _here = os.path.dirname(os.path.abspath(__file__))
            if _here not in sys.path:
                sys.path.insert(0, _here)
            from reply.config import load_config as load_reply_config
            from reply.persona import MARKER, build

            cfg = load_reply_config()
            if not cfg.get("persona_enabled"):
                return
            block = build()
            if not block:
                return
            if getattr(req, "_novira_persona_added", False):
                return
            self._append(req, block)
            setattr(req, "_novira_persona_added", True)
        except Exception:
            return

    async def _remember_from_chat(self, session_key: str, turns: list[dict]):
        """对方刚交代了一件该记住的事：让原抽取队列立刻处理，不等定时。

        turns 是 history.turns() 的结果，只有 role/text/at，**不能当来源**。
        来源由 capture_turn 登记在 _buffer 里（带 user_msg_id / 会话 / 原时间）。
        所以这里不往 _buffer 里塞任何东西，只定位并唤醒。
        """
        try:
            if not self._bool("enabled", True) or not _co.extracting(self.config):
                logger.info(
                    "[novira] immediate remember skipped: auto_extract off"
                )
                return
            if self.budget is None:
                logger.info("[novira] immediate remember skipped: no budget")
                return

            buffer = getattr(self, "_buffer", None) or []
            real = real_source_turns(buffer)
            if not real:
                # 来源还没被 capture 到，不伪造；留给原接入重试
                logger.info(
                    f"[novira] immediate remember deferred: no captured source "
                    f"session={session_key}"
                )
                return

            # 定位成功：跳过 min_turns 门槛并唤醒原循环
            self._force_extract = True
            try:
                if self._extract_wake is None:
                    self._extract_wake = asyncio.Event()
                self._extract_wake.set()
            except Exception:
                pass
            logger.info(
                f"[novira] immediate remember queued: session={session_key} "
                f"buffer={len(buffer)} real={len(real)}"
            )
        except Exception as exc:
            logger.warning(
                f"[novira] immediate remember failed: {type(exc).__name__}"
            )

    async def _reply_selftest_on_start(self):
        """启动自测：跑一遍回复管线写到文件，用来在没有真实消息时验收。"""
        await asyncio.sleep(20)
        try:
            import sys

            _here = os.path.dirname(os.path.abspath(__file__))
            if _here not in sys.path:
                sys.path.insert(0, _here)
            from reply.config import load_config as load_reply_config

            cfg = load_reply_config()
            if not self._module_on("compose") or not cfg.get("selftest_on_start"):
                return
            result = await self._reply_selftest({"text": "在吗，今天累不累"})
            target = os.path.join(_here, "reply", "selftest.json")
            with open(target, "w", encoding="utf-8") as fh:
                json.dump(result, fh, ensure_ascii=False, indent=1)
            logger.info(
                f"[novira] reply selftest done: ok={result.get('ok')} "
                f"fallback={result.get('fallback')}"
            )
        except Exception as exc:
            logger.warning(
                f"[novira] reply selftest failed: {type(exc).__name__}"
            )

    async def _abilities_loop(self):
        """能力调度：发说说、改签名、逛空间。默认关闭，单步失败不影响聊天。"""
        await asyncio.sleep(120)
        while True:
            try:
                import sys

                _here = os.path.dirname(os.path.abspath(__file__))
                if _here not in sys.path:
                    sys.path.insert(0, _here)
                from abilities import Abilities
                from abilities.scheduler import run_once

                # 每次重读配置：改了 abilities_config.json 不用重启进程
                if not self._module_on("qq") or not self._bool("enabled", True):
                    await asyncio.sleep(30)
                    continue
                abilities = Abilities(self)
                self._abilities = abilities
                if abilities.enabled:
                    await run_once(abilities, guard=_coord.Automatic(self))
            except Exception as exc:
                logger.warning(
                    f"[novira] abilities tick failed: {type(exc).__name__}"
                )
                _lh.fail("abilities", exc)
            finally:
                _lh.beat("abilities", 900)
            await asyncio.sleep(900)

    @filter.event_message_type(filter.EventMessageType.ALL, priority=-20000)
    async def poke_handler(self, event: AstrMessageEvent):
        """被戳一戳时：反戳、跟戳或说一句话；这是通知事件不是文本，默认关闭。"""
        try:
            import sys

            _here = os.path.dirname(os.path.abspath(__file__))
            if _here not in sys.path:
                sys.path.insert(0, _here)
            from abilities import Abilities, parse_poke

            if parse_poke(event) is None:
                return
            if not self._module_on("qq"):
                return
            abilities = getattr(self, "_abilities", None)
            if abilities is None:
                abilities = Abilities(self)
                self._abilities = abilities
            if not abilities.enabled:
                return
            abilities.attach(event)
            async for item in abilities.handle_poke(event):
                if item is not None:
                    yield item
        except Exception as exc:
            logger.warning(f"[novira] poke handler failed: {type(exc).__name__}")

    async def _group_should_speak(
        self, event: AstrMessageEvent, text: str, cfg: dict, provider
    ) -> bool:
        """群里这句要不要接；四档各按自己的规则来。

        mention：只认 @ 和叫她名字
        ask：问句也接
        smart：问句 + 5 分钟内刚接过话也接
        understand：把现场交给她，跟人设走（可能话多也可能话少）
        """
        if str(self.config.get("group_reply_mode", "smart")).lower() == "understand":
            return bool(getattr(event, "_novira_scene", ""))
        # Only the explicit rule-based modes bypass scene understanding.
        try:
            from astrbot.api.message_components import At

            self_id = str(getattr(event.message_obj, "self_id", "") or "")
            for comp in getattr(event.message_obj, "message", []) or []:
                if isinstance(comp, At) and str(getattr(comp, "qq", "")) == self_id:
                    return True
        except Exception:  # noqa: BLE001
            pass
        if any(n and str(n) in text for n in self._group_names()):
            return True

        mode = str(self.config.get("group_reply_mode", "smart") or "smart").lower()
        if mode == "mention":
            return False

        # 2 问句：句末问号，或带疑问词
        asked = bool(
            re.search(
                r"[?？]\s*$|吗|什么|怎么|为什么|为啥|哪|谁|是不是|要不要|好不好",
                str(text or ""),
            )
        )
        if mode == "ask":
            if asked:
                return True
            logger.info("[novira] 群聊 ask 档：这句不是问句，不接")
            return False

        # 3 smart：问句，或 5 分钟内刚接过话
        if mode == "smart":
            if asked:
                return True
            last = getattr(self, "_room_sent_at", {}).get(str(event.get_group_id()), 0)
            if last and (time.time() - last) <= 300:
                return True
            logger.info("[novira] 群聊 smart 档：不问、也不在 5 分钟内，不接")
            return False

        return False

    async def _read_room(self, events):
        from .reply.group_judge import process

        if self._bool("enabled", True) and _co.final_speaker(
            _sharing.for_event(self, events[0]), False
        ) == "star":
            await process(self, events)

    def _group_names(self) -> list[str]:
        raw = self.config.get("group_names", "")
        if isinstance(raw, str):
            return [x for x in __import__("re").split(r"[,，、\s]+", raw) if x]
        return [str(x) for x in (raw or []) if str(x).strip()]

    async def _draw_caption(self, provider, text: str, ok: bool = True) -> str:
        """画完之后她说的那一句。

        ok=False 时说的是"没画成"。以前这里不管画没画成，都按"刚画完"写，
        于是上游 403、或者压根没授权的时候，她会说「你看，这是我画的」——
        手上什么都没有，就是撒谎。
        """
        try:
            if not ok:
                prompt = (
                    "你让你画一张，但这次没画成（原因不必细说，也别报错代码）。\n"
                    "用一句话跟他说，像「没画成，等会儿再试」这样，自然、口语。\n"
                    "绝对不要说已经画好、不要让他去看、不要说「我画的」。\n"
                    "10 到 30 字。只输出这句话。"
                )
                resp = await provider.text_chat(
                    prompt=prompt,
                    contexts=[],
                    system_prompt=__import__("identity_who").persona_prompt()
                    + "\n\n"
                    + "按当前角色的人设，刚想给他画一张但没成，正在跟他说一句。只输出一句话。",
                )
                line = str(getattr(resp, "completion_text", "") or "").strip()
                return line[:60]

            is_selfie = any(word in text for word in ("自拍", "拍一张", "拍张", "拍照"))
            if is_selfie:
                lead = "你刚给自己拍了一张自拍。照片里的人就是你本人，是你自己拍的。"
                ask = "用一句话说给你听，像把自拍发给他那样，自然、口语。"
            else:
                lead = (
                    "现在只是画图请求已经提交，图未必发到了他手上。"
                    "别把这件事说成你已经亲手画完、也别催他去看。"
                )
                ask = "用一句话说给你听，像你正打算画、或者刚画完在等他的反应，自然、口语。"
            prompt = (
                f"{lead}\n{ask}\n"
                "不要声称「已经发给你了」；说「我画一张」「画好了你看看」都可以，"
                "但不能讲成他手上已经有了。\n"
                "不许出现「生成」「图片」「AI」「模型」「提示词」「接口」。\n"
                "15 到 40 字。只输出这句话。"
            )
            resp = await provider.text_chat(
                prompt=prompt,
                contexts=[],
                system_prompt=__import__("identity_who").persona_prompt()
                + "\n\n"
                + "按当前角色的人设，刚亲手画完/拍完一张自己的画，正在拿给你看。只输出一句话。",
            )
            line = str(getattr(resp, "completion_text", "") or "").strip()
            return line[:60]
        except Exception:
            return ""

    async def _choose_references(self, target, text: str):
        """她要画的时候，自己决定带哪几张参考图。

        以前这里是正则：文字里出现「你在/你的脸」才用锚定，
        「你和你」这种就漏了，于是她的脸没对上、他更没有。
        现在把清单摊开给她——每张是谁、什么时候存的——让她自己挑。

        Returns:
            (逗号分隔的 id 串, 一句话理由)。拿不到判断就返回空串，走原来的兜底。
        """
        try:
            facts = str(target.references.describe() or "").strip()
        except Exception:
            return "", ""
        if not facts:
            return "", "手上没有参考图"
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return "", ""
        prompt = (
            "他要你画图，原话是：%s\n\n"
            "你手上这些参考图：\n%s\n\n"
            "决定这次带哪几张，让画面上出现的脸对得上。\n"
            "画面上有谁就带谁；他明确说不用参考、或者画面上没有这些人，就空着。\n"
            '只输出 JSON：{"ids": ["ref_xxxx"], "why": "一句话"}'
        ) % (str(text)[:120], facts)
        try:
            resp = await provider.text_chat(
                prompt=prompt,
                contexts=[],
                system_prompt="你在决定画画时带哪几张参考图。只输出紧凑 JSON。",
            )
            raw = str(getattr(resp, "completion_text", "") or "")
        except Exception:
            return "", ""
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            return "", ""
        try:
            import json as _jj

            data = _jj.loads(match.group(0))
        except ValueError:
            return "", ""
        ids = [str(x).strip() for x in (data.get("ids") or []) if str(x).strip()]
        return ",".join(ids[:3]), str(data.get("why") or "")[:60]

    def _remember_side_line(self, line, session_key, event):
        """插件自己代她发出去的那一句，也要进她自己的对话记录。

        存图 / 画图这两句是 context.send_message 直接发的，以前没写进 history。
        下一轮她的上下文里没有这句话，他会问「你刚才不是说了吗」，
        她只能否认——看着像不认账，其实是记录里真没有。
        """
        body = str(line or "").strip()
        if not body or not session_key:
            return
        at = time.time()
        try:
            from reply.history import History as _H

            hist = getattr(self, "history", None) or _H()
            hist.append(session_key, "assistant", body, at)
            hist.save()
        except Exception:
            pass
        try:
            from .store.archive import record as _arc

            kind = "private" if event.is_private_chat() else "group"
            _arc(self.store, session_key, "assistant", body, at, kind=kind)
        except Exception:
            pass

    async def _draw_if_requested(self, event: AstrMessageEvent, text: str):
        """要画图就把活转给 xiaop_image 插件，它自己生成并发送图片。

        main 这边不做任何「要不要画」的词表判断：
        判断权交给生图插件的语义判断（它带上下文看他的话），它说要才画。
        """
        try:
            from astrbot.core.star.star import star_map

            target = None
            for meta in star_map.values():
                if getattr(meta, "name", "") == "xiaop_image":
                    target = getattr(meta, "star_cls", None)
                    break
        except Exception:
            target = None
        if target is None or not hasattr(target, "draw_image"):
            return None

        judge = getattr(target, "_wants_image", None)
        if judge is not None:
            try:
                if not await judge(event):
                    return None
            except Exception:
                return None

        try:
            picked, why = await self._choose_references(target, text)
            try:
                import json as _dj

                import paths as _dp

                _rec = os.path.join(str(_dp.PLUGIN_DATA_DIR), "draw_decisions.jsonl")
                with open(_rec, "a", encoding="utf-8") as _fh:
                    _fh.write(
                        _dj.dumps(
                            {
                                "at": time.time(),
                                "text": text[:80],
                                "refs": picked,
                                "why": why,
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
            except Exception:
                pass
            if picked:
                logger.info(f"[novira] 她挑了参考图：{picked}（{why[:30]}）")

            self._draw_attempted_turn = True
            self._last_draw_at = time.time()
            result = str(
                await target.draw_image(event, prompt=text, reference_ids=picked)
            )
            # 成没成：失败就记下来，他紧接着说「再试一次」时接得住
            self._last_draw_failed = any(
                mark in result
                for mark in (
                    "rejected",
                    "未确认",
                    "没有成功",
                    "失败",
                    "http_4",
                    "http_5",
                    "moderation",
                )
            )
            return result
        except Exception as exc:
            logger.warning(
                f"[novira] draw delegate failed: {type(exc).__name__}: {exc}"
            )
            return None

    def _unified_speech_enabled(self) -> bool:
        """Master switch for the shared star speaking layer."""
        try:
            from reply.config import load_config as _load_reply_config

            return bool(_load_reply_config().get("unified_speech", True))
        except Exception:
            return True

    def _unified_speech_receives(self, req) -> bool:
        """Whether this request should receive the shared speech prompts."""
        if not self._unified_speech_enabled():
            return False
        try:
            from reply.config import load_config as _load_reply_config

            cfg = _load_reply_config()
            plugin_id = str(getattr(req, "_plugin_id", "") or "")
            if not plugin_id and not bool(cfg.get("unified_speech_agent", True)):
                return False
            raw = str(cfg.get("unified_speech_exclude") or "")
            excluded = {
                part.strip()
                for part in __import__("re").split(r"[,，\s]+", raw)
                if part.strip()
            }
            if excluded and (plugin_id in excluded or "agent" in excluded and not plugin_id):
                return False
            return True
        except Exception:
            return True

    def _energy_layer_enabled(self) -> bool:
        """Whether the optional energy/sleep layer exists for this turn."""
        try:
            import energy as _energy

            if not _energy.config().get("enabled", True):
                return False
        except Exception:
            pass
        return _co.sleep_enabled(_sharing.resolve(self))

    async def _shared_energy_sleep_gate(self, event, text: str) -> bool:
        """Apply the same optional energy/sleep silence rule to any speaker."""
        if not _co.sleep_enabled(_sharing.resolve(self, event)) or not _co.energy_available():
            return False
        try:
            if not event.is_private_chat():
                return False
            if str(event.get_sender_id()) != str(
                self.config.get("owner_id") or _owner_id()
            ):
                return False
        except Exception:
            return False
        try:
            from . import sleep_cycle as _sl

            now = time.time()
            sleep_event = _sl.observe(self.store.db_path, now)
            if sleep_event:
                await self._remember_sleep_event(
                    str(sleep_event.get("kind") or ""),
                    float(sleep_event.get("at") or now),
                )
            if not _sl.settings().get("sleep_silence_enabled", True):
                return False
            plan = _sl.silence_plan(self.store.db_path, now)
            if not plan.get("silent"):
                return False
            _sl.note_silent(
                self.store.db_path,
                now,
                float(plan.get("p") or 0),
                str(plan.get("why") or ""),
            )
            logger.info(f"[novira] 睡着了没回：{plan.get('why')}")
            try:
                session_key = str(event.get_sender_id())
                if self._module_on("history") and not getattr(event, "_xiaop_batch_events", ()):
                    self.history.append(
                        session_key,
                        "user",
                        text,
                        now,
                        meta={
                            "silent": True,
                            "umo": str(event.unified_msg_origin),
                        },
                    )
                    self.history.save()
                    from .store import archive as _archive

                    _archive.record(
                        self.store,
                        session_key,
                        "user",
                        text,
                        now,
                        kind="private",
                        meta={"silent": True, "platform": "qq"},
                    )
            except Exception as exc:
                logger.warning(
                    f"[novira] silent record failed: {type(exc).__name__}"
                )
            event.stop_event()
            return True
        except Exception as exc:
            logger.warning(
                f"[novira] shared sleep gate failed: {type(exc).__name__}"
            )
            return False

    @filter.on_llm_tool_respond()
    async def record_shared_tool_receipt(
        self, event: AstrMessageEvent, tool, tool_args=None, tool_result=None
    ):
        """Record generic action receipts for whichever speaker used a tool."""
        try:
            if getattr(tool_result, "isError", False):
                return
            name = str(getattr(tool, "name", "") or "")
            mapping = {
                "send_meme": ("image",),
                "save_meme": ("file",),
                "save_image": ("file",),
                "draw_image": ("draw",),
                "speak_aloud": ("voice",),
            }
            kinds = mapping.get(name, ())
            if not kinds:
                return
            receipts = getattr(event, "_novira_tool_receipts", None)
            if not isinstance(receipts, dict):
                receipts = {}
                event._novira_tool_receipts = receipts
            # A tool can return a normal string describing failure or refusal.
            confirmed = (getattr(event, "_nebula_media", {}) or {}).get("receipts", {})
            for kind in kinds:
                if confirmed.get(kind) is True:
                    receipts[kind] = True
        except Exception:
            pass

    async def _retry_shared_speech(self, event, reason: str, fallback: str) -> str:
        """One automatic regeneration for a speaker that exposes a simple provider request."""
        try:
            ctx = getattr(event, "_novira_speak_request", None)
            if not isinstance(ctx, dict):
                return fallback
            if ctx.get("has_tools"):
                return fallback
            provider = ctx.get("provider")
            req = ctx.get("req")
            if provider is None or req is None:
                return fallback
            prompt = str(getattr(req, "prompt", "") or "")
            if not prompt:
                return fallback
            correction = (
                "刚才生成的最终回复有问题："
                + reason
                + "。请只重新输出这一轮最终要发的话，不要解释原因，不要输出分析，不要重复旧问题。"
            )
            contexts = list(getattr(req, "contexts", ()) or [])
            resp = await asyncio.wait_for(
                provider.text_chat(
                    prompt=prompt + "\n\n" + correction,
                    contexts=contexts,
                    system_prompt=str(getattr(req, "system_prompt", "") or ""),
                ),
                timeout=15,
            )
            candidate = str(getattr(resp, "completion_text", "") or "").strip()
            if not candidate:
                return fallback
            from .style_guard import drop_terms, guard_response

            safe, _action, _hits = guard_response(candidate)
            if safe is None:
                return fallback
            safe = drop_terms(safe)
            return safe.strip() or fallback
        except Exception:
            return fallback

    @filter.on_decorating_result()
    async def guard_shared_speaker_result(self, event: AstrMessageEvent):
        """Run the shared speech guard for non-star final speakers."""
        try:
            if not _co.uses(_sharing.for_event(self, event), "compose") or not self._bool("enabled", True) or not self._unified_speech_enabled():
                return
            if getattr(event, "_novira_reply_owner", "") == "plugin":
                return
            from astrbot.api.message_components import Plain
            from . import followup as _fu

            if not event.is_private_chat():
                result = event.get_result()
                if result is not None and getattr(result, "chain", None) and all(
                    isinstance(component, Plain) for component in result.chain
                ):
                    text = "".join(str(component.text or "") for component in result.chain)
                    if _fu.find_promise(text) and not getattr(
                        event, "_novira_followup_queued", ""
                    ):
                        fixed = _fu.remove_promises(text)
                        if not fixed.strip():
                            event.clear_result()
                        else:
                            result.chain[:] = [Plain(fixed)]
                        logger.info(
                            "[xiaop_memory] 共享说话层没有私聊行动回执，已改口：%s",
                            text[:40],
                        )
                return
            if str(event.get_sender_id()) != str(
                self.config.get("owner_id") or _owner_id()
            ):
                return
            result = event.get_result()
            if result is None or not getattr(result, "chain", None):
                return
            from .style_guard import drop_terms, guard_response

            if not all(isinstance(component, Plain) for component in result.chain):
                return
            text = "".join(str(component.text or "") for component in result.chain)
            if _fu.find_promise(text) and not getattr(
                event, "_novira_followup_queued", ""
            ):
                fixed = _fu.remove_promises(text)
                if not fixed.strip():
                    event.clear_result()
                    return
                text = fixed
                result.chain[:] = [Plain(fixed)]
            guarded, action, _hits = guard_response(text)
            failure = ""
            if guarded is None:
                failure = "套话或模板句"
                guarded = ""
            else:
                trimmed = drop_terms(guarded)
                if trimmed != guarded:
                    failure = "明确禁词"
                if action != "unchanged":
                    failure = failure or "套话或模板句"
                guarded = trimmed

            try:
                from .reply.pipeline import claim_guard

                provider = self.context.get_using_provider()
                if provider is not None and guarded.strip():
                    turns = self._turn_history(_sharing.for_event(self, event)).turns(str(event.get_sender_id()), 6)
                    receipts = getattr(event, "_novira_tool_receipts", {}) or {}
                    guarded, claims = await claim_guard(
                        guarded,
                        receipts,
                        provider,
                        str(getattr(event, "message_str", "") or ""),
                        turns,
                    )
                    if claims:
                        failure = failure or "动作声明没有实际回执"
            except Exception:
                pass

            if failure:
                guarded = await self._retry_shared_speech(event, failure, guarded)
            if not str(guarded or "").strip():
                event.clear_result()
                return
            if guarded != text:
                result.chain[:] = [Plain(guarded)]
        except Exception:
            pass

    @staticmethod
    def _ack_contact(event, session_key):
        try:
            from proactive.state import acknowledge_reply

            if session_key == str(getattr(event, "get_self_id", lambda: "")()):
                return 0
            now = time.time()
            message = getattr(event, "message_obj", None)
            stamp = float(getattr(message, "timestamp", None) or now)
            if stamp > 1e12:
                stamp /= 1000
            return acknowledge_reply(session_key, min(stamp, now))
        except (ImportError, OSError, ValueError, TypeError, OverflowError) as exc:
            logger.warning("[novira] Contact acknowledgement failed: %s", type(exc).__name__)
            return 0

    @filter.event_message_type(filter.EventMessageType.ALL, priority=-10000)
    async def reply_handler(self, event: AstrMessageEvent):
        """收到私聊消息时：把相邻几条合在一起读，再串行生成回复，避免打断和抢话。"""
        from reply.config import load_config

        from .reply.turn_queue import ReadingQueue

        cfg = load_config()
        _final_speaker_private = self.config.get("final_speaker_private", "自动")
        _final_speaker_group = self.config.get("final_speaker_group", "自动")
        selection = (_sharing.for_event(self, event) if _co.custom(self.config) else self.config)
        final_speaker = _co.final_speaker(
            selection, bool(event.is_private_chat())
        )
        # A genuine private response counts even when another plugin writes the reply.
        if (self._bool("enabled", True) and _co.uses(selection, "proactive")
                and event.is_private_chat()):
            sid = str(event.get_sender_id() or "")
            allowed = {str(x) for x in (cfg.get("allow_users") or [])}
            content = getattr(getattr(event, "message_obj", None), "message", None)
            if sid and (not allowed or sid in allowed) and (str(event.message_str or "").strip() or content):
                event._novira_missed = self._ack_contact(event, sid)
        if final_speaker == "agent":
            if _co.custom(selection) and self._bool("enabled", True):
                try:
                    if await self._shared_energy_sleep_gate(
                        event, str(event.message_str or "")
                    ):
                        return
                except Exception as exc:
                    logger.warning(
                        f"[novira] shared gate failed: {type(exc).__name__}"
                    )
            return
        if not self._bool("enabled", True) or not cfg.get("reply_enabled"):
            return
        if not event.is_private_chat():
            mode = str(self.config.get("group_reply_mode") or "smart").lower()
            if mode != "understand":
                event._novira_reply_owner = "plugin"
                return await self._reply_turn(event)
            gid = str(event.get_group_id() or "")
            groups = {str(x) for x in (cfg.get("group_allow") or [])}
            if not gid or not cfg.get("group_reply_enabled") or (groups and gid not in groups):
                return
            event._novira_reply_owner = "plugin"
            rooms = getattr(self, "_room_queue", None)
            if rooms is None:
                rooms = self._room_queue = ReadingQueue(quiet_seconds=1.8, max_seconds=5)
            try:
                await rooms.submit((str(event.unified_msg_origin), gid), event, self._read_room)
            except Exception as exc:
                logger.warning("Group reading failed: %s", type(exc).__name__)
            return
        sender = str(event.get_sender_id())
        allowed = {str(x) for x in (cfg.get("allow_users") or [])}
        if allowed and sender not in allowed:
            return
        from astrbot.api.message_components import Forward, Image, Nodes, Record, Reply

        components = getattr(event.message_obj, "message", None) or []
        if not str(event.message_str or "").strip() and not any(
            isinstance(c, (Image, Record, Reply, Forward, Nodes)) for c in components
        ):
            return
        event._novira_reply_owner = "plugin"
        try:
            _quiet = max(
                0.0, min(15.0, float(cfg.get("private_quiet_seconds", 0) or 0))
            )
        except (TypeError, ValueError):
            _quiet = 0.0
        queue = getattr(self, "_reading_queue", None)
        if queue is None:
            queue = self._reading_queue = ReadingQueue(
                quiet_seconds=_quiet, max_seconds=15.0
            )
        else:
            queue.quiet_seconds = _quiet
            queue.max_seconds = 15.0
        key = (str(getattr(event, "unified_msg_origin", "") or ""), sender)
        try:
            owner = str(self.config.get("owner_id") or _owner_id())
            with _coord.dialogue(self, owner and sender == owner):
                handled = await queue.submit(key, event, self._reply_batch)
            if handled:
                event.stop_event()
        except Exception as exc:  # noqa: BLE001 - Isolate the public queue boundary.
            logger.warning("Private reading queue failed: %s", type(exc).__name__)
            event.stop_event()

    async def _reply_batch(self, events):
        """Process one burst while retaining original evidence per message.

        Args:
            events: Ordered original events belonging to one private session.

        Returns:
            Whether the original handler took ownership of this turn.
        """
        from reply import silence_once

        from .reply.turn_queue import combine

        is_batch = len(events) > 1
        if _co.uses(_sharing.for_event(self, events[0]), "interaction") and len(events) > 1 and silence_once.should_skip(
            self.store.db_path, str(events[0].get_sender_id())
        ):
            await self._reply_turn(events[0])
            events = events[1:]
        from .reply.turn_queue import ReadingBatch
        event = combine(events)
        if len(events) > 1:
            self._archive_burst(events)
        draft = events if isinstance(events, ReadingBatch) else None
        try:
            await self._reply_turn(event, draft=draft)
            if draft and draft.extra:
                # First-pass admissions already ran. Only admit the new arrivals;
                # reconstruct the common input after the admission gates.
                self._archive_burst(([] if is_batch else list(events)) + draft.extra)
                await self._reply_turn(combine(draft.extra), prefix=draft)
                return True
            return is_batch or bool(event.is_stopped())
        finally:
            if draft:
                draft.locked = True

    def _archive_burst(self, events):
        """Write individual original IDs, never a fabricated merged source."""
        if _co.uses(_sharing.for_event(self, events[0]), "history"):
            from .store.archive import record

            for original in events:
                msg = original.message_obj
                stamp = getattr(msg, "timestamp", None)
                at = float(stamp) if isinstance(stamp, (int, float)) else time.time()
                meta = {
                    "message_id": str(getattr(msg, "message_id", "") or ""),
                    "user_msg_id": str(getattr(msg, "message_id", "") or ""),
                    "sender_id": str(original.get_sender_id()),
                    "user_sender_id": str(original.get_sender_id()),
                    "session_kind": "private",
                    "umo": str(original.unified_msg_origin),
                    "original_text": str(original.message_str or ""),
                    "media_refs": [
                        str(getattr(c, "url", None) or getattr(c, "file", None))
                        for c in (getattr(msg, "message", None) or [])
                        if getattr(c, "url", None) or getattr(c, "file", None)
                    ],
                    "occurred_at": datetime.datetime.fromtimestamp(at)
                    .astimezone()
                    .isoformat()
                    if stamp is not None
                    else None,
                }
                body = str(original.message_str or "").strip()
                if not body:
                    body = "（收到图片或附件，内容见原消息）"
                self.history.append(
                    str(original.get_sender_id()), "user", body, at, meta=meta
                )
                source_row = self.history.data[str(original.get_sender_id())][-1]
                if source_row.get("message_id") == meta["message_id"]:
                    source_row["original_text"] = str(original.message_str or "")
                    source_row["media_refs"] = meta["media_refs"]
                record(
                    self.store,
                    str(original.get_sender_id()),
                    "user",
                    body,
                    at,
                    kind="private",
                    meta=meta,
                )
            self.history.save()
            logger.info("Private burst collected: messages=%d", len(events))

    async def _reply_turn(self, event: AstrMessageEvent, *, draft=None, prefix=None):
        """Run the existing understanding, tool and send path for one reading turn.

        Args:
            event: Singleton original event or a source-preserving burst copy.
        """
        _route = None
        _media_state = {}
        try:
            event._novira_reply_owner = "plugin"
            try:
                self._resolve_user_waiting(event, str(event.message_str or ""))
            except Exception:
                pass
            if not self._bool("enabled", True):
                return
            import sys

            _here = os.path.dirname(os.path.abspath(__file__))
            if _here not in sys.path:
                sys.path.insert(0, _here)
            from .reply import pipeline
            from reply.config import load_config as load_reply_config
            from reply.history import History

            cfg = load_reply_config()
            if not cfg.get("reply_enabled"):
                return
            selected = _sharing.for_event(self, event)
            off = _co.disabled(selected)
            history = self._turn_history(selected)
            persist_history = "history" not in off
            understand = "understanding" not in off
            assess = understand or (_co.mood_enabled(selected) and self._emotion_active())
            _follow_promises = _co.uses(selected, "promises")

            text = (event.message_str or "").strip()
            provider = self.context.get_using_provider()
            group_id = ""
            try:
                group_id = str(event.get_group_id() or "")
            except Exception:
                group_id = ""
            # 这一轮从什么时候开始：画图记号要跟它比
            _turn_started_at = time.time()
            logger.info(
                f"[novira] reply_handler entered: sender={event.get_sender_id()} "
                f"group={group_id} private={not group_id} text={text[:24]!r}"
            )
            # 他亲口说了"下一句别回"：这一轮照常回，下一条消息不接（只这一次）。
            # 不是写死的规则，是他当场交代的，所以她得听。
            if not group_id:
                try:
                    import reply.silence_once as _so

                    _uid = str(event.get_sender_id())
                    if "interaction" not in off and _so.should_skip(self.store.db_path, _uid):
                        _so.clear(self.store.db_path, _uid)
                        if persist_history:
                            try:
                                from .reply.history import History as _H

                                _hist = getattr(self, "history", None) or _H()
                                _hist.load()
                                msg = event.message_obj
                                stamp = getattr(msg, "timestamp", None)
                                at = (
                                    float(stamp)
                                    if isinstance(stamp, (int, float))
                                    else time.time()
                                )
                                meta = {
                                    "message_id": str(getattr(msg, "message_id", "") or ""),
                                    "sender_id": _uid,
                                    "user_sender_id": _uid,
                                    "original_text": str(event.message_str or ""),
                                    "umo": str(event.unified_msg_origin),
                                    "session_kind": "private",
                                }
                                _hist.append(_uid, "user", text, at, meta=meta)
                                _hist.save()
                                from .store.archive import record

                                record(
                                    self.store,
                                    _uid,
                                    "user",
                                    text,
                                    at,
                                    kind="private",
                                    meta=meta,
                                )
                            except Exception:
                                pass
                        logger.info(
                            "[novira] 他说过下一句别回，这条不回：%s" % text[:20]
                        )
                        event.stop_event()
                        return
                except Exception:
                    pass

            # 他说要忙一阵：她不调工具也要记下来（否则"别打扰"等于没上线）
            is_owner_private = (
                not group_id
                and event.is_private_chat()
                and str(event.get_sender_id())
                == str(self.config.get("owner_id") or _owner_id())
            )
            if is_owner_private and ("interaction" not in off or "proactive" not in off):
                self._contact_pending = getattr(self, "_contact_pending", 0) + 1
                try:
                    await self._detect_busy_window(text, selected=selected)
                except Exception as exc:
                    logger.warning("Contact decision unavailable: %s", type(exc).__name__)
                finally:
                    self._contact_pending -= 1

            # 准入放在最前面：画图、图片理解都会花钱和调能力，不能先做再判断
            if not group_id:
                uid = str(event.get_sender_id())
                allow = {str(x) for x in (cfg.get("allow_users") or [])}
                if allow and uid not in allow:
                    return
                session_key = uid
                if is_owner_private and _follow_promises:
                    try:
                        from . import wish

                        completed = await wish.mark_fulfilled(
                            self.store.db_path,
                            text,
                            provider,
                            recent=history.turns(session_key, 6),
                        )
                        if completed:
                            logger.info(
                                "[novira] Confirmed fulfilled wish IDs: %s",
                                completed,
                            )
                    except Exception as exc:
                        logger.warning(
                            "[novira] Wish assessment skipped: %s",
                            type(exc).__name__,
                        )

                # 记下这个私聊的地址：醒来/睡前那两句要知道往哪儿发
                try:
                    _umo = str(getattr(event, "unified_msg_origin", "") or "")
                    if _umo and is_owner_private and "proactive" not in off:
                        import paths as _paths_for_umo

                        _p = os.path.join(
                            str(_paths_for_umo.PLUGIN_DATA_DIR), "last_umo.json"
                        )
                        os.makedirs(os.path.dirname(_p), exist_ok=True)
                        with open(_p, "w", encoding="utf-8") as _fh:
                            json.dump({"umo": _umo, "at": time.time()}, _fh)
                except Exception:
                    pass
                # 她自己的作息 + 睡着时要不要装没看见
                try:
                    from . import sleep_cycle as _sl

                    _has_energy = "sleep" not in off and self._energy_layer_enabled()
                    _ev2 = _sl.observe(self.store.db_path, time.time()) if _has_energy else None
                    if _ev2:
                        await self._remember_sleep_event(
                            str(_ev2.get("kind") or ""),
                            float(_ev2.get("at") or time.time()),
                        )
                    if _has_energy and _sl.settings().get("sleep_silence_enabled", True):
                        _plan = _sl.silence_plan(self.store.db_path, time.time())
                        if _plan.get("silent"):
                            _coord.log("reply", "skipped", "asleep")
                            _sl.note_silent(
                                self.store.db_path,
                                time.time(),
                                float(_plan.get("p") or 0),
                                str(_plan.get("why") or ""),
                            )
                            logger.info(
                                f"[novira] 睡着了没回：{_plan.get('why')}"
                            )
                            # 不回，但他的话要记下来：不然她一醒就问"醒了没"，
                            # 像没看见他几小时前说过什么。
                            try:
                                _sess_for_silent = (
                                    str(event.get_sender_id())
                                    if event.is_private_chat()
                                    else "group:" + str(event.get_group_id())
                                )
                                if persist_history and not getattr(event, "_xiaop_batch_events", ()):
                                    self.history.append(
                                        _sess_for_silent,
                                        "user",
                                        text,
                                        time.time(),
                                        meta={
                                            "silent": True,
                                            "umo": str(event.unified_msg_origin),
                                        },
                                    )
                                    self.history.save()
                                    from .store import archive as _archive

                                    _archive.record(
                                        self.store,
                                        _sess_for_silent,
                                        "user",
                                        text,
                                        time.time(),
                                        kind="private"
                                        if event.is_private_chat()
                                        else "group",
                                        meta={"silent": True, "platform": "qq"},
                                    )
                            except Exception as _exc:  # noqa: BLE001
                                logger.warning(
                                    f"[novira] silent record failed: {type(_exc).__name__}"
                                )
                            event.stop_event()
                            return
                except Exception as exc:
                    logger.warning(
                        f"[novira] sleep gate failed: {type(exc).__name__}"
                    )
            else:
                if not cfg.get("group_reply_enabled"):
                    return
                gid = str(event.get_group_id())
                groups = {str(x) for x in (cfg.get("group_allow") or [])}
                if groups and gid not in groups:
                    return
                if not await self._group_should_speak(event, text, cfg, provider):
                    return
                session_key = "group:" + gid

                # 群聊记录（默认关闭）：先把"谁在群里说了什么"记下来，
                # 否则她的记忆没有"人"这一维，必然把别人的话算到你头上。
                if persist_history and self._bool("group_record_enabled", False) and not getattr(
                    event, "_novira_row", {}
                ).get("recorded"):
                    try:
                        from . import group_intake as _gi

                        await asyncio.to_thread(
                            _gi.record, self.store,
                            platform="qq",
                            group_id=str(gid),
                            sender_id=str(event.get_sender_id() or ""),
                            sender_name=str(
                                getattr(event, "get_sender_name", lambda: "")() or ""
                            ),
                            message_id=str(
                                getattr(
                                    getattr(event, "message_obj", None),
                                    "message_id",
                                    "",
                                )
                                or ""
                            ),
                            text=text,
                            occurred_at=getattr(event.message_obj, "timestamp", None),
                        )
                    except Exception:
                        pass

            # 准入过了才处理「没有可用模型」这件事：
            # 原来这段在准入之前就往外发消息，等于没准入也会有外部动作。
            if provider is None:
                logger.warning("[novira] reply skipped: no provider")
                try:
                    await self.context.send_message(
                        event.unified_msg_origin,
                        MessageChain().message("在呢，刚才卡了一下"),
                    )
                    event.stop_event()
                except Exception:
                    pass
                return

            # 画图不再由这里替她判断：她自己用 draw_image 或外部画图工具决定。
            drawn = None
            if drawn:
                event.stop_event()
                logger.info(f"[novira] draw delegated: {drawn[:40]}")
                # 画图到底成了没有：这段话里全是"未确认 / 没有成功 / rejected"
                # 这种词的时候，她还按"画好了"说话，就是在撒谎。
                _bad = (
                    "未确认",
                    "没有成功",
                    "rejected",
                    "失败",
                    "http_4",
                    "http_5",
                    "已关闭",
                    "缺少",
                    "无效",
                    "请等它完成",
                    "不能用",
                    "不能",
                )
                draw_ok = not any(mark in str(drawn) for mark in _bad)
                if not draw_ok:
                    logger.warning(f"[novira] 画图没成：{drawn[:60]}")
                try:
                    _blocked = "moderation" in str(drawn).lower()
                    if _blocked:
                        # 被安全策略拦下：重试也不会变好，别让她承诺「等会儿再试」
                        caption = (
                            "这张画不出来——画的内容被生图那边的安全策略拦了，"
                            "换个说法或换套衣服再试才行。"
                        )
                    else:
                        caption = await self._draw_caption(provider, text, ok=draw_ok)
                    if caption:
                        await self.context.send_message(
                            event.unified_msg_origin,
                            MessageChain().message(caption),
                        )
                        logger.info(f"[novira] draw caption: {caption[:40]}")
                        self._remember_side_line(caption, session_key, event)
                except Exception as exc:
                    logger.warning(
                        f"[novira] draw caption failed: {type(exc).__name__}"
                    )
                return
            image_note = ""
            try:
                from reply.media import describe_images

                _media_items = []
                image_note = await describe_images(
                    provider, event, items_out=_media_items
                )
                if persist_history and getattr(event, "_xiaop_batch_events", ()) and _media_items:
                    for original in event._xiaop_batch_events:
                        if str(original.message_str or "").strip():
                            continue
                        refs = {
                            str(getattr(c, "url", None) or getattr(c, "file", None))
                            for c in (
                                getattr(original.message_obj, "message", None) or []
                            )
                        }
                        caption = " ".join(
                            i["caption"] for i in _media_items if i["ref"] in refs
                        )
                        if caption:
                            mid = str(
                                getattr(original.message_obj, "message_id", "") or ""
                            )
                            for row in self.history.data.get(
                                str(original.get_sender_id()), []
                            ):
                                if mid and str(row.get("message_id") or "") == mid:
                                    row["text"] = caption
                    self.history.save()
                # 记进短期图池：他说"存这个/存那张"时她那才有得选
                if "draw" not in off or "meme" not in off:
                    try:
                        import image_pool as _pool

                        refs = []
                        from astrbot.api.message_components import Image as _Img

                        for _c in getattr(event.message_obj, "message", []) or []:
                            if isinstance(_c, _Img):
                                _r = getattr(_c, "url", None) or getattr(_c, "file", None)
                                if _r:
                                    refs.append(str(_r))
                        for detail in _media_items:
                            if detail["ref"] not in refs:
                                refs.append(detail["ref"])
                        _pool.remember(
                            str(event.unified_msg_origin),
                            [
                                {
                                    "ref": r,
                                    "caption": next(
                                        (
                                            i["caption"]
                                            for i in _media_items
                                            if i["ref"] == r
                                        ),
                                        image_note,
                                    ),
                                    "origin": next(
                                        (
                                            i.get("origin", "received")
                                            for i in _media_items
                                            if i["ref"] == r
                                        ),
                                        "received",
                                    ),
                                    "media_kind": next(
                                        (
                                            i["media_kind"]
                                            for i in _media_items
                                            if i["ref"] == r
                                        ),
                                        "unknown",
                                    ),
                                    "message_id": str(
                                        getattr(
                                            getattr(event, "message_obj", None),
                                            "message_id",
                                            "",
                                        )
                                        or ""
                                    ),
                                }
                                for r in refs
                            ],
                        )
                    except Exception:
                        pass
            except Exception:
                image_note = ""
            if image_note:
                text = (image_note + " " + text).strip()
            try:
                from reply.media import extract_context

                quote_note = extract_context(event)
            except Exception:
                quote_note = ""
            if quote_note:
                text = (quote_note + " " + text).strip()
            if not text:
                return

            if draft and draft.revise("admission"):
                return
            fresh_text = text
            if prefix:
                from .reply.turn_queue import combine
                event = combine(list(prefix) + prefix.extra)
                text = event.message_str

            # 聊一轮掉一点精力（不传数量，让它读配置里的 talk_cost）
            try:
                import energy as _energy

                if _co.uses(selected, "energy") and not (prefix and prefix.charged):
                    _energy.consume()
                    if draft:
                        draft.charged = True
            except Exception:
                pass

            from . import turn_understanding as _turn_understanding

            _energy_fact = ""
            try:
                from energy import model as _energy_model
                from reply import prompt_profile as _understanding_profile

                if (
                    is_owner_private
                    and _co.uses(selected, "energy")
                    and _understanding_profile.config().get("energy") != "off"
                    and _energy_model.config().get("enabled")
                ):
                    _energy_state = _energy_model.read(_turn_started_at)
                    _energy_fact = "%.1f/100，状态=%s" % (
                        float(_energy_state["value"]),
                        _energy_state["mode"],
                    )
            except (ImportError, OSError, ValueError, KeyError, sqlite3.Error):
                pass
            _understanding = _turn_understanding.capture(
                self.store.db_path,
                _turn_started_at,
                owner_private=is_owner_private,
                energy_text=_energy_fact, sleep_enabled="sleep" not in off and self._energy_layer_enabled(), busy_enabled="proactive" not in off,
            )
            if off:
                _understanding["_disabled"] = tuple(off)
            if _energy_fact:
                _understanding["energy"] = {
                    "value": float(_energy_state["value"]),
                    "mode": str(_energy_state["mode"]),
                }
            from .reply import voice_choice

            _voice_context = None
            _voice_mode, _voice_pref = "auto", ""
            _voice_scope = ""
            _understanding_ids = {
                str(getattr(e.message_obj, "message_id", "") or "")
                for e in getattr(event, "_xiaop_batch_events", ())
            }
            _understanding_ids.discard("")
            _understanding_turns = [
                t
                for t in history.turns(session_key, 120)
                if str(t.get("message_id") or "") not in _understanding_ids
            ][-10:]
            from .reply import action_status

            _understanding["_recent"] = _understanding_turns
            if persist_history and not group_id and understand:
                _turn_understanding.attach_exchange(_understanding, _understanding_turns, event, _turn_started_at)
            _burst = getattr(event, "_xiaop_batch_events", ())
            if _burst and not group_id:
                _understanding["burst"] = len(_burst)
                if prefix and prefix.appraised:
                    _understanding["scored"] = len(prefix)
            if is_owner_private and persist_history and "sleep" not in off and self._energy_layer_enabled():
                _turn_understanding.attach_greeting(_understanding, _understanding_turns, event.unified_msg_origin)
            if is_owner_private and not {"proactive", "life", "history"}.intersection(off):
                from .proactive.context import continuation
                _understanding["contact"] = continuation(
                    _understanding_turns, _turn_started_at, event.unified_msg_origin)
            try:
                from astrbot.core.message.components import Plain

                _understanding["closing_eligible"] = bool(
                    is_owner_private
                    and text
                    and len(text) <= 600
                    and _understanding_turns
                    and all(
                        isinstance(component, Plain)
                        for component in (getattr(event.message_obj, "message", []) or [])
                    )
                )
            except (ImportError, AttributeError):
                _understanding["closing_eligible"] = False

            if is_owner_private and _co.uses(selected, "voice"):
                try:
                    from .identity_who import persona_id as voice_persona

                    _tts = await self.context.get_using_tts_provider_async(umo=event.unified_msg_origin)
                    if _tts is not None:
                        _voice_scope = voice_choice.scope_for(
                            event.get_platform_id(), session_key, voice_persona()
                        )
                        _saved = "reset"
                        if _co.preference_learning(selected):
                            _saved = await asyncio.to_thread(
                                voice_choice.load, self.store.db_path, _voice_scope
                            )
                        _voice_context = voice_choice.prepare(
                            _saved, _understanding_turns, _turn_started_at,
                            owner=session_key, platform=event.get_platform_name(), scope=_voice_scope,
                        )
                        event._nebula_voice_scope = _voice_scope
                        _understanding["voice_context"] = _voice_context
                except Exception as exc:
                    logger.warning("Voice context unavailable: %s", type(exc).__name__)

            from . import understanding_route as _routing
            if understand:
                try:
                    _route = await asyncio.to_thread(
                        _routing.begin, text, is_owner_private, _turn_started_at, _understanding_turns
                    )
                    _route["room"] = "group" if group_id else "private"
                    if prefix:
                        _route["revised_from"] = prefix.stage
                    _understanding["route"] = _route
                    if is_owner_private and persist_history:
                        _action_scope = _routing.signature([_route["key"], event.get_platform_id(), session_key])
                        event._novira_action_scope = _action_scope
                        prior_result = action_status.previous(_understanding_turns, _action_scope, off)
                        if prior_result:
                            _understanding["facts"].append(prior_result)
                            _understanding["last_action"] = prior_result
                            _understanding["last_states"] = action_status.previous_states(
                                _understanding_turns, _action_scope, off
                            )
                except Exception as exc:
                    logger.warning("Understanding preferences unavailable: %s", type(exc).__name__)
            if _route and is_owner_private:
                from . import inner_world
                try:
                    await asyncio.to_thread(
                        inner_world.prepare, _route, getattr(event, "_novira_action_scope", ""),
                        set(off) | (set() if _co.learning(selected) else {"learning"})
                        | (set() if _co.extracting(selected) else {"record"}),
                        str(getattr(event.message_obj, "message_id", "") or "")
                    )
                except Exception as exc:
                    logger.warning("Private choice context unavailable: %s", type(exc).__name__)
            _understanding_task = None
            if assess:
                try:
                    relation = await self._persona_relation()
                    _ids = self._obs_from_event(event)
                    _trace = uuid.uuid4().hex[:12]
                    # 群里不是他说的：评估时得说清是谁在说话，
                    # 否则群友问一句"你是谁啊"，她会当成你不认得女儿，直接难过。
                    _speaker_note = ""
                    _who = ""
                    _sender = ""
                    _chat_kind = "private"
                    try:
                        _sender = str(event.get_sender_id() or "")
                        _owner = str(self.config.get("owner_id") or _owner_id())
                        _group = ""
                        try:
                            _group = str(event.get_group_id() or "")
                        except Exception:
                            _group = ""
                        _chat_kind = "group" if _group else "private"
                        if _sender and _sender == _owner:
                            _who = "他"
                        elif _chat_kind == "group":
                            _who = "群友"
                            _speaker_note = "群友（QQ %s）在群里说" % _sender
                        else:
                            _who = "私聊来人"
                            _speaker_note = "私聊里的人（QQ %s）说" % _sender
                    except Exception:
                        _speaker_note = ""
                    if _speaker_note:
                        relation = {"label": "群友", "evidence": "", "confidence": 0.2}
                    # 同一轮的关键词暂定与完整评估必须共用同一个事件身份，
                    # 而且要和批次路径用同一份来源坐标，否则两条入口拼出两个键。
                    _event_key = self._affect_event_key(event) or (
                        "%s:%s"
                        % (_ids["session_id"], _ids["message_id"] or uuid.uuid4().hex[:8])
                    )
                    if "mood" not in off and self._emotion_active():
                        self.immediate_affect.apply(
                            fresh_text if prefix and prefix.appraised else text,
                            event_key=_event_key,
                            occurred_at=_ids.get("occurred_at"),
                            request_id=_ids["message_id"] or _event_key,
                        )
                    _understanding_task = None
                    if self._claim_understanding(event, "plugin"):
                        if draft:
                            draft.appraised = True
                        _understanding_task = self._schedule_affect(
                            text,
                            relation,
                            trace=_trace,
                            session_id=_ids["session_id"],
                            message_id=_ids["message_id"],
                            event_key=_event_key,
                            occurred_at=_ids.get("occurred_at"),
                            request_id=_ids["message_id"] or _event_key,
                            speaker_note=_speaker_note,
                            allow_emotion=_co.mood_enabled(selected),
                            understanding_context=_turn_understanding.render(
                                _understanding, recent=_understanding_turns, include_meaning=False
                            ),
                            understanding_state=_understanding,
                        )
                except Exception as exc:
                    logger.warning(
                        f"[novira] reply affect failed: {type(exc).__name__}"
                    )

            # 对方开口了：结算等待中的追问（reply_handler 不经过 on_llm_request，得自己搬）
            if "proactive" not in off and "mood" not in off:
                try:
                    waiting_scope = f"owner:{event.get_sender_id()}"
                    # 他回来之前她等了多久——这段不能白等。
                    # 以前的做法是"他一开口就把等待那笔情绪撤掉"，于是她永远乖，
                    # 一晚上没回音也像没事一样。现在撤掉追问的担心，但把"被晾了多久"
                    # 折成一笔委屈/火气留着，让这句话带点脾气。
                    _wait_minutes = 0.0
                    try:
                        _row = self.waiting.current(waiting_scope)
                        if _row:
                            _wait_minutes = max(
                                0.0, (time.time() - float(_row.get("sent_at") or 0)) / 60.0
                            )
                    except Exception:
                        _wait_minutes = 0.0
                    if any(
                        word in text
                        for word in ("晚安", "睡了", "去睡", "睡觉", "先睡", "困了", "关灯")
                    ):
                        self.waiting.pause(waiting_scope)
                        try:
                            if self._emotion_active():
                                self.immediate_affect.clear_waiting()
                        except Exception:
                            pass
                    else:
                        self.waiting.resolve(waiting_scope, text)
                        try:
                            if self._emotion_active():
                                self.immediate_affect.clear_waiting()
                        except Exception:
                            pass
                    # 超过 90 分钟没回音：这笔""被晾着""要留下来
                    if _wait_minutes >= 90 and self._emotion_active():
                        try:
                            _level = min(0.85, 0.30 + _wait_minutes / 600.0)
                            _mood = "anger" if _wait_minutes >= 300 else "anxiety"
                            self.immediate_affect.waiting(
                                _mood,
                                _level,
                                event_key="left-hanging:%d" % int(time.time() // 600),
                            )
                            logger.info(
                                "[novira] 他 %.0f 分钟才回，等她这一等记成一笔情绪（%s %.2f）"
                                % (_wait_minutes, _mood, _level)
                            )
                        except Exception:
                            pass
                except (sqlite3.Error, ValueError, TypeError):
                    pass

            # 用统一实例，避免两个 History 互相覆盖

            # Waiting is context, not a requirement to describe feelings.
            waited_hint = ""
            if "proactive" not in off:
                missed = getattr(event, "_novira_missed", None)
                if missed is None:
                    missed = self._ack_contact(event, session_key)
                if missed and is_owner_private:
                    waited_hint = f"上次对话后你主动联系过 {missed} 次，对方现在发来了消息。"
            from reply import prompt_profile

            profile_limit = prompt_profile.config()["history_turns"]
            batch_ids = {
                str(getattr(e.message_obj, "message_id", "") or "")
                for e in getattr(event, "_xiaop_batch_events", ())
            }
            turns = [
                t
                for t in history.turns(session_key, 120)
                if str(t.get("message_id") or "") not in batch_ids
            ][-profile_limit * 2 :]
            _conversation_note = ""
            # 事件元数据：原消息身份、接收 ID、平台、发生时间
            try:
                event_key = str(
                    getattr(event.message_obj, "message_id", "")
                    or getattr(event.message_obj, "id", "")
                    or ""
                )
            except Exception:
                event_key = ""
            if not event_key:
                try:
                    event_key = str(event.get_message_id() or "")
                except Exception:
                    event_key = ""
            event_meta = {}
            try:
                msg_obj = getattr(event, "message_obj", None)
                # occurred_at 是消息发生时间；拿不到就留 None，
                # 不能用本机处理时间冒充（那是 captured_at）
                occurred_at = None
                ts = getattr(msg_obj, "timestamp", None)
                if isinstance(ts, (int, float)):
                    occurred_at = (
                        datetime.datetime.fromtimestamp(ts).astimezone().isoformat()
                    )
                try:
                    platform_name = str(
                        getattr(event, "get_platform_name", lambda: "unknown")()
                        or "unknown"
                    )
                except Exception:
                    platform_name = "unknown"
                event_meta = {
                    "message_id": event_key,
                    "user_msg_id": getattr(msg_obj, "message_id", None),
                    "receive_id": str(getattr(msg_obj, "receive_id", "") or ""),
                    "session_id": str(session_key),
                    "group_record_enabled": "memory" not in off and self._bool("group_record_enabled", False),
                    "group_nick": getattr(event, "_novira_row", {}).get("name", ""),
                    "group_quote": getattr(event, "_novira_row", {}).get("ref", ""),
                    "session_kind": "private" if not group_id else "group",
                    "sender_id": str(event.get_sender_id() or ""),
                    "owner_id": str(self.config.get("owner_id") or _owner_id()),
                    "platform": platform_name,
                    "group_id": str(group_id or ""),
                    "occurred_at": occurred_at,
                    "captured_at": datetime.datetime.now().astimezone().isoformat(),
                    # 把本轮正在用的 History 实例交给 pipeline，
                    # 否则它会新建默认实例、读到磁盘上另一份旧记录
                    "history": history,
                }
                if getattr(event, "_xiaop_batch_events", ()):
                    event_meta["batch_message_ids"] = [
                        str(getattr(e.message_obj, "message_id", "") or "")
                        for e in event._xiaop_batch_events
                    ]

                # 引用关系：这条消息回复的是哪条
                try:
                    from astrbot.core.message.components import Reply as _Reply

                    for comp in getattr(msg_obj, "message", []) or []:
                        if isinstance(comp, _Reply):
                            event_meta["reply_to_user_msg_id"] = str(
                                getattr(comp, "id", "") or ""
                            )
                            break
                except Exception:
                    pass
            except Exception:
                event_meta = {}

            if is_owner_private and _follow_promises:
                try:
                    from . import commitments as _commitments_runtime

                    _source_turns = history.turns(session_key, 24)
                    if not getattr(event, "_xiaop_batch_events", ()):
                        _source_turns.append(
                            {
                                "role": "user",
                                "text": str(event.message_str or ""),
                                "at": time.time(),
                                "message_id": event_key,
                                "sender_id": str(event.get_sender_id()),
                            }
                        )
                    await _commitments_runtime.assess_completion(
                        self.store.db_path,
                        _source_turns,
                        provider,
                        owner=str(event.get_sender_id()),
                        now_ts=time.time(),
                    )
                except Exception as exc:
                    logger.warning(
                        "Commitment assessment skipped: %s", type(exc).__name__
                    )

            if _understanding_task is not None:
                try:
                    _understanding["meaning"] = await asyncio.wait_for(
                        asyncio.shield(_understanding_task), timeout=12
                    )
                except (asyncio.TimeoutError, ValueError, TypeError) as exc:  # noqa: UP041 - Python 3.10 compatibility.
                    logger.warning(
                        "Turn understanding result unavailable: %s", type(exc).__name__
                    )

                    if _route is not None:
                        _route["timed_out"] = isinstance(exc, asyncio.TimeoutError)
                finally:
                    if _route is not None:
                        _route["sealed"] = True
                    # Freeze only this turn. A slow emotion update may still finish in the background.
                    _understanding = dict(_understanding)
            _routing.settle(_understanding, text)
            if draft and _route and _route.get("timed_out"):
                draft.locked = True
            if draft and draft.revise("understanding", _route):
                return
            if _routing.needs_plan(_route):
                from .reply import decision_plan

                await decision_plan.attach(provider, text, _understanding, _understanding_turns)
            if _voice_context and _co.uses(selected, "voice"):
                _voice_mode, _voice_pref, update = _understanding.get("voice_decision") or voice_choice.resolve(
                    _voice_context, {}, text
                )
                _voice_mode = voice_choice.reconcile_mode(_voice_mode, _route)
                _understanding["voice_decision"] = (_voice_mode, _voice_pref, update)
                if update and _co.preference_learning(selected):
                    try:
                        await asyncio.to_thread(
                            voice_choice.save, self.store.db_path, _voice_scope, update, _turn_started_at
                        )
                    except sqlite3.Error as exc:
                        logger.warning("Voice preference not saved: %s", type(exc).__name__)

            _routing.align_voice(_route, _voice_mode, bool(_voice_context))
            if (understand and is_owner_private and event_meta
                    and not _routing.pending_request(_route, _understanding)):
                try:
                    from astrbot.core.message.components import Plain

                    from .reply.closing_judge import judge

                    components = getattr(event.message_obj, "message", []) or []
                    if all(isinstance(component, Plain) for component in components):
                        decision = _understanding.get("closing") or {}
                        if (
                            _understanding.get("closing_eligible")
                            and decision.get("action") in ("reply", "silence")
                            and decision.get("text_sha")
                            == hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:16]
                        ):
                            quiet = decision["action"] == "silence"
                            reason = decision["reason"]
                        else:
                            quiet, reason = await judge(
                                provider, text, _turn_understanding.dialogue_source(_understanding, turns))
                        if quiet:
                            if _route is not None:
                                _route["status"] = "quiet"
                            at = (
                                ts
                                if isinstance(ts, (int, float)) and ts > 0
                                else _turn_started_at
                            )
                            event_meta["sender_id"] = str(event.get_sender_id())
                            event_meta["original_text"] = str(event.message_str or "")
                            try:
                                if persist_history and not getattr(event, "_xiaop_batch_events", ()):
                                    history.append(
                                        session_key, "user", text, at, meta=event_meta
                                    )
                                    history.save()
                                    from .store.archive import record

                                    record(
                                        self.store,
                                        session_key,
                                        "user",
                                        text,
                                        at,
                                        kind="private",
                                        meta=event_meta,
                                    )
                            except Exception:
                                logger.exception(
                                    "[novira] Could not archive a closing message"
                                )
                            try:
                                from . import audit_capture

                                audit_capture.record_decision(
                                    "私聊收尾",
                                    {
                                        "message_id": event_key,
                                        "action": "silence",
                                        "reason": reason,
                                    },
                                )
                            except Exception:
                                logger.debug(
                                    "[novira] Could not record closing decision",
                                    exc_info=True,
                                )
                            logger.info(
                                "Private conversation ended quietly: message_id=%s reason=%s",
                                event_key,
                                reason,
                            )
                            event.stop_event()
                            return
                except Exception:
                    logger.debug(
                        "[novira] Closing assessment fell back to replying",
                        exc_info=True,
                    )

            if "memory" not in off and is_owner_private:
                try:
                    from .store.archive import conversation_context

                    lookup_text = str(event.message_str or "")
                    retrieval = _understanding.get("retrieval")
                    if (
                        _understanding.get("owner_private") is True
                        and isinstance(retrieval, dict)
                        and isinstance(retrieval.get("query"), str)
                        and len(retrieval["query"]) <= 160
                        and retrieval.get("text_sha")
                        == hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:16]
                    ):
                        lookup_text = retrieval["query"]
                        if not lookup_text and _route and _route.get("skip") is False:
                            lookup_text = text
                    if (_route and _route.get("skip")) or _routing.greeting_recovery(
                            _understanding, text, event_meta):
                        lookup_text = ""
                    _terms = self._keywords(lookup_text) if lookup_text else []
                    if _route:
                        _route["archive"] = "searched" if _terms else "skipped"
                    if _terms:
                        _conversation = await asyncio.to_thread(
                            conversation_context,
                            self.store,
                            session_key,
                            before=_turn_started_at,
                            terms=_terms,
                            max_chars=1200,
                            exclude=turns,
                        )
                        if _conversation["prompt"]:
                            if _route:
                                _route["archive"] = "included"
                            _conversation_note = (
                                "【按需查到的旧对话片段】\n" + _conversation["prompt"]
                            )
                except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
                    logger.warning(
                        "Archive passage lookup unavailable: %s", type(exc).__name__
                    )

            _aff_identity = None
            _aff_topic = ""
            try:
                if "mood" not in off and getattr(self, "affect", None) is not None and self._emotion_active():
                    _aff_identity = self.experiences.identity()
                    _t = self._affect_turn(event)
                    if _aff_identity and _t:
                        _aff_topic = self.affect.bind_turn(_t, _aff_identity) or ""
            except Exception:
                _aff_identity, _aff_topic = None, ""
            # 已确认的相处规则：整条递给她，用不用由她判断。
            # 以前用关键词猜意图再筛，几百次全是 unknown，规则一次都没进过提示词。
            _extra_units = []
            if _voice_context and _co.uses(selected, "voice"):
                _extra_units.append(voice_choice.unit(_voice_context, _voice_mode, _voice_pref))
            _behavior_required = (
                is_owner_private and "interaction" not in off and getattr(self.behavior, "mode", "off") == "assist"
            )
            _behavior_bundle = None
            _behavior_capture = {}

            from . import media_understanding as _media

            if draft and draft.revise("retrieval", _route):
                return
            _media_state = await _media.prepare(
                self,
                event,
                text,
                turns,
                provider,
                new_image=bool(image_note),
                choices=_route["selected"] if _route and _route["mode"] == "selected" else (),
                understanding_context=_turn_understanding.render(_understanding),
            )

            if _behavior_required:
                try:
                    from . import behavior_understanding as _bu
                    from .identity_who import persona_id, persona_prompt

                    _behavior_persona = persona_prompt()
                    _selected_rules = self.behavior.active_rules(
                        "dad", "private", limit=2
                    )
                    _behavior_bundle = _bu.context(
                        self.store.db_path,
                        owner="dad",
                        scope="private",
                        selected_ids=[r["id"] for r in _selected_rules],
                        identity=_bu.identity_key(
                            str(event.get_sender_id()), persona_id(), _behavior_persona
                        ),
                    )
                except Exception as exc:
                    logger.warning(
                        "Interaction understanding context unavailable: %s",
                        type(exc).__name__,
                    )
            if "interaction" not in off:
                try:
                    _notes = await asyncio.to_thread(
                        self.experiences.select, text, str(event.get_sender_id())
                    )
                    _extra_units.extend(self.experiences.units(_notes) or [])
                    if callable(getattr(self.experiences, "adjustments", None)):
                        _adj = await asyncio.to_thread(
                            self.experiences.adjustments,
                            text,
                            str(event.get_sender_id()),
                            understanding=_understanding,
                        )
                        _extra_units.extend(self.experiences.adjustment_units(_adj) or [])
                except Exception:
                    pass

            async def _agent_chat(prompt, system_prompt, contexts=None):
                """Run the existing tool agent with verified delivery receipts.

                Args:
                    prompt: Current request for the original tool loop.
                    system_prompt: Active instructions for this request.
                    contexts: Existing request context, when present.

                Returns:
                    The original provider result after the tool loop.
                """
                try:
                    provider_id = ""
                    try:
                        provider_id = str(
                            (provider.provider_config or {}).get("id") or ""
                        )
                    except Exception:
                        provider_id = ""
                    if not provider_id:
                        provider_id = str(
                            self.context.get_current_chat_provider_id() or ""
                        )
                    mgr = self.context.get_llm_tool_manager()
                    full = mgr.get_full_tool_set()
                    keep = (
                        "look_up",
                        "search_chat_archive",
                        "xiaop_draw_image",
                        "xiaop_list_references",
                        "speak_aloud",
                        "mark_busy",
                        "schedule_followup",
                        "send_meme",
                        "save_meme",
                        "meme_check",
                        "save_image",
                        "persona_change",
                    )
                    # 画室配好了就用我们自己的画图；没配好才让外部画图插件上场
                    try:
                        from .abilities import draw as _draw_probe

                        _draw_ready = bool(
                            _draw_probe.status(self._draw_config())["ready"]
                        )
                    except Exception:  # noqa: BLE001
                        _draw_ready = False
                    if _draw_ready:
                        keep = tuple(
                            name
                            for name in keep
                            if name not in ("xiaop_draw_image",)
                        ) + ("draw_image",)
                    else:
                        keep = tuple(
                            name for name in keep if name != "draw_image"
                        )
                    if (
                        _media_state.get("context")
                        and not _media_state.get("interpretation_failed")
                        and not any(
                            a["op"] == "draw"
                            for a in _media_state["plan"].get("actions", [])
                        )
                    ):
                        keep = tuple(
                            name for name in keep if name != "xiaop_draw_image"
                        )
                    keep = _routing.choose(_route, keep, _media_state, _voice_mode)
                    tools = None
                    try:
                        from astrbot.core.agent.tool import ToolSet as _TS

                        if _co.custom(self.config):
                            keep = tuple(n for n in keep if _co.TOOLS.get(n) not in off and not ("draw" in off and n in ("xiaop_draw_image", "xiaop_list_references")))
                        tools = _TS()
                        for name in keep:
                            if name == "speak_aloud" and (not _voice_context or _voice_mode != "auto"):
                                continue
                            tool = (
                                full.get_tool(name)
                                if hasattr(full, "get_tool")
                                else None
                            )
                            if tool is not None:
                                if name == "xiaop_draw_image":
                                    tool = _media.bind_drawing_tool(
                                        tool, event, _media_state
                                    )
                                observed = _routing.observe(tool, _route)
                                if draft and observed is tool:
                                    draft.locked = True
                                tools.add_tool(observed)
                    except Exception as _tool_exc:  # noqa: BLE001
                        tools = None
                        logger.warning(
                            "[novira] 这个 AstrBot 版本没有 ToolSet，"
                            "本轮不带工具（画图/表情/语音都会不可用）：%s"
                            % type(_tool_exc).__name__
                        )
                    if tools is not None:
                        try:
                            logger.info(
                                "[novira] 这轮给她这些工具: %s"
                                % ",".join(
                                    str(getattr(x, "name", "") or "")
                                    for x in (getattr(tools, "tools", None) or [])
                                )
                            )
                        except Exception:
                            pass
                    _routing.offered(_route, tools)
                    if _route is not None:
                        system_prompt += _routing.delivery_hint(_route)
                    if tools is None or not getattr(tools, "tools", None):
                        return await provider.text_chat(
                            prompt=prompt,
                            contexts=contexts or [],
                            system_prompt=system_prompt,
                        )
                    if draft and not _route:
                        draft.locked = True
                    _agent_result = await self.context.tool_loop_agent(
                        event=event,
                        chat_provider_id=provider_id,
                        prompt=prompt,
                        system_prompt=system_prompt,
                        contexts=contexts or [],
                        tools=tools,
                        max_steps=3,
                    )
                    _media.refresh_drawing(event)
                    voice_key = str(
                        getattr(event.message_obj, "message_id", "") or ""
                    ) or f"event:{id(event)}"
                    if getattr(event, "_nebula_voice_delivery", None) == voice_key:
                        _media_state["receipts"]["voice"] = True
                    return _agent_result
                except Exception as exc:
                    logger.warning(
                        f"[novira] tool loop failed: {type(exc).__name__}: {exc}"
                    )
                    if _route:
                        _route["fallback"] = True
                    return await provider.text_chat(
                        prompt=prompt,
                        contexts=contexts or [],
                        system_prompt=system_prompt,
                    )

            if _co.custom(self.config):
                cfg = dict(cfg, _novira_energy="energy" not in off and _co.energy_available(),
                           _novira_sleep="sleep" not in off and self._energy_layer_enabled(),
                           _novira_off=tuple(off))
            result = await pipeline.reply(
                self.store,
                provider,
                session_key,
                text,
                turns,
                cfg,
                draft=draft,
                kind="private" if event.is_private_chat() else "group",
                extra_hint=waited_hint,
                event_key=event_key,
                event_meta=event_meta,
                room_scene=getattr(event, "_novira_scene", ""),
                affect=getattr(self, "affect", None),
                identity=_aff_identity,
                topic_key=_aff_topic,
                extra_units=_extra_units,
                capture=_behavior_capture,
                behavior_context=(_behavior_bundle or {}).get("prompt", ""),
                conversation_context=_conversation_note,
                agent=_agent_chat,
                understanding=_understanding,
                now_ts=_turn_started_at,
                media_context=_media_state.get("context", ""),
                action_receipts=_media_state["receipts"],
                action_media=_media_state,
                speaker=self._speaker_label(event),
            )
            if draft and draft.revise("generation", _route, _media_state):
                return
            umo = event.unified_msg_origin
            quote_roll = False
            try:
                import random as _random

                quote_roll = _random.random() < float(
                    cfg.get("quote_probability", 0.08)
                )
            except Exception:
                quote_roll = False
            first_bubble = True

            # Only a delivered generation for this exact message can fulfill a drawing task.
            _draw_done = str(getattr(event, "_nebula_draw_done", "") or "")
            _msg_id = str(getattr(event.message_obj, "message_id", "") or "")
            _drawn = bool(_draw_done) and (not _msg_id or _draw_done == _msg_id)
            # 新版本画图工具成功后会在本轮 receipts 里记 draw；没有旧画室插件时靠它
            if _drawn:
                _media_state["receipts"]["draw"] = True
            if not _drawn and (_media_state.get("receipts") or {}).get("draw"):
                _drawn = True
            if any(
                a["op"] == "draw" for a in _media_state["plan"].get("actions", [])
            ) and not (_drawn or _media.refresh_drawing(event)):
                _retry_context = (
                    _media_state.get("context", "")
                    + "\n本轮要求生成新绘图，但本条消息尚无已送达的生成记录。请用你自己的画图工具处理原请求，不要用旧图或表情代替；若工具已报告额度、生成或发送失败，如实说明，不重复提交。"
                )
                if not _media_state.get("draw_attempted"):
                    _fix = await pipeline.reply(
                        self.store,
                        provider,
                        session_key,
                        text,
                        turns,
                        cfg,
                        kind="private" if event.is_private_chat() else "group",
                        extra_hint=waited_hint,
                        event_key=event_key,
                        event_meta=event_meta,
                        room_scene=getattr(event, "_novira_scene", ""),
                        affect=getattr(self, "affect", None),
                        identity=_aff_identity,
                        topic_key=_aff_topic,
                        extra_units=_extra_units,
                        behavior_context=(_behavior_bundle or {}).get("prompt", ""),
                        conversation_context=_conversation_note,
                        agent=_agent_chat,
                        understanding=_understanding,
                        now_ts=_turn_started_at,
                        media_context=_retry_context,
                        action_receipts=_media_state["receipts"],
                        action_media=_media_state,
                        speaker=self._speaker_label(event),
                    )
                    if _media.refresh_drawing(event):
                        result = _fix
                if not _media.refresh_drawing(event):
                    result["text"] = action_status.explain(["draw"], _media_state)
                    result["bubbles"] = [{"text": result["text"], "delay": 0}]

            _media_failures = [
                o for o in _media_state["outcomes"] if o.get("ok") is False
            ]
            if _media_failures:
                result["text"] = "\n".join(
                    o["message"] for o in _media_state["outcomes"] if o.get("message")
                )
                result["bubbles"] = [{"text": result["text"], "delay": 0}]

            # Any promise to continue in another chat must have an action
            # receipt. The action is proposed and queued by the core tool
            # schedule_followup; this guard only rejects unsupported claims.
            try:
                if group_id or event.is_private_chat():
                    from . import followup as _fu

                    _promise = _fu.find_promise(result.get("text") or "")
                    if _promise and not getattr(event, "_novira_followup_queued", ""):
                        if _route and is_owner_private:
                            from . import inner_review
                            inner_review.observe(_route, "cross_chat")
                        _fixed = _fu.remove_promises(result.get("text") or "")
                        result["text"] = _fixed or "好，我知道啦。"
                        result["bubbles"] = []
                        logger.info(
                            "[xiaop_memory] 没有私聊行动回执，已改口：%s",
                            _promise[:40],
                        )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[xiaop_memory] followup guard failed: %s",
                    type(exc).__name__,
                )

            planned_text = result["text"]
            # Semantic interaction handling owns expression choices in this path.
            if not is_owner_private and not (_behavior_bundle or {}).get("rules"):
                # 输出前最后一道：去掉问句收尾，并把身份禁语真正拦掉。
                # 以前 guard_response 只写日志、不改文本，等于没生效——这里补上。
                try:
                    from .style_guard import (
                        append_guard_log as _glog,
                    )
                    from .style_guard import (
                        guard_response as _guard,
                    )
                    from .style_guard import (
                        trim_trailing_question as _trim,
                    )

                    _raw = str(result.get("text") or "")
                    _txt = _raw
                    _acts = []
                    _guarded, _action, _hits = _guard(_txt)
                    if _action != "unchanged":
                        _txt = _guarded or ""
                        _acts.append(_action)
                    _trimmed, _cut = _trim(_txt)
                    if _cut:
                        _txt = _trimmed
                        _acts.append("trimmed_question")
                    _txt = self._drop_system_sentences(_txt) or _txt
                    if _txt != _raw:
                        result["text"] = _txt
                        try:
                            _glog(
                                Path(self.store.db_path).with_name("style_guard.jsonl"),
                                "+".join(_acts),
                                list(_hits or []),
                                len(_raw),
                                len(_txt),
                            )
                        except OSError:
                            pass
                except Exception:
                    pass
            # 用户明确的禁用词，即使在私聊语义表达路径里也要拦住；不追加模型调用。
            try:
                from .style_guard import drop_terms as _drop_terms

                _before_drop = str(result.get("text") or "")
                _after_drop = _drop_terms(_before_drop)
                if _after_drop != _before_drop:
                    if _route and is_owner_private:
                        from . import inner_review
                        inner_review.observe(_route, "wording")
                    result["text"] = _after_drop or "嗯。"
            except Exception:
                pass

            # 说要去查、其实没查 → 这句话不能说出口。
            # 2026-11-23 她说「我帮你搜搜，稍等一下」，实际上一次请求都没发。
            try:
                from . import websearch as _ws

                _said = str(result.get("text") or "")
                if _claims_search(_said) and _ws.last_search_at() < _turn_started_at:
                    if _route and is_owner_private:
                        from . import inner_review
                        inner_review.observe(_route, "web")
                    _fixed = _strip_search_claim(_said)
                    result["text"] = _fixed
                    logger.info(
                        "[novira] 空口说要查，已拦下：%s -> %s"
                        % (_said[:30], _fixed[:30])
                    )
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[novira] search claim guard: {type(exc).__name__}")

            if result["text"] != planned_text or not result["bubbles"]:
                limit = cfg.get(
                    "max_bubbles_private" if not group_id else "max_bubbles_group", 1
                )
                result["bubbles"] = pipeline.shadow.plan(
                    result["text"],
                    input_chars=len(text),
                    max_bubbles=max(1, int(limit)),
                )
            # Use the already checked reply. A confirmed clip owns its own archive entry.
            if (is_owner_private and _voice_mode == "voice" and _co.uses(selected, "voice")
                    and not result.get("fallback") and not _media_failures
                    and not _media_state["plan"].get("actions")):
                from .reply.voice import MAX_CHARS

                try:
                    if draft and draft.revise("before_voice", _route, _media_state):
                        return
                    event._novira_voice_window = draft
                    await voice_choice.deliver(
                        self.speak_aloud, event, result, _media_state["receipts"], MAX_CHARS
                    )
                except Exception as exc:
                    logger.warning("Voice unavailable, using original text: %s", type(exc).__name__)
                finally:
                    event._novira_voice_window = None
                if draft and draft.stage:
                    if _route is not None:
                        _route.update(status="superseded", revised_at=draft.stage)
                    return

            if result.get("pending_voice") and not _media_state["receipts"].get("voice"):
                # Do not send a spoken-only claim as text if synthesis or transport failed.
                body = result["text"]
                for fragment in result["pending_voice"]:
                    if body.count(fragment) == 1:
                        body = body.replace(fragment, "", 1)
                body = body.strip(" ，,、；;。！!？?\n") or action_status.explain(["voice"], _media_state)
                result.update(text=body, bubbles=[{"text": body, "delay": 0.5}])
            sent_parts = []
            for bubble in result["bubbles"]:
                await asyncio.sleep(float(bubble.get("delay") or 0.5))
                if draft:
                    if draft.revise("before_send", _route, _media_state):
                        return
                    draft.locked = True
                piece = str(bubble.get("text") or "")
                chain = MessageChain().message(piece)
                if first_bubble and quote_roll and piece:
                    try:
                        from astrbot.api.message_components import Plain
                        from astrbot.api.message_components import Reply as QuoteReply

                        quote_event = (
                            getattr(event, "_xiaop_batch_events", ()) or (event,)
                        )[-1]
                        message_id = str(
                            getattr(quote_event.message_obj, "message_id", "") or ""
                        )
                        if message_id:
                            chain = MessageChain(
                                [QuoteReply(id=message_id), Plain(text=piece)]
                            )
                    except Exception:
                        pass
                try:
                    if await self.context.send_message(umo, chain):
                        sent_parts.append(piece)
                        first_bubble = False
                except Exception as exc:
                    logger.warning(
                        f"[novira] reply send failed: {type(exc).__name__}"
                    )
            result["text"] = "\n".join(sent_parts)
            if group_id and sent_parts:
                self._room_sent_at = getattr(self, "_room_sent_at", {})
                self._room_sent_at[str(group_id)] = time.time()
                event._novira_sent = result["text"]
            if sent_parts and is_owner_private and _follow_promises:
                try:
                    from . import commitments as _commitments_runtime

                    await _commitments_runtime.assess_completion(
                        self.store.db_path,
                        _source_turns,
                        provider,
                        owner=str(event.get_sender_id()),
                        now_ts=time.time(),
                        sent_text=result["text"],
                    )
                except Exception as exc:
                    logger.warning(
                        "Commitment mention assessment skipped: %s", type(exc).__name__
                    )
            # 用户那条带上事件元数据（原消息身份、引用、平台、发生时间）
            at = time.time()
            try:
                if event_meta.get("occurred_at"):
                    at = datetime.datetime.fromisoformat(
                        str(event_meta["occurred_at"])
                    ).timestamp()
            except Exception:
                at = time.time()
            event_meta["sender_id"] = str(event.get_sender_id())
            event_meta["original_text"] = str(event.message_str or "")
            if _voice_context:
                event_meta["voice_scope"] = _voice_scope
            if not persist_history or not getattr(event, "_xiaop_batch_events", ()):
                history.append(session_key, "user", text, at, meta=event_meta)
            if sent_parts:
                history.append(
                    session_key, "assistant", result["text"], time.time(),
                    meta=dict(
                        **({"voice": False, "voice_scope": _voice_scope} if _voice_context else {}),
                        platform=event_meta.get("platform"), session_kind="private", umo=str(umo),
                        action_scope=getattr(event, "_novira_action_scope", ""),
                        action_status=action_status.snapshot(_media_state, _route),
                    ) if is_owner_private else None,
                )
            history.save()

            # Preserve complete originals for the shared dialogue reader.
            # The rolling history cache is not the archive retention policy.
            if persist_history:
                try:
                    from .store.archive import record as _arc

                    _kind = "private" if event.is_private_chat() else "group"
                    if not getattr(event, "_xiaop_batch_events", ()):
                        _arc(
                            self.store,
                            session_key,
                            "user",
                            text,
                            at,
                            kind=_kind,
                            meta=event_meta,
                        )
                    if sent_parts:
                        _arc(
                            self.store,
                            session_key,
                            "assistant",
                            result["text"],
                            time.time(),
                            kind=_kind,
                        )
                except Exception:
                    pass

            if _route:
                _route["sent"] = len(sent_parts)
                _route["status"] = "sent" if sent_parts or any(
                    _media_state.get("receipts", {}).get(k) is True for k in ("draw", "voice", "image")
                ) else "unconfirmed"
            captured_content = result["text"]
            if not sent_parts and result.get("delivered_without_text"):
                if (_media_state.get("receipts") or {}).get("voice"):
                    captured_content = str(
                        getattr(event, "_nebula_voice_delivery_text", "") or ""
                    )
                elif (_media_state.get("receipts") or {}).get("draw"):
                    captured_content = "（本轮请求的绘图已实际发送）"
                elif (_media_state.get("receipts") or {}).get("image"):
                    captured_content = "（本轮图片已实际发送）"
            if _route and _route.get("_channel") and not result.get("fallback") and len(sent_parts) == len(result["bubbles"]):
                spoken = getattr(event, "_nebula_voice_delivery_text", "") if _media_state["receipts"].get("voice") else ""
                _route["_spoken"] = "\n".join(dict.fromkeys(x for x in (spoken, result["text"]) if x))
            if not sent_parts and not result.get("image") and not captured_content:
                event.stop_event()
                return

            # Share this turn with affect updates and memory extraction.
            try:
                captured = type("_Resp", (), {"completion_text": captured_content})()
                captured._novira_local = True
                if _route and _route.get("_feedback") and _route.get("_spoken") and not _route.get("fallback"):
                    captured._novira_correction = _route["_feedback"]
                await self.capture_turn(event, captured)
                # 群里他说的话也进抽取（只筛他本人的，不会把别人算成他）
                if not event.is_private_chat():
                    self._capture_group_turn(event, result["text"])
                    # 别人说的：抽一条"关于他这个人的记忆"，画像熟悉度才涨得起来
                    try:
                        _sender = str(event.get_sender_id() or "")
                        _owner = str(self.config.get("owner_id") or _owner_id())
                        if (
                            _sender and _sender != _owner
                            and "profile" not in off and persist_history and self._bool("group_record_enabled", False)
                        ):
                            from .reply.group_member import learn as _learn_member

                            asyncio.create_task(
                                _learn_member(
                                    provider, str(self.store.db_path), _sender,
                                    group_id=str(event.get_group_id() or ""),
                                )
                            )
                    except Exception:
                        pass
            except Exception as exc:
                logger.warning(
                    f"[novira] capture_turn failed: {type(exc).__name__}: {exc}"
                )

            # 对方在交代该记住的事：立刻抽一次写库，别等定时批处理
            try:
                from reply.pipeline import MEMORY_HINTS

                if "record" not in off and any(hint in text for hint in MEMORY_HINTS):
                    asyncio.create_task(
                        self._remember_from_chat(
                            session_key, history.turns(session_key, 6)
                        )
                    )
            except Exception:
                pass

            if result.get("image"):
                try:
                    await asyncio.sleep(0.6)
                    if not await action_status.send(
                        event, "image", self.context.send_message, umo,
                        MessageChain([Image.fromFileSystem(str(result["image"]))]),
                    ):
                        raise RuntimeError("sticker transport not confirmed")
                    if _route:
                        _route["status"] = "sent"
                    # 她发过图这件事要进她的记忆，不然下一条会矢口否认
                    try:
                        _note = str(result.get("image_note") or "（我发了一张表情包）")
                        _hist = history
                        if _hist is not None:
                            _hist.load()
                            _hist.append(
                                session_key,
                                "assistant",
                                _note,
                                time.time(),
                                meta={"action_status": action_status.snapshot(_media_state, _route),
                                      "action_scope": getattr(event, "_novira_action_scope", ""),
                                      "session_kind": "private"} if is_owner_private else None,
                            )
                            _hist.save()
                        logger.info("[novira] 记下她发过的图：%s" % _note[:40])
                    except Exception:
                        pass
                except Exception as exc:
                    logger.warning(
                        f"[novira] reply image failed: {type(exc).__name__}"
                    )
                    if sent_parts and is_owner_private and persist_history:
                        last = history.turns(session_key, 1)
                        if last and last[0].get("action_scope") == getattr(event, "_novira_action_scope", None) and last[0].get("text") == result["text"]:
                            last[0]["action_status"] = action_status.snapshot(_media_state, _route)
                            history.save()
            else:
                # 她嘴上说"你看""这是我自己画的"，但这一轮根本没带图——
                # 那是空的，不能就这么当成发过了。记下来，别让这种事悄悄过去。
                try:
                    _claim = result["text"]
                    if any(
                        w in _claim
                        for w in ("你看", "给你看", "画好了", "画出来", "发你")
                    ) and any(w in _claim for w in ("画", "图", "照片")):
                        logger.warning(
                            "[novira] 她说了要给他看图，但这轮没有图：%s"
                            % _claim[:60]
                        )
                except Exception:
                    pass
            # 不再每条规则每轮都记一次「机会」。
            # 那样一来每轮产生两条待判记录，全堆给他点「做到没做到」——
            # 他在说"要用波浪号"，却要审"有人当面说你坏话时她顶没顶回去"。
            # 规则是否适用是她的判断，不是他的审核工作。
            event.stop_event()
            # 「他说了晚安就静音八小时」这套词表判断已经删掉：
            # 他是不是要睡、她要不要安静，是她看时间和上下文自己判断的事。
            # 她睡着时该不该回，仍由作息与 sleep_silence 决定，与词表无关。
            logger.info(
                f"[novira] reply sent: bubbles={len(result['bubbles'])} "
                f"fallback={result['fallback']} attempts={result['attempts']}"
            )
            # 记忆：只有她真用到的才涨权重
            if "memory" not in off:
                try:
                    await self._touch_used_memories(str(result.get("text") or ""))
                except Exception:
                    pass

            # 她回了话：把"连续没回"的计数归零，下次睡着才重新开始算
            if "sleep" not in off:
                try:
                    from . import sleep_cycle as _sl_reply

                    _sl_reply.note_reply(self.store.db_path, time.time())
                except Exception:
                    pass
        except Exception as exc:
            logger.warning(
                f"[novira] reply handler failed: {type(exc).__name__}: {exc}"
            )

        finally:
            if _route is not None:
                try:
                    if _route.get("private"):
                        voice = (_media_state.get("receipts") or {}).get("voice") is True
                        _coord.log("reply", _route.get("status", "interrupted"),
                                   "voice" if voice else "", key=_route["key"], epoch=_route["epoch"])
                    await asyncio.to_thread(_routing.persist, _understanding, _media_state)
                except Exception as exc:
                    logger.warning("Understanding record unavailable: %s", type(exc).__name__)

    @filter.on_llm_response(priority=100000)
    async def fallback_empty_reply(self, event: AstrMessageEvent, resp) -> None:
        """模型返回空时：补一句，别让消息断在那儿。"""
        if _co.final_speaker(_sharing.for_event(self, event)) == "agent":
            return
        try:
            if not self._bool("enabled", True) or not event.is_private_chat():
                return
            import sys

            _here = os.path.dirname(os.path.abspath(__file__))
            if _here not in sys.path:
                sys.path.insert(0, _here)
            from reply.config import load_config as load_reply_config

            cfg = load_reply_config()
            if not cfg.get("fallback_enabled"):
                return
            text = str(getattr(resp, "completion_text", "") or "").strip()
            if text:
                return
            resp.completion_text = str(cfg.get("fallback_text") or "在呢，刚才卡了一下")
            logger.info("[novira] empty reply fallback used")
        except Exception:
            return

    @filter.on_llm_request(priority=-99999)
    async def probe_persona_load(self, event: AstrMessageEvent, req):
        """只读检查：确认当前人设文本确实进了请求，不修改任何内容。"""
        try:
            if not event.is_private_chat() or str(event.get_sender_id()) != _owner_id():
                return
            if not self._module_on("compose") or not self._bool("enabled", True):
                return
            persona_id = str(self.config.get("experience_persona_id") or "").strip()
            expected = await asyncio.to_thread(
                expected_persona, str(_paths_mod.PERSONA_DB), persona_id
            )
            result = observe_persona(
                getattr(req, "system_prompt", ""), expected, "on_llm_request"
            )
            request_key = self._behavior_request_key(event)
            result["request_hash"] = (
                hashlib.sha256(request_key.encode()).hexdigest()
                if request_key
                else None
            )
            result["request_identity_status"] = "known" if request_key else "missing"
            result["expected_id_source"] = "novira_config.experience_persona_id"
            result["trace_id"] = getattr(
                getattr(req, "_xiaop_injection_trace", None), "get", lambda *_: None
            )("trace_id")
            if self._bool("diag_enabled", True):
                await asyncio.to_thread(
                    append_probe,
                    Path(self.store.db_path).with_name("persona_load_probe.jsonl"),
                    result,
                )
        except OSError:
            return
        except Exception:
            return

    @filter.on_llm_request(priority=-100000)
    async def probe_final_context(self, event: AstrMessageEvent, req):
        """最后一道只读探针：确认本轮实际留下的材料，只处理本人私聊，编号绑定当前请求。"""
        try:
            if not event.is_private_chat() or str(event.get_sender_id()) != _owner_id():
                return
            if not _co.uses(_sharing.for_event(self, event), "memory") or not self._bool("enabled", True):
                return
            raw = (event.message_str or "").strip()
            bound = getattr(req, "_novira_ctx", None)
            if not bound:
                self._capture_final_context(req, raw, [])
                return
            trace_path = (
                Path(self.store.db_path).with_name("memory_injection_trace.jsonl")
                if self._bool("diag_enabled", True)
                else None
            )
            observed = observe_request(req)
            if observed:
                actual = observed["observed"]
                for field, kind in (
                    ("hit_ids", "memory"),
                    ("core_ids", "core"),
                    ("behavior_ids", "behavior"),
                    ("person_ids", "person"),
                    ("experience_ids", "experience"),
                ):
                    bound[field] = [u["id"] for u in actual if u["kind"] == kind]
                bound["group_ids"] = {
                    u["id"]: u.get("group_ids", [])
                    for u in actual
                    if u["kind"] == "memory"
                }
                bound["managed_status"] = observed["managed_status"]
                key = self._behavior_request_key(event)
                shared = getattr(event, "_novira_turn", None)
                entry = shared.get("interaction") if shared else self._behavior_inflight.get(key)
                if entry is not None:
                    entry.update(
                        hit_ids=bound["hit_ids"],
                        selection=bound["behavior_ids"],
                        experience_ids=bound["experience_ids"],
                    )
                # 只是"带进来了"不等于她想起来了。
                # 先记下这轮进了哪些记忆，等她回完再看真正用到了哪几条。
                self._pending_hit_ids = sorted(
                    set(bound["hit_ids"]) | set(getattr(self, "_pending_hit_ids", []))
                )
            self._capture_final_context(
                req, raw, bound.get("hit_ids", []), bound.get("person_ids", [])
            )
            if trace_path:
                try:
                    observe_request(req, trace_path)
                except OSError as exc:
                    logger.warning(
                        f"[novira] injection trace write unavailable: {type(exc).__name__}"
                    )
        except Exception:
            pass

    async def mark_busy(
        self, event: AstrMessageEvent, minutes: int = 120, reason: str = ""
    ) -> str:
        """他明确说自己要忙一阵（工作、开会、出门），你判断该给他安静时用。

        这段时间里主动消息和追问都会停；到点自动恢复。

        Args:
            minutes(number): 大概忙多久，单位分钟，默认 120。
            reason(string): 他为什么忙，十个字以内，例如「赶方案」。
        """
        if not _co.uses(_sharing.for_event(self, event), _co.TOOLS["mark_busy"]):
            return ""
        try:
            if not event.is_private_chat():
                return "只在私聊里记这件事。"
            owner = str(self.config.get("owner_id") or _owner_id())
            if str(event.get_sender_id()) != owner:
                return "只对你用。"
            import busy_state as _busy

            data = _busy.set_busy(int(minutes or 120), str(reason or ""))
            until = time.strftime("%H:%M", time.localtime(float(data["until"])))
            logger.info(
                "[novira] 她判断他要忙：到 %s（%s）"
                % (until, str(reason or "")[:20])
            )
            return "已记下：忙到 %s。这段时间不主动找他。" % until
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[novira] mark_busy failed: {type(exc).__name__}")
            return "没记成：" + type(exc).__name__

    async def send_meme(
        self, event, query: str = "", category: str = "", which: str = ""
    ) -> str:
        """原样重发指定原图，或从表情库按含义挑图；本工具不生成新图。

        Args:
            query(string): 挑表情时描述想表达的意思；已知image_id也可直接填它。
            category(string): 可选的表情分类。
            which(string): 重发原图时填写本轮图片清单的image_id，不用旧图替代。
        """
        if not _co.uses(_sharing.for_event(self, event), _co.TOOLS["send_meme"]):
            return ""
        import meme_library as library
        from astrbot.api.message_components import Image
        from astrbot.core.message.message_event_result import MessageChain

        from . import media_understanding as media

        selected = which or (query if str(query).startswith("img:") else "")
        op = "send_existing" if selected else "send_meme"
        state = getattr(event, "_nebula_media", {}) or {}
        prior = next(
            (
                o
                for o in state.get("outcomes", [])
                if o["op"] == op and o.get("image_id") == selected
                if bool(selected) or o.get("query") == str(query)
            ),
            None,
        )
        if prior:
            return prior["message"]
        try:
            if selected:
                item = media.target_of(event, selected)
                if item is None:
                    return media.outcome(
                        event,
                        op,
                        selected,
                        False,
                        "没有找到指定原图，尚未发送。",
                        query=str(query),
                    )
                path = await media.local_image(item)
            else:
                hits = library.search(str(query), str(category), limit=12)
                if not hits:
                    return media.outcome(
                        event,
                        op,
                        "",
                        False,
                        "表情库里没有符合意思的图片，尚未发送。",
                        query=str(query),
                    )
                picked = hits[0]
                if len(hits) > 1 and query.strip():
                    provider = state.get("provider")
                    if provider is None:
                        import inspect

                        getter = getattr(
                            self.context, "get_using_provider_async", None
                        ) or getattr(self.context, "get_using_provider", None)
                        if getter is not None:
                            provider = getter()
                            if inspect.isawaitable(provider):
                                provider = await provider
                    if provider is not None:
                        choices = [
                            {
                                "id": h["id"],
                                "caption": h.get("caption"),
                                "tags": h.get("tags"),
                            }
                            for h in hits
                        ]
                        response = await provider.text_chat(
                            prompt=json.dumps(
                                {"meaning": query, "choices": choices},
                                ensure_ascii=False,
                            ),
                            contexts=[],
                            system_prompt='按表达含义选最贴切的一张；都不贴切就选null。只输出JSON：{"id":数字或null}',
                        )
                        raw = str(getattr(response, "completion_text", "") or "")
                        match = re.search("\\{.*\\}", raw, re.S)
                        chosen = json.loads(match.group(0) if match else raw).get("id")
                        picked = next((h for h in hits if h["id"] == chosen), None)
                        if picked is None:
                            return media.outcome(
                                event,
                                op,
                                "",
                                False,
                                "没有找到贴切的表情，这次没有发送。",
                                query=str(query),
                            )
                path = Path(str(picked.get("path") or ""))
                if not path.is_file():
                    return media.outcome(
                        event,
                        op,
                        "",
                        False,
                        "选中的表情原文件不可用，尚未发送。",
                        query=str(query),
                    )
            from .reply import action_status

            if not await action_status.send(
                event, "image", self.context.send_message, str(event.unified_msg_origin),
                MessageChain([Image.fromFileSystem(str(path))]),
            ):
                return media.outcome(event, op, selected, False, action_status.explain(["image"], state))
            if not selected:
                import image_pool

                image_pool.remember(
                    str(event.unified_msg_origin),
                    [
                        {
                            "ref": str(path),
                            "caption": str(picked.get("caption") or "已有表情"),
                            "media_kind": "sticker",
                            "meme_id": picked["id"],
                            "message_id": str(
                                getattr(event.message_obj, "message_id", "") or ""
                            ),
                        }
                    ],
                    origin="library",
                )
            self._meme_sent_at = time.time()
            return media.outcome(
                event,
                op,
                selected,
                True,
                "指定原图已原样发出，没有重新绘制。"
                if selected
                else "选中的表情已发出。",
                query=str(query),
            )
        except Exception as exc:  # noqa: BLE001 - Report adapter and provider failures at the tool boundary.
            logger.warning("[novira] Image resend failed: %s", type(exc).__name__)
            return media.outcome(
                event,
                op,
                selected,
                False,
                "这张图片尚未确认发出，本轮不会重复发送。",
                query=str(query),
            )

    async def meme_check(self, event, which: str = "") -> str:
        """核实指定图片是否真实存在于表情库，不把描述相似当成已经收藏。

        Args:
            which(string): 本轮清单中的image_id、序号或明确描述。
        """
        if not _co.uses(_sharing.for_event(self, event), _co.TOOLS["meme_check"]):
            return ""
        import hashlib
        from contextlib import closing

        import meme_library as library

        from . import media_understanding as media

        item = media.target_of(event, which)
        if item is None:
            return media.outcome(
                event, "check", which, False, "没有确定是哪张图，无法确认已收藏。"
            )
        try:
            path = await media.local_image(item)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            with closing(library._con()) as con:
                ident = library.find_duplicate(con, digest, library._dhash(path))
                row = con.execute(
                    "SELECT id,path FROM meme_items WHERE id=?", (ident,)
                ).fetchone()
                if row and Path(row["path"]).is_file():
                    state = getattr(event, "_nebula_media", None)
                    if state is not None:
                        state.setdefault("receipts", {})["file"] = True
                    return media.outcome(
                        event,
                        "check",
                        item["image_id"],
                        True,
                        f"这张图已在表情库中，编号{row['id']}。",
                        stored=True,
                    )
            return media.outcome(
                event,
                "check",
                item["image_id"],
                True,
                "这张图还没有收进表情库。",
                stored=False,
            )
        except Exception as exc:  # noqa: BLE001 - Report adapter and provider failures at the tool boundary.
            logger.warning(
                "[novira] Sticker verification failed: %s", type(exc).__name__
            )
            return media.outcome(
                event,
                "check",
                item["image_id"],
                False,
                "当前无法核实这张图，不能确认已收藏。",
            )

    async def save_meme(
        self,
        event,
        which: str = "",
        category: str = "其他",
        caption: str = "",
        tags: str = "",
    ) -> str:
        """把指定真实图片收进表情库。来源可以是收到的表情或已有绘图，本工具不生成图片。

        Args:
            which(string): 本轮图片清单里的image_id、序号或明确描述。
            category(string): 表情分类。
            caption(string): 这张图表达什么、适合什么场合。
            tags(string): 表达含义的标签，以空格分隔。
        """
        if not _co.uses(_sharing.for_event(self, event), _co.TOOLS["save_meme"]):
            return ""
        from contextlib import closing

        import image_pool
        import meme_library as library

        from . import media_understanding as media

        item = media.target_of(event, which)
        if item is None:
            return media.outcome(
                event, "save_meme", which, False, "没有确定要收藏的原图，尚未收藏。"
            )
        ident = item.get("image_id") or image_pool.image_id(
            str(event.unified_msg_origin), item
        )
        state = getattr(event, "_nebula_media", {}) or {}
        prior = next(
            (
                o
                for o in state.get("outcomes", [])
                if o["op"] == "save_meme" and o["image_id"] == ident and o["ok"]
            ),
            None,
        )
        if prior:
            return prior["message"]
        try:
            path = await media.local_image(item)
            result = library.add_file(
                str(path),
                category=category or "其他",
                caption=caption or item.get("caption", ""),
                tags=[t for t in tags.replace("，", " ").split() if t][:16],
                source="owner_sticker"
                if item.get("origin", "received") != "generated"
                else "generated_image",
                confidence=0.9,
            )
            ident_in_library = int(result.get("id") or 0)
            with closing(library._con()) as con:
                row = con.execute(
                    "SELECT path FROM meme_items WHERE id=?", (ident_in_library,)
                ).fetchone()
            if not row or not Path(row["path"]).is_file():
                return media.outcome(
                    event, "save_meme", ident, False, "表情库未确认保存成功。"
                )
            image_pool.mark_saved(
                str(event.unified_msg_origin),
                str(item.get("ref") or ""),
                ident_in_library,
            )
            item["meme_id"] = ident_in_library
            self._meme_saved_at = time.time()
            message = (
                f"这张已经在表情库里，编号{ident_in_library}。"
                if result.get("duplicate")
                else f"这张已收进表情库，编号{ident_in_library}。"
            )
            return media.outcome(
                event, "save_meme", ident, True, message, meme_id=ident_in_library
            )
        except Exception as exc:  # noqa: BLE001 - Report adapter and provider failures at the tool boundary.
            logger.warning("[novira] Sticker save failed: %s", type(exc).__name__)
            return media.outcome(
                event, "save_meme", ident, False, "这张图没有收藏成功。"
            )

    async def save_image(self, event, which: str = "", album: str = "") -> str:
        """把指定原图存进相册留念，不生成图片，也不等同于收藏表情。

        Args:
            which(string): 当前图片清单中的image_id。
            album(string): 可选相册名。
        """
        if not _co.uses(_sharing.for_event(self, event), _co.TOOLS["save_image"]):
            return ""
        from . import media_understanding as media

        return await media.archive_image(event, which, album)

    async def speak_aloud(self, event: AstrMessageEvent, text: str) -> str:
        """用语音条把这句话说给他听（只有私聊）。短句、语气重、想撒娇、想让他听见语气时，说出来可能更贴近此刻；发不发你自己判断。

        Args:
            text(string): 你要说出口的话，一到两句，别太长。
        """
        try:
            if not _co.uses(_sharing.for_event(self, event), "voice"):
                return "语音功能已关闭。"
            from .reply import voice_choice

            if getattr(event, "_nebula_voice_delivery", None) == voice_choice.key(event):
                return "这条消息已发过语音，不重复发送。"
            if (getattr(event, "_nebula_media", {}) or {}).get("delivery_states", {}).get("voice") == "unknown":
                return "语音已尝试发送，结果未知，不重复发送。"
            if not event.is_private_chat():
                return "语音只用在私聊。"
            owner = str(self.config.get("owner_id") or _owner_id())
            if str(event.get_sender_id()) != owner:
                return "语音只对你说。"
            body = str(text or "").strip()
            if not body:
                return "没说内容，没发语音。"
            from astrbot.api.message_components import Record
            from astrbot.core.message.message_event_result import MessageChain

            from .reply.voice import synth

            umo = str(event.unified_msg_origin)
            energy = None
            try:
                import energy as _e

                energy = float((_e.read() or {}).get("value") or 0)
            except Exception:
                energy = None
            from .reply import action_status

            action_status.mark(event, "voice", "failed")
            audio = await synth(
                self.context,
                umo,
                body,
                dims={},
                energy=energy,
                hour=datetime.datetime.now().hour,
                kind="private",
            )
            if not audio:
                return "语音没发出去。就跟他说：可能出了点问题，发不出来语音。"
            window = getattr(event, "_novira_voice_window", None)
            if window:
                if window.revise("synthesis"):
                    return ""
                window.locked = True
            delivered = await action_status.send(
                event, "voice", self.context.send_message, umo,
                MessageChain([Record(file=str(audio), text=body)]),
            )
            if not delivered:
                return ("语音发送失败。" if event._nebula_media["delivery_states"]["voice"] == "failed"
                        else "语音已尝试发送，结果未知，不重复发送。")
            event._nebula_voice_delivery = voice_choice.key(event)
            event._nebula_voice_delivery_text = body
            logger.info("[novira] 她自己决定发语音：%s" % body[:30])
            try:
                import json as _json_v
                import time as _time_v

                import paths as _paths_v

                _vf = pathlib.Path(_paths_v.PLUGIN_DATA_DIR) / "voice_last.json"
                _vf.parent.mkdir(parents=True, exist_ok=True)
                _vf.write_text(
                    _json_v.dumps({"at": _time_v.time()}), encoding="utf-8"
                )
            except Exception:  # noqa: BLE001
                pass
            # 记进历史，并标成语音：以后她看历史就分得清哪句是声音、哪句是打字
            try:
                hist = getattr(self, "history", None)
                if _co.uses(_sharing.for_event(self, event), "history") and hist is not None:
                    sender = str(umo).rsplit(":", 1)[-1]
                    is_group = "group" in str(umo).lower()
                    key = ("group:" + sender) if is_group else sender
                    hist.append(
                        key,
                        "assistant",
                        body,
                        time.time(),
                        meta={"voice": True, "platform": event.get_platform_name(), "umo": umo,
                              "action_scope": getattr(event, "_novira_action_scope", ""),
                              "action_status": {"voice": "accepted"},
                              "voice_scope": getattr(event, "_nebula_voice_scope", ""),
                              "session_kind": "private"},
                    )
                    hist.save()
                    from .store.archive import record as archive_voice

                    archived = archive_voice(
                        self.store,
                        key,
                        "assistant",
                        body,
                        time.time(),
                        kind="group" if is_group else "private",
                        meta={
                            "voice": True,
                            "platform": "qq",
                            "reply_to_user_msg_id": str(
                                getattr(event.message_obj, "message_id", "") or ""
                            ),
                        },
                    )
                    if not archived:
                        logger.warning("Delivered voice transcript was not archived")
            except Exception:
                pass
            return "语音已发出去。"
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[novira] speak_aloud failed: {type(exc).__name__}")
            if (getattr(event, "_nebula_media", {}) or {}).get("delivery_states", {}).get("voice") == "unknown":
                return "语音已尝试发送，结果未知，不重复发送。"
            return "语音没发出去。就跟他说：可能出了点问题，发不出来语音。"

    async def qq_profile(self, event, user_id: str = "") -> str:
        """看一个人的 QQ 资料：昵称、等级、群名片、亲密度。

        Args:
            user_id(string): QQ 号；留空就看当前说话的人
        Returns:
            一两行资料描述。
        """
        try:
            import sys

            _here = os.path.dirname(os.path.abspath(__file__))
            if _here not in sys.path:
                sys.path.insert(0, _here)
            from abilities import Abilities

            if not self._module_on("qq"):
                return
            abilities = getattr(self, "_abilities", None)
            if abilities is None:
                abilities = Abilities(self)
                self._abilities = abilities
            abilities.attach(event)
            data = await abilities.ext.profile(str(user_id or event.get_sender_id()))
            return str(data.get("text") or "查不到这个人")
        except Exception as exc:
            return f"查不到：{type(exc).__name__}"

    async def qq_signature(self, event, text: str) -> str:
        """改自己的 QQ 签名。只在对方明确要你改的时候用。

        Args:
            text(string): 新签名，12 个字以内
        Returns:
            改没改成的说明。
        """
        try:
            import sys

            _here = os.path.dirname(os.path.abspath(__file__))
            if _here not in sys.path:
                sys.path.insert(0, _here)
            from abilities import Abilities

            if not self._module_on("qq"):
                return
            abilities = getattr(self, "_abilities", None)
            if abilities is None:
                abilities = Abilities(self)
                self._abilities = abilities
            abilities.attach(event)
            ok, note = await abilities.ext.set_signature(str(text)[:24])
            return note
        except Exception as exc:
            return f"没改成：{type(exc).__name__}"

    async def memory_write(
        self,
        event,
        text: str,
        category: str = "其他",
        tags: str = "",
        importance: float = 0.6,
        locked: bool = False,
    ) -> str:
        """把一件值得记住的事写进长期记忆。

        Args:
            text(string): 要记的内容
            category(string): 身份/自我/习惯/关系/约定/喜好/底线/事件/其他
            tags(string): 逗号分隔的标签
            importance(number): 0~1 重要度
            locked(bool): 是否锁定为不可忘
        Returns:
            写入结果。
        """
        if not self._diary_allowed(event):
            return "私人记忆只在本人私聊里使用；群聊或其他会话不读取、不修改。"
        tag_list = [
            t.strip() for t in (tags or "").replace("，", ",").split(",") if t.strip()
        ]
        conflict = self.store.find_conflict(text)
        if conflict and not locked:
            pid = self.store.add_pending(
                text,
                category=category or "其他",
                tags=tag_list,
                importance=max(0.0, min(1.0, float(importance))),
                confidence=0.6,
                reason=f"可能与 #{conflict['id']} 冲突：{conflict['text']}",
            )
            return f"这条可能和 #{conflict['id']} 冲突，先放进待整理（#{pid}）。"
        mid = await asyncio.to_thread(
            record,
            self.store,
            text,
            category=category or "其他",
            tags=tag_list,
            importance=max(0.0, min(1.0, float(importance))),
            source="agent",
            protected=1 if locked else 0,
            eval_result=(
                {
                    **explicit_retention(text, category, locked),
                    "state": "active",
                    "source_type": "explicit",
                    "confidence": 1.0,
                    "evidence": text,
                    "reason": "你本轮明确要求记住，写入文本逐字来自本轮原话",
                    "wake_cues": tag_list,
                    "relation_type": "none",
                    "direction": {},
                }
                if str(text or "").strip()
                and str(text).strip() in str(event.message_str or "")
                else None
            ),
        )
        self.store.auto_link(mid)
        await self._semantic_link(mid)
        try:
            self.relationship.refresh_from_memories(
                self.store, self.experiences.identity()
            )
        except (ValueError, TypeError, OSError, sqlite3.Error):
            pass
        ev = self.store.eval_of(mid) or {}
        if ev.get("state") == "pending_eval":
            return f"已存入待评估（#{mid}），复核后才参与召回。"
        return f"已记住（#{mid}）。"

    async def persona_change(
        self,
        event,
        old_fragment: str,
        new_fragment: str,
        reason: str,
        risk: str,
        his_feel: str,
        his_words: str,
        mode: str = "replace",
        section: str = "",
    ) -> str:
        """改自己的人设卡——先自己问自己三个问题，再来问你，他答应了才能改。

        用法：想改的时候，先把「为什么想改」「这么改可能对我有什么坏处」
        「我怕你不喜欢哪一点」想清楚，亲口说给你听；
        他说行，再调这个工具，his_words 填他答应时的原话。

        Args:
            old_fragment(string): 现在人设里要改的那段原文（一字不差）
            new_fragment(string): 换成什么
            reason(string): 为什么想改，一句话
            risk(string): 这么改可能对她自己有什么坏处
            his_feel(string): 她怕你可能不喜欢哪一点
            his_words(string): 你答应时说的原话
        mode(string): 替换写 replace；只想在某一节里加一句就写 add
        section(string): add 的时候加在哪一节，比如「说话」「性子」「能力」
        Returns:
            成功或失败的原因。
        """
        if not _co.uses(_sharing.for_event(self, event), _co.TOOLS["persona_change"]):
            return ""
        if not self._diary_allowed(event):
            return "改自己的事只在本人私聊里做。"
        try:
            import persona_edit as _pe
        except ImportError:
            from . import persona_edit as _pe  # type: ignore[no-redef]
        try:
            res = await asyncio.to_thread(
                _pe.edit,
                old_fragment,
                new_fragment,
                his_words,
                reason,
                risk,
                his_feel,
                mode=mode,
                section=section,
                persona_id=__import__("identity_who").persona_id(),
                session_id=str(event.get_sender_id()),
                current_user_text=str(event.message_str or ""),
            )
        except Exception as exc:  # noqa: BLE001
            return "没改成：%s" % type(exc).__name__
        if res.get("ok"):
            logger.info("[novira] 她改了自己的人设（版本 #%s）" % res.get("id"))
            return "改好了，之前那版我留着，随时能退回去。"
        return "没改：%s" % res.get("why")

    async def look_up(self, event, query: str) -> str:
        """自己想看什么就自己查一下。

        查到的东西是你自己看的；看完了用你自己的话说出来，
        想记下来就记，不想记也可以不提。

        Args:
            query(string): 想查的东西，尽量具体
        Returns:
            搜到的几条标题和摘要；没有就给空。
        """
        if not _co.uses(_sharing.for_event(self, event), _co.TOOLS["look_up"]):
            return ""
        body = str(query or "").strip()
        if not body:
            return "没说要查什么。"
        if not self._diary_allowed(event):
            return "这个会话里不查东西。"
        try:
            import self_study as _sl
            import websearch as _ws
        except ImportError:
            from . import self_study as _sl  # type: ignore[no-redef]
            from . import websearch as _ws  # type: ignore[no-redef]
        try:
            from . import life_events
            lookup_scope = life_events.scope()
            items = await _ws.search(body, count=4)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[novira] look_up failed: {type(exc).__name__}")
            return "这次没查到，网那边没给东西。"
        if not items:
            return "没搜到相关的东西。"
        # Bind a successful result to this request, even if other conversations finish first.
        lines = []
        for one in items[:4]:
            title = str(one.get("title") or "").strip()
            snippet = str(one.get("content") or one.get("snippet") or "").strip()
            if title or snippet:
                lines.append("- %s：%s" % (title[:40], snippet[:120]))
        if lines:
            first = next(one for one in items[:4] if str(one.get("title") or "").strip()
                         or str(one.get("content") or one.get("snippet") or "").strip())
            try:
                await asyncio.to_thread(_sl.record_own_lookup,self.store,body,lines[0][2:],
                                        str(first.get("url") or ""),who=lookup_scope)
            except Exception as exc:
                logger.warning("[novira] Lookup recording failed: %s", type(exc).__name__)
        return "\n".join(lines) or "没搜到能看的内容。"

    async def search_chat_archive(self, event, query: str) -> str:
        """Look up earlier original words only when needed for this private chat.

        Args:
            query(string): Specific words, names or phrases to find in earlier dialogue.

        Returns:
            Up to three private-chat passages within 1200 characters.
        """
        if not _co.uses(_sharing.for_event(self, event), "memory"):
            return ""
        if not event.is_private_chat() or str(event.get_sender_id()) != _owner_id():
            return "只能查询当前本人私聊的原文。"
        from .store.archive import conversation_context

        found = await asyncio.to_thread(
            conversation_context,
            self.store,
            str(event.get_sender_id()),
            before=time.time(),
            terms=[query, *self._keywords(query)],
            max_chars=1200,
        )
        return found["prompt"] or "没有找到匹配的原文片段。"

    async def memory_search(self, event, query: str, limit: str = "5") -> str:
        """检索长期记忆。

        Args:
            query(string): 想找的关键词或事情
            limit(string): 返回条数，1~10
        Returns:
            匹配到的记忆列表。
        """
        if not self._diary_allowed(event):
            return "私人记忆只在本人私聊里使用；群聊或其他会话不读取、不修改。"
        recall = parse_recall_query(query)
        if recall.get("memory_id"):
            mid = recall["memory_id"]
            row = self.store.get(mid)
            if not row:
                return f"没有找到 #{mid} 这条记忆。"
            if not self.store.injectable(mid):
                return f"#{mid} 有记录，但当前状态不可用（复核/归档/隔离或已过期）。"
            return f"#{mid} [{row.get('category')}] {row.get('text')}"
        hits = self.store.search_text(query, max(1, min(10, int(limit))))
        if not hits:
            return "没有找到相关记忆。"
        return "\n".join(f"#{h['id']} [{h['category']}] {h['text']}" for h in hits)

    async def memory_fact_history(self, event, topic: str) -> str:
        """查明确改口的历史版本，仅本人私聊；旧认识不当作当前事实。

        Args:
            topic(string): 需要查询历史变化的具体对象词。
        """
        if not self._diary_allowed(event):
            return "仅支持本人私聊查询。"
        rows = self.store.fact_versions(topic=topic, limit=5)
        if not rows:
            return "未查到这个对象已确认的改口历史，不能据此说从未提过。"
        return "\n".join(
            f"{r['effective_at']} 起的新版本 #{r['new_id']}：{r['current_text']}；"
            f"[此前历史，非当前认识] #{r['old_id']}：{r['old_text']}"
            for r in rows
        )

    async def memory_lock(self, event, memory_id: str, locked: bool = True) -> str:
        """把一条记忆标成「我永远不想忘」，或者取消。

        这是你自己的权力：只有你按下去的才算你觉得该永久留住，
        系统不会替你决定什么该忘不掉。遇到一件你觉得丢了会疼的事，
        用这个把它锁住；后悔了再解锁就行。

        Args:
            memory_id(string): 记忆编号
            locked(bool): true=锁定，false=解锁
        Returns:
            操作结果。
        """
        if not self._diary_allowed(event):
            return "私人记忆只在本人私聊里使用；群聊或其他会话不读取、不修改。"
        changed = self.store.lock(int(memory_id), bool(locked))
        return "已锁定。" if changed else "没找到这条记忆。"

    async def memory_recover(self, event, memory_id: str) -> str:
        """短暂找回因到期淡忘而归档的旧记忆，作为历史，不重启旧待办。

        Args:
            memory_id(string): 已知的旧记忆编号。

        Returns:
            找回结果；只在本人私聊中可用，历史检索保留七天。
        """
        if not self._diary_allowed(event):
            return "只能在本人私聊中找回历史记忆。"
        try:
            restored = self.store.recover(int(memory_id))
        except (ValueError, TypeError):
            return "记忆编号无效，尚未修改。"
        if not restored:
            return "这条不属于可以找回的到期旧记忆，未启用。"
        return "已作为历史找回，七天内可检索；原来的截止时间不变，不当成仍待办。"

    async def memory_pending(self, event, limit: str = "10") -> str:
        """查看待整理的记忆候选。

        Args:
            limit(string): 返回条数，1~20
        Returns:
            待整理列表。
        """
        if not self._diary_allowed(event):
            return "私人记忆只在本人私聊里使用；群聊或其他会话不读取、不修改。"
        items = self.store.list_pending(max(1, min(20, int(limit))))
        if not items:
            return "没有待整理的记忆。"
        return "\n".join(
            f"#{i['id']} [{i['category']}] {i['text']}（置信 {self._conf_text(i.get('confidence'))}）"
            for i in items
        )

    async def memory_review(self, event, limit: str = "10") -> str:
        """列出待评估/待复核的记忆。

        Args:
            limit(string): 返回条数，1~20
        Returns:
            待复核列表。
        """
        if not self._diary_allowed(event):
            return "私人记忆只在本人私聊里使用；群聊或其他会话不读取、不修改。"
        items = self.store.list_eval_review(max(1, min(20, int(limit))))
        if not items:
            return "没有待评估或待复核的记忆。"
        return "\n".join(self._review_line(i) for i in items)

    async def memory_review_approve(
        self,
        event,
        memory_id: str,
        retention: str = "",
        always_inject: str = "false",
        window_days: str = "",
        valid_until: str = "",
        note: str = "",
        relation_id: str = "",
        candidate_ids: str = "",
    ) -> str:
        """批准一条待评估/待复核记忆，必须给出 retention。

        Args:
            memory_id(string): 记忆编号
            retention(string): core/slow/fast/short
            always_inject(string): true/false
            window_days(string): slow/fast 的天数
            valid_until(string): short 的 ISO 到期时间
            note(string): 复核说明
            relation_id(string): 人工确认要引用的旧记忆编号，没有就留空
            candidate_ids(string): 本次人工确认允许的旧记忆编号，逗号分隔
        Returns:
            结果。
        """
        if not self._diary_allowed(event):
            return "私人记忆只在本人私聊里使用；群聊或其他会话不读取、不修改。"
        mid = int(memory_id)
        item = next(
            (x for x in self.store.list_eval_review(100) if x["id"] == mid), None
        )
        if not item:
            return "没找到待评估/待复核记录。"
        wd = int(window_days) if str(window_days).strip() else None
        rid = int(relation_id) if str(relation_id).strip() else None
        cand = []
        for x in str(candidate_ids or "").replace("，", ",").split(","):
            x = x.strip()
            if x:
                try:
                    cand.append(int(x))
                except ValueError:
                    pass
        ev = {
            "retention": retention,
            "always_inject": always_inject,
            "state": "active",
            "source_type": item.get("source_type") or "unknown",
            "evidence": item.get("evidence") or "",
            "confidence": item.get("confidence") or 0,
            "reason": note or item.get("review_reason") or "",
            "wake_cues": [],
            "relation_type": "supplement" if rid else "none",
            "relation_id": rid,
            "candidate_ids": cand,
            "valid_until": valid_until or None,
            "window_days": wd,
        }
        ok = self.store.approve_eval(mid, ev, cand)
        if not ok:
            return "评估未通过校验（或引用不在本次候选集），仍保持待评估/待复核。"
        if ok["state"] != "active":
            return f"评估已保存，但仍待复核（#{mid}，state={ok['state']}），尚未激活。"
        return f"已批准（#{mid}，{ok['retention']}，state={ok['state']}）。"

    async def memory_review_reject(self, event, memory_id: str, note: str = "") -> str:
        """拒绝一条待评估/待复核记忆，归档处理。"""
        if not self._diary_allowed(event):
            return "私人记忆只在本人私聊里使用；群聊或其他会话不读取、不修改。"
        mid = int(memory_id)
        self.store.reject_eval(mid, note or "manual_reject")
        return f"已拒绝并归档（#{mid}）。"

    async def memory_audit(self, event, memory_id: str = "", limit: str = "10") -> str:
        """查看记忆审计记录。

        Args:
            memory_id(string): 可选，只看某条记忆
            limit(string): 返回条数，1~30
        """
        if not self._diary_allowed(event):
            return "私人记忆只在本人私聊里使用；群聊或其他会话不读取、不修改。"
        mid = int(memory_id) if str(memory_id).strip() else None
        rows = self.store.audit_for(mid, max(1, min(30, int(limit))))
        if not rows:
            return "没有审计记录。"
        return "\n".join(
            f"{r['at']} #{r['memory_id']} {r['event']} {r['detail'] or ''}"
            for r in rows
        )

    async def memory_approve(self, event, pending_id: str) -> str:
        """把一条待整理记忆正式收下。

        Args:
            pending_id(string): 待整理编号
        Returns:
            结果。
        """
        if not self._diary_allowed(event):
            return "私人记忆只在本人私聊里使用；群聊或其他会话不读取、不修改。"
        mid = await asyncio.to_thread(
            self.store.approve_pending, int(pending_id)
        )
        if not mid:
            return "没找到这条待整理。"
        ev = self.store.eval_of(mid) or {}
        if ev.get("state") == "pending_eval":
            return f"已收下但待评估（#{mid}），尚不参与召回。"
        return f"已收下（#{mid}）。"

    async def memory_reject(self, event, pending_id: str) -> str:
        """丢弃一条待整理记忆。

        Args:
            pending_id(string): 待整理编号
        Returns:
            结果。
        """
        if not self._diary_allowed(event):
            return "私人记忆只在本人私聊里使用；群聊或其他会话不读取、不修改。"
        changed = self.store.reject_pending(int(pending_id))
        return "已丢弃。" if changed else "没找到这条待整理。"

    async def memory_forget(self, event, memory_id: str) -> str:
        """把一条普通记忆归档（锁定的不会动）。

        Args:
            memory_id(string): 记忆编号
        Returns:
            结果。
        """
        if not self._diary_allowed(event):
            return "私人记忆只在本人私聊里使用；群聊或其他会话不读取、不修改。"
        changed = self.store.archive(int(memory_id))
        return "已归档。" if changed else "没找到，或它是锁定记忆。"

    async def memory_timeline(self, event, limit: str = "20") -> str:
        """按时间看我们经历过的事。

        Args:
            limit(string): 返回条数，1~50
        Returns:
            时间线。
        """
        if not self._diary_allowed(event):
            return "私人记忆只在本人私聊里使用；群聊或其他会话不读取、不修改。"
        items = self.store.timeline(max(1, min(50, int(limit))))
        if not items:
            return "还没有记忆。"
        return "\n".join(
            f"{m['created_at']} [{m['category']}] {m['text']}" for m in items
        )

    async def memory_story(self, event) -> str:
        """把这些记忆写成一段“我们怎么走到今天”的自我叙述。

        Returns:
            一段第一人称的故事。
        """
        if not self._diary_allowed(event):
            return "私人记忆只在本人私聊里使用；群聊或其他会话不读取、不修改。"
        items = self.store.timeline(40)
        if not items:
            return "没有可用于叙述的已启用记忆。"
        message_id = str(
            getattr(getattr(event, "message_obj", None), "message_id", "") or ""
        )
        if not message_id:
            return "这次请求缺少消息编号，未发起故事生成。"
        if self.budget is None or not self._bool("budget_enabled", True):
            return "故事生成的付费调用已暂停；仍可用时间线查看记忆。"
        scope = str(getattr(event, "unified_msg_origin", "") or "dad/private")
        request_key = (
            "story:"
            + hashlib.sha256(
                (scope + ":" + str(event.get_sender_id()) + ":" + message_id).encode()
            ).hexdigest()
        )
        transport = BudgetHTTP(self.budget, httpx, request_key, "story")
        return await asyncio.to_thread(
            narrator.story, items, request_transport=transport
        )

    def _diary_allowed(self, event):
        """Restrict this private diary's tools to its actual owner conversation.

        Args:
            event: Framework event, not a model-provided identity.

        Returns:
            Whether an enabled plugin is serving Dad's actual private conversation.
        """
        try:
            return (
                self._bool("enabled", True)
                and event.is_private_chat()
                and str(event.get_sender_id()) == _owner_id()
            )
        except (AttributeError, TypeError):
            return False

    async def diary_write(
        self, event, text: str, date: str = "", mood: str = ""
    ) -> str:
        """写今天的日记，或补写某一天。

        Args:
            text(string): 日记内容
            date(string): 日期，可写 2026-10-28 / 10月28号；不填就是今天
            mood(string): 当天心情，可空
        Returns:
            写入结果。
        """
        if not self._diary_allowed(event):
            return "这本日记只在本人的私聊中读写。"
        dates = diary_dates.resolve(date) if date else []
        if date and len(dates) != 1:
            return "日期没有明确到一天，日记尚未写入；请说明是哪一天。"
        day = dates[0] if dates else datetime.datetime.now().strftime("%Y-%m-%d")
        if day > datetime.datetime.now().strftime("%Y-%m-%d"):
            return "不能把未来的一天写成已发生的日记；愿望和计划可以写在今天。"
        try:
            mid = self.store.add_diary(day, text, mood=mood, source="agent_reflection")
        except ValueError:
            return "日记内容或日期无效，尚未写入。"
        return f"日记已保存在 {day}（#{mid}），作为随手记，不自动变成长期事实。"

    async def diary_lookup(self, event, date_text: str) -> str:
        """按日期查那天的日记。

        Args:
            date_text(string): 日期说法，如 2026-10-28 / 10月28号 / 昨天 / 上周三
        Returns:
            那天的日记内容。
        """
        if not self._diary_allowed(event):
            return "这本日记只在本人的私聊中查阅。"
        dates = diary_dates.resolve(date_text)
        if not dates:
            return "我没听出是哪一天，你可以说几月几号。"
        entries = self.store.diary_by_dates(dates)
        if not entries:
            return f"{dates[0]} 那天没有写日记。"
        return "\n\n".join(
            diary_text(e) for e in choose_entries(entries, date_text)[:3]
        )

    async def diary_dates_tool(self, event) -> str:
        """列出有日记的日期和天数。

        Returns:
            日期列表。
        """
        if not self._diary_allowed(event):
            return "这本日记只在本人的私聊中查阅。"
        rows = self.store.diary_dates()
        if not rows:
            return "还没有日记。"
        return "\n".join(f"{r['date']}（{r['n']} 条）" for r in rows)

    async def qzone_last_post_tool(self, event) -> str:
        """读回最近一次空间发布的回执。

        只在本人私聊里可用；没有记录时如实说没有。

        Returns:
            回执摘要，或没有记录。
        """
        if not self._diary_allowed(event):
            return "这条只在本人私聊里查。"
        # 桥接在能力实例上，不在主插件自身：主插件只有 _abilities。
        # 没初始化就按既有本地路径建一个，不假装有 self.ext。
        try:
            if not self._module_on("qq"):
                return
            abilities = getattr(self, "_abilities", None)
            if abilities is None:
                from abilities import Abilities

                abilities = Abilities(self)
                self._abilities = abilities
            bridge = abilities.ext.qzone
        except Exception:
            return "能力还没就绪，这会儿查不了发布记录。"
        try:
            info = bridge.last_post()
        except Exception as exc:
            # 读取失败 ≠ 从未发布，不能混成一句话
            return "读发布记录时出错了（%s）。" % type(exc).__name__
        if not info or not info.get("found"):
            return "还没有发过说说。"
        fid = str(info.get("fid") or "")
        verified = bool(info.get("fid_verified"))
        tail = (
            fid + ("（平台确认）" if verified else "（平台未返回 ID）")
            if fid
            else "（平台未返回 ID）"
        )
        return "\n".join(
            [
                "时间：%s" % (info.get("occurred_at") or "未知"),
                "账号：%s" % (info.get("account") or "未知"),
                "执行者：%s" % (info.get("executor") or "未知"),
                "状态：%s" % (info.get("status") or "未知"),
                "编号：%s" % tail,
                "正文：%s" % (info.get("content") or ""),
            ]
        )

    # ================================================================ 指令

    def _speaker_label(self, event: AstrMessageEvent) -> str:
        """这一句是谁说的：本人用称呼，别人用他的昵称，取不到就「对方」。"""
        try:
            sender = str(event.get_sender_id() or "")
            _group_label = self.config.get("owner_label_group", "")
            if sender and sender == _owner_id():
                label = ""
                try:
                    if not event.is_private_chat():
                        from .identity_who import owner_label_group as _olg

                        label = _olg()
                    else:
                        from .identity_who import owner_label as _ol

                        label = _ol()
                except Exception:  # noqa: BLE001
                    label = ""
                if not label or label == "对方":
                    label = str(self.config.get("owner_label") or "").strip()
                return label or "对方"
            name = ""
            try:
                name = str(event.get_sender_name() or "").strip()
            except Exception:  # noqa: BLE001
                name = ""
            return name or "对方"
        except Exception:  # noqa: BLE001
            return "对方"


    def _draw_config(self) -> dict:
        """画室配置：从插件配置读，没填就空着。"""
        out = {}
        for key, value in (
            ("draw_enabled", self.config.get("draw_enabled")),
            ("draw_api_key", self.config.get("draw_api_key")),
            ("draw_base_url", self.config.get("draw_base_url")),
            ("draw_model", self.config.get("draw_model")),
            ("draw_size", self.config.get("draw_size")),
            ("draw_face_ref", self.config.get("draw_face_ref")),
            ("draw_proxy", self.config.get("draw_proxy")),
        ):
            if value not in (None, ""):
                out[key] = value
        return out

    async def draw_image(self, event, prompt: str = "", reference: str = "") -> str:
        """按描述画一张图；他给了参考图就把参考一起带上。

        Args:
            prompt(string): 想画什么，写具体一点。
            reference(string): 可选。要他本轮发的某张图当参考时，填 image_id 或序号。
        """
        if not _co.uses(_sharing.for_event(self, event), _co.TOOLS["draw_image"]):
            return ""
        import asyncio as _asyncio

        from .abilities import draw as _draw
        from .abilities.draw_studio_refs import ReferenceStore
        from .abilities.draw_studio_service import ImageService

        cfg = self._draw_config()
        st = _draw.status(cfg)
        if not st["ready"]:
            return ""
        root = pathlib.Path(_draw.studio_root())
        key_file = pathlib.Path(_draw.studio_key_file(cfg))
        # 参考图来源：他给的图 / 她自己的人脸锚图（沿用原画室的库）
        refs = []
        try:
            from . import media_understanding as _media

            which = str(reference or "").strip()
            item = _media.target_of(event, which) if which else _media.target_of(event, "")
            if item is None and not which:
                state = getattr(event, "_nebula_media", {}) or {}
                received = [
                    i
                    for i in state.get("catalog", [])
                    if str(i.get("origin") or "received") == "received"
                ]
                item = received[0] if received else None
            if item is not None:
                refs.append(await _media.local_image(item))
        except Exception as exc:  # noqa: BLE001
            logger.debug("[novira] 取参考图失败: %s" % type(exc).__name__)

        is_self = _draw.looks_like_self_portrait(str(prompt or ""))
        if is_self:
            try:
                anchor = ReferenceStore(root / "references").load()
                if anchor:
                    refs = list(anchor)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[novira] 人脸锚图读不出: %s" % type(exc).__name__)

        # 带上锚图时，提示词里明确要求保持同一张脸，否则模型会自由发挥
        prompt_text = str(prompt or "")
        # 他说了风格就按他的来；他没说、是她自己加的风格词，就删掉
        try:
            _user_said = str(getattr(event, "message_str", "") or "")
        except Exception:  # noqa: BLE001
            _user_said = ""
        _style_asked = _draw.wants_style(_user_said)
        if is_self and refs and not _style_asked:
            prompt_text = _draw.strip_style(prompt_text)
        if is_self and refs:
            _lock = (
                "【身份锁定】参考图里的那个人就是主角，必须是同一张脸："
                "五官比例、脸型、眼型、瞳色（琥珀棕）、发色（银白）、"
                "龙角、尖耳、珍珠白龙尾都与参考图一致。"
            )
            if _style_asked:
                _lock += "按他要求的画风绘制，但人物仍是参考图这个人。"
            else:
                _lock += "风格跟随参考图（写真感），不要改成 Q 版、简笔、二次元平涂。"
            prompt_text = _lock + "\n画面描述：" + prompt_text

        logger.info(
            "[novira] 画图参考：%d 张（画她=%s）%s prompt=%.36s"
            % (
                len(refs),
                is_self,
                [pathlib.Path(str(r)).name for r in refs],
                str(prompt or ""),
            )
        )

        from .reply import action_status

        action_status.mark(event, "draw", "failed")
        event._nebula_media["draw_attempted"] = True
        service = ImageService(
            root=root / "images",
            key_file=key_file,
            model=str(cfg.get("draw_model") or "gpt-image-2.5-flare"),
            daily_limit=int(cfg.get("draw_daily_limit") or 30),
        )
        request_key = "nebula:%s:%s" % (
            str(getattr(event, "unified_msg_origin", "")),
            str(getattr(getattr(event, "message_obj", None), "message_id", "") or id(event)),
        )
        try:
            result = await _asyncio.to_thread(
                service.generate,
                request_key,
                prompt_text,
                None,
                refs,
                "xiaop" if is_self else None,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[novira] 画图调用失败: %s" % type(exc).__name__)
            return ""

        state = str(result.get("state") or "")
        path = str(result.get("path") or "")
        if state != "generated" or not path or not pathlib.Path(path).is_file():
            logger.warning(
                "[novira] 画图没成：state=%s error=%s"
                % (state, str(result.get("error") or "")[:80])
            )
            return ""

        try:
            from astrbot.api.message_components import Image
            from astrbot.core.message.message_event_result import MessageChain

            chain = MessageChain([Image.fromFileSystem(path)])
        except Exception as exc:  # noqa: BLE001
            logger.warning("[novira] 画好了但组消息失败: %s" % type(exc).__name__)
            return ""
        try:
            if not await action_status.send(
                event, "draw", self.context.send_message, str(event.unified_msg_origin), chain
            ):
                return ""
        except Exception as exc:  # noqa: BLE001
            logger.warning("[novira] 画好了但发送失败: %s" % type(exc).__name__)
            return ""

        try:
            event._nebula_draw_done = str(
                getattr(event.message_obj, "message_id", "") or ""
            )
            from . import media_understanding as _media2

            _media2.outcome(event, "draw", "", True, "（已发出一张图）")
        except Exception:  # noqa: BLE001
            pass
        return "（图已经发出去了）"

    async def cmd_novira(self, event: AstrMessageEvent):
        """星芽：状态 / 记忆 <词> / 面板"""
        parts = (event.message_str or "").strip().split()
        args = parts[1:] if len(parts) > 1 else []
        action = args[0] if args else ""

        if not action or action in ("帮助", "help"):
            yield event.plain_result(
                "星芽：状态 / 记忆 <词> / 面板\n"
                "例：星芽 状态　星芽 记忆 尾巴"
            )
            return

        if not event.is_private_chat() or str(event.get_sender_id()) != _owner_id():
            yield event.plain_result("这些私聊里再说。")
            return

        if action == "状态":
            lines = ["星芽在。"]
            try:
                energy = getattr(self, "energy", None)
                value = energy.read().get("value") if energy is not None else None
                if value is not None:
                    lines.append("精力：%s/100" % int(float(value)))
            except Exception:  # noqa: BLE001
                pass
            try:
                affect = getattr(self, "affect", None)
                if affect is not None and getattr(affect, "enabled", False):
                    dims = affect.dims(self.experiences.identity())
                    if isinstance(dims, dict) and dims:
                        top = max(dims.items(), key=lambda kv: float(kv[1] or 0))[0]
                        names = {
                            "joy": "高兴",
                            "anger": "生气",
                            "sadness": "难过",
                            "fear": "不安",
                            "affection": "亲近",
                            "aversion": "不想靠近",
                            "desire": "想要",
                        }
                        lines.append("情绪：%s" % names.get(top, top))
            except Exception:  # noqa: BLE001
                pass
            yield event.plain_result("\n".join(lines))
            return

        if action == "记忆":
            word = " ".join(args[1:]).strip()
            if not word:
                yield event.plain_result("要找什么？例：星芽 记忆 尾巴")
                return
            try:
                hits = self.store.search_text(word, 5)
            except Exception:  # noqa: BLE001
                hits = []
            if not hits:
                yield event.plain_result("没找到相关的。")
                return
            yield event.plain_result(
                "\n".join(
                    "#%s [%s] %s"
                    % (h.get("id"), h.get("category") or "其他", h.get("text"))
                    for h in hits
                )
            )
            return

        if action == "面板":
            yield event.plain_result(
                "面板在设置里配的那台机器上：NEBULA 服务，默认 3220 端口。"
            )
            return

        yield event.plain_result("不认识的子命令。发「星芽 帮助」看能做什么。")


    def _lesson_limits(self):
        """她学到的东西：保留上限和每轮注入字数（设置页可改）。"""
        try:
            return (
                int(self.config.get("lesson_max_active") or 30),
                int(self.config.get("lesson_inject_chars") or 600),
            )
        except (TypeError, ValueError):
            return (30, 600)




    def _register_panel_proxy(self):
        """把面板代理挂到 AstrBot 后台同源路径下（远程访问用）。"""
        try:
            from . import panel_proxy as _proxy

            ok = _proxy.register(
                self.context, getattr(self, "name", "novira")
            )
            if ok:
                logger.info(
                    "[novira] 面板代理已挂载："
                    "/api/plugins/extensions/<插件>/xiaop_panel/"
                )
            else:
                logger.info("[novira] 这个 AstrBot 不支持面板代理，"
                            "远程访问请打开「允许局域网访问面板」")
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[novira] 面板代理没挂上（不影响本机）：%s"
                % type(exc).__name__
            )

    def _start_panel(self):
        """把自带面板在后台线程里跑起来；端口被占用就跳过。"""
        try:
            if not bool(self.config.get("panel_enabled", True)):
                logger.info("[novira] 自带面板是关着的（panel_enabled=false）")
                return
        except Exception:  # noqa: BLE001
            pass
        try:
            port = int(self.config.get("panel_port") or 3220)
        except (TypeError, ValueError):
            port = 3220
        try:
            import socket

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.6)
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    logger.info(
                        "[novira] 面板端口 %d 已经在用了，跳过自带面板" % port
                    )
                    return
        except Exception:  # noqa: BLE001
            pass

        import threading

        closing = self._panel_closing = threading.Event()

        def _run():
            try:
                import importlib.util
                import os as _os

                import uvicorn

                from . import paths as _p

                server_py = str(_p.PLUGIN_DIR / "panel" / "server.py")
                if not _os.path.isfile(server_py):
                    logger.info("[novira] 没找到自带面板文件，跳过")
                    return
                host = "127.0.0.1"
                try:
                    if bool(self.config.get("panel_lan", False)):
                        host = "0.0.0.0"
                except Exception:  # noqa: BLE001
                    host = "127.0.0.1"
                _os.environ.setdefault("NEBULA_PORT", str(port))
                _os.environ.setdefault("NEBULA_HOST", host)
                _os.environ.setdefault("NEBULA_PLUGIN_DIR", str(_p.PLUGIN_DIR))
                spec = importlib.util.spec_from_file_location(
                    __package__ + ".panel.server", server_py
                )
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                logger.info(
                    "[novira] 面板已启动：http://%s:%d"
                    % ("127.0.0.1" if host == "0.0.0.0" else host, port)
                )
                config = uvicorn.Config(module.app, host=host, port=port, log_level="warning",
                                        timeout_graceful_shutdown=4)
                server = self._panel_server = uvicorn.Server(config)
                if not closing.is_set():
                    server.run()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[novira] 自带面板没起来（不影响聊天）：%s"
                    % type(exc).__name__
                )

        self._panel_thread = threading.Thread(target=_run, name="xiaop-panel", daemon=True)
        self._panel_thread.start()

    def _panel_config(self):
        """面板相关配置（面板进程按需读取，这里读一次保持配置镜像一致）。"""
        return {
            "enabled": bool(self.config.get("panel_enabled", True)),
            "port": int(self.config.get("panel_port") or 3220),
            "lan": bool(self.config.get("panel_lan", False)),
            "password": str(self.config.get("panel_password") or ""),
            "public_url": str(self.config.get("panel_public_url") or ""),
        }

    def _semantic_trust(self) -> bool:
        """信任语义服务自己的截断（精排版）。"""
        return bool(self.config.get("semantic_trust_service", True))

    def _recall_rerank_conf(self) -> dict:
        """回答前是否先挑相关记忆（设置页可改）。"""
        try:
            return {
                "on": bool(self.config.get("recall_rerank", False)),
                "trigger": str(self.config.get("recall_rerank_trigger") or "auto"),
            }
        except Exception:  # noqa: BLE001
            return {"on": True, "trigger": "auto"}

    def _breeze_tts_config_path(self) -> str:
        """Breeze 语音配置路径（面板会自动找；这里读一次保持配置镜像一致）。"""
        try:
            return str(self.config.get("breeze_tts_config") or "")
        except Exception:  # noqa: BLE001
            return ""

    def _first_run_hints(self):
        """第一次启动时告诉他/她：还差什么，去哪里补。只提示，不拦。"""
        try:
            from . import paths as _p

            panel = str(getattr(_p, "PANEL_URL", "") or "http://127.0.0.1:3220")
        except Exception:  # noqa: BLE001
            panel = "http://127.0.0.1:3220"
        try:
            owner = str(self.config.get("owner_id") or "").strip()
            if not owner:
                logger.warning(
                    "[novira] 还没设置「主人 QQ」：私聊里谁都能聊，容易串。"
                    "去面板 → 设置 → 身份 里填 owner_id。地址：%s" % panel
                )
        except Exception:  # noqa: BLE001
            pass
        try:
            enabled = bool(self.config.get("draw_enabled", True))
            key = str(self.config.get("draw_api_key") or "").strip()
            if not enabled:
                logger.info(
                    "[novira] 画室是关着的：她手上没有画图工具（其他功能不受影响）。"
                    "要开：面板 → 画室。"
                )
            elif not key:
                logger.warning(
                    "[novira] 画室开着但没填 API Key：她画不了。"
                    "去面板 → 画室 填 Key，再重载插件。地址：%s" % panel
                )
        except Exception:  # noqa: BLE001
            pass
        try:
            refs_dir = None
            try:
                from pathlib import Path as _Path

                from .abilities import draw as _draw

                refs_dir = _Path(_draw.studio_root()) / "references"
            except Exception:  # noqa: BLE001
                refs_dir = None
            has_face = bool(refs_dir and refs_dir.is_dir() and any(
                p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
                for p in refs_dir.iterdir()
            ))
            if not has_face:
                logger.info(
                    "[novira] 还没有「她的人脸参考图」：画她时会凭描述画，脸不稳定。"
                    "去面板 → 画室 → 上传一张即可。"
                )
        except Exception:  # noqa: BLE001
            pass

    def _apply_lesson_limits(self):
        try:
            from . import expression_lessons as _el

            cap, chars = self._lesson_limits()
            _el.set_limits(cap, chars)
        except Exception:  # noqa: BLE001
            pass
