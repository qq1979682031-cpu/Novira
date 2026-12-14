"""模型只选择原消息引用；引用内容、身份、时间由服务端绑定，不接收模型伪造凭证。"""
import hashlib
try:
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id


def bind_references(ev, turns):
    refs = ev.get('evidence_refs')
    if refs is None:
        return False  # 兼容旧引文，但不能声称已经使用消息引用契约。
    issues, matches = [], []
    if not isinstance(refs, list) or not refs or len(refs) > 8:
        issues.append('原消息引用为空或格式不合法')
        refs = []
    seen = set()
    for ref in refs:
        if not isinstance(ref, dict):
            issues.append('原消息引用格式不合法'); continue
        idx, role = ref.get('turn'), ref.get('role')
        if isinstance(idx, bool) or not isinstance(idx, int) or not 0 <= idx < len(turns) or role not in ('user','assistant'):
            issues.append('引用不在本轮原消息中'); continue
        if (idx,role) in seen: continue
        seen.add((idx,role))
        t = turns[idx]
        text = str(t.get(role) or '')
        if not text.strip() or t.get('session_kind') != 'private' or str(t.get('session_id')) != _owner_id() or str(t.get('user_sender_id')) != _owner_id() or not t.get('user_msg_id'):
            issues.append('引用缺少真实私聊身份或消息凭证');continue
        matches.append(dict(turn=idx,role=role,quote=text,session_id=t['session_id'],
            user_msg_id=str(t['user_msg_id']),captured_at=t.get('captured_at'),occurred_at=t.get('occurred_at'),
            sender_id=str(t['user_sender_id']) if role=='user' else t.get('assistant_sender_id'),
            message_id=str(t['user_msg_id']) if role=='user' else t.get('assistant_msg_id'),
            origin='received_message' if role=='user' else t.get('assistant_origin','generated_response'),
            delivery_verified=bool(t.get('assistant_delivery_verified')) if role=='assistant' else None,
            text_sha256=hashlib.sha256(text.encode()).hexdigest()))
    roles = {m['role'] for m in matches}
    owner = ev.get('claim_owner','unknown')
    if owner not in ('user','assistant','shared'):
        issues.append('描述人物不明确')
    elif owner == 'shared' and roles != {'user','assistant'}:
        issues.append('共同事实缺少双方原消息')
    elif owner in ('user','assistant') and owner not in roles:
        issues.append('描述人物与引用说话人不符')
    ev['evidence'] = matches[0]['quote'] if matches else ''
    ev['evidence_role'] = 'shared' if len(roles)>1 else next(iter(roles),'unknown')
    ev['evidence_check'] = dict(quote=ev['evidence'],quote_match=bool(matches) and not issues,
        claim_owner=owner,declared_role=ev['evidence_role'],matches=matches,issues=issues,
        binding='server_original_message_v1',semantic_entailment_verified=False)
    if issues:
        ev['state']='review';ev['always_inject']=False
        ev['reason']=(str(ev.get('reason') or '')+'；来源绑定：'+'；'.join(issues))[:500]
    return True
