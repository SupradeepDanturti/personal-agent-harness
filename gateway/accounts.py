import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from device_login import DeviceLogin
from opencode_catalog import CATALOG_URL, GO_BASE, OPENCODE_BASE, compatible_models


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
login = DeviceLogin()
account_file = Path(os.environ['CHATGPT_TOKEN_DIR']) / 'opencode.json'
sessions = {name: asyncio.Lock() for name in ('chatgpt', 'opencode')}


in_flight = dict.fromkeys(sessions, 0)
refresh_lock = asyncio.Lock()


@asynccontextmanager
async def using_provider(provider):
    async with sessions[provider]:
        in_flight[provider] += 1
    try:
        if provider == 'chatgpt' and login.refresh_due():
            async with refresh_lock:
                yield
        else:
            yield
    finally:
        in_flight[provider] -= 1


def account():
    if not account_file.exists():
        return {}
    return json.loads(account_file.read_text(encoding='utf8'))


def status():
    stored = account()
    return dict(available=True, chatgpt=login.status(),
                opencode=dict(connected=bool(stored), count=len(stored.get('models', {}))))


def failure(message, code=400):
    return JSONResponse({'error': message}, status_code=code)


def provider_failure(exc):
    status = getattr(exc, 'status_code', None) or getattr(getattr(exc, 'response', None), 'status_code', None)
    body = getattr(exc, 'body', None)
    error = body.get('error', body) if isinstance(body, dict) else {}
    code = error.get('code') if isinstance(error, dict) else None
    if status == 402 or code in ('insufficient_quota', 'billing_hard_limit_reached'):
        return failure('Provider quota exhausted.', 402)
    if status in (401, 403, 404, 429):
        return failure('Provider rejected the request.', status)
    if status in (400, 422):
        return failure('Unsupported model input.', 422)
    if status in (408, 502, 503, 504) or isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return failure('Provider temporarily unavailable.', 503)
    return failure('The selected provider could not complete this turn.', 502)


async def save_opencode(key):
    if not isinstance(key, str) or not re.fullmatch(r'[!-~]{8,2048}', key):
        raise ValueError()
    async with httpx.AsyncClient(timeout=12, trust_env=False, headers={'Authorization':'Bearer '+key}) as client:
        auth = await client.get('https://opencode.ai/console/api/v1/models')
        auth.raise_for_status()
        providers = auth.json()
        models = {}
        for provider, endpoint, base in [('opencode', CATALOG_URL, OPENCODE_BASE),
                                         ('opencode-go', 'https://opencode.ai/inference/go/v1/models', GO_BASE)]:
            allowed = providers.get(provider, {}).get('models', {})
            if not allowed:
                continue
            result = await client.get(endpoint)
            result.raise_for_status()
            for name in compatible_models(result.json(), base):
                if name in allowed and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,170}', name):
                    alias = ('go-' if provider == 'opencode-go' else 'credits-') + name.replace('/', '-')
                    if alias in models:
                        raise ValueError()
                    models[alias] = name
    if not models:
        return False
    pending = account_file.with_suffix('.new')
    try:
        with os.fdopen(os.open(pending, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), 'w') as file:
            json.dump(dict(key=key, models=models), file)
        pending.replace(account_file)
    finally:
        pending.unlink(missing_ok=True)
    return True


@app.get('/accounts')
async def accounts():
    return status()


@app.post('/accounts/{provider}')
async def connect(provider: str, request: Request):
    if provider not in sessions:
        return failure('Unknown provider')
    data = await request.json()
    action = data.get('action')
    if sessions[provider].locked() or in_flight[provider]:
        return failure('This provider is busy. Try again after the current request.', 409)
    async with sessions[provider]:
        try:
            if provider == 'opencode':
                if action == 'disconnect':
                    account_file.unlink(missing_ok=True)
                elif action == 'connect':
                    if not await save_opencode(data.get('key')):
                        return failure('No compatible OpenCode models were found for this key.')
                else:
                    return failure('Unknown action')
            elif action == 'refresh':
                await login.model_ids(refresh=True)
            elif action == 'connect':
                model = data.get('model', 'gpt-6.1-sol')
                if not isinstance(model, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,100}', model):
                    return failure('Enter a valid ChatGPT model ID.')
                await login.connect(model)
            elif action == 'cancel':
                await login.cancel()
            elif action == 'disconnect':
                await login.disconnect()
            else:
                return failure('Unknown action')
            return status()
        except Exception:
            if provider == 'opencode':
                return failure('Could not verify OpenCode access. Check your Console key and model permissions.')
            return failure('Could not update ChatGPT sign-in. Try again.')


@app.get('/v1/models')
async def models():
    names = ['opencode-'+alias for alias in account().get('models', {})]
    async with using_provider('chatgpt'):
        names.extend('chatgpt-'+name for name in await login.model_ids())
    return dict(data=[dict(id=name, object='model') for name in names])


@app.post('/v1/responses')
@app.post('/v1/chat/completions')
async def completion(request: Request):
    data = await request.json()
    provider, _, alias = data.get('model', '').partition('-')
    if provider not in sessions or not alias:
        return failure('Unknown model')
    async with using_provider(provider):
        try:
            options = {k: data[k] for k in ('messages','tools','tool_choice','max_tokens','max_completion_tokens','temperature','parallel_tool_calls') if k in data}
            if provider == 'opencode':
                saved = account()
                model = saved.get('models', {}).get(alias)
                if not model:
                    return failure('Connect OpenCode first.', 401)
                options.update(api_key=saved['key'], api_base=GO_BASE if alias.startswith('go-') else OPENCODE_BASE, model='openai/'+model)
            else:
                if alias not in await login.model_ids():
                    return failure('This ChatGPT model is unavailable. Refresh your account models.', 404)
                options.update(model='chatgpt/'+alias)
            import litellm
            litellm.suppress_debug_info = True
            if request.url.path == '/v1/responses':
                if provider != 'chatgpt':
                    return failure('Hosted research requires ChatGPT.')
                tools = data.get('tools', [])
                if not isinstance(tools, list) or any(t.get('type') not in ('function','web_search','web_search_preview') for t in tools):
                    return failure('Unsupported tool type.')
                inputs = data['input']
                if isinstance(inputs, str):
                    inputs = [dict(role='user', content=inputs)]
                args = {k:data[k] for k in ('instructions','tools','include','max_output_tokens','tool_choice','parallel_tool_calls') if k in data}
                result = await litellm.aresponses(model=options['model'], input=inputs, **args,
                                                  stream=False, timeout=165, num_retries=0, drop_params=True)
            else:
                result = await litellm.acompletion(**options, stream=False, timeout=110, num_retries=0, drop_params=True)
            return result.model_dump(mode='json', exclude_none=True)
        except Exception as exc:
            return provider_failure(exc)
