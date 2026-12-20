"""Offline feature combinations. Use disposable storage and fake AstrBot adapters only."""

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from itertools import combinations
from types import SimpleNamespace as Obj, ModuleType
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]


def setUpModule():
    global co, sharing, main, pipeline, history, sandbox
    sandbox = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(sandbox.cleanup)
    env = patch.dict(os.environ, XIAOP_DATA_DIR=sandbox.name, XIAOP_PLUGIN_DATA=sandbox.name,
                     NOVIRA_MEMORY_DB=str(Path(sandbox.name) / "memory.db"), XIAOP_OWNER_ID="12",
                     XIAOP_BOT_ID="34", XIAOP_PERSONA_DB=str(Path(sandbox.name) / "persona.db"),
                     XIAOP_PLUGIN_CONFIG=str(Path(sandbox.name) / "config.json"),
                     NEBULA_PLUGIN_CONF=str(Path(sandbox.name) / "config.json"))
    env.start()
    unittest.addModuleCleanup(env.stop)
    sys.path.insert(0, str(ROOT))
    unittest.addModuleCleanup(sys.path.remove, str(ROOT))
    pkg = ModuleType("test_novira")
    pkg.__path__ = [str(ROOT)]
    def decorator(*args, **kw):
        return lambda fn: fn
    adapter = Obj(**{key: decorator for key in ("on_llm_response", "on_llm_request", "on_decorating_result",
                   "after_message_sent", "event_message_type", "on_llm_tool_respond")})
    adapter.EventMessageType = Obj(ALL=0)
    class Chain:
        def message(self, text):
            return text
    comps = Obj(**{name: type(name, (), {}) for name in ("Plain", "Image", "Forward", "Reply", "Nodes", "Record")})
    mods = patch.dict(sys.modules, {
        "test_novira": pkg, "astrbot.api": Obj(logger=Mock(), llm_tool=decorator),
        "astrbot.api.event": Obj(AstrMessageEvent=object, MessageChain=Chain, filter=adapter),
        "astrbot.api.star": Obj(Star=object, Context=object),
        "astrbot.core.message.components": comps, "astrbot.api.message_components": comps,
        "astrbot.api.web": None, "astrbot.core.agent.message": None,
    })
    mods.start()
    unittest.addModuleCleanup(mods.stop)
    from test_novira import coexistence as co, sharing, main
    from reply import pipeline, history
    assert Path(main.DEFAULT_DB).is_relative_to(sandbox.name)


def options(*active, mode="自由组合"):
    cfg = {"coexist_" + k: k in active for k in co.OPTIONS}
    return dict(cfg, coexist_mode=mode, owner_id="12", coexist_sleep_mode="关闭",
                coexist_learning_mode="开启" if "learning" in active else "关闭")


def message(mid="1", body="那明天呢", sender="12", group=""):
    return Obj(message_str=body, message_obj=Obj(message_id=mid, timestamp=time.time(), message=[]),
               get_sender_id=lambda: sender, get_group_id=lambda: group, is_private_chat=lambda: not group,
               get_platform_name=lambda: "qq", get_platform_id=lambda: "qq",
               unified_msg_origin="qq:FriendMessage:"+sender, stop_event=Mock())


def request():
    return Obj(extra_user_content_parts=[], contexts=[{"role": "system", "content": "hidden"},
               {"role": "user", "content": "今天有课吗"}], func_tool=None)


class Modules(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = app = object.__new__(main.XiaopMemory)
        app.config = options()
        app.store = Obj(db_path=main.DEFAULT_DB)
        app.context = Obj(get_all_stars=lambda: [], get_using_provider=lambda: Obj(),
                          send_message=AsyncMock(return_value=True))
        app.affect = Obj(enabled=False)
        app.experiences = Mock(enabled=False)
        app.behavior = Obj(mode="off")
        app.history = Mock()
        app.history.turns.return_value = []
        app._behavior_inflight = {}
        app._persona_relation = AsyncMock(return_value={"label":"朋友"})
        app._schedule_affect = Mock(side_effect=lambda *a, **kw: asyncio.create_task(
            asyncio.sleep(0, result="继续问明天的课程")))
        app._behavior_request_key = lambda event: event.message_obj.message_id
        app._obs_from_event = lambda event: {"occurred_at": time.time(), "session_id": "12",
                                              "message_id": event.message_obj.message_id}
        app._affect_event_key = lambda e: e.message_obj.message_id
        app._speaker_label = lambda e: "小王"
        app._detect_busy_window = AsyncMock()
        app._resolve_user_waiting = Mock()
        app._touch_used_memories = AsyncMock()
        app._obs = Mock()

    def test_combinations(self):
        schema = json.loads((ROOT / "_conf_schema.json").read_text("utf8"))
        for key, (value, *_) in co.OPTIONS.items():
            self.assertEqual(schema["coexist_"+key]["default"], value)
        for key in sharing.ROLES:
            self.assertIn(key, co.OPTIONS)
            self.assertEqual(schema["coexist_policy_"+key]["default"], "自动")
        keys = set(co.OPTIONS)
        groups = [set(), keys] + [{k} for k in keys] + [keys-{k} for k in keys]
        groups += [set(pair) for pair in combinations(keys, 2)]
        for active in groups:
            for mode in co.MODES[1:]:
                cfg = options(*active, mode=mode)
                self.assertEqual(keys - co.disabled(cfg), active)
                self.assertEqual(co.final_speaker(cfg) == "star", "compose" in active and mode=="自由组合")
                self.assertEqual(co.mood_enabled(cfg), "mood" in active)
                self.assertEqual(co.learning(cfg), "learning" in active)
                self.assertEqual(co.extracting(cfg), "record" in active)
                self.assertEqual(co.final_speaker(cfg, False) == "star",
                                 {"compose", "group"} <= active and mode=="自由组合")
            self.assertFalse(co.disabled(options(*active, mode=co.MODES[0])))

    def test_defaults(self):
        for mode in co.MODES:
            cfg = dict(coexist_mode=mode)
            self.assertTrue(co.learning(cfg))
            self.assertTrue(co.sleep_enabled(cfg))
            self.assertTrue(co.uses(cfg, "understanding"))
            self.assertEqual(co.final_speaker(cfg), "agent" if mode=="插件共存" else "star")
        cfg = dict(coexist_mode="自由组合", coexist_energy=False, coexist_record=False)
        self.assertFalse(co.learning(cfg))
        self.assertFalse(co.sleep_enabled(cfg))
        cfg.update(coexist_learning=True, coexist_sleep_mode="独立开启")
        self.assertTrue(co.learning(cfg))
        self.assertTrue(co.sleep_enabled(cfg))
        self.assertFalse(co.mood_enabled(dict(cfg, affect_mode="off")))
        self.assertFalse(co.learning(dict(cfg, dialogue_learning_enabled=False)))
        self.assertFalse(co.extracting(dict(cfg, coexist_record=True, auto_extract=False)))

    async def test_only_understanding(self):
        app = self.app
        app.config = options("understanding")
        event, req = message(), request()
        await app.reply_handler(event)
        event.stop_event.assert_not_called()
        await app.inject_memory(event, req)
        await app.inject_memory(event, req)
        app._schedule_affect.assert_called_once()
        kw = app._schedule_affect.call_args.kwargs
        self.assertFalse(kw["allow_emotion"])
        self.assertIn("今天有课吗", kw["understanding_context"])
        self.assertNotIn("hidden", kw["understanding_context"])
        self.assertEqual(len(req.extra_user_content_parts), 1)
        self.assertIn("继续问明天的课程", str(req.extra_user_content_parts))
        self.assertNotIn("星芽核心提示词", str(req.extra_user_content_parts))
        app.history.save.assert_not_called()
        app._detect_busy_window.assert_not_called()
        app.context.send_message.assert_not_called()

    async def test_understanding_energy_and_boundaries(self):
        from test_novira import energy
        app = self.app
        app.config = options("energy","understanding", mode="插件共存")
        with patch.object(energy, "config", return_value={"enabled":True}), patch.object(
                energy, "consume", return_value={"value":23}) as consume, patch.object(
                energy,"describe",return_value="精力23"):
            for event in (message(group="8"), message(sender="50"), message()):
                req = request()
                await app.inject_memory(event, req)
            self.assertEqual(str(req.extra_user_content_parts).count("精力23"), 1)
            consume.assert_called_once()
            app._schedule_affect.assert_called_once()
            self.assertIn("精力23", app._schedule_affect.call_args.kwargs["understanding_context"])

    async def test_silent(self):
        app = self.app
        event, req = message(), request()
        await app.reply_handler(event)
        await app.inject_memory(event, req)
        await app.guard_shared_speaker_result(event)
        await app.capture_turn(event, Obj(completion_text="host reply"))
        self.assertEqual(req.extra_user_content_parts, [])
        self.assertFalse(hasattr(event, "_novira_turn"))
        app._schedule_affect.assert_not_called()
        app._detect_busy_window.assert_not_called()
        event.stop_event.assert_not_called()
        app.context.send_message.assert_not_called()

    async def test_provider_failure(self):
        app = self.app
        app.config = options("understanding")
        async def fail():
            raise RuntimeError("offline")
        app._schedule_affect.side_effect = lambda *a, **kw: asyncio.create_task(fail())
        event, req = message(), request()
        await app.inject_memory(event, req)
        self.assertEqual(req.extra_user_content_parts, [])
        event.stop_event.assert_not_called()

    def test_external(self):
        app = self.app
        app.config = dict(options("memory","understanding", mode="插件共存"), api_key="private")
        peer=Obj(name="peer", activated=True, star_cls=Obj(novira_capabilities={"memory":True}))
        app.context.get_all_stars=lambda:[peer]
        event = message()
        cfg = sharing.for_event(app, event)
        self.assertNotIn("api_key", cfg)
        self.assertFalse(co.uses(cfg, "memory"))
        self.assertTrue(co.uses(cfg, "understanding"))
        self.assertTrue(app.config["coexist_memory"])
        peer.activated=False
        self.assertEqual(sharing.for_event(app, event),cfg)
        self.assertTrue(co.uses(sharing.for_event(app, message("2")), "memory"))
        self.assertFalse(co.uses(sharing.for_event(app, message("2")), "mood"))
        self.assertFalse(co.uses(sharing.apply_view(dict(app.config,coexist_policy_memory="plugin:peer"),
                         {"providers":{},"plugins":{"peer":{}}}),"memory"))

    async def test_only_mood(self):
        app = self.app
        app.affect.enabled = True
        app.config = options("mood")
        event, req = message(), request()
        await app.inject_memory(event, req)
        self.assertTrue(app._schedule_affect.call_args.kwargs["allow_emotion"])
        self.assertIn("understanding", app._schedule_affect.call_args.kwargs["understanding_state"]["_disabled"])
        self.assertNotIn("继续问明天的课程", str(req.extra_user_content_parts))

    async def test_history_without_recall_or_extraction(self):
        from test_novira.store import archive
        app = self.app
        app.config = options("history")
        event = message()
        with patch.object(archive, "record") as record:
            await app.inject_memory(event, request())
            state = event._novira_turn
            state["sent"] = ["到啦"]
            await co.finish(app, event, state)
            await co.finish(app, event, state)
            self.assertEqual(record.call_count,2)
            self.assertEqual(app.history.save.call_count,2)
        app._schedule_affect.assert_not_called()

    async def test_composer_pipeline_off(self):
        app = self.app
        cfg = dict(_novira_off=tuple(co.disabled(options("compose"))), _novira_energy=False)
        provider = Obj(text_chat=AsyncMock(return_value=Obj(completion_text="到啦")))
        capture = {}
        with patch.object(pipeline, "plugin_module", wraps=pipeline.plugin_module) as load, patch.object(
                pipeline, "semantic") as semantic, patch.object(pipeline, "recall") as recall:
            result = await pipeline.reply(app.store,provider,"12","你到哪了",[],cfg,capture=capture,
                                          understanding={"owner_private": True})
        self.assertFalse(result["fallback"])
        self.assertEqual(provider.text_chat.await_count,1)
        self.assertEqual(result["text"],"到啦")
        semantic.assert_not_called()
        recall.assert_not_called()
        forbidden = {"profile","daynote","free_time","self_facts","self_study","speech_pact","commitments",
                     "expression_lessons","affect_obs","websearch","wish_mention","sleep_cycle"}
        self.assertFalse({call.args[0] for call in load.call_args_list} & forbidden)
        self.assertFalse(capture["mood"])

    async def test_disabled_tools_cannot_run_from_a_stale_toolset(self):
        app = self.app
        event = message()
        for name in co.TOOLS:
            method = getattr(app, name)
            args = ("a", "b", "c", "d", "e", "f") if name == "persona_change" else ("test",)
            result = await method(event, *args)
            self.assertEqual(result, "语音功能已关闭。" if name == "speak_aloud" else "", name)
        app.context.send_message.assert_not_called()

    def test_tool_isolation(self):
        app = self.app
        local = Obj(name="speak_aloud",handler=Obj(__self__=app))
        external = Obj(name="speak_aloud",handler=Obj(__self__=object()))
        global_tools=Obj(tools=[local, external])
        req=Obj(func_tool=global_tools)
        co.filter_tools(app, req, options())
        self.assertEqual(req.func_tool.tools, [external])
        self.assertEqual(global_tools.tools, [local,external])

    async def test_temporary_batch(self):
        from reply import config
        from reply.turn_queue import combine
        app = self.app
        app.config = options("compose")
        answer = dict(text="明天也有呀", bubbles=[dict(text="明天也有呀", delay=0.001)], fallback=False, attempts=1)
        first, second = message("1"), message("2")
        first.message_str, second.message_str = "我想问", "明天有课吗"
        with patch.object(config, "load_config", return_value={"reply_enabled":True}), patch.object(
                pipeline, "reply", new=AsyncMock(return_value=answer)) as compose:
            await app._reply_turn(combine([first, second]))
            await app._reply_turn(message("3"))
            turns = compose.call_args.args[4]
            self.assertEqual([t["role"] for t in turns], ["user", "assistant"])
            self.assertIn("我想问", turns[0]["text"])
            self.assertIn("明天有课吗", turns[0]["text"])
            self.assertFalse(app._session_window.turns("other", 5))
            app.history.save.assert_not_called()

    async def test_local_single_composer(self):
        from reply import config
        app = self.app
        app.config = options("compose")
        answer=dict(text="明天也有呀",bubbles=[dict(text="明天也有呀",delay=0.001)],fallback=False,attempts=1)
        with patch.object(config, "load_config", return_value={"reply_enabled":True}), patch.object(
                pipeline, "reply", new=AsyncMock(return_value=answer)) as compose:
            for mid in ("1","2"):
                event = message(mid)
                await app._reply_turn(event)
                event.stop_event.assert_called_once()
            self.assertEqual(compose.await_count,2)
            self.assertEqual(app.context.send_message.await_count,2)
            self.assertIn("memory",compose.call_args.args[5]["_novira_off"])
            self.assertEqual(len(compose.call_args.args[4]),2)
            app._schedule_affect.assert_not_called()
            app._detect_busy_window.assert_not_called()
            app.history.save.assert_not_called()
            app._touch_used_memories.assert_not_called()
            app.experiences.select.assert_not_called()


if __name__ == "__main__":
    unittest.main()
