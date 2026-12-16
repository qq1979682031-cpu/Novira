"""Local memory UI endpoints. No model calls and no access to private-note files."""
import hashlib
import json
import sqlite3
import os
import re
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

try:
    from memory_store import KIND_MAP, normalize_category
except ImportError:  # 单独跑脚本时
    KIND_MAP, normalize_category = {}, lambda v: (v or "其他")


class ManualMemory(BaseModel):
    text: str
    category: str = '其他'
    mode: str = 'confirmed'
    retention: str = 'slow'
    valid_until: str | None = None
    confirmed: bool = False


class ReviewDecision(BaseModel):
    action: str
    version: str
    confirmed: bool = False


def review_version(memory, evaluation, evidence):
    """Bind a manual decision to the exact displayed record.

    Args:
        memory: Current memory row.
        evaluation: Current evaluation row.
        evidence: Original evidence payload.

    Returns:
        Stable opaque revision fingerprint.
    """
    return hashlib.sha256(json.dumps([memory, evaluation, evidence], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def norm(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(value or '')).casefold())


def evidence_items(details):
    import identity_who

    accounts = identity_who.archive_identity()
    owners = {identity_who.owner_id(), accounts.get("wechat_owner")}
    bots = {identity_who.bot_id(), accounts.get("wechat_bot")}
    result, seen = [], set()
    def walk(v, depth=0):
        if depth > 12 or len(result) >= 40:
            return
        if isinstance(v, dict):
            text = v.get('quote') or v.get('text')
            ref = next((v.get(k) for k in ('message_hash', 'qq_message_id', 'message_id', 'msg_id', 'seq') if v.get(k) is not None), None)
            if text and ref is not None:
                role = v.get('role') or v.get('speaker_role')
                sender = str(v.get('sender_id') or '')
                if not role:
                    if sender and sender in owners:
                        role = "你"
                    elif sender and sender in bots:
                        role = identity_who.self_name()
                    else:
                        role = "未注明"
                key = (str(ref), str(text), sender)
                if key not in seen:
                    seen.add(key)
                    result.append({'text': str(text), 'who': {'user':'你','assistant':__import__('identity_who').self_name()}.get(role, role),
                                   'at': v.get('occurred_at') or v.get('local_time') or v.get('captured_at') or '',
                                   'reference': str(ref), 'platform': v.get('platform') or '',
                                   'verified': bool(v.get('exact_match_verified') or v.get('exact_match_verified'))})
            for k, child in v.items():
                if k not in ('old_evidence_check', 'raw_output', 'before', 'before_decision', 'before_details'):
                    walk(child, depth + 1)
        elif isinstance(v, list):
            for child in v:
                walk(child, depth + 1)
    walk(details)
    return result


def build_router(store):
    router = APIRouter()

    @router.get('/api/diary-schedule')
    def diary_schedule():
        from diary_manual import diary_paths
        cfg = diary_paths(store.db_path)[1]
        if not cfg.exists():
            return {'enabled':False,'at':'23:30','range':'当天00:00—23:30','last':None}
        settings=json.loads(cfg.read_text(encoding='utf-8-sig'))
        con=store._conn()
        try:
            exists=con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='diary_schedule_runs'").fetchone()
            last=con.execute("SELECT date,status,diary_id FROM diary_schedule_runs WHERE date NOT LIKE 'manual:%' ORDER BY date DESC LIMIT 1").fetchone() if exists else None
        finally:
            con.close()
        at = str(settings.get('at') or '23:30')
        return {'enabled':bool(settings.get('enabled')),'at':at,'range':'当天00:00—'+at,'last':dict(last) if last else None}

    @router.get('/api/search')
    def search(q: str = '', scope: str = 'all', limit: int = 40):
        needle = norm(q)
        if not needle:
            return {'items': [], 'count': 0, 'query': q}
        con = store._conn()
        try:
            rows = con.execute('SELECT m.id,m.text,m.category,m.status,m.tags,e.state,e.retention FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id ORDER BY m.id DESC').fetchall()
        finally:
            con.close()
        found = []
        id_query = re.fullmatch(r'#?(\d+)', needle)
        tokens = [norm(t) for t in re.split(r'\s+', q.strip()) if norm(t)]
        for row in rows:
            item = dict(row)
            active = store.injectable(item['id'])
            if scope == 'current' and not active or scope == 'history' and active:
                continue
            hay = norm(item['text'] + ' ' + (item['tags'] or ''))
            exact_id = bool(id_query and item['id'] == int(id_query.group(1)))
            exact_text = needle in hay
            if not exact_id and not exact_text and not (len(tokens) > 1 and all(t in hay for t in tokens)):
                continue
            item.pop('tags', None)
            item.update(history_only=not active, match_type='编号' if exact_id else '文字', score=100 if exact_id else 50 if exact_text else 20)
            found.append(item)
        found.sort(key=lambda x: (-x['score'], x['history_only'], -x['id']))
        return {'items': found[:max(1, min(limit, 100))], 'count': len(found), 'query': q}

    @router.get('/api/memory/{mid}/detail')
    def detail(mid: int):
        con = store._conn()
        try:
            row = con.execute('SELECT * FROM memories WHERE id=?', (mid,)).fetchone()
            if not row:
                raise HTTPException(404, '这条记录不存在')
            item = dict(row)
            ev = con.execute('SELECT * FROM memory_eval WHERE memory_id=?', (mid,)).fetchone()
            check = con.execute('SELECT details FROM memory_evidence_check WHERE memory_id=?', (mid,)).fetchone()
            details = json.loads(check[0]) if check else {}
            targets = [dict(r) for r in con.execute('SELECT s.canonical_id AS id,m.text FROM cleanup_source_map s JOIN memories m ON m.id=s.canonical_id WHERE s.source_id=?', (mid,))]
            try:
                for f in con.execute('SELECT child_id FROM memory_fragments WHERE source_id=? AND child_id IS NOT NULL', (mid,)):
                    r = con.execute('SELECT id,text FROM memories WHERE id=?', (f[0],)).fetchone()
                    if r and all(x['id'] != r['id'] for x in targets):
                        targets.append(dict(r))
            except sqlite3.OperationalError:
                pass
            audits = [dict(r) for r in con.execute('SELECT event,at FROM memory_audit WHERE memory_id=? ORDER BY id DESC LIMIT 12', (mid,))]
            structural = con.execute('SELECT 1 FROM memory_split_containers WHERE source_id=?',(mid,)).fetchone()
        finally:
            con.close()
        version = review_version(item, dict(ev) if ev else None, details)
        item.update(review_version=version, can_review=bool(item['status']=='active' and ev and ev['state'] in ('review','pending_eval') and not targets and not structural), eval=dict(ev) if ev else None, evidence=evidence_items(details), targets=targets,
                    source_ids=store.cleanup_sources(mid), history_only=not store.injectable(mid), audit=audits,
                    forgetting=store.forgetting_detail(mid))
        if item['eval'] and item['eval'].get('evidence') and not item['evidence']:
            item['legacy_quote'] = item['eval']['evidence']
        return item

    @router.post('/api/memory/{mid}/review-decision')
    def decide_review(mid: int, item: ReviewDecision, request: Request):
        """Apply an explicit local human decision without inventing source evidence.

        Args:
            mid: Existing record identity.
            item: Confirmed decision and displayed revision.
            request: Local browser request for same-origin verification.

        Returns:
            Actual final state of the same record.
        """
        origin = request.headers.get('origin')
        # AstrBot's plugin iframe has an opaque origin because it is sandboxed.
        # Accept that local UI embedding without granting native modal permissions.
        if origin and origin != 'null' and origin.rstrip('/') != str(request.base_url).rstrip('/'):
            raise HTTPException(403, '请在星芽面板中操作')
        if not item.confirmed or item.action not in ('keep','discard'):
            raise HTTPException(422, '请明确选择确认保留或舍弃')
        con = store._conn()
        try:
            con.execute('BEGIN IMMEDIATE')
            row = con.execute('SELECT * FROM memories WHERE id=?',(mid,)).fetchone()
            ev = con.execute('SELECT * FROM memory_eval WHERE memory_id=?',(mid,)).fetchone()
            check = con.execute('SELECT details FROM memory_evidence_check WHERE memory_id=?',(mid,)).fetchone()
            if not row or not ev:
                raise HTTPException(404,'这条待确认记录不存在')
            before, evaluation = dict(row), dict(ev)
            details = json.loads(check[0]) if check else {}
            if item.version != review_version(before,evaluation,details):
                raise HTTPException(409,'记录刚刚发生了变化，请重新打开后再确认')
            structural = con.execute('SELECT 1 FROM memory_split_containers WHERE source_id=?',(mid,)).fetchone()
            mapped = con.execute('SELECT 1 FROM cleanup_source_map WHERE source_id=?',(mid,)).fetchone()
            if row['status']!='active' or ev['state'] not in ('review','pending_eval') or structural or mapped:
                raise HTTPException(409,'这条不是普通待确认记录，不能从此入口改变整理结果')
            now = datetime.now().astimezone()
            if item.action=='keep':
                retention = ev['retention']
                expires = ev['expires_at']
                if retention not in ('core','slow','fast','short'):
                    raise HTTPException(409,'原记录保存方式不完整，请通过新记忆入口补充保存方式')
                if retention!='core':
                    try:
                        valid_expiry = bool(expires and datetime.fromisoformat(expires).astimezone() > now)
                    except (TypeError, ValueError):
                        valid_expiry = False
                    if not valid_expiry:
                        raise HTTPException(409,'原记录没有有效期限或已到期，不能当成仍有效的事情直接启用')
                con.execute("UPDATE memory_eval SET state='active',always_inject=0,review_reason=? WHERE memory_id=?",('本机网页操作者确认保留；保留原证据边界，不声明原消息已重新核实。',mid))
                state='active'
            else:
                con.execute("UPDATE memories SET status='archived' WHERE id=?",(mid,))
                con.execute("UPDATE memory_eval SET state='archived',always_inject=0,review_reason=? WHERE memory_id=?",('本机网页操作者选择舍弃；原文归档，不参与聊天。',mid))
                con.execute('UPDATE memory_repeat_evidence SET eligible=0 WHERE canonical_id=?',(mid,))
                con.execute('UPDATE memory_repeat_stats SET confirmed_count=0,repeat_boost=0,effective_importance=base_importance WHERE canonical_id=?',(mid,))
                state='archived'
            con.execute('INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)',
                (mid,'manual_review_kept' if item.action=='keep' else 'manual_review_discarded',now.isoformat(),json.dumps({'actor':'local_web_operator','decision':item.action,'before_memory':before,'before_eval':evaluation,'evidence_preserved':True,'original_source_reverified':False},ensure_ascii=False)))
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()
        return {'ok':True,'id':mid,'state':state,'text':'已确认保留，原条目已启用，不会每轮常驻。' if state=='active' else '已舍弃并归档，原文保留，不再带进聊天。'}

    def manual_eval(item):
        if item.retention not in ('core', 'slow', 'fast', 'short'):
            raise HTTPException(422, '请选择保存方式')
        if item.retention == 'short' and not item.valid_until:
            raise HTTPException(422, '短期事项需要填写结束时间')
        if item.valid_until:
            try:
                dt = datetime.fromisoformat(item.valid_until)
            except ValueError:
                raise HTTPException(422, '结束时间格式不正确')
            if dt.astimezone() <= datetime.now().astimezone():
                raise HTTPException(422, '结束时间需要晚于现在')
        return {'state': 'active', 'source_type': 'explicit', 'retention': item.retention,
                'always_inject': False, 'window_days': 90 if item.retention == 'slow' else 7 if item.retention == 'fast' else None,
                'valid_until': item.valid_until, 'confidence': 0.8, 'evidence': item.text.strip(),
                'reason': '本机网页操作者手动确认；不是自动抽取，也不冒充QQ/微信原话。', 'direction': {}, 'relation_type': 'none',
                'evidence_check': {'evidence_type':'manual_confirmation', 'human_confirmed':True, 'quote':item.text.strip(),
                    'quote_match':False, 'claim_owner':'user', 'declared_role':'user', 'matches':[], 'issues':[],
                    'entered_at':datetime.now().astimezone().isoformat(),
                    'input_sha256':hashlib.sha256(item.text.strip().encode()).hexdigest(), 'semantic_entailment_verified':False}}

    def write_confirmed(item, pending_id=None):
        ev = store.validate_eval(manual_eval(item))
        if not ev or ev['state'] != 'active':
            raise HTTPException(422, '保存方式还不完整，请检查内容和结束时间')
        now = datetime.now().astimezone()
        until = ev.get('valid_until')
        if until:
            until = datetime.fromisoformat(until).astimezone().isoformat()
        elif ev['retention'] != 'core':
            until = (now + timedelta(days=ev['window_days'])).isoformat()
        con = store._conn()
        try:
            con.execute('BEGIN IMMEDIATE')
            pending = con.execute('SELECT * FROM pending WHERE id=?', (pending_id,)).fetchone() if pending_id else None
            if pending_id and not pending:
                raise HTTPException(409, '这条候选已经处理过，请刷新列表')
            old = con.execute('SELECT m.id FROM memories m JOIN memory_eval e ON e.memory_id=m.id WHERE m.text=? AND m.status=\'active\' AND e.state=\'active\' AND NOT EXISTS(SELECT 1 FROM memory_split_containers c WHERE c.source_id=m.id) ORDER BY m.id LIMIT 1', (item.text.strip(),)).fetchone()
            reused = bool(old)
            category = normalize_category(item.category)
            if old:
                mid = old['id']
            else:
                mid = con.execute('INSERT INTO memories(text,category,tags,importance,confidence,source,created_at,status,protected,kind) VALUES(?,?,?,?,?,?,?,?,0,?)',
                    (item.text.strip(),category,'[]',.6,.8,'manual_web_confirmed',now.isoformat(),'active',KIND_MAP.get(category,'fact'))).lastrowid
                con.execute('INSERT INTO memory_eval(memory_id,retention,always_inject,expires_at,basis,window_days,state,source_type,confidence,evidence,review_reason,wake_cues,relation_type,relation_detail,created_at,dir_mode) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (mid,ev['retention'],0,until,'manual_confirmation_time',ev.get('window_days'),'active','explicit',.8,ev['evidence'],ev.get('reason',''),'[]','none','',now.isoformat(),'descriptive'))
                con.execute('INSERT INTO memory_evidence_check(memory_id,details) VALUES(?,?)', (mid,json.dumps(ev['evidence_check'],ensure_ascii=False)))
            con.execute('INSERT INTO memory_audit(memory_id,event,at,detail) VALUES(?,?,?,?)',
                (mid,'manual_web_confirmed',now.isoformat(),json.dumps({'confirmation':ev['evidence_check'],'reused':reused,'pending_before':dict(pending) if pending else None},ensure_ascii=False)))
            if pending:
                con.execute('DELETE FROM pending WHERE id=?', (pending_id,))
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()
        # 手动写入也要有遗忘强度，否则会被当成永久
        try:
            store.forgetting_detail(mid)
        except Exception:
            pass
        return {'id':mid, 'enabled':True, 'reused':reused,
                'text':'已有相同记忆，已为你定位，没有重复新增。' if reused else '这条已经可以在相关话题中找到。'}

    @router.get('/api/pending/{pid}/detail')
    def pending_detail(pid: int):
        con=store._conn()
        try:
            row=con.execute('SELECT * FROM pending WHERE id=?',(pid,)).fetchone()
        finally:
            con.close()
        if not row:
            raise HTTPException(404,'这条候选已经处理过')
        item=dict(row)
        try:
            payload=json.loads(item.get('payload') or '{}')
        except (ValueError,TypeError):
            payload={}
        refs=evidence_items(payload)
        for turn in (payload.get('source_turns') or [])[:8]:
            for key,label in [('user','你'),('assistant',__import__('identity_who').self_name())]:
                if turn.get(key):
                    refs.append({'who':label,'text':str(turn[key]),'at':turn.get('captured_at',''),'reference':str(turn.get('user_msg_id') or '') if key=='user' else '', 'verified':False})
        item.pop('payload',None)
        return {'item':item,'evidence':refs,'hint':'确认收下会记录为本机手动确认；不会伪造原聊天证据。'}

    @router.post('/api/pending/{pid}/confirm')
    def confirm_pending(pid: int, item: ManualMemory):
        if not item.confirmed:
            raise HTTPException(422,'请确认这条内容成立且希望她记住')
        if not item.text.strip() or len(item.text.strip())>6000:
            raise HTTPException(422,'请输入1到6000字的内容')
        return write_confirmed(item,pid)

    @router.post('/api/pending/{pid}/dismiss')
    def dismiss_pending(pid: int):
        con=store._conn()
        try:
            con.execute('BEGIN IMMEDIATE')
            row=con.execute('SELECT * FROM pending WHERE id=?',(pid,)).fetchone()
            if not row:
                raise HTTPException(409,'这条候选已经处理过')
            con.execute('CREATE TABLE IF NOT EXISTS pending_audit(id INTEGER PRIMARY KEY AUTOINCREMENT,pending_id INTEGER,event TEXT,at TEXT,payload TEXT)')
            con.execute('INSERT INTO pending_audit(pending_id,event,at,payload) VALUES(?,?,?,?)',
                        (pid,'manual_dismissed',datetime.now().astimezone().isoformat(),json.dumps(dict(row),ensure_ascii=False)))
            con.execute('DELETE FROM pending WHERE id=?',(pid,));con.commit()
        except Exception:
            con.rollback();raise
        finally:
            con.close()
        return {'ok':True,'text':'这条候选已留档，不会进入聊天记忆。'}

    @router.post('/api/manual-memory')
    def manual_memory(item: ManualMemory):
        text = item.text.strip()
        if not text or len(text) > 6000:
            raise HTTPException(422, '请输入1到6000字的内容')
        if item.mode == 'pending':
            pid = store.add_pending(text, category=item.category, importance=.6, confidence=0,
                                    reason='你从网页补充的待整理线索，尚未确认启用',
                                    payload={'manual_input':True, 'captured_at':datetime.now().astimezone().isoformat()})
            return {'pending_id':pid, 'enabled':False, 'text':'已保存为待整理线索，还没有进入聊天记忆。'}
        if item.mode != 'confirmed' or not item.confirmed:
            raise HTTPException(422, '请先确认这是希望她记住的内容')
        return write_confirmed(item)

    return router
