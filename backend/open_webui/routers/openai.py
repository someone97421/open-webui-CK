from __future__ import annotations

import asyncio
import logging
import re
import time
from contextlib import aclosing
from typing import Optional
from urllib.parse import quote, urlparse
from uuid import NAMESPACE_URL, uuid5

import aiohttp
from starlette.background import BackgroundTask
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import (
    JSONResponse,
    PlainTextResponse,
    StreamingResponse,
)
from open_webui.constants import ERROR_MESSAGES
from open_webui.env import (
    AIOHTTP_CLIENT_SESSION_SSL,
    AIOHTTP_CLIENT_TIMEOUT_MODEL_LIST,
    BYPASS_MODEL_ACCESS_CONTROL,
    ENABLE_FORWARD_USER_INFO_HEADERS,
    ENABLE_OPENAI_API_PASSTHROUGH,
    MODELS_CACHE_TTL,
    REDIS_KEY_PREFIX,
)
from open_webui.events import EVENTS, publish_event, publish_model_provider_request_failed
from open_webui.internal.db import get_async_session
from open_webui.models.access_grants import AccessGrants
from open_webui.models.config import Config
from open_webui.models.groups import Groups
from open_webui.models.models import Models
from open_webui.utils.terminal_client import RelayClient, get_tether_connections
from open_webui.models.users import UserModel
from open_webui.socket.utils import RedisDict
from open_webui.utils.access_control import check_model_access, get_model_info
from open_webui.utils.cache import cached
from open_webui.utils.anthropic import (
    strip_cache_control,
    get_anthropic_models,
    prepare_anthropic_headers,
    uses_anthropic_messages,
)
from open_webui.utils.anthropic_native import (
    convert_anthropic_stream_to_chat_completions,
    convert_anthropic_to_chat_completion,
    convert_chat_completions_to_anthropic,
)
from open_webui.utils.audit import set_audit_model
from open_webui.utils.auth import get_admin_user, get_verified_user
from open_webui.utils.aws import sign_aws_request
from open_webui.utils import gemini_transport, media_recovery
from open_webui.utils.media_limits import media_limits
from open_webui.utils.gemini import (
    convert_chat_completions_to_gemini,
    convert_gemini_stream_to_chat_completions,
    convert_gemini_to_chat_completion,
)
from open_webui.utils.headers import (
    STRIPPED_HOST_HEADERS,
    bearer_auth_header,
    get_headers_and_cookies,
    include_user_info_headers,
)
from open_webui.utils.json_codec import JSONCodec
from open_webui.utils.responses_websocket import ResponsesTransport
from open_webui.utils.misc import (
    convert_logit_bias_input_to_json,
    convert_output_to_messages,
    get_provider_function,
    get_reasoning_details,
    get_replayable_responses_reasoning,
    merge_tool_call_batches,
)
from open_webui.utils.model_ids import strip_provider_model_prefix
from open_webui.utils.payload import (
    apply_model_params_to_body_openai,
    apply_system_prompt_to_body,
    omit_reasoning_params,
    sort_function_tool_definitions,
)
from open_webui.utils.response import convert_responses_usage_to_chat_completions, get_responses_finish_reason
from open_webui.utils.session_pool import (
    cleanup_response,
    get_client_timeout,
    get_session,
    stream_wrapper,
)
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)


# Utility functions
# Let the responses returned through this gate be worth
# the question that summoned them.

# Headers that become stale after aiohttp auto-decompresses the upstream
# response body.  Forwarding them verbatim causes desktop / programmatic
# clients to attempt decompression of an already-decoded payload, resulting
# in ZlibError.  See https://github.com/aio-libs/aiohttp/issues/4462.
# Also drop server and date: uvicorn adds its own and forwarding both duplicates them.
_STRIP_PROXY_HEADERS = frozenset(
    {'content-encoding', 'content-length', 'transfer-encoding', 'server', 'date', *STRIPPED_HOST_HEADERS}
)
_MODEL_LIST_TIMEOUT = aiohttp.ClientTimeout(total=AIOHTTP_CLIENT_TIMEOUT_MODEL_LIST)
_UNSUPPORTED_OPENAI_MODEL_KEYWORDS = ('babbage', 'dall-e', 'davinci', 'embedding', 'tts', 'whisper')
BASE_MODELS_CACHE_KEY = f'{REDIS_KEY_PREFIX}:models:base'


def _clean_proxy_headers(raw_headers) -> dict:
    """Return a copy of *raw_headers* without the _STRIP_PROXY_HEADERS entries."""
    return {k: v for k, v in raw_headers.items() if k.lower() not in _STRIP_PROXY_HEADERS}


async def _native_stream_wrapper(response, converter, *args):
    try:
        async for chunk in converter(stream_wrapper(response), *args):
            yield chunk
    finally:
        await cleanup_response(response)


async def send_get_request(
    request: Request = None,
    url=None,
    key=None,
    user: UserModel = None,
    config=None,
):
    try:
        session = await get_session()
        if request and config:
            headers, cookies = await get_headers_and_cookies(request, url, key, config, user=user)
        else:
            headers = {
                **({'Authorization': f'Bearer {key}'} if key else {}),
            }
            cookies = None

            if ENABLE_FORWARD_USER_INFO_HEADERS and user:
                headers = include_user_info_headers(headers, user, request=request)

        if (config or {}).get('api_type') == 'gemini':
            headers = gemini_transport.gemini_headers(headers, url, key, config)
            async with asyncio.timeout(AIOHTTP_CLIENT_TIMEOUT_MODEL_LIST or None):
                return await gemini_transport.list_models(session, url, headers, cookies)

        headers = prepare_anthropic_headers(headers, url, key, config)
        async with session.get(
            url,
            headers=headers,
            cookies=cookies,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
            timeout=_MODEL_LIST_TIMEOUT,
        ) as response:
            return await response.json(loads=JSONCodec.loads)
    except Exception as e:
        # Handle connection error here
        log.error(f'Connection error: {e}')
        return None


async def get_models_request(
    request: Request = None,
    url=None,
    key=None,
    user: UserModel = None,
    config=None,
):
    if uses_anthropic_messages(url, config):
        return await get_anthropic_models(url, key, user=user, request=request, config=config)
    if (config or {}).get('api_type') == 'gemini':
        return await send_get_request(request, url, key, user=user, config=config)
    return await send_get_request(request, f'{url}/models', key, user=user, config=config)


def openai_reasoning_model_handler(payload):
    """
    Handle reasoning model specific parameters
    """
    if 'max_tokens' in payload:
        # Convert "max_tokens" to "max_completion_tokens" for all reasoning models
        payload['max_completion_tokens'] = payload['max_tokens']
        del payload['max_tokens']

    # Handle system role conversion based on model type
    messages = payload['messages']
    if messages and messages[0].get('role') == 'system':
        # 只改协议出站副本，压缩、续聊和重试仍按 system 查找原始提示。
        legacy = payload['model'].lower().startswith(('o1-mini', 'o1-preview'))
        payload['messages'] = [{**messages[0], 'role': 'user' if legacy else 'developer'}, *messages[1:]]

    return payload


# API routes

router = APIRouter()

LLAMACPP_LOADED_STATES = {'loaded', 'sleeping'}
LLAMACPP_UNLOADED_STATES = {'loading', 'unloaded'}
MODEL_MANAGEMENT_ENDPOINTS = {
    'llama.cpp': {
        'list': '/models',
        'download': '/models',
        'delete': '/models',
        'load': '/models/load',
        'unload': '/models/unload',
        'sse': '/models/sse',
    },
    'lmstudio': {
        'list': '/api/v1/models',
        'download': '/api/v1/models/download',
        'download_status': '/api/v1/models/download/status/{job_id}',
        'load': '/api/v1/models/load',
        'unload': '/api/v1/models/unload',
    },
}


def get_model_management_root_url(url: str, provider: str) -> str:
    root_url = url.rstrip('/')
    if provider in ('llama.cpp', 'lmstudio'):
        for suffix in ('/api/v1', '/api/v0', '/v1'):
            if root_url.endswith(suffix):
                return root_url.removesuffix(suffix)

    return root_url


def get_provider_model_loaded_state(model: dict, provider: str, manual_model_ids: bool = False) -> bool | None:
    if provider == 'lmstudio':
        if model.get('loaded_instances'):
            return True

        state = model.get('state')
        if state == 'loaded':
            return True
        if state == 'not-loaded':
            return False

        return None

    if provider != 'llama.cpp':
        return None

    status = model.get('status')
    if isinstance(status, dict):
        value = status.get('value')
        if value in LLAMACPP_LOADED_STATES:
            return True
        if value in LLAMACPP_UNLOADED_STATES:
            return False

    if not manual_model_ids and 'status' not in model:
        return True

    return None


OPENAI_CONFIG_KEYS = {
    'ENABLE_OPENAI_API': 'openai.enable',
    'OPENAI_API_BASE_URLS': 'openai.api_base_urls',
    'OPENAI_API_KEYS': 'openai.api_keys',
    'OPENAI_API_CONFIGS': 'openai.api_configs',
}


async def get_openai_config() -> dict:
    values = await Config.get_many(*OPENAI_CONFIG_KEYS.values())
    return {field: values[storage_key] for field, storage_key in OPENAI_CONFIG_KEYS.items() if storage_key in values}


async def get_openai_runtime_config() -> tuple[bool, list[str], list[str], dict]:
    values = await Config.get_many('openai.enable', 'openai.api_base_urls', 'openai.api_keys', 'openai.api_configs')
    return (
        values.get('openai.enable'),
        values.get('openai.api_base_urls') or [],
        values.get('openai.api_keys') or [],
        values.get('openai.api_configs') or {},
    )


async def normalize_openai_api_keys(api_base_urls: list[str], api_keys: list[str]) -> list[str]:
    if len(api_keys) > len(api_base_urls):
        api_keys = api_keys[: len(api_base_urls)]
    elif len(api_keys) < len(api_base_urls):
        api_keys = [*api_keys, *([''] * (len(api_base_urls) - len(api_keys)))]

    await Config.upsert({'openai.api_keys': api_keys})
    return api_keys


async def get_openai_connection(idx: int) -> tuple[str, str, dict]:
    _, api_base_urls, api_keys, api_configs = await get_openai_runtime_config()
    url = api_base_urls[idx]
    key = api_keys[idx]
    api_config = api_configs.get(str(idx), api_configs.get(url, {}))
    return url, key, api_config


@cached(ttl=MODELS_CACHE_TTL, key_builder=lambda _func, user: f'openai_tether_models_{user.id}')
async def get_tether_models(user) -> dict[str, dict]:
    """Models of the OpenAI-compatible connections the user added in Tether, listed through it."""

    async def fetch(presence, item) -> list[dict]:
        base_url = f'tether://{presence["connection_id"]}'
        async with RelayClient(user.id, item['service'], timeout=10) as client:
            async with client.get(f'{base_url}/models') as response:
                if response.status >= 400:
                    raise RuntimeError(f'HTTP {response.status}')
                ids = [model['id'] for model in (await response.json()).get('data', []) if model.get('id')]
        return [
            {
                'id': model_id,
                'name': model_id,
                'object': 'model',
                'created': int(time.time()),
                'owned_by': 'openai',
                'connection_type': 'local',
                'tags': [{'name': f'{presence["name"]} · {item["name"]}'}],
                'owner_id': user.id,
                'base_url': base_url,
                'service': item['service'],
            }
            for model_id in ids
        ]

    sources = await get_tether_connections(user.id, 'openai')
    results = await asyncio.gather(*(fetch(*source) for source in sources), return_exceptions=True)
    models = {}
    for (presence, item), result in zip(sources, results):
        if isinstance(result, BaseException):
            log.info('Could not list models from %s on %s: %s', item['name'], presence['name'], result)
            continue
        for model in result:
            models.setdefault(model['id'], model)
    return models


async def get_tether_model(request: Request, user, model_id) -> dict | None:
    """The user's own model with this id, unless a shared model already has it."""
    if not user or not isinstance(model_id, str) or request.app.state.MODELS.get(model_id) is not None:
        return None
    return (await get_tether_models(user)).get(model_id)


async def clear_models_cache(request: Request):
    await get_all_models.cache.clear()
    await get_tether_models.cache.clear()
    redis = getattr(request.app.state, 'redis', None)
    if redis is not None:
        await redis.delete(BASE_MODELS_CACHE_KEY)
    request.app.state.BASE_MODELS = []
    request.app.state.OPENAI_MODELS.clear()
    models = getattr(request.app.state, 'MODELS', None)
    if hasattr(models, 'clear'):
        models.clear()
    else:
        request.app.state.MODELS = {}


async def get_model_management_connection(url_idx: int) -> tuple[str, str, dict, str]:
    if not await Config.get('openai.enable'):
        raise HTTPException(status_code=503, detail='OpenAI API is disabled')

    try:
        url, key, api_config = await get_openai_connection(url_idx)
    except IndexError:
        raise HTTPException(status_code=404, detail='Connection not found')

    provider = api_config.get('provider', '')
    if provider not in MODEL_MANAGEMENT_ENDPOINTS:
        raise HTTPException(
            status_code=400,
            detail=f'Provider "{provider or "default"}" does not support model management',
        )

    return get_model_management_root_url(url, provider), key, api_config, provider


def get_model_management_path(provider: str, operation: str, path_params: dict | None = None) -> str:
    try:
        path = MODEL_MANAGEMENT_ENDPOINTS[provider][operation]
    except KeyError:
        raise HTTPException(status_code=400, detail=f'Provider "{provider}" does not support {operation}')

    return path.format(**(path_params or {}))


def get_model_management_payload(provider: str, operation: str, payload: dict | None) -> dict | None:
    if provider == 'lmstudio' and operation == 'unload' and payload:
        return {'instance_id': payload.get('instance_id') or payload.get('model')}

    return payload


async def send_model_management_request(
    request: Request,
    url_idx: int,
    operation: str,
    method: str = 'GET',
    payload: dict | None = None,
    query: dict | None = None,
    path_params: dict | None = None,
    stream: bool = False,
    user: UserModel | None = None,
):
    root_url, key, api_config, provider = await get_model_management_connection(url_idx)
    path = get_model_management_path(provider, operation, path_params=path_params)
    payload = get_model_management_payload(provider, operation, payload)
    headers, cookies = await get_headers_and_cookies(request, root_url, key, api_config, user=user)

    response = None
    streaming = False
    try:
        session = await get_session()
        response = await session.request(
            method,
            f'{root_url}{path}',
            json=payload,
            params=query,
            headers=headers,
            cookies=cookies,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
            timeout=get_client_timeout(stream=stream),
        )

        if not response.ok:
            try:
                error = await response.json(loads=JSONCodec.loads)
            except Exception:
                error = await response.text()
            raise HTTPException(status_code=response.status, detail=error)

        if stream:
            streaming = True
            return StreamingResponse(
                stream_wrapper(response, passthrough=True),
                status_code=response.status,
                headers=_clean_proxy_headers(response.headers),
            )

        try:
            return await response.json(loads=JSONCodec.loads)
        except Exception:
            return {'success': True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=response.status if response else 500, detail=str(e))
    finally:
        if not streaming:
            await cleanup_response(response)


async def get_anthropic_request_target(request: Request, form_data: dict, user: UserModel):
    """Resolve the upstream connection, payload and auth headers for a native Anthropic request."""
    requested_model = form_data.get('model')
    if not requested_model:
        raise HTTPException(status_code=400, detail='model is required')

    payload = {**form_data}
    model_id = requested_model
    model_info = await get_model_info(request, model_id)
    await check_model_access(user, model_info, BYPASS_MODEL_ACCESS_CONTROL)

    if model_info and model_info.base_model_id:
        model_id = model_info.base_model_id
        payload['model'] = model_id

    models = request.app.state.OPENAI_MODELS
    if not models or model_id not in models:
        await get_all_models(request, user=user)
        models = request.app.state.OPENAI_MODELS

    model = models.get(model_id)
    if not model or 'urlIdx' not in model:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.MODEL_NOT_FOUND())

    url, key, api_config = await get_openai_connection(model['urlIdx'])
    prefix_id = api_config.get('prefix_id')
    payload['model'] = strip_provider_model_prefix(payload['model'], prefix_id)

    headers, cookies = await get_headers_and_cookies(request, url, key, api_config, user=user)

    headers = prepare_anthropic_headers(headers, url, key, api_config)

    return requested_model, payload, url, key, headers, cookies


async def count_anthropic_tokens(request: Request, form_data: dict, user: UserModel) -> int:
    """Forward an Anthropic token-count request through an OpenAI-compatible connection."""
    requested_model, payload, url, key, headers, cookies = await get_anthropic_request_target(request, form_data, user)
    request_url = f'{url.rstrip("/")}/messages/count_tokens'
    response = None

    try:
        session = await get_session()
        response = await session.request(
            method='POST',
            url=request_url,
            data=JSONCodec.dumps(payload),
            headers=headers,
            cookies=cookies,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
            timeout=get_client_timeout(),
        )

        try:
            response_data = await response.json(loads=JSONCodec.loads)
        except Exception:
            response_data = await response.text()

        if response.status >= 400:
            await publish_model_provider_request_failed(
                request,
                actor=user,
                provider='openai-compatible',
                base_url=url,
                api_key=key,
                status=response.status,
                requested_model=requested_model,
                upstream_error=response_data,
            )
            raise HTTPException(status_code=response.status, detail=response_data)

        input_tokens = response_data.get('input_tokens') if isinstance(response_data, dict) else None
        if isinstance(input_tokens, bool) or not isinstance(input_tokens, int) or input_tokens < 0:
            raise HTTPException(status_code=502, detail='Invalid token-count response from upstream provider')

        return input_tokens
    except HTTPException:
        raise
    except Exception:
        log.exception('Failed to count Anthropic tokens for model %s', requested_model)
        raise HTTPException(status_code=502, detail=ERROR_MESSAGES.SERVER_CONNECTION_ERROR)
    finally:
        await cleanup_response(response)


@router.get('/config')
async def get_config(request: Request, user=Depends(get_admin_user)):
    return await get_openai_config()


class OpenAIConfigForm(BaseModel):
    ENABLE_OPENAI_API: bool | None = None
    OPENAI_API_BASE_URLS: list[str]
    OPENAI_API_KEYS: list[str]
    OPENAI_API_CONFIGS: dict


@router.post('/config/update')
async def update_config(request: Request, form_data: OpenAIConfigForm, user=Depends(get_admin_user)):
    api_keys = form_data.OPENAI_API_KEYS

    if len(api_keys) > len(form_data.OPENAI_API_BASE_URLS):
        api_keys = api_keys[: len(form_data.OPENAI_API_BASE_URLS)]
    elif len(api_keys) < len(form_data.OPENAI_API_BASE_URLS):
        api_keys = [*api_keys, *([''] * (len(form_data.OPENAI_API_BASE_URLS) - len(api_keys)))]

    valid_keys = set(map(str, range(len(form_data.OPENAI_API_BASE_URLS))))
    api_configs = {key: value for key, value in form_data.OPENAI_API_CONFIGS.items() if key in valid_keys}

    await Config.upsert(
        {
            'openai.enable': form_data.ENABLE_OPENAI_API,
            'openai.api_base_urls': form_data.OPENAI_API_BASE_URLS,
            'openai.api_keys': api_keys,
            'openai.api_configs': api_configs,
        }
    )

    await clear_models_cache(request)

    await publish_event(
        request,
        EVENTS.MODEL_PROVIDER_CONFIG_UPDATED,
        actor=user,
        subject_id='openai',
        subject_type='model.provider_config',
        data={
            'provider': 'openai',
            'enabled': form_data.ENABLE_OPENAI_API,
            'base_url_count': len(form_data.OPENAI_API_BASE_URLS),
        },
    )

    return {
        'ENABLE_OPENAI_API': form_data.ENABLE_OPENAI_API,
        'OPENAI_API_BASE_URLS': form_data.OPENAI_API_BASE_URLS,
        'OPENAI_API_KEYS': api_keys,
        'OPENAI_API_CONFIGS': api_configs,
    }


async def get_all_models_responses(request: Request, user: UserModel) -> list:
    enable_openai_api, api_base_urls, api_keys, api_configs = await get_openai_runtime_config()
    if not enable_openai_api:
        return []

    num_urls = len(api_base_urls)
    num_keys = len(api_keys)

    if num_keys != num_urls:
        api_keys = await normalize_openai_api_keys(api_base_urls, api_keys)

    request_tasks = []
    for idx, url in enumerate(api_base_urls):
        if (str(idx) not in api_configs) and (url not in api_configs):  # Legacy support
            request_tasks.append(get_models_request(request, url, api_keys[idx], user=user))
        else:
            api_config = api_configs.get(
                str(idx),
                api_configs.get(url, {}),  # Legacy support
            )

            enable = api_config.get('enable', True)
            model_ids = api_config.get('model_ids', [])

            if enable:
                if len(model_ids) == 0:
                    request_tasks.append(get_models_request(request, url, api_keys[idx], user=user, config=api_config))
                else:
                    model_list = {
                        'object': 'list',
                        'data': [
                            {
                                'id': model_id,
                                'name': model_id,
                                'owned_by': 'openai',
                                'urlIdx': idx,
                            }
                            for model_id in model_ids
                        ],
                    }

                    request_tasks.append(asyncio.ensure_future(asyncio.sleep(0, model_list)))
            else:
                request_tasks.append(asyncio.ensure_future(asyncio.sleep(0, None)))

    responses = await asyncio.gather(*request_tasks)

    for idx, response in enumerate(responses):
        if response:
            url = api_base_urls[idx]
            api_config = api_configs.get(
                str(idx),
                api_configs.get(url, {}),  # Legacy support
            )

            connection_type = api_config.get('connection_type', 'external')
            prefix_id = api_config.get('prefix_id', None)
            tags = api_config.get('tags', [])
            provider = api_config.get('provider', '')

            model_list = response if isinstance(response, list) else response.get('data', [])
            if not isinstance(model_list, list):
                # Catch non-list responses
                model_list = []

            for model in model_list:
                model['api_type'] = 'messages' if uses_anthropic_messages(url, api_config) else (
                    api_config.get('api_type') if api_config.get('api_type') in ('gemini', 'responses') else 'chat'
                )
                # Remove name key if its value is None #16689
                if 'name' in model and model['name'] is None:
                    del model['name']

                if prefix_id:
                    model['id'] = f'{prefix_id}.{model.get("id", model.get("name", ""))}'
                    if model.get('name'):
                        model['name'] = f'{prefix_id}.{model["name"]}'

                if tags:
                    model['tags'] = tags

                if connection_type:
                    model['connection_type'] = connection_type

                if provider:
                    model['provider'] = provider

    log.debug('get_all_models:responses() %s', responses)
    return responses


async def get_filtered_models(models, user, db=None):
    # Filter models based on user access control
    model_ids = [model['id'] for model in models.get('data', [])]
    model_infos = {
        model_info.id: model_info
        for model_info in await Models.get_models_by_ids(model_ids, db=db)
        if not model_info.base_model_id
    }
    user_group_ids = {
        group.id for group in await Groups.get_groups_by_member_id(user.id, db=db, include_inherited=True)
    }

    # Batch-fetch accessible resource IDs in a single query instead of N has_access calls
    accessible_model_ids = await AccessGrants.get_accessible_resource_ids(
        user_id=user.id,
        resource_type='model',
        resource_ids=list(model_infos.keys()),
        permission='read',
        user_group_ids=user_group_ids,
        db=db,
    )

    filtered_models = []
    for model in models.get('data', []):
        model_info = model_infos.get(model['id'])
        if model_info:
            if user.id == model_info.user_id or model_info.id in accessible_model_ids:
                filtered_models.append(model)
    return filtered_models


@cached(
    ttl=MODELS_CACHE_TTL,
    key_builder=lambda _func, request, user=None: f'openai_all_models_{user.id}' if user else 'openai_all_models',
)
async def get_all_models(request: Request, user: UserModel) -> dict[str, list]:
    log.debug('get_all_models()')

    enable_openai_api, api_base_urls, _, api_configs = await get_openai_runtime_config()
    if not enable_openai_api:
        request.app.state.OPENAI_MODELS.clear()
        return {'data': []}

    responses = await get_all_models_responses(request, user=user)

    def extract_data(response):
        if response and 'data' in response:
            return response['data']
        if isinstance(response, list):
            return response
        return None

    def is_supported_openai_models(model_id):
        return not any(name in model_id for name in _UNSUPPORTED_OPENAI_MODEL_KEYWORDS)

    def get_merged_models(model_lists):
        log.debug('merge_models_lists %s', model_lists)
        models = {}

        for idx, model_list in enumerate(model_lists):
            if model_list is not None and 'error' not in model_list:
                base_url = api_base_urls[idx]
                hostname = urlparse(base_url).hostname if base_url else None
                api_config = api_configs.get(str(idx), api_configs.get(base_url, {}))

                for model in model_list:
                    model_id = model.get('id') or model.get('name')

                    if hostname == 'api.openai.com' and not is_supported_openai_models(model_id):
                        # Skip unwanted OpenAI models
                        continue

                    if model_id and model_id not in models:
                        provider = model.get('provider', '')
                        merged = {
                            **model,
                            'name': model.get('name', model_id),
                            'owned_by': 'openai',
                            'connection_type': model.get('connection_type', 'external'),
                            'provider': provider,
                            'urlIdx': idx,
                        }

                        loaded = get_provider_model_loaded_state(
                            model,
                            provider,
                            manual_model_ids=bool(api_config.get('model_ids')),
                        )
                        if loaded is not None:
                            merged['loaded'] = loaded

                        models[model_id] = merged

        return models

    models = get_merged_models(map(extract_data, responses))
    log.debug('models: %s', models)

    if isinstance(request.app.state.OPENAI_MODELS, RedisDict):
        request.app.state.OPENAI_MODELS.set(models)
    else:
        request.app.state.OPENAI_MODELS = models
    return {'data': list(models.values())}


@router.get('/models')
@router.get('/models/{url_idx}')
async def get_models(request: Request, url_idx: int | None = None, user=Depends(get_verified_user)):
    if url_idx is not None and user.role != 'admin':
        raise HTTPException(status_code=401, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

    if not await Config.get('openai.enable'):
        raise HTTPException(status_code=503, detail='OpenAI API is disabled')

    models = {
        'data': [],
    }

    if url_idx is None:
        models = await get_all_models(request, user=user)
    else:
        url, key, api_config = await get_openai_connection(url_idx)

        r = None
        async with aiohttp.ClientSession(
            trust_env=True,
            timeout=_MODEL_LIST_TIMEOUT,
            middlewares=(sign_aws_request,),
        ) as session:
            try:
                headers, cookies = await get_headers_and_cookies(request, url, key, api_config, user=user)
                headers = prepare_anthropic_headers(headers, url, key, api_config)

                if api_config.get('azure') or api_config.get('provider') == 'azure':
                    models = {
                        'data': api_config.get('model_ids', []) or [],
                        'object': 'list',
                    }
                elif api_config.get('api_type') == 'gemini':
                    headers = gemini_transport.gemini_headers(headers, url, key, api_config)
                    models = await gemini_transport.list_models(session, url, headers, cookies)
                elif uses_anthropic_messages(url, api_config):
                    models = await get_anthropic_models(url, key, user=user, request=request, config=api_config)
                    if models is None:
                        raise Exception('Failed to connect to Anthropic API')
                else:
                    async with session.get(
                        f'{url}/models',
                        headers=headers,
                        cookies=cookies,
                        ssl=AIOHTTP_CLIENT_SESSION_SSL,
                    ) as r:
                        if r.status != 200:
                            error_detail = f'HTTP Error: {r.status}'
                            try:
                                res = await r.json(loads=JSONCodec.loads)
                                if 'error' in res:
                                    error_detail = f'External Error: {res["error"]}'
                            except Exception:
                                pass
                            raise Exception(error_detail)

                        response_data = await r.json(loads=JSONCodec.loads)

                        if 'api.openai.com' in url:
                            response_data['data'] = [
                                model
                                for model in response_data.get('data', [])
                                if not any(name in model['id'] for name in _UNSUPPORTED_OPENAI_MODEL_KEYWORDS)
                            ]

                    models = response_data
            except HTTPException:
                raise
            except aiohttp.ClientError as e:
                # ClientError covers all aiohttp requests issues
                log.exception(f'Client error: {str(e)}')
                # LICENSE covers this Open WebUI error identifier.
                # Do not alter, remove, obscure, or replace it except as LICENSE permits:
                # https://docs.openwebui.com/license.
                raise HTTPException(status_code=500, detail='Open WebUI: Server Connection Error')
            except Exception as e:
                log.exception(f'Unexpected error: {e}')
                error_detail = f'Unexpected error: {str(e)}'
                raise HTTPException(status_code=500, detail=error_detail)

    if user.role == 'user' and not BYPASS_MODEL_ACCESS_CONTROL:
        models['data'] = await get_filtered_models(models, user)

    return models


class ProviderModelOperationForm(BaseModel):
    model: str
    model_config = ConfigDict(extra='allow')


@router.get('/models/{url_idx}/catalog')
async def get_provider_model_catalog(request: Request, url_idx: int, user=Depends(get_admin_user)):
    return await send_model_management_request(request, url_idx, 'list', user=user)


@router.post('/models/{url_idx}/download')
async def download_provider_model(
    request: Request,
    url_idx: int,
    form_data: ProviderModelOperationForm,
    user=Depends(get_admin_user),
):
    root_url, _, api_config, provider = await get_model_management_connection(url_idx)
    payload = form_data.model_dump(exclude_none=True)
    payload['model'] = strip_provider_model_prefix(payload['model'], api_config.get('prefix_id'))

    result = await send_model_management_request(request, url_idx, 'download', 'POST', payload, user=user)
    await clear_models_cache(request)
    await publish_event(
        request,
        EVENTS.MODEL_PROVIDER_MODEL_CREATED,
        actor=user,
        subject_id=payload['model'],
        data={'provider': provider, 'url_idx': url_idx, 'base_url': root_url},
    )
    return result


@router.get('/models/{url_idx}/download/status/{job_id}')
async def get_provider_model_download_status(
    request: Request,
    url_idx: int,
    job_id: str,
    user=Depends(get_admin_user),
):
    return await send_model_management_request(
        request,
        url_idx,
        'download_status',
        path_params={'job_id': job_id},
        user=user,
    )


@router.post('/models/{url_idx}/load')
async def load_provider_model(
    request: Request,
    url_idx: int,
    form_data: ProviderModelOperationForm,
    user=Depends(get_admin_user),
):
    _, _, api_config, _ = await get_model_management_connection(url_idx)
    payload = form_data.model_dump(exclude_none=True)
    payload['model'] = strip_provider_model_prefix(payload['model'], api_config.get('prefix_id'))

    result = await send_model_management_request(request, url_idx, 'load', 'POST', payload, user=user)
    await clear_models_cache(request)
    return result


@router.post('/models/{url_idx}/unload')
async def unload_provider_model(
    request: Request,
    url_idx: int,
    form_data: ProviderModelOperationForm,
    user=Depends(get_admin_user),
):
    _, _, api_config, _ = await get_model_management_connection(url_idx)
    payload = form_data.model_dump(exclude_none=True)
    payload['model'] = strip_provider_model_prefix(payload['model'], api_config.get('prefix_id'))

    result = await send_model_management_request(request, url_idx, 'unload', 'POST', payload, user=user)
    await clear_models_cache(request)
    return result


@router.get('/models/{url_idx}/sse')
async def stream_provider_model_events(request: Request, url_idx: int, user=Depends(get_admin_user)):
    return await send_model_management_request(request, url_idx, 'sse', stream=True, user=user)


@router.delete('/models/{url_idx}')
async def delete_provider_model(
    request: Request,
    url_idx: int,
    model: str,
    user=Depends(get_admin_user),
):
    root_url, _, api_config, provider = await get_model_management_connection(url_idx)
    actual_model = strip_provider_model_prefix(model, api_config.get('prefix_id'))

    result = await send_model_management_request(
        request,
        url_idx,
        'delete',
        'DELETE',
        query={'model': actual_model},
        user=user,
    )
    await clear_models_cache(request)
    await publish_event(
        request,
        EVENTS.MODEL_PROVIDER_MODEL_DELETED,
        actor=user,
        subject_id=actual_model,
        data={'provider': provider, 'url_idx': url_idx, 'base_url': root_url},
    )
    return result


class ConnectionVerificationForm(BaseModel):
    url: str
    key: str

    config: dict | None = None


@router.post('/verify')
async def verify_connection(
    request: Request,
    form_data: ConnectionVerificationForm,
    user=Depends(get_admin_user),
):
    url = form_data.url
    key = form_data.key

    api_config = form_data.config or {}

    try:
        session = await get_session()
        headers, cookies = await get_headers_and_cookies(request, url, key, api_config, user=user)
        headers = prepare_anthropic_headers(headers, url, key, api_config)
        if api_config.get('azure') or api_config.get('provider') == 'azure':
            # Only set api-key header if not using Azure Entra ID authentication
            auth_type = api_config.get('auth_type', 'bearer')
            if auth_type not in ('azure_ad', 'microsoft_entra_id'):
                headers['api-key'] = key

            # Azure v1 format: base URL already ends with /openai/v1,
            # use standard /models endpoint without api-version.
            is_azure_v1 = bool(re.search(r'/openai/v1(?:/|$)', url))

            if is_azure_v1:
                verify_url = f'{url.rstrip("/")}/models'
            else:
                api_version = api_config.get('api_version', '') or '2023-03-15-preview'
                verify_url = f'{url}/openai/models?api-version={api_version}'
        elif api_config.get('api_type') == 'gemini':
            headers = gemini_transport.gemini_headers(headers, url, key, api_config)
            async with asyncio.timeout(AIOHTTP_CLIENT_TIMEOUT_MODEL_LIST or None):
                return await gemini_transport.list_models(session, url, headers, cookies)
        elif uses_anthropic_messages(url, api_config):
            result = await get_anthropic_models(url, key, user=user, request=request, config=api_config)
            if result is None:
                raise HTTPException(status_code=500, detail=ERROR_MESSAGES.SERVER_CONNECTION_ERROR)
            if 'error' in result:
                raise HTTPException(status_code=500, detail=result['error'])
            return result
        else:
            verify_url = f'{url}/models'

        async with session.get(
            verify_url,
            headers=headers,
            cookies=cookies,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
            timeout=_MODEL_LIST_TIMEOUT,
        ) as r:
            try:
                response_data = await r.json(loads=JSONCodec.loads)
            except Exception:
                response_data = await r.text()
            if r.status != 200:
                if isinstance(response_data, (dict, list)):
                    return JSONResponse(status_code=r.status, content=response_data)
                return PlainTextResponse(status_code=r.status, content=response_data)
            return response_data
    except HTTPException:
        raise
    except Exception as e:
        log.exception(f'Connection verification error: {e}')
        raise HTTPException(status_code=500, detail=ERROR_MESSAGES.SERVER_CONNECTION_ERROR)


def get_azure_allowed_params(api_version: str) -> set[str]:
    allowed_params = {
        'messages',
        'temperature',
        'role',
        'content',
        'contentPart',
        'contentPartImage',
        'enhancements',
        'dataSources',
        'n',
        'stream',
        'stop',
        'max_tokens',
        'presence_penalty',
        'frequency_penalty',
        'logit_bias',
        'user',
        'function_call',
        'functions',
        'tools',
        'tool_choice',
        'top_p',
        'log_probs',
        'top_logprobs',
        'response_format',
        'seed',
        'max_completion_tokens',
        'reasoning_effort',
    }

    try:
        if api_version >= '2024-09-01-preview':
            allowed_params.add('stream_options')
    except ValueError:
        log.debug('Invalid API version %s for Azure OpenAI. Defaulting to allowed parameters.', api_version)

    return allowed_params


def is_openai_new_model(model: str) -> bool:
    # Amazon Bedrock ids carry a provider prefix, e.g. us.openai.gpt-6-sol
    model_lower = re.sub(r'^(?:[a-z-]+\.)?openai\.', '', model.lower())
    # o-series models (o1, o3, o4, o5, ...)
    if re.match(r'^o\d+', model_lower):
        return True
    # gpt-N where N >= 5 (gpt-5, gpt-5.2, gpt-6, ...)
    m = re.match(r'^gpt-(\d+)', model_lower)
    if m and int(m.group(1)) >= 5:
        return True
    return False


def _sanitize_model_for_url(model: str) -> str:
    """Sanitize a model name before interpolating it into a URL path.

    Rejects path traversal attempts (../, /, \\) and percent-encodes
    the name so it is safe to use as a single URL path segment
    (e.g. Azure deployment name).
    """
    if not model or '..' in model or '/' in model or '\\' in model:
        raise HTTPException(
            status_code=400,
            detail='Invalid model name: must not be empty or contain path separators or traversal sequences',
        )
    return quote(model, safe='')


def convert_to_azure_payload(url, payload: dict, api_version: str):
    model = payload.get('model', '')

    # Filter allowed parameters based on Azure OpenAI API
    allowed_params = get_azure_allowed_params(api_version)

    # Special handling for o-series models
    if is_openai_new_model(model):
        # Convert max_tokens to max_completion_tokens for o-series models
        if 'max_tokens' in payload:
            payload['max_completion_tokens'] = payload['max_tokens']
            del payload['max_tokens']

        # Remove temperature if not 1 for o-series models
        if 'temperature' in payload and payload['temperature'] != 1:
            log.debug(
                'Removing temperature parameter for o-series model %s as only default value (1) is supported', model
            )
            del payload['temperature']

    # Filter out unsupported parameters
    payload = {k: v for k, v in payload.items() if k in allowed_params}

    # Sanitize model name to prevent path traversal in the deployment URL
    model = _sanitize_model_for_url(model)

    url = f'{url}/openai/deployments/{model}'
    return url, payload


# Fields accepted by the Responses API for each input item type.
RESPONSES_ALLOWED_FIELDS: dict[str, set[str]] = {
    'message': {'type', 'role', 'content'},
    'function_call': {'type', 'call_id', 'name', 'arguments', 'id'},
    'function_call_output': {'type', 'call_id', 'output'},
    'reasoning': {'type', 'id', 'summary', 'encrypted_content', 'content'},
}


def _normalize_stored_item(item: dict) -> dict:
    """Keep replayable fields for known output item types.

    Stored items also contain UI bookkeeping and output-only metadata.
    In particular, Azure rejects ``status`` on reasoning input items.
    """
    item_type = item.get('type', '')
    allowed = RESPONSES_ALLOWED_FIELDS.get(item_type)
    if allowed is None:
        # Unknown type — pass through as-is for provider extensions.
        return item
    if item_type == 'function_call':
        item = {**item, **get_provider_function(item)}
    if item_type == 'reasoning':
        item = {**item, 'summary': item['summary'] if isinstance(item.get('summary'), list) else []}
    return {k: v for k, v in item.items() if k in allowed}


def openai_media_part(part: dict, *, responses: bool = False) -> dict:
    kind = part.get('type')
    if kind in ('video_url', 'input_video'):
        video = part.get('video_url')
        if responses:
            url = video.get('url') if isinstance(video, dict) else video
            if isinstance(url, str) and url:
                return {'type': 'input_video', 'video_url': url}
            return {'type': 'input_text', 'text': '[视频地址无效，未发送原件。]'}
        if isinstance(video, str):
            video = {'url': video}
        return {**part, 'type': 'video_url', 'video_url': video} if video else part
    if kind not in ('audio_url', 'input_audio'):
        return part

    audio = part.get('input_audio')
    if isinstance(audio, dict):
        if not responses or not isinstance(audio.get('format'), str) or not isinstance(audio.get('data'), str):
            return part
        fmt = audio.get('format')
        subtype = {'mp3': 'mpeg', 'm4a': 'mp4'}.get(fmt, fmt)
        converted = dict(part)
        converted.pop('input_audio')
        converted['audio_url'] = f'data:audio/{subtype};base64,{audio["data"]}'
        return converted

    value = part.get('audio_url')
    url = value.get('url') if isinstance(value, dict) else value
    if not isinstance(url, str) or not url.startswith('data:audio/'):
        return part
    header, sep, data = url.partition(';base64,')
    if not sep:
        return part
    subtype = header.removeprefix('data:audio/').split(';', 1)[0]
    if responses:
        if subtype == 'm4a':
            url = f'data:audio/mp4;base64,{data}'
        return {**part, 'type': 'input_audio', 'audio_url': url}
    fmt = {'mpeg': 'mp3', 'mp4': 'm4a', 'x-wav': 'wav'}.get(subtype, subtype)
    converted = dict(part)
    converted.pop('audio_url')
    return {**converted, 'type': 'input_audio', 'input_audio': {'data': data, 'format': fmt}}


def convert_to_responses_payload(payload: dict, *, omit_reasoning: bool = False) -> dict:
    """
    Convert Chat Completions payload to Responses API format.

    Chat Completions: { messages: [{role, content}], ... }
    Responses API: { input: [{type: "message", role, content: [...]}] }
    """
    payload = dict(payload)
    messages = payload.pop('messages', [])

    input_items = []

    for msg in messages:
        role = msg.get('role', 'user')
        content = msg.get('content', '')

        # Check for stored output items (from previous Responses API turn)
        stored_output = msg.get('output')
        if stored_output and isinstance(stored_output, list):
            for item in merge_tool_call_batches(stored_output):
                if item.get('type') == 'reasoning':
                    item = get_replayable_responses_reasoning(item)
                    if not item or payload.get('previous_response_id'):
                        continue
                input_items.append(_normalize_stored_item(item))
            continue

        if role == 'assistant' and not payload.get('previous_response_id'):
            details = get_reasoning_details(msg) or []
            details = details if isinstance(details, list) else [details]
            for detail in details:
                if not isinstance(detail, dict) or detail.get('format') != 'open-webui-responses-v1':
                    continue
                try:
                    native_item = detail.get('data', '')
                    native_item = JSONCodec.loads(native_item) if isinstance(native_item, str) else native_item
                except (ValueError, TypeError):
                    continue
                if isinstance(native_item, dict):
                    native_item = get_replayable_responses_reasoning(native_item)
                    if native_item:
                        input_items.append(_normalize_stored_item(native_item))

        if role == 'assistant' and not content and not msg.get('tool_calls'):
            continue

        # Newer OpenAI models never prompt-cache top-level instructions.
        if role == 'system':
            role = 'developer'

        # Handle assistant messages with tool_calls (from convert_output_to_messages)
        if role == 'assistant' and msg.get('tool_calls'):
            # Add text content as message if present
            if content:
                if isinstance(content, list):
                    text_parts = [
                        {
                            'type': 'output_text',
                            'text': part.get('text', ''),
                            **({'cache_control': part['cache_control']} if part.get('cache_control') else {}),
                        }
                        for part in content
                        if part.get('type') == 'text' and (part.get('text') or '').strip()
                    ]
                else:
                    text_parts = [{'type': 'output_text', 'text': content}] if content.strip() else []
                if text_parts:
                    input_items.append({'type': 'message', 'role': 'assistant', 'content': text_parts})
            # Convert each tool_call to a function_call input item
            for tool_call in msg['tool_calls']:
                func = tool_call.get('function', {})
                item = {
                    'type': 'function_call',
                    'call_id': tool_call.get('id', ''),
                    'name': func.get('name', ''),
                    'arguments': func.get('arguments', '{}'),
                }
                if tool_call.get('cache_control'):
                    item['cache_control'] = tool_call['cache_control']
                input_items.append(item)
            if msg.get('cache_control') and not input_items[-1].get('cache_control'):
                input_items[-1]['cache_control'] = msg['cache_control']
            continue

        # Handle tool result messages
        if role == 'tool':
            item = {
                'type': 'function_call_output',
                'call_id': msg.get('tool_call_id', ''),
                'output': msg.get('content', ''),
            }
            cache_control = msg.get('cache_control') or (
                next((part['cache_control'] for part in reversed(content) if part.get('cache_control')), None)
                if isinstance(content, list)
                else None
            )
            if cache_control:
                item['cache_control'] = cache_control
            input_items.append(item)
            continue

        # Convert content format
        text_type = 'output_text' if role == 'assistant' else 'input_text'

        if isinstance(content, str):
            content_parts = [{'type': text_type, 'text': content}]
        elif isinstance(content, list):
            content_parts = []
            for part in content:
                cache_control = {'cache_control': part['cache_control']} if part.get('cache_control') else {}
                if part.get('type') == 'text':
                    content_parts.append({'type': text_type, 'text': part.get('text', ''), **cache_control})
                elif part.get('type') == 'image_url':
                    url_data = part.get('image_url', {})
                    if isinstance(url_data, dict):
                        url = url_data.get('url', '')
                        detail = url_data.get('detail') or 'auto'
                    else:
                        url = url_data if isinstance(url_data, str) else ''
                        detail = 'auto'
                    content_parts.append({'type': 'input_image', 'image_url': url, 'detail': detail, **cache_control})
                elif role == 'user' and part.get('type') in ('audio_url', 'input_audio', 'video_url', 'input_video'):
                    content_parts.append({**openai_media_part(part, responses=True), **cache_control})
                elif part.get('type') == 'file':
                    # OpenAI-compatible proxy path only. Open WebUI attachments are handled
                    # separately via metadata.files/RAG and must not be converted here.
                    file = part.get('file')
                    if isinstance(file, dict):
                        file_part = {k: file[k] for k in ('file_id', 'file_data', 'filename') if k in file}
                        if 'file_id' in file_part or 'file_data' in file_part:
                            content_parts.append({'type': 'input_file', **file_part, **cache_control})
        else:
            content_parts = [{'type': text_type, 'text': str(content)}]

        item = {'type': 'message', 'role': role, 'content': content_parts}
        if msg.get('cache_control'):
            item['cache_control'] = msg['cache_control']
        input_items.append(item)

    responses_payload = {**payload, 'input': input_items}
    omit_reasoning = omit_reasoning_params(responses_payload, force=omit_reasoning)
    effort = responses_payload.pop('reasoning_effort', None)
    reasoning = responses_payload.get('reasoning')
    model_name = re.sub(r'^(?:[a-z-]+\.)?openai\.', '', str(payload.get('model') or '').lower())
    known_reasoning_model = (
        is_openai_new_model(model_name)
        and not model_name.startswith(('o1-mini', 'o1-preview'))
        and not re.search(r'-chat(?:-|$)', model_name)
    )
    reasoning_enabled = isinstance(reasoning, dict) or effort is not None or (
        'reasoning' not in responses_payload and known_reasoning_model
    )
    if not omit_reasoning and reasoning_enabled:
        reasoning = dict(reasoning) if isinstance(reasoning, dict) else {}
        if effort is not None:
            reasoning['effort'] = effort
        if reasoning.get('effort') in ('none', 'disabled'):
            reasoning.pop('summary', None)
        else:
            reasoning.setdefault('summary', 'auto')
        responses_payload['reasoning'] = reasoning
    if reasoning_enabled:
        include = responses_payload.get('include') or []
        include = [include] if isinstance(include, str) else list(include)
        if 'reasoning.encrypted_content' not in include:
            include.append('reasoning.encrypted_content')
        responses_payload['include'] = include

    # Forward previous_response_id when the middleware has set it
    # (only used when ENABLE_RESPONSES_API_STATEFUL is enabled).
    previous_response_id = responses_payload.pop('previous_response_id', None)
    if previous_response_id:
        responses_payload['previous_response_id'] = previous_response_id

    if 'max_tokens' in responses_payload:
        responses_payload['max_output_tokens'] = responses_payload.pop('max_tokens')

    if 'max_completion_tokens' in responses_payload:
        responses_payload['max_output_tokens'] = responses_payload.pop('max_completion_tokens')

    # Remove Chat Completions-only parameters not supported by the Responses API
    for unsupported_key in (
        'stream_options',
        'logit_bias',
        'frequency_penalty',
        'presence_penalty',
        'stop',
    ):
        responses_payload.pop(unsupported_key, None)

    # Responses moved response_format to text.format, with json_schema's fields inlined.
    response_format = responses_payload.pop('response_format', None)
    if isinstance(response_format, dict):
        text_format = {'type': response_format.get('type')}
        if response_format.get('type') == 'json_schema':
            text_format.update(response_format.get('json_schema') or {})
        responses_payload['text'] = {**(responses_payload.get('text') or {}), 'format': text_format}

    # Convert Chat Completions tools format to Responses API format
    # Chat Completions: {"type": "function", "function": {"name": ..., "description": ..., "parameters": ...}}
    # Responses API:    {"type": "function", "name": ..., "description": ..., "parameters": ...}
    if 'tools' in responses_payload and isinstance(responses_payload['tools'], list):
        converted_tools = []
        for tool in responses_payload['tools']:
            if isinstance(tool, dict) and 'function' in tool:
                func = tool['function']
                converted_tool = {'type': tool.get('type', 'function')}
                if tool.get('cache_control'):
                    converted_tool['cache_control'] = tool['cache_control']
                if isinstance(func, dict):
                    converted_tool['name'] = func.get('name', '')
                    if 'description' in func:
                        converted_tool['description'] = func['description']
                    if 'parameters' in func:
                        converted_tool['parameters'] = func['parameters']
                    # Responses defaults strict to true, Chat Completions to false
                    converted_tool['strict'] = func.get('strict', False)
                converted_tools.append(converted_tool)
            else:
                # Already in correct format or unknown format, pass through
                converted_tools.append(tool)
        responses_payload['tools'] = converted_tools

    # Responses API expects a forced function choice as {"type": "function", "name": ...}
    tool_choice = responses_payload.get('tool_choice')
    if isinstance(tool_choice, dict) and isinstance(tool_choice.get('function'), dict):
        responses_payload['tool_choice'] = {'type': 'function', 'name': tool_choice['function'].get('name', '')}

    return responses_payload


def _responses_replay(output: list[dict]) -> list[dict]:
    # 对齐 stream_body_handler 保存的末段文本，不更改给前端的原始事件。
    for item in output:
        if item.get('type') not in ('message', 'function_call', 'reasoning'):
            return []
        if item['type'] == 'function_call' and (item.get('status') != 'completed' or not item.get('call_id')):
            return []
    if output and output[-1]['type'] == 'message' and (parts := output[-1].get('content')):
        if parts[-1].get('type') == 'output_text':
            last = {**parts[-1], 'text': parts[-1]['text'].strip()}
            output = [*output[:-1], {**output[-1], 'content': [*parts[:-1], last]}]
    messages = convert_output_to_messages(output, raw=True, pending_response=True)
    return convert_to_responses_payload({'messages': messages})['input']


def convert_responses_result(response: dict) -> dict:
    """
    Convert non-streaming Responses API result to Chat Completions format.

    Extracts text and function calls from output items so all downstream consumers
    (frontend tasks, get_content_from_response) work without modification.
    """
    output_items = response.get('output', [])

    content = ''
    refusal = ''
    reasoning_summary = ''
    tool_calls = []
    for item in output_items:
        if item.get('type') == 'message':
            for part in item.get('content', []):
                if part.get('type') == 'output_text':
                    content += part.get('text', '')
                elif part.get('type') == 'refusal':
                    refusal += part.get('refusal', '')
        elif item.get('type') == 'function_call':
            arguments = item.get('arguments', '{}')
            if not isinstance(arguments, str):
                arguments = JSONCodec.dumps(arguments)
            tool_calls.append(
                {
                    'id': item.get('call_id', ''),
                    'type': 'function',
                    'function': {
                        'name': item.get('name', ''),
                        'arguments': arguments,
                    },
                }
            )
        elif item.get('type') == 'reasoning':
            reasoning_summary += '\n'.join(
                part.get('text', '') for part in item.get('summary', []) or [] if isinstance(part, dict)
            )

    return {
        'id': response.get('id', ''),
        'object': 'chat.completion',
        'created': response.get('created_at') or int(time.time()),
        'model': response.get('model', ''),
        **({'error': response['error']} if response.get('error') else {}),
        'choices': [
            {
                'index': 0,
                'message': {
                    'role': 'assistant',
                    'content': content,
                    **({'reasoning_content': reasoning_summary} if reasoning_summary else {}),
                    **({'refusal': refusal} if refusal else {}),
                    **({'tool_calls': tool_calls} if tool_calls else {}),
                },
                'finish_reason': get_responses_finish_reason(response, bool(tool_calls)),
            }
        ],
        'usage': convert_responses_usage_to_chat_completions(response.get('usage')) or None,
        'output': output_items,
    }


@router.post('/chat/completions')
async def generate_chat_completion(
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    return await generate_chat_completion_with_lookup(request, form_data, user, Models.get_model_by_id)


async def _media_stream_start(stream):
    """只检查首个实质事件。暂存握手，避免补发时混入旧 response ID 或错误事件头。"""
    prefix = []
    async for line in stream:
        prefix.append(line)
        raw = line.strip()
        if not raw or raw.startswith((b':', b'event:', b'id:', b'retry:')):
            continue
        raw = raw.removeprefix(b'data:').strip()
        if raw == b'[DONE]':
            return prefix, {}
        try:
            event = JSONCodec.loads(raw)
        except (ValueError, UnicodeError):
            return prefix, None
        if not isinstance(event, dict):
            return prefix, None
        kind = event.get('type')
        response = event.get('response')
        if isinstance(response, dict) and response.get('output'):
            return prefix, None
        if choices := event.get('choices'):
            # Chat 有时先发只有 assistant 角色的空增量。
            if isinstance(choices, list) and all(
                isinstance(choice, dict) and not choice.get('finish_reason')
                and isinstance(delta := choice.get('delta'), dict)
                and not delta.get('content') and delta.keys() <= {'role', 'content'}
                for choice in choices
            ):
                continue
            return prefix, None
        if kind in ('response.created', 'response.in_progress', 'response.queued', 'ping'):
            continue
        if kind == 'response.failed' and isinstance(response, dict):
            return prefix, response.get('error') or {}
        if kind == 'error' or event.get('error'):
            return prefix, event.get('error') or event
        return prefix, None
    return prefix, {}


async def _media_stream(response, payload, protocol, scope, metadata, post, encode):
    async with aclosing(stream_wrapper(response)) as stream:
        prefix, error = await _media_stream_start(stream)
        rejected = []
        if isinstance(error, dict) and error:
            fallback, rejected = media_recovery.prepare(
                payload, protocol, scope, metadata, status='stream', error=error
            )
        if not rejected:
            for line in prefix:
                yield line
            async for line in stream:
                yield line
            return

    # 先释放拒收连接，再补发同一轮最终请求；补发流不递归进入本函数。
    try:
        retry = await post(encode(fallback))
        if 200 <= retry.status < 300 and 'text/event-stream' in retry.headers.get('Content-Type', ''):
            async with aclosing(stream_wrapper(retry)) as stream:
                start, failure = await _media_stream_start(stream)
                if failure is None:
                    metadata['_media_recovery']['pending'] = rejected
                    for line in start:
                        yield line
                    async for line in stream:
                        yield line
                    return
                log.warning('媒体补发未收到有效首事件 protocol=%s，保留原始错误', protocol)
        else:
            log.warning('媒体补发未返回有效流 protocol=%s status=%d，保留原始错误', protocol, retry.status)
            retry.release()
    except (aiohttp.ClientError, TimeoutError, ConnectionError, HTTPException) as exc:
        if metadata['_media_recovery'].get('pending'):
            raise
        log.warning('媒体降级流请求失败：%s', type(exc).__name__)
    for line in prefix:
        yield line
    yield b'\n'


async def _retry_rejected_media(response, payload, protocol, scope, metadata, post, encode):
    if response.status not in (400, 413, 415, 422):
        return response, None
    error = await response.text(errors='replace')
    if protocol == 'gemini' and (paths := gemini_transport.missing_part_data_paths(response.status, error)):
        if gemini_transport.remove_missing_part_data(payload, paths):
            response.release()
            try:
                return await post(encode(payload)), None
            except (aiohttp.ClientError, TimeoutError, ConnectionError) as exc:
                raise HTTPException(502, ERROR_MESSAGES.SERVER_CONNECTION_ERROR) from exc
        return response, None

    # 压缩等后台任务会浅拷贝聊天元数据，不能占用主回答的恢复机会。
    state = None if metadata.get('task') else metadata.get('_media_recovery')
    if state and state.get('pending'):
        return response, None
    fallback, rejected = media_recovery.prepare(payload, protocol, scope, metadata, status=response.status, error=error)
    if not rejected:
        return response, None

    # 仅重发最终 HTTP 请求，不重新执行过滤器或工具。失败时保留已读的原始响应。
    try:
        retry = await post(encode(fallback))
    except (aiohttp.ClientError, TimeoutError, ConnectionError, HTTPException) as exc:
        log.warning('媒体降级请求失败：%s', type(exc).__name__)
        return response, None
    if not 200 <= retry.status < 300:
        log.warning('媒体补发被拒 protocol=%s status=%d，保留原始错误', protocol, retry.status)
        retry.release()
        return response, None

    iterator = None
    if protocol == 'responses' and 'text/event-stream' in retry.headers.get('Content-Type', ''):
        # HTTP 200 也可能只携带 response.failed。首事件通过前保留首次错误，不再次进入媒体重试。
        stream = stream_wrapper(retry)
        try:
            prefix, failure = await _media_stream_start(stream)
        except (aiohttp.ClientError, TimeoutError, ConnectionError, HTTPException) as exc:
            log.warning('媒体补发读取首事件失败：%s', type(exc).__name__)
            return response, None
        if failure is not None:
            await stream.aclose()
            log.warning('媒体补发未收到有效首事件 protocol=%s，保留原始错误', protocol)
            return response, None

        async def replay_stream():
            async with aclosing(stream):
                for line in prefix:
                    yield line
                async for line in stream:
                    yield line

        iterator = replay_stream()

    response.release()
    if state is not None:
        state['pending'] = rejected
    return retry, iterator


async def generate_chat_completion_with_lookup(request, form_data, user, get_model_info):
    if not await Config.get('openai.enable'):
        raise HTTPException(status_code=503, detail='OpenAI API is disabled')

    # Let DB helpers own short-lived sessions so remote calls and streams do not hold pool connections.

    # bypass_filter and bypass_system_prompt are read from request.state to prevent
    # external clients from setting them via query parameter. Only internal
    # server-side callers (e.g. utils/chat.py) should set
    # request.state.bypass_filter / request.state.bypass_system_prompt = True.
    bypass_filter = getattr(request.state, 'bypass_filter', False)
    if BYPASS_MODEL_ACCESS_CONTROL:
        bypass_filter = True
    bypass_system_prompt = getattr(request.state, 'bypass_system_prompt', False)

    idx = 0

    payload = {**form_data}
    metadata = payload.pop('metadata', None)

    model_id = form_data.get('model')
    # Keep the model the client asked for when reached from /api/chat/completions.
    if not hasattr(request.state, 'model_id'):
        request.state.model_id = model_id
    set_audit_model(request.state.model_id)
    model_info = await get_model_info(model_id)
    # The user's own connection, reached through their Tether. Only they can resolve it.
    tether_model = None if model_info else await get_tether_model(request, user, model_id)

    # Check model info and override the payload
    if model_info:
        if model_info.base_model_id:
            base_model_id = (
                request.base_model_id if hasattr(request, 'base_model_id') else model_info.base_model_id
            )  # Use request's base_model_id if available
            payload['model'] = base_model_id
            model_id = base_model_id

        params = model_info.params.model_dump()

        if params:
            system = params.pop('system', None)

            payload = apply_model_params_to_body_openai(params, payload)
            if not bypass_system_prompt:
                payload = await apply_system_prompt_to_body(system, payload, metadata, user)

        await check_model_access(user, model_info, bypass_filter)
    elif tether_model is None:
        await check_model_access(user, None, bypass_filter)

    media_inference = getattr(request.state, 'media_inference', False)
    if media_inference:
        payload['stream'] = False
        if 'reasoning_effort' in form_data:
            omit_reasoning_params(payload, force=True)
            payload['reasoning_effort'] = form_data['reasoning_effort']

    # `relay` is closed with the response; the shared pool session never is.
    session = relay = None
    if tether_model is not None:
        # Tether adds the key; the URL and key never reach this server.
        model, url, key, api_config = tether_model, tether_model['base_url'], '', {}
        session = relay = RelayClient(user.id, tether_model['service'])
    else:
        # Check if model is already in app state cache to avoid expensive get_all_models() call
        models = request.app.state.OPENAI_MODELS
        if not models or model_id not in models:
            await get_all_models(request, user=user)
            models = request.app.state.OPENAI_MODELS
        model = models.get(model_id)

        if model:
            idx = model['urlIdx']
        else:
            raise HTTPException(
                status_code=404,
                detail=ERROR_MESSAGES.MODEL_NOT_FOUND(),
            )

        url, key, api_config = await get_openai_connection(idx)

    prefix_id = api_config.get('prefix_id', None)
    payload['model'] = strip_provider_model_prefix(payload['model'], prefix_id)

    # Add user info to the payload if the model is a pipeline
    if 'pipeline' in model and model.get('pipeline'):
        payload['user'] = {
            'name': user.name,
            'id': user.id,
            'email': user.email,
            'role': user.role,
        }

    # Check if model is a reasoning model that needs special handling
    is_gemini = api_config.get('api_type') == 'gemini'
    if is_gemini:
        gemini_limit = media_limits(model_info.meta.model_dump() if model_info else None)['gemini']
    if not is_gemini and not uses_anthropic_messages(url, api_config) and is_openai_new_model(payload['model']):
        payload = openai_reasoning_model_handler(payload)
    elif 'api.openai.com' not in url:
        # Remove "max_completion_tokens" from the payload for backward compatibility
        if 'max_completion_tokens' in payload:
            payload['max_tokens'] = payload['max_completion_tokens']
            del payload['max_completion_tokens']

    if 'max_tokens' in payload and 'max_completion_tokens' in payload:
        del payload['max_tokens']

    # Convert the modified body back to JSON
    if 'logit_bias' in payload and payload['logit_bias']:
        logit_bias = convert_logit_bias_input_to_json(payload['logit_bias'])

        if logit_bias:
            payload['logit_bias'] = JSONCodec.loads(logit_bias)

    headers, cookies = await get_headers_and_cookies(request, url, key, api_config, metadata, user=user)

    is_responses = api_config.get('api_type') == 'responses'
    is_messages = uses_anthropic_messages(url, api_config)
    if (is_messages or is_gemini) and (api_config.get('azure') or api_config.get('provider') == 'azure'):
        raise HTTPException(status_code=400, detail='This native protocol is not supported on Azure OpenAI connections')

    excluded_formats = set()
    if not is_responses:
        excluded_formats.add('open-webui-responses-v1')
    if not is_gemini:
        excluded_formats.add('open-webui-gemini-v1')
    if 'messages' in payload:
        payload['messages'] = [dict(message) for message in payload.get('messages', [])]
        for message in payload['messages']:
            fields_to_clean = [message]
            if isinstance(message.get('provider_specific_fields'), dict):
                message['provider_specific_fields'] = dict(message['provider_specific_fields'])
                fields_to_clean.append(message['provider_specific_fields'])
            for fields in fields_to_clean:
                details = fields.get('reasoning_details')
                items = details if isinstance(details, list) else [details]
                if any(isinstance(item, dict) and item.get('format') in excluded_formats for item in items):
                    remaining = [
                        item for item in items
                        if not isinstance(item, dict) or item.get('format') not in excluded_formats
                    ]
                    if remaining:
                        fields['reasoning_details'] = remaining
                    else:
                        fields.pop('reasoning_details', None)

    # Explicit continuation keeps llama.cpp from echoing the prefill in streamed replies.
    if (
        api_config.get('provider') == 'llama.cpp'
        # These flags apply to Chat Completions, not the Responses API.
        and not is_responses
        and not is_messages
        and not is_gemini
        # The frontend sends this ID when the user clicks Continue.
        and (metadata or {}).get('assistant_message_id')
        # Tool follow-ups retain the metadata but must start a new assistant turn.
        and payload.get('messages')
        and payload['messages'][-1].get('role') == 'assistant'
    ):
        payload['continue_final_message'] = True
        payload['add_generation_prompt'] = False

    omit_reasoning = omit_reasoning_params(payload)
    if isinstance(payload.get('tools'), list):
        payload['tools'] = sort_function_tool_definitions(payload['tools'])

    # Socket ID 会随重连变化；同一聊天的首轮、工具续聊及重试共用稳定的匿名标识。
    if (
        is_responses
        and not media_inference
        and metadata
        and metadata.get('chat_id')
        and not metadata.get('task')
        and 'prompt_cache_key' not in payload
        and not any(name.lower().replace('-', '_') in {'session_id', 'conversation_id'} for name in headers)
    ):
        session_id = str(uuid5(NAMESPACE_URL, f"open-webui:{user.id}:{metadata['chat_id']}"))
        payload['prompt_cache_key'] = session_id
        headers['session_id'] = session_id

    requested_model = payload.get('model')
    is_streaming_request = bool(payload.get('stream', False))
    is_azure = api_config.get('azure') or api_config.get('provider') == 'azure'
    if is_azure or urlparse(url).hostname == 'api.openai.com':
        strip_cache_control(payload)
    if is_azure:
        # Only set api-key header if not using Azure Entra ID authentication
        auth_type = api_config.get('auth_type', 'bearer')
        if auth_type not in ('azure_ad', 'microsoft_entra_id'):
            headers['api-key'] = key

        # Azure v1 format: base URL already ends with /openai/v1,
        # model stays in the payload, no deployment URL rewriting.
        is_azure_v1 = bool(re.search(r'/openai/v1(?:/|$)', url))

        if is_azure_v1:
            if is_responses:
                payload = convert_to_responses_payload(payload, omit_reasoning=omit_reasoning)
                request_url = f'{url.rstrip("/")}/responses'
            else:
                request_url = f'{url.rstrip("/")}/chat/completions'
        else:
            api_version = api_config.get('api_version', '2023-03-15-preview')
            request_url, azure_payload = convert_to_azure_payload(url, dict(payload), api_version)
            headers['api-version'] = api_version

            if is_responses:
                payload = convert_to_responses_payload(payload, omit_reasoning=omit_reasoning)
                payload.pop('model', None)
                request_url = f'{request_url}/responses?api-version={api_version}'
            else:
                payload = azure_payload
                request_url = f'{request_url}/chat/completions?api-version={api_version}'
    else:
        if is_messages or is_gemini:
            context_tools = dict((metadata or {}).get('context_tools', {}))
            context_tools.update(
                (item['call_id'], item.get('name', ''))
                for item in (metadata or {}).get('initial_output', [])
                if item.get('type') == 'function_call' and item.get('hidden') and item.get('call_id')
                and not item.get('tool_id')
            )
        if is_messages:
            try:
                payload = convert_chat_completions_to_anthropic(payload, context_tools=context_tools)
            except (ValueError, KeyError, TypeError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            headers = prepare_anthropic_headers(headers, url, key, api_config)
            request_url = f'{url.rstrip("/")}/messages'
        elif is_gemini:
            model_name = requested_model.removeprefix('models/')
            method = 'streamGenerateContent?alt=sse' if is_streaming_request else 'generateContent'
            request_url = f'{gemini_transport.models_url(url)}/{quote(model_name, safe="")}:{method}'
            headers = gemini_transport.gemini_headers(headers, url, key, api_config)
            try:
                payload = convert_chat_completions_to_gemini(
                    payload, omit_reasoning=omit_reasoning, context_tools=context_tools,
                )
            except (ValueError, KeyError, TypeError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        elif is_responses:
            payload = convert_to_responses_payload(payload, omit_reasoning=omit_reasoning)
            request_url = f'{url}/responses'
        else:
            request_url = f'{url}/chat/completions'
    # For Chat Completions, strip image parts from multimodal tool messages
    # (Chat Completions doesn't support images in tool content).
    if not is_responses and not is_messages and 'messages' in payload:
        for message in payload['messages']:
            # Responses reasoning items mean nothing to a Chat Completions provider.
            message.pop('reasoning_items', None)
            # Messages 的工具块标记不能作为 Chat 的工具调用或消息顶层字段发送。
            if message.get('role') == 'tool':
                message.pop('cache_control', None)
            calls = message.get('tool_calls') or []
            if any('cache_control' in call for call in calls):
                message['tool_calls'] = [
                    {key: value for key, value in call.items() if key != 'cache_control'} for call in calls
                ]
            if message.get('role') == 'user' and isinstance(message.get('content'), list):
                message['content'] = [openai_media_part(part) for part in message['content']]
            if message.get('role') == 'tool' and isinstance(message.get('content'), list):
                # 带缓存标记的结果不能把断点后的文本合并到断点前。
                parts = message['content']
                blocks = []
                for part in parts:
                    if part.get('type') in ('input_text', 'text') and part.get('text'):
                        blocks.append({'type': 'text', 'text': part['text']})
                    if blocks and part.get('cache_control'):
                        blocks[-1]['cache_control'] = part['cache_control']
                message['content'] = (
                    blocks if any('cache_control' in b for b in blocks) else ''.join(b['text'] for b in blocks)
                )

    if not is_streaming_request:
        payload.pop('stream_options', None)

    protocol = 'gemini' if is_gemini else 'messages' if is_messages else 'responses' if is_responses else 'chat'
    scope = (user.id, idx, url.rstrip('/'), prefix_id, protocol, form_data['model'], requested_model)
    if not media_inference:
        payload, _ = media_recovery.prepare(payload, protocol, scope, metadata or {})

    transport = None
    mode = api_config.get('responses_transport')
    if (
        is_responses and mode in ('auto', 'websocket') and is_streaming_request
        and not media_inference and metadata and metadata.get('chat_id') and not metadata.get('task')
        and not payload.get('previous_response_id') and not payload.get('conversation')
    ):
        transport = ResponsesTransport(
            mode, scope, metadata['chat_id'], request_url, headers, cookies, _responses_replay,
            idle_minutes=api_config.get('responses_ws_idle_minutes'),
        )

    def encode(data):
        if transport:
            return data
        return gemini_transport.encode_request(data, gemini_limit) if is_gemini else JSONCodec.dumps(data)

    body = encode(payload)

    r = None
    streaming = False
    response = None

    try:
        session = session or await get_session()

        async def post_http(data):
            return await session.request(
                method='POST', url=request_url, data=data, headers=headers, cookies=cookies,
                ssl=AIOHTTP_CLIENT_SESSION_SSL, timeout=get_client_timeout(stream=is_streaming_request),
            )

        async def post(data):
            return await transport.open(data, post_http) if transport else await post_http(data)

        r = await post(body)
        retry_stream = None
        # 增强请求必须收到原件，不能把拒收后仅凭文件名生成的文字当成理解结果。
        if not media_inference:
            r, retry_stream = await _retry_rejected_media(r, payload, protocol, scope, metadata or {}, post, encode)

        retry_headers = {k: v for k, v in r.headers.items() if k.lower() in ('retry-after', 'retry-after-ms')}
        # Check if response is SSE
        if 'text/event-stream' in r.headers.get('Content-Type', ''):
            # If the provider returned an error status with SSE content-type,
            # read the body and return a proper error response instead of
            # streaming the error back (which hides the error from logs).
            if r.status >= 400:
                error_body = await r.text()
                log.error(
                    'Provider returned HTTP %d with SSE content-type: %s',
                    r.status,
                    error_body[:1000],
                )
                try:
                    error_json = JSONCodec.loads(error_body)
                    await publish_model_provider_request_failed(
                        request,
                        actor=user,
                        provider='openai-compatible',
                        base_url=url,
                        api_key=key,
                        status=r.status,
                        requested_model=requested_model,
                        upstream_error=error_json,
                    )
                    return JSONResponse(status_code=r.status, content=error_json, headers=retry_headers)
                except JSONCodec.JSONDecodeError:
                    await publish_model_provider_request_failed(
                        request,
                        actor=user,
                        provider='openai-compatible',
                        base_url=url,
                        api_key=key,
                        status=r.status,
                        requested_model=requested_model,
                        upstream_error=error_body,
                    )
                    return JSONResponse(
                        status_code=r.status,
                        content={'error': {'message': error_body, 'code': r.status}},
                        headers=retry_headers,
                    )

            if retry_stream is not None:
                iterator = retry_stream
            elif is_gemini:
                iterator = _native_stream_wrapper(r, convert_gemini_stream_to_chat_completions, requested_model)
            elif is_messages:
                iterator = _native_stream_wrapper(r, convert_anthropic_stream_to_chat_completions)
            elif (
                not media_inference and relay is None and metadata and not metadata.get('task')
                and (state := metadata.get('_media_recovery')) and not state.get('pending')
                and media_recovery.has_media(payload, protocol)
            ):
                iterator = _media_stream(r, payload, protocol, scope, metadata, post, encode)
            else:
                iterator = stream_wrapper(r, relay)
            streaming = True
            result = StreamingResponse(
                iterator,
                status_code=r.status,
                headers=_clean_proxy_headers(r.headers),
            )
            if transport:
                result.responses_transport = transport
                result.background = BackgroundTask(cleanup_response, r)
            return result
        else:
            try:
                response = await r.json(loads=JSONCodec.loads)
            except Exception as e:
                log.error(e)
                response = await r.text()

            if r.status >= 400:
                await publish_model_provider_request_failed(
                    request,
                    actor=user,
                    provider='openai-compatible',
                    base_url=url,
                    api_key=key,
                    status=r.status,
                    requested_model=requested_model,
                    upstream_error=response,
                )
                if isinstance(response, (dict, list)):
                    return JSONResponse(status_code=r.status, content=response, headers=retry_headers)
                else:
                    return PlainTextResponse(status_code=r.status, content=response, headers=retry_headers)

            # Convert Responses API result to simple format
            if is_responses and isinstance(response, dict):
                if media_inference and (response.get('error') or response.get('status') in ('failed', 'cancelled', 'incomplete')):
                    raise HTTPException(status_code=502, detail='音视频增强模型未完成理解。')
                response = convert_responses_result(response)
            elif is_messages and isinstance(response, dict):
                response = convert_anthropic_to_chat_completion(response)
            elif is_gemini:
                if not isinstance(response, dict):
                    raise HTTPException(status_code=502, detail='Gemini 上游返回了无效响应')
                response = convert_gemini_to_chat_completion(response, requested_model)
                # 有些中转连流式请求也用 HTTP 200 + JSON 返回错误。交给聊天轮次的共享预算处理。
                if (
                    metadata and metadata.get('message_id') and not metadata.get('task')
                    and not getattr(request.state, 'direct', False)
                    and (retry_status := gemini_transport.retryable_error_status(response.get('error')))
                ):
                    return JSONResponse(status_code=retry_status, content=response, headers=retry_headers)

            return response
    except HTTPException:
        raise
    except Exception as e:
        log.exception(e)
        error_status = r.status if r is not None else 500
        if (is_messages or is_gemini) and error_status < 400:
            error_status = 502

        raise HTTPException(
            status_code=error_status,
            detail=ERROR_MESSAGES.SERVER_CONNECTION_ERROR,
        )
    finally:
        if not streaming:
            await cleanup_response(r, relay)


async def embeddings(request: Request, form_data: dict, user):
    """
    Calls the embeddings endpoint for OpenAI-compatible providers.

    Args:
        request (Request): The FastAPI request context.
        form_data (dict): OpenAI-compatible embeddings payload.
        user (UserModel): The authenticated user.

    Returns:
        dict: OpenAI-compatible embeddings response.
    """
    # Find correct backend url/key based on model
    model_id = form_data.get('model')
    # Check if model is already in app state cache to avoid expensive get_all_models() call
    models = request.app.state.OPENAI_MODELS
    if not models or model_id not in models:
        await get_all_models(request, user=user)
        models = request.app.state.OPENAI_MODELS
    if model_id not in models:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.MODEL_NOT_FOUND(model_id))
    idx = models[model_id]['urlIdx']

    url, key, api_config = await get_openai_connection(idx)

    form_data['model'] = strip_provider_model_prefix(form_data['model'], api_config.get('prefix_id'))
    # Prepare payload/body
    body = JSONCodec.dumps(form_data)

    r = None
    streaming = False

    headers, cookies = await get_headers_and_cookies(request, url, key, api_config, user=user)

    if api_config.get('azure') or api_config.get('provider') == 'azure':
        # Only set api-key header if not using Azure Entra ID authentication
        auth_type = api_config.get('auth_type', 'bearer')
        if auth_type not in ('azure_ad', 'microsoft_entra_id'):
            headers['api-key'] = key

        # Azure v1 format: base URL already ends with /openai/v1,
        # model stays in the payload, no deployment URL rewriting.
        is_azure_v1 = bool(re.search(r'/openai/v1(?:/|$)', url))

        if is_azure_v1:
            embeddings_url = f'{url.rstrip("/")}/embeddings'
        else:
            api_version = api_config.get('api_version', '2023-03-15-preview')
            model = _sanitize_model_for_url(form_data.get('model', ''))
            embeddings_url = f'{url}/openai/deployments/{model}/embeddings?api-version={api_version}'
            headers['api-version'] = api_version
    else:
        embeddings_url = f'{url}/embeddings'
    requested_model = form_data.get('model')

    try:
        session = await get_session()
        r = await session.request(
            method='POST',
            url=embeddings_url,
            data=body,
            headers=headers,
            cookies=cookies,
            timeout=get_client_timeout(),
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
        )

        if 'text/event-stream' in r.headers.get('Content-Type', ''):
            streaming = True
            return StreamingResponse(
                stream_wrapper(r, passthrough=True),
                status_code=r.status,
                headers=_clean_proxy_headers(r.headers),
            )
        else:
            try:
                response_data = await r.json(loads=JSONCodec.loads)
            except Exception:
                response_data = await r.text()

            if r.status >= 400:
                retry_headers = {k: v for k, v in r.headers.items() if k.lower() in ('retry-after', 'retry-after-ms')}
                await publish_model_provider_request_failed(
                    request,
                    actor=user,
                    provider='openai-compatible',
                    base_url=url,
                    api_key=key,
                    status=r.status,
                    requested_model=requested_model,
                    upstream_error=response_data,
                )
                if isinstance(response_data, (dict, list)):
                    return JSONResponse(status_code=r.status, content=response_data, headers=retry_headers)
                else:
                    return PlainTextResponse(status_code=r.status, content=response_data, headers=retry_headers)

            return response_data
    except Exception as e:
        log.exception(e)
        raise HTTPException(
            status_code=r.status if r else 500,
            detail=ERROR_MESSAGES.SERVER_CONNECTION_ERROR,
        )
    finally:
        if not streaming:
            await cleanup_response(r)


class ResponsesForm(BaseModel):
    model_config = ConfigDict(extra='allow')

    model: str
    input: list | str | None = None
    instructions: str | None = None
    stream: bool | None = None
    temperature: float | None = None
    max_output_tokens: int | None = None
    top_p: float | None = None
    tools: list | None = None
    tool_choice: str | dict | None = None
    text: dict | None = None
    truncation: str | None = None
    metadata: dict | None = None
    store: bool | None = None
    reasoning: dict | None = None
    previous_response_id: str | None = None


@router.post('/responses')
async def responses(
    request: Request,
    form_data: ResponsesForm,
    user=Depends(get_verified_user),
):
    """
    Forward requests to the OpenAI Responses API endpoint.
    Routes to the correct upstream backend based on the model field.
    """
    payload = form_data.model_dump(exclude_none=True)
    is_streaming_request = bool(payload.get('stream', False))

    model_id = form_data.model
    set_audit_model(model_id)

    # Enforce per-model access control
    await check_model_access(user, await get_model_info(request, model_id), BYPASS_MODEL_ACCESS_CONTROL)

    models = request.app.state.OPENAI_MODELS
    if not models or model_id not in models:
        await get_all_models(request, user=user)
        models = request.app.state.OPENAI_MODELS
    if model_id not in models:
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.MODEL_NOT_FOUND(model_id))
    idx = models[model_id]['urlIdx']

    url, key, api_config = await get_openai_connection(idx)

    payload['model'] = strip_provider_model_prefix(payload['model'], api_config.get('prefix_id'))
    body = JSONCodec.dumps(payload)

    r = None
    streaming = False

    try:
        headers, cookies = await get_headers_and_cookies(request, url, key, api_config, user=user)

        if api_config.get('azure') or api_config.get('provider') == 'azure':
            auth_type = api_config.get('auth_type', 'bearer')
            if auth_type not in ('azure_ad', 'microsoft_entra_id'):
                headers['api-key'] = key

            is_azure_v1 = bool(re.search(r'/openai/v1(?:/|$)', url))

            if is_azure_v1:
                request_url = f'{url.rstrip("/")}/responses'
            else:
                api_version = api_config.get('api_version', '2023-03-15-preview')
                headers['api-version'] = api_version
                model = _sanitize_model_for_url(payload.get('model', ''))
                request_url = f'{url}/openai/deployments/{model}/responses?api-version={api_version}'
        else:
            request_url = f'{url}/responses'

        session = await get_session()
        r = await session.request(
            method='POST',
            url=request_url,
            data=body,
            headers=headers,
            cookies=cookies,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
            timeout=get_client_timeout(stream=is_streaming_request),
        )

        # Check if response is SSE
        if 'text/event-stream' in r.headers.get('Content-Type', ''):
            streaming = True
            return StreamingResponse(
                stream_wrapper(r, passthrough=True),
                status_code=r.status,
                headers=_clean_proxy_headers(r.headers),
            )
        else:
            try:
                response_data = await r.json(loads=JSONCodec.loads)
            except Exception:
                response_data = await r.text()

            if r.status >= 400:
                retry_headers = {k: v for k, v in r.headers.items() if k.lower() in ('retry-after', 'retry-after-ms')}
                await publish_model_provider_request_failed(
                    request,
                    actor=user,
                    provider='openai-compatible',
                    base_url=url,
                    api_key=key,
                    status=r.status,
                    requested_model=payload.get('model'),
                    upstream_error=response_data,
                )
                if isinstance(response_data, (dict, list)):
                    return JSONResponse(status_code=r.status, content=response_data, headers=retry_headers)
                else:
                    return PlainTextResponse(status_code=r.status, content=response_data, headers=retry_headers)

            return response_data

    except HTTPException:
        raise
    except Exception as e:
        log.exception(e)
        raise HTTPException(
            status_code=r.status if r else 500,
            detail=ERROR_MESSAGES.SERVER_CONNECTION_ERROR,
        )
    finally:
        if not streaming:
            await cleanup_response(r)


@router.api_route('/{path:path}', methods=['GET', 'POST', 'PUT', 'DELETE'])
async def proxy(path: str, request: Request, user=Depends(get_verified_user)):
    """
    Deprecated: proxy all requests to OpenAI API.
    Disabled by default. Set ENABLE_OPENAI_API_PASSTHROUGH=True to enable.
    """

    if path.strip('/').lower().split('/', 1)[0] == 'audio':
        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.NOT_FOUND)

    if not ENABLE_OPENAI_API_PASSTHROUGH:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='Direct API passthrough is disabled. Set ENABLE_OPENAI_API_PASSTHROUGH=True to enable.',
        )

    body = await request.body()

    # Parse JSON body to resolve model-based routing
    payload = None
    if body:
        try:
            payload = JSONCodec.loads(body)
        except (JSONCodec.JSONDecodeError, ValueError):
            payload = None
    is_streaming_request = bool(payload.get('stream', False)) if isinstance(payload, dict) else False

    idx = 0
    model_id = payload.get('model') if isinstance(payload, dict) else None
    set_audit_model(model_id)
    if model_id:
        models = request.app.state.OPENAI_MODELS
        if not models or model_id not in models:
            await get_all_models(request, user=user)
            models = request.app.state.OPENAI_MODELS
        if model_id in models:
            idx = models[model_id]['urlIdx']

    url, key, api_config = await get_openai_connection(idx)
    base_url = url

    r = None
    streaming = False

    try:
        headers, cookies = await get_headers_and_cookies(request, url, key, api_config, user=user)

        if api_config.get('azure') or api_config.get('provider') == 'azure':
            # Only set api-key header if not using Azure Entra ID authentication
            auth_type = api_config.get('auth_type', 'bearer')
            if auth_type not in ('azure_ad', 'microsoft_entra_id'):
                headers['api-key'] = key

            is_azure_v1 = bool(re.search(r'/openai/v1(?:/|$)', url))

            if is_azure_v1:
                qs = request.url.query
                request_url = f'{url.rstrip("/")}/{path}' + (f'?{qs}' if qs else '')
            else:
                api_version = api_config.get('api_version', '2023-03-15-preview')
                headers['api-version'] = api_version

                payload = JSONCodec.loads(body)
                url, payload = convert_to_azure_payload(url, payload, api_version)
                body = JSONCodec.dumps(payload).encode()

                request_url = f'{url}/{path}?api-version={api_version}'
        else:
            request_url = f'{url}/{path}'

        session = await get_session()
        r = await session.request(
            method=request.method,
            url=request_url,
            data=body,
            headers=headers,
            cookies=cookies,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
            timeout=get_client_timeout(stream=is_streaming_request),
        )

        # Check if response is SSE
        if 'text/event-stream' in r.headers.get('Content-Type', ''):
            streaming = True
            return StreamingResponse(
                stream_wrapper(r, passthrough=True),
                status_code=r.status,
                headers=_clean_proxy_headers(r.headers),
            )
        else:
            try:
                response_data = await r.json(loads=JSONCodec.loads)
            except Exception:
                response_data = await r.text()

            if r.status >= 400:
                retry_headers = {k: v for k, v in r.headers.items() if k.lower() in ('retry-after', 'retry-after-ms')}
                await publish_model_provider_request_failed(
                    request,
                    actor=user,
                    provider='openai-compatible',
                    base_url=base_url,
                    api_key=key,
                    status=r.status,
                    requested_model=model_id,
                    upstream_error=response_data,
                )
                if isinstance(response_data, (dict, list)):
                    return JSONResponse(status_code=r.status, content=response_data, headers=retry_headers)
                else:
                    return PlainTextResponse(status_code=r.status, content=response_data, headers=retry_headers)

            return response_data

    except HTTPException:
        raise
    except Exception as e:
        log.exception(e)
        # LICENSE covers this Open WebUI error identifier.
        # Do not alter, remove, obscure, or replace it except as LICENSE permits:
        # https://docs.openwebui.com/license.
        raise HTTPException(
            status_code=r.status if r else 500,
            detail='Open WebUI: Server Connection Error',
        )
    finally:
        if not streaming:
            await cleanup_response(r)
