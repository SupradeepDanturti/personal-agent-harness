import json
import re

from markdown_it import MarkdownIt

from harness.core.utils import now_ms


ACTIVE_TURN_STATES = ('queued', 'running')


def matches_excerpt(target, excerpt):
    content = target['content']
    normalized = ' '.join(excerpt.split())
    if normalized in ' '.join(content.split()):
        return True
    if target['role'] != 'assistant':
        return False
    blocks = []
    for block in MarkdownIt('commonmark').enable(['table', 'strikethrough']).parse(content):
        if block.type == 'inline':
            blocks.append(''.join(
                ' ' if token.type in ('softbreak', 'hardbreak') else token.content
                for token in block.children if token.type not in ('image', 'html_inline')
            ))
        elif block.type in ('fence', 'code_block'):
            blocks.append(block.content)
    return normalized in ' '.join(' '.join(blocks).split())


def initialize_chat_turns(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS chat_turns (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL, status TEXT NOT NULL,
        user_message_id TEXT NOT NULL, assistant_message_id TEXT, run_id TEXT,
        context TEXT, error TEXT, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS chat_turn_approvals (
        turn_id TEXT NOT NULL, approval_id TEXT NOT NULL, PRIMARY KEY(turn_id, approval_id));
    CREATE TABLE IF NOT EXISTS chat_citations (
        reply_id TEXT NOT NULL, source_id TEXT NOT NULL, PRIMARY KEY(reply_id, source_id));
    CREATE INDEX IF NOT EXISTS idx_chat_citations_source ON chat_citations(source_id);
    CREATE TRIGGER IF NOT EXISTS delete_chat_citations AFTER DELETE ON messages BEGIN
        DELETE FROM chat_citations WHERE reply_id=OLD.id OR source_id=OLD.id;
    END;
    CREATE INDEX IF NOT EXISTS idx_chat_turns_session ON chat_turns(session_id,created_at DESC);
    DROP INDEX IF EXISTS idx_chat_turns_active;
    CREATE UNIQUE INDEX IF NOT EXISTS idx_chat_turns_running ON chat_turns((1)) WHERE status='running';
    CREATE INDEX IF NOT EXISTS idx_chat_turns_queue ON chat_turns(status) WHERE status='queued';
    CREATE UNIQUE INDEX IF NOT EXISTS idx_chat_turns_user_message ON chat_turns(user_message_id);
    CREATE INDEX IF NOT EXISTS idx_chat_turns_assistant_message ON chat_turns(assistant_message_id) WHERE assistant_message_id IS NOT NULL;
    DROP VIEW IF EXISTS undispatched_chat_messages;
    CREATE VIEW undispatched_chat_messages AS
        SELECT user_message_id AS message_id FROM chat_turns
        WHERE status IN ('queued','claimed') OR (status='cancelled' AND run_id IS NULL);
    ''')

    if 'leader_id' not in {row[1] for row in db.execute('PRAGMA table_info(chat_turns)')}:
        db.execute('ALTER TABLE chat_turns ADD COLUMN leader_id TEXT')
    db.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_chat_leader ON chat_turns(leader_id) WHERE leader_id IS NOT NULL')

    if 'reply_to_message_id' not in {row[1] for row in db.execute('PRAGMA table_info(chat_turns)')}:
        db.execute('ALTER TABLE chat_turns ADD COLUMN reply_to_message_id TEXT')
    if 'reply_excerpt' not in {row[1] for row in db.execute('PRAGMA table_info(chat_turns)')}:
        db.execute('ALTER TABLE chat_turns ADD COLUMN reply_excerpt TEXT')
    db.execute('''CREATE TRIGGER IF NOT EXISTS clear_reply_excerpt AFTER DELETE ON messages BEGIN
        UPDATE chat_turns SET reply_excerpt=NULL WHERE reply_to_message_id=OLD.id AND reply_excerpt IS NOT NULL;
    END''')
    if 'attachment_ids' not in {row[1] for row in db.execute('PRAGMA table_info(chat_turns)')}:
        db.execute("ALTER TABLE chat_turns ADD COLUMN attachment_ids TEXT NOT NULL DEFAULT '[]'")


    if 'model_id' not in {row[1] for row in db.execute('PRAGMA table_info(chat_turns)')}:
        db.execute("ALTER TABLE chat_turns ADD COLUMN model_id TEXT NOT NULL DEFAULT 'gpt-6-luna'")


class ChatTurns:
    def attach_approvals(self, session_id, messages):
        by_id = {message['id']: message for message in messages}
        if not by_id:
            return
        placeholders = ','.join('?' for _ in by_id)
        rows = self.store.db.execute(f'''
            SELECT coalesce(t.assistant_message_id,t.user_message_id) AS target,
                   a.id,a.kind,a.summary,a.status,a.expires_at
            FROM chat_turns t JOIN chat_turn_approvals link ON link.turn_id=t.id
            JOIN approvals a ON a.id=link.approval_id
            WHERE t.session_id=? AND coalesce(t.assistant_message_id,t.user_message_id) IN ({placeholders})
            ORDER BY link.rowid''', (session_id, *by_id))
        now = now_ms()
        for row in rows:
            status = row['status']
            if status in ('pending', 'approved') and row['expires_at'] <= now:
                status = 'expired'
            by_id[row['target']].setdefault('approvals', []).append(
                dict(id=row['id'], kind=row['kind'], summary=row['summary'], status=status))

    def __init__(self, store, sessions):
        self.store = store
        self.db = store.db
        self.sessions = sessions

    def _view(self, row):
        if row is None:
            return None
        reply = None
        if row['reply_to_message_id']:
            try: reply = self.sessions.message(row['session_id'], row['reply_to_message_id'])
            except ValueError: pass
            if reply and row['reply_excerpt']:
                reply = dict(reply, content=row['reply_excerpt'])
        from harness.persistence.chat_attachments import ChatAttachments
        attachment_ids = json.loads(row['attachment_ids'])
        attachments = []
        for identifier in attachment_ids:
            try: attachments.append(ChatAttachments(self.store).metadata(row['session_id'], identifier))
            except ValueError: attachments.append(dict(id=identifier, unavailable=True))
        return dict(modelId=row['model_id'], attachmentIds=attachment_ids, attachments=attachments, replyToMessageId=row['reply_to_message_id'], replyTo=reply, id=row['id'], sessionId=row['session_id'], leaderId=row['leader_id'], status='running' if row['status']=='claimed' else row['status'],
                    userMessageId=row['user_message_id'], assistantMessageId=row['assistant_message_id'],
                    runId=row['run_id'], error=row['error'],
                    context=json.loads(row['context']) if row['context'] else None,
                    createdAt=row['created_at'], updatedAt=row['updated_at'])

    def get(self, identifier):
        return self._view(self.db.execute('SELECT * FROM chat_turns WHERE id=?', (identifier,)).fetchone())

    def latest(self, session_id):
        return self._view(self.db.execute('''SELECT * FROM chat_turns WHERE session_id=?
            ORDER BY created_at DESC,rowid DESC LIMIT 1''', (session_id,)).fetchone())

    def active(self, session_id):
        rows = self.db.execute('''SELECT * FROM chat_turns WHERE session_id=?
            AND status IN ('queued','running','claimed') ORDER BY rowid''', (session_id,))
        return [self._view(row) for row in rows]

    def has_active(self, session_id):
        return self.db.execute('''SELECT 1 FROM chat_turns WHERE session_id=?
            AND status IN ('queued','running','claimed') LIMIT 1''', (session_id,)).fetchone() is not None

    def for_messages(self, message_ids):
        if not message_ids:
            return []
        placeholders = ','.join('?' for _ in message_ids)
        rows = self.db.execute(f'''SELECT * FROM chat_turns WHERE user_message_id IN ({placeholders})
            ORDER BY rowid''', message_ids)
        return [self._view(row) for row in rows]

    def next_queued(self):
        return self._view(self.db.execute("SELECT * FROM chat_turns WHERE status IN ('queued','claimed') ORDER BY rowid LIMIT 1").fetchone())

    def claim(self, leader, candidate):
        def work():
            current = self.next_queued()
            if current != candidate or self.get(leader['id'])['status'] != 'running':
                return False
            return self.db.execute("""UPDATE chat_turns SET status='claimed',leader_id=?,updated_at=?
                WHERE id=? AND session_id=? AND model_id=? AND status='queued'""",
                (leader['id'], now_ms(), candidate['id'], leader['sessionId'], leader['modelId'])).rowcount == 1
        return self.store._tx(work)

    def follower(self, identifier):
        return self._view(self.db.execute('SELECT * FROM chat_turns WHERE leader_id=?', (identifier,)).fetchone())

    def reacted(self, turn):
        return self.db.execute("""SELECT 1 FROM chat_message_reactions
            WHERE message_id=? AND actor='assistant'""", (turn['userMessageId'],)).fetchone() is not None

    def message_content(self, message_id):
        row = self.db.execute('SELECT content FROM messages WHERE id=?', (message_id,)).fetchone()
        return row[0] if row else None

    def accept(self, identifier, session_id, message, reply_to_message_id=None, attachment_ids=None, model_id='gpt-6-luna', reply_excerpt=None):
        if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', identifier):
            raise ValueError('Invalid chat request ID')

        from harness.persistence.chat_attachments import ChatAttachments
        attachment_ids = [] if attachment_ids is None else attachment_ids

        def work():
            existing = self.get(identifier)
            if existing:
                stored_excerpt = self.db.execute('SELECT reply_excerpt FROM chat_turns WHERE id=?', (identifier,)).fetchone()[0]
                if (stored_excerpt != reply_excerpt or existing['sessionId'] != session_id or self.message_content(existing['userMessageId']) != message
                        or existing['replyToMessageId'] != reply_to_message_id or existing['attachmentIds'] != attachment_ids or existing['modelId'] != model_id):
                    raise ValueError('Chat request ID already belongs to another message')
                return existing
            self.sessions.active(session_id)
            ChatAttachments(self.store).validate_ids(session_id, attachment_ids)
            target = self.sessions.message(session_id, reply_to_message_id) if reply_to_message_id is not None else None
            if reply_excerpt is not None:
                if not target or not isinstance(reply_excerpt, str) or not reply_excerpt.strip() or len(reply_excerpt) > 1800:
                    raise ValueError('Invalid reply excerpt')
                if not matches_excerpt(target, reply_excerpt):
                    raise ValueError('Reply excerpt does not match the selected message')
            user_message = self.store.add_message('user', message, run_id=identifier, session_id=session_id)
            now = now_ms()
            self.db.execute('''INSERT INTO chat_turns
                (id,session_id,status,user_message_id,created_at,updated_at,reply_to_message_id,attachment_ids,model_id,reply_excerpt) VALUES (?,?,'queued',?,?,?,?,?,?,?)''',
                (identifier, session_id, user_message['id'], now, now, reply_to_message_id, json.dumps(attachment_ids), model_id, reply_excerpt))
            return self.get(identifier)

        return self.store._tx(work)

    def start(self, identifier):
        return self.db.execute("UPDATE chat_turns SET status='running',updated_at=? WHERE id=? AND status='queued'",
                               (now_ms(), identifier)).rowcount == 1

    def save_context(self, identifier, context):
        self.db.execute("UPDATE chat_turns SET context=? WHERE id=? AND status IN ('running','claimed')", (json.dumps(context), identifier))

    def record_operation(self, identifier, operation, status):
        turn = self.get(identifier)
        if not turn or turn['status'] != 'running':
            return
        context = turn['context'] or {}
        receipts = context.setdefault('operations', [])
        if status == 'started':
            receipts.append(dict(operation=operation, status=status))
        elif receipts and receipts[-1]['operation'] == operation and receipts[-1]['status'] == 'started':
            receipts[-1]['status'] = status
        else:
            return
        self.save_context(identifier, context)

    def link_run(self, identifier, run_id):
        self.db.execute('UPDATE chat_turns SET run_id=? WHERE id=?', (run_id, identifier))

    def complete(self, identifier, text, recalled_messages=(), follower_error=None):
        def work():
            turn = self.get(identifier)
            if turn['status'] != 'running':
                return
            reply_id = None
            if self.follower(identifier) or not self.reacted(turn):
                reply_id = self.store.add_message('assistant', text, run_id=turn['runId'], session_id=turn['sessionId'])['id']
                cited = set(re.findall(r'message:([\w-]+)', text))
                self.db.executemany('INSERT INTO chat_citations VALUES (?,?)',
                                    [(reply_id, source) for source in cited.intersection(recalled_messages)])
            self.db.execute("UPDATE chat_turns SET status='succeeded',assistant_message_id=?,updated_at=? WHERE id=? OR leader_id=?",
                            (reply_id, now_ms(), identifier, identifier))
            if follower_error:
                self.db.execute("UPDATE chat_turns SET status='failed',error=? WHERE leader_id=?", (follower_error, identifier))

        self.store._tx(work)

    def stop(self, identifier, status, error):
        def work():
            if status == 'failed':
                self.db.execute("""UPDATE chat_turns SET status='queued',leader_id=NULL,updated_at=?
                    WHERE leader_id=? AND status='claimed' AND run_id IS NULL""", (now_ms(), identifier))
            self.db.execute("""UPDATE chat_turns SET status=?,error=?,updated_at=?
                WHERE (id=? OR leader_id=?) AND status IN ('queued','running','claimed')""",
                (status, error, now_ms(), identifier, identifier))
        self.store._tx(work)

    def recover(self):
        self.db.execute("""UPDATE chat_turns SET status='interrupted',
            error=? || CASE WHEN EXISTS (
                SELECT 1 FROM json_each(context, '$.operations') WHERE json_extract(value, '$.status')='completed')
                THEN ' At least one write completed. Check the results before retrying.'
                WHEN json_array_length(context, '$.operations') > 0
                THEN ' Tool calls were attempted and may have taken effect. Check the results before retrying.'
                ELSE '' END,updated_at=?
            WHERE status IN ('running','claimed')""",
            ('Server restarted during this reply. Review any proposed actions before sending again.', now_ms()))
