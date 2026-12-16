"""网页聊天的原声音频增强。原件沿用附件授权链，理解结果随回答分支保存。"""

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

DEFAULT_PROMPT = '''你是音频理解助手。将有意义的听觉信息忠实、充分地传递给无法直接听取音频的智能体，使其尽可能获得亲自听过这段音频后所能获得的信息。
完整保留可辨识的讲话原文，包括具体要求、自我纠正及重要口语表达。不要以概括代替原话，不擅自改写用户意图。
传达有意义的语气、情绪、强调、停顿和非语言表达。注意音乐、环境声、声音事件及其变化，尤其关注可能与用户任务相关的细节。没有人声也应描述音频内容。
按实际内容决定详略，必要时使用时间标记，保留声音的先后、重叠和关联。信息完整优先，不套用固定模板。
近期对话及当前文字仅供理解指代、术语和语境。以实际音频为准，区分直接听到的内容和推测，标明听不清或无法确定之处，不根据上下文补造信息。
只传递音频信息，不代替主智能体回答问题或执行任务。'''


class AudioEnhancementConfig(BaseModel):
    enabled: bool = False
    model: str = ''
    effort: str = 'omit'
    contextTurns: int = Field(default=2, ge=0)
    prompt: str = DEFAULT_PROMPT

    @field_validator('prompt')
    @classmethod
    def default_if_empty(cls, value):
        return value.strip() or DEFAULT_PROMPT


async def get_audio_config():
    return AudioEnhancementConfig.model_validate(await Config.get('chat.audio_enhancement', {}))


def resolve_audio_model(request, model_id):
    model = request.app.state.MODELS.get(model_id)
    protocol = model_media_protocol(request, model)
    if not protocol or not model_native_media_capabilities(model, protocol)['audio']:
        raise HTTPException(400, '语音增强模型不可用，请管理员选择已启用原生音频的模型。')
    return model, protocol


def is_audio(file):
    return (isinstance(file, dict) and file.get('type', 'file') in ('file', 'doc', 'filesystem')
            and _gemini_media_mime(file.get('content_type'), file.get('name') or '').startswith('audio/'))


def _hash(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _clip(message_id, file):
    source = (file.get('path') or file.get('id')) if file.get('type') == 'filesystem' else file.get('id') or file.get('url')
    key = file.get('itemId') or source
    if not message_id or not isinstance(key, str) or not source or key.startswith('data:'):
        return None
    audio_id = 'audio_' + _hash(message_id, key, source, file.get('size'))[:24]
    return {'audio_id': audio_id, 'user_message_id': message_id, 'file_key': key}


def _plain_text(message):
    if message.get('role') == 'assistant':
        if message.get('output'):
            return get_output_text(message['output'])
        # 旧聊天没有结构化 output，去掉折叠的工具和思考过程。
        return re.sub(r'<(details|think|thinking)\b[^>]*>.*?</\1>', '', get_content_from_message(message) or '', flags=re.S).strip()
    return get_content_from_message(message) or ''


def audio_history(messages, current_id, turns, records):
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
                if is_audio(file) and (clip := _clip(message.get('id'), file)):
                    if record := records.get(clip['audio_id']):
                        text += '\n' + record['text']
            history.append([])
        if history and text.strip():
            history[-1].append({'role': role, 'content': text.strip()})
    return [entry for turn in history[-turns:] for entry in turn]


async def _infer(request, user, config, audio, prompt, text='', history=()):
    from open_webui.routers.openai import generate_chat_completion

    # 隔离主请求的模型别名、系统提示词和续聊参数。仍以当前用户走原生连接与权限检查。
    child = Request({**request.scope, 'state': {**request.scope.get('state', {}), 'model_id': config.model,
                     'audio_inference': True, 'bypass_system_prompt': True, 'bypass_filter': False}})
    content = ([{'type': 'text', 'text': text}] if text else []) + [audio]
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
                if event.get('error') or kind in ('error', 'response.failed', 'response.incomplete'):
                    raise ValueError('音频增强模型未能完成理解，请检查模型及音频格式。')
                if kind == 'response.output_text.delta':
                    pieces.append(event['delta'])
                elif kind == 'response.completed':
                    completed = True
                    if not pieces:
                        pieces.append(get_output_text(event['response'].get('output')))
                elif event.get('choices'):
                    choice = event['choices'][0]
                    if choice.get('finish_reason') in ('length', 'content_filter', 'error'):
                        raise ValueError('音频理解结果不完整。')
                    completed |= choice.get('finish_reason') == 'stop'
                    pieces.append(choice.get('delta', {}).get('content') or '')
        if not completed:
            raise ValueError('音频增强连接中断。')
        answer = ''.join(pieces)
    elif isinstance(result, dict) and result.get('choices') and not result.get('error'):
        if result['choices'][0].get('finish_reason') in ('length', 'content_filter', 'error'):
            raise ValueError('音频理解结果不完整。')
        answer = get_content_from_message(result['choices'][0].get('message') or {}) or ''
    else:
        status = getattr(result, 'status_code', None)
        detail = f'（HTTP {status}）' if status else ''
        raise ValueError(f'音频增强请求失败{detail}，请检查增强模型、访问权限和音频格式。')
    if not answer.strip():
        raise ValueError('音频增强模型未返回理解内容。')
    return answer.strip()


# 只短暂保留成功的文字；多模型并发、单段失败后重发均复用同一输入，不缓存原声。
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


class BranchAudio:
    """仅在本次请求内持有附件引用。工具参数永远不能直接成为文件路径。"""

    def __init__(self, request, user, metadata, config, messages, emit):
        self.request, self.user, self.metadata, self.config, self.emit = request, user, metadata, config, emit
        self.clips = {}
        self.records = {}
        self.current = []
        self.sources = {}
        for message in messages:
            if message.get('role') == 'assistant':
                for record in (message.get('meta') or {}).get('audio_understanding') or []:
                    if isinstance(record, dict) and isinstance(record.get('text'), str) and isinstance(record.get('audio_id'), str):
                        self.records[record['audio_id']] = record
                        if message.get('id') == metadata['message_id']:
                            self.current.append(record)
                self.index_inputs(message)
            elif message.get('role') == 'user' and message.get('files'):
                self.sources[id(message['files'])] = (message.get('id'), _plain_text(message))
        self.history = audio_history(messages, metadata['user_message_id'], config.contextTurns, self.records)

    def index_inputs(self, message):
        for item in message.get('output') or []:
            if item.get('type') == 'open_webui:user_input' and item.get('files'):
                self.sources[id(item['files'])] = (item['id'], item.get('text', ''))

    async def read(self, file):
        model, protocol = resolve_audio_model(self.request, self.config.model)
        message = {'role': 'user', 'content': []}
        await inline_native_attachments(
            [message], self.user, {id(message): [file]}, model=model, protocol=protocol,
            request=self.request, metadata={**self.metadata, '_media_recovery': None},
        )
        for part in message['content']:
            if part.get('type') == 'audio_url':
                return part
        reason = get_content_from_message(message) or '原件不可读取或超出增强模型限制'
        raise ValueError(f'音频增强失败：{reason}')

    async def describe(self, file, text):
        audio = await self.read(file)
        url = audio['audio_url']['url']
        key = _hash(self.user.id, self.metadata['chat_id'], self.config.model_dump(), text, self.history,
                    hashlib.sha256(url.encode()).hexdigest())
        return await _once(key, lambda: _infer(self.request, self.user, self.config, audio, self.config.prompt, text, self.history))

    async def save(self):
        meta = {'audio_understanding': self.current.copy()}
        if is_saved_chat_id(self.metadata['chat_id']):
            await Chats.upsert_message_to_chat_by_id_and_message_id(
                self.metadata['chat_id'], self.metadata['message_id'], {'meta': meta}, touch=False,
            )
        if self.emit:
            await self.emit({'type': 'chat:completion', 'data': {'meta': meta}})

    async def prepare(self, mid, files, text, *, current):
        clips = []
        for file in files:
            if is_audio(file) and (clip := _clip(mid, file)):
                clips.append(clip)
                self.clips[clip['audio_id']] = file
        missing = [clip for clip in clips if current and clip['audio_id'] not in self.records]
        if missing:
            async def status(done):
                if self.emit:
                    await self.emit({'type': 'status', 'data': {'action': 'audio_understanding', 'done': done,
                                     'description': '正在理解音频…' if not done else '音频处理结束'}})
            await status(False)
            try:
                results = await asyncio.gather(*(
                    self.describe(self.clips[clip['audio_id']], text) for clip in missing
                ), return_exceptions=True)
                for result in results:
                    if isinstance(result, BaseException):
                        raise result
                for clip, result in zip(missing, results):
                    record = {**clip, 'text': result}
                    self.records[clip['audio_id']] = record
            finally:
                await status(True)
        if current:
            # 引导重生成可能复用旧回答的结果；新分支也必须独立保留快照。
            additions = [self.records[c['audio_id']] for c in clips if self.records[c['audio_id']] not in self.current]
            if additions:
                self.current.extend(additions)
                await self.save()
        labels = []
        for clip in clips:
            audio_id = clip['audio_id']
            name = self.clips[audio_id].get('name') or '音频'
            label = f'[音频附件 {name}，audio_id={audio_id}]'
            if record := self.records.get(audio_id):
                label += '\n' + record['text']
            labels.append(label)
        return '\n\n'.join(labels)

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
                refs[id(message)] = [file for file in files if not is_audio(file)]
        self.sources.clear()

    async def understand_audio(self, audio_id: str, prompt: str):
        if audio_id not in self.clips:
            return {'error': '当前分支找不到该音频。'}
        if not prompt.strip():
            return {'error': '请提供本次回听任务。'}
        audio = await self.read(self.clips[audio_id])
        return await _infer(self.request, self.user, self.config, audio, prompt)

    def tool(self):
        return {
            'type': 'builtin', 'tool_id': 'builtin:understand_audio', 'callable': self.understand_audio,
            'spec': {
                'name': 'understand_audio',
                'description': '仅当已有音频描述不足时，按 audio_id 重新聆听当前对话中的原声。已有信息足够时不重复调用。',
                'parameters': {'type': 'object', 'required': ['audio_id', 'prompt'], 'properties': {
                    'audio_id': {'type': 'string', 'description': '音频附件标记中的 audio_id。'},
                    'prompt': {'type': 'string', 'description': '独立系统提示词，明确分析任务和输出要求；不会携带历史对话。'},
                }},
            },
        }
