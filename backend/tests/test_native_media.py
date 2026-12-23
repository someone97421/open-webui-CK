"""原生媒体的离线协议与附件边界回归，不访问模型、文件库或 Terminal 服务。"""

import asyncio
import base64
import json
import mimetypes
import sys
import unittest
from math import isfinite
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from prompt_cache_test_support import _load, gemini_transport, media_recovery, process_messages_with_output, route_payload


limits = _load('utils/media_limits.py', 'media_limits', isfinite=isfinite).media_limits
media = _load(
    'utils/files.py',
    'GEMINI_MEDIA_FILE_LIMIT _GEMINI_MEDIA_ALIASES _GEMINI_DATA_URL _uploaded_file_id _gemini_media_mime '
    'model_media_protocol model_native_media_capabilities is_media_allowed_for_model _is_gemini_media is_native_attachment '
    '_gemini_media_url _attachment_refs _attachment_id merge_native_request_attachments inline_native_attachments',
    asyncio=asyncio, base64=base64, mimetypes=mimetypes, urlsplit=urlsplit, UUID=UUID,
    media_recovery=media_recovery,
    get_audio_content_type=_load('utils/misc.py', 'get_audio_content_type', mimetypes=mimetypes).get_audio_content_type,
    is_valid_media_base64=gemini_transport.is_valid_media_base64, media_limits=limits,
    dumps_bytes=lambda obj: json.dumps(obj).encode(),
)
middleware = _load(
    'utils/middleware.py',
    'mark_filter_attachments restore_filter_attachments strip_tool_images responses_tool_media '
    'convert_url_images_to_base64 append_resumed_tool_messages',
    uuid4=uuid4, process_messages_with_output=process_messages_with_output, get_reasoning_format=lambda model: None,
    model_native_media_capabilities=media.model_native_media_capabilities,
    inline_native_attachments=media.inline_native_attachments,
    media_recovery=media_recovery, _uploaded_file_id=media._uploaded_file_id,
)
encode = _load(
    'utils/gemini_transport.py', 'MAX_REQUEST_BYTES media_parts omit_media encode_request',
    dumps_bytes=lambda obj: json.dumps(obj).encode(), HTTPException=ValueError,
).encode_request


def model(**settings):
    return {'id': 'relay-alias', 'info': {'meta': {
        'capabilities': {'native_audio': True, 'native_video': True}, 'media_limits': settings,
    }}}


class NativeMedia(unittest.IsolatedAsyncioTestCase):
    def test_limits(self):
        self.assertEqual(limits(None), {'audio': 10_000_000, 'video': 20_000_000, 'gemini': 18 * 1024**2})
        self.assertEqual(limits({'media_limits': {'audio_mb': 0.5, 'video_mb': 0, 'gemini_request_mib': 32}}),
                         {'audio': 500_000, 'video': 20_000_000, 'gemini': 32 * 1024**2})
        self.assertEqual(encode({'contents': []}, 128), b'{"contents": []}')
        with self.assertRaises(ValueError):
            encode({'contents': []}, 8)

    def test_alias_uses_connection_protocol_and_own_switches(self):
        alias = model()
        alias['info']['base_model_id'] = 'base'
        base = {'api_type': 'chat'}
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(OPENAI_MODELS={'base': base})))
        video = {'type': 'file', 'name': 'clip.mp4', 'content_type': 'video/mp4'}
        for protocol in ('chat', 'responses', 'gemini'):
            base['api_type'] = protocol
            self.assertEqual(media.model_media_protocol(request, alias), protocol)
            self.assertTrue(media.is_native_attachment(video, protocol, alias))
        self.assertFalse(media.is_native_attachment(video, 'responses', {}))
        alias['info']['meta']['capabilities']['native_video'] = False
        self.assertFalse(media.is_native_attachment(video, 'chat', alias))
        base['api_type'] = 'messages'
        self.assertIsNone(media.model_media_protocol(request, alias))

    def test_protocol_caps_apply_to_terminal_and_tool_history(self):
        output = [{'type': 'function_call_output', 'output': [{'type': 'input_audio'}, {'type': 'input_video'}]}]
        for protocol, pipe, audio, video in (
            ('chat', False, True, True), ('gemini', False, True, True), ('responses', False, True, True),
            (None, False, False, False), (None, True, True, True),
        ):
            with self.subTest(protocol=protocol, pipe=pipe):
                current = {**model(), 'pipe': pipe}
                caps = media.model_native_media_capabilities(current, protocol)
                self.assertEqual((caps['audio'], caps['video']), (audio, video))
                parts = middleware.strip_tool_images(output, current, protocol)[0]['output']
                self.assertEqual(parts[0]['type'], 'input_audio' if audio else 'input_text')
                self.assertEqual(parts[1]['type'], 'input_video' if video else 'input_text')
        self.assertEqual(output[0]['output'][1]['type'], 'input_video')

    async def test_filter_roundtrip_preserves_attachment_ownership(self):
        refs = {}
        messages = process_messages_with_output([
            {'role': 'user', 'content': '同文', 'files': [{'name': f'{i}.wav', 'url': f'data:audio/wav;base64,{data}'}]}
            for i, data in enumerate(('AQID', 'BAUG', 'BwgJ'))
        ], attachment_refs=refs)
        marked = middleware.mark_filter_attachments(messages, refs)
        filtered = json.loads(json.dumps([messages[2], messages[0]]))
        filtered[0]['content'] = '改写'
        filtered.append({'role': 'user', 'content': '同文'})
        refs = middleware.restore_filter_attachments(filtered, marked)
        await media.inline_native_attachments(filtered, None, refs, model=model(), protocol='chat', request=None, metadata={})
        self.assertTrue(filtered[0]['content'][-1]['audio_url']['url'].endswith('BwgJ'))
        self.assertTrue(filtered[1]['content'][-1]['audio_url']['url'].endswith('AQID'))
        self.assertEqual(filtered[2]['content'], '同文')
        self.assertNotIn('_owui_media_ref', json.dumps(filtered))

    async def test_chat_audio_is_normalized_before_gemini_and_checked_on_input(self):
        audio = {'type': 'input_audio', 'input_audio': {'format': 'mp3', 'data': 'AQID'}}
        for protocol in ('chat', 'responses', 'gemini'):
            for enabled, limit in ((True, 3), (True, 2), (False, 3)):
                current = model(audio_mb=limit / 1_000_000)
                current['info']['meta']['capabilities']['native_audio'] = enabled
                messages = [{'role': 'user', 'content': [audio]}]
                await media.inline_native_attachments(
                    messages, None, {}, model=current, protocol=protocol, request=None, metadata={},
                )
                part = messages[0]['content'][0]
                if not enabled or limit < 3:
                    self.assertIn('单文件上限' if enabled else '原生音频', part['text'])
                else:
                    self.assertEqual(part['audio_url']['url'], 'data:audio/mpeg;base64,AQID')
                    if protocol == 'gemini':
                        request = route_payload({'model': 'alias', 'messages': messages}, protocol)
                        self.assertEqual(request['contents'][0]['parts'][0]['inlineData'],
                                         {'mimeType': 'audio/mpeg', 'data': 'AQID'})

    async def test_approved_tool_inlines_stored_audio_without_recharging_history(self):
        file_id = str(uuid4())
        url = f'/api/v1/files/{file_id}/content'
        file = SimpleNamespace(user_id='owner', meta={'size': 3}, filename='sample.wav', data={}, path='sample.wav')
        files = SimpleNamespace(get_file_by_id=AsyncMock(return_value=file))
        read = Mock(return_value='data:audio/wav;base64,AQID')
        current = model(gemini_request_mib=4096 / 1024**2)
        assistant = {'role': 'assistant', 'model': current['id'], 'output': [
            {'type': 'function_call', 'call_id': 'call', 'name': 'read_file', 'arguments': '{}', 'status': 'completed'},
            {'type': 'function_call_output', 'call_id': 'call', 'output': [{'type': 'input_audio', 'audio_url': url}]},
        ]}
        history = 'data:audio/wav;base64,' + 'AQID' * 500
        payload = {'messages': [{'role': 'user', 'content': [{'type': 'audio_url', 'audio_url': {'url': history}}]}]}
        with patch.dict(media.inline_native_attachments.__globals__, Files=files, _read_inline_media=read):
            await middleware.append_resumed_tool_messages(
                None, payload, SimpleNamespace(id='owner'), current, {}, assistant, 'gemini',
            )
        files.get_file_by_id.assert_awaited_once_with(file_id)
        read.assert_called_once()
        self.assertNotIn('/api/v1/files/', json.dumps(payload))
        self.assertEqual(payload['messages'][0]['content'][0]['audio_url']['url'], history)
        self.assertEqual(payload['messages'][-1]['content'][-1]['audio_url']['url'], read.return_value)
        self.assertEqual(assistant['output'][1]['output'][0]['audio_url'], url)

    async def test_no_terminal_read_when_gemini_budget_is_exhausted(self):
        fetch = AsyncMock()
        machines = SimpleNamespace(get_terminal_file_with_meta=fetch, machine_id_of=lambda item: item.get('terminal_id'))
        file = {'type': 'filesystem', 'path': '/clip.mp4', 'name': 'clip.mp4'}
        message = {'role': 'user', 'content': '看看'}
        with patch.dict(sys.modules, {'open_webui.utils.machines': machines}):
            await media.inline_native_attachments(
                [message], None, {id(message): [file]}, model=model(gemini_request_mib=0.001), protocol='gemini',
                request=None, metadata={'terminal_id': 'server'}, continuation_payload={'prompt': 'a' * 1100},
            )
        fetch.assert_not_awaited()
        self.assertIn('剩余空间不足', message['content'][-1]['text'])

    def test_protocols_do_not_modify_source(self):
        url = 'data:audio/mpeg;base64,AQID'
        source = {'type': 'audio_url', 'audio_url': {'url': url}}
        video = {'type': 'video_url', 'video_url': {'url': 'data:video/mp4;base64,AQID'}}
        payload = {'model': 'relay-alias', 'messages': [{'role': 'user', 'content': [source, video]}]}
        chat = route_payload(payload, 'chat')['messages'][0]['content']
        self.assertEqual(chat, [{'type': 'input_audio', 'input_audio': {'format': 'mp3', 'data': 'AQID'}}, video])
        parts = route_payload(payload, 'responses')['input'][0]['content']
        self.assertEqual(parts[0], {'type': 'input_audio', 'audio_url': url})
        self.assertEqual(parts[1], {'type': 'input_video', 'video_url': video['video_url']['url']})
        self.assertEqual(source['type'], 'audio_url')
        payload['messages'][0]['content'] = chat
        self.assertEqual(route_payload(payload, 'chat')['messages'][0]['content'], chat)
        self.assertEqual(route_payload(payload, 'responses')['input'][0]['content'], parts)

    async def test_responses_audio_metadata_is_available_even_when_file_is_too_large(self):
        file_id = str(uuid4())
        file = SimpleNamespace(
            id=file_id, user_id='user', filename='clip.wav', path='/clip.wav', data={},
            meta={'content_type': 'audio/wav', 'size': 3,
                  'audio_info': {'duration_s': 12.5, 'sample_rate': 16000, 'channels': 1}},
        )
        files = SimpleNamespace(get_file_by_id=AsyncMock(return_value=file))
        read = Mock(return_value='data:audio/wav;base64,AQID')
        inline = media.inline_native_attachments
        with patch.dict(inline.__globals__, Files=files, _read_inline_media=read):
            for limit in (2, 3):
                message = {'role': 'user', 'content': '听听'}
                refs = {id(message): [{'type': 'file', 'id': file_id, 'name': file.filename}]}
                meta = {'_media_recovery': media_recovery.history([])}
                await inline([message], SimpleNamespace(id='user'), refs, model=model(audio_mb=limit / 1_000_000),
                             protocol='responses', metadata=meta, request=None)
                self.assertIn('时长 12.5秒', str(message))
                self.assertIn('采样率 16000Hz', str(message))
                if limit == 2:
                    read.assert_not_called()
                    self.assertIn('单文件上限', str(message))
                else:
                    self.assertIn('AQID', str(message))
                    self.assertEqual(list(meta['_media_recovery']['audio_durations'].values()), [12.5])

    async def test_raw_size_boundary_and_history(self):
        audio = {'type': 'audio_url', 'audio_url': {'url': 'data:audio/wav;base64,AQID'}}
        for size in (2, 3):
            messages = [{'role': 'user', 'content': [audio]}, {'role': 'assistant', 'content': 'ok'},
                        {'role': 'user', 'content': [audio]}]
            notify = AsyncMock()
            await media.inline_native_attachments(
                messages, None, {}, model=model(audio_mb=size / 1_000_000), protocol='chat',
                metadata={}, request=None, event_emitter=notify, continuation_payload={'messages': messages},
            )
            self.assertEqual(messages[0]['content'], messages[-1]['content'])
            if size == 3:
                self.assertEqual(messages[-1]['content'], [audio])
                notify.assert_not_awaited()
            else:
                self.assertIn('单文件上限', messages[-1]['content'][0]['text'])
                notify.assert_awaited_once()

    async def test_terminal_scope_and_deduplication(self):
        fetch = AsyncMock(return_value=(b'abc', '/clip.mp4', 'video/mp4'))
        machines = SimpleNamespace(get_terminal_file_with_meta=fetch, machine_id_of=lambda item: item.get('terminal_id'))
        metadata = {'chat_id': 'current', 'terminal_id': 'server'}
        with patch.dict(sys.modules, {'open_webui.utils.machines': machines}):
            for session in ('different', 'current'):
                file = {'type': 'filesystem', 'path': '/clip.mp4', 'name': 'clip.mp4', 'session_id': session}
                message = {'role': 'user', 'content': '看看', 'files': [file]}
                media.merge_native_request_attachments([message], [file], 'chat')
                self.assertEqual(len(message['files']), 1)
                await media.inline_native_attachments(
                    [message], None, {id(message): message.pop('files')}, model=model(), protocol='chat',
                    request=None, metadata=metadata,
                )
                if session == 'different':
                    fetch.assert_not_awaited()
                else:
                    fetch.assert_awaited_once_with(None, None, metadata, '/clip.mp4', max_bytes=20_000_000, search_by_name=False)
                    self.assertEqual(message['content'][-1]['type'], 'video_url')

    async def test_responses_video_attachment_limits_and_switch(self):
        url = 'data:video/mp4;base64,AQID'
        remote = 'https://example.invalid/clip.mp4'
        for enabled, limit, expected in ((True, 3, [remote, url]), (True, 2, [remote]), (False, 3, [])):
            current = model(video_mb=limit / 1_000_000)
            current['info']['meta']['capabilities']['native_video'] = enabled
            message = {'role': 'user', 'content': [{'type': 'input_video', 'video_url': remote}]}
            refs = {id(message): [{'name': 'clip.mp4', 'url': url}]}
            await media.inline_native_attachments(
                [message], None, refs, model=current, protocol='responses', request=None, metadata={},
            )
            sent = route_payload({'model': 'alias', 'messages': [message]}, 'responses')['input'][0]['content']
            self.assertEqual([p['video_url'] for p in sent if p['type'] == 'input_video'], expected)
            if not enabled or limit < 3:
                self.assertIn('单文件上限' if enabled else '原生视频', sent[-1]['text'])
            else:
                self.assertTrue(sent[-2]['text'].endswith(media_recovery.NATIVE_SUFFIX))

    def test_stateful_tool_media(self):
        audio = {'type': 'input_audio', 'audio_url': 'data:audio/wav;base64,AQID'}
        video = {'type': 'input_video', 'video_url': 'data:video/mp4;base64,BAUG'}
        result = {'type': 'function_call_output', 'call_id': 'one', 'output': [audio, video]}
        payload = route_payload({
            'model': 'alias', 'messages': middleware.responses_tool_media([result]), 'previous_response_id': 'prev',
        }, 'responses')
        self.assertEqual(payload['input'][0]['call_id'], 'one')
        self.assertEqual(payload['input'][0]['output'], '')
        self.assertEqual(payload['input'][1]['role'], 'user')
        self.assertEqual(payload['input'][1]['content'][1::2], [audio, video])
        self.assertEqual(result['output'], [audio, video])
