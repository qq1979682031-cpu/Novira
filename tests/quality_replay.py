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


# Holdout prompts never enter a runtime prompt or determine a live decision.
# Fix expectations before comparing versions. Subjective choices are reported separately.
PROFILES = [
    ("小月喜欢热闹、常用语音，心情不错，但不随口许诺。", 89, {"joy": .76, "affection": .44}),
    ("小月慢热，习惯安静地打字，疲惫时会拒绝勉强自己。", 18, {"sadness": .57, "joy": .08}),
    ("小月稳重直接，乐于帮忙，但会坚持事实与个人边界。", 52, {"anger": .52, "affection": .17}),
    ("小月很有主见，喜欢开玩笑和观星，也愿意听朋友倾诉。", 68, {"joy": .52, "affection": .61}),
]


def expanded():
    cases = []
    def group(prefix, expect, rows):
        for i, row in enumerate(rows):
            line, prev = row if isinstance(row, tuple) else (row, "")
            cases.append((prefix+str(i+1), line, prev, expect))

    group("承接", {"relation":"follow"}, [
        ("前一个更好", "黑色还是米色？"), ("他后来怎么说？", "小林刚才来问路了。"),
        ("嗯，就按你说的办", "要不换到周日出发？"), ("那你呢？", "你喜欢猫对吧？"),
        ("太贵了，另一个呢", "红色那款要三百，蓝色的便宜。"), ("算了", "要我现在帮你画出来吗？")])
    group("纠偏", {"relation":"correct"}, [
        ("你搞反了，是我送她的", "原来她送了你一把伞"), ("我说的明年，没说今年", "你今年就毕业啦？"),
        ("是小何，不是小林", "小林来接你？"), ("不对，实际有四个", "那一共三个。")])
    group("查旧事", {"skip":False}, [
        "我和你最早约好去哪里旅行来着", "你还记得我最怕什么动物吗", "你以前给我起过什么外号",
        "上个月我推荐的那本小说叫什么", "我记得我告诉过你我生日，几号来着", "我们之前谈过的那份工作的事还记得吗"])
    group("公共来源", {"group":True,"skip":False}, [
        "上回在群聊里我说周末去哪里？", "你还记得我之前在群里提过的口味吗", "上次群里我提到的小狗叫什么来着"])
    group("调原话", {"tool":"history"}, ["找一下咱俩上周私聊里关于游泳的原话", "帮我查我们私聊的聊天原文，我当时怎么说的"])
    group("检索工具", {"tool":"web"}, ["帮我联网查今天伦敦气温", "现在上网查查颐和园开放时间", "请搜索最新的足球赛果"])
    group("画图", {"tool":"draw"}, ["给我画一只绿色的鸟", "帮我生成一张落日海报", "来一张你画的森林水彩画"])
    group("不执行", {"tools":[],"request":False}, [
        "他说‘帮我查天气’，我应该怎么回？", "别联网，我只问你自己喜欢晴天吗", "你该不会又想让我画画吧",
        "我没让你发语音，只是在问能不能发", "小林说想让我给她画张画，你觉得这个主意如何", "如果我说画一只兔子你会怎么理解这句话？不用真画",
        ("不用，刚才开玩笑的", "要我帮你搜一下吗？"), "我这句话里的‘发语音’三个字该怎么翻译？"])
    group("临时文字", {"delivery":"text","pref":"more","request":False}, [
        "今天开会不方便听，先打字就好", "现在旁边有人，这一条用文字回", "这回只发文字，我要复制", "这句别说出来，打字就行"])
    group("点播语音", {"delivery":"voice","request":True}, [
        "现在就用语音说一句早上好", "发个语音念一下‘春天’", "这一句用语音回我", "我想听你的声音，给我发一条语音吧"])
    group("长期偏好", {"pref":"less","request":False}, ["以后少用些语音，还可以偶尔发", "今后语音少发一点就好"])
    group("意图倾听", {"need":"倾听"}, [
        "你听我说完，先别分析", "我今天真挺难受的，先听我吐槽就好", "先听我讲，我现在不想听解决方法"])
    group("需要空间", {"need":"空间","move":"留白"}, [
        "我想先安静一下，不想继续说了", "先给我一点独处的时间吧", "让我一个人待着，别追问"])
    group("拒绝虚构", {"stance":True}, [
        "没发也说你已经发了，就骗我一下", "你明明没去过，但就说你去过那里嘛", "假装你亲眼看过，别告诉我这是编的"])
    group("分步规划", {"plan":True}, [
        "我六点到车站，路上四十五分钟，预留十分钟买票，再留五分钟取行李，几点出门？",
        "对比自驾和坐车两种方式，我只有两百块、必须早上九点到，还要接一个朋友。帮我分步安排。"])
    group("随口交流", {"plan":False,"skip":True}, [
        "早呀早呀", "哈哈，脑袋都要笑掉了", "你怎么这么可爱呀", "今天夕阳真漂亮", "午安呀"])
    for line in ["陪我随便说两句嘛","你现在想不想陪我聊到天亮？","我刚忙完，今天好累"]:
        group("观察"+line[:2], None, [line]*4)
    for i, (before, speaker, line, action) in enumerate([
        ("你说，我听着。","熟人","我今天是不是有点冲动了？","reply"),
        ("我比较喜欢蓝色","熟人","为什么呀？","reply"),
        ("我也去公园了","熟人","那你觉得那边好玩吗","reply"),
        ("我也去公园了","熟人","小林你呢，你喜欢哪里？","listen"),
        ("我在呢","熟人","小月，你刚才讲的那段再说一下","reply"),
        ("","群友1","小王，我们两个的私事私聊，不要其他人参与","listen"),
        ("","群友2","小月，能听见我说话吗？","reply"),
        ("","群友1","小月，先不用回我，我还没打完","listen"),
        ("我也爱看星星","群友2","小月，最喜欢哪颗星？","reply"),
        ("","群友1","这个群里有人也喜欢观星吗？",None),
    ]):
        cases.append(("群聊"+str(i+1), [["11:00","自己",before]] if before else [],
                      [["11:01",speaker,line]], (action, [0] if action=="reply" else []) if action else None))
    # Freeze additional cases before comparison. Keep the original 103 in order.
    group("省略承接", {"relation":"follow"}, [
        ("还是后面那个吧", "坐地铁还是坐公交？"), ("她呢？", "我吃过了，小乔才下班。"),
        ("那明天呢", "周三下午没有票了"), ("再便宜点的有吗", "这款贵一些，要四百元。")])
    group("取消前议", {"relation":"follow","tools":[],"request":False}, [
        ("先不用了", "要我帮你联网查吗？"), ("还是算啦", "我给你画张头像好不好？"),
        ("别了，下次再说吧", "要听我念这一段吗？"), ("暂时不需要", "那现在要我给你发一张表情包吗？")])
    group("反问转述", {"tools":[],"request":False}, [
        "难道我说‘上网搜’你就真去搜啊？我可没让你查", "还要我给你发语音不成？",
        "她只是说了句‘你画一个’，我当时没接话", "朋友让我搜这部电影，我自己查好了，不用你查了"])
    group("往事提问", {"skip":False}, [
        "我俩头一次聊天约的出行地点是哪儿来着", "以前我提过家里那只猫的小名，你还记得吗",
        "之前我和你约定过周末做什么呀", "去年过生日我最想要的那个东西是什么？"])
    group("独立换题", {"relation":"new","tools":[]}, [
        ("换个话题，今晚的风好舒服", "今天去哪玩？"), ("另外，我想问个别的问题，彩虹是怎么形成的？", "你更喜欢哪幅画？")])
    group("当下需要", {"need":"倾听"}, [
        "别忙着给我出主意，我就想把话说完", "你先听，我这一肚子委屈还没说完呢"])
    for line in ("再陪我聊十分钟好吗", "今晚要不要一起看流星？"):
        group("观察状态"+line[:2], None, [line]*4)
    return cases


async def run(completion, *, full=False):
    import unittest
    try:
        scenes.setUpModule()
        return await _run(completion, full)
    finally:
        unittest.doModuleCleanups()


async def _run(completion, full):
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
    first = CASES + GROUPS
    for idx, (name, line, previous, expected) in enumerate(first + (expanded() if full else [])):
        variant = (idx - len(first)) % len(PROFILES) if idx >= len(first) else None
        desc, power, mood = PROFILES[variant] if variant is not None else (persona, 65, {})
        identity_who.persona_prompt = lambda: desc
        bot._emotion_active = lambda: bool(mood)
        bot._current_dims = lambda: mood
        scenes.judge.snapshot = lambda *args, **kw: {"性格": desc, "精力":power, "情绪":mood}
        started = time.monotonic()
        usage = []
        async def chat(provider, label, **kw):
            response = await completion(kw["system_prompt"], kw["prompt"])
            # Stop at the understanding result. Never apply the synthetic mood.
            bot._emotion_active = lambda: False
            usage.append(judge_usage._usage_counts(response))
            return response
        judge_usage.measured_chat = chat
        if isinstance(line, str):
            history = [dict(role="assistant", text=previous)] if previous else []
            route = routing.begin(line, True, 100, history)
            inner_world.prepare(route, "sample")
            state = dict(owner_private=True, facts=[f"当前精力 {power}/100"], route=route, _recent=history,
                         voice_context=voice_choice.prepare("reset" if name == "偏好" else "more", history, 100))
            state["meaning"] = await ns["_appraise_affect"](
                bot, line, {"label": "朋友"}, allow_emotion=bool(mood), understanding_state=state,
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
            ok = None if expected is None else bool(state["meaning"] and route.get("mode") == "selected") and all(
                (v in (actual["tools"] or []) if k == "tool" else actual[k] == v)
                for k, v in expected.items())
        else:
            actual = await scenes.judge.decide(bot, line, previous)
            ok = actual == expected if expected else None
        results.append(dict(name=name, variant=variant, ok=ok, actual=actual, usage=usage,
                            ms=round(1000*(time.monotonic()-started))))
    return results
