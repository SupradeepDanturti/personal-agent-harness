from pathlib import Path
import asyncio
import threading
import unittest

import httpx
from playwright.sync_api import sync_playwright, expect

from harness.application.runtime import Runtime
from harness.core.config import Config
from tests.ui_acceptance import ROOT, TOKEN, serve
from tests.ui_sessions_acceptance import temporary_workspace


class ChatAttachmentsUIAcceptance(unittest.TestCase):
    def test_file_selection_drafts_queue_workspace_changes_and_narrow_layout(self):
        calls = []
        release = threading.Event()
        fixture = {}

        async def runner(config, prompt, context, caps):
            calls.append((prompt, context))
            if prompt == 'Hold attachments queue':
                while not release.is_set():
                    await asyncio.sleep(0.02)
            caps.on_usage(3, 3)
            return 'Synthetic attached reply: ' + prompt

        def factory(config, store):
            store.set_setting('nightlyDreamEnabled', False)
            runtime = Runtime(config, store=store, runner=runner)
            fixture['side'] = runtime.chats.create({'title': 'Attachment side chat'})['id']
            fixture['artifact'] = runtime.workspace.root / 'reports' / 'fixture.md'
            fixture['artifact'].parent.mkdir(parents=True)
            fixture['artifact'].write_text('WORKSPACE ORIGINAL MARKER', encoding='utf-8')
            return runtime

        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', port=0, token=TOKEN,
                            encryption_secret=TOKEN, api_key='synthetic-model-no-network',
                            frontend_dir=ROOT / 'frontend/dist', daily_token_limit=100000, run_token_reservation=100)
            with sync_playwright() as playwright, serve(config, factory) as origin:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(viewport={'width': 1440, 'height': 950})
                    page.set_default_timeout(10000)
                    errors = []
                    sends = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.on('request', lambda request: sends.append(request.post_data_json) if request.method == 'POST' and request.url.endswith('/api/chat-turns') else None)
                    page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(origin) else route.abort())
                    page.goto(origin)
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button', name='Connect workspace', exact=True).click()
                    composer = page.get_by_label('Message your assistant')
                    selector = page.get_by_label('Choose chat')
                    log = page.get_by_role('log', name='Conversation')

                    def button(name):
                        return page.get_by_role('button', name=name, exact=True)

                    def choose(name, content):
                        expect(button('Attach file')).to_be_enabled()
                        page.locator('.composer input[type=file]').set_input_files({'name': name, 'mimeType': 'text/plain', 'buffer': content})

                    expect(composer).to_be_enabled()
                    composer.fill('Keep original typed draft')
                    with page.expect_file_chooser() as chooser:
                        button('Attach file').click()
                    chooser.value.set_files([])
                    self.assertEqual(sends, [])
                    expect(composer).to_have_value('Keep original typed draft')
                    choose('unsupported.py', b'print(1)')
                    expect(page.get_by_role('alert')).to_contain_text('Choose a text')
                    choose('too-big.txt', b'x' * 8193)
                    expect(page.get_by_role('alert')).to_contain_text('8 KiB')
                    choose('binary.txt', bytes([255, 254, 0]))
                    expect(page.get_by_role('alert')).to_contain_text('UTF-8')
                    choose('first.md', b'FIRST LOCAL FILE MARKER')
                    expect(page.get_by_label('Draft attachments')).to_contain_text('first.md')
                    expect(button('Send message')).to_be_enabled()
                    saved = page.evaluate("JSON.parse(sessionStorage.getItem('assistant.workspaceDrafts'))")
                    self.assertNotIn('FIRST LOCAL FILE MARKER', str(saved))
                    self.assertEqual(len(__import__('json').loads(saved['chat-attachments:legacy'])), 1)
                    selector.select_option(fixture['side'])
                    expect(page.get_by_label('Draft attachments')).to_have_count(0)
                    expect(composer).to_have_value('')
                    selector.select_option('legacy')
                    expect(page.get_by_label('Draft attachments')).to_contain_text('first.md')
                    page.reload()
                    expect(page.get_by_label('Draft attachments')).to_contain_text('first.md')
                    expect(composer).to_have_value('Keep original typed draft')
                    button('Remove attachment first.md').click()
                    expect(page.get_by_label('Draft attachments')).to_have_count(0)
                    expect(composer).to_have_value('Keep original typed draft')
                    self.assertEqual(sends, [])
                    self.assertEqual(calls, [])

                    composer.fill('Hold attachments queue')
                    button('Send message').click()
                    expect(log).to_contain_text('Working on it.')
                    choose('first.md', b'FIRST LOCAL FILE MARKER')
                    expect(page.get_by_label('Draft attachments')).to_contain_text('first.md')
                    composer.fill('Review first local file')
                    button('Send message').click()
                    expect(log).to_contain_text('first.md')
                    expect(composer).to_have_value('')
                    choose('second.csv', b'key,value\nsecond,SECOND LOCAL FILE MARKER')
                    expect(page.get_by_label('Draft attachments')).to_contain_text('second.csv')
                    composer.fill('Review second local file')
                    button('Send message').click()
                    expect(log).to_contain_text('second.csv')
                    expect(log).to_contain_text('2 messages queued.')
                    page.reload()
                    expect(log).to_contain_text('2 messages queued.')
                    release.set()
                    expect(log).to_contain_text('Synthetic attached reply: Review second local file')
                    self.assertIn('FIRST LOCAL FILE MARKER', calls[1][1])
                    self.assertNotIn('SECOND LOCAL FILE MARKER', calls[1][1])
                    self.assertIn('SECOND LOCAL FILE MARKER', calls[2][1])
                    self.assertNotIn('FIRST LOCAL FILE MARKER', calls[2][1])
                    self.assertNotEqual(sends[1]['attachmentIds'], sends[2]['attachmentIds'])
                    self.assertTrue(all('content' not in body and 'path' not in body for body in sends))

                    composer.fill('Workspace draft stays')
                    button('Attach workspace file').click()
                    expect(page.get_by_label('Attachment workspace folder')).to_be_focused()
                    button('Open folder reports').click()
                    button('Attach fixture.md').click()
                    expect(page.get_by_label('Draft attachments')).to_contain_text('fixture.md')
                    expect(button('Send message')).to_be_enabled()
                    fixture['artifact'].write_text('WORKSPACE CHANGED MARKER', encoding='utf-8')
                    button('Send message').click()
                    expect(log).to_contain_text('Workspace attachment changed')
                    self.assertEqual(len(calls), 3)
                    button('Close file picker').click()
                    button('Attach workspace file').click()
                    page.keyboard.press('Escape')
                    expect(button('Attach workspace file')).to_be_focused()
                    expect(button('Attach workspace file')).to_have_attribute('aria-expanded', 'false')
                    choose('narrow.json', b'{"fixture":"NARROW FILE MARKER"}')
                    expect(page.get_by_label('Draft attachments')).to_contain_text('narrow.json')
                    for width in (320, 390):
                        page.set_viewport_size({'width': width, 'height': 844})
                        expect(button('Attach file')).to_be_visible()
                        expect(button('Attach workspace file')).to_be_visible()
                        expect(button('Remove attachment narrow.json')).to_be_visible()
                        self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'))
                    button('Remove attachment narrow.json').click()
                    expect(page.get_by_label('Draft attachments')).to_have_count(0)
                    self.assertEqual(errors, [])
                    self.assertTrue(all(str(root) not in context for _, context in calls))
                finally:
                    release.set()
                    browser.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
