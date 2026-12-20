from pathlib import Path
import asyncio
import unittest

import httpx
from playwright.sync_api import sync_playwright, expect

from harness.application.runtime import Runtime
from harness.core.config import Config
from tests.ui_acceptance import ROOT, TOKEN, serve
from tests.ui_sessions_acceptance import temporary_workspace


class ChatReferencesUIAcceptance(unittest.TestCase):
    def test_routes_reply_search_idle_sync_and_drawer(self):
        fixture = {}
        calls = []

        async def runner(config, prompt, context, caps):
            calls.append((prompt, context))
            if prompt == 'Hold idle fixture':
                await asyncio.Event().wait()
            caps.on_usage(3, 3)
            return 'Synthetic reply: ' + prompt

        def factory(config, store):
            store.set_setting('nightlyDreamEnabled', False)
            runtime = Runtime(config, store=store, runner=runner)
            for index in range(110):
                message = store.add_message('user' if index % 2 == 0 else 'assistant', f'Scoped body marker {index:03d}')
                if index == 5: fixture['target'] = message['id']
            fixture['side'] = runtime.chats.create({'title': 'Side project'})['id']
            store.add_message('user', 'Side only marker', session_id=fixture['side'])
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
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(origin) else route.abort())

                    def connect(target):
                        target.goto(origin)
                        target.get_by_label('Workspace access token').fill(TOKEN)
                        target.get_by_role('button', name='Connect workspace', exact=True).click()
                        expect(target.get_by_label('Choose chat')).to_be_enabled()

                    def button(name):
                        return page.get_by_role('button', name=name, exact=True)

                    connect(page)
                    composer = page.get_by_label('Message your assistant')
                    selector = page.get_by_label('Choose chat')
                    log = page.get_by_role('log', name='Conversation')
                    expect(log.locator('article')).to_have_count(50)
                    user = log.locator('article.user-message').last
                    assistant = log.locator('article').last
                    user_reply = user.get_by_role('button', name='Reply to your message')
                    assistant_reply = assistant.get_by_role('button', name='Reply to assistant message')
                    preview = page.locator('.composer-reply')
                    highlight = "p => window.getSelection().setBaseAndExtent(p.firstChild, 7, p.firstChild, 11)"
                    user.locator('.message-bubble > p').evaluate(highlight)
                    user_reply.press('Enter')
                    expect(preview).to_contain_text('Replying to user: body')
                    button('Dismiss quote').click()
                    user_reply.click()
                    expect(preview).to_contain_text('Scoped body marker 108')
                    user.locator('.message-bubble > p').evaluate(highlight)
                    assistant_reply.click()
                    expect(preview).to_contain_text('Scoped body marker 109')
                    log.evaluate("""log => {
                        const bodies = log.querySelectorAll('.message-bubble p');
                        window.getSelection().setBaseAndExtent(bodies[bodies.length-2].firstChild, 7, bodies[bodies.length-1].firstChild, 11);
                    }""")
                    user_reply.click()
                    expect(preview).to_contain_text('Scoped body marker 108')
                    assistant.locator('.chat-markdown p').evaluate(highlight)
                    assistant_reply.click()
                    expect(preview).to_contain_text('Replying to assistant: body')
                    page.reload()
                    expect(preview).to_contain_text('Replying to assistant: body')
                    button('Dismiss quote').click()
                    page.get_by_label('Search chats', exact=True).fill('main CHAT')
                    expect(page.get_by_role('button', name='Main chat', exact=True)).to_be_visible()
                    page.get_by_label('Search chats', exact=True).fill('')
                    button('Rename chat').click()
                    page.get_by_label('Chat title', exact=True).fill('Park planning')
                    button('Save title').click()
                    expect(page.locator('.chat-title h2')).to_contain_text('Park planning')
                    expect(page.get_by_role('button', name='Park planning (Main chat)', exact=True)).to_be_visible()
                    page.get_by_label('Search chats', exact=True).fill('MAIN CHAT')
                    expect(page.get_by_role('button', name='Park planning (Main chat)', exact=True)).to_be_visible()
                    page.get_by_label('Search chats', exact=True).fill('')
                    composer.fill('Keep typed draft')
                    expect(page.get_by_label('Search in this chat', exact=True)).to_have_count(0)
                    expect(composer).to_be_enabled()
                    composer.press('Alt+Shift+f')
                    page.get_by_label('Search in this chat', exact=True).fill('marker 005')
                    page.get_by_label('Search in this chat', exact=True).press('Enter')
                    page.get_by_role('button', name='assistant: Scoped body marker 005', exact=True).click()
                    target = log.locator('article[data-message-id="' + fixture['target'] + '"]')
                    expect(target).to_be_focused()
                    expect(composer).to_have_value('Keep typed draft')
                    target.get_by_role('button', name='Reply to assistant message', exact=False).click()
                    expect(page.locator('.composer-reply')).to_contain_text('Scoped body marker 005')
                    selector.select_option(fixture['side'])
                    expect(composer).to_have_value('')
                    selector.select_option('legacy')
                    expect(composer).to_have_value('Keep typed draft')
                    page.reload()
                    expect(page.locator('.composer-reply')).to_contain_text('Scoped body marker 005')
                    button('Dismiss quote').click()
                    expect(composer).to_have_value('Keep typed draft')
                    expect(page.get_by_label('Search in this chat', exact=True)).to_have_count(0)
                    expect(composer).to_be_enabled()
                    composer.press('Alt+Shift+f')
                    page.get_by_label('Search in this chat', exact=True).fill('marker 005')
                    page.get_by_label('Search in this chat', exact=True).press('Enter')
                    page.get_by_role('button', name='assistant: Scoped body marker 005', exact=True).click()
                    target.get_by_role('button', name='Reply to assistant message', exact=False).click()
                    button('Send message').click()
                    expect(composer).to_have_value('')
                    button('Return to latest messages').click()
                    expect(log).to_contain_text('Synthetic reply: Keep typed draft')
                    posted = log.locator('article.user-message').filter(has_text='Keep typed draft')
                    expect(posted.locator('.chat-reply-quote')).to_contain_text('Scoped body marker 005')
                    posted.locator('.chat-reply-quote').click()
                    expect(target).to_be_focused()
                    self.assertEqual(len(calls), 1)
                    self.assertIn('EXPLICIT REPLY TARGET', calls[0][1])
                    self.assertIn(fixture['target'], calls[0][1])

                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='History', exact=True).click()
                    page.get_by_label('What are you looking for?').fill('marker 005')
                    button('Keyword search').click()
                    page.get_by_label('Search results').get_by_role('button', name='Open source', exact=True).first.click()
                    button('Open message in chat').click()
                    expect(target).to_be_focused()
                    page.go_back()
                    expect(page.get_by_label('What are you looking for?')).to_have_value('marker 005')
                    expect(page.get_by_label('Search results')).to_contain_text('marker')
                    page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Chat', exact=True).click()
                    selector.select_option(fixture['side'])
                    composer.fill('Keep side draft')
                    button('Archive chat').click()
                    expect(selector).to_have_value('legacy')
                    self.assertNotIn(fixture['side'], page.url)
                    expect(composer).to_be_enabled()
                    button('Show archived chats').click()
                    expect(selector).to_have_value(fixture['side'])
                    self.assertIn(fixture['side'], page.url)
                    expect(composer).to_be_disabled()
                    page.reload()
                    expect(selector).to_have_value(fixture['side'])
                    expect(composer).to_be_disabled()
                    button('Restore chat').click()
                    expect(selector).to_have_value(fixture['side'])
                    expect(composer).to_be_enabled()
                    expect(composer).to_have_value('Keep side draft')

                    for width in (320, 390):
                        page.set_viewport_size({'width': width, 'height': 844})
                        button('Show chats').click()
                        expect(page.get_by_label('Search chats', exact=True)).to_be_focused()
                        self.assertTrue(page.locator('.chat-panel').evaluate('(element) => element.inert'))
                        for _ in range(12):
                            page.keyboard.press('Tab')
                            self.assertTrue(page.evaluate("Boolean(document.activeElement.closest('.conversation-sidebar'))"))
                        for _ in range(12):
                            page.keyboard.press('Shift+Tab')
                            self.assertTrue(page.evaluate("Boolean(document.activeElement.closest('.conversation-sidebar'))"))
                        page.keyboard.press('Escape')
                        expect(button('Show chats')).to_be_focused()
                        expect(button('Show chats')).to_have_attribute('aria-expanded', 'false')
                    button('Show chats').click()
                    page.set_viewport_size({'width': 1440, 'height': 950})
                    expect(page.get_by_label('Search chats', exact=True)).to_be_visible()
                    expect(page.locator('.chat-panel')).to_have_js_property('inert', False)
                    selector.select_option('legacy')
                    button('Load older messages').click()
                    expect(log.locator('article')).to_have_count(100)
                    button('Load older messages').click()
                    expect(log).to_contain_text('Scoped body marker 000')
                    composer.fill('Idle draft stays')
                    second = browser.new_page()
                    connect(second)
                    second.get_by_label('Message your assistant').fill('Remote visible message')
                    second.get_by_role('button', name='Send message', exact=True).click()
                    expect(log).to_contain_text('Synthetic reply: Remote visible message', timeout=7000)
                    expect(log).to_contain_text('Scoped body marker 000')
                    expect(composer).to_have_value('Idle draft stays')
                    remote = second.get_by_role('log').locator('article.user-message').filter(has_text='Remote visible message')
                    remote.get_by_role('button', name='Add reaction', exact=True).click()
                    second.get_by_role('button', name='Heart', exact=True).click()
                    expect(log.locator('article.user-message').filter(has_text='Remote visible message').get_by_role('button', name='Change reaction, currently Heart')).to_be_visible(timeout=7000)
                    second.get_by_label('Message your assistant').fill('Hold idle fixture')
                    second.get_by_role('button', name='Send message', exact=True).click()
                    expect(log).to_contain_text('Working on it.', timeout=7000)
                    second.get_by_role('button', name='Cancel reply', exact=True).click()
                    expect(log).to_contain_text('Reply cancelled.', timeout=7000)
                    expect(composer).to_have_value('Idle draft stays')
                    self.assertEqual([prompt for prompt, _ in calls], ['Keep typed draft', 'Remote visible message', 'Hold idle fixture'])
                    self.assertEqual(errors, [])
                    second.close()
                finally:
                    browser.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
