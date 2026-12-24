import os
from pathlib import Path
from dataclasses import replace
from urllib.parse import urlsplit

import httpx

from harness.integrations.native_accounts import (
    NATIVE_BASE_URL,
    get_native_service,
    native_account_transport,
    native_accounts_enabled,
    set_native_service_for_test,
    validate_accounts_url,
)


DEFAULT_MODEL_ID = 'gpt-6-luna'
ACCOUNT_PREFIX = 'litellm:account/'
CHATGPT_PREFIX = ACCOUNT_PREFIX + 'chatgpt-'
SOCKET = Path('/run/harness-models/service.sock')
LOCAL = 'http://localhost'


def account_transport():
    return httpx.AsyncHTTPTransport(uds=str(SOCKET), trust_env=False)


def _accounts_url():
    raw = os.environ.get('HARNESS_ACCOUNTS_URL', '').strip()
    if not raw:
        return None
    return validate_accounts_url(raw)


def _parse_account_request(suffix, body):
    action = body.get('action')
    if action not in ('connect', 'disconnect', 'cancel') and not (suffix == '/chatgpt' and action == 'refresh'):
        raise ValueError('Unknown account action.')
    payload = dict(action=action)
    if action == 'connect' and (suffix == '/opencode' or 'model' in body):
        field = 'key' if suffix == '/opencode' else 'model'
        value = body.get(field)
        if not isinstance(value, str) or not 0 < len(value.strip()) <= 2048:
            raise ValueError('Enter the account details.')
        payload[field] = value.strip()
    return payload


def _account_entry(alias):
    for prefix, provider in (('opencode-go-', 'OpenCode Go'), ('opencode-credits-', 'OpenCode credits'), ('chatgpt-', 'ChatGPT')):
        if alias.startswith(prefix):
            return dict(id=ACCOUNT_PREFIX+alias, label=alias[len(prefix):], provider=provider, configured=True, supportsResearch=provider == 'ChatGPT')
    return None


async def _remote_accounts(method, suffix, body, base_url, transport=None):
    args = {'json': _parse_account_request(suffix, body)} if method == 'POST' else {}
    client_args = dict(timeout=45, trust_env=False, follow_redirects=False)
    if transport is not None:
        client_args['transport'] = transport
    try:
        async with httpx.AsyncClient(**client_args) as client:
            response = await client.request(method, base_url + '/accounts' + suffix, **args)
            data = response.json()
    except Exception:
        raise ValueError('The account service is unavailable. Try again.') from None
    if response.status_code != 200:
        raise ValueError(data.get('error') or 'Account update failed.')
    return data


async def manage_accounts(method, suffix, body):
    if SOCKET.is_socket():
        return await _remote_accounts(method, suffix, body, LOCAL, transport=account_transport())
    loopback = _accounts_url()
    if loopback:
        return await _remote_accounts(method, suffix, body, loopback)
    if native_accounts_enabled():
        service = get_native_service()
        if method == 'GET':
            return service.status()
        payload = _parse_account_request(suffix, body)
        action = payload['action']
        if suffix == '/opencode':
            if action == 'connect':
                return await service.connect_opencode(payload.get('key'))
            if action == 'disconnect':
                return service.disconnect_opencode()
            raise ValueError('Unknown account action.')
        if suffix == '/chatgpt':
            if action == 'connect':
                return await service.connect(payload.get('model', 'gpt-6.1-sol'))
            if action == 'cancel':
                return await service.cancel()
            if action == 'disconnect':
                return await service.disconnect()
            if action == 'refresh':
                await service.model_ids(refresh=True)
                return service.status()
        raise ValueError('Unknown account provider.')
    if method == 'GET':
        return dict(available=False, chatgpt=dict(connected=False, model=''), opencode=dict(connected=False, count=0))
    raise ValueError('The account service is unavailable.')


async def account_models():
    if SOCKET.is_socket():
        async with httpx.AsyncClient(transport=account_transport(), timeout=15, trust_env=False) as client:
            result = await client.get(LOCAL+'/v1/models')
            result.raise_for_status()
            for entry in result.json()['data']:
                item = _account_entry(entry['id'])
                if item:
                    yield item
        return
    loopback = _accounts_url()
    if loopback:
        async with httpx.AsyncClient(timeout=15, trust_env=False, follow_redirects=False) as client:
            result = await client.get(loopback+'/v1/models')
            result.raise_for_status()
            for entry in result.json()['data']:
                item = _account_entry(entry['id'])
                if item:
                    yield item
        return
    if native_accounts_enabled():
        service = get_native_service()
        for alias in service.opencode_models():
            item = _account_entry('opencode-' + alias)
            if item:
                yield item
        for slug in await service.model_ids():
            item = _account_entry('chatgpt-' + slug)
            if item:
                yield item


def proxy_url(config):
    value = config.litellm_base_url.strip().rstrip('/')
    parts = urlsplit(value)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError('Configure a valid LITELLM_BASE_URL without credentials, query or fragment')
    return value if parts.path.rstrip('/').endswith('/v1') else value + '/v1'


def selected_config(config, model_id):
    if model_id == DEFAULT_MODEL_ID:
        if not config.api_key:
            raise ValueError('Configure OPENAI_API_KEY')
        return config
    if not isinstance(model_id, str) or not model_id.startswith('litellm:') or not model_id[8:] or len(model_id) > 300:
        raise ValueError('Unknown model ID')
    if model_id.startswith(ACCOUNT_PREFIX):
        if SOCKET.is_socket():
            return replace(config, model=model_id, litellm_api_key='local-socket', litellm_base_url=LOCAL+'/v1')
        loopback = _accounts_url()
        if loopback:
            return replace(config, model=model_id, litellm_api_key='local-loopback', litellm_base_url=loopback+'/v1')
        if native_accounts_enabled():
            return replace(config, model=model_id, litellm_api_key='native-account', litellm_base_url=NATIVE_BASE_URL)
        raise ValueError('The account service is unavailable.')
    if not config.litellm_base_url or not config.litellm_api_key:
        raise ValueError('Configure LITELLM_BASE_URL and LITELLM_API_KEY')
    proxy_url(config)
    return replace(config, model=model_id)


async def catalog(config):
    models = [dict(id=DEFAULT_MODEL_ID, label=DEFAULT_MODEL_ID, provider='OpenAI', configured=bool(config.api_key), supportsResearch=True)]
    if SOCKET.is_socket() or _accounts_url() or native_accounts_enabled():
        try:
            models.extend([entry async for entry in account_models()])
        except Exception:
            pass
    if config.litellm_base_url and config.litellm_api_key:
        try:
            async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
                response = await client.get(proxy_url(config) + '/models', headers={'Authorization': 'Bearer ' + config.litellm_api_key})
                response.raise_for_status()
                data = response.json()['data']
                if not isinstance(data, list):
                    raise ValueError('Invalid model catalog')
                aliases = sorted({item['id'] for item in data if isinstance(item, dict) and isinstance(item.get('id'), str) and 0 < len(item['id']) <= 292})
                for alias in aliases:
                    if alias.startswith('account/'):
                        continue
                    provider = 'OpenCode' if alias.startswith('opencode-') else 'ChatGPT' if alias.startswith('chatgpt-') else 'LiteLLM'
                    models.append(dict(id='litellm:' + alias, label=alias, provider=provider, configured=True, supportsResearch=False))
        except Exception:
            if not any(m['id'].startswith(ACCOUNT_PREFIX) for m in models):
                raise ValueError('LiteLLM model discovery failed. Check proxy configuration and availability.') from None
    return dict(models=models, defaultModelId=DEFAULT_MODEL_ID)
