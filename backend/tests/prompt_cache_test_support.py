"""离线加载实际转换函数与路由预处理；不导入依赖服务配置的应用模块。"""

import ast
import json
import math
import runpy
import re
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, urlparse, urlsplit
from uuid import NAMESPACE_URL, uuid5


SOURCE = Path(__file__).resolve().parents[1] / 'open_webui'
media_recovery = SimpleNamespace(**runpy.run_path(str(SOURCE / 'utils/media_recovery.py')))


def _parse(path):
    return ast.parse(path.read_text(encoding='utf-8'), filename=str(path))


def _compile(path, nodes):
    return compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec')


def _node_name(node):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        target = node.targets[0] if isinstance(node, ast.Assign) else node.target
        if isinstance(target, ast.Name):
            return target.id
    return None


def _load(relative_path, names, **dependencies):
    path = SOURCE / relative_path
    names = names.split()
    nodes = {name: node for node in _parse(path).body if (name := _node_name(node)) in names}
    namespace = {'JSONCodec': json, 'deepcopy': deepcopy, 're': re, **dependencies}
    exec(_compile(path, [nodes[name] for name in names]), namespace)
    return SimpleNamespace(**{name: namespace[name] for name in names})


tool_calling = _load(
    'utils/tool_calling.py',
    'parse_arguments _check_json_value _coerce_scalar _coerce _normalize_parsed_arguments '
    'record_tool_call_params prepare_tool_call_params prepare_tool_call',
    ast=ast, json=json, math=math,
)
misc = _load(
    'utils/misc.py',
    'FILE_CONTEXT_RE is_user_text_part get_content_from_message get_output_text get_paired_tool_call_ids reconcile_tool_pairs '
    'get_reasoning_details get_replayable_responses_reasoning get_provider_function merge_tool_call_batches '
    'convert_output_to_messages',
    prepare_tool_call=tool_calling.prepare_tool_call,
)
convert_output_to_messages = misc.convert_output_to_messages
process_messages_with_output = _load(
    'utils/middleware.py', 'process_messages_with_output', convert_output_to_messages=convert_output_to_messages,
).process_messages_with_output

gemini_transport = _load(
    'utils/gemini_transport.py', '_MEDIA_BASE64 is_valid_media_base64 models_url gemini_headers', urlsplit=urlsplit,
)
anthropic = _load(
    'utils/anthropic_native.py',
    '_REASONING_FORMAT _cache_control _image_source _content_blocks _reasoning_blocks _tool_input '
    '_convert_tool_choice convert_chat_completions_to_anthropic',
)
gemini = _load(
    'utils/gemini.py',
    '_REASONING_FORMAT _BUDGETS _MEDIA_FIELDS _model_name _model_family _thinking_config _content_parts '
    '_tool_result _tool_args _replay_parts _model_parts _tool_config convert_chat_completions_to_gemini',
    is_valid_media_base64=gemini_transport.is_valid_media_base64,
)
headers = _load(
    'utils/anthropic.py', 'ANTHROPIC_VERSION is_anthropic_url uses_anthropic_messages prepare_anthropic_headers',
    urlparse=urlsplit,
)
provider = _load('utils/payload.py', 'omit_reasoning_params sort_function_tool_definitions')
omit_reasoning_params = provider.omit_reasoning_params
responses = _load(
    'routers/openai.py',
    'is_openai_new_model RESPONSES_ALLOWED_FIELDS _normalize_stored_item openai_media_part convert_to_responses_payload',
    **vars(misc), omit_reasoning_params=omit_reasoning_params,
)


def _compile_route_preprocessing():
    path = SOURCE / 'routers/openai.py'
    route = next(node for node in _parse(path).body if _node_name(node) == 'generate_chat_completion_with_lookup')
    names = [_node_name(node) for node in route.body]
    # 保留真实的 metadata 剥离、签名过滤与协议选路，停在序列化和 HTTP 发送之前。
    setup = route.body[names.index('payload'):names.index('metadata') + 1]
    preprocessing = route.body[names.index('excluded_formats'):names.index('protocol')]
    return _compile(path, setup + preprocessing)


_ROUTE_PREPROCESSING = _compile_route_preprocessing()


def route_payload(form_data, api_type, *, user_id='test-user', request_headers=None, media_inference=False):
    namespace = {
        'form_data': form_data,
        'api_config': {'api_type': api_type},
        'url': 'https://relay.example.invalid/v1',
        'headers': request_headers if request_headers is not None else {},
        'user': SimpleNamespace(id=user_id),
        'media_inference': media_inference,
        'NAMESPACE_URL': NAMESPACE_URL,
        'uuid5': uuid5,
        'key': '',
        'is_messages': api_type == 'messages',
        'is_gemini': api_type == 'gemini',
        'is_responses': api_type == 'responses',
        'omit_reasoning_params': omit_reasoning_params,
        'sort_function_tool_definitions': provider.sort_function_tool_definitions,
        'convert_chat_completions_to_anthropic': anthropic.convert_chat_completions_to_anthropic,
        'convert_chat_completions_to_gemini': gemini.convert_chat_completions_to_gemini,
        'convert_to_responses_payload': responses.convert_to_responses_payload,
        'openai_media_part': responses.openai_media_part,
        'prepare_anthropic_headers': headers.prepare_anthropic_headers,
        'gemini_transport': gemini_transport,
        'quote': quote,
        'urlparse': urlparse,
    }
    exec(_ROUTE_PREPROCESSING, namespace)
    return namespace['payload']
