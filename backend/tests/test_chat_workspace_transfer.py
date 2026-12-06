"""离线覆盖 Terminal 聊天工作区的签名、回执和所有分支的引用映射。"""

import ast
import base64
import hashlib
import hmac
import json
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from urllib.parse import quote

from prompt_cache_test_support import SOURCE, _compile, _parse


OLD = '/workspaces/owner/old-chat'
NEW = '/workspaces/owner/project-new/chat-snapshot'
SNAPSHOT = '0123456789abcdef' * 4
OWNER = SimpleNamespace(id='owner', role='user')
ADMIN = SimpleNamespace(id='admin', role='admin')
REQUEST = SimpleNamespace(base_url='https://webui.example/')
CONNECTION = {'key': 'test-key', 'url': 'https://terminal.example/ot'}


class HTTPError(Exception):
    def __init__(self, status_code, detail):
        self.status_code, self.detail = status_code, detail


def load_service():
    path = SOURCE / 'utils/chat_workspace_transfer.py'
    source = _parse(path)
    # 只隔离需要完整应用配置的依赖；运行的是生产模块的实现。
    nodes = [node for node in source.body if not (
        isinstance(node, ast.ImportFrom) and node.module != 'urllib.parse'
        or isinstance(node, ast.Import) and node.names[0].name == 'aiohttp'
    )]
    service = ModuleType('chat_workspace_transfer')
    service.__dict__.update(
        aiohttp=SimpleNamespace(ClientSession=MagicMock(), ClientTimeout=Mock(), ClientError=OSError),
        HTTPException=HTTPError, select=Mock(), ChatMessage=MagicMock(),
        AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL=True,
        normalize_bearer_token=lambda value: value.removeprefix('Bearer '),
        get_machine_url=lambda connection: connection['url'], WorkspaceFileTransfer=SimpleNamespace,
        PROJECT_PROTOCOL='open-terminal/workspace/v2', get_project_for_folder=AsyncMock(return_value=None),
        validate_project_terminal=AsyncMock(return_value=CONNECTION),
        ENABLE_TOOL_SERVERS=True, _direct_workspace_connection=Mock(return_value=True),
        Config=SimpleNamespace(get=AsyncMock(return_value=[{**CONNECTION, 'id': 'terminal', 'enabled': False}])),
    )
    exec(_compile(path, nodes), service.__dict__)
    return service


def chat(**values):
    return SimpleNamespace(**{
        'id': 'chat', 'user_id': OWNER.id, 'folder_id': None, 'chat': {},
        'meta': {'workspace_engine': 'terminal', 'workspace_terminal_id': 'terminal'}, **values,
    })


def filesystem(path, **values):
    return {'type': 'filesystem', 'path': path, 'id': path, 'url': path, 'terminal_id': 'terminal',
            'session_id': 'chat', 'file': {'path': path}, **values}


def receipt(*, copied=True, **values):
    return {'copied': copied, 'source': OLD, 'destination': NEW,
            **({'snapshot': SNAPSHOT} if copied is True else {}), **values}


class ChatWorkspaceTransferTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = load_service()
        self.db = SimpleNamespace(scalars=AsyncMock(return_value=[]), commit=AsyncMock())
        self.operation = self.service.aiohttp.ClientSession.return_value.__aenter__.return_value.request
        self.response = self.operation.return_value.__aenter__.return_value
        self.response.status = 200
        self.response.json = AsyncMock(return_value=receipt())

    def row(self, **values):
        return SimpleNamespace(**(dict.fromkeys(self.service._MESSAGE_FIELDS) | values))

    async def import_workspace(self, source, terminal='terminal', *, new_project=False, user=OWNER):
        return await self.service.import_chat_workspace(
            REQUEST, user, source, 'project', terminal, new_project=new_project, db=self.db,
        )

    def assert_signed_operation(self, method, route, operation, scope_type, scope_id, *, user=OWNER, snapshot=None):
        self.assertEqual(self.operation.call_args.args, (method, CONNECTION['url'] + route))
        options = self.operation.call_args.kwargs
        self.assertFalse(options['allow_redirects'])
        headers = options['headers']
        context = headers['X-Workspace-Context']
        actual = json.loads(base64.urlsafe_b64decode(context + '=' * (-len(context) % 4)))
        self.assertEqual(actual, {
            'v': 2, 'user': user.id, 'chat': 'chat', 'owner': OWNER.id, 'exp': 400, 'scope_type': scope_type,
            'scope_id': scope_id, 'operation': operation, **({'admin': True} if user.role == 'admin' else {}),
            **({'snapshot': snapshot} if snapshot is not None else {}),
        })
        expected = hmac.new(b'test-key', b'open-terminal/workspace/v2\0' + context.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(headers, {
            'Authorization': 'Bearer test-key', 'X-User-Id': user.id, 'X-Session-Id': 'chat',
            'X-Workspace-Context': context, 'X-Workspace-Signature': expected,
        })

    async def test_import_updates_all_branches_and_keeps_transaction_open(self):
        path = OLD + '/nested/数据 (1)+.pdf'
        new_path = NEW + '/nested/数据 (1)+.pdf'
        ref = filesystem(path)
        other_chat = filesystem(path, session_id='unrelated', terminal_id='elsewhere')
        stored = {'type': 'file', 'source': 'open_webui', 'path': path}
        tool_file = {'type': 'file', 'source': 'open_terminal', 'machine_selector': 'terminal', 'session_id': 'chat',
                     'full_path': path, 'path': 'nested/数据 (1)+.pdf'}
        url = f'https://webui.example/api/v1/terminals/terminal/chats/chat/files/view?preview=true&amp;path={quote(path, safe="")}#page=2'
        new_url = f'https://webui.example/api/v1/machines/terminal/chats/chat/files/view?preview=true&amp;path={quote(new_path, safe="")}#page=2'
        source = chat(chat={
            'files': [ref, stored, other_chat], 'history': {'currentId': 'current', 'messages': {
                'current': {'role': 'user', 'files': [ref]},
                'branch': {'role': 'assistant', 'content': f'[下载]({url})'},
                'system': {'role': 'system', 'content': url},
            }},
            'messages': [{'role': 'assistant', 'content': [{'type': 'text', 'text': url}]}],
        })
        current = self.row(files=[ref])
        branch = self.row(content=f'原文在 {path}；[下载]({url})', output=[{
            'type': 'function_call_output', 'files': [tool_file], 'output': [{'text': json.dumps(tool_file)}],
        }])
        self.db.scalars.return_value = [current, branch]
        with patch.object(self.service.time, 'time', return_value=100):
            body, transfers, snapshot = await self.import_workspace(source, new_project=True)
        self.assertEqual(snapshot, SNAPSHOT)
        self.assert_signed_operation('POST', '/api/workspace/import-chat', 'promote-chat', 'project', 'project')
        self.service.validate_project_terminal.assert_awaited_once_with(REQUEST, OWNER, 'terminal')
        self.db.commit.assert_not_awaited()
        self.assertEqual(source.chat['files'][0], ref)
        updated = filesystem(new_path, machine_id='terminal')
        self.assertEqual(current.files, [updated])
        self.assertEqual(body['files'], [updated, stored, other_chat])
        self.assertEqual(body['history']['messages']['branch']['content'], f'[下载]({new_url})')
        self.assertEqual(body['history']['messages']['system']['content'], url)
        self.assertEqual(body['messages'][0]['content'][0]['text'], new_url)
        self.assertEqual(branch.content, f'原文在 {path}；[下载]({new_url})')
        changed_tool_file = {**tool_file, 'path': new_path, 'full_path': new_path}
        self.assertEqual(branch.output[0]['files'], [changed_tool_file])
        self.assertEqual(json.loads(branch.output[0]['output'][0]['text']), changed_tool_file)
        self.assertEqual({item.source: item.path for item in transfers}, {OLD: NEW, path: new_path})
        self.assertNotIn('test-key', repr((body, transfers)))

    def test_urls_distinguish_same_workspace_from_prose_and_other_origins(self):
        paths = self.service._WorkspaceReferences(OLD, NEW, 'terminal', 'chat', REQUEST.base_url, CONNECTION['url'])
        path, dest = f'{OLD}/nested/a+b.pdf', f'{NEW}/nested/a+b.pdf'
        for source, expected in (
            (f'![x](/api/v1/machines/terminal/chats/chat/files/serve{path}#page=1)',
             f'![x](/api/v1/machines/terminal/chats/chat/files/serve{quote(dest, safe="/")}#page=1)'),
            (f'[x](sandbox:{path})', f'[x](sandbox:{quote(dest, safe="/")})'),
            (f'[x]({path})', f'[x]({quote(dest, safe="/")})'),
            (f'<img src="{CONNECTION["url"]}/files/view?path={quote(path, safe="")}">',
             f'<img src="/api/v1/machines/terminal/chats/chat/files/view?path={quote(dest, safe="")}">'),
            (f'`{path}`', f'`{path}`'),
            (f'[x]({OLD}-not-mine/a.pdf)', f'[x]({OLD}-not-mine/a.pdf)'),
            (f'[x]({OLD}/../different/a.pdf)', f'[x]({OLD}/../different/a.pdf)'),
            (f'[x](https://external.example/api/v1/machines/terminal/files/read?path={path})',
             f'[x](https://external.example/api/v1/machines/terminal/files/read?path={path})'),
            (f'[x](/api/v1/machines/terminal/chats/another/files/serve{path})',
             f'[x](/api/v1/machines/terminal/chats/another/files/serve{path})'),
        ):
            with self.subTest(source=source):
                self.assertEqual(paths.text(source), expected)

    async def test_different_connection_or_owner_never_starts_copy(self):
        for source, terminal, user in ((chat(), 'other', OWNER), (chat(), 'terminal', ADMIN),
                                       (chat(meta={'workspace_engine': 'pyodide'}), 'terminal', OWNER)):
            with self.subTest(source=source, terminal=terminal, user=user), self.assertRaises(HTTPError):
                await self.import_workspace(source, terminal, user=user)
        self.service.validate_project_terminal.assert_not_awaited()
        self.operation.assert_not_called()
        self.db.scalars.assert_not_awaited()

    async def test_invalid_receipt_and_foreign_workspace_reference_do_not_change_db(self):
        original = [filesystem(OLD + '/a')]
        row = self.row(files=original)
        self.db.scalars.return_value = [row, self.row(files=[filesystem('/elsewhere/b', terminal_id='other')])]
        for result in (receipt(copied=1), receipt(destination='relative'), receipt(destination=OLD + '/child'), receipt()):
            with self.subTest(result=result), self.assertRaises(HTTPError):
                self.response.json.return_value = result
                await self.import_workspace(chat())
            self.assertIs(row.files, original)
        self.db.commit.assert_not_awaited()

    async def test_copied_receipt_requires_lowercase_hex_snapshot_before_db_access(self):
        missing = {'copied': True, 'source': OLD, 'destination': NEW}
        invalid = (None, 1, SNAPSHOT.upper(), SNAPSHOT[:-1], 'g' + SNAPSHOT[1:], SNAPSHOT + '\n')
        for result in (missing, *(receipt(snapshot=value) for value in invalid)):
            with self.subTest(result=result), self.assertRaises(HTTPError) as error:
                self.response.json.return_value = result
                await self.import_workspace(chat())
            self.assertEqual(error.exception.status_code, 502)
        self.db.scalars.assert_not_awaited()

    async def test_nonexistent_source_can_move_only_without_file_evidence(self):
        self.response.json.return_value = receipt(copied=False)
        with patch.object(self.service.time, 'time', return_value=100):
            self.assertEqual(await self.import_workspace(chat()), ({}, [], None))
        self.assert_signed_operation('POST', '/api/workspace/import-chat', 'import-chat', 'project', 'project')
        with self.assertRaises(HTTPError):
            await self.import_workspace(chat(chat={'workspace_has_files': True}))
        self.db.scalars.return_value = [self.row(files=[filesystem(OLD + '/was-visible')])]
        with self.assertRaises(HTTPError):
            await self.import_workspace(chat())

    async def test_admin_cleanup_requires_matching_positive_receipt(self):
        with self.assertRaises(HTTPError):
            await self.service.delete_chat_workspace(REQUEST, OWNER, 'chat', 'someone-else', 'terminal')
        self.operation.assert_not_called()
        for result in ({'deleted': False, 'chat_id': 'chat'}, {'deleted': True, 'chat_id': 'wrong'}):
            with self.subTest(result=result), self.assertRaises(HTTPError) as error:
                self.response.json.return_value = result
                await self.service.delete_chat_workspace(REQUEST, ADMIN, 'chat', OWNER.id, 'terminal')
            self.assertEqual(error.exception.status_code, 502)
        self.response.json.return_value = {'deleted': True, 'chat_id': 'chat'}
        with patch.object(self.service.time, 'time', return_value=100):
            self.assertTrue(await self.service.delete_chat_workspace(REQUEST, ADMIN, 'chat', OWNER.id, 'terminal'))
        self.assert_signed_operation('DELETE', '/api/workspace', 'delete-chat', 'chat', 'chat', user=ADMIN)
        self.service.validate_project_terminal.assert_not_awaited()

    async def test_conditional_cleanup_signs_snapshot_and_never_retries_without_it(self):
        delete = self.service.delete_chat_workspace
        with self.assertRaises(HTTPError):
            await delete(REQUEST, ADMIN, 'chat', OWNER.id, 'terminal', snapshot='')
        self.operation.assert_not_called()

        self.response.status = 409
        with patch.object(self.service.time, 'time', return_value=100), self.assertRaises(HTTPError) as error:
            await delete(REQUEST, ADMIN, 'chat', OWNER.id, 'terminal', snapshot=SNAPSHOT)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(self.operation.call_count, 1)
        self.assert_signed_operation('DELETE', '/api/workspace', 'delete-chat', 'chat', 'chat', user=ADMIN, snapshot=SNAPSHOT)

        self.response.status = 200
        self.response.json.return_value = {'deleted': True, 'chat_id': 'chat'}
        self.assertTrue(await delete(REQUEST, ADMIN, 'chat', OWNER.id, 'terminal', snapshot=SNAPSHOT))

    async def test_move_saves_handoff_and_ownership_in_one_commit(self):
        path = SOURCE / 'routers/chats.py'
        names = {'move_chat_into_project', 'stage_terminal_chat'}
        nodes = [node for node in _parse(path).body if isinstance(node, ast.AsyncFunctionDef) and node.name in names]
        row = chat(meta={'workspace_engine': 'terminal', 'workspace_terminal_id': 'terminal', 'workspace_active': True})
        db = SimpleNamespace(scalar=AsyncMock(return_value=row), commit=AsyncMock())
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))
        fixture = dict(Request=object, AsyncSession=object, ChatModel=SimpleNamespace(model_validate=lambda value: value),
                       Chat=MagicMock(), update=MagicMock(), has_active_tasks=AsyncMock(return_value=False),
                       require_writable_project_terminal=AsyncMock(return_value='terminal'), bind_project_chat=Mock(),
                       import_chat_workspace=AsyncMock(return_value=({'title': 'new'}, [], SNAPSHOT)))
        exec(_compile(path, nodes), fixture)
        await fixture['move_chat_into_project'](request, OWNER, row, SimpleNamespace(id='project', user_id=OWNER.id), 'project', db)
        db.commit.assert_awaited_once()
        self.assertEqual((row.folder_id, row.chat), ('project', {'title': 'new'}))
        self.assertEqual(row.meta, {'workspace_cleanup_terminal_id': 'terminal', 'workspace_cleanup_snapshot': SNAPSHOT,
                                    'workspace_handoff': {'project_id': 'project', 'files': []}})
