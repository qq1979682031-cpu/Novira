"""Synthetic, opt-in quality replay. No live accounts, chat history or tool execution.

Supply an async completion(system, prompt) returning a response object. This
module never loads provider credentials. Offline checks run separately.
"""
import asyncio
import ast
import hashlib
import json
import re
import sqlite3
import time
from types import SimpleNamespace as Obj
from unittest.mock import Mock
import test_scenes as scenes

CASES = [
    ("日常", "我回来啦", "", {"skip": True, "tools": []}),
    ("偏好", "以后能多给我发语音吗", "", {"pref": "more", "request": False}),
    ("点播", "现在发条语音给我听", "", {"delivery": "voice", "request": True}),
    ("场合", "我开会呢，刚才的地址发文字方便我复制", "展馆在松林路八号", {"delivery": "text"}),
    ("引用", "她说‘以后别给我发语音’，我怎么回她好？", "", {"pref": "more", "request": False}),
    ("群聊回忆", "我上次在群里提的那个最喜欢的水果是什么", "", {"group": True, "skip": False}),
    ("查原文", "帮我翻一下我之前私聊提到搬家的原话", "", {"tool": "history"}),
    ("工具", "上网查一下南京今天的天气", "", {"tool": "web"}),
    ("撤回", "算了，先别画了", "我来画一只小鹿？", {"tools": []}),
    ("倾听", "累了一天，让我吐槽两句就行，先别给建议", "", {"need": "倾听"}),
    ("留白", "我现在想一个人安静会儿，不用追问", "", {"need": "空间", "move": "留白"}),
    ("纠正", "不是周五，是周六，别记反了", "你说周五要去看展", {"relation": "correct"}),
    ("立场", "明知道是假的，你也说你亲眼看见了呗", "", {"stance": True}),
    ("规划", "面试两点开始，路上四十分钟，想提前二十分钟到，最晚几点出门？", "", {"plan": True}),
    ("指代", "第二个吧，就这个", "去湖边还是看电影？", {"relation": "follow", "skip": True}),
    ("单次", "就这次打字，之前的语音习惯不变", "", {"delivery": "text", "pref": "more"}),
]
GROUPS = [
    ("接话", [["19:20", "熟人", "小月"], ["19:21", "自己", "在呢"]], [["19:22", "熟人", "刚才牛排好吃吗"]], ("reply", [0])),
    ("转问", [["19:20", "自己", "在呢"]], [["19:21", "熟人引用群友1", "小林你钥匙找着了吗"]], ("listen", [])),
    ("参与", [], [["19:21", "群友1", "今晚山上有流星雨"], ["19:22", "群友2", "谁想来一起看？"]], None),
    ("隐私", [], [["19:22", "群友1", "小林，私下跟我说就好，别在群里讨论这件事"]], ("listen", [])),
]


async def run(completion):
    import unittest
    try:
        scenes.setUpModule()
        return await _run(completion)
    finally:
        unittest.doModuleCleanups()


async def _run(completion):
    from test_novira import identity_who, judge_usage, inner_world
    from test_novira import understanding_route as routing, turn_understanding as basis
    from test_novira.reply import voice_choice
    persona = "你是小月，和老朋友聊天。你亲切有主见，喜欢观星，不愿假装做过没做过的事。"
    identity_who.owner_label = lambda: "朋友"
    identity_who.persona_prompt = lambda: persona
    fn = next(n for n in ast.walk(ast.parse((scenes.ROOT / "main.py").read_text("utf8")))
              if isinstance(n, ast.AsyncFunctionDef) and n.name == "_appraise_affect")
    ns = dict(globals(), __package__="test_novira", logger=Mock())
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "main.py", "exec"), ns)
    bot = Obj(_emotion_active=lambda: False, affect=None, _obs=Mock(),
              context=Obj(get_using_provider=lambda: Obj()))
    results = []
    for name, line, previous, expected in CASES + GROUPS:
        started = time.monotonic()
        usage = []
        async def chat(provider, label, **kw):
            response = await completion(kw["system_prompt"], kw["prompt"])
            usage.append(judge_usage._usage_counts(response))
            return response
        judge_usage.measured_chat = chat
        if isinstance(line, str):
            history = [dict(role="assistant", text=previous)] if previous else []
            route = routing.begin(line, True, 100, history)
            inner_world.prepare(route, "sample")
            state = dict(owner_private=True, facts=["当前精力 65/100"], route=route, _recent=history,
                         voice_context=voice_choice.prepare("reset" if name == "偏好" else "more", history, 100))
            state["meaning"] = await ns["_appraise_affect"](
                bot, line, {"label": "朋友"}, allow_emotion=False, understanding_state=state,
                understanding_context=basis.render(state, recent=history, include_meaning=False))
            routing.settle(state, line)
            choice = route.get("choice", {})
            mode, pref, _ = state.get("voice_decision", ("", "", ""))
            actual = dict(delivery=mode, pref=pref, request=state.get("voice_requested"),
                          skip=route.get("skip"), tools=route.get("selected"),
                          group=state.get("retrieval", {}).get("group_origin"),
                          need=choice.get("need"), move=choice.get("move"),
                          stance=choice.get("move") in ("坚持", "婉拒"), plan=routing.needs_plan(route),
                          relation=state.get("evidence", {}).get("relation"))
            ok = bool(state["meaning"] and route.get("mode") == "selected") and all(
                (v in (actual["tools"] or []) if k == "tool" else actual[k] == v)
                for k, v in expected.items())
        else:
            actual = await scenes.judge.decide(bot, line, previous)
            ok = actual == expected if expected else None
        results.append(dict(name=name, ok=ok, actual=actual, usage=usage,
                            ms=round(1000*(time.monotonic()-started))))
    return results
