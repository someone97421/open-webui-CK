import asyncio
import base64
import io
import mimetypes
import re
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit
from uuid import UUID

import aiofiles
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    UploadFile,
)
from PIL import Image
from open_webui.env import (
    AIOHTTP_CLIENT_ALLOW_REDIRECTS,
    AIOHTTP_CLIENT_SESSION_SSL,
    ENABLE_IMAGE_CONTENT_TYPE_EXTENSION_FALLBACK,
)
from open_webui.models.chats import Chats
from open_webui.models.files import Files
from open_webui.retrieval.web.utils import get_ssrf_safe_session, validate_url
from open_webui.routers.files import get_max_file_size_bytes, upload_file_handler
from open_webui.utils.access_control.files import has_access_to_file
from open_webui.routers.images import (
    get_image_data,
    upload_image,
)
from open_webui.storage.provider import Storage
from open_webui.utils import media_recovery
from open_webui.utils.gemini_transport import is_valid_media_base64
from open_webui.utils.media_limits import media_limits
from open_webui.utils.json_codec import dumps_bytes
from open_webui.utils.misc import get_audio_content_type

BASE64_IMAGE_URL_PREFIX = re.compile(r'data:image/\w+;base64,', re.IGNORECASE)
MARKDOWN_IMAGE_URL_PATTERN = re.compile(r'!\[(.*?)\]\((.+?)\)', re.IGNORECASE)
FILE_CONTENT_URL_PATTERN = re.compile(r'^/api/v1/files/([^/?#]+)/content(?:[?#]|$)')

# Audio sent to models as is; browser recordings are usually WebM, which many providers reject.
AUDIO_INPUT_FORMATS = {
    'audio/wav': 'wav',
    'audio/x-wav': 'wav',
    'audio/wave': 'wav',
    'audio/vnd.wave': 'wav',
    'audio/mpeg': 'mp3',
    'audio/mp3': 'mp3',
}

# Extension-based MIME fallback, only used when ENABLE_IMAGE_CONTENT_TYPE_EXTENSION_FALLBACK is True.
_IMAGE_MIME_FALLBACK = {
    '.webp': 'image/webp',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.gif': 'image/gif',
    '.svg': 'image/svg+xml',
    '.bmp': 'image/bmp',
    '.tiff': 'image/tiff',
    '.tif': 'image/tiff',
    '.ico': 'image/x-icon',
    '.heic': 'image/heic',
    '.heif': 'image/heif',
    '.avif': 'image/avif',
}


async def get_image_base64_from_url(url: str, user=None, *, max_bytes: int | None = None) -> Optional[str]:
    try:
        if url.startswith('http'):
            from open_webui.models.config import Config

            try:
                max_size_mb = int(await Config.get('rag.file.max_size') or 0)
            except (TypeError, ValueError):
                max_size_mb = 0
            if max_size_mb > 0:
                configured_max = max_size_mb * 1024 * 1024
                max_bytes = min(max_bytes, configured_max) if max_bytes is not None else configured_max

            # Validate URL to prevent SSRF attacks against local/private networks.
            # allow_redirects=False prevents redirect-based SSRF: validate_url() is
            # called only on the originally-submitted URL; following 3xx redirects
            # without re-validation would let an attacker reach private IPs via a
            # public host that redirects internally (e.g. cloud-metadata exfil).
            await asyncio.to_thread(validate_url, url)
            # Fetch through an SSRF-safe session that re-checks the connect-time IP, so a
            # rebinding DNS answer that passed validate_url cannot reach an internal address.
            async with get_ssrf_safe_session() as session:
                async with session.get(
                    url,
                    ssl=AIOHTTP_CLIENT_SESSION_SSL,
                    allow_redirects=AIOHTTP_CLIENT_ALLOW_REDIRECTS,
                    headers={'Accept-Encoding': 'identity'},
                ) as response:
                    response.raise_for_status()
                    # Accept-Encoding is only a request; the sender can still compress and pick our decompressed size.
                    encodings = response.headers.getall('Content-Encoding', ())
                    if any(encoding.lower() not in ('', 'identity') for encoding in encodings):
                        return None
                    if max_bytes is not None and response.content_length is not None and response.content_length > max_bytes:
                        return None
                    image_data = bytearray()
                    total = 0
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        total += len(chunk)
                        if max_bytes is not None and total > max_bytes:
                            return None
                        image_data.extend(chunk)
                    encoded_string = base64.b64encode(image_data).decode('utf-8')
                    content_type = response.headers.get('Content-Type', 'image/png').split(';', 1)[0].strip() or 'image/png'
                    return f'data:{content_type};base64,{encoded_string}'
        else:
            # Non-URL string — treat as file_id. Delegate to the canonical
            # file-ID resolver which enforces ownership/access checks.
            file_id_match = FILE_CONTENT_URL_PATTERN.match(url)
            return await get_image_base64_from_file_id(file_id_match.group(1) if file_id_match else url, user=user)

    except Exception:
        return None


async def get_image_url_from_base64(request, base64_image_string, metadata, user):
    if BASE64_IMAGE_URL_PREFIX.match(base64_image_string):
        image_url = ''
        # Extract base64 image data from the line
        image_data, content_type = await get_image_data(base64_image_string)
        if image_data is not None:
            _, image_file = await upload_image(
                request,
                image_data,
                content_type,
                metadata,
                user,
            )
            image_url = image_file['url']

        return image_url
    return None


async def convert_markdown_base64_images(request, content: str, metadata, user):
    MIN_REPLACEMENT_URL_LENGTH = 1024
    result_parts = []
    last_end = 0

    for match in MARKDOWN_IMAGE_URL_PATTERN.finditer(content):
        result_parts.append(content[last_end : match.start()])
        base64_string = match.group(2)
        if len(base64_string) > MIN_REPLACEMENT_URL_LENGTH:
            url = await get_image_url_from_base64(request, base64_string, metadata, user)
            if url:
                result_parts.append(f'![{match.group(1)}]({url})')
            else:
                result_parts.append(match.group(0))
        else:
            result_parts.append(match.group(0))
        last_end = match.end()

    result_parts.append(content[last_end:])
    return ''.join(result_parts)


def load_b64_audio_data(b64_str):
    try:
        if ',' in b64_str:
            header, b64_data = b64_str.split(',', 1)
        else:
            b64_data = b64_str
            header = 'data:audio/wav;base64'
        audio_data = base64.b64decode(b64_data)
        content_type = header.split(';')[0].split(':')[1] if ';' in header else 'audio/wav'
        return audio_data, content_type
    except Exception as e:
        print(f'Error decoding base64 audio data: {e}')
        return None, None


async def upload_audio(request, audio_data, content_type, metadata, user):
    audio_format = mimetypes.guess_extension(content_type)
    file = UploadFile(
        file=io.BytesIO(audio_data),
        filename=f'generated-{audio_format}',  # will be converted to a unique ID on upload_file
        headers={
            'content-type': content_type,
        },
    )
    file_item = await upload_file_handler(
        request,
        file=file,
        metadata=metadata,
        process=False,
        user=user,
    )
    url = request.app.url_path_for('get_file_content_by_id', id=file_item.id)
    return url


async def store_media_from_base64(
    request,
    base64_media_string: str,
    metadata: dict,
    user,
    *,
    filename: str | None = None,
) -> Optional[str]:
    if not isinstance(base64_media_string, str):
        return None
    match = _GEMINI_DATA_URL.match(base64_media_string)
    if not match or match.end() == len(base64_media_string):
        return None
    content_type = _gemini_media_mime(match[1], filename or '')
    if not content_type or not content_type.startswith(('audio/', 'video/', 'image/')):
        return None
    if content_type.startswith('image/'):
        return await get_image_url_from_base64(request, base64_media_string, metadata, user)
    try:
        raw = base64.b64decode(base64_media_string[match.end():], validate=True)
    except Exception:
        return None
    if not raw:
        return None
    ext = mimetypes.guess_extension(content_type) or (
        '.mp3' if content_type == 'audio/mpeg' else '.mp4' if content_type == 'video/mp4' else '.bin'
    )
    safe_name = Path(filename).name if isinstance(filename, str) and filename.strip() else f'media{ext}'
    if '.' not in safe_name and ext:
        safe_name = f'{safe_name}{ext}'
    file = UploadFile(
        file=io.BytesIO(raw),
        filename=safe_name,
        headers={'content-type': content_type},
    )
    file_item = await upload_file_handler(
        request,
        file=file,
        metadata=metadata,
        process=False,
        user=user,
    )
    return request.app.url_path_for('get_file_content_by_id', id=file_item.id)


async def get_audio_url_from_base64(request, base64_audio_string, metadata, user):
    if isinstance(base64_audio_string, str) and base64_audio_string.lower().startswith('data:audio/'):
        return await store_media_from_base64(request, base64_audio_string, metadata, user)
    return None


async def get_file_url_from_base64(request, base64_file_string, metadata, user):
    if not isinstance(base64_file_string, str):
        return None
    if BASE64_IMAGE_URL_PREFIX.match(base64_file_string):
        return await get_image_url_from_base64(request, base64_file_string, metadata, user)
    if base64_file_string.lower().startswith(('data:audio/', 'data:video/')):
        return await store_media_from_base64(request, base64_file_string, metadata, user)
    return None


def _get_verified_image_mime(data: bytes) -> Optional[str]:
    try:
        with Image.open(io.BytesIO(data)) as image:
            content_type = Image.MIME.get(image.format)
            image.verify()
            return content_type if content_type and content_type.startswith('image/') else None
    except Exception:
        return None


async def get_image_base64_from_file_id(id: str, user=None) -> Optional[str]:
    file = await Files.get_file_by_id(id)
    if not file:
        return None

    # Gate file-by-id resolution by ownership to prevent exfiltration.
    # A caller could place another user's file_id in an image_url field;
    # without this check the server reads the file from disk, inlines it
    # base64 into the LLM request, and the content leaks via OCR/describe.
    # Owner, admin, and explicit read-grant holders are allowed.
    if user is None:
        return None
    if file.user_id != user.id and user.role != 'admin' and not await has_access_to_file(file.id, 'read', user):
        return None

    try:
        max_bytes = await get_max_file_size_bytes()
        file_size = (file.meta or {}).get('size')
        if max_bytes is not None and isinstance(file_size, int) and file_size > max_bytes:
            return None

        file_path = await asyncio.to_thread(Storage.get_file, file.path)
        file_path = Path(file_path)

        # Check if the file already exists in the cache
        if file_path.is_file():
            if max_bytes is not None and (await asyncio.to_thread(file_path.stat)).st_size > max_bytes:
                return None

            async with aiofiles.open(file_path, 'rb') as image_file:
                image_data = await image_file.read()
            content_type = (
                await asyncio.to_thread(_get_verified_image_mime, image_data)
                or mimetypes.guess_type(file_path.name)[0]
                or (file.meta or {}).get('content_type')
            )
            if not content_type and ENABLE_IMAGE_CONTENT_TYPE_EXTENSION_FALLBACK:
                content_type = _IMAGE_MIME_FALLBACK.get(file_path.suffix.lower())
            if not content_type:
                return None
            encoded_string = base64.b64encode(image_data).decode('utf-8')
            return f'data:{content_type};base64,{encoded_string}'
        else:
            return None
    except Exception:
        return None


GEMINI_MEDIA_FILE_LIMIT = 12 * 1024 * 1024
_GEMINI_MEDIA_ALIASES = {
    'audio/x-wav': 'audio/wav', 'audio/wave': 'audio/wav', 'audio/mp3': 'audio/mpeg',
    'audio/x-aiff': 'audio/aiff', 'audio/x-flac': 'audio/flac', 'audio/x-m4a': 'audio/mp4',
    'video/avi': 'video/x-msvideo', 'video/mov': 'video/quicktime',
}
_GEMINI_DATA_URL = re.compile(r'^data:([\w.+-]+/[\w.+-]+)(?:;[^,;]*)*;base64,', re.IGNORECASE)


async def get_media_base64_from_url(url: str, user=None, *, max_bytes: int = GEMINI_MEDIA_FILE_LIMIT) -> Optional[str]:
    file_id = _uploaded_file_id(url)
    if not file_id or user is None:
        return None
    try:
        file = await Files.get_file_by_id(file_id)
        if not file or not file.path:
            return None
        if file.user_id != user.id and user.role != 'admin' and not await has_access_to_file(file.id, 'read', user):
            return None
        meta = file.meta or {}
        mime = _gemini_media_mime(meta.get('content_type'), file.filename)
        if not mime or not mime.startswith(('audio/', 'video/')):
            return None
        return await asyncio.to_thread(_read_inline_media, file.path, mime, max_bytes)
    except Exception:
        return None


def _uploaded_file_id(value) -> str | None:
    if not isinstance(value, str) or value.startswith('data:'):
        return None
    try:
        path = urlsplit(value).path
        prefix = '/api/v1/files/'
        if path.startswith(prefix):
            file_id, _, suffix = path[len(prefix):].partition('/')
            if suffix == 'content' or suffix.startswith('content/'):
                return str(UUID(file_id))
        return str(UUID(value))
    except ValueError:
        return None


def _gemini_media_mime(content_type, filename: str = '') -> str:
    content_type = content_type if isinstance(content_type, str) else ''
    mime = (get_audio_content_type(content_type, filename) or content_type).split(';', 1)[0].strip().lower()
    if mime in {'', 'application/octet-stream'}:
        mime = mimetypes.guess_type(filename)[0] or ''
    return _GEMINI_MEDIA_ALIASES.get(mime, mime)


def model_media_protocol(request, model: dict) -> str | None:
    if not model or model.get('pipe'):
        return None
    base_id = (model.get('info') or {}).get('base_model_id') or model.get('id')
    connection = (
        (getattr(request.app.state, 'OPENAI_MODELS', None) or {}).get(base_id)
        or (getattr(request.app.state, 'MODELS', None) or {}).get(base_id, model)
    )
    if connection.get('owned_by') == 'ollama' or connection.get('pipe'):
        return None
    protocol = connection.get('api_type')
    return protocol if protocol in ('gemini', 'responses', 'chat') else None


def model_native_media_capabilities(model: dict | None, protocol: str | None) -> dict[str, bool]:
    caps = ((model or {}).get('info') or {}).get('meta', {}).get('capabilities') or {}
    native = protocol is not None or bool(model and model.get('pipe'))
    return {
        'image': caps.get('vision', True) is not False,
        'audio': native and caps.get('native_audio') is True,
        'video': native and caps.get('native_video') is True,
    }


def is_media_allowed_for_model(mime: str, model: dict, protocol: str) -> bool:
    if not _is_gemini_media(mime):
        return False
    if mime == 'application/pdf':
        return True
    caps = model_native_media_capabilities(model, protocol)
    kind = mime.split('/', 1)[0]
    return bool(caps.get(kind, False))


def _is_gemini_media(mime: str) -> bool:
    return mime == 'application/pdf' or (mime != 'image/svg+xml' and mime.startswith(('audio/', 'video/', 'image/')))


def is_native_attachment(file: dict, protocol: str, model: dict | None = None) -> bool:
    if file.get('type', 'file') not in ('file', 'doc', 'image', 'filesystem'):
        return False
    name = file.get('name')
    if file.get('type') == 'image':
        return protocol == 'gemini' and (model is None or model_native_media_capabilities(model, protocol)['image'])
    mime = _gemini_media_mime(file.get('content_type'), name if isinstance(name, str) else '')
    if protocol != 'gemini' or file.get('type') == 'filesystem':
        if not mime.startswith(('audio/', 'video/')):
            return False
    return is_media_allowed_for_model(mime, model, protocol) if model is not None else _is_gemini_media(mime)


def _gemini_media_url(part: dict):
    kind = part.get('type')
    audio = part.get('input_audio')
    if kind == 'input_audio' and isinstance(audio, dict):
        fmt, data = audio.get('format'), audio.get('data')
        if isinstance(fmt, str) and isinstance(data, str):
            return f'data:audio/{fmt};base64,{data}'
        return None
    field = {
        'input_image': 'image_url',
        'input_audio': 'audio_url',
        'input_video': 'video_url',
    }.get(kind, kind)
    payload = part.get(field, part)
    if isinstance(payload, dict):
        return payload.get('url') or payload.get('file_data') or payload.get('file_id')
    return payload


def _read_inline_media(path: str, mime: str, limit: int) -> str | None:
    with open(Storage.get_file(path), 'rb') as stream:
        raw = stream.read(limit + 1)
    if not raw or len(raw) > limit:
        return None
    return f'data:{mime};base64,{base64.b64encode(raw).decode("ascii")}'


def _attachment_refs(files: list, protocol: str) -> list[dict]:
    return [file for file in files if isinstance(file, dict) and (
        is_native_attachment(file, protocol)
        or (protocol == 'gemini' and file.get('type', 'file') in ('file', 'doc'))
    )]


def _attachment_id(file: dict) -> str | None:
    if file.get('type') == 'filesystem':
        return file.get('path') or file.get('id')
    return _uploaded_file_id(file.get('id')) or _uploaded_file_id(file.get('url'))


def merge_native_request_attachments(messages: list, files: list, protocol: str) -> None:
    users = [message for message in messages if message.get('role') == 'user']
    if not users or not files:
        return
    existing_ids = {
        _attachment_id(file) for message in users for file in _attachment_refs(message.get('files') or [], protocol)
    }
    attachments = list(users[-1].get('files') or [])
    for file in _attachment_refs(files, protocol):
        file_id = _attachment_id(file)
        if file_id and file_id not in existing_ids:
            attachments.append(file)
            existing_ids.add(file_id)
    if attachments:
        users[-1]['files'] = attachments


async def inline_native_attachments(
    messages: list,
    user,
    attachment_refs: dict[int, list],
    *,
    model: dict,
    protocol: str,
    request,
    metadata: dict,
    event_emitter=None,
    continuation_payload: dict | None = None,
) -> None:
    limits = media_limits((model.get('info') or {}).get('meta'))
    gemini = protocol == 'gemini'
    # Gemini 为文本和工具预留空间，最终仍检查实际请求字节数。
    remaining = limits['gemini'] - min(1024 ** 2, limits['gemini'] // 8) if gemini else None
    if gemini and continuation_payload is not None:
        existing_media = 0
        for message in messages:
            content = message.get('content')
            if isinstance(content, list):
                for part in content:
                    url = _gemini_media_url(part) if isinstance(part, dict) else None
                    if isinstance(url, str) and url.startswith('data:'):
                        existing_media += len(url) + 128
        body = {key: value for key, value in continuation_payload.items() if key != 'metadata'}
        body_size = len(await asyncio.to_thread(dumps_bytes, body))
        remaining = max(0, remaining - max(existing_media, body_size))
    cache = {}
    audio_details = {}

    def file_limit(mime):
        return limits.get(mime.split('/', 1)[0], GEMINI_MEDIA_FILE_LIMIT)

    def raw_limit(mime):
        limit = file_limit(mime)
        return limit if remaining is None else min(limit, max(0, remaining - 192) // 4 * 3)

    warnings = set()

    def omitted(name, reason, text=''):
        notice = f'附件 {name[:200]} 未发送原件：{reason}'
        if current_turn:
            warnings.add(notice)
        return {'type': 'text', 'text': f'[{notice}]' + (f'\n已有文本（可能截断）：\n{text}' if text else '')}

    def unavailable(name, mime, size=None, text='', *, charge=True):
        if not is_media_allowed_for_model(mime, model, protocol):
            return skipped_disabled(name, mime, text)
        if isinstance(size, int) and size > file_limit(mime):
            return omitted(name, f'文件超过单文件上限 {file_limit(mime) / 1_000_000:g} MB', text)
        if charge and gemini and (not raw_limit(mime) or (isinstance(size, int) and size > raw_limit(mime))):
            return omitted(name, f'Gemini 请求剩余空间不足（整包上限 {limits["gemini"] / 1024 ** 2:g} MiB）', text)

    def media_part(url, name, *, charge: bool = True):
        nonlocal remaining
        match = _GEMINI_DATA_URL.match(url)
        if not match or match.end() == len(url):
            return None
        mime = _gemini_media_mime(match[1])
        encoded_length = len(url) - match.end()
        padding = 2 if url.endswith('==') else 1 if url.endswith('=') else 0
        if not _is_gemini_media(mime) or not is_valid_media_base64(url, match.end()):
            return None
        if not gemini and not mime.startswith(('audio/', 'video/')):
            return None
        if notice := unavailable(name, mime, encoded_length // 4 * 3 - padding, charge=charge):
            return notice
        prefix = f'data:{mime};base64,'
        if charge and remaining is not None:
            cost = len(prefix) + encoded_length + 128
            if cost > remaining:
                return None
            remaining -= cost
        if not url.startswith(prefix):
            url = prefix + url[match.end():]
        if mime == 'application/pdf':
            return {'type': 'file', 'file': {'file_data': url}}
        key = mime.split('/', 1)[0] + '_url'
        return {'type': key, key: {'url': url}}

    async def uploaded_part(file_id, hinted, name):
        if file_id not in cache:
            mime, text, url = '', '', None
            duration = None
            try:
                file = await Files.get_file_by_id(file_id)
                if file and user and (
                    file.user_id == user.id or user.role == 'admin' or await has_access_to_file(file.id, 'read', user)
                ):
                    meta = file.meta or {}
                    mime = _gemini_media_mime(meta.get('content_type'), file.filename)
                    if _is_gemini_media(mime):
                        data = file.data or {}
                        text = next(
                            (data[key].strip()[:2000] for key in ('transcript', 'transcription', 'content')
                             if isinstance(data.get(key), str) and data[key].strip()),
                            '',
                        )
                    size = meta.get('size')
                    info = meta.get('audio_info')
                    if protocol == 'responses' and mime.startswith('audio/') and isinstance(info, dict):
                        duration = info.get('duration_s')
                        fields = (('时长', duration, '秒'), ('采样率', info.get('sample_rate'), 'Hz'),
                                  ('声道', info.get('channels'), ''), ('大小', size, '字节'))
                        audio_details[file_id] = '，'.join(
                            f'{key} {value}{unit}' for key, value, unit in fields if isinstance(value, (int, float))
                        )
                    limit = raw_limit(mime)
                    if not _is_gemini_media(mime) or (not gemini and not mime.startswith(('audio/', 'video/'))):
                        return skipped(name) if hinted else None
                    if notice := unavailable(name, mime, size, text):
                        if details := audio_details.get(file_id):
                            notice['text'] += f'\n[音频信息：{details}]'
                        return notice
                    if file.path and limit and (isinstance(size, int) or '://' not in file.path):
                        url = await asyncio.to_thread(_read_inline_media, file.path, mime, limit)
            except Exception:
                pass
            cache[file_id] = mime, text, url
            media_recovery.record_source(metadata, url, file_id=file_id, duration_s=duration)
        mime, text, url = cache[file_id]
        if not hinted and not _is_gemini_media(mime):
            return None
        part = media_part(url, name) if url else None
        return part or skipped(name, text)

    async def terminal_part(file, path, name, mime):
        from open_webui.utils.machines import get_terminal_file_with_meta, machine_id_of

        terminal = machine_id_of(metadata)
        if (not terminal or not path or file.get('handoff_error') or machine_id_of(file) not in (None, terminal)
                or file.get('session_id') not in (None, metadata.get('chat_id'))):
            return skipped(name)
        if notice := unavailable(name, mime, file.get('size')):
            return notice
        try:
            raw, resolved, content_type = await get_terminal_file_with_meta(
                request, user, metadata, path, max_bytes=raw_limit(mime), search_by_name=False,
            )
        except Exception:
            return skipped(name)
        actual = _gemini_media_mime(content_type, resolved)
        if not actual.startswith(('audio/', 'video/')) or not raw:
            return skipped(name)
        if notice := unavailable(name, actual, len(raw)):
            return notice
        data = await asyncio.to_thread(base64.b64encode, raw)
        url = f'data:{actual};base64,{data.decode("ascii")}'
        media_recovery.record_source(metadata, url, path=resolved)
        return media_part(url, name) or skipped(name)

    def skipped_disabled(name, mime='', text=''):
        kind_label = '音频' if mime.startswith('audio/') else '视频' if mime.startswith('video/') else '图像'
        cap_label = '原生音频' if mime.startswith('audio/') else '原生视频' if mime.startswith('video/') else '视觉'
        notice = f'[附件 {name[:200]} 的原始{kind_label}未随本次请求发送：当前模型未在设置中开启「{cap_label}」能力。]'
        if text:
            notice += '\n已有文本（可能截断）：\n' + text
        return {'type': 'text', 'text': notice}

    def skipped(name, text=''):
        return omitted(name, '原件不可读取、格式不支持或超出媒体大小限额', text)

    # Prefer the latest user turn over earlier mentions of the same media.
    media_part_types = ('audio_url', 'input_audio', 'video_url', 'input_video')
    if gemini:
        media_part_types += ('image_url', 'input_image', 'file', 'input_file')
    current_turn = True
    for message in reversed(messages):
        if message.get('role') == 'assistant':
            current_turn = False
        if message.get('role') != 'user':
            continue
        refs = _attachment_refs(attachment_refs.get(id(message), []), protocol)
        content = message.get('content')
        if not refs and not (isinstance(content, list) and any(
            isinstance(part, dict) and part.get('type') in media_part_types for part in content
        )):
            continue
        parts = list(content) if isinstance(content, list) else [{'type': 'text', 'text': content}] if content else []
        ref_names = {
            key: file['name']
            for file in refs
            if isinstance(file.get('name'), str) and file['name']
            for key in (_attachment_id(file), file.get('url'))
            if isinstance(key, str) and key
        }
        seen = set()
        for index, part in enumerate(parts):
            if not isinstance(part, dict):
                continue
            kind = part.get('type')
            if kind not in media_part_types:
                continue
            if kind == 'input_audio' and 'file_id' in part and 'input_audio' not in part:
                continue
            url = _gemini_media_url(part)
            if not isinstance(url, str) or not url:
                parts[index] = skipped('媒体')
                continue
            file_id = _uploaded_file_id(url)
            if not gemini and not file_id and url.startswith(('http://', 'https://')):
                if protocol == 'responses' and kind in ('input_video', 'video_url'):
                    parts[index] = unavailable('媒体', 'video/url') or part
                continue
            name = ref_names.get(file_id) or ref_names.get(url) or '媒体'
            seen.add(file_id or url)
            if file_id:
                parts[index] = await uploaded_part(file_id, True, name)
                if index and (details := audio_details.get(file_id)) and isinstance(parts[index - 1], dict):
                    previous = parts[index - 1]
                    label = previous.get('text')
                    if isinstance(label, str) and label.startswith('[工具 ') and '已读取音频：' in label:
                        parts[index - 1] = {**previous, 'text': f'{label} [{details}]'}
            else:
                already_inlined = continuation_payload is not None and url.startswith('data:')
                if already_inlined and kind in ('image_url', 'input_image', 'file', 'input_file'):
                    continue
                if protocol == 'responses' and kind == 'input_audio' and part.get('format') and url.startswith('data:audio/'):
                    checked = media_part(url, name, charge=not already_inlined)
                    if not checked or checked['type'] != 'audio_url':
                        parts[index] = checked or skipped(name)
                    continue
                data_url = url
                if kind in ('image_url', 'input_image') and url.startswith(('http://', 'https://')):
                    limit = raw_limit('image')
                    data_url = await get_image_base64_from_url(url, user=user, max_bytes=limit) if limit else None
                parts[index] = (
                    media_part(data_url, name, charge=not already_inlined) if data_url else None
                ) or skipped(name)
        for file in refs:
            file_id = _attachment_id(file)
            url = file.get('url')
            key = file_id or (url if isinstance(url, str) else None)
            if key and key in seen:
                continue
            seen.add(key)
            name = file.get('name')
            name = name if isinstance(name, str) and name else '媒体'
            hinted = is_native_attachment(file, protocol)
            hinted_mime = _gemini_media_mime(file.get('content_type'), name)
            if file.get('type') == 'filesystem':
                part = await terminal_part(file, file_id, name, hinted_mime)
            elif file_id:
                part = await uploaded_part(file_id, hinted, name)
            elif hinted and isinstance(url, str) and url.startswith('data:'):
                part = media_part(url, name) or skipped(name)
            elif hinted:
                part = unavailable(name, hinted_mime, file.get('size')) or skipped(name)
            else:
                continue
            if part:
                if part.get('type') in ('audio_url', 'video_url', 'file'):
                    cached_mime = cache[file_id][0] if file_id and file_id in cache else ''
                    mime = cached_mime or _gemini_media_mime(file.get('content_type'), name)
                    label = f'{name[:200]} ({mime})' if mime else name[:200]
                    if details := audio_details.get(file_id):
                        label += f'，{details}'
                    parts.append({
                        'type': 'text',
                        'text': f'[以下为附件 {label}{media_recovery.NATIVE_SUFFIX}',
                    })
                parts.append(part)
        if parts:
            message['content'] = parts
    if warnings and event_emitter:
        await event_emitter({'type': 'notification', 'data': {
            'type': 'warning', 'content': f'{model["id"]}：' + '；'.join(sorted(warnings)),
        }})
