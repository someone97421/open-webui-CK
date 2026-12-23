import logging
import mimetypes
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from open_webui.config import UPLOAD_DIR
from open_webui.constants import ERROR_MESSAGES
from open_webui.events import EVENTS, publish_event
from open_webui.internal.db import get_async_session
from open_webui.models.access_grants import AccessGrants
from open_webui.models.artifacts import Artifacts
from open_webui.models.automations import AutomationResponse, AutomationRuns, Automations, hide_webhook_token
from open_webui.models.canvases import Canvases
from open_webui.models.chat_messages import ChatMessages
from open_webui.models.chats import FOLDER_PRIORITIES, NO_FOLDER_PRIORITY, Chat, Chats
from open_webui.models.config import Config
from open_webui.models.chat_views import read_bounded_view
from open_webui.models.folder_views import FolderViewStateForm, FolderViewStates
from open_webui.models.folders import (
    FolderForm,
    FolderModel,
    FolderNameIdResponse,
    Folders,
    FolderUpdateForm,
    folder_status_ids,
)
from open_webui.models.groups import Groups
from open_webui.models.memories import Memories
from open_webui.models.notes import NoteListResponse, Notes, NoteUserResponse
from open_webui.models.pins import delete_resource_pins
from open_webui.models.shared_chats import ChatShareMode
from open_webui.models.tasks import Tasks, task_statuses
from open_webui.models.users import UserResponse, Users
from open_webui.retrieval.vector.async_client import ASYNC_VECTOR_DB_CLIENT
from open_webui.routers.notes import check_notes_access, truncate_note_data
from open_webui.socket.main import close_canvas, close_note
from open_webui.runs import has_active_runs, stop_item_runs
from open_webui.utils.access_control import (
    has_permission,
    validate_access_grants,
)
from open_webui.utils.access_control.files import (
    can_read_all_folder_files,
    get_accessible_folder_files,
    get_owner_accessible_folder_files,
)
from open_webui.utils.artifacts import can_use_artifacts, delete_artifact
from open_webui.utils.auth import get_admin_user, get_verified_user
from open_webui.utils.projects import get_project_for_folder, project_config, validate_project_terminal
from open_webui.utils.skill_policy import folder_attachments, skill_available, validate_attachment_defaults
from open_webui.utils.machines import machine_id_of
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)


router = APIRouter()

# Folder list and board views page through a folder's chats this many at a time.
FOLDER_PAGE_SIZE = 50
FolderActivity = Literal['unread', 'generating', 'waiting_for_approval', 'idle']


from open_webui.utils.access_control.folders import has_folder_access as _has_folder_access
from open_webui.utils.access_control.tasks import unassign_tasks_without_access


async def get_folder_unread_counts(user_id: str, db: AsyncSession | None = None) -> dict[str, int]:
    folders = await Folders.get_folders_by_user_id(user_id, db=db)
    parent_by_id = {folder.id: folder.parent_id for folder in folders}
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


async def get_folder_last_activity(folder_ids: list[str], db: AsyncSession) -> dict[str, int]:
    if not folder_ids:
        return {}
    result = await db.execute(
        select(Chat.folder_id, func.max(Chat.updated_at))
        .where(
            Chat.folder_id.in_(folder_ids),
            Chat.archived == False,
            Chat.meta['internal'].as_boolean().is_not(True),
        )
        .group_by(Chat.folder_id)
    )
    return {folder_id: updated_at or 0 for folder_id, updated_at in result.all()}


async def check_folders_permission(request: Request, user, db=None):
    """Verify the folders feature is enabled and the user has permission."""
    config = await Config.get_many('folders.enable', 'user.permissions')
    if config.get('folders.enable') is False:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )
    if user.role != 'admin' and not await has_permission(
        user.id,
        'features.folders',
        config.get('user.permissions'),
        db=db,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )


def validate_project_data(data: dict | None) -> dict | None:
    project = (data or {}).get('project')
    if project is None:
        return None
    if (
        not isinstance(project, dict)
        or type(project.get('version')) is not int
        or project['version'] != 1
        or not isinstance(project.get('terminal_id'), str)
        or not project['terminal_id'].strip()
        or type(project.get('archived')) is not bool
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='项目配置需要 version=1、非空 terminal_id 和布尔值 archived',
        )
    return project


def require_project_owner(folder, user):
    if folder and (folder.data or {}).get('project') is not None and folder.user_id != user.id and user.role != 'admin':
        raise HTTPException(status_code=404, detail='项目不存在或不属于当前账号')


async def validate_project_update(request: Request, user, folder, data: dict, db: AsyncSession):
    previous = project_config(folder)
    if previous and previous.get('deleting'):
        raise HTTPException(status_code=409, detail='项目正在删除，请重试删除完成清理')
    if previous and isinstance(data.get('project'), dict):
        data['project'] = {**previous, **data['project']}
    project = validate_project_data(data)
    if not previous and not project:
        return

    if folder.user_id != user.id and user.role != 'admin':
        raise HTTPException(status_code=404, detail='项目不存在或不属于当前账号')
    if project and not previous and (data.get('share_mode') or (folder.data or {}).get('share_mode') or await AccessGrants.get_grants_by_resource('folder', folder.id, db=db)):
        raise HTTPException(status_code=409, detail='项目仅限当前账号，请先取消分组共享后再转换为项目')

    children = await Folders.get_children_folders_by_id_and_user_id(folder.id, folder.user_id, db=db) or []
    folder_ids = [folder.id, *[child.id for child in children]]
    has_chats = (
        await db.execute(select(Chat.id).where(Chat.folder_id.in_(folder_ids)).limit(1))
    ).scalar_one_or_none() is not None
    if previous and has_chats and (not project or previous['terminal_id'] != project['terminal_id']):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='项目已有聊天，不能更换 Terminal 或移除项目标记；首版暂不支持工作区迁移',
        )
    if project:
        if folder.parent_id:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='项目只能位于顶层')
        if not previous and (has_chats or children or folder.items or (folder.data or {}).get('files')):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail='非空文件夹不能直接升级为项目；首版暂不支持工作区迁移',
            )
        if not previous or project['terminal_id'] != previous['terminal_id']:
            await validate_project_terminal(request, user, project['terminal_id'])


async def validate_skill_binding(request, user, skill_id, effective, db=None):
    from open_webui.utils.skill_packages import get_package, parse_terminal_package_id

    if skill_id.startswith('terminal:'):
        terminal_id, scope, scope_id, _ = parse_terminal_package_id(skill_id)
        if (
            scope != 'project' or scope_id != effective.get('project_id')
            or terminal_id != effective.get('terminal_id')
        ):
            raise HTTPException(400, 'Terminal Skill 只能挂载到所属项目')
    skill = await get_package(request, user, skill_id, db=db)
    if not skill_available(skill, effective['mode'], terminal_available=bool(effective.get('terminal_id'))):
        raise HTTPException(400, 'Skill 未启用或不适用于该分组模式')


async def validate_new_skill_defaults(request, user, data, *, folder=None, parent_id=None, db=None):
    if not data or not isinstance(data.get('skill_ids'), list):
        return
    effective = await folder_attachments(folder.id if folder else parent_id, user, db)
    previous = set(effective['skill_ids'])
    added = [id for id in data['skill_ids'] if id not in previous]
    if not added:
        return
    effective['mode'] = 'assistant' if effective['mode'] == 'chat' else effective['mode']
    project = validate_project_data(data)
    if project:
        effective.update(mode='project', terminal_id=project['terminal_id'], project_id=folder.id if folder else None)
    for skill_id in added:
        await validate_skill_binding(request, user, skill_id, effective, db)


# Get Folders


async def get_shared_folders(user, db: AsyncSession) -> tuple[list[FolderModel], dict[str, str]]:
    """Folders shared with or by the user, with the folders inside them, and the permission on each."""
    groups = await Groups.get_groups_by_member_id(user.id, db=db, include_inherited=True)
    permissions = await Folders.get_shared_folder_ids_for_user(user.id, {group.id for group in groups}, db=db)
    folders = {
        folder.id: folder for folder in await Folders.get_folders_by_ids(list(permissions), db=db)
        if not project_config(folder)
    }

    for folder in list(folders.values()):
        children = await Folders.get_children_folders_by_id_and_user_id(folder.id, folder.user_id, db=db)
        for child in children or []:
            if project_config(child):
                continue
            folders.setdefault(child.id, child)
            # A weaker direct grant must not hide inherited write access.
            if permissions.get(child.id) != 'write':
                permissions[child.id] = permissions[folder.id]

    return list(folders.values()), permissions


@router.get('/', response_model=list[FolderNameIdResponse])
async def get_folders(
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Get the user's own folders and the ones shared with them."""
    await check_folders_permission(request, user, db=db)

    folders = await Folders.get_folders_by_user_id(user.id, db=db)
    parent_by_id = {folder.id: folder.parent_id for folder in folders}

    def is_in_parent_cycle(folder_id):
        seen_ids = {folder_id}
        current_id = parent_by_id.get(folder_id)
        while current_id and current_id not in seen_ids:
            seen_ids.add(current_id)
            current_id = parent_by_id.get(current_id)
        return current_id == folder_id

    user_group_ids = None
    if user.role != 'admin' and any(folder.data and 'files' in folder.data for folder in folders):
        user_group_ids = {
            group.id for group in await Groups.get_groups_by_member_id(user.id, db=db, include_inherited=True)
        }

    # Verify folder data integrity
    folder_list = []
    for folder in folders:
        # A missing or looping parent hides the folder from the tree, so put it back at the root
        if folder.parent_id and (folder.parent_id not in parent_by_id or is_in_parent_cycle(folder.id)):
            parent_by_id[folder.id] = None
            folder = await Folders.update_folder_parent_id_by_id_and_user_id(folder.id, user.id, None, db=db)

        if folder.data and 'files' in folder.data:
            accessible_files = await get_accessible_folder_files(
                folder.data['files'], user, db=db, user_group_ids=user_group_ids
            )
            if len(accessible_files) != len(folder.data.get('files', [])):
                folder.data['files'] = accessible_files
                await Folders.update_folder_by_id_and_user_id(
                    folder.id, user.id, FolderUpdateForm(data=folder.data), db=db
                )

        folder_list.append(folder)

    unread_counts = await get_folder_unread_counts(user.id, db=db)

    shared_folders, permissions = await get_shared_folders(user, db)
    owners = await Users.get_users_by_user_ids([folder.user_id for folder in shared_folders], db=db)
    owner_names = {owner.id: owner.name for owner in owners}
    folder_list += [folder for folder in shared_folders if folder.user_id != user.id]
    last_activity = await get_folder_last_activity([folder.id for folder in folder_list], db)

    return [
        FolderNameIdResponse(
            **folder.model_dump(),
            project=project_config(folder),
            unread_count=unread_counts.get(folder.id, 0),
            last_activity_at=last_activity.get(folder.id, 0),
            machine_id=machine_id_of(folder.data or {}),
            directory=(folder.data or {}).get('working_directory'),
            owner_name=owner_names.get(folder.user_id, 'Unknown') if folder.id in permissions else None,
            write_access=folder.user_id == user.id or permissions[folder.id] == 'write',
        )
        for folder in folder_list
    ]


# Folders to continue in: a chat running or waiting, or tabs left open.


class ActiveFolderResponse(BaseModel):
    id: str
    name: str
    machine_id: str | None = None
    directory: str | None = None
    waiting: bool = False
    running: bool = False
    terminals: int = 0
    ports: list[int] = []
    tabs: list[str] = []
    updated_at: int = 0


@router.get('/active', response_model=list[ActiveFolderResponse])
async def get_active_folders(
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_folders_permission(request, user, db=db)
    folders = {folder.id: folder for folder in await Folders.get_folders_by_user_id(user.id, db=db)}
    shared_folders, _ = await get_shared_folders(user, db)
    for folder in shared_folders:
        folders.setdefault(folder.id, folder)
    folder_ids = list(folders)
    in_progress_chats = await Chats.get_in_progress_chats(user.id, folder_ids, db=db)
    views = await FolderViewStates.get_by_folder_ids(user.id, folder_ids, db)

    active = {
        folder.id: ActiveFolderResponse(
            id=folder.id,
            name=folder.name,
            machine_id=machine_id_of(folder.data or {}),
            directory=(folder.data or {}).get('working_directory'),
        )
        for folder in folders.values()
    }
    for chat_id, (folder_id, waiting, updated_at) in in_progress_chats.items():
        if waiting:
            active[folder_id].waiting = True
        elif await has_active_runs(request.app.state.redis, chat_id):
            active[folder_id].running = True
        else:
            continue
        active[folder_id].updated_at = max(active[folder_id].updated_at, updated_at)
    for folder_id, view in views.items():
        # These are tabs left open; whether the machine still runs them is not asked.
        tabs = ((view.state or {}).get('panels') or {}).get('tabs') or []
        # The main chat tab is the folder page itself.
        if not any(
            tab.get('id') != 'main-chat' and tab.get('kind') in ('chat', 'file', 'terminal', 'browser', 'desktop')
            for tab in tabs
        ):
            continue
        active[folder_id].tabs = [
            tab['label']
            for tab in tabs
            if tab.get('id') != 'main-chat' and tab.get('kind') in ('chat', 'file') and tab.get('label')
        ][:2]
        active[folder_id].terminals = sum(tab.get('kind') == 'terminal' for tab in tabs)
        active[folder_id].ports = sorted(
            {
                int(match[1])
                for tab in tabs
                if tab.get('kind') == 'browser'
                # The label becomes the page's title, so the port is read from the address.
                and (
                    match := re.match(
                        r'https?://(?:localhost|127\.0\.0\.1):(\d{1,5})(?:[/?#]|$)', tab.get('path') or ''
                    )
                )
            }
        )
        active[folder_id].updated_at = max(active[folder_id].updated_at, view.updated_at)

    results = [folder for folder in active.values() if folder.updated_at]
    results.sort(
        key=lambda folder: (
            folder.waiting,
            folder.running,
            folder.updated_at,
        ),
        reverse=True,
    )
    return results[:3]


# Create Folder


@router.post('/')
async def create_folder(
    request: Request,
    form_data: FolderForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_folders_permission(request, user, db=db)
    validate_attachment_defaults(form_data.data)
    project = validate_project_data(form_data.data)
    await validate_new_skill_defaults(request, user, form_data.data, parent_id=form_data.parent_id, db=db)
    if project:
        if form_data.parent_id:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='项目只能位于顶层')
        await validate_project_terminal(request, user, project['terminal_id'])
    if form_data.parent_id and await get_project_for_folder(form_data.parent_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='首版项目暂不支持子文件夹')
    folder = await Folders.get_folder_by_parent_id_and_user_id_and_name(
        form_data.parent_id, user.id, form_data.name, db=db
    )

    if folder:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT('Folder already exists'),
        )

    if (
        form_data.data
        and 'files' in form_data.data
        and not await can_read_all_folder_files(form_data.data['files'], user, db=db)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    # Check if creating a subfolder in a shared folder
    if form_data.parent_id:
        parent = await Folders.get_folder_by_id(form_data.parent_id, db=db)
        if parent and parent.user_id != user.id:
            # Creating subfolder in someone else's shared folder
            if user.role != 'admin' and not await _has_folder_access(user.id, parent, 'write', db):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
                )
            if user.role != 'admin' and (form_data.data or {}).get('share_mode') is not None:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
                )
            if form_data.data and 'files' in form_data.data:
                owner = await Users.get_user_by_id(parent.user_id, db=db)
                if not owner:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=ERROR_MESSAGES.NOT_FOUND,
                    )
                if not await can_read_all_folder_files(form_data.data['files'], owner, db=db):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
                    )
            # Create as the folder owner's subfolder (keep tree consistent)
            try:
                folder = await Folders.insert_new_folder(parent.user_id, form_data, form_data.parent_id, db=db)
                await publish_event(
                    request,
                    EVENTS.FOLDER_CREATED,
                    actor=user,
                    subject_id=folder.id,
                    data={'name': folder.name, 'parent_id': folder.parent_id, 'owner_id': folder.user_id},
                )
                return folder
            except Exception as e:
                log.exception(e)
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ERROR_MESSAGES.DEFAULT('Error creating folder'),
                )

    try:
        folder = await Folders.insert_new_folder(user.id, form_data, form_data.parent_id, db=db)
        await publish_event(
            request,
            EVENTS.FOLDER_CREATED,
            actor=user,
            subject_id=folder.id,
            data={'name': folder.name, 'parent_id': folder.parent_id, 'owner_id': folder.user_id},
        )
        return folder
    except Exception as e:
        log.exception(e)
        log.error('Error creating folder')
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT('Error creating folder'),
        )


# Get Shared Folders


@router.get('/shared')
async def list_shared_folders(
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Get folders shared with or by the current user."""
    await check_folders_permission(request, user, db=db)
    shared_folders, folder_perms = await get_shared_folders(user, db)

    owners = await Users.get_users_by_user_ids([folder.user_id for folder in shared_folders], db=db)
    owner_names = {owner.id: owner.name for owner in owners}

    results = [
        {
            **folder.model_dump(),
            'project': project_config(folder),
            'owner_name': owner_names.get(folder.user_id, 'Unknown'),
            'permission': 'write' if folder.user_id == user.id else folder_perms[folder.id],
        }
        for folder in shared_folders
    ]

    last_activity = await get_folder_last_activity([folder.id for folder in shared_folders], db)
    for folder in results:
        folder['last_activity_at'] = last_activity.get(folder['id'], 0)

    return results


@router.get('/skill-bindings')
async def get_skill_bindings(
    request: Request, skill_id: str = Query(...), user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_folders_permission(request, user, db=db)
    owned = await Folders.get_folders_by_user_id(user.id, db=db)
    shared = await list_shared_folders(request, user, db)
    ids = list(dict.fromkeys([folder.id for folder in owned] + [folder['id'] for folder in shared]))
    items = []
    for id in ids:
        folder = await Folders.get_folder_by_id(id, db=db)
        if not folder:
            continue
        try:
            effective = await folder_attachments(id, user, db)
        except HTTPException as error:
            if error.status_code not in (404, 409):
                raise
            continue
        writable = user.role == 'admin' or await _has_folder_access(user.id, folder, 'write', db)
        items.append({
            'id': id, 'name': folder.name, 'mode': effective['mode'],
            'project_id': effective['project_id'], 'terminal_id': effective['terminal_id'],
            'write_access': writable, 'bound': skill_id in effective['skill_ids'],
            'inherited': effective['skill_source_id'] not in (None, id),
            'source_id': effective['skill_source_id'],
        })
    return {'items': items}


@router.get('/{id}/attachments')
async def get_folder_attachments(
    request: Request, id: str, user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_folders_permission(request, user, db=db)
    return await folder_attachments(id, user, db)


class SkillBindingForm(BaseModel):
    skill_id: str
    enabled: bool


@router.post('/{id}/skill-binding')
async def set_skill_binding(
    request: Request, id: str, form_data: SkillBindingForm, user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_folders_permission(request, user, db=db)
    folder = await Folders.get_folder_by_id(id, db=db)
    require_project_owner(folder, user)
    if not folder or (user.role != 'admin' and not await _has_folder_access(user.id, folder, 'write', db)):
        raise HTTPException(404, '分组不存在或不可编辑')
    if project_config(folder) and (project_config(folder).get('archived') or project_config(folder).get('deleting')):
        raise HTTPException(409, '项目已归档或正在删除')
    effective = await folder_attachments(id, user, db)
    ids = effective['skill_ids']
    if form_data.enabled == (form_data.skill_id in ids):
        return folder
    if form_data.enabled:
        await validate_skill_binding(request, user, form_data.skill_id, effective, db)
        ids = list(dict.fromkeys([*ids, form_data.skill_id]))
    else:
        ids = [skill_id for skill_id in ids if skill_id != form_data.skill_id]
    updated = await Folders.update_folder_by_id_and_user_id(
        id, folder.user_id, FolderUpdateForm(data={**(folder.data or {}), 'skill_ids': ids}), db=db,
    )
    if not updated:
        raise HTTPException(400, '保存 Skill 挂载失败')
    await publish_event(request, EVENTS.FOLDER_UPDATED, actor=user, subject_id=id, data={'name': folder.name})
    return updated


# Get Folders By Id


class FolderResponse(FolderModel):
    access_grants: list[dict] = []
    write_access: bool = False


@router.get('/{id}', response_model=FolderResponse)
async def get_folder_by_id(
    request: Request, id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    await check_folders_permission(request, user, db=db)
    folder = await Folders.get_folder_by_id_and_user_id(id, user.id, db=db)
    if folder:
        # List only the knowledge the folder's chats still use.
        if folder.data and 'files' in folder.data:
            folder.data['files'] = await get_owner_accessible_folder_files(folder, db=db)
        grants = await AccessGrants.get_grants_by_resource('folder', id, db=db)
        return FolderResponse(
            **folder.model_dump(),
            access_grants=[g.model_dump() for g in grants],
            write_access=True,
        )

    # Check shared access
    folder = await Folders.get_folder_by_id(id, db=db)
    require_project_owner(folder, user)
    if folder and (user.role == 'admin' or await _has_folder_access(user.id, folder, 'read', db)):
        if folder.data and 'files' in folder.data:
            folder.data['files'] = await get_owner_accessible_folder_files(folder, db=db)
        grants = await AccessGrants.get_grants_by_resource('folder', id, db=db)
        return FolderResponse(
            **folder.model_dump(),
            access_grants=[g.model_dump() for g in grants],
            write_access=user.role == 'admin' or await _has_folder_access(user.id, folder, 'write', db),
        )

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=ERROR_MESSAGES.NOT_FOUND,
    )


# Update Folder Name By Id


@router.post('/{id}/update')
async def update_folder_name_by_id(
    request: Request,
    id: str,
    form_data: FolderUpdateForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_folders_permission(request, user, db=db)
    folder = await Folders.get_folder_by_id_and_user_id(id, user.id, db=db)
    if not folder:
        # Check shared write access
        folder = await Folders.get_folder_by_id(id, db=db)
        require_project_owner(folder, user)
        if not folder or (user.role != 'admin' and not await _has_folder_access(user.id, folder, 'write', db)):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=ERROR_MESSAGES.NOT_FOUND,
            )

    if folder:
        validate_attachment_defaults(form_data.data)
        if form_data.data is not None and 'project' in form_data.data:
            await validate_project_update(request, user, folder, form_data.data, db)
        await validate_new_skill_defaults(request, user, form_data.data, folder=folder, db=db)

        if (
            user.role != 'admin'
            and user.id != folder.user_id
            and form_data.data
            and 'share_mode' in form_data.data
            and form_data.data['share_mode'] != (folder.data or {}).get('share_mode')
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
            )

        if form_data.name is not None:
            # Check if folder with same name exists
            existing_folder = await Folders.get_folder_by_parent_id_and_user_id_and_name(
                folder.parent_id, folder.user_id, form_data.name, db=db
            )
            if existing_folder and existing_folder.id != id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ERROR_MESSAGES.DEFAULT('Folder already exists'),
                )

        if form_data.data and 'files' in form_data.data:
            owner = user if folder.user_id == user.id else await Users.get_user_by_id(folder.user_id, db=db)
            if not owner:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=ERROR_MESSAGES.NOT_FOUND,
                )
            if not await can_read_all_folder_files(form_data.data['files'], owner, db=db):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
                )

            # Editors send back the owner's existing entries, so only new ones are checked against the editor.
            existing_files = (folder.data or {}).get('files') or []
            added_files = [entry for entry in form_data.data['files'] or [] if entry not in existing_files]
            if not await can_read_all_folder_files(added_files, user, db=db):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
                )

        try:
            old_statuses = task_statuses(folder.meta)
            folder = await Folders.update_folder_by_id_and_user_id(id, folder.user_id, form_data, db=db)
            if form_data.meta and 'statuses' in form_data.meta:
                # Tasks on a removed status move to the nearest one left.
                await Tasks.remap_statuses(id, old_statuses, task_statuses(folder.meta), db=db)
            await publish_event(
                request,
                EVENTS.FOLDER_UPDATED,
                actor=user,
                subject_id=id,
                data={'name': folder.name},
            )
            return folder
        except Exception as e:
            log.exception(e)
            log.error(f'Error updating folder: {id}')
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT('Error updating folder'),
            )


# Update Folder Parent Id By Id


class FolderParentIdForm(BaseModel):
    parent_id: Optional[str] = None


@router.post('/{id}/update/parent')
async def update_folder_parent_id_by_id(
    request: Request,
    id: str,
    form_data: FolderParentIdForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_folders_permission(request, user, db=db)
    folder = await Folders.get_folder_by_id_and_user_id(id, user.id, db=db)
    if folder:
        if form_data.parent_id != folder.parent_id:
            children = await Folders.get_children_folders_by_id_and_user_id(id, folder.user_id, db=db) or []
            if (
                await get_project_for_folder(folder.id)
                or (form_data.parent_id and await get_project_for_folder(form_data.parent_id))
                or any(project_config(child) for child in children)
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail='首版暂不支持移动项目或跨项目移动文件夹；工作区文件将保留',
                )
        existing_folder = await Folders.get_folder_by_parent_id_and_user_id_and_name(
            form_data.parent_id, user.id, folder.name, db=db
        )

        if existing_folder and existing_folder.id != id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT('Folder already exists'),
            )

        if form_data.parent_id and not await Folders.get_folder_by_id_and_user_id(form_data.parent_id, user.id, db=db):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
            )

        if form_data.parent_id and form_data.parent_id in await Folders.get_folder_ids_by_id_and_user_id_in_subtree(
            id, user.id, db=db
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT('Cannot move a folder into itself or one of its subfolders'),
            )

        try:
            folder = await Folders.update_folder_parent_id_by_id_and_user_id(id, user.id, form_data.parent_id, db=db)
            # A new parent can change who inherits access.
            await unassign_tasks_without_access(
                await Folders.get_folder_ids_by_id_and_user_id_in_subtree(id, user.id, db=db), db
            )
            await publish_event(
                request,
                EVENTS.FOLDER_PARENT_UPDATED,
                actor=user,
                subject_id=id,
                data={'parent_id': form_data.parent_id},
            )
            return folder
        except Exception as e:
            log.exception(e)
            log.error(f'Error updating folder: {id}')
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT('Error updating folder'),
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )


# Update Folder Is Expanded By Id


class FolderIsExpandedForm(BaseModel):
    is_expanded: bool


@router.post('/{id}/update/expanded')
async def update_folder_is_expanded_by_id(
    request: Request,
    id: str,
    form_data: FolderIsExpandedForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_folders_permission(request, user, db=db)
    folder = await Folders.get_folder_by_id_and_user_id(id, user.id, db=db)
    if not folder:
        folder = await Folders.get_folder_by_id(id, db=db)
        require_project_owner(folder, user)
        if folder and (user.role == 'admin' or await _has_folder_access(user.id, folder, 'read', db)):
            return folder

    if folder:
        try:
            folder = await Folders.update_folder_is_expanded_by_id_and_user_id(
                id, user.id, form_data.is_expanded, db=db
            )
            return folder
        except Exception as e:
            log.exception(e)
            log.error(f'Error updating folder: {id}')
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT('Error updating folder'),
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )


# Update Folder Access By Id


class FolderAccessGrantsForm(BaseModel):
    access_grants: list[dict]
    share_mode: ChatShareMode = None


@router.post('/{id}/access/update')
async def update_folder_access_by_id(
    request: Request,
    id: str,
    form_data: FolderAccessGrantsForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_folders_permission(request, user, db=db)
    folder = await Folders.get_folder_by_id(id, db=db)
    if not folder:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    require_project_owner(folder, user)
    if project_config(folder):
        raise HTTPException(status_code=409, detail='项目仅限所属账号，不支持共享')

    # Editing folder contents does not grant permission to manage sharing.
    if user.role != 'admin' and user.id != folder.user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    form_data.access_grants = await validate_access_grants(
        await Config.get('user.permissions'),
        user.id,
        user.role,
        form_data.access_grants,
        resource_type='folder',
        db=db,
    )

    await AccessGrants.set_access_grants('folder', id, form_data.access_grants, db=db)
    if 'share_mode' in form_data.model_fields_set:
        folder = await Folders.update_folder_by_id_and_user_id(
            id, folder.user_id, FolderUpdateForm(data={'share_mode': form_data.share_mode}), db=db
        )

    await unassign_tasks_without_access(
        await Folders.get_folder_ids_by_id_and_user_id_in_subtree(id, folder.user_id, db=db), db
    )
    grants = await AccessGrants.get_grants_by_resource('folder', id, db=db)
    await publish_event(
        request,
        EVENTS.FOLDER_ACCESS_UPDATED,
        actor=user,
        subject_id=id,
        data={'grant_count': len(grants)},
    )
    return {
        **folder.model_dump(),
        'access_grants': [g.model_dump() for g in grants],
    }


# Get Shared Folder Chats


@router.get('/{id}/shared/chats')
async def get_shared_folder_chats(
    request: Request,
    id: str,
    page: int | None = Query(None, ge=1),
    sort_by: str = Query('unread_updated_at'),
    sort_dir: str = Query('desc'),
    workspace: bool = False,
    search: str = Query('', max_length=256),
    tag_ids: list[str] = Query(default=[]),
    user_ids: list[str] = Query(default=[]),
    # `status` is taken by fastapi's status module here, hence the alias.
    status_filter: list[str] = Query(default=[], alias='status'),
    priority_filter: list[str] = Query(default=[], alias='priority'),
    activity: FolderActivity | None = None,
    updated_at_gte: int | None = Query(None, ge=0),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Get chats within a shared folder. Returns readonly flag based on permission."""
    await check_folders_permission(request, user, db=db)
    folder = await Folders.get_folder_by_id(id, db=db)
    if not folder:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    require_project_owner(folder, user)
    is_owner = user.id == folder.user_id
    is_admin = user.role == 'admin'
    has_write = is_owner or is_admin or await _has_folder_access(user.id, folder, 'write', db)
    has_read = has_write or await _has_folder_access(user.id, folder, 'read', db)

    if not has_read:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    limit = FOLDER_PAGE_SIZE if workspace else 10
    skip = (page - 1) * limit if page is not None else 0
    if workspace:
        if sort_by not in ('title', 'updated_at', 'unread_updated_at', 'priority') or sort_dir not in ('asc', 'desc'):
            raise HTTPException(status_code=422, detail='Invalid sort')
        if len(tag_ids) > 50 or len(user_ids) > 50:
            raise HTTPException(status_code=422, detail='Too many filters')
        statuses = folder_status_ids(folder.meta)
        # 'none' (or the older 'not_started') filters for chats without a status.
        if any(value not in (*statuses, 'none', 'not_started') for value in status_filter):
            raise HTTPException(status_code=422, detail='Invalid status')
        if any(value not in (*FOLDER_PRIORITIES, NO_FOLDER_PRIORITY) for value in priority_filter):
            raise HTTPException(status_code=422, detail='Invalid priority')
        chats, total = await Chats.get_folder_chat_page(
            id,
            user.id,
            skip=skip,
            limit=limit,
            search=search.strip(),
            tag_ids=tag_ids,
            status_ids=status_filter,
            valid_status_ids=statuses,
            priority_ids=priority_filter,
            user_ids=user_ids,
            activity=activity,
            updated_at_gte=updated_at_gte,
            sort_by=sort_by,
            sort_dir=sort_dir,
            redis=request.app.state.redis,
            db=db,
        )
    else:
        chats = await Chats.get_all_chats_by_folder_id(
            id,
            skip=skip,
            limit=limit if page is not None else 60,
            sort_by=sort_by,
            sort_dir=sort_dir,
            unread_for_user_id=user.id,
            db=db,
        )
        total = await Chats.count_all_chats_by_folder_id(id, db=db) if page is not None else len(chats)
    participant_ids = await Chats.get_participant_ids_by_chat_ids([chat['id'] for chat in chats], db=db)
    user_ids = {chat['user_id'] for chat in chats}
    user_ids.update(uid for ids in participant_ids.values() for uid in ids)
    users = await Users.get_users_by_user_ids(list(user_ids), db=db) if user_ids else []
    names = {u.id: u.name for u in users}
    in_progress_chats = await ChatMessages.get_in_progress_chats([chat['id'] for chat in chats], db=db)
    for chat in chats:
        uid = chat['user_id']
        chat['owner_name'] = names.get(uid, 'Unknown')
        chat['participants'] = sorted(
            [{'id': author_id, 'name': names.get(author_id)} for author_id in participant_ids[chat['id']]],
            key=lambda author: (
                author['id'] != uid,
                not bool(author['name']),
                (author['name'] or '').casefold(),
                author['id'],
            ),
        )
        chat['pending_approval'] = in_progress_chats.get(chat['id'], False)
        if chat['user_id'] != user.id:
            chat['last_read_at'] = chat['updated_at']
        chat['active'] = chat['id'] in in_progress_chats and await has_active_runs(request.app.state.redis, chat['id'])

    response = {
        'chats': [{**chat, 'readonly': chat['user_id'] != user.id} for chat in chats],
        'folder_permission': 'write' if has_write else 'read',
    }
    if page is not None:
        response.update({'total': total, 'has_more': skip + limit < total})
    return response


@router.post('/{id}/read')
async def mark_folder_chats_read_by_id(
    request: Request,
    id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await check_folders_permission(request, user, db=db)
    folder = await Folders.get_folder_by_id(id, db=db)
    if not folder:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    require_project_owner(folder, user)
    is_owner = user.id == folder.user_id
    is_admin = user.role == 'admin'
    if not (is_owner or is_admin or await _has_folder_access(user.id, folder, 'read', db)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    folder_ids = (
        await Folders.get_folder_ids_by_id_and_user_id_in_subtree(id, folder.user_id, db=db)
        if is_owner or is_admin
        else [id]
    )
    updated_count = await Chats.mark_chats_read_by_folder_ids(user.id, folder_ids, db=db)

    return {
        'folder_id': id,
        'folder_ids': folder_ids,
        'updated_count': updated_count,
        'folder_unread_counts': await get_folder_unread_counts(user.id, db=db),
    }


async def check_folder_read_access(request: Request, id: str, user, db: AsyncSession) -> FolderModel:
    """Return the folder if the user may read it (owner, admin or shared), else raise."""
    await check_folders_permission(request, user, db=db)
    folder = await Folders.get_folder_by_id(id, db=db)
    if not folder:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )
    if user.role != 'admin' and folder.user_id != user.id and not await _has_folder_access(user.id, folder, 'read', db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )
    return folder


# A view is private to its authenticated viewer, even for shared folders.
@router.get('/{id}/view')
async def get_folder_view(
    request: Request, id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    await check_folder_read_access(request, id, user, db)
    return await FolderViewStates.get(user.id, id, db)


async def bounded_folder_view(request: Request):
    body = await read_bounded_view(request)
    try:
        return FolderViewStateForm.model_validate_json(body)
    except ValueError:
        raise HTTPException(status_code=422, detail='Invalid folder view')


@router.post('/{id}/view')
async def update_folder_view(
    request: Request,
    id: str,
    user=Depends(get_verified_user),
    form: FolderViewStateForm = Depends(bounded_folder_view),
    db: AsyncSession = Depends(get_async_session),
):
    await check_folder_read_access(request, id, user, db)
    saved = await FolderViewStates.save(user.id, id, form.state.model_dump(exclude_unset=True), form.revision, db)
    if not saved:
        return JSONResponse(await FolderViewStates.get(user.id, id, db), status_code=409)
    return saved


@router.get('/{id}/automations')
async def get_folder_automations(
    request: Request, id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    """The folder's automations, whoever made them. Only creators edit; folder editors, and anyone
    an automation is shared with for editing, may rename, reschedule, pause and run it."""
    folder = await check_folder_read_access(request, id, user, db)
    automations = await Automations.get_by_folder(id, db=db)
    if not automations:
        return []
    latest = await AutomationRuns.get_latest_batch([item.id for item in automations], db=db)
    users = await Users.get_users_by_user_ids(list({a.user_id for a in automations}), db=db)
    creators = {u.id: u.name for u in users}
    archived_creator_ids = {u.id for u in users if u.archived_at}
    has_write = (
        user.role == 'admin' or folder.user_id == user.id or await _has_folder_access(user.id, folder, 'write', db)
    )
    shared_write = (
        set()
        if has_write
        else await AccessGrants.get_accessible_resource_ids(
            user_id=user.id,
            resource_type='automation',
            resource_ids=[item.id for item in automations],
            permission='write',
            db=db,
        )
    )
    return [
        {
            **AutomationResponse(
                **{
                    **item.model_dump(),
                    'data': item.data if item.user_id == user.id else hide_webhook_token(item.data),
                    'is_active': item.is_active and item.user_id not in archived_creator_ids,
                },
                last_run=latest.get(item.id),
            ).model_dump(),
            'user_name': creators.get(item.user_id) or 'Unknown',
            'can_edit': item.user_id == user.id,
            'can_manage': item.user_id not in archived_creator_ids
            and (item.user_id == user.id or has_write or item.id in shared_write),
        }
        for item in automations
    ]


class FolderNoteResponse(NoteUserResponse):
    write_access: bool = False


class FolderNoteListResponse(NoteListResponse):
    items: list[FolderNoteResponse]


@router.get('/{id}/notes', response_model=FolderNoteListResponse)
async def get_folder_notes(
    request: Request,
    id: str,
    page: int = Query(1, ge=1),
    query: Optional[str] = Query(None, max_length=256),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """The folder's notes, whoever made them. Anyone who can read the folder can read its notes."""
    folder = await check_folder_read_access(request, id, user, db)
    await check_notes_access(user, db=db)
    result = await Notes.search_notes(
        user.id,
        {'folder_id': id, **({'query': query} if query else {})},
        skip=(page - 1) * FOLDER_PAGE_SIZE,
        limit=FOLDER_PAGE_SIZE,
        db=db,
    )
    has_write = (
        user.role == 'admin' or folder.user_id == user.id or await _has_folder_access(user.id, folder, 'write', db)
    )
    shared_write = (
        set()
        if has_write
        else await AccessGrants.get_accessible_resource_ids(
            user_id=user.id,
            resource_type='note',
            resource_ids=[note.id for note in result.items],
            permission='write',
            db=db,
        )
    )
    return FolderNoteListResponse(
        items=[
            FolderNoteResponse(
                **{
                    **note.model_dump(),
                    'data': truncate_note_data(note.data),
                    'write_access': has_write or note.user_id == user.id or note.id in shared_write,
                }
            )
            for note in result.items
        ],
        total=result.total,
    )


class FolderLibraryItem(BaseModel):
    type: Literal['note', 'canvas', 'artifact']
    id: str
    user_id: str
    title: str
    data: dict | None = None
    meta: dict | None = None
    folder_id: str | None = None
    tags: list = []
    user: UserResponse | None = None
    write_access: bool = False
    created_at: int
    updated_at: int


class FolderLibraryResponse(BaseModel):
    items: list[FolderLibraryItem]
    total: int


@router.get('/{id}/library', response_model=FolderLibraryResponse)
async def get_folder_library(
    request: Request,
    id: str,
    limit: int = Query(FOLDER_PAGE_SIZE, ge=1),
    query: Optional[str] = Query(None, max_length=256),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """The folder's notes, canvases and artifacts in one list, last changed first, whoever made them."""
    folder = await check_folder_read_access(request, id, user, db)
    config = await Config.get_many('notes.enable', 'canvas.enable', 'user.permissions')
    permissions = config.get('user.permissions')
    filter = {'folder_id': id, **({'query': query} if query else {})}

    # The first `limit` of each type hold the first `limit` of all of them.
    results = {}
    if config.get('notes.enable') and (
        user.role == 'admin' or await has_permission(user.id, 'features.notes', permissions, db=db)
    ):
        results['note'] = await Notes.search_notes(user.id, filter, limit=limit, db=db)
    if config.get('canvas.enable') and (
        user.role == 'admin' or await has_permission(user.id, 'features.canvas', permissions, db=db)
    ):
        results['canvas'] = await Canvases.search_canvases(user.id, filter, limit=limit, db=db)
    if await can_use_artifacts(user):
        results['artifact'] = await Artifacts.search_artifacts(user.id, filter, limit=limit, db=db)

    has_write = (
        user.role == 'admin' or folder.user_id == user.id or await _has_folder_access(user.id, folder, 'write', db)
    )
    items = []
    for type, result in results.items():
        shared_write = (
            set()
            if has_write
            else await AccessGrants.get_accessible_resource_ids(
                user_id=user.id,
                resource_type=type,
                resource_ids=[item.id for item in result.items],
                permission='write',
                db=db,
            )
        )
        items += [
            FolderLibraryItem(
                **{
                    **item.model_dump(),
                    'type': type,
                    # A list shows titles and owners; the contents come with the item itself.
                    'data': truncate_note_data(item.data) if type == 'note' else None,
                    'write_access': has_write or item.user_id == user.id or item.id in shared_write,
                }
            )
            for item in result.items
        ]
    items.sort(key=lambda item: item.updated_at, reverse=True)
    return FolderLibraryResponse(items=items[:limit], total=sum(result.total for result in results.values()))


@router.get('/{id}/users')
async def get_folder_users(
    request: Request, id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    await check_folder_read_access(request, id, user, db)
    counts = await Chats.get_participant_counts_by_folder_id(id, db=db)
    users = await Users.get_users_by_user_ids(list(counts), db=db) if counts else []
    names = {u.id: u.name for u in users}
    return sorted(
        [{'id': user_id, 'name': names.get(user_id) or 'Unknown', 'count': count} for user_id, count in counts.items()],
        key=lambda entry: (entry['id'] != user.id, entry['name'].casefold()),
    )


@router.get('/{id}/tags')
async def get_folder_tags(
    request: Request, id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    await check_folder_read_access(request, id, user, db)
    return await Chats.get_tag_counts_by_folder_id(id, db=db)


class FolderChatStatusForm(BaseModel):
    # null clears the status.
    status: str | None = Field(default=None, min_length=1, max_length=64)


@router.patch('/{id}/chats/{chat_id}/status')
async def update_folder_chat_status(
    request: Request,
    id: str,
    chat_id: str,
    form_data: FolderChatStatusForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    folder = await check_folder_read_access(request, id, user, db)
    project = await get_project_for_folder(id)
    if project and project_config(project).get('archived'):
        raise HTTPException(status_code=409, detail='项目已归档，请先恢复项目')
    if form_data.status is not None and form_data.status not in folder_status_ids(folder.meta):
        raise HTTPException(status_code=422, detail='Invalid status')
    # Folder editors may set status on any chat in the folder; others only on their own.
    has_write = (
        user.role == 'admin' or folder.user_id == user.id or await _has_folder_access(user.id, folder, 'write', db)
    )
    if not await Chats.update_chat_folder_status_by_id(
        chat_id, id, None if has_write else user.id, form_data.status, db=db
    ):
        raise HTTPException(status_code=403, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    await publish_event(
        request,
        EVENTS.CHAT_UPDATED,
        actor=user,
        subject_id=chat_id,
        data={'folder_id': id, 'folder_status': form_data.status},
    )
    return {'id': chat_id, 'status': form_data.status}


class FolderChatPriorityForm(BaseModel):
    # null clears the priority.
    priority: Literal['urgent', 'high', 'medium', 'low'] | None = None


@router.patch('/{id}/chats/{chat_id}/priority')
async def update_folder_chat_priority(
    request: Request,
    id: str,
    chat_id: str,
    form_data: FolderChatPriorityForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    folder = await check_folder_read_access(request, id, user, db)
    # Folder editors may set priority on any chat in the folder; others only on their own.
    has_write = (
        user.role == 'admin' or folder.user_id == user.id or await _has_folder_access(user.id, folder, 'write', db)
    )
    if not await Chats.update_chat_folder_priority_by_id(
        chat_id, id, None if has_write else user.id, form_data.priority, db=db
    ):
        raise HTTPException(status_code=403, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    await publish_event(
        request,
        EVENTS.CHAT_UPDATED,
        actor=user,
        subject_id=chat_id,
        data={'folder_id': id, 'folder_priority': form_data.priority},
    )
    return {'id': chat_id, 'priority': form_data.priority}


# Delete Folder By Id


@router.delete('/{id}')
async def delete_folder_by_id(
    request: Request,
    id: str,
    delete_contents: Optional[bool] = True,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    folder = await Folders.get_folder_by_id_and_user_id(id, user.id, db=db)

    if not folder:
        # Deletion cascades into the owner's data, so only the owner or an admin may delete
        folder = await Folders.get_folder_by_id(id, db=db)
        require_project_owner(folder, user)
        if not folder:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=ERROR_MESSAGES.NOT_FOUND,
            )
        if user.role != 'admin':
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
            )

    folder_owner_id = folder.user_id
    if project_config(folder):
        if not delete_contents:
            raise HTTPException(status_code=400, detail='删除项目必须同时删除项目会话和工作区文件')
        from open_webui.utils.project_deletion import delete_project

        return await delete_project(request, user, folder, db)

    await check_folders_permission(request, user, db=db)
    folder_ids = await Folders.get_folder_ids_by_id_and_user_id_in_subtree(id, folder_owner_id, db=db)
    subtree = await Folders.get_folders_by_ids(folder_ids, db=db)
    if await get_project_for_folder(id) or any(project_config(item) for item in subtree):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='请单独删除项目，以便清理对应工作区',
        )
    if delete_contents and await Chats.count_chats_by_folder_ids_and_user_id(folder_ids, folder_owner_id, db=db):
        chat_delete_permission = await has_permission(
            user.id, 'chat.delete', await Config.get('user.permissions'), db=db
        )
        if user.role != 'admin' and not chat_delete_permission:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
            )
        from open_webui.utils.chat_workspace_transfer import cleanup_chat_workspaces

        for chat_id in await db.scalars(select(Chat.id).where(Chat.user_id == folder_owner_id, Chat.folder_id.in_(folder_ids))):
            await stop_item_runs(request.app.state.redis, chat_id)
            for child_id in await Chats.get_internal_chat_ids_by_parent_id(chat_id, folder_owner_id):
                await stop_item_runs(request.app.state.redis, child_id)
        await cleanup_chat_workspaces(request, user, db, Chat.user_id == folder_owner_id, Chat.folder_id.in_(folder_ids))

    # Tasks live only in folders, so they go with the folder whatever happens to its chats and notes.
    await Tasks.delete_tasks_by_folder_ids(folder_ids, db=db)

    folders = []
    folders.append(folder)
    while folders:
        folder = folders.pop()
        if folder:
            try:
                folder_ids = await Folders.delete_folder_by_id_and_user_id(folder.id, folder_owner_id, db=db)
                await delete_resource_pins('folder', folder_ids, db)
                await FolderViewStates.delete_by_folder_ids(folder_ids, db)
                for memory_user_id, memory_ids in (
                    await Memories.delete_memories_by_folder_ids(folder_ids, db=db)
                ).items():
                    await ASYNC_VECTOR_DB_CLIENT.delete(collection_name=f'user-memory-{memory_user_id}', ids=memory_ids)

                for folder_id in folder_ids:
                    if delete_contents:
                        await Chats.delete_chats_by_user_id_and_folder_id(folder_owner_id, folder_id, db=db)
                        for note in await Notes.get_notes_by_folder_id_and_user_id(folder_id, folder_owner_id, db=db):
                            await Notes.delete_note_by_id(note.id, db=db)
                            for chat_id in await Chats.get_internal_chat_ids_by_note_id(note.id, db=db):
                                await Chats.delete_chat_by_id(chat_id, db=db)
                            await close_note(note)
                        for canvas in await Canvases.get_canvases_by_folder_id_and_user_id(
                            folder_id, folder_owner_id, db=db
                        ):
                            await Canvases.delete_canvas_by_id(canvas.id, db=db)
                            await close_canvas(canvas.id)
                        for artifact in await Artifacts.get_artifacts_by_folder_id_and_user_id(
                            folder_id, folder_owner_id, db=db
                        ):
                            await delete_artifact(artifact)

                    await Chats.move_chats_by_folder_id(folder_id, None, db=db)
                    await Notes.move_notes_by_folder_id(folder_id, None, db=db)
                    await Canvases.move_canvases_by_folder_id(folder_id, None, db=db)
                    await Artifacts.move_artifacts_by_folder_id(folder_id, None, db=db)

                    # Clean up access grants for this folder
                    await AccessGrants.revoke_all_access('folder', folder_id, db=db)

                await Automations.clear_folder_ids(folder_owner_id, folder_ids, db=db)

                await publish_event(
                    request,
                    EVENTS.FOLDER_DELETED,
                    actor=user,
                    subject_id=id,
                    data={'folder_ids': folder_ids, 'delete_contents': delete_contents},
                )
                return True
            except Exception as e:
                log.exception(e)
                log.error(f'Error deleting folder: {id}')
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ERROR_MESSAGES.DEFAULT('Error deleting folder'),
                )
            finally:
                # Get all subfolders
                subfolders = await Folders.get_folders_by_parent_id_and_user_id(folder.id, folder_owner_id, db=db)
                folders.extend(subfolders)

    else:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )
