"""仅替换模型网络和存储，离线验证音频增强与真实附件、协议转换链路。"""

import asyncio
import hashlib
import json
import re
import sys
import unittest
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from prompt_cache_test_support import SOURCE, _compile, _parse, misc, process_messages_with_output, route_payload
from test_native_media import media, middleware, model


def load_audio():
    path = SOURCE / 'utils/media_enhancement.py'
    namespace = {
        **vars(media), **vars(misc), 'hashlib': hashlib, 'asyncio': asyncio, 'json': json, 're': re,
        'Request': lambda scope: SimpleNamespace(scope=scope), 'HTTPException': ValueError, 'aclosing': aclosing,
        'is_saved_chat_id': lambda chat: chat == 'saved', 'Chats': SimpleNamespace(upsert_message_to_chat_by_id_and_message_id=AsyncMock()),
        '_inflight': {}, '_recent': {},
    }
    names = {'resolve_media_model', 'media_kind', '_hash', '_clip', '_plain_text', 'media_history', '_infer', '_once', 'BranchMedia'}
    exec(_compile(path, [node for node in _parse(path).body if getattr(node, 'name', None) in names]), namespace)
    return SimpleNamespace(**namespace)


def clip(key='one', data='AQID'):
    return {'type': 'file', 'itemId': key, 'name': 'clip.wav', 'url': 'data:audio/wav;base64,' + data}


class AudioEnhancement(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.audio = load_audio()
        self.emit = AsyncMock()
        self.user = SimpleNamespace(id='me')
        self.meta = {'user_message_id': 'u', 'message_id': 'a', 'chat_id': 'saved'}
        self.config = SimpleNamespace(model='relay-alias', effort='omit', prompt='听取原声', contextTurns=2)
        self.config.model_dump = lambda: [self.config.model, self.config.prompt, self.config.effort, self.config.contextTurns]
        self.state = SimpleNamespace(MODELS={'relay-alias': model()}, OPENAI_MODELS={'relay-alias': {'api_type': 'responses'}})
        self.request = SimpleNamespace(scope={'state': {'model_id': 'main'}}, app=SimpleNamespace(state=self.state))
        self.post = AsyncMock(return_value={'choices': [{'message': {'content': '人声之后有吉他'}}]})
        network = patch.dict(sys.modules, {'open_webui.routers.openai': SimpleNamespace(generate_chat_completion=self.post)})
        network.start()
        self.addCleanup(network.stop)

    def session(self, messages, configs=None):
        return self.audio.BranchMedia(self.request, self.user, self.meta, configs or {'audio': self.config}, messages, self.emit)

    async def send(self, messages):
        session = self.session(messages)
        refs = {}
        clean = process_messages_with_output(messages, attachment_refs=refs)
        marked = middleware.mark_filter_attachments(clean, refs)
        clean = json.loads(json.dumps(clean))
        refs = middleware.restore_filter_attachments(clean, marked)
        await session.apply(clean, refs)
        self.assertFalse(any(refs.values()))
        return session, clean

    async def test_first_listen_history_replay_and_independent_tool(self):
        messages = [
            {'role': 'system', 'content': '私有规则'},
            {'role': 'user', 'id': 'old', 'content': '太早'}, {'role': 'assistant', 'content': '太早'},
            {'role': 'user', 'id': 'u1', 'content': '术语'}, {'role': 'assistant', 'content': '<think>秘密</think>答复'},
            {'role': 'user', 'id': 'u2', 'content': '曲子'},
            {'role': 'assistant', 'output': [
                {'type': 'reasoning', 'text': '秘密'}, {'type': 'function_call_output', 'output': [{'text': '秘密'}]},
                {'type': 'message', 'content': [{'type': 'output_text', 'text': '正文'}]},
            ]}, {'role': 'user', 'id': 'u', 'content': '仔细听', 'files': [clip()]},
        ]
        session, clean = await self.send(messages)
        self.assertIn('吉他', clean[-1]['content'])
        self.assertNotIn('AQID', str(clean))
        child, body, _ = self.post.await_args.args
        self.assertEqual(body['reasoning_effort'], 'omit')
        self.assertEqual([m['content'] for m in body['messages'][:-1]], ['听取原声', '术语', '答复', '曲子', '正文'])
        self.assertTrue(child.scope['state']['media_inference'])
        self.assertEqual(self.request.scope['state'], {'model_id': 'main'})
        for protocol in ('chat', 'responses', 'gemini'):
            converted = route_payload(body, protocol)
            self.assertIn('AQID', str(converted))
            self.assertNotIn('reasoning_effort', str(converted))
        meta = self.audio.Chats.upsert_message_to_chat_by_id_and_message_id.await_args.args[2]['meta']
        self.assertNotIn('AQID', str(meta))
        audio_id = meta['audio_understanding'][0]['audio_id']
        self.assertIn(audio_id, clean[-1]['content'])
        self.meta = {**self.meta, 'user_message_id': 'next', 'message_id': 'next-a'}
        session, clean = await self.send([*messages, {'role': 'assistant', 'meta': meta, 'content': 'ok'},
                                          {'role': 'user', 'id': 'next', 'content': '再听'}])
        self.assertIn('吉他', clean[-3]['content'])
        self.post.assert_awaited_once()
        tool = session.tool('audio')['callable']
        self.assertIn('error', await tool('/other/clip', '回听'))
        self.assertIn('error', await self.session([]).understand_audio(audio_id, '回听'))
        self.assertEqual(await tool(audio_id, '分析调性'), '人声之后有吉他')
        replay = self.post.await_args.args[1]['messages']
        self.assertEqual(len(replay), 2)
        self.assertEqual(replay[0]['content'], '分析调性')
        self.assertIn('AQID', str(replay[1]))
        self.assertFalse(session.current['audio'])

    async def test_temp_retry_dedup_and_config_change(self):
        self.meta['chat_id'] = 'temporary'
        self.config.contextTurns = 0
        messages = [{'role': 'user', 'id': 'before', 'content': '不应带入'},
                    {'role': 'user', 'id': 'u', 'content': '', 'files': [clip(), clip('two')]}]
        first, _ = await self.send(messages)
        self.assertEqual(len(first.current['audio']), 2)
        self.assertNotIn('不应带入', str(self.post.await_args.args[1]))
        self.audio.Chats.upsert_message_to_chat_by_id_and_message_id.assert_not_awaited()
        await self.send(messages)
        self.post.assert_awaited_once()
        self.config.effort = 'low'
        await self.send(messages)
        self.assertEqual(self.post.await_count, 2)
        self.assertEqual(self.post.await_args.args[1]['reasoning_effort'], 'low')

    async def test_filter_removal_invalid_source_and_failed_call(self):
        messages = [{'role': 'user', 'id': 'u', 'content': '', 'files': [clip()]}]
        session = self.session(messages)
        await session.apply([], {})
        self.assertFalse(session.clips)
        self.post.return_value = SimpleNamespace(status_code=400)
        with self.assertRaisesRegex(ValueError, 'HTTP 400'):
            await self.send(messages)
        self.assertFalse(self.audio._recent)
        self.assertTrue(self.emit.await_args.args[0]['data']['done'])
        self.audio.Chats.upsert_message_to_chat_by_id_and_message_id.assert_not_awaited()
        self.state.OPENAI_MODELS['relay-alias']['api_type'] = 'messages'
        with self.assertRaisesRegex(ValueError, '增强模型不可用'):
            await self.send(messages)
        self.post.assert_awaited_once()

    async def test_supplement_replay(self):
        session = self.session([])
        files = [clip()]
        label = await session.prepare('extra', files, '请听', current=True)
        self.assertIn('吉他', label)
        _, clean = await self.send([{'role': 'assistant', 'output': [
            {'type': 'open_webui:user_input', 'id': 'extra', 'text': '请听', 'files': files},
        ], 'meta': {'audio_understanding': session.current['audio']}}])
        self.assertIn(label, clean[0]['content'])
        self.post.assert_awaited_once()

    async def test_regeneration_and_approval_restore_without_cache(self):
        original = {'role': 'user', 'id': 'u', 'files': [clip()], 'content': '请听'}
        session, _ = await self.send([original])
        self.audio._recent.clear()
        previous = {'role': 'assistant', 'id': 'previous', 'content': '旧答复', 'meta': {'audio_understanding': session.current['audio']}}
        new, _ = await self.send([original, previous])
        self.assertEqual(new.current, session.current)
        self.assertEqual(self.audio.Chats.upsert_message_to_chat_by_id_and_message_id.await_count, 2)
        files = [clip('more', 'BAUG')]
        label = await new.prepare('extra', files, '', current=True)
        pending = {'role': 'assistant', 'id': 'a', 'model': 'relay-alias', 'meta': {'audio_understanding': new.current['audio']},
                   'output': [{'type': 'open_webui:user_input', 'id': 'extra', 'text': '', 'files': files}]}
        self.audio._recent.clear()
        restored = self.session([original, pending])
        self.request.scope['open_webui.media'] = {'a': restored}
        payload = {'messages': []}
        await middleware.append_resumed_tool_messages(
            self.request, payload, self.user, model(), self.meta, json.loads(json.dumps(pending)), 'chat',
        )
        self.assertIn(label, str(payload['messages'][0]['content']))
        self.assertIn(new.current['audio'][-1]['audio_id'], restored.clips)
        self.assertEqual(restored.current, new.current)
        self.assertEqual(self.post.await_count, 2)

    async def test_interrupted_stream_is_not_remembered(self):
        async def interrupted():
            yield b'data: {"type":"response.output_text.delta","delta":"half"}\n'

        self.post.return_value = SimpleNamespace(body_iterator=interrupted())
        with self.assertRaisesRegex(ValueError, '中断'):
            await self.send([{'role': 'user', 'id': 'u', 'files': [clip()]}])
        self.assertFalse(self.audio._recent)
        self.audio.Chats.upsert_message_to_chat_by_id_and_message_id.assert_not_awaited()

    async def test_mixed_media_keep_order_separate_models_history_and_replay(self):
        video = {'type': 'file', 'itemId': 'v', 'name': 'clip.mp4', 'url': 'data:video/mp4;base64,BAUG'}
        self.state.MODELS['viewer'] = {'id': 'viewer', 'info': {'meta': {'capabilities': {'native_video': True}}}}
        self.state.OPENAI_MODELS['viewer'] = {'api_type': 'responses'}
        viewer = SimpleNamespace(model='viewer', prompt='看画面', contextTurns=0, effort='low', model_dump=lambda: ['viewer'])
        configs = {'audio': self.config, 'video': viewer}
        messages = [{'role': 'user', 'id': 'old', 'content': '之前'},
                    {'role': 'user', 'id': 'u', 'files': [video, clip()], 'content': '比较'}]
        session = self.session(messages, configs)
        refs = {}
        clean = process_messages_with_output(messages, attachment_refs=refs)
        await session.apply(clean, refs)
        self.assertFalse(any(refs.values()))
        self.assertEqual(self.post.await_count, 2)
        requests = {call.args[1]['model']: call.args[1] for call in self.post.await_args_list}
        self.assertNotIn('之前', str(requests['viewer']))
        self.assertIn('之前', str(requests['relay-alias']))
        self.assertIn('input_video', str(route_payload(requests['viewer'], 'responses')))
        self.assertNotIn('BAUG', str(requests['relay-alias']))
        self.assertNotIn('AQID', str(requests['viewer']))
        meta = self.audio.Chats.upsert_message_to_chat_by_id_and_message_id.await_args.args[2]['meta']
        video_id = meta['video_understanding'][0]['video_id']
        audio_id = meta['audio_understanding'][0]['audio_id']
        self.assertEqual(audio_id, 'audio_' + self.audio._hash('u', 'one', clip()['url'], None)[:24])
        self.assertLess(clean[-1]['content'].index(video_id), clean[-1]['content'].index(audio_id))
        self.audio._recent.clear()
        self.meta = {**self.meta, 'user_message_id': 'next', 'message_id': 'new'}
        replay = self.session([*messages, {'role': 'assistant', 'meta': meta}], configs)
        label = await replay.prepare('u', messages[-1]['files'], '', current=False)
        self.assertIn(video_id, label)
        self.assertEqual(self.post.await_count, 2)
        view = replay.tool('video')['callable']
        self.assertIn('error', await view(audio_id, '回看'))
        self.assertIn('error', await view('/tmp/a.mp4', '回看'))
        self.assertIn('error', await self.session([], configs).understand_video(video_id, '回看'))
        await view(video_id, '只看字幕')
        self.assertEqual(len(self.post.await_args.args[1]['messages']), 2)
        self.assertIn('BAUG', str(self.post.await_args.args[1]))
        self.assertFalse(replay.current['video'])

    async def test_only_video_enhancement_leaves_native_audio_and_tool_replay(self):
        video = {'type': 'file', 'name': 'clip.mp4', 'itemId': 'v', 'url': 'data:video/mp4;base64,BAUG'}
        messages = [{'role': 'user', 'id': 'u', 'content': '', 'files': [clip(), video]}]
        session = self.session(messages, {'video': self.config})
        refs = {}
        clean = process_messages_with_output(messages, attachment_refs=refs)
        await session.apply(clean, refs)
        self.assertEqual(refs[id(clean[0])], [clip()])
        self.assertNotIn('audio_id', str(clean))
        self.assertIn('video_id', str(clean))
        parts = [
            {'type': 'input_text', 'text': '已读取'},
            {'type': 'input_video', 'video_url': video['url'], 'mime_type': 'application/octet-stream'},
        ]
        await session.prepare_tool('call', parts)
        items = [{'type': 'function_call_output', 'call_id': 'call', 'output': parts}]
        meta = self.audio.Chats.upsert_message_to_chat_by_id_and_message_id.await_args.args[2]['meta']
        self.assertNotIn('BAUG', str(meta))
        self.audio._recent.clear()
        restored = self.session([{'role': 'assistant', 'meta': meta}], {'video': self.config})
        result = middleware.strip_tool_images(items, {}, 'chat', restored)
        self.assertNotIn('BAUG', str(result))
        self.assertIn('吉他', str(result))
        self.assertEqual(middleware.strip_tool_images(items, model(), 'responses'), items)
        self.assertNotIn('video_id', str(middleware.strip_tool_images(items, {}, 'chat')))
        self.post.assert_awaited_once()
        self.assertIn(meta['video_understanding'][-1]['video_id'], str(result))
        await restored.understand_video(meta['video_understanding'][-1]['video_id'], '再看')
        self.assertEqual(self.post.await_count, 2)
