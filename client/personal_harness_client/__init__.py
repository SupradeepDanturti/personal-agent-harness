import re
import secrets
import time
from uuid import uuid4

import httpx


class HarnessError(Exception):
    pass


class Harness:
    def __init__(self, token, port=8788, *, transport=None):
        if not re.fullmatch(r'[!-~]{24,512}', token) or not 1 <= port <= 65535:
            raise HarnessError('Check the local harness settings.')
        self._options = dict(base_url=f'http://127.0.0.1:{port}', trust_env=False,
                             headers={'Authorization': f'Bearer {token}'}, transport=transport,
                             follow_redirects=False)

    async def forward(self, method, path, query=b'', body=b''):
        if not re.fullmatch(r'(?:assets/[\w.-]+|api/[\w./~-]+)?', path, re.ASCII):
            raise HarnessError('Invalid workspace path.')
        if any(part in ('.', '..') for part in path.split('/')) or '//' in path:
            raise HarnessError('Invalid workspace path.')
        if path.startswith('api/browser/manual/') or (method != 'GET' and not path.startswith('api/')):
            raise HarnessError('Open this control directly on the PC.')
        async with httpx.AsyncClient(**self._options, timeout=90) as client:
            url = client.base_url.copy_with(path='/' + path, query=query or None)
            response = await client.request(method, url, content=body, headers={'Content-Type': 'application/json'})
        if response.is_redirect or response.status_code == 401:
            raise HarnessError('Reconnect the local workspace on the PC.')
        return response

    def serve(self, request_id, key, dispatch, allowed, timeout=300):
        deadline = time.monotonic() + timeout
        path = f'/api/chat-turns/{request_id}'
        packet = {'key': key}
        with httpx.Client(**self._options, timeout=5) as client:
            try:
                while allowed() and time.monotonic() < deadline:
                    data = client.post(path + '/dashboard', json=packet).raise_for_status().json()
                    if data.get('closed'):
                        return
                    packet = {'key': key}
                    if data.get('call') and allowed():
                        call = data['call']
                        result = dispatch(call['name'], call['arguments'])
                        packet.update(id=call['id'], result=result)
                client.post(path + '/cancel', json={}).raise_for_status()
            except (httpx.HTTPError, KeyError, ValueError, TypeError):
                raise HarnessError('Dashboard connection lost. Check the workspace.') from None

    def ask(self, text, allowed, timeout=180, dispatch=None):
        deadline = time.monotonic() + timeout
        request_id = str(uuid4())
        path = f'/api/chat-turns/{request_id}'
        with httpx.Client(**self._options, timeout=5) as client:
            if not allowed():
                return ''
            try:
                body = {'message': text, 'requestId': request_id, 'sessionId': 'legacy'}
                if dispatch:
                    body['dashboardKey'] = secrets.token_hex(32)
                turn = client.post('/api/chat-turns', json=body).raise_for_status().json()
                if dispatch:
                    self.serve(request_id, body['dashboardKey'], dispatch, allowed, timeout)
                    if not allowed():
                        return ''
                    turn = client.get(path).raise_for_status().json()
                while turn['status'] in ('queued', 'running'):
                    if not allowed() or time.monotonic() >= deadline:
                        client.post(path + '/cancel', json={}).raise_for_status()
                        if not allowed():
                            return ''
                        raise HarnessError('Check the workspace for the status of this request.')
                    time.sleep(.4)
                    turn = client.get(path).raise_for_status().json()
                if not allowed():
                    return ''
                if turn['status'] != 'succeeded':
                    raise HarnessError('Check the workspace for the status of this request.')
                identity = turn.get('assistantMessageId')
                if not identity:
                    return ''
                message = client.get(f'/api/chat-sessions/legacy/messages/{identity}').raise_for_status().json()
                return message['content'] if allowed() else ''
            except (httpx.HTTPError, KeyError, ValueError, TypeError):
                raise HarnessError('Could not reach the local assistant. Check the workspace on the PC.') from None
