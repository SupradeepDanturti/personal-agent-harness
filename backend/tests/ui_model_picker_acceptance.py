import os
import unittest
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from harness.core.config import Config
from tests.ui_acceptance import ROOT, TOKEN, serve
from tests.ui_sessions_acceptance import temporary_workspace


class ModelPickerAcceptance(unittest.TestCase):
    def test_models_are_remembered_and_unavailable_choices_block_sends(self):
        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', port=0, token=TOKEN,
                            encryption_secret=TOKEN, api_key='synthetic-model-no-network',
                            frontend_dir=ROOT / 'frontend/dist')
            with sync_playwright() as playwright, serve(config) as origin:
                browser = playwright.chromium.launch(executable_path=os.getenv('HARNESS_TEST_BROWSER'))
                try:
                    page = browser.new_page(viewport={'width': 320, 'height': 800})
                    page.set_default_timeout(6000)
                    available = {'alternate': True, 'fail': False}

                    def models(route):
                        if available['fail']:
                            route.fulfill(status=503, json={'error': 'offline'})
                        else:
                            route.fulfill(json={'defaultModelId': 'gpt-6-luna', 'models': [
                                {'id': 'gpt-6-luna', 'label': 'GPT-6 Luna', 'provider': 'Native', 'configured': True},
                                *([{'id': 'gateway/chat', 'label': 'ChatGPT', 'provider': 'ChatGPT',
                                    'configured': True, 'supportsResearch': False}] if available['alternate'] else []),
                                {'id': 'gateway/locked', 'label': 'Locked', 'provider': 'OpenCode', 'configured': False},
                            ]})

                    page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(origin) else route.abort())
                    page.route('**/api/models', models)
                    page.goto(origin)
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button', name='Connect workspace', exact=True).click()
                    picker = page.get_by_role('combobox', name='Model for this chat', exact=True)
                    expect(picker).to_have_value('gpt-6-luna')
                    picker.select_option('setup')
                    setup = page.get_by_role('dialog', name='Connect models')
                    expect(setup).to_be_visible()
                    setup.get_by_role('button', name='Refresh models').click()
                    expect(setup).to_have_count(0)
                    expect(picker).to_have_value('gpt-6-luna')
                    picker.select_option('gateway/chat')
                    expect(page.get_by_text('Hosted web research is unavailable', exact=False)).to_be_visible()
                    expect(picker.locator('option[value="gateway/locked"]')).to_be_disabled()
                    page.get_by_role('button', name='Show chats', exact=True).click()
                    page.get_by_role('button', name='New chat', exact=True).click()
                    expect(picker).to_have_value('gpt-6-luna')
                    page.reload()
                    expect(picker).to_have_value('gpt-6-luna')
                    picker.select_option('gateway/chat')
                    available['alternate'] = False
                    page.reload()
                    expect(picker).to_have_value('gateway/chat')
                    page.get_by_label('Message your assistant').fill('Keep this draft')
                    expect(page.get_by_role('button', name='Send message', exact=True)).to_be_disabled()
                    expect(page.get_by_text('This model is unavailable.', exact=False)).to_be_visible()
                    picker.select_option('gpt-6-luna')
                    expect(page.get_by_role('button', name='Send message', exact=True)).to_be_enabled()
                    available['fail'] = True
                    page.reload()
                    expect(page.get_by_role('button', name='Retry models', exact=True)).to_be_visible()
                    expect(page.get_by_role('button', name='Send message', exact=True)).to_be_enabled()
                    self.assertFalse(page.evaluate('document.documentElement.scrollWidth > innerWidth'))
                    self.assertEqual(page.get_by_label('Search in this chat', exact=True).count(), 0)
                finally:
                    browser.close()

    def test_model_accounts_connect_in_app_without_losing_drafts(self):
        with temporary_workspace() as folder:
            root = Path(folder)
            config = Config(root=root, data_dir=root / '.assistant', port=0, token=TOKEN,
                            encryption_secret=TOKEN, api_key='synthetic-model-no-network',
                            frontend_dir=ROOT / 'frontend/dist')
            with sync_playwright() as playwright, serve(config) as origin:
                browser = playwright.chromium.launch(executable_path=os.getenv('HARNESS_TEST_BROWSER'))
                try:
                    page = browser.new_page(viewport={'width': 320, 'height': 800})
                    page.set_default_timeout(6000)
                    accounts = {'available': True, 'chatgpt': {'connected': False, 'model': 'gpt-6.1-sol'},
                                'opencode': {'connected': False, 'count': 0}}
                    requests = []
                    model_reads = []

                    def account_route(route):
                        if route.request.method == 'POST':
                            body = route.request.post_data_json
                            requests.append(body)
                            provider = route.request.url.rsplit('/', 1)[-1]
                            if provider == 'chatgpt' and body['action'] == 'refresh':
                                accounts['chatgpt'].update(count=9)
                            elif provider == 'chatgpt':
                                accounts['chatgpt'] = {'connected': False, 'model': 'gpt-6.1-sol'}
                                if body['action'] == 'connect':
                                    accounts['chatgpt'].update(pending=True, code='ABCD-1234',
                                                               url='https://auth.openai.com/codex/device')
                            else:
                                connected = body['action'] == 'connect'
                                accounts['opencode'] = {'connected': connected, 'count': 2 if connected else 0}
                        route.fulfill(json=accounts)

                    def models(route):
                        model_reads.append(True)
                        route.fulfill(json={'defaultModelId': 'gpt-6-luna', 'models': [
                            {'id': 'gpt-6-luna', 'label': 'GPT-6 Luna', 'provider': 'Native', 'configured': True}]})

                    page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(origin) else route.abort())
                    page.route('**/api/models', models)
                    page.route('**/api/model-accounts', account_route)
                    page.route('**/api/model-accounts/*', account_route)
                    page.goto(origin)
                    page.get_by_label('Workspace access token').fill(TOKEN)
                    page.get_by_role('button', name='Connect workspace', exact=True).click()
                    draft = page.get_by_label('Message your assistant')
                    draft.fill('Keep this connection draft')
                    picker = page.get_by_role('combobox', name='Model for this chat', exact=True)
                    picker.select_option('setup')
                    setup = page.get_by_role('dialog', name='Connect models')
                    setup.get_by_role('button', name='Sign in with ChatGPT', exact=True).click()
                    expect(setup.get_by_label('ChatGPT device code')).to_have_text('ABCD-1234')
                    expect(setup.get_by_role('link', name='Open OpenAI sign-in')).to_have_attribute(
                        'href', 'https://auth.openai.com/codex/device')
                    self.assertEqual(requests[-1], {'action': 'connect'})
                    setup.get_by_role('button', name='Cancel sign-in', exact=True).click()
                    expect(setup.get_by_label('ChatGPT device code')).to_have_count(0)
                    setup.get_by_role('button', name='Sign in with ChatGPT', exact=True).click()
                    accounts['chatgpt'] = {'connected': True, 'model': 'gpt-6.1-sol'}
                    expect(setup.get_by_role('button', name='Disconnect ChatGPT', exact=True)).to_be_visible()
                    setup.get_by_role('button', name='Refresh models').click()
                    expect(setup.get_by_text('9 models', exact=False)).to_be_visible()
                    self.assertEqual(requests[-1], {'action': 'refresh'})
                    setup.get_by_role('button', name='Disconnect ChatGPT', exact=True).click()
                    expect(setup.get_by_role('button', name='Sign in with ChatGPT', exact=True)).to_be_visible()
                    key = setup.get_by_label('Personal API key', exact=True)
                    expect(key).to_have_attribute('type', 'password')
                    key.fill('synthetic-personal-secret')
                    setup.get_by_role('button', name='Connect OpenCode', exact=True).click()
                    expect(setup.get_by_role('button', name='Disconnect OpenCode', exact=True)).to_be_visible()
                    self.assertEqual(requests[-1], {'action': 'connect', 'key': 'synthetic-personal-secret'})
                    self.assertNotIn('synthetic-personal-secret', page.evaluate('JSON.stringify(localStorage) + JSON.stringify(sessionStorage)'))
                    setup.get_by_role('button', name='Disconnect OpenCode', exact=True).click()
                    expect(key).to_have_value('')
                    self.assertFalse(page.evaluate('document.documentElement.scrollWidth > innerWidth'))
                    setup.get_by_role('button', name='Close', exact=True).click()
                    expect(draft).to_have_value('Keep this connection draft')
                    expect(picker).to_have_value('gpt-6-luna')
                    self.assertGreater(len(model_reads), 1)
                finally:
                    browser.close()
