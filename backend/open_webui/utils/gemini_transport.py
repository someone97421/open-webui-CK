"""Gemini 原生连接的端点、模型发现和请求体处理。"""

import re
from urllib.parse import urlsplit

from fastapi import HTTPException
from open_webui.env import AIOHTTP_CLIENT_SESSION_SSL
from open_webui.utils.json_codec import JSONCodec, dumps_bytes

MAX_REQUEST_BYTES = 18 * 1024 * 1024
_MAX_MODEL_PAGES = 50
_MEDIA_BASE64 = re.compile(r'[A-Za-z0-9+/]++={0,2}')
_MISSING_PART_DATA = re.compile(
    r'(?<![\w.])(?:GenerateContentRequest\.)?contents\[([0-9]{1,9})\]\.parts\[([0-9]{1,9})\]'
    r'\.data\s*:\s*required oneof\b', re.IGNORECASE
)


def is_valid_media_base64(value: str, start: int = 0) -> bool:
    length = len(value) - start
    return length > 0 and length % 4 == 0 and _MEDIA_BASE64.fullmatch(value, start) is not None


def models_url(base_url):
    base_url = base_url.rstrip('/')
    if not urlsplit(base_url).path:
        base_url += '/v1beta'
    return base_url if base_url.endswith('/models') else base_url + '/models'


def gemini_headers(headers, base_url, key, config):
    custom = {k.lower() for k in (config.get('headers') or {})}
    if key and config.get('auth_type', 'bearer') in ('bearer', None):
        official = urlsplit(base_url).hostname == 'generativelanguage.googleapis.com'
        # 中转默认保留 Bearer，同时可识别原生 API key；显式配置的认证头优先。
        if not custom.intersection({'authorization', 'x-goog-api-key'}):
            headers = {**headers, 'x-goog-api-key': key.strip()}
        if (official or 'x-goog-api-key' in custom) and 'authorization' not in custom:
            headers = {k: v for k, v in headers.items() if k.lower() != 'authorization'}
    return headers


async def list_models(session, url, headers, cookies):
    result = []
    params = {}
    seen = set()
    for _ in range(_MAX_MODEL_PAGES):
        async with session.get(models_url(url), params=params, headers=headers, cookies=cookies,
                               ssl=AIOHTTP_CLIENT_SESSION_SSL) as response:
            if response.status >= 400:
                raise HTTPException(response.status, (await response.text())[:1000])
            page = await response.json(loads=JSONCodec.loads, content_type=None)
        # 部分中转提供 OpenAI 格式的模型发现，但推理使用原生协议。
        models = page if isinstance(page, list) else page.get('models', page.get('data'))
        if not isinstance(models, list):
            raise HTTPException(502, 'Gemini 模型列表缺少 models 或 data')
        for model in models:
            if not isinstance(model, dict):
                continue
            methods = model.get('supportedGenerationMethods')
            if methods is not None and 'generateContent' not in methods:
                continue
            model_id = (model.get('id') or model.get('name') or '').removeprefix('models/')
            if model_id:
                result.append({'id': model_id, 'name': model.get('displayName') or model_id})
        token = page.get('nextPageToken') if isinstance(page, dict) else None
        if not token or token in seen:
            break
        seen.add(token)
        params = {'pageToken': token}
    return {'object': 'list', 'data': result}


def media_parts(payload, *, include_images: bool = False):
    for content in payload.get('contents', []):
        if content.get('role') != 'user':
            continue
        for part in content.get('parts', []):
            inline = part.get('inlineData') or {}
            mime = inline.get('mimeType', '')
            if mime == 'application/pdf' or mime.startswith(('audio/', 'video/')) or (
                include_images and mime.startswith('image/')
            ):
                yield part


def omit_media(part, reason):
    mime = part['inlineData']['mimeType']
    part.clear()
    part['text'] = f'[{mime} 附件未发送：{reason}]'


def encode_request(payload, max_bytes=MAX_REQUEST_BYTES):
    body = dumps_bytes(payload)
    if len(body) > max_bytes:
        limit = f'{max_bytes / 1024 ** 2:g} MiB'
        # 优先保留最近的媒体，先裁剪音视频与 PDF，仍超限时再裁剪旧图片。
        estimated = len(body)
        for include_images in (False, True):
            for part in media_parts(payload, include_images=include_images):
                estimated -= len(part['inlineData'].get('data', ''))
                omit_media(part, f'请求体超出 {limit}')
                if estimated <= max_bytes:
                    body = dumps_bytes(payload)
                    estimated = len(body)
                    if estimated <= max_bytes:
                        return body
        body = dumps_bytes(payload)
        if len(body) > max_bytes:
            raise HTTPException(413, f'Gemini 请求体超过 {limit}，请缩短上下文或减少附件')
    return body


def missing_part_data_paths(status: int, body: str) -> set[tuple[int, int]]:
    if status != 400:
        return set()
    try:
        error = JSONCodec.loads(body)
    except JSONCodec.JSONDecodeError:
        error = body
    if isinstance(error, dict):
        error = error.get('error', error)
        if isinstance(error, dict):
            error = error.get('message')
    if not isinstance(error, str):
        return set()
    return {(int(content), int(part)) for content, part in _MISSING_PART_DATA.findall(error)}


def remove_missing_part_data(payload: dict, paths: set[tuple[int, int]]) -> bool:
    if not paths:
        return False
    contents = payload['contents']

    def is_placeholder(part: dict) -> bool:
        return (
            part.keys() <= {'text', 'thought', 'thoughtSignature', 'videoMetadata', 'partMetadata'}
            and part.get('text', '') == ''
        )

    def resolve_part(parts: list[dict], part_index: int, strip_thoughts: bool) -> int | None:
        if not strip_thoughts:
            return part_index if 0 <= part_index < len(parts) else None
        kept = [i for i, item in enumerate(parts) if not item.get('thought')]
        return kept[part_index] if 0 <= part_index < len(kept) else None

    # 中转可能增删开头的 system 内容或剥离 thought 块，同一请求中的所有索引按相同规则映射。
    matches = set()
    for offset in (0, -1, 1):
        for strip_thoughts in (False, True):
            positions = []
            valid = True
            for content_index, part_index in paths:
                index = content_index + offset
                if not (0 <= index < len(contents) and contents[index]['role'] == 'model'):
                    valid = False
                    break
                parts = contents[index]['parts']
                resolved = resolve_part(parts, part_index, strip_thoughts)
                if resolved is None or not is_placeholder(parts[resolved]):
                    valid = False
                    break
                if not any(not is_placeholder(item) for item in parts):
                    valid = False
                    break
                positions.append((index, resolved))
            if valid:
                matches.add(frozenset(positions))
    if len(matches) == 1:
        for index, part in sorted(next(iter(matches)), reverse=True):
            del contents[index]['parts'][part]
        return True

    # 中转在中间拆分含图片/工具结果的 user 消息时，前后 content 偏移量可能各不相同；
    # 上游已明确报 oneof data 缺失时，安全清理所有可移除的 model 空占位块再重试一次。
    fallback_positions = []
    for index, content in enumerate(contents):
        if content.get('role') != 'model':
            continue
        parts = content.get('parts') or []
        if not any(not is_placeholder(item) for item in parts):
            continue
        for part_index, item in enumerate(parts):
            if is_placeholder(item):
                fallback_positions.append((index, part_index))
    if not fallback_positions:
        return False
    for index, part in sorted(fallback_positions, reverse=True):
        del contents[index]['parts'][part]
    return True

def media_rejection_parts(parts: list[dict], status: int, message: str) -> list[dict]:
    lower = message.lower()
    image_rejected = any(word in lower for word in (
        'image/', 'input image', 'cannot process image', 'unsupported image',
    ))
    media_rejected = status in (413, 415) or image_rejected or any(word in lower for word in (
        'inlinedata', 'inline_data', 'inline data', 'mime', 'unsupported media', 'media type',
        'audio/', 'video/', 'application/pdf', 'payload size', 'too large', 'exceeds the maximum',
        'cannot process audio', 'cannot process video',
    ))
    if not media_rejected:
        return []
    images, other_media = [], []
    for part in parts:
        target = images if part['inlineData']['mimeType'].startswith('image/') else other_media
        target.append(part)
    return images if image_rejected else other_media or images
