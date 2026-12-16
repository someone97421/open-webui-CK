"""项目归属解析与 Terminal 能力校验。"""

import asyncio
import hashlib
import json
import time

import aiohttp
from fastapi import HTTPException
from open_webui.env import AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL, ENABLE_TOOL_SERVERS
from open_webui.models.config import Config
from open_webui.models.folders import Folders
from open_webui.models.groups import Groups
from open_webui.utils.access_control import has_connection_access
from open_webui.utils.headers import normalize_bearer_token

PROJECT_PROTOCOL = 'open-terminal/workspace/v2'


def project_config(folder) -> dict | None:
    data = folder.get('data') if isinstance(folder, dict) else folder.data if folder else None
    value = (data or {}).get('project')
    if value is None:
        return None
    if (
        not isinstance(value, dict) or type(value.get('version')) is not int or value['version'] != 1
        or not isinstance(value.get('terminal_id'), str) or not value['terminal_id'].strip()
        or type(value.get('archived', False)) is not bool
    ):
        raise HTTPException(status_code=409, detail='项目配置无效，请检查 Terminal 绑定')
    return {
        'version': 1, 'terminal_id': value['terminal_id'], 'archived': value.get('archived', False),
        **({'deleting': True} if value.get('deleting') is True else {}),
    }


async def get_project_for_folder(folder_id: str | None):
    seen = set()
    while folder_id:
        if folder_id in seen:
            raise HTTPException(status_code=409, detail='项目目录存在循环归属')
        seen.add(folder_id)
        folder = await Folders.get_folder_by_id(folder_id)
        if not folder:
            return None
        if project_config(folder):
            return folder
        folder_id = folder.parent_id
    return None


async def require_project_access(user, project, *, writable=True, allow_archived=False):
    config = project_config(project)
    if not config or (project.user_id != user.id and user.role != 'admin'):
        raise HTTPException(status_code=404, detail='项目不存在或不可访问')
    if config.get('deleting'):
        raise HTTPException(status_code=409, detail='项目正在删除；清理失败时请重试删除')
    if config['archived'] and not allow_archived:
        raise HTTPException(status_code=409, detail='项目已归档，请先恢复项目')
    return config


def _direct_workspace_connection(connection):
    from open_webui.utils.machines import is_terminal_orchestrator

    return (not is_terminal_orchestrator(connection) and not connection.get('policy_id')
            and connection.get('auth_type', 'bearer') == 'bearer' and normalize_bearer_token(connection.get('key', '')))


async def validate_project_terminal(request, user, terminal_id: str) -> dict:
    from open_webui.utils.tools import build_tool_server_headers

    connections = await Config.get('machines.connections', []) or []
    connection = next((item for item in connections if item.get('id') == terminal_id), None)
    if not ENABLE_TOOL_SERVERS or not connection or not connection.get('enabled', True):
        raise HTTPException(status_code=409, detail='项目绑定的 Terminal 不可用')
    group_ids = {group.id for group in await Groups.get_groups_by_member_id(user.id, include_inherited=True)}
    if not await has_connection_access(user, connection, group_ids):
        raise HTTPException(status_code=403, detail='无权使用项目绑定的 Terminal')
    if not _direct_workspace_connection(connection):
        raise HTTPException(status_code=409, detail='项目需要使用 Bearer 密钥的直连 Open Terminal')
    headers, cookies = await build_tool_server_headers(connection, request, user)
    # 自定义请求头和转发的 Cookie 可能随用户变化，不能跨凭据复用探测。
    fingerprint = hashlib.sha256(json.dumps((connection, headers, cookies), sort_keys=True, default=str).encode()).hexdigest()
    cache = getattr(request.app.state, 'PROJECT_TERMINAL_CAPABILITIES', None)
    if cache is None:
        cache = request.app.state.PROJECT_TERMINAL_CAPABILITIES = {}
    key = (terminal_id, fingerprint)
    now = time.monotonic()
    expires, task = cache.get(key, (0, None))
    if expires > now:
        return connection
    if task is None:
        for stale in [k for k, (until, pending) in cache.items() if pending is None and until <= now]:
            del cache[stale]
        task = asyncio.create_task(_probe_project_terminal(connection, headers, cookies))
        cache[key] = (0, task)

        def finish(done):
            # 等待者可能已全部取消；旧配置的迟到结果不能覆盖新探测。
            success = not done.cancelled() and done.exception() is None
            if cache.get(key) == (0, done):
                if success:
                    cache[key] = (time.monotonic() + 30, None)
                else:
                    del cache[key]

        task.add_done_callback(finish)
    await asyncio.shield(task)
    return connection


async def _probe_project_terminal(connection, headers, cookies):
    from open_webui.utils.machines import get_machine_url

    url = f'{get_machine_url(connection)}/api/config'
    async with aiohttp.ClientSession(trust_env=True) as session:
        # 给慢启动留足时间，仅超时后再试一次，不重复发送已明确失败的请求。
        for seconds in (8, 12):
            try:
                async with session.get(
                    url, headers=headers, cookies=cookies, timeout=aiohttp.ClientTimeout(total=seconds),
                    ssl=AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL, allow_redirects=False,
                ) as response:
                    if response.status != 200:
                        reason = '认证或权限不足' if response.status in (401, 403) else '读取工作区能力失败'
                        raise HTTPException(status_code=409, detail=f'项目 Terminal {reason}（HTTP {response.status}）')
                    data = await response.json()
                    break
            except asyncio.TimeoutError:
                continue
            except aiohttp.InvalidURL as exc:
                raise HTTPException(status_code=409, detail='项目 Terminal 连接地址无效') from exc
            except (aiohttp.ContentTypeError, ValueError) as exc:
                raise HTTPException(status_code=409, detail='项目 Terminal 返回的配置不是有效 JSON') from exc
            except aiohttp.ClientError as exc:
                raise HTTPException(status_code=409, detail='项目 Terminal 网络连接失败，请检查地址和网络') from exc
        else:
            raise HTTPException(status_code=409, detail='项目 Terminal 工作区能力探测两次超时，请稍后重试')
    features = data.get('features') if isinstance(data, dict) else None
    context = data.get('workspace_context') if isinstance(data, dict) else None
    if (
        not isinstance(features, dict) or not isinstance(context, dict)
        or not features.get('workspace_isolation') or not features.get('project_workspaces')
        or not isinstance(context.get('protocols'), list) or PROJECT_PROTOCOL not in context['protocols']
        or not isinstance(context.get('scopes'), list) or 'project' not in context['scopes']
    ):
        raise HTTPException(status_code=409, detail='请升级并启用 Terminal 的项目工作区隔离（v2）')


async def new_chat_workspace(request, user, folder_id=None, preferred=None):
    """固定普通聊天的连接；在线能力在首次实际使用时校验。"""
    engine = (user.settings.ui or {}).get('chatWorkspaceEngine') if user.settings else None
    if engine is None:
        engine = await Config.get('chat.workspace_engine')
    if engine != 'terminal' or (folder_id and await get_project_for_folder(folder_id)):
        return {}
    connections = await Config.get('machines.connections', []) or []
    group_ids = {group.id for group in await Groups.get_groups_by_member_id(user.id, include_inherited=True)}
    for connection in sorted(connections, key=lambda c: c.get('id') != preferred):
        if (connection.get('id') and connection.get('enabled', True) and _direct_workspace_connection(connection)
                and (connection.get('contexts') or {}).get('chat', True)
                and await has_connection_access(user, connection, group_ids)):
            return {'workspace_engine': 'terminal', 'workspace_terminal_id': connection['id']}
    return {'workspace_engine': 'terminal'}
