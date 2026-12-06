"""转项目文件交接回归；不依赖生产数据库、Redis 或 Terminal。"""
import asyncio
import base64
import hashlib
import hmac
import json
import posixpath
import unittest
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import quote
from uuid import uuid4
from weakref import WeakValueDictionary

from prompt_cache_test_support import _load


class ProjectHandoffTests(unittest.IsolatedAsyncioTestCase):
    def test_upload_urls_do_not_collide_on_legacy_terminals(self):
        url = _load('utils/project_chat.py', 'project_upload_url', posixpath=posixpath, quote=quote, uuid4=uuid4).project_upload_url
        self.assertEqual(url('/家/uploads', True), '/files/upload/new?directory=' + quote('/家/uploads', safe=''))
        urls = [url('/家/uploads', False) for _ in range(2)]
        self.assertNotEqual(*urls)
        self.assertTrue(all(u.startswith('/files/upload?directory=' + quote('/家/uploads/', safe='')) for u in urls))

    def test_receipt_matches_old_and_new_refs_but_not_another_machine(self):
        notice = _load('utils/project_chat.py', 'workspace_handoff_notice').workspace_handoff_notice
        chat = SimpleNamespace(meta={'workspace_handoff': {'project_id': 'p', 'files': [
            {'machine_id': 'quick', 'source': '/old/a.xls', 'path': '/new/a (1).xls'},
            {'machine_id': 'quick', 'source': '/old/missing.xls', 'error': '原件不存在'},
        ]}})
        def render(machine, path):
            ref = {'type': 'filesystem', 'session_id': 'c', 'machine_id': machine, 'path': path}
            return notice(chat, 'c', 'p', 'project', [{'files': [ref]}])
        with patch.dict('sys.modules', {
            'open_webui.utils.json_codec': SimpleNamespace(JSONCodec=json),
            'open_webui.utils.machines': SimpleNamespace(machine_id_of=lambda f: f['machine_id']),
        }):
            self.assertEqual(render('quick', '/old/a.xls'), render('project', '/new/a (1).xls'))
            self.assertIn('/new/a (1).xls', render('project', '/new/a (1).xls'))
            self.assertNotIn('missing.xls', render('quick', '/old/a.xls'))
            self.assertEqual(render('other', '/new/a (1).xls'), '')
            self.assertIn('原件不存在', render('quick', '/old/missing.xls'))

    async def test_delayed_source_reads_keep_scope_and_refresh_expiry(self):
        verify = AsyncMock(return_value=None)
        module = _load('utils/terminal_identity.py', '_WORKSPACE_HEADERS prepare_terminal_identity',
                       Callable=Callable, verify_terminal_chat_access=verify, normalize_bearer_token=lambda key: key,
                       time=SimpleNamespace(time=Mock(side_effect=[100, 501])), json=json, base64=base64,
                       hmac=hmac, hashlib=hashlib)
        issue = await module.prepare_terminal_identity(None, {'key': 'test'}, SimpleNamespace(id='owner'), 'chat', {})
        for expected_exp in (400, 801):
            headers = issue()
            context = headers['X-Workspace-Context']
            self.assertEqual(json.loads(base64.urlsafe_b64decode(context + '===')),
                             {'v': 1, 'user': 'owner', 'chat': 'chat', 'exp': expected_exp})
            self.assertEqual(headers['X-Workspace-Signature'],
                             hmac.new(b'test', b'open-terminal/workspace/v1\0' + context.encode(), hashlib.sha256).hexdigest())
        verify.assert_awaited_once()

    async def test_duplicate_conversion_waits_for_first_receipt(self):
        lock = _load('utils/project_chat.py', 'promotion_lock', asyncio=asyncio, asynccontextmanager=asynccontextmanager,
                     suppress=suppress, import_locks=WeakValueDictionary()).promotion_lock
        waiting = asyncio.Event()
        finished = []
        async def duplicate():
            waiting.set()
            async with lock(None, 'chat'):
                self.assertEqual(finished, ['已取得路径'])
        async with lock(None, 'chat'):
            task = asyncio.create_task(duplicate())
            await waiting.wait()
            self.assertFalse(task.done())
            finished.append('已取得路径')
        await task
