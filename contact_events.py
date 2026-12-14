"""Durable, one-decision contact opportunities. Time passing never creates one."""
from contextlib import contextmanager
try:
    from .identity_who import owner_id as _owner_id
except ImportError:  # 单独运行脚本时
    from identity_who import owner_id as _owner_id
from pathlib import Path
from datetime import datetime,timezone
import hashlib,json,sqlite3,time

class ContactEvents:
    def __init__(self,path,affect_policy_path=None):
        self.path=str(path)
        self.affect_policy_path = Path(affect_policy_path) if affect_policy_path else None
    @contextmanager
    def connection(self):
        c=sqlite3.connect(self.path,timeout=15);c.row_factory=sqlite3.Row
        try:yield c;c.commit()
        except Exception:c.rollback();raise
        finally:c.close()
    def initialize(self):
        with self.connection() as c:c.executescript('''
        CREATE TABLE IF NOT EXISTS contact_events(
          id INTEGER PRIMARY KEY, persona_id TEXT, persona_sha256 TEXT, owner_id TEXT, session_id TEXT,
          source_key TEXT UNIQUE, context_message_id TEXT, payload TEXT, state TEXT NOT NULL,
          created_at REAL, expires_at REAL, claimed_at REAL, decided_at REAL, outcome TEXT);
        CREATE INDEX IF NOT EXISTS contact_events_pending ON contact_events(state,expires_at);
        ''')
    def offer(self,proposal,turns,identity,now=None):
        now=time.time() if now is None else now
        if not isinstance(proposal,dict) or not isinstance(identity,dict):raise ValueError('invalid_proposal')
        if any(not identity.get(k) for k in ('persona_id','persona_sha256','owner_id','session_id')):raise ValueError('identity_required')
        if identity['owner_id']!=_owner_id() or identity['session_id']!=_owner_id():raise ValueError('private_dad_only')
        if proposal.get('intent') not in ('share','follow_up','clarify'):raise ValueError('unsupported_intent')
        if any(not isinstance(proposal.get(k),str) or not proposal[k].strip() or len(proposal[k])>240 for k in ('topic','why_now')):raise ValueError('concrete_reason_required')
        anchors=proposal.get('anchors');sources=[]
        if not isinstance(anchors,list) or not 1<=len(anchors)<=3:raise ValueError('anchors_required')
        if not turns:raise ValueError('turns_required')
        # Full batch context is frozen, not just the quote the model picked.
        for t in turns:
            if t.get('session_kind')!='private' or str(t.get('session_id'))!=identity['session_id'] or str(t.get('user_sender_id'))!=identity['owner_id'] or not t.get('user_msg_id'):
                raise ValueError('context_mismatch')
        for a in anchors:
            i=a.get('turn');q=a.get('quote')
            if not isinstance(i,int) or isinstance(i,bool) or not 0<=i<len(turns):raise ValueError('bad_turn')
            t=turns[i]
            if not isinstance(q,str) or not q.strip() or q not in t.get('user',''):raise ValueError('quote_mismatch')
            sources.append({'message_id':str(t['user_msg_id']),'quote':q,'occurred_at':t.get('occurred_at'),'captured_at':t.get('captured_at')})
        try:
            observed=datetime.fromisoformat(turns[-1]['captured_at'])
            if observed.tzinfo is None or not -5<=now-observed.timestamp()<=7200:raise ValueError('old_or_future_context')
        except (KeyError,TypeError):raise ValueError('context_time_required')
        ids=sorted({s['message_id'] for s in sources})
        key=hashlib.sha256(json.dumps([identity,ids],sort_keys=True).encode()).hexdigest()
        payload={'intent':proposal['intent'],'topic':proposal['topic'],'why_now':proposal['why_now'],
                 'sources':sources,'status':'model_proposed_not_verified_desire'}
        with self.connection() as c:
            c.execute('INSERT OR IGNORE INTO contact_events(persona_id,persona_sha256,owner_id,session_id,source_key,context_message_id,payload,state,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                (identity['persona_id'],identity['persona_sha256'],identity['owner_id'],identity['session_id'],key,str(turns[-1]['user_msg_id']),json.dumps(payload,ensure_ascii=False),'pending',now,observed.timestamp()+7200))
            return c.execute('SELECT id FROM contact_events WHERE source_key=?',(key,)).fetchone()[0]
    def pending(self,identity,now=None):
        now=time.time() if now is None else now
        with self.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            expired = [row[0] for row in c.execute(
                "SELECT id FROM contact_events WHERE state='pending' AND expires_at<=?",(now,))]
            c.execute("UPDATE contact_events SET state='expired',outcome='expired_without_call' WHERE state='pending' AND expires_at<=?",(now,))
            for event_id in expired:
                self._sync_affect_result(c,event_id,"expired",now,"expired_without_call")
            while True:
                row=c.execute("SELECT * FROM contact_events WHERE state='pending' AND persona_id=? AND persona_sha256=? AND owner_id=? AND session_id=? AND expires_at>? ORDER BY id LIMIT 1",
                    (identity['persona_id'],identity['persona_sha256'],identity['owner_id'],identity['session_id'],now)).fetchone()
                if not row:
                    return None
                event = dict(row)
                if self.valid_affect_event(event, now):
                    return event
                c.execute("UPDATE contact_events SET state='stale',outcome='affect_reason_cancelled_or_expired' WHERE id=?", (event['id'],))
                self._sync_affect_result(c,event['id'],"stale",now,"affect_reason_cancelled_or_expired")

    def valid_affect_event(self, event, now=None):
        """Recheck an affect reason; ordinary legacy opportunities are unchanged.

        Args:
            event: Actual contact row selected or claimed by the existing consumer.
            now: Optional replay clock.

        Returns:
            Whether the optional affect reason is still valid. No sending is performed.
        """
        now = time.time() if now is None else now
        try:
            payload = json.loads(event["payload"])
            if payload.get("source_kind") != "affect_wish":
                return True
            if self.affect_policy_path is None:
                return False
            policy = json.loads(self.affect_policy_path.read_text(encoding="utf-8-sig"))
            if (policy.get("enabled", True) is not True or policy.get("affect_mode") != "assist"
                or policy.get("contact_events_enabled") is not True):
                return False
            with self.connection() as c:
                row = c.execute(
                    "SELECT w.*, e.state AS episode_state,e.attention_until,e.identity_json,"
                    "e.version AS episode_version "
                    "FROM affect_wishes w JOIN affect_episodes e ON e.id=w.reason_episode_id "
                    "WHERE w.id=? AND w.reason_episode_id=? AND w.contact_event_id=?",
                    (payload.get("wish_id"),payload.get("reason_episode_id"),str(event["id"])),
                ).fetchone()
            expected = {k:str(event[k]) for k in ("persona_id","persona_sha256","owner_id","session_id")}
            # 队列这一端也要核对事件版本：payload 里记的、愿望绑的、事件当前的必须一致，
            # 否则事件改口之后旧动机还能从队列里被执行。
            try:
                payload_version = payload.get("reason_version")
                payload_ok = (
                    payload_version is not None
                    and int(payload_version) == int(row["episode_version"])
                ) if row else False
                wish_version_ok = (
                    row["reason_version"] is not None
                    and int(row["reason_version"]) == int(row["episode_version"])
                ) if row else False
            except (TypeError, ValueError, KeyError):
                payload_ok = wish_version_ok = False
            return bool(row and payload_ok and wish_version_ok
                        and row["state"] == "offered" and row["expires_at"] > now
                        and row["episode_state"] in ("current","eased")
                        and row["attention_until"] > now and json.loads(row["identity_json"]) == expected)
        except (ValueError,TypeError,KeyError,AttributeError,OSError,sqlite3.Error):
            return False

    def claim(self,eid,now=None,day_start=None,decision_cap=3):
        now=time.time() if now is None else now
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if day_start is not None:
                n=c.execute('SELECT count(*) FROM contact_events WHERE claimed_at>=?',(day_start,)).fetchone()[0]
                if n>=max(0,int(decision_cap)):return False
            cur=c.execute("UPDATE contact_events SET state='claimed',claimed_at=?,decided_at=? WHERE id=? AND state='pending' AND expires_at>?",(now,now,eid,now))
            return cur.rowcount==1
    @staticmethod
    def _sync_affect_result(c, eid, state, at, outcome):
        """Close an offered wish from the actual queue result in the same transaction.

        Args:
            c: Existing transaction connection with row access enabled.
            eid: Real queue event id.
            state: Actual state recorded by the existing contact consumer.
            at: Queue result time, not fabricated delivery time.
            outcome: Bounded technical reason.

        Returns:
            Whether the linked offered wish changed; never asserts user receipt.
        """
        row = c.execute("SELECT * FROM contact_events WHERE id=?", (eid,)).fetchone()
        if not row or row["state"] != state:
            return False
        try:
            payload = json.loads(row["payload"])
        except (ValueError,TypeError):
            return False
        if not isinstance(payload,dict) or payload.get("source_kind") != "affect_wish":
            return False
        wish = c.execute(
            "SELECT w.*,e.identity_json FROM affect_wishes w "
            "JOIN affect_episodes e ON e.id=w.reason_episode_id "
            "WHERE w.id=? AND w.reason_episode_id=? AND w.contact_event_id=?",
            (payload.get("wish_id"),payload.get("reason_episode_id"),str(eid)),
        ).fetchone()
        if not wish or wish["state"] != "offered":
            return False
        expected = {k:str(row[k]) for k in ("persona_id","persona_sha256","owner_id","session_id")}
        if json.loads(wish["identity_json"]) != expected:
            return False
        terminal = {"quiet":"quiet", "deferred":"deferred", "adapter_accepted":"adapter_accepted",
                    "failed_unknown":"unknown", "stale":"cancelled", "expired":"expired"}.get(state)
        if terminal is None:
            return False
        c.execute("UPDATE affect_wishes SET state=?,finished_at=? WHERE id=? AND state='offered'",
                  (terminal,at,wish["id"]))
        detail = {"wish_id":wish["id"],"contact_event_id":eid,"contact_state":state,
                  "wish_state":terminal,"outcome":str(outcome)[:300],"delivery_verified":False}
        c.execute("INSERT INTO affect_audit(episode_id,action,source_key,detail,at) VALUES(?,?,?,?,?)",
                  (wish["reason_episode_id"],"contact_result",row["source_key"],json.dumps(detail),at))
        return True

    PROGRESS_STATES = ("generated", "send_started")

    def mark(self,eid,state,now=None):
        """登记生成/开始发送这类**非终态**进度。

        只允许从 claimed 往前推：没被领走的机会不能凭空"已生成"。
        这一步不代表送达，也不改愿望状态。
        """
        if state not in self.PROGRESS_STATES:
            raise ValueError('invalid_progress_state')
        at = time.time() if now is None else now
        with self.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            return c.execute(
                "UPDATE contact_events SET state=? WHERE id=? AND state IN ('claimed','generated')",
                (state,eid),
            ).rowcount == 1

    # 阶段名固定，避免各处自己拼状态字符串。
    RECEIPT_STAGES = {
        "decided_quiet": "quiet",
        "generated": "generated",
        "send_started": "send_started",
        "adapter_accepted": "adapter_accepted",
        "failed_unknown": "failed_unknown",
    }

    def receipt(self,eid,stage,outcome="",now=None):
        """按阶段登记一条可核对回执，供真实生成/发送链路调用。

        Args:
            eid: 真实队列 id。
            stage: decided_quiet / generated / send_started / adapter_accepted / failed_unknown。
            outcome: 有界技术原因，不写用户内容。
            now: 可选回放时钟。

        Returns:
            是否真的推进了状态。**任何阶段都不代表送达**；只有
            adapter_accepted 表示"通道接受了"，delivery_verified 始终为 false。
        """
        target = self.RECEIPT_STAGES.get(stage)
        if target is None:
            raise ValueError('invalid_receipt_stage')
        at = time.time() if now is None else now
        if target in self.PROGRESS_STATES:
            return self.mark(eid,target,now=at)
        self.finish(eid,target,outcome or stage,now=at)
        return True

    def finish(self,eid,state,outcome,now=None):
        if state not in ('quiet','deferred','adapter_accepted','failed_unknown','stale','expired'):
            raise ValueError('invalid_outcome')
        with self.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            at = time.time() if now is None else now
            changed = c.execute("UPDATE contact_events SET state=?,outcome=?,decided_at=? WHERE id=? AND state IN ('pending','claimed','generated','send_started')",(state,str(outcome)[:300],at,eid)).rowcount
            if changed:
                self._sync_affect_result(c,eid,state,at,outcome)

    def recover_claims(self,now=None):
        # 进程重启后，所有"在飞"的状态都要保守收尾成未知：
        # 没被领走、已生成但没发、发了但结果不明，都不许重发。
        with self.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            at = time.time() if now is None else now
            in_flight = [row[0] for row in c.execute(
                "SELECT id FROM contact_events WHERE state IN ('claimed','generated','send_started')")]
            c.execute("UPDATE contact_events SET state='failed_unknown',outcome='process_restarted_after_claim' "
                      "WHERE state IN ('claimed','generated','send_started')")
            for eid in in_flight:
                self._sync_affect_result(c,eid,"failed_unknown",at,"process_restarted_after_claim")
    def deferred(self,identity,now=None):
        now=time.time() if now is None else now
        with self.connection() as c:
            rs=c.execute("SELECT id,payload,created_at,state FROM contact_events WHERE state='deferred' AND persona_id=? AND persona_sha256=? AND owner_id=? AND session_id=? AND created_at>? ORDER BY id DESC LIMIT 2",
                (identity['persona_id'],identity['persona_sha256'],identity['owner_id'],identity['session_id'],now-86400)).fetchall()
        return [dict(r) for r in rs]
