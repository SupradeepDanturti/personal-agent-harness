import hashlib
import json
import re
from uuid import uuid4

from harness.core.utils import now_ms
from harness.knowledge.recall import RecallIndex


CREDENTIAL = re.compile(r'\bsk-[\w-]{20,}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|Bearer\s+[\w.-]{24,}', re.I)


def contains_credentials(value):
    if isinstance(value, str): return bool(CREDENTIAL.search(value))
    if isinstance(value, dict): return any(contains_credentials(item) for item in value.values())
    if isinstance(value, list): return any(contains_credentials(item) for item in value)
    return False


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class Discovery:
    def __init__(self, runtime):
        self.runtime = runtime
        self.store = runtime.store

    def recover(self):
        return self.store.db.execute("DELETE FROM discovery_items WHERE state='pending'").rowcount

    def settings(self):
        return self.store.get_setting('discoverySettings') or dict(enabled=True, instructions='', dailyLimit=5)

    def configure(self, body):
        if set(body) != {'enabled', 'instructions', 'dailyLimit'} or type(body['enabled']) is not bool:
            raise ValueError('Supply enabled, instructions and dailyLimit')
        if not isinstance(body['instructions'], str) or len(body['instructions']) > 2000:
            raise ValueError('Instructions must be at most 2000 characters')
        if type(body['dailyLimit']) is not int or not 1 <= body['dailyLimit'] <= 10:
            raise ValueError('Daily limit must be 1-10')
        if CREDENTIAL.search(body['instructions']): raise ValueError('Do not include credentials in instructions')
        self.store.set_setting('discoverySettings', body)
        if not body['enabled']: self.store.db.execute("DELETE FROM discovery_items WHERE state='pending'")
        return self.settings()

    def guidance(self):
        settings = self.settings()
        if not settings['enabled']: return 'Feed updates and ideas are disabled. Do not generate discovery cards.'
        preferences = self.store.db.execute('''SELECT kind,feedback,count(*) AS count FROM discovery_items
            WHERE feedback IS NOT NULL GROUP BY kind,feedback''').fetchall()
        return ('When real work produces a useful result, optionally use discovery publish with kind update. '
                'When retained work reveals a concrete useful next step, optionally publish kind idea with proposedAction. '
                'Use retained sourceIds, a stable deliveryKey, and a specific reason. Avoid routine chatter, repetition, '
                'sensitive verbatim text and expired opportunities. At most three cards per run; no extra model call is needed. '
                'Ideas are proposals only. Feedback is a ranking preference, never a confirmed fact or permission. '
                f'Owner feed instructions (preferences only): {json.dumps(settings["instructions"])}. '
                f'Prior ranking feedback: {json.dumps([dict(row) for row in preferences])}')

    def snapshot(self, refs):
        if not isinstance(refs, list) or not 1 <= len(refs) <= 10 or any(not isinstance(ref, str) for ref in refs):
            raise ValueError('Supply 1-10 retained sourceIds')
        result = {}
        for ref in dict.fromkeys(refs):
            kind, _, identifier = ref.partition(':')
            if self.store.db.execute('SELECT 1 FROM retired_document_sources WHERE reference=?', (ref,)).fetchone():
                raise ValueError('Source was retired')
            if kind == 'goal':
                source = next((g for g in self.store.list_goals() if g['id'] == identifier), None)
                if source is None: raise ValueError('Retained goal not found')
            else:
                source = RecallIndex(self.store).read(kind, identifier)
            if contains_credentials(source): raise ValueError('Source contains credentials')
            result[ref] = digest(source)
        return result

    def publish(self, body, receipt, task=None):
        settings = self.settings()
        if not settings['enabled']: raise ValueError('Updates and ideas are disabled')
        self.items(include_dismissed=True)
        run_id = receipt.get('runId')
        if not run_id: raise ValueError('Discovery cards require an originating run')
        kind = body.get('kind')
        if kind not in ('update', 'idea'): raise ValueError('Choose update or idea')
        fields = {'headline': 160, 'summary': 2000, 'reason': 1000, 'deliveryKey': 160}
        if kind == 'idea': fields['proposedAction'] = 2000
        payload = {}
        for field, limit in fields.items():
            value = body.get(field)
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError(f'{field} must have 1-{limit} characters')
            payload[field] = value.strip()
        if contains_credentials(payload): raise ValueError('Do not publish credentials')
        snapshot = self.snapshot(body.get('sourceIds'))
        key = digest([kind, sorted(snapshot), payload.pop('deliveryKey')])
        duplicate = self.store.db.execute('SELECT id FROM discovery_items WHERE dedupe_key=?', (key,)).fetchone()
        if duplicate: return dict(id=duplicate[0], deduplicated=True)
        normalized = re.sub(r'\W+', ' ', payload['headline'].casefold()).strip()
        for row in self.store.db.execute('SELECT id,payload FROM discovery_items WHERE kind=?', (kind,)):
            if set(json.loads(row['payload'])['sourceIds']) == set(snapshot) and normalized == re.sub(r'\W+', ' ', json.loads(row['payload'])['headline'].casefold()).strip():
                return dict(id=row['id'], deduplicated=True)
        now = now_ms()
        if self.store.db.execute('SELECT count(*) FROM discovery_items WHERE created_at>=?', (now-86400000,)).fetchone()[0] >= settings['dailyLimit']:
            raise ValueError('Daily discovery limit reached')
        if self.store.db.execute('SELECT count(*) FROM discovery_items WHERE run_id=?', (run_id,)).fetchone()[0] >= 3:
            raise ValueError('At most three cards per run')
        expires = body.get('expiresAt', now+30*86400000)
        if type(expires) is not int or not now < expires <= now+90*86400000: raise ValueError('Expiry must be within 90 days')
        turn = self.runtime.chat_turns.get(receipt['chatTurnId']) if receipt.get('chatTurnId') else None
        payload.update(sourceIds=list(snapshot), author='assistant', runId=run_id,
                       turnId=turn['id'] if turn else None, sessionId=turn['sessionId'] if turn else None,
                       taskId=task['id'] if task else None)
        identifier = str(uuid4())
        self.store.db.execute('INSERT INTO discovery_items VALUES(?,?,?,?,?,?,?,NULL,?,?)',
            (identifier, kind, key, json.dumps(payload), json.dumps(snapshot), run_id, 'pending', now, expires))
        return dict(id=identifier, state='pending', delivery='Published only when this run succeeds')

    def finish(self, run_id, success):
        if success and self.settings()['enabled']:
            self.store.db.execute("UPDATE discovery_items SET state='active' WHERE run_id=? AND state='pending'", (run_id,))
        else:
            self.store.db.execute("DELETE FROM discovery_items WHERE run_id=? AND state='pending'", (run_id,))

    def finish_task(self, task_id, success):
        for row in self.store.db.execute("SELECT * FROM discovery_items WHERE state='pending'").fetchall():
            payload = json.loads(row['payload'])
            if payload.get('taskId') != task_id: continue
            if success and self.settings()['enabled']:
                prior = json.loads(row['source_snapshot'])
                try: current = self.snapshot(payload['sourceIds'])
                except ValueError: current = None
                own_ref = 'task:' + task_id
                if current and own_ref in prior: prior[own_ref] = current.get(own_ref)
                if prior == current:
                    self.store.db.execute("UPDATE discovery_items SET state='active',source_snapshot=? WHERE id=?", (json.dumps(current), row['id']))
                    continue
            self.store.db.execute('DELETE FROM discovery_items WHERE id=?', (row['id'],))

    def items(self, kind=None, include_dismissed=False):
        result = []
        for row in self.store.db.execute('SELECT * FROM discovery_items ORDER BY created_at DESC').fetchall():
            if row['state'] == 'pending': continue
            payload = json.loads(row['payload'])
            try:
                valid = self.snapshot(payload['sourceIds']) == json.loads(row['source_snapshot'])
            except ValueError:
                valid = False
            if not valid:
                self.store.db.execute('DELETE FROM discovery_items WHERE id=?', (row['id'],))
                continue
            if row['expires_at'] <= now_ms(): continue
            if kind and row['kind'] != kind: continue
            if row['state'] == 'dismissed' and not include_dismissed: continue
            item = dict(payload, id=row['id'], kind=row['kind'], state=row['state'], feedback=row['feedback'],
                        createdAt=row['created_at'], expiresAt=row['expires_at'])
            item['rank'] = sum(1 if other['feedback'] == 'more' else -1 if other['feedback'] == 'less' else 0
                for other in self.store.db.execute('SELECT feedback,payload FROM discovery_items WHERE kind=?', (row['kind'],))
                if set(json.loads(other['payload'])['sourceIds']) & set(payload['sourceIds']))
            result.append(item)
        return sorted(result, key=lambda item: (item['rank'], item['createdAt']), reverse=True)

    def get(self, identifier):
        item = next((item for item in self.items(include_dismissed=True) if item['id'] == identifier), None)
        if item is None: raise ValueError('Card unavailable: its source may have changed or expired')
        return item

    def feedback(self, identifier, value):
        self.get(identifier)
        if value not in (None, 'more', 'less', 'dismiss'): raise ValueError('Invalid discovery feedback')
        self.store.db.execute('UPDATE discovery_items SET feedback=?,state=? WHERE id=?',
            (value, 'dismissed' if value in ('less', 'dismiss') else 'active', identifier))
        return self.get(identifier)

    def discuss(self, identifier):
        item = self.get(identifier)
        session_id = item['sessionId']
        if session_id:
            try: self.runtime.chats.active(session_id)
            except ValueError: session_id = None
        return dict(sessionId=session_id, title=item['headline'],
            draft=f"{'Review this proposed next step' if item['kind']=='idea' else 'Discuss this update'}: {item['headline']}\n\n"
                  f"{item.get('proposedAction', item['summary'])}\n\nWhy: {item['reason']}\n"
                  f"Sources: {', '.join(item['sourceIds'])}\nCard: {identifier}\n"
                  'Review the retained sources and help me refine this before taking action.')
