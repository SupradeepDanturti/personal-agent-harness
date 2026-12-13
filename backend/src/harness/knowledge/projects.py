import json
import time
from uuid import uuid4


def initialize_projects(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS goal_details(goal_id TEXT PRIMARY KEY,creator TEXT NOT NULL,parent_id TEXT,source_message_id TEXT,source_task_id TEXT,run_id TEXT,revision INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS spaces(id TEXT PRIMARY KEY,title TEXT NOT NULL,description TEXT NOT NULL,creator TEXT NOT NULL,owner_edited INTEGER NOT NULL,revision INTEGER NOT NULL,created_at INTEGER NOT NULL,updated_at INTEGER NOT NULL,opened_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS space_links(space_id TEXT NOT NULL,kind TEXT NOT NULL,record_id TEXT NOT NULL,creator TEXT NOT NULL,source_message_id TEXT,source_task_id TEXT,run_id TEXT,PRIMARY KEY(space_id,kind,record_id));
    CREATE TABLE IF NOT EXISTS space_link_corrections(space_id TEXT NOT NULL,kind TEXT NOT NULL,record_id TEXT NOT NULL,PRIMARY KEY(space_id,kind,record_id));
    CREATE TABLE IF NOT EXISTS chat_title_details(session_id TEXT PRIMARY KEY,origin TEXT NOT NULL,revision INTEGER NOT NULL,source_message_id TEXT);
    """)


def invalidate_projects(db):
    condition="source_message_id IS NOT NULL AND ('message:'||source_message_id IN (SELECT reference FROM retired_document_sources) OR source_message_id NOT IN (SELECT id FROM messages))"
    db.execute("UPDATE chat_sessions SET title='New conversation' WHERE id IN (SELECT session_id FROM chat_title_details WHERE origin='generated' AND "+condition+")")
    db.execute("UPDATE chat_title_details SET origin='default',revision=revision+1,source_message_id=NULL WHERE origin='generated' AND "+condition)
    db.execute("UPDATE spaces SET title='Space needs review',description='',revision=revision+1 WHERE owner_edited=0 AND id IN (SELECT space_id FROM space_links WHERE "+condition+")")
    db.execute('DELETE FROM space_links WHERE '+condition)


def label(value, maximum=200):
    if not isinstance(value,str) or not value.strip() or len(value)>maximum or any(ord(c)<32 for c in value):
        raise ValueError(f'Title must have 1-{maximum} characters without control characters')
    return value.strip()


def description(value):
    if not isinstance(value,str) or len(value)>12000: raise ValueError('Description must be text of at most 12000 characters')
    return value


class GoalDetails:
    def __init__(self,store): self.store=store

    def read(self,identifier):
        row=self.store.db.execute('SELECT * FROM goal_details WHERE goal_id=?',(identifier,)).fetchone()
        result=dict(creator=row['creator'] if row else 'unknown',parentId=row['parent_id'] if row else None,sourceMessageId=row['source_message_id'] if row else None,sourceTaskId=row['source_task_id'] if row else None,runId=row['run_id'] if row else None,revision=row['revision'] if row else 1)
        source=result['sourceMessageId']
        linked=self.store.db.execute('SELECT session_id FROM chat_message_sessions WHERE message_id=? AND EXISTS(SELECT 1 FROM messages WHERE id=?)',(source,source)).fetchone() if source else None
        result['sourceSessionId']=linked[0] if linked and not self.retired(source) else None
        result['sourceAvailable']=bool(result['sourceSessionId'])
        return result

    def retired(self,identifier):
        return bool(self.store.db.execute('SELECT 1 FROM retired_document_sources WHERE reference=?',('message:'+identifier,)).fetchone())

    def validate_parent(self,identifier,parent):
        seen={identifier}
        while parent:
            if parent in seen: raise ValueError('Goal parent cycle')
            seen.add(parent)
            if not self.store.db.execute('SELECT 1 FROM goals WHERE id=?',(parent,)).fetchone(): raise ValueError('Parent goal not found')
            parent=self.read(parent)['parentId']

    def save(self,identifier,body,origin=None):
        prior=self.read(identifier); origin=origin or {}
        if 'expectedRevision' in body and (type(body['expectedRevision']) is not int or body['expectedRevision']!=prior['revision']): raise ValueError('Goal revision conflict; reload before editing')
        parent=body.get('parentId',prior['parentId'])
        if parent is not None and not isinstance(parent,str): raise ValueError('Invalid parent goal')
        self.validate_parent(identifier,parent)
        existing=self.store.db.execute('SELECT 1 FROM goals WHERE id=?',(identifier,)).fetchone()
        self.store.db.execute('INSERT INTO goal_details VALUES (?,?,?,?,?,?,?) ON CONFLICT(goal_id) DO UPDATE SET parent_id=excluded.parent_id,revision=excluded.revision',(identifier,origin.get('creator',prior['creator']),parent,origin.get('sourceMessageId',prior['sourceMessageId']),origin.get('sourceTaskId',prior['sourceTaskId']),origin.get('runId',prior['runId']),prior['revision']+1 if existing else 1))


class Spaces:
    def __init__(self,store,workspace): self.store=store; self.workspace=workspace

    def resolve(self,kind,identifier):
        if not isinstance(identifier,str) or not identifier or len(identifier)>500: raise ValueError('Invalid linked record')
        if kind=='chat':
            from harness.knowledge.sessions import ChatSessions
            item=ChatSessions(self.store).get(identifier)
            return dict(title=item['title'],view='Chat',id=identifier)
        if kind=='document':
            from harness.knowledge.documents import MemoryDocuments
            item=MemoryDocuments(self.store).read(identifier)
            if item['needsReview']: raise ValueError('Document requires review')
            return dict(title=item['path'],view='Memory',id=identifier)
        if kind=='goal':
            item=next((g for g in self.store.list_goals() if g['id']==identifier),None)
            if not item: raise ValueError('Goal not found')
            return dict(title=item['title'],view='Goals',id=identifier)
        if kind=='artifact':
            target=self.workspace._checked(identifier)
            if not target.is_file() or identifier.startswith('memory/'): raise ValueError('Artifact not available')
            return dict(title=identifier,view='Files',id=identifier)
        raise ValueError('Supported link types: chat, document, artifact, goal')

    def read(self,identifier,opened=False):
        row=self.store.db.execute('SELECT * FROM spaces WHERE id=?',(identifier,)).fetchone()
        if not row: raise ValueError('Space not found')
        if opened: self.store.db.execute('UPDATE spaces SET opened_at=? WHERE id=?',(int(time.time()*1000),identifier))
        links=[]; retired_source=False
        for link in self.store.db.execute('SELECT * FROM space_links WHERE space_id=? ORDER BY kind,record_id',(identifier,)):
            source=link['source_message_id']
            if source and (GoalDetails(self.store).retired(source) or not self.store.db.execute('SELECT 1 FROM messages WHERE id=?',(source,)).fetchone()):
                retired_source=True
                continue
            try: target=self.resolve(link['kind'],link['record_id'])
            except (ValueError,OSError): continue
            session=self.store.db.execute('SELECT session_id FROM chat_message_sessions WHERE message_id=?',(source,)).fetchone() if source else None
            links.append(dict(kind=link['kind'],recordId=link['record_id'],creator=link['creator'],sourceMessageId=source,sourceSessionId=session[0] if session else None,sourceTaskId=link['source_task_id'],runId=link['run_id'],**target))
        if retired_source and not row['owner_edited']:
            self.store.db.execute("UPDATE spaces SET title='Space needs review',description='',revision=revision+1 WHERE id=? AND title!='Space needs review'",(identifier,))
            row=self.store.db.execute('SELECT * FROM spaces WHERE id=?',(identifier,)).fetchone()
        return dict(id=row['id'],title=row['title'],description=row['description'],creator=row['creator'],ownerEdited=bool(row['owner_edited']),revision=row['revision'],createdAt=row['created_at'],updatedAt=row['updated_at'],openedAt=row['opened_at'],links=links)

    def list(self): return dict(spaces=[self.read(row[0]) for row in self.store.db.execute('SELECT id FROM spaces ORDER BY updated_at DESC LIMIT 200')])

    def save(self,body,origin=None,owner=False):
        if not isinstance(body,dict) or set(body)-{'action','id','title','description','expectedRevision','links','remove'}: raise ValueError('Invalid space fields')
        origin=origin or {}; identifier=body.get('id'); title=label(body['title']) if 'title' in body else None
        if not identifier and not title: raise ValueError('Supply a space title or ID')
        if not identifier:
            prior=self.store.db.execute('SELECT id FROM spaces WHERE lower(title)=lower(?)',(title,)).fetchone()
            identifier=prior[0] if prior else str(uuid4())
        def work():
            row=self.store.db.execute('SELECT * FROM spaces WHERE id=?',(identifier,)).fetchone()
            if row and 'expectedRevision' not in body and origin.get('runId'):
                retained=self.store.db.execute('SELECT 1 FROM space_links WHERE space_id=? AND run_id=?',(identifier,origin['runId'])).fetchone()
                if retained and all(self.store.db.execute('SELECT 1 FROM space_links WHERE space_id=? AND kind=? AND record_id=?',(identifier,link.get('kind'),link.get('id'))).fetchone() for link in body.get('links',[])) and not body.get('remove') and (not title or title==row['title']) and body.get('description',row['description'])==row['description']: return self.read(identifier)
            if row:
                if body.get('expectedRevision')!=row['revision']: raise ValueError('Space revision conflict; read the space before editing')
                if row['owner_edited'] and not owner and any(k in body for k in ('title','description')): raise ValueError('Owner-edited space details are protected')
            links=body.get('links',[]); removals=body.get('remove',[])
            if not isinstance(links,list) or not isinstance(removals,list) or len(links)+len(removals)>100: raise ValueError('Supply at most 100 links')
            for link in [*links,*removals]:
                if not isinstance(link,dict) or set(link)!={'kind','id'}: raise ValueError('Each link needs kind and id')
                if link['kind'] not in ('chat','document','artifact','goal'): raise ValueError('Invalid link kind')
            for link in links:
                self.resolve(link['kind'],link['id'])
                if not owner and self.store.db.execute('SELECT 1 FROM space_link_corrections WHERE space_id=? AND kind=? AND record_id=?',(identifier,link['kind'],link['id'])).fetchone(): raise ValueError('Owner removed this link')
            now=int(time.time()*1000)
            if row:
                self.store.db.execute('UPDATE spaces SET title=?,description=?,owner_edited=?,revision=revision+1,updated_at=? WHERE id=?',(title or row['title'],description(body.get('description',row['description'])),int(owner or row['owner_edited']),now,identifier))
            else:
                self.store.db.execute('INSERT INTO spaces VALUES (?,?,?,?,?,?,?,?,?)',(identifier,title,description(body.get('description','')),'owner' if owner else 'assistant',int(owner),1,now,now,now))
            for link in links:
                self.store.db.execute('INSERT INTO space_links VALUES (?,?,?,?,?,?,?) ON CONFLICT(space_id,kind,record_id) DO NOTHING',(identifier,link['kind'],link['id'],'owner' if owner else 'assistant',origin.get('sourceMessageId'),origin.get('sourceTaskId'),origin.get('runId')))
                if owner: self.store.db.execute('DELETE FROM space_link_corrections WHERE space_id=? AND kind=? AND record_id=?',(identifier,link['kind'],link['id']))
            for link in removals:
                self.store.db.execute('DELETE FROM space_links WHERE space_id=? AND kind=? AND record_id=?',(identifier,link['kind'],link['id']))
                if owner: self.store.db.execute('INSERT OR IGNORE INTO space_link_corrections VALUES (?,?,?)',(identifier,link['kind'],link['id']))
            return self.read(identifier)
        return self.store._tx(work)
