import asyncio
import secrets


class Dashboard:
    def __init__(self, key):
        self.key = key
        self.pending = {}
        self.ready = asyncio.Event()

    async def call(self, name, arguments):
        identity = secrets.token_hex(16)
        result = asyncio.get_running_loop().create_future()
        self.pending[identity] = (dict(id=identity, name=name, arguments=arguments), result)
        self.ready.set()
        try:
            return await asyncio.wait_for(result, 25)
        except TimeoutError:
            return {'ok': False, 'message': 'Dashboard timed out. Do not repeat the action.'}
        finally:
            self.pending.pop(identity, None)

    async def poll(self, body):
        if not secrets.compare_digest(self.key, str(body.get('key', '')).encode()):
            raise ValueError('Invalid dashboard session')
        if 'id' in body:
            item = self.pending.get(body['id'])
            if item and not item[1].done() and isinstance(body.get('result'), dict):
                item[1].set_result(body['result'])
        for _ in range(2):
            for call, result in self.pending.values():
                if not result.done() and not call.get('sent'):
                    call['sent'] = True
                    return {'call': call}
            self.ready.clear()
            try:
                await asyncio.wait_for(self.ready.wait(), 1)
            except TimeoutError:
                break
        return {}
