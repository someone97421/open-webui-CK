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
http = SimpleNamespace(StreamReader=object, ClientResponse=object, ClientSession=object, ClientError=OSError)
chunks = _load('utils/misc.py', 'stream_chunks_handler', aiohttp=http, CHAT_STREAM_RESPONSE_CHUNK_MAX_BUFFER_SIZE=None)
pool = _load(
    'utils/session_pool.py', 'cleanup_response stream_wrapper', aiohttp=http, Optional=Optional,
    stream_chunks_handler=chunks.stream_chunks_handler,
)
router = _load(
    'routers/openai.py', '_media_stream_start _media_stream _retry_rejected_media',
    media_recovery=recovery, gemini_transport=gemini, aclosing=aclosing,
    stream_wrapper=pool.stream_wrapper, aiohttp=http, HTTPException=ValueError, log=Mock(),
    ERROR_MESSAGES=SimpleNamespace(SERVER_CONNECTION_ERROR='连接失败'),
)
retry = router._retry_rejected_media
media_stream = router._media_stream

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
    return SimpleNamespace(status=status, headers={}, text=AsyncMock(return_value=error), release=Mock())


class MediaRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_http_audio_limit_retry_checks_sse_before_discarding_original_error(self):
        original = payload('responses')
        original['input'][0]['content'].append({'type': 'input_audio', 'audio_url': 'data:audio/wav;base64,BwgJ'})
        error = {'code': 'audio_too_large', 'message': 'The combined audio input is too large.',
                 'param': 'input[0].content[3].audio_url'}
        handshake = sse({'type': 'response.created', 'response': {'output': []}})
        success = sse({'type': 'response.output_text.delta', 'delta': 'ok'})
        failure = sse({'type': 'response.failed', 'response': {'error': INVALID_AUDIO}})
        for event in (failure, TimeoutError(), success):
            meta = {'_media_recovery': recovery.history([])}
            first = response(400, json.dumps({'error': error}))
            second = stream_response(handshake, event, b'data: [DONE]\n\n')
            post = AsyncMock(return_value=second)
            result, stream = await retry(first, original, 'responses', SCOPE, meta, post, json.dumps)
            post.assert_awaited_once()
            self.assertNotIn(AUDIO, post.await_args.args[0])
            self.assertIn('BwgJ', post.await_args.args[0])
            if event == success:
                self.assertIs(result, second)
                self.assertEqual(b''.join([chunk async for chunk in stream]), handshake + success + b'data: [DONE]\n\n')
                first.release.assert_called_once()
                self.assertTrue(recovery.confirm(meta))
            else:
                self.assertIs(result, first)
                self.assertIsNone(stream)
                first.release.assert_not_called()
                self.assertIsNone(recovery.confirm(meta))
            second.close.assert_called_once()

    async def test_newest_audio_rejected_again_keeps_first_error(self):
        original = payload('responses')
        original['input'][0]['content'].append({'type': 'input_audio', 'audio_url': 'data:audio/wav;base64,BwgJ'})
        meta = {'_media_recovery': recovery.history([])}
        failure = sse({'type': 'response.failed', 'response': {'error': {'code': 'audio_too_large'}}})
        post = AsyncMock(return_value=stream_response(sse({'error': INVALID_AUDIO})))
        result = await collect(stream_response(failure), original, 'responses', meta, post)
        self.assertEqual(result, failure)
        post.assert_awaited_once()
        self.assertIn('BwgJ', post.await_args.args[0])
        self.assertIsNone(recovery.confirm(meta))

    async def test_combined_audio_keeps_latest_and_replays_only_ordered_group(self):
        latest = 'data:audio/wav;base64,BwgJ'
        original = payload('responses')
        original['input'].extend([
            {'type': 'function_call', 'call_id': 'a', 'name': 'read_file', 'arguments': '{}'},
            {'type': 'function_call_output', 'call_id': 'a', 'output': [
                {'type': 'input_text', 'text': '前段记录'}, {'type': 'input_audio', 'audio_url': latest},
            ]},
        ])
        snapshot = deepcopy(original)
        error = {'type': 'invalid_request_error', 'code': 'audio_too_large',
                 'message': 'The combined audio input is too large.'}
        for status in (400, 'stream'):
            meta = {'_media_recovery': recovery.history([])}
            recovery.record_source(meta, AUDIO, path='/private/audio', duration_s=12.5)
            recovery.record_source(meta, latest, file_id='secret', duration_s=3)
            with self.assertLogs(recovery.log, level='WARNING') as logs:
                if status == 'stream':
                    failure = sse({'type': 'response.failed', 'response': {'error': error, 'output': []}})
                    success = sse({'type': 'response.output_text.delta', 'delta': 'ok'})
                    post = AsyncMock(return_value=stream_response(success))
                    self.assertEqual(await collect(stream_response(failure), original, 'responses', meta, post), success)
                else:
                    post = AsyncMock(return_value=response(200))
                    await retry(response(400, json.dumps({'error': error})), original, 'responses', SCOPE, meta, post, json.dumps)
            post.assert_awaited_once()
            self.assertIn('audio_count=2 retained=1 raw_bytes=6 duration_s=15.5', logs.output[0])
            for secret in ('secret', '/private/', 'AQID', 'BwgJ', '前段记录'):
                self.assertNotIn(secret, str(logs.output))
            sent = json.loads(post.await_args.args[0])
            self.assertEqual(original, snapshot)
            self.assertEqual(sent['input'][1:], original['input'][1:])
            self.assertNotIn(AUDIO, str(sent))
            self.assertIn('BAUG', str(sent))
            self.assertIn('总量超限', str(sent))
            saved = recovery.confirm(meta)
            self.assertNotIn('private', str(saved))
            state = recovery.history([{'role': 'assistant', 'meta': saved}])
            replay = {'_media_recovery': state}
            recovery.record_source(replay, AUDIO, path='/private/audio')
            recovery.record_source(replay, latest, file_id='secret')
            self.assertEqual(recovery.prepare(original, 'responses', SCOPE, replay)[0], sent)
            self.assertIs(recovery.prepare(original, 'responses', ('other',), replay)[0], original)
            for items in (original['input'][:1], original['input'][1:], original['input'][::-1]):
                single = {'input': items}
                self.assertIs(recovery.prepare(single, 'responses', SCOPE, replay)[0], single)
            reread = {'input': original['input'] + deepcopy(original['input'][:1])}
            resent = recovery.prepare(reread, 'responses', SCOPE, replay)[0]
            self.assertIn(AUDIO, str(resent['input'][-1]))
            self.assertNotIn(AUDIO, str(resent['input'][0]))

    def test_single_audio_limit_format_and_generic_errors(self):
        original = payload('responses')
        for error, hint in [
            ({'code': 'audio_too_large'}, '切成更短'),
            ({'message': 'Invalid audio URL. Expected a raw base64 data URL with a supported audio MIME type.',
              'param': 'input[0].content[2].audio_url'}, 'WAV 或 MP3'),
            ({'message': 'Upstream request failed'}, '模型连接拒收媒体'),
        ]:
            sent, record = recovery.prepare(original, 'responses', SCOPE, {}, status=400, error=json.dumps(error))
            self.assertIn(hint, str(sent))
            self.assertNotIn(AUDIO, str(sent))
            replay = {'_media_recovery': {'known': [record]}}
            self.assertEqual(recovery.prepare(original, 'responses', SCOPE, replay)[0], sent)
            repeated = deepcopy(original)
            repeated['input'].extend(deepcopy(original['input']))
            resent = recovery.prepare(repeated, 'responses', SCOPE, replay)[0]
            self.assertEqual(resent['input'][0], sent['input'][0])
            self.assertEqual(resent['input'][1], original['input'][0])

    def test_duplicate_audio_and_multiple_windows(self):
        original = payload('responses')
        parts = original['input'][0]['content']
        parts.append(deepcopy(parts[-1]))
        error = {'code': 'audio_too_large'}
        sent, record = recovery.prepare(original, 'responses', SCOPE, {}, status='stream', error=error)
        self.assertEqual(str(sent).count(AUDIO), 1)
        meta = {'_media_recovery': {'known': [record]}}
        self.assertEqual(recovery.prepare(original, 'responses', SCOPE, meta)[0], sent)
        self.assertEqual(str(recovery.prepare(payload('responses'), 'responses', SCOPE, meta)[0]).count(AUDIO), 1)
        parts.append(deepcopy(parts[-1]))
        replay = recovery.prepare(original, 'responses', SCOPE, meta)[0]
        self.assertEqual(str(replay).count(AUDIO), 2)
        second, record2 = recovery.prepare(replay, 'responses', SCOPE, meta, status='stream', error=error)
        meta['_media_recovery']['known'].append(record2)
        self.assertEqual(recovery.prepare(original, 'responses', SCOPE, meta)[0], second)
        self.assertEqual(str(second).count(AUDIO), 1)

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
                result, stream = await retry(first, original, protocol, SCOPE, metadata, post, json.dumps)
                self.assertIsNone(stream)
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
                self.assertEqual(await request, (first, None))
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
            self.assertEqual(await retry(first, payload(), 'chat', SCOPE, {}, post, json.dumps), (first, None))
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
