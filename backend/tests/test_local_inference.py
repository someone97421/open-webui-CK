"""离线验证推理开关、旧配置和索引重建前置检查，不加载模型或连接外部服务。"""

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock


SOURCE = Path(__file__).resolve().parents[1] / 'open_webui'


def load_policy(**overrides):
    scope = dict(LOCAL_INFERENCE_AVAILABLE=True, LOCAL_INFERENCE_OVERRIDE=None, Request=object, HTTPException=RuntimeError)
    scope.update(overrides)
    for file, names in (
        ('config.py', {'local_inference_enabled', 'embedding_unavailable'}),
        ('retrieval/utils.py', {'get_knowledge_embedding'}),
        ('routers/retrieval.py', {'load_embedding_model', 'load_reranking_model', 'require_reindex_engine'}),
    ):
        path = SOURCE / file
        tree = ast.parse(path.read_text(encoding='utf-8'))
        tree.body = [node for node in tree.body if getattr(node, 'name', None) in names]
        exec(compile(tree, str(path), 'exec'), scope)
    return SimpleNamespace(**scope)


class LocalInferenceTests(unittest.IsolatedAsyncioTestCase):
    def test_capability_and_environment_take_priority_over_saved_setting(self):
        saved = {'rag.enable_local_model_inference': True, 'rag.embedding_engine': ''}
        self.assertFalse(load_policy().local_inference_enabled({}))
        self.assertTrue(load_policy().local_inference_enabled(saved))
        for options in ({'LOCAL_INFERENCE_OVERRIDE': False},
                        {'LOCAL_INFERENCE_AVAILABLE': False, 'LOCAL_INFERENCE_OVERRIDE': True}):
            policy = load_policy(**options)
            self.assertTrue(policy.embedding_unavailable(saved))
            for engine in ('openai', 'azure_openai', 'ollama'):
                self.assertFalse(policy.embedding_unavailable({**saved, 'rag.embedding_engine': engine}))

    async def test_disabled_startup_never_calls_local_loaders(self):
        app = SimpleNamespace(state=SimpleNamespace(ef=None, rf=None, transformers_tokenizer=object()))
        policy = load_policy(LOCAL_INFERENCE_OVERRIDE=False)
        saved = {'rag.enable_local_model_inference': True, 'rag.embedding_engine': '', 'rag.embedding_model': 'old',
                 'rag.reranking_engine': '', 'rag.reranking_model': 'old', 'rag.enable_hybrid_search': True,
                 'rag.bypass_embedding_and_retrieval': False}
        await policy.load_embedding_model(app, saved)
        await policy.load_reranking_model(app, saved)
        self.assertIsNone(app.state.transformers_tokenizer)
        self.assertIsNone(app.state.ef)
        self.assertIsNone(app.state.rf)

    async def test_knowledge_checks_engine_instead_of_callable_presence(self):
        config = {'rag.embedding_engine': '', 'rag.enable_local_model_inference': True}
        policy = load_policy(LOCAL_INFERENCE_AVAILABLE=False, Config=SimpleNamespace(get_many=AsyncMock(return_value=config)))
        embed = AsyncMock()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(EMBEDDING_FUNCTION=embed)))
        self.assertIsNone(await policy.get_knowledge_embedding(request))
        config['rag.embedding_engine'] = 'openai'
        self.assertIs(await policy.get_knowledge_embedding(request), embed)
        embed.assert_not_awaited()

    async def test_reindex_refuses_missing_or_unreachable_engine(self):
        config = {'rag.embedding_engine': '', 'rag.bypass_embedding_and_retrieval': False}
        embed = AsyncMock(return_value=[])
        policy = load_policy(Config=SimpleNamespace(get_many=AsyncMock(return_value=config)),
                             EMBEDDING_CONFIG_KEYS=(), get_embedding_function_by_config=Mock(return_value=embed))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(ef=None)))
        with self.assertRaises(RuntimeError):
            await policy.require_reindex_engine(request, None)
        embed.assert_not_awaited()
        config['rag.embedding_engine'] = 'openai'
        for result in ([], [None], ConnectionError()):
            embed.side_effect = [result]
            with self.assertRaises(RuntimeError):
                await policy.require_reindex_engine(request, None)
        embed.side_effect = None
        embed.return_value = [[0.1, 0.2]]
        await policy.require_reindex_engine(request, None)
        embed.assert_awaited_with(['embedding check'], user=None)
