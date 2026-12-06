"""在同一台 Terminal 上交接普通会话的工作区。"""

import asyncio
import base64
import hashlib
import hmac
import json
import posixpath
import re
import time
from urllib.parse import quote, unquote, unquote_plus, urlsplit, urlunsplit

import aiohttp
from fastapi import HTTPException
from sqlalchemy import select

from open_webui.env import AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL, ENABLE_TOOL_SERVERS
from open_webui.models.chat_messages import ChatMessage
from open_webui.models.chats import Chat
from open_webui.models.config import Config
from open_webui.utils.headers import normalize_bearer_token
from open_webui.utils.machines import get_machine_url
from open_webui.utils.project_chat import WorkspaceFileTransfer
from open_webui.utils.projects import PROJECT_PROTOCOL, _direct_workspace_connection, get_project_for_folder, validate_project_terminal


_ROLES = ('user', 'assistant')
_MESSAGE_FIELDS = ('files', 'content', 'output', 'embeds', 'sources', 'meta', 'data', 'context_summary', 'status_history')
_SNAPSHOT = re.compile(r'[0-9a-f]{64}')
_TEXT_LINK = re.compile(
    r'(?P<local>\]\(<?|\b(?:href|src)=["\'])(?=/[^/])'
    r'(?P<path>/(?:[^\s<>"\'`()]+|\([^()\s<>"\'`]*\))+)'
    r'|(?<![\w=:/])(?P<url>(?:https?://|(?:sandbox|file):/|//|/(?:[^/\s<>"\'`()]+/)*api/v1/(?:machines|terminals)/)'
    r'(?:[^\s<>"\'`()]+|\([^()\s<>"\'`]*\))+)',
    re.IGNORECASE,
)
_PROXY_FILE = re.compile(
    r'(?P<base>.*?/api/v1)/(?:machines|terminals)/(?P<machine>[^/]+)'
    r'(?:/chats/(?P<chat>[^/]+))?/files/(?P<endpoint>view|read|serve/.+)\Z'
)
_PATH_QUERY = re.compile(r'(^|&(?:amp;)?)path=([^&]*)')


def _workspace_headers(connection, user, chat_id, owner_id, scope_type, scope_id, operation, *, snapshot=None):
    key = normalize_bearer_token(connection.get('key', ''))
    payload = {
        'v': 2, 'user': user.id, 'chat': chat_id, 'owner': owner_id, 'scope_type': scope_type,
        'scope_id': scope_id, 'operation': operation, 'exp': int(time.time()) + 300,
    }
    if user.role == 'admin':
        payload['admin'] = True
    if snapshot is not None:
        payload['snapshot'] = snapshot
    encoded = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    context = base64.urlsafe_b64encode(encoded).decode('ascii').rstrip('=')
    signature = hmac.new(
        key.encode('utf-8'), PROJECT_PROTOCOL.encode() + b'\0' + context.encode('ascii'), hashlib.sha256,
    ).hexdigest()
    return {
        'Authorization': f'Bearer {key}', 'X-User-Id': user.id, 'X-Session-Id': chat_id,
        'X-Workspace-Context': context, 'X-Workspace-Signature': signature,
    }


async def _workspace_request(connection, method, path, headers, action):
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120, connect=5), trust_env=True) as session:
            async with session.request(
                method, f'{get_machine_url(connection)}{path}', headers=headers,
                ssl=AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL, allow_redirects=False,
            ) as response:
                if response.status in (404, 405):
                    raise HTTPException(409, f'当前 Terminal 不支持{action}聊天工作区，原会话已保留')
                if response.status == 409:
                    raise HTTPException(409, f'Terminal 工作区有冲突或仍在使用，未完成{action}，原会话已保留')
                if response.status != 200:
                    raise HTTPException(503, f'Terminal 未完成{action}聊天工作区，原会话已保留')
                result = await response.json()
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        raise HTTPException(503, f'未收到 Terminal 的{action}回执，原会话已保留') from exc
    if not isinstance(result, dict):
        raise HTTPException(502, f'Terminal 的{action}回执无效，原会话已保留')
    return result


def _workspace_import_receipt(receipt):
    source, destination = receipt.get('source'), receipt.get('destination')
    copied, snapshot = receipt.get('copied'), receipt.get('snapshot')
    if (
        type(copied) is not bool
        or (copied and (not isinstance(snapshot, str) or not _SNAPSHOT.fullmatch(snapshot)))
        or any(
            not isinstance(root, str) or not root.startswith('/') or root.startswith('//') or root == '/'
            or '\x00' in root or posixpath.normpath(root) != root
            for root in (source, destination)
        )
        or source == destination
        or source.startswith(destination + '/') or destination.startswith(source + '/')
    ):
        raise HTTPException(502, 'Terminal 的聊天工作区导入回执无效，原会话已保留')
    return source, destination, snapshot if copied else None


class _WorkspaceReferences:
    def __init__(self, source, destination, terminal_id, chat_id, webui_url, terminal_url):
        self.source, self.destination = source, destination
        self.terminal_id, self.chat_id = terminal_id, chat_id
        self.webui = urlsplit(webui_url)
        self.terminal = urlsplit(terminal_url)
        self.transfers = {}

    def path(self, value):
        if not isinstance(value, str) or not value.startswith('/'):
            return None
        path = posixpath.normpath(value)
        if path != self.source and not path.startswith(self.source + '/'):
            return None
        destination = self.destination + path[len(self.source):]
        if value not in self.transfers:
            self.transfers[value] = WorkspaceFileTransfer(machine_id=self.terminal_id, source=value, path=destination)
        return destination

    def url(self, value, *, local=False):
        try:
            parsed = urlsplit(value)
        except ValueError:
            return value
        if not parsed.netloc and (parsed.scheme in ('sandbox', 'file') or (local and not parsed.scheme)):
            if path := self.path(unquote(parsed.path)):
                return urlunsplit(parsed._replace(path=quote(path, safe='/')))
        proxy = None
        if (not parsed.scheme and not parsed.netloc) or (
            parsed.netloc == self.webui.netloc and parsed.scheme in ('', self.webui.scheme)
        ):
            proxy = _PROXY_FILE.fullmatch(parsed.path)
        if proxy:
            if proxy['chat'] and unquote(proxy['chat']) != self.chat_id:
                return value
            machine = unquote(proxy['machine'])
            endpoint = proxy['endpoint']
            base = proxy['base']
        elif parsed.netloc == self.terminal.netloc and parsed.scheme in ('', self.terminal.scheme):
            prefix = self.terminal.path.rstrip('/') + '/files/'
            if not parsed.path.startswith(prefix):
                return value
            machine = self.terminal_id
            endpoint = parsed.path[len(prefix):]
            base = self.webui.path.rstrip('/') + '/api/v1'
            parsed = parsed._replace(scheme='', netloc='')
        else:
            return value

        query = parsed.query
        if endpoint.startswith('serve/'):
            if not (path := self.path('/' + unquote(endpoint[len('serve/'):]).lstrip('/'))):
                return value
            endpoint = 'serve' + quote(path, safe='/')
        elif endpoint in ('view', 'read') and (match := _PATH_QUERY.search(query)):
            if not (path := self.path(unquote_plus(match[2]))):
                return value
            query = query[:match.start(2)] + quote(path, safe='') + query[match.end(2):]
        else:
            return value
        if machine != self.terminal_id:
            raise HTTPException(409, '会话文件引用了另一台 Terminal，不能完整导入；原会话已保留')
        route = f'{base}/machines/{quote(machine, safe="")}/chats/{quote(self.chat_id, safe="")}/files/{endpoint}'
        return urlunsplit(parsed._replace(path=route, query=query))

    def text(self, value):
        def replace(match):
            if match['local']:
                return match['local'] + self.url(match['path'], local=True)
            return self.url(match['url'])

        return _TEXT_LINK.sub(replace, value)

    def file(self, value):
        if any(value.get(key) not in (None, '', self.terminal_id, self.terminal.geturl()) for key in (
            'machine_id', 'terminal_id', 'machine_selector', 'terminal_selector', 'machine_url', 'terminal_url',
        )):
            raise HTTPException(409, '会话文件引用了另一台 Terminal，不能完整导入；原会话已保留')

        mapped = {**value}
        filesystem = value.get('type') == 'filesystem'
        for key in ('path', 'full_path', 'id', 'url') if filesystem else ('path', 'full_path'):
            if key in value and (path := self.path(value[key])):
                mapped[key] = path
        # display_file 同时存储用户传给工具的相对路径和解析后的完整路径。
        path = value.get('path')
        if isinstance(path, str) and not path.startswith('/') and mapped.get('full_path') != value.get('full_path'):
            mapped['path'] = mapped['full_path']
        if filesystem and isinstance(nested := value.get('file'), dict) and (path := self.path(nested.get('path'))):
            mapped['file'] = {**nested, 'path': path}
        if filesystem and mapped != value:
            mapped.update(machine_id=self.terminal_id, session_id=self.chat_id)
        return mapped

    def walk(self, value, *, serialized=False):
        if isinstance(value, str):
            if serialized and value.lstrip().startswith(('{', '[')):
                try:
                    decoded = json.loads(value)
                except ValueError:
                    pass
                else:
                    updated = self.walk(decoded, serialized=True)
                    return json.dumps(updated, ensure_ascii=False) if updated != decoded else value
            return self.text(value)
        if isinstance(value, list):
            return [self.walk(item, serialized=serialized) for item in value]
        if not isinstance(value, dict):
            return value
        if value.get('type') == 'filesystem' or (value.get('type') == 'file' and value.get('source') == 'open_terminal'):
            # 其他聊天的引用继续用其原有会话身份读取。
            if value.get('session_id') not in (None, '', self.chat_id):
                return value
            value = self.file(value)
        return {key: self.walk(item, serialized=serialized) for key, item in value.items()}

    def message(self, message):
        if not isinstance(message, dict) or message.get('role') not in _ROLES:
            return message
        return {
            key: self.walk(value, serialized=key != 'content') if key not in ('id', 'parentId', 'childrenIds') else value
            for key, value in message.items()
        }

    def body(self, body):
        result = dict(body)
        if 'files' in body:
            result['files'] = self.walk(body['files'])
        if isinstance(history := body.get('history'), dict) and isinstance(messages := history.get('messages'), dict):
            result['history'] = {**history, 'messages': {key: self.message(msg) for key, msg in messages.items()}}
        if isinstance(messages := body.get('messages'), list):
            result['messages'] = [self.message(msg) for msg in messages]
        return result


async def import_chat_workspace(
    request, user, chat, project_id, terminal_id, *, new_project, db,
) -> tuple[dict, list[WorkspaceFileTransfer], str | None]:
    """调用方须先锁定源会话、校验目标项目权限，最后提交聊天正文及本函数修改的消息。"""
    meta = chat.meta or {}
    if chat.user_id != user.id:
        raise HTTPException(404, '会话不存在或不属于当前账号')
    if (
        meta.get('workspace_engine') != 'terminal' or not (source_terminal := meta.get('workspace_terminal_id'))
        or meta.get('internal') or (chat.folder_id and await get_project_for_folder(chat.folder_id))
    ):
        raise HTTPException(409, '仅能导入已绑定 Terminal 的普通聊天工作区')
    if source_terminal != terminal_id:
        raise HTTPException(409, '不能跨 Terminal 导入聊天工作区，请使用原 Terminal；原会话和文件已保留')
    connection = await validate_project_terminal(request, user, terminal_id)
    headers = _workspace_headers(
        connection, user, chat.id, chat.user_id, 'project', project_id, 'promote-chat' if new_project else 'import-chat',
    )
    receipt = await _workspace_request(connection, 'POST', '/api/workspace/import-chat', headers, '导入')
    source, destination, snapshot = _workspace_import_receipt(receipt)
    paths = _WorkspaceReferences(source, destination, terminal_id, chat.id, str(request.base_url), get_machine_url(connection))
    body = paths.body(chat.chat)
    rows = await db.scalars(
        select(ChatMessage).where(ChatMessage.chat_id == chat.id, ChatMessage.role.in_(_ROLES)).with_for_update()
    )
    changes = []
    for row in rows:
        for field in _MESSAGE_FIELDS:
            original = getattr(row, field)
            updated = paths.walk(original, serialized=field != 'content')
            if updated != original:
                changes.append((row, field, updated))
    if snapshot is None:
        # Terminal 可确认源目录从未创建；已有文件或旧路径引用时，不能把缺失当成空目录。
        if chat.chat.get('workspace_has_files') or paths.transfers:
            raise HTTPException(409, 'Terminal 未找到源聊天工作区，原会话和文件引用已保留')
        return body, [], None
    paths.path(source)  # 草稿不在数据库中；根目录映射可用于调整尚未发送的附件。
    for row, field, updated in changes:
        setattr(row, field, updated)
    return body, list(paths.transfers.values()), snapshot


async def delete_chat_workspace(request, user, chat_id, owner_id, terminal_id, *, snapshot: str | None = None) -> bool:
    """删除隔离工作区；调用方只能在确认回执后删除数据库记录。"""
    if user.id != owner_id and user.role != 'admin':
        raise HTTPException(404, '会话不存在或不属于当前账号')
    if snapshot is not None and (not isinstance(snapshot, str) or not _SNAPSHOT.fullmatch(snapshot)):
        raise HTTPException(409, '聊天工作区快照无效，原会话已保留')
    connections = await Config.get('machines.connections', []) or []
    connection = next((entry for entry in connections if entry.get('id') == terminal_id), None)
    if not ENABLE_TOOL_SERVERS or not connection or not _direct_workspace_connection(connection):
        raise HTTPException(409, '请恢复该聊天原有的直连 Terminal 配置后重试删除')
    headers = _workspace_headers(connection, user, chat_id, owner_id, 'chat', chat_id, 'delete-chat', snapshot=snapshot)
    result = await _workspace_request(connection, 'DELETE', '/api/workspace', headers, '删除')
    if result.get('deleted') is not True or result.get('chat_id') != chat_id:
        raise HTTPException(502, 'Terminal 未确认聊天工作区已删除，原会话已保留')
    return True


async def cleanup_before_chat_delete(request, user, chat):
    meta = chat.meta or {}
    if terminal_id := meta.get('workspace_cleanup_terminal_id'):
        await delete_chat_workspace(request, user, chat.id, chat.user_id, terminal_id, snapshot=meta['workspace_cleanup_snapshot'])
    elif meta.get('workspace_engine') == 'terminal' and meta.get('workspace_active'):
        await delete_chat_workspace(request, user, chat.id, chat.user_id, meta['workspace_terminal_id'])


async def cleanup_chat_workspaces(request, user, db, *filters):
    chats = await db.scalars(select(Chat).where(*filters, (
        Chat.meta['workspace_active'].as_boolean().is_(True)
        | Chat.meta['workspace_cleanup_terminal_id'].as_string().is_not(None)
    )))
    for chat in chats:
        await cleanup_before_chat_delete(request, user, chat)
