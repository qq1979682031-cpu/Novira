"""Refresh exposed plugin settings without replacing in-flight request owners."""

import asyncio
import hashlib
import json
from astrbot.api import logger
import os
import time
from pathlib import Path

from . import coexistence
from .affect_state import AffectState
from .behavior_shadow import BehaviorShadow
from .experience_runtime import ExperienceRuntime
from .job_admission import JobAdmission
from .model_budget import ModelBudget
from .source_ledger import SourceLedger

LOG = logger


def apply_settings(plugin, values):
    """Rebind future jobs only. Existing reservations keep their original owner."""
    enabled = values.get("enabled", True) is True
    old = dict(plugin.config)
    config = {**old, **values}
    budget_keys = (
        "enabled",
        "budget_enabled",
        "budget_daily_tokens",
        "budget_daily_calls",
        "budget_extract_calls",
        "budget_learning_calls",
        "budget_repair_calls",
        "budget_story_calls",
    )
    if any(old.get(k) != config.get(k) for k in budget_keys) or (
        plugin.budget is None and enabled and config.get("budget_enabled", True)
    ):
        budget = None
        gate = None
        if enabled and config.get("budget_enabled", True):
            budget = ModelBudget(
                plugin.store.db_path,
                config.get("budget_daily_tokens", 200000),
                config.get("budget_daily_calls", 60),
                {
                    p: int(config.get("budget_" + k + "_calls", default))
                    for p, k, default in [
                        ("extract", "extract", 40),
                        ("learning", "learning", 12),
                        ("repair", "repair", 24),
                        ("story", "story", 4),
                    ]
                },
            )
            gate = JobAdmission(plugin.store.db_path, budget)
        plugin.budget_error = ""
        plugin.budget = budget
        plugin.budget_gate = gate
        for worker in (plugin.learner, plugin.automation):
            worker.budget = budget
            worker.gate = gate
    ledger_enabled = enabled and config.get("source_ledger_enabled", True)
    if plugin.source_ledger.enabled != ledger_enabled:
        ledger = SourceLedger(plugin.store.db_path, enabled=ledger_enabled)
        plugin.source_ledger = ledger
        plugin.learner.ledger = ledger
        plugin.automation.ledger = ledger
    experience_keys = (
        "enabled",
        "experience_enabled",
        "contact_events_enabled",
        "experience_persona_id",
        "semantic_url",
    )
    if any(old.get(k) != config.get(k) for k in experience_keys):
        plugin.experiences = ExperienceRuntime(
            plugin.store.db_path,
            enabled=enabled and config.get("experience_enabled", True),
            url=config.get("semantic_url") or "http://127.0.0.1:6193",
            persona_id=config.get("experience_persona_id") or "",
            contact_enabled=config.get("contact_events_enabled", False),
        )
        plugin.learner.runtime = plugin.experiences
    mode = config.get("affect_mode", "assist")
    if old.get("affect_mode") != mode or old.get("enabled", True) != enabled:
        plugin.affect = AffectState(
            plugin.store.db_path, enabled=enabled and mode != "off", mode=mode
        )
    if plugin.affect.enabled and (
        old.get("affect_mode") != config.get("affect_mode")
        or old.get("enabled") != enabled
        or old.get("experience_persona_id") != config.get("experience_persona_id")
    ):
        import sqlite3

        try:
            identity = plugin.experiences.identity()
            if identity:
                plugin.affect.ensure_baseline(identity)
            plugin.immediate_affect.set_scope(
                plugin.affect.scope(identity) if identity else ""
            )
        except (ValueError, TypeError, OSError, sqlite3.Error) as exc:
            plugin.immediate_affect.set_scope("")
            LOG.warning("Emotion identity unavailable: %s", type(exc).__name__)
    if (
        old.get("affect_mode") != config.get("affect_mode")
        or old.get("enabled") != enabled
    ):
        plugin._init_observation()
    mode = config.get("behavior_mode", "assist")
    if old.get("behavior_mode") != mode or old.get("enabled", True) != enabled:
        plugin._behavior_mode = mode
        # 热重载时也要把「本人」名单带上，否则重建出来的实例谁的话都当来源
        _owners = list(
            getattr(getattr(plugin, "behavior", None), "owner_ids", None) or []
        )
        plugin.behavior = BehaviorShadow(
            plugin.store.db_path, enabled=enabled, mode=mode, owner_ids=_owners
        )
    plugin.store.eval_enabled = config.get("eval_enabled", True) is True
    plugin.learner.enabled = coexistence.learning(config)
    plugin.learner.daily_limit = max(
        0, min(24, int(config.get("dialogue_learning_daily_limit", 12)))
    )
    plugin.automation.enabled = bool(
        enabled
        and plugin.store.eval_enabled
        and config.get("automatic_memory_processing", True)
    )
    plugin.automation.daily_limit = max(
        0, min(24, int(config.get("automatic_repair_daily_limit", 24)))
    )
    if plugin.learner.enabled:
        from .dialogue_learning import DialogueLearner

        with plugin.store._conn() as con:
            exists = con.execute(
                "SELECT 1 FROM sqlite_master WHERE name='dialogue_learning_jobs'"
            ).fetchone()
        if not exists:
            plugin.learner = DialogueLearner(
                plugin.experiences,
                enabled=True,
                daily_limit=plugin.learner.daily_limit,
                ledger=plugin.source_ledger,
                budget=plugin.budget,
            )
            plugin.learner.gate = plugin.budget_gate
    if plugin.automation.enabled:
        from .memory_automation import MemoryAutomation

        with plugin.store._conn() as con:
            exists = con.execute(
                "SELECT 1 FROM sqlite_master WHERE name='memory_retry_jobs'"
            ).fetchone()
        if not exists:
            plugin.automation = MemoryAutomation(
                plugin.store,
                enabled=True,
                daily_limit=plugin.automation.daily_limit,
                ledger=plugin.source_ledger,
                budget=plugin.budget,
            )
            plugin.automation.gate = plugin.budget_gate
    if any(old.get(k) != config.get(k) for k in (
        "enabled", "owner_id", "experience_persona_id", "coexist_mode", "coexist_history"
    )):
        plugin.__dict__.pop("_session_window", None)
        plugin.__dict__.pop("_recent_text_by_session", None)
    plugin.config.update(config)


def _read_optional(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _write_ack(target, payload):
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(temp, target)


async def watch_settings(plugin):
    """Read only the plugin configuration and publish status without configuration contents."""
    from . import paths, sharing

    path = paths.PLUGIN_CONFIG
    target = paths.PLUGIN_DATA_DIR / "settings_runtime.json"
    signature = None
    applied_at = None
    last_ack = 0
    abilities_signature = None
    while True:
        try:
            raw = await asyncio.to_thread(Path(path).read_bytes)
            digest = hashlib.sha256(raw).hexdigest()
            if signature != digest:
                data = json.loads(raw.decode("utf-8-sig"))
                if not isinstance(data, dict):
                    raise ValueError("invalid_settings_object")
                apply_settings(plugin, data)
                # All loops remain guarded, but can be enabled after a disabled startup.
                for attr, method in [
                    ("_extract_task", "_extract_loop"),
                    ("_maint_task", "_maintenance_loop"),
                    ("_waiting_task", "_waiting_loop"),
                    ("_proactive_task", "_proactive_loop"),
                    ("_reply_shadow_task", "_reply_shadow_loop"),
                    ("_abilities_task", "_abilities_loop"),
                ]:
                    task = getattr(plugin, attr, None)
                    if task is None or task.done():
                        setattr(
                            plugin, attr, asyncio.create_task(getattr(plugin, method)())
                        )
                applied_at = time.time()
                signature = digest
            abilities_path = paths.PLUGIN_DATA_DIR / "abilities_config.json"
            raw_abilities = await asyncio.to_thread(_read_optional, abilities_path)
            if raw_abilities is not None:
                abilities_digest = hashlib.sha256(raw_abilities).hexdigest()
                current = getattr(plugin, "_abilities", None)
                if abilities_digest != abilities_signature and current is not None:
                    from .abilities.runtime import load_abilities_config

                    config = await asyncio.to_thread(load_abilities_config)
                    current.config.clear()
                    current.config.update(config)
                abilities_signature = abilities_digest
            if time.time() - last_ack >= 10 or applied_at > last_ack:
                provider_id = ""
                if hasattr(plugin.context, "get_using_provider_async"):
                    provider = await plugin.context.get_using_provider_async()
                elif hasattr(plugin.context, "get_using_provider"):
                    provider = plugin.context.get_using_provider()
                else:
                    provider = None
                if provider is not None and hasattr(provider, "meta"):
                    provider_id = str(provider.meta().id or "")
                await asyncio.to_thread(
                    _write_ack,
                    target,
                    {
                        "sha256": digest,
                        "applied_at": applied_at,
                        "seen_at": time.time(),
                        "pid": os.getpid(),
                        "chat_provider_id": provider_id,
                        "coexist_providers": sharing.snapshot(plugin),
                    },
                )
                last_ack = time.time()
        except asyncio.CancelledError:
            raise
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            LOG.warning("Runtime settings refresh failed: %s", type(exc).__name__)
        await asyncio.sleep(2)
