"""离线使用真实 Responses 请求转换和续接逻辑；不载入应用配置或建立网络连接。"""

import asyncio
import hashlib
import json
import unittest
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock

from prompt_cache_test_support import _load, convert_output_to_messages, responses


class Rejected(Exception):
    pass


replay = _load(
    'routers/openai.py', '_responses_replay', convert_output_to_messages=convert_output_to_messages,
    convert_to_responses_payload=responses.convert_to_responses_payload,
)._responses_replay


class ResponsesSocketTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.http = AsyncMock()
        self.ws = SimpleNamespace(send_str=AsyncMock(), close=AsyncMock(), receive=AsyncMock(), closed=False)
        self.session = SimpleNamespace(ws_connect=AsyncMock(return_value=self.ws), close=AsyncMock())
        aiohttp = SimpleNamespace(
            ClientSession=lambda **kwargs: self.session, ClientWebSocketResponse=object, DummyCookieJar=dict,
            WSMsgType=SimpleNamespace(TEXT=1, BINARY=2), ClientError=ConnectionError,
        )
        self.impl = _load(
            'utils/responses_websocket.py',
            '_encode _fingerprint _Connection _idle _expire close_idle_connections _park _acquire _failure '
            'ResponsesTransport _EventStream',
            asyncio=asyncio, aiohttp=aiohttp, hashlib=hashlib, dataclass=dataclass, sign_aws_request=None,
            AIOHTTP_CLIENT_SESSION_SSL=True, AIOHTTP_CLIENT_STREAM_IDLE_TIMEOUT=1, CIMultiDict=Headers,
            HTTPException=Rejected, URL=lambda url: SimpleNamespace(scheme='https', with_scheme=lambda _: url),
        )
        self.addAsyncCleanup(self.impl.close_idle_connections)
        self.events = asyncio.Queue()
        self.ws.receive.side_effect = self.events.get
        self.image = {'role': 'user', 'content': [{'type': 'input_image', 'image_url': 'data:image/png;base64,AQID'}]}
        self.answer = {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '好的\n'}]}
        self.next = {'role': 'user', 'content': '继续'}

    def transport(self, mode='auto', user='u', idle_minutes=None):
        return self.impl.ResponsesTransport(mode, (user, 1, 'model'), 'chat', 'https://example.invalid/v1/responses',
                                            {'Authorization': 'test'}, {}, replay, idle_minutes=idle_minutes)

    def frame(self, event):
        self.events.put_nowait(SimpleNamespace(type=1, data=json.dumps(event)))

    async def request(self, items, output=None, idle_minutes=None):
        transport = self.transport(idle_minutes=idle_minutes)
        self.frame({'type': 'response.completed', 'response': {'id': 'resp_1', 'output': output or [self.answer]}})
        result = await transport.open({'model': 'm', 'stream': True, 'input': items}, self.http)
        async for _ in result.content.iter_chunks():
            pass
        await result.close()
        return json.loads(self.ws.send_str.call_args.args[0]), transport.transfer

    async def test_idle_timeout_and_reuse(self):
        await self.request([self.image])
        conn = self.impl._idle[self.transport().key]
        timer = conn.timer
        self.assertAlmostEqual(timer.when() - asyncio.get_running_loop().time(), 1800, delta=2)
        await self.request([self.next], idle_minutes=0)
        self.assertTrue(timer.cancelled())
        self.assertIsNone(conn.timer)
        _, stats = await self.request([self.next], idle_minutes=15)
        self.assertEqual(stats['reused'], 1)
        self.assertAlmostEqual(conn.timer.when() - asyncio.get_running_loop().time(), 900, delta=2)

    async def test_image_and_followup(self):
        first, stats = await self.request([self.image])
        self.assertFalse(first['store'])
        self.assertNotIn('stream', first)
        self.assertEqual(stats['full_bytes'], stats['sent_bytes'])
        answer = {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '好的'}]}
        delta, stats = await self.request([self.image, answer, self.next])
        self.assertEqual(delta['previous_response_id'], 'resp_1')
        self.assertEqual(delta['input'], [self.next])
        self.assertEqual(stats['reused'], 1)
        self.assertLess(stats['sent_bytes'], stats['full_bytes'])
        self.assertEqual(self.answer['content'][0]['text'], '好的\n')
        edited, _ = await self.request([self.next, answer, self.next, answer, self.next])
        self.assertNotIn('previous_response_id', edited)
        self.assertNotEqual(self.transport().key, self.transport(user='other').key)

    async def test_tool_replay_and_expiry(self):
        output = [
            {'type': 'reasoning', 'id': 'rs_1', 'encrypted_content': 'opaque', 'summary': []},
            {'type': 'function_call', 'name': 'read', 'call_id': 'call_1', 'arguments': '{}', 'status': 'completed'},
        ]
        await self.request([self.image], output)
        result = {'type': 'function_call_output', 'call_id': 'call_1', 'output': [{'type': 'input_text', 'text': 'ok'}]}
        messages = convert_output_to_messages([*output, result], raw=True, flatten_tool_images=True)
        items = responses.convert_to_responses_payload({'messages': messages})['input']
        self.frame({'type': 'error', 'error': {'code': 'previous_response_not_found'}})
        full, stats = await self.request([self.image, *items])
        delta = json.loads(self.ws.send_str.await_args_list[1].args[0])
        self.assertEqual(delta['input'], [items[-1]])
        self.assertEqual(full['input'], [self.image, *items])
        self.assertEqual((stats['full'], stats['incremental'], stats['reused']), (1, 1, 1))
        self.http.assert_not_awaited()

    async def test_handshake_only_fallback(self):
        self.session.ws_connect.side_effect = ConnectionError()
        payload = {'input': [self.image], 'stream': True}
        await self.transport().open(payload, self.http)
        with self.assertRaises(Rejected):
            await self.transport('websocket').open(payload, self.http)
        self.http.assert_awaited_once_with(json.dumps(payload))

    async def test_disconnect_is_terminal(self):
        self.ws.receive.side_effect = ConnectionError()
        result = await self.transport().open({'input': [self.image]}, self.http)
        frames = [line async for line, _ in result.iter_chunks()]
        self.assertIn(b'response.failed', frames[0])
        self.ws.send_str.assert_awaited_once()
        self.http.assert_not_awaited()
        self.session.close.assert_awaited_once()


class Headers(dict):
    popall = dict.pop
