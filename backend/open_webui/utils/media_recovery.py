"""仅在最终请求上替换被拒媒体；历史只保存与连接、模型和原件绑定的摘要。"""

import hashlib
import json
import logging
import re
from copy import deepcopy
from dataclasses import dataclass


log = logging.getLogger(__name__)

# 普通拒收沿用无标记摘要组。音频累计超限要记住整组顺序（含保留项），不能封禁单个片段。
_AUDIO_HINTS = {
    'audio_rejected': '模型连接拒收媒体，具体原因未明确。请检查工作区原件，必要时尝试分段或转换格式。',
    'audio_window': '本次音频总量超限，较早的片段未重发。请结合已有分段记录，缺失时单独回听。',
    'audio_too_large': '该段音频超限。请按时间切成更短的片段，逐段读取并先记录要点，不要只降低码率。',
    'audio_format': '上游拒收该音频的格式或编码。如有工作区原件，可转为 WAV 或 MP3 后重试。',
}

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


def record_source(metadata, url, *, file_id=None, path=None, duration_s=None):
    state = (metadata or {}).get('_media_recovery')
    if state is not None and (path or file_id) and url and url.startswith('data:'):
        digest = _digest(url, url.find(',') + 1)
        if isinstance(duration_s, (int, float)) and duration_s > 0:
            state.setdefault('audio_durations', {})[digest] = duration_s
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
    raw_bytes: int | None
    duration_s: float | None

    def replace(self, protocol, reason=''):
        part = self.parts[self.index]
        hint = _AUDIO_HINTS.get(reason, '模型连接拒收媒体。如有对应的工作区原件，可用工具检查或转换。')
        text = f'[附件 {self.label} 未内联：{hint}]'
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
        offset = data.find(',') + 1 if data.startswith('data:') else 0
        digest = _digest(data, offset)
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
        size = None
        if kind == 'audio' and not mime.endswith('/url'):
            padding = 2 if data.endswith('==') else int(data.endswith('='))
            size = (len(data) - offset) // 4 * 3 - padding
        duration = state.get('audio_durations', {}).get(digest)
        yield Attachment(parts, index, location, kind, key, label, size, duration)


def _select(parts, status, body, protocol):
    if not parts or status not in (400, 413, 415, 422, 'stream'):
        return [], ''
    if status == 'stream':
        # 流已建立，不能把泛化的中转异常或服务端故障当作媒体拒收。
        error = body
        if error.get('type') not in (None, 'error', 'invalid_request_error', 'invalid_request'):
            return [], ''
        if error.get('status') not in (None, 400, 413, 415, 422):
            return [], ''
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
        return [], ''
    if any(word in lower for word in ('context_length', 'context length', 'maximum context', 'too many tokens',
                                      'max_tokens', 'max_completion_tokens', 'invalid api key', 'quota',
                                      'output audio', 'audio.voice', 'response_format', 'tool_choice')):
        return [], ''
    kinds = set(re.findall(r'(?<![a-z])(image|audio|video|pdf)s?(?![a-z])', lower))
    kinds.update(kind for word, kind in (('图片', 'image'), ('音频', 'audio'), ('视频', 'video')) if word in lower)
    if status == 'stream' and not kinds:
        return [], ''
    paths = {(root, int(i), field, int(j)) for root, i, field, j in _PATH.findall(lower)}
    # 有的中转同时标出了触发累计超限的最后一段，它并非单独不合格。
    if protocol == 'responses' and (
        'combined audio input is too large' in lower or (not paths and code.lower() == 'audio_too_large')
    ):
        audio = [part for part in parts if part.kind == 'audio']
        return audio, 'audio_window' if len(audio) > 1 else 'audio_too_large'
    if paths or kinds:
        if paths:
            selected = [part for part in parts if part.path[:4] in paths]
        else:
            selected = [part for part in parts if part.kind in kinds]
        reason = ''
        if protocol == 'responses' and selected and all(part.kind == 'audio' for part in selected):
            if code.lower() == 'audio_too_large':
                reason = 'audio_too_large'
            elif any(term in lower for term in ('supported audio mime', 'unsupported audio', 'invalid_audio_format')):
                reason = 'audio_format'
        return selected, reason
    ambiguous = not param and message.strip().lower().rstrip('.') == 'upstream request failed'
    if status not in (413, 415) and not ambiguous and not any(word in lower for word in (
        'inlinedata', 'inline_data', 'inline data', 'mime', 'unsupported media', 'media type', 'invalid base64',
        'payload size', 'payload too large', 'request too large', 'request entity too large', '媒体格式',
    )):
        return [], ''
    return ([part for part in parts if part.kind != 'image'] or parts), ''


def _replay(parts, groups, protocol):
    present = {part.key for part in parts}
    replaced = set()
    for group in groups:
        reason = group[0] if group[0] in _AUDIO_HINTS else ''
        keys = group[1:] if reason else group
        if not keys or not present.issuperset(keys):
            continue
        if reason:
            # 按原顺序和次数匹配，不能把后来单独重听的同一原件一并移除。
            candidates = (part for part in parts if part.path not in replaced)
            matched = [next((p for p in candidates if p.key == key), None) for key in keys]
            if None in matched:
                continue
            selected = matched[:-1] if reason == 'audio_window' else matched
        else:
            selected = [part for part in parts if part.key in keys]
        for part in selected:
            part.replace(protocol, reason)
            replaced.add(part.path)
    return replaced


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
    if status is None:
        return (candidate if _replay(parts, groups, protocol) else payload), []

    selected, reason = _select(parts, status, error, protocol)
    if not selected:
        return payload, []
    if protocol == 'responses' and not reason and all(part.kind == 'audio' for part in selected):
        reason = 'audio_rejected'
    removed = selected[:-1] if reason == 'audio_window' else selected
    for part in removed:
        part.replace(protocol, reason)
    audio = [part for part in parts if part.kind == 'audio']
    if any(part.kind == 'audio' for part in removed):
        log.warning(
            '媒体拒收 protocol=%s status=%s action=%s audio_count=%d retained=%d raw_bytes=%s duration_s=%s',
            protocol, status, reason or 'media_fallback', len(audio),
            len(audio) - sum(part.kind == 'audio' for part in removed),
            sum(p.raw_bytes for p in audio) if all(p.raw_bytes is not None for p in audio) else 'unknown',
            round(sum(p.duration_s for p in audio), 2) if all(p.duration_s for p in audio) else 'unknown',
        )
    record = [reason, *(part.key for part in selected)] if reason else sorted({part.key for part in selected})
    return candidate, record


def confirm(metadata):
    state = metadata.get('_media_recovery')
    if state and (pending := state.pop('pending', None)):
        if pending[0] in _AUDIO_HINTS:
            log.info('音频恢复已完成 action=%s', pending[0])
        state['confirmed'].append(pending)
        return {'media_fallbacks': state['confirmed'].copy()}
