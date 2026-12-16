"""模拟慢启动、回执丢失和未激活工作区；不访问真实数据库、Terminal 或模型。"""

import asyncio
import posixpath
import sys
import unittest
from contextlib import asynccontextmanager, suppress
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from urllib.parse import quote
from uuid import uuid4
from weakref import WeakValueDictionary

from prompt_cache_test_support import _load, media_recovery


class ResponseError(Exception):
    def __init__(self, status):
        self.status = status


class TransferTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.call = AsyncMock()
        self.enterContext(patch.dict(sys.modules, {'open_webui.utils.machines': NS(get_terminal_json=self.call)}))
        self.row = NS(user_id='u', folder_id='p', meta={'existing': True})
        self.files = [NS(id='one', filename='song.m4a'), NS(id='two', filename='two.wav')]
        self.db = MagicMock()
        self.db.get = AsyncMock(return_value=self.row)
        self.db.commit = AsyncMock()
        self.db.execute = AsyncMock(return_value=NS(all=lambda: self.files))
        db_context = MagicMock()
        db_context.return_value.__aenter__.return_value = self.db
        self.api = _load(
            'utils/project_chat.py', 'promotion_lock _project_request project_upload_target project_upload_url '
            'copy_project_files imported_file_paths import_project_chat_files',
            aiohttp=NS(ClientConnectionError=ConnectionError, ClientPayloadError=EOFError, ClientResponseError=ResponseError),
            asyncio=NS(gather=asyncio.gather, sleep=lambda _: asyncio.sleep(0), Lock=asyncio.Lock,
                       TaskGroup=asyncio.TaskGroup, timeout=asyncio.timeout,
                       create_task=asyncio.create_task, CancelledError=asyncio.CancelledError),
            asynccontextmanager=asynccontextmanager, suppress=suppress, import_locks=WeakValueDictionary(),
            posixpath=posixpath, quote=quote, uuid4=uuid4, log=Mock(), get_async_db_context=db_context,
            Chat=object, File=MagicMock(), select=MagicMock(),
        )
        self.cwd = {'home': '/home'}
        self.config = {'features': {'atomic_upload_rename': True, 'upload_reuse_identical': True}}
        self.receipt = {'path': '/home/uploads/song (1).m4a', 'size': 6538826}

    async def test_lease_recovers_one_transient_disconnect(self):
        redis = MagicMock()
        ready = asyncio.Event()
        attempts = 0

        async def renew():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ConnectionError()
            ready.set()
            await asyncio.Event().wait()

        redis.lock.return_value.reacquire = renew
        with patch.dict(sys.modules, {'redis.exceptions': NS(ConnectionError=ConnectionError, TimeoutError=TimeoutError)}):
            async with self.api.promotion_lock(redis, 'c', purpose='project-attachment-import'):
                await asyncio.wait_for(ready.wait(), 1)
        self.assertEqual(attempts, 2)
        redis.lock.assert_called_once_with('open-webui:project-attachment-import:c', timeout=90, thread_local=False)

    async def test_lost_lease_stops_transfer(self):
        redis = MagicMock()
        redis.lock.return_value.reacquire = AsyncMock(side_effect=ConnectionError())
        with patch.dict(sys.modules, {'redis.exceptions': NS(ConnectionError=ConnectionError, TimeoutError=TimeoutError)}):
            with self.assertRaises(ExceptionGroup) as error:
                async with self.api.promotion_lock(redis, 'c', purpose='project-attachment-import'):
                    await asyncio.wait_for(asyncio.Event().wait(), 1)
            self.assertIsInstance(error.exception.exceptions[0], ConnectionError)

    async def copy(self, *results):
        self.call.side_effect = results
        return {key: path async for key, path in self.api.copy_project_files(None, None, {}, self.files[:1])}

    async def test_cold_503_then_lost_upload_receipt(self):
        result = await self.copy(ResponseError(503), self.config, self.cwd, TimeoutError(), self.receipt)
        self.assertEqual(result, {'one': self.receipt['path']})
        calls = self.call.await_args_list
        self.assertEqual([c.args[3] for c in calls[:3]], ['/files/cwd', '/api/config', '/files/cwd'])
        self.assertIn('reuse_identical=true', calls[3].args[3])
        self.assertEqual(calls[3], calls[4])
        self.assertTrue(all(c.kwargs['require_receipt'] for c in calls))

    async def test_invalid_cwd_does_not_attempt_upload(self):
        with self.assertRaisesRegex(ValueError, '工作目录'):
            await self.copy(None, self.config)
        self.assertEqual(self.call.await_count, 2)

    async def test_permanent_error_and_legacy_timeout_not_replayed(self):
        for config, error in [(self.config, ResponseError(403)), ({}, TimeoutError())]:
            self.call.reset_mock()
            self.assertEqual(await self.copy(self.cwd, config, error), {})
            self.assertEqual(self.call.await_count, 3)

    async def test_bounded_retry_and_bad_receipts(self):
        self.assertEqual(await self.copy(self.cwd, self.config, ConnectionError(), ResponseError(503)), {})
        self.assertEqual(self.call.await_count, 4)
        for value in (None, 'one', '/home/uploads/../secret', '/other/music.m4a'):
            self.assertEqual(await self.copy(self.cwd, self.config, {'path': value}), {})

    async def transfer(self, ids):
        return await self.api.import_project_chat_files(
            NS(app=NS(state=NS(redis=None))), NS(id='u'), NS(id='p', user_id='u', created_at=1),
            NS(user_id='u', folder_id='p', meta={}), {'chat_id': 'c'},
            [{'files': [{'type': 'file', 'id': key} for key in ids]}],
        )

    async def test_cancellation_preserves_first_and_next_round_only_copies_missing(self):
        self.call.side_effect = [self.cwd, self.config, self.receipt, asyncio.CancelledError()]
        with self.assertRaises(asyncio.CancelledError):
            await self.transfer(['one', 'two'])
        self.assertEqual(self.row.meta['project_file_imports']['paths'], {'one': self.receipt['path']})
        self.assertTrue(self.row.meta['existing'])
        self.files = self.files[1:]
        self.call.side_effect = [self.cwd, self.config, {'path': '/home/uploads/two.wav'}]
        self.assertEqual(await self.transfer(['one', 'two']), {'one': self.receipt['path'], 'two': '/home/uploads/two.wav'})
        self.assertEqual(self.db.commit.await_count, 2)

    async def test_parallel_requests_share_confirmed_upload(self):
        self.files = self.files[:1]
        self.call.side_effect = [self.cwd, self.config, self.receipt]
        results = await asyncio.gather(self.transfer(['one']), self.transfer(['one']))
        self.assertEqual(results, [{'one': self.receipt['path']}] * 2)
        self.assertEqual(self.call.await_count, 3)

    async def test_branch_moved_before_commit(self):
        self.files = self.files[:1]
        self.call.side_effect = [self.cwd, self.config, self.receipt]
        self.db.get.side_effect = [self.row, NS(user_id='u', folder_id='other')]
        self.assertEqual(await self.transfer(['one']), {})
        self.db.commit.assert_not_called()

    def test_media_label_follows_receipt_without_changing_history_key(self):
        notice = _load('utils/middleware.py', 'project_file_notice').project_file_notice
        metadata = {'_media_recovery': media_recovery.history([]), 'pyodide_files': [{'id': 'one', 'name': 'old'}]}
        media_recovery.record_source(metadata, 'data:audio/mp4;base64,AQID', file_id='one')
        payload = {'messages': [{'role': 'user', 'content': [{'type': 'input_audio', 'input_audio': {'data': 'AQID', 'format': 'mp4'}}]}]}
        messages = [{'files': [{'type': 'file', 'id': 'one'}]}]
        self.assertIn('没有项目上传回执', notice(metadata, messages, {}))
        missing = next(media_recovery._attachments(payload, 'chat', 'scope', metadata))
        self.assertNotIn('one', missing.label)
        self.assertNotIn('old', missing.label)
        notice(metadata, messages, {'one': self.receipt['path']})
        confirmed = next(media_recovery._attachments(payload, 'chat', 'scope', metadata))
        self.assertIn(self.receipt['path'], confirmed.label)
        self.assertEqual(missing.key, confirmed.key)


class SkillTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.chat = NS(user_id='u', folder_id=None, meta={'workspace_engine': 'terminal', 'workspace_terminal_id': 't'})
        self.project = AsyncMock(return_value=None)
        self.enterContext(patch.dict(sys.modules, {
            'open_webui.models.chats': NS(Chats=NS(get_chat_payload_state=AsyncMock(return_value=self.chat))),
            'open_webui.utils.projects': NS(get_project_for_folder=self.project),
        }))
        self.local = AsyncMock(return_value=[NS(id='local', user_id='u')])
        self.remote = AsyncMock(return_value={'items': [{'name': 'remote'}]})
        self.user = NS(id='u', role='user')
        self.listing = _load('routers/skills.py', '_idle_skill_workspace list_skill_packages',
            router=NS(get=lambda _: lambda f: f), Request=object, Depends=lambda _: None, AsyncSession=object,
            get_verified_user=None, get_async_session=None, Skills=NS(get_skills=self.local),
            AccessGrants=NS(get_accessible_resource_ids=AsyncMock(return_value=[])),
            workspace_item=AsyncMock(return_value={'name': 'local'}), terminal_package_request=self.remote,
            package_context=AsyncMock(return_value=('t', None, 'c')), terminal_item=lambda item, *a, **kw: item,
        ).list_skill_packages

    async def test_idle_chat_does_not_wake_worker(self):
        result = await self.listing(None, 't', chat_id='c', user=self.user)
        self.assertEqual(result['items'], [{'name': 'local'}])
        self.assertFalse(result['statuses'][0]['available'])
        self.remote.assert_not_called()

    async def test_workspace_source_never_queries_terminal(self):
        result = await self.listing(None, 't', project_id='p', source='workspace', user=self.user)
        self.assertEqual(result['items'], [{'name': 'local'}])
        self.assertFalse(result['statuses'])
        self.remote.assert_not_called()

    async def test_active_and_project_keep_remote(self):
        self.chat.meta['workspace_active'] = True
        result = await self.listing(None, 't', chat_id='c', user=self.user)
        self.assertEqual(result['total'], 2)
        self.chat.meta['workspace_active'] = False
        self.project.return_value = NS(id='p')
        result = await self.listing(None, 't', chat_id='c', source='terminal', user=self.user)
        self.assertEqual(result['items'], [{'name': 'remote'}])
        self.assertEqual(self.local.await_count, 1)
        self.assertEqual(self.remote.await_count, 2)
