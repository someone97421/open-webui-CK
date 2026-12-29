"""仅用于主聊天的上游 Responses WebSocket；下游仍消费原有 SSE 事件。"""

import asyncio
import hashlib
import logging
from dataclasses import dataclass
from http.cookies import SimpleCookie

import aiohttp
from fastapi import HTTPException
from multidict import CIMultiDict
from yarl import URL

from open_webui.env import AIOHTTP_CLIENT_SESSION_SSL, AIOHTTP_CLIENT_STREAM_IDLE_TIMEOUT
from open_webui.utils.aws import sign_aws_request
from open_webui.utils.json_codec import JSONCodec
from open_webui.utils.upstream_retry import is_retryable_status

log = logging.getLogger(__name__)


def _encode(value):
    return JSONCodec.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _fingerprint(value):
    data = JSONCodec.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
    return hashlib.sha256(data).digest(), len(data)


@dataclass
class _Connection:
    session: aiohttp.ClientSession
    ws: aiohttp.ClientWebSocketResponse
    previous: str | None = None
    settings: bytes = b''
    prefix: tuple = ()
    reader: asyncio.Task | None = None
    timer: asyncio.TimerHandle | None = None

    async def close(self):
        if self.timer:
            self.timer.cancel()
        if self.reader:
            self.reader.cancel()
            await asyncio.gather(self.reader, return_exceptions=True)
        try:
            await self.ws.close()
        finally:
            await self.session.close()

    async def receive(self):
        read, self.reader = self.reader, None
        async with asyncio.timeout(AIOHTTP_CLIENT_STREAM_IDLE_TIMEOUT or None):
            frame = await (read or self.ws.receive())
        if frame.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
            raise ConnectionError('Responses WebSocket closed')
        try:
            event = JSONCodec.loads(frame.data)
        except (ValueError, TypeError):
            return _failure('Responses WebSocket 事件无效')
        if not isinstance(event, dict) or not isinstance(event.get('type'), str):
            return _failure('Responses WebSocket 事件无效')
        if event['type'] == 'response.done':
            event['type'] = 'response.' + (event.get('response') or {}).get('status', 'completed')
        if event['type'] == 'response.cancelled':
            return _failure('上游取消了 Responses 请求')
        return event


# 只有空闲连接进入池。取出后本次请求独占，平行分支不会互相接收事件。
_idle: dict[bytes, _Connection] = {}


def _expire(key, connection):
    if _idle.get(key) is connection:
        del _idle[key]
        asyncio.create_task(connection.close())


async def close_idle_connections():
    connections = list(_idle.values())
    _idle.clear()
    await asyncio.gather(*(conn.close() for conn in connections))


def _park(key, connection, idle_minutes):
    if old := _idle.get(key):
        _expire(key, old)
    _idle[key] = connection
    # 空闲期继续处理 ping / close；有未认领的数据时不将它误作下一轮的响应。
    connection.reader = asyncio.create_task(connection.ws.receive())
    connection.reader.add_done_callback(lambda task: _expire(key, connection) if connection.reader is task else None)
    if idle_minutes:
        connection.timer = asyncio.get_running_loop().call_later(idle_minutes * 60, _expire, key, connection)


async def _acquire(key, url, headers):
    if conn := _idle.pop(key, None):
        if conn.timer:
            conn.timer.cancel()
            conn.timer = None
        if not conn.ws.closed and not conn.reader.done():
            return conn, True
        await conn.close()
    # 长连接不占用普通 HTTP 连接池的每主机配额，沿用相同代理、SSL 和鉴权策略。
    session = aiohttp.ClientSession(trust_env=True, cookie_jar=aiohttp.DummyCookieJar(), middlewares=(sign_aws_request,))
    try:
        endpoint = URL(url)
        async with asyncio.timeout(10):
            ws = await session.ws_connect(
                endpoint.with_scheme('wss' if endpoint.scheme == 'https' else 'ws'),
                headers=headers, ssl=AIOHTTP_CLIENT_SESSION_SSL, max_msg_size=0,
            )
        return _Connection(session, ws), False
    except BaseException:
        await session.close()
        raise


def _failure(message):
    return {'type': 'response.failed', 'response': {'status': 'failed', 'error': {'message': message}}}


class ResponsesTransport:
    def __init__(self, mode, scope, chat_id, url, headers, cookies, replay, *, idle_minutes=None):
        self.idle_minutes = idle_minutes if type(idle_minutes) is int and idle_minutes in (0, 5, 15, 30, 60) else 30
        self.mode = mode
        self.url = url
        self.headers = CIMultiDict(headers)
        for name in ('Content-Type', 'Content-Length', 'Accept', 'Connection', 'Upgrade', 'Host'):
            self.headers.popall(name, None)
        self.headers.setdefault('OpenAI-Beta', 'responses_websockets=2026-02-06')
        if cookies:
            jar = SimpleCookie(self.headers.get('Cookie', ''))
            jar.load(cookies)
            self.headers['Cookie'] = jar.output(header='', sep=';').strip()
        self.key, _ = _fingerprint([scope, chat_id, url, sorted(self.headers.items())])
        self.replay = replay
        self.transfer = dict(full_bytes=0, sent_bytes=0, full=0, incremental=0, reused=0, fallback=0)

    async def open(self, payload, http):
        try:
            conn, reused = await _acquire(self.key, self.url, self.headers)
        except (aiohttp.ClientError, OSError, TimeoutError) as exc:
            if self.mode != 'auto':
                status = getattr(exc, 'status', None)
                detail = f'HTTP {status}' if status else type(exc).__name__
                # 保留上游拒绝状态；无 HTTP 响应的断线按网关故障交给通用重试。
                code = status if status and status >= 400 else 400 if status else 502
                raise HTTPException(code, f'Responses WebSocket 握手失败：{detail}') from exc
            body = JSONCodec.dumps(payload)
            self.transfer['fallback'] += 1
            size = len(body.encode())
            self.transfer['sent_bytes'] += size
            self.transfer['full_bytes'] += size
            return await http(body)

        self.transfer['reused'] += int(reused)
        response = _EventStream(self, conn)
        try:
            await response.start(payload)
            first = response.first
            if first['type'] in ('error', 'response.failed'):
                error = first.get('error') or (first.get('response') or {}).get('error')
                status = first.get('status') or (error.get('status') if isinstance(error, dict) else None)
                if isinstance(status, int) and is_retryable_status(status):
                    raise HTTPException(status, error or first.get('message') or 'Responses WebSocket 请求失败')
            return response
        except BaseException:
            # 发送后的断线交给本轮共享预算，不能在传输层直接补发 HTTP。
            await response.close()
            raise


class _EventStream:
    """对接现有 stream_wrapper 及媒体拒收处理，使用同一套事件解析、工具循环与用量统计。"""

    status = 200
    headers = {'Content-Type': 'text/event-stream'}
    closed = False

    def __init__(self, transport, conn):
        self.transport = transport
        self.conn = conn
        self.content = self

    async def close(self):
        if not self.closed:
            self.closed = True
            await self.conn.close()

    async def _send(self, data, incremental):
        transfer = self.transport.transfer
        transfer['incremental' if incremental else 'full'] += 1
        transfer['sent_bytes'] += len(data.encode())
        async with asyncio.timeout(AIOHTTP_CLIENT_STREAM_IDLE_TIMEOUT or None):
            await self.conn.ws.send_str(data)
        return await self.conn.receive()

    async def start(self, payload):
        body = {k: v for k, v in payload.items() if k not in ('stream', 'stream_options', 'background')}
        body['type'] = 'response.create'
        body.setdefault('store', False)
        items = body['input']
        self.settings, _ = _fingerprint({k: v for k, v in body.items() if k not in ('input', 'max_output_tokens')})
        self.prefix = tuple(map(_fingerprint, items))
        conn = self.conn
        count = len(conn.prefix)
        previous = conn.previous if (
            conn.settings == self.settings and len(items) > count and self.prefix[:count] == conn.prefix
        ) else None
        # 键排序不改变字节数；增量时按已编码的各项计数，不再拼装整个历史媒体字符串。
        size = len(_encode({**body, 'input': []}).encode()) + max(0, len(items) - 1)
        self.transport.transfer['full_bytes'] += size + sum(length for _, length in self.prefix)
        if previous:
            delta = _encode({**body, 'previous_response_id': previous, 'input': items[count:]})
            self.first = await self._send(delta, True)
            error = self.first.get('error') or (self.first.get('response') or {}).get('error') or self.first
            if not (self.first['type'] in ('error', 'response.failed') and isinstance(error, dict)
                    and error.get('code') == 'previous_response_not_found'):
                return
        self.first = await self._send(_encode(body), False)

    async def iter_chunks(self):
        event = self.first
        response_id = None
        finished = {}
        while True:
            kind = event['type']
            terminal = kind in ('response.completed', 'response.incomplete', 'response.failed', 'error')
            if kind == 'response.created':
                response_id = (event.get('response') or {}).get('id')
            elif kind == 'response.output_item.done' and isinstance(event.get('output_index'), int):
                finished[event['output_index']] = event.get('item')
            if kind == 'response.completed':
                result = event.get('response') or {}
                # 部分中转仅在 output_item.done 返回正文，在完成事件只回填用量。
                response_id = result.get('id') or response_id
                output = result.get('output') or [finished[index] for index in sorted(finished)]
                if response_id and output and result.get('status', 'completed') == 'completed':
                    try:
                        replay = self.transport.replay(output)
                        if replay:
                            self.conn.prefix = self.prefix + tuple(map(_fingerprint, replay))
                            self.conn.settings = self.settings
                            self.conn.previous = response_id
                            self.closed = True
                            _park(self.transport.key, self.conn, self.transport.idle_minutes)
                    except (TypeError, KeyError, ValueError, AttributeError) as exc:
                        log.warning('Responses 输出不可续接，下次发送完整历史：%s', type(exc).__name__)
            yield b'data: ' + _encode(event).encode() + b'\n\n', True
            if terminal:
                return
            event = await self.conn.receive()
