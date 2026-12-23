from __future__ import annotations

import logging
import time
from typing import Literal
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from open_webui.utils.machines import (
    get_folder_directory,
    machine_id_of,
    normalize_machine_id,
    require_chat_folder_machine,
    template_connection,
)
from open_webui.config import (
    CONTEXT_COMPACTION_RETENTION_PERCENTAGE,
    CONTEXT_COMPACTION_TOKEN_THRESHOLD,
    ENABLE_ADMIN_CHAT_ACCESS,
    ENABLE_ADMIN_EXPORT,
)
from open_webui.constants import ERROR_MESSAGES
from open_webui.events import EVENTS, publish_event
from open_webui.internal.db import get_async_session
from open_webui.models.access_grants import AccessGrants
from open_webui.models.chat_messages import ChatMessages
from open_webui.models.chat_views import ChatViewStateForm, ChatViewStates, read_bounded_view
from open_webui.models.chats import (
    AggregateChatStats,
    Chat,
    ChatBody,
    ChatForm,
    ChatHistoryStats,
    ChatImportForm,
    ChatModel,
    ChatAccessResponse,
    ChatResponse,
    Chats,
    ChatsImportForm,
    ChatStatsExport,
    ChatTitleIdResponse,
    ChatUsageStatsListResponse,
    MessageStats,
)
from open_webui.models.config import Config
from open_webui.models.folders import Folder, FolderModel, Folders
from open_webui.models.shared_chats import ChatShareMode, ShareChatForm, SharedChatResponse, SharedChats
from open_webui.models.tags import TagModel, Tags, get_tag_id
from open_webui.models.users import UserModel
from open_webui.socket.main import get_event_emitter
from open_webui.runs import (
    get_response_streams_by_chat_id,
    has_active_runs,
    list_run_ids_by_item_id,
    stop_item_runs,
)
from open_webui.utils.access_control import has_permission, validate_access_grants
from open_webui.utils.access_control.files import get_accessible_folder_files
from open_webui.utils.access_control.folders import has_folder_move_access, has_folder_write_access
from open_webui.utils.auth import bearer_security, get_admin_user, get_current_user, get_verified_user
from open_webui.utils.chat_fork import build_fork_history
from open_webui.utils.context_compaction import compact_chat_branch, get_chat_context_usage
from open_webui.utils.json_codec import JSONCodec
from open_webui.utils.misc import get_message_list
from open_webui.utils.models import get_all_models
from open_webui.utils.project_chat import (
    WorkspaceFileTransfer, finish_workspace_handoff, generate_project_details, prepare_workspace_handoff, unique_project_name,
)
from open_webui.utils.chat_workspace_transfer import cleanup_before_chat_delete, cleanup_chat_workspaces, import_chat_workspace
from open_webui.utils.projects import (
    new_chat_workspace,
    get_project_for_folder,
    project_config,
    require_project_access,
    validate_project_terminal,
)
from open_webui.utils.tool_permissions import DEFAULT_TOOL_PERMISSIONS_AUTO_PROMPT, get_tool_permissions_auto_config
from open_webui.utils.tool_search import DEFAULT_TOOL_SEARCH_DECISIONS_PROMPT, validate_decisions_config
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from sqlalchemy import case, select, update
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

router = APIRouter()

CHAT_CONFIG_KEYS = {
    'CONTEXT_COMPACTION_MODEL': 'chat.context_compaction.model',
    'ENABLE_CONTEXT_COMPACTION': 'chat.context_compaction.enable',
    'CONTEXT_COMPACTION_TOKEN_THRESHOLD': 'chat.context_compaction.token_threshold',
    'CONTEXT_COMPACTION_TOKEN_CAP': 'chat.context_compaction.token_cap',
    'CONTEXT_COMPACTION_RETENTION_PERCENTAGE': 'chat.context_compaction.retention_percentage',
    'CONTEXT_COMPACTION_PROMPT_TEMPLATE': 'chat.context_compaction.prompt_template',
    'VISUALIZATION_PROMPT_TEMPLATE': 'chat.visualizations.prompt_template',
    'ENABLE_TOOL_PERMISSIONS': 'chat.tool_permissions.enable',
    'ENABLE_TOOL_CALL_LABELS': 'chat.tool_call_labels.enable',
    'ENABLE_TOOL_PERMISSIONS_AUTO': 'chat.tool_permissions.auto.enable',
    'TOOL_PERMISSIONS_AUTO_DECISIONS_API_BASE_URL': 'chat.tool_permissions.auto.decisions.api_base_url',
    'TOOL_PERMISSIONS_AUTO_DECISIONS_API_KEY': 'chat.tool_permissions.auto.decisions.api_key',
    'TOOL_PERMISSIONS_AUTO_DECISIONS_MODEL': 'chat.tool_permissions.auto.decisions.model',
    'TOOL_PERMISSIONS_AUTO_DECISIONS_THRESHOLD': 'chat.tool_permissions.auto.decisions.threshold',
    'TOOL_PERMISSIONS_AUTO_ENGINE': 'chat.tool_permissions.auto.engine',
    'TOOL_PERMISSIONS_AUTO_PROMPT': 'chat.tool_permissions.auto.prompt',
    'ENABLE_TOOL_SEARCH': 'chat.tool_search.enable',
    'TOOL_SEARCH_ENGINE': 'chat.tool_search.engine',
    'TOOL_SEARCH_DECISIONS_API_BASE_URL': 'chat.tool_search.decisions.api_base_url',
    'TOOL_SEARCH_DECISIONS_API_KEY': 'chat.tool_search.decisions.api_key',
    'TOOL_SEARCH_DECISIONS_MODEL': 'chat.tool_search.decisions.model',
    'TOOL_SEARCH_DECISIONS_THRESHOLD': 'chat.tool_search.decisions.threshold',
    'TOOL_SEARCH_DECISIONS_PROMPT': 'chat.tool_search.decisions.prompt',
    'TOOL_SEARCH_STRUCTURED_OUTPUTS_MODEL': 'chat.tool_search.structured_outputs.model',
    'TOOL_SEARCH_DEFER_THRESHOLD': 'chat.tool_search.defer_threshold',
    'TOOL_SEARCH_ALWAYS_LOADED': 'chat.tool_search.always_loaded',
    'TOOL_SEARCH_DEFER_BUILTIN_TOOLS': 'chat.tool_search.defer_builtin_tools',
    'TOOL_SEARCH_LIST_TOOLS': 'chat.tool_search.list_tools',
    'ENABLE_PROGRAMMATIC_TOOL_CALLING': 'chat.programmatic_tool_calling.enable',
    'PROGRAMMATIC_TOOL_CALLING_TIMEOUT': 'chat.programmatic_tool_calling.timeout',
}


def apply_response_streams(chat_data: dict, response_streams: list[dict]) -> dict:
    if not response_streams:
        return chat_data

    stream_sequences: dict[str, int] = {}
    messages = chat_data.get('chat', {}).get('history', {}).get('messages')
    if isinstance(messages, dict):
        for stream in response_streams:
            message_id = stream.get('message_id')
            message = messages.get(message_id)
            if isinstance(message, dict):
                message['content'] = stream.get('content', '')
                message['output'] = stream.get('output') or []
                message['done'] = False
                if type(stream.get('sequence')) is int:
                    stream_sequences[message_id] = stream['sequence']

    legacy_messages = chat_data.get('chat', {}).get('messages')
    if isinstance(legacy_messages, list):
        streams_by_message_id = {stream.get('message_id'): stream for stream in response_streams}
        for message in legacy_messages:
            if isinstance(message, dict) and (stream := streams_by_message_id.get(message.get('id'))):
                message['content'] = stream.get('content', '')
                message['output'] = stream.get('output') or []
                message['done'] = False
                if type(stream.get('sequence')) is int:
                    stream_sequences[message['id']] = stream['sequence']

    if stream_sequences:
        chat_data['stream_sequences'] = stream_sequences

    return chat_data


async def get_optional_verified_user(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    auth_token: HTTPAuthorizationCredentials | None = Depends(bearer_security),
):
    try:
        user = await get_current_user(request, response, background_tasks, auth_token)
    except HTTPException:
        return None

    if user.role not in {'user', 'admin'}:
        return None
    return user


async def is_open_shared_chat(shared, db: AsyncSession) -> bool:
    return await AccessGrants.has_anyone_access(
        resource_type='shared_chat',
        resource_id=shared.chat_id,
        permission='read',
        db=db,
    )


async def can_read_shared_chat(user, shared, db: AsyncSession) -> bool:
    if user.role == 'pending':
        return False
    if user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS:
        return True
    if shared.user_id == user.id:
        return True
    return await AccessGrants.has_access(
        user_id=user.id,
        resource_type='shared_chat',
        resource_id=shared.chat_id,
        permission='read',
        db=db,
    )


async def require_project_chat_owner(chat, user, db):
    project = await get_source_project(chat, db)
    if project and (user is None or (project.user_id != user.id and user.role != 'admin')):
        raise HTTPException(status_code=404, detail='项目会话不存在或不属于当前账号')


async def chat_responses(chats, tags=None, db=None) -> list[ChatResponse]:
    """Full chats as the API returns them, with their tag ids in meta.tags."""
    if tags is None:
        tags = await Tags.get_tags_by_resources('chat', [chat.id for chat in chats], db=db)
    responses = []
    for chat in chats:
        response = ChatResponse.model_validate(chat, from_attributes=True)
        if chat.id in tags:
            response.meta = {**response.meta, 'tags': [tag['id'] for tag in tags[chat.id]]}
        responses.append(response)
    return responses


async def chat_response(chat, tags=None, db=None) -> ChatResponse:
    return (await chat_responses([chat], tags=tags, db=db))[0]


async def shared_chat_response(chat, user=None, db=None):
    from open_webui.models.users import Users

    await require_project_chat_owner(chat, user, db)

    data = (await chat_response(chat, db=db)).model_dump()
    if user is None or chat.user_id != user.id:
        data['variables'] = {}
        for key in ('params', 'tool_servers', 'tool_ids', 'filter_ids', 'variables'):
            data['chat'].pop(key, None)
        if data['chat'].get('files'):
            # The owner set these, but replies open them with the replier's access.
            owner = await Users.get_user_by_id(chat.user_id, db=db)
            data['chat']['files'] = (
                await get_accessible_folder_files(data['chat']['files'], owner, db=db) if owner else []
            )
    messages = list((data['chat'].get('history', {}).get('messages') or {}).values())
    messages.extend(data['chat'].get('messages') or [])
    authors = {}
    for message in messages:
        if message.get('role') == 'user':
            author = message.get('user')
            author = author if isinstance(author, dict) else {}
            author_id = message.get('user_id') or author.get('id') or chat.user_id
            message['user_id'] = author_id
            if author.get('id') == author_id and author.get('name'):
                authors[author_id] = {'id': author_id, 'name': author['name']}
        if user is None or (message.get('user_id') or chat.user_id) != user.id:
            meta = message.pop('meta', None) or {}
            if meta.get('internal') is True:
                message['meta'] = {'internal': True, 'type': meta.get('type')}
    missing_ids = {message['user_id'] for message in messages if message.get('role') == 'user'} - authors.keys()
    if missing_ids:
        for author in await Users.get_users_by_user_ids(list(missing_ids), db=db):
            authors[author.id] = {'id': author.id, 'name': author.name}
    for message in messages:
        if message.get('role') == 'user':
            message['user'] = authors.get(message['user_id'], {'id': message['user_id'], 'name': ''})
    return data


def set_message_authors(chat: dict, user: UserModel) -> None:
    """Attribute client-supplied messages to the user."""
    messages = list((chat.get('history', {}).get('messages') or {}).values())
    messages.extend(chat.get('messages') or [])
    for message in messages:
        message['user_id'] = user.id
        if message.get('role') == 'user':
            message['user'] = {'id': user.id, 'name': user.name}


async def add_active_state_to_chat_list(
    request: Request, chat_list: list[ChatTitleIdResponse], db: AsyncSession | None = None
) -> list[ChatTitleIdResponse]:
    in_progress_chats = await ChatMessages.get_in_progress_chats([chat.id for chat in chat_list], db=db)
    for chat in chat_list:
        chat.pending_approval = in_progress_chats.get(chat.id, False)
        chat.active = chat.id in in_progress_chats and await has_active_runs(request.app.state.redis, chat.id)

    return chat_list


async def get_folder_unread_counts(user_id: str, db: AsyncSession | None = None) -> dict[str, int]:
    user_folders = await Folders.get_folders_by_user_id(user_id, db=db)
    parent_by_id = {folder.id: folder.parent_id for folder in user_folders}
    unread_counts = dict.fromkeys(parent_by_id.keys(), 0)
    direct_unread_counts = await Chats.count_unread_by_folder_ids(user_id, list(parent_by_id.keys()), db=db)

    for unread_folder_id, unread_count in direct_unread_counts.items():
        current_id = unread_folder_id
        seen = set()
        while current_id and current_id not in seen:
            seen.add(current_id)
            if current_id in unread_counts:
                unread_counts[current_id] += unread_count
            current_id = parent_by_id.get(current_id)

    return unread_counts


class ChatConfigForm(BaseModel):
    CONTEXT_COMPACTION_MODEL: str | None = ''
    ENABLE_CONTEXT_COMPACTION: bool
    CONTEXT_COMPACTION_TOKEN_THRESHOLD: int | None = None
    CONTEXT_COMPACTION_TOKEN_CAP: int | None = None
    CONTEXT_COMPACTION_RETENTION_PERCENTAGE: int | None = None
    CONTEXT_COMPACTION_PROMPT_TEMPLATE: str
    VISUALIZATION_PROMPT_TEMPLATE: str = ''
    ENABLE_TOOL_PERMISSIONS: bool = False
    ENABLE_TOOL_CALL_LABELS: bool = False
    ENABLE_TOOL_PERMISSIONS_AUTO: bool = False
    TOOL_PERMISSIONS_AUTO_ENGINE: Literal['', 'decisions'] = ''
    TOOL_PERMISSIONS_AUTO_PROMPT: str = ''
    TOOL_PERMISSIONS_AUTO_DECISIONS_API_BASE_URL: str = 'https://api.openai.com/v1'
    TOOL_PERMISSIONS_AUTO_DECISIONS_API_KEY: str = ''
    TOOL_PERMISSIONS_AUTO_DECISIONS_MODEL: str = 'gpt-6-luna'
    TOOL_PERMISSIONS_AUTO_DECISIONS_THRESHOLD: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    ENABLE_TOOL_SEARCH: bool = False
    TOOL_SEARCH_ENGINE: Literal['bm25', 'embeddings', 'decisions', 'structured_outputs'] = 'bm25'
    TOOL_SEARCH_DECISIONS_API_BASE_URL: str = 'https://api.openai.com/v1'
    TOOL_SEARCH_DECISIONS_API_KEY: str = ''
    TOOL_SEARCH_DECISIONS_MODEL: str = 'gpt-6-luna'
    TOOL_SEARCH_DECISIONS_THRESHOLD: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    TOOL_SEARCH_DECISIONS_PROMPT: str = ''
    TOOL_SEARCH_STRUCTURED_OUTPUTS_MODEL: str = ''
    TOOL_SEARCH_DEFER_THRESHOLD: int = 400
    TOOL_SEARCH_ALWAYS_LOADED: list[str] = []
    TOOL_SEARCH_DEFER_BUILTIN_TOOLS: bool = True
    TOOL_SEARCH_LIST_TOOLS: bool = True
    ENABLE_PROGRAMMATIC_TOOL_CALLING: bool = False
    PROGRAMMATIC_TOOL_CALLING_TIMEOUT: int = 30

    @field_validator('TOOL_SEARCH_DECISIONS_API_BASE_URL', 'TOOL_PERMISSIONS_AUTO_DECISIONS_API_BASE_URL')
    @classmethod
    def normalize_decisions_url(cls, value: str) -> str:
        return value.strip().rstrip('/')

    @field_validator(
        'TOOL_SEARCH_DECISIONS_MODEL', 'TOOL_SEARCH_STRUCTURED_OUTPUTS_MODEL', 'TOOL_PERMISSIONS_AUTO_DECISIONS_MODEL'
    )
    @classmethod
    def normalize_decisions_model(cls, value: str) -> str:
        return value.strip()

    @field_validator('TOOL_SEARCH_DECISIONS_PROMPT', 'TOOL_PERMISSIONS_AUTO_PROMPT', 'VISUALIZATION_PROMPT_TEMPLATE')
    @classmethod
    def normalize_review_prompt(cls, value: str) -> str:
        return value if value.strip() else ''

    @model_validator(mode='after')
    def validate_tool_search(self):
        if self.ENABLE_TOOL_PERMISSIONS_AUTO and self.TOOL_PERMISSIONS_AUTO_ENGINE == 'decisions':
            validate_decisions_config(
                self.TOOL_PERMISSIONS_AUTO_DECISIONS_API_BASE_URL, self.TOOL_PERMISSIONS_AUTO_DECISIONS_MODEL
            )
        if self.ENABLE_TOOL_SEARCH and self.TOOL_SEARCH_ENGINE == 'decisions':
            validate_decisions_config(self.TOOL_SEARCH_DECISIONS_API_BASE_URL, self.TOOL_SEARCH_DECISIONS_MODEL)
        if (
            self.ENABLE_TOOL_SEARCH
            and self.TOOL_SEARCH_ENGINE == 'structured_outputs'
            and not self.TOOL_SEARCH_STRUCTURED_OUTPUTS_MODEL
        ):
            raise ValueError('Structured Outputs search requires a model.')
        return self


class ChatConfigResponse(ChatConfigForm):
    DEFAULT_TOOL_PERMISSIONS_AUTO_PROMPT: str = DEFAULT_TOOL_PERMISSIONS_AUTO_PROMPT
    DEFAULT_TOOL_SEARCH_DECISIONS_PROMPT: str = DEFAULT_TOOL_SEARCH_DECISIONS_PROMPT
    TOOL_SEARCH_EMBEDDING_MODEL: str = ''


class CompactChatForm(BaseModel):
    model: str | None = None


async def get_chat_config_values() -> dict:
    values = await Config.get_many(*CHAT_CONFIG_KEYS.values(), 'rag.embedding_model')
    config = {field: values[storage_key] for field, storage_key in CHAT_CONFIG_KEYS.items() if storage_key in values}
    if config.get('CONTEXT_COMPACTION_MODEL') is None:
        config['CONTEXT_COMPACTION_MODEL'] = ''
    if config.get('CONTEXT_COMPACTION_TOKEN_CAP') is None:
        config['CONTEXT_COMPACTION_TOKEN_CAP'] = config.get('CONTEXT_COMPACTION_TOKEN_THRESHOLD', 80000)
    if config.get('CONTEXT_COMPACTION_RETENTION_PERCENTAGE') is None:
        config['CONTEXT_COMPACTION_RETENTION_PERCENTAGE'] = 40
    auto_config = await get_tool_permissions_auto_config()
    config['TOOL_PERMISSIONS_AUTO_PROMPT'] = auto_config['prompt']
    for key in ('api_base_url', 'api_key', 'model', 'threshold'):
        config[f'TOOL_PERMISSIONS_AUTO_DECISIONS_{key.upper()}'] = auto_config[key]
    config['DEFAULT_TOOL_PERMISSIONS_AUTO_PROMPT'] = DEFAULT_TOOL_PERMISSIONS_AUTO_PROMPT
    config['DEFAULT_TOOL_SEARCH_DECISIONS_PROMPT'] = DEFAULT_TOOL_SEARCH_DECISIONS_PROMPT
    config['TOOL_SEARCH_EMBEDDING_MODEL'] = values.get('rag.embedding_model') or ''
    return config


def chat_config_updates(data: dict) -> dict:
    return {CHAT_CONFIG_KEYS[field]: value for field, value in data.items() if field in CHAT_CONFIG_KEYS}


async def require_chat_import_permission(request: Request, user, db: AsyncSession):
    if user.role != 'admin' and not await has_permission(
        user.id, 'chat.import', await Config.get('user.permissions'), db=db
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )


async def require_writable_project_terminal(request: Request, user, project, db: AsyncSession) -> str:
    if not await has_folder_write_access(user.id, project.id, db=db):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    locked = await db.scalar(
        # SQLite 忽略 FOR UPDATE；原值更新让项目状态复核和建聊共用写锁。
        update(Folder)
        .where(Folder.id == project.id, Folder.user_id == user.id)
        .values(updated_at=Folder.updated_at)
        .returning(Folder)
        .execution_options(populate_existing=True)
    )
    config = project_config(locked)
    if not config:
        raise HTTPException(status_code=404, detail='项目不存在')
    if config.get('deleting'):
        raise HTTPException(status_code=409, detail='项目正在删除，不能创建聊天')
    if config['archived']:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='项目已归档，请先恢复项目再创建聊天')
    await validate_project_terminal(request, user, config['terminal_id'])
    return config['terminal_id']


def bind_project_chat(chat: dict, terminal_id: str):
    params = chat.get('params') or {}
    if not isinstance(params, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='聊天 params 必须为对象')
    chat['params'] = {**params, 'terminal_id': terminal_id}
    chat['machine_id'] = terminal_id
    chat.pop('terminal_id', None)


async def prepare_project_chat(request: Request, user, folder_id: str | None, chat: dict, db: AsyncSession):
    project = await get_project_for_folder(folder_id) if folder_id else None
    if project:
        terminal_id = await require_writable_project_terminal(request, user, project, db)
        bind_project_chat(chat, terminal_id)
    return project


async def get_source_project(chat, db: AsyncSession):
    folder_id = chat.folder_id
    if chat.id == chat.share_id:
        shared = await SharedChats.get_by_id(chat.id, db=db)
        source = await Chats.get_chat_by_id(shared.chat_id, db=db) if shared else None
        folder_id = source.folder_id if source else None
    return await get_project_for_folder(folder_id) if folder_id else None


async def resolve_chat_move_projects(
    source_folder_id: str | None, target_folder_id: str | None, *, allow_project_entry: bool = False
):
    source = await get_project_for_folder(source_folder_id) if source_folder_id else None
    target = await get_project_for_folder(target_folder_id) if target_folder_id else None
    entering_project = source is None and target is not None
    if (source.id if source else None) != (target.id if target else None) and not (
        allow_project_entry and entering_project
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='不能跨项目移动会话、将项目会话移出项目，或将他人的会话移入项目。',
        )
    return target, entering_project


async def stage_terminal_chat(request, user, row, project_id, terminal_id, *, new_project, db):
    body, files = dict(row.chat), []
    meta = dict(row.meta or {})
    if meta.get('workspace_active') or row.chat.get('workspace_has_files'):
        body, files, snapshot = await import_chat_workspace(request, user, row, project_id, terminal_id, new_project=new_project, db=db)
        if snapshot is not None:
            meta['workspace_cleanup_terminal_id'] = meta['workspace_terminal_id']
            meta['workspace_cleanup_snapshot'] = snapshot
    for key in ('workspace_engine', 'workspace_terminal_id', 'workspace_active'):
        meta.pop(key, None)
    meta['workspace_handoff'] = {'project_id': project_id, 'files': [item.model_dump() for item in files]}
    row.meta = meta
    body.pop('workspace_has_files', None)
    bind_project_chat(body, terminal_id)
    return body, files


async def finish_chat_workspace_cleanup(request, user, chat, db):
    terminal_id = (chat.meta or {}).get('workspace_cleanup_terminal_id')
    if terminal_id:
        await cleanup_before_chat_delete(request, user, chat)
        row = await db.get(Chat, chat.id, with_for_update=True, populate_existing=True)
        row.meta = {k: v for k, v in (row.meta or {}).items() if k not in ('workspace_cleanup_terminal_id', 'workspace_cleanup_snapshot')}
        await db.commit()


async def move_chat_into_project(request: Request, user, chat, project, folder_id, db: AsyncSession) -> ChatModel:
    if project.user_id != user.id:
        raise HTTPException(status_code=403, detail='只能将会话移入自己的项目。')
    if await has_active_runs(request.app.state.redis, chat.id):
        raise HTTPException(status_code=409, detail='会话正在生成，请完成或停止后再移动。')
    terminal_id = await require_writable_project_terminal(request, user, project, db)
    row = await db.scalar(update(Chat).where(Chat.id == chat.id, Chat.user_id == user.id, Chat.folder_id == chat.folder_id)
                          .values(folder_id=Chat.folder_id).returning(Chat).execution_options(populate_existing=True))
    if row is None:
        raise HTTPException(status_code=409, detail='会话已变更，请刷新后重试。')
    if (row.meta or {}).get('workspace_engine') == 'terminal':
        body, _ = await stage_terminal_chat(request, user, row, project.id, terminal_id, new_project=False, db=db)
    else:
        if row.chat.get('workspace_has_files'):
            raise HTTPException(status_code=409, detail='会话使用了独立工作区文件，请在目标项目新建会话。原文件会保留。')
        body = dict(row.chat)
        bind_project_chat(body, terminal_id)
    row.chat, row.folder_id, row.archived, row.pinned = body, folder_id, False, False
    await db.commit()
    return ChatModel.model_validate(row)


# Get Chat List
# Let the record outlive the session, so that what was
# learned here not need to be learned again.


@router.get('/', response_model=list[ChatTitleIdResponse])
@router.get('/list', response_model=list[ChatTitleIdResponse])
async def get_session_user_chat_list(
    request: Request,
    user=Depends(get_verified_user),
    page: int | None = None,
    limit: int | None = Query(None, ge=1),
    include_pinned: bool | None = False,
    include_folders: bool | None = False,
    sort_by: str = 'updated_at',
    sort_dir: str = 'desc',
    status: Literal['active', 'archived', 'all'] = 'active',
    db: AsyncSession = Depends(get_async_session),
):
    try:
        if page is not None:
            # Page size; a caller may ask for fewer, never more.
            limit = min(limit or 60, 60)
            skip = (page - 1) * limit

            chats = await Chats.get_chat_title_id_list_by_user_id(
                user.id,
                include_folders=include_folders,
                include_pinned=include_pinned,
                sort_by=sort_by,
                sort_dir=sort_dir,
                skip=skip,
                limit=limit,
                status=status,
                db=db,
            )
        else:
            chats = await Chats.get_chat_title_id_list_by_user_id(
                user.id,
                include_folders=include_folders,
                include_pinned=include_pinned,
                sort_by=sort_by,
                sort_dir=sort_dir,
                status=status,
                db=db,
            )
        return await add_active_state_to_chat_list(request, chats, db=db)
    except Exception as e:
        log.exception(e)
        # `status` here is the query parameter, so the code is written out.
        raise HTTPException(status_code=400, detail=ERROR_MESSAGES.DEFAULT())


@router.post('/read')
async def mark_chats_read_by_user_id(
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    return {
        'updated_count': await Chats.mark_chats_read_by_user_id(user.id, db=db),
        'folder_unread_counts': await get_folder_unread_counts(user.id, db=db),
    }


# Get Chat Usage Stats
# EXPERIMENTAL: may be removed in future releases


@router.get('/stats/usage', response_model=ChatUsageStatsListResponse)
async def get_session_user_chat_usage_stats(
    items_per_page: int | None = 50,
    page: int | None = 1,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    try:
        limit = items_per_page
        skip = (page - 1) * limit

        result = await Chats.get_chats_by_user_id(user.id, skip=skip, limit=limit, db=db)

        chats = result.items
        total = result.total
        tags = await Tags.get_tags_by_resources('chat', [chat.id for chat in chats], db=db)

        chat_stats = []
        for chat in chats:
            messages_map = chat.chat.get('history', {}).get('messages', {})
            message_id = chat.chat.get('history', {}).get('currentId')

            if messages_map and message_id:
                try:
                    history_models = {}
                    history_message_count = len(messages_map)
                    history_user_messages = []
                    history_assistant_messages = []

                    for message in messages_map.values():
                        if message.get('role', '') == 'user':
                            history_user_messages.append(message)
                        elif message.get('role', '') == 'assistant':
                            history_assistant_messages.append(message)
                            model = message.get('model', None)
                            if model:
                                if model not in history_models:
                                    history_models[model] = 0
                                history_models[model] += 1

                    average_user_message_content_length = (
                        sum(len(message.get('content', '')) for message in history_user_messages)
                        / len(history_user_messages)
                        if len(history_user_messages) > 0
                        else 0
                    )
                    average_assistant_message_content_length = (
                        sum(len(message.get('content', '')) for message in history_assistant_messages)
                        / len(history_assistant_messages)
                        if len(history_assistant_messages) > 0
                        else 0
                    )

                    response_times = []
                    for message in history_assistant_messages:
                        user_message_id = message.get('parentId', None)
                        if user_message_id and user_message_id in messages_map:
                            user_message = messages_map[user_message_id]
                            response_time = message.get('timestamp', 0) - user_message.get('timestamp', 0)

                            response_times.append(response_time)

                    average_response_time = sum(response_times) / len(response_times) if len(response_times) > 0 else 0

                    message_list = get_message_list(messages_map, message_id)
                    message_count = len(message_list)

                    models = {}
                    for message in reversed(message_list):
                        if message.get('role') == 'assistant':
                            model = message.get('model', None)
                            if model:
                                if model not in models:
                                    models[model] = 0
                                models[model] += 1

                            annotation = message.get('annotation', {})

                    chat_stats.append(
                        {
                            'id': chat.id,
                            'models': models,
                            'message_count': message_count,
                            'history_models': history_models,
                            'history_message_count': history_message_count,
                            'history_user_message_count': len(history_user_messages),
                            'history_assistant_message_count': len(history_assistant_messages),
                            'average_response_time': average_response_time,
                            'average_user_message_content_length': average_user_message_content_length,
                            'average_assistant_message_content_length': average_assistant_message_content_length,
                            'tags': [tag['id'] for tag in tags.get(chat.id, [])],
                            'last_message_at': message_list[-1].get('timestamp', None),
                            'updated_at': chat.updated_at,
                            'created_at': chat.created_at,
                        }
                    )
                except Exception as e:
                    pass

        return ChatUsageStatsListResponse(items=chat_stats, total=total)

    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Get Chat Stats Export


CHAT_EXPORT_PAGE_ITEM_COUNT = 10


class ChatStatsExportList(BaseModel):
    type: str = 'chats'
    items: list[ChatStatsExport]
    total: int
    page: int


def _process_chat_for_export(chat, chat_tags: list[dict]) -> ChatStatsExport | None:
    try:

        def get_message_content_length(message):
            content = message.get('content', '')
            if isinstance(content, str):
                return len(content)
            elif isinstance(content, list):
                return sum(len(item.get('text', '')) for item in content if item.get('type') == 'text')
            return 0

        messages_map = chat.chat.get('history', {}).get('messages', {})
        message_id = chat.chat.get('history', {}).get('currentId')

        history_models = {}
        history_message_count = len(messages_map)
        history_user_messages = []
        history_assistant_messages = []

        export_messages = {}
        for key, message in messages_map.items():
            try:
                content_length = get_message_content_length(message)

                # Extract rating safely
                rating = message.get('annotation', {}).get('rating')
                tags = message.get('annotation', {}).get('tags')

                message_stat = MessageStats(
                    id=message.get('id'),
                    role=message.get('role'),
                    model=message.get('model'),
                    timestamp=message.get('timestamp'),
                    content_length=content_length,
                    token_count=None,  # Populate if available, e.g. message.get("info", {}).get("token_count")
                    rating=rating,
                    tags=tags,
                )

                export_messages[key] = message_stat

                # Aggregation logic (copied/adapted from usage stats)
                role = message.get('role', '')
                if role == 'user':
                    history_user_messages.append(message)
                elif role == 'assistant':
                    history_assistant_messages.append(message)
                    model = message.get('model')
                    if model:
                        if model not in history_models:
                            history_models[model] = 0
                        history_models[model] += 1
            except Exception as e:
                log.debug('Error processing message %s: %s', key, e)
                continue

        # Calculate Averages
        average_user_message_content_length = (
            sum(get_message_content_length(m) for m in history_user_messages) / len(history_user_messages)
            if history_user_messages
            else 0
        )

        average_assistant_message_content_length = (
            sum(get_message_content_length(m) for m in history_assistant_messages) / len(history_assistant_messages)
            if history_assistant_messages
            else 0
        )

        # Response Times
        response_times = []
        for message in history_assistant_messages:
            user_message_id = message.get('parentId', None)
            if user_message_id and user_message_id in messages_map:
                user_message = messages_map[user_message_id]
                # Ensure timestamps exist
                t1 = message.get('timestamp')
                t0 = user_message.get('timestamp')
                if t1 and t0:
                    response_times.append(t1 - t0)

        average_response_time = sum(response_times) / len(response_times) if response_times else 0

        # Current Message List Logic (Main path)
        message_list = get_message_list(messages_map, message_id)
        message_count = len(message_list)
        models = {}
        for message in reversed(message_list):
            if message.get('role') == 'assistant':
                model = message.get('model')
                if model:
                    if model not in models:
                        models[model] = 0
                    models[model] += 1

        # Construct Aggregate Stats
        stats = AggregateChatStats(
            average_response_time=average_response_time,
            average_user_message_content_length=average_user_message_content_length,
            average_assistant_message_content_length=average_assistant_message_content_length,
            models=models,
            message_count=message_count,
            history_models=history_models,
            history_message_count=history_message_count,
            history_user_message_count=len(history_user_messages),
            history_assistant_message_count=len(history_assistant_messages),
        )

        # Construct Chat Body
        chat_body = ChatBody(history=ChatHistoryStats(messages=export_messages, currentId=message_id))

        return ChatStatsExport(
            id=chat.id,
            user_id=chat.user_id,
            created_at=chat.created_at,
            updated_at=chat.updated_at,
            tags=[tag['id'] for tag in chat_tags],
            stats=stats,
            chat=chat_body,
        )
    except Exception as e:
        log.exception(f'Error exporting stats for chat {chat.id}: {e}')
        return None


async def calculate_chat_stats(user_id, skip=0, limit=10, filter=None):
    if filter is None:
        filter = {}

    result = await Chats.get_chats_by_user_id(
        user_id,
        skip=skip,
        limit=limit,
        filter=filter,
    )

    tags = await Tags.get_tags_by_resources('chat', [chat.id for chat in result.items])
    chat_stats_export_list = []
    for chat in result.items:
        chat_stat = _process_chat_for_export(chat, tags.get(chat.id, []))
        if chat_stat:
            chat_stats_export_list.append(chat_stat)

    return chat_stats_export_list, result.total


async def generate_chat_stats_jsonl_generator(user_id, filter):
    """
    Async generator for streaming chat stats export.

    NOTE: We intentionally do NOT pass a shared db session here. Instead, we let
    each batch create its own short-lived session via get_async_db_context(None).
    This is critical for SQLite in low-resource environments because:
    1. SQLite uses file-level locking
    2. Holding a session open for the entire streaming duration blocks other requests
    3. Short-lived sessions release locks between batches, allowing other operations
    """
    skip = 0
    limit = CHAT_EXPORT_PAGE_ITEM_COUNT

    while True:
        # Each batch gets its own session that closes after the query
        result = await Chats.get_chats_by_user_id(
            user_id,
            filter=filter,
            skip=skip,
            limit=limit,
            db=None,  # Let get_async_db_context create a fresh session per batch
        )
        if not result.items:
            break

        tags = await Tags.get_tags_by_resources('chat', [chat.id for chat in result.items])
        for chat in result.items:
            try:
                chat_stat = _process_chat_for_export(chat, tags.get(chat.id, []))
                if chat_stat:
                    yield chat_stat.model_dump_json() + '\n'
            except Exception as e:
                log.exception(f'Error processing chat {chat.id}: {e}')

        skip += limit


@router.get('/stats/export', response_model=ChatStatsExportList)
async def export_chat_stats(
    request: Request,
    updated_at: int | None = None,
    page: int | None = 1,
    stream: bool = False,
    user=Depends(get_verified_user),
):
    # Check if the user has permission to share/export chats
    if (user.role != 'admin') and (not await Config.get('ui.enable_community_sharing')):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    try:
        # Fetch chats with date filtering
        filter = {'order_by': 'updated_at', 'direction': 'asc'}

        if updated_at:
            filter['updated_at'] = updated_at

        if stream:
            return StreamingResponse(
                generate_chat_stats_jsonl_generator(user.id, filter),
                media_type='application/x-ndjson',
                headers={'Content-Disposition': f'attachment; filename=chat-stats-export-{user.id}.jsonl'},
            )
        else:
            limit = CHAT_EXPORT_PAGE_ITEM_COUNT
            skip = (page - 1) * limit

            chat_stats_export_list, total = await calculate_chat_stats(user.id, skip, limit, filter)

            return ChatStatsExportList(items=chat_stats_export_list, total=total, page=page)

    except Exception as e:
        log.debug('Error exporting chat stats: %s', e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Get Single Chat Stats Export


@router.get('/stats/export/{chat_id}', response_model=ChatStatsExport | None)
async def export_single_chat_stats(
    request: Request,
    chat_id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """
    Export stats for exactly one chat by ID.
    Returns ChatStatsExport for the specified chat.
    """
    # Check if the user has permission to share/export chats
    if (user.role != 'admin') and (not await Config.get('ui.enable_community_sharing')):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    try:
        chat = await Chats.get_chat_by_id(chat_id, db=db)

        if not chat:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=ERROR_MESSAGES.NOT_FOUND,
            )

        await require_project_chat_owner(chat, user, db)

        # Verify the chat belongs to the user (unless admin)
        if chat.user_id != user.id and not (user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
            )

        tags = await Tags.get_tags_by_resources('chat', [chat.id], db=db)
        # Process the chat for export (pure computation, no DB)
        chat_stats = _process_chat_for_export(chat, tags.get(chat.id, []))

        if not chat_stats:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail='Failed to process chat stats',
            )

        return chat_stats

    except HTTPException:
        raise
    except Exception as e:
        log.debug('Error exporting single chat stats: %s', e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


@router.delete('/', response_model=bool)
async def delete_all_user_chats(
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    if user.role == 'user' and not await has_permission(user.id, 'chat.delete', await Config.get('user.permissions')):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    for chat_id in await Chats.get_chat_ids_by_user_id(user.id, db=db):
        await stop_item_runs(request.app.state.redis, chat_id)
    await cleanup_chat_workspaces(request, user, db, Chat.user_id == user.id)

    result = await Chats.delete_chats_by_user_id(user.id, db=db)
    if result:
        await publish_event(
            request,
            EVENTS.CHAT_ALL_DELETED,
            actor=user,
            subject_id=user.id,
            subject_type='user',
        )
    return result


# Get User Chat List


@router.get('/list/user/{user_id}', response_model=list[ChatTitleIdResponse])
async def get_user_chat_list_by_user_id(
    request: Request,
    user_id: str,
    page: int | None = None,
    query: str | None = None,
    order_by: str | None = None,
    direction: str | None = None,
    archived: bool | None = None,
    user=Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_session),
):
    """List chat summaries for a given user (admin-only endpoint)."""
    if not ENABLE_ADMIN_CHAT_ACCESS:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

    effective_page = page if page is not None else 1
    limit = 60
    skip = (effective_page - 1) * limit

    filter = {}
    if query:
        filter['query'] = query
    if order_by:
        filter['order_by'] = order_by
    if direction:
        filter['direction'] = direction
    if archived is not None:
        filter['archived'] = archived

    chats = await Chats.get_chat_list_by_user_id(
        user_id, include_archived=True, filter=filter, skip=skip, limit=limit, db=db
    )
    return await add_active_state_to_chat_list(request, chats, db=db)


# Create New Chat


@router.post('/new', response_model=ChatResponse | None)
async def create_new_chat(
    request: Request,
    form_data: ChatForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    if form_data.folder_id is not None and not await has_folder_write_access(user.id, form_data.folder_id, db=db):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )
    if form_data.task_id is not None:
        # A chat started from a task runs in the task's folder.
        from open_webui.models.tasks import Tasks
        from open_webui.utils.access_control.tasks import has_task_access

        task = await Tasks.get_task_by_id(form_data.task_id, db=db)
        if (
            task is None
            or task.folder_id != form_data.folder_id
            or not await has_task_access(user.id, task, 'read', db)
        ):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    normalize_machine_id(form_data.chat)
    project = await prepare_project_chat(request, user, form_data.folder_id, form_data.chat, db)
    if not project:
        await require_chat_folder_machine(form_data.folder_id, machine_id_of(form_data.chat))
        directory = await get_folder_directory(form_data.folder_id)
        if directory and machine_id_of(form_data.chat):
            form_data.chat['working_directory'] = directory

    try:
        set_message_authors(form_data.chat, user)
        workspace_meta = {} if project else await new_chat_workspace(request, user, preferred=machine_id_of(form_data.chat))
        chat = await Chats.insert_new_chat(str(uuid4()), user.id, form_data, db=db, internal_meta=workspace_meta)
        await publish_event(
            request,
            EVENTS.CHAT_CREATED,
            actor=user,
            subject_id=chat.id,
            data={'title': chat.title, 'folder_id': chat.folder_id},
        )
        return await chat_response(chat, db=db)
    except HTTPException:
        raise
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Import Chats


async def fresh_workspace_meta(request, user, body, meta, folder_id=None):
    # 副本获得新聊天 ID；旧磁盘内容、交接回执和清理任务不随聊天文本复制。
    body.pop('workspace_has_files', None)
    copied = {key: value for key, value in (meta or {}).items() if not key.startswith('workspace_')}
    if not copied.get('internal'):
        copied.update(await new_chat_workspace(request, user, folder_id))
    return copied


@router.post('/import', response_model=list[ChatResponse])
async def import_chats(
    request: Request,
    form_data: ChatsImportForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await require_chat_import_permission(request, user, db)
    for chat_form in form_data.chats:
        if chat_form.folder_id and await get_project_for_folder(chat_form.folder_id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail='首版暂不支持向项目导入聊天或迁移工作区，请在项目中新建聊天',
            )

    try:
        for chat_form in form_data.chats:
            set_message_authors(chat_form.chat, user)
            chat_form.meta = await fresh_workspace_meta(request, user, chat_form.chat, chat_form.meta, chat_form.folder_id)
        chats = await Chats.import_chats(user.id, form_data.chats, db=db)
        responses = await chat_responses(chats, db=db)
        await Tags.ensure_tags_exist(
            list({tag_id for response in responses for tag_id in response.meta.get('tags', [])}), user.id, db=db
        )
        await publish_event(
            request,
            EVENTS.CHAT_IMPORTED,
            actor=user,
            subject_type='chat.import',
            data={'count': len(chats), 'chat_ids': [chat.id for chat in chats]},
        )
        return responses
    except HTTPException:
        raise
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Chat Config


@router.get('/config', response_model=ChatConfigResponse)
async def get_chat_config(user=Depends(get_admin_user)):
    return await get_chat_config_values()


@router.post('/config', response_model=ChatConfigResponse)
async def set_chat_config(form_data: ChatConfigForm, user=Depends(get_admin_user)):
    # Older clients do not send the engine settings; preserve their saved values.
    updates = form_data.model_dump()
    current = await get_chat_config_values()
    for field in ChatConfigForm.model_fields:
        if (
            field
            in {
                'TOOL_SEARCH_ENGINE',
                'TOOL_SEARCH_LIST_TOOLS',
                'ENABLE_TOOL_PERMISSIONS_AUTO',
                'ENABLE_TOOL_CALL_LABELS',
                'ENABLE_PROGRAMMATIC_TOOL_CALLING',
                'PROGRAMMATIC_TOOL_CALLING_TIMEOUT',
                'VISUALIZATION_PROMPT_TEMPLATE',
            }
            or field.startswith(('TOOL_SEARCH_DECISIONS_', 'TOOL_SEARCH_STRUCTURED_OUTPUTS_', 'TOOL_PERMISSIONS_AUTO_'))
        ) and (field not in form_data.model_fields_set):
            updates[field] = current.get(field, updates[field])
    try:
        form_data = ChatConfigForm.model_validate(updates)
    except ValidationError as error:
        raise HTTPException(422, detail=error.errors(include_input=False, include_context=False)) from None
    threshold = form_data.CONTEXT_COMPACTION_TOKEN_THRESHOLD
    if threshold is None:
        threshold = CONTEXT_COMPACTION_TOKEN_THRESHOLD
    threshold = max(1, int(threshold))
    token_cap = max(1, int(form_data.CONTEXT_COMPACTION_TOKEN_CAP or threshold))
    retention_percentage = form_data.CONTEXT_COMPACTION_RETENTION_PERCENTAGE
    if retention_percentage is None:
        retention_percentage = CONTEXT_COMPACTION_RETENTION_PERCENTAGE
    retention_percentage = min(50, max(10, int(retention_percentage)))
    tool_search_defer_threshold = max(0, int(form_data.TOOL_SEARCH_DEFER_THRESHOLD))
    tool_search_always_loaded = [item.strip() for item in form_data.TOOL_SEARCH_ALWAYS_LOADED if item.strip()]
    await Config.upsert(
        chat_config_updates(
            {
                **form_data.model_dump(),
                'CONTEXT_COMPACTION_MODEL': form_data.CONTEXT_COMPACTION_MODEL or '',
                'CONTEXT_COMPACTION_TOKEN_THRESHOLD': threshold,
                'CONTEXT_COMPACTION_TOKEN_CAP': token_cap,
                'CONTEXT_COMPACTION_RETENTION_PERCENTAGE': retention_percentage,
                'TOOL_SEARCH_DEFER_THRESHOLD': tool_search_defer_threshold,
                'TOOL_SEARCH_ALWAYS_LOADED': tool_search_always_loaded,
                'PROGRAMMATIC_TOOL_CALLING_TIMEOUT': max(1, form_data.PROGRAMMATIC_TOOL_CALLING_TIMEOUT),
            }
        )
    )
    return await get_chat_config_values()


# Get Chats


@router.get('/search', response_model=list[ChatTitleIdResponse])
async def search_user_chats(
    request: Request,
    text: str,
    page: int | None = None,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    if page is None:
        page = 1

    limit = 60
    skip = (page - 1) * limit

    chat_list = await Chats.get_chats_by_user_id_and_search_text(user.id, text, skip=skip, limit=limit, db=db)

    return await add_active_state_to_chat_list(request, chat_list, db=db)


@router.get('/{id}/search/snippet', response_model=str | None)
async def get_chat_search_snippet(
    id: str,
    text: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    snippets = await Chats.get_chat_search_snippets([id], user.id, text, db=db)
    return snippets.get(id)


# Get Chats By Folder Id


@router.get('/folder/{folder_id}', response_model=list[ChatResponse])
async def get_chats_by_folder_id(
    folder_id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    folder_ids = [folder_id]
    children_folders = await Folders.get_children_folders_by_id_and_user_id(folder_id, user.id, db=db)
    if children_folders:
        folder_ids.extend([folder.id for folder in children_folders])

    return await chat_responses(await Chats.get_chats_by_folder_ids_and_user_id(folder_ids, user.id, db=db), db=db)


@router.get('/folder/{folder_id}/list', response_model=list[ChatTitleIdResponse])
async def get_chat_list_by_folder_id(
    request: Request,
    folder_id: str,
    page: int | None = 1,
    sort_by: str = 'unread_updated_at',
    sort_dir: str = 'desc',
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    try:
        limit = 10
        skip = (page - 1) * limit

        chats = await Chats.get_chats_by_folder_id_and_user_id(
            folder_id,
            user.id,
            skip=skip,
            limit=limit,
            sort_by=sort_by,
            sort_dir=sort_dir,
            db=db,
        )
        return await add_active_state_to_chat_list(request, chats, db=db)

    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())

@router.get('/folder/{folder_id}/recent', response_model=str | None)
async def get_recent_project_chat(
    folder_id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    folder = await db.get(Folder, folder_id)
    await require_project_access(user, folder, writable=False, allow_archived=True)

    project_folders = select(Folder.id).where(Folder.id == folder_id).cte('project_folders', recursive=True)
    project_folders = project_folders.union(
        select(Folder.id)
        .join(project_folders, Folder.parent_id == project_folders.c.id)
        .where(Folder.user_id == folder.user_id, Folder.data['project']['version'].as_integer().is_distinct_from(1))
    )
    return await db.scalar(
        select(Chat.id)
        .where(
            Chat.user_id == user.id,
            Chat.folder_id.in_(select(project_folders.c.id)),
            Chat.archived.is_(False),
            Chat.meta['internal'].as_boolean().is_not(True),
        )
        .order_by(Chat.updated_at.desc(), Chat.created_at.desc(), Chat.id)
        .limit(1)
    )



# Get Pinned Chats


@router.get('/pinned', response_model=list[ChatTitleIdResponse])
async def get_user_pinned_chats(
    request: Request, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    chats = await Chats.get_pinned_chats_by_user_id(user.id, db=db)
    return await add_active_state_to_chat_list(request, chats, db=db)


# Get Chats

CHAT_EXPORT_BATCH_SIZE = 100


async def generate_chat_export_ndjson(user_id: str):
    """
    Async generator that streams all user chats as NDJSON (one JSON object per line).

    Pages through chat ids and loads one full chat at a time, so memory never
    holds more than the largest chat. Uses short-lived DB sessions to avoid
    holding locks for the entire duration, which is critical for SQLite.
    """
    skip = 0

    while True:
        chat_list = await Chats.get_chat_list_by_user_id(
            user_id,
            include_archived=True,
            skip=skip,
            limit=CHAT_EXPORT_BATCH_SIZE,
        )
        if not chat_list:
            break

        tags = await Tags.get_tags_by_resources('chat', [item.id for item in chat_list])
        for item in chat_list:
            chat = await Chats.get_chat_by_id(item.id)
            if chat is None:
                log.warning(f'Skipping chat {item.id} in export: it could not be loaded')
                continue
            try:
                yield (await chat_response(chat, tags=tags)).model_dump_json() + '\n'
            except Exception as e:
                log.exception(f'Error serializing chat {chat.id}: {e}')

        if len(chat_list) < CHAT_EXPORT_BATCH_SIZE:
            break

        skip += CHAT_EXPORT_BATCH_SIZE


@router.get('/all')
async def get_user_chats(user=Depends(get_verified_user)):
    return StreamingResponse(
        generate_chat_export_ndjson(user.id),
        media_type='application/x-ndjson',
    )


# Get Archived Chats


@router.get('/all/archived', response_model=list[ChatResponse])
async def get_user_archived_chats(user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)):
    return await chat_responses(await Chats.get_archived_chats_by_user_id(user.id, db=db), db=db)


# Get All Tags


@router.get('/all/tags', response_model=list[TagModel])
async def get_all_user_tags(user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)):
    try:
        tags = await Tags.get_tags_by_user_id(user.id, db=db)
        return tags
    except Exception as e:
        log.exception(e)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())


# Get All Chats In DB


@router.get('/all/db', response_model=list[ChatResponse])
async def get_all_user_chats_in_db(user=Depends(get_admin_user), db: AsyncSession = Depends(get_async_session)):
    if not ENABLE_ADMIN_EXPORT:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    return await chat_responses(await Chats.get_chats(db=db), db=db)


# Get Archived Chats


@router.get('/archived', response_model=list[ChatTitleIdResponse])
async def get_archived_session_user_chat_list(
    request: Request,
    page: int | None = None,
    query: str | None = None,
    order_by: str | None = None,
    direction: str | None = None,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    if page is None:
        page = 1

    limit = 60
    skip = (page - 1) * limit

    filter = {}
    if query:
        filter['query'] = query
    if order_by:
        filter['order_by'] = order_by
    if direction:
        filter['direction'] = direction

    chats = await Chats.get_archived_chat_list_by_user_id(
        user.id,
        filter=filter,
        skip=skip,
        limit=limit,
        db=db,
    )
    return await add_active_state_to_chat_list(request, chats, db=db)


# Get Archived Chats Count


@router.get('/archived/count', response_model=int)
async def get_archived_session_user_chat_count(
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    return await Chats.count_archived_chats_by_user_id(user.id, db=db)


# Archive All Chats


@router.post('/archive/all', response_model=bool)
async def archive_all_chats(
    request: Request, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    folder_ids = list(
        (await db.execute(select(Chat.folder_id).where(Chat.user_id == user.id, Chat.folder_id.is_not(None)).distinct()))
        .scalars()
        .all()
    )
    project_folder_ids = [folder_id for folder_id in folder_ids if await get_project_for_folder(folder_id)]
    if project_folder_ids:
        await db.execute(
            update(Chat)
            .where(Chat.user_id == user.id)
            .values(
                archived=True,
                folder_id=case((Chat.folder_id.in_(project_folder_ids), Chat.folder_id), else_=None),
            )
        )
        await db.commit()
        result = True
    else:
        result = await Chats.archive_all_chats_by_user_id(user.id, db=db)
    if result:
        await publish_event(request, EVENTS.CHAT_ARCHIVED, actor=user, subject_id=user.id, subject_type='user')
    return result


# Unarchive All Chats


@router.post('/unarchive/all', response_model=bool)
async def unarchive_all_chats(
    request: Request, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    chats = await Chats.get_archived_chat_list_by_user_id(user.id, limit=None, db=db)
    tags = await Tags.get_tags_by_resources('chat', [chat.id for chat in chats], db=db)
    tag_ids = {tag['id'] for chat_tags in tags.values() for tag in chat_tags}
    result = await Chats.unarchive_all_chats_by_user_id(user.id, db=db)
    if result:
        await Tags.ensure_tags_exist(list(tag_ids), user.id, db=db)
        await publish_event(request, EVENTS.CHAT_UNARCHIVED, actor=user, subject_id=user.id, subject_type='user')
    return result


# Unshare All Chats


@router.delete('/share/all', response_model=bool)
async def unshare_all_chats(
    request: Request, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    # Collect chat_ids that have shares so we can clear share_id and access grants
    chat_ids = await Chats.get_shared_chat_ids_by_user_id(user.id, db=db)

    # Delete all shared_chat rows for this user
    result = await SharedChats.delete_all_by_user_id(user.id, db=db)

    # Clear share_id on the original chats and remove access grants
    for chat_id in chat_ids:
        await Chats.update_chat_share_id_by_id(chat_id, None, db=db)
        await AccessGrants.set_access_grants('shared_chat', chat_id, [], db=db)

    if result:
        await publish_event(
            request,
            EVENTS.CHAT_UNSHARED,
            actor=user,
            subject_id=user.id,
            subject_type='user',
            data={'count': len(chat_ids), 'chat_ids': chat_ids},
        )
    return result


@router.get('/shared', response_model=list[SharedChatResponse])
async def get_shared_session_user_chat_list(
    page: int | None = None,
    query: str | None = None,
    order_by: str | None = None,
    direction: str | None = None,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    if page is None:
        page = 1

    limit = 60
    skip = (page - 1) * limit

    filter = {}
    if query:
        filter['query'] = query
    if order_by:
        filter['order_by'] = order_by
    if direction:
        filter['direction'] = direction

    return await SharedChats.get_by_user_id(
        user.id,
        filter=filter,
        skip=skip,
        limit=limit,
        db=db,
    )


# Get Shared Chat By Id


@router.get('/share/{share_id}', response_model=ChatAccessResponse | None)
async def get_shared_chat_by_id(
    share_id: str, user=Depends(get_optional_verified_user), db: AsyncSession = Depends(get_async_session)
):
    shared = await SharedChats.get_by_id(share_id, db=db)
    if shared:
        if await is_open_shared_chat(shared, db=db) or (
            user is not None and await can_read_shared_chat(user, shared, db=db)
        ):
            live = (
                shared.chat.get('share_mode') == 'continue'
                and user is not None
                and await Chats.has_chat_access(shared.chat_id, user, db=db, permission='write')
            )
            chat = (
                await Chats.get_chat_by_id(shared.chat_id, db=db)
                if live
                else await Chats.get_chat_by_share_id(share_id, db=db)
            )
            if chat:
                data = await shared_chat_response(chat, user, db=db)
                data['write_access'] = live
                data['chat']['share_mode'] = shared.chat.get('share_mode')
                return data

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED if user else ERROR_MESSAGES.INVALID_TOKEN,
        )

    # Fallback: admins can also access any chat directly by chat ID
    chat = None
    if user is not None and user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS:
        chat = await Chats.get_chat_by_id(share_id, db=db)
        if chat:
            data = await shared_chat_response(chat, user, db=db)
            data['write_access'] = await Chats.has_chat_access(chat.id, user, db=db, permission='write', chat=chat)
            return data

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.NOT_FOUND)


# Get Chats By Tags


class TagForm(BaseModel):
    name: str


class TagFilterForm(TagForm):
    skip: int | None = 0
    limit: int | None = 50


@router.post('/tags', response_model=list[ChatTitleIdResponse])
async def get_user_chat_list_by_tag_name(
    request: Request,
    form_data: TagFilterForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    chats = await Chats.get_chat_list_by_user_id_and_tag_name(
        user.id, form_data.name, form_data.skip, form_data.limit, db=db
    )
    return await add_active_state_to_chat_list(request, chats, db=db)


async def has_active_response(request: Request, chat) -> bool:
    # Runs outlive their replies while generating follow-ups, titles and tags.
    run_ids = set(await list_run_ids_by_item_id(request.app.state.redis, chat.id))
    if not run_ids:
        return False
    messages = (chat.chat.get('history') or {}).get('messages') or {}
    untracked_reply = False
    for message in messages.values():
        if message.get('role') != 'assistant':
            continue
        run_id = (message.get('meta') or {}).get('run_id')
        if not isinstance(run_id, str):
            untracked_reply |= message.get('done') is False
        elif message.get('done') is True:
            run_ids.discard(run_id)
        elif message.get('done') is False and run_id in run_ids:
            return True
    # A legacy reply without a run ID can only be live if a run is still unaccounted for.
    return untracked_reply and bool(run_ids)


# Compact Chat


@router.post('/{id}/compact')
async def compact_chat_by_id(
    request: Request,
    id: str,
    form_data: CompactChatForm | None = None,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    chat = await Chats.get_chat_by_id_and_user_id(id, user.id, db=db)
    if not chat:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.NOT_FOUND)

    if await has_active_response(request, chat):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='Wait for the current response to finish before compacting.',
        )

    if not request.app.state.MODELS:
        await get_all_models(request, user=user)

    history = (chat.chat or {}).get('history') or {}
    messages_map = await Chats.get_messages_map_by_chat_id(id)
    current_message_id = chat.current_message_id or history.get('currentId')
    message_list = get_message_list(messages_map or history.get('messages') or {}, current_message_id)
    model_id = (form_data.model if form_data else None) or next(
        (message.get('model') for message in reversed(message_list) if message.get('model')),
        None,
    )

    if not model_id:
        chat_models = (chat.chat or {}).get('models') or []
        model_id = chat_models[0] if chat_models else None
    if not model_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='No model found for context compaction.')

    result = await compact_chat_branch(request, user, chat, model_id, request.app.state.MODELS)
    result['context_usage'] = await get_chat_context_usage(chat, model_id)
    if result.get('compacted'):
        await publish_event(
            request,
            EVENTS.CHAT_COMPACTED,
            actor=user,
            subject_id=id,
            data={'dropped_messages': result.get('dropped_messages')},
        )
    return result


# A view is private to its authenticated viewer, even for shared chats.
class ChatChildResponse(BaseModel):
    id: str
    title: str
    type: Literal['subagent', 'process', 'timer']
    status: Literal['waiting', 'running', 'scheduled', 'done']
    created_at: int
    due_at: int | None = None


@router.get('/{id}/children', response_model=list[ChatChildResponse])
async def get_chat_children(request: Request, id: str, user=Depends(get_verified_user)):
    """The user's subagents, background commands and scheduled timers of a chat."""
    children = await Chats.get_children_by_parent_id(id, user.id)
    in_progress_chats = await ChatMessages.get_in_progress_chats([child.id for child in children])
    results = []
    for child in children:
        meta = child.meta or {}
        if meta.get('type') == 'subagent':
            if in_progress_chats.get(child.id):
                status = 'waiting'
            # Its task goes on after its reply, to hand over the report.
            elif child.id in in_progress_chats and await has_active_runs(request.app.state.redis, child.id):
                status = 'running'
            else:
                status = 'done'
        elif meta.get('type') == 'timer' and meta.get('status') == 'pending':
            status = 'scheduled'
        else:
            continue
        results.append(
            ChatChildResponse(
                id=child.id,
                title=child.title,
                type=meta['type'],
                status=status,
                created_at=child.created_at,
                due_at=meta['timer_at'] // 1_000_000_000 if meta.get('timer_at') else None,
            )
        )
    if await Chats.is_chat_owner(id, user.id):
        from open_webui.utils.subagents import list_processes

        for process in await list_processes(request.app.state.redis, id):
            results.append(
                ChatChildResponse(
                    id=process['id'],
                    title=process['command'],
                    type='process',
                    status='running',
                    created_at=process['created_at'],
                )
            )
    return results


@router.get('/{id}/view')
async def get_chat_view(
    id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    if not await Chats.has_chat_access(id, user, db=db):
        raise HTTPException(status_code=404, detail='Chat not found')
    return {'state': await ChatViewStates.get(user.id, id, db)}


async def bounded_chat_view(request: Request):
    body = await read_bounded_view(request)
    try:
        return ChatViewStateForm.model_validate_json(body)
    except ValueError:
        raise HTTPException(status_code=422, detail='Invalid chat view')


@router.post('/{id}/view')
async def update_chat_view(
    id: str,
    user=Depends(get_verified_user),
    form: ChatViewStateForm = Depends(bounded_chat_view),
    db: AsyncSession = Depends(get_async_session),
):
    if not await Chats.has_chat_access(id, user, db=db):
        raise HTTPException(status_code=404, detail='Chat not found')
    return await ChatViewStates.upsert(user.id, id, form.state.model_dump(exclude_unset=True), db)


# Get Chat By Id


@router.get('/{id}', response_model=ChatAccessResponse | None)
async def get_chat_by_id(
    id: str,
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    chat = await Chats.get_accessible_chat_by_id(
        id,
        user,
        db=db,
    )

    if chat:
        data = await shared_chat_response(chat, user, db=db)
        data['write_access'] = await Chats.has_chat_access(id, user, db=db, permission='write', chat=chat)
        data = apply_response_streams(
            data,
            await get_response_streams_by_chat_id(request.app.state.redis, id),
        )
        data['context_usage'] = await get_chat_context_usage(chat)
        data['run_ids'] = (
            await Chats.filter_run_ids_by_user_id(
                chat, user.id, await list_run_ids_by_item_id(request.app.state.redis, id)
            )
            if data['write_access']
            else []
        )
        return data

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.NOT_FOUND)


# Update Chat By Id


@router.post('/{id}', response_model=ChatAccessResponse | None)
async def update_chat_by_id(
    request: Request,
    id: str,
    form_data: ChatForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    normalize_machine_id(form_data.chat)
    chat = await Chats.get_chat_by_id(id, db=db)
    if chat and chat.user_id != user.id:
        if form_data.variables is not None or form_data.folder_id is not None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
        if not (
            bool(form_data.chat)
            and set(form_data.chat) <= {'models', 'machine_id', 'working_directory'}
            and await Chats.has_chat_access(id, user, db=db, permission='write', chat=chat)
        ):
            folder = (
                await Folders.get_folder_by_id_and_user_id(chat.folder_id, user.id, db=db) if chat.folder_id else None
            )
            if not folder or set(form_data.chat) != {'title'}:
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
            title = form_data.chat['title']
            if not isinstance(title, str) or not title.strip():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT('Invalid title')
                )
            form_data.chat['title'] = title.strip()
    if chat:
        await require_project_chat_owner(chat, user, db)
        if machine_id_of(form_data.chat) != machine_id_of(chat.chat):
            await require_chat_folder_machine(chat.folder_id, machine_id_of(form_data.chat))
            machine_id = machine_id_of(form_data.chat)
            if chat.user_id != user.id and machine_id and machine_id.startswith('template:'):
                await template_connection(user, machine_id)
        directory = form_data.chat.get('working_directory')
        if directory and directory != (chat.chat or {}).get('working_directory'):
            folder_directory = await get_folder_directory(chat.folder_id)
            if folder_directory and directory != folder_directory:
                raise HTTPException(status.HTTP_409_CONFLICT, 'Chats in this folder start in its directory')
        set_message_authors(form_data.chat, user)
        touch = 'history' in form_data.chat or 'messages' in form_data.chat
        chat = await Chats.update_chat_by_id(id, form_data.chat, db=db, touch=touch)
        if form_data.variables is not None:
            chat = (
                await Chats.update_chat_variables_by_id(
                    id,
                    form_data.variables,
                    db=db,
                    touch=False,
                )
                or chat
            )
        if chat is not None and 'history' not in chat.chat:
            # Clients replace their chat with this response, so it carries the messages too.
            chat = await Chats.get_chat_by_id(id) or chat

        await publish_event(
            request,
            EVENTS.CHAT_UPDATED,
            actor=user,
            subject_id=id,
            data={'title': chat.title},
        )
        data = await shared_chat_response(chat, user, db=db)
        data['write_access'] = await Chats.has_chat_access(id, user, db=db, permission='write', chat=chat)
        return data
    else:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )


# Update Chat Params


@router.patch('/{id}/params', response_model=dict)
async def update_chat_params(
    request: Request,
    id: str,
    form_data: dict,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    if not await Chats.is_chat_owner(id, user.id, db=db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    chat = await Chats.update_chat_params_by_id(id, form_data)
    if chat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    await publish_event(
        request,
        EVENTS.CHAT_UPDATED,
        actor=user,
        subject_id=id,
        data={'title': chat.title},
    )
    return chat.chat['params']


# Add Chat Messages By Id
class MessagesForm(BaseModel):
    messages: dict[str, dict]


@router.post('/{id}/messages', response_model=bool)
async def add_chat_messages_by_id(
    request: Request,
    id: str,
    form_data: MessagesForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Append new messages without reading or returning the whole chat; stored ids are left untouched."""
    if not await Chats.is_chat_owner(id, user.id, db=db):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    stored = await ChatMessages.get_messages_map_by_message_ids(id, list(form_data.messages), db=db)
    messages = {mid: message for mid, message in form_data.messages.items() if mid not in stored}
    if not messages:
        return True

    set_message_authors({'history': {'messages': messages}}, user)
    for message_id, message in messages.items():
        chat = await Chats.upsert_message_to_chat_by_id_and_message_id(id, message_id, message)
        if chat is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT())

    await publish_event(
        request,
        EVENTS.CHAT_UPDATED,
        actor=user,
        subject_id=id,
        data={'title': chat.title},
    )
    return True


# Update Chat Message By Id
class MessageForm(BaseModel):
    content: str | None = None


@router.post('/{id}/messages/{message_id}', response_model=ChatResponse | None)
async def update_chat_message_by_id(
    request: Request,
    id: str,
    message_id: str,
    form_data: MessageForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    chat = await Chats.get_chat_by_id(id, db=db)

    if not chat:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    await require_project_chat_owner(chat, user, db)

    if chat.user_id != user.id and not (user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    message = await Chats.get_message_by_id_and_message_id(id, message_id)
    if message and (message.get('user_id') or chat.user_id) != chat.user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    if form_data.content is None:
        raise HTTPException(400, 'No message changes supplied')
    chat = await Chats.upsert_message_to_chat_by_id_and_message_id(id, message_id, {'content': form_data.content})

    event_emitter = await get_event_emitter(
        {
            'user_id': chat.user_id,
            'chat_id': id,
            'message_id': message_id,
        },
        False,
    )

    if event_emitter:
        await event_emitter(
            {
                'type': 'chat:message',
                'data': {
                    'chat_id': id,
                    'message_id': message_id,
                    'content': form_data.content,
                },
            }
        )

    await publish_event(
        request,
        EVENTS.MESSAGE_UPDATED,
        actor=user,
        subject_id=message_id,
        data={'chat_id': id, 'content_preview': (form_data.content or '')[:300]},
    )
    return await chat_response(await Chats.get_chat_by_id(id) or chat, db=db)


@router.delete('/{id}/messages/{message_id}', response_model=ChatResponse | None)
async def delete_chat_message_by_id(
    request: Request,
    id: str,
    message_id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    chat = await Chats.get_chat_by_id(id, db=db)

    if not chat:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    await require_project_chat_owner(chat, user, db)

    if chat.user_id != user.id and not (user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    chat = await Chats.delete_message_from_chat_by_id_and_message_id(id, message_id)
    if not chat:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    await publish_event(
        request,
        EVENTS.MESSAGE_DELETED,
        actor=user,
        subject_id=message_id,
        data={'chat_id': id},
    )
    return await chat_response(chat, db=db)


# Send Chat Message Event By Id
class EventForm(BaseModel):
    type: str
    data: dict


@router.post('/{id}/messages/{message_id}/event', response_model=bool | None)
async def send_chat_message_event_by_id(
    request: Request,
    id: str,
    message_id: str,
    form_data: EventForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    chat = await Chats.get_chat_by_id(id, db=db)

    if not chat:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    await require_project_chat_owner(chat, user, db)

    if chat.user_id != user.id and not (user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    message = await Chats.get_message_by_id_and_message_id(id, message_id)
    if message and (message.get('user_id') or chat.user_id) != chat.user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    event_emitter = await get_event_emitter(
        {
            'user_id': chat.user_id,
            'chat_id': id,
            'message_id': message_id,
        }
    )

    try:
        if event_emitter:
            await event_emitter(form_data.model_dump())
        else:
            return False
        await publish_event(
            request,
            EVENTS.MESSAGE_EVENT_RECEIVED,
            actor=user,
            subject_id=message_id,
            data={'chat_id': id, 'event_type': form_data.type},
        )
        return True
    except Exception:
        return False


# Delete Chat By Id


@router.delete('/{id}', response_model=bool)
async def delete_chat_by_id(
    request: Request,
    id: str,
    empty_only: bool = False,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    if empty_only:
        chat = await Chats.get_chat_by_id_and_user_id(id, user.id, db=db)
        if not chat:
            return False
        await require_project_chat_owner(chat, user, db)
        result = await Chats.delete_empty_chat_by_id_and_user_id(id, user.id)
        if result:
            await stop_item_runs(request.app.state.redis, id)
            await publish_event(
                request,
                EVENTS.CHAT_DELETED,
                actor=user,
                subject_id=id,
                data={'owner_id': chat.user_id},
            )
        return result

    # Authorize before any side effect: cancelling a chat's in-flight tasks must
    # not be reachable for a chat the caller may not delete.
    if user.role == 'admin':
        chat = await Chats.get_chat_by_id(id, db=db)
        if chat and chat.user_id != user.id and not ENABLE_ADMIN_CHAT_ACCESS:
            chat = None
    else:
        if not await has_permission(user.id, 'chat.delete', await Config.get('user.permissions')):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
            )
        chat = await Chats.get_chat_by_id_and_user_id(id, user.id, db=db)

    if not chat:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    await require_project_chat_owner(chat, user, db)

    # Cancel any in-flight LLM tasks (streaming, title/tags generation) before
    # deleting the chat to prevent orphaned requests.
    await stop_item_runs(request.app.state.redis, id)
    await cleanup_before_chat_delete(request, user, chat)

    # Delete first so stopped sub-agents have no chat to report back to.
    if user.role == 'admin':
        result = await Chats.delete_chat_by_id(id, db=db)
    else:
        result = await Chats.delete_chat_by_id_and_user_id(id, user.id, db=db)

    # Cascade to internal child chats spawned from this one.
    for child_id in await Chats.get_internal_chat_ids_by_parent_id(id, chat.user_id):
        await stop_item_runs(request.app.state.redis, child_id)
        await Chats.delete_chat_by_id_and_user_id(child_id, chat.user_id)

    if result:
        await publish_event(
            request,
            EVENTS.CHAT_DELETED,
            actor=user,
            subject_id=id,
            data={'owner_id': chat.user_id},
        )
    return result


# Get Pinned Status By Id


@router.get('/{id}/pinned', response_model=bool | None)
async def get_pinned_status_by_id(
    id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    chat = await Chats.get_chat_pinned_by_id_and_user_id(id, user.id, db=db)
    if chat:
        return chat.pinned
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.DEFAULT())


# Pin Chat By Id


@router.post('/{id}/pin', response_model=ChatResponse | None)
async def pin_chat_by_id(
    request: Request, id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    if await Chats.is_chat_owner(id, user.id, db=db):
        chat = await Chats.toggle_chat_pinned_by_id(id, db=db)
        await publish_event(
            request,
            EVENTS.CHAT_PINNED if chat.pinned else EVENTS.CHAT_UNPINNED,
            actor=user,
            subject_id=id,
            subject_type='chat',
        )
        return await chat_response(chat, db=db)
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.DEFAULT())


# Clone Chat


class CloneForm(BaseModel):
    title: str | None = None


class ForkForm(BaseModel):
    message_id: str | None = None


@router.post('/{id}/fork', response_model=ChatResponse | None)
async def fork_chat_by_id(
    request: Request,
    id: str,
    form_data: ForkForm | None = None,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await require_chat_import_permission(request, user, db)

    chat = await Chats.get_accessible_chat_by_id(id, user, db=db)
    if not chat:
        chat = ChatResponse.model_validate(await get_shared_chat_by_id(id, user=user, db=db))

    is_snapshot = chat.id == chat.share_id
    is_owner = chat.user_id == user.id

    if not is_snapshot and await has_active_response(request, chat):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='Wait for the current response to finish before forking.',
        )

    history = (chat.chat or {}).get('history') or {}
    # A share token grants access to its snapshot, not later messages in the original chat.
    messages_map = history.get('messages') or {}
    if not is_snapshot:
        messages_map = await Chats.get_messages_map_by_chat_id(chat.id) or messages_map

    source_message_id = (
        (form_data.message_id if form_data else None) or chat.current_message_id or history.get('currentId')
    )
    if not source_message_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='chat has no messages to fork')

    try:
        fork_history, fork_messages = build_fork_history(messages_map, source_message_id)
    except ValueError as exc:
        detail = str(exc)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND if detail == 'message not found' else status.HTTP_400_BAD_REQUEST,
            detail=detail,
        ) from exc

    for message in fork_history['messages'].values():
        author = (history.get('messages', {}).get(message['id']) or {}).get('user')
        if isinstance(author, dict) and author.get('id') == message.get('user_id'):
            message['user'] = author
        if message.get('role') != 'assistant' or message.get('done') is not False:
            continue

        # An unfinished message is stale unless it is awaiting tool approval
        output = message.get('output')
        if isinstance(output, list) and any(
            isinstance(item, dict)
            and item.get('type') == 'function_call'
            and item.get('status') in {'pending', 'queued', 'requires_approval'}
            for item in output
        ):
            continue

        message['done'] = True

    updated_chat = {**(chat.chat or {})}
    updated_chat.pop('currentId', None)
    updated_chat.pop('share_mode', None)
    updated_chat.update(
        {
            'originalChatId': chat.id,
            'branchPointMessageId': source_message_id,
            'title': f'{chat.title} (fork)',
            'history': fork_history,
            'messages': fork_messages,
        }
    )
    if not is_owner:
        updated_chat = (await shared_chat_response(chat.model_copy(update={'chat': updated_chat}), user, db=db))['chat']
        messages = list((updated_chat.get('history', {}).get('messages') or {}).values())
        messages.extend(updated_chat.get('messages') or [])
        for message in messages:
            if (message.get('user_id') or chat.user_id) == chat.user_id:
                message['user_id'] = user.id
                if message.get('role') == 'user':
                    message['user'] = {'id': user.id, 'name': user.name}
    # A chat read through its share link carries its tags in meta; they are copied as links below.
    meta = {
        **({key: value for key, value in (chat.meta or {}).items() if key != 'tags'} if is_owner else {}),
        'forked_from': chat.id,
        'forked_from_message_id': source_message_id,
    }

    project = await get_source_project(chat, db)
    if project:
        if is_snapshot:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail='首版暂不支持将项目分享快照分叉到普通工作区，请在项目内分叉原聊天',
            )
        folder_id = chat.folder_id
        await prepare_project_chat(request, user, folder_id, updated_chat, db)
    else:
        folder_id = chat.folder_id if is_owner else None
        if folder_id is not None and not await has_folder_write_access(user.id, folder_id, db=db):
            folder_id = None

    meta = await fresh_workspace_meta(request, user, updated_chat, meta, folder_id)
    fork = await Chats.insert_new_chat(
        str(uuid4()),
        user.id,
        ChatForm(chat=updated_chat, folder_id=folder_id),
        db=db,
        internal_meta=meta,
    )

    if fork and is_owner:
        tags = await Tags.get_tags_by_resources('chat', [chat.id], db=db)
        tag_ids = [tag['id'] for tag in tags.get(chat.id, [])]
        await Tags.add_tags_to_resources('chat', {fork.id: tag_ids}, user.id, db=db)

    if fork and is_owner and chat.variables:
        fork = await Chats.update_chat_variables_by_id(fork.id, chat.variables, db=db, touch=False) or fork

    if not fork:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=ERROR_MESSAGES.DEFAULT())

    if is_owner and chat.pinned:
        fork = await Chats.toggle_chat_pinned_by_id(fork.id, db=db) or fork
    if 'history' not in fork.chat:
        fork = await Chats.get_chat_by_id(fork.id) or fork

    await publish_event(
        request,
        EVENTS.CHAT_CLONED,
        actor=user,
        subject_id=fork.id,
        data={'original_chat_id': id, 'forked_from_message_id': source_message_id},
    )
    return await chat_response(fork, db=db)


@router.post('/{id}/clone', response_model=ChatResponse | None)
async def clone_chat_by_id(
    request: Request,
    form_data: CloneForm,
    id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await require_chat_import_permission(request, user, db)

    chat = await Chats.get_chat_by_id_and_user_id(id, user.id, db=db)
    if chat:
        updated_chat = {
            **chat.chat,
            'originalChatId': chat.id,
            'branchPointMessageId': chat.chat['history']['currentId'],
            'title': form_data.title if form_data.title else f'Clone of {chat.title}',
        }
        await prepare_project_chat(request, user, chat.folder_id, updated_chat, db)

        chats = await Chats.import_chats(
            user.id,
            [
                ChatImportForm(
                    **{
                        'chat': updated_chat,
                        'meta': await fresh_workspace_meta(request, user, updated_chat, (await chat_response(chat, db=db)).meta, chat.folder_id),
                        'variables': chat.variables or {},
                        'pinned': chat.pinned,
                        'folder_id': chat.folder_id,
                    }
                )
            ],
            db=db,
        )

        if chats:
            chat = chats[0]
            await publish_event(
                request,
                EVENTS.CHAT_CLONED,
                actor=user,
                subject_id=chat.id,
                data={'original_chat_id': id},
            )
            return await chat_response(chat, db=db)
        else:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=ERROR_MESSAGES.DEFAULT(),
            )
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.DEFAULT())


# Clone Shared Chat By Id


@router.post('/{id}/clone/shared', response_model=ChatResponse | None)
async def clone_shared_chat_by_id(
    request: Request,
    id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await require_chat_import_permission(request, user, db)

    # Enforce access grants (owner and admins bypass)
    shared = await SharedChats.get_by_id(id, db=db)
    if shared and not (user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS) and shared.user_id != user.id:
        has_grant = await is_open_shared_chat(shared, db=db) or await AccessGrants.has_access(
            user_id=user.id,
            resource_type='shared_chat',
            resource_id=shared.chat_id,
            permission='read',
            db=db,
        )
        if not has_grant:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
            )

    chat = await Chats.get_chat_by_share_id(id, db=db) if shared else None
    if shared and shared.chat.get('share_mode') == 'continue' and await can_read_shared_chat(user, shared, db=db):
        chat = await Chats.get_chat_by_id(shared.chat_id, db=db)

    # Fallback: admins can also access any chat directly by chat ID
    if not chat and user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS:
        chat = await Chats.get_chat_by_id(id, db=db)

    if not chat:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if await get_source_project(chat, db):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='首版暂不支持将项目聊天分享副本迁移到普通工作区，请在项目内克隆或分叉',
        )

    updated_chat = {
        **(await shared_chat_response(chat, user, db=db))['chat'],
        'originalChatId': chat.id,
        'branchPointMessageId': chat.chat['history']['currentId'],
        'title': f'Clone of {chat.title}',
    }
    messages = list((updated_chat.get('history', {}).get('messages') or {}).values())
    messages.extend(updated_chat.get('messages') or [])
    for message in messages:
        if (message.get('user_id') or chat.user_id) == chat.user_id:
            message['user_id'] = user.id
            if message.get('role') == 'user':
                message['user'] = {'id': user.id, 'name': user.name}

    chats = await Chats.import_chats(
        user.id,
        [
            ChatImportForm(
                **{
                    'chat': updated_chat,
                    'meta': await fresh_workspace_meta(request, user, updated_chat, (await chat_response(chat, db=db)).meta),
                    'variables': {},
                    'pinned': chat.pinned,
                    'folder_id': None,
                }
            )
        ],
        db=db,
    )

    if chats:
        chat = chats[0]
        return await chat_response(chat, db=db)
    else:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=ERROR_MESSAGES.DEFAULT(),
        )


# Archive Chat


@router.post('/{id}/archive', response_model=ChatResponse | None)
async def archive_chat_by_id(
    request: Request,
    id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    chat = await Chats.get_chat_by_id_and_user_id(id, user.id, db=db)
    if chat:
        if chat.folder_id and await get_project_for_folder(chat.folder_id):
            now = int(time.time())
            await db.execute(
                update(Chat)
                .where(Chat.id == id, Chat.user_id == user.id)
                .values(archived=not chat.archived, updated_at=now, last_read_at=now)
            )
            await db.commit()
            chat = await Chats.get_chat_by_id_and_user_id(id, user.id, db=db)
        else:
            chat = await Chats.toggle_chat_archive_by_id(id, db=db)

        response = await chat_response(chat, db=db)
        if chat.archived:
            # Cancel any in-flight LLM tasks before archiving
            await stop_item_runs(request.app.state.redis, id)
        else:
            # Unarchived — ensure tag rows exist
            await Tags.ensure_tags_exist(response.meta.get('tags', []), user.id, db=db)

        await publish_event(
            request,
            EVENTS.CHAT_ARCHIVED if chat.archived else EVENTS.CHAT_UNARCHIVED,
            actor=user,
            subject_id=id,
            subject_type='chat',
        )
        return await chat_response(chat, db=db)
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.DEFAULT())


# Share chat


@router.post('/{id}/share', response_model=ChatResponse | None)
async def share_chat_by_id(
    request: Request,
    id: str,
    form_data: ShareChatForm | None = None,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    if user.role != 'admin' and not await has_permission(user.id, 'chat.share', await Config.get('user.permissions')):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

    chat = await Chats.get_chat_by_id_and_user_id(id, user.id, db=db)
    if not chat:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

    if await get_source_project(chat, db):
        raise HTTPException(status_code=409, detail='项目会话仅限所属账号，不支持分享')

    # If a share already exists, re-snapshot it
    if chat.share_id:
        shared = await SharedChats.update(chat.share_id, form_data, db=db)
        if shared:
            chat = await Chats.get_chat_by_id(id, db=db)
            await publish_event(
                request,
                EVENTS.CHAT_SHARED,
                actor=user,
                subject_id=id,
                data={'share_id': chat.share_id, 'updated': True},
            )
            return await chat_response(chat, db=db)

    # Create a new share
    shared = await SharedChats.create(id, user.id, db=db, share_mode=form_data.share_mode if form_data else None)
    if not shared:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=ERROR_MESSAGES.DEFAULT())

    chat = await Chats.update_chat_share_id_by_id(id, shared.id, db=db)
    if not chat:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=ERROR_MESSAGES.DEFAULT())

    await publish_event(
        request,
        EVENTS.CHAT_SHARED,
        actor=user,
        subject_id=id,
        data={'share_id': shared.id},
    )
    return await chat_response(chat, db=db)


# Delete shared chat


@router.delete('/{id}/share', response_model=bool | None)
async def delete_shared_chat_by_id(
    request: Request, id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    chat = await Chats.get_chat_by_id_and_user_id(id, user.id, db=db)
    if not chat:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

    await SharedChats.delete_by_chat_id(id, db=db)

    if chat.share_id:
        await Chats.update_chat_share_id_by_id(id, None, db=db)

    await AccessGrants.set_access_grants('shared_chat', id, [], db=db)

    await publish_event(
        request,
        EVENTS.CHAT_UNSHARED,
        actor=user,
        subject_id=id,
        data={'share_id': chat.share_id},
    )
    return True


# Update Shared Chat Access By Id


class ChatAccessGrantsForm(BaseModel):
    access_grants: list[dict]
    share_mode: ChatShareMode = None


@router.post('/shared/{id}/access/update', response_model=ChatResponse | None)
async def update_shared_chat_access_by_id(
    request: Request,
    id: str,
    form_data: ChatAccessGrantsForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    if user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS:
        chat = await Chats.get_chat_by_id(id, db=db)
    else:
        chat = await Chats.get_chat_by_id_and_user_id(id, user.id, db=db)
    if not chat:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if await get_source_project(chat, db):
        raise HTTPException(status_code=409, detail='项目会话仅限所属账号，不支持分享')

    form_data.access_grants = await validate_access_grants(
        await Config.get('user.permissions'),
        user.id,
        user.role,
        form_data.access_grants,
        resource_type='shared_chat',
        db=db,
    )

    await AccessGrants.set_access_grants('shared_chat', id, form_data.access_grants, db=db)
    if 'share_mode' in form_data.model_fields_set and chat.share_id:
        await SharedChats.set_share_mode(chat.share_id, form_data.share_mode, db=db)
    from open_webui.socket.main import refresh_access

    await refresh_access(f'chat:{id}')

    return await chat_response(chat, db=db)


# Get Shared Chat Access By Id


@router.get('/shared/{id}/access', response_model=list)
async def get_shared_chat_access_by_id(
    id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    if user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS:
        chat = await Chats.get_chat_by_id(id, db=db)
    else:
        chat = await Chats.get_chat_by_id_and_user_id(id, user.id, db=db)
    if not chat:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    await require_project_chat_owner(chat, user, db)

    grants = await AccessGrants.get_grants_by_resource('shared_chat', id, db=db)
    return [
        {
            'id': g.id,
            'principal_type': g.principal_type,
            'principal_id': g.principal_id,
            'permission': g.permission,
        }
        for g in grants
    ]


# Update Chat Folder Id By Id


class ChatFolderIdForm(BaseModel):
    folder_id: str | None = None


@router.post('/{id}/unread')
async def mark_chat_unread_by_id(
    id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    chat = await Chats.mark_chat_unread_by_id(id, user.id, db=db)
    if not chat:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    folder_id = await Chats.get_chat_folder_id(id, user.id, db=db)
    return {
        'chat_id': id,
        'last_read_at': chat.last_read_at,
        'folder_id': folder_id,
        'folder_unread_counts': await get_folder_unread_counts(user.id, db=db),
    }


class DraftWorkspaceFile(BaseModel):
    machine_id: str
    path: str


class PromotedProject(FolderModel):
    file_handoff: list[WorkspaceFileTransfer] = Field(default_factory=list)


class QuickChatProjectForm(BaseModel):
    parent_id: str | None = None
    prompt_excerpt: str = ''
    model_ids: list[str] = Field(min_length=1)
    params: dict
    terminal_ids: list[str]
    workspace_files: list[DraftWorkspaceFile] = Field(default_factory=list)


class ContinueInProjectForm(BaseModel):
    parent_id: str | None = None
    model_id: str | None = None


async def existing_chat_project(chat, user, db):
    folder = await db.get(Folder, chat.folder_id) if chat and chat.folder_id else None
    if folder and folder.user_id == user.id and project_config(folder):
        saved = (chat.meta or {}).get('workspace_handoff') or {}
        files = saved['files'] if saved.get('project_id') == folder.id else []
        return PromotedProject(**FolderModel.model_validate(folder).model_dump(), file_handoff=files)
    raise HTTPException(status_code=409, detail='会话归属已变更，请刷新后继续。')


@router.post('/{id}/auto-project', response_model=PromotedProject | None)
async def promote_quick_chat(
    id: str, form_data: QuickChatProjectForm, request: Request, background_tasks: BackgroundTasks,
    user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session),
):
    return await create_project_from_quick_chat(id, request, user, db, background_tasks.add_task, automatic=form_data)


@router.post('/{id}/continue-in-project', response_model=PromotedProject)
async def continue_chat_in_project(
    id: str, form_data: ContinueInProjectForm, request: Request, background_tasks: BackgroundTasks,
    user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session),
):
    return await create_project_from_quick_chat(
        id, request, user, db, background_tasks.add_task, parent_id=form_data.parent_id, model_id=form_data.model_id,
    )


async def create_project_from_quick_chat(
    id, request, user, db, schedule_details, *, automatic=None, parent_id=None, model_id=None, from_tool=False,
):
    from open_webui.utils.project_chat import promotion_lock

    async with promotion_lock(request.app.state.redis, id):
        return await _promote_quick_chat(
            id, request, user, db, schedule_details, automatic=automatic, parent_id=parent_id,
            model_id=model_id, from_tool=from_tool,
        )


async def _promote_quick_chat(id, request, user, db, schedule_details, *, automatic, parent_id, model_id, from_tool):
    from open_webui.routers.folders import check_folders_permission

    def unavailable(detail):
        if automatic is not None:
            return None
        raise HTTPException(status_code=409, detail=detail)

    if automatic is not None:
        threshold = await Config.get('folders.auto_project_message_threshold', db=db)
        if not threshold or not automatic.terminal_ids:
            return None
    await check_folders_permission(request, user, db=db)
    chat = await db.get(Chat, id)
    if not chat or chat.user_id != user.id:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.NOT_FOUND)
    terminal_chat = (chat.meta or {}).get('workspace_engine') == 'terminal'
    if terminal_chat and automatic is not None:
        return None
    if (chat.meta or {}).get('workspace_cleanup_terminal_id'):
        await finish_chat_workspace_cleanup(request, user, chat, db)
    if chat.folder_id:
        project = await existing_chat_project(chat, user, db)
        return project or unavailable('此会话已移入文件夹，请刷新后重试。')
    if chat.archived or (chat.meta or {}).get('internal'):
        return unavailable('仅支持未归档的快速聊天。')
    if not terminal_chat and chat.chat.get('workspace_has_files'):
        return unavailable('此会话已有独立工作区文件，请先下载并移除这些文件，再转入项目。')
    if not from_tool and await has_active_runs(request.app.state.redis, id):
        return unavailable('请等当前回复结束后再转入项目。')
    messages = await ChatMessages.get_messages_map_by_chat_id(id, db=db)
    if automatic is not None:
        history = get_message_list(messages, automatic.parent_id)
        if sum(message.get('role') == 'user' for message in history) + 1 < threshold:
            return None
        model_ids, params, terminal_ids = automatic.model_ids, automatic.params, automatic.terminal_ids
        prompt_excerpt = automatic.prompt_excerpt
    else:
        current_message_id = chat.current_message_id or (chat.chat.get('history') or {}).get('currentId')
        history = get_message_list(messages, parent_id or current_message_id)
        if not history:
            return unavailable('此会话还没有可继续的消息。')
        saved_models = chat.chat.get('models') or []
        model_id = model_id or next(
            (message['model'] for message in reversed(history) if message.get('role') == 'assistant' and message.get('model')),
            saved_models[0] if saved_models else None,
        )
        if from_tool:
            model = request.app.state.MODELS.get(model_id)
        else:
            models = await get_all_models(request, user=user)
            model = next((item for item in models if item['id'] == model_id), None)
        if not model or not ((model.get('info') or {}).get('meta', {}).get('capabilities') or {}).get('terminal', True):
            return unavailable('当前模型无法使用项目 Terminal，请切换到支持 Terminal 的模型。')
        model_ids = [model_id]
        params = chat.chat.get('params') or {}
        prompt_excerpt = ''
        terminal_ids = [item['id'] for item in await Config.get('machines.connections', []) or [] if item.get('id')]
    if terminal_chat and (bound := chat.meta.get('workspace_terminal_id')):
        terminal_ids = [bound]
    terminal_errors = {}
    for terminal_id in dict.fromkeys(terminal_ids):
        try:
            await validate_project_terminal(request, user, terminal_id)
            break
        except HTTPException as exc:
            if exc.status_code not in (403, 409):
                raise
            terminal_errors[exc.detail] = exc.status_code
    else:
        if automatic is not None:
            return None
        if terminal_errors:
            raise HTTPException(status_code=max(terminal_errors.values()), detail='；'.join(terminal_errors))
        return unavailable('没有可用的项目 Terminal。')

    draft = [{'type': 'filesystem', 'session_id': id, **file.model_dump()} for file in automatic.workspace_files] if automatic else []
    transfers, sources = ({}, {}) if terminal_chat else await prepare_workspace_handoff(
        request, user, id, model_ids[0], [*history, {'role': 'user', 'files': draft}],
    )

    # 目录发布后即使回执丢失，重试也能命中同一目标的复制回执。
    project_id = str(uuid5(NAMESPACE_URL, f'open-webui:chat-project:{user.id}:{id}') if terminal_chat else uuid4())
    # 先取得会话写锁，避免两个标签页各自创建一个项目。
    claimed = await db.scalar(
        update(Chat)
        .where(Chat.id == id, Chat.user_id == user.id, Chat.folder_id.is_(None), Chat.archived.is_(False))
        .values(folder_id=Chat.folder_id).returning(Chat).execution_options(populate_existing=True)
    )
    if claimed is None:
        await db.rollback()
        project = await existing_chat_project(await db.get(Chat, id), user, db)
        return project or unavailable('会话状态已变更，请刷新后重试。')
    if (not terminal_chat and claimed.chat.get('workspace_has_files')) or (claimed.meta or {}).get('internal'):
        await db.rollback()
        return unavailable('会话状态已变更，请刷新后重试。')

    name = await unique_project_name(db, user.id, project_id, '对话项目')
    defaults = {key: value for key, value in params.items() if key not in ('machine_id', 'terminal_id')}
    now = int(time.time())
    project = FolderModel(
        id=project_id, user_id=user.id, name=name, created_at=now, updated_at=now, is_expanded=True,
        data={
            'project': {'version': 1, 'terminal_id': terminal_id, 'archived': False},
            'description': '',
            'model_ids': model_ids, 'params': defaults,
        },
    )
    staged_files = []
    if terminal_chat:
        body, staged_files = await stage_terminal_chat(request, user, claimed, project_id, terminal_id, new_project=True, db=db)
    else:
        body = dict(claimed.chat)
        bind_project_chat(body, terminal_id)
    claimed.folder_id = project_id
    claimed.chat = body
    if transfers:
        claimed.meta = {**(claimed.meta or {}), 'workspace_handoff': {
            'project_id': project_id,
            'files': [item.model_dump() | {'error': '尚未收到项目文件回执'} for item in transfers.values()],
        }}
    db.add(Folder(**project.model_dump()))
    await db.commit()
    await finish_workspace_handoff(request, user, id, project_id, terminal_id, transfers, sources, db)
    await finish_chat_workspace_cleanup(request, user, claimed, db)
    project = PromotedProject(**project.model_dump(), file_handoff=staged_files or list(transfers.values()))
    await publish_event(request, EVENTS.FOLDER_CREATED, actor=user, subject_id=project_id,
                        data={'name': name, 'parent_id': None, 'owner_id': user.id})
    await publish_event(request, EVENTS.CHAT_FOLDER_UPDATED, actor=user, subject_id=id, data={'folder_id': project_id})
    schedule_details(generate_project_details, request, user, project_id, name, model_ids[0], defaults, history, prompt_excerpt)
    from open_webui.socket.main import emit_to_users

    await emit_to_users('chat:project', {'chat_id': id, 'folder': project.model_dump()}, [user.id])
    return project


@router.post('/{id}/folder', response_model=ChatResponse | None)
async def update_chat_folder_id_by_id(
    request: Request,
    id: str,
    form_data: ChatFolderIdForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    from open_webui.utils.project_chat import promotion_lock

    async with promotion_lock(request.app.state.redis, id):
        return await _move_chat_folder(request, id, form_data, user, db)


async def _move_chat_folder(request, id, form_data, user, db):
    chat = await Chats.get_chat_by_id(id, db=db)
    if chat and chat.user_id != user.id:
        if not await has_folder_move_access(user.id, chat.folder_id, form_data.folder_id, db=db):
            source_folder = (
                await Folders.get_folder_by_id_and_user_id(chat.folder_id, user.id, db=db) if chat.folder_id else None
            )
            if source_folder and (
                form_data.folder_id is None
                or await has_folder_write_access(user.id, form_data.folder_id, db=db)
            ):
                await resolve_chat_move_projects(chat.folder_id, form_data.folder_id)
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.DEFAULT())
    if chat:
        # None is allowed: it moves the chat out of any folder.
        if form_data.folder_id is not None and not await has_folder_write_access(user.id, form_data.folder_id, db=db):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=ERROR_MESSAGES.NOT_FOUND,
            )

        project, entering_project = await resolve_chat_move_projects(
            chat.folder_id, form_data.folder_id, allow_project_entry=chat.user_id == user.id
        )
        if project and not await has_folder_write_access(user.id, project.id, db=db):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
        if entering_project:
            chat = await move_chat_into_project(request, user, chat, project, form_data.folder_id, db)
        else:
            chat = await Chats.update_chat_folder_id_by_id_and_user_id(
                id, user.id, form_data.folder_id, source_folder_id=chat.folder_id, db=db
            )
        if chat is None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='会话移动失败，请刷新后重试。')
        if entering_project or (chat.meta or {}).get('workspace_cleanup_terminal_id'):
            await finish_chat_workspace_cleanup(request, user, chat, db)
        await publish_event(
            request,
            EVENTS.CHAT_FOLDER_UPDATED,
            actor=user,
            subject_id=id,
            data={'folder_id': form_data.folder_id},
        )
        if chat.user_id != user.id:
            return await shared_chat_response(chat, user, db=db)
        return await chat_response(chat, db=db)
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.DEFAULT())


# Get Chat Tags By Id


@router.get('/{id}/tags', response_model=list[TagModel])
async def get_chat_tags_by_id(id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)):
    chat = await Chats.get_accessible_chat_by_id(
        id,
        user,
        db=db,
    )

    if chat:
        return await Tags.get_tags_by_resource('chat', id, db=db)
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.NOT_FOUND)


# Add Chat Tag By Id


async def get_chat_with_tag_access(id: str, user, db: AsyncSession):
    """The chat whose tags this user may change: their own, or any chat in a folder they can edit.

    Tags are the chat owner's records, so a folder editor's change is made in the owner's tags.
    """
    chat = await Chats.get_chat_by_id_and_user_id(id, user.id, db=db)
    if chat:
        return chat
    chat = await Chats.get_chat_by_id(id, db=db)
    if (
        chat
        and chat.folder_id
        and (user.role == 'admin' or await has_folder_write_access(user.id, chat.folder_id, db=db))
    ):
        return chat
    return None


@router.post('/{id}/tags', response_model=list[TagModel])
async def add_tag_by_id_and_tag_name(
    request: Request,
    id: str,
    form_data: TagForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    chat = await get_chat_with_tag_access(id, user, db)
    if chat:
        tags = await Tags.get_tags_by_resources('chat', [id], db=db)
        tag_id = get_tag_id(form_data.name)

        if tag_id == 'none':
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT("Tag name cannot be 'None'"),
            )

        if tag_id not in [tag['id'] for tag in tags.get(id, [])]:
            await Tags.add_tag_to_resource('chat', id, form_data.name, chat.user_id, db=db)
            await publish_event(
                request,
                EVENTS.CHAT_TAG_ADDED,
                actor=user,
                subject_id=id,
                data={'tag': form_data.name},
            )

        return await Tags.get_tags_by_resource('chat', id, db=db)
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.DEFAULT())


# Delete Chat Tag By Id


@router.delete('/{id}/tags', response_model=list[TagModel])
async def delete_tag_by_id_and_tag_name(
    request: Request,
    id: str,
    form_data: TagForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    chat = await get_chat_with_tag_access(id, user, db)
    if chat:
        await Tags.remove_tag_from_resource('chat', id, form_data.name, chat.user_id, db=db)
        await publish_event(
            request,
            EVENTS.CHAT_TAG_REMOVED,
            actor=user,
            subject_id=id,
            data={'tag': form_data.name},
        )

        return await Tags.get_tags_by_resource('chat', id, db=db)
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=ERROR_MESSAGES.NOT_FOUND)


class TagColorForm(BaseModel):
    name: str
    # A palette name chosen by the frontend, e.g. 'blue'; the server only stores it.
    color: str = Field(min_length=1, max_length=32, pattern=r'^[a-z][a-z0-9-]*$')


@router.patch('/{id}/tags', response_model=list[TagModel])
async def update_chat_tag_color(
    request: Request,
    id: str,
    form_data: TagColorForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    chat = await get_chat_with_tag_access(id, user, db)
    tags = await Tags.get_tags_by_resources('chat', [id], db=db)
    if not chat or get_tag_id(form_data.name) not in [tag['id'] for tag in tags.get(id, [])]:
        raise HTTPException(status_code=403, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    if not await Tags.update_tag_color_by_name_and_user_id(form_data.name, chat.user_id, form_data.color, db=db):
        raise HTTPException(status_code=403, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    await publish_event(request, EVENTS.CHAT_UPDATED, actor=user, subject_id=id, data={'tag': form_data.name})
    return await Tags.get_tags_by_resource('chat', id, db=db)
