"""目录及检索上下文的离线回归；执行生产函数，不连接数据库或模型。"""

import ast
import asyncio
import copy
import json
import unittest
from types import SimpleNamespace
from typing import Literal
from unittest.mock import AsyncMock

from prompt_cache_test_support import SOURCE, _compile, _load, _node_name, _parse, misc, process_messages_with_output, route_payload


message_utils = _load(
    'utils/misc.py',
    'get_last_user_message_item update_message_content add_or_update_user_message add_or_update_system_message',
)
contexts = _load(
    'utils/middleware.py',
    'input_context_user_text get_input_contexts replay_input_context',
    get_content_from_message=misc.get_content_from_message,
    add_or_update_user_message=message_utils.add_or_update_user_message,
    Literal=Literal,
)


def load_async_statements(path, nodes, dependencies):
    function = ast.AsyncFunctionDef(
        name='run', args=ast.arguments(
            posonlyargs=[], args=[ast.arg(arg=name) for name in dependencies], kwonlyargs=[], kw_defaults=[],
            defaults=[ast.Name(id=name, ctx=ast.Load()) for name in dependencies],
        ),
        body=copy.deepcopy(nodes), decorator_list=[],
    )
    ast.fix_missing_locations(function)
    namespace = dict(dependencies)
    exec(_compile(path, [function]), namespace)
    return namespace['run']


def middleware_statements():
    path = SOURCE / 'utils/middleware.py'
    function = next(node for node in _parse(path).body if _node_name(node) == 'process_chat_payload')
    names = [_node_name(node) for node in function.body]
    # 实际的快照收集、消息重建和调用处，外部服务及无关功能不执行。
    start = names.index('input_contexts')
    stop = names.index('history_messages') + 1
    nodes = function.body[start:stop]
    nodes += ast.parse("form_data = filter_messages(form_data)").body
    memory_start = names.index('replayed_context_ids') - 1
    feature_index = next(i for i in range(memory_start, len(names)) if isinstance(function.body[i], ast.If)
                         and ast.unparse(function.body[i].test) == 'features')
    nodes += function.body[memory_start:feature_index] + [function.body[feature_index].body[0]]
    rag_start = next(i for i, node in enumerate(function.body) if isinstance(node, ast.If) and ast.unparse(node.test).startswith('sources and prompt and'))
    rag_stop = next(i for i in range(rag_start + 1, len(names)) if names[i] == 'sources')
    nodes += function.body[rag_start:rag_stop]
    nodes += [ast.Return(value=ast.Tuple(elts=[ast.Name(id='form_data', ctx=ast.Load()), ast.Name(id='input_snapshot', ctx=ast.Load())], ctx=ast.Load()))]
    return path, nodes


class PromptCacheContextTests(unittest.IsolatedAsyncioTestCase):
    async def prepare(
        self, messages, *, memory='memory', rag='retrieval', system_rag=False, assistant_id='a1', builtin=False,
        chat_id='saved-chat', user_id=None, regeneration_prompt=None, regeneration_id=None, filter_messages=lambda value: value,
    ):
        raw = copy.deepcopy(messages)
        users = [message for message in raw if message.get('role') == 'user']
        user_id = user_id or (users[-1].get('id') if users else None)
        recall = AsyncMock(return_value=memory)
        memory_fn = _load(
            'utils/memory.py', 'add_memory_context',
            FolderModel=object, recall_memories=recall, get_last_user_message_item=message_utils.get_last_user_message_item,
        ).add_memory_context
        rag_fn = _load(
            'utils/middleware.py',
            'BLANK_LINE_RE SENTENCE_END_RE BLOCK_BREAK_RES PARAGRAPH_IDS_KEY cut_block split_paragraphs '
            'get_citation_ids get_source_paragraphs mark_paragraphs get_source_context apply_source_context_to_messages',
            Request=object, filter_source_metadata=lambda meta: meta,
            rag_template=AsyncMock(side_effect=lambda template, context, prompt: f'RAG({context})'),
            Config=SimpleNamespace(get=AsyncMock(side_effect={'rag.chunk_size': 1000, 'rag.template': 'template'}.__getitem__)),
            RETRIEVAL_SYSTEM_CONTEXT=system_rag,
            **vars(message_utils),
        ).apply_source_context_to_messages
        save = AsyncMock()
        emitter = AsyncMock()
        metadata = {'user_message_id': user_id, 'message_id': assistant_id, 'include_file_context': False}
        if regeneration_id:
            metadata['regeneration_message_id'] = regeneration_id
        dependencies = {
            **vars(contexts), 'form_data': {'messages': raw}, 'metadata': metadata,
            'filter_messages': filter_messages, 'regeneration_prompt': regeneration_prompt,
            'get_last_user_message_item': message_utils.get_last_user_message_item,
            'user_message_id': user_id, 'pending_assistant_message': None,
            'media_protocol': None, 'model': {'id': 'model'},
            'strip_reasoning_details': lambda output: output, 'strip_tool_images': lambda output, model, protocol, enhancement: output,
            'process_messages_with_output': process_messages_with_output,
            'get_reasoning_format': lambda model: None, 'sanitize_tool_pairs': lambda messages: messages,
            'request': None, 'user': None, 'features': {'memory': True}, 'use_builtin_tools': builtin,
            'memory_context_enabled': AsyncMock(return_value=True), 'add_memory_context': memory_fn,
            'get_memory_folder': AsyncMock(return_value=None), 'RETRIEVAL_SYSTEM_CONTEXT': system_rag,
            'sources': [{'document': [rag], 'metadata': [{}]}] if rag else [], 'prompt': 'question',
            'apply_source_context_to_messages': rag_fn,
            'Chats': SimpleNamespace(upsert_message_to_chat_by_id_and_message_id=save),
            'chat_id': chat_id, 'is_saved_chat_id': lambda value: value == 'saved-chat', 'event_emitter': emitter,
        }
        form_data, snapshot = await load_async_statements(*middleware_statements(), dependencies)()
        return form_data, snapshot, save, emitter, recall

    async def test_retrieval_and_memory_replay_identically_in_all_protocols(self):
        user = {'id': 'u1', 'role': 'user', 'content': 'question'}
        first, snapshot, save, emitter, _ = await self.prepare([user])
        self.assertEqual(first['messages'][0]['content'], 'RAG(<source id="1">retrieval</source>)\nquestion\nmemory')
        save.assert_awaited_once_with('saved-chat', 'a1', {'meta': {'input_context': snapshot}}, touch=False)
        self.assertEqual(emitter.await_args.args[0]['data'], {'meta': {'input_context': snapshot}})
        answer = {'id': 'a1', 'role': 'assistant', 'content': 'answer', 'meta': {'input_context': snapshot}}
        second, _, _, _, _ = await self.prepare([user, answer, {'id': 'u2', 'role': 'user', 'content': 'next'}], assistant_id='a2')
        self.assertEqual(second['messages'][0], first['messages'][0])
        self.assertEqual(user['content'], 'question')
        for protocol, model, key in (
            ('chat', 'chat-test', 'messages'), ('responses', 'gpt-test', 'input'),
            ('messages', 'claude-test', 'messages'), ('gemini', 'gemini-3-flash-test', 'contents'),
        ):
            with self.subTest(protocol=protocol):
                one = route_payload({'model': model, **first}, protocol)
                two = route_payload({'model': model, **second}, protocol)
                self.assertEqual(one[key], two[key][:len(one[key])])
                self.assertNotIn('input_context', json.dumps(two))

    async def test_continuation_reuses_snapshot_without_recalling_or_duplicate_injection(self):
        user = {'id': 'u1', 'role': 'user', 'content': 'question'}
        first, snapshot, _, _, _ = await self.prepare([user])
        answer = {'id': 'a1', 'role': 'assistant', 'content': 'partial answer', 'meta': {'input_context': snapshot}}
        continued, _, save, emitter, recall = await self.prepare([user, answer], memory='changed memory', rag='changed retrieval')
        self.assertEqual(continued['messages'][0], first['messages'][0])
        save.assert_not_awaited()
        emitter.assert_not_awaited()
        recall.assert_not_awaited()

    async def test_multimodal_replay_keeps_media_and_text_block_order(self):
        user = {'id': 'u1', 'role': 'user', 'content': [
            {'type': 'text', 'text': 'question'},
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,aGVsbG8='}},
        ]}
        first, snapshot, _, _, _ = await self.prepare([user])
        second, _, _, _, _ = await self.prepare([
            user, {'role': 'assistant', 'content': 'answer', 'meta': {'input_context': snapshot}},
            {'id': 'u2', 'role': 'user', 'content': 'next'},
        ], memory='', rag='')
        self.assertEqual(second['messages'][0], first['messages'][0])
        self.assertEqual(first['messages'][0]['content'][0]['text'], 'RAG(<source id="1">retrieval</source>)\nquestion')
        self.assertEqual(first['messages'][0]['content'][2], {'type': 'text', 'text': 'memory'})
        self.assertEqual(second['messages'][0]['content'][1], user['content'][1])
        self.assertEqual(set(snapshot), {'user_message_id', 'original_text', 'memory', 'rag'})
        self.assertNotIn('data:image', json.dumps(snapshot))

    async def test_edited_message_and_other_branch_do_not_reuse_snapshot(self):
        snapshot = {'user_message_id': 'u1', 'original_text': 'question', 'rag': 'OLD'}
        answer = {'role': 'assistant', 'content': 'answer', 'meta': {'input_context': snapshot}}
        for user in (
            {'id': 'u1', 'role': 'user', 'content': 'edited'},
            {'id': 'u2', 'role': 'user', 'content': 'question'},
        ):
            with self.subTest(user=user):
                self.assertEqual(contexts.get_input_contexts([user, answer]), {})

    async def test_old_records_and_requests_without_ids_remain_supported(self):
        for messages in (
            [{'role': 'user', 'content': 'question'}],
            [{'role': 'user', 'content': 'question'}, {'role': 'assistant', 'content': 'old answer'}],
        ):
            self.assertEqual(contexts.get_input_contexts(messages), {})
        data, snapshot, save, _, _ = await self.prepare([{'role': 'user', 'content': 'question'}])
        self.assertIsNone(snapshot)
        save.assert_not_awaited()
        self.assertEqual(data['messages'][0]['content'], 'RAG(<source id="1">retrieval</source>)\nquestion\nmemory')
        self.assertEqual(contexts.get_input_contexts([
            {'role': 'user', 'content': 'question'},
            {'role': 'assistant', 'meta': {'input_context': {'original_text': 'question'}}},
        ]), {})

    async def test_explicit_system_rag_keeps_its_original_role(self):
        user = {'id': 'u1', 'role': 'user', 'content': 'question'}
        first, snapshot, _, _, _ = await self.prepare([user], system_rag=True)
        self.assertNotIn('rag', snapshot)
        self.assertEqual(first['messages'][0], {'role': 'system', 'content': 'RAG(<source id="1">retrieval</source>)'})
        continued, _, _, _, _ = await self.prepare([
            user, {'role': 'assistant', 'content': 'partial', 'meta': {'input_context': snapshot}},
        ], system_rag=True, rag='new')
        self.assertEqual(continued['messages'][0], {'role': 'system', 'content': 'RAG(<source id="1">new</source>)'})

    async def test_builtin_memory_is_not_changed_to_legacy_injection(self):
        data, snapshot, _, _, recall = await self.prepare([{'id': 'u1', 'role': 'user', 'content': 'question'}], builtin=True)
        recall.assert_not_awaited()
        self.assertNotIn('memory', snapshot)
        self.assertEqual(data['messages'][0]['content'], 'RAG(<source id="1">retrieval</source>)\nquestion')

    async def test_skill_expansion_keeps_original_user_identity(self):
        snapshot = {'user_message_id': 'u1', 'original_text': 'original', 'rag': 'context'}
        user = {'id': 'u1', 'role': 'user', 'content': 'expanded', 'meta': {
            'skills_create': {'original_text': 'original', 'expanded_text': 'expanded'},
        }}
        answer = {'role': 'assistant', 'meta': {'input_context': snapshot}}
        self.assertEqual(contexts.get_input_contexts([user, answer]), {'u1': snapshot})
        user['content'] = 'edited'
        self.assertEqual(contexts.get_input_contexts([user, answer]), {})

    async def test_browser_request_checks_each_target_before_dispatch(self):
        path = SOURCE / 'main.py'
        check = next(n for n in ast.walk(_parse(path)) if isinstance(n, ast.If)
                     and ast.unparse(n.test) == 'browser_binding_id is not None' and isinstance(n.body[0], ast.For))
        for params in ({'stream_response': False}, {'function_calling': 'legacy'}, {'stream_response': True}):
            lookup = AsyncMock(return_value=params)
            run = load_async_statements(path, [check.body[0]], {
                'message_ids': [{'model_id': 'first'}, {'model_id': 'second'}],
                'model_id': 'first', 'entry_params': {'stream_response': True}, 'form_data': {'stream': True},
                'model_params': lambda info: info, 'get_entry_model_info': lookup, 'HTTPException': ValueError,
            })
            if params.get('stream_response'):
                await run()
            else:
                with self.assertRaisesRegex(ValueError, 'Browse requires streaming native tools'):
                    await run()
            lookup.assert_awaited_once_with('second')

    async def test_terminal_cwd_moves_to_context_only_for_opted_in_callers(self):
        path = SOURCE / 'utils/tools.py'
        function = next(node for node in _parse(path).body if _node_name(node) == 'get_machine_tools')
        names = [_node_name(node) for node in function.body]
        nodes = function.body[names.index('connection_config'):names.index('tool_names')]
        nodes += [ast.Return(value=ast.Tuple(elts=[ast.Name(id='directory_hint', ctx=ast.Load()), ast.Name(id='context', ctx=ast.Load())], ctx=ast.Load()))]

        async def directory(cwd, context, enabled=True):
            dependencies = {
                'connection': {'config': {'working_directory_context': enabled}},
                'server_data': {'url': 'https://terminal.invalid'}, 'session_id': 'chat', 'idle': False,
                'headers': {}, 'cookies': {}, 'context': context, 'asyncio': asyncio, 'json': json,
                'get_machine_cwd': AsyncMock(return_value=cwd),
                'get_machine_system_prompt': AsyncMock(return_value='static prompt'),
            }
            return await load_async_statements(path, nodes, dependencies)()

        first_prompt, first_context = await directory('/a', {})
        second_prompt, second_context = await directory('/b', {})
        self.assertEqual(first_prompt, second_prompt)
        missing_prompt, missing_context = await directory(None, {})
        self.assertEqual(missing_prompt, first_prompt)
        self.assertEqual(missing_context, {})
        self.assertEqual(first_context, {'terminal_working_directory': 'Current session working directory: "/a".'})
        self.assertEqual(second_context, {'terminal_working_directory': 'Current session working directory: "/b".'})
        legacy_prompt, _ = await directory('/a', None)
        self.assertTrue(legacy_prompt.startswith('Current session working directory: "/a".'))
        _, disabled = await directory('/a', {}, enabled=False)
        self.assertEqual(disabled, {})

    async def test_snapshot_survives_message_metadata_updates(self):
        path = SOURCE / 'models/chats.py'
        cls = next(node for node in _parse(path).body if isinstance(node, ast.ClassDef) and any(
            isinstance(child, ast.FunctionDef) and child.name == 'upsert_message_to_history' for child in node.body
        ))
        method = copy.deepcopy(next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == 'upsert_message_to_history'))
        method.decorator_list = []
        add_child = copy.deepcopy(next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == '_add_child_id_to_parent'))
        add_child.decorator_list = []
        namespace = {}
        exec(_compile(path, [method, add_child]), namespace)
        namespace['ChatTable'] = SimpleNamespace(_add_child_id_to_parent=namespace['_add_child_id_to_parent'])
        upsert = namespace['upsert_message_to_history']
        history = {'messages': {'a1': {'id': 'a1', 'role': 'assistant', 'meta': {'other': 1, 'task_id': 't'}}}}
        snapshot = {'user_message_id': 'u1', 'original_text': 'question', 'rag': 'context'}
        upsert(history, 'a1', {'meta': {'input_context': snapshot}})
        upsert(history, 'a1', {'meta': {'media_fallbacks': [['digest']]}})
        upsert(history, 'a1', {'meta': {'run_id': 'r'}})
        self.assertEqual(history['messages']['a1']['meta']['other'], 1)
        upsert(history, 'a1', {'meta': {'response_ended_at': 1}})
        upsert(history, 'a1', {'meta': {'other_update': 2}})
        self.assertEqual(history['messages']['a1']['meta']['input_context'], snapshot)
        self.assertEqual(history['messages']['a1']['meta']['media_fallbacks'], [['digest']])
        self.assertEqual(history['messages']['a1']['meta']['run_id'], 'r')
        self.assertEqual(history['messages']['a1']['meta']['task_id'], 't')

    async def test_temporary_chat_replays_context_from_completion_metadata(self):
        user = {'id': 'u1', 'role': 'user', 'content': 'question'}
        first, _, save, emitter, _ = await self.prepare([user], chat_id='temporary-chat')
        save.assert_not_awaited()
        answer = {'role': 'assistant', 'content': 'answer', 'meta': emitter.await_args.args[0]['data']['meta']}
        second, _, _, _, _ = await self.prepare([
            user, answer, {'id': 'u2', 'role': 'user', 'content': 'next'},
        ], chat_id='temporary-chat')
        self.assertEqual(first['messages'][0], second['messages'][0])

    async def test_directory_manifest_is_deduplicated_and_only_appended_on_change(self):
        from itertools import count
        from prompt_cache_test_support import convert_output_to_messages

        sequence = count()
        hidden = _load('utils/middleware.py', 'hidden_tool_result', output_id=lambda prefix: f'{prefix}_{next(sequence)}')
        results = _load('utils/misc.py', 'get_tool_results get_last_tool_result', get_content_from_message=misc.get_content_from_message)
        path = SOURCE / 'utils/middleware.py'
        function = next(node for node in _parse(path).body if _node_name(node) == 'process_chat_payload')
        manifest_loop = next(node for node in function.body if isinstance(node, ast.For) and ast.unparse(node.iter) == 'manifests.items()')
        append_output = next(node for node in function.body if isinstance(node, ast.If) and ast.unparse(node.test) == 'initial_output')

        async def append(messages, cwd, mapping, continuing=False):
            form_data = {'messages': copy.deepcopy(messages)}
            output = []
            metadata = {'context_tools': dict(mapping)}
            if continuing:
                metadata['assistant_message_id'] = 'a1'
            await load_async_statements(path, [manifest_loop, append_output], {
                'form_data': form_data, 'initial_output': output, 'metadata': metadata,
                'manifests': {'terminal_working_directory': cwd},
                'get_last_tool_result': results.get_last_tool_result, 'hidden_tool_result': hidden.hidden_tool_result,
                'convert_output_to_messages': convert_output_to_messages,
                'get_reasoning_format': lambda model: None, 'model': {},
            })()
            return form_data, output, metadata

        user = {'role': 'user', 'content': 'question'}
        first, output, first_meta = await append([user], '/a', {})
        self.assertEqual(len(output), 2)
        mapping = {}
        history = process_messages_with_output([
            user, {'role': 'assistant', 'output': [*output, {
                'type': 'message', 'content': [{'type': 'output_text', 'text': 'answer'}],
            }]}, {'role': 'user', 'content': 'next'},
        ], context_tools=mapping)
        same, unchanged, _ = await append(history, '/a', mapping)
        self.assertEqual(unchanged, [])
        continued, continued_output, _ = await append(history[:-1], '/new-directory', mapping, continuing=True)
        self.assertEqual(continued_output, [])
        self.assertEqual(continued['messages'], history[:-1])
        self.assertEqual(continued['messages'][-1]['role'], 'assistant')
        self.assertEqual(same['messages'], history)
        changed, added, changed_meta = await append(history, '/b', mapping)
        self.assertEqual(len(added), 2)
        self.assertEqual(added[1]['output'][0]['text'], '/b')
        for protocol, model, key in (
            ('chat', 'chat-test', 'messages'), ('responses', 'gpt-test', 'input'),
            ('messages', 'claude-test', 'messages'), ('gemini', 'gemini-3-flash-test', 'contents'),
        ):
            with self.subTest(protocol=protocol):
                one = route_payload({'model': model, **first, 'metadata': first_meta}, protocol)
                two = route_payload({'model': model, **changed, 'metadata': changed_meta}, protocol)
                self.assertEqual(one[key], two[key][:len(one[key])])

    async def test_filter_json_copy_preserves_history_and_continuation_context(self):
        user = {'id': 'u1', 'role': 'user', 'content': 'question'}
        first, snapshot, _, _, _ = await self.prepare([user])
        answer = {'id': 'a1', 'role': 'assistant', 'content': 'partial', 'meta': {'input_context': snapshot}}
        continued, _, save, _, recall = await self.prepare(
            [user, answer], filter_messages=lambda value: json.loads(json.dumps(value)),
        )
        self.assertEqual(first['messages'][0], continued['messages'][0])
        save.assert_not_awaited()
        recall.assert_not_awaited()

    async def test_filter_deletion_does_not_attach_snapshot_to_another_user(self):
        old = {'role': 'user', 'content': 'old question'}
        other = {'role': 'user', 'content': 'different question'}
        references = {'u1': old}
        snapshot = {'u1': {'memory': 'old memory'}}
        self.assertEqual(contexts.replay_input_context([other], references, snapshot, 'memory'), set())
        self.assertEqual(other['content'], 'different question')
        self.assertEqual(old['content'], 'old question')

    def test_shared_history_does_not_replay_another_members_private_context(self):
        module = _load('utils/middleware.py', 'MESSAGE_REPLAY_KEYS saved_replay_message')
        item = {'user_id': 'owner', 'role': 'assistant', 'content': '共享正文',
                'meta': {'input_context': {'memory': '私人记忆'}, 'voice': True}}
        self.assertEqual(module.saved_replay_message(item, 'reader')['meta'], {'voice': True})
        self.assertEqual(module.saved_replay_message(item, 'owner')['meta'], item['meta'])

    def test_filter_deletion_of_one_identical_message_does_not_transfer_its_memory(self):
        first = {'role': 'user', 'content': '继续'}
        second = first.copy()
        rebound = contexts.replay_input_context([second], {'u1': first, 'u2': second}, {'u1': {'memory': '旧记忆'}}, 'memory')
        self.assertFalse(rebound)
        self.assertEqual(second['content'], '继续')

    def test_stale_history_save_keeps_server_snapshot(self):
        path = SOURCE / 'models/chats.py'
        method = copy.deepcopy(next(node for node in ast.walk(_parse(path)) if _node_name(node) == 'merge_history'))
        method.decorator_list = []
        namespace = {}
        exec(_compile(path, [method]), namespace)
        old = {'role': 'assistant', 'done': True, 'meta': {
            'input_context': {'rag': '已用材料'}, 'media_fallbacks': [['digest']],
        }}
        new = {'role': 'assistant', 'done': True, 'meta': {'voice': True}}
        merged = namespace['merge_history']({'messages': {'a': old}}, {'messages': {'a': new}})
        self.assertEqual(merged['messages']['a']['meta'], {**old['meta'], **new['meta']})

    async def test_guided_regeneration_never_binds_guidance_context_to_original_question(self):
        user = {'id': 'u1', 'role': 'user', 'content': 'question'}
        guidance = {'role': 'user', 'content': 'write more detail'}
        answer = {'id': 'a1', 'role': 'assistant', 'content': 'answer'}
        data, snapshot, save, _, _ = await self.prepare(
            [user, answer, guidance], user_id='u1', assistant_id='a2',
            regeneration_prompt=guidance['content'], regeneration_id='a1',
        )
        self.assertIsNone(snapshot)
        save.assert_not_awaited()
        self.assertEqual(data['messages'][0]['content'], 'question')
        self.assertEqual(data['messages'][-1]['content'], 'RAG(<source id="1">retrieval</source>)\nwrite more detail\nmemory')

    async def test_guided_regeneration_carries_original_context_to_new_answer_branch(self):
        user = {'id': 'u1', 'role': 'user', 'content': 'question'}
        first, snapshot, _, _, _ = await self.prepare([user])
        answer = {'id': 'a1', 'role': 'assistant', 'content': 'answer', 'meta': {'input_context': snapshot}}
        guidance = {'role': 'user', 'content': 'write more detail'}
        regenerated, _, save, emitter, _ = await self.prepare(
            [user, answer, guidance], user_id='u1', assistant_id='a2',
            regeneration_prompt=guidance['content'], regeneration_id='a1', memory='new memory', rag='new retrieval',
        )
        self.assertEqual(regenerated['messages'][0], first['messages'][0])
        save.assert_awaited_once_with('saved-chat', 'a2', {'meta': {'input_context': snapshot}}, touch=False)
        new_answer = {'id': 'a2', 'role': 'assistant', 'content': 'new answer', 'meta': emitter.await_args.args[0]['data']['meta']}
        next_turn, _, _, _, _ = await self.prepare([user, new_answer, {'id': 'u2', 'role': 'user', 'content': 'next'}])
        self.assertEqual(next_turn['messages'][0], first['messages'][0])
