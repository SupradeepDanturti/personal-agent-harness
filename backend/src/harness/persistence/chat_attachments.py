import hashlib
import re
from pathlib import PurePosixPath

from harness.core.utils import now_ms
from harness.knowledge.sessions import ChatSessions


MAX_ATTACHMENT_BYTES = 8192
MAX_ATTACHMENTS = 3
FORMATS = {'.txt', '.md', '.markdown', '.csv', '.json'}


def initialize_chat_attachments(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS chat_attachments(
        id TEXT PRIMARY KEY,session_id TEXT NOT NULL,name TEXT NOT NULL,content TEXT NOT NULL,
        workspace_path TEXT,digest TEXT NOT NULL,size INTEGER NOT NULL,created_at INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_chat_attachments_session ON chat_attachments(session_id);
    CREATE TRIGGER IF NOT EXISTS chat_attachment_source_removed AFTER DELETE ON messages BEGIN
        DELETE FROM chat_attachments WHERE id IN
            (SELECT j.value FROM chat_turns t,json_each(t.attachment_ids) j WHERE t.user_message_id=old.id);
    END;
    """)


class ChatAttachments:
    def __init__(self, store):
        self.store = store

    def _row(self, session_id, identifier):
        if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', identifier):
            raise ValueError('Invalid attachment ID')
        row = self.store.db.execute('SELECT * FROM chat_attachments WHERE id=? AND session_id=?', (identifier, session_id)).fetchone()
        if not row: raise ValueError('Attachment is no longer available in this conversation')
        return row

    def metadata(self, session_id, identifier):
        row = self._row(session_id, identifier)
        return dict(id=row['id'], name=row['name'], size=row['size'], digest=row['digest'],
                    origin='workspace' if row['workspace_path'] else 'local', createdAt=row['created_at'])

    def validate_ids(self, session_id, identifiers):
        if not isinstance(identifiers, list) or len(identifiers) > MAX_ATTACHMENTS or any(not isinstance(value, str) for value in identifiers):
            raise ValueError('Choose at most 3 attachment references')
        if len(set(identifiers)) != len(identifiers): raise ValueError('Duplicate attachment references are not allowed')
        rows = [self._row(session_id, identifier) for identifier in identifiers]
        if sum(row['size'] for row in rows) > MAX_ATTACHMENT_BYTES:
            raise ValueError('Attachments must total at most 8 KiB per message')
        return identifiers

    def _validate_content(self, name, content):
        if (not isinstance(name, str) or not 1 <= len(name) <= 120 or re.search(r'[\\/:\x00-\x1f]', name)
                or name.startswith('.') or PurePosixPath(name).suffix.lower() not in FORMATS):
            raise ValueError('Choose a text, Markdown, CSV or JSON file with a simple filename')
        if not isinstance(content, str) or not content or any(ord(character) < 32 and character not in '\t\r\n' for character in content):
            raise ValueError('Attachment must contain nonempty UTF-8 text without binary control characters')
        size = len(content.encode('utf-8'))
        if size > MAX_ATTACHMENT_BYTES: raise ValueError('Attachment exceeds the 8 KiB limit')
        return size

    async def create(self, session_id, body, workspace, check_path):
        ChatSessions(self.store).active(session_id)
        if not isinstance(body, dict) or set(body) not in ({'requestId', 'name', 'content'}, {'requestId', 'path'}):
            raise ValueError('Provide a local text file or a workspace-relative file path')
        identifier = body['requestId']
        if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', identifier):
            raise ValueError('Invalid attachment request ID')
        revision = self.store.revision()
        path = body.get('path')
        if 'path' in body:
            if not isinstance(path, str): raise ValueError('Invalid workspace file path')
            check_path(path)
            try: content = (await workspace.read(path))['content']
            except OSError: raise ValueError('Workspace attachment could not be read') from None
            except UnicodeError: raise ValueError('Attachment must be UTF-8 text') from None
            name = PurePosixPath(path).name
        else:
            name, content = body['name'], body['content']
        if revision != self.store.revision(): raise ValueError('Context changed while preparing attachment; select it again')
        ChatSessions(self.store).active(session_id)
        size = self._validate_content(name, content)
        digest = hashlib.sha256(content.encode('utf-8')).hexdigest()
        existing = self.store.db.execute('SELECT * FROM chat_attachments WHERE id=?', (identifier,)).fetchone()
        if existing:
            if (existing['session_id'],existing['name'],existing['digest'],existing['workspace_path']) != (session_id,name,digest,path):
                raise ValueError('Attachment request ID already belongs to another file')
            return self.metadata(session_id, identifier)
        if self.store.db.execute('SELECT count(*) FROM chat_attachments').fetchone()[0] >= 1000:
            raise ValueError('Attachment limit reached (1000); remove unused attachments before adding more')
        self.store.db.execute('INSERT INTO chat_attachments VALUES (?,?,?,?,?,?,?,?)',
                              (identifier,session_id,name,content,path,digest,size,now_ms()))
        return self.metadata(session_id, identifier)

    async def resolve(self, session_id, identifier, workspace, check_path):
        row = self._row(session_id, identifier)
        content = row['content']
        if row['workspace_path']:
            check_path(row['workspace_path'])
            try: content = (await workspace.read(row['workspace_path']))['content']
            except OSError: raise ValueError('Workspace attachment could not be read; remove it and select another file') from None
            except UnicodeError: raise ValueError('Attachment must be UTF-8 text') from None
        current = self._row(session_id, identifier)
        if hashlib.sha256(content.encode('utf-8')).hexdigest() != current['digest']:
            raise ValueError('Workspace attachment changed; remove it and select the current file before sending')
        return {**self.metadata(session_id, identifier), 'content': content}

    def remove(self, session_id, identifier):
        self._row(session_id, identifier)
        self.store.db.execute('DELETE FROM chat_attachments WHERE id=? AND session_id=?', (identifier, session_id))
        return dict(removed=True)

    def forget_claims(self, phrases):
        for phrase in phrases:
            if phrase: self.store.db.execute('DELETE FROM chat_attachments WHERE instr(content,?)>0 OR instr(name,?)>0', (phrase,phrase))
