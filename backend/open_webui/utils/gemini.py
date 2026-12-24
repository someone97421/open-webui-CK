"""网页 Chat Completions 与 Gemini generateContent 之间的转换。"""

import re
import time
from collections.abc import AsyncIterable, AsyncIterator
from copy import deepcopy
from dataclasses import dataclass, field
from uuid import uuid4

from open_webui.utils.anthropic_native import _sse_events
from open_webui.utils.gemini_transport import is_valid_media_base64
from open_webui.utils.json_codec import JSONCodec
from open_webui.utils.upstream_retry import StreamInterruptedError


_REASONING_FORMAT = 'open-webui-gemini-v1'
_BUDGETS = {'minimal': 128, 'low': 1024, 'medium': 4096, 'high': 8192, 'xhigh': 16384, 'max': 32768}
_FILTER_REASONS = {
    'SAFETY',
    'RECITATION',
    'LANGUAGE',
    'BLOCKLIST',
    'PROHIBITED_CONTENT',
    'SPII',
    'IMAGE_SAFETY',
    'IMAGE_PROHIBITED_CONTENT',
    'IMAGE_RECITATION',
}
_MEDIA_FIELDS = {
    'image_url': 'image_url',
    'input_image': 'image_url',
    'audio_url': 'audio_url',
    'input_audio': 'audio_url',
    'video_url': 'video_url',
    'input_video': 'video_url',
    'file': 'file',
    'input_file': 'file_data',
}


def _model_name(model: str) -> str:
    return model.removeprefix('models/')


def _model_family(model: str) -> str:
    return _model_name(model).rsplit('/', 1)[-1].lower()


def _thinking_config(payload: dict, omit_reasoning: bool) -> dict:
    effort = payload.get('reasoning_effort')
    reasoning = payload.get('reasoning')
    if effort is None and isinstance(reasoning, dict):
        effort = reasoning.get('effort')
    if isinstance(effort, str):
        effort = effort.strip().lower()
    if omit_reasoning or effort == 'omit':
        return {}
    model = _model_family(payload.get('model') or '')
    if re.match(r'gemini-(?:1(?:[.-]|$)|2\.0(?:[.-]|$))', model):
        return {}
    disabled = effort in ('off', 'none', 'disabled')
    if not disabled and effort not in (None, '', 'default', 'auto', *_BUDGETS):
        raise ValueError(f'不支持的 Gemini reasoning_effort: {effort!r}')
    config = {'includeThoughts': not disabled}
    if model.startswith('gemini-2.5-'):
        if model.startswith('gemini-2.5-pro'):
            minimum, maximum = 128, 32768
        elif model.startswith('gemini-2.5-flash-lite'):
            minimum, maximum = 512, 24576
        else:
            minimum, maximum = 0, 24576
        if disabled:
            config['thinkingBudget'] = 128 if model.startswith('gemini-2.5-pro') else 0
        elif effort in _BUDGETS:
            config['thinkingBudget'] = min(maximum, max(minimum, _BUDGETS[effort]))
        return config

    extended = model.startswith(('gemini-4-neon', 'gemini-4-hydrogen'))
    supports_minimal = model.startswith((
        'gemini-3-flash', 'gemini-3.1-flash-lite', 'gemini-3.5-flash-lite',
        'gemini-3.6-flash', 'gemini-robotics-er-2',
    ))
    level = effort if effort in _BUDGETS else None
    if level is None and model.startswith('gemini-4-'):
        level = 'high' if extended else 'medium'
    if disabled or level == 'minimal':
        level = 'minimal' if supports_minimal else 'low'
    elif level in ('xhigh', 'max'):
        level = 'xhigh' if extended else 'high'
    elif level == 'medium' and re.match(r'gemini-3-pro(?:-|$)', model):
        level = 'high'
    if model.startswith('gemini-3.1-flash-lite-image') and level in ('low', 'medium'):
        level = 'minimal' if level == 'low' else 'high'
    if level:
        config['thinkingLevel'] = level
    return config


def _content_parts(content) -> list[dict]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{'text': content}] if content else []
    if not isinstance(content, list):
        raise ValueError('Gemini 消息 content 必须是字符串或内容块列表')
    parts = []
    for block in content:
        if isinstance(block, str):
            if block:
                parts.append({'text': block})
            continue
        kind = block['type']
        if kind in ('text', 'input_text', 'output_text'):
            if block.get('text'):
                parts.append({'text': block['text']})
            continue
        if kind not in _MEDIA_FIELDS:
            raise ValueError(f'不支持的 Gemini 消息内容类型: {kind}')
        source = block.get(_MEDIA_FIELDS[kind])
        if isinstance(source, dict):
            source = source.get('url') or source.get('file_data')
        if not isinstance(source, str) or not source.startswith('data:'):
            raise ValueError(f'Gemini {kind} 必须使用 base64 data URL')
        header, separator, data = source[5:].partition(',')
        header_parts = [item.strip() for item in header.split(';')]
        mime = header_parts[0]
        if not separator or len(header_parts) < 2 or header_parts[-1].lower() != 'base64' or '/' not in mime or not data:
            raise ValueError(f'Gemini {kind} 缺少媒体类型或 base64 数据')
        if not is_valid_media_base64(data):
            raise ValueError(f'Gemini {kind} 的 base64 数据无效')
        parts.append({'inlineData': {'mimeType': mime, 'data': data}})
    return parts


def _tool_result(content) -> tuple[dict, list[dict]]:
    if isinstance(content, dict):
        return deepcopy(content), []
    parts = _content_parts(content)
    text = ''.join(part['text'] for part in parts if 'text' in part)
    try:
        value = JSONCodec.loads(text)
    except JSONCodec.JSONDecodeError:
        value = text
    result = value if isinstance(value, dict) else {'result': value}
    return result, [part for part in parts if 'inlineData' in part]


def _tool_args(arguments) -> dict:
    if isinstance(arguments, str):
        arguments = JSONCodec.loads(arguments) if arguments.strip() else {}
    if not isinstance(arguments, dict):
        raise ValueError('Gemini 工具参数必须是 JSON 对象')
    return arguments


def _replay_parts(parts: list[dict]) -> list[dict]:
    result = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        part = {key: value for key, value in part.items() if value is not None}
        media = part.get('inlineData')
        if isinstance(media, dict) and (not media.get('mimeType') or not media.get('data')):
            del part['inlineData']
        if (
            part.keys() <= {'text', 'thought', 'thoughtSignature', 'videoMetadata', 'partMetadata'}
            and part.get('text', '') == ''
        ):
            signature = part.get('thoughtSignature')
            if not signature:
                continue
            # 流末尾常见的独立签名块（text=""）优先合并到前一个同类型非空文本块，避免中转 omitempty 删空 text 触发 400。
            if (
                part.keys() <= {'text', 'thought', 'thoughtSignature'}
                and result
                and isinstance(result[-1].get('text'), str)
                and result[-1]['text'] != ''
                and bool(result[-1].get('thought')) is bool(part.get('thought'))
                and not result[-1].get('thoughtSignature')
            ):
                result[-1] = {**result[-1], 'thoughtSignature': signature}
                continue
            # 无前置可合并文本块时保留显式空 text 作为 Part 回放。
            part['text'] = ''
        result.append(part)
    return result

def _model_parts(message: dict, model: str, context_tools: dict) -> tuple[list[dict], dict[str, dict]]:
    calls = {call['id']: call for call in message.get('tool_calls') or [] if call['id'] not in context_tools}
    details = message.get('reasoning_details')
    if details is None and isinstance(message.get('provider_specific_fields'), dict):
        details = message['provider_specific_fields'].get('reasoning_details')
    details = details or []
    if isinstance(details, dict):
        details = [details]
    native_parts = []
    native_calls = {}
    for detail in details:
        if not isinstance(detail, dict) or detail.get('format') != _REASONING_FORMAT or detail.get('model') != model:
            continue
        block = JSONCodec.loads(detail['data'])
        block_parts = _replay_parts(block['parts'])
        block_calls = [part['functionCall'] for part in block_parts if 'functionCall' in part]
        if len(block_calls) != len(block['tool_call_ids']):
            continue
        native_calls.update(zip(block['tool_call_ids'], block_calls))
        native_parts.extend(block_parts)

    def _calls_match(call_items, native_items) -> bool:
        return all(
            native['name'] == call['function']['name']
            and (native.get('args') or {}) == _tool_args(call['function'].get('arguments', '{}'))
            for call, native in zip(call_items, native_items)
        )

    if native_parts:
        if native_calls.keys() == calls.keys() and _calls_match(
            calls.values(), [native_calls[call_id] for call_id in calls]
        ):
            return native_parts, native_calls
        if len(native_calls) == len(calls) and _calls_match(calls.values(), native_calls.values()):
            return native_parts, dict(zip(calls.keys(), native_calls.values()))

    parts = _content_parts(message.get('content'))
    converted = {}
    family = _model_family(model)
    for call_id, call in calls.items():
        if call.get('type', 'function') != 'function':
            raise ValueError('Gemini 仅支持 function 工具调用')
        function = call['function']
        body = {'name': function['name'], 'args': deepcopy(_tool_args(function.get('arguments', '{}')))}
        part = {'functionCall': body}
        if not converted and re.match(r'gemini-(?:[3-9]|\d{2,})(?:\.|-|$)', family):
            # 原生协议为导入的无签名工具历史提供此标记。
            part['thoughtSignature'] = 'skip_thought_signature_validator'
        converted[call_id] = body
        parts.append(part)
    return parts, converted


def _tool_config(choice) -> dict:
    if isinstance(choice, str):
        modes = {'auto': 'AUTO', 'none': 'NONE', 'required': 'ANY'}
        if choice in modes:
            return {'mode': modes[choice]}
    elif isinstance(choice, dict) and choice.get('type') == 'function':
        name = choice.get('function', {}).get('name')
        if name:
            return {'mode': 'ANY', 'allowedFunctionNames': [name]}
    raise ValueError('不支持的 Gemini tool_choice')


def convert_chat_completions_to_gemini(
    payload: dict, *, omit_reasoning: bool = False, context_tools: dict[str, str] | None = None
) -> dict:
    """接收含模型和 OpenAI messages 的请求。model 与 stream 由调用方用于选路。"""
    contents = []
    result = {'contents': contents}
    if cached_content := payload.get('cachedContent', payload.get('cached_content')):
        result['cachedContent'] = cached_content
    system = []
    model = _model_name(payload.get('model') or '')
    context_tools = context_tools or {}
    active_calls = {}
    tool_responses = {}
    tool_context = []

    def append_content(role: str, parts: list[dict]):
        if not parts:
            return
        if contents and contents[-1]['role'] == role:
            merged = contents[-1]['parts'] + parts
            if role == 'user':
                merged.sort(key=lambda part: 'functionResponse' not in part)
            contents[-1]['parts'] = merged
        else:
            contents.append({'role': role, 'parts': parts})

    def flush_tools():
        if tool_responses or tool_context:
            # 无原生 ID 的同名并行调用按模型发出顺序匹配。
            ordered = [tool_responses[call_id] for call_id in active_calls if call_id in tool_responses]
            responses = [{'functionResponse': response} for response, _ in ordered]
            media = [part for _, parts in ordered for part in parts]
            append_content('user', [*responses, *media, *tool_context])
            tool_responses.clear()
            tool_context.clear()
    for message in payload.get('messages', []):
        role = message.get('role')
        if role in ('system', 'developer'):
            system.extend(_content_parts(message.get('content')))
            continue
        if role == 'tool':
            call_id = message['tool_call_id']
            if call_id in context_tools:
                tool_context.extend([
                    {'text': f'[Internal context: {context_tools[call_id]}]'},
                    *_content_parts(message.get('content')),
                ])
                continue
            if call_id not in active_calls:
                raise ValueError(f'Gemini 工具结果找不到对应的调用: {call_id}')
            call = active_calls[call_id]
            response, media = _tool_result(message.get('content'))
            function_response = {'name': call['name'], 'response': response}
            if call.get('id'):
                function_response['id'] = call['id']
            tool_responses[call_id] = (function_response, media)
            continue
        flush_tools()
        if role == 'assistant':
            parts, active_calls = _model_parts(message, model, context_tools)
            role = 'model'
        elif role == 'user':
            active_calls = {}
            parts = _content_parts(message.get('content'))
        else:
            raise ValueError(f'不支持的 Gemini 消息角色: {role}')
        append_content(role, parts)
    flush_tools()
    if system:
        if any('text' not in part for part in system):
            raise ValueError('Gemini systemInstruction 仅支持文本')
        result['systemInstruction'] = {'parts': system}

    config = {}
    for key, native in (
        ('temperature', 'temperature'), ('top_p', 'topP'), ('top_k', 'topK'), ('n', 'candidateCount'),
        ('seed', 'seed'), ('presence_penalty', 'presencePenalty'), ('frequency_penalty', 'frequencyPenalty'),
    ):
        if payload.get(key) is not None:
            config[native] = payload[key]
    limit = payload.get('max_completion_tokens')
    if limit is None:
        limit = payload.get('max_tokens')
    if limit is not None:
        config['maxOutputTokens'] = limit
    stop = payload.get('stop')
    if stop:
        config['stopSequences'] = [stop] if isinstance(stop, str) else deepcopy(stop)
    output = payload.get('response_format') or {}
    if output.get('type') in ('json_object', 'json_schema'):
        config['responseMimeType'] = 'application/json'
        if output['type'] == 'json_schema':
            config['responseJsonSchema'] = deepcopy(output['json_schema']['schema'])
    thinking = _thinking_config(payload, omit_reasoning)
    if thinking:
        config['thinkingConfig'] = thinking
    if config:
        result['generationConfig'] = config

    if payload.get('tools'):
        declarations = []
        for tool in payload['tools']:
            if tool.get('type', 'function') != 'function':
                raise ValueError('Gemini 仅支持 function 工具定义')
            function = tool['function']
            declaration = {'name': function['name']}
            if function.get('description') is not None:
                declaration['description'] = function['description']
            if function.get('parameters'):
                declaration['parametersJsonSchema'] = deepcopy(function['parameters'])
            declarations.append(declaration)
        result['tools'] = [{'functionDeclarations': declarations}]
        if payload.get('tool_choice') is not None:
            result['toolConfig'] = {'functionCallingConfig': _tool_config(payload['tool_choice'])}
    return result


def _usage(usage: dict) -> dict:
    prompt = (usage.get('promptTokenCount') or 0) + (usage.get('toolUsePromptTokenCount') or 0)
    thoughts = usage.get('thoughtsTokenCount') or 0
    completion = (usage.get('candidatesTokenCount') or 0) + thoughts
    return {
        'prompt_tokens': prompt,
        'completion_tokens': completion,
        'total_tokens': usage.get('totalTokenCount', prompt + completion),
        'prompt_tokens_details': {'cached_tokens': usage.get('cachedContentTokenCount') or 0},
        'completion_tokens_details': {'reasoning_tokens': thoughts},
    }


def _finish_reason(reason: str, has_tools: bool) -> str:
    if reason == 'STOP':
        return 'tool_calls' if has_tools else 'stop'
    if reason == 'MAX_TOKENS':
        return 'length'
    if reason in _FILTER_REASONS:
        return 'content_filter'
    return 'failed'


def _error(response: dict) -> dict | None:
    if response.get('error') is not None:
        error = response['error']
        return error if isinstance(error, dict) else {'message': str(error)}
    feedback = response.get('promptFeedback') or {}
    reason = feedback.get('blockReason')
    if reason and reason != 'BLOCK_REASON_UNSPECIFIED':
        return {'code': reason, 'message': feedback.get('blockReasonMessage') or f'Gemini 拒绝了请求: {reason}'}
    # 中转也可能直接返回错误对象而不是 {"error": ...}。
    if 'candidates' not in response and response.get('message') and ('code' in response or 'status' in response):
        return response
    return None


@dataclass
class _Candidate:
    parts: list[dict] = field(default_factory=list)
    calls: list[dict] = field(default_factory=list)
    reason: str | None = None

    def _append_part(self, part: dict) -> None:
        if (
            self.parts
            and isinstance(part.get('text'), str)
            and set(part) in ({'text'}, {'thought', 'text'})
            and set(self.parts[-1]) == set(part)
            and self.parts[-1].get('thought') is part.get('thought')
            and isinstance(self.parts[-1].get('text'), str)
        ):
            self.parts[-1] = {**self.parts[-1], 'text': self.parts[-1]['text'] + part['text']}
        elif (
            self.parts
            and part.keys() <= {'text', 'thought', 'thoughtSignature'}
            and part.get('text', '') == ''
            and part.get('thoughtSignature')
            and isinstance(self.parts[-1].get('text'), str)
            and self.parts[-1]['text'] != ''
            and bool(self.parts[-1].get('thought')) is bool(part.get('thought'))
            and not self.parts[-1].get('thoughtSignature')
        ):
            self.parts[-1] = {**self.parts[-1], 'thoughtSignature': part['thoughtSignature']}
        else:
            self.parts.append(part)
    def read(self, candidate: dict) -> dict:
        text = []
        thoughts = []
        images = []
        if candidate.get('finishReason') not in (None, '', 'FINISH_REASON_UNSPECIFIED'):
            self.reason = candidate['finishReason']
        for part in _replay_parts((candidate.get('content') or {}).get('parts') or []):
            self._append_part(part)
            if 'text' in part and part.get('thought'):
                if isinstance(part['text'], str) and part['text']:
                    thoughts.append(part['text'])
            elif 'text' in part:
                if isinstance(part.get('text'), str) and part['text']:
                    text.append(part['text'])
            elif isinstance(part.get('functionCall'), dict):
                call = part['functionCall']
                if call.get('partialArgs') or call.get('willContinue'):
                    raise ValueError('Gemini 适配器要求单个 functionCall 提供完整参数')
                self.calls.append({
                    'id': call.get('id') or f'call_{uuid4().hex}',
                    'type': 'function',
                    'function': {'name': call['name'], 'arguments': JSONCodec.dumps(call.get('args') or {})},
                })
            elif not part.get('thought') and isinstance(part.get('inlineData'), dict):
                media = part['inlineData']
                mime = media.get('mimeType')
                data = media.get('data')
                if isinstance(mime, str) and mime.startswith('image/') and isinstance(data, str) and data:
                    url = f'data:{mime};base64,{data}'
                    images.append({'type': 'image_url', 'image_url': {'url': url}})
        delta = {}
        if text:
            delta['content'] = ''.join(text)
        if thoughts:
            delta['reasoning_content'] = ''.join(thoughts)
        if images:
            delta['images'] = images
        return delta

    def finish(self, model: str) -> tuple[dict, str]:
        reason = _finish_reason(self.reason or '', bool(self.calls))
        fields = {}
        if reason == 'tool_calls':
            fields['tool_calls'] = self.calls
        if reason in ('stop', 'tool_calls') and (self.calls or any(part.get('thoughtSignature') for part in self.parts)):
            normalized_parts = _replay_parts(self.parts)
            serialized = JSONCodec.dumps({'parts': normalized_parts, 'tool_call_ids': [call['id'] for call in self.calls]})
            if self.calls or not any('inlineData' in part for part in normalized_parts) or len(serialized) <= 2 * 1024 * 1024:
                fields['reasoning_details'] = [{
                    'type': 'reasoning.encrypted',
                    'format': _REASONING_FORMAT,
                    'model': _model_name(model),
                    'data': serialized,
                }]
        return fields, reason


def convert_gemini_to_chat_completion(response: dict, model: str = '') -> dict:
    """接收 Gemini 原生 JSON 和请求模型 ID，返回 Chat Completions JSON 或 error。"""
    if (error := _error(response)) is not None:
        return {'error': error}
    choices = []
    for index, candidate in enumerate(response.get('candidates', [])):
        state = _Candidate()
        fields = state.read(candidate)
        if state.reason is None:
            state.reason = 'STOP'
        final, finish = state.finish(model or response.get('modelVersion', ''))
        message = {'role': 'assistant', 'content': None, **fields, **final}
        choices.append({'index': candidate.get('index', index), 'message': message, 'finish_reason': finish})
    result = {
        'id': response.get('responseId') or f'chatcmpl-{uuid4()}',
        'object': 'chat.completion',
        'created': int(time.time()),
        'model': response.get('modelVersion') or model,
        'choices': choices,
    }
    if 'usageMetadata' in response:
        result['usage'] = _usage(response['usageMetadata'])
    return result


async def _gemini_events(body_iterator):
    try:
        async for event in _sse_events(body_iterator, allow_json_lines=True):
            yield event
    except (JSONCodec.JSONDecodeError, UnicodeDecodeError) as exc:
        raise StreamInterruptedError('Gemini SSE 返回了不完整或无效的数据帧') from exc


async def convert_gemini_stream_to_chat_completions(
    body_iterator: AsyncIterable[str | bytes], model: str = ''
) -> AsyncIterator[str]:
    """接收 alt=sse 响应体的任意分片和请求模型 ID，产出 Chat Completions SSE。"""
    completion_id = None
    response_model = None
    created = int(time.time())
    candidates = {}
    usage = {}

    def chunk(choices: list[dict], **extra) -> str:
        result = {
            'id': completion_id, 'object': 'chat.completion.chunk', 'created': created,
            'model': response_model, 'choices': choices, **extra,
        }
        return f'data: {JSONCodec.dumps(result)}\n\n'

    async for event_name, event in _gemini_events(body_iterator):
        if event == '[DONE]':
            break
        error = _error(event)
        if error is not None or event_name == 'error':
            yield f'data: {JSONCodec.dumps({"error": error if error is not None else event})}\n\n'
            return
        usage.update(event.get('usageMetadata') or {})
        choices = []
        for index, candidate in enumerate(event.get('candidates', [])):
            index = candidate.get('index', index)
            if index not in candidates:
                candidates[index] = _Candidate()
                delta = {'role': 'assistant', 'content': ''}
            else:
                delta = {}
            delta.update(candidates[index].read(candidate))
            if delta:
                choices.append({'index': index, 'delta': delta, 'finish_reason': None})
        if choices:
            completion_id = completion_id or event.get('responseId') or f'chatcmpl-{uuid4()}'
            response_model = response_model or event.get('modelVersion') or model
            yield chunk(choices)

    if not candidates or any(state.reason is None for state in candidates.values()):
        raise StreamInterruptedError('Gemini SSE 在收到完整 finishReason 前中断')
    choices = []
    for index, state in candidates.items():
        delta, finish = state.finish(model or response_model or '')
        if 'tool_calls' in delta:
            delta['tool_calls'] = [{'index': i, **call} for i, call in enumerate(delta['tool_calls'])]
        choices.append({'index': index, 'delta': delta, 'finish_reason': finish})
    yield chunk(choices, **({'usage': _usage(usage)} if usage else {}))
    yield 'data: [DONE]\n\n'
