import json
import tempfile
import unittest
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

from harness.application.runtime import Runtime
from harness.core.config import Config
from tests.ui_acceptance import ROOT, TOKEN, serve


class ProjectsUIAcceptance(unittest.TestCase):
    def test_agent_projects_goal_edits_discuss_draft_and_library_links(self):
        async def runner(config,prompt,context,caps):
            async def operate(operation,body): return await caps.operate(operation,json.dumps(body))
            goal=await operate('goals',dict(action='create',title='Festival plan',description='Choose a venue'))
            doc=await operate('memory_documents',dict(action='save',path='memory/agent/festival.md',content='# Synthetic festival note',sourceIds=['message:'+goal['sourceMessageId']]))
            await operate('files',dict(action='write',path='festival.md',content='Synthetic festival artifact'))
            await operate('spaces',dict(action='save',title='Festival project',links=[dict(kind='chat',id=goal['sourceSessionId']),dict(kind='goal',id=goal['id']),dict(kind='document',id=doc['id']),dict(kind='artifact',id='festival.md')]))
            await operate('chat_title',dict(title='Festival planning'))
            caps.on_usage(3,3)
            return 'Synthetic project ready'
        def factory(config,store):
            store.set_setting('nightlyDreamEnabled',False)
            return Runtime(config,store=store,runner=runner)
        with tempfile.TemporaryDirectory(prefix='project-ui-') as folder:
            root=Path(folder)
            config=Config(root=root,data_dir=root/'.assistant',port=0,token=TOKEN,encryption_secret=TOKEN,api_key='synthetic-model',frontend_dir=ROOT/'frontend/dist')
            with sync_playwright() as playwright, serve(config,factory) as origin, httpx.Client(base_url=origin,headers={'Authorization':'Bearer '+TOKEN},trust_env=False) as api:
                chat=api.post('/api/chat-sessions',json={}).json()
                response=api.post('/api/chat',json=dict(message='hey',sessionId=chat['id']),timeout=30)
                self.assertEqual(response.status_code,200,response.text)
                browser=playwright.chromium.launch()
                try:
                    page=browser.new_page(viewport={'width':1440,'height':950})
                    page.goto(origin+'/#/goals')
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button',name='Connect workspace',exact=True).click()
                    expect(page.get_by_role('heading',name='Festival plan',exact=True)).to_be_visible()
                    expect(page.get_by_text('Created by your assistant',exact=False)).to_be_visible()
                    page.get_by_role('button',name='Rename goal',exact=True).click()
                    page.get_by_label('Updated goal title').fill('Festival checklist')
                    page.get_by_label('Goal description').fill('Confirm the venue')
                    page.get_by_role('button',name='Save goal changes',exact=True).click()
                    expect(page.get_by_role('heading',name='Festival checklist',exact=True)).to_be_visible()
                    page.get_by_role('button',name='Discuss goal',exact=True).click()
                    composer=page.get_by_label('Message your assistant')
                    expect(composer).to_contain_text('')
                    expect(composer).to_have_value('Discuss goal '+api.get('/api/goals').json()['goals'][0]['id']+': Festival checklist\nConfirm the venue\nReview its current state before changing it.')
                    self.assertIn(chat['id'],page.url)
                    self.assertEqual(len(api.get('/api/chat-sessions/'+chat['id']+'/messages').json()['messages']),2)
                    composer.fill('Keep this unsent draft')
                    page.get_by_role('navigation',name='Main navigation').get_by_role('button',name='Goals',exact=True).click()
                    page.get_by_role('button',name='Discuss goal',exact=True).click()
                    expect(page.get_by_text('Your unsent chat draft is preserved.',exact=False)).to_be_visible()
                    page.get_by_role('button',name='Add subgoal',exact=True).click()
                    page.get_by_label('Subgoal title').fill('Reserve the park')
                    page.get_by_role('button',name='Save goal changes',exact=True).click()
                    expect(page.get_by_role('heading',name='Reserve the park',exact=True)).to_be_visible()
                    page.get_by_role('navigation',name='Main navigation').get_by_role('button',name='Library',exact=True).click()
                    expect(page.get_by_role('heading',name='Festival project',exact=True)).to_be_visible()
                    page.get_by_role('button',name='Open space',exact=True).click()
                    expect(page.get_by_label('Existing record ID or artifact path')).to_be_visible()
                    self.assertIn('id=',page.url)
                    page.get_by_role('button',name='Back to spaces',exact=True).click()
                    page.get_by_label('Record type').select_option('artifact')
                    page.get_by_role('button',name='artifact: festival.md',exact=True).click()
                    expect(page.get_by_label('File contents')).to_have_value('Synthetic festival artifact')
                    page.get_by_role('navigation',name='Main navigation').get_by_role('button',name='Library',exact=True).click()
                    page.get_by_role('button',name='Show grid',exact=True).click()
                    page.set_viewport_size({'width':320,'height':844})
                    self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'),320)
                    page.reload()
                    expect(page.get_by_role('heading',name='Festival project',exact=True)).to_be_visible()
                    self.assertEqual(api.get('/api/chat-sessions').json()['sessions'][0]['title'],'Festival planning')
                finally: browser.close()


if __name__=='__main__': unittest.main()
