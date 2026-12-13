import tempfile
import unittest
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

from harness.application.runtime import Runtime
from harness.core.config import Config
from tests.ui_acceptance import ROOT, TOKEN, serve


class ExpandedReactionsUIAcceptance(unittest.TestCase):
    def test_quick_and_expanded_picker_keyboard_mobile_reload_and_agent_acknowledgment(self):
        async def runner(config,prompt,context,caps):
            caps.on_usage(3,3)
            if prompt=='Thanks for the project': caps.react_to_message('folded_hands')
            return 'Synthetic reply'
        def factory(config,store):
            store.set_setting('nightlyDreamEnabled',False)
            return Runtime(config,store=store,runner=runner)
        with tempfile.TemporaryDirectory(prefix='reaction-picker-ui-') as folder:
            root=Path(folder)
            config=Config(root=root,data_dir=root/'.assistant',port=0,token=TOKEN,encryption_secret=TOKEN,api_key='synthetic-model',frontend_dir=ROOT/'frontend/dist')
            with sync_playwright() as playwright, serve(config,factory) as origin, httpx.Client(base_url=origin,headers={'Authorization':'Bearer '+TOKEN},trust_env=False) as api:
                first=api.post('/api/chat',json={'message':'Synthetic project ready'},timeout=30).json()
                second=api.post('/api/chat',json={'message':'Thanks for the project'},timeout=30).json()
                self.assertIsNone(second['assistantMessageId'])
                browser=playwright.chromium.launch()
                try:
                    page=browser.new_page(viewport={'width':320,'height':844})
                    page.goto(origin)
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button',name='Connect workspace',exact=True).click()
                    log=page.get_by_role('log',name='Conversation')
                    expect(log.get_by_role('img',name='Assistant reacted with Folded hands')).to_have_count(1)
                    message=log.locator('article').filter(has=page.get_by_text('Synthetic project ready',exact=True))
                    for label in ['Thumbs up','Heart','Laugh','Surprised','Sad','Celebrate']:
                        message.get_by_role('button',name='Add reaction',exact=True).click() if label=='Thumbs up' else message.get_by_role('button',name='Change reaction, currently',exact=False).click()
                        page.get_by_role('button',name=label,exact=True).click()
                        expect(message.get_by_role('button',name='Change reaction, currently '+label,exact=True)).to_be_visible()
                    trigger=message.get_by_role('button',name='Change reaction, currently Celebrate',exact=True)
                    trigger.click()
                    page.get_by_role('button',name='Celebrate',exact=True).click()
                    trigger=message.get_by_role('button',name='Add reaction',exact=True)
                    trigger.click()
                    expect(page.get_by_role('button',name='Thumbs up',exact=True)).to_be_focused()
                    page.keyboard.press('ArrowRight')
                    expect(page.get_by_role('button',name='Heart',exact=True)).to_be_focused()
                    page.get_by_role('button',name='More reactions',exact=True).click()
                    expect(page.get_by_label('Search reactions',exact=True)).to_be_focused()
                    panel=page.get_by_role('group',name='Choose a reaction',exact=True)
                    box=panel.bounding_box()
                    self.assertGreaterEqual(box['x'],0)
                    self.assertGreaterEqual(box['y'],0)
                    self.assertLessEqual(box['x']+box['width'],320)
                    self.assertLessEqual(box['y']+box['height'],844)
                    page.get_by_label('Search reactions',exact=True).fill('unmatched synthetic label')
                    expect(page.get_by_text('No matching reactions.',exact=True)).to_be_visible()
                    page.keyboard.press('Escape')
                    expect(page.get_by_role('button',name='More reactions',exact=True)).to_be_focused()
                    page.keyboard.press('Escape')
                    expect(trigger).to_be_focused()
                    expect(trigger).to_have_attribute('aria-expanded','false')
                    trigger.click()
                    page.get_by_role('button',name='More reactions',exact=True).click()
                    page.get_by_label('Reaction category',exact=True).select_option('Hand gestures')
                    page.get_by_label('Search reactions',exact=True).fill('folded')
                    page.get_by_role('button',name='Folded hands',exact=True).click()
                    expect(message.get_by_role('button',name='Change reaction, currently Folded hands',exact=True)).to_be_visible()
                    page.reload()
                    expect(log.get_by_role('img',name='Assistant reacted with Folded hands')).to_have_count(1)
                    expect(message.get_by_role('button',name='Change reaction, currently Folded hands',exact=True)).to_be_visible()
                    rows=api.get('/api/chat-sessions/legacy/messages').json()['messages']
                    self.assertEqual(len(rows),3)
                    self.assertEqual(next(row for row in rows if row['id']==first['userMessageId'])['reactions'],[{'actor':'user','reaction':'folded_hands'}])
                    self.assertEqual(next(row for row in rows if row['id']==second['userMessageId'])['reactions'],[{'actor':'assistant','reaction':'folded_hands'}])
                finally: browser.close()


if __name__=='__main__': unittest.main()
