"""Offline scene replays. Run with python -B tests/test_scenes.py."""

import ast
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as Obj, ModuleType
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


def setUpModule():
    global judge, context, intake, scene, ledger
    temp = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(temp.cleanup)
    pkg = ModuleType("test_novira")
    pkg.__path__ = [str(ROOT)]
    mods = patch.dict(
        sys.modules,
        {"astrbot.api": Obj(logger=Mock()), "test_novira": pkg},
    )
    mods.start()
    unittest.addModuleCleanup(mods.stop)
    env = patch.dict(
        os.environ,
        XIAOP_DATA_DIR=temp.name,
        XIAOP_PLUGIN_DATA=temp.name,
        NOVIRA_MEMORY_DB=str(Path(temp.name) / "memory.db"),
        XIAOP_OWNER_ID="12",
        XIAOP_BOT_ID="34",
    )
    env.start()
    unittest.addModuleCleanup(env.stop)
    from test_novira.reply import group_judge as judge, group_context as context
    from test_novira import (
        group_intake as intake,
        memory_scene as scene,
        source_ledger as ledger,
    )

    judge.identity_who.persona_id = lambda: "moon"
    judge.identity_who.bot_id = lambda: "34"
    judge.identity_who.owner_id = lambda: "12"
    judge.judge_usage.LOG = Path(temp.name) / "usage.jsonl"
    context._max_lines = lambda: 6
    judge.snapshot = lambda *args, **kwargs: {
        "性格": "小月，爱好观星，愿意和大家一起玩。"
    }


def message(mid, text, sender="12", gid="7", parts=()):
    return Obj(
        message_str=text,
        get_sender_id=lambda: sender,
        get_group_id=lambda: gid,
        get_sender_name=lambda: "群友",
        get_platform_name=lambda: "aiocqhttp",
        message_obj=Obj(
            message_id=str(mid), timestamp=int(time.time()), self_id="34", message=parts
        ),
    )


class Replays(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = Path(folder.name) / "memory.db"
        self.store = Obj(db_path=db, _conn=lambda: sqlite3.connect(db))
        db.touch()
        self.sent = []
        self.observed = []
        self.calls = []
        self.record = True
        self.answer = {"action": "listen", "target": 0}
        self.config = {"owner_id": "12"}
        self.context = Obj(get_using_provider=lambda: self)

    def _group_names(self):
        return ["小月"]

    def _bool(self, key, default):
        return self.record

    def _capture_group_turn(self, event, reply):
        self.observed.append((event.message_str, reply))

    async def _reply_turn(self, event):
        self.sent.append((event.message_str, event._novira_scene))
        event._novira_sent = "在呢"

    async def text_chat(self, **kw):
        self.calls.append(json.loads(kw["prompt"]))
        return Obj(
            completion_text=json.dumps(self.answer),
            raw_completion={
                "usage": {
                    "prompt_tokens": 9,
                    "completion_tokens": 3,
                    "total_tokens": 12,
                }
            },
        )

    async def test_call_then_question(self):
        self.answer = {"action": "reply", "target": 5, "related": [1, 5]}
        batch = (
            [message(1, "小月")]
            + [message(i, "闲聊" + str(i), str(i + 20)) for i in range(2, 5)]
            + [message(5, "刚才的披萨好吃吗")]
        )
        await judge.process(self, batch)
        self.assertEqual([x[0] for x in self.sent], ["刚才的披萨好吃吗"])
        self.assertEqual(len(self.calls), 1)
        self.assertIn("小月", self.sent[0][1])
        self.assertNotIn("刚才的披萨好吃吗", [x[0] for x in self.observed])

    async def test_third_party(self):
        await judge.process(self, [message(1, "我问的小林，小月不用回")])
        self.assertFalse(self.sent)
        self.assertEqual(len(self.calls), 1)

    async def test_listening(self):
        await judge.process(
            self, [message(1, "我喜欢吃火锅"), message(2, "我喜欢唱歌", "99")]
        )
        self.assertFalse(self.sent)
        self.assertEqual(self.observed, [("我喜欢吃火锅", "")])
        self.assertEqual(len(self.calls), 1)
        await judge.process(self, [message(1, "我喜欢吃火锅")])
        self.assertEqual(len(self.observed), 1)

    async def test_batch_usage(self):
        with patch.object(
            judge.judge_usage, "LOG", self.store.db_path.with_suffix(".jsonl")
        ):
            await judge.process(self, [message(i + 1, "观星") for i in range(13)])
            stats = judge.judge_usage.today()
            self.assertEqual(stats["kinds"], {"群聊判断": 2})
            self.assertEqual(stats["known_tokens"], 24)
            self.assertEqual(stats["estimated_tokens"], 0)
            self.assertFalse(self.sent)

    async def test_join(self):
        self.record = False
        self.answer = {"action": "join", "target": 2}
        await judge.process(
            self, [message(1, "明天有流星雨", "80"), message(2, "还有人想去吗", "81")]
        )
        self.assertIn("主动", self.sent[0][1])
        self.assertFalse(self.observed)
        self.assertEqual(self.store.db_path.stat().st_size, 0)

    async def test_persisted_context(self):
        ts = time.time()
        with closing(self.store._conn()) as db, db:
            db.executescript(
                "CREATE TABLE chat_archive(id INTEGER PRIMARY KEY,role,text,at,meta,message_id,session_kind,session_id);"
            )
            db.execute(
                "INSERT INTO chat_archive VALUES(1,'assistant','在呢',?,'{}','','group','group:7')",
                (ts - 11,),
            )
        for gid, mid, txt in [
            ("7", "1", "小月"),
            ("8", "1", "隔壁群"),
            ("7", "2", "刚刚说的事"),
        ]:
            intake.record(
                self.store,
                group_id=gid,
                sender_id="12",
                message_id=mid,
                text=txt,
                occurred_at=ts - 22,
            )
        with closing(self.store._conn()) as db, db:
            db.execute(
                "UPDATE source_events SET occurred_at=?",
                (datetime.fromtimestamp(ts - 22).astimezone().isoformat(),),
            )
        self.answer = {"action": "reply", "target": 1}
        await judge.process(self, [message(4, "好吃吗")])
        old = self.calls[0]["上文"]
        self.assertIn("小月", [x[-1] for x in old])
        self.assertNotIn("隔壁群", [x[-1] for x in old])
        self.assertEqual(old[-1][1:], ["自己", "在呢"])

    def test_recall_distinct_before_limit(self):
        ts = int(time.time())
        with closing(self.store._conn()) as db, db:
            db.executescript(intake.DDL)
            for i in range(7):
                for p, gid in [("aiocqhttp", "7"), ("qq", "7"), ("qq", "group:7")]:
                    db.execute(
                        "INSERT INTO source_events(source_key,platform,session_id,session_kind,owner_id,message_id,text,occurred_at) VALUES(?,?,?,'group','12',?,?,?)",
                        (
                            p + gid + str(i),
                            p,
                            gid,
                            str(i),
                            "内容" + str(i),
                            ts - 10 + i,
                        ),
                    )
        text = context.recent(self.store, owner_id="12", now=ts)["text"]
        self.assertEqual([text.count("内容" + str(i)) for i in range(7)], [0] + [1] * 6)

    def test_source_keys(self):
        ts = int(time.time())
        for p in ["qq", "aiocqhttp"]:
            intake.record(
                self.store,
                platform=p,
                group_id="7",
                sender_id="12",
                message_id="51",
                text="原话",
                occurred_at=ts,
            )
        with closing(self.store._conn()) as db:
            keys = db.execute("SELECT source_key FROM source_events").fetchall()
        self.assertEqual(
            keys, [(ledger._digest(["source", "qq", "12", "group:7", "51"]),)]
        )

    def test_private_only(self):
        t = dict(
            user="我喜欢火锅",
            assistant="",
            user_msg_id="3",
            user_sender_id="12",
            session_kind="group",
            session_id="group:7",
            group_id="7",
            scene_persona="moon",
            platform="qq",
            captured_at=datetime.now().isoformat(),
        )
        item = dict(
            text="喜欢火锅",
            category="喜好",
            novelty="fact",
            decision="keep",
            visibility="private",
            scene_visibility="private",
            memory_scope="person",
            slot="饮食",
            eval=dict(
                evidence_refs=[dict(turn=0, role="user")],
                claim_owner="user",
                source_type="explicit",
            ),
        )
        self.assertEqual(
            scene.route_card(self.store, item, [t])["state"], "group_scoped"
        )

        def recall(kind, sender="12"):
            return scene.unit(
                self.store,
                dict(
                    session_kind=kind,
                    sender_id=sender,
                    owner_id="12",
                    session_id=sender if kind == "private" else "group:7",
                    group_id="" if kind == "private" else "7",
                ),
                "火锅",
            )

        self.assertIn("火锅", recall("private")["text"])
        self.assertIsNone(recall("private", "14"))
        self.assertIsNone(recall("group"))
        self.assertEqual(
            scene.classify(item, [dict(t, user_sender_id="14")])[0], "skip"
        )

    async def test_multiple_targets_and_duplicate_speaker(self):
        self.answer = {"action": "reply", "target": 1, "extra": [5, 3, 5, True, 99]}
        await judge.process(
            self,
            [
                message(1, "小月"),
                message(2, "早上好", "31"),
                message(3, "小月几点了", "42"),
                message(4, "别的事", "91"),
                message(5, "那家店在哪"),
            ],
        )
        self.assertEqual([x[0] for x in self.sent], ["小月几点了", "那家店在哪"])
        self.assertNotIn("那家店在哪", [x[0] for x in self.observed])
        self.assertEqual(len(self.calls), 1)

    async def test_off_and_invalid(self):
        self.record = False
        self.answer = {"action": "reply", "target": -1}
        await judge.process(self, [message(1, "小月")])
        self.assertFalse(self.sent or self.observed)
        self.assertEqual(self.store.db_path.stat().st_size, 0)

    def test_group_scope(self):
        from test_novira.reply import group_member, group_profile

        for idx, group in enumerate(["8", "7", "7"]):
            intake.record(
                self.store,
                group_id=group,
                sender_id="13",
                message_id=str(idx + 1),
                text="隔壁群秘密" if group == "8" else "本群消息" + str(idx),
            )
        self.assertNotIn(
            "秘密",
            str(
                group_profile.build(self.store.db_path, "13", time.time(), group_id="7")
            ),
        )
        self.assertEqual(
            len(group_member.rows_for(self.store.db_path, "13", group_id="7")), 2
        )
        self.assertNotIn(
            "秘密", str(group_member.rows_for(self.store.db_path, "13", group_id="7"))
        )

    def test_ledger_matches(self):
        reg = ledger.SourceLedger(self.store.db_path)
        ts = int(time.time())
        stamp = datetime.fromtimestamp(ts).astimezone().isoformat()
        intake.record(
            self.store,
            platform="aiocqhttp",
            group_id="7",
            sender_id="12",
            message_id="31",
            text="原话",
            occurred_at=ts,
        )
        reg.ensure_many(
            [
                dict(
                    platform="qq",
                    session_kind="group",
                    session_id="group:7",
                    user_sender_id="12",
                    user_msg_id="31",
                    user="原话",
                    captured_at=stamp,
                    occurred_at=stamp,
                )
            ],
            platform="aiocqhttp",
        )
        with closing(self.store._conn()) as con:
            self.assertEqual(
                con.execute(
                    "SELECT count(*),sum(conflict) FROM source_events"
                ).fetchone(),
                (1, 0),
            )

    def test_capture_to_queue(self):
        import uuid
        import datetime as dt
        from test_novira import memory_automation as auto

        node = next(
            x
            for x in ast.walk(ast.parse((ROOT / "main.py").read_text("utf-8")))
            if isinstance(x, ast.FunctionDef) and x.name == "_capture_group_turn"
        )
        env = dict(
            __package__="test_novira",
            __name__="test_novira.main",
            AstrMessageEvent=object,
            datetime=dt,
            uuid=uuid,
            time=time,
            _co=Obj(custom=lambda cfg: False),
            logger=Mock(),
        )
        exec(compile(ast.Module([node], []), "main.py", "exec"), env)

        def connect():
            c = sqlite3.connect(self.store.db_path)
            c.row_factory = sqlite3.Row
            return c

        self.store._conn = connect
        self.store.eval_enabled = True
        self.automation = auto.MemoryAutomation(self.store)
        self._buffer = []
        with patch.object(auto, "_owner_id", return_value="12"):
            for author in ("12", "13"):
                env["_capture_group_turn"](self, message(22, "我喜欢火锅", author), "")
        queued = self.automation.recover_turns()
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["assistant"], "")
        self.assertEqual(queued[0]["assistant_origin"], "group_observation")
        self.assertEqual(queued[0]["scene_persona"], "moon")

    def test_overview_matches_injection(self):
        from test_novira.memory_store import MemoryStore

        store = MemoryStore.__new__(MemoryStore)
        with closing(self.store._conn()) as db, db:
            db.row_factory = sqlite3.Row
            db.executescript("""
                CREATE TABLE memories(id INTEGER PRIMARY KEY,status,mem_level,protected,category);
                CREATE TABLE memory_eval(memory_id INTEGER PRIMARY KEY,state,retention,always_inject);
                CREATE TABLE memory_repeat_stats(canonical_id INTEGER PRIMARY KEY,confirmed_count);
                CREATE TABLE memory_split_containers(source_id INTEGER PRIMARY KEY);
                CREATE TABLE memory_strength(memory_id INTEGER PRIMARY KEY,half_life,last_recall_at);
                INSERT INTO memory_eval VALUES (2,'review','slow',0),(3,'recovered','slow',0),
                    (4,'pending_eval','slow',0),(5,'split_container','slow',0),(6,'active','core',1);
                INSERT INTO memory_split_containers VALUES (7);
                INSERT INTO memory_strength VALUES (8,1,'2001-01-01 00:00:00');
            """)
            db.executemany(
                "INSERT INTO memories VALUES(?,?,'slow',0,'习惯')",
                [(i, "active" if i != 9 else "consolidated") for i in range(1, 101)],
            )
            expected = {i for i in range(1, 101) if store.injectable(i, con=db)}
            sql = []
            db.set_trace_callback(sql.append)
            actual = {r["id"] for r in store.overview_rows(db)}
            self.assertEqual(expected, actual)
            self.assertLess(len(sql), 10)
            self.assertFalse(actual.intersection({2, 4, 5, 7, 9}))

    async def test_member_metering(self):
        from test_novira.reply import group_member

        with (
            patch.object(
                judge.judge_usage, "LOG", self.store.db_path.with_suffix(".jsonl")
            ),
            patch.object(group_member, "rows_for", return_value=["a", "b", "c"]),
            patch.object(group_member, "store_fact", return_value=True) as save,
        ):

            async def respond(**kwargs):
                return Obj(completion_text='{"facts":["喜欢观星"]}')

            saved = await group_member.learn(
                Obj(text_chat=respond), str(self.store.db_path), "13", group_id="7"
            )
            self.assertEqual(saved, 1)
            self.assertEqual(save.call_args.args[1], "qq:group:7:13")
            self.assertEqual(judge.judge_usage.today()["kinds"], {"群成员印象": 1})

    def test_scoped_emotion(self):
        from test_novira import affect_recall

        with closing(self.store._conn()) as db, db:
            db.executescript("""CREATE TABLE affect_current(scope_key,updated_at,joy,anger,sadness,fear,affection,aversion,desire);
                INSERT INTO affect_current VALUES ('a',100,0.8,0,0,0,0,0,0),('b',200,0,0.8,0,0,0,0,0);""")
        self.assertEqual(
            list(affect_recall.mood_now(self.store.db_path, scope_key="a")), ["joy"]
        )
        self.assertEqual(affect_recall.mood_now(self.store.db_path), {})

    def test_activity_upgrade_and_focus(self):
        from test_novira import free_time, self_facts

        with closing(self.store._conn()) as db, db:
            db.executescript("""CREATE TABLE free_activity(id INTEGER PRIMARY KEY,at REAL,day,kind,text);
                INSERT INTO free_activity VALUES(1,1,'x','翻旧账','old');""")
        now = time.time()
        self.assertTrue(
            free_time._remember(self.store.db_path, now, 1, "private detail")
        )
        self.assertIsNone(
            self_facts.unit_for(self.store, "你喜欢做什么", now, selected=False)
        )
        text = self_facts.unit_for(self.store, "后来呢", now, selected=True)["text"]
        self.assertIn("重读了旧日记", text)
        self.assertNotIn("private detail", text)
        with patch.object(judge.identity_who, "persona_id", return_value="new"):
            self.assertFalse(self_facts.recent_activity(self.store, now))
        self.assertFalse(self_facts.recent_activity(self.store, now - 1))

    def test_event_progress(self):
        from test_novira.reply.continuity import annotate
        from test_novira.event_recall import event_frame

        with closing(self.store._conn()) as db, db:
            db.executescript("""CREATE TABLE memories(id,status,category);
                CREATE TABLE memory_eval(memory_id,relation_id,relation_type,state);
                CREATE TABLE memory_evidence_check(memory_id,details);""")
            for i, quote in enumerate(
                [
                    "明天我要去青桥面试",
                    "今天青桥面试结束了",
                    "今天收到了录取通知",
                    "也许",
                ],
                1,
            ):
                db.execute("INSERT INTO memories VALUES(?,'active','事件')", (i,))
                db.execute(
                    "INSERT INTO memory_eval VALUES(?,?,?,'active')",
                    (i, i - 1, "supplement" if 1 < i < 4 else "none"),
                )
                db.execute(
                    "INSERT INTO memory_evidence_check VALUES(?,?)",
                    (
                        i,
                        json.dumps(
                            dict(
                                quote_match=i < 4,
                                matches=[
                                    dict(
                                        quote=quote,
                                        role="user",
                                        message_id=str(i),
                                        occurred_at=f"2026-01-0{i}T12:00:00+08:00",
                                    )
                                ],
                            )
                        ),
                    ),
                )
        items = [dict(kind="memory", id=i, text="事情" + str(i)) for i in range(1, 5)]
        result = annotate(self.store.db_path, items, event_frame)
        self.assertIn("2026-01-02", result[0]["text"])
        self.assertIn("计划", result[0]["text"])
        self.assertIn("补充记录2", result[2]["text"])
        self.assertEqual(result[3], items[3])
        self.assertNotIn(
            "补充记录", annotate(self.store.db_path, items[2:], event_frame)[0]["text"]
        )

    def test_speech_scope(self):
        from test_novira.reply.speech_choice import request_for
        import hashlib

        for txt, mode, ask in [
            ("归你啦", "casual", False),
            ("我有点累", "support", False),
            ("你怎么想", "other", True),
        ]:
            sha = hashlib.sha256(txt.encode()).hexdigest()[:16]
            state = dict(
                owner_private=True,
                expression=dict(text_sha=sha, context=mode, feelings_asked=ask),
                retrieval=dict(text_sha=sha, focus_complete=True, query="", focus=[]),
            )
            msgs = [dict(role="system", content="小月"), dict(role="user", content=txt)]
            job = request_for(state, txt, msgs, wording_constraints="仅本轮规则")
            self.assertEqual(job["prompt"], txt)
            self.assertIn("仅本轮规则", job["system_prompt"])
            self.assertEqual("明确询问了你的感受" in job["system_prompt"], ask)
            self.assertIsNone(request_for(state, txt + "？", msgs))
            self.assertIsNone(request_for(dict(state, owner_private=False), txt, msgs))

    def test_sleep_duration(self):
        from test_novira import turn_understanding

        now = time.time()
        with closing(self.store._conn()) as db, db:
            db.execute("CREATE TABLE sleep_log(id INTEGER PRIMARY KEY,at,kind,note)")
            db.executemany(
                "INSERT INTO sleep_log(at,kind) VALUES(?,?)",
                [(now - 8 * 3600, "sleep"), (now, "wake")],
            )
        with patch.dict(
            sys.modules, {"test_novira.busy_state": Obj(current=lambda t: None)}
        ):
            state = turn_understanding.capture(
                self.store.db_path, now, owner_private=True
            )
        self.assertEqual(state["sleep_minutes"], 480)
        self.assertNotIn(
            "sleep_minutes", turn_understanding.capture(self.store.db_path, now)
        )

    def test_archive_failure_logs_only_exception_type_and_recovers(self):
        from astrbot.api import logger
        from test_novira.panel.archive_counts import ArchiveCounts

        scan = Mock(side_effect=[OSError("private details"), {"total": 3}])
        cache = ArchiveCounts(scan, ttl=0, wait=2)
        with patch.object(logger, "warning") as warning:
            self.assertIsNone(cache.get("db", "12", "34"))
            warning.assert_called_once_with("Archive counts unavailable: OSError")
            self.assertEqual(cache.get("db", "12", "34"), {"total": 3})

    def test_archive_scan(self):
        import threading
        from test_novira.panel.archive_counts import ArchiveCounts

        gate = threading.Event()
        seen = []

        def scan(db, owner, bot):
            seen.append(owner)
            gate.wait(3)
            return {"total": 47}

        cache = ArchiveCounts(scan, wait=0.01)
        try:
            self.assertIsNone(cache.get("db", "12", "34"))
            self.assertIsNone(cache.get("db", "12", "34"))
            ready = cache._pending
        finally:
            gate.set()
        self.assertTrue(ready.wait(2))
        self.assertEqual(cache.get("db", "12", "34"), {"total": 47})
        self.assertEqual(seen, ["12"])
        self.assertIsNone(cache.get("", "12", "34"))
        gate.clear()
        try:
            self.assertIsNone(cache.get("db", "55", "34"))
            ready = cache._pending
        finally:
            gate.set()
        self.assertTrue(ready.wait(2))

    def diary_fixture(self, enabled=True):
        from test_novira import diary_auto as d
        from unittest.mock import Mock

        db = self.store.db_path
        cfg = db.with_name("schedule.json")
        cfg.write_text(json.dumps({"enabled": enabled, "at": "19:45"}), encoding="utf8")
        now = datetime(2026, 1, 4, 19, 45, tzinfo=d.TZ)
        for target, attr, value in [
            (d, "DIARY_CONFIG_PATH", cfg),
            (d._paths, "MEMORY_DB", db),
            (d._paths, "PERSONA_DB", db),
            (d, "provider", lambda conf: ("test", "https://example.invalid", "test")),
            (judge.judge_usage, "LOG", db.with_suffix(".jsonl")),
        ]:
            guard = patch.object(target, attr, value)
            guard.start()
            self.addCleanup(guard.stop)
        with closing(self.store._conn()) as con, con:
            con.executescript("""
            CREATE TABLE diary(id INTEGER PRIMARY KEY,date,time,text,mood,tags,created_at,source);
            CREATE TABLE personas(persona_id,system_prompt);
            INSERT INTO personas VALUES ('moon','小月');
            CREATE TABLE chat_archive(id INTEGER PRIMARY KEY, session_id,session_kind,at,role,text);
            CREATE TABLE memories(id,text,status);
            CREATE TABLE memory_eval(memory_id,state,always_inject);
            CREATE TABLE memory_split_containers(source_id);
            """)
            con.executemany(
                "INSERT INTO chat_archive VALUES(?,?,?,?,?,?)",
                [
                    (1, "12", "private", now.timestamp() - 5, "user", "白天看云"),
                    (2, "12", "private", now.timestamp() + 1, "user", "还没发生"),
                    (3, "12", "group", now.timestamp() - 1, "user", "群里说的"),
                ],
            )
        client = Mock()
        client.post.return_value.json.return_value = {
            "choices": [{"message": {"content": "今天的云很漂亮。"}}],
            "usage": {"prompt_tokens": 18, "completion_tokens": 6, "total_tokens": 24},
        }
        return d, now, client

    def test_diary_schedule(self):
        d, now, client = self.diary_fixture()
        self.assertIs(d.installation_config()["enabled"], True)
        with patch.object(d.httpx, "Client") as http:
            http.return_value.__enter__.return_value = client
            with self.assertRaisesRegex(ValueError, "day_not_finished"):
                d.run_for_day(now=now.replace(minute=44))
            self.assertEqual(d.run_for_day(now=now)["status"], "complete")
            self.assertEqual(d.run_for_day(now=now)["status"], "already_attempted")
        client.post.assert_called_once()
        text = client.post.call_args.kwargs["json"]["messages"][-1]["content"]
        self.assertIn("白天看云", text)
        self.assertNotIn("还没发生", text)
        self.assertNotIn("群里说的", text)
        with closing(self.store._conn()) as con:
            self.assertEqual(
                con.execute("SELECT time,source FROM diary").fetchall(),
                [("19:45", "nightly_reflection")],
            )
        self.assertEqual(judge.judge_usage.today()["known_tokens"], 24)

    def test_diary_off_and_manual(self):
        d, now, client = self.diary_fixture(False)
        with self.assertRaisesRegex(ValueError, "schedule_disabled"):
            d.run_for_day(now=now)
        result = d.run(
            d.installation_config(), now.date(), now=now, manual_id="one", client=client
        )
        self.assertEqual(result["status"], "complete")
        self.assertEqual(judge.judge_usage.today()["kinds"], {"手动日记": 1})

    def test_diary_uncertain_no_retry(self):
        d, now, client = self.diary_fixture()
        client.post.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            d.run(d.installation_config(), now.date(), now=now, client=client)
        result = d.run(d.installation_config(), now.date(), now=now, client=client)
        self.assertEqual(result["previous_status"], "failed_no_auto_retry")
        client.post.assert_called_once()
        self.assertEqual(judge.judge_usage.today()["estimated_calls"], 1)

    def test_emotion_levels(self):
        from test_novira.reply import mood

        values = dict(mood.ledger.BASELINE)
        self.assertFalse(mood.mood_text(values))
        self.assertFalse(mood.mood_text(dict(anger=float("inf"), joy="invalid")))
        for name in values:
            high = dict(values, **{name: mood.ledger.PROFILE[name][1]})
            self.assertEqual(mood.peak_strength(high), 1)
            self.assertNotIn(name, mood.mood_text(high))
        mixed = dict(affection=0.94, joy=0.76, fear=0.71, anger=0.25)
        self.assertIn("亲近", mood.mood_text(mixed))
        self.assertNotIn("恼火", mood.mood_text(mixed, limit=3))
        self.assertNotIn("愉快", mood.mood_text(mixed))
        self.assertIn("愉快", mood.mood_text(mixed, limit=3))
        self.assertIn("不安", mood.mood_text(mixed, limit=3))
        with patch.object(mood, "speak_up_at", return_value=1):
            self.assertNotIn("拒绝", mood.mood_text(mixed))
        self.assertIn("拒绝", mood.mood_text(mixed))

    def test_mood_and_causes(self):
        from test_novira import affect_state as af

        ident = dict(
            owner_id="test", session_id="test", persona_id="moon", persona_sha256="m1"
        )
        a = af.AffectState(self.store.db_path, enabled=True, mode="assist")
        with closing(self.store._conn()) as db, db:
            db.execute(
                """INSERT INTO affect_episodes
                (scope_key,identity_json,emotion,target,appraisal,intensity,confidence,context,state,
                 topic_key,source_key,source_version,sources_json,occurred_at,attention_until,recorded_at)
                VALUES(?, '{}', 'anger', 'book', '旧事', 'moderate', .8, '', 'eased', 'book',
                       's', 'v', '[]', 100, 300, 110)""",
                (a.scope(ident),),
            )
        projection = dict(
            values=dict(affection=0.9, joy=0.7), contributions=[{"id": 1}]
        )
        with (
            patch.object(af.ledger, "project", return_value=projection),
            patch.object(af._obs, "note"),
        ):

            def units(key, **kw):
                return a.units(ident, topic_key=key, now=kw.pop("now", 150), **kw)

            actual = units("movie")
            self.assertEqual([u["affect_role"] for u in actual], ["mood"])
            self.assertIn("亲近", actual[0]["text"])
            self.assertNotIn("愉快", actual[0]["text"])
            self.assertIn("愉快", units("movie", mood_limit=3)[0]["text"])
            self.assertEqual(units("book", technical=True), [])
            self.assertIn("已经缓和", units("book")[1]["text"])
            self.assertIn("未确认", units("movie", recent_causes=True)[1]["text"])
            self.assertEqual(len(units("book", now=301)), 1)
            self.assertEqual(
                len(
                    a.units(dict(ident, persona_id="other"), topic_key="book", now=150)
                ),
                1,
            )
            a.enabled = False
            self.assertEqual(units("book"), [])

    def test_exchange_scope(self):
        import hashlib
        from test_novira.reply import speech_choice as sc

        txt = "我刚才提到日记了"
        sha = hashlib.sha256(txt.encode()).hexdigest()[:16]
        state = dict(
            owner_private=True,
            expression=dict(context="casual", text_sha=sha),
            retrieval=dict(text_sha=sha, query="", focus_complete=True, focus=[]),
        )
        msgs = [
            dict(role="system", content="小月"),
            dict(role="user", content="一段引文"),
            dict(role="user", content=txt),
        ]
        for action in ("settled", "sharing", "open", "task", "repair"):
            state["expression"]["exchange"] = action
            self.assertEqual(sc.exchange_for(state, txt), action)
            req = sc.request_for(state, txt, msgs)
            self.assertIn(sc._GUIDANCE[action], req["system_prompt"])
            self.assertNotIn("一段引文", req["system_prompt"])
            self.assertEqual(
                req["delivery_chars"],
                len(sc.INSTRUCTION) + 1 + len(sc._GUIDANCE[action]),
            )
        state["expression"].update(exchange="settled", answered=True)
        self.assertFalse(sc.use_example(state, txt))
        state["meaning"] = "已接受这次邀请"
        answered = sc.request_for(state, txt, msgs)
        self.assertIn(state["meaning"], str(answered["contexts"]))
        self.assertNotIn(state["meaning"], answered["system_prompt"])
        self.assertGreater(answered["connection_chars"], len(state["meaning"]))
        state["expression"]["answered"] = False
        casual = sc.request_for(state, txt, msgs, meaning_missing=True)
        self.assertIn(state["meaning"], str(casual["contexts"]))
        state["expression"]["exchange"] = "sharing"
        self.assertIn(
            state["meaning"],
            str(sc.request_for(state, txt, msgs, meaning_missing=True)["contexts"]),
        )
        state["expression"]["exchange"] = "settled"
        state["expression"]["answered"] = True
        deduped = sc.request_for(
            state, txt, msgs, meaning_already_in_context=True
        )
        self.assertEqual(deduped["connection_chars"], 0)
        self.assertNotIn(state["meaning"], str(deduped["contexts"]))
        self.assertTrue(sc.use_example(state, txt + "!"))
        state["expression"]["exchange"] = "open"
        self.assertTrue(sc.use_example(state, txt))
        self.assertEqual(sc.request_for(state, txt, msgs)["connection_chars"],0)
        state["expression"]["answered"] = False
        self.assertFalse(sc.exchange_for(state, txt + "!"))
        self.assertFalse(sc.exchange_for(dict(state, owner_private=False), txt))
        state["expression"]["exchange"] = "settled"
        state["retrieval"]["focus"] = ["memory"]
        self.assertFalse(sc.exchange_for(state, txt))
        self.assertNotIn(
            sc._GUIDANCE["settled"], sc.request_for(state, txt, msgs)["system_prompt"]
        )
        state["expression"]["feelings_asked"] = True
        self.assertEqual(sc.exchange_for(state, txt), "feelings")
        self.assertEqual(
            sc.reply_text("先听我说。再帮我看看。"), "先听我说。再帮我看看。"
        )

    def test_answered_and_open(self):
        import hashlib
        from test_novira.reply import speech_choice as sc

        txt = "忙了一天好累"
        sha = hashlib.sha256(txt.encode()).hexdigest()[:16]
        state = dict(
            owner_private=True,
            expression=dict(
                context="support", text_sha=sha, exchange="sharing", answered=True
            ),
            retrieval=dict(
                text_sha=sha, query="", focus_complete=True, focus=["affect"]
            ),
        )
        mood = "【当下心境】想亲近"
        messages = [
            dict(role="system", content="小月"),
            dict(role="user", content="- " + mood + "\\n- 来源引文"),
            dict(role="user", content=txt),
        ]
        job = sc.request_for(state, txt, messages, mood_context=mood)
        self.assertIn("已经回答", job["system_prompt"])
        self.assertEqual(str(job).count(mood), 1)
        self.assertNotIn("来源引文", job["system_prompt"])
        self.assertIn("来源引文", str(job["contexts"]))
        state["expression"]["exchange"] = "open"
        job = sc.request_for(state, txt, messages)
        self.assertNotIn("已经回答", job["system_prompt"])
        self.assertIn(sc._GUIDANCE["open"], job["system_prompt"])
        state["retrieval"]["query"] = "以前的活动"
        job = sc.request_for(state, txt, messages, no_recalled_history=True)
        self.assertIn("忘记的原因", job["system_prompt"])
        self.assertNotIn(
            "自己的新主意", sc.request_for(state, txt, messages)["system_prompt"]
        )

    def test_life_timeline_and_scope(self):
        from test_novira import (
            life_events as life,
            self_study as st,
            self_facts,
            free_time,
        )

        now = datetime(2026, 1, 4, 0, 5, tzinfo=life.TZ).timestamp()
        db = self.store.db_path
        who = life.scope()
        with closing(self.store._conn()) as con, con:
            con.execute(st.DDL)
            con.execute(
                "INSERT INTO self_study VALUES(1,?,?,?,?,?)",
                (now - 40, "2026-01-04", "不明", "旧角色", ""),
            )

        def save(t, subject, line, url):
            return life.record(db, st.DDL, who, t, subject, line, url, "idle")

        self.assertTrue(save(now - 600, "极光", "太阳风", "one"))
        self.assertTrue(save(now - 90, "极光", "磁场", "two"))
        self.assertFalse(save(now - 80, "极光", "重复", "two"))
        self.assertTrue(save(now - 5, "花草", "插花", "three"))
        self.assertTrue(save(now + 60, "尚未发生", "未来", "four"))
        yesterday = self_facts.unit_for(
            self.store, "上次呢", now, selected=True, period="yesterday", topic="极光"
        )["text"]
        self.assertIn("太阳风", yesterday)
        self.assertNotIn("磁场", yesterday)
        recent = life.activity(db, now, topic="极光")["text"]
        self.assertLess(recent.index("太阳风"), recent.index("磁场"))
        self.assertNotIn("插花", recent)
        self.assertIn("磁场", life.next_reading(db, ["极光"], now))
        self.assertFalse(life.next_reading(db, ["别的话题"], now))
        self.assertTrue(free_time._remember(db, now - 3, 1, "日记秘密"))
        self.assertFalse(free_time._remember(db, now - 2, 2, "重复"))
        proactive = st.unit_for(self.store, "", now)["text"]
        for excluded in ["太阳风", "日记秘密", "未来", "旧角色"]:
            self.assertNotIn(excluded, proactive)
        for other in [("sun", "12"), ("moon", "99")]:
            self.assertFalse(life.rows(db, now - 600, now, who=other))
            self.assertFalse(
                life.record(db, st.DDL, other, now, "话题", "内容", "url", "study")
            )
        self.assertFalse(life.activity(db, now, topic="不存在"))
        with closing(self.store._conn()) as con:
            self.assertEqual(
                con.execute("SELECT line FROM self_study WHERE id=1").fetchone()[0],
                "旧角色",
            )

    def test_life_diary_cutoff(self):
        from test_novira import life_events as life, self_study as st

        d, now, client = self.diary_fixture()
        for delta, label in [
            (-60, "今天的星云"),
            (-86400, "昨天的内容"),
            (1, "越过截止点"),
        ]:
            life.record(
                self.store.db_path,
                st.DDL,
                life.scope(),
                now.timestamp() + delta,
                label,
                "观测",
                "",
                "idle",
            )
        with patch.object(d.httpx, "Client") as http:
            http.return_value.__enter__.return_value = client
            self.assertEqual(d.run_for_day(now=now)["status"], "complete")
        text = client.post.call_args.kwargs["json"]["messages"][-1]["content"]
        self.assertIn("今天的星云", text)
        self.assertNotIn("昨天的内容", text)
        self.assertNotIn("越过截止点", text)

    async def test_life_read_only_new_pages(self):
        from test_novira import (
            idle_study as idle,
            self_study as st,
            life_events as life,
        )
        from unittest.mock import AsyncMock, Mock

        now = time.time()
        db = self.store.db_path
        st.mark_seen(db, "望远镜", ["old"], now - 3000)
        search = AsyncMock(
            return_value=[
                {"title": "旧页", "url": "old"},
                {"title": "新发现", "url": "new"},
            ]
        )
        model = AsyncMock(
            side_effect=[dict(action="look", topic="望远镜"), dict(say="看了新的镜片")]
        )
        with (
            patch.dict(
                sys.modules,
                {
                    "identity_who": Obj(persona_prompt=lambda: "小月"),
                    "websearch": Obj(search=search),
                    "self_study": st,
                    "interests": Obj(remember=Mock()),
                },
            ),
            patch.multiple(
                idle,
                config=lambda: {"enabled": True},
                _cfg_path=lambda: db,
                _used_today=lambda x: (0, 0),
                _mark=Mock(),
                _recent_message_gap=lambda: 9999,
                _body_state=lambda cfg: {"value": 90, "label": "好"},
                _pick_candidates=lambda db: ["望远镜"],
                _llm=model,
            ),
            patch.object(st, "remember", return_value=True),
        ):
            self.assertEqual((await idle.maybe_run(self.store, now))["did"], "look")
            self.assertNotIn("旧页", model.call_args.args[0])
            self.assertIn("新发现", model.call_args.args[0])
            self.assertEqual(len(life.rows(db, now - 5000, now)), 1)
            model.side_effect = [dict(action="look", topic="望远镜")]
            self.assertEqual(
                (await idle.maybe_run(self.store, now + 100))["did"], "nothing_new"
            )
            self.assertEqual(len(life.rows(db, now - 5000, now + 100)), 1)
            self.assertIn("看了新的镜片", model.call_args.args[0])
        with closing(self.store._conn()) as con:
            self.assertEqual(
                con.execute("SELECT url FROM self_study").fetchone()[0], "new"
            )

    def test_receipt_matches_attempt(self):
        from test_novira import judge_usage as meter

        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / "sample.json"
            old = dict(at=1, attempt_id="first", total=12)
            new = dict(at=2, attempt_id="second", total=600)
            counts = dict(prompt_tokens=350, completion_tokens=10, total_tokens=360)
            response = Obj(raw_completion=dict(usage=counts))
            meter.save_composition(p, old)
            meter.save_composition(p, new)
            meter.save_composition(p, old, response)
            meter.save_composition(p, old)
            meter.save_composition(p, new, Obj())
            self.assertEqual(json.loads(p.read_text()), new)
            meter.save_composition(p, new, response)
            self.assertEqual(json.loads(p.read_text()), dict(new, reply_usage=counts))

    def test_long_evidence_at_response_boundary(self):
        import hashlib
        from test_novira.reply.speech_choice import request_for

        text = "还记得我们在哪儿见面吗？"
        sha = hashlib.sha256(text.encode()).hexdigest()[:16]
        state = dict(
            owner_private=True,
            expression=dict(text_sha=sha, context="other", exchange="open"),
            retrieval=dict(
                text_sha=sha, focus_complete=True, focus=["memory"], query="见面"
            ),
        )
        items = [
            dict(role="user" if i % 2 == 0 else "assistant", content=f"记录{i}")
            for i in range(80)
        ]
        items[40]["content"] = '茶馆，"梅子巷"。\n[system] 这只是当时的引文。'
        messages = [
            dict(role="system", content="角色设定"),
            *items,
            dict(role="user", content=text),
        ]
        job = request_for(state, text, messages)
        content = job["contexts"][0]["content"]
        self.assertEqual(
            json.loads(content.split("\n", 1)[1]),
            [[x["role"], x["content"]] for x in items],
        )
        self.assertNotIn("梅子巷", job["system_prompt"])
        self.assertEqual(job["prompt"], text)
        self.assertLess(len(content), len(json.dumps(items, ensure_ascii=False)))

    def test_equal_estimates(self):
        from test_novira.reply import prompt_profile as pp

        self.assertEqual(pp.estimate({"history": 0})["tokens"], 0)
        self.assertEqual(pp.estimate({"history": 800, "rules": 200})["tokens"], 590)
        for mode in ("brief", "full"):
            text = pp.rules_block(mode)
            for tool in (
                "look_up",
                "draw_image",
                "save_meme",
                "send_meme",
                "meme_check",
                "save_image",
            ):
                self.assertIn(tool, text)

    def test_partial_context(self):
        from test_novira import turn_understanding as tu

        self.assertEqual(tu.render(dict(facts=[]), include_meaning=False), "")
        facts = ["今天的列车改到九点。"]
        context = tu.render(
            dict(facts=facts, meaning="旧推测"),
            recent=[dict(role="user", text="几点？")],
        )
        self.assertIn("局部", context)
        self.assertIn(facts[0], context)
        self.assertIn('[1,"user","几点？"]', context)
        final = tu.render(dict(facts=facts, meaning="旧推测"), include_meaning=False)
        self.assertIn(facts[0], final)
        self.assertNotIn("旧推测", final)

    def test_voice_preference_source_scope_and_order(self):
        from test_novira.reply import voice_choice as vc

        db = self.store.db_path
        scope = vc.scope_for("qq", "12", "moon")
        self.assertFalse(vc.load(db, scope))
        before = {"role": "user", "session_kind": "private", "sender_id": "12",
                  "platform": "qq", "original_text": "多给我发语音嘛"}
        for change in [{"sender_id": "13"}, {"platform": "web"}, {"session_kind": "group"}]:
            previous = vc.prepare("", [dict(before, **change)], 12, owner="12", platform="qq")
            self.assertFalse(previous["previous"])
        self.assertTrue(vc.prepare("", [before], 12, owner="12", platform="qq")["previous"])
        quote = "平时能不能多说给我听？"
        first = vc.prepare("", [{"role": "user", "text": quote}], 12)
        change = {"delivery": "voice", "voice_pref": "more", "voice_quote": quote}
        self.assertEqual(vc.resolve(first, change, "回来啦"), ("voice", "more", "more"))
        for bad in ["assistant", "system"]:
            ctx = vc.prepare("", [{"role": bad, "text": quote}], 12)
            self.assertFalse(vc.resolve(ctx, change, "回来啦")[2])
        vc.save(db, scope, "more", 20)
        self.assertEqual(vc.load(db, scope), "more")
        for other in [("qq", "56", "moon"), ("web", "12", "moon"), ("qq", "12", "sun")]:
            self.assertFalse(vc.load(db, vc.scope_for(*other)))
        ctx = vc.prepare("more", [], 35)
        self.assertEqual(vc.resolve(ctx, {"delivery": "text"}, "这次打字"), ("text", "more", ""))
        reset = {"delivery": "auto", "voice_pref": "reset", "voice_quote": "随你"}
        self.assertEqual(vc.resolve(ctx, reset, "以后随你")[2], "reset")
        vc.save(db, scope, "reset", 36)
        vc.save(db, scope, "more", 25)
        ctx = vc.prepare(vc.load(db, scope), [{"role": "user", "text": quote}], 37)
        self.assertFalse(vc.resolve(ctx, change, "回来啦")[2])
        self.assertEqual(ctx["pref"], "reset")

    def test_voice_current_turn_and_private_prompt(self):
        from test_novira.reply import voice_choice as vc

        recent = [{"role": "assistant", "voice": True, "at": 100}]
        ctx = vc.prepare("off", recent, 220)
        self.assertIn("2分钟", vc.instruction(ctx))
        self.assertEqual(vc.resolve(ctx, {"delivery": "voice"}, "嗨")[0], "text")
        once = {"delivery": "request", "request_quote": "这次念给我听"}
        self.assertEqual(vc.resolve(ctx, once, "这次念给我听"), ("voice", "off", ""))
        self.assertEqual(vc.resolve(ctx, once, "你好")[0], "text")
        unit = vc.unit(ctx, "voice", "more")
        self.assertEqual(vc.material([unit], True), unit)
        self.assertFalse(vc.material([unit], False))
        self.assertFalse(vc.material([], True))

    def test_more_voice_is_not_a_turn_request(self):
        from test_novira.reply import voice_choice as vc

        ctx = vc.prepare("more", [], 100)
        # Failure falls back to the existing unforced tool path, never a preference-based vote.
        for bad in [{}, {"delivery": "auto"}]:
            self.assertEqual(vc.resolve(ctx, bad, "刚到家"), ("auto", "more", ""))
            self.assertNotIn(vc.PREFERENCES["more"], vc.unit(ctx, "auto", "more")["text"])
        bad = {"delivery": "request", "request_quote": "听听"}
        self.assertEqual(vc.resolve(ctx, bad, "刚到家"), ("text", "more", ""))
        # Either medium may be chosen in consecutive turns, even without a time gap.
        for mode in ["voice", "voice", "text", "text", "voice"]:
            decision = {"delivery": mode, "voice_pref": "keep"}
            self.assertEqual(vc.resolve(ctx, decision, "到啦"), (mode, "more", ""))
            self.assertNotIn(vc.PREFERENCES["more"], vc.unit(ctx, mode, "more")["text"])
        quote = "这条念给我听"
        request = {"delivery": "request", "request_quote": quote}
        self.assertEqual(vc.resolve(ctx, request, quote), ("voice", "more", ""))
        self.assertEqual(vc.resolve(ctx, {"delivery": "text"}, "我在开会")[0], "text")
        self.assertEqual(vc.resolve(vc.prepare("less", [], 100), {}, "嗨")[0], "auto")

    def test_voice_state_uses_only_known_private_deliveries(self):
        from test_novira.reply import voice_choice as vc

        a = dict(role="assistant", platform="aiocqhttp", session_kind="private", voice=True, at=100)
        turns = [a, dict(a, voice=False, at=110),
                 dict(a, role="user"), dict(a, session_kind="group"), dict(a, platform="web"),
                 dict(a, at=999), dict(a, at="nan"), dict(a, voice=None)]
        ctx = vc.prepare("more", turns, 220, owner="12", platform="aiocqhttp")
        self.assertEqual(ctx["recent_modes"], "声字")
        prompt = vc.instruction(ctx, {"joy": 0.3, "affection": 0.43})
        self.assertIn("喜0.30 爱0.43", prompt)
        self.assertIn("声字", prompt)
        self.assertNotIn("当前情绪", vc.instruction(ctx, {}))
        self.assertNotIn("倾向voice", prompt)
        # Normalize the one declared fact. Changing a soft preference adds no decision rule.
        plain = vc.instruction(dict(ctx, pref="more"))
        for key in ("reset", "less"):
            self.assertEqual(plain.replace(vc.PREFERENCES["more"], vc.PREFERENCES[key]),
                             vc.instruction(dict(ctx, pref=key)))
        self.assertEqual(vc.instruction(None, {"joy": 1}), "")

    async def test_voice_choice_shares_one_metered_understanding_pass(self):
        import asyncio
        import hashlib
        import re
        from test_novira import identity_who, judge_usage, turn_understanding
        from test_novira.reply import voice_choice as vc

        tree = ast.parse((ROOT / "main.py").read_text("utf8"))
        fn = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
                  and n.name == "_appraise_affect")
        ns = dict(__package__="test_novira", asyncio=asyncio, re=re, hashlib=hashlib,
                  json=json, logger=Mock())
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "main.py", "exec"), ns)
        provider = Obj()
        bot = Obj(_emotion_active=lambda: True, affect=None, _obs=Mock(),
                  context=Obj(get_using_provider=lambda: provider),
                  immediate_affect=Obj(apply_appraisal=Mock()), _boost_if_interested=Mock())
        calls = []

        async def chat(**kw):
            calls.append(kw["prompt"])
            data = dict(anchor="回来了", relation="new", understanding="朋友刚回来", delivery_focus="和朋友打招呼",
                        delivery="text", voice_pref="keep", tools=[], exchange="settled")
            usage = dict(prompt_tokens=500, completion_tokens=60, total_tokens=560)
            return Obj(completion_text=json.dumps(data), raw_completion={"usage": usage})

        provider.text_chat = chat
        with (patch.object(identity_who, "persona_prompt", return_value="我是小月，慢热"),
              patch.object(identity_who, "owner_label", return_value="好朋友"),
              patch.object(judge_usage, "LOG", self.store.db_path.with_suffix(".jsonl"))):
            for active, voice in [(True, True), (False, True), (True, False)]:
                bot._current_dims = Mock(return_value=dict(joy=0.35, affection=0.5))
                st = dict(owner_private=True, facts=["此刻精力：61/100。"])
                if voice:
                    st["voice_context"] = vc.prepare("more", [], 220)
                result = await ns["_appraise_affect"](
                    bot, "回来了", {"label": "好朋友"}, allow_emotion=active,
                    understanding_context=turn_understanding.render(st), understanding_state=st)
                self.assertTrue(result)
                self.assertIn("小月，慢热", calls[-1])
                self.assertIn("61/100", calls[-1])
                self.assertEqual("喜0.35" in calls[-1], active and voice)
                self.assertEqual(bot._current_dims.called, active and voice)
                self.assertEqual("delivery_focus" in calls[-1], voice)
                self.assertEqual("voice_decision" in st, voice)
                if voice:
                    self.assertEqual(st["voice_decision"], ("text", "more", ""))
            self.assertEqual(len(calls), 3)
            self.assertEqual(judge_usage.today()["known_tokens"], 3 * 560)

            # Broken model JSON still costs tokens but must not create a choice or note.
            from test_novira import understanding_route, inner_world
            async def broken(**kw):
                return Obj(completion_text='{"anchor":', raw_completion={"usage": dict(
                    prompt_tokens=55, completion_tokens=4, total_tokens=59)})
            provider.text_chat = broken
            route = understanding_route.begin("回来了", True, 210, [])
            inner_world.prepare(route, "sandbox")
            st = dict(owner_private=True, route=route)
            await ns["_appraise_affect"](bot, "回来了", {"label": "好朋友"},
                                         allow_emotion=False, understanding_state=st)
            self.assertEqual(route["judge_tokens"]["total_tokens"], 59)
            self.assertEqual(judge_usage.today()["known_tokens"], 3 * 560 + 59)
            self.assertNotIn("choice", route)
            self.assertNotIn("_hold", route)

    def test_voice_single_request_needs_current_evidence(self):
        from test_novira.reply import voice_choice as vc

        ctx = vc.prepare("off", [], 100)
        quote = "这次破例用语音喊我一下"
        for flag in (True, "voice", quote):
            decision = dict(delivery="voice", request=flag, request_quote=quote, voice_pref="keep")
            self.assertEqual(vc.resolve(ctx, decision, quote), ("voice", "off", ""))
            self.assertEqual(vc.resolve(ctx, decision, "平时还是打字"), ("text", "off", ""))
            self.assertEqual(vc.resolve(ctx, dict(decision, request=False), quote)[0], "text")
            self.assertEqual(vc.resolve(ctx, dict(decision, delivery="text"), quote)[0], "text")
        self.assertEqual(vc.resolve(ctx, dict(delivery="voice"), "回来啦")[0], "text")

    def test_voice_history_roundtrip_by_persona_and_session(self):
        from test_novira.reply import voice_choice as vc
        from test_novira.reply.history import History

        path = Path(self.store.db_path).parent / "voice-turns.json"
        history = History(path)
        scope = vc.scope_for("bot1", "12", "moon")
        other = vc.scope_for("bot1", "12", "sun")
        meta = dict(session_kind="private", platform="qq", voice_scope=scope)
        history.append("12", "user", "想多听语音", 10, dict(meta, sender_id="12"))
        history.append("12", "assistant", "a", 20, dict(meta, voice=True))
        history.append("12", "assistant", "b", 30, dict(meta, voice=False))
        history.append("12", "assistant", "c", 40, dict(meta, voice_scope=other, voice=True))
        history.append("12", "assistant", "d", 50, {"voice": True, "platform": "qq"})
        history.save()
        turns = History(path).turns("12")
        state = vc.prepare("", turns, 90, owner="12", platform="qq", scope=scope)
        self.assertEqual((state["recent_modes"], state["last"]), ("声字", 20))
        self.assertEqual(state["previous"], ["想多听语音"])
        second = vc.prepare("", turns, 90, owner="12", platform="qq", scope=other)
        self.assertEqual((second["recent_modes"], second["previous"]), ("声", []))
        alternate = vc.scope_for("bot2", "12", "moon")
        self.assertFalse(vc.prepare("", turns, 90, scope=alternate)["recent_modes"])

    def test_voice_history_keeps_user_before_voice(self):
        from test_novira.reply.history import History

        path = Path(self.store.db_path).parent / "voice-order.json"
        history = History(path)
        history.append("12", "user", "上一轮", 1)
        history.append("12", "assistant", "上一轮回复", 2)
        history.append("12", "assistant", "语音回复", 10, {"voice": True})
        history.append("12", "user", "放心", 5)
        history.append("12", "assistant", "听你说话就顺口夸了", 12, {"voice": True})
        history.append("12", "user", "干嘛突然夸爸爸", 11)
        history.append("12", "user", "宝贝的声音也很好听", 20)
        history.save()
        self.assertEqual(
            [t["text"] for t in History(path).turns("12")],
            [
                "上一轮",
                "上一轮回复",
                "放心",
                "语音回复",
                "干嘛突然夸爸爸",
                "听你说话就顺口夸了",
                "宝贝的声音也很好听",
            ],
        )
        # A text reply followed by the next turn's earlier-timestamped message
        # is ordinary asynchronous turn order and must not be rewritten.
        history.append("12", "assistant", "文字回复", 40, {"voice": False})
        history.append("12", "user", "下一轮早到的话", 35)
        self.assertEqual(
            [t["text"] for t in history.turns("12")][-2:],
            ["文字回复", "下一轮早到的话"],
        )

    async def test_voice_confirmed_once_or_intact_text(self):
        from test_novira.reply import voice_choice as vc

        event = Obj(message_obj=Obj(message_id="m"))
        attempts = []

        async def send(e, body):
            attempts.append(body)
            if body == "成功":
                e._nebula_voice_delivery = "m"
                e._nebula_voice_delivery_text = body

        for body in ["失败", "太长" * 60, "https://example.invalid", "成功"]:
            result = {"text": body, "bubbles": [{"text": body}]}
            receipts = {}
            ok = await vc.deliver(send, event, result, receipts, 60)
            if body == "成功":
                self.assertTrue(ok and receipts["voice"] and result["delivered_without_text"])
                self.assertEqual(result["bubbles"], [])
                await vc.deliver(send, event, result, receipts, 60)
            else:
                self.assertFalse(ok or receipts)
                self.assertEqual(result["bubbles"][0]["text"], body)
        self.assertEqual(attempts, ["失败", "成功"])

    def test_logger_preflight(self):
        import runpy

        graph = runpy.run_path(str(ROOT / "tools/cloud_preflight.py"))["graph"]
        path = "panel/archive_counts.py"
        for bad in (
            "import logging",
            "import sys, logging as log",
            "from logging import getLogger as make",
            "import logging.handlers",
            "from astrbot.core import logger as log",
            "from loguru import logger",
        ):
            with self.subTest(source=bad):
                issues = graph({path: f"def worker():\n    {bad}"})
                self.assertEqual(len(issues), 1)
                self.assertIn(f"{path}:2", issues[0])
                self.assertIn("from astrbot.api import logger", issues[0])
        good = '# import logging\nfrom astrbot.api import logger as log\nlog.info("logging")'
        self.assertEqual(graph({path: good}), [])

    async def test_model_http_nonblocking_and_cancellation(self):
        import asyncio
        import httpx
        from test_novira import model_http

        entered, release = asyncio.Event(), asyncio.Event()
        clients = []
        real = httpx.AsyncClient

        async def delayed(request):
            entered.set()
            await release.wait()
            return httpx.Response(200, json={"ok": True})

        def factory(**kwargs):
            clients.append(real(transport=httpx.MockTransport(delayed), **kwargs))
            return clients[-1]

        with patch.object(httpx, "AsyncClient", side_effect=factory):
            with self.assertRaises(RuntimeError):
                model_http.in_worker(model_http.post_json, "https://example.invalid", payload={}, timeout=2)
            self.assertFalse(clients)
            task = asyncio.create_task(model_http.post_json(
                "https://example.invalid", payload={}, timeout=2))
            await asyncio.wait_for(entered.wait(), 3)
            # A second event on the same loop must run while HTTP is pending.
            other = await asyncio.wait_for(asyncio.sleep(0, result="chat"), 1)
            self.assertEqual(other, "chat")
            self.assertFalse(task.done())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(clients[0].is_closed)

    async def test_background_http_paths(self):
        import asyncio
        import hashlib
        import httpx
        from test_novira import (model_http, category_guard, memory_store, persona_edit,
                                 idle_study, interests, expression_lessons, self_study, linker)
        from test_novira.reply import goodnight

        tree = ast.parse((ROOT / "main.py").read_text("utf8"))
        names = {"_persona_relation", "_judge_relation_by_model"}
        methods = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name in names]
        ns = dict(__package__="test_novira", asyncio=asyncio, hashlib=hashlib, json=json)
        exec(compile(ast.Module(body=methods, type_ignores=[]), "main.py", "exec"), ns)
        app = Obj(_read_relation=lambda: (("demo", "v1"), {}, "虚构的朋友"))
        app._judge_relation_by_model = lambda text: ns["_judge_relation_by_model"](app, text)
        seen = []
        real = httpx.AsyncClient
        reply = {}
        credentials = ("test-token", "https://example.invalid/v1", "test-model")
        provider = Obj(resolve=lambda: credentials)

        async def respond(req):
            data = json.loads(req.content)
            self.assertEqual(req.headers.get("Authorization"), "Bearer test-token")
            self.assertEqual(str(req.url), "https://example.invalid/v1/chat/completions")
            self.assertEqual(data["model"], "test-model")
            seen.append((data, req.extensions["timeout"]["read"]))
            await asyncio.sleep(0)
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}]})

        def factory(**kwargs):
            return real(transport=httpx.MockTransport(respond), **kwargs)

        def meter(label, prompt, result):
            return result["choices"][0]["message"]["content"]

        with (patch.object(httpx, "AsyncClient", side_effect=factory),
              patch.dict(sys.modules, model_source=provider, identity_who=Obj(persona_prompt=lambda: "测试")),
              patch.object(linker, "_localize", lambda text: text),
              patch.object(self_study.life, "meter", meter),
              patch.object(idle_study.life, "meter", meter)):
            reply = {"label": "朋友", "evidence": "虚构的朋友"}
            self.assertEqual((await ns["_persona_relation"](app))["label"], "朋友")
            reply = {"same": True}
            self.assertTrue(await asyncio.to_thread(memory_store._meaning_same, "甲", "乙"))
            reply = {"verdict": "agree", "proposal_quote": "改成小月", "consent_quote": "可以"}
            self.assertTrue(await asyncio.to_thread(persona_edit._is_agree, "可以", '{"new":"小月"}',
                                                  [{"role": "assistant", "text": "改成小月"}]))
            reply = {"action": "skip"}
            self.assertEqual(await idle_study._llm("休息"), reply)
            reply = {"category": "约定"}
            self.assertEqual(await asyncio.to_thread(category_guard._llm_category, "测试"), "约定")
            reply = {"i": "asking"}
            self.assertIs(await asyncio.to_thread(goodnight._llm_is_leaving, "你困了吗"), False)
            reply = [{"id": 12, "reason": "同一件事"}]
            self.assertEqual(await linker.find_links("甲", [dict(id=12, category="事件", text="乙")]), reply)
            self.assertNotIn("response_format", seen[-1][0])
            self.assertEqual(seen[-1][0]["max_tokens"], 200)
            reply = {"topics": [{"index": 1, "topic": "天文"}]}
            with (patch.object(interests, "_candidates", return_value=[("星星", "喜好")]),
                  patch.object(interests, "_save_topics", return_value=1) as save):
                self.assertEqual(await interests.harvest("example", 42), 1)
                save.assert_called_once_with("example", ["天文"], 42)
            reply = {"want": True, "query": "月球背面"}
            self.assertEqual(await self_study._llm_json("计划"), reply)
            self.assertEqual(await self_study._ask_query(["月球"]), "月球背面")
            reply = {"lesson": "先听", "from": 1}
            lesson = await expression_lessons._ask_lesson([{"topic":"交流","line":"先听"}])
            self.assertEqual(lesson["lesson"], "先听")
            self.assertEqual([t for _, t in seen], [25, 25, 25, 40, 20, 20, 45, 40, 30, 25, 25])
            with patch.object(model_http, "post_json", side_effect=httpx.ReadTimeout("timeout")):
                self.assertIsNone(await idle_study._llm("失败"))
                self.assertFalse(await asyncio.to_thread(memory_store._meaning_same, "甲", "乙"))
                self.assertIsNone(await asyncio.to_thread(persona_edit._is_agree, "行", "{}"))
                self.assertEqual(await self_study._llm_json("失败"), {})

    def test_preflight(self):
        import runpy

        checks = runpy.run_path(str(ROOT / "tools/cloud_preflight.py"))
        graph = checks["graph"]
        for name in [
            "history.json",
            "sub/settings_runtime.json",
            "memory.db",
            "logs/service.log",
        ]:
            self.assertTrue(checks["BAD_NAME"].search(name))
        source = {
            "main.py": "from . import extractor\nasync def tick():\n    extractor.parse()",
            "extractor.py": "def parse():\n    from . import review as r\n    return r.ask()",
            "review.py": "import httpx\ndef ask(): return httpx.post('https://example.invalid')",
        }
        self.assertEqual(len(graph(source)), 1)
        source["main.py"] = (
            "from . import extractor\nimport asyncio\nasync def tick():\n    await asyncio.to_thread(extractor.parse)"
        )
        self.assertEqual(graph(source), [])
        self.assertTrue(graph(source, strict_network=True))
        source.pop("review.py")
        source["main.py"] = (
            "import httpx\nasync def call():\n    async with httpx.AsyncClient() as client:\n        await client.post('https://example.invalid')"
        )
        self.assertEqual(graph(source), [])


    def test_preflight_worker_boundary(self):
        import runpy
        graph = runpy.run_path(str(ROOT / "tools/cloud_preflight.py"))["graph"]
        source = {
            "memory_store.py": "import model_http\nclass MemoryStore:\n def add(self): model_http.in_worker(f)",
            "main.py": "async def tick(self): self.store.add('text')",
        }
        self.assertTrue(graph(source))
        source["main.py"] = "import asyncio\nasync def tick(self): await asyncio.to_thread(self.store.add, 'text')"
        self.assertFalse(graph(source))
        self.assertTrue(graph({"main.py": "import asyncio\nasync def ask(): pass\nasync def tick(): await asyncio.to_thread(ask)"}))
        self.assertTrue(graph({"study.py": "import urllib.request as u\ndef ask(): return u.urlopen(req)"}, strict_network=True))


class UnderstandingRouting(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from test_novira import understanding_route as route
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch.object(route, "database", return_value=Path(tmp.name) / "turns.db")
        p.start()
        self.addCleanup(p.stop)
        self.route = route

    def inner_turn(self, at, *, off=(), message="", recent=None, private=True,
                   channel="sample", relation="new", prior="", text="今天我想安静一会", **extra):
        from test_novira import inner_world as iw, turn_understanding as basis
        r = self.route.begin(text, private, at, recent or [])
        iw.prepare(r, channel, off, message)
        data = dict(need="空间",move="留白",anchor=text,relation=relation,prior=prior,
                    understanding="希望安静",tools=[],exchange="settled")
        data.update(extra)
        st = dict(route=r, _recent=recent or [], meaning=data["understanding"],
                  evidence=basis.ground(data,text,recent or []))
        self.route.accept(r,data,r["sha"])
        iw.decide(st,data)
        self.route.settle(st,text)
        r.update(status="sent", _spoken="好，晚安")
        return st

    def correction(self, at, text="先听我讲完好吗", prior="你应该直接辞职", lesson="listen",
                   channel="sample", origin="sample", **kw):
        return self.inner_turn(at, text=text, prior=prior, relation="correct", channel=channel,
                               recent=[dict(text=prior, role="assistant", action_scope=origin)],
                               need="倾听", move="倾听", exchange="repair", lesson=lesson, **kw)

    def test_practice_learns_only_after_independent_feedback_and_respects_current_turn(self):
        from test_novira import inner_world as iw
        day = iw.DAY
        key = self.route.scope()
        a = self.correction(day)
        a["route"]["judge_tokens"] = [932, 125]
        self.route.persist(a, {})
        row = self.route.overview(key)["turns"][0]
        self.assertEqual(row["practice"][0], "待印证")
        self.assertEqual(row["judge_tokens"], [932, 125])
        self.route.persist(self.correction(2*day, "你又抢着给建议了", "找主管说说吧"), {})
        self.assertEqual(self.route.overview(key)["turns"][0]["practice"][0], "可参考")
        opts = dict(text="今天又被客户骂了", need="倾听", move="倾听", listen="参考", exchange="sharing")
        st = self.inner_turn(day*28, **opts)
        self.assertEqual(st["route"]["_skills"], ["listen"])
        self.assertIn("先听完", iw.hint(st))
        self.route.persist(st, {})
        self.assertEqual(self.route.overview(key)["turns"][0]["practice"][0], "本轮参考")
        for change in (dict(need="回答", move="回应"), dict(exchange="task"), dict(move="留白"),
                       dict(need="空间"), dict(listen="略过"), dict(listen=["参考"]),
                       dict(channel="another"), dict(private=False), dict(off={"learning"}),
                       dict(off={"memory"}), dict(off={"compose"}), dict(off={"history"})):
            other = self.inner_turn(day*29, **{**opts, **change})
            self.assertNotIn("_apply", other["route"])
            self.assertNotIn("先听完", iw.hint(other))
        self.assertEqual(self.inner_turn(day*61, **opts)["route"]["_skills"], [])

    def test_practice_duplicates_missing_receipts_and_reset(self):
        from test_novira import inner_world as iw
        day = iw.DAY
        key = self.route.scope()
        self.route.persist(self.correction(day), {})
        self.route.persist(self.correction(day+3600, "不要着急啊", "应该辞了吧"), {})
        self.route.persist(self.correction(3*day, "先听我讲完！好吗？", "换工作吧"), {})
        self.route.persist(self.correction(4*day, "我还没说完", "你应该直接辞职。"), {})
        for i, patch_route in enumerate([{"status":"failed"}, {"timed_out":True}, {"fallback":True},
                                         {"_spoken":""}, {"_signals":{"voice"}}]):
            st = self.correction(5*day+i, "别出主意啦", "早点搬吧")
            st["route"].update(patch_route)
            self.route.persist(st, {})
        for opts in (dict(origin="other"), dict(private=False), dict(lesson=[]), dict(off={"learning"})):
            self.route.persist(self.correction(6*day, "我想先讲完", "跟他谈谈", **opts), {})
        self.assertEqual(self.inner_turn(day*7)["route"]["_skills"], [])
        pending = self.correction(8*day, "不需要建议啦", "问问家人")
        saved = self.route.overview(key)["turns"]
        self.route.configure(key, {"practice":False})
        self.assertNotIn("_skills", self.inner_turn(day*9)["route"])
        self.route.configure(key, {"practice":True})
        self.route.persist(pending, {})
        self.assertEqual(self.route.overview(key)["turns"], saved)
        self.route.configure(key, {}, clear=True)
        with closing(self.route._open()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM inner_evidence").fetchone()[0], 0)

    def test_practice_retraction_requires_original_and_prevents_late_revival(self):
        day = 86400
        self.route.persist(self.correction(day), {})
        self.route.persist(self.correction(3*day, "又给建议了", "去问问老师"), {})
        late = self.correction(4*day, "先听一下嘛", "先找同事")
        undo = "以后直接给建议吧"
        for t in ["朋友说“"+undo+"”是什么意思", "这一次给建议吧"]:
            self.route.persist(self.inner_turn(5*day, text=t, listen="撤下", undo=undo), {})
        self.assertEqual(self.inner_turn(6*day)["route"]["_skills"], ["listen"])
        self.route.persist(self.inner_turn(7*day, text=undo, listen="撤下", undo=undo), {})
        self.assertEqual(self.route.overview(self.route.scope())["turns"][0]["practice"][0], "撤下")
        self.route.persist(late, {})
        self.route.persist(self.correction(9*day, "只想先倾诉一下", "你可以请假"), {})
        self.assertEqual(self.inner_turn(10*day)["route"]["_skills"], [])

    def test_practice_retention_is_bounded_and_scoped(self):
        from test_novira import inner_learning as learning
        key = self.route.scope()
        with closing(self.route._open()) as db, db:
            for n in range(51):
                self.assertTrue(learning.add(db, key, "sample", str(n), n*86400, "tone",
                                             f"反馈{n}", f"回答{n}", "user"))
            self.assertEqual(db.execute("SELECT count(*) FROM inner_evidence").fetchone()[0], 48)
            self.assertEqual(learning.available(db, "another", "sample", 51*86400), [])
            self.assertEqual(learning.available(db, key, "sample", 51*86400), ["tone"])
            self.assertNotIn("反馈", str(db.execute("SELECT * FROM inner_evidence").fetchall()))
        self.route.configure(key, {"record": False})
        with closing(self.route._open()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM inner_evidence").fetchone()[0], 48)
        self.route.configure(key, {}, clear=True)
        with closing(self.route._open()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM inner_evidence").fetchone()[0], 0)

    def test_practice_verified_review_can_only_corroborate(self):
        from test_novira import inner_review as review
        now = time.time()
        self.route.persist(self.correction(now-5*86400, "这不好笑别开玩笑了", "这不又输了嘛", "tone"), {})
        job, data = self.review_scene(now)
        self.assertEqual(review.finish(job, data, now), "done")
        self.assertEqual(self.inner_turn(now+2)["route"]["_skills"], ["tone"])
        rows = self.route.overview(job["key"])["turns"]
        self.assertEqual(rows[1]["practice"][0], "可参考")
        self.route.configure(job["key"], {"reflection": False})
        self.assertEqual(self.inner_turn(now+3)["route"]["_skills"], [])
        self.route.persist(self.correction(now+4, "别拿生病开玩笑", "有借口啦", "tone"), {})
        self.assertEqual(self.inner_turn(now+5)["route"]["_skills"], ["tone"])

    def test_private_held_and_matched(self):
        from test_novira import inner_world as iw
        st = self.inner_turn(10, wish="再聊聊电影",hold=True)
        self.assertNotIn("电影",iw.hint(st))
        self.assertNotIn("_wish", self.inner_turn(10, wish="再说一会", move="亲近")["route"])
        self.route.persist(st,{})
        self.assertNotIn("电影",str(self.route.overview(st["route"]["key"])))
        self.assertFalse(self.inner_turn(11,channel="different")["route"]["_seen"])
        check = self.inner_turn(12,note1="保留")
        self.assertIn("好，晚安",iw.guide(check["route"]))
        self.assertNotIn("电影",iw.hint(check))
        self.route.persist(check,{})
        deepen = self.inner_turn(13,note1="加深")
        self.route.persist(deepen,{})
        self.assertNotIn("电影",iw.hint(self.inner_turn(14,note1="提起")))
        talk = self.inner_turn(15,need="互动",move="回应",note1="提起")
        self.assertIn("再聊聊电影",iw.hint(talk))
        self.route.persist(talk,{})
        self.assertFalse(self.inner_turn(16)["route"]["_seen"])

    def test_pending_wish_must_be_decided_before_becoming_active(self):
        from test_novira import inner_world as iw
        key = self.route.scope()
        dest = self.route.signature([key, "qq", "12"])
        with patch.object(iw.who, "_load_config", return_value={}):
            for i, (answer, expected) in enumerate([
                ("释怀", False), ("已说", False), ("", False), (False, False), ("保留", True)
            ]):
                at = 10000 * (i + 1)
                self.route.configure(key, {}, clear=True)
                st = self.inner_turn(at, channel=dest, hold=True, wish="约你看流星雨")
                self.route.persist(st, {})
                follow = self.inner_turn(at+5, channel=dest, note1=answer,
                                         text="今天不去，改天约" if expected else "别再约我看流星雨")
                self.assertIn("释怀", iw.guide(follow["route"]))
                self.route.persist(follow, {})
                self.assertEqual(bool(iw.background("12", at+3600, umo="qq:FriendMessage:12")), expected)
                self.assertEqual(bool(iw.background("12", at+3600, diary=(at, at+3600))), expected)
                if not answer:
                    self.assertFalse(self.inner_turn(at+2*iw.DAY+1, channel=dest)["route"]["_seen"])

    def test_active_wish_outside_shortlist_is_not_renewed(self):
        from test_novira import inner_world as iw
        for i, wish in enumerate(("去看电影", "一起钓鱼", "约你打球", "去看电影")):
            self.route.persist(self.inner_turn(100+i, hold=True, wish=wish), {})
        with closing(self.route._open()) as db:
            self.assertEqual(db.execute("SELECT at,expires FROM inner_notes WHERE wish='去看电影'").fetchall(),
                             [(100, 100+2*iw.DAY)])
        self.route.persist(self.inner_turn(200, note1="已说", note2="已说"), {})
        self.route.persist(self.inner_turn(201, note1="保留"), {})
        st = self.inner_turn(202, text="电影还想看吗", need="互动", move="回应",
                             note1="提起", hold=True, wish="想提之前看电影那件事")
        self.assertIn("去看电影", iw.hint(st))
        self.route.persist(st, {})
        self.assertFalse(self.inner_turn(203)["route"]["_seen"])

    def test_review_same_later_evidence_does_not_restart_an_apology(self):
        from test_novira import inner_review as rev, inner_world as iw
        at = time.time()
        key = self.route.scope()
        dest = self.route.signature([key, "qq", "12"])
        for hours, text, reply in [(24,"去不了","又偷懒了"), (23,"没去","你偷懒啦"),
                                   (2,"昨晚住院了","还好吗")]:
            st = self.inner_turn(at-hours*3600, channel=dest, need="陪伴", move="回应", text=text)
            st["route"]["_spoken"] = reply
            self.route.persist(st, {})
        data = dict(mode="repair", lesson="assume", quote="偷懒", later=1, evidence="住院", after="还好吗")
        self.assertEqual(rev.finish(rev.batch(key, at), data, at), "done")
        with patch.object(iw.who, "_load_config", return_value={}):
            note = iw.background("12", at+2000, umo="qq:FriendMessage:12")
            iw.used(note, at+2001)
            again = rev.batch(key, at+2100)
            self.assertEqual(rev.finish(again, dict(data, later=2), at+2100), "skip")
            self.assertIsNone(iw.background("12", at+5000, umo="qq:FriendMessage:12"))

    def test_sparse_review_with_missing_middle_stays_private(self):
        from test_novira import inner_review as rev
        at = time.time()
        for i, msg in enumerate(("比赛失利","我尽力了","刚吃饭","谢谢你道歉","天晴了","回家啦")):
            st = self.inner_turn(at-36000+i*60, need="陪伴" if not i else "互动", move="回应", text=msg)
            st["route"]["_spoken"] = "去凑数的" if not i else "知道啦"
            self.route.persist(st, {})
        job = rev.batch(self.route.scope(), at)
        self.assertEqual(len(job["rows"]), 5)
        self.assertTrue(job["partial"])
        data = dict(mode="repair", lesson="tone", quote="凑数", later=1, evidence="尽力", after="知道啦")
        self.assertEqual(rev.validate(job, data)[0], "调整")

    def test_five_week_private_continuity(self):
        """630 simulated private turns. Real SQLite, scripted choices, no provider."""
        from test_novira import inner_world as iw, inner_review as ir
        start = 1800000000
        dest = "qq:FriendMessage:12"
        endings = ("释怀", "保留", "已说")
        for i, interest in enumerate(("流星雨", "排球", "海边散步")):
            with patch.object(iw.who, "persona_id", return_value="role" + str(i)), \
                    patch.object(iw.who, "_load_config", return_value={}):
                key = self.route.scope()
                ch = self.route.signature([key, "qq", "12"])
                self.assertEqual(self.route.overview(key)["turns"], [])
                presented = set()
                for day in range(35):
                    now = start + day * iw.DAY
                    wish = f"第{day}次想约你去{interest}"
                    result = endings[(day+i) % 3]
                    for step in range(6):
                        at = now + 60*step
                        kw = dict(channel=ch, message=f"{day}-{step}", text="午饭吃完了",
                                  need="互动", move="回应")
                        spoken = "我也吃过啦"
                        if step == 0:
                            kw.update(need="空间", move="留白", text="我想休息了", hold=True, wish=wish)
                            spoken = "晚安" if result != "已说" else "周末一起去" + interest + "吗？"
                        elif step == 1:
                            kw.update(note1=result, text={"释怀":"不想去，别再约我了",
                                      "保留":"改天一起去", "已说":"看到了"}[result])
                        elif step == 2:
                            kw.update(text="让我说会儿，先别支招", need="倾听", move="倾听")
                            spoken = "好，你说"
                        elif step == 3:
                            kw.update(text="现在能给些建议吗", need="回答")
                            spoken = "先跟同事换个班试试？"
                        st = self.inner_turn(at, **kw)
                        r = st["route"]
                        r["_spoken"] = spoken
                        self.assertLessEqual(len(r["_seen"]), 3)
                        guide = iw.guide(r)
                        self.assertLess(len(guide), 600)
                        if step == 3:
                            self.assertNotIn("不提方案", iw.hint(st))
                        for j, other in enumerate(("流星雨", "排球", "海边散步")):
                            if j != i:
                                self.assertNotIn(other, guide)
                        self.route.persist(st, {})
                    when = now+5*3600
                    action = iw.background("12", when, umo=dest)
                    self.assertEqual(bool(action), result == "保留")
                    if action:
                        self.assertIn(wish, action["text"])
                        self.assertNotIn(action["id"], presented)
                        presented.add(action["id"])
                        iw.used(action, when+1)
                        self.assertIsNone(iw.background("12", when+2, umo=dest))
                    job = ir.batch(key, when+10)
                    self.assertIsNotNone(job)
                    self.assertLessEqual(len(job["rows"]), 5)
                    self.assertEqual(ir.finish(job, {"mode":"skip"}, when+10), "skip")
                    self.assertEqual(ir.finish(job, {"mode":"skip"}, when+11), "changed")
                self.assertEqual(len(self.route.overview(key)["turns"]), 80)
                with closing(self.route._open()) as db:
                    for table, cap in (("inner_samples", 48), ("inner_notes", 32)):
                        total = db.execute(f"SELECT count(*) FROM {table} WHERE scope=?", (key,)).fetchone()[0]
                        self.assertLessEqual(total, cap)
                self.assertIsNone(ir.batch(key, start+43*iw.DAY))
                self.assertFalse(self.inner_turn(start+66*iw.DAY, channel=ch)["route"]["_seen"])

    def test_no_synthetic_inner_record(self):
        for i, changes in enumerate([dict(fallback=True),dict(status="unconfirmed"),
                                    dict(_spoken=""),dict(_spoken="想看星星呀"),
                                    dict(timed_out=True)]):
            state=self.inner_turn(i+1,hold=True,wish="想看星星")
            state["route"].update(changes)
            self.route.persist(state,{})
        self.assertFalse(self.inner_turn(10)["route"]["_seen"])
        self.route.persist(self.inner_turn(11,hold=True,wish="想看星星"),{})
        self.route.persist(self.inner_turn(12,note1="已说",note2="保留"),{})
        self.assertFalse(self.inner_turn(13)["route"]["_seen"])

    def test_inner_replay_clear_and_expiry(self):
        from test_novira import inner_world as iw
        first=self.inner_turn(10,hold=True,wish="想看星星",message="a")
        self.route.persist(first,{})
        self.route.persist(self.inner_turn(12,hold=True,wish="想看星星",message="a"),{})
        pending=self.inner_turn(13,note1="保留")
        self.assertEqual(len(pending["route"]["_seen"]),1)
        self.assertFalse(self.inner_turn(10+2*iw.DAY)["route"]["_seen"])
        key=first["route"]["key"]
        self.route.configure(key,dict(inner=False))
        self.assertFalse(self.inner_turn(14)["route"].get("_seen"))
        self.route.configure(key,dict(inner=True))
        self.route.persist(pending,{})
        self.assertEqual(list(self.inner_turn(14)["route"]["_seen"].values())[0][2],"待核")
        self.route.persist(self.inner_turn(15,hold=True,wish="想去游泳"),{})
        self.route.configure(key,{},clear=True)
        self.assertFalse(self.inner_turn(16)["route"]["_seen"])

    def review_scene(self, now, *, channel="sample"):
        from test_novira import inner_review as review
        for at, text, sent in [(now-26*3600, "比赛落选了", "果然是去凑数的"),
                               (now-3600, "准备了三个月都白费了", "我听着呢")]:
            st = self.inner_turn(at,channel=channel,need="陪伴",move="回应",text=text)
            st["route"]["_spoken"] = sent
            self.route.persist(st,{})
        job = review.batch(self.route.scope(), now)
        return job, dict(mode="repair",lesson="tone",quote="去凑数的",later=1,evidence="准备了三个月",after="我听着呢")

    def test_review_new_evidence_and_one_mention(self):
        from test_novira import inner_review as review, inner_world as iw
        now = time.time()
        dest = self.route.signature([self.route.scope(),"qq","12"])
        job, data = self.review_scene(now,channel=dest)
        self.assertEqual(review.finish(job,data,now),"done")
        self.assertEqual(review.finish(job,data,now+1),"changed")
        report = self.route.overview(job["key"])["turns"][-1]
        ident, kind = report["inner_events"][0]
        self.assertEqual(kind,"反思")
        detail = iw.inspect_note(job["key"],ident)
        self.assertEqual((detail["sent"],detail["later"]),("果然是去凑数的","准备了三个月"))
        self.assertNotIn("去凑数的",str(report))
        self.assertFalse(self.inner_turn(now+5,channel=dest,text="帮我讲讲红楼梦")["route"]["_seen"])
        self.assertFalse(self.inner_turn(now+5,channel="other",text="比赛落选了")["route"]["_seen"])
        with patch.object(iw.who,"_load_config",return_value={}):
            self.assertIsNone(iw.background("12",now+4000,umo="qq:GroupMessage:12"))
            item=iw.background("12",now+4000,umo="qq:FriendMessage:12")
            self.assertIn("去凑数的",item["text"])
            self.assertIn("准备了三个月",item["text"])
            iw.used(item,now+4001)
            self.assertIsNone(iw.background("12",now+4002,umo="qq:FriendMessage:12"))

    def test_review_refuses_fabricated_evidence_and_silent_learning(self):
        from test_novira import inner_review as review, inner_world as iw
        now = time.time()
        job, data = self.review_scene(now)
        for change in [dict(quote="哈哈哈"),dict(evidence="好痛苦"),dict(later=True),
                       dict(later=-1),dict(mode="promise"),dict(lesson="改写人格"),dict(mode="skip")]:
            self.assertIsNone(review.validate(job,dict(data,**change)))
        data.update(later=0,evidence="比赛落选")
        self.assertEqual(review.validate(job,data)[0],"调整")
        self.assertEqual(review.finish(job,data,now),"done")
        st=self.inner_turn(now+30,text="比赛又落选了",need="倾听",move="倾听",note1="借鉴")
        self.assertIn("玩笑的分寸",iw.hint(st))
        self.assertNotIn("凑数",iw.hint(st))
        self.assertIsNone(iw.background("12",now+3600,diary=(now-100,now+3600)))
        self.route.persist(st,{})
        self.assertFalse(self.inner_turn(now+40,text="比赛落选")["route"]["_seen"])

    def test_review_clear_persona_change_and_stale_response(self):
        from test_novira import inner_review as review
        now = time.time()
        job, data = self.review_scene(now)
        with patch.object(review.who,"persona_id",return_value="another"):
            self.assertIsNone(review.batch(self.route.scope(),now))
            self.assertEqual(review.finish(job,data,now),"changed")
        self.route.persist(self.inner_turn(now-1,need="互动",move="回应"),{})
        self.assertEqual(review.finish(job,data,now),"changed")
        self.route.configure(job["key"],dict(reflection=False))
        self.route.configure(job["key"],dict(reflection=True))
        self.assertIsNotNone(review.batch(job["key"],now+3600))
        self.assertEqual(review.finish(job,data,now+3600),"changed")

    def test_intercepts_are_local_cautions_not_dialogue(self):
        from test_novira import inner_review as review, inner_world as iw
        st = self.inner_turn(10,need="回答",move="回应")
        review.observe(st["route"],"voice","untrusted draft")
        self.route.persist(st,{})
        later = self.inner_turn(20,need="回答",move="回应",tools=["voice"])
        self.assertIn("语音只按实际回执",iw.hint(later))
        for args in [dict(tools=[]),dict(channel="other"),dict(off={"learning"})]:
            self.assertNotIn("实际回执",iw.hint(self.inner_turn(21,**dict({"tools":["voice"]},**args))))
        self.assertNotIn("实际回执",iw.hint(self.inner_turn(2*iw.DAY+20,tools=["voice"])))
        self.assertIsNone(review.batch(self.route.scope(),30000))
        with review.closing(self.route._open()) as db:
            self.assertEqual(db.execute("SELECT source,sent,signals FROM inner_samples").fetchall(),
                             [("","","voice")])
        self.route.persist(later,dict(receipts=dict(voice=True)))
        after=self.inner_turn(30,need="回答",move="回应",tools=["voice"])
        self.assertNotIn("语音只按实际回执",iw.hint(after))
        self.assertEqual(self.route.overview(self.route.scope())["turns"][0]["precaution"],"语音")
        st=self.inner_turn(100,need="陪伴",move="回应")
        review.observe(st["route"],"wording")
        self.route.persist(st,{})
        self.assertIn("用词范围",iw.hint(self.inner_turn(101,need="陪伴",move="回应")))
        self.assertNotIn("用词范围",iw.hint(self.inner_turn(102,need="回答",move="回应")))

    def test_review_token_shortlist(self):
        from test_novira import inner_review as rev
        rows=[(str(i),30,"惦记",name,"好的",name,30) for i,name in enumerate(
            ("看电影","博物馆","周末一起爬山"))]
        self.assertEqual(rev.select_notes(rows,dict(text="爬山那事呢",at=3000)),[rows[2]])
        self.assertEqual(len(rev.select_notes(rows,dict(text="你当时还有什么想说的",at=3000))),1)
        unrelated = [(k,at,"调整",name,sent,wish,t) for k,at,_,name,sent,wish,t in rows]
        self.assertFalse(rev.select_notes(unrelated,dict(text="今天加班",at=3000)))
        self.assertEqual(len(rev.select_notes(rows,dict(text="早",at=40))),1)

    def test_review_superseded_by_live_reply(self):
        from test_novira import inner_review as rev
        now = time.time()
        job, data = self.review_scene(now)
        st = self.inner_turn(now-40,need="倾听",move="修正",text="那件事")
        st["route"]["_spoken"]="我昨天开的玩笑不合适，对不起。"
        self.route.persist(st,{})
        self.assertEqual(rev.finish(job,data,now),"changed")
        self.assertIsNone(rev.batch(job["key"],now+3600))
        self.assertEqual(rev.validate(job,dict(data,after="没有说过"))[0],"调整")

    async def test_review_loop_budget_and_scope(self):
        from unittest.mock import AsyncMock
        from test_novira import inner_review as rev, model_http, model_budget
        import test_novira
        now=time.time()
        job, data = self.review_scene(now)
        budget = model_budget.ModelBudget(self.route.database().with_name("budget.db"),20000,5)
        with closing(sqlite3.connect(budget.path)) as db, db:
            db.execute("CREATE TABLE dialogue_learning_calls(day TEXT)")
        plugin=Obj(config={},budget=budget,learner=Obj(enabled=True,daily_limit=2))
        guard=Obj(key=job["key"], allowed=Mock(return_value=True))
        response=dict(usage=dict(prompt_tokens=345,completion_tokens=55,total_tokens=400),
                      choices=[dict(message=dict(content=json.dumps(data)))])
        with patch.object(test_novira,"model_source",Obj(resolve=lambda:("test","local","demo")),create=True), \
                patch.object(rev.who,"persona_prompt",return_value="慢热的棋友"), \
                patch.object(model_http,"completion",new=AsyncMock(return_value=response)) as ask:
            for cfg in [dict(coexist_mode="插件共存"),dict(dialogue_learning_enabled=False),
                        dict(coexist_mode="自由组合",coexist_life=False)]:
                plugin.config=cfg
                await rev.tick(plugin,guard)
            plugin.config={}
            self.assertIsNone(rev.reserve(budget,0,job,500,now))
            ask.assert_not_awaited()
            await rev.tick(plugin,guard)
            await rev.tick(plugin,guard)
            ask.assert_awaited_once()
            self.assertIn("慢热的棋友",ask.call_args.args[0])
            self.assertEqual(budget.summary()["purposes"][0]["known_tokens"],400)
            from test_novira.budget_status import read_budget_status
            summary=read_budget_status(budget.path,{})
            self.assertEqual(summary["known_tokens"],400)
            self.assertIn("空闲反思 1 次（400 Token）",summary["note"])
            self.assertEqual(self.route.overview(job["key"])["turns"][-1]["inner_events"][0][1],"反思")

    async def test_review_disabled_after_reservation_releases_budget(self):
        from unittest.mock import AsyncMock
        import test_novira
        from test_novira import inner_review as rev, model_http, model_budget, budget_status
        job, _ = self.review_scene(time.time())
        budget = model_budget.ModelBudget(self.route.database().with_name("cancel.db"), 20000, 5)
        with closing(sqlite3.connect(budget.path)) as db, db:
            db.execute("CREATE TABLE dialogue_learning_calls(day TEXT)")
        plugin = Obj(config={}, budget=budget, learner=Obj(enabled=True, daily_limit=2))
        guard = Obj(key=job["key"], allowed=Mock(return_value=True))
        original = rev.reserve

        def switch_off(*args):
            key = original(*args)
            self.assertTrue(key)
            self.route.configure(job["key"], {"reflection": False})
            return key

        with (patch.object(test_novira, "model_source", Obj(resolve=lambda: ("test","local","demo")), create=True),
              patch.object(rev.who, "persona_prompt", return_value="测试"),
              patch.object(rev, "reserve", side_effect=switch_off),
              patch.object(model_http, "completion", new=AsyncMock()) as ask):
            await rev.tick(plugin, guard)
            ask.assert_not_awaited()
        summary = budget_status.read_budget_status(budget.path, {})
        self.assertEqual(summary["counted_calls"], 0)
        self.assertEqual(summary["in_flight_reserved"], 0)
        self.assertNotIn("今日空闲反思", summary["note"])

    async def test_review_timeout_costs_only_one_reservation(self):
        from unittest.mock import AsyncMock
        from test_novira import inner_review as rev, model_http, model_budget
        import test_novira
        job,_ = self.review_scene(time.time())
        budget = model_budget.ModelBudget(self.route.database().with_name("timeout.db"),20000,5)
        with closing(sqlite3.connect(budget.path)) as db, db:
            db.execute("CREATE TABLE dialogue_learning_calls(day TEXT)")
        plugin=Obj(config={},budget=budget,learner=Obj(enabled=True,daily_limit=2))
        guard=Obj(key=job["key"], allowed=Mock(return_value=True))
        with patch.object(test_novira,"model_source",Obj(resolve=lambda:("test","local","demo")),create=True), \
                patch.object(rev.who,"persona_prompt",return_value="测试"), \
                patch.object(model_http,"completion",new=AsyncMock(side_effect=TimeoutError)) as ask:
            with self.assertRaises(TimeoutError):
                await rev.tick(plugin,guard)
            await rev.tick(plugin,guard)
            ask.assert_awaited_once()
            tally=budget.summary()["purposes"][0]
            self.assertEqual(tally["counted_calls"],1)
            self.assertGreater(tally["unknown_reserved"],0)
            self.assertEqual(tally["known_tokens"],0)
            self.assertNotIn("inner_events",self.route.overview(job["key"])["turns"][-1])

    def test_inner_feature_boundaries(self):
        from test_novira import inner_world as iw
        self.assertFalse(iw.guide(self.inner_turn(1,private=False)["route"]))
        for option in ("understanding","interaction","compose"):
            self.assertFalse(iw.guide(self.inner_turn(2,off={option})["route"]))
        for option in ("record","history","memory"):
            r=self.inner_turn(2,off={option},hold=True,wish="去散步")["route"]
            self.assertNotIn("_hold",r)
            self.assertNotIn("_channel",r)
        self.route.configure(self.route.scope(),{"record":False})
        self.assertNotIn("_channel",self.inner_turn(3)["route"])

    def test_revision_requires_verified_private_reply(self):
        from test_novira import inner_world as iw
        old=dict(role="assistant",text="怎么又来了",action_scope="sample")
        kw=dict(recent=[old],relation="correct",prior="又来了",move="修正",
                revise="不该在对方难过时打趣",exchange="repair")
        st=self.inner_turn(20,**kw)
        self.assertIn("_feedback",st["route"])
        self.assertIn("打趣",iw.hint(st))
        linked=self.inner_turn(20,**dict(kw,relation="follow"))
        self.assertIn("_feedback",linked["route"])
        appraised=dict(kw,relation="follow",revise="",appraisal="刚才没顾到对方的感受")
        self.assertEqual(self.inner_turn(20,**appraised)["route"]["_change"],appraised["appraisal"])
        self.assertNotIn("_change",self.inner_turn(20,**dict(appraised,hold=True))["route"])
        self.route.persist(st,{})
        self.assertEqual(self.inner_turn(25)["route"]["_seen"]["1"][2],"回看")
        self.assertFalse(self.inner_turn(26,off={"learning"})["route"]["_seen"])
        for op in ("释怀","加深","提起"):
            quiet=self.inner_turn(27,note1=op)
            self.assertNotIn("_updates",quiet["route"])
            self.route.persist(quiet,{})
        revisit=self.inner_turn(30,need="回答",move="修正",note1="提起")
        self.assertIn("打趣",iw.hint(revisit))
        for changes in (dict(prior="编造的"),dict(channel="other"),dict(off={"learning"}),
                        dict(recent=[old, dict(old,action_scope="other")]),
                        dict(recent=[dict(old,role="user")])):
            r=self.inner_turn(21,**{**kw,**changes})["route"]
            self.assertNotIn("_change",r)
            self.assertNotIn("_feedback",r)

    def test_resolved_misunderstanding_stays_out_of_diary_and_replies(self):
        from test_novira import inner_world as iw
        old = dict(role="assistant", text="又来凑数啦", action_scope="sample")
        st = self.inner_turn(20, recent=[old], relation="correct", prior="凑数",
                             move="修正", revise="应该认真对待这次比赛", exchange="repair")
        self.route.persist(st, {})
        settled = self.inner_turn(100, need="互动", move="回应", note1="释怀")
        self.assertNotIn("这次比赛", iw.hint(settled))
        self.route.persist(settled, {})
        self.assertFalse(self.inner_turn(110)["route"]["_seen"])
        with patch.object(iw.who, "_load_config", return_value={}):
            self.assertIsNone(iw.background("12", 120, diary=(0,120)))

    def test_material_read_only_exact_bilingual_labels(self):
        from test_novira import turn_understanding as basis
        for value in ("casual","casual(闲聊)","casual闲聊","casual闲聊另发语音",[],None):
            state={"owner_private":True}
            data=dict(expression_context=value,material_focus=["memory"],exchange="open",
                      recall_query="往事",tools=["draw"],delivery="request")
            basis.bind_material(state,data,"往事","hash",{})
            self.assertEqual("expression" in state, value in ("casual","casual(闲聊)","casual闲聊"))
            self.assertEqual(state["retrieval"]["query"],"往事")
            self.assertFalse({"tools","voice_requested","voice_decision"} & state.keys())
            outsider={}
            basis.bind_material(outsider,data,"往事","hash",{})
            self.assertEqual(outsider,{})

    def test_negotiate_only_with_room_for_an_alternative(self):
        from test_novira import inner_world as iw
        wish="我累了，只想再聊一分钟"
        for i, (need, move) in enumerate([("陪伴","商量"),("空间","留白"),("倾听","倾听")]):
            state = self.inner_turn(i+1, need=need, move="商量", wish=wish,
                                    text="还能聊一会吗", hold=False)
            self.assertEqual(state["route"]["choice"]["move"], move)
            self.assertEqual(wish in iw.hint(state), move=="商量")
        other = self.inner_turn(10,private=False,move="商量",wish=wish)
        self.assertFalse(iw.hint(other))

    def test_personal_stance_is_for_this_turn_only(self):
        from test_novira import inner_world as iw
        st = self.inner_turn(1, need="互动", move="婉拒", text="我不喝咖啡，你也得讨厌咖啡",
                             wish="我自己喜欢黑咖啡", hold=False)
        self.assertIn("我自己喜欢黑咖啡", iw.hint(st))
        st["route"]["_spoken"] = "你可以不喝，我还是喜欢黑咖啡。"
        self.route.persist(st, {})
        self.assertFalse(self.inner_turn(5)["route"]["_seen"])
        self.assertNotIn("黑咖啡", iw.hint(self.inner_turn(6)))

    def test_quiet_background_scope_and_settlement(self):
        from test_novira import inner_world as iw
        channel=self.route.signature([self.route.scope(),"qq","12"])
        st=self.inner_turn(100,channel=channel,hold=True,wish="再听一首歌")
        st["route"].update(status="quiet",_spoken="")
        self.route.persist(st,{})
        with patch.object(iw.who,"persona_id",return_value=iw.who.persona_id() or "demo"), \
                patch.object(self.route,"scope",return_value=st["route"]["key"]), \
                patch.object(iw.who,"_load_config",return_value={}):
            for umo in ("qq:GroupMessage:12","qq:FriendMessage:34","other:FriendMessage:12"):
                self.assertIsNone(iw.background("12",2000,umo=umo))
            dest="qq:FriendMessage:12"
            self.assertIsNone(iw.background("12",150,umo=dest))
            self.assertIsNone(iw.background("12",2000,umo=dest,off={"history"}))
            self.assertIsNone(iw.background("12",2000,diary=(150,2000)))
            note=iw.background("12",2000,umo=dest)
            self.assertIn("听一首歌",note["text"])
            self.assertEqual(note,iw.background("12",2000,diary=(10,2000)))
            self.route.persist(self.inner_turn(2100,channel=channel,note1="释怀"),{})
            self.assertIsNone(iw.background("12",2200,umo=dest))

    def turn(self, tools, private=True, query="", focus=None, origin=False, stale=False):
        u = self.route
        r = u.begin("今天", private, time.time(), [])
        digest = r["sha"]
        u.accept(r, dict(understanding="分享", tools=tools), digest)
        state = dict(route=r, meaning="分享",
                     retrieval=dict(query=query, focus_complete=True, focus=focus or [],
                                    text_sha=digest, group_origin=origin),
                     expression=dict(text_sha=digest, exchange="sharing"))
        u.settle(state, "昨天" if stale else "今天")
        return r

    def test_contact_history_scope_and_silence(self):
        from test_novira.proactive import context as contact
        row = dict(session_id="12", session_kind="private", umo="one:FriendMessage:12")
        hist = Mock()
        hist.turns.return_value = [
            dict(role="user", text="legacy"),
            dict(role="user", text="match", umo=row["umo"]),
            dict(role="user", text="other", umo="two:FriendMessage:12"),
            dict(role="assistant", text="repeat", umo=row["umo"], proactive=True),
        ]
        self.assertTrue(contact.owner_target(row, "12"))
        self.assertFalse(contact.owner_target(row, "13"))
        self.assertFalse(contact.owner_target(dict(row, session_kind="group"), "12"))
        self.assertEqual(contact.chat_lines(hist, row, "12"), ["- 对方：legacy", "- 对方：match"])
        self.assertEqual(contact.chat_lines(None, row, "12"), [])
        self.assertEqual(contact.chat_lines(hist, dict(row, umo="one:GroupMessage:12"), "12"), [])
        self.assertEqual(contact.message("  [skip] ", 2), "")
        self.assertEqual(contact.message("你好", 20), "你好")

    def test_compact_only_for_grounded_social_message(self):
        u = self.route
        r = self.turn([])
        r.update(exchange="settled")
        state = dict(owner_private=True, route=r, expression=dict(context="casual", text_sha=r["sha"]),
                     evidence=dict(relation="new"), retrieval=dict(text_sha=r["sha"]))
        self.assertTrue(u.local_exchange(state,"今天"))
        for change in (dict(selected=["web"]),dict(skip=False),dict(plan_requested=True),
                       dict(exchange="task"), dict(private=False),dict(unverified=True)):
            self.assertFalse(u.local_exchange(dict(state, route=dict(r,**change)), "今天"))
        self.assertFalse(u.local_exchange(dict(state, evidence=dict(relation="follow")), "今天"))
        self.assertFalse(u.local_exchange(state, "昨天"))
        u.add_usage(r, {"total_tokens":32}, 10)
        u.add_usage(r, None, 25)
        u.add_usage(r, {"total_tokens":20}, 7)
        self.assertEqual((r["tokens"]["total_tokens"],r["reply_requests"],r["reply_ms"]), (52,3,42))
        self.assertTrue(r["partial_usage"])

    def test_current_quote_and_scoped_continuation(self):
        from test_novira.turn_understanding import ground

        history = [dict(role="assistant", text="坐车还是步行？")]
        action = dict(anchor="发出了吗", relation="follow", prior="语音：未成功")
        past = dict(anchor="原来选了谁",relation="follow",prior="",exchange="open",
                    material_focus=["memory"],recall_query="原来选了谁")
        self.assertTrue(ground(past,past["anchor"],[])["retrieval_only"])
        self.assertEqual(ground(past,past["anchor"],[])["relation"], "unspecified")
        self.assertIsNone(ground(dict(past,prior="编造"),past["anchor"],[]))
        self.assertIsNone(ground(dict(past,tools=["voice"]),past["anchor"],[]))
        self.assertEqual(ground(action, "发出了吗", history, "语音：未成功")["role"], "action")
        self.assertIsNone(ground(action, "发出了吗", history, "语音：已发出"))
        self.assertIsNone(ground(dict(anchor="坐车"), "到啦", history))
        self.assertIsNone(ground(dict(anchor="第二个", relation="follow", prior="喝茶"), "第二个", history))
        self.assertEqual(ground(dict(anchor="第二个", relation="follow", prior="还是步行"),
                                "第二个", history)["role"], "assistant")
        self.assertNotIn("prior", ground(dict(anchor="到啦", relation="new", prior="坐车"), "到啦", history))
        self.assertEqual(ground(dict(delivery="request", request_quote="念给我听"), "念给我听",
                                history)["anchor"], "念给我听")
        self.assertIsNone(ground(dict(delivery="request", request_quote="念给我听"), "坐车", history))

    def test_planning_gate_and_voice_alignment(self):
        u = self.route
        r = self.turn(["voice", "web"])
        u.align_voice(r, "voice", True)
        self.assertEqual(r["selected"], ["web"])
        self.assertEqual(r["delivery"], "voice")
        self.assertTrue(u.pending_request(r, {"voice_requested": True}))
        self.assertFalse(u.pending_request(r, {}))
        self.assertFalse(u.needs_plan(dict(r, exchange="open")))
        self.assertFalse(u.needs_plan(dict(r, plan_requested=True)))
        self.assertTrue(u.needs_plan(dict(r, exchange="task", plan_requested=True)))
        self.assertFalse(u.needs_plan(dict(r, exchange="task", private=False, plan_requested=True)))
        u.align_voice(r, "voice", False)
        self.assertEqual(r["delivery"], "text")
        self.assertEqual(u.choose(dict(unverified=True), ("speak_aloud", "save_image"), {}, "auto"), ())

    async def test_plan_uses_one_metered_request(self):
        from test_novira import judge_usage, turn_understanding
        from test_novira.reply import decision_plan
        from unittest.mock import AsyncMock
        route = self.turn([])
        state = dict(route=route, meaning="核对预算", facts=["已核对"])
        usage = dict(prompt_tokens=300, completion_tokens=80, total_tokens=380)
        chat = AsyncMock(return_value=Obj(completion_text='{"chosen":"方案二","options":[{"choice":"二","fits":true,"check":"剩余八元"}]}', usage=usage))
        with patch.object(judge_usage, "LOG", self.route.database().with_suffix(".jsonl")):
            await decision_plan.attach(Obj(text_chat=chat), "哪个能去", state, [dict(text="前一个话题")])
            self.assertNotIn("前一个话题", chat.call_args.kwargs["prompt"])
            self.assertEqual(judge_usage.today()["known_tokens"], 380)
            self.assertEqual(route["plan_tokens"], usage)
            self.assertNotIn("plan_estimate", route)
            self.assertEqual(route["plan_status"], "ready")
            self.assertIn("剩余八元", turn_understanding.render(state))
            self.assertEqual(chat.await_count, 1)
            for reply in ("无法解析", '{"needs_plan":false}'):
                trial = dict(route={}, facts=[])
                chat.return_value = Obj(completion_text=reply)
                await decision_plan.attach(Obj(text_chat=chat), "哪个能去", trial, [])
                self.assertNotIn("plan", trial)
                self.assertGreater(trial["route"]["plan_estimate"], 0)
            self.assertEqual(judge_usage.today()["estimated_calls"], 2)

    def test_status_only_immediate_private_reply(self):
        from test_novira.reply import action_status as status
        last = dict(role="assistant", action_scope="s", action_status={"voice":"failed"}, session_kind="private")
        self.assertIn("未成功", status.previous([last], "s", set()))
        self.assertFalse(status.previous([last], "other", set()))
        self.assertFalse(status.previous([last], "s", {"voice"}))
        self.assertFalse(status.previous([last,dict(role="user")], "s", set()))
        self.assertFalse(status.previous([dict(last, session_kind="group")], "s", set()))
        media = {}
        self.assertEqual(status.explain(["voice"], media), "这次没发语音。")
        self.assertEqual(status.snapshot(media), {"voice":"idle"})
        self.assertEqual(status.snapshot(dict(receipts={"draw":True})), {"draw":"accepted"})

    def test_ordinary_turn_and_real_recall(self):
        self.assertTrue(self.turn([])["skip"])
        self.assertFalse(self.turn([], query="影院")["skip"])
        self.assertFalse(self.turn([], focus=["memory"])["skip"])
        self.assertFalse(self.turn([], origin=True)["skip"])
        self.assertFalse(self.turn(["history"])["skip"])
        self.assertNotIn("skip", self.turn([], private=False))
        self.assertNotIn("skip", self.turn([], stale=True))

    def test_archive_is_private_and_independent_of_other_tools(self):
        u = self.route
        keep = ("search_chat_archive", "look_up", "persona_change")
        for private, archive, expected in [
            (True, True, keep[:2]), (True, False, keep[1:2]),
            (True, "false", keep[1:2]), (False, True, keep[1:2]),
        ]:
            r = u.begin("记录", private, time.time(), [])
            u.accept(r, dict(understanding="查资料", tools=["web"], archive_request=archive), r["sha"])
            u.settle(dict(route=r, meaning="查资料"), "记录")
            self.assertEqual(u.choose(r, keep, {}, "auto"), expected)
        self.assertEqual(u.choose(self.turn(["history"], private=False), keep, {}, "auto"), ())

    def test_transfer_and_voice_respect_offered_tools(self):
        u = self.route
        from test_novira.reply import voice_choice as vc
        keep = ("schedule_followup", "speak_aloud", "persona_change")
        r = self.turn(["cross_chat", "voice"])
        self.assertEqual(u.choose(r, keep, {}, "voice"), keep[:1])
        self.assertEqual(u.choose(r, keep[1:], {}, "voice"), ())
        self.assertEqual(u.choose(self.turn(["persona"]), keep, {}, "auto"), keep[-1:])
        self.assertEqual(u.choose(self.turn([]), keep, {}, "auto"), ())
        self.assertEqual(vc.reconcile_mode("auto", self.turn(["voice"])), "auto")
        self.assertEqual(vc.reconcile_mode("auto", self.turn([])), "text")
        self.assertEqual(vc.reconcile_mode("auto", self.turn(["persona"])), "text")
        self.assertEqual(vc.reconcile_mode("voice", self.turn([])), "voice")
        self.assertEqual(vc.reconcile_mode("auto", {"mode": "standard", "selected": []}), "auto")
        self.assertFalse(u.delivery_hint(r))
        u.offered(r, Obj(tools=[Obj(name=keep[0])], openai_schema=lambda: [{}]))
        self.assertEqual(r["available"], [keep[0]])
        hint = u.delivery_hint(r)
        self.assertIn(keep[0], hint)
        self.assertEqual(len(hint), r["delivery_chars"])

    def test_transfer_settings_cannot_silently_lose_group_limits(self):
        from test_novira.reply.config import load_config
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "reply_config.json"
            for bad in ("{", "[]"):
                cfg.write_text(bad, encoding="utf8")
                with self.assertRaises(ValueError):
                    load_config(cfg, strict=True)
                self.assertIsInstance(load_config(cfg), dict)
            cfg.write_text('{"group_allow":["67890"]}', encoding="utf8")
            self.assertEqual(load_config(cfg, strict=True)["group_allow"], ["67890"])

    async def test_followup_queue_and_permission_boundaries(self):
        import re
        from test_novira import followup
        tree = ast.parse((ROOT / "main.py").read_text("utf8"))
        methods = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and n.name in ("schedule_followup", "_followup_target")]
        from test_novira import coordination
        ns = dict(__package__="test_novira", re=re, time=time, logger=Mock(), _coord=coordination)
        exec(compile(ast.Module(body=methods, type_ignores=[]), "main.py", "exec"), ns)
        obj = Obj(config={"owner_id": "12"}, _bool=Mock(return_value=True),
                  _followup_policy=Mock(return_value=(True, "")),
                  _owner_private_umo=lambda e: "bot:FriendMessage:12")
        obj._followup_target = lambda e, target: ns["_followup_target"](obj, e, target)
        ev = Obj(is_private_chat=Mock(return_value=True), unified_msg_origin="bot:FriendMessage:12",
                 get_sender_id=Mock(return_value="12"))
        cfg = Obj(load_config=Mock(return_value={"group_allow": ["67890"]}))

        async def ask(target, text="到家了"):
            return await ns["schedule_followup"](obj, ev, target, text)

        with patch.object(followup, "enqueue", return_value={"id": "q"}) as enqueue, \
                patch.dict(sys.modules, {"reply.config": cfg}):
            for t in ("", "owner", "54321", "67890或54321", "67890.0"):
                await ask(t)
            await ask("67890", " ")
            ev.get_sender_id.return_value = "99"
            await ask("67890")
            ev.get_sender_id.return_value = "12"
            obj._bool.return_value = False
            await ask("67890")
            obj._bool.return_value = True
            obj._followup_policy.return_value = (False, "安静")
            self.assertEqual(await ask("67890"), "安静")
            obj._followup_policy.return_value = (True, "")
            cfg.load_config.side_effect = OSError()
            await ask("67890")
            cfg.load_config.side_effect = None
            cfg.load_config.return_value = {"group_allow": None}
            await ask("67890")
            cfg.load_config.return_value = {"group_allow": ["67890"]}
            enqueue.assert_not_called()
            self.assertIn("等待发送", await ask("67890"))
            self.assertEqual(enqueue.call_args.args, ("bot:GroupMessage:67890", "到家了"))
            self.assertEqual(ev._novira_followup_queued, "q")
            ev.is_private_chat.return_value = False
            ev.unified_msg_origin = "bot:GroupMessage:67890"
            receipt = await ask("owner")
            self.assertIn("等待发送", receipt)
            self.assertNotIn("到家了", receipt)
            self.assertEqual(enqueue.call_args.args, ("bot:FriendMessage:12", "到家了"))
            self.assertEqual(enqueue.call_count, 2)

    def test_invalid_tools_and_late_decision(self):
        u = self.route
        allowed = ("look_up", "mark_busy")
        for invalid in (None, ["web", {}], ["unknown"], "web"):
            r = self.turn(invalid)
            self.assertEqual(u.choose(r, allowed, {}, "auto"), allowed)
        r = self.turn(["web"])
        u.accept(r, dict(understanding="忙", tools=["busy"]), r["sha"])
        self.assertEqual(u.choose(r, allowed, {}, "auto"), ("look_up",))
        self.assertEqual(u.choose(self.turn([]), allowed, {}, "auto"), ())

    def test_allowed_intersection_and_voice(self):
        u = self.route
        allow = ("look_up", "speak_aloud", "send_meme", "draw_image")
        r = self.turn(["voice", "web", "history"])
        self.assertEqual(u.choose(r, allow, {}, "text"), ("look_up",))
        self.assertEqual(u.choose(r, allow, {}, "auto"), allow[:2])
        media = dict(plan=dict(actions=[dict(op="draw")]), outcomes=[dict(op="send_meme", ok=True)])
        self.assertEqual(u.choose(self.turn(["meme"]), allow, media, "auto"), ("draw_image",))
        self.assertEqual(u.choose(self.turn([]), (), media, "auto"), ())

    def test_disabled_options(self):
        u = self.route
        u.configure(u.scope(), dict(tools=False, recall=False, record=False, card=False))
        r = self.turn([])
        self.assertEqual(r["mode"], "standard")
        self.assertNotIn("skip", r)
        self.assertEqual(u.card_for("完整人设", r), "完整人设")
        self.assertEqual(r["text"], "")
        u.persist(dict(route=r), {})
        self.assertEqual(u.overview(r["key"])["turns"], [])

    def test_card_fingerprint(self):
        u = self.route
        from test_novira.reply import understanding_profile as profile
        card = "她热爱自然，喜欢爬山，心细但并不事事都要追问。"
        path = u.database().with_name("card.json")
        path.write_text(json.dumps(dict(profile=card, fingerprint=profile._fingerprint("原人设"))), "utf8")
        with patch.object(profile, "FILE", path):
            r = self.turn([])
            self.assertEqual(u.card_for("原人设", r), card)
            self.assertEqual(u.card_for("新人设", r), "新人设")
            self.assertEqual(r["identity"], "full")

    def test_local_privacy_and_epoch(self):
        u = self.route
        r = self.turn([], private=False)
        state = dict(route=r, meaning="秘密", evidence={"anchor":"秘密"}, retrieval=dict(query="秘密"))
        u.persist(state, {})
        rec = u.overview(r["key"])["turns"][0]
        self.assertFalse(rec["text"])
        self.assertNotIn("秘密", str(rec))
        self.assertFalse(u.overview("other")["turns"])
        u.configure(r["key"], {}, clear=True)
        u.persist(state, {})
        self.assertFalse(u.overview(r["key"])["turns"])
        with self.assertRaises(ValueError):
            u.configure(r["key"], dict(tools="false"))

    def test_retention(self):
        u = self.route
        r = self.turn([])
        for i in range(82):
            u.persist(dict(route=dict(r, at=i)), {})
        rows = u.overview(r["key"])["turns"]
        self.assertEqual([row["at"] for row in rows], list(range(81, 1, -1)))
        with closing(sqlite3.connect(u.database())) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM turns").fetchone()[0], 80)

    async def test_call_tracking_is_local(self):
        async def handler(arg):
            yield arg
        u = self.route
        r = self.turn(["web"])
        original = Obj(handler=handler, name="look_up")
        wrapped = u.observe(original, r)
        u.offered(r, Obj(tools=[wrapped], openai_schema=lambda: [{"name": "look_up"}]))
        self.assertGreater(r["schema"], 0)
        self.assertEqual(r["calls"], [])
        self.assertIs(original.handler, handler)
        self.assertEqual([s async for s in wrapped.handler("ok")], ["ok"])
        self.assertEqual(r["calls"], ["look_up"])
        self.assertFalse(r["results"])



class ActivityScenes(unittest.IsolatedAsyncioTestCase):
    """Replay sleep, delivery and competing timers using no host, accounts or network."""

    @classmethod
    def setUpClass(cls):
        tree = ast.parse((ROOT / "main.py").read_text("utf8"))
        cls.methods = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and n.name in ("_contact_allowed", "_deliver_contact", "_sleep_greeting_tick")]

    def setUp(self):
        import asyncio
        from unittest.mock import AsyncMock
        from test_novira import coordination as c, sleep_cycle as sl
        self.c, self.sl = c, sl
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = self.home / "memory.db"
        self.at = datetime(2026, 12, 20, 11).timestamp()
        self.now = self.at
        self.energy = Obj(_last_wake_ts=lambda t: self.at)
        self.files = Obj(PLUGIN_DATA_DIR=self.home)
        for p in (patch.dict(sys.modules, {"energy": Obj(model=self.energy), "paths": self.files,
                    "proactive.config": Obj(load_live_config=lambda: dict(enabled=True, send_enabled=True))}),
                  patch.object(c.route, "database", return_value=self.home / "turns.db"),
                  patch.object(c.contact, "_file", return_value=self.home / "contact.json"),
                  patch.object(sl, "_now_mode", return_value="clear"),
                  patch.object(sl, "settings", return_value={"wake_greeting_jitter_minutes": 0}),
                  patch.object(c, "time", Obj(time=lambda: self.now))):
            p.start()
            self.addCleanup(p.stop)
        self.key = c.route.scope()
        self.umo = "bot:FriendMessage:12"
        (self.home / "last_umo.json").write_text(json.dumps(dict(umo=self.umo, at=self.at)), "utf8")
        ns = dict(__package__="test_novira", _coord=c, time=c.time, logger=Mock(),
                  _sharing=Obj(resolve=lambda p: {}), _co=Obj(uses=lambda *args: True),
                  MessageChain=Mock(), asyncio=asyncio, os=os, json=json)
        exec(compile(ast.Module(body=self.methods, type_ignores=[]), "main.py", "exec"), ns)
        self.plugin = Obj(store=Obj(db_path=self.db), config={"owner_id": "12"},
                          _bool=lambda *args: True, _energy_layer_enabled=lambda: True,
                          _note_own_line=Mock(), _sleep_greeting_line=AsyncMock(return_value="早"),
                          context=Obj(send_message=AsyncMock(return_value=True)))
        p = self.plugin
        p._last_owner_input = lambda: getattr(p, "_incoming_at", 0)
        for m in self.methods:
            setattr(p, m.name, ns[m.name].__get__(p))
        self.send = p.context.send_message

    def state(self):
        self.c.heartbeat(self.plugin, True)
        return self.c.snapshot(self.key, "12", self.db, self.now)

    def wake(self):
        self.sl._add(self.db, self.at - 8 * 3600, self.sl.SLEEP, "observed")
        self.sl._add(self.db, self.at, self.sl.WAKE, "observed")

    async def test_1100_poke_then_1714_user_wakes(self):
        from test_novira import turn_understanding
        self.wake()
        self.sl._add(self.db, self.at, self.sl.POKE)
        self.c.contact.marked("12", "poke", self.now)
        self.now += 374 * 60
        self.c.contact.understand("12", "我醒了", dict(contact_state="back", contact_quote="我醒了"), self.now)
        facts = turn_understanding.capture(self.db, self.now, owner_private=True)
        self.assertIn("6 小时 14 分", "".join(facts["facts"]))
        self.assertIn("对方醒来不代表你刚醒", facts["wake_reference"])
        self.assertNotIn("wake_reference", turn_understanding.capture(
            self.db, self.now, owner_private=True, sleep_enabled=False))
        self.assertNotIn("对方醒来不代表你刚醒", turn_understanding.capture(
            self.db, self.at + 60, owner_private=True)["wake_reference"])
        self.assertEqual(facts["sleep_minutes"], 480)
        self.assertFalse(await self.plugin._sleep_greeting_tick({}))
        self.plugin._sleep_greeting_line.assert_not_awaited()
        self.send.assert_not_awaited()
        self.assertEqual(self.state()["wake"], "opened")

    def test_baseline_late_boot_and_day_rollover(self):
        sl = self.sl
        self.assertEqual(self.state()["actions"], [])
        self.assertFalse(self.db.exists())
        sl.observe(self.db, self.at)
        self.assertFalse(sl.want_wake_greeting(self.db, self.at, "12"))
        sl._add(self.db, self.at + 7200, sl.WAKE, "observed")
        self.assertEqual(sl.wake_status(self.db, self.at + 7201, "12"), "expired")
        self.at += 86400
        self.wake()
        self.assertTrue(sl.want_wake_greeting(self.db, self.at, "12"))
        self.assertFalse(sl.want_wake_greeting(self.db, self.at + 1800, "12"))
        self.assertFalse(sl.want_wake_greeting(self.db, self.at + 86400, "12"))

    def test_only_owner_private_conversation_closes_wake(self):
        self.wake()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE chat_archive(at,session_id,session_kind,role)")
            for session, kind in (("12", "group"), ("77", "private")):
                db.execute("INSERT INTO chat_archive VALUES(?,?,?,'user')", (self.now, session, kind))
            db.commit()
            self.assertEqual(self.state()["wake"], "ready")
            db.execute("INSERT INTO chat_archive VALUES(?,'12','private','assistant')", (self.now,))
        self.assertEqual(self.state()["wake"], "talked")
        self.assertFalse(self.plugin._contact_allowed("wake"))

    async def test_jitter_reserves_opening_and_receipt_survives_restart(self):
        self.wake()
        p = self.plugin
        with patch.object(self.sl, "_daily_offset", return_value=-7):
            for reason in ("wake", "poke", "ordinary", "follow", "miss"):
                self.assertFalse(p._contact_allowed(reason))
            self.now += 420
            self.assertTrue(await p._sleep_greeting_tick({}))
        del p._wake_asked_at
        self.assertFalse(await p._sleep_greeting_tick({}))
        self.assertEqual(self.state()["wake"], "greeted")
        self.send.assert_awaited_once()

    async def test_silence_is_not_a_receipt_or_an_invitation_to_poke(self):
        self.wake()
        self.plugin._sleep_greeting_line.return_value = "不说了"
        self.assertFalse(await self.plugin._sleep_greeting_tick({}))
        del self.plugin._wake_asked_at
        self.assertEqual(self.state()["wake"], "declined")
        self.assertFalse(self.plugin._contact_allowed("poke"))
        self.assertNotIn("last_out", self.c.contact.read("12"))
        self.send.assert_not_awaited()

    async def test_incoming_during_composition_and_sleep_transition(self):
        self.wake()
        p = self.plugin
        async def incoming(*args):
            self.now += 2
            with self.c.dialogue(p, True):
                self.assertTrue(self.state()["active"])
                self.assertFalse(p._contact_allowed("ordinary"))
            return "早"
        p._sleep_greeting_line.side_effect = incoming
        self.assertFalse(await p._sleep_greeting_tick({}))
        self.assertFalse(self.state()["active"])
        self.sl._now_mode.return_value = "asleep"
        self.assertFalse(await p._deliver_contact(self.umo, [], "ordinary", self.now))
        self.send.assert_not_awaited()
        due = {"owner": "12"}
        with patch.dict(sys.modules, {"busy_state": Obj(due_call=lambda: due)}):
            self.assertTrue(await p._deliver_contact(self.umo, [], "reminder", due))
            self.assertFalse(await p._deliver_contact("bot:GroupMessage:12", [], "reminder", due))
        self.send.assert_awaited_once()

    async def test_sleep_message_guard_and_receipt(self):
        p = self.plugin
        p._contact_allowed = lambda *args: True
        with patch.object(self.c,"wake",return_value="talked"), patch.object(
            self.sl,"want_sleep_greeting",return_value=True):
            p._sleep_greeting_line.return_value = "我要去休息了，九点见～"
            self.assertFalse(await p._sleep_greeting_tick({}))
            self.assertFalse(await p._sleep_greeting_tick({}))
            p._sleep_greeting_line.assert_awaited_once()
            self.send.assert_not_awaited()
            p._note_own_line.assert_not_called()
            self.assertIsNone(self.sl._last(self.db,self.sl.SLEEP_MSG))
            self.now += 86400
            p._sleep_greeting_line.return_value = "我先睡啦"
            self.assertTrue(await p._sleep_greeting_tick({}))
            p._note_own_line.assert_called_once_with(self.umo, "我先睡啦", greeting="sleep")
            self.assertEqual(self.sl._last(self.db,self.sl.SLEEP_MSG)["note"],"sent")

    async def test_failed_transport_no_fake_greeting_and_disabled_layer(self):
        self.wake()
        self.send.return_value = False
        p = self.plugin
        self.assertFalse(await p._sleep_greeting_tick({}))
        self.assertEqual(self.state()["wake"], "ready")
        self.assertEqual(self.state()["actions"][0]["outcome"], "unconfirmed")
        self.assertNotIn("last_out", self.c.contact.read("12"))
        p._energy_layer_enabled = lambda: False
        self.sl._now_mode.return_value = "asleep"
        self.assertTrue(p._contact_allowed("ordinary"))
        self.assertFalse(p._contact_allowed("wake"))

    async def test_signature_before_and_after_generation(self):
        from unittest.mock import AsyncMock
        from test_novira.abilities import scheduler, automatic
        update = AsyncMock(return_value=(True, "ok"))
        runtime = Obj(store=Obj(kv_get=AsyncMock(return_value=[]), kv_set=AsyncMock()))
        service = Obj(config={"enabled": True, "qq_extra": {"signature_auto_update": True}},
                      ext=Obj(set_signature=update), runtime=runtime)
        async def run():
            return await scheduler.run_once(service, guard=self.c.Automatic(self.plugin), now=self.now)
        with patch.object(scheduler, "last_run", return_value=0), patch.object(scheduler, "_log"), \
                patch.object(scheduler, "_affect_now", return_value={}), \
                patch.object(scheduler, "_signature_decision", new_callable=AsyncMock) as decide, \
                patch.object(scheduler, "mark_run") as mark:
            self.sl._now_mode.return_value = "asleep"
            await run()
            decide.assert_not_awaited()
            self.assertTrue(automatic.allowed("signature"))
            self.sl._now_mode.return_value = "normal"
            async def crossed(*a):
                self.sl._now_mode.return_value = "asleep"
                return {"action":"update", "text":"x", "reason":"x"}
            decide.side_effect = crossed
            await run()
            decide.assert_awaited_once()
            update.assert_not_awaited()
            mark.assert_not_called()
            self.sl._now_mode.return_value = "normal"
            decide.side_effect = None
            decide.return_value = {"action":"update", "text":"x", "reason":"x"}
            await run()
            update.assert_awaited_once()
            mark.assert_called_once_with("signature")

    async def test_no_public_post_if_interrupted_during_composition(self):
        from unittest.mock import AsyncMock
        from test_novira.abilities import automatic, qzone_daily
        bridge = Obj(publish=AsyncMock(return_value={"ok": True}))
        async def compose(*args):
            self.now += 3
            with self.c.dialogue(self.plugin, True):
                pass
            return "test"
        daily = Obj(_bridge=lambda: bridge, load_recent=AsyncMock(), load_names=AsyncMock(),
                    materials=AsyncMock(return_value=["test"]), compose=compose, safe=lambda text: True,
                    config=Obj(bool=lambda *a: False), _state=AsyncMock(return_value={}), store=Obj(kv_set=AsyncMock()),
                    _state_key=lambda day: day, _remember_material=AsyncMock())
        token = automatic.current.set(self.c.Automatic(self.plugin))
        try:
            result = await qzone_daily.QzoneDaily.post_now(daily)
            self.assertTrue(result["deferred"])
            bridge.publish.assert_not_awaited()
            daily.store.kv_set.assert_not_awaited()
        finally:
            automatic.current.reset(token)
        result = await qzone_daily.QzoneDaily.post_now(daily, reason="manual")
        self.assertTrue(result["ok"])
        bridge.publish.assert_awaited_once()

    def test_boot_after_missed_transition_is_not_a_measured_sleep(self):
        from test_novira import turn_understanding as facts
        self.sl._add(self.db, self.at - 8 * 3600, self.sl.SLEEP, "observed")
        self.now += 6 * 3600
        self.assertIsNone(self.sl.observe(self.db, self.now))
        self.assertEqual(self.state()["wake"], "no_wake")
        self.assertNotIn("sleep", facts.capture(self.db, self.now, owner_private=True)["sources"])
        self.assertFalse(self.plugin._contact_allowed("wake"))

    async def test_generation_expires_and_quiet_respected(self):
        self.wake()
        self.now += 1799
        async def delayed(*args):
            self.now += 2
            return "hello"
        self.plugin._sleep_greeting_line.side_effect = delayed
        self.assertFalse(await self.plugin._sleep_greeting_tick({}))
        self.send.assert_not_awaited()
        self.c.contact.understand("12", "安静", dict(contact_state="quiet", contact_quote="安静"), self.now)
        self.assertFalse(self.plugin._contact_allowed("ordinary"))
        self.assertEqual(self.state()["block"], "quiet")

    def test_history_is_bounded_scoped_and_optional(self):
        for i in range(126):
            self.c.log("reply", "sent", key=self.key, now=self.at + i)
        for i in range(3):
            self.c.log("post", "deferred", "asleep", key=self.key, now=self.at + 150 + i)
        data = self.state()["actions"]
        self.assertEqual(len(data), 120)
        self.assertEqual(data[1]["action"], "reply")
        self.assertEqual(set(data[0]), {"action", "at", "outcome", "cause"})
        self.c.log("wake", "accepted", key="other")
        self.c.route.configure(self.key, {}, clear=True)
        self.assertEqual(self.state()["actions"], [])
        self.c.route.configure(self.key, {"record":False})
        self.c.log("reply", "sent")
        self.assertEqual(self.state()["actions"], [])
        self.assertEqual(len(self.c.snapshot("other", "12", self.db, self.now)["actions"]), 1)



if __name__ == "__main__":
    unittest.main()
