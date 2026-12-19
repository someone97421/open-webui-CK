"""通过实际协议转换和模拟 HTTP 响应验证媒体恢复，不启动服务。"""

import asyncio
import json
import unittest
from contextlib import aclosing
from copy import deepcopy
from types import SimpleNamespace
from typing import Optional
from unittest.mock import AsyncMock, Mock

from prompt_cache_test_support import _load, media_recovery as recovery, route_payload


gemini = _load('utils/gemini_transport.py', '_MISSING_PART_DATA missing_part_data_paths remove_missing_part_data')
retry = _load(
    'routers/openai.py', '_retry_rejected_media', media_recovery=recovery, gemini_transport=gemini,
    aiohttp=SimpleNamespace(ClientError=OSError), HTTPException=ValueError, log=Mock(),
    ERROR_MESSAGES=SimpleNamespace(SERVER_CONNECTION_ERROR='连接失败'),
)._retry_rejected_media

http = SimpleNamespace(StreamReader=object, ClientResponse=object, ClientSession=object, ClientError=OSError)
chunks = _load('utils/misc.py', 'stream_chunks_handler', aiohttp=http, CHAT_STREAM_RESPONSE_CHUNK_MAX_BUFFER_SIZE=None)
pool = _load(
    'utils/session_pool.py', 'cleanup_response stream_wrapper', aiohttp=http, Optional=Optional,
    stream_chunks_handler=chunks.stream_chunks_handler,
)
media_stream = _load(
    'routers/openai.py', '_media_stream_start _media_stream', media_recovery=recovery,
    aclosing=aclosing, stream_wrapper=pool.stream_wrapper, aiohttp=http,
    HTTPException=ValueError, log=Mock(),
)._media_stream

AUDIO = 'data:audio/mp4;base64,AQID'
IMAGE = {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,BAUG'}}
GENERIC = '{"message":"Upstream request failed","type":"upstream_error","param":"","code":null}'
SCOPE = ('user', 'relay', 'model')
INVALID_AUDIO = {
    'code': 'invalid_audio_data', 'message': "We couldn't read the audio input.", 'type': 'invalid_request_error',
}


def sse(event):
    return b'data: ' + json.dumps(event).encode() + b'\n\n'


def stream_response(*events):
    async def iter_chunks():
        for event in events:
            if isinstance(event, BaseException):
                raise event
            yield event[:11], False
            yield event[11:], True

    return SimpleNamespace(status=200, headers={'Content-Type': 'text/event-stream'}, closed=False,
                           content=SimpleNamespace(iter_chunks=iter_chunks), close=Mock(return_value=None))


async def collect(first, original, protocol, metadata, post):
    stream = media_stream(first, original, protocol, SCOPE, metadata, post, json.dumps)
    return b''.join([line async for line in stream])


def payload(protocol='chat', audio=AUDIO):
    parts = [{'type': 'text', 'text': '检查附件'}, IMAGE]
    if protocol != 'messages':
        parts.append({'type': 'audio_url', 'audio_url': {'url': audio}})
    return route_payload({'model': 'alias', 'messages': [{'role': 'user', 'content': parts}]}, protocol)


def response(status, error=GENERIC):
    return SimpleNamespace(status=status, text=AsyncMock(return_value=error), release=Mock())


class MediaRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_responses_video_rejection_keeps_audio_and_removes_marker(self):
        video = 'data:video/mp4;base64,BwgJ'
        original = payload('responses')
        original['input'][0]['content'].extend([
            {'type': 'input_text', 'text': '[以下为附件 clip.mp4' + recovery.NATIVE_SUFFIX},
            {'type': 'input_video', 'video_url': video},
        ])
        error = {'type': 'error', 'code': 'invalid_video_data', 'message': 'Unsupported input_video'}
        for status in (400, 'stream'):
            meta = {'_media_recovery': recovery.history([])}
            recovery.record_source(meta, video, path='/work/clip.mp4')
            if status == 'stream':
                success = sse({'type': 'response.output_text.delta', 'delta': 'ok'}) + b'data: [DONE]\n\n'
                post = AsyncMock(return_value=stream_response(success))
                result = await collect(stream_response(sse(error)), original, 'responses', meta, post)
                self.assertIn(b'response.output_text.delta', result)
            else:
                post = AsyncMock(return_value=response(200))
                await retry(response(status, json.dumps(error)), original, 'responses', SCOPE, meta, post, json.dumps)
            post.assert_awaited_once()
            sent = json.loads(post.await_args.args[0])
            self.assertIn(AUDIO, str(sent))
            self.assertIn('/work/clip.mp4', str(sent))
            self.assertNotIn(video, str(sent))
            self.assertNotIn(recovery.NATIVE_SUFFIX, str(sent))
            self.assertIn(video, str(original))
            self.assertTrue(recovery.confirm(meta)['media_fallbacks'])

    async def test_stream_audio_rejection_retries_final_request_once(self):
        for protocol, preamble, failure in (
            ('responses', sse({'type': 'response.created', 'response': {'id': 'old', 'output': []}}),
             b'event: response.failed\n' + sse({'type': 'response.failed', 'response': {'error': INVALID_AUDIO}})),
            ('chat', sse({'choices': [{'delta': {'role': 'assistant', 'content': ''}}]}), sse({'error': INVALID_AUDIO})),
            ('responses', b': ping\n\n', sse({**INVALID_AUDIO, 'type': 'error'})),
            ('chat', b'', json.dumps({'error': INVALID_AUDIO}).encode() + b'\n'),
        ):
            with self.subTest(protocol=protocol, failure=failure):
                original = payload(protocol)
                self.assertTrue(recovery.has_media(original, protocol))
                metadata = {'_media_recovery': recovery.history([])}
                recovery.record_source(metadata, AUDIO, path='/work/clip.m4a')
                first = stream_response(preamble, failure)
                success = sse({'choices': [{'delta': {'content': 'ok'}}]}) + b'data: [DONE]\n\n'
                second = stream_response(success)
                post = AsyncMock(return_value=second)
                self.assertEqual(await collect(first, original, protocol, metadata, post), success)
                post.assert_awaited_once()
                sent = json.loads(post.await_args.args[0])
                self.assertIn('/work/clip.m4a', str(sent))
                self.assertIn('BAUG', str(sent))
                self.assertNotIn('AQID', str(sent))
                self.assertIn('AQID', str(original))
                first.close.assert_called_once()
                second.close.assert_called_once()
                self.assertEqual(metadata['_media_recovery']['confirmed'], [])
                self.assertTrue(recovery.confirm(metadata)['media_fallbacks'])

    async def test_stream_does_not_replay_after_output_or_unrelated_error(self):
        post = AsyncMock()
        metadata = {'_media_recovery': recovery.history([])}
        for event in (
            {'choices': [{'delta': {'content': 'hi'}}]}, {'choices': [{'delta': {'reasoning_content': 'hi'}}]},
            {'choices': [{'delta': {'tool_calls': [{'id': 'call'}]}}]}, {'type': 'response.output_item.added'},
            {'type': 'response.reasoning_summary_text.delta'}, {'type': 'response.output_text.delta'},
            {'error': {'message': 'Upstream request failed'}}, {'error': {**INVALID_AUDIO, 'type': 'server_error'}},
            {'error': {'message': 'invalid audio', 'param': 'audio.voice'}},
        ):
            data = sse(event) + sse({'error': INVALID_AUDIO})
            self.assertEqual(await collect(stream_response(data), payload(), 'chat', metadata, post), data)
        error = sse({'error': INVALID_AUDIO})
        self.assertFalse(recovery.has_media({'messages': [{'role': 'user', 'content': 'hello'}]}, 'chat'))
        self.assertEqual(await collect(stream_response(error), {'messages': []}, 'chat', metadata, post), error)
        post.assert_not_awaited()

    async def test_stream_fallback_failure_keeps_original_and_cancellation_propagates(self):
        error = sse({'error': INVALID_AUDIO})
        for failure in (response(500), TimeoutError(), stream_response(sse({'error': {'message': 'other'}})),
                        stream_response(TimeoutError()), stream_response(b'data: [DONE]\n\n'), asyncio.CancelledError()):
            first = stream_response(error)
            post = AsyncMock(side_effect=[failure])
            metadata = {'_media_recovery': recovery.history([])}
            result = collect(first, payload(), 'chat', metadata, post)
            if isinstance(failure, asyncio.CancelledError):
                with self.assertRaises(asyncio.CancelledError):
                    await result
            else:
                self.assertEqual(await result, error)
            first.close.assert_called_once()
            post.assert_awaited_once()
            self.assertIsNone(recovery.confirm(metadata))

    async def test_protocols_retry_before_stream_and_only_confirm_after_success(self):
        for protocol in ('chat', 'responses', 'gemini', 'messages'):
            with self.subTest(protocol=protocol):
                original = payload(protocol)
                snapshot = deepcopy(original)
                metadata = {'_media_recovery': recovery.history([])}
                recovery.record_source(metadata, AUDIO, path='/work/sample.m4a')
                first, second = response(400), response(200)
                post = AsyncMock(return_value=second)
                result = await retry(first, original, protocol, SCOPE, metadata, post, json.dumps)
                self.assertIs(result, second)
                first.release.assert_called_once()
                post.assert_awaited_once()
                self.assertEqual(original, snapshot)
                sent = json.loads(post.await_args.args[0])
                self.assertNotIn('AQID', str(sent))
                if protocol == 'messages':
                    self.assertNotIn('BAUG', str(sent))
                else:
                    self.assertIn('BAUG', str(sent))
                    self.assertIn('/work/sample.m4a', str(sent))
                self.assertNotIn('Upstream', str(sent))
                self.assertEqual(metadata['_media_recovery']['confirmed'], [])
                await retry(response(400), original, protocol, SCOPE, metadata, post, json.dumps)
                post.assert_awaited_once()
                saved = recovery.confirm(metadata)
                self.assertNotIn('/work/', str(saved))
                self.assertIsNone(recovery.confirm(metadata))
                next_turn = {'_media_recovery': recovery.history([{'role': 'assistant', 'meta': saved}])}
                recovery.record_source(next_turn, AUDIO, path='/work/sample.m4a')
                self.assertEqual(recovery.prepare(original, protocol, SCOPE, next_turn)[0], sent)
                for scope in (('user', 'other', 'model'), ('user', 'relay', 'other')):
                    self.assertIs(recovery.prepare(original, protocol, scope, next_turn)[0], original)
                if protocol != 'messages':
                    changed = payload(protocol, AUDIO.replace('AQID', 'BwgJ'))
                    self.assertIs(recovery.prepare(changed, protocol, SCOPE, next_turn)[0], changed)

    async def test_original_error_and_cancellation(self):
        for failure in (response(422), response(500), TimeoutError(), asyncio.CancelledError()):
            first = response(400)
            post = AsyncMock(side_effect=[failure])
            metadata = {'_media_recovery': recovery.history([])}
            request = retry(first, payload(), 'chat', SCOPE, metadata, post, json.dumps)
            if isinstance(failure, asyncio.CancelledError):
                with self.assertRaises(asyncio.CancelledError):
                    await request
            else:
                self.assertIs(await request, first)
            post.assert_awaited_once()
            self.assertIsNone(recovery.confirm(metadata))

    async def test_background_task_does_not_consume_recovery_and_resume_retains_records(self):
        answer = {'id': 'a', 'role': 'assistant', 'meta': {'media_fallbacks': [['old']]}}
        state = recovery.history([answer], 'a')
        metadata = {'_media_recovery': state}
        post = AsyncMock(return_value=response(200))
        task = {**metadata, 'task': 'context_compaction'}
        await retry(response(400), payload(), 'chat', SCOPE, task, post, json.dumps)
        self.assertNotIn('pending', state)
        await retry(response(400), payload(), 'chat', SCOPE, metadata, post, json.dumps)
        self.assertEqual(post.await_count, 2)
        pending = state['pending']
        self.assertEqual(recovery.confirm(metadata), {'media_fallbacks': [['old'], pending]})

    async def test_gemini_placeholder_timeout_is_transient(self):
        first = response(400, 'contents[0].parts[0].data: required oneof data')
        original = {'contents': [{'role': 'model', 'parts': [{'text': ''}, {'text': 'ok'}]}]}
        post = AsyncMock(side_effect=TimeoutError())
        with self.assertRaises(ValueError) as raised:
            await retry(first, original, 'gemini', SCOPE, {}, post, json.dumps)
        self.assertEqual(raised.exception.args[0], 502)
        post.assert_awaited_once()

    async def test_no_retry_unrelated_errors_or_no_media(self):
        post = AsyncMock()
        for status, error in ((400, 'context length exceeds the maximum'), (422, 'Invalid tool_choice'),
                              (400, '{"error":{"message":"invalid audio","param":"audio.voice"}}'),
                              (400, 'messages[0].content[0] must be text'), (429, GENERIC), (500, GENERIC)):
            first = response(status, error)
            self.assertIs(await retry(first, payload(), 'chat', SCOPE, {}, post, json.dumps), first)
        await retry(response(400), {'messages': []}, 'chat', SCOPE, {}, post, json.dumps)
        post.assert_not_awaited()

    def test_exact_position_and_group_replay(self):
        original = payload()
        parts = original['messages'][0]['content']
        parts.append({'type': 'input_audio', 'input_audio': {'format': 'wav', 'data': 'BwgJ'}})
        for path in ('messages[0].content[2]', 'messages.0.content.2'):
            sent, keys = recovery.prepare(original, 'chat', SCOPE, {}, status=422, error=path)
            self.assertEqual(len(keys), 1)
            self.assertIn('BwgJ', str(sent))
            self.assertNotIn('AQID', str(sent))
        _, group = recovery.prepare(original, 'chat', SCOPE, {}, status=413)
        self.assertEqual(len(group), 2)
        one = payload()
        meta = {'_media_recovery': {'known': [group]}}
        self.assertIs(recovery.prepare(one, 'chat', SCOPE, meta)[0], one)

    def test_tool_pairing_and_pyodide_reference(self):
        meta = {'_media_recovery': recovery.history([]), 'pyodide_files': [{'id': 'id', 'name': 'clip (2).m4a'}]}
        recovery.record_source(meta, AUDIO, file_id='id')
        original = {'input': [
            {'type': 'function_call', 'call_id': 'a', 'arguments': '{}'},
            {'type': 'function_call_output', 'call_id': 'a', 'output': [
                {'type': 'input_text', 'text': '[以下为附件 clip.m4a' + recovery.NATIVE_SUFFIX},
                {'type': 'input_audio', 'audio_url': AUDIO},
            ]},
        ]}
        sent, _ = recovery.prepare(original, 'responses', SCOPE, meta, status=415)
        self.assertEqual(sent['input'][0], original['input'][0])
        self.assertEqual(sent['input'][1]['call_id'], 'a')
        self.assertEqual(sent['input'][1]['output'][1]['type'], 'input_text')
        self.assertIn('clip (2).m4a', str(sent))
        self.assertNotIn('可直接原生理解', str(sent))
        self.assertIn(AUDIO, str(original))
