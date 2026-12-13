import json
from pathlib import Path
import unittest
from unittest.mock import patch

import httpx

from harness.api.routes import dispatch
from harness.core.config import Config
from harness.integrations.models import catalog, selected_config


class AccountRoutes(unittest.IsolatedAsyncioTestCase):
    async def test_account_credentials_never_use_external_proxy(self):
        config = Config(root=Path('.'),data_dir=Path('.'),litellm_base_url='https://external.invalid',litellm_api_key='external')
        def respond(request):
            self.assertEqual(request.url.host,'localhost')
            if request.url.path == '/accounts/opencode':
                self.assertEqual(json.loads(request.content), {'action':'connect','key':'test-secret'})
                return httpx.Response(200,json={'available':True,'opencode':{'connected':True}})
            self.assertEqual(request.url.path,'/v1/models')
            return httpx.Response(200,json={'data':[{'id':'opencode-go-demo'}]})
        with patch('harness.integrations.models.SOCKET') as socket, patch('harness.integrations.models.account_transport', return_value=httpx.MockTransport(respond)):
            socket.is_socket.return_value = False
            result = await dispatch(None, 'POST','/api/model-accounts/opencode',dict(action='connect',key='test-secret'))
            self.assertEqual(result.status_code,400)
            self.assertNotIn(b'test-secret',result.body)
            socket.is_socket.return_value = True
            result = await dispatch(None,'POST','/api/model-accounts/opencode',dict(action='connect',key='test-secret',url='https://external.invalid'))
            self.assertEqual(result.status_code,200)
            self.assertNotIn(b'test-secret',result.body)
            config.litellm_base_url = ''
            model = (await catalog(config))['models'][-1]
            self.assertEqual(model['provider'],'OpenCode Go')
            self.assertEqual(selected_config(config,model['id']).litellm_base_url,'http://localhost/v1')
            self.assertEqual((await dispatch(None,'POST','/api/model-accounts/other',{})).status_code,404)
