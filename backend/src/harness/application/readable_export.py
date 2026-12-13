import base64
import io
import json
import zipfile

from harness.application.discovery import contains_credentials, digest
from harness.core.utils import now_ms
from harness.persistence.message_reactions import MessageReactions


class ReadableExport:
    def __init__(self, runtime):
        self.runtime = runtime
        self.store = runtime.store

    def catalog(self):
        documents = []
        offset = 0
        while offset is not None:
            page = self.runtime.documents.list(offset)
            documents.extend(dict(id=d['id'], label=d['path'], kind='document', unavailable=d['needsReview']) for d in page['documents'])
            offset = page['nextOffset']
        sessions = self.runtime.chats.list() + self.runtime.chats.list(True)
        return dict(items=[dict(id=s['id'], label=s['title'], kind='conversation') for s in sessions]
                    + [dict(id=g['id'], label=g['title'], kind='goal') for g in self.store.list_goals()] + documents)

    def records(self, selection):
        if not isinstance(selection, list) or not 1 <= len(selection) <= 100:
            raise ValueError('Select 1-100 conversations, goals or documents')
        records = []
        seen = set()
        for selected in selection:
            if not isinstance(selected, dict) or set(selected) != {'kind', 'id'}: raise ValueError('Invalid export selection')
            kind, identifier = selected['kind'], selected['id']
            if kind not in ('conversation', 'goal', 'document'): raise ValueError('Unsupported export kind')
            if not isinstance(identifier, str) or len(identifier) > 200: raise ValueError('Invalid export ID')
            if (kind, identifier) in seen: continue
            seen.add((kind, identifier))
            if kind == 'conversation':
                session = self.runtime.chats.get(identifier)
                messages = []
                before = None
                while True:
                    page = self.runtime.chats.messages(identifier, before, 100)
                    messages = page['messages'] + messages
                    if len(messages) > 10000: raise ValueError('Conversation exceeds export limit; choose a smaller scope')
                    if not page['hasMore']: break
                    before = page['nextBefore']
                retired = {row[0].removeprefix('message:') for row in self.store.db.execute("SELECT reference FROM retired_document_sources WHERE reference LIKE 'message:%'")}
                retired.update(row[0] for row in self.store.db.execute("SELECT assistant_message_id FROM chat_turns WHERE 'message:' || user_message_id IN (SELECT reference FROM retired_document_sources)") if row[0])
                messages = [m for m in messages if m['id'] not in retired and '[forgotten]' not in m['content'] and '[redacted]' not in m['content'].lower()]
                MessageReactions(self.store).attach(messages)
                turns = self.runtime.chat_turns.for_messages([m['id'] for m in messages if m['role'] == 'user'])
                turns = [{k: t[k] for k in ('id', 'sessionId', 'status', 'userMessageId', 'assistantMessageId', 'runId', 'createdAt', 'updatedAt')} for t in turns]
                record = dict(kind=kind, session=session, messages=messages, turns=turns)
            elif kind == 'goal':
                goal = next((g for g in self.store.list_goals() if g['id'] == identifier), None)
                if goal is None: raise ValueError('Selected goal is unavailable')
                record = dict(kind=kind, goal=goal)
            elif kind == 'document':
                document = self.runtime.documents.read(identifier)
                if document['needsReview']: raise ValueError('Selected document needs review; export cancelled')
                if document['sourceIds']: self.runtime.documents.sources(document['sourceIds'], nightly=document['path'].startswith('memory/dreams/'))
                record = dict(kind=kind, document=document)
            else: raise ValueError('Unsupported export kind')
            encoded = json.dumps(record, ensure_ascii=False)
            if '[forgotten]' in encoded or '[redacted]' in encoded.lower(): raise ValueError('Selected record contains redacted content; export cancelled')
            if contains_credentials(record): raise ValueError('Selected record contains credential-like text; export cancelled')
            records.append(record)
        if len(json.dumps(records, ensure_ascii=False).encode()) > 10000000: raise ValueError('Selection exceeds 10 MB; export a smaller selection')
        return records

    def preview(self, selection):
        records = self.records(selection)
        return dict(schemaVersion=1, digest=digest(records), count=len(records),
                    records=[dict(kind=r['kind'], id=(r.get('session') or r.get('goal') or r.get('document'))['id'],
                                  label=(r.get('session') or r.get('goal') or r.get('document')).get('title', r.get('document', {}).get('path')),
                                  messageCount=len(r.get('messages', []))) for r in records],
                    notice='Only selected retained records are included. Unselected source content, credentials, configuration, browser state and run context are excluded.')

    def download(self, selection, expected_digest):
        def work():
            records = self.records(selection)
            if not expected_digest or digest(records) != expected_digest: raise ValueError('Selected sources changed since preview; preview again')
            manifest = dict(schemaVersion=1, createdAt=now_ms(), digest=expected_digest, selection=selection,
                            recordCount=len(records), files=['records.json', 'work.md'])
            markdown = ['# Personal Harness export', '', f'Schema version: 1 · Exported at: {manifest["createdAt"]}', '']
            for record in records:
                entity = record.get('session') or record.get('goal') or record.get('document')
                markdown += [f'## {entity.get("title", entity.get("path"))}', '', f'Reference: {record["kind"]}:{entity["id"]}', '',
                             '```json', json.dumps(entity, ensure_ascii=False, indent=2), '```', '']
                for message in record.get('messages', []):
                    markdown += [f'### {message["role"]} · {message["createdAt"]}', '', message['content'], '',
                                 f'Reference: message:{message["id"]}', f'Reactions: {json.dumps(message.get("reactions", []), ensure_ascii=False)}', '']
            target = io.BytesIO()
            with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
                archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
                archive.writestr('records.json', json.dumps(records, ensure_ascii=False, indent=2))
                archive.writestr('work.md', '\n'.join(markdown))
            return dict(filename='personal-harness-export.zip', contentType='application/zip', base64=base64.b64encode(target.getvalue()).decode(), manifest=manifest)
        return self.store._tx(work)
