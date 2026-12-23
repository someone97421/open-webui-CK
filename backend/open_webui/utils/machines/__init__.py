"""Machine API 与 Terminal 工作区的共享连接实现。"""

import asyncio
import logging
import mimetypes
import ntpath
import posixpath
from pathlib import Path
from uuid import uuid4
from urllib.parse import quote, unquote

import aiohttp

from fastapi import HTTPException

from open_webui.env import AIOHTTP_CLIENT_SESSION_SSL, AIOHTTP_CLIENT_TIMEOUT_MACHINE, ENABLE_TOOL_SERVERS
from open_webui.utils.headers import bearer_auth_header
from open_webui.utils.chat_id import is_saved_chat_id
from open_webui.utils.terminal_identity import prepare_terminal_identity, terminal_identity_headers
from open_webui.utils.terminal_client import get_machine_client, get_machine_connections
from open_webui.utils.skill_files import (
    SKILL_CONTENT_MAX_CHARS,
    bounded_skill_manifest,
    format_skill_content,
    skill_content_page,
    skill_overview,
)
from open_webui.utils.session_pool import get_session

TERMINAL_CHAT_UPLOAD_MODES = {'default', 'filesystem'}
MAX_AGENTS_MD_BYTES = 32 * 1024

log = logging.getLogger(__name__)


LEGACY_KEYS = {'machine_id': 'terminal_id', 'machineId': 'terminalId'}
MACHINE = 'machine'
LEGACY_MACHINE = 'terminal'
MACHINE_PREFIX = 'machine:'
LEGACY_MACHINE_PREFIX = 'terminal:'


def machine_id_of(data, key: str = 'machine_id'):
    if not isinstance(data, dict):
        return None
    return (data[key] if key in data else data.get(LEGACY_KEYS[key])) or None


def normalize_machine_id(data, key: str = 'machine_id'):
    if isinstance(data, dict) and LEGACY_KEYS[key] in data:
        data.setdefault(key, data.pop(LEGACY_KEYS[key]))
    return data


def is_machine(value) -> bool:
    return value in (MACHINE, LEGACY_MACHINE)


def normalize_machine_type(value):
    return MACHINE if value == LEGACY_MACHINE else value


def is_machine_ref(value) -> bool:
    return isinstance(value, str) and value.startswith((MACHINE_PREFIX, LEGACY_MACHINE_PREFIX))


def strip_machine_prefix(value: str) -> str:
    for prefix in (MACHINE_PREFIX, LEGACY_MACHINE_PREFIX):
        if value.startswith(prefix):
            return value[len(prefix) :]
    return value


def automation_machine_of(data) -> dict:
    if not isinstance(data, dict):
        return {}
    return data.get('machine', data.get('terminal')) or {}


async def notify_machines_changed(user_ids) -> None:
    from open_webui.socket.main import emit_to_users

    await emit_to_users('events', {'data': {'type': 'machines:changed'}}, list(user_ids))


def is_terminal_orchestrator(connection: dict) -> bool:
    return connection.get('server_type') == 'orchestrator'


def get_terminal_server_url(connection: dict) -> str:
    url = str(connection.get('url') or '').rstrip('/')
    return url if url.startswith(('http://', 'https://')) else ''


def terminal_chat_uploads(connection: dict) -> str:
    """Return normalized main-chat upload behavior for this connection."""
    value = (connection.get('config') or {}).get('chat_uploads')
    return value if value in TERMINAL_CHAT_UPLOAD_MODES else 'default'


async def server_request(connection, path, *, method='GET', body=None, params=None):
    if not connection.get('key'):
        raise HTTPException(503, 'A Terminals server key is required')
    base_url = get_terminal_server_url(connection)
    if not base_url:
        raise HTTPException(503, 'Terminal URL not configured')
    url = base_url + '/' + path.lstrip('/')
    try:
        session = await get_session()
        async with session.request(
            method,
            url,
            headers=bearer_auth_header(connection['key']),
            json=body,
            params=params,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=180),
        ) as response:
            if response.status >= 300:
                try:
                    detail = (await response.json()).get('detail', 'Terminals request failed')
                except Exception:
                    detail = 'Terminals request failed'
                raise HTTPException(response.status if response.status >= 400 else 502, detail)
            return await response.json()
    except (aiohttp.ClientError, asyncio.TimeoutError):
        raise HTTPException(503, 'Terminals is unavailable')


async def get_connection(user, connection_id):
    from open_webui.utils.access_control import has_connection_access

    if not ENABLE_TOOL_SERVERS:
        raise HTTPException(403, 'Tool servers are disabled')
    connections = await get_machine_connections(user, include_templates=False)
    connection = next((c for c in connections if c.get('id') == connection_id), None)
    if not connection or not connection.get('enabled', True) or connection.get('server_type') != 'orchestrator':
        raise HTTPException(404, 'Managed terminal connection not found')
    if not await has_connection_access(user, connection) and not await has_connection_write_access(user, connection):
        raise HTTPException(403, 'Terminal connection access denied')
    return connection


async def has_connection_write_access(user, connection, user_group_ids=None):
    from open_webui.models.groups import Groups
    from open_webui.utils.access_control import has_access

    from open_webui.config import BYPASS_ADMIN_ACCESS_CONTROL

    if user.role == 'admin' and (
        BYPASS_ADMIN_ACCESS_CONTROL or not (connection.get('config') or {}).get('access_grants')
    ):
        return True
    if user_group_ids is None:
        user_group_ids = {g.id for g in await Groups.get_groups_by_member_id(user.id, include_inherited=True)}
    return await has_access(user.id, 'write', (connection.get('config') or {}).get('access_grants', []), user_group_ids)


def template_terminal_id(connection_id, template_id):
    return f'template:{connection_id}:{quote(template_id, safe="")}'


async def has_terminal_write_access(user, terminal_id):
    """Write access to a terminal's connection, the right that lists, restarts and deletes its instances."""
    if not terminal_id.startswith('template:'):
        return False
    connection_id, _ = split_template_id(terminal_id)
    return await has_connection_write_access(user, await get_connection(user, connection_id))


async def has_machine_access(principal_type: str, principal_id: str, machine_id: str) -> bool:
    from open_webui.config import BYPASS_ADMIN_ACCESS_CONTROL
    from open_webui.models.groups import Groups
    from open_webui.models.access_grants import AccessGrants
    from open_webui.models.config import Config
    from open_webui.models.users import Users
    from open_webui.utils.access_control import has_access

    # 共享提示只读授权，不启动目标用户的终端实例。
    user_id, groups, admin = '', {principal_id}, False
    if principal_type == 'user':
        user = await Users.get_user_by_id(principal_id)
        if not user:
            return False
        admin = user.role == 'admin'
        if admin and BYPASS_ADMIN_ACCESS_CONTROL:
            return True
        user_id = user.id
        groups = {g.id for g in await Groups.get_groups_by_member_id(user_id, include_inherited=True)}

    template = machine_id.startswith('template:')
    connection_id = split_template_id(machine_id)[0] if template else machine_id
    connections = await Config.get('machines.connections', []) or []
    connection = next((c for c in connections if c.get('id') == connection_id and c.get('enabled', True)), None)
    if not connection:
        return False
    grants = (connection.get('config') or {}).get('access_grants', [])
    if not grants:
        return admin
    if template and await has_access(user_id, 'write', grants, groups):
        return True
    if not await has_access(user_id, 'read', grants, groups):
        return False
    return not template or machine_id in await AccessGrants.get_accessible_resource_ids(
        user_id=user_id, resource_type='machine', resource_ids=[machine_id], user_group_ids=groups
    )


def split_template_id(terminal_id):
    if not terminal_id.startswith('template:'):
        raise HTTPException(400, 'Invalid template terminal ID')
    connection_id, separator, encoded = terminal_id.removeprefix('template:').rpartition(':')
    template_id = unquote(encoded)
    if (
        not separator
        or not connection_id
        or not template_id
        or template_terminal_id(connection_id, template_id) != terminal_id
    ):
        raise HTTPException(400, 'Invalid template terminal ID')
    return connection_id, template_id


async def require_terminal_access(user, terminal_id):
    from open_webui.models.access_grants import AccessGrants
    from open_webui.config import BYPASS_ADMIN_ACCESS_CONTROL

    if user.role == 'admin' and BYPASS_ADMIN_ACCESS_CONTROL:
        return
    if await AccessGrants.has_access(user.id, 'machine', terminal_id, 'read'):
        return
    raise HTTPException(403, 'Terminal access denied')


async def template_connection(user, terminal_id, permission='read'):
    connection_id, template_id = split_template_id(terminal_id)
    connection = await get_connection(user, connection_id)
    if not await has_connection_write_access(user, connection):
        if permission == 'write':
            raise HTTPException(403, 'Terminal connection write access required')
        await require_terminal_access(user, terminal_id)
    template = await server_request(connection, f'api/v1/terminals/templates/{quote(template_id, safe="")}')
    return connection, template


async def list_template_connections(user, connections):
    from open_webui.models.access_grants import AccessGrants
    from open_webui.models.groups import Groups
    from open_webui.models.users import UserModel
    from open_webui.utils.access_control import has_connection_access

    if not isinstance(user, UserModel):
        user = UserModel(**user)
    group_ids = {group.id for group in await Groups.get_groups_by_member_id(user.id, include_inherited=True)}
    result = []
    for connection in connections:
        if connection.get('server_type') != 'orchestrator' or not connection.get('enabled', True):
            continue
        writable = await has_connection_write_access(user, connection, group_ids)
        if not writable and not await has_connection_access(user, connection, group_ids):
            continue
        try:
            templates = await server_request(connection, 'api/v1/terminals/templates')
        except HTTPException as exc:
            log.warning('Cannot list templates for connection %s: HTTP %s', connection['id'], exc.status_code)
            continue
        selectors = [template_terminal_id(connection['id'], template['id']) for template in templates]
        readable = (
            set(selectors)
            if writable
            else await AccessGrants.get_accessible_resource_ids(
                user_id=user.id,
                resource_type='machine',
                resource_ids=selectors,
                permission='read',
                user_group_ids=group_ids,
            )
        )
        for template, selector in zip(templates, selectors):
            if selector not in readable:
                continue
            data = template.get('data') or {}
            result.append(
                {
                    **connection,
                    'id': selector,
                    'name': data.get('name') or template['id'],
                    'template_id': template['id'],
                    'scope': data.get('scope'),
                    'auth_type': 'bearer',
                }
            )
    return result


class MissingTerminalContext(HTTPException):
    def __init__(self, scope):
        detail = 'This terminal requires a saved chat' if scope == 'chat' else f'This terminal requires a {scope}'
        super().__init__(409, detail)


def get_terminal_context(template, user_id, metadata=None):
    """Validate a template's scope and return context for its environment."""
    metadata = metadata or {}
    scope = (template.get('data') or {}).get('scope')
    if scope not in (None, 'user', 'chat', 'model'):
        raise HTTPException(422, 'Invalid template scope')
    chat_id = metadata.get('chat_id')
    model_id = metadata.get('model_id') or metadata.get('model')
    if scope == 'chat' and not is_saved_chat_id(chat_id):
        raise MissingTerminalContext(scope)
    if scope == 'model' and not model_id:
        raise MissingTerminalContext(scope)
    return {
        'user_id': user_id,
        'chat_id': chat_id if is_saved_chat_id(chat_id) else None,
        'model_id': model_id if scope == 'model' else None,
    }


async def require_model_access(user, model_id, terminal_id, request=None):
    if not model_id:
        raise MissingTerminalContext('model')
    from open_webui.models.models import Models
    from open_webui.utils.models import check_model_access, get_all_models, get_filtered_models

    if request is not None:
        models = await get_all_models(request, user=user)
        permitted = await get_filtered_models(models, user)
        if not any(model['id'] == model_id for model in permitted):
            raise HTTPException(403, 'Model access denied')
    else:
        row = await Models.get_model_by_id(model_id)
        if row is None:
            raise HTTPException(403, 'Model not found')
        try:
            await check_model_access(user, {'id': model_id}, row)
        except Exception as exc:
            raise HTTPException(403, 'Model access denied') from exc


def terminal_headers(connection):
    """Only consumes context produced by find_terminal_connection, never browser headers."""
    if not connection.get('template_id'):
        return {'X-User-Id': connection['instance_user_id']} if connection.get('instance_user_id') else {}
    context = connection['terminal_context']
    headers = {
        'X-Machine-Template-Id': connection['template_id'],
        'X-User-Id': context['user_id'],
    }
    if context.get('chat_id'):
        headers['X-Machine-Chat-Id'] = context['chat_id']
    if context.get('model_id'):
        headers['X-Machine-Model-Id'] = context['model_id']
    return headers


async def find_terminal_connection(user, terminal_id, metadata=None, request=None):
    from open_webui.models.chats import Chats
    from open_webui.utils.auth import get_verified_user_by_id
    from open_webui.utils.access_control import has_connection_access
    from open_webui.utils.terminal_client import get_terminal_connections

    if not ENABLE_TOOL_SERVERS:
        raise HTTPException(403, 'Tool servers are disabled')
    user_id = user['id'] if isinstance(user, dict) else user.id
    user = await get_verified_user_by_id(user_id)
    if user is None:
        raise HTTPException(403, 'Machine access denied')
    metadata = dict(metadata or {})

    async def find_instance_user_connection(instance_user_id):
        # Another person's instance is reached as they would reach it, by whoever manages the terminal.
        instance_user = (
            await get_verified_user_by_id(instance_user_id) if await has_terminal_write_access(user, terminal_id) else None
        )
        if instance_user is None:
            raise HTTPException(403, 'Instance access denied')
        connection = await find_terminal_connection(instance_user, terminal_id, metadata, request=request)
        return connection and {'instance_user_id': instance_user.id, **connection}

    instance_user_id = metadata.pop('instance_user_id', None)
    if instance_user_id and instance_user_id != user.id:
        return await find_instance_user_connection(instance_user_id)
    chat = None
    shared_session = None
    instance_user = user
    chat_id = metadata.get('chat_id')
    if chat_id and is_saved_chat_id(chat_id):
        chat = await Chats.get_accessible_chat_by_id(chat_id, user, permission='write')
        if chat is None:
            other = await Chats.get_chat_by_id(chat_id)
            if other is None or not await has_terminal_write_access(user, terminal_id):
                raise HTTPException(403, 'Chat access denied')
            return await find_instance_user_connection(other.user_id)
        if chat.meta.get('internal') is True and chat.meta.get('type') == 'subagent':
            # A sub-agent shares the instance and files of its parent chat.
            metadata['chat_id'] = chat.meta.get('parent_chat_id')
            return await find_terminal_connection(user, terminal_id, metadata, request=request)

    def authorized_connection(connection):
        if shared_session:
            connection = {**connection, 'instance_user_id': instance_user.id}
        return connection

    if not terminal_id.startswith('template:'):
        connections = await get_terminal_connections(instance_user, include_templates=False)
        connection = next((c for c in connections if c.get('id') == terminal_id), None)
        if (
            not connection
            or not connection.get('enabled', True)
            or not await has_connection_access(instance_user, connection)
        ):
            return None
        if is_terminal_orchestrator(connection):
            raise HTTPException(409, 'Select a terminal template')
        return authorized_connection(connection)

    connection_id, template_id = split_template_id(terminal_id)
    connection = await get_connection(instance_user, connection_id)
    template = await server_request(connection, f'api/v1/terminals/templates/{quote(template_id, safe="")}')
    scope = (template.get('data') or {}).get('scope')

    if chat and not shared_session:
        stored = machine_id_of(chat.chat)
        if chat.user_id != user.id and stored != terminal_id:
            raise HTTPException(403, 'Use the terminal selected by the chat owner')
        if stored and stored != terminal_id:
            raise HTTPException(409, 'Chat terminal selection changed; refresh the chat')

    principal = instance_user
    if not shared_session and scope == 'chat' and chat:
        owner = user if chat.user_id == user.id else await get_verified_user_by_id(chat.user_id)
        if owner is None:
            raise HTTPException(403, 'Chat owner is unavailable')
        if (
            owner.id != instance_user.id
            and not await has_connection_access(owner, connection)
            and not await has_connection_write_access(owner, connection)
        ):
            raise HTTPException(403, 'Terminal connection access denied')
        principal = owner
    elif (
        scope == 'chat'
        and chat
        and chat.user_id not in (user.id, instance_user.id)
        and not await get_verified_user_by_id(chat.user_id)
    ):
        raise HTTPException(403, 'Chat owner is unavailable')
    if not await has_connection_write_access(principal, connection):
        await require_terminal_access(principal, terminal_id)

    context = get_terminal_context(template, instance_user.id, metadata)
    if scope == 'model':
        await require_model_access(instance_user, context['model_id'], terminal_id, request)
    if metadata.get('automation_id'):
        from open_webui.models.automations import Automations

        automation = await Automations.get_by_id(metadata['automation_id'])
        if not automation or automation.user_id != user.id:
            raise HTTPException(403, 'Automation terminal access denied')
    return authorized_connection(
        {
            **connection,
            'id': terminal_id,
            'name': (template.get('data') or {}).get('name') or template_id,
            'template_id': template_id,
            'scope': scope,
            'auth_type': 'bearer',
            'terminal_context': context,
            'machine_context': context,
        }
    )


async def resolve_terminal_connection(request, user, metadata):
    prepared = await prepare_terminal_connection(request, user, metadata)
    if prepared:
        connection, headers, cookies = prepared
        return connection, headers(), cookies
    return None


async def prepare_terminal_connection(request, user, metadata):
    """Resolve an authorized backend connection and trusted instance headers."""
    metadata = metadata or {}
    terminal_id = machine_id_of(metadata)
    if not ENABLE_TOOL_SERVERS or not terminal_id:
        return None
    from open_webui.models.users import UserModel
    from open_webui.utils.tools import build_tool_server_headers

    user_model = user if isinstance(user, UserModel) else UserModel(**user)
    connection = await find_terminal_connection(user_model, terminal_id, metadata, request=request)

    if connection:
        headers, cookies = await build_tool_server_headers(
            connection,
            request,
            user_model,
            metadata=metadata,
        )
        headers.update(terminal_headers(connection))
        headers['Accept'] = 'application/json'
        issue = await prepare_terminal_identity(request, connection, user_model, metadata.get('chat_id'), headers)
        return connection, issue, cookies
    return None


async def get_terminal_json(
    request,
    user,
    metadata: dict,
    path: str,
    extra_params: dict | None = None,
    *,
    file: dict | None = None,
    stream_file: tuple[str, object, str] | None = None,
    method: str = 'GET',
    body: dict | None = None,
    require_receipt: bool = False,
):
    """Read JSON or upload a file through the chat's terminal connection."""
    metadata = metadata or {}
    terminal_id = machine_id_of(metadata)
    if not ENABLE_TOOL_SERVERS or not terminal_id:
        return None

    import aiohttp
    from open_webui.env import AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL
    from open_webui.utils.terminal_client import get_terminal_client

    resolved = await resolve_terminal_connection(request, user, metadata)
    if resolved:
        connection, headers, cookies = resolved
        json_body = body
        body = None
        upload = None
        if file:
            from open_webui.models.files import Files
            from open_webui.storage.provider import Storage

            source = await Files.get_file_by_id(file['id'])
            filename = file['name']
            if not source or source.user_id != (user.id if hasattr(user, 'id') else user['id']) or not source.path:
                return None
            local_path = await asyncio.to_thread(Storage.get_file, source.path)
            body = aiohttp.FormData(quote_fields=False)
            upload = open(local_path, 'rb')
            headers = {key: value for key, value in headers.items() if key.lower() != 'content-type'}
        elif stream_file is not None:
            filename, stream, content_type = stream_file
            body = aiohttp.FormData(quote_fields=False)
            body.add_field('file', stream, filename=filename, content_type=content_type)
            headers = {key: value for key, value in headers.items() if key.lower() != 'content-type'}
        timeout = aiohttp.ClientTimeout(total=AIOHTTP_CLIENT_TIMEOUT_MACHINE)
        try:
            if upload is not None:
                if require_receipt:
                    import os
                    expected_size = os.fstat(upload.fileno()).st_size
                body.add_field(
                    'file', upload, filename=filename,
                    content_type=(source.meta or {}).get('content_type') or 'application/octet-stream',
                )
            async with get_terminal_client(
                get_terminal_server_url(connection),
                connection.get('instance_user_id') or (user.id if hasattr(user, 'id') else user['id']),
                service=connection.get('service', 'open_terminal'),
                timeout=timeout,
                trust_env=True,
            ) as session:
                async with session.request(
                    'POST' if file or stream_file else method,
                    f'{get_terminal_server_url(connection)}{path}',
                    headers=headers,
                    cookies=cookies,
                    data=body,
                    json=None if file or stream_file else json_body,
                    ssl=AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL,
                    allow_redirects=False,
                ) as response:
                    if stream_file is not None or require_receipt:
                        response.raise_for_status()
                    result = await response.json() if 200 <= response.status < 300 else None
                    if require_receipt and upload is not None and (
                        not isinstance(result, dict) or result.get('size') != expected_size
                    ):
                        raise ValueError('Terminal 上传回执与原件大小不符')
                    return result
        except TimeoutError as error:
            raise TimeoutError(
                f"Terminal '{connection.get('name') or terminal_id}' timed out. "
                'It may still be starting. Please try again.'
            ) from error
        finally:
            if upload is not None:
                upload.close()
    return None


async def filter_user_terminal_tools(request, user, tools: dict, metadata: dict, extra_params: dict):
    """Let Open Terminal, which owns the shells, confirm availability for this user and chat."""
    terminal_id = machine_id_of(metadata)
    shell_tools = {
        name: tool
        for name, tool in tools.items()
        if name in {'read_user_terminal', 'send_user_terminal_input'} and tool.get('type') == 'terminal'
    }
    selected = {
        name: tool
        for name, tool in shell_tools.items()
        if terminal_id and tool.get('tool_id') in {f'machine:{terminal_id}', f'terminal:{terminal_id}'}
    }
    available = False
    if selected and not metadata.get('automation_id') and not metadata.get('internal'):
        available = any(tool.get('user_shell_tools') == 'always' for tool in selected.values())
        if not available and metadata.get('chat_id') and not metadata.get('idle_chat_workspace'):
            try:
                # This endpoint checks ownership, a live process, and a connected shell.
                # Its output is discarded; the model must explicitly read the terminal.
                async with asyncio.timeout(5):
                    state = await get_terminal_json(request, user, metadata, '/api/terminals/user/output', extra_params)
                available = isinstance(state, dict) and isinstance(state.get('output'), str)
            except Exception as error:
                log.debug('User terminal availability check failed (%s)', type(error).__name__)

    for name in shell_tools:
        if not available or name not in selected:
            tools.pop(name)

    if available and 'read_user_terminal' in selected:
        tool = selected['read_user_terminal']
        tools['read_user_terminal'] = {
            **tool,
            'spec': {
                **tool['spec'],
                'description': tool['spec'].get('description', '')
                + "\nReads the user's Open WebUI Terminal tab, separate from the Desktop. "
                'Use this tool when the user refers to an open terminal tab.',
            },
        }


async def upload_files_to_terminal(request, user, files: list[dict], metadata: dict, extra_params: dict):
    """Copy Open WebUI files to the selected terminal, adding terminal_path or terminal_error to each entry."""
    if not machine_id_of(metadata) or not files:
        return
    try:
        cwd = await asyncio.wait_for(
            get_terminal_json(request, user, metadata, '/files/cwd', extra_params),
            timeout=AIOHTTP_CLIENT_TIMEOUT_MACHINE,
        )
        directory = cwd.get('cwd') if isinstance(cwd, dict) else None
        if not directory:
            raise ValueError('Terminal working directory unavailable')
        path = f'/files/upload?directory={quote(directory, safe="")}'
        for entry in files:
            try:
                # The file ID keeps separate files from overwriting one another.
                file = {'id': entry['id'], 'name': f'{entry["id"]}{Path(entry["name"]).suffix}'}
                result = await asyncio.wait_for(
                    get_terminal_json(request, user, metadata, path, extra_params, file=file),
                    timeout=AIOHTTP_CLIENT_TIMEOUT_MACHINE,
                )
                if not isinstance(result, dict) or not isinstance(result.get('path'), str) or not result['path']:
                    raise ValueError('Terminal upload failed')
                entry['machine_path'] = entry['terminal_path'] = result['path']
            except Exception as error:
                log.warning('File terminal upload failed (%s)', type(error).__name__)
                entry['machine_error'] = entry['terminal_error'] = (
                    'File saved in Open WebUI, but upload to the selected terminal failed.'
                )
    except Exception as error:
        log.warning('File terminal unavailable (%s)', type(error).__name__)
        for entry in files:
            entry['machine_error'] = entry['terminal_error'] = (
                'File saved in Open WebUI, but the selected terminal is unavailable.'
            )


async def copy_terminal_attachment(request, user, source, path: str, destination: dict, upload_url: str) -> str:
    """使用转项目前取得的源连接读取原件，用当前项目身份写入，按块传输。"""
    from open_webui.env import AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL
    from open_webui.utils.terminal_client import get_terminal_client

    connection, headers, cookies = source
    url = get_terminal_server_url(connection)
    async with get_terminal_client(
        url, connection.get('instance_user_id') or user.id, service=connection.get('service', 'open_terminal'),
        timeout=aiohttp.ClientTimeout(total=AIOHTTP_CLIENT_TIMEOUT_MACHINE), trust_env=True,
    ) as session:
        async with session.get(
            f'{url}/files/view', params={'path': path}, headers=headers(), cookies=cookies,
            ssl=AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL, allow_redirects=False,
        ) as response:
            if response.status != 200:
                raise ValueError(f'原件读取失败（HTTP {response.status}）')
            filename = posixpath.basename(path.replace('\\', '/')).replace('\r', '_').replace('\n', '_')
            result = await get_terminal_json(
                request, user, destination, upload_url,
                stream_file=(filename, response.content.iter_chunked(65536), response.content_type),
            )
            if not result or not result.get('path'):
                raise ValueError('项目 Terminal 未返回文件路径')
            return result['path']


async def get_terminal_file_with_meta(
    request,
    user,
    metadata: dict,
    path: str,
    *,
    max_bytes: int,
    search_by_name: bool = True,
    archive: bool = False,
) -> tuple[bytes, str, str]:
    """Read a bounded file (any format) through the authorized terminal connection.

    Returns (raw_bytes, resolved_terminal_path, content_type).
    """
    from open_webui.env import AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL

    resolved = await resolve_terminal_connection(request, user, metadata)
    if not resolved:
        raise ValueError('Reading files requires a terminal connection reachable by Open WebUI.')
    connection, headers, cookies = resolved
    base_url = get_terminal_server_url(connection)
    user_id = connection.get('instance_user_id') or (user.id if hasattr(user, 'id') else user['id'])

    if archive and not (headers.get('X-Workspace-Signature') or connection.get('template_id')):
        raise ValueError('导入工作区文件需要已签名的工作区或已授权的模板实例')

    async def _fetch(session, target_path: str):
        async with session.request(
            'POST' if archive else 'GET',
            f'{base_url}/files/archive' if archive else f'{base_url}/files/view?path={quote(target_path, safe="")}',
            headers=headers,
            cookies=cookies,
            json={'paths': [target_path]} if archive else None,
            ssl=AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL,
            allow_redirects=False,
        ) as response:
            if response.status == 404:
                return None
            if response.status != 200:
                raise ValueError(f'Could not read {target_path} from the terminal (HTTP {response.status}).')
            data = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                if len(data) + len(chunk) > max_bytes:
                    raise ValueError(f'File exceeds the {max_bytes}-byte limit.')
                data.extend(chunk)
            resolved_path = unquote(response.headers.get('X-File-Path', '') or '') or target_path
            content_type = (response.headers.get('Content-Type') or '').split(';', 1)[0].strip()
            if not content_type or content_type == 'application/octet-stream':
                content_type = mimetypes.guess_type(resolved_path)[0] or content_type or 'application/octet-stream'
            return bytes(data), resolved_path, content_type

    async with get_machine_client(
        base_url,
        user_id,
        service=connection.get('service', 'open_terminal'),
        timeout=aiohttp.ClientTimeout(total=AIOHTTP_CLIENT_TIMEOUT_MACHINE),
        trust_env=True,
    ) as session:
        fetched = await _fetch(session, path)
        if fetched is not None:
            return fetched

        # Bare filename fallback: locate it inside the workspace via /files/glob.
        if (
            search_by_name
            and isinstance(path, str)
            and path
            and '/' not in path
            and '\\' not in path
            and not any(ch in path for ch in ('*', '?', '['))
        ):
            async with session.get(
                f'{base_url}/files/glob?pattern={quote(path, safe="")}&type=file&max_results=5',
                headers=headers,
                cookies=cookies,
                ssl=AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL,
                allow_redirects=False,
            ) as glob_resp:
                if glob_resp.status == 200:
                    payload = await glob_resp.json()
                    matches = payload.get('matches') if isinstance(payload, dict) else None
                    if isinstance(matches, list):
                        for match in matches:
                            cand = match.get('path') if isinstance(match, dict) else None
                            if isinstance(cand, str) and cand:
                                fetched = await _fetch(session, cand)
                                if fetched is not None:
                                    return fetched

    raise ValueError(f'Could not read {path} from the terminal.')


async def get_terminal_file(request, user, metadata: dict, path: str, *, max_bytes: int) -> bytes:
    """Read a bounded file through the authorized terminal connection."""
    data, _, _ = await get_terminal_file_with_meta(request, user, metadata, path, max_bytes=max_bytes)
    return data


async def get_machine_archive(request, user, metadata: dict, path: str, *, max_bytes: int) -> bytes:
    if not metadata.get('chat_id'):
        raise ValueError('导入工作区文件需要聊天上下文')
    data, _, _ = await get_terminal_file_with_meta(
        request, user, metadata, path, max_bytes=max_bytes, search_by_name=False, archive=True
    )
    return data


def needs_content_extraction(path: str) -> bool:
    from open_webui.retrieval.loaders.main import known_source_ext

    name = posixpath.basename(path.replace('\\', '/'))
    extension = posixpath.splitext(name)[1][1:].lower()
    content_type = mimetypes.guess_type(name)[0] or ''
    # 媒体原件由 Terminal 按实际模型能力和字节上限处理。
    return bool(extension) and extension not in known_source_ext and not content_type.startswith(
        ('text/', 'image/', 'audio/', 'video/')
    )


async def parse_machine_document(request, user, metadata: dict, path: str) -> str:
    import tempfile

    from open_webui.models.config import Config
    from open_webui.retrieval.utils import build_loader_from_config
    from open_webui.routers.retrieval import RETRIEVAL_CONFIG_KEYS

    config = await Config.get_many(*RETRIEVAL_CONFIG_KEYS.values())
    max_size = config['rag.file.max_size']
    data = await get_terminal_file(
        request, user, metadata, path, max_bytes=int(max_size) * 1024 * 1024 if max_size else float('inf')
    )
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        pass
    name = posixpath.basename(path.replace('\\', '/'))
    extension = posixpath.splitext(name)[1].lower()
    allowed = [ext for ext in config['rag.file.allowed_extensions'] or [] if ext]
    if allowed and extension[1:] not in allowed:
        raise ValueError(f'File type {extension[1:]} is not allowed')
    fd, temporary = tempfile.mkstemp(suffix=extension)
    try:
        with open(fd, 'wb') as f:
            f.write(data)
        loader = build_loader_from_config(config)
        loader.user = user
        docs = await loader.aload(name, mimetypes.guess_type(name)[0], temporary)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return '\n\n'.join(doc.page_content for doc in docs)


async def get_terminal_agents_md(request, user, metadata: dict, extra_params: dict | None = None) -> str | None:
    """Load the selected terminal user's home AGENTS.md afresh for this turn."""
    try:
        async with asyncio.timeout(45):
            data = await get_terminal_json(request, user, metadata, '/files/cwd', extra_params)
            home = data.get('home') if isinstance(data, dict) else None
            if not isinstance(home, str) or not (posixpath.isabs(home) or ntpath.isabs(home)):
                return None
            path = quote(posixpath.join(home, 'AGENTS.md'), safe='')
            data = await get_terminal_json(request, user, metadata, f'/files/read?path={path}', extra_params)

        content = data.get('content') if isinstance(data, dict) else None
        if not isinstance(content, str) or not content.strip():
            return None
        if len(content.encode('utf-8')) > MAX_AGENTS_MD_BYTES:
            log.warning('Skipping terminal AGENTS.md: exceeds %s bytes', MAX_AGENTS_MD_BYTES)
            return None
        return f'# AGENTS.md\n\n{content}'
    except Exception as e:
        log.debug('Failed to load terminal AGENTS.md (%s)', type(e).__name__)
        return None


def add_terminal_agents_md(messages: list[dict], agents_md: str) -> list[dict]:
    """Place file instructions before user requests without changing their content."""
    for index, message in enumerate(messages):
        if message.get('role') == 'user':
            return [*messages[:index], {'role': 'user', 'content': agents_md}, *messages[index:]]
    return messages


async def load_terminal_skill(
    request,
    user,
    metadata: dict,
    skill_name: str,
    extra_params: dict | None = None,
    *,
    refresh: bool = True,
) -> dict | None:
    """加载当前 scope 的完整包并固定资源指纹；兼容旧名称引用。"""
    from open_webui.utils.skill_packages import load_terminal_tool_package

    if is_machine_ref(skill_name):
        skill_id = f'terminal:{strip_machine_prefix(skill_name)}'
    else:
        skill_id = f'terminal:{quote(skill_name, safe="")}'
    return await load_terminal_tool_package(
        request, user, metadata, skill_id, extra_params, refresh=refresh, require_discovery=False,
    )


async def get_terminal_skill(
    request,
    user,
    metadata: dict,
    skill_name: str,
    extra_params: dict | None = None,
    *,
    offset: int = 0,
    max_chars: int = SKILL_CONTENT_MAX_CHARS,
    refresh: bool = True,
    overview: bool = False,
    tools_enabled: bool = True,
) -> dict | None:
    skill = await load_terminal_skill(request, user, metadata, skill_name, extra_params, refresh=refresh)
    if skill is None:
        return None

    location = skill.get('location') or skill.get('path') or ''
    directory = location.rsplit('/', 1)[0] if '/' in location else location
    resources = skill.get('resources') if isinstance(skill.get('resources'), list) else []
    return {
        'name': skill.get('name'),
        'description': skill.get('description'),
        'directory': directory,
        **(
            await skill_overview(skill['content'], resources, 'resources', tools_enabled)
            if overview
            else {
                **await skill_content_page(skill['content'], offset, max_chars),
                **bounded_skill_manifest(resources, 'resources'),
            }
        ),
    }


def format_terminal_skill_context(skill: dict, skill_id: str, tools_enabled: bool) -> str:
    resources = skill.get('resources') if isinstance(skill.get('resources'), list) else []
    parts = [f'<skill name="{skill.get("name") or ""}">', format_skill_content(skill, skill_id, tools_enabled)]
    if skill.get('directory'):
        parts.append(f'<directory>{skill["directory"]}</directory>')
    if resources:
        parts.append('<resources>')
        parts.extend(f'<file>{resource}</file>' for resource in resources)
        parts.append('</resources>')
    if skill.get('notice'):
        parts.append(skill['notice'])
    parts.append('</skill>')
    return '\n'.join(parts)


def format_terminal_skill_manifest_entry(skill: dict) -> str:
    location = skill.get('location') or skill.get('path') or ''
    location_tag = f'<location>{location}</location>\n' if location else ''
    return (
        f'<skill>\n<id>{skill["id"]}</id>\n<name>{skill["name"]}</name>\n'
        f'<description>{skill.get("description") or ""}</description>\n'
        f'<source>terminal</source>\n'
        f'{location_tag}'
        f'</skill>\n'
    )


MACHINE_CHAT_UPLOAD_MODES = TERMINAL_CHAT_UPLOAD_MODES
MissingMachineContext = MissingTerminalContext
get_machine_url = get_terminal_server_url
machine_chat_uploads = terminal_chat_uploads
template_machine_id = template_terminal_id
get_machine_context = get_terminal_context
machine_headers = terminal_headers
resolve_machine_connection = resolve_terminal_connection
get_machine_json = get_terminal_json
get_machine_file = get_terminal_file
upload_files_to_machine = upload_files_to_terminal
get_machine_agents_md = get_terminal_agents_md
add_machine_agents_md = add_terminal_agents_md
load_machine_skill = load_terminal_skill
get_machine_skill = get_terminal_skill
format_machine_skill_context = format_terminal_skill_context
format_machine_skill_manifest_entry = format_terminal_skill_manifest_entry


async def find_machine_connection(user, machine_id, metadata=None, request=None):
    return await find_terminal_connection(user, machine_id, metadata, request=request)


async def has_machine_write_access(user, machine_id):
    return await has_terminal_write_access(user, machine_id)


async def require_machine_access(user, machine_id):
    await require_terminal_access(user, machine_id)


async def can_use_machine(user, machine_id, request=None):
    try:
        return await find_machine_connection(user, machine_id, request=request) is not None
    except HTTPException:
        return False


async def get_folder_machine(folder_id):
    from open_webui.models.folders import Folders

    folder = await Folders.get_folder_by_id(folder_id) if folder_id else None
    data = (folder.data or {}) if folder else {}
    machine_id = machine_id_of(data)
    return {'machine_id': machine_id, 'working_directory': data.get('working_directory')} if machine_id else None


async def get_folder_machine_defaults(user, folder_id):
    if folder_id:
        await require_folder_panels(user, folder_id)
    return {}


async def require_folder_panels(user, folder_id):
    from open_webui.models.folders import Folders
    from open_webui.utils.access_control.folders import has_folder_access

    folder = await Folders.get_folder_by_id(folder_id) if folder_id else None
    if not folder or (user.role != 'admin' and not await has_folder_access(user.id, folder, 'read', None)):
        raise HTTPException(403, 'Folder access denied')


# 普通文件夹的面板数据不参与聊天的 Machine 选择或 cwd。
async def get_folder_machine_mismatch(folder_id, machine_id):
    return None


async def get_folder_directory(folder_id):
    return None


async def require_chat_folder_machine(folder_id, machine_id):
    return None


async def initialize_machine_directory(request, user, metadata, machine_id, path):
    return None


async def save_tool_result_to_machine(request, user, metadata: dict | None, content: str) -> str | None:
    tools = (metadata or {}).get('tools') or {}
    if not (metadata or {}).get('chat_id') or not any(tool.get('type') == 'terminal' for tool in tools.values()):
        return None
    try:
        data = await get_machine_json(request, user, metadata, '/files/cwd')
        home = data.get('home') if isinstance(data, dict) else None
        if not isinstance(home, str) or not (posixpath.isabs(home) or ntpath.isabs(home)):
            return None
        path = posixpath.join(home, '.open-webui', 'outputs', f'{uuid4().hex}.txt')
        result = await get_machine_json(
            request, user, metadata, '/files/write', method='POST', body={'path': path, 'content': content},
        )
        return result.get('path') if isinstance(result, dict) else None
    except Exception as error:
        log.warning('Tool result could not be saved to the machine (%s)', type(error).__name__)
        return None


async def _project_agents_context(request, user, project_id):
    from open_webui.models.folders import Folders
    from open_webui.utils.projects import require_project_access, validate_project_terminal
    from open_webui.utils.tools import build_tool_server_headers

    project = await Folders.get_folder_by_id(project_id)
    config = await require_project_access(user, project, allow_archived=request.method == 'GET')
    connection = await validate_project_terminal(request, user, config['terminal_id'])
    request.state.project_settings_id = project_id
    headers, cookies = await build_tool_server_headers(connection, request, user)
    headers = await terminal_identity_headers(request, connection, user, f'project:{project_id}', headers)
    return connection, headers, cookies
