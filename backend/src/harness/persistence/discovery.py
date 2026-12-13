import json


def initialize_discovery(db):
    db.executescript('''
      CREATE TABLE IF NOT EXISTS discovery_items(
        id TEXT PRIMARY KEY,kind TEXT NOT NULL,dedupe_key TEXT NOT NULL UNIQUE,
        payload TEXT NOT NULL,source_snapshot TEXT NOT NULL,run_id TEXT NOT NULL,
        state TEXT NOT NULL,feedback TEXT,created_at INTEGER NOT NULL,expires_at INTEGER NOT NULL);
    ''')
    for kind, table in [('message', 'messages'), ('memory', 'memories'), ('goal', 'goals'), ('document', 'memory_documents')]:
        db.executescript(f'''
          CREATE TRIGGER IF NOT EXISTS discovery_{kind}_removed AFTER DELETE ON {table} BEGIN
            DELETE FROM discovery_items WHERE EXISTS
              (SELECT 1 FROM json_each(discovery_items.payload,'$.sourceIds') WHERE value='{kind}:' || old.id);
          END;
        ''')


def forget_discovery(db, source_refs, phrases):
    refs = {ref if ':' in ref else 'message:' + ref for ref in source_refs}
    for row in db.execute('SELECT id,payload FROM discovery_items').fetchall():
        payload = json.loads(row['payload'])
        text = '\n'.join(value for value in payload.values() if isinstance(value, str))
        if refs.intersection(payload['sourceIds']) or any(phrase and phrase in text for phrase in phrases):
            db.execute('DELETE FROM discovery_items WHERE id=?', (row['id'],))
