"""网页聊天的音视频增强。原件沿用附件授权链，理解结果随回答分支保存。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from contextlib import aclosing

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from open_webui.models.chats import Chats
from open_webui.models.config import Config
from open_webui.utils.chat_id import is_saved_chat_id
from open_webui.utils.files import (
    _gemini_media_mime, inline_native_attachments, model_media_protocol, model_native_media_capabilities,
)
from open_webui.utils.misc import get_content_from_message, get_output_text

DEFAULT_AUDIO_PROMPT = '''你是音频理解助手。将有意义的听觉信息忠实、充分地传递给无法直接听取音频的智能体，使其尽可能获得亲自听过这段音频后所能获得的信息。
完整保留可辨识的讲话原文，包括具体要求、自我纠正及重要口语表达。不要以概括代替原话，不擅自改写用户意图。
传达有意义的语气、情绪、强调、停顿和非语言表达。注意音乐、环境声、声音事件及其变化，尤其关注可能与用户任务相关的细节。没有人声也应描述音频内容。
按实际内容决定详略，必要时使用时间标记，保留声音的先后、重叠和关联。信息完整优先，不套用固定模板。
近期对话及当前文字仅供理解指代、术语和语境。以实际音频为准，区分直接听到的内容和推测，标明听不清或无法确定之处，不根据上下文补造信息。
只传递音频信息，不代替主智能体回答问题或执行任务。'''
DEFAULT_VIDEO_PROMPT = '你是视频理解助手。按时间顺序描述实际可见的场景、人物、动作、屏幕文字和关键变化，必要时标注时间。若有音轨，保留可辨识的讲话原文、语气、音乐和环境声，说明它们与画面的关系。区分观察与推测，标明看不清或听不清的部分，不用上下文补造。近期对话和当前文字只供理解指代，不代替主智能体回答或执行任务。'


class MediaEnhancementConfig(BaseModel):
    enabled: bool = False
    model: str = ''
    effort: str = 'omit'
    contextTurns: int = Field(default=2, ge=0)
    prompt: str

    @field_validator('prompt')
    @classmethod
    def default_if_empty(cls, value):
        return value.strip() or cls.model_fields['prompt'].default


class AudioEnhancementConfig(MediaEnhancementConfig):
    prompt: str = DEFAULT_AUDIO_PROMPT


class VideoEnhancementConfig(MediaEnhancementConfig):
    prompt: str = DEFAULT_VIDEO_PROMPT


async def get_media_config(kind):
    schema = AudioEnhancementConfig if kind == 'audio' else VideoEnhancementConfig
    return schema.model_validate(await Config.get(f'chat.{kind}_enhancement', {}))


def resolve_media_model(request, model_id, kind):
    model = request.app.state.MODELS.get(model_id)
    protocol = model_media_protocol(request, model)
    if not protocol or not model_native_media_capabilities(model, protocol)[kind]:
        label = '音频' if kind == 'audio' else '视频'
        raise HTTPException(400, f'{label}增强模型不可用，请管理员选择已启用原生{label}的模型。')
    return model, protocol


def media_kind(file):
    if isinstance(file, dict) and file.get('type', 'file') in ('file', 'doc', 'filesystem'):
        return _gemini_media_mime(file.get('content_type'), file.get('name') or '').partition('/')[0]


def _hash(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _clip(mid, file, kind):
    source = (file.get('path') or file.get('id')) if file.get('type') == 'filesystem' else file.get('id') or file.get('url')
    key = file.get('itemId') or source
    if not mid or not isinstance(key, str) or not source or key.startswith('data:'):
        return None
    clip_id = f'{kind}_' + _hash(mid, key, source, file.get('size'))[:24]
    return {f'{kind}_id': clip_id, 'user_message_id': mid, 'file_key': key}


def _plain_text(message):
    if message.get('role') == 'assistant':
        if message.get('output'):
            return get_output_text(message['output'])
        # 旧聊天没有结构化 output，去掉折叠的工具和思考过程。
        return re.sub(r'<(details|think|thinking)\b[^>]*>.*?</\1>', '', get_content_from_message(message) or '', flags=re.S).strip()
    return get_content_from_message(message) or ''


def media_history(messages, current_id, turns, records, kind):
    if not turns:
        return []
    history = []
    for message in messages:
        role = message.get('role')
        if role == 'user' and message.get('id') == current_id:
            break
        if role not in ('user', 'assistant') or message.get('error') or message.get('tool_calls'):
            continue
        text = _plain_text(message)
        if role == 'user':
            for file in message.get('files') or []:
                if media_kind(file) == kind and (clip := _clip(message.get('id'), file, kind)):
                    if record := records.get(clip[f'{kind}_id']):
                        text += '\n' + record['text']
            history.append([])
        if history and text.strip():
            history[-1].append({'role': role, 'content': text.strip()})
    return [entry for turn in history[-turns:] for entry in turn]


async def _infer(request, user, config, part, prompt, text='', history=()):
    from open_webui.routers.openai import generate_chat_completion

    # 隔离主请求的模型别名、系统提示词和续聊参数。仍以当前用户走原生连接与权限检查。
    child = Request({**request.scope, 'state': {**request.scope.get('state', {}), 'model_id': config.model,
                     'media_inference': True, 'bypass_system_prompt': True, 'bypass_filter': False}})
    label = '音频' if part['type'] == 'audio_url' else '视频'
    content = ([{'type': 'text', 'text': text}] if text else []) + [part]
    body = {'model': config.model, 'stream': False, 'messages': [
        {'role': 'system', 'content': prompt}, *history, {'role': 'user', 'content': content},
    ]}
    if config.effort:
        body['reasoning_effort'] = config.effort
    result = await generate_chat_completion(child, body, user)
    if hasattr(result, 'body_iterator'):
        # 部分连接即使指定非流式也返回 SSE，仅采集最终正文，不读取思考内容。
        pieces = []
        completed = False
        async with aclosing(result.body_iterator) as stream:
            async for raw in stream:
                line = raw.decode() if isinstance(raw, bytes) else raw
                if not line.startswith('data:'):
                    continue
                data = line[5:].strip()
                if data == '[DONE]':
                    completed = True
                    break
                event = json.loads(data)
                kind = event.get('type')
                if event.get('error') or kind in ('error', 'response.failed', 'response.incomplete', 'response.cancelled'):
                    raise ValueError(f'{label}增强模型未能完成理解，请检查模型及{label}格式。')
                if kind == 'response.output_text.delta':
                    pieces.append(event['delta'])
                elif kind == 'response.completed':
                    if event['response'].get('error') or event['response'].get('status') in ('failed', 'cancelled', 'incomplete'):
                        raise ValueError(f'{label}理解结果不完整。')
                    completed = True
                    if not pieces:
                        pieces.append(get_output_text(event['response'].get('output')))
                elif event.get('choices'):
                    choice = event['choices'][0]
                    if choice.get('finish_reason') in ('length', 'content_filter', 'error'):
                        raise ValueError(f'{label}理解结果不完整。')
                    completed |= choice.get('finish_reason') == 'stop'
                    pieces.append(choice.get('delta', {}).get('content') or '')
        if not completed:
            raise ValueError(f'{label}增强连接中断。')
        answer = ''.join(pieces)
    elif isinstance(result, dict) and result.get('choices') and not result.get('error'):
        if result['choices'][0].get('finish_reason') in ('length', 'content_filter', 'error'):
            raise ValueError(f'{label}理解结果不完整。')
        answer = get_content_from_message(result['choices'][0].get('message') or {}) or ''
    else:
        status = getattr(result, 'status_code', None)
        detail = f'（HTTP {status}）' if status else ''
        raise ValueError(f'{label}增强请求失败{detail}，请检查增强模型、访问权限和{label}格式。')
    if not answer.strip():
        raise ValueError(f'{label}增强模型未返回理解内容。')
    return answer.strip()


# 并行回答、失败重发只短暂复用成功的文字，不缓存媒体原件。
_inflight = {}
_recent = {}


async def _once(key, generate):
    loop = asyncio.get_running_loop()
    if key in _recent:
        return _recent[key]
    if key in _inflight:
        return await asyncio.shield(_inflight[key])
    task = _inflight[key] = asyncio.create_task(generate())
    try:
        result = await task
        _recent[key] = result
        loop.call_later(300, _recent.pop, key, None)
        return result
    finally:
        _inflight.pop(key, None)


class BranchMedia:
    """只持有当前分支的附件引用；工具参数不能作为文件路径。"""

    def __init__(self, request, user, metadata, configs, messages, emit):
        self.request, self.user, self.metadata, self.configs, self.emit = request, user, metadata, configs, emit
        self.clips = {}
        self.records = {}
        self.current = {kind: [] for kind in configs}
        self.sources = {}
        for message in messages:
            if message.get('role') == 'assistant':
                for kind in configs:
                    for record in (message.get('meta') or {}).get(f'{kind}_understanding') or []:
                        if not isinstance(record, dict) or not isinstance(record.get('text'), str):
                            continue
                        clip_id = record.get(f'{kind}_id')
                        if isinstance(clip_id, str) and clip_id.startswith(f'{kind}_'):
                            self.records[clip_id] = record
                            if message.get('id') == metadata['message_id']:
                                self.current[kind].append(record)
                self.index_inputs(message)
            elif message.get('role') == 'user' and message.get('files'):
                self.sources[id(message['files'])] = (message.get('id'), _plain_text(message))
        self.history = {
            kind: media_history(messages, metadata['user_message_id'], config.contextTurns, self.records, kind)
            for kind, config in configs.items()
        }

    def index_inputs(self, message):
        for item in message.get('output') or []:
            if item.get('type') == 'open_webui:user_input' and item.get('files'):
                self.sources[id(item['files'])] = (item['id'], item.get('text', ''))

    def handles(self, file):
        return media_kind(file) in self.configs

    async def read(self, kind, file):
        model, protocol = resolve_media_model(self.request, self.configs[kind].model, kind)
        message = {'role': 'user', 'content': []}
        await inline_native_attachments(
            [message], self.user, {id(message): [file]}, model=model, protocol=protocol,
            request=self.request, metadata={**self.metadata, '_media_recovery': None},
        )
        for part in message['content']:
            if part.get('type') == f'{kind}_url':
                return part
        reason = get_content_from_message(message) or '原件不可读取或超出增强模型限制'
        label = '音频' if kind == 'audio' else '视频'
        raise ValueError(f'{label}增强失败：{reason}')

    async def describe(self, kind, file, text):
        part = await self.read(kind, file)
        config, history = self.configs[kind], self.history[kind]
        url = part[f'{kind}_url']['url']
        key = _hash(self.user.id, self.metadata['chat_id'], kind, config.model_dump(), text, history,
                    hashlib.sha256(url.encode()).hexdigest())
        return await _once(key, lambda: _infer(self.request, self.user, config, part, config.prompt, text, history))

    async def save(self):
        meta = {f'{kind}_understanding': records.copy() for kind, records in self.current.items() if records}
        if is_saved_chat_id(self.metadata['chat_id']):
            await Chats.upsert_message_to_chat_by_id_and_message_id(
                self.metadata['chat_id'], self.metadata['message_id'], {'meta': meta}, touch=False,
            )
        if self.emit:
            await self.emit({'type': 'chat:completion', 'data': {'meta': meta}})

    def label(self, kind, clip_id):
        name = self.clips[clip_id].get('name') or clip_id
        title = '音频' if kind == 'audio' else '视频'
        label = f'[{title}附件 {name}，{kind}_id={clip_id}]'
        if record := self.records.get(clip_id):
            label += '\n' + record['text']
        return label

    async def prepare(self, mid, files, text, *, current):
        clips = {}
        for file in files:
            kind = media_kind(file)
            if kind in self.configs and (clip := _clip(mid, file, kind)):
                clip_id = clip[f'{kind}_id']
                clips[clip_id] = (kind, clip)
                self.clips[clip_id] = file
        missing = [key for key in clips if current and key not in self.records]
        if missing:
            async def status(done):
                if self.emit:
                    for kind in dict.fromkeys(clips[key][0] for key in missing):
                        title = '音频' if kind == 'audio' else '视频'
                        await self.emit({'type': 'status', 'data': {'action': f'{kind}_understanding', 'done': done,
                                         'description': f'正在理解{title}…' if not done else f'{title}处理结束'}})
            await status(False)
            try:
                results = await asyncio.gather(*(
                    self.describe(clips[key][0], self.clips[key], text) for key in missing
                ), return_exceptions=True)
                for result in results:
                    if isinstance(result, BaseException):
                        raise result
                for key, result in zip(missing, results):
                    self.records[key] = {**clips[key][1], 'text': result}
            finally:
                await status(True)
        if current:
            # 引导重生成复用旧回答的理解时，新分支仍要独立保存快照。
            changed = False
            for key, (kind, _) in clips.items():
                if self.records[key] not in self.current[kind]:
                    self.current[kind].append(self.records[key])
                    changed = True
            if changed:
                await self.save()
        return '\n\n'.join(self.label(kind, key) for key, (kind, _) in clips.items())

    async def apply(self, messages, refs, *, resumed=None):
        if resumed is not None:
            self.index_inputs(resumed)
        for message in messages:
            files = refs.get(id(message))
            if not files or id(files) not in self.sources:
                continue
            mid, text = self.sources[id(files)]
            label = await self.prepare(mid, files, text, current=mid == self.metadata['user_message_id'])
            if label:
                content = message.get('content') or ''
                message['content'] = ([*content, {'type': 'text', 'text': label}] if isinstance(content, list)
                                      else f'{content}\n\n{label}'.strip())
                refs[id(message)] = [file for file in files if not self.handles(file)]
        self.sources.clear()

    def tool_file(self, part, index):
        if not isinstance(part, dict) or part.get('type') not in ('input_audio', 'input_video'):
            return None
        kind = part['type'][6:]
        url = part.get(f'{kind}_url')
        if isinstance(url, dict):
            url = url.get('url')
        if kind not in self.configs or not isinstance(url, str) or not url:
            return None
        # 类型标记仅用于分派；实际 MIME 和权限由原件读取链重新确认，不采纳工具参数中的路径。
        return {'type': 'file', 'itemId': f'tool:{index}', 'url': url, 'name': part.get('name') or kind,
                'content_type': f'{kind}/unknown'}

    async def prepare_tool(self, call_id, parts):
        files = [file for i, part in enumerate(parts) if (file := self.tool_file(part, i))]
        if not files:
            return
        try:
            await self.prepare(f'tool:{call_id}', files, '', current=True)
        except (HTTPException, ValueError) as exc:
            # 工具已执行，不能因增强失败再执行一次或丢掉原始结果。
            parts.append({'type': 'input_text', 'text': f'\n[工具媒体理解失败：{getattr(exc, "detail", str(exc))}]'})

    def tool_label(self, call_id, part, index):
        if file := self.tool_file(part, index):
            kind = media_kind(file)
            clip = _clip(f'tool:{call_id}', file, kind)
            clip_id = clip[f'{kind}_id']
            self.clips[clip_id] = file
            return self.label(kind, clip_id)

    async def revisit(self, kind, clip_id, prompt):
        if clip_id not in self.clips or not clip_id.startswith(f'{kind}_'):
            return {'error': '当前分支找不到该媒体附件。'}
        if not prompt.strip():
            return {'error': '请提供本次分析任务。'}
        part = await self.read(kind, self.clips[clip_id])
        return await _infer(self.request, self.user, self.configs[kind], part, prompt)

    async def understand_audio(self, audio_id: str, prompt: str):
        return await self.revisit('audio', audio_id, prompt)

    async def understand_video(self, video_id: str, prompt: str):
        return await self.revisit('video', video_id, prompt)

    def tool(self, kind):
        name, field = f'understand_{kind}', f'{kind}_id'
        title, action = ('音频', '重新聆听原声') if kind == 'audio' else ('视频', '回看原视频及其音轨')
        return {
            'type': 'builtin', 'tool_id': f'builtin:{name}',
            'callable': self.understand_audio if kind == 'audio' else self.understand_video,
            'spec': {
                'name': name,
                'description': f'仅当已有{title}描述不足时，按当前分支的 {field} {action}。已有信息足够时不重复调用。',
                'parameters': {'type': 'object', 'required': [field, 'prompt'], 'properties': {
                    field: {'type': 'string', 'description': f'{title}附件标记中的 {field}。'},
                    'prompt': {'type': 'string', 'description': '独立系统提示词，明确分析任务和输出要求；不会携带历史对话。'},
                }},
            },
        }
