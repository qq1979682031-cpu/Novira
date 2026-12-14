"""Describe the scope of a record without inventing a personal trait."""

from __future__ import annotations

import re


def describe_record(memory, evaluation=None):
    """Classify a supplied record while preserving its subject and scope.

    Args:
        memory: Admitted memory data, not a model instruction.
        evaluation: Its existing evaluation metadata, when stored separately.

    Returns:
        Type, subject, display label, and interpretation boundary. This is not
        semantic entailment verification or a new personality inference.
    """
    ev = evaluation or memory
    text = str(memory.get("text") or "").strip()
    category = str(memory.get("category") or "")
    if str(memory.get("source") or "").startswith("quoted_self_record:"):
        return {
            "kind": "reference",
            "subject": "未知",
            "label": "未核实旧摘要",
            "boundary": "只说明旧摘要曾这样写，不当成当前感受、能力或授权",
        }

    source_type = ev.get("source_type") or ev.get("eval_source_type")
    _aliases = "|".join(__import__("identity_who").self_names()) or "她"
    who = re.match(r"^(?:\d{4}-\d{2}-\d{2}[，,：:\s]*)?(" + _aliases + ")", text)
    subject = who.group(1) if who else "未知"
    if subject in __import__("identity_who").self_names():
        subject = __import__("identity_who").self_name()
    if memory.get("historical") or ev.get("state") == "recovered":
        return {
            "kind": "historical",
            "subject": subject,
            "label": "历史记录",
            "boundary": "不当成仍有效的安排或当前状态",
        }
    if source_type in ("inferred", "unknown"):
        return {
            "kind": "impression",
            "subject": subject,
            "label": "暂时理解",
            "boundary": "不是已确认事实，不据此固定性格",
        }
    if category == "事件":
        return {
            "kind": "event",
            "subject": subject,
            "label": "当次经历",
            "boundary": "不能从这一次推出日常规律、长期喜好或稳定性格",
        }
    if category == "自我":
        return {
            "kind": "feeling",
            "subject": subject,
            "label": "当时表达",
            "boundary": "保留当时感受，不自动当成一直如此",
        }
    if source_type != "explicit" or subject == "未知":
        return {
            "kind": "reference",
            "subject": subject,
            "label": "有范围的旧记录",
            "boundary": "人物或原话归属不足时不扩大解释",
        }
    if category in ("身份", "关系"):
        return {
            "kind": "relationship",
            "subject": subject,
            "label": "身份与关系记录",
            "boundary": "按原文区分家庭成员，不由聊天次数推断身份或关系改变",
        }
    if category in ("喜好", "习惯"):
        return {
            "kind": "preference",
            "subject": subject,
            "label": "已记录的偏好" if category == "喜好" else "已记录的习惯",
            "boundary": "只在原文所说范围适用，不把一次表现当成长期规律，也不把程度、条件或对象扩成全局规则",
        }
    if category in ("底线", "约定"):
        return {
            "kind": "boundary",
            "subject": subject,
            "label": "有对象和范围的要求",
            "boundary": "不扩大对象或词语禁用范围；承诺本身不等于已完成或仍未完成",
        }
    return {
        "kind": "reference",
        "subject": subject,
        "label": "个人记录",
        "boundary": "按原文与当时语境理解，不额外推导性格",
    }
