"""离线验证项目 Terminal 能力探测及快速聊天的候选选择。"""

import ast
import asyncio
import hashlib
import json
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from prompt_cache_test_support import SOURCE, _compile, _load, _parse


class HTTPException(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


VALID = {
    'features': {'workspace_isolation': True, 'project_workspaces': True},
    'workspace_context': {'protocols': ['open-terminal/workspace/v2'], 'scopes': ['project']},
}


def response(status=200, data=VALID):
    context = MagicMock()
    context.__aenter__.return_value = NS(status=status, json=AsyncMock(return_value=data))
    return context


def selection(validate):
    path = SOURCE / 'routers/chats.py'
    body = next(n.body for n in _parse(path).body if getattr(n, 'name', '') == '_promote_quick_chat')
    loop = next(i for i, n in enumerate(body) if isinstance(n, ast.For) and n.target.id == 'terminal_id')
    fn = ast.parse('async def select(request, user, terminal_ids, automatic=None): return terminal_id').body[0]
    fn.body[:0] = [next(n for n in body if getattr(n, 'name', '') == 'unavailable'), *body[loop-1:loop+1]]
    env = {'HTTPException': HTTPException, 'validate_project_terminal': validate}
    exec(_compile(path, [fn]), env)
    return env['select']


class TerminalProbeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.request = NS(app=NS(state=NS()))
        self.user = NS(id='owner')
        self.connections = [{'id': 'a', 'key': 'first'}, {'id': 'b', 'key': 'second'}]
        self.access = AsyncMock(return_value=True)
        self.clock = Mock(return_value=100)
        self.headers = AsyncMock(return_value=({}, {}))
        self.enterContext(patch.dict(sys.modules, {
            'open_webui.utils.tools': NS(build_tool_server_headers=self.headers),
            'open_webui.utils.machines': NS(is_terminal_orchestrator=lambda c: False, get_machine_url=lambda c: 'https://nas'),
        }))
        session = MagicMock()
        self.get = Mock(return_value=response())
        session.__aenter__.return_value = NS(get=self.get)
        http = NS(ClientSession=Mock(return_value=session), ClientTimeout=NS, ClientError=OSError,
                  ContentTypeError=TypeError, InvalidURL=LookupError)
        self.validate = _load(
            'utils/projects.py', 'PROJECT_PROTOCOL _direct_workspace_connection _probe_project_terminal validate_project_terminal',
            asyncio=asyncio, hashlib=hashlib, json=json, time=NS(monotonic=self.clock), aiohttp=http,
            Config=NS(get=AsyncMock(return_value=self.connections)), Groups=NS(get_groups_by_member_id=AsyncMock(return_value=[])),
            has_connection_access=self.access, normalize_bearer_token=str.strip, HTTPException=HTTPException,
            ENABLE_TOOL_SERVERS=True, AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL=True,
        ).validate_project_terminal

    def probe(self):
        return self.validate(self.request, self.user, 'a')

    async def test_cache_access_expiry_and_fingerprint(self):
        await self.probe()
        self.assertGreater(self.get.call_args.kwargs['timeout'].total, 5.6)
        await self.probe()
        self.access.return_value = False
        with self.assertRaises(HTTPException) as error:
            await self.validate(self.request, NS(id='other'), 'a')
        self.assertEqual(error.exception.status_code, 403)
        self.get.assert_called_once()
        self.access.return_value = True
        self.clock.return_value += 31
        await self.probe()
        self.connections[0]['key'] = 'changed'
        await self.probe()
        self.headers.return_value = ({}, {'cookie': 'other'})
        await self.probe()
        self.headers.return_value = ({}, {})
        await self.probe()  # 切回原凭据仍复用其有效探测。
        self.assertEqual(self.get.call_count, 4)

    async def test_shared_probe_survives_cancellation_and_late_completion(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow():
            entered.set()
            await release.wait()
            return VALID

        first = response()
        first.__aenter__.return_value.json.side_effect = slow
        self.get.side_effect = [first, response()]
        owner = asyncio.create_task(self.probe())
        await asyncio.wait_for(entered.wait(), 1)
        waiter = asyncio.create_task(self.probe())
        await asyncio.sleep(0)
        owner.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await owner
        self.connections[0] = {'id': 'a', 'key': 'changed'}
        await self.probe()
        release.set()
        self.assertEqual((await waiter)['key'], 'first')
        await self.probe()
        self.assertEqual(self.get.call_count, 2)

    async def test_shared_timeout_bounded_and_recoverable(self):
        self.get.side_effect = [TimeoutError(), TimeoutError(), TimeoutError(), response()]
        errors = await asyncio.gather(self.probe(), self.probe(), return_exceptions=True)
        for error in errors:
            self.assertIn('超时', error.detail)
        self.assertEqual(self.get.call_count, 2)
        await self.probe()
        self.assertEqual(self.get.call_count, 4)

    async def test_definitive_failures_not_retried_or_cached(self):
        cases = [(OSError(), '网络'), (response(403), '权限'), (response(502), '502'),
                 (ValueError(), 'JSON'), (response(data=[]), 'v2'), (response(data={'features': True}), 'v2')]
        for result, reason in cases:
            self.get.side_effect = [result]
            with self.assertRaisesRegex(HTTPException, reason):
                await self.probe()
        self.assertEqual(self.get.call_count, len(cases))

    async def test_promotion_fallback_and_errors(self):
        select = selection(self.validate)
        self.access.side_effect = lambda user, connection, groups: connection['id'] != 'a'
        with self.assertRaises(HTTPException) as error:
            await select(self.request, self.user, ['a'])
        self.assertEqual(error.exception.status_code, 403)
        self.get.side_effect = [response(503), response(503), response()]
        args = self.request, self.user, ['a', 'b', 'b']
        with self.assertRaisesRegex(HTTPException, '无权.*503'):
            await select(*args)
        self.assertIsNone(await select(*args, automatic=True))
        self.assertEqual(await select(*args), 'b')
