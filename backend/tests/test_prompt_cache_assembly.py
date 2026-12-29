"""离线检查请求组装的分支隔离、重试、压缩和协议转换。"""

import ast
import collections.abc
import copy
import hashlib
import unittest
from types import SimpleNamespace
from typing import Callable
from uuid import uuid4

from prompt_cache_test_support import SOURCE, _compile, _load, _node_name, _parse, misc, route_payload


messages = _load(
    'utils/misc.py',
    'deep_update merge_model_params get_system_message merge_system_messages update_message_content '
    'add_or_update_system_message',
    collections=collections, get_content_from_message=misc.get_content_from_message,
)
payload = _load(
    'utils/payload.py',
    'remove_open_webui_params _provider_params apply_params_to_form_data apply_model_params_to_body '
    'apply_model_params_to_body_openai apply_model_params_to_body_ollama convert_chat_completions_messages_to_ollama',
    Callable=Callable, deep_update=messages.deep_update,
)
context = _load(
    'utils/middleware.py', 'apply_tool_summary output_id hidden_tool_result',
    get_system_message=messages.get_system_message, uuid4=uuid4, hashlib=hashlib,
)


class AssemblyTests(unittest.TestCase):
    def test_multi_model_defaults_history_and_request_state_are_isolated(self):
        path = SOURCE / 'main.py'
        nodes = list(ast.walk(_parse(path)))
        defaults = next(n for n in nodes if _node_name(n) == 'model_params')
        fanout = next(n for n in nodes if isinstance(n, ast.For) and any(
            _node_name(stmt) == 'model_form_data' for stmt in n.body
        ))
        names = [_node_name(n) for n in fanout.body]
        branch = fanout.body[names.index('model_form_data'):names.index('per_model_metadata') + 1]
        branch += fanout.body[names.index('model_request') - 1:names.index('process')]
        dispatch = next(n for n in nodes if _node_name(n) == 'process_chat')
        setup = next(n.body for n in ast.walk(dispatch) if isinstance(n, ast.Try) and any(
            _node_name(stmt) == 'target_id' for stmt in n.body
        ))
        names = [_node_name(n) for n in setup]
        prepare = _compile(path, setup[names.index('params'):names.index('ctx')])
        source = {'messages': [{'role': 'user', 'content': '问题'}], 'stream': True,
                  'metadata': {'params': {}, 'files': [{'id': 'f'}]}}
        request = SimpleNamespace(scope={'state': {'metadata': source['metadata']}}, receive=None)
        targets = []
        for key, temp, stream in [('a', 0.1, False), ('b', 0.9, True)]:
            target = SimpleNamespace(params=SimpleNamespace(model_dump=lambda: {
                'temperature': temp, 'stream_response': stream, 'compact_token_threshold': 100 if key == 'a' else None,
                'custom_params': {'provider': key},
            }))
            model = {'id': key, 'info': {'meta': {'capabilities': {'usage': stream}}}}
            ns = dict(copy=copy, default_model_params={'top_p': 0.8},
                      request_params={'compact_token_threshold': 300, 'stream_response': True},
                      merge_model_params=messages.merge_model_params, model_controls={}, model_id='a',
                      routed=False, tasks=None,
                      target=target, target_id=key, model=model, resolved_model=model, target_model_id=key,
                      request=request, Request=lambda scope, receive: SimpleNamespace(state=SimpleNamespace(**scope['state'])),
                      apply_model_controls=lambda p, c, o: p, form_data=source, message_ids=['a', 'b'],
                      assistant_message={'model_id': key, 'meta': {'run_id': key}}, assistant_message_id=key)
            exec(_compile(path, [defaults, *branch]), ns)
            form = ns['model_form_data']
            meta = form['metadata']
            ns.update(request=ns['model_request'], form_data=form, metadata=meta,
                      entry_params=ns['model_params'](target) if key == 'a' else targets[0]['params'])
            exec(prepare, ns)
            self.assertEqual(ns['model_request'].state.metadata['model_id'], key)
            meta['selected_model_id'] = 'resolved'
            self.assertNotIn('selected_model_id', ns['model_request'].state.metadata)
            self.assertEqual(form['params']['temperature'], temp)
            self.assertEqual(form['params']['top_p'], 0.8)
            self.assertEqual(form['params']['custom_params']['provider'], key)
            self.assertEqual(form['stream'], stream)
            self.assertEqual('stream_options' in form, stream)
            self.assertEqual(meta['params']['compact_token_threshold'], 100 if key == 'a' else 300)
            self.assertEqual(form['messages'][0]['content'], '问题')
            self.assertEqual(meta['files'][0]['id'], 'f')
            form['messages'][0]['content'] = key
            meta['files'][0]['id'] = key
            targets.append(form)
        self.assertEqual(source['metadata']['params'], {})

    def test_dispatch_preserves_resolved_branch_over_entry_snapshot(self):
        path = SOURCE / 'utils/chat.py'
        dispatch = next(n for n in _parse(path).body if _node_name(n) == 'dispatch_chat_completion')
        merge = next(n for n in dispatch.body if isinstance(n, ast.If)
                     and ast.unparse(n.test) == "hasattr(request.state, 'metadata')")
        snapshot = {'chat_id': 'chat', 'folder_id': None, 'files': ['old'], 'model_id': 'router'}
        request = SimpleNamespace(state=SimpleNamespace(metadata=snapshot))
        current = {'folder_id': 'project', 'files': [], 'model_id': 'resolved', 'selected_model_id': 'resolved'}
        body = {'metadata': current}
        exec(_compile(path, [merge]), {'request': request, 'form_data': body})
        self.assertEqual(body['metadata'], {'chat_id': 'chat', **current})
        self.assertIsNone(snapshot['folder_id'])
        self.assertNotIn('selected_model_id', snapshot)

    def test_custom_defaults_are_not_mutated_between_requests(self):
        params = {
            'system': '内部配置', 'reasoning_effort': 'omit', 'temperature': 0.1,
            'custom_params': {'reasoning_effort': 'high', 'response_format': '{"type":"json_object"}'},
        }
        original = copy.deepcopy(params)
        for run in (payload.apply_model_params_to_body_openai,
                    lambda p, body: payload.apply_params_to_form_data(body, {}, p)):
            for _ in range(2):
                body = run(params, {'temperature': 0.9})
                self.assertEqual(body['temperature'], 0.9)
                self.assertEqual(body['reasoning_effort'], 'omit')
                self.assertNotIn('system', body)
                self.assertEqual(body['response_format'].pop('type'), 'json_object')
                self.assertEqual(params, original)

    def test_retry_resets_only_the_unrendered_system_prompt(self):
        path = SOURCE / 'main.py'
        nodes = list(ast.walk(_parse(path)))
        setup = next(n for n in nodes if _node_name(n) == 'original_messages')
        generate = next(n for n in nodes if _node_name(n) == 'generate_attempt')
        convert = _load('routers/openai.py', 'openai_reasoning_model_handler').openai_reasoning_model_handler
        for model, expected in [('gpt-6.3-astra', 'developer'), ('o1-mini', 'user')]:
            for initial in ([], [{'role': 'system', 'content': [{'type': 'text', 'text': '基础'}]}]):
                form = {'model': model, 'messages': [*initial, {'role': 'user', 'content': '提问'}]}
                original = copy.deepcopy(form['messages'])

                def dispatch(request, data, user, **kwargs):
                    messages.add_or_update_system_message('模型提示', data['messages'])
                    return convert(dict(data))

                budget = SimpleNamespace(attempt=1)
                ns = dict(form_data=form, copy=copy, request=None, user=None, retry_budget=budget,
                          target=None, chat_completion_handler=dispatch)
                exec(_compile(path, [setup, generate]), ns)
                first = ns['generate_attempt']()
                budget.attempt = 2
                self.assertEqual(first, ns['generate_attempt']())
                self.assertEqual(first['messages'][0]['role'], expected)
                self.assertEqual(form['messages'][0]['role'], 'system')
                self.assertEqual(ns['original_messages'], original)
                self.assertEqual(misc.get_content_from_message(form['messages'][0]).count('模型提示'), 1)

    def test_summary_updates_the_outbound_copy_not_the_saved_system(self):
        path = SOURCE / 'utils/middleware.py'
        fn = next(n for n in _parse(path).body if _node_name(n) == 'process_chat_payload')
        branch = next(n for n in fn.body if isinstance(n, ast.If) and ast.unparse(n.test) == 'compaction_messages is not None')
        marked = {'type': 'text', 'text': '固定', 'cache_control': {'type': 'ephemeral'}}
        for content in ['固定', [marked]]:
            data = {'messages': [{'role': 'system', 'content': content}, {'role': 'user', 'content': '问题'}]}
            original = copy.deepcopy(data)
            ns = dict(form_data=data, copy=copy, context_summary='旧', add_or_update_system_message=messages.add_or_update_system_message)
            exec(_compile(path, branch.body[:2]), ns)
            self.assertEqual(data, original)
            source = ns['summary_form_data']['messages']
            for summary in ('新', '更新'):
                sent = [dict(m) for m in source]
                context.apply_tool_summary(sent, '旧', summary)
                self.assertEqual(misc.get_content_from_message(sent[0]), f'固定\n[CONVERSATION SUMMARY]\n{summary}')
                self.assertEqual(misc.get_content_from_message(source[0]), '固定\n[CONVERSATION SUMMARY]\n旧')
                if isinstance(content, list):
                    self.assertEqual(sent[0]['content'][0], marked)
        unrelated = [{'role': 'system', 'content': '示例：[CONVERSATION SUMMARY]\n旧'}]
        context.apply_tool_summary(unrelated, '旧', '新')
        self.assertEqual(unrelated[0]['content'], '示例：[CONVERSATION SUMMARY]\n旧')
        self.assertEqual(unrelated[1]['content'], '[CONVERSATION SUMMARY]\n新')

    def test_tool_summary_adds_one_user_turn_before_a_leading_tool_call(self):
        pair = [
            {'role': 'assistant', 'tool_calls': [{'id': 'call_1'}]},
            {'role': 'tool', 'tool_call_id': 'call_1', 'content': '完成'},
        ]
        for prefix in ([], [{'role': 'system', 'content': '固定\n[CONVERSATION SUMMARY]\n旧'}]):
            sent = copy.deepcopy(prefix + pair)
            context.apply_tool_summary(sent, '旧', '新')
            context.apply_tool_summary(sent, '新', '更新')
            self.assertEqual([m['role'] for m in sent], ['system', 'user', 'assistant', 'tool'])
            self.assertEqual(sent[-2:], pair)
            self.assertTrue(sent[0]['content'].endswith('[CONVERSATION SUMMARY]\n更新'))
        sent = [{'role': 'user', 'content': '问题'}, *pair]
        context.apply_tool_summary(sent, None, '新')
        self.assertEqual(sent[1:], [{'role': 'user', 'content': '问题'}, *pair])

    def test_rebuilt_context_has_stable_paired_calls_only_with_message_identity(self):
        meta = {'chat_id': 'chat', 'user_message_id': 'question'}
        def pair(result='a', metadata=meta):
            return context.hidden_tool_result('view_skill', result, metadata=metadata, arguments='{"id":"s"}')
        one, two = pair(), pair()
        self.assertEqual(one[0]['call_id'], one[1]['call_id'])
        self.assertEqual(one[0]['call_id'], two[0]['call_id'])
        self.assertNotEqual(one[0]['id'], two[0]['id'])
        self.assertNotEqual(one[0]['call_id'], pair('b')[0]['call_id'])
        self.assertNotEqual(one[0]['call_id'], pair(metadata={**meta, 'user_message_id': 'q2'})[0]['call_id'])
        self.assertNotEqual(pair(metadata={})[0]['call_id'], pair(metadata={})[0]['call_id'])

    def test_marked_blocks_and_tool_boundaries_survive_conversion(self):
        inbound = _load('utils/anthropic.py', 'ANTHROPIC_CONVERTED_REQUEST_PARAMS _copy_cache_control '
                        '_has_cache_control _finalize_chat_completions_content convert_anthropic_payload_to_chat_completions')
        marker = {'type': 'ephemeral'}
        blocks = [{'type': 'text', 'text': '固定', 'cache_control': marker}, {'type': 'text', 'text': '变化'}]
        form = inbound.convert_anthropic_payload_to_chat_completions({
            'model': 'claude-test', 'system': blocks, 'messages': [
                {'role': 'user', 'content': '问题'},
                {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 't', 'name': 'test', 'input': {}, 'cache_control': marker}]},
                {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 't', 'content': blocks, 'cache_control': marker}]},
            ],
        })
        form['messages'] = messages.merge_system_messages(form['messages'])
        chat = route_payload(form, 'chat')
        self.assertEqual(chat['messages'][-1]['content'], blocks)
        self.assertNotIn('cache_control', chat['messages'][-1])
        self.assertNotIn('cache_control', chat['messages'][-2]['tool_calls'][0])
        native = route_payload(form, 'messages')
        self.assertEqual(native['system'], blocks)
        for message in native['messages'][-2:]:
            self.assertEqual(message['content'][0]['cache_control'], marker)
        self.assertEqual(native['messages'][-1]['content'][0]['content'], blocks)

    def test_gemini_explicit_cache_only(self):
        data = {'model': 'gemini-3-flash-test', 'messages': [{'role': 'user', 'content': '继续'}]}
        self.assertNotIn('cachedContent', route_payload(data, 'gemini'))
        for key in ('cachedContent', 'cached_content'):
            actual = route_payload({**data, key: 'cachedContents/test'}, 'gemini')
            self.assertEqual(actual['cachedContent'], 'cachedContents/test')

    def test_ollama_tool_text_images_and_pairing(self):
        call = {'id': 'c', 'function': {'name': 'read', 'arguments': '{"path":"a"}'}}
        for content in ['前文 ', [{'type': 'text', 'text': '前文 '}]]:
            assistant, result = payload.convert_chat_completions_messages_to_ollama([
                {'role': 'assistant', 'content': content, 'tool_calls': [call], 'thinking': '思考'},
                {'role': 'tool', 'tool_call_id': 'c', 'content': [
                    {'type': 'input_text', 'text': '结果'}, {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,YQ=='}},
                ]},
            ])
            self.assertEqual(assistant['content'], '前文 ')
            self.assertEqual(assistant['thinking'], '思考')
            self.assertEqual(assistant['tool_calls'][0]['function']['arguments'], {'path': 'a'})
            self.assertEqual(result, {'role': 'tool', 'content': '结果', 'images': ['YQ=='], 'tool_call_id': 'c'})

    def test_equal_priority_pipeline_order_is_stable(self):
        filters = _load('routers/pipelines.py', 'get_sorted_filters').get_sorted_filters
        models = {key: {'id': key, 'pipeline': {'type': 'filter', 'pipelines': ['*'], 'priority': priority}}
                  for key, priority in [('b', 2), ('a', 2), ('z', 1)]}
        self.assertEqual([m['id'] for m in filters('test', models)], ['z', 'a', 'b'])
        self.assertEqual(filters('test', models), filters('test', dict(reversed(models.items()))))

    def test_ollama_preserves_system_boundaries(self):
        blocks = [{'type': 'text', 'text': '固定', 'cache_control': {'type': 'ephemeral'}},
                  {'type': 'text', 'text': '追加'}]
        system, = payload.convert_chat_completions_messages_to_ollama([{'role': 'system', 'content': blocks}])
        self.assertEqual(system['content'], '固定\n追加')

    def test_ollama_shares_tool_order_without_mutating_client_tools(self):
        convert = _load(
            'utils/payload.py', 'sort_function_tool_definitions convert_chat_completions_payload_to_ollama',
            convert_chat_completions_messages_to_ollama=payload.convert_chat_completions_messages_to_ollama,
        ).convert_chat_completions_payload_to_ollama
        tools = [{'type': 'function', 'function': {'name': name}} for name in ('z', 'a')]
        body = {'model': 'local', 'messages': [], 'tools': tools}
        self.assertEqual(convert(body)['tools'], route_payload(body, 'chat')['tools'])
        self.assertEqual(tools[0]['function']['name'], 'z')
        self.assertNotIn('tools', convert({**body, 'tool_choice': 'none'}))
