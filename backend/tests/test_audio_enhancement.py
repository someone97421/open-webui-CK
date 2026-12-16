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
    path = SOURCE / 'utils/audio_enhancement.py'
    namespace = {
        **vars(media), **vars(misc), 'hashlib': hashlib, 'asyncio': asyncio, 'json': json, 're': re,
        'Request': lambda scope: SimpleNamespace(scope=scope), 'HTTPException': ValueError, 'aclosing': aclosing,
        'is_saved_chat_id': lambda chat: chat == 'saved', 'Chats': SimpleNamespace(upsert_message_to_chat_by_id_and_message_id=AsyncMock()),
        '_inflight': {}, '_recent': {},
    }
    names = {'resolve_audio_model', 'is_audio', '_hash', '_clip', '_plain_text', 'audio_history', '_infer', '_once', 'BranchAudio'}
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

    def session(self, messages):
        return self.audio.BranchAudio(self.request, self.user, self.meta, self.config, messages, self.emit)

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
        self.assertTrue(child.scope['state']['audio_inference'])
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
        tool = session.tool()['callable']
        self.assertIn('error', await tool('/other/clip', '回听'))
        self.assertIn('error', await self.session([]).understand_audio(audio_id, '回听'))
        self.assertEqual(await tool(audio_id, '分析调性'), '人声之后有吉他')
        replay = self.post.await_args.args[1]['messages']
        self.assertEqual(len(replay), 2)
        self.assertEqual(replay[0]['content'], '分析调性')
        self.assertIn('AQID', str(replay[1]))
        self.assertFalse(session.current)

    async def test_temp_retry_dedup_and_config_change(self):
        self.meta['chat_id'] = 'temporary'
        self.config.contextTurns = 0
        messages = [{'role': 'user', 'id': 'before', 'content': '不应带入'},
                    {'role': 'user', 'id': 'u', 'content': '', 'files': [clip(), clip('two')]}]
        first, _ = await self.send(messages)
        self.assertEqual(len(first.current), 2)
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
        ], 'meta': {'audio_understanding': session.current}}])
        self.assertIn(label, clean[0]['content'])
        self.post.assert_awaited_once()

    async def test_regeneration_and_approval_restore_without_cache(self):
        original = {'role': 'user', 'id': 'u', 'files': [clip()], 'content': '请听'}
        session, _ = await self.send([original])
        self.audio._recent.clear()
        previous = {'role': 'assistant', 'id': 'previous', 'content': '旧答复', 'meta': {'audio_understanding': session.current}}
        new, _ = await self.send([original, previous])
        self.assertEqual(new.current, session.current)
        self.assertEqual(self.audio.Chats.upsert_message_to_chat_by_id_and_message_id.await_count, 2)
        files = [clip('more', 'BAUG')]
        label = await new.prepare('extra', files, '', current=True)
        pending = {'role': 'assistant', 'id': 'a', 'model': 'relay-alias', 'meta': {'audio_understanding': new.current},
                   'output': [{'type': 'open_webui:user_input', 'id': 'extra', 'text': '', 'files': files}]}
        self.audio._recent.clear()
        restored = self.session([original, pending])
        self.request.scope['open_webui.audio'] = {'a': restored}
        payload = {'messages': []}
        await middleware.append_resumed_tool_messages(
            self.request, payload, self.user, model(), self.meta, json.loads(json.dumps(pending)), 'chat',
        )
        self.assertIn(label, str(payload['messages'][0]['content']))
        self.assertIn(new.current[-1]['audio_id'], restored.clips)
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
