from dataclasses import replace
from urllib.parse import urlsplit

import httpx


DEFAULT_MODEL_ID = 'gpt-6-luna'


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
    if not config.litellm_base_url or not config.litellm_api_key:
        raise ValueError('Configure LITELLM_BASE_URL and LITELLM_API_KEY')
    proxy_url(config)
    return replace(config, model=model_id)


async def catalog(config):
    models = [dict(id=DEFAULT_MODEL_ID, label=DEFAULT_MODEL_ID, provider='OpenAI', configured=bool(config.api_key), supportsResearch=True)]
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
                    provider = 'OpenCode' if alias.startswith('opencode-') else 'ChatGPT' if alias.startswith('chatgpt-') else 'LiteLLM'
                    models.append(dict(id='litellm:' + alias, label=alias, provider=provider, configured=True, supportsResearch=False))
        except Exception:
            raise ValueError('LiteLLM model discovery failed. Check proxy configuration and availability.') from None
    return dict(models=models, defaultModelId=DEFAULT_MODEL_ID)
