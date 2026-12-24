"""用脱敏的中转响应离线检查 Gemini 错误识别、分片和原生工具回放。"""

import codecs
import json
import time
import unittest
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from prompt_cache_test_support import _load


retry = _load('utils/upstream_retry.py', 'RETRYABLE_STATUS_CODES is_retryable_status StreamInterruptedError', Any=Any)
transport = _load('utils/gemini_transport.py', 'retryable_error_status', is_retryable_status=retry.is_retryable_status)
sse = _load('utils/anthropic_native.py', '_LINE_END _sse_events', codecs=codecs, StreamInterruptedError=retry.StreamInterruptedError)
gemini = _load(
    'utils/gemini.py',
    '_REASONING_FORMAT _FILTER_REASONS _model_name _replay_parts _usage _finish_reason _error _Candidate '
    '_gemini_events convert_gemini_stream_to_chat_completions convert_gemini_to_chat_completion',
    dataclass=dataclass, field=field, time=time, uuid4=uuid4, AsyncIterable=AsyncIterable, AsyncIterator=AsyncIterator,
    StreamInterruptedError=retry.StreamInterruptedError, _sse_events=sse._sse_events,
)


async def chunks(raw):
    # 逐字节分片，覆盖中文、CRLF 以及帧边界被拆开的情况。
    for byte in raw.encode():
        yield bytes([byte])


async def convert(raw):
    return [
        json.loads(frame[5:]) if frame != 'data: [DONE]\n\n' else '[DONE]'
        async for frame in gemini.convert_gemini_stream_to_chat_completions(chunks(raw), 'gemini-test')
    ]


class GeminiRelayTest(unittest.IsolatedAsyncioTestCase):
    async def test_http_200_wrapped_and_flat_gateway_errors(self):
        error = {'code': 502, 'message': 'Service temporarily unavailable', 'status': 'INTERNAL'}
        for obj in ({'error': error}, error):
            self.assertEqual(gemini.convert_gemini_to_chat_completion(obj), {'error': error})
            for prefix in ('data: ', 'event: error\r\ndata: ', ''):
                with self.subTest(obj=obj, prefix=prefix):
                    frames = await convert(prefix + json.dumps(obj))
                    self.assertEqual(frames, [{'error': error}])
                    self.assertEqual(transport.retryable_error_status(frames[0]['error']), 502)

    async def test_multiline_raw_error_preserves_details(self):
        for code, expected in ((400, None), (502, 502)):
            error = {'code': code, 'message': '中转错误', 'details': {'source': 'relay'}}
            raw = json.dumps({'error': error}, ensure_ascii=False, indent=2)
            frames = await convert('event: error\r\n' + raw)
            self.assertEqual(frames, [{'error': error}])
            self.assertEqual(transport.retryable_error_status(frames[0]['error']), expected)

    async def test_permanent_errors_and_safety_are_not_retried(self):
        blocked = await convert('data: {"promptFeedback":{"blockReason":"SAFETY"}}\n\n')
        for error in (
            blocked[0]['error'], {'code': '400', 'status': 'INTERNAL'}, {'code': 401}, {'code': 403},
            {'code': 422}, {'message': '502'}, {'status': 'INVALID_ARGUMENT'},
        ):
            self.assertIsNone(transport.retryable_error_status(error))

    def test_relay_status_variants(self):
        for error, status in (
            ({'code': '503'}, 503), ({'status': 'RESOURCE_EXHAUSTED'}, 429),
            ({'status': 'UNAVAILABLE'}, 503), ({'status': 'DEADLINE_EXCEEDED'}, 504),
        ):
            self.assertEqual(transport.retryable_error_status(error), status)

    async def test_incomplete_stream_never_finishes_tool_call(self):
        for raw in (
            '{\n  "error": {"code": 502}',
            'data: {"candidates":[',
            'data: {"candidates":[{"content":{"parts":[{"functionCall":{"name":"f"}}]}}]}\n\n',
        ):
            with self.assertRaises(retry.StreamInterruptedError):
                await convert(raw)

    async def test_keepalive_and_native_signature(self):
        parts = [
            {'thought': True, 'text': '思考'},
            {'functionCall': {'name': 'f', 'id': 'abc', 'args': {}}, 'thoughtSignature': 'sig'},
        ]
        event = {'error': None, 'candidates': [{'content': {'parts': parts}, 'finishReason': 'STOP'}]}
        prefix = ': keepalive\r\n\r\nevent: ping\ndata: ping\n\ndata:\n\ndata: '
        frames = await convert(prefix + json.dumps(event, ensure_ascii=False) + '\n\n')
        self.assertEqual(frames[0]['choices'][0]['delta']['reasoning_content'], '思考')
        final = frames[1]['choices'][0]
        self.assertEqual(final['finish_reason'], 'tool_calls')
        self.assertEqual(final['delta']['tool_calls'][0]['id'], 'abc')
        self.assertEqual(json.loads(final['delta']['reasoning_details'][0]['data'])['parts'], parts)
        self.assertEqual(frames[-1], '[DONE]')
