from pathlib import Path
from dataclasses import replace
from urllib.parse import urlsplit

import httpx


DEFAULT_MODEL_ID = 'gpt-6-luna'
ACCOUNT_PREFIX = 'litellm:account/'
CHATGPT_PREFIX = ACCOUNT_PREFIX + 'chatgpt-'
SOCKET = Path('/run/harness-models/service.sock')
LOCAL = 'http://localhost'


def account_transport():
    return httpx.AsyncHTTPTransport(uds=str(SOCKET), trust_env=False)


async def manage_accounts(method, suffix, body):
    if not SOCKET.is_socket():
        if method == 'GET':
            return dict(available=False, chatgpt=dict(connected=False, model=''), opencode=dict(connected=False, count=0))
        raise ValueError('The account service is unavailable.')
    args = {}
    if method == 'POST':
        action = body.get('action')
        if action not in ('connect', 'disconnect', 'cancel') and not (suffix == '/chatgpt' and action == 'refresh'):
            raise ValueError('Unknown account action.')
        args['json'] = dict(action=action)
        if action == 'connect' and (suffix == '/opencode' or 'model' in body):
            field = 'key' if suffix == '/opencode' else 'model'
            value = body.get(field)
            if not isinstance(value, str) or not 0 < len(value.strip()) <= 2048:
                raise ValueError('Enter the account details.')
            args['json'][field] = value.strip()
    try:
        async with httpx.AsyncClient(transport=account_transport(), timeout=45, trust_env=False) as client:
            response = await client.request(method, LOCAL+'/accounts'+suffix, **args)
            data = response.json()
    except Exception:
        raise ValueError('The account service is unavailable. Try again.') from None
    if response.status_code != 200:
        raise ValueError(data.get('error') or 'Account update failed.')
    return data


async def account_models():
    async with httpx.AsyncClient(transport=account_transport(), timeout=15, trust_env=False) as client:
        result = await client.get(LOCAL+'/v1/models')
        result.raise_for_status()
        for entry in result.json()['data']:
            alias = entry['id']
            for prefix, provider in (('opencode-go-', 'OpenCode Go'), ('opencode-credits-', 'OpenCode credits'), ('chatgpt-', 'ChatGPT')):
                if alias.startswith(prefix):
                    yield dict(id=ACCOUNT_PREFIX+alias, label=alias[len(prefix):], provider=provider, configured=True, supportsResearch=provider == 'ChatGPT')
                    break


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
        if not SOCKET.is_socket():
            raise ValueError('The account service is unavailable.')
        return replace(config, model=model_id, litellm_api_key='local-socket', litellm_base_url=LOCAL+'/v1')
    if not config.litellm_base_url or not config.litellm_api_key:
        raise ValueError('Configure LITELLM_BASE_URL and LITELLM_API_KEY')
    proxy_url(config)
    return replace(config, model=model_id)


async def catalog(config):
    models = [dict(id=DEFAULT_MODEL_ID, label=DEFAULT_MODEL_ID, provider='OpenAI', configured=bool(config.api_key), supportsResearch=True)]
    if SOCKET.is_socket():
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
