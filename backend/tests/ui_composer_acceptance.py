import os
import unittest
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from harness.core.config import Config
from tests.ui_acceptance import ROOT, TOKEN, serve
from tests.ui_sessions_acceptance import temporary_workspace


class ComposerAcceptance(unittest.TestCase):
    def test_shortcuts_support_and_dictation(self):
        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', port=0, token=TOKEN,
                            encryption_secret=TOKEN, api_key='synthetic-model-no-network',
                            frontend_dir=ROOT / 'frontend/dist')
            with sync_playwright() as playwright, serve(config) as origin:
                browser = playwright.chromium.launch(executable_path=os.getenv('HARNESS_TEST_BROWSER'))
                try:
                    page = browser.new_page(viewport={'width': 1440, 'height': 900})
                    page.set_default_timeout(6000)
                    page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(origin) else route.abort())
                    page.add_init_script("""window.SpeechRecognition = class {
                        start() { window.capture = this }
                        stop() { this.onresult({results: [[{transcript: 'hello'}]]}); this.onend() }
                        abort() { this.cancelled = true }
                    }""")
                    page.goto(origin)
                    def button(name):
                        return page.get_by_role('button', name=name, exact=True)
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    button('Connect workspace').click()
                    composer = page.get_by_label('Message your assistant')
                    composer.fill('a b')
                    composer.press('/')
                    expect(composer).to_have_value('a b/')
                    composer.press('Alt+/')
                    commands = page.get_by_label('Filter commands')
                    expect(commands).to_be_focused()
                    commands.press('Escape')
                    expect(composer).to_be_focused()
                    composer.press('Alt+Shift+j')
                    expect(page.get_by_label('Search chats', exact=True)).to_be_focused()
                    page.keyboard.press('Alt+Shift+f')
                    expect(page.get_by_label('Search in this chat', exact=True)).to_be_focused()
                    page.keyboard.press('Alt+Shift+m')
                    expect(composer).to_be_focused()
                    page.keyboard.press('Alt+Shift+s')
                    page.get_by_role('tab', name='Help & support').click()
                    base = 'https://github.com/SupradeepDanturti/personal-agent-harness'
                    for label, suffix in [('Read the setup guide', '#readme'), ('Explore the project plan', '/blob/main/docs/PLAN.md'),
                                          ('Report an issue', '/issues')]:
                        link = page.get_by_role('link', name=label)
                        expect(link).to_have_attribute('href', base + suffix)
                        expect(link).to_have_attribute('rel', 'noopener noreferrer')
                        expect(link).to_have_attribute('target', '_blank')
                    page.keyboard.press('Escape')
                    expect(composer).to_have_value('a b/')
                    composer.evaluate('(el) => el.setSelectionRange(2,2)')
                    button('Dictate a message').click()
                    self.assertFalse(page.evaluate('Boolean(window.capture)'))
                    button('Start dictation').click()
                    button('Stop dictation').click()
                    transcript = page.get_by_label('Review transcript')
                    expect(transcript).to_have_value('hello')
                    transcript.fill('hello ')
                    button('Insert transcript').click()
                    expect(composer).to_have_value('a hello b/')
                    button('Dictate a message').click()
                    button('Start dictation').click()
                    button('Cancel dictation').click()
                    self.assertTrue(page.evaluate('window.capture.cancelled'))
                    page.evaluate('window.capture.stop()')
                    expect(transcript).to_have_count(0)
                    button('Dictate a message').click()
                    button('Start dictation').click()
                    page.evaluate('window.capture.onerror({error:"not-allowed"})')
                    expect(page.get_by_text('Microphone or speech service permission denied.')).to_be_visible()
                    button('Start dictation').click()
                    button('New chat').click()
                    expect(composer).to_have_value('')
                    self.assertTrue(page.evaluate('window.capture.cancelled'))
                    page.evaluate('window.capture.stop()')
                    expect(transcript).to_have_count(0)
                    page.evaluate('window.SpeechRecognition = window.webkitSpeechRecognition = undefined')
                    page.set_viewport_size({'width': 320, 'height': 800})
                    button('Dictate a message').click()
                    expect(page.get_by_text('Speech recognition is unavailable', exact=False)).to_be_visible()
                    button('Cancel dictation').click()
                    composer.fill('unsent')
                    button('Commands and keyboard shortcuts').click()
                    commands.fill('Go to Goals')
                    commands.press('Enter')
                    expect(page.get_by_role('heading', name='Goals', exact=True).first).to_be_visible()
                    page.go_back()
                    expect(composer).to_have_value('unsent')
                    expect(button('Send message')).to_be_enabled()
                    expect(page.get_by_text('Synthetic local acceptance result')).to_have_count(0)
                    composer.press('Enter')
                    expect(page.get_by_text('Synthetic local acceptance result', exact=True)).to_have_count(1, timeout=15000)
                finally:
                    browser.close()


if __name__ == '__main__':
    unittest.main()
