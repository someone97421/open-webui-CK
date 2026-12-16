"""仅在最终请求上替换被拒媒体；历史只保存与连接、模型和原件绑定的摘要。"""

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import dataclass


NATIVE_SUFFIX = ' 的原始媒体内容，可直接原生理解，无需调用 view_file 读取文本]'
_PATH = re.compile(r'\b(messages|contents|input)[.\[]([0-9]{1,9})\]?\.(content|parts|output)[.\[]([0-9]{1,9})\]?')


def history(messages: list, answer_id=None) -> dict:
    state = {'known': [], 'sources': {}, 'confirmed': []}
    for message in messages:
        if message.get('role') != 'assistant':
            continue
        records = (message.get('meta') or {}).get('media_fallbacks')
        if isinstance(records, list):
            target = 'confirmed' if answer_id and message.get('id') == answer_id else 'known'
            state[target].extend(
                group for group in records
                if isinstance(group, list) and group and all(isinstance(key, str) for key in group)
            )
    return state


def _digest(value: str, offset: int = 0) -> str:
    # 不为整段大文件再分配一份 bytes。
    digest = hashlib.sha256()
    for start in range(offset, len(value), 262144):
        digest.update(value[start:start + 262144].encode())
    return digest.hexdigest()


def record_source(metadata, url, *, file_id=None, path=None):
    state = (metadata or {}).get('_media_recovery')
    if state is not None and (path or file_id) and url and url.startswith('data:'):
        digest = _digest(url, url.find(',') + 1)
        source = {'id': file_id, 'path': path}
        # 同内容的多个来源在协议转换后不可区分，不把另一份原件的路径交给模型。
        if state['sources'].setdefault(digest, source) != source:
            state['sources'][digest] = {}


def _media(part):
    inline = part.get('inlineData')
    if isinstance(inline, dict):
        return inline.get('mimeType'), inline.get('data')
    kind = part.get('type')
    if kind == 'image':
        source = part.get('source') or {}
        return source.get('media_type', 'image/url'), source.get('data') or source.get('url')
    if kind == 'input_audio' and isinstance(part.get('input_audio'), dict):
        audio = part['input_audio']
        return 'audio/' + str(audio.get('format')), audio.get('data')
    if kind in ('file', 'input_file'):
        url = (part.get('file') or part).get('file_data')
    elif kind in ('audio_url', 'input_audio', 'video_url', 'input_video', 'image_url', 'input_image'):
        field = kind.removeprefix('input_').removesuffix('_url') + '_url'
        url = part.get(field)
        if isinstance(url, dict):
            url = url.get('url')
        if isinstance(url, str) and url.startswith(('http://', 'https://')):
            return field[:-4] + '/url', url
    else:
        return None, None
    if isinstance(url, str) and url.startswith('data:') and ',' in url:
        return url[5:url.index(',')].split(';')[0], url
    return None, None


@dataclass
class Attachment:
    parts: list
    index: int
    path: tuple
    kind: str
    key: str
    label: str

    def replace(self, protocol):
        part = self.parts[self.index]
        text = f'[附件 {self.label} 未内联：模型连接拒收媒体。如有对应的工作区原件，可用工具检查或转换。]'
        replacement = {'text': text}
        if protocol != 'gemini':
            replacement['type'] = 'input_text' if protocol == 'responses' else 'text'
        if 'cache_control' in part:
            replacement['cache_control'] = part['cache_control']
        self.parts[self.index] = replacement
        # 文件内联时在前一块标注了“可直接理解”，降级后不能继续这样提示。
        if self.index:
            previous = self.parts[self.index - 1]
            marker = previous.get('text') if isinstance(previous, dict) else None
            if isinstance(marker, str) and marker.startswith('[以下为附件 ') and marker.endswith(NATIVE_SUFFIX):
                self.parts[self.index - 1] = {**previous, 'text': marker[:-len(NATIVE_SUFFIX)] + ']'}


def _media_parts(payload, protocol):
    root = {'gemini': 'contents', 'responses': 'input'}.get(protocol, 'messages')

    def visit(parts, path):
        if not isinstance(parts, list):
            return
        for index, part in enumerate(parts):
            if not isinstance(part, dict):
                continue
            location = (*path, index)
            if protocol == 'messages' and part.get('type') == 'tool_result':
                yield from visit(part.get('content'), (*location, 'content'))
                continue
            mime, data = _media(part)
            if not isinstance(mime, str) or not isinstance(data, str) or not data:
                continue
            kind = 'pdf' if mime == 'application/pdf' else mime.partition('/')[0]
            if kind not in ('image', 'audio', 'video', 'pdf'):
                continue
            yield parts, index, location, kind, mime, data

    for index, message in enumerate(payload.get(root) or []):
        if not isinstance(message, dict):
            continue
        if protocol == 'responses' and message.get('type') == 'function_call_output':
            field = 'output'
        elif message.get('role') == 'user':
            field = 'parts' if protocol == 'gemini' else 'content'
        else:
            continue
        yield from visit(message.get(field), (root, index, field))


def has_media(payload, protocol):
    return any(_media_parts(payload, protocol))


def _attachments(payload, protocol, scope, metadata):
    state = metadata.get('_media_recovery') or {}
    mounts = {file.get('id'): file['name'] for file in metadata.get('pyodide_files', []) if file.get('id')}
    for parts, index, location, kind, mime, data in _media_parts(payload, protocol):
        digest = _digest(data, data.find(',') + 1 if data.startswith('data:') else 0)
        source = state.get('sources', {}).get(digest, {})
        file_id, path_name = source.get('id'), source.get('path')
        key = _digest(json.dumps([scope, mime, digest, file_id, path_name]))
        label = mime
        # 交接只更新提示，不改变已拒媒体的历史匹配键。
        path_name = path_name or state.get('project_paths', {}).get(file_id)
        if path_name:
            label += '，工作区路径：' + json.dumps(path_name, ensure_ascii=False)
        elif file_id:
            if 'project_paths' in state:
                label += '，文件库原件尚无已确认的 Terminal 路径'
            elif file_id in mounts:
                label += '，Pyodide 文件：' + json.dumps(mounts[file_id], ensure_ascii=False)
            else:
                label += f'，文件 ID：{file_id}'
        yield Attachment(parts, index, location, kind, key, label)


def _select(parts, status, body):
    if not parts or status not in (400, 413, 415, 422, 'stream'):
        return []
    if status == 'stream':
        # 流已建立，不能把泛化的中转异常或服务端故障当作媒体拒收。
        error = body
        if error.get('type') not in (None, 'error', 'invalid_request_error', 'invalid_request'):
            return []
        if error.get('status') not in (None, 400, 413, 415, 422):
            return []
    else:
        try:
            error = json.loads(body)
        except ValueError:
            error = body
    if isinstance(error, dict):
        error = error.get('error', error)
    if isinstance(error, dict):
        message = str(error.get('message') or error.get('detail') or '')
        param = str(error.get('param') or '')
        code = str(error.get('code') or '')
    else:
        message, param, code = str(error), '', ''
    lower = f'{message} {param} {code}'.lower()
    if param and not param.startswith(('input', 'messages', 'contents', 'image_url', 'video_url', 'audio_url')):
        return []
    if any(word in lower for word in ('context_length', 'context length', 'maximum context', 'too many tokens',
                                      'max_tokens', 'max_completion_tokens', 'invalid api key', 'quota',
                                      'output audio', 'audio.voice', 'response_format', 'tool_choice')):
        return []
    kinds = set(re.findall(r'(?<![a-z])(image|audio|video|pdf)s?(?![a-z])', lower))
    kinds.update(kind for word, kind in (('图片', 'image'), ('音频', 'audio'), ('视频', 'video')) if word in lower)
    if status == 'stream' and not kinds:
        return []
    paths = {(root, int(i), field, int(j)) for root, i, field, j in _PATH.findall(lower)}
    if paths:
        return [part for part in parts if part.path[:4] in paths]
    if kinds:
        return [part for part in parts if part.kind in kinds]
    ambiguous = not param and message.strip().lower().rstrip('.') == 'upstream request failed'
    if status not in (413, 415) and not ambiguous and not any(word in lower for word in (
        'inlinedata', 'inline_data', 'inline data', 'mime', 'unsupported media', 'media type', 'invalid base64',
        'payload size', 'payload too large', 'request too large', 'request entity too large', '媒体格式',
    )):
        return []
    return [part for part in parts if part.kind != 'image'] or parts


def prepare(payload, protocol, scope, metadata, *, status=None, error=''):
    """首发只应用已确认记录。错误时操作请求副本，不改写共享历史和工具输出。"""
    state = metadata.get('_media_recovery') or {}
    groups = [*state.get('known', []), *state.get('confirmed', [])]
    if state.get('pending') and not metadata.get('task'):
        groups.append(state['pending'])
    if status is None and not groups:
        return payload, []
    candidate = deepcopy(payload)
    parts = list(_attachments(candidate, protocol, scope, metadata))
    if status is not None:
        selected = _select(parts, status, error)
    else:
        # 没有精确定位的多附件拒绝只能证明这一组有问题，不能单独封禁其中任何一个。
        present = {part.key for part in parts}
        skip = {key for group in groups if present.issuperset(group) for key in group}
        selected = [part for part in parts if part.key in skip]
    for part in selected:
        part.replace(protocol)
    return (candidate, sorted({part.key for part in selected})) if selected else (payload, [])


def confirm(metadata):
    state = metadata.get('_media_recovery')
    if state and (pending := state.pop('pending', None)):
        state['confirmed'].append(pending)
        return {'media_fallbacks': state['confirmed'].copy()}
