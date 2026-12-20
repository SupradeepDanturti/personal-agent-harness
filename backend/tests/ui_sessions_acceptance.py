from contextlib import contextmanager
from pathlib import Path
import json
import sqlite3
import tempfile
import asyncio
import threading
import time
import unittest

import httpx
from playwright.sync_api import sync_playwright, expect

from harness.application.runtime import Runtime
from harness.core.config import Config
from tests.ui_acceptance import ROOT, TOKEN, serve


@contextmanager
def temporary_workspace():
    directory = tempfile.TemporaryDirectory(prefix="harness-session-ui-")
    try:
        yield directory.name
    finally:
        for attempt in range(8):
            try:
                directory.cleanup()
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.25)


class SessionUIAcceptance(unittest.TestCase):
    def test_recalled_message_citations(self):
        seed = {}

        async def runner(config, prompt, context, caps):
            await caps.operate('recall_search', json.dumps(dict(query='Marigold')))
            source = await caps.operate('recall_read', json.dumps(dict(kind='message', id=seed['source'])))
            marker = f"\ue200cite\ue202message:{source['id']}\ue201"
            caps.on_usage(3, 3)
            return (f"Colors {marker} again {marker} \ue200cite\ue202message:{seed['other']}\ue201 "
                    f"\ue200cite\ue202task:bogus\ue201\n\nPlain message:{source['id']} and `message:{source['id']}` "
                    f"and [Original](message:{source['id']}) [Unverified](message:{seed['other']})\n\nExample `{marker}`")

        def factory(config, store):
            runtime = Runtime(config, store=store, runner=runner)
            session = runtime.chats.create({'title': 'Source chat'})['id']
            seed['database'] = store.db.execute('PRAGMA database_list').fetchone()[2]
            seed['source'] = store.add_message('user', 'Marigold page colors', session_id=session)['id']
            for index in range(55):
                seed['other'] = store.add_message('user', f'Later {index}', session_id=session)['id']
            return runtime

        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', port=0, token=TOKEN,
                            encryption_secret=TOKEN, api_key='synthetic-model-no-network',
                            frontend_dir=ROOT / 'frontend/dist')
            with sync_playwright() as playwright, serve(config, factory) as origin:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page()
                    page.goto(origin+'/#/chat')
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button', name='Connect workspace').click()
                    composer = page.get_by_label('Message your assistant')
                    composer.fill('Which colors?')
                    composer.press('Enter')
                    links = page.get_by_role('button', name='Source 1', exact=True)
                    expect(links).to_have_count(5)
                    expect(page.locator('.chat-markdown p').first).to_have_text(
                        'Colors Source 1 again Source 1 [Source unavailable] [Source unavailable]')
                    expect(page.locator('.chat-markdown p').nth(1)).to_have_text(
                        'Plain Source 1 and Source 1 and Source 1 [Source unavailable]')
                    expect(page.locator('.chat-markdown code')).to_contain_text('\ue200cite')
                    page.reload()
                    expect(links).to_have_count(5)
                    composer.fill('Keep this draft')
                    links.first.press('Enter')
                    expect(page.locator(f"article[data-message-id='{seed['source']}']")).to_be_focused()
                    page.go_back()
                    expect(composer).to_have_value('Keep this draft')
                    with sqlite3.connect(seed['database']) as db:
                        db.execute('DELETE FROM messages WHERE id=?', (seed['source'],))
                    db.close()
                    page.reload()
                    expect(page.locator('.chat-markdown p').first).to_contain_text('Colors [Source unavailable]')
                    expect(links).to_have_count(0)
                finally:
                    browser.close()

    def test_edit_preview_and_quote_an_artifact(self):
        calls = []
        async def runner(config, prompt, context, caps):
            calls.append(prompt)
            caps.on_usage(3, 3)
            return 'Read the selected text'
        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', port=0, token=TOKEN,
                            encryption_secret=TOKEN, api_key='synthetic-model-no-network',
                            frontend_dir=ROOT / 'frontend/dist')
            with sync_playwright() as playwright, serve(config, lambda cfg, store: Runtime(cfg, store=store, runner=runner)) as origin:
                browser = playwright.chromium.launch()
                try:
                    api = httpx.Client(base_url=origin+'/api/', headers={'Authorization': 'Bearer '+TOKEN}, trust_env=False)
                    path = 'reports/example.html'
                    html = '<h1>Visible title</h1><p>Only this passage</p><script>parent.intrusion=true</script><img src="/outside">'
                    api.post('files', json=dict(path=path,content=html)).raise_for_status()
                    page = browser.new_page(viewport={'width': 1440, 'height': 900})
                    outside = []
                    page.on('request', lambda req: outside.append(req.url) if req.url.endswith('/outside') else None)
                    page.goto(origin+'/#/chat?artifact='+path)
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    def button(name):
                        return page.get_by_role('button', name=name, exact=True)
                    button('Connect workspace').click()
                    frame = page.frame_locator('iframe[title="HTML artifact preview"]')
                    expect(frame.locator('h1')).to_have_text('Visible title')
                    self.assertEqual(outside, [])
                    self.assertFalse(page.evaluate('Boolean(window.intrusion)'))
                    composer = page.get_by_label('Message your assistant')
                    composer.fill('Explain this')
                    frame.locator('p').evaluate('(node) => node.ownerDocument.getSelection().selectAllChildren(node)')
                    button('Ask agent about selection').click()
                    expect(composer).to_have_value('> reports/example.html\n> Only this passage\n\nExplain this')
                    self.assertFalse(calls)
                    composer.press('Enter')
                    expect(page.get_by_text('Read the selected text', exact=True)).to_be_visible()
                    self.assertEqual(calls, ['> reports/example.html\n> Only this passage\n\nExplain this'])
                    button('Edit').click()
                    editor = page.get_by_label('Artifact source')
                    editor.fill('<h1>Edited title</h1>')
                    button('Preview').click()
                    expect(frame.locator('h1')).to_have_text('Edited title')
                    button('Save changes').click()
                    expect(button('Save changes')).to_have_count(0)
                    page.reload()
                    expect(frame.locator('h1')).to_have_text('Edited title')
                    button('Edit').click()
                    editor.fill('stale draft')
                    api.post('files',json=dict(path=path,content='Newer version')).raise_for_status()
                    button('Save changes').click()
                    expect(page.get_by_role('alert')).to_contain_text('Artifact changed')
                    expect(editor).to_have_value('stale draft')
                    self.assertEqual(api.get('files/read',params={'path':path}).json()['content'],'Newer version')
                    api.close()
                finally:
                    browser.close()

    def test_html_sources_are_outside_the_preview(self):
        async def runner(config, prompt, context, caps):
            caps.on_usage(1, 1)
            if caps.research_stage == 'answer':
                return '[API](https://example.org/api) [Again](https://example.org/api) ![Image](https://example.org/img)'
            caps.on_evidence(['https://example.org/api'])
            return 'Notes'

        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', port=0, token=TOKEN,
                            encryption_secret=TOKEN, api_key='synthetic-model-no-network',
                            frontend_dir=ROOT / 'frontend/dist')
            with sync_playwright() as playwright, serve(config, lambda cfg, store: Runtime(cfg, store=store, runner=runner)) as origin:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page()
                    requests = []
                    page.context.route('https://example.org/**', lambda route: (requests.append(route.request.url), route.fulfill(body='API')))
                    page.goto(origin)
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button', name='Connect workspace', exact=True).click()
                    composer = page.get_by_label('Message your assistant')
                    composer.fill('Deep research on parks as an HTML report')
                    composer.press('Enter')
                    page.get_by_role('button', name='Open research artifact').click(timeout=25000)
                    sources = page.get_by_role('region', name='Sources')
                    link = sources.get_by_role('link')
                    expect(link).to_have_text('API (example.org)')
                    expect(link).to_have_attribute('rel', 'noopener noreferrer')
                    frame = page.frame_locator('iframe[title="HTML artifact preview"]')
                    expect(frame.locator('a')).to_have_count(2)
                    expect(frame.locator('[href]')).to_have_count(0)
                    self.assertEqual(requests, [])
                    link.focus()
                    with page.context.expect_page() as opened:
                        page.keyboard.press('Enter')
                    opened.value.wait_for_load_state()
                    self.assertEqual(requests, ['https://example.org/api'])
                    self.assertTrue(opened.value.evaluate("!window.opener && !document.referrer"))
                finally:
                    browser.close()

    def test_chat_research_report_survives_reload_and_downloads(self):
        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', database_dir=root / 'sqlite', port=0,
                            token=TOKEN, encryption_secret=TOKEN, api_key='synthetic-model-no-network',
                            frontend_dir=ROOT / 'frontend/dist')
            with sync_playwright() as playwright, serve(config) as origin:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(viewport={'width': 390, 'height': 844})
                    page.goto(origin)
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button', name='Connect workspace', exact=True).click()
                    composer = page.get_by_label('Message your assistant')
                    composer.fill('Deep research on public parks with examples')
                    composer.press('Enter')
                    link = page.get_by_role('link', name='View research workflow')
                    expect(link).to_be_visible()
                    expect(composer).to_be_enabled()
                    page.reload()
                    download = page.get_by_role('button', name='Download Markdown report')
                    expect(download).to_be_visible(timeout=20000)
                    artifact = page.get_by_role('dialog', name='Research artifact')
                    page.get_by_role('button', name='Open research artifact').click()
                    expect(artifact).to_contain_text('Synthetic local acceptance result')
                    page.keyboard.press('Escape')
                    expect(artifact).not_to_be_visible()
                    page.set_viewport_size({'width': 1440, 'height': 900})
                    composer.fill('Keep my draft')
                    page.get_by_role('button', name='Open research artifact').click()
                    expect(artifact).to_contain_text('Synthetic local acceptance result')
                    self.assertGreater(artifact.bounding_box()['x'], composer.bounding_box()['x'] + composer.bounding_box()['width'])
                    expect(composer).to_have_value('Keep my draft')
                    composer.press('Alt+Shift+f')
                    search = page.get_by_label('Search in this chat', exact=True)
                    expect(search).to_be_focused()
                    search.press('Escape')
                    expect(artifact).to_be_visible()
                    expect(composer).to_have_value('Keep my draft')
                    artifact.locator('article p').evaluate('(node) => document.getSelection().selectAllChildren(node)')
                    page.get_by_role('button', name='Ask agent about selection').click()
                    self.assertIn('> Synthetic local acceptance result\n\nKeep my draft', composer.input_value())
                    expect(composer).to_be_focused()
                    composer.fill('Keep my draft')
                    expect(composer).to_have_value('Keep my draft')
                    page.reload()
                    expect(artifact).to_contain_text('Synthetic local acceptance result')
                    expect(composer).to_have_value('Keep my draft')
                    page.get_by_role('button', name='Close artifact').click()
                    with page.expect_download() as started:
                        download.click()
                    self.assertTrue(started.value.suggested_filename.endswith('.md'))
                    self.assertEqual(started.value.path().read_text(), 'Synthetic local acceptance result')
                    link.click()
                    expect(page.get_by_role('heading', name='Workflows', exact=True)).to_be_visible()
                    expect(download).to_be_visible()
                finally:
                    browser.close()

    def test_chat_and_artifact_drafts_survive_navigation_and_refresh(self):
        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', port=0, token=TOKEN,
                            encryption_secret=TOKEN, frontend_dir=ROOT / 'frontend/dist')
            with sync_playwright() as playwright, serve(config) as origin:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page()
                    writes = []
                    page.on('request', lambda request: writes.append(request.url) if request.method == 'POST' else None)
                    page.goto(origin)
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button', name='Connect workspace', exact=True).click()
                    composer = page.get_by_label('Message your assistant')
                    composer.fill('Keep main chat draft')
                    page.get_by_role('button', name='New chat', exact=True).click()
                    expect(composer).to_have_value('')
                    composer.fill('Keep side chat draft')
                    selector = page.get_by_label('Choose chat')
                    side = selector.input_value()
                    selector.select_option('legacy')
                    expect(composer).to_have_value('Keep main chat draft')
                    navigation = page.get_by_role('navigation', name='Main navigation')

                    def navigate(name):
                        target = navigation.get_by_role('button', name=name, exact=True)
                        if not target.is_visible():
                            navigation.get_by_role('button', name='More tools', exact=True).click()
                        target.click()

                    navigate('Files')
                    path = page.get_by_label('Workspace-relative file path')
                    contents = page.get_by_label('File contents')
                    path.fill('notes/first.md')
                    contents.fill('First file draft')
                    path.fill('notes/second.md')
                    contents.fill('Second file draft')
                    navigate('Goals')
                    page.get_by_label('Goal', exact=True).fill('Keep goal form draft')
                    page.reload()
                    expect(page.get_by_label('Goal', exact=True)).to_have_value('Keep goal form draft')
                    navigate('Chat')
                    expect(composer).to_have_value('Keep main chat draft')
                    page.get_by_role('button', name='Discard draft', exact=True).click()
                    expect(composer).to_have_value('')
                    selector.select_option(side)
                    expect(composer).to_have_value('Keep side chat draft')
                    navigate('Goals')
                    expect(page.get_by_label('Goal', exact=True)).to_have_value('Keep goal form draft')
                    navigate('Files')
                    expect(path).to_have_value('notes/second.md')
                    expect(contents).to_have_value('Second file draft')
                    page.get_by_role('button', name='Discard file draft', exact=True).click()
                    expect(contents).to_have_value('')
                    path.fill('notes/first.md')
                    expect(contents).to_have_value('First file draft')
                    self.assertEqual([url for url in writes if url.endswith(('/chat-turns', '/files', '/goals'))], [])
                    page.evaluate("""() => {
                        window.fixtureStorageSetter = Storage.prototype.setItem;
                        Storage.prototype.setItem = () => { throw new DOMException('Full', 'QuotaExceededError'); };
                    }""")
                    contents.fill('Draft with full storage')
                    expect(page.get_by_text('Browser storage is unavailable', exact=False)).to_be_visible()
                    navigate('Chat')
                    navigate('Files')
                    expect(contents).to_have_value('Draft with full storage')
                    page.evaluate('() => { Storage.prototype.setItem = window.fixtureStorageSetter; }')
                    page.get_by_role('button', name='Disconnect workspace', exact=True).click()
                    expect(page.get_by_label('Workspace access token')).to_be_visible()
                    self.assertIsNone(page.evaluate("() => sessionStorage.getItem('assistant.workspaceDrafts')"))
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button', name='Connect workspace', exact=True).click()
                    expect(path).to_have_value('')
                    navigate('Chat')
                    expect(composer).to_have_value('')
                    print('Per-chat, per-file and goal drafts, refresh, discard, full storage, and disconnect passed')
                finally:
                    browser.close()

    def test_chat_reply_reconnects_after_response_loss_and_navigation(self):
        release = threading.Event()
        calls = []

        async def runner(config, prompt, context, caps):
            calls.append(prompt)
            if prompt == 'Cancel browser reply':
                await asyncio.Event().wait()
            while not release.is_set():
                await asyncio.sleep(0.05)
            caps.on_usage(3, 3)
            return ('## Durable browser reply\n\n'
                    '- **First item** with `inline code`\n'
                    '- [Read the guide](https://example.com/guide)\n\n'
                    '| Step | State |\n| --- | --- |\n| Review | Ready |\n\n'
                    '```text\nexample output\n```\n\n'
                    '![External figure](https://example.com/figure.png)\n\n'
                    '<div>Untrusted HTML</div>')

        def factory(config, store):
            store.set_setting('nightlyDreamEnabled', False)
            return Runtime(config, store=store, runner=runner)

        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', database_dir=root / 'sqlite', port=0,
                            token=TOKEN, encryption_secret=TOKEN, api_key='synthetic-model-no-network',
                            frontend_dir=ROOT / 'frontend/dist')
            with sync_playwright() as playwright, serve(config, factory) as origin:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page()
                    page.goto(origin)
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button', name='Connect workspace', exact=True).click()
                    composer = page.get_by_label('Message your assistant')
                    log = page.get_by_role('log', name='Conversation')

                    def lose_response(route):
                        response = route.fetch()
                        self.assertEqual(response.status, 202)
                        route.abort()

                    page.route('**/api/chat-turns', lose_response, times=1)
                    expect(page.get_by_label('Choose chat')).to_have_value('legacy')
                    expect(composer).to_be_enabled()
                    composer.fill('Reconnect browser reply')
                    page.get_by_role('button', name='Send message', exact=True).click()
                    expect(log.get_by_text('Reconnect browser reply', exact=True)).to_have_count(1)
                    expect(log).to_contain_text('Working on it.')
                    expect(composer).to_have_value('')
                    navigation = page.get_by_role('navigation', name='Main navigation')
                    navigation.get_by_role('button', name='Memory', exact=True).click()
                    navigation.get_by_role('button', name='Chat', exact=True).click()
                    expect(log).to_contain_text('Working on it.')
                    page.reload()
                    expect(log).to_contain_text('Working on it.')
                    release.set()
                    expect(log.get_by_role('heading', name='Durable browser reply', exact=True)).to_be_visible()
                    expect(log.locator('li strong')).to_have_text('First item')
                    expect(log.locator('li code')).to_have_text('inline code')
                    expect(log.get_by_role('link', name='Read the guide')).to_have_attribute('href', 'https://example.com/guide')
                    expect(log.get_by_role('cell', name='Ready')).to_be_visible()
                    expect(log.locator('pre code')).to_contain_text('example output')
                    expect(log.get_by_text('External figure', exact=True)).to_be_visible()
                    expect(log.locator('img')).to_have_count(0)
                    expect(log).not_to_contain_text('Untrusted HTML')
                    expect(log.get_by_text('Reconnect browser reply', exact=True)).to_have_count(1)

                    composer.fill('Cancel browser reply')
                    page.get_by_role('button', name='Send message', exact=True).click()
                    page.get_by_role('button', name='Cancel reply', exact=True).click()
                    expect(log).to_contain_text('Reply cancelled')
                    expect(log.get_by_text('Durable browser reply', exact=True)).to_have_count(1)
                    self.assertEqual(calls.count('Reconnect browser reply'), 1)

                    attempted_ids = []

                    def miss_server(route):
                        attempted_ids.append(route.request.post_data_json['requestId'])
                        route.abort()

                    def record_retry(route):
                        attempted_ids.append(route.request.post_data_json['requestId'])
                        route.continue_()

                    page.route('**/api/chat-turns', miss_server, times=1)
                    composer.fill('Retry an undelivered message')
                    page.get_by_role('button', name='Send message', exact=True).click()
                    expect(page.get_by_text('Could not confirm whether your message was sent.', exact=False)).to_be_visible()
                    expect(composer).to_have_value('Retry an undelivered message')
                    page.route('**/api/chat-turns', record_retry, times=1)
                    page.get_by_role('button', name='Send message', exact=True).click()
                    expect(log.get_by_text('Retry an undelivered message', exact=True)).to_have_count(1)
                    self.assertEqual(len(attempted_ids), 2)
                    self.assertEqual(attempted_ids[0], attempted_ids[1])
                    print('Automatic chat recovery, retry after failed delivery, navigation, reload, and cancellation passed in Chromium')
                finally:
                    browser.close()

    def test_chat_footer_controls(self):
        def factory(config, store):
            runtime = Runtime(config, store=store)
            turns = runtime.chat_turns
            model = 'provider/' + 'long-model-' * 7
            turns.accept('test', 'legacy', 'Hi', model_id='litellm:account/' + model)
            turns.start('test')
            turns.save_context('test', dict(reportedModel=model))
            turns.complete('test', 'Hello!')
            return runtime

        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', port=0, token=TOKEN,
                            encryption_secret=TOKEN, api_key='synthetic-model-no-network',
                            frontend_dir=ROOT / 'frontend/dist')
            with sync_playwright() as playwright, serve(config, factory) as origin:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page()
                    page.goto(origin)
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button', name='Connect workspace', exact=True).click()
                    actions = page.get_by_role('group', name='Message actions')
                    expect(actions).to_have_count(2)
                    model = page.locator('.message-model')
                    for width in (1366, 390):
                        page.set_viewport_size(dict(width=width, height=850))
                        for group in actions.all():
                            controls = group.get_by_role('button')
                            expect(controls).to_have_count(3)
                            boxes = [item.bounding_box() for item in controls.all()]
                            for previous, current in zip(boxes, boxes[1:]):
                                self.assertLessEqual(previous['x'] + previous['width'], current['x'])
                                self.assertAlmostEqual(previous['y'], current['y'], delta=1)
                            self.assertLessEqual(boxes[-1]['x'] + boxes[-1]['width'], width)
                        model.locator('summary').click()
                        expect(model).to_contain_text('Gateway reported')
                        box = model.bounding_box()
                        self.assertLessEqual(box['y'] + box['height'], actions.last.bounding_box()['y'])
                        model.locator('summary').click()
                finally:
                    browser.close()

    def test_related_messages_share_one_reply_after_reload(self):
        release = threading.Event()
        movies = 'Add Interstellar to my movie list'
        dramas = 'Add Goblin to my K-drama list'
        writes = []

        async def runner(config, prompt, context, caps):
            caps.on_usage(1, 1)
            if prompt.startswith('Classify follow-up'):
                return json.dumps({'add': json.loads(prompt.split('\n', 1)[1])['id']})
            if prompt.startswith('Combine replies'):
                return 'Added Interstellar and Goblin.'
            if prompt == movies:
                while not release.is_set():
                    await asyncio.sleep(0.02)
            writes.append(prompt)
            return 'Added ' + prompt.split()[1]

        def factory(config, store):
            store.set_setting('nightlyDreamEnabled', False)
            return Runtime(config, store=store, runner=runner)

        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', database_dir=root / 'sqlite', port=0,
                            token=TOKEN, encryption_secret=TOKEN, api_key='synthetic-model-no-network',
                            frontend_dir=ROOT / 'frontend/dist')
            with sync_playwright() as playwright, serve(config, factory) as origin:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page()
                    page.goto(origin)
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button', name='Connect workspace', exact=True).click()
                    composer = page.get_by_label('Message your assistant')
                    log = page.get_by_role('log', name='Conversation')
                    for message in (movies, dramas):
                        composer.fill(message)
                        page.get_by_role('button', name='Send message', exact=True).click()
                        expect(log.get_by_text(message, exact=True)).to_be_visible()
                    expect(log.get_by_text('Queued', exact=True)).to_be_visible()
                    release.set()
                    reply = log.locator('.assistant-message')
                    expect(reply).to_contain_text('Added Interstellar and Goblin.')
                    page.reload()
                    expect(log.locator('article')).to_have_count(3)
                    expect(reply).to_have_count(1)
                    links = reply.locator('.chat-reply-quote')
                    expect(links).to_have_count(2)
                    expect(links.first).to_contain_text(movies)
                    expect(links.last).to_contain_text(dramas)
                    links.first.click()
                    expect(page.get_by_text('Return to latest messages', exact=True)).to_be_visible()
                    self.assertEqual(writes, [movies, dramas])
                finally:
                    release.set()
                    browser.close()

    def test_chat_queue_and_reactions_survive_chat_switch_and_reload(self):
        release = threading.Event()
        calls = []

        async def runner(config, prompt, context, caps):
            if prompt.startswith('Classify follow-up'):
                caps.on_usage(1, 1)
                return '{}'
            calls.append(prompt)
            while not release.is_set():
                await asyncio.sleep(0.05)
            if prompt == 'Thanks!':
                caps.react_to_message('heart')
            caps.on_usage(3, 3)
            return f"Reply to {prompt}"

        def factory(config, store):
            store.set_setting('nightlyDreamEnabled', False)
            return Runtime(config, store=store, runner=runner)

        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', database_dir=root / 'sqlite', port=0,
                            token=TOKEN, encryption_secret=TOKEN, api_key='synthetic-model-no-network',
                            frontend_dir=ROOT / 'frontend/dist')
            with sync_playwright() as playwright, serve(config, factory) as origin:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page()
                    page.goto(origin)
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button', name='Connect workspace', exact=True).click()
                    composer = page.get_by_label('Message your assistant')
                    log = page.get_by_role('log', name='Conversation')
                    selector = page.get_by_label('Choose chat')

                    def button(label):
                        return page.get_by_role('button', name=label, exact=True)

                    def send(message):
                        expect(composer).to_be_enabled()
                        composer.fill(message)
                        button('Send message').click()
                        expect(composer).to_have_value('')
                        expect(composer).to_be_focused()

                    send('First main message')
                    expect(log).to_contain_text('Working on it.')
                    page.keyboard.insert_text('Second main message')
                    page.keyboard.press('Enter')
                    expect(composer).to_have_value('')
                    expect(composer).to_be_focused()
                    second = log.locator('article').filter(has_text='Second main message')
                    expect(second.get_by_text('Queued', exact=True)).to_be_visible()
                    send('Remove this queued message')
                    removed = log.locator('article').filter(has_text='Remove this queued message')
                    removed.get_by_role('button', name='Remove queued message', exact=False).click()
                    expect(removed).to_contain_text('Reply cancelled')
                    self.assertEqual(calls, ['First main message'])

                    first = log.locator('article').filter(has_text='First main message')
                    expect(first.get_by_text('In progress', exact=True)).to_be_visible()
                    first.get_by_role('button', name='Add reaction', exact=True).click()
                    button('Heart').click()
                    expect(first.get_by_role('button', name='Change reaction, currently Heart')).to_be_visible()

                    button('New chat').click()
                    expect(selector).not_to_have_value('legacy')
                    side_id = selector.input_value()
                    send('First side message')
                    expect(log).to_contain_text('1 message queued.')
                    expect(log).not_to_contain_text('First main message')
                    page.reload()
                    expect(selector).to_have_value(side_id)
                    expect(log).to_contain_text('1 message queued.')
                    selector.select_option('legacy')
                    expect(log).to_contain_text('Working on it.')
                    expect(second.get_by_text('Queued', exact=True)).to_be_visible()

                    first.get_by_role('button', name='Change reaction, currently Heart').click()
                    button('Heart').click()
                    expect(first.get_by_role('button', name='Add reaction', exact=True)).to_be_visible()
                    release.set()
                    markdown = log.locator('.chat-markdown')
                    expect(markdown.get_by_text('Reply to First main message', exact=True)).to_be_visible()
                    expect(markdown.get_by_text('Reply to Second main message', exact=True)).to_be_visible()
                    first_reply = log.locator('article').filter(
                        has=page.locator('.chat-markdown').get_by_text('Reply to First main message', exact=True))
                    expect(first_reply.locator('.chat-reply-quote')).to_contain_text('First main message')
                    selector.select_option(side_id)
                    expect(log.get_by_text('Reply to First side message', exact=True)).to_be_visible()
                    self.assertEqual(calls, ['First main message', 'Second main message', 'First side message'])

                    reply = log.locator('article').filter(has_text='Reply to First side message')
                    reply.get_by_role('button', name='Add reaction', exact=True).click()
                    button('Thumbs up').click()
                    expect(reply.get_by_role('button', name='Change reaction, currently Thumbs up')).to_be_visible()
                    page.reload()
                    expect(reply.get_by_role('button', name='Change reaction, currently Thumbs up')).to_be_visible()
                    send('Thanks!')
                    thanks = log.locator('article').filter(has_text='Thanks!')
                    expect(thanks.get_by_label('Assistant reacted with Heart')).to_be_visible()
                    expect(log.locator('article')).to_have_count(3)
                    page.reload()
                    expect(thanks.get_by_label('Assistant reacted with Heart')).to_be_visible()
                    expect(log.locator('article')).to_have_count(3)
                finally:
                    release.set()
                    browser.close()

    def test_resumable_sessions_and_mobile_layout(self):
        self.assertTrue((ROOT / "frontend/dist/index.html").is_file(), "Build frontend/dist first")
        calls = []
        seeded = False

        async def runner(config, prompt, context, caps):
            calls.append(prompt)
            caps.on_usage(3, 3)
            return "Synthetic session response"

        def factory(config, store):
            nonlocal seeded
            store.set_setting("nightlyDreamEnabled", False)
            if not seeded:
                for index in range(64):
                    store.add_message("user" if index % 2 == 0 else "assistant",
                                      f"Older session message {index:02d}")
                seeded = True
            return Runtime(config, store=store, runner=runner)

        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(
                root=root, data_dir=root / ".assistant", port=0, token=TOKEN,
                api_key="synthetic-model-no-network", encryption_secret=TOKEN,
                frontend_dir=ROOT / "frontend/dist", browser_channel="chromium",
                run_token_reservation=100, daily_token_limit=100000,
            )
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                page.set_default_timeout(15000)
                errors = []
                failed_responses = []
                external = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("response", lambda response: failed_responses.append(
                    (response.status, response.url)) if response.status >= 400 else None)

                def local_only(route):
                    if route.request.url.startswith("http://127.0.0.1:"):
                        route.continue_()
                    else:
                        external.append(route.request.url)
                        route.abort()

                page.route("**/*", local_only)

                def connect(origin):
                    page.goto(origin)
                    page.get_by_label("Workspace access token").fill(TOKEN)
                    page.get_by_role("button", name="Connect workspace", exact=True).click()
                    expect(page.get_by_label("Choose chat")).to_be_enabled()

                def button(name):
                    return page.get_by_role("button", name=name, exact=True)

                def send(text):
                    page.get_by_label("Message your assistant").fill(text)
                    button("Send message").click()
                    expect(page.get_by_role("log", name="Conversation")).to_contain_text(text)
                    expect(button("Send message")).to_be_visible()
                    expect(button("New chat")).to_be_enabled()

                try:
                    with serve(config, factory) as origin:
                        with httpx.Client(base_url=origin, trust_env=False,
                                          headers={"Authorization": f"Bearer {TOKEN}"}) as api:
                            connect(origin)
                            selector = page.get_by_label("Choose chat")
                            expect(selector).to_have_value("legacy")
                            log = page.get_by_role("log", name="Conversation")
                            expect(log.locator(".message")).to_have_count(50)
                            expect(log).not_to_contain_text("Older session message 00")
                            button("Load older messages").click()
                            expect(log.locator(".message")).to_have_count(64)
                            expect(log).to_contain_text("Older session message 00")
                            self.assertEqual(calls, [], "Reading and paginating must not call the model")

                            button("New chat").click()
                            expect(selector).not_to_have_value("legacy")
                            expect(button("New chat")).to_be_enabled()
                            first_id = selector.input_value()
                            expect(log.locator(".message")).to_have_count(0)
                            send("First resumable conversation marker")
                            expect(log).to_contain_text("Synthetic session response")
                            expect(page.locator(".chat-context summary")).to_contain_text("characters")
                            page.locator(".chat-context summary").click()
                            expect(page.locator(".chat-context")).to_contain_text("Character counts are not token counts")

                            button("Rename chat").click()
                            page.get_by_label("Chat title", exact=True).fill("Trip planning")
                            button("Save title").click()
                            expect(selector.locator("option:checked")).to_contain_text("Trip planning")
                            button("New chat").click()
                            expect(selector).not_to_have_value(first_id)
                            expect(button("New chat")).to_be_enabled()
                            second_id = selector.input_value()
                            send("Second independent conversation marker")
                            expect(log).not_to_contain_text("First resumable conversation marker")
                            selector.select_option(first_id)
                            expect(log).to_contain_text("First resumable conversation marker")
                            expect(log).not_to_contain_text("Second independent conversation marker")
                            page.reload()
                            expect(page.get_by_label("Choose chat")).to_have_value(first_id)
                            expect(log).to_contain_text("First resumable conversation marker")

                            button("Archive chat").click()
                            expect(selector).not_to_have_value(first_id)
                            expect(button("Show archived chats")).to_be_enabled()
                            button("Show archived chats").click()
                            expect(selector).to_have_value(first_id)
                            expect(log).to_contain_text("First resumable conversation marker")
                            expect(page.get_by_label("Message your assistant")).to_be_disabled()
                            button("Restore chat").click()
                            expect(selector).to_have_value(first_id)
                            expect(page.get_by_label("Message your assistant")).to_be_enabled()
                            self.assertIn(first_id, page.url)
                            expect(log).to_contain_text("First resumable conversation marker")
                            self.assertEqual(len(calls), 2, "Session management must not call the model")

                            page.set_viewport_size({"width": 390, "height": 844})
                            button("Show chats").click()
                            expect(selector).to_be_visible()
                            expect(button("New chat")).to_be_visible()
                            button("Close chats").click()
                            expect(page.get_by_label("Message your assistant")).to_be_visible()
                            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))
                            page.set_viewport_size({"width": 1280, "height": 900})

                            page.evaluate("id => sessionStorage.setItem('assistant.currentChat', id)", first_id)
                            page.get_by_role('navigation', name='Main navigation').get_by_role(
                                'button', name='Chat', exact=True).click()
                            expect(selector).to_have_value('legacy')
                            page.reload()
                            expect(selector).to_have_value("legacy")
                            expect(log.locator(".message")).to_have_count(50)
                            self.assertEqual(len(calls), 2)
                            sessions = api.get("/api/chat-sessions").json()["sessions"]
                            self.assertEqual(len(sessions), 3)
                            self.assertTrue(any(item["id"] == first_id and item["title"] == "Trip planning" for item in sessions))

                            saved_team = api.post("/api/workflow-templates", json={
                                "name": "Evidence team", "specialists": [
                                    {"role": "Evidence researcher", "prompt": "Find primary evidence."},
                                    {"role": "Risk reviewer", "prompt": "Challenge assumptions."},
                                ],
                            }).json()
                            page.get_by_role("navigation", name="Main navigation").get_by_role(
                                "button", name="Workflows", exact=True).click()
                            team_selector = page.get_by_label("Saved team template")
                            expect(team_selector.locator("option")).to_have_count(2)
                            team_selector.select_option(saved_team["id"])
                            expect(page.get_by_label("Specialist 1 role", exact=True)).to_have_value("Evidence researcher")
                            expect(page.get_by_role("textbox", name="Specialist 2 assignment", exact=True)).to_have_value("Challenge assumptions.")
                            page.get_by_label("Specialist 1 role", exact=True).fill("Reviewed researcher")
                            page.get_by_role("textbox", name="Specialist 1 assignment", exact=True).fill("Find evidence for the reviewed goal.")
                            page.get_by_label("Template name", exact=True).fill("Reviewed evidence team")
                            button("Save team template").click()
                            expect(page.get_by_text("Team template saved. Review and start it whenever you are ready.", exact=True)).to_be_visible()
                            self.assertEqual(len(calls), 2, "Saving and selecting templates must not call the model")
                            templates = api.get("/api/workflow-templates").json()["templates"]
                            self.assertEqual(len(templates), 2)
                            self.assertEqual(next(item for item in templates if item["id"] == saved_team["id"])["specialists"][0]["role"],
                                             "Evidence researcher", "Editing a selected team must preserve its saved source")
                            page.get_by_label("What should the team accomplish?", exact=True).fill("Reviewed team acceptance goal")
                            button("Start workflow").click()
                            expect(page.get_by_text("Final answer", exact=True)).to_be_visible(timeout=30000)
                            workflows = api.get("/api/workflows").json()["workflows"]
                            self.assertEqual(workflows[0]["status"], "completed")
                            self.assertEqual(workflows[0]["nodes"][0]["role"], "Reviewed researcher")
                            self.assertEqual(workflows[0]["nodes"][0]["prompt"], "Find evidence for the reviewed goal.")
                            self.assertEqual(workflows[0]["nodes"][1]["role"], "Risk reviewer")
                            completed_calls = len(calls)

                    config.port = 0
                    with serve(config, factory) as origin:
                        with httpx.Client(base_url=origin, trust_env=False,
                                          headers={"Authorization": f"Bearer {TOKEN}"}) as api:
                            sessions = api.get("/api/chat-sessions").json()["sessions"]
                            self.assertEqual(len(sessions), 3)
                            self.assertEqual(api.get(f"/api/chat-sessions/{first_id}/messages").json()["messages"][0]["content"],
                                             "First resumable conversation marker")
                            self.assertEqual(api.get(f"/api/chat-sessions/{second_id}/messages").json()["messages"][0]["content"],
                                             "Second independent conversation marker")
                            connect(origin)
                            page.get_by_label("Choose chat").select_option(first_id)
                            expect(page.get_by_role("log", name="Conversation")).to_contain_text("First resumable conversation marker")
                            expect(page.get_by_label("Choose chat").locator("option:checked")).to_contain_text("Trip planning")
                            self.assertEqual(len(calls), completed_calls, "Server restart and resume must not call the model")
                            self.assertEqual(len(api.get("/api/workflow-templates").json()["templates"]), 2)
                            self.assertEqual(api.get("/api/workflows").json()["workflows"][0]["status"], "completed")
                    self.assertEqual(errors, [])
                    self.assertEqual(failed_responses, [])
                    self.assertEqual(external, [])
                    print("Session create/send/switch/rename/archive/restore/restart, pagination and 390px layout passed")
                finally:
                    browser.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
