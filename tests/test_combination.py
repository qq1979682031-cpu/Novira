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
    from test_novira.reply import pipeline
    from reply import history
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

    async def test_parallel_recall_preserves_priority_with_a_failed_branch(self):
        import threading
        from test_novira.reply import recall_selection as rank
        barrier = threading.Barrier(3, timeout=3)
        def branch(result):
            def wait(*args, **kw):
                barrier.wait()
                if result is None:
                    raise OSError("isolated")
                return result
            return wait
        route = {}
        hits = await rank.gather(None,"test",4,3,True,{},route,
                                 sources=[branch([(1,"a")]),branch(None),branch([(2,"a"),(3,"b")])])
        self.assertEqual(hits,[(1,"a"),(3,"b")])
        self.assertTrue(route["recall_partial"])
        self.assertIn("recall_ms",route)

    async def test_qualified_retrieval_cache_and_fallback(self):
        from test_novira.reply import recall_selection as rank
        from test_novira import judge_usage
        rank._CACHE.clear()
        history = [dict(kind="memory",id=i,text=f"entry{i}") for i in range(1,5)]
        profile = dict(kind="person",id=7,text="profile")
        provider = Obj()
        counts = dict(prompt_tokens=10,completion_tokens=2,total_tokens=12)
        ask=AsyncMock()
        usage=Obj(measured_chat=ask,_usage_counts=judge_usage._usage_counts)
        async def select(output, scope="12", trigger="always"):
            ask.return_value=Obj(completion_text=output,usage=counts)
            route={}
            result=await rank.select([profile]+history,"之前呢",provider,
                {"recall_rerank_trigger":trigger},route,("private",scope),lambda _:usage)
            return result,route
        picked,r=await select("[]")
        self.assertEqual(picked,[profile])
        self.assertEqual(r["rerank_tokens"],counts)
        self.assertEqual((await select("[1]"))[1]["rerank"],"cached")
        self.assertEqual(ask.await_count,1)
        self.assertEqual((await select("[3,1]","13"))[0],[profile,history[2],history[0]])
        self.assertEqual((await select("[2]",trigger="off"))[0],[profile]+history)
        history[1]["text"]="updated"
        for output in ("[false]", "[7]", "[1,1]", "bad []", "{}"):
            picked,r=await select(output)
            self.assertEqual(picked,[profile]+history)
            self.assertEqual(r["rerank"],"fallback")
        ask.side_effect=TimeoutError()
        self.assertTrue((await select("[]"))[1]["partial_usage"])
        ask.side_effect=None
        self.assertEqual((await select("[2]"))[0],[profile,history[1]])
        self.assertNotIn("profile",ask.await_args.kwargs["prompt"])
        self.assertNotIn("updated",repr(rank._CACHE))

    def test_authorize_before_ranking(self):
        from test_novira.reply import recall_selection as rank, scope
        pool=[dict(kind="memory",id=i,text=f"entry{i}") for i in range(1,6)]
        store=Obj(injectable=lambda mid:mid!=4,eval_of=lambda mid:{},
                  get=lambda mid:dict(id=mid,status="active",text=f"entry{mid}" if mid!=3 else "changed",
                                      visibility="private" if mid==2 else "public"))
        with patch.object(scope,"usable_in",side_effect=lambda store,mid,**kw:(mid!=5,"other_owner")):
            admitted,dropped=rank.admit(store,pool,"test","test","group:1","12","group")
        self.assertEqual(admitted,pool[:1])
        self.assertEqual(len(dropped),4)

    def test_deferred_jobs_current_state_and_evidence(self):
        import sqlite3,hashlib
        from test_novira import memory_recheck as check,queue_health as queue
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript("""
            CREATE TABLE source_tasks(task_key,status);
            INSERT INTO source_tasks VALUES('closed','failed');
            CREATE TABLE memory_retry_jobs(id,kind,state,payload,ledger_task_key);
            CREATE TABLE memory_evidence_check(memory_id,details);
            CREATE TABLE memory_audit(id,memory_id,event,detail);
            CREATE TABLE memory_split_containers(source_id);
            CREATE TABLE memories(id,status,text,source,category);
            CREATE TABLE memory_eval(memory_id,state,retention,expires_at,relation_type);
            CREATE TABLE source_events(session_kind,session_id,owner_id,message_id,platform,occurred_at,text,conflict,status);
            INSERT INTO memories VALUES(1,'active','likes tea','auto','喜好'),(2,'archived','x','auto','喜好'),(3,'active','y','auto','喜好');
            INSERT INTO memory_eval VALUES(1,'review','slow',NULL,NULL),(2,'archived','slow',NULL,NULL),(3,'active','core',NULL,NULL);
            INSERT INTO memory_retry_jobs VALUES(9,'batch','unknown_request','{}','closed'),(10,'memory','deferred','{bad',NULL);
        """)
        for i in range(1,5):
            db.execute("INSERT INTO memory_retry_jobs VALUES(?,'memory','deferred',?,NULL)",
                       (i,json.dumps(dict(memory_id=i,expected_text="likes tea"))))
        counts=dict(db.execute(f"SELECT {queue.queue_state(db)},count(*) FROM memory_retry_jobs j "
                               f"WHERE {queue.ACTIVE} GROUP BY 1"))
        self.assertEqual(counts,dict(deferred=2,unknown_request=1,target_archived=1,target_active=1,target_missing=1))
        for i in ("1","2"):
            at=f"2025-01-0{i}T00:00:01+08:00"
            m=dict(role="user",message_id=i,user_msg_id=i,occurred_at=at,sender_id="12",session_id="12",
                   quote="I like tea",text_sha256=hashlib.sha256(b"I like tea").hexdigest(),origin="received_message")
            raw=json.dumps(dict(binding="server_original_message_v1",claim_owner="user",quote_match=True,
                                declared_role="user",issues=[],matches=[m],quote=m["quote"]))
            db.execute("INSERT INTO source_events VALUES('private','12','12',?,'qq',?,'I like tea',0,'ok')",(i,at))
            if i=="1":
                db.execute("INSERT INTO memory_evidence_check VALUES(1,?)",(raw,))
            db.execute("INSERT INTO memory_audit VALUES(?,1,'review_repeat_seen',?)",(i,raw))
            self.assertEqual(check.later_evidence(db,1),i=="2")
        for change in ("owner_id='13'","conflict=1","session_kind='group'","platform='other'","text='other'"):
            db.execute("SAVEPOINT fixture")
            db.execute(f"UPDATE source_events SET {change} WHERE message_id='2'")
            self.assertFalse(check.later_evidence(db,1))
            db.execute("ROLLBACK TO fixture")
            db.execute("RELEASE fixture")
        db.execute("UPDATE memory_eval SET retention='short' WHERE memory_id=1")
        self.assertFalse(check.later_evidence(db,1))
        self.assertEqual(db.execute("SELECT state FROM memory_eval WHERE memory_id=1").fetchone()[0],"review")

    def test_stale_repair_does_not_consume_attempt(self):
        import sqlite3
        from contextlib import closing
        from test_novira import memory_automation as jobs,memory_recheck
        from test_novira.job_admission import JobAdmission
        from test_novira.model_budget import ModelBudget
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"jobs.db"
            def connect():
                db=sqlite3.connect(path)
                db.row_factory=sqlite3.Row
                return db
            budget=ModelBudget(path,10000,10)
            auto=jobs.MemoryAutomation(Obj(eval_enabled=True,db_path=path,_conn=connect),budget=budget)
            auto.gate=JobAdmission(path,budget)
            with closing(connect()) as db,db:
                db.executescript("""
                    CREATE TABLE memories(id,status,text);
                    CREATE TABLE memory_eval(memory_id,state,expires_at);
                    INSERT INTO memories VALUES(1,'active','old');
                    INSERT INTO memory_eval VALUES(1,'review',NULL);
                """)
            data=dict(memory_id=1,expected_text="old",turns=[{"user":"abc"}],expected_snapshot=auto._snapshot(1))
            auto.enqueue("memory",data,"memory:1")
            with closing(connect()) as db,db:
                self.assertIsNone(memory_recheck.repair_status(db,json.dumps(data)))
                db.execute("UPDATE memory_retry_jobs SET due_at=0")
                db.execute("UPDATE memory_eval SET expires_at='2001-01-01'")
                expired=dict(data,expected_snapshot=auto._snapshot(1))
                expired["expected_snapshot"]["eval"]["expires_at"]="2001-01-01"
                self.assertEqual(memory_recheck.repair_status(db,json.dumps(expired)),"source_expired")
                db.execute("UPDATE memories SET text='edited'")
            self.assertFalse(auto.gate.admit(1,"repair",5,10)["allowed"])
            reviewer=Mock()
            self.assertEqual(auto.review_once(reviewer)["reason"],"source_changed")
            reviewer.assert_not_called()
            with closing(connect()) as db:
                self.assertEqual(tuple(db.execute("SELECT state,attempts FROM memory_retry_jobs").fetchone()),("deferred",0))
                self.assertEqual(db.execute("SELECT count(*) FROM memory_retry_calls").fetchone()[0],0)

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
            for mode in (*co.MODES[1:], co.LEGACY_MODE):
                cfg = options(*active, mode=mode)
                self.assertEqual(keys - co.disabled(cfg), active)
                self.assertEqual(co.final_speaker(cfg) == "star", "compose" in active and mode=="自由组合")
                self.assertEqual(co.mood_enabled(cfg), "mood" in active)
                self.assertEqual(co.learning(cfg), "learning" in active)
                self.assertEqual(co.extracting(cfg), "record" in active)
                self.assertEqual(co.final_speaker(cfg, False) == "star",
                                 {"compose", "group"} <= active and mode=="自由组合")
            self.assertFalse(co.disabled(options(*active, mode=co.MODES[0])))

    def test_two_modes_and_legacy_projection(self):
        schema = json.loads((ROOT / "_conf_schema.json").read_text("utf8"))
        self.assertEqual(schema["coexist_mode"]["options"], ["完整模式", "自由组合"])
        view = {"plugins": {"peer": {"unavailable": ["energy"]}},
                "providers": {key: ["peer"] for key in sharing.ROLES}}
        for mode in (*co.MODES, co.LEGACY_MODE):
            for owner in ("自动", "星芽", "AstrBot Agent"):
                old = dict(coexist_mode=mode, final_speaker_private=owner, coexist_policy_energy="plugin:peer",
                           coexist_policy_memory="自动", coexist_policy_voice="plugin:peer",
                           coexist_policy_compose="星芽优先", coexist_policy_group="星芽优先", coexist_draw=False)
                before = old.copy()
                new = sharing.panel_config(old)
                self.assertEqual(old, before)
                self.assertEqual(sharing.panel_config(new), new)
                self.assertEqual(sharing.needs_view(old), mode == co.LEGACY_MODE)
                for snapshot in (view, {}):
                    a, b = (sharing.apply_view(cfg, snapshot) for cfg in (old, new))
                    self.assertEqual(co.disabled(a), co.disabled(b))
                    for private in (True, False):
                        self.assertEqual(co.final_speaker(a, private), co.final_speaker(b, private))
                    self.assertTrue(co.uses(b, "energy"))
                    for key in ("voice", "memory"):
                        self.assertEqual(co.uses(b, key), not snapshot or mode != co.LEGACY_MODE)
        mixed = dict(coexist_mode="自由组合", coexist_policy_voice="指定:peer",
                     coexist_policy_memory="自动让位", coexist_policy_energy="指定:peer",
                     final_speaker_group="AstrBot Agent", coexist_draw=False)
        self.assertTrue(sharing.needs_view(mixed))
        cfg = sharing.apply_view(mixed, view)
        self.assertEqual(co.disabled(cfg), {"memory", "voice", "draw"})
        self.assertEqual(co.final_speaker(cfg), "star")
        self.assertEqual(co.final_speaker(cfg, False), "agent")
        self.assertEqual(co.disabled(sharing.apply_view(mixed, {})), {"draw"})

    def test_diagnostics_do_not_guess_or_expose_raw_results(self):
        import datetime as dt
        from panel.runtime_evidence import breeze_history, breeze_state, job_reason
        now = dt.datetime(2026, 12, 27, 1, tzinfo=dt.timezone.utc)
        sample = dict(at=now.isoformat(), logged_in=True, raw="Failed to parse URL")
        state = breeze_state(sample, now)
        self.assertIsNone(state["logged_in"])
        self.assertNotIn("raw", state)
        sample.update(balance=0, raw="200 {}")
        self.assertIsNone(breeze_state(sample, now)["claimed_today"])
        sample.update(claimed_today=True)
        self.assertTrue(breeze_state(sample, now)["claimed_today"])
        self.assertIsNone(breeze_state(sample, now + dt.timedelta(days=1))["claimed_today"])
        history, last = breeze_history(['[2026-12-27 09:05:00] 领取结果 -> 200 {"daily_claim_claimed_today":true,"private":42}'])
        self.assertEqual(last, "2026-12-27 09:05:00")
        self.assertNotIn("private", str(history))
        self.assertEqual(job_reason({"outcome": "semantic_uncertain"}), "semantic_uncertain")
        self.assertNotIn("private", job_reason({"outcome": "private"}))

    def test_latest_schedule_is_not_a_manual_diary(self):
        import sqlite3
        from contextlib import closing
        from panel.runtime_evidence import collect
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.db"
            with closing(sqlite3.connect(path)) as con:
                con.executescript("""
                    CREATE TABLE diary_schedule_runs(date,status,diary_id,started_at,finished_at,error);
                    CREATE TABLE diary(id);
                    INSERT INTO diary VALUES(1),(2);
                    INSERT INTO diary_schedule_runs VALUES('manual:sample','complete',1,100,110,NULL),
                        ('2026-12-26','complete',2,200,210,NULL);
                    CREATE TABLE source_tasks(task_key,status);
                    CREATE TABLE memory_retry_jobs(id,kind,state,updated_at,budget_reason,result,ledger_task_key);
                    INSERT INTO source_tasks VALUES('closed','failed');
                    INSERT INTO memory_retry_jobs VALUES(1,'batch','deferred',10,NULL,'{"error":"extract_truncated"}','open'),
                        (2,'batch','deferred',20,NULL,'{}','closed'),
                        (3,'batch','unknown_request',30,NULL,'sensitive','unknown');
                """)
            report = collect(path, directory, directory, now=220, check_task=False)
            diary = next(x for x in report["items"] if x["key"] == "diary")
            self.assertEqual((diary["state"], diary["at"]), ("done", 210))
            jobs = {r["id"]: r for a in report["attention"] for r in a.get("records", [])}
            self.assertEqual(set(jobs), {1, 3})
            self.assertEqual(jobs[1]["reason"], "extract_truncated")
            self.assertIsNone(jobs[1]["due_at"])
            self.assertEqual(jobs[1]["category"], "核对内容")
            self.assertEqual(jobs[3]["category"], "核对用量")
            self.assertNotIn("sensitive", str(jobs))

    async def test_reload_stops_only_the_owned_panel(self):
        import threading
        app = main.XiaopMemory.__new__(main.XiaopMemory)
        await app._stop_panel()
        app._panel_closing = threading.Event()
        app._panel_server = Obj(should_exit=False)
        app._panel_thread = threading.Thread(target=app._panel_closing.wait, args=(3,))
        app._panel_thread.start()
        await app._stop_panel()
        self.assertTrue(app._panel_server.should_exit)
        self.assertFalse(app._panel_thread.is_alive())

    def test_schema_observes_the_real_policy_reads(self):
        from selfcheck_schema import check_config_mirror
        check = check_config_mirror()
        self.assertEqual(check["state"], "ok", check["detail"])

    def test_defaults(self):
        for mode in (*co.MODES, co.LEGACY_MODE):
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

    def test_verified_assignment_keeps_other_roles_and_follows_current_provider(self):
        app = self.app
        app.config = dict(options("voice","draw"), coexist_policy_voice="核验:peer",
                          coexist_policy_draw="核验:peer")
        peer = Obj(name="peer", activated=True, star_cls=Obj(novira_capabilities={"draw":True}))
        app.context.get_all_stars=lambda:[peer]
        self.assertTrue(co.uses(sharing.resolve(app), "voice"))
        self.assertFalse(co.uses(sharing.resolve(app), "draw"))
        peer.star_cls.novira_capabilities.update(voice=True)
        self.assertFalse(co.uses(sharing.resolve(app), "voice"))
        self.assertTrue(co.uses(sharing.resolve(app, Obj(plugins_name=[])), "voice"))
        peer.activated=False
        self.assertTrue(co.uses(sharing.resolve(app), "voice"))
        app.config["coexist_voice"]=False
        self.assertFalse(co.uses(sharing.resolve(app), "voice"))

    def test_startup_imports_existing_pending_once(self):
        import sqlite3
        from contextlib import closing
        from test_novira.memory_automation import MemoryAutomation
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "startup.db"
            def connect():
                con = sqlite3.connect(path)
                con.row_factory = sqlite3.Row
                return con
            auto = MemoryAutomation(Obj(eval_enabled=True, db_path=path, _conn=connect))
            with closing(connect()) as con, con:
                con.executescript("""
                    CREATE TABLE pending(id, text, category, tags, importance, payload);
                    CREATE TABLE memories(id, text, category, tags, importance, created_at, status);
                    CREATE TABLE memory_eval(memory_id, state);
                    CREATE TABLE memory_audit(id, memory_id, event, detail);
                """)
                con.execute("INSERT INTO pending VALUES(1,'demo','fact','[]',1,?)",
                            (json.dumps({"source_turns":[{"user":"example"}]}),))
            for _ in range(2):
                self.assertEqual(auto.import_pending(), 1)
                auto.enqueue("batch", {"turns":[]}, "old")
            with closing(connect()) as con:
                self.assertEqual([tuple(x) for x in con.execute(
                    "SELECT job_key,state FROM memory_retry_jobs ORDER BY id")],
                    [("pending:1","pending"), ("old","deferred")])
                self.assertEqual(con.execute("SELECT count(*) FROM pending").fetchone()[0], 1)

    def test_only_proven_unsent_reservations_can_resume(self):
        import sqlite3
        from contextlib import closing
        from test_novira.job_admission import JobAdmission
        from test_novira.model_budget import ModelBudget
        from test_novira.memory_automation import MemoryAutomation
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"jobs.db"
            def connect():
                con=sqlite3.connect(path)
                con.row_factory=sqlite3.Row
                return con
            store=Obj(eval_enabled=True,db_path=path,_conn=connect)
            budget=ModelBudget(path,10000,10)
            auto=MemoryAutomation(store,budget=budget)
            gate=JobAdmission(path,budget)
            for i in (1,2):
                auto.begin_batch([dict(user_msg_id=i)])
                grant=gate.admit(i,"extract",50,50)
                if i==2:
                    budget.mark_sent(grant["request_key"])
            self.assertEqual(gate.recover_dead_owners(),0)
            with closing(connect()) as con, con:
                con.execute("UPDATE memory_retry_jobs SET budget_owner_started=0")
            self.assertEqual(gate.recover_dead_owners(),2)
            self.assertEqual(gate.recover_dead_owners(),0)
            self.assertEqual(auto.next_extract_turns(),[dict(user_msg_id=1)])
            with closing(connect()) as con, con:
                con.execute("UPDATE memory_retry_jobs SET due_at=? WHERE id=1", (4102444800,))
            self.assertIsNone(auto.next_extract_turns())
            with closing(connect()) as con, con:
                con.execute("UPDATE memory_retry_jobs SET due_at=0 WHERE id=1")
            self.assertFalse(gate.admit(2,"extract",50,50)["allowed"])
            self.assertTrue(gate.admit(1,"extract",50,50)["allowed"])
            with closing(connect()) as con:
                self.assertEqual([r[0] for r in con.execute("SELECT state FROM memory_model_budget ORDER BY rowid")],
                                 ["released","unknown","reserved"])

    def test_tool_does_not_override_receipt_from_its_owner(self):
        app=self.app
        app.config=dict(options("voice"),coexist_policy_voice="自动让位")
        peer=Obj(name="tts",activated=True,star_cls=Obj(novira_capabilities={"voice":True}))
        app.context.get_all_stars=lambda:[peer]
        ev=message()
        ev.novira_handoffs={"tts":{"voice":"not_started"}}
        tools=[Obj(name="speak_aloud",handler=Obj(__self__=peer.star_cls))]
        req=Obj(func_tool=Obj(tools=tools))
        self.assertTrue(co.uses(sharing.resolve(app,ev,req),"voice"))
        tools.append(Obj(name="text_to_speech",handler=Obj(__self__=Obj())))
        self.assertFalse(co.uses(sharing.resolve(app,ev,req),"voice"))

    def test_handoffs_are_per_peer_and_per_event(self):
        app = self.app
        peer = Obj(name="peer", activated=True, star_cls=Obj(novira_capabilities={"memory":True}))
        other = Obj(name="other", activated=False, star_cls=Obj(novira_capabilities={"memory":True}))
        app.context.get_all_stars=lambda:[peer,other]
        for policy in ("自动让位", "核验:peer", "指定:peer", "星芽优先"):
            for state in ("not_started","unknown","done","processing",None):
                app.config = dict(options("memory",mode="自由组合"), coexist_policy_memory=policy)
                ev=message()
                ev.novira_handoffs={"peer":{"memory":state}}
                expected=state=="not_started" or policy=="星芽优先"
                self.assertEqual(co.uses(sharing.for_event(app,ev),"memory"),expected)
                ev.novira_handoffs.clear()
                self.assertEqual(co.uses(sharing.for_event(app,ev),"memory"),expected)
        app.config["coexist_policy_memory"]="自动让位"
        peer.activated=False
        offline=message()
        offline.novira_handoffs={"peer":{"memory":"unknown"}}
        self.assertFalse(co.uses(sharing.resolve(app,offline),"memory"))
        self.assertTrue(co.uses(sharing.resolve(app,message()),"memory"))
        peer.activated=True
        other.activated=True
        ev=message()
        ev.novira_handoffs={"peer":{"memory":"not_started"}}
        self.assertFalse(co.uses(sharing.for_event(app,ev),"memory"))
        other.activated=False
        app.config["coexist_memory"]=False
        self.assertFalse(co.uses(sharing.resolve(app,ev),"memory"))

    def test_normal_extraction_uses_bound_references_not_similar_text(self):
        from test_novira import evidence_binding as binding
        rows=[dict(user="我喜欢蓝色",session_id="12",session_kind="private",
                   user_sender_id="12",user_msg_id=str(i)) for i in (1,2)]
        ev=dict(evidence_refs=[dict(role="user",turn=1)],claim_owner="user")
        with patch.object(binding,"_owner_id",return_value="12"):
            binding.bind_references(ev,rows)
        self.assertEqual(self.app._card_sources(dict(eval=ev),rows,["A","B"]),["B"])
        self.assertEqual(self.app._card_sources(dict(eval=ev),rows,["A"]),[])
        for i,t in enumerate(rows):
            t.update(session_kind="group",session_id="group:"+str(i),user_msg_id="777")
        check=dict(binding="group_original",matches=[dict(quote="我喜欢蓝色",role="user",
                   session_id="group:1",message_id="777",sender_id="12")])
        card=dict(eval=dict(evidence_check=check))
        self.assertEqual(self.app._card_sources(card,rows,["A","B"]),["B"])
        self.assertEqual(self.app._card_sources(card,[rows[1]]*2,["A","B"]),[])

    def test_repairs_require_exact_source_in_task(self):
        from test_novira.source_ledger import SourceLedger
        with tempfile.TemporaryDirectory() as folder:
            db=SourceLedger(Path(folder)/"source.db")
            rows=[dict(user_msg_id=str(i),session_id="12",user_sender_id="12",session_kind="private",
                       platform="qq",user="我喜欢蓝色") for i in (1,2,3)]
            keys=db.ensure_many(rows)
            task=db.task(keys[:2][::-1],"memory_repair")
            def match(i,quote="我喜欢蓝色"):
                from test_novira import evidence_binding as binding
                ev=dict(evidence_refs=[dict(role="user",turn=i)], claim_owner="user")
                with patch.object(binding,"_owner_id",return_value="12"):
                    binding.bind_references(ev,rows)
                for ref in ev["evidence_check"]["matches"]:
                    ref["quote"]=quote
                return db.repair_sources(task,rows,dict(eval=ev))
            self.assertEqual(match(1),[keys[1]])
            self.assertEqual(match(0,"红色"),[])
            self.assertEqual(match(2),[])
            self.assertEqual(match(True),[])
            db.ensure(dict(rows[1],user="我喜欢红色"),platform="qq")
            self.assertEqual(match(1),[])

    def test_scoped_tools(self):
        from test_novira import understanding_route as u
        self.assertEqual(u.tool_guide(()),u.PROMPT)
        guide=u.tool_guide(("interaction","memory","proactive","meme","voice","web"))
        self.assertIn("draw",guide)
        for key in ["archive_request","persona","voice","save","busy","cross_chat","web"]:
            self.assertNotIn(key,guide)

    def test_split_is_atomic_bounded_and_scoped(self):
        import sqlite3
        from contextlib import closing
        from test_novira import memory_automation as jobs
        from test_novira.job_admission import JobAdmission
        from test_novira.model_budget import ModelBudget
        with tempfile.TemporaryDirectory() as folder, patch.object(jobs,"_owner_id",return_value="12") as owner:
            path=Path(folder)/"jobs.db"
            def connect():
                con=sqlite3.connect(path)
                con.row_factory=sqlite3.Row
                return con
            budget=ModelBudget(path,10000,10)
            auto=jobs.MemoryAutomation(Obj(eval_enabled=True,db_path=path,_conn=connect),budget=budget)
            auto.gate=JobAdmission(path,budget)
            turns=[dict(user_msg_id=i,session_id="12",user_sender_id="12",session_kind="private",
                        user=f"fact{i}",assistant="ok") for i in range(1,5)]
            for invalid in (turns[:1]*2, turns[:1]+[dict(turns[1],session_id="13")],
                            [dict(turns[0],user_sender_id="13")], [dict(turns[0],user_msg_id="")]):
                self.assertFalse(jobs.safe_group(invalid))
            usage=dict(prompt_tokens=12,completion_tokens=8,total_tokens=20)
            def finish(rows, ident):
                key=auto.begin_batch(rows)
                grant=auto.gate.admit(ident,"extract",50,50)
                budget.mark_sent(grant["request_key"])
                budget.settle(grant["request_key"],usage)
                for partial in ("", "partial"):
                    auto.finish_batch(key,rows,"extract_truncated",partial,usage)
            finish(turns,1)
            first=auto.next_extract_turns()
            self.assertIsInstance(first,jobs.RecoveryTurns)
            self.assertEqual(first,turns[:2])
            finish(first,2)
            self.assertEqual(auto.next_extract_turns(),turns[2:])
            owner.return_value="13"
            self.assertEqual(auto.next_extract_turns(),[])
            with closing(connect()) as con, con:
                self.assertEqual(con.execute("SELECT count(*) FROM memory_retry_jobs").fetchone()[0],3)
                self.assertEqual(con.execute("SELECT count(*) FROM memory_retry_jobs WHERE state='deferred'").fetchone()[0],3)
            owner.return_value="12"
            key=auto.begin_batch(turns[::-1])
            grant=auto.gate.admit(4,"extract",50,50)
            budget.mark_sent(grant["request_key"])
            auto.finish_batch(key,turns[::-1],"budget_transport_unknown",None,None)
            self.assertEqual(auto.next_extract_turns(),[])
            auto.enqueue("pending",{},"delayed")
            auto.enqueue("pending",{},"ready")
            with closing(connect()) as con, con:
                con.execute("UPDATE memory_retry_jobs SET due_at=0 WHERE kind='pending'")
                con.execute("UPDATE memory_retry_jobs SET state='waiting_budget',budget_purpose='repair',"
                            "budget_next_at='2099-01-01' WHERE job_key='delayed'")
            self.assertEqual(auto._claim()[0]["job_key"],"ready")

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

    async def test_contact_owner_changed_before_delivery(self):
        self.app.config = options("proactive")
        self.app.config["owner_id"] = "13"
        ok = await self.app._deliver_contact("qq:FriendMessage:12","hello","ordinary",
                                             time.time(),expected_owner="12")
        self.assertFalse(ok)
        self.app.context.send_message.assert_not_called()

    async def test_composer_explicit_empty_ranking_stays_empty_and_scoped(self):
        from test_novira import understanding_route as routing
        from test_novira.reply import scope
        cfg=dict(_novira_off=tuple(co.disabled(options("compose","understanding","memory"))),_novira_energy=False)
        hits=[(i,f"candidate-{i}") for i in range(1,5)]
        store=Obj(get=lambda mid:dict(id=mid,status="active",text=hits[mid-1][1]),
                  db_path=self.app.store.db_path,hidden_group_members=lambda ids:set(),
                  injectable=lambda mid:True,eval_of=lambda mid:{})
        recorder=[]
        async def complete(**kw):
            prompt=kw["prompt"]
            recorder.append(prompt)
            body="[]" if "整数ID" in prompt else "不确定"
            return Obj(completion_text=body,raw_completion={"usage":dict(prompt_tokens=8,completion_tokens=2,total_tokens=10)})
        provider=Obj(text_chat=complete)
        text="上次那个地方叫什么来着"
        with (patch.object(pipeline,"semantic",return_value=hits),patch.object(pipeline,"recall",return_value=[]),
              patch.object(pipeline,"recall_recent",return_value=[]),
              patch.object(pipeline,"plugin_conf",return_value={"recall_rerank_trigger":"always"}),
              patch.object(scope,"usable_in",side_effect=lambda st,mid,**kw:(mid!=4,"other_owner"))):
            for status in ("empty","cached"):
                r=routing.begin(text,True,time.time(),[])
                routing.accept(r,dict(understanding="问地名",tools=[]),r["sha"])
                state=dict(owner_private=True,route=r,meaning="问地名",evidence=dict(relation="new"),
                           expression=dict(exchange="open",context="other",text_sha=r["sha"]),
                           retrieval=dict(query="地名",focus_complete=True,focus=["memory"],text_sha=r["sha"]))
                routing.settle(state,text)
                result=await pipeline.reply(store,provider,"12",text,[],cfg,understanding=state,
                                            event_meta={"sender_id":"12"})
                self.assertFalse(result["fallback"])
                self.assertEqual(r.get("rerank"),status)
                self.assertEqual(r["hits"],0)
                self.assertEqual("rerank_tokens" in r,status=="empty")
        self.assertEqual(len(recorder),3)
        self.assertIn("candidate-1",recorder[0])
        self.assertNotIn("candidate-4",recorder[0])
        self.assertNotIn("candidate-",str(recorder[1:]))

    def test_turn_ref_is_scoped_and_conflicts_fail_closed(self):
        from test_novira import turn_understanding as tu
        ref = tu.new_ref()
        rows = [dict(role="assistant", text="我先睡啦")]
        base = dict(turn_ref=ref, relation="follow", prior_index=1)
        for text in ("听到了", "我刚醒", "晚安呀", "I heard you.", "嗯？", "👋"):
            evidence = tu.ground(base, text, rows, expected_ref=ref)
            self.assertEqual((evidence["anchor"], evidence["prior"]), (text, "我先睡啦"))
        for change, why in [(dict(turn_ref=tu.new_ref(),anchor="收到"),"turn_ref_mismatch"),
                            (dict(anchor="睡醒了"),"anchor_mismatch"),
                            (dict(prior_index=2),"prior_index_invalid"),
                            (dict(prior="错误引用"),"prior_mismatch")]:
            diag = {}
            self.assertIsNone(tu.ground(dict(base, **change), "收到", rows, expected_ref=ref, diagnostics=diag))
            self.assertEqual(diag["grounding_error"], why)
        diag = {}
        self.assertIsNone(tu.ground({}, "收到", rows, expected_ref=ref, diagnostics=diag))
        self.assertEqual(diag["grounding_error"], "missing_binding")
        self.assertEqual(tu.ground({"anchor":"收到"},"收到",rows,expected_ref=ref)["anchor"], "收到")

    async def test_private_bedtime_and_correction_real_prompt_path(self):
        import re
        from test_novira import turn_understanding as tu, understanding_route as u, identity_who
        now = time.time()
        dest = "qq:FriendMessage:12"
        old = [dict(role="assistant", text="早就醒了"+str(i), at=now-7200-i) for i in range(79)]
        opening = dict(role="assistant", text="我先去睡啦", greeting="sleep", at=now-100, umo=dest)
        user = dict(role="user",text="听到啦",at=now-80)
        answer = dict(role="assistant", text="你醒了？", at=now-70)
        cases = [([opening],"听到啦","follow","确认收到告别"),
                 ([opening],"我刚醒","new","对方明确说自己醒了"),
                 ([opening,user,answer],"什么醒了？","correct","质疑角色上一句")]
        cfg = dict(_novira_off=tuple(co.disabled(options("compose","understanding","history"))),
                   _novira_energy=False)
        app = self.app
        app._obs = Mock()
        for tail, text, relation, meaning in cases:
            turns = (old + tail)[-80:]
            for fault in ("", "missing", "wrong", "broken", "timeout"):
                route = u.begin(text, True, now, turns[-10:])
                recent = turns[-10:]
                state = dict(owner_private=True, at=now, facts=["现场"], route=route, _recent=recent,
                             _disabled=("interaction",))
                tu.attach_greeting(state,recent,dest)
                prompts = []
                async def model(**kw):
                    prompt = kw["prompt"]
                    prompts.append(prompt)
                    ref = re.search(r'"turn_ref":"(T[0-9a-f]+)"',prompt)[1]
                    data = dict(turn_ref=ref, relation=relation, understanding=meaning, tools=[],
                                material_focus=[],recall_query="", expression_context="casual",
                                exchange="repair" if relation=="correct" else "settled")
                    if relation != "new":
                        data["prior_index"] = len(tail)
                    if fault == "missing":
                        del data["turn_ref"]
                    if fault == "wrong":
                        data.update(turn_ref="T000",tools=["voice","draw"],voice_pref="more")
                    return Obj(completion_text="{" if fault=="broken" else json.dumps(data),
                               raw_completion={"usage":{"prompt_tokens":33,"completion_tokens":9,"total_tokens":42}})
                app.context.get_using_provider = lambda: Obj(text_chat=model)
                with patch.object(identity_who,"persona_prompt",return_value="小云"):
                    if fault=="timeout":
                        route["timed_out"] = True
                    else:
                        state["meaning"] = await app._appraise_affect(
                            text,{"label":"好朋友"},allow_emotion=False,
                            understanding_context=tu.render(state,recent=recent,include_meaning=False),
                            understanding_state=state)
                        self.assertEqual(len(prompts),1)
                        self.assertIn("睡前告别",prompts[0])
                        self.assertNotIn("早就醒了",prompts[0])
                        self.assertEqual(route["judge_tokens"]["total_tokens"],42)
                u.settle(state,text)
                if fault:
                    self.assertTrue(route.get("unverified"))
                    self.assertFalse(state.get("meaning"))
                    self.assertNotIn("voice_decision",state)
                    self.assertFalse(u.choose(route,("speak_aloud","draw_image","mark_busy"),{},"auto"))
                else:
                    self.assertEqual(state["meaning"],meaning)
                    self.assertEqual(state["evidence"]["anchor"],text)
                    self.assertEqual(route["mode"],"selected")
                provider = Obj(text_chat=AsyncMock(return_value=Obj(completion_text="好呀")))
                await pipeline.reply(app.store,provider,"12",text,turns,cfg,understanding=state)
                writer = provider.text_chat.await_args.kwargs
                self.assertEqual(writer["prompt"],text)
                self.assertEqual(route["history_used"],len(tail))
                self.assertEqual(len(turns),80)
                self.assertNotIn("早就醒了",str(writer))
                self.assertIn("我先去睡啦",str(writer))
                self.assertIn("睡前告别",str(writer))

    def test_same_words_preserve_selected_speaker_and_time(self):
        from test_novira import turn_understanding as tu, understanding_route as u
        for phrase in ("我先去洗澡", "我下班了", "到车站了", "我想吃面", "嗯"*100):
            rows = [dict(umo="chat", role=r, text=phrase, at=i, message_id=str(i))
                    for i,r in enumerate(("user","assistant","user"), 1)]
            data = dict(anchor="那你呢", relation="follow", prior=phrase)
            self.assertIsNone(tu.ground(data, "那你呢", rows))
            ev = tu.ground(dict(data, prior_index=2), "那你呢", rows)
            state = dict(evidence=ev, owner_private=True, route=dict(private=True,
                         sealed=True,valid=True,skip=True,selected=[],sha=u.signature("那你呢")))
            self.assertEqual(tu.linked_rows(state,rows), [rows[1]])
            self.assertEqual(tu.linked_rows(state,rows[2:]), [])
            self.assertEqual(tu.linked_rows(state,[dict(rows[1],umo="other")]), [])
            self.assertEqual(u.reply_window(state,"那你呢",pipeline._turns_to_prompt(rows),
                                            5000,sources=rows), (2,"dialogue"))

    def test_resume_before_greeting(self):
        from test_novira import turn_understanding as tu, understanding_route as u
        rows = [dict(umo="chat",role="user",at=90,text="第二个方案"),
                dict(umo="chat",role="assistant",at=98,text="起来啦",greeting="wake")]
        s=dict(owner_private=True,at=100,facts=[],route=u.begin("刚说那个",True,100,rows))
        tu.attach_greeting(s,rows,"chat")
        self.assertEqual(tu.dialogue_source(s,rows),rows)
        s["route"].update(sealed=True,unverified=True)
        self.assertEqual(u.reply_window(s,"刚说那个",rows,100,meta={"reply_to_user_msg_id":"x"}),(2,""))
        rows[0]["umo"]="elsewhere"
        self.assertEqual(tu.dialogue_source(s,rows),rows[1:])

    def test_greeting_scope_and_independent_lookup(self):
        from test_novira import turn_understanding as tu, understanding_route as u
        dest = "qq:FriendMessage:12"
        row = dict(role="assistant", text="起来啦", greeting="wake", at=100, umo=dest)
        for changes, scope in [({"owner_private":False},dest),({"_disabled":["sleep"]},dest),
                               ({"at":6000},dest),({}, "qq:FriendMessage:34")]:
            state = dict(at=110, owner_private=True, facts=[])
            state.update(changes)
            tu.attach_greeting(state,[row],scope)
            self.assertNotIn("greeting_span",state)
        route=u.begin("那封信",True,110,[row])
        state=dict(at=110, owner_private=True, facts=[],route=route)
        tu.attach_greeting(state,[row],dest)
        self.assertIn("醒后问候",str(state["facts"]))
        route.update(valid=True,sealed=True,selected=["history"],focus=["memory"],skip=False)
        self.assertEqual(u.reply_window(state,"那封信",[{}]*80,110),(80,""))
        route.update(unverified=True)
        self.assertEqual(u.reply_window(state,"那封信",[{}]*80,110),(1,"recovery"))
        for text, guard in [("听到了", True), ("你刚才怎么说我醒了", True),
                            ("还记得上次说好什么吗", False), ("昨天呢", False), ("记忆#123", False)]:
            route["sha"] = u.signature(text)
            self.assertEqual(u.greeting_recovery(state, text, {}), guard)
            self.assertFalse(u.greeting_recovery(state, text, dict(reply_to_user_msg_id="old")))
        state.pop("greeting_span")
        self.assertEqual(u.reply_window(state,"那封信",[{}]*80,110),(10,"recovery"))

    async def test_bedtime_generation_uses_both_boundaries_and_scoped_metadata(self):
        from datetime import datetime
        from test_novira import judge_usage, sleep_cycle
        from energy import model
        app=self.app
        app.config=options("history","energy")
        app.store=Obj(db_path=str(Path(sandbox.name)/"sleep-greeting.db"))
        app.history=history.History(Path(sandbox.name)/"greeting.json")
        dest="qq:FriendMessage:12"
        now=datetime(2026,12,28,8,52).timestamp()
        with (patch.object(model,"sleep_window",return_value=(9,18)),
              patch.object(model,"read",return_value={"value":20}),
              patch.object(judge_usage,"measured_chat",return_value=Obj(completion_text="先睡啦")) as model_call):
            text=await app._sleep_greeting_line("sleep",now)
            prompt=model_call.await_args.kwargs["prompt"]
            self.assertIn("09:00 入睡",prompt)
            self.assertIn("18:00 起床",prompt)
            self.assertEqual(text,"先睡啦")
            app._note_own_line(dest,text,greeting="sleep")
        row=history.History(app.history.path).turns("12",1)[0]
        self.assertEqual(row["greeting"],"sleep")
        self.assertEqual(row["umo"],dest)

    def test_sleep_plan_across_midnight_and_unverified_appointments(self):
        from datetime import datetime
        from test_novira import sleep_cycle as sl
        for clock, hours, expected in [
            ("2026-12-28 08:52",(9,18),"12-28 09:00 入睡，预计 12-28 18:00 起床"),
            ("2026-12-28 22:54",(23,7),"12-28 23:00 入睡，预计 12-29 07:00 起床"),
            ("2026-12-31 23:54",(0,9),"01-01 00:00 入睡，预计 01-01 09:00 起床")]:
            self.assertIn(expected, sl.upcoming_rest(datetime.fromisoformat(clock).timestamp(),hours))
        for line in ("我去睡了，九点见～", "早上7点再聊", "明天09:00找你", "我先走啦，十一点见！"):
            self.assertTrue(sl.ungrounded_time_promise(line),line)
        for line in ("我先去睡觉了～", "我打算九点去睡", "醒了再聊", "我有点困啦"):
            self.assertFalse(sl.ungrounded_time_promise(line),line)

    async def test_measured_composer_history_window(self):
        from test_novira import understanding_route as routing
        cfg = dict(_novira_off=tuple(co.disabled(options("compose","understanding"))), _novira_energy=False)
        turns = [dict(role="user",text=f"散步{i}",at=time.time()-60) for i in range(24)]
        for relation, expected in (("new", 12), ("follow", 24)):
            text = "早呀"
            provider = Obj(text_chat=AsyncMock(return_value=Obj(completion_text="早",
                raw_completion={"usage":{"prompt_tokens":21,"completion_tokens":2,"total_tokens":23}})))
            r = routing.begin(text, True, time.time(), turns)
            routing.accept(r,dict(understanding="问好",tools=[]),r["sha"])
            state = dict(owner_private=True,route=r,meaning="问好",evidence=dict(relation=relation),
                expression=dict(exchange="settled",context="casual",text_sha=r["sha"]),
                retrieval=dict(query="",focus_complete=True,focus=[],text_sha=r["sha"]))
            routing.settle(state,text)
            result = await pipeline.reply(self.app.store,provider,"12",text,turns,cfg,understanding=state)
            self.assertFalse(result["fallback"])
            self.assertEqual((r["history_used"], r["history_total"]), (expected, 24))
            self.assertEqual(r["tokens"]["total_tokens"],23)
            self.assertEqual(len(turns),24)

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

    def test_short_answer_ownership_and_scope(self):
        from test_novira import turn_understanding as tu
        from test_novira.proactive.context import continuation
        dest = "qq:FriendMessage:12"
        for question, text in [("睡醒了吗","醒啦"), ("到家了吗？","到了"), ("吃过饭吗","吃过了")]:
            row = dict(at=100, role="assistant", text=question, proactive=True, session_kind="private", umo=dest)
            ctx = continuation([row], 3542, dest)
            self.assertIn(question, ctx)
            self.assertNotIn("联系类型", ctx)
            self.assertFalse(continuation([row],3542,"other"))
            s = dict(at=3542, _recent=[row], facts=[], owner_private=True, contact=ctx)
            tu.attach_exchange(s,[row],message(),3542)
            self.assertIn("answer",tu.guide(s))
            s["evidence"] = tu.ground(dict(anchor=text, relation="new"),text,[row])
            self.assertFalse(tu.check_exchange(s,{},text))
            self.assertNotIn("本句独立表达",tu.render(s))
            s.pop("answer_conflict")
            data = dict(anchor=text,relation="follow",prior_index=1,
                        answer=dict(kind="short", about="user", actor="assistant"))
            s["evidence"] = tu.ground(data,text,[row])
            self.assertFalse(tu.check_exchange(s,data,text))
            linked = dict(relation="new", prior_index=1, answered=True)
            tu.reconcile_answer(s,linked)
            self.assertEqual(linked["relation"], "follow")
            other = dict(linked,relation="new",prior_index=2)
            tu.reconcile_answer(s,other)
            self.assertEqual(other["relation"],"new")
            data["answer"]["actor"]="user"
            self.assertTrue(tu.check_exchange(s,data,text))
            self.assertEqual(s["evidence"]["answer_actor"],"user")
            self.assertTrue(tu.check_exchange(dict(s,evidence={"relation":"new"}),
                                              dict(answer=dict(kind="change")), "聊聊电影"))
            for kw, at in [({"session_kind":"group"},110),({"umo":"wrong"},110),({},30000),({},80)]:
                state={}
                tu.attach_exchange(state,[dict(row,**kw)],message(),at)
                self.assertNotIn("question",state)

    async def test_delayed_addition_during_composition(self):
        from reply import config
        from test_novira.reply.turn_queue import ReadingQueue
        app = self.app
        app.config = options("compose","understanding","history","life","proactive")
        app.history = history.History(Path(sandbox.name) / "revise.json")
        app.capture_turn = AsyncMock()
        app._detect_busy_window = AsyncMock()
        app._note_own_line("qq:FriendMessage:12","睡醒了吗",context={"source":"poke"})
        app.history.data["12"][-1]["at"] -= 3422
        app.history.save()
        entered, release = asyncio.Event(), asyncio.Event()
        seen = []
        async def compose(*args,**kw):
            seen.append(args[3])
            if len(seen)==1:
                entered.set()
                await release.wait()
            return dict(text="收到",bubbles=[dict(text="收到",delay=.001)],attempts=1,fallback=False)
        queue = ReadingQueue(.001)
        with patch.object(config,"load_config",return_value={"reply_enabled":True}), patch.object(pipeline,"reply",compose):
            a = asyncio.create_task(queue.submit("chat",message("a","醒啦"),app._reply_batch))
            await asyncio.wait_for(entered.wait(), 3)
            b = asyncio.create_task(queue.submit("chat",message("b","忘了找你了"),app._reply_batch))
            await asyncio.sleep(0)
            release.set()
            self.assertEqual(await asyncio.gather(a,b), [True,True])
        self.assertEqual(seen,["醒啦","醒啦\n忘了找你了"])
        self.assertEqual(app.context.send_message.await_count,1)
        self.assertEqual(app.capture_turn.await_count,1)
        self.assertEqual([i["text"] for i in app.history.turns("12",10)],
                         ["睡醒了吗","醒啦","忘了找你了","收到"])
        last = app._schedule_affect.call_args.kwargs
        self.assertIn("主动询问",last["understanding_context"])
        self.assertEqual(last["understanding_state"]["burst"],2)
        self.assertEqual(last["understanding_state"]["question"]["index"],1)
        self.assertFalse(queue.sessions)

    async def test_addition_during_intake_does_not_mix_senders(self):
        from test_novira.reply.turn_queue import ReadingQueue
        queue = ReadingQueue(.01)
        entered, go = asyncio.Event(), asyncio.Event()
        async def process(batch):
            if batch[0].get_sender_id()=="12":
                entered.set()
                await go.wait()
                self.assertTrue(batch.revise("admission"))
                self.assertEqual([x.message_str for x in batch.extra],["补充"])
                await asyncio.sleep(0)
                return "combined"
            self.assertFalse(batch.revise("admission"))
            return "separate"
        a = asyncio.create_task(queue.submit(("qq","12"),message("1"),process))
        await asyncio.wait_for(entered.wait(),1)
        b = asyncio.create_task(queue.submit(("qq","12"),message("2","补充"),process))
        self.assertEqual(await queue.submit(("qq","34"),message("3","独立","34"),process),"separate")
        go.set()
        self.assertEqual(await asyncio.gather(a,b),["combined","combined"])

    async def test_voice_rechecks_before_sending_after_synthesis(self):
        from test_novira.reply import voice, voice_choice
        from test_novira.reply.turn_queue import ReadingBatch
        app = self.app
        app.config = options("compose","voice")
        event = message()
        event._nebula_media = {"receipts":{}}
        session = Obj(last=3,pending=[])
        d = event._novira_voice_window = ReadingBatch([event],session,[],15)
        async def synth(*args,**kw):
            session.pending.append((message("2","还有件事"),None))
            return "clip"
        with (patch.dict(sys.modules,{"astrbot.core.message.message_event_result":Obj(MessageChain=list)}),
              patch.object(voice,"synth",synth)):
            ok=await voice_choice.deliver(app.speak_aloud,event,dict(text="我在"),{},60)
        self.assertFalse(ok)
        self.assertEqual(d.stage,"synthesis")
        app.context.send_message.assert_not_called()
        self.assertFalse(hasattr(event,"_nebula_voice_delivery"))

    async def test_zero_wait_no_merge_and_separate_sessions(self):
        from test_novira.reply.turn_queue import ReadingQueue
        queue=ReadingQueue(0)
        seen=[]
        async def process(events):
            seen.append([e.message_str for e in events])
            self.assertFalse(hasattr(events,"revise"))
            await asyncio.sleep(0)
            return True
        await asyncio.gather(queue.submit("x",message("1","a"),process),
                             queue.submit("x",message("2","b"),process))
        self.assertEqual(seen,[["a"],["b"]])
        self.assertFalse(queue.sessions)

    async def test_late_message_limits_and_side_effects(self):
        from test_novira.reply.turn_queue import ReadingBatch
        for condition in ("sent","unknown","tool","expired","image","quote","duplicate","media","safe"):
            a,b=message("1"),message("2")
            ctx=Obj(last=10,pending=[(b,None)])
            waiters=[]
            d=ReadingBatch([a],ctx,waiters,9 if condition=="expired" else 11)
            if condition in ("image","quote"):
                b.message_obj.message=[type(condition,(),{})()]
            if condition=="duplicate":
                b.message_obj.message_id="1"
            if condition=="sent":
                d.locked=True
            media={"delivery_states":{"voice":"unknown"}} if condition=="unknown" else {}
            if condition=="media":
                media["plan"]={"actions":["draw"]}
            self.assertEqual(d.revise("generation",{"calls":["draw"] if condition=="tool" else []},media),
                             condition=="safe")
            self.assertEqual(len(waiters),int(condition=="safe"))
            self.assertEqual(len(ctx.pending),int(condition!="safe"))

    def test_persona_reuse_requires_current_consent_and_original_source(self):
        from test_novira.experience_runtime import ExperienceRuntime
        from datetime import datetime, timezone
        runtime = ExperienceRuntime(Path(sandbox.name) / "review.db", enabled=True)
        identity = dict(persona_id="p", owner_id="12", session_id="12", persona_sha256="new")
        runtime.identity = lambda: identity
        store = runtime.store
        source = dict(speaker="user", message_id="42", session_id="12", quote="海盐指的是小猫")
        payload = dict(learning_origin="dedicated_source_bound", learning_kind="lexicon",
                       confidence=.9, learning_applicability="tentative", cue_terms=["海盐"], sources=[source])
        with store.connection() as db:
            for i, note in enumerate([payload, dict(payload, learning_kind="response_style"),
                                      dict(payload, learning_applicability="observe_only"),
                                      dict(payload, cue_terms=["捏造"]),
                                      dict(payload, sources=[dict(source, session_id="23")])], 1):
                db.execute("INSERT INTO shared_experiences(id,persona_id,owner_id,session_id,persona_sha256,"
                           "state,payload,source_key,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                           (i,"p","12","12","old","current",json.dumps(note),str(i),datetime.now(timezone.utc).isoformat()))
        transport = Mock()
        def select():
            return runtime.select("海盐呢", "12", transport)
        self.assertFalse(select())
        options = store.reuse_options(identity)
        self.assertEqual(list(options), [1])
        token = options[1]["token"]
        with self.assertRaises(ValueError):
            store.set_reuse(dict(identity, persona_sha256="changed"), 1, token, True)
        store.set_reuse(identity, 1, token, True)
        self.assertEqual([x["id"] for x in select()], [1])
        self.assertFalse(runtime.select("海盐", "23", transport))
        self.assertFalse(runtime.select("下雨", "12", transport))
        self.assertFalse(store.inherited(dict(identity, persona_id="different"), "海盐"))
        self.assertFalse(store.inherited(dict(identity, persona_sha256="other"), "海盐"))
        store.set_reuse(identity, 1, token, False)
        self.assertFalse(select())
        store.set_reuse(identity, 1, token, True)
        with store.connection() as db:
            db.execute("UPDATE shared_experiences SET state='superseded' WHERE id=1")
        self.assertFalse(select())
        transport.post.assert_not_called()

    def test_verified_correction_is_reviewed_without_writing_a_rule(self):
        from test_novira import turn_understanding as basis, dialogue_learning
        from test_novira.experience_learning import ExperienceLearning
        from datetime import datetime, timezone
        text = "明明是你刚睡醒"
        prev = dict(text="你刚醒吗", role="assistant", action_scope="a")
        data = dict(turn_ref="T1", relation="correct", prior_index=1)
        state = dict(owner_private=True, route=dict(private=True,sealed=True,valid=True),
                     evidence=basis.ground(data,text,[prev],expected_ref="T1"), _recent=[prev])
        self.assertEqual(basis.learning_evidence(state,text,"a"), text)
        self.assertIsNone(basis.learning_evidence(state,text,"b"))
        self.assertIsNone(basis.learning_evidence(dict(state, _recent=[prev,prev]),text,"a"))
        self.assertIsNone(basis.learning_evidence(dict(state, owner_private=False),text,"a"))
        self.assertIsNone(basis.learning_evidence(dict(state,route=dict(state["route"],timed_out=True)),text,"a"))
        store = ExperienceLearning(Path(sandbox.name) / "correct.db")
        store.initialize()
        identity = dict(persona_id="p", owner_id="12", session_id="12", persona_sha256="new")
        learner = dialogue_learning.DialogueLearner(Obj(enabled=True, store=store, identity=lambda:identity))
        turn = dict(user=text, assistant="我弄反了", user_msg_id="1", captured_at=datetime.now(timezone.utc).isoformat(),
                    session_kind="private",session_id="12",user_sender_id="12",observed_correction=text)
        key = learner.enqueue([turn])
        self.assertTrue(key)
        self.assertEqual(learner.enqueue([turn]),key)
        with store.connection() as db:
            rows = db.execute("SELECT state,reason FROM dialogue_learning_jobs").fetchall()
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]["state"],"queued")
            self.assertIn("grounded_correction", rows[0]["reason"])
            self.assertFalse(db.execute("SELECT 1 FROM shared_experiences").fetchone())

    async def test_memory_candidates_reach_delivery_from_the_real_prompt(self):
        from test_novira.reply import scope
        cfg = dict(_novira_off=tuple(co.disabled(options("compose","memory"))),_novira_energy=False)
        word = "麦田旁的蓝色玻璃花房"
        store = Obj(get=lambda mid:dict(id=mid,status="active",text=word),
                    db_path=self.app.store.db_path,hidden_group_members=lambda ids:set(),
                    injectable=lambda mid:True,eval_of=lambda mid:{},note_recall=Mock())
        provider = Obj(text_chat=AsyncMock(return_value=Obj(completion_text=word)))
        capture = {}
        with (patch.object(pipeline,"semantic",return_value=[(8,word)]),
              patch.object(pipeline,"recall",return_value=[]),
              patch.object(pipeline,"recall_recent",return_value=[]),
              patch.object(pipeline,"plugin_conf",return_value={}),
              patch.object(scope,"usable_in",return_value=(True,""))):
            await pipeline.reply(store,provider,"12","咱们上次去了哪里",[],cfg,capture=capture,
                                 event_meta={"sender_id":"12"})
        self.assertIn(word, str(provider.text_chat.call_args))
        self.assertEqual([x[0] for x in capture["recall_candidates"]],[8])

    async def test_delivered_evidence_only_no_cross_turn_state(self):
        app = self.app
        app.store = Mock()
        word = "香草冰淇淋配海盐奶盖"
        app.store.get.return_value = dict(text=word,status="active")
        candidates = [(4,word,word)]
        async def check(delivered, user="", rows=None):
            r = {}
            await main.XiaopMemory._touch_used_memories(app, dict(recall_candidates=rows or candidates),
                                                        delivered,user,[],r)
            return r.get("used_count")
        self.assertEqual(await check(["无关内容"]),0)
        self.assertEqual(await check([word],word),0)
        self.assertEqual(await check([word],rows=candidates+[(5,word,word)]),0)
        self.assertEqual(await check([word[:5],word[5:]]),0)
        self.assertIsNone(await check([]))
        app.store.touch.assert_not_called()
        self.assertEqual(await asyncio.gather(check([word,word]), check(["旁边会话"])),[1,0])
        app.store.touch.assert_called_once_with([4])
        app.store.get.return_value = dict(text=word,status="deleted")
        self.assertEqual(await check([word]),0)

    def test_material_verified_even_when_expression_invalid(self):
        from test_novira import turn_understanding as basis, understanding_route as route
        def run(text, **updates):
            r = dict(sha=route.signature(text),private=True,prefs=route.DEFAULT)
            state = dict(owner_private=True, route=r, meaning="分享", evidence=dict(binding="current",relation="new"))
            data = dict(understanding="分享",relation="new",exchange="settled",expression_context="casual",
                        material_focus=[],tools=[])
            data.update(updates)
            route.accept(r,data,r["sha"])
            basis.bind_material(state,data,text,r["sha"],{})
            route.settle(state,text)
            return r
        self.assertTrue(run("早安")["skip"])
        self.assertTrue(run("早安",expression_context="bad",recall_query="")["skip"])
        self.assertFalse(run("你还记得吗",recall_query="")["skip"])
        self.assertFalse(run("早安",recall_query="地点")["skip"])
        self.assertNotIn("skip",run("早安",material_focus=None))
        self.assertNotIn("skip",run("早安",recall_query=None))
        self.assertNotIn("skip",run("早安",tools=["web"]))

    def test_conditional_assembly_and_required_voice(self):
        import selfcheck
        path = Path(sandbox.name)/"assembly.jsonl"
        def check(**options):
            row = dict(stage="ordinary_reply",at=time.time(),kept=[dict(kind="time")])
            row.update(options)
            path.write_text(json.dumps(row),encoding="utf8")
            with patch.object(selfcheck, "TRACE_HINT", path):
                return selfcheck.check_assembly()["state"]
        self.assertEqual(check(),"ok")
        self.assertEqual(check(requested=["memory"],candidates=[]),"ok")
        self.assertEqual(check(requested=["profile"],candidates=["profile"]),"warn")
        self.assertEqual(check(requested=["profile"],candidates=["profile"],
                               kept=[dict(kind="time"),dict(kind="profile")]),"ok")
        self.assertEqual(check(voice_expected=True),"fail")
        self.assertEqual(check(kept=[]),"fail")

    def test_proactive_time_context_with_scoped_history(self):
        from test_novira.proactive import context
        row = dict(umo="one:FriendMessage:12",session_id="12",session_kind="private")
        hist = Mock()
        hist.turns.return_value = [dict(role="user",text="旧事",at=10),dict(role="user",text="回来啦",at=900000),
                                   dict(role="user",text="别处",at=900000,umo="two:FriendMessage:12")]
        self.assertEqual(context.chat_lines(hist,row,"12",now=900001),["- 对方刚才：回来啦"])

    def test_waiting_receipt_is_scoped_once_and_survives_pause(self):
        from test_novira.waiting_affect import WaitingAffect
        from test_novira.reply import scene_window as scene
        with tempfile.TemporaryDirectory() as root:
            wait = WaitingAffect(Path(root)/"case.db")
            wait._interval = lambda now: 120
            dest = "fake:FriendMessage:12"
            wait.note("owner:12", "不应回放的旧话", dest, 100)
            first, = wait.due(now=221)
            self.assertEqual(first["follow_sent"], 0)
            second, = wait.due(now=345)
            self.assertEqual(second["follow_sent"], 0)
            second.update(emotion="hurt", intensity=0.35)
            self.assertTrue(wait.record_follow(second, 346))
            self.assertFalse(wait.record_follow(second, 347))
            wait.pause("owner:12", 350, row_id=second["id"])
            self.assertIsNone(wait.finish("owner:12", "other", 400))
            self.assertIsNone(wait.finish("owner:12", dest, 80))
            self.assertEqual(wait.due(30000), [])
            self.app.waiting = wait
            event = Obj(is_private_chat=lambda:True, get_sender_id=lambda:"12",
                        unified_msg_origin=dest, message_obj=Obj(timestamp=28900))
            main.XiaopMemory._resolve_user_waiting(self.app,event,"回来了")
            self.assertEqual(event._novira_wait,dict(minutes=480,sent=2))
            self.assertIn("480分钟",scene.event_hint(event))
            self.assertNotIn("旧话",scene.event_hint(event))
            self.assertIsNone(wait.finish("owner:12",dest,29000))
            self.assertFalse(wait.record_follow(second,30000))

    async def test_contact_can_be_quiet_without_a_forced_line(self):
        from test_novira import judge_usage,identity_who
        app = self.app
        app._module_on = lambda name: False
        row = dict(sent_at=time.time()-600, attempts=3, follow_sent=1, text="在吗")
        with patch.object(identity_who, "persona_prompt",return_value="朋友"), patch.object(
                judge_usage, "measured_chat",new_callable=AsyncMock) as generate:
            for raw in ('{"text":""}', "失败", "{}", '{"text":"[SKIP]"}'):
                generate.return_value=Obj(completion_text=raw)
                self.assertEqual(await app._waiting_line(row),"")
            generate.return_value=Obj(completion_text='{"text":"突然有点想你","emotion":"miss","intensity":0.5}')
            self.assertEqual(await app._waiting_line(row),"突然有点想你")
            self.assertEqual(row["emotion"],"miss")
            self.assertIn("又发过1次",generate.call_args.kwargs["prompt"])

    async def test_private_scene_actual_prompt(self):
        from test_novira import understanding_route as routing, turn_understanding as tu
        from test_novira.reply import scene_window as scene
        cfg = dict(_novira_off=tuple(co.disabled(options("compose","understanding"))), _novira_energy=False)
        now=time.time()
        rows=[dict(role="user",message_id="a",text="中午准备做茄汁面",at=now-28800),
              dict(role="assistant",message_id="b",text="试试放小葱",at=now-28700)]
        ev = tu.ground(dict(anchor="来找你",relation="follow",prior_index=1,resume="取好了"),
                       "忙完了，来找你啦",rows)
        self.assertNotIn("resume",ev)
        self.assertFalse(scene.for_writer(rows,dict(evidence=ev),{},now,"忙完了，来找你啦"))
        self.assertFalse(scene.for_writer(rows,dict(route=dict(material_status="explicit",exchange="sharing")),
                                         {},now,"我昨天买的书到了"))
        ev = tu.ground(dict(anchor="外卖",relation="follow",prior_index=1,resume="结果还是"),
                       "结果还是点了外卖",rows)
        self.assertEqual(scene.for_writer(rows,dict(evidence=ev),{},now),rows[:1])
        state = dict(route=dict(exchange="sharing"),meaning="改了做茄汁面的计划",
                     retrieval=dict(query="茄汁面 外卖"))
        self.assertEqual(scene.for_writer(rows,state,{},now,"最后点了外卖"),rows[:1])
        self.assertFalse(scene.for_writer(rows,state,{},now,"小月我回来了"))
        self.assertFalse(scene.for_judge(rows,"小月我回来了",now))
        self.assertEqual(scene.for_judge(rows,"结果还是点了外卖",now),rows)
        self.assertEqual(scene.for_judge(rows,"回来啦",now,True),rows)
        for text,ref,kind,count in (("昭宝，我回来了","","new",0),("今天真的累坏了","","new",0),
                                    ("结果还是点了外卖","","follow",1),("没说要做","","correct",1),
                                    ("这个","a","new",1),("还记得之前说的菜吗","","archive",2)):
            provider=Obj(text_chat=AsyncMock(return_value=Obj(completion_text="好呀")))
            r=routing.begin(text, True, now, rows)
            routing.accept(r,dict(understanding="近况",tools=[]),r["sha"])
            ev=dict(relation=kind)
            if kind in ("follow","correct"):
                ev.update(source_key=tu.row_key(rows[0]),role="user",resume=text)
            state=dict(owner_private=True,route=r,meaning="近况",evidence=ev,
                       waiting_context=scene.wait_hint(dict(sent=2,minutes=400)),
                       expression=dict(exchange="open" if kind=="archive" else "settled",text_sha=r["sha"]),
                       retrieval=dict(query="菜" if kind=="archive" else "",focus_complete=True,
                                      focus=[],text_sha=r["sha"]))
            routing.settle(state,text)
            result=await pipeline.reply(self.app.store,provider,"12",text,rows,cfg,understanding=state,
                                        now_ts=now,event_meta=dict(reply_to_user_msg_id=ref))
            self.assertFalse(result["fallback"],text)
            actual=str(provider.text_chat.call_args)
            self.assertEqual("茄汁面" in actual,count>0,text)
            self.assertEqual("小葱" in actual,count==2,text)
            self.assertIn("400分钟",actual)
            self.assertIn("旧计划只说明当时说要做",actual)
            self.assertEqual(r["history_retired"],2-count)
        self.assertEqual(len(rows),2)
        continuous=[dict(at=now-i*3600,role="user") for i in range(5,0,-1)]
        self.assertEqual(scene.for_writer(continuous,{},None,now),continuous)

    async def test_address_direction_and_review(self):
        from test_novira import scene_rules as scene
        with tempfile.TemporaryDirectory() as d:
            store = Obj(db_path=str(Path(d)/"demo.db"))
            scene.save(store,[("private","address","小星")],1,"小星")
            self.assertIsNone(scene.unit_for(store,"private"))
            for line in ("小星","私下我叫你小星","群里叫我小星","私下他叫我小星","私下你叫我小星？","今天私下叫我小星"):
                self.assertFalse(scene.address_ok("private","小星",line),line)
            for at,name in enumerate(("小林","小雨","小林"),2):
                line = "以后私下叫我"+name
                rule = dict(value=name,kind="address",scene="private",evidence=line,direction="role_to_user",scope="lasting")
                rows = scene.extract(line,dict(scene_rules=[rule]))
                self.assertEqual(rows,[("private","address",name)])
                scene.save(store,rows,at,line)
            self.assertIn("小林",scene.unit_for(store,"private")["text"])
            self.assertNotIn("小雨",scene.unit_for(store,"private")["text"])
            self.assertIsNone(scene.unit_for(store,"private",owner=False))
            self.assertIsNone(scene.unit_for(store,"group"))
            turns = [dict(role="assistant",text="晚安，小星～"),dict(role="user",text="？？？"),dict(role="assistant",text="嗯？怎么啦")]
            self.assertIn("小星",scene.address_review(turns,"谁是小星？？"))
            self.assertFalse(scene.address_review(turns,"谁是小林？"))

    async def test_scoped_style_and_completion(self):
        from test_novira import scene_rules as scene, commitments as c
        self.assertFalse(scene.style_ok("说话方式约定：空"))
        self.assertFalse(scene.style_ok("今天说短点"))
        self.assertTrue(scene.style_ok("以后少用形容词"))
        self.assertFalse(c.actionable("说话方式约定：以后别说这句话"))
        for line in ("草莓蛋糕还没买好","准备买草莓蛋糕了","已经吃饭了","买好了别的","买了苹果"):
            self.assertFalse(c.completed("答应买草莓蛋糕",line,line))
        self.assertTrue(c.completed("答应买草莓蛋糕","草莓蛋糕已经买好了","草莓蛋糕已经买好了"))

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

    async def test_inner_private_handler(self):
        from reply import config
        from test_novira import understanding_route as routing, inner_world
        app=self.app
        app.config=options("compose","interaction","memory","record","history","understanding","learning")
        app.history=history.History(Path(sandbox.name)/"inner-handler.json")
        app.capture_turn=AsyncMock()
        calls=[]
        def decide(text,*args,**kwargs):
            st=kwargs["understanding_state"]
            r=st["route"]
            calls.append(r)
            data=dict(understanding="休息",need="空间",move="留白",tools=[])
            if len(calls)==1:
                data.update(wish="一起玩",hold=True)
            else:
                data.update(note1="保留")
            st.update(evidence=dict(anchor=text,relation="new"),
                      expression=dict(text_sha=r["sha"],exchange="settled"),
                      closing=dict(text_sha=r["sha"],action="reply",reason="test"))
            routing.accept(r,data,r["sha"])
            inner_world.decide(st,data)
            return asyncio.create_task(asyncio.sleep(0,result="休息"))
        app._schedule_affect=Mock(side_effect=decide)
        answers=[dict(text=t,bubbles=[dict(text=t,delay=.001)],attempts=1,fallback=False)
                 for t in ("好呀，晚安","早")]
        with patch.object(routing,"database",return_value=Path(sandbox.name)/"handler.db"), \
             patch.object(config,"load_config",return_value={"reply_enabled":True}), \
             patch.object(pipeline,"reply",new=AsyncMock(side_effect=answers)):
            await app._reply_turn(message("h1","我先睡了"))
            await app._reply_turn(message("h2","早上好"))
            self.assertEqual(len(calls),2)
            self.assertEqual(calls[0]["_spoken"],"好呀，晚安")
            self.assertEqual(calls[1]["_seen"]["1"][5],"一起玩")
            result=routing.overview(calls[0]["key"])["turns"][0]
            ident, action=result["inner_events"][0]
            self.assertEqual(action,"保留")
            self.assertEqual(inner_world.inspect_note(calls[0]["key"],ident)["status"],"惦记")
            self.assertIsNone(inner_world.inspect_note("other",ident))
            self.assertEqual(app.context.send_message.await_count,2)

    def test_stale_contact_writer_keeps_intervening_dialogue(self):
        path = Path(sandbox.name) / "rebase.json"
        live, worker = history.History(path), history.History(path)
        live.append("u", "assistant", "晚些聊", 100)
        live.save()
        worker.load()
        worker.append("u", "assistant", "在吗", 130, dict(message_id="wake"))
        for i in range(9):
            live.append("u", "user", str(i), 110+i, dict(message_id=str(i)))
        live.append("group:u", "user", "群里", 120)
        live.save()
        worker.save()
        self.assertEqual([r["text"] for r in live.turns("u")],
                         ["晚些聊"] + list(map(str, range(9))) + ["在吗"])
        self.assertEqual(worker.turns("group:u")[0]["text"], "群里")
        live.turns("u", 1)[0]["action_status"] = {"voice": "sent"}
        worker.append("u", "user", "收到", 140)
        worker.save()
        live.save()
        self.assertEqual(worker.turns("u")[-2]["action_status"], {"voice":"sent"})
        self.assertEqual(live.turns("u")[-1]["text"], "收到")
        path.unlink()
        worker.append("u", "user", "重新开始", 150)
        worker.save()
        self.assertEqual([r["text"] for r in live.turns("u")], ["重新开始"])
        path.write_text("{bad", encoding="utf8")
        with self.assertRaises(ValueError):
            live.save()
        self.assertEqual(path.read_text(encoding="utf8"), "{bad")

    def test_concurrent_histories_do_not_drop_turns(self):
        from concurrent.futures import ThreadPoolExecutor
        path = Path(sandbox.name) / "writers.json"
        writers = [history.History(path) for _ in range(8)]
        for i, writer in enumerate(writers):
            writer.append("u", "user", "同一句", i, dict(message_id=str(i)))
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda h: h.save(), writers))
        self.assertEqual(len(writers[0].turns("u")), 8)
        for i in range(130):
            writers[0].append("u", "user", "追加", i+10, dict(message_id=f"t{i}"))
        writers[0].save()
        self.assertEqual(len(writers[1].turns("u", 200)), history.MAX_TURNS)

    def test_scoped_contact_continuation_and_short_repeats(self):
        from test_novira.proactive.context import continuation
        dest = "qq:FriendMessage:12"
        opener = dict(role="assistant", text="阿月", at=100, umo=dest,
                      proactive_context=dict(source="self_study", text="查过月相"))
        rows = [opener, dict(role="user", text="我在", at=2020),
                dict(role="assistant", text="来啦", at=2030)]
        self.assertIn("查过月相", continuation(rows, 2050, dest))
        self.assertIn("不能据此断定来意", continuation(rows, 2050, dest))
        for turns, now, scope in [(rows, 2050, "qq:FriendMessage:13"),
                                  (rows, 4000, dest), ([opener], 22000, dest),
                                  ([opener], 50, dest), ([dict(opener,session_kind="group")], 110, dest),
                                  (rows + [dict(role="assistant", at=2051)], 2055, dest)]:
            self.assertFalse(continuation(turns, now, scope))
        self.assertFalse(main._too_similar("阿月", []))
        self.assertTrue(main._too_similar("阿月～", ["阿月"]))
        self.assertTrue(main._too_similar("喂？", ["喂"]))
        self.assertFalse(main._too_similar("阿月，看到月亮了吗", ["阿月"]))

    def test_contact_context_reaches_judge_and_followup_in_owner_chat(self):
        from test_novira import turn_understanding as tu
        from test_novira.reply import shadow
        now = 100000
        recent = [dict(role="assistant", text="刚起床", at=now-7*3600),
                  dict(role="assistant", text="晚些聊", at=now-3)]
        state = dict(at=now, facts=["时间已核对"], owner_private=True, contact="查过星座")
        hint = tu.render(state, recent=recent, include_meaning=False)
        self.assertIn("420分钟前", hint)
        self.assertIn("查过星座", hint)
        self.assertNotIn("查过星座", tu.render(dict(state, owner_private=False)))
        messages = shadow.build_prompt(
            [dict(self=True, text=t["text"], ts=t["at"]) for t in recent]
            + [dict(self=False, text="我醒了", ts=now)], [], now_ts=now)
        self.assertIn("刚起床（7 小时前）", messages[1]["content"])
        self.assertEqual([m["content"] for m in messages if m["role"]=="assistant"], ["晚些聊"])
        self.assertEqual(messages[-1]["content"], "我醒了")

    def test_dialogue_evidence_is_bound_to_real_source(self):
        from test_novira.turn_understanding import ground
        recent = [dict(role="user", text="约明天"), dict(role="assistant", text="快来呀……")]
        data = dict(anchor="嗯? 我在", relation="follow", prior="快来呀...", prior_index=2)
        out = ground(data, "嗯？我在", recent)
        self.assertEqual((out["anchor"], out["prior"], out["role"]), ("嗯？我在", "快来呀……", "assistant"))
        self.assertEqual(ground(dict(data, prior=""),"嗯？ 我在",recent)["prior"],"快来呀……")
        for change, reason in [(dict(anchor="我不在"),"anchor_mismatch"),
                               (dict(prior="找不到"),"prior_mismatch"),
                               (dict(prior_index=1),"prior_mismatch"),
                               (dict(prior_index=True),"prior_index_invalid"),
                               (dict(prior_index=3),"prior_index_invalid"),
                               (dict(prior_index=None,prior=""),"missing_prior")]:
            diag = {}
            self.assertIsNone(ground(dict(data, **change), "嗯？ 我在", recent, diagnostics=diag))
            self.assertEqual(diag, {"grounding_error":reason})
        self.assertIsNone(ground(dict(anchor="花了12元"), "花了1 2元", recent))

    async def test_duplicate_contact_takes_cooldown_without_delivery(self):
        from test_novira import judge_usage, self_study
        from test_novira.proactive import engine, config
        from reply import persona_choice
        app = self.app
        app.config = options("proactive", "history", "life")
        app._energy_layer_enabled = lambda: False
        app._busy_call_tick = AsyncMock(return_value=False)
        app._contact_allowed = lambda reason: True
        app._human_gap_seconds = lambda now: 7200
        app._deliver_contact = AsyncMock(return_value=True)
        app._current_dims = lambda: {}
        app._obs = Mock()
        app._note_own_line = Mock()
        cfg = dict(enabled=True, send_enabled=True)
        row = dict(session_kind="private", umo="qq:FriendMessage:12", session_id="12", idle_seconds=7200)
        outcomes = []
        async def run(config, generate, send):
            text = await generate(row, {})
            outcomes.append(text)
            if text:
                await send(row["umo"], text)
        with (patch.object(config, "load_live_config", return_value=cfg),
              patch.object(engine, "tick", side_effect=run),
              patch.object(engine, "recent_sent", return_value=["阿月"]),
              patch.object(persona_choice, "system_prompt", return_value="一位朋友"),
              patch.object(main._coord, "heartbeat"), patch.object(main._coord, "body", return_value="awake"),
              patch.object(self_study, "unit_for", return_value={"text":"刚查过流星雨"}),
              patch.object(judge_usage, "measured_chat", side_effect=[
                  Obj(completion_text=t) for t in ("阿月～","阿月","今晚看流星雨吗")]) as chat):
            await app._proactive_tick()
            self.assertEqual(outcomes, [None])
            self.assertEqual(chat.await_count, 2)
            app._deliver_contact.assert_not_awaited()
            app._note_own_line.assert_not_called()
            await app._proactive_tick()
            self.assertEqual(outcomes[-1], "今晚看流星雨吗")
            app._deliver_contact.assert_awaited_once()
            app._note_own_line.assert_called_once()
            self.assertEqual(app._note_own_line.call_args.kwargs["context"]["text"], "刚查过流星雨")

    async def test_follow_up_after_private_opener_across_an_answer(self):
        from reply import config
        app = self.app
        app.config = options("compose","understanding","history","life","proactive")
        app.history = history.History(Path(sandbox.name) / "continue.json")
        app.history.append("12", "assistant", "阿月", time.time() - 1970,
                           dict(umo="qq:FriendMessage:12",proactive_context={"topic":"看流星雨"}))
        app.capture_turn = AsyncMock()
        answers = [dict(text=t, bubbles=[dict(text=t, delay=.001)], attempts=1, fallback=False)
                   for t in ("你来啦", "想和你看星星", "好")]
        with (patch.object(config, "load_config", return_value={"reply_enabled":True}),
              patch.object(pipeline, "reply", new=AsyncMock(side_effect=answers)) as compose):
            for i, line in enumerate(("嗯？我在呢", "你找我怎么啦", "好的")):
                await app._reply_turn(message("m"+str(i), line))
            self.assertEqual(compose.await_count, 3)
            for i in (0,1,2):
                self.assertEqual("看流星雨" in app._schedule_affect.call_args_list[i].kwargs["understanding_context"], i < 2)
                self.assertEqual("看流星雨" in compose.await_args_list[i].kwargs["understanding"].get("contact",""), i < 2)

    async def test_two_private_turns_voice_failure_then_question(self):
        from reply import config
        from test_novira import understanding_route as routing
        from test_novira.reply import voice

        app = self.app
        app.config = options("compose", "voice", "history", "understanding")
        app.history = history.History(Path(sandbox.name) / "two-turns.json")
        app.context.get_using_tts_provider_async = AsyncMock(return_value=Obj())
        inputs = []
        def decide(text, *args, **kwargs):
            st = kwargs["understanding_state"]
            inputs.append(kwargs["understanding_context"])
            route = st["route"]
            sha = route["sha"]
            routing.accept(route, dict(understanding=text, tools=[]), sha)
            first = len(inputs) == 1
            st.update(voice_decision=("voice" if first else "text", "reset", ""),
                      voice_requested=first, expression=dict(text_sha=sha, exchange="task" if first else "open"),
                      closing=dict(text_sha=sha, action="silence" if first else "reply", reason="test"))
            return asyncio.create_task(asyncio.sleep(0, result=text))
        app._schedule_affect = Mock(side_effect=decide)
        app.capture_turn = AsyncMock()
        modules = {"astrbot.core.message.message_event_result":Obj(MessageChain=list)}
        answers = [dict(text=t, bubbles=[dict(text=t, delay=.001)], attempts=1, fallback=False)
                   for t in ("你好呀", "刚才没发出去")]
        with (patch.dict(sys.modules, modules), patch.object(voice, "synth", AsyncMock(return_value=None)) as synth,
              patch.object(config, "load_config", return_value={"reply_enabled":True}),
              patch.object(pipeline, "reply", new=AsyncMock(side_effect=answers)) as compose):
            await app._reply_turn(message("t1", "请用语音打个招呼"))
            await app._reply_turn(message("t2", "刚才发了吗"))
            self.assertEqual(len(inputs), 2)
            self.assertEqual(compose.await_count, 2)
            self.assertEqual(synth.await_count, 1)
            self.assertIn("语音：未成功", inputs[-1])
            self.assertEqual(app.context.send_message.await_count, 2)

    async def test_real_voice_path_with_simulated_transport(self):
        from test_novira.reply import voice, voice_choice, action_status
        app = self.app
        app.config = options("compose", "voice")
        modules = {"astrbot.core.message.message_event_result":Obj(MessageChain=list)}
        with patch.dict(sys.modules, modules), patch.object(sys.modules["astrbot.api.message_components"], "Record", Obj):
            for clip, response, expected in [(None, True, "failed"), ("clip", False, "failed"),
                                               ("clip", None, "unknown"), ("clip", TimeoutError(), "unknown"),
                                               ("clip", True, "accepted")]:
                event = message()
                event._nebula_media = {"receipts":{}}
                app.context.send_message = AsyncMock(return_value=response)
                if isinstance(response, Exception):
                    app.context.send_message.side_effect = response
                result = dict(text="我是来打招呼的", bubbles=[{"text":"我是来打招呼的"}])
                with patch.object(voice, "synth", AsyncMock(return_value=clip)):
                    ok = await voice_choice.deliver(app.speak_aloud, event, result,
                                                    event._nebula_media["receipts"], 60)
                    self.assertEqual(action_status.snapshot(event._nebula_media)["voice"], expected)
                    self.assertEqual(ok, expected=="accepted")
                    self.assertEqual(bool(result["bubbles"]), not ok)
                    if expected in ("accepted", "unknown"):
                        await app.speak_aloud(event, "不能重复发")
                    self.assertEqual(app.context.send_message.await_count, int(bool(clip)))
                    await app.record_shared_tool_receipt(event, Obj(name="speak_aloud"), tool_result="normal string")
                    self.assertEqual(bool(event._novira_tool_receipts.get("voice")), ok)

    async def test_voice_in_progress_does_not_prove_delivery(self):
        judge = pipeline.plugin_module("judge_usage")
        for stage, recording, kept in (("now", True, True), ("done", True, False), ("now", False, False)):
            text = "正在说呀" if stage == "now" else "语音已发出。"
            response = Obj(completion_text=json.dumps(dict(claims=[dict(quote=text, kind="voice", state=stage)])))
            with patch.object(judge, "measured_chat", AsyncMock(return_value=response)) as check:
                pending = []
                out, dropped = await pipeline.claim_guard(text, {}, Obj(), "发语音", [],
                                                         previous={"voice":"failed"}, recording=recording,
                                                         pending=pending)
                self.assertEqual(pending, [text] if kept else [])
                self.assertEqual(bool(out), kept)
                self.assertEqual(dropped, [] if kept else ["voice"])
                self.assertIn("last_action", check.call_args.kwargs["prompt"])

    async def test_prior_receipt_is_not_permission_for_new_claim(self):
        judge = pipeline.plugin_module("judge_usage")
        for status, stage, kept in [("accepted", "previous", True), ("failed", "previous", False),
                                    ("unknown", "previous", False), ("accepted", "done", False)]:
            text = "发出去了"
            response = Obj(completion_text=json.dumps(dict(claims=[dict(quote=text, kind="voice", state=stage)])))
            with patch.object(judge, "measured_chat", AsyncMock(return_value=response)):
                out, _ = await pipeline.claim_guard(text, {}, Obj(), "刚才发出去了吗", [],
                                                   previous={"voice":status})
                self.assertEqual(bool(out), kept)

    async def test_unsupported_claim_is_not_an_attempt(self):
        cfg = dict(_novira_off=tuple(co.disabled(options("compose"))), _novira_energy=False)
        provider = Obj(text_chat=AsyncMock(return_value=Obj(completion_text="我发了语音。")))
        media = {"receipts":{}}
        with patch.object(pipeline, "claim_guard", AsyncMock(return_value=("", ["voice"]))):
            result = await pipeline.reply(self.app.store, provider, "12", "发语音", [], cfg,
                                          action_receipts=media["receipts"], action_media=media,
                                          understanding={"owner_private": True})
        self.assertTrue(result["fallback"])
        self.assertEqual(media["delivery_states"], {"voice":"idle"})
        self.assertIn("没发语音", result["text"])
        self.assertNotIn("确认", result["text"])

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


class MemoryContinuity(unittest.TestCase):
    def setUp(self):
        from test_novira import memory_store, category_guard, memory_automation, extractor
        self.enterContext(patch.object(category_guard, "_enabled", return_value=False))
        self.enterContext(patch.object(memory_store, "_meaning_same", return_value=False))
        self.ex = extractor
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.db = memory_store.MemoryStore(str(Path(folder)/"synthetic.db"))
        self.db.semantic_search = lambda *a, **kw: []
        self.jobs = memory_automation.MemoryAutomation(self.db, enabled=True, daily_limit=0)
        self.seq = 0

    def test_panel_confirmation_scope(self):
        from test_novira.panel.nebula_ui_api import build_router, ManualMemory
        confirm = next(r.endpoint for r in build_router(self.db).routes
                       if r.path.endswith("/{pid}/confirm"))
        item = ManualMemory(text="我喜欢画水彩", category="喜好", confirmed=True)
        mid = self.save(item.text, visibility="public")
        pid = self.db.add_pending(item.text, category="喜好", payload={"eval":{"visibility":"secret"}})
        self.assertEqual(confirm(pid, item)["id"], mid)
        self.assertEqual(self.db.get(mid)["visibility"], "secret")

    def test_confirmation_scope(self):
        for i, (given, want) in enumerate([("secret","secret"), ("private","private"),
                                           (None,"private"), ("public","private")]):
            pid = self.db.add_pending(f"我喜欢杯子{i}", category="喜好",
                                      payload={"eval":{"visibility":given}} if given else {})
            mid = self.db.approve_pending(pid)
            self.assertEqual(self.db.get(mid)["visibility"], want)
        mid = self.save("我喜欢画水彩",visibility="public")
        con = self.db._conn()
        try:
            self.db.restrict_confirmed(con,mid,"secret")
            self.db.restrict_confirmed(con,mid,"private")
            con.commit()
        finally:
            con.close()
        self.assertEqual(self.db.get(mid)["visibility"],"secret")

    def save(self, line, text=None, visibility="public", old=None, domain="preference",
             anchor="最爱", offers=None, **kwargs):
        from datetime import datetime
        self.seq += 2
        stamp = datetime.now().astimezone().isoformat()
        turns = [dict(user=line, assistant="我在阳台看过木星。", user_msg_id=str(self.seq),
                      assistant_msg_id=str(self.seq+1), user_sender_id="12", assistant_sender_id="34",
                      assistant_delivery_verified=True, occurred_at=stamp, captured_at=stamp,
                      sender_id="12", group_id="", session_kind="private", platform="qq",
                      session_id="12", message_id=str(self.seq))]
        item = dict(visibility=visibility, decision="keep", text=text or line, category="喜好",
                    importance=0.7, confidence=0.96, source_type="explicit", claim_owner="user",
                    evidence_role="user", evidence_refs=[dict(turn=0, role="user")],
                    retention="slow", window_days=365, always_inject=False, direction={},
                    relation_type="none", reason="本人原话")
        if old:
            item.update(relation_id="#"+str(old), relation_type="revision",
                        fact_revision=dict(kind="replace_current", domain=domain, turn=0,
                            change_quote=line, topic_anchor=anchor, scope="同一个人的长期偏好",
                            scope_relation="same", coverage="whole", effective="current"))
        item.update(kwargs)
        cards, error = self.ex.parse_cards_ex(json.dumps([item], ensure_ascii=False))
        self.assertFalse(error)
        card = self.ex.verify_evidence(cards, turns)[0]
        if old:
            card["_provided_snapshots"] = {str(old): self.db.revision_snapshot(old)} if offers is None else offers
            card["eval"]["candidate_ids"] = [old]
        return self.jobs.process_card(card, turns, main._pending_payload(card, turns))["memory_id"]

    def test_public_requires_positive_evidence_and_no_widening_on_repeat(self):
        from contextlib import closing
        title = "我一直喜欢游泳。"
        mid = self.save(title)
        self.assertTrue(pipeline._split_for_group(self.db, [(mid, title)])[0])
        self.assertFalse(pipeline._split_for_group(self.db, [(mid, "替换文本")])[0])
        self.assertEqual(self.save(title, visibility="secret"), mid)
        self.assertEqual(self.save(title), mid)
        self.assertEqual(self.db.get(mid)["visibility"], "secret")
        for vis in ("private", "secret", None):
            other = self.save(f"我喜欢拼图 {self.seq}", visibility=vis)
            self.assertNotEqual(self.db.get(other)["visibility"], "public")
        hidden = self.save("我爱做陶艺，请保密。", text="他爱做陶艺。")
        self.assertEqual(self.db.get(hidden)["visibility"], "secret")
        legacy = self.save("我最爱登山。")
        with closing(self.db._conn()) as con, con:
            con.execute("UPDATE memory_evidence_check SET details='{}' WHERE memory_id=?", (legacy,))
        self.assertFalse(pipeline._split_for_group(self.db, [(legacy, "我最爱登山。")])[0])

    def test_changed_favorite_preserves_history_and_temporary_exception(self):
        first = self.save("我最爱喝拿铁，以后可以推荐给你。", "他最爱喝拿铁，愿意把好喝的推荐给朋友。")
        self.assertEqual(self.db.get(first)["text"], "他最爱喝拿铁。")
        second = self.save("现在最爱红茶，以后不喝咖啡。", old=first, anchor="咖啡")
        last = self.save("我现在最爱乌龙茶了。", old=second)
        self.assertEqual([self.db.get(m)["status"] for m in (first, second, last)],
                         ["superseded", "superseded", "active"])
        for line, opts in [("我今天临时最爱牛奶。", {}), ("现在最爱果汁。", dict(offers={})),
                           ("现在最爱青茶。", dict(offers={str(last): dict(self.db.revision_snapshot(last), fingerprint="stale")}))]:
            blocked = self.save(line, old=last, **opts)
            self.assertFalse(self.db.injectable(blocked))
            self.assertTrue(self.db.injectable(last))

    def test_combined_offer_keeps_preference_atomic(self):
        first = self.save("我一直最爱喝拿铁，以后有好的可以推荐给你。",
                          "他明确说自己一直最爱喝拿铁，觉得最合口味，并愿意以后给朋友推荐好喝的。")
        self.assertEqual(self.db.get(first)["text"], "他明确说自己一直最爱喝拿铁，觉得最合口味。")
        current = self.save("之前说错了，以后不喝咖啡了，最爱红茶。", old=first, anchor="咖啡")
        self.assertFalse(self.db.injectable(first))
        self.assertTrue(self.db.injectable(current))

    def test_recommendation_replacement_requires_direction_and_timing(self):
        from test_novira.fact_revision import _recommendation_change
        offer = dict(evidence_check=dict(matches=[dict(role="user", quote="有好的传记可以推荐给我。")]))
        old = "他希望推荐传记。"
        new = "他希望推荐科幻小说，传记就不用了。"
        msg = "有好的科幻小说可以推荐给我，传记就不用了。"
        self.assertEqual(_recommendation_change(msg, old, new, offer), "传记")
        for prefix in ("下个月", "如果", "下次", "等我有空", "今天"):
            self.assertFalse(_recommendation_change(prefix+msg, old, new, offer))
        self.assertFalse(_recommendation_change(msg, old, new, {}))
        self.assertFalse(_recommendation_change(msg.replace("给我", "给你"), old, new, offer))

    def test_contact_release_needs_unconditional_owner_permission(self):
        old = self.save("以后别主动联系我了。", category="相处", visibility="private")
        for text in ("如果我把勿扰关了，你可以偶尔找我。", "现在可以主动联系我吗？",
                     "我把勿扰关了，你有空可以偶尔找我。"):
            mid = self.save(text, "他之前说别联系，现在勿扰已关，可以偶尔找他。",
                            old=old, category="相处", domain="interaction_boundary", anchor="联系")
            self.assertEqual(self.db.injectable(mid), text.startswith("我把"))
            self.assertNotEqual(self.db.injectable(old), self.db.injectable(mid))
        self.assertEqual(self.db.get(mid)["visibility"], "private")

    def test_current_recommendation_excludes_declined_choice(self):
        old = self.save("有好的传记可以推荐给我。", "他希望推荐传记。", category="相处")
        line = "有好的科幻小说可以推荐给我，传记就不用了。"
        new = self.save(line, "他希望推荐科幻小说，传记不用推荐了。", old=old, category="相处",
                        fact_revision=dict(kind="replace_current", domain="interaction_boundary", turn=0,
                            change_quote=line, topic_anchor="推荐", scope="推荐书目",
                            scope_relation="same", coverage="whole", effective="future"))
        self.assertTrue(self.db.injectable(new))
        self.assertFalse(self.db.injectable(old))

    def test_contested_recommendation_not_in_reply_or_profile(self):
        from test_novira.reply.recall_selection import admit
        from contextlib import closing
        old = self.save("有好喝的拿铁可以推荐给你。", "双方约好互相推荐拿铁。", category="约定")
        pending = self.save("有好的红茶可以推荐给我，咖啡就不用了。", "他希望推荐红茶，不再推荐咖啡。",
                            category="相处", old=old, domain="interaction_boundary", anchor="咖啡")
        self.assertFalse(self.db.injectable(pending))
        self.assertTrue(self.db.injectable(old))
        self.assertTrue(self.db.recommendation_contested(old))
        hits, reasons = admit(self.db, [dict(id=old, kind=kind, text=self.db.get(old)["text"])
                                     for kind in ("memory","person")], "饮品", "喝什么", "12", "12", "private")
        self.assertFalse(hits)
        self.assertEqual([x["reason"] for x in reasons], ["recommendation_pending_review"]*2)
        with closing(self.db._conn()) as con, con:
            con.execute("UPDATE memory_eval SET state='archived' WHERE memory_id=?", (pending,))
        self.assertFalse(self.db.recommendation_contested(old))

    def test_speech_is_not_a_verified_event(self):
        for owner, roles in (("user", ["user"]), ("assistant", ["assistant"]), ("user", ["user","assistant"])):
            mid = self.save("你平常做什么？", "我在阳台看过木星。", claim_owner=owner,
                            evidence_refs=[dict(turn=0, role=role) for role in roles])
            self.assertFalse(self.db.injectable(mid))

    def test_invalid_or_incomplete_outputs_do_not_activate(self):
        self.assertEqual(self.ex.parse_cards_ex("\x60\x60\x60json\n[]\n\x60\x60\x60"), ([], None))
        for bad in ('[{"text":"abc"}', "[] trailing", "prefix []"):
            self.assertEqual(self.ex.parse_cards_ex(bad), ([], "parse_invalid_json"))
        invalid = self.save("你平常做什么", "他爱观星。", retention="short", valid_until=None)
        self.assertFalse(self.db.injectable(invalid))

    def test_dates_and_expiry_override_high_strength(self):
        from test_novira.memory_safety import date_text
        from contextlib import closing
        self.assertEqual(date_text("昨天休息，明晚出门", "2024-03-01T09:00:00+08:00"),
                         "2024-02-29休息，2024-03-02晚出门")
        mid = self.save("今天临时喝果汁。", retention="short", valid_until="2099-01-01T00:00:00+08:00")
        self.assertNotIn("今天", self.db.get(mid)["text"])
        self.assertNotIn("2099", self.db.eval_of(mid)["expires_at"])
        with closing(self.db._conn()) as con, con:
            con.execute("UPDATE memory_eval SET expires_at='2001-01-01T00:00:00+08:00' WHERE memory_id=?", (mid,))
        self.assertFalse(self.db.injectable(mid))


class ContactCounters(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from proactive import config, state, engine
        self.state, self.engine = state, engine
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = root = Path(self.tmp.name)
        self.now = time.time()
        self.cfg = dict(config.LIVE_DEFAULTS, enabled=True, send_enabled=True,
                        legacy_db="", score_threshold=25, _novira_off=("energy", "promises"),
                        session_allowlist=["12"], quiet_hours="00:00-00:01")
        self.enterContext(patch.object(config._paths, "PLUGIN_DATA_DIR", root))
        self.enterContext(patch.object(config, "LIVE_CONFIG_PATH", root/"live_config.json"))
        self.enterContext(patch.object(history, "DEFAULT_PATH", root/"history.json"))
        self.enterContext(patch.object(engine, "_owner_sleeping", return_value=""))
        self.enterContext(patch.object(engine, "_affinity_stage", return_value=5))
        self.enterContext(patch("proactive.quiet.in_window", return_value=False))
        self.enterContext(patch("busy_state.is_busy", return_value=False))
        self.row = dict(session_id="12", session_kind="private", idle_seconds=7200,
                        umo="qq:FriendMessage:12")
        self.enterContext(patch.object(engine, "collect", return_value=[self.row]))
        self.send = AsyncMock(return_value=True)
        self.write()

    def write(self, count=4):
        (self.root/"live_config.json").write_text(json.dumps(self.cfg), encoding="utf8")
        s = self.state.live_state()
        s.global_state = {"_baseline_imported": True, "sent_today": 2, "day": "2000-01-01"}
        for sid in ("12", "21", "group:12"):
            s.sessions[sid] = dict(last_at=self.now-9000, unanswered=count,
                                   muted_until=0, next_ok_at=self.now-3000)
        s.save()

    async def test_no_second_unanswered_contact_within_six_hours(self):
        self.write(0)
        generator = AsyncMock(return_value="问候")
        await self.engine.tick(self.cfg, generator, self.send, self.now)
        self.send.assert_awaited_once()
        await self.engine.tick(self.cfg, generator, self.send, self.now+10800)
        self.send.assert_awaited_once()
        self.assertEqual(self.state.acknowledge_reply("12", self.now+10801), 1)

    def test_migration_requires_newer_same_session_user(self):
        s = self.state.live_state()
        before = s.sessions["12"].copy()
        h = history.History()
        h.data = {"12": [dict(role="assistant", at=self.now-5), dict(role="user", at=self.now-9999),
                         dict(role="user", at="bad"), dict(role="user", at=self.now+60)],
                  "group:12": [dict(role="user", at=self.now-1)]}
        h.save()
        self.state.reconcile_replies(s, self.now)
        self.assertEqual(s.sessions["12"], before)
        h.data["12"].append(dict(role="user", at=self.now-7200))
        h.save()
        self.state.reconcile_replies(s, self.now)
        stored = self.state.live_state()
        self.assertEqual(stored.sessions["12"], dict(before, unanswered=0))
        for sid in ("21", "group:12"):
            self.assertEqual(stored.sessions[sid], before)
        self.assertEqual(stored.global_state["sent_today"], 2)

    async def test_ack_with_external_composer_and_custom_paths(self):
        self.cfg.update(live_state_path="custom/counters.json",
                        live_log_path=str(self.root/"custom/log.jsonl"))
        self.write()
        app = object.__new__(main.XiaopMemory)
        app.config = options("proactive")
        app.context = Obj(get_all_stars=lambda: [])
        app._shared_energy_sleep_gate = AsyncMock(return_value=False)
        with patch("reply.config.load_config", return_value={}):
            await app.reply_handler(message())
        self.assertEqual(self.state.live_state().sessions["12"]["unanswered"], 0)
        self.assertEqual(self.state.live_state().sessions["21"]["unanswered"], 4)
        self.assertEqual(self.state.live_state({}).sessions["12"]["unanswered"], 4)
        self.engine._log(dict(sent=True, text="test"), self.cfg)
        self.assertEqual(self.engine.recent_sent(self.cfg), ["test"])
        for dest, text in [("one:FriendMessage:12", "private"), ("two:FriendMessage:12", "other"),
                           ("one:GroupMessage:12", "group")]:
            self.engine._log(dict(session_id="12", umo=dest, sent=True, text=text), self.cfg)
        self.assertEqual(self.engine.recent_sent(self.cfg, session="12", dest="one:FriendMessage:12"), ["private"])
        self.assertTrue((self.root/"custom/log.jsonl").is_file())

    async def test_private_only_and_opt_out(self):
        app = object.__new__(main.XiaopMemory)
        app.context = Obj(get_all_stars=lambda: [])
        app._shared_energy_sleep_gate = AsyncMock(return_value=False)
        with patch("reply.config.load_config", return_value={}):
            app.config = options("proactive")
            await app.reply_handler(message(group="12"))
            echo = message()
            echo.get_self_id = lambda: "12"
            await app.reply_handler(echo)
            app.config = options("energy")
            await app.reply_handler(message())
        self.assertEqual(self.state.live_state().sessions["12"]["unanswered"], 4)
        self.assertEqual(self.state.live_state().sessions["group:12"]["unanswered"], 4)

    async def test_quiet_contact_does_not_call_every_tick_or_charge_send_quota(self):
        self.write(count=0)
        generator = AsyncMock(return_value=None)
        first = await self.engine.tick(self.cfg, generator, self.send, self.now)
        second = await self.engine.tick(self.cfg, generator, self.send, self.now+60)
        self.assertIn("安静", first[0]["reason"])
        self.assertIn("冷却", second[0]["reason"])
        generator.assert_awaited_once()
        self.send.assert_not_awaited()
        state = self.state.live_state()
        self.assertEqual(state.sessions["12"]["unanswered"], 0)
        self.assertEqual(state.global_state["sent_today"], 2)

    async def test_history_pause_does_not_log_body(self):
        self.write(count=0)
        self.cfg["_novira_off"] = ("energy", "promises", "history")
        result = await self.engine.tick(self.cfg, AsyncMock(return_value="private"), self.send, self.now)
        self.assertTrue(result[0]["sent"])
        self.assertNotIn("text", result[0])
        self.assertEqual(self.engine.recent_sent(self.cfg), [])

    async def test_exact_replay_and_actual_unanswered(self):
        legacy = self.root/"proactive_live_state.json"
        legacy.write_text("{}", encoding="utf8")
        generate = AsyncMock(return_value="test")
        result = await self.engine.tick(self.cfg, generate, self.send, self.now)
        self.assertIn("没回-80", result[0]["reason"])
        self.send.assert_not_awaited()
        h = history.History()
        h.data = {"12": [dict(role="user", at=self.now-7200)]}
        h.save()
        result = await self.engine.tick(self.cfg, generate, self.send, self.now)
        self.assertTrue(result[0]["sent"])
        s = self.state.live_state()
        self.assertEqual((s.sessions["12"]["unanswered"], s.sessions["12"]["sent_today"],
                          s.global_state["sent_today"]), (1, 1, 1))
        self.assertEqual(self.state.acknowledge_reply("12", self.now-1), 0)
        self.assertEqual(self.state.acknowledge_reply("12", self.now+1), 1)
        self.assertEqual(self.state.acknowledge_reply("12", self.now+2), 0)
        result = await self.engine.tick(self.cfg, generate, self.send, self.now+3)
        self.assertIn("冷却", result[0]["reason"])
        self.send.assert_awaited_once()
        self.assertEqual(legacy.read_text(), "{}")

    async def test_no_stale_save_after_await_or_failed_send(self):
        self.state.acknowledge_reply("12", self.now)
        async def generate(*args):
            self.state.acknowledge_reply("21", self.now)
            return "test"
        await self.engine.tick(self.cfg, generate, self.send, self.now)
        self.assertEqual(self.state.live_state().sessions["21"]["unanswered"], 0)
        self.state.acknowledge_reply('12', self.now+1)
        self.send.return_value = False
        await self.engine.tick(self.cfg, generate, self.send, self.now+7200)
        self.assertEqual(self.send.await_count, 2)
        self.assertEqual(self.state.live_state().sessions["12"]["unanswered"], 0)


if __name__ == "__main__":
    unittest.main()
