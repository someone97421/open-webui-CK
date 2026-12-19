"""缓存上下文及协议兼容性的离线回归测试。"""

import json
import unittest

from prompt_cache_test_support import convert_output_to_messages, process_messages_with_output, route_payload


NATIVE_PROTOCOLS = (
    ('messages', 'claude-test', 'messages', 'content'),
    ('gemini', 'gemini-3-flash-test', 'contents', 'parts'),
)


def tool_pair(call_id, name, result, *, hidden=False, arguments='{}'):
    return [
        {
            'type': 'function_call', 'call_id': call_id, 'name': name,
            'arguments': arguments, 'status': 'completed', 'hidden': hidden,
        },
        {
            'type': 'function_call_output', 'call_id': call_id, 'status': 'completed',
            'output': [{'type': 'input_text', 'text': result}],
        },
    ]


class PromptCacheProtocolTests(unittest.TestCase):
    def test_native_cache_prefix_survives_moving_internal_context_into_history(self):
        first_user = {'role': 'user', 'content': 'first question'}
        first_output = tool_pair('old', 'recall_memories', 'memory context', hidden=True)
        history_tools = {}
        history = process_messages_with_output(
            [first_user, {'role': 'assistant', 'output': [*first_output, {
                'type': 'message', 'content': [{'type': 'output_text', 'text': 'first answer'}],
            }]}],
            context_tools=history_tools,
        )
        self.assertEqual(history_tools, {'old': 'recall_memories'})
        second_user = {'role': 'user', 'content': 'second question'}
        second_output = tool_pair('new', 'view_skill', 'skill context', hidden=True)
        current_tools = {}
        current_messages = convert_output_to_messages(second_output, raw=True, context_tools=current_tools)
        self.assertEqual(current_tools, {'new': 'view_skill'})
        for protocol, model, messages_key, parts_key in NATIVE_PROTOCOLS:
            with self.subTest(protocol=protocol):
                first = route_payload({
                    'model': model,
                    'messages': [first_user, *convert_output_to_messages(first_output, raw=True)],
                    'metadata': {'initial_output': first_output},
                }, protocol)
                followup = {'model': model, 'messages': [*history, second_user, *current_messages]}
                second = route_payload({
                    **followup, 'metadata': {'context_tools': history_tools, 'initial_output': second_output},
                }, protocol)
                self.assertEqual(first[messages_key], second[messages_key][:len(first[messages_key])])
                self.assertEqual(
                    [part['text'] for part in first[messages_key][0][parts_key]],
                    ['first question', '[Internal context: recall_memories]', 'memory context'],
                )
                self.assertEqual(
                    [part['text'] for part in second[messages_key][-1][parts_key]],
                    ['second question', '[Internal context: view_skill]', 'skill context'],
                )
                self.assertEqual(second, route_payload({
                    **followup, 'metadata': {'context_tools': {**history_tools, **current_tools}},
                }, protocol))
                self.assertEqual(history_tools, {'old': 'recall_memories'})
                self.assertNotIn('cache_control', second)
                self.assertNotIn('prompt_cache_key', second)

    def test_mixed_native_calls_keep_real_tool_pair_and_thinking_signatures(self):
        native_call = {'name': 'search_tools', 'args': {'q': 'test'}, 'id': 'native-lookup'}
        gemini_parts = [
            {'text': 'thought', 'thought': True, 'thoughtSignature': 'gemini-thought-signature'},
            {'functionCall': native_call, 'thoughtSignature': 'gemini-call-signature'},
        ]
        hidden_call, hidden_result = tool_pair('hidden', 'view_skill', 'internal', hidden=True)
        real_call, real_result = tool_pair('real', 'search_tools', '{"hits": 2}', hidden=True, arguments='{"q":"test"}')
        real_call['tool_id'] = 'builtin:search_tools'  # 只对界面隐藏，仍是真实的模型工具。
        output = [
            {'type': 'reasoning', 'reasoning_details': [
                {
                    'type': 'reasoning.text', 'format': 'anthropic-claude-v1',
                    'text': 'thought', 'signature': 'claude-signature',
                },
                {
                    'type': 'reasoning.encrypted', 'format': 'open-webui-gemini-v1', 'model': 'gemini-3-flash-test',
                    'data': json.dumps({'parts': gemini_parts, 'tool_call_ids': ['real']}),
                },
            ]},
            hidden_call, real_call, hidden_result, real_result,
        ]
        context_tools = {}
        messages = convert_output_to_messages(output, raw=True, context_tools=context_tools)
        self.assertEqual(context_tools, {'hidden': 'view_skill'})
        payload = {'messages': messages, 'metadata': {'context_tools': context_tools}}
        anthropic = route_payload({**payload, 'model': 'claude-test'}, 'messages')
        self.assertEqual(anthropic['messages'], [
            {'role': 'assistant', 'content': [
                {'type': 'thinking', 'thinking': 'thought', 'signature': 'claude-signature'},
                {'type': 'tool_use', 'id': 'real', 'name': 'search_tools', 'input': {'q': 'test'}},
            ]},
            {'role': 'user', 'content': [
                {'type': 'tool_result', 'tool_use_id': 'real', 'content': [{'type': 'text', 'text': '{"hits": 2}'}]},
                {'type': 'text', 'text': '[Internal context: view_skill]'},
                {'type': 'text', 'text': 'internal'},
            ]},
        ])
        gemini = route_payload({**payload, 'model': 'gemini-3-flash-test'}, 'gemini')
        self.assertEqual(gemini['contents'], [
            {'role': 'model', 'parts': gemini_parts},
            {'role': 'user', 'parts': [
                {'functionResponse': {'name': 'search_tools', 'response': {'hits': 2}, 'id': 'native-lookup'}},
                {'text': '[Internal context: view_skill]'},
                {'text': 'internal'},
            ]},
        ])

    def test_chat_completions_format_does_not_depend_on_sidecar(self):
        output = tool_pair('hidden', 'recall_memories', 'memory context', hidden=True)
        output[1]['hidden'] = True  # 仅 function_call 可以贡献映射。
        messages = [
            {'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': 'hidden', 'type': 'function', 'function': {'name': 'recall_memories', 'arguments': '{}'}},
            ]},
            {'role': 'tool', 'tool_call_id': 'hidden', 'content': 'memory context'},
        ]
        self.assertEqual(convert_output_to_messages(output), messages)
        context_tools = {}
        self.assertEqual(convert_output_to_messages(output, context_tools=context_tools), messages)
        self.assertEqual(context_tools, {'hidden': 'recall_memories'})
        payload = {'model': 'chat-test', 'messages': messages}
        self.assertEqual(route_payload({**payload, 'metadata': {'context_tools': context_tools}}, 'chat'), payload)

    def test_native_requests_without_metadata_keep_ordinary_tool_format(self):
        messages = convert_output_to_messages(tool_pair('real', 'lookup', '{"hits": 2}'))
        anthropic = route_payload({'model': 'claude-test', 'messages': messages}, 'messages')
        self.assertEqual(anthropic['messages'][0]['content'][0]['type'], 'tool_use')
        self.assertEqual(anthropic['messages'][1]['content'][0]['tool_use_id'], 'real')
        gemini = route_payload({'model': 'gemini-3-flash-test', 'messages': messages}, 'gemini')
        self.assertEqual(gemini['contents'][0]['parts'][0]['functionCall']['name'], 'lookup')
        self.assertEqual(gemini['contents'][1]['parts'][0]['functionResponse']['response'], {'hits': 2})

    def test_responses_keeps_explicit_prompt_cache_parameters_and_reasoning(self):
        reasoning = {'type': 'reasoning', 'id': 'rs_test', 'summary': [], 'encrypted_content': 'reasoning-data'}
        output = [reasoning, *tool_pair('hidden', 'recall_memories', 'memory context', hidden=True)]
        context_tools = {}
        messages = convert_output_to_messages(output, raw=True, context_tools=context_tools)
        merged = route_payload({
            'model': 'gpt-5-test', 'messages': messages, 'metadata': {'context_tools': context_tools},
            'prompt_cache_key': 'explicit-key', 'prompt_cache_retention': '24h',
            'reasoning_effort': 'high', 'include': ['web_search_call.action.sources'],
        }, 'responses')
        self.assertEqual(merged['prompt_cache_key'], 'explicit-key')
        self.assertEqual(merged['prompt_cache_retention'], '24h')
        self.assertEqual(merged['reasoning'], {'effort': 'high', 'summary': 'auto'})
        self.assertEqual(merged['include'], ['web_search_call.action.sources', 'reasoning.encrypted_content'])
        self.assertNotIn('metadata', merged)
        self.assertEqual(merged['input'], [
            reasoning,
            {'type': 'function_call', 'call_id': 'hidden', 'name': 'recall_memories', 'arguments': '{}'},
            {'type': 'function_call_output', 'call_id': 'hidden', 'output': 'memory context'},
        ])
        default = route_payload({'model': 'gpt-5-test', 'messages': messages}, 'responses')
        self.assertNotIn('prompt_cache_key', default)
        self.assertNotIn('prompt_cache_retention', default)

    def test_responses_chat_identity_and_prefix_survive_tool_rounds_and_replay(self):
        base = [{'role': 'system', 'content': '项目说明'}, {'role': 'user', 'content': '检查文件'}]
        meta = {'chat_id': 'chat-original', 'session_id': 'socket-one', 'message_id': 'reply-one'}
        tools = [{'type': 'function', 'function': {'name': name}} for name in ('search', 'read_file')]
        call, result = tool_pair('c1', 'read_file', '图片', arguments='{"path":"a.png"}')
        result['output'].append({'type': 'input_image', 'image_url': 'data:image/png;base64,YQ=='})
        rounds = [
            tool_pair('ctx', 'recall_memories', '上下文', hidden=True),
            [{'type': 'reasoning', 'id': 'rs_1', 'summary': [], 'encrypted_content': 'opaque'}, call, result],
            tool_pair('c2', 'search', '结果'),
        ]
        messages = list(base)
        history = []
        previous = None
        for items in rounds:
            history.extend(items)
            messages.extend(convert_output_to_messages(items, raw=True, flatten_tool_images=True))
            headers = {}
            current = route_payload({
                'model': 'gpt-6.3-astra', 'messages': process_messages_with_output(messages),
                'metadata': meta, 'tools': tools,
            }, 'responses', request_headers=headers)
            if previous:
                self.assertEqual(previous['input'], current['input'][:len(previous['input'])])
                self.assertEqual(previous['tools'], current['tools'])
                self.assertEqual(previous.get('prompt_cache_key'), current.get('prompt_cache_key'))
            previous = current

        replay = route_payload({
            'model': 'gpt-6.3-astra', 'tools': tools[::-1],
            'messages': process_messages_with_output([
                *base, {'role': 'assistant', 'output': history}, {'role': 'user', 'content': '继续'},
            ]),
            'metadata': {**meta, 'session_id': 'socket-two', 'message_id': 'reply-two'},
        }, 'responses')
        self.assertEqual(previous['input'], replay['input'][:-1])
        self.assertEqual(previous['tools'], replay['tools'])
        self.assertIn('prompt_cache_key', previous)
        self.assertEqual(headers['session_id'], previous['prompt_cache_key'])
        self.assertEqual(replay['prompt_cache_key'], previous['prompt_cache_key'])
        self.assertNotIn('chat-original', replay['prompt_cache_key'])
        self.assertNotIn('prompt_cache_retention', replay)

    def test_responses_automatic_identity_is_scoped_to_chat_and_respects_overrides(self):
        meta = {'chat_id': 'chat-one'}
        form = {'model': 'gpt-6.3-astra', 'messages': [{'role': 'user', 'content': 'hi'}], 'metadata': meta}
        key = route_payload(form, 'responses')['prompt_cache_key']
        self.assertNotEqual(key, route_payload(form, 'responses', user_id='other')['prompt_cache_key'])
        other = {**form, 'metadata': {'chat_id': 'chat-two'}}
        self.assertNotEqual(key, route_payload(other, 'responses')['prompt_cache_key'])
        self.assertNotIn('prompt_cache_key', form)
        for protocol, metadata, media in [
            ('chat', meta, False), ('messages', meta, False), ('gemini', meta, False),
            ('responses', {}, False), ('responses', {**meta, 'task': 'context_compaction'}, False),
            ('responses', meta, True),
        ]:
            headers = {}
            routed = route_payload({**form, 'metadata': metadata}, protocol, request_headers=headers, media_inference=media)
            self.assertNotIn('prompt_cache_key', routed)
            self.assertNotIn('session_id', headers)
        headers = {'Session-Id': 'configured'}
        routed = route_payload(form, 'responses', request_headers=headers)
        self.assertEqual(headers, {'Session-Id': 'configured'})
        self.assertNotIn('prompt_cache_key', routed)
        explicit = route_payload({**form, 'prompt_cache_key': 'explicit'}, 'responses', request_headers={})
        self.assertEqual(explicit['prompt_cache_key'], 'explicit')

    def test_tool_definitions_sort_without_moving_native_slots_or_tool_history(self):
        alpha = {'type': 'function', 'function': {'name': 'alpha'}}
        zulu = {'type': 'function', 'function': {'name': 'zulu', 'cache_control': {'type': 'ephemeral'}}}
        search = {'type': 'web_search', 'search_context_size': 'low'}
        native_function = {'type': 'function', 'name': 'native', 'strict': True}
        tools = [zulu, search, alpha, native_function]
        tool_choice = {'type': 'function', 'function': {'name': 'zulu'}}
        first = route_payload({'model': 'chat-test', 'tools': tools, 'tool_choice': tool_choice}, 'chat')
        zulu_call, zulu_result = tool_pair('z', 'zulu', 'zulu result')
        alpha_call, alpha_result = tool_pair('a', 'alpha', 'alpha result')
        messages = convert_output_to_messages([zulu_call, alpha_call, zulu_result, alpha_result])
        followup = route_payload({
            'model': 'chat-test', 'tools': [alpha, search, zulu, native_function],
            'tool_choice': tool_choice, 'messages': messages,
        }, 'chat')
        self.assertEqual(first['tools'], [alpha, search, zulu, native_function])
        self.assertEqual(followup['tools'], first['tools'])
        self.assertEqual(followup['tool_choice'], tool_choice)
        self.assertEqual(followup['messages'], messages)
        self.assertEqual([call['id'] for call in followup['messages'][0]['tool_calls']], ['z', 'a'])
        self.assertEqual([message['tool_call_id'] for message in followup['messages'][1:]], ['z', 'a'])
        self.assertEqual(tools, [zulu, search, alpha, native_function])

        anthropic = route_payload({'model': 'claude-test', 'tools': [zulu, alpha]}, 'messages')
        self.assertEqual([tool['name'] for tool in anthropic['tools']], ['alpha', 'zulu'])
        self.assertEqual(anthropic['tools'][1]['cache_control'], {'type': 'ephemeral'})
        gemini = route_payload({'model': 'gemini-3-flash-test', 'tools': [zulu, alpha]}, 'gemini')
        self.assertEqual(
            [tool['name'] for tool in gemini['tools'][0]['functionDeclarations']], ['alpha', 'zulu'],
        )
