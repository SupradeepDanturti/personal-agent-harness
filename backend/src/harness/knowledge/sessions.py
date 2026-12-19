import time
import re
from uuid import uuid4

DEFAULT_SESSION_ID = 'legacy'


def initialize_sessions(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS chat_sessions(
      id TEXT PRIMARY KEY,title TEXT NOT NULL,archived INTEGER NOT NULL DEFAULT 0,
      created_at INTEGER NOT NULL,updated_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS chat_message_sessions(message_id TEXT PRIMARY KEY,session_id TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_chat_session_messages ON chat_message_sessions(session_id,message_id);
    CREATE TRIGGER IF NOT EXISTS chat_message_removed AFTER DELETE ON messages BEGIN
      DELETE FROM chat_message_sessions WHERE message_id=old.id; END;
    ''')
    now = int(time.time()*1000)
    db.execute('INSERT OR IGNORE INTO chat_sessions VALUES (?,?,0,?,?)',
               (DEFAULT_SESSION_ID, 'Main chat', now, now))


def _title(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 100 or any(ord(c)<32 for c in value):
        raise ValueError('Conversation title must have 1-100 characters without control characters')
    return value.strip()


class ChatSessions:
    def __init__(self, store): self.store = store

    def get(self, identifier, include_count=True):
        if not isinstance(identifier, str) or not 1 <= len(identifier) <= 200:
            raise ValueError('Invalid conversation ID')
        row = self.store.db.execute('SELECT * FROM chat_sessions WHERE id=?', (identifier,)).fetchone()
        if not row: raise ValueError('Conversation not found')
        details=self.title_details(identifier)
        row = self.store.db.execute('SELECT * FROM chat_sessions WHERE id=?', (identifier,)).fetchone()
        count = self.store.db.execute('''SELECT count(*) FROM messages m
            LEFT JOIN chat_message_sessions s ON s.message_id=m.id
            WHERE coalesce(s.session_id,?)=?''', (DEFAULT_SESSION_ID, identifier)).fetchone()[0] if include_count else 0
        return dict(id=row['id'], title=row['title'], archived=bool(row['archived']),
                    createdAt=row['created_at'], updatedAt=row['updated_at'], messageCount=count, **details)

    def active(self, identifier):
        session = self.get(identifier, include_count=False)
        if session['archived']: raise ValueError('Restore the archived conversation before sending messages')
        return session

    def list(self, archived=False):
        rows = self.store.db.execute("""SELECT c.*,coalesce(x.message_count,0) AS message_count,
            max(c.updated_at,coalesce(x.last_message,0)) AS last_activity FROM chat_sessions c
            LEFT JOIN (SELECT coalesce(s.session_id,?) AS session_id,max(m.created_at) AS last_message,count(*) AS message_count
                FROM messages m LEFT JOIN chat_message_sessions s ON s.message_id=m.id
                GROUP BY coalesce(s.session_id,?)) x ON x.session_id=c.id
            WHERE c.archived=? ORDER BY last_activity DESC,c.rowid DESC""",
            (DEFAULT_SESSION_ID,DEFAULT_SESSION_ID,int(archived))).fetchall()
        return [{**self.get(r['id'],include_count=False),'updatedAt':r['last_activity'],'messageCount':r['message_count']} for r in rows]

    def create(self, body):
        if not isinstance(body, dict) or set(body)-{'title'}: raise ValueError('Invalid conversation settings')
        title = _title(body.get('title', 'New conversation'))
        if self.store.db.execute('SELECT count(*) FROM chat_sessions').fetchone()[0] >= 1000:
            raise ValueError('Conversation limit reached (1000); existing conversations remain available')
        identifier = str(uuid4()); now = int(time.time()*1000)
        self.store.db.execute('INSERT INTO chat_sessions VALUES (?,?,0,?,?)', (identifier,title,now,now))
        self.store.db.execute('INSERT INTO chat_title_details VALUES (?,?,1,NULL)',(identifier,'owner' if 'title' in body else 'default'))
        return self.get(identifier)

    def update(self, identifier, body):
        session = self.get(identifier)
        if not isinstance(body, dict) or not body or set(body)-{'title','archived'}:
            raise ValueError('Invalid conversation update')
        title = _title(body['title']) if 'title' in body else session['title']
        archived = body.get('archived', session['archived'])
        if type(archived) is not bool: raise ValueError('Archived must be a boolean')
        self.store.db.execute('UPDATE chat_sessions SET title=?,archived=?,updated_at=? WHERE id=?',
                             (title,int(archived),int(time.time()*1000),identifier))
        if 'title' in body:
            self.store.db.execute("INSERT INTO chat_title_details VALUES (?,'owner',1,NULL) ON CONFLICT(session_id) DO UPDATE SET origin='owner',revision=revision+1,source_message_id=NULL",(identifier,))
        return self.get(identifier)

    def message(self, identifier, message_id):
        self.get(identifier, include_count=False)
        if not isinstance(message_id, str) or not 1 <= len(message_id) <= 200:
            raise ValueError('Invalid reply message ID')
        row = self.store.db.execute('''SELECT m.* FROM messages m
            LEFT JOIN chat_message_sessions s ON s.message_id=m.id
            WHERE m.id=? AND coalesce(s.session_id,?)=?''', (message_id, DEFAULT_SESSION_ID, identifier)).fetchone()
        if not row: raise ValueError('Conversation message is no longer available')
        return dict(id=row['id'], sessionId=identifier, role=row['role'], content=row['content'], createdAt=row['created_at'])

    def search(self, identifier, query):
        self.get(identifier, include_count=False)
        if not isinstance(query, str) or not query.strip() or len(query) > 1000:
            raise ValueError('Query must have 1-1000 characters')
        rows = self.store.db.execute('''SELECT m.id,m.role,m.content,m.created_at FROM messages m
            LEFT JOIN chat_message_sessions s ON s.message_id=m.id
            WHERE coalesce(s.session_id,?)=? AND instr(lower(m.content),lower(?))>0
            ORDER BY m.created_at DESC,m.rowid DESC LIMIT 50''', (DEFAULT_SESSION_ID,identifier,query.strip())).fetchall()
        return dict(results=[dict(id=r['id'],sessionId=identifier,role=r['role'],excerpt=r['content'][:600],createdAt=r['created_at']) for r in rows], modelCalls=0)

    def title_details(self,identifier):
        row=self.store.db.execute('SELECT * FROM chat_title_details WHERE session_id=?',(identifier,)).fetchone()
        if row and row['origin']=='generated':
            source=row['source_message_id']
            if not self.store.db.execute('SELECT 1 FROM messages WHERE id=?',(source,)).fetchone() or self.store.db.execute('SELECT 1 FROM retired_document_sources WHERE reference=?',('message:'+source,)).fetchone():
                self.store.db.execute("UPDATE chat_sessions SET title='New conversation' WHERE id=?",(identifier,))
                self.store.db.execute("UPDATE chat_title_details SET origin='default',revision=revision+1,source_message_id=NULL WHERE session_id=?",(identifier,))
                row=self.store.db.execute('SELECT * FROM chat_title_details WHERE session_id=?',(identifier,)).fetchone()
        return dict(titleOrigin=row['origin'] if row else 'owner',titleRevision=row['revision'] if row else 1)

    def generate_title(self,identifier,title,expected_revision,source_message_id):
        title=_title(title)
        def work():
            session=self.get(identifier)
            if identifier==DEFAULT_SESSION_ID or session['archived']: raise ValueError('Only active side conversations can receive generated titles')
            if session['titleOrigin']=='owner' or expected_revision!=session['titleRevision']: raise ValueError('Conversation title changed or belongs to the owner')
            if len(title)>60 or re.search(r'@|https?://|\d{4}|\b(?:password|secret|token|diagnosis)\b',title,re.I): raise ValueError('Choose a short, general topic title without private details')
            source=self.store.db.execute('SELECT m.content FROM messages m JOIN chat_message_sessions s ON s.message_id=m.id WHERE m.id=? AND s.session_id=?',(source_message_id,identifier)).fetchone()
            if not source: raise ValueError('Title source not found in this conversation')
            words=title.casefold().split()
            if len(words)>=4 and any(' '.join(words[i:i+4]) in ' '.join(source[0].casefold().split()) for i in range(len(words)-3)): raise ValueError('Paraphrase the topic instead of copying private message text')
            self.store.db.execute('UPDATE chat_sessions SET title=?,updated_at=? WHERE id=?',(title,int(time.time()*1000),identifier))
            self.store.db.execute("INSERT INTO chat_title_details VALUES (?,'generated',?,?) ON CONFLICT(session_id) DO UPDATE SET origin='generated',revision=excluded.revision,source_message_id=excluded.source_message_id",(identifier,expected_revision+1,source_message_id))
            return self.get(identifier)
        return self.store._tx(work)

    def messages(self, identifier, before=None, limit=50, around=None):
        session = self.get(identifier); parameters = [DEFAULT_SESSION_ID,identifier]
        condition = ''
        if around is not None:
            self.message(identifier, around)
            newer = self.store.db.execute('''SELECT m.id FROM messages m
                LEFT JOIN chat_message_sessions s ON s.message_id=m.id
                WHERE coalesce(s.session_id,?)=? AND (m.created_at,m.rowid)>
                    (SELECT created_at,rowid FROM messages WHERE id=?)
                ORDER BY m.created_at,m.rowid LIMIT 26''', (DEFAULT_SESSION_ID,identifier,around)).fetchall()
            if len(newer) > 25: before = newer[25]['id']
        if before is not None:
            if not isinstance(before,str) or not 1<=len(before)<=200: raise ValueError('Invalid message cursor')
            cursor = self.store.db.execute('''SELECT m.created_at,m.rowid FROM messages m
                LEFT JOIN chat_message_sessions s ON s.message_id=m.id
                WHERE m.id=? AND coalesce(s.session_id,?)=?''', (before,DEFAULT_SESSION_ID,identifier)).fetchone()
            if not cursor: raise ValueError('Conversation message cursor not found; reload the conversation')
            condition = ' AND (m.created_at<? OR (m.created_at=? AND m.rowid<?))'
            parameters += [cursor['created_at'],cursor['created_at'],cursor['rowid']]
        limit = max(1,min(100,int(limit)))
        rows = self.store.db.execute('''SELECT m.* FROM messages m
            LEFT JOIN chat_message_sessions s ON s.message_id=m.id
            WHERE coalesce(s.session_id,?)=?''' + condition +
            ' ORDER BY m.created_at DESC,m.rowid DESC LIMIT ?', (*parameters,limit+1)).fetchall()
        more = len(rows)>limit
        messages = [dict(id=r['id'],role=r['role'],content=r['content'],runId=r['run_id'],createdAt=r['created_at'])
                    for r in reversed(rows[:limit])]
        replies = {message['id']: message for message in messages if message['role'] == 'assistant'}
        if replies:
            placeholders = ','.join('?' for _ in replies)
            citations = self.store.db.execute(f'''SELECT c.reply_id, m.id, coalesce(s.session_id,?) AS session_id
                FROM chat_citations c JOIN messages m ON m.id=c.source_id
                LEFT JOIN chat_message_sessions s ON s.message_id=m.id
                WHERE c.reply_id IN ({placeholders})''', (DEFAULT_SESSION_ID, *replies))
            for row in citations:
                replies[row['reply_id']].setdefault('citations', []).append(dict(id=row['id'], sessionId=row['session_id']))
        return dict(session=session,messages=messages,hasMore=more,nextBefore=messages[0]['id'] if more else None)
