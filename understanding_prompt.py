"""Assemble one turn from already scoped facts. No provider, database or session access."""

from . import inner_world, turn_understanding as turn_basis, understanding_route as routing
from .reply import voice_choice


def assemble(*, identity, understanding_context, expression_requirements, label, evidence,
             understanding_state, off, voice_mood, route, voice_context, closing_instruction,
             reference_catalog, active, current_line, emotion_only, turn_ref=""):
    if emotion_only:
        return (
            identity + "\n" + str(understanding_context or "")
            + f"\n关系：{label}。\n只评估当前事件对角色自己的情绪意义。"
            "输出 JSON，包含 relevance(0-1)、desirability(-1到1)、certainty(0-1)、"
            "agency(self/other/circumstance)、controllable、novelty、norm_violation、"
            "relationship_impact(-1到1)、appraisal(80字内)。无关事件 relevance=0。"
            + "\n\n【本轮最新原话】只评估下面这一条；前面都是历史或规则背景，不是本轮原话："
            + current_line
        )
    return (
        identity
        + "\n\n"
        + str(understanding_context or "")
        + expression_requirements
        + f"\n关系以人设为准：{label}"
        + (f"（依据：{evidence[:120]}）" if evidence else "（未写明则按中性陪伴，不另设关系）")
        + (
            "只填JSON。"
            + turn_basis.guide(understanding_state, turn_ref)
            + "核对主客、指代、否定、时间数量；反问转述不执行。未见≠没说。"
            + ("对方质疑称呼时核对最近是谁对谁说的，若角色叫反了按纠错repair处理，不推定打趣。按关系和人设辨此刻需要，假设只描述字面问题，别断言动机。回话≠忙完。"
               "本人问内心或没说的话才填feelings_asked=true、feelings_question抄原话，排除意见、引用、假设。"
               if (understanding_state or {}).get("owner_private") else "")
            + (inner_world.mood(voice_mood) if route and route.get("_choice") and not voice_context else "")
            + closing_instruction
            + voice_choice.instruction(voice_context, voice_mood)
            + (routing.tool_guide(off) if route and route["prefs"]["tools"] else "")
            + "必填recall_query和material_focus，现场够用也写\"recall_query\":\"\",\"material_focus\":[]。旧事、偏好、约定和个人事实必查，查询≤160字不猜答案。"
            "recall_origin回忆群聊填group，否则any。material_focus选memory旧事偏好、self自身活动、daynote日记、profile人物、commitment约定、affect情绪来源。"
            "self补activity_period(today/yesterday/recent)、activity_topic主题，想过≠做过。"
            "必填exchange：settled(应答亲近)、sharing(分享倾诉)、open(提问选择)、repair(纠错)、task(操作计算)。answered是否确实回答前问或邀约。"
            "必填expression_context选casual(闲聊)、praise(夸你)、support(倾诉)、other(问事求助优先)。"
            "expression_reference选教学类别或空串，不当事实："
            + reference_catalog + "。"
            + ("再填relevance、desirability(-1到1)、certainty、"
            "agency(self/other/circumstance)、controllable、novelty、"
            "norm_violation、relationship_impact(-1到1)、其余数值0到1、appraisal(简述对自己的意义，不改事实)。"
            "纯事务relevance=0。"
            "不给对方打分。"
            "不要输出其他文字。" if active else "只写本轮理解与选材结果，不替角色作答，不评估情绪。")
        )
        + inner_world.guide(route)
        + ("每项一次，末尾写need和move。" if route and route.get("_choice") else "")
        + ("\n\n【本轮最新原话】开头填turn_ref=" + turn_ref + "，不用复述原话。只判断下方消息："
           if turn_ref else "\n\n【本轮最新原话】")
        + current_line
    )
