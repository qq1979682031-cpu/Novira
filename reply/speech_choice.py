"""Generate replies from understanding without prewritten utterance selection."""

from __future__ import annotations

import hashlib
import json

INSTRUCTION = (
    "你就是当前人设里的人，和熟悉的人聊消息。最后一条user消息是对方眼前的话；前文、事实和表达参考按各自来源理解。"
    "理解材料只帮你弄清发生了什么，不是在安排你该表现什么。看懂眼前这句，用自己的口气自然回应，想说的意思说完就可以了。"
    "应声、玩笑、亲近、说眼前的事都可以随口说，不需要再给自己的话配说明，或评价对方这句话对自己意味着什么。"
    "你有自己的性格、愿望、好奇和立场，可以撒娇、任性、提问、不同意或拒绝，偶尔的动作也可以；情绪自然体现在说话里，不用逐项展示。"
    "平常不陈述内心经过。对方特意问你的感受或想法时，用日常口气回答所问内容。"
    "认真问事就把必要事实、步骤和个人习惯说清楚。核对计算与时间先后，区分原条件下的答案和自己额外的建议。已经答过的事无需再问；不按字数句数凑长短。"
    "事实、说话人和指代按当前材料核对，不编经历、时间或操作结果。有效表达要求优先，按实际范围区别引用、使用、补充和取消。"
    "表达示例是虚构人物的参考，不是你们的经历、固定台词或本轮待选答案；按当前人物与事实自己说。旧聊天保留事情与关系，旧口气不必沿用。"
    "查证、绘图、收藏表情、语音等照常用本次真实工具，依据回执说结果。图片或语音已实际送达且完整回应时，可以没有额外文字；收藏查询等仍给必要答复。"
    "只输出自己这会儿实际要说的话，不输出分析、内部理由或写作说明。"
)


def request_for(
    state,
    current_text,
    messages,
    *,
    wording_constraints="",
    behavior_context="",
    expression_preferences="",
    expression_reference="",
    expression_example=None,
):
    """Build the final contract for any current understood owner-private turn.

    Args:
        state: Request-local understanding captured by the existing decision.
        current_text: Exact original current message.
        messages: Full existing generation messages without context changes.
        wording_constraints: Source-validated current wording instructions.
        behavior_context: Already selected bounded interaction instructions.
        expression_preferences: Source-validated compact expression preferences.
        expression_reference: Complete reference admitted by the material budget.
        expression_example: The same admitted example as an explicit demonstration.

    Returns:
        One ordinary generation request without draft utterances, or None
        when the understanding does not belong to this private message.
    """
    if not isinstance(state, dict) or state.get("owner_private") is not True:
        return None
    digest = hashlib.sha256(str(current_text).encode("utf-8")).hexdigest()[:16]
    expression = state.get("expression")
    retrieval = state.get("retrieval")
    if (
        not isinstance(expression, dict)
        or expression.get("context") not in ("casual", "praise", "support", "other")
        or expression.get("text_sha") != digest
        or not isinstance(retrieval, dict)
        or retrieval.get("text_sha") != digest
    ):
        return None
    # Move only validated instructions, preserving raw dialogue and persona text.
    instructions = [
        part
        for part in (behavior_context, expression_preferences, wording_constraints)
        if part
    ]
    original_messages = []
    example = None
    for message in messages:
        item = dict(message)
        if item.get("role") == "system":
            for instruction in instructions:
                item["content"] = item["content"].replace(instruction, "", 1)
        original_messages.append(item)
    if expression_reference and len(original_messages) > 2:
        material = original_messages[1]
        quoted_unit = "- " + expression_reference
        if material.get("role") == "user" and quoted_unit in material.get(
            "content", ""
        ):
            material["content"] = material["content"].replace(quoted_unit, "", 1)
            if (
                isinstance(expression_example, dict)
                and all(
                    isinstance(expression_example.get(key), str)
                    and expression_example[key]
                    for key in ("context", "reply")
                )
                and "前后文：" + expression_example["context"] in expression_reference
                and "乙接话：" + expression_example["reply"] in expression_reference
            ):
                example = expression_example
                expression_reference = expression_reference.replace(
                    "前后文：" + example["context"] + "\n乙接话：" + example["reply"],
                    "",
                    1,
                )
            instructions.insert(0, expression_reference)
    inner_state_scope = (
        "本轮本人明确询问了你的感受或内心想法：谈具体在意什么、喜欢什么或想做什么，用自己的口气说，避开文学化的内心独白。"
        if expression.get("feelings_asked") is True
        else "本轮没有明确询问你的内心：直接进行眼前的互动。自己的感情通过想说的话体现，不再附上心理变化、情绪意义或等待经过的旁白。"
    )
    if not expression.get("feelings_asked"):
        interaction = expression.get("context")
        if (
            interaction in ("casual", "praise")
            and retrieval.get("focus_complete")
            and not retrieval.get("focus")
            and not retrieval.get("query")
        ):
            inner_state_scope = "这轮是熟人间的随口互动。顺着两人正在做的事接，想表达的反应本身就够了。自己的愿望可以直接说，无需附加照顾、总结或追问。"
        elif interaction == "support":
            inner_state_scope = "对方在讲自己的感受。随口吐槽就陪他吐槽，认真倾诉就认真听。先看他有没有要建议或需要弄清的事，别把陪伴变成安排他做事、追问原因。"
    system_parts = [
        message["content"]
        for message in original_messages[:-1]
        if message.get("role") == "system"
    ]
    contexts = [
        message
        for message in original_messages[1:-1]
        if message.get("role") != "system"
    ]
    if contexts:
        # Preserve every historical utterance as evidence, not style demonstrations.
        contexts = [
            {
                "role": "user",
                "content": "以下逐条保留真实前文的说话人和原话，用于承接事情、指代和关系；不是本轮新请求，旧回复的写法也不是表达范本。最后另附对方本轮原话。\n"
                + json.dumps(contexts, ensure_ascii=False),
            }
        ]
    if example:
        contexts = [
            {
                "role": "user",
                "content": "【虚构教学对话，不是本轮原话或真实经历】\n"
                + example["context"],
            },
            {"role": "assistant", "content": example["reply"]},
            *contexts,
        ]
    return {
        "system_prompt": "\n\n".join(
            [*system_parts, *instructions, INSTRUCTION, inner_state_scope]
        ),
        "prompt": original_messages[-1]["content"],
        "contexts": contexts,
    }


def reply_text(response_text):
    """Return the final writer's own words without rewriting or selecting drafts.

    Args:
        response_text: Original completion from the reply stage.

    Returns:
        The full response text, or None when no text was returned.
    """
    return response_text.strip() if isinstance(response_text, str) else None
