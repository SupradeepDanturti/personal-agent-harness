import json
import re
import tempfile
import unittest
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

from harness.application.runtime import Runtime
from harness.core.config import Config
from tests.ui_acceptance import ROOT, TOKEN, serve


class DiscoveryUIAcceptance(unittest.TestCase):
    def test_agent_cards_drafts_feedback_export_and_connector_search(self):
        def factory(config, store):
            store.set_setting('nightlyDreamEnabled', False)
            async def runner(config, prompt, context, caps):
                source = store.list_messages(1)[0]
                for kind, headline in [('update', 'Project research is ready'), ('idea', 'Review the next project milestone')]:
                    await caps.operate('discovery', json.dumps(dict(action='publish', kind=kind, headline=headline,
                        summary='A retained project source supports this result', reason='The project has a useful next step',
                        proposedAction='Review the plan and decide on the next milestone',
                        sourceIds=['message:' + source['id']], deliveryKey='fixture-' + kind)))
                caps.on_usage(2, 2)
                return 'Research complete'
            return Runtime(config, store=store, runner=runner)
        with tempfile.TemporaryDirectory(prefix='harness-discovery-ui-') as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', port=0, token=TOKEN, encryption_secret=TOKEN,
                            api_key='synthetic', frontend_dir=ROOT / 'frontend/dist', daily_token_limit=10000, run_token_reservation=100)
            with serve(config, factory) as origin, sync_playwright() as playwright:
                with httpx.Client(base_url=origin, trust_env=False, headers={'Authorization': 'Bearer ' + TOKEN}) as api:
                    response = api.post('/api/chat', json={'message': 'Review the synthetic project', 'requestId': 'discovery-fixture'})
                    response.raise_for_status()
                    self.assertEqual(len(api.get('/api/discovery').json()['items']), 2)
                    browser = playwright.chromium.launch()
                    try:
                        page = browser.new_page(viewport={'width': 1440, 'height': 950}, accept_downloads=True)
                        page.goto(origin)
                        page.get_by_label('Workspace access token').fill(TOKEN)
                        page.get_by_role('button', name='Connect workspace', exact=True).click()
                        composer = page.get_by_label('Message your assistant')
                        composer.fill('Keep my existing draft')
                        page.goto(origin + '/#/feed')
                        expect(page.get_by_role('heading', name='Project research is ready')).to_be_visible()
                        page.get_by_text('Why this update', exact=True).click()
                        expect(page.get_by_text('The project has a useful next step', exact=True)).to_be_visible()
                        page.get_by_role('button', name='Edit feed instructions', exact=True).click()
                        page.get_by_label('Feed instructions', exact=True).fill('Unsaved instructions')
                        page.get_by_role('button', name='Cancel instructions', exact=True).click()
                        self.assertEqual(api.get('/api/discovery').json()['settings']['instructions'], '')
                        for width in (390, 320, 1440):
                            page.set_viewport_size({'width': width, 'height': 950})
                            self.assertFalse(page.evaluate('document.documentElement.scrollWidth > window.innerWidth + 1'))
                        page.get_by_role('button', name='Discuss', exact=True).click()
                        expect(composer).to_have_value(re.compile('Keep my existing draft.*Discuss this update', re.S))
                        self.assertEqual(len(api.get('/api/history').json()['messages']), 2)
                        page.goto(origin + '/#/ideas')
                        idea = page.get_by_role('heading', name='Review the next project milestone')
                        expect(idea).to_be_visible()
                        page.get_by_role('button', name='Not interested', exact=True).click()
                        expect(idea).to_have_count(0)
                        page.reload()
                        expect(idea).to_have_count(0)
                        page.get_by_label('Show dismissed', exact=True).check()
                        expect(idea).to_be_visible()
                        page.get_by_role('button', name='Undo feedback', exact=True).click()
                        page.get_by_role('button', name="Let's do it — review draft", exact=True).click()
                        expect(composer).to_have_value(re.compile('Keep my existing draft.*Review this proposed next step', re.S))
                        self.assertEqual(len(api.get('/api/history').json()['messages']), 2)
                        page.get_by_role('button', name='Settings', exact=True).click()
                        dialog = page.get_by_role('dialog', name='Settings', exact=True)
                        dialog.get_by_role('tab', name='Data controls', exact=True).click()
                        dialog.get_by_role('button', name='Choose export records', exact=True).click()
                        expect(dialog.get_by_role('button', name='Preview export', exact=True)).to_be_disabled()
                        dialog.get_by_role('button', name='Cancel export', exact=True).click()
                        expect(dialog.get_by_role('button', name='Download selected work', exact=True)).to_have_count(0)
                        dialog.get_by_role('button', name='Choose export records', exact=True).click()
                        dialog.get_by_role('checkbox').first.check()
                        dialog.get_by_role('button', name='Preview export', exact=True).click()
                        expect(dialog.get_by_label('Export preview')).to_be_visible()
                        with page.expect_download() as download:
                            dialog.get_by_role('button', name='Download selected work', exact=True).click()
                        self.assertEqual(download.value.suggested_filename, 'personal-harness-export.zip')
                        dialog.get_by_role('tab', name='Connectors', exact=True).click()
                        search = dialog.get_by_label('Search connectors', exact=True)
                        search.fill('slack')
                        expect(dialog.get_by_role('button', name='Refresh Slack connection', exact=True)).to_be_visible()
                        expect(dialog.get_by_role('button', name='Refresh Mastodon connection', exact=True)).to_have_count(0)
                        search.fill('email')
                        expect(dialog.get_by_role('heading', name='Google Workspace', exact=True)).to_be_visible()
                        expect(dialog.get_by_role('button', name='Refresh Slack connection', exact=True)).to_have_count(0)
                        search.fill('no-matching-service')
                        expect(dialog.get_by_text('No additional supported services match this search.', exact=True)).to_be_visible()
                        dialog.get_by_role('button', name='Close settings', exact=True).click()
                        page.goto(origin + '/#/connections')
                        for width in (1440, 390, 320):
                            page.set_viewport_size({'width': width, 'height': 950})
                            page.get_by_label('Search connectors', exact=True).fill('slack')
                            expect(page.get_by_role('button', name='Verify Slack account and save encrypted token', exact=True)).to_be_visible()
                            overflow = page.evaluate('document.documentElement.scrollWidth > window.innerWidth + 1')
                            self.assertFalse(overflow, f'Horizontal overflow at {width}')
                            page.get_by_label('Search connectors', exact=True).fill('slack connected')
                            expect(page.get_by_role('button', name='Refresh Slack connection', exact=True)).to_have_count(0)
                    finally:
                        browser.close()


if __name__ == '__main__': unittest.main()
