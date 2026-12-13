import json
from importlib.resources import files

from harness.knowledge.sessions import DEFAULT_SESSION_ID


REACTION_CATALOG = json.loads(files('harness.persistence').joinpath('reaction_catalog.json').read_text(encoding='utf-8'))
REACTION_NAMES = tuple(entry['name'] for entry in REACTION_CATALOG)


def initialize_message_reactions(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS chat_message_reactions (
            message_id TEXT NOT NULL,
            actor TEXT NOT NULL CHECK(actor IN ('user','assistant')),
            reaction TEXT NOT NULL,
            PRIMARY KEY(message_id, actor)
        );
        CREATE TRIGGER IF NOT EXISTS chat_message_reactions_removed AFTER DELETE ON messages BEGIN
            DELETE FROM chat_message_reactions WHERE message_id=old.id;
        END;
    ''')


class MessageReactions:
    def __init__(self, store):
        self.store = store
        self.db = store.db

    def attach(self, messages):
        if not messages:
            return
        by_id = {message['id']: [] for message in messages}
        placeholders = ','.join('?' for _ in by_id)
        rows = self.db.execute(f'''SELECT message_id,actor,reaction FROM chat_message_reactions
            WHERE message_id IN ({placeholders}) ORDER BY actor''', tuple(by_id))
        for row in rows:
            by_id[row['message_id']].append(dict(actor=row['actor'], reaction=row['reaction']))
        for message in messages:
            message['reactions'] = by_id[message['id']]

    def set_user(self, session_id, message_id, reaction):
        return self._set(session_id, message_id, 'user', reaction)

    def set_assistant(self, session_id, message_id, reaction):
        if reaction is None:
            raise ValueError('Choose a supported reaction')
        return self._set(session_id, message_id, 'assistant', reaction)

    def _set(self, session_id, message_id, actor, reaction):
        if reaction is not None and reaction not in REACTION_NAMES:
            raise ValueError('Choose a supported reaction')

        def work():
            message = self.db.execute('''SELECT m.role FROM messages m
                LEFT JOIN chat_message_sessions s ON s.message_id=m.id
                WHERE m.id=? AND coalesce(s.session_id,?)=?''', (message_id, DEFAULT_SESSION_ID, session_id)).fetchone()
            allowed_roles = ('user',) if actor == 'assistant' else ('user', 'assistant')
            if not message or message['role'] not in allowed_roles:
                raise ValueError('Chat message not found')
            if reaction is None:
                self.db.execute('DELETE FROM chat_message_reactions WHERE message_id=? AND actor=?', (message_id, actor))
            else:
                self.db.execute('''INSERT INTO chat_message_reactions VALUES (?,?,?)
                    ON CONFLICT(message_id, actor) DO UPDATE SET reaction=excluded.reaction''', (message_id, actor, reaction))
            rows = self.db.execute('''SELECT actor,reaction FROM chat_message_reactions
                WHERE message_id=? ORDER BY actor''', (message_id,))
            return dict(messageId=message_id, reactions=[dict(row) for row in rows])

        return self.store._tx(work)
