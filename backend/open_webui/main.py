from __future__ import annotations

import asyncio
import copy
import ctypes
import logging
import mimetypes
import os
import platform
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4
from xml.sax.saxutils import escape, quoteattr

import aiohttp
import anyio.to_thread
from cryptography.fernet import InvalidToken
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    applications,
    status,
)
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictInt
from open_webui.utils.task_inputs import close_task_input, get_task_input_status, open_task_input, queue_task_input
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers, URL
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import Response, StreamingResponse
from starlette_compress import CompressMiddleware
from starsessions import (
    SessionAutoloadMiddleware,
)
from starsessions import (
    SessionMiddleware as StarSessionsMiddleware,
)
from starsessions.stores.redis import RedisStore

from open_webui.utils.machines import normalize_machine_id
from open_webui.config import (
    BROWSER_SESSION_IDLE_SECONDS,
    embedding_unavailable,
    BYPASS_ADMIN_ACCESS_CONTROL,
    CACHE_DIR,
    CORS_ALLOW_ORIGIN,
    DEFAULT_LOCALE,
    ENABLE_ADMIN_ANALYTICS,
    # Admin
    ENABLE_ADMIN_CHAT_ACCESS,
    ENABLE_ADMIN_EXPORT,
    ENABLE_ONEDRIVE_BUSINESS,
    ENABLE_ONEDRIVE_PERSONAL,
    # OpenAI
    ENV,
    FRONTEND_BUILD_DIR,
    GOOGLE_DRIVE_API_KEY,
    GOOGLE_DRIVE_CLIENT_ID,
    IFRAME_CSP,
    MALLOC_RELEASE_THRESHOLD,
    MALLOC_TRIM_INTERVAL,
    OAUTH_PROVIDERS,
    ONEDRIVE_CLIENT_ID_BUSINESS,
    ONEDRIVE_CLIENT_ID_PERSONAL,
    ONEDRIVE_SHAREPOINT_TENANT_ID,
    ONEDRIVE_SHAREPOINT_URL,
    SAML_IDP_METADATA_URL,
    STATIC_DIR,
    THREAD_POOL_SIZE,
    THREAD_POOL_THREAD_NAME_PREFIX,
    WEBUI_AUTH,
    WEBUI_NAME,
    async_reset_config,
    import_legacy_config_json,
    seed_registered_defaults,
)
from open_webui.constants import ERROR_MESSAGES, TASKS
from open_webui.env import (
    AIOHTTP_CLIENT_SESSION_SSL,
    AUDIT_EXCLUDED_PATHS,
    AUDIT_INCLUDED_PATHS,
    AUDIT_LOG_LEVEL,
    BYPASS_MODEL_ACCESS_CONTROL,
    CHANGELOG,
    DEPLOYMENT_ID,
    ENABLE_AUDIT_ANONYMOUS_REQUESTS,
    ENABLE_AUDIT_GET_REQUESTS,
    ENABLE_BEARER_SESSIONS,
    ENABLE_COMPRESSION_MIDDLEWARE,
    ENABLE_CUSTOM_MODEL_FALLBACK,
    ENABLE_EASTER_EGGS,
    ENABLE_FUNCTIONS,
    # OAuth Back-Channel Logout
    ENABLE_OAUTH_BACKCHANNEL_LOGOUT,
    ENABLE_OTEL,
    ENABLE_PLUGINS,
    ENABLE_PUBLIC_ACTIVE_USERS_COUNT,
    ENABLE_PYODIDE_FILE_PERSISTENCE,
    # SCIM
    ENABLE_SCIM,
    ENABLE_SIGNUP_PASSWORD_CONFIRMATION,
    ENABLE_STAR_SESSIONS_MIDDLEWARE,
    ENABLE_TOOL_SERVERS,
    ENABLE_TOOLS,
    ENABLE_VERSION_UPDATE_CHECK,
    ENABLE_WEBSOCKET_SUPPORT,
    EXTERNAL_PWA_MANIFEST_URL,
    GLOBAL_LOG_LEVEL,
    INSTANCE_ID,
    LICENSE_KEY,
    LOG_FORMAT,
    MAX_BODY_LOG_SIZE,
    OFFLINE_MODE,
    # Redis
    REDIS_KEY_PREFIX,
    REDIS_TASK_TTL,
    REDIS_URL,
    RESET_CONFIG_ON_START,
    SAFE_MODE,
    SCIM_TOKEN,
    USE_SLIM,
    VERSION,
    WEBSOCKET_HEARTBEAT_INTERVAL,
    WEBSOCKET_MANAGER,
    # Admin Account Runtime Creation
    WEBUI_ADMIN_EMAIL,
    WEBUI_ADMIN_NAME,
    WEBUI_ADMIN_PASSWORD,
    WEBUI_AUTH_TRUSTED_EMAIL_HEADER,
    WEBUI_BUILD_HASH,
    WEBUI_SECRET_KEY,
    WEBUI_SESSION_COOKIE_SAME_SITE,
    WEBUI_SESSION_COOKIE_SECURE,
)
from open_webui.events import (
    EVENTS,
    delete_event_webhook,
    get_event_webhooks,
    migrate_legacy_webhook_config,
    publish_event,
    upsert_event_webhook,
)
from open_webui.events import (
    get_event_catalog as get_event_catalog_items,
)
from open_webui.internal.db import engine, get_async_session
from open_webui.models.access_grants import AccessGrants
from open_webui.models.channels import Channels
from open_webui.models.chats import ChatForm, Chats
from open_webui.models.config import Config
from open_webui.models.functions import Functions
from open_webui.models.messages import Messages
from open_webui.models.models import Models, normalize_model_tags
from open_webui.models.groups import Groups, resolve_group_default_models
from open_webui.models.users import Users
from open_webui.routers import (
    activity,
    apps,
    analytics,
    artifacts,
    browse,
    auths,
    automations,
    calendar,
    canvases,
    channels,
    chats,
    comments,
    configs,
    evaluations,
    files,
    folders,
    functions,
    groups,
    images,
    knowledge,
    machines,
    memories,
    mfa,
    models,
    notes,
    notifications,
    ollama,
    openai,
    pins,
    pipelines,
    prompts,
    retrieval,
    scim,
    search,
    skills,
    system_model,
    tasks,
    teams,
    tools,
    users,
    utils,
    videos,
)
from open_webui.routers.retrieval import (
    get_app_embedding_function,
    load_embedding_model,
    load_reranking_model,
)
from open_webui.socket.main import (
    MODELS,
    OLLAMA_MODELS,
    OPENAI_MODELS,
    get_event_emitter,
    get_models_in_use,
    get_user_id_from_session_pool,
    periodic_session_pool_cleanup,
    periodic_socket_authentication,
    periodic_usage_pool_cleanup,
    sio,
)
from open_webui.socket.main import (
    app as socket_app,
)
from open_webui.runs import (
    cleanup_run,
    create_run,
    get_response_streams_by_chat_id,
    has_active_runs,
    list_run_ids_by_item_id,
    list_runs,
    redis_run_command_listener,
    redis_run_heartbeat,
    stop_item_runs,
    stop_run,
)
from open_webui.utils import logger
from open_webui.utils.access_control import get_model_info, has_permission
from open_webui.utils.access_control.folders import has_folder_write_access
from open_webui.utils.actions import chat_action as chat_action_handler
from open_webui.utils.asgi_middleware import AppHTTPMiddleware, BrowserCORSMiddleware
from open_webui.utils.browse import BINDING_ID, BrowseManager, require_login_claims
from open_webui.utils.audit import AuditLevel, AuditLoggingMiddleware, set_audit_model
from open_webui.utils.auth import (
    create_admin_user,
    decode_token,
    get_admin_user,
    get_http_authorization_cred,
    get_license_data,
    get_verified_user,
    get_token_user,
)
from open_webui.utils.chat import (
    register_temporary_chat_session,
    chat_completed as chat_completed_handler,
    get_temporary_chat,
)
from open_webui.utils.chat import (
    generate_chat_completion as chat_completion_handler,
)
from open_webui.utils.upstream_retry import RetryBudget, request_with_retry
from open_webui.utils.chat_id import (
    get_temporary_chat_session_id,
    is_saved_chat_id,
    is_temporary_chat_id,
)
from open_webui.utils.chat_variables import (
    normalize_chat_variables,
)
from open_webui.utils.embeddings import generate_embeddings
from open_webui.utils.headers import get_headers_and_cookies
from open_webui.utils.images.connections import migrate_legacy_image_config
from open_webui.utils.json_codec import JSONCodec
from open_webui.utils.json_response import apply_jiter_request_json
from open_webui.utils.logger import start_logger
from open_webui.utils.middleware import (
    background_tasks_handler,
    build_chat_response_context,
    process_chat_payload,
    process_chat_response,
    publish_chat_failed_event,
    route_chat_model,
)
from open_webui.utils.misc import get_response_error_detail, merge_model_params
from open_webui.utils.model_ids import strip_provider_model_prefix
from open_webui.utils.models import (
    check_model_access,
    get_all_base_models,
    get_all_models,
    get_filtered_models,
)
from open_webui.utils.payload import apply_model_controls
from open_webui.utils.oauth import (
    OAuthClientInformationFull,
    OAuthClientManager,
    OAuthManager,
    apply_connection_oauth_options,
    encrypt_data,
    get_client_id_metadata_document,
    get_oauth_client_info_with_client_id_metadata_document,
    get_oauth_client_info_with_dynamic_client_registration,
    get_oauth_client_info_with_static_credentials,
    recover_oauth_client_metadata,
    resolve_oauth_client_info,
)
from open_webui.utils.plugin import install_tool_and_function_dependencies
from open_webui.utils.recurrence import RecurrenceEvaluationTimeout
from open_webui.utils.redis import get_redis_client
from open_webui.utils.session_pool import cleanup_response, get_client_timeout, get_session, stream_wrapper
from open_webui.utils.site_branding import DEFAULT_LOGO_URL, get_site_branding
from open_webui.utils.tool_approval import (
    ResolveToolCallForm,
    build_tool_approval_resume_payload,
    resolve_tool_call_output,
)
from open_webui.utils.tools import set_machines, set_tool_servers

if SAFE_MODE:
    print('SAFE MODE ENABLED')
    # Functions.deactivate_all_functions() is awaited in lifespan below

logging.basicConfig(stream=sys.stdout, level=GLOBAL_LOG_LEVEL)
log = logging.getLogger(__name__)

M_TRIM_THRESHOLD = -1
M_MMAP_THRESHOLD = -3


async def periodic_malloc_trim(libc: ctypes.CDLL):
    """Return freed memory that glibc still holds to the OS."""
    while True:
        await asyncio.sleep(MALLOC_TRIM_INTERVAL)
        await asyncio.to_thread(libc.malloc_trim, 0)


async def emit_chat_list_event(metadata: dict, chat_id: str):
    if not is_saved_chat_id(chat_id):
        return

    event_emitter = await get_event_emitter(metadata, update_db=False)
    if event_emitter:
        folder_id = metadata.get('folder_id') or await Chats.get_chat_folder_id(chat_id, metadata.get('user_id'))
        await event_emitter({'type': 'chat:list', 'data': {'chat_id': chat_id, 'folder_id': folder_id}})


class SPAStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        try:
            return await super().get_response(path, scope)
        except (HTTPException, StarletteHTTPException) as ex:
            if ex.status_code == 404:
                if path.endswith('.js'):
                    # Return 404 for javascript files
                    raise ex
                else:
                    return await super().get_response('index.html', scope)
            else:
                raise ex

    def file_response(
        self, full_path: str, stat_result: os.stat_result, scope: dict, status_code: int = 200
    ) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        normalized_path = str(full_path).replace(os.sep, '/')
        if full_path.endswith('.html'):
            # Stale cached HTML references chunks from an older build
            response.headers['Cache-Control'] = 'no-cache'
        elif '/_app/immutable/' in normalized_path:
            # Content-hashed build output never changes under the same name
            response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        elif '/assets/fonts/' in normalized_path:
            response.headers['Cache-Control'] = 'public, max-age=604800'
        return response


class CORSStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers['Access-Control-Allow-Origin'] = '*'
        return response


if LOG_FORMAT != 'json':
    banner = rf"""
 ██████╗ ██████╗ ███████╗███╗   ██╗    ██╗    ██╗███████╗██████╗ ██╗   ██╗██╗
██╔═══██╗██╔══██╗██╔════╝████╗  ██║    ██║    ██║██╔════╝██╔══██╗██║   ██║██║
██║   ██║██████╔╝█████╗  ██╔██╗ ██║    ██║ █╗ ██║█████╗  ██████╔╝██║   ██║██║
██║   ██║██╔═══╝ ██╔══╝  ██║╚██╗██║    ██║███╗██║██╔══╝  ██╔══██╗██║   ██║██║
╚██████╔╝██║     ███████╗██║ ╚████║    ╚███╔███╔╝███████╗██████╔╝╚██████╔╝██║
 ╚═════╝ ╚═╝     ╚══════╝╚═╝  ╚═══╝     ╚══╝╚══╝ ╚══════╝╚═════╝  ╚═════╝ ╚═╝


v{VERSION} - building the best AI user interface.
{f'Commit: {WEBUI_BUILD_HASH}' if WEBUI_BUILD_HASH != 'dev-build' else ''}
https://github.com/open-webui/open-webui
"""
    try:
        print(banner)
    except UnicodeEncodeError:
        # Stdout can't encode the box-drawing banner (Windows cp1252, redirected/headless stdout); fall back to ASCII.
        # LICENSE covers this Open WebUI CLI identifier.
        # Do not alter, remove, obscure, or replace it except as LICENSE permits:
        # https://docs.openwebui.com/license.
        print(f'Open WebUI v{VERSION} - building the best AI user interface.\nhttps://github.com/open-webui/open-webui')


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.main_loop = asyncio.get_running_loop()

    if THREAD_POOL_SIZE and THREAD_POOL_SIZE > 0:
        # asyncio offloads bypass AnyIO's limiter, so configure both before the first offload.
        anyio.to_thread.current_default_thread_limiter().total_tokens = THREAD_POOL_SIZE
        app.state.main_loop.set_default_executor(
            ThreadPoolExecutor(
                max_workers=THREAD_POOL_SIZE,
                thread_name_prefix=THREAD_POOL_THREAD_NAME_PREFIX,
            )
        )

    if platform.libc_ver()[0] == 'glibc':
        libc = ctypes.CDLL(None)
        if MALLOC_RELEASE_THRESHOLD > 0:
            # glibc's own thresholds grow as it runs and keep freed memory in the process
            libc.mallopt(M_MMAP_THRESHOLD, MALLOC_RELEASE_THRESHOLD)
            libc.mallopt(M_TRIM_THRESHOLD, MALLOC_RELEASE_THRESHOLD)
        if MALLOC_TRIM_INTERVAL > 0:
            app.state.periodic_malloc_trim = asyncio.create_task(periodic_malloc_trim(libc))

    app.state.instance_id = INSTANCE_ID
    start_logger()

    if RESET_CONFIG_ON_START:
        await async_reset_config()

    await import_legacy_config_json()
    await seed_registered_defaults()
    await app.state.oauth_manager.initialize()
    from open_webui.utils.mfa import validate_mfa_configuration

    await validate_mfa_configuration()
    await initialize_runtime_config(app)
    await migrate_legacy_webhook_config()
    await migrate_legacy_image_config()
    request = Request(
        {
            'type': 'http',
            'method': 'GET',
            'path': '/internal',
            'query_string': b'',
            'headers': [],
            'scheme': 'http',
            'app': app,
        }
    )
    await publish_event(request, EVENTS.SYSTEM_STARTUP_STARTED, source='system')

    license_task = None
    if LICENSE_KEY:
        license_task = asyncio.create_task(asyncio.to_thread(get_license_data, app, LICENSE_KEY))

    # Create admin account from env vars if specified and no users exist
    if WEBUI_ADMIN_EMAIL and WEBUI_ADMIN_PASSWORD:
        if await create_admin_user(WEBUI_ADMIN_EMAIL, WEBUI_ADMIN_PASSWORD, WEBUI_ADMIN_NAME):
            # Disable signup since we now have an admin
            await Config.upsert({'ui.enable_signup': False})

    if SAFE_MODE:
        await Functions.deactivate_all_functions()

    # This should be blocking (sync) so functions are not deactivated on first /get_models calls
    # when the first user lands on the / route.
    log.info('Installing external dependencies of functions and tools...')
    await install_tool_and_function_dependencies()

    app.state.redis = get_redis_client(async_mode=True)
    from open_webui.socket.apps import connections as app_connections

    await app_connections.start(app.state.redis)

    if app.state.redis is not None:
        app.state.redis_run_command_listener = asyncio.create_task(redis_run_command_listener(app))
        if REDIS_TASK_TTL > 0:
            app.state.redis_run_heartbeat = asyncio.create_task(redis_run_heartbeat(app))

    if WEBSOCKET_MANAGER == 'redis':
        # socket.io only starts listening on its first connect; event call answers need it earlier
        sio.manager_initialized = True
        sio.manager.initialize()

    app.state.periodic_socket_authentication = asyncio.create_task(periodic_socket_authentication())
    app.state.periodic_usage_pool_cleanup = asyncio.create_task(periodic_usage_pool_cleanup())
    app.state.periodic_session_pool_cleanup = asyncio.create_task(periodic_session_pool_cleanup())

    from open_webui.utils.automations import scheduler_worker_loop

    app.state.scheduler_worker_loop = asyncio.create_task(scheduler_worker_loop(app))

    if await Config.get('models.base_models_cache'):
        try:
            await get_all_models(
                Request(
                    # Creating a mock request object to pass to get_all_models
                    {
                        'type': 'http',
                        'asgi.version': '3.0',
                        'asgi.spec_version': '2.0',
                        'method': 'GET',
                        'path': '/internal',
                        'query_string': b'',
                        'headers': Headers({}).raw,
                        'client': ('', 12345),
                        'server': ('127.0.0.1', 80),
                        'scheme': 'http',
                        'app': app,
                    }
                ),
                None,
            )
        except Exception as e:
            log.warning(f'Failed to pre-fetch models at startup: {e}')

    # Pre-fetch tool server specs so the first request doesn't pay the latency cost
    if ENABLE_TOOL_SERVERS and (
        await Config.get('tool_server.connections', []) or await Config.get('machines.connections', [])
    ):
        mock_request = Request(
            {
                'type': 'http',
                'asgi.version': '3.0',
                'asgi.spec_version': '2.0',
                'method': 'GET',
                'path': '/internal',
                'query_string': b'',
                'headers': Headers({}).raw,
                'client': ('127.0.0.1', 12345),
                'server': ('127.0.0.1', 80),
                'scheme': 'http',
                'app': app,
            }
        )

        async def prefetch_tool_servers():
            log.info('Initializing tool servers...')
            try:
                await set_tool_servers(mock_request)
                log.info('Initialized %s tool server(s)', len(app.state.TOOL_SERVERS or []))
            except Exception as e:
                log.warning(f'Failed to initialize tool servers at startup: {e}')

            try:
                await set_machines(mock_request)
                log.info('Initialized %s terminal server(s)', len(app.state.MACHINES))
            except Exception as e:
                log.warning(f'Failed to initialize terminal servers at startup: {e}')

        # Don't hold startup on unreachable servers
        app.state.prefetch_tool_servers = asyncio.create_task(prefetch_tool_servers())

    # Mark application as ready to accept traffic from a startup perspective.
    if license_task:
        try:
            await asyncio.wait_for(asyncio.shield(license_task), timeout=2)
        except asyncio.TimeoutError:
            log.warning('License data retrieval is still pending; continuing startup without it')
        except Exception as e:
            log.warning(f'License data retrieval failed during startup: {e}')

    app.state.startup_complete = True
    await publish_event(request, EVENTS.SYSTEM_STARTUP_COMPLETED, source='system')

    app.state.browse = BrowseManager(getattr(app.state, 'redis', None))
    await app.state.browse.start()
    try:
        yield
    finally:
        await app.state.browse.close()

    await publish_event(request, EVENTS.SYSTEM_SHUTDOWN_STARTED, source='system')
    await app_connections.close()

    # Shutdown: clean up shared resources
    from open_webui.utils.session_pool import close_session

    await close_session()

    if hasattr(app.state, 'redis_run_command_listener'):
        app.state.redis_run_command_listener.cancel()

    if hasattr(app.state, 'redis_run_heartbeat'):
        app.state.redis_run_heartbeat.cancel()

    if hasattr(app.state, 'prefetch_tool_servers'):
        app.state.prefetch_tool_servers.cancel()

    if hasattr(app.state, 'periodic_malloc_trim'):
        app.state.periodic_malloc_trim.cancel()

    app.state.periodic_socket_authentication.cancel()
    app.state.periodic_usage_pool_cleanup.cancel()
    app.state.periodic_session_pool_cleanup.cancel()
    app.state.scheduler_worker_loop.cancel()

    await publish_event(request, EVENTS.SYSTEM_SHUTDOWN_COMPLETED, source='system')


# ENABLE_JITER: jiter for request-body parsing; responses keep starlette's and FastAPI's own encoders.
apply_jiter_request_json()

# LICENSE covers this Open WebUI API metadata identifier.
# Do not alter, remove, obscure, or replace it except as LICENSE permits:
# https://docs.openwebui.com/license.
app = FastAPI(
    title='Open WebUI',
    docs_url='/docs' if ENV == 'dev' else None,
    openapi_url='/openapi.json' if ENV == 'dev' else None,
    redoc_url=None,
    lifespan=lifespan,
    # Open WebUI already exports its own request metrics and error logs
    telemetry={'metrics': False, 'logs': False},
)


@app.exception_handler(RecurrenceEvaluationTimeout)
async def recurrence_timeout_handler(request: Request, exc: RecurrenceEvaluationTimeout):
    return JSONResponse(status_code=400, content={'detail': str(exc)})


# Used by readiness checks to gate traffic until startup work is done.
app.state.startup_complete = False

# For Open WebUI OIDC/OAuth2
oauth_manager = OAuthManager(app)
app.state.oauth_manager = oauth_manager

# For Integrations
oauth_client_manager = OAuthClientManager(app)
app.state.oauth_client_manager = oauth_client_manager

app.state.instance_id = None
app.state.redis = None

# LICENSE covers this Open WebUI branding surface, including name, logo,
# visual, textual, symbolic identifiers, metadata, and surrounding UI.
# Do not alter, remove, obscure, or replace it except as LICENSE permits:
# https://docs.openwebui.com/license.
app.state.WEBUI_NAME = WEBUI_NAME
app.state.LICENSE_METADATA = None
app.state.USER_COUNT = None
app.state.EXTERNAL_PWA_MANIFEST_URL = EXTERNAL_PWA_MANIFEST_URL


# OpenTelemetry

if ENABLE_OTEL:
    from open_webui.utils.telemetry.setup import setup as setup_opentelemetry

    setup_opentelemetry(app=app, db_engine=engine)


# Ollama


app.state.OLLAMA_MODELS = OLLAMA_MODELS

# OpenAI


app.state.OPENAI_MODELS = OPENAI_MODELS

# Tool servers

app.state.TOOL_SERVERS = None

# Machines

app.state.MACHINES = []

# SCIM

app.state.ENABLE_SCIM = ENABLE_SCIM
app.state.SCIM_TOKEN = SCIM_TOKEN

# Models

app.state.BASE_MODELS = []
app.state.BASE_MODELS_SNAPSHOT = None

# WebUI


async def initialize_runtime_config(app: FastAPI):
    # Migrate legacy access_control → access_grants on boot.
    from open_webui.utils.access_control import migrate_access_control

    connections = await Config.get('tool_server.connections', []) or []
    if any('access_control' in c.get('config', {}) for c in connections):
        for connection in connections:
            migrate_access_control(connection.get('config', {}))
        await Config.upsert({'tool_server.connections': connections})

    for tool_server_connection in connections if ENABLE_TOOL_SERVERS else []:
        if tool_server_connection.get('type', 'openapi') == 'mcp':
            server_id = (tool_server_connection.get('info') or {}).get('id')
            auth_type = tool_server_connection.get('auth_type', 'none')
            oauth_client_info = (tool_server_connection.get('info') or {}).get('oauth_client_info', '')

            if server_id and auth_type in ('oauth_2.1', 'oauth_2.1_static', 'oauth_2.1_cimd') and oauth_client_info:
                try:
                    oauth_client_info = resolve_oauth_client_info(tool_server_connection)
                    oauth_client_info = await recover_oauth_client_metadata(tool_server_connection, oauth_client_info)
                    oauth_client_info = apply_connection_oauth_options(tool_server_connection, oauth_client_info)
                    app.state.oauth_client_manager.add_client(
                        f'mcp:{server_id}',
                        OAuthClientInformationFull(**oauth_client_info),
                    )
                except InvalidToken:
                    log.error(
                        'Error adding OAuth client for MCP tool server %s: InvalidToken. '
                        'Stored OAuth client data is invalid; reconnect this tool server.',
                        server_id,
                    )
                except Exception as e:
                    log.error(
                        'Error adding OAuth client for MCP tool server %s: %s',
                        server_id,
                        f'{type(e).__name__}: {e}' if str(e) else type(e).__name__,
                    )

    app.state.EMBEDDING_FUNCTION = None
    app.state.ef = None
    app.state.rf = None
    app.state.YOUTUBE_LOADER_TRANSLATION = None

    try:
        await load_reranking_model(app)
    except Exception as e:
        log.error(f'Error updating models: {e}')

    await load_embedding_model(app)
    app.state.EMBEDDING_FUNCTION = get_app_embedding_function(app)


# WebUI

app.state.MODELS = MODELS

# Add the middleware to the app
try:
    audit_level = AuditLevel(AUDIT_LOG_LEVEL)
except ValueError as e:
    logger.error(f'Invalid audit level: {AUDIT_LOG_LEVEL}. Error: {e}')
    audit_level = AuditLevel.NONE

# Added before CompressMiddleware so audit sits inside compression and
# captures response bodies before they are compressed (last added runs
# outermost).
if audit_level != AuditLevel.NONE:
    app.add_middleware(
        AuditLoggingMiddleware,
        audit_level=audit_level,
        excluded_paths=AUDIT_EXCLUDED_PATHS,
        included_paths=AUDIT_INCLUDED_PATHS,
        audit_get_requests=ENABLE_AUDIT_GET_REQUESTS,
        audit_anonymous_requests=ENABLE_AUDIT_ANONYMOUS_REQUESTS,
        max_body_size=MAX_BODY_LOG_SIZE,
    )

if ENABLE_COMPRESSION_MIDDLEWARE:
    app.add_middleware(CompressMiddleware)


# Use pure ASGI middleware to avoid BaseHTTPMiddleware cancellation of in-flight DB work.
# See open_webui.utils.asgi_middleware for the disconnect and cleanup rationale.
app.add_middleware(AppHTTPMiddleware)


app.add_middleware(
    BrowserCORSMiddleware,
    allow_origins=CORS_ALLOW_ORIGIN,
    allow_credentials=CORS_ALLOW_ORIGIN != ['*'],
    allow_methods=['*'],
    allow_headers=['*'],
)


app.mount('/ws', socket_app)


app.include_router(ollama.router, prefix='/ollama', tags=['ollama'])
app.include_router(openai.router, prefix='/openai', tags=['openai'])


app.include_router(pipelines.router, prefix='/api/v1/pipelines', tags=['pipelines'])
app.include_router(system_model.router, prefix='/api/v1/system_model', tags=['system_model'])
app.include_router(images.router, prefix='/api/v1/images', tags=['images'])
app.include_router(videos.router, prefix='/api/v1/videos', tags=['videos'])

app.include_router(retrieval.router, prefix='/api/v1/retrieval', tags=['retrieval'])

app.include_router(configs.router, prefix='/api/v1/configs', tags=['configs'])

app.include_router(auths.router, prefix='/api/v1/auths', tags=['auths'])
app.include_router(browse.router, prefix='/api/v1/browser', tags=['browser'])
app.include_router(mfa.router, prefix='/api/v1/auths/mfa', tags=['auths'])
app.include_router(users.router, prefix='/api/v1/users', tags=['users'])


app.include_router(activity.router, prefix='/api/v1/activity', tags=['activity'])
app.include_router(apps.router, prefix='/api/v1/apps', tags=['apps'])
app.include_router(channels.router, prefix='/api/v1/channels', tags=['channels'])
app.include_router(chats.router, prefix='/api/v1/chats', tags=['chats'])
app.include_router(comments.router, prefix='/api/v1/comments', tags=['comments'])
app.include_router(notes.router, prefix='/api/v1/notes', tags=['notes'])
app.include_router(canvases.router, prefix='/api/v1/canvases', tags=['canvases'])
app.include_router(artifacts.router, prefix='/api/v1/artifacts', tags=['artifacts'])
app.include_router(pins.router, prefix='/api/v1/pins', tags=['pins'])
app.include_router(search.router, prefix='/api/v1/search', tags=['search'])


app.include_router(models.router, prefix='/api/v1/models', tags=['models'])
app.include_router(notifications.router, prefix='/api/v1/notifications', tags=['notifications'])
app.include_router(knowledge.router, prefix='/api/v1/knowledge', tags=['knowledge'])
app.include_router(prompts.router, prefix='/api/v1/prompts', tags=['prompts'])
app.include_router(tools.router, prefix='/api/v1/tools', tags=['tools'])
app.include_router(skills.router, prefix='/api/v1/skills', tags=['skills'])

app.include_router(memories.router, prefix='/api/v1/memories', tags=['memories'])
app.include_router(folders.router, prefix='/api/v1/folders', tags=['folders'])
app.include_router(groups.router, prefix='/api/v1/groups', tags=['groups'])
app.include_router(teams.router, prefix='/api/v1/teams', tags=['teams'])
app.include_router(tasks.router, prefix='/api/v1/tasks', tags=['tasks'])
app.include_router(files.router, prefix='/api/v1/files', tags=['files'])
app.include_router(functions.router, prefix='/api/v1/functions', tags=['functions'])
app.include_router(evaluations.router, prefix='/api/v1/evaluations', tags=['evaluations'])
if ENABLE_ADMIN_ANALYTICS:
    app.include_router(analytics.router, prefix='/api/v1/analytics', tags=['analytics'])
app.include_router(utils.router, prefix='/api/v1/utils', tags=['utils'])
app.include_router(machines.router, prefix='/api/v1/machines', tags=['machines'])
app.include_router(automations.router, prefix='/api/v1/automations', tags=['automations'])
app.include_router(calendar.router, prefix='/api/v1/calendars', tags=['calendars'])

# SCIM 2.0 API for identity management
if ENABLE_SCIM:
    app.include_router(scim.router, prefix='/api/v1/scim/v2', tags=['scim'])

# SAML 2.0 sign-in; imported only when configured, and mounted before /oauth/{provider}/login
if SAML_IDP_METADATA_URL:
    from open_webui.routers import saml

    app.include_router(saml.router, prefix='/oauth/saml', tags=['saml'])


# Chat Endpoints


@app.get('/api/models')
@app.get('/api/v1/models')  # Experimental: Compatibility with OpenAI API
async def get_models(request: Request, refresh: bool = False, user=Depends(get_verified_user)):
    all_models = await get_all_models(request, refresh=refresh, user=user)

    # Keep filter pipelines off the model menu; they work backstage.
    models = [
        model for model in all_models if not ('pipeline' in model and model['pipeline'].get('type', None) == 'filter')
    ]

    # Chat requests resolve models by ID from request.app.state.MODELS, where
    # duplicate IDs collapse to the last model. Return the same effective list.
    models = list({model['id']: model for model in models}.values())

    # Access-filter first so the per-model payload work below only runs for
    # models the caller can actually see.
    models = await get_filtered_models(models, user)

    for model in models:
        info = model.get('info') if isinstance(model.get('info'), dict) else {}
        meta = info.get('meta') if isinstance(info.get('meta'), dict) else {}

        # Leave profile images out; this model list is traveling light.
        meta.pop('profile_image_url', None)

        if 'tags' in meta:
            meta['tags'] = normalize_model_tags(meta['tags'])

        tags = normalize_model_tags(meta.get('tags')) + normalize_model_tags(model.get('tags'))
        model['tags'] = list({tag['name']: tag for tag in tags}.values())

    model_order_list = await Config.get('ui.model_order_list')
    if model_order_list:
        model_order_dict = {model_id: i for i, model_id in enumerate(model_order_list)}
        # Configured models get the front seats; the rest line up by name.
        models.sort(
            key=lambda model: (
                model_order_dict.get(model.get('id', ''), float('inf')),
                (model.get('name', '') or ''),
            )
        )

    if log.isEnabledFor(logging.DEBUG):
        log.debug(
            f'/api/models returned filtered models accessible to the user: {JSONCodec.dumps([model.get("id") for model in models])}'
        )
    try:
        return JSONResponse({'data': models})
    except (TypeError, ValueError):
        return {'data': models}


@app.get('/api/models/base')
async def get_base_models(request: Request, user=Depends(get_admin_user)):
    models = await get_all_base_models(request, user=user)
    return {'data': models}


class ModelUnloadForm(BaseModel):
    model: str


@app.post('/api/models/unload')
async def unload_model(request: Request, form_data: ModelUnloadForm, user=Depends(get_admin_user)):
    """
    Unified model unload endpoint.
    Resolves the provider that owns the model and calls its native unload mechanism.
    Supports: Ollama (keep_alive=0) and llama.cpp (/models/unload).
    """
    model_id = form_data.model

    ollama_models = getattr(request.app.state, 'OLLAMA_MODELS', None) or {}
    openai_models = getattr(request.app.state, 'OPENAI_MODELS', None) or {}

    seen = set()
    while model_id not in ollama_models and model_id not in openai_models and model_id not in seen:
        seen.add(model_id)
        model_info = await Models.get_model_by_id(model_id)
        if not model_info or not model_info.base_model_id:
            break
        model_id = model_info.base_model_id

    # Ollama provider
    if model_id in ollama_models:
        ollama_config = await Config.get_many('ollama.base_urls', 'ollama.api_configs')
        ollama_base_urls = ollama_config.get('ollama.base_urls') or []
        ollama_api_configs = ollama_config.get('ollama.api_configs') or {}
        url_indices = ollama_models[model_id].get('urls', [])
        errors = []
        for idx in url_indices:
            url = ollama_base_urls[idx]
            api_config = ollama_api_configs.get(
                str(idx),
                ollama_api_configs.get(url, {}),
            )
            key = api_config.get('key', None)

            prefix_id = api_config.get('prefix_id', None)
            actual_model = strip_provider_model_prefix(model_id, prefix_id)

            payload = JSONCodec.dumps({'model': actual_model, 'keep_alive': 0, 'prompt': ''})

            try:
                timeout = aiohttp.ClientTimeout(total=30)
                async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
                    headers, cookies = await get_headers_and_cookies(request, url, key, api_config, user=user)
                    async with session.post(
                        f'{url}/api/generate',
                        data=payload,
                        headers=headers,
                        cookies=cookies,
                        ssl=AIOHTTP_CLIENT_SESSION_SSL,
                    ) as r:
                        if not r.ok:
                            errors.append({'url_idx': idx, 'error': await r.text()})
            except Exception as e:
                log.exception(f'Failed to unload model on Ollama node {idx}: {e}')
                errors.append({'url_idx': idx, 'error': str(e)})

        await ollama.clear_models_cache(request)

        if errors:
            raise HTTPException(
                status_code=500,
                detail=f'Failed to unload model on {len(errors)} node(s): {errors}',
            )
        return {'status': True}

    # OpenAI-compatible providers
    if model_id in openai_models:
        openai_config = await Config.get_many('openai.api_configs', 'openai.api_base_urls', 'openai.api_keys')
        openai_api_configs = openai_config.get('openai.api_configs') or {}
        openai_base_urls = openai_config.get('openai.api_base_urls') or []
        openai_api_keys = openai_config.get('openai.api_keys') or []
        model_info = openai_models[model_id]
        idx = model_info.get('urlIdx')
        api_config = openai_api_configs.get(str(idx), {})
        provider = api_config.get('provider', '')
        base_url = openai_base_urls[idx]
        key = openai_api_keys[idx] if idx < len(openai_api_keys) else ''

        if provider == 'llama.cpp':
            root_url = base_url.rstrip('/').removesuffix('/v1')
            actual_model = strip_provider_model_prefix(model_id, api_config.get('prefix_id'))
            try:
                timeout = aiohttp.ClientTimeout(total=30)
                async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
                    headers, cookies = await get_headers_and_cookies(request, base_url, key, api_config, user=user)
                    async with session.post(
                        f'{root_url}/models/unload',
                        json={'model': actual_model},
                        headers=headers,
                        cookies=cookies,
                        ssl=AIOHTTP_CLIENT_SESSION_SSL,
                    ) as r:
                        if not r.ok:
                            detail = await r.text()
                            raise HTTPException(status_code=r.status, detail=detail)
                        result = await r.json()
            except HTTPException:
                raise
            except Exception as e:
                log.exception(f'Failed to unload model via llama.cpp: {e}')
                raise HTTPException(status_code=500, detail=str(e))
            await openai.clear_models_cache(request)
            return result
        else:
            raise HTTPException(
                status_code=400,
                detail=f'Provider "{provider or "default"}" does not support model unloading',
            )

    raise HTTPException(status_code=404, detail=f'Model "{model_id}" not found')


# Embeddings


@app.post('/api/embeddings')
@app.post('/api/v1/embeddings')  # Experimental: Compatibility with OpenAI API
async def embeddings(request: Request, form_data: dict, user=Depends(get_verified_user)):
    """
    OpenAI-compatible embeddings endpoint.

    This handler:
      - Performs user/model checks and dispatches to the correct backend.
      - Supports OpenAI, Ollama, router models, pipelines, and any compatible provider.

    Args:
        request (Request): Request context.
        form_data (dict): OpenAI-like payload (e.g., {"model": "...", "input": [...]})
        user (UserModel): Authenticated user.

    Returns:
        dict: OpenAI-compatible embeddings response.
    """
    # Make sure models are loaded in app state
    if not request.app.state.MODELS:
        await get_all_models(request, user=user)
    set_audit_model(form_data.get('model'))
    # Use generic dispatcher in utils.embeddings
    return await generate_embeddings(request, form_data, user)


@app.post('/api/chat/completions')
@app.post('/api/v1/chat/completions')  # Experimental: Compatibility with OpenAI API
async def chat_completion(
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    if not request.app.state.MODELS:
        await get_all_models(request, user=user)

    model_id = form_data.get('model', None)
    request.state.model_id = model_id
    set_audit_model(model_id)
    entry_model_infos = {}

    async def get_entry_model_info(id):
        if id not in entry_model_infos:
            entry_model_infos[id] = await Models.get_model_by_id(id)
        return entry_model_infos[id]

    tasks = form_data.pop('background_tasks', None)
    normalize_machine_id(form_data)
    form_data.pop('machine_cwd', None)
    form_data.pop('terminal_cwd', None)
    browser_binding_id = form_data.pop('browser_binding_id', None)
    browser_tab_id = form_data.pop('browser_tab_id', None)
    browser_tools = None
    if browser_binding_id is not None and (
        not isinstance(browser_binding_id, str) or not BINDING_ID.fullmatch(browser_binding_id)
    ):
        raise HTTPException(422, 'Invalid browser_binding_id')
    if browser_tab_id is not None and (
        browser_binding_id is None or type(browser_tab_id) is not int or not 0 < browser_tab_id < 2**53
    ):
        raise HTTPException(422, 'Invalid browser_tab_id')


    metadata = {}
    try:
        model_info = None
        fallback_model = None
        missing_base_model = False
        if model_id not in request.app.state.MODELS:
            raise Exception('Model not found')

        model = request.app.state.MODELS[model_id]
        model_info = await get_entry_model_info(model_id)
        missing_base_model = bool(
            model_info and model_info.base_model_id and model_info.base_model_id not in request.app.state.MODELS
        )

        if missing_base_model and ENABLE_CUSTOM_MODEL_FALLBACK:
            fallback_model_id = next(
                (
                    model_id.strip()
                    for model_id in ((await Config.get('ui.default_models')) or '').split(',')
                    if model_id.strip()
                ),
                None,
            )
            if fallback_model_id:
                fallback_model = request.app.state.MODELS.get(fallback_model_id)

        # Check if user has access to the model
        if not BYPASS_MODEL_ACCESS_CONTROL and (user.role != 'admin' or not BYPASS_ADMIN_ACCESS_CONTROL):
            try:
                access_model_info = (
                    model_info.model_copy(update={'base_model_id': None})
                    if fallback_model is not None
                    else model_info
                )
                await check_model_access(
                    user, model, model_info=access_model_info, get_model_info=get_entry_model_info
                )
                if fallback_model is not None:
                    await check_model_access(user, fallback_model, get_model_info=get_entry_model_info)
            except Exception as e:
                raise e

        default_model_params = await Config.get('models.default_params', {}) or {}
        request_params = {key: value for key, value in (form_data.get('params') or {}).items() if value is not None}
        form_data['params'] = request_params
        model_controls = request_params.pop('model_controls', {})
        if not isinstance(model_controls, dict):
            raise HTTPException(400, 'Model control options must be keyed by model.')
        model_controls = {} if form_data.get('automation_id') else model_controls
        if missing_base_model and model_controls.get(model_id):
            raise HTTPException(400, 'Model control options cannot be applied to the fallback model.')

        def model_params(info):
            defaults = merge_model_params(
                default_model_params, info.params.model_dump() if info and info.params else {}
            )
            defaults.pop('model_controls', None)
            params = merge_model_params(defaults, request_params)
            # 这些是模型运行策略，不能被前端混入的用户全局偏好反向覆盖。
            for key in ('stream_response', 'stream_delta_chunk_size', 'reasoning_tags', 'compact_token_threshold'):
                if defaults.get(key) is not None:
                    params[key] = defaults[key]
            return params

        entry_params = model_params(model_info)

        # Check base model existence for custom models
        if missing_base_model:
            if fallback_model is None:
                raise Exception('Model not found')
            # Update model and form_data so routing uses the fallback model's type
            model = fallback_model
            form_data['model'] = fallback_model['id']

        # parent_id signals intent:
        #   null   → new chat (root message, no parent)
        #   value  → follow-up (user message's parentId = prev assistant)
        #   absent → legacy caller, no chat management
        is_new_chat = 'parent_id' in form_data and form_data['parent_id'] is None and not form_data.get('chat_id')
        form_data.pop('parent_id', None)
        form_data.pop('queue', None)
        form_data.pop('new_chat', None)  # Legacy field

        # Multi-model message_ids: list of {model_id, message_id} entries.
        # Supports both the new array format and legacy dict format for backward compat.
        message_ids = form_data.pop('message_ids', None)
        if isinstance(message_ids, list):
            # New format: [{"model_id": ..., "message_id": ...}, ...]
            form_data.pop('id', None)
        elif isinstance(message_ids, dict):
            # Legacy dict format: {model_id: message_id} — convert to list
            message_ids = [{'model_id': k, 'message_id': v} for k, v in message_ids.items()]
            form_data.pop('id', None)
        else:
            # Single-model fallback
            message_ids = [{'model_id': model_id, 'message_id': form_data.pop('id', None)}]

        # 在写入多模型占位消息前检查每个目标。
        if not BYPASS_MODEL_ACCESS_CONTROL and (user.role != 'admin' or not BYPASS_ADMIN_ACCESS_CONTROL):
            for target_id in {item['model_id'] for item in message_ids} - {model_id}:
                if target_model := request.app.state.MODELS.get(target_id):
                    await check_model_access(user, target_model, get_model_info=get_entry_model_info)

        user_message = form_data.pop('user_message', None) or form_data.pop('parent_message', None)
        chat_id = form_data.pop('chat_id', None) or ''
        chat_variables = form_data.pop('chat_variables', None)
        existing_chat = await Chats.get_chat_completion_state(chat_id) if is_saved_chat_id(chat_id) else None
        # Also when the user answers or writes in the sub-agent's own chat.
        request.state.subagent = bool(existing_chat and (existing_chat.meta or {}).get('type') == 'subagent')
        if existing_chat and existing_chat.user_id != user.id:
            chat_variables = {}
        elif chat_variables is None:
            chat_variables = existing_chat.variables if existing_chat else {}

        chat_variables = normalize_chat_variables(chat_variables)

        automation_id = form_data.pop('automation_id', None)
        from open_webui.utils.tool_permissions import resolve_tool_approval_mode

        # A route must not change the tool permissions chosen for this chat.
        tool_approval_mode = await resolve_tool_approval_mode(
            entry_params.get('tool_approval_mode'),
            is_channel_chat=chat_id.startswith('channel:'),
        )
        approval_resume = getattr(request.state, 'tool_approval_resume', None)
        metadata = {
            'model_id': model_id,
            'tool_approval_resume': approval_resume[2]
            if approval_resume and approval_resume[:2] == (chat_id, form_data.get('assistant_message_id'))
            else None,
            'user_id': user.id,
            'user_agent': request.headers.get('user-agent', '') or '',
            'client_ip': request.client.host if request.client else '',
            'internal': getattr(request.state, 'internal', False) is True,
            'chat_id': chat_id,
            'chat_owner_id': existing_chat.user_id if existing_chat else user.id,
            'user_message': user_message,
            'user_message_id': user_message.get('id') if user_message else None,
            'assistant_message_id': form_data.pop('assistant_message_id', None),
            'regeneration_message_id': form_data.pop('regeneration_message_id', None),
            'session_id': form_data.pop('session_id', None),
            'automation_id': automation_id,
            'folder_id': form_data.pop('folder_id', None),
            'input_controls': form_data.pop('input_controls', None),
            'filter_ids': form_data.pop('filter_ids', []),
            'tool_ids': form_data.get('tool_ids', None),
            'files': form_data.get('files', None),
            'features': form_data.get('features', {}),
            'variables': form_data.get('variables', {}),
            'chat_variables': chat_variables,
            # Later requests rebuild generated instructions from this original chat context.
            'chat_context': {
                **copy.deepcopy(getattr(request.state, 'chat_context', None) or {}),
                'messages': copy.deepcopy(
                    [message for message in form_data.get('messages', []) if message.get('role') == 'system']
                ),
                'params': {
                    **request_params,
                    'model_controls': model_controls,
                    'tool_approval_mode': tool_approval_mode,
                },
                'chat_variables': copy.deepcopy(chat_variables),
            },
            'model': model,
            'params': {
                'function_calling': entry_params.get('function_calling') or 'native',
                'tool_approval_mode': tool_approval_mode,
                'model_controls': model_controls,
            },
        }

        if browser_binding_id is not None:
            # 浏览器工具要求每个参与派发的模型都能流式执行原生调用。
            for entry in message_ids:
                selected_id = entry['model_id']
                selected_params = (
                    entry_params if selected_id == model_id else model_params(await get_entry_model_info(selected_id))
                )
                stream = selected_params.get('stream_response')
                if stream is None:
                    stream = form_data.get('stream')
                if not stream or selected_params.get('function_calling') == 'legacy' or form_data.get('tools') is not None:
                    raise HTTPException(400, 'Browse requires streaming native tools without a caller-supplied tools list')
            manager = request.app.state.browse
            manager.require_enabled()
            claims = require_login_claims(request, user.id)
            browser_tools = await manager.tools(user.id, claims['sid'], browser_binding_id, browser_tab_id)

        if is_new_chat:
            metadata['chat_id'] = str(uuid4())

        # New replies are saved with their run and start in the same write as the turn.
        for assistant_message in message_ids:
            assistant_message['meta'] = {
                **({'run_id': str(uuid4())} if metadata.get('session_id') else {}),
                'response_started_at': time.time(),
            }
            assistant_message['modelName'] = None

        if is_temporary_chat_id(metadata.get('chat_id')):
            session_id = metadata.get('session_id')
            if not isinstance(session_id, str) or not await register_temporary_chat_session(
                request.app.state.redis,
                metadata['chat_id'],
                user.id,
                session_id,
                await get_user_id_from_session_pool(session_id),
                create=True,
            ):
                raise HTTPException(status_code=404, detail='Temporary chat expired or unavailable')

        initial_title_generation = None
        if is_new_chat and tasks and TASKS.TITLE_GENERATION in tasks and model.get('owned_by') != 'router':
            initial_title_generation = tasks.pop(TASKS.TITLE_GENERATION)

        reload_chat = bool(automation_id)
        if metadata.get('chat_id') and user:
            chat_id = metadata['chat_id']

            # Gate channel: branch — caller needs write access on the channel, and the
            # supplied message_id must belong to that channel and be the caller's own.
            if chat_id.startswith('channel:'):
                channel_id = chat_id.removeprefix('channel:')
                channel = await Channels.get_channel_by_id(channel_id)
                if not channel:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=ERROR_MESSAGES.NOT_FOUND,
                    )
                if user.role != 'admin':
                    if channel.type in ['group', 'dm']:
                        if not await Channels.is_user_channel_member(channel.id, user.id):
                            raise HTTPException(
                                status_code=status.HTTP_403_FORBIDDEN,
                                detail=ERROR_MESSAGES.DEFAULT(),
                            )
                    else:
                        if not await AccessGrants.has_access(
                            user_id=user.id,
                            resource_type='channel',
                            resource_id=channel.id,
                            permission='write',
                        ):
                            raise HTTPException(
                                status_code=status.HTTP_403_FORBIDDEN,
                                detail=ERROR_MESSAGES.DEFAULT(),
                            )
                for assistant_message in message_ids:
                    target_message_id = assistant_message.get('message_id')
                    if not target_message_id:
                        continue
                    target_message = await Messages.get_message_by_id(target_message_id)
                    if target_message and (
                        target_message.channel_id != channel.id
                        # Write access is not authorship — block cross-member edits.
                        or (user.role != 'admin' and target_message.user_id != user.id)
                    ):
                        raise HTTPException(
                            status_code=status.HTTP_403_FORBIDDEN,
                            detail=ERROR_MESSAGES.DEFAULT(),
                        )

            if is_saved_chat_id(chat_id):
                if is_new_chat:
                    # The chat created below is persisted with this folder_id.
                    folder_id = metadata['folder_id']
                    if folder_id is not None and not await has_folder_write_access(user.id, folder_id):
                        raise HTTPException(
                            status_code=status.HTTP_404_NOT_FOUND,
                            detail=ERROR_MESSAGES.NOT_FOUND,
                        )

                    # Build the full history upfront with ALL assistant placeholders
                    user_message = metadata.get('user_message') or {}
                    user_message_id = user_message.get('id') if user_message else None

                    history_messages = {}
                    all_assistant_ids = [
                        assistant_message['message_id']
                        for assistant_message in message_ids
                        if assistant_message.get('message_id')
                    ]

                    if user_message_id and user_message:
                        user_message['childrenIds'] = all_assistant_ids
                        user_message['user_id'] = user.id
                        user_message['user'] = {'id': user.id, 'name': user.name}
                        history_messages[user_message_id] = user_message

                    for assistant_message in message_ids:
                        target_model_id = assistant_message['model_id']
                        assistant_message_id = assistant_message['message_id']
                        if assistant_message_id:
                            placeholder = {
                                'id': assistant_message_id,
                                'parentId': user_message_id,
                                'childrenIds': [],
                                'role': 'assistant',
                                'content': '',
                                'done': False,
                                'model': target_model_id,
                                'timestamp': int(time.time()),
                                'meta': assistant_message['meta'],
                                **(
                                    {'modelName': assistant_message['modelName']}
                                    if assistant_message['modelName']
                                    else {}
                                ),
                            }
                            # Preserve the side-by-side column index so duplicate
                            # models don't collapse into one another on reload.
                            if assistant_message.get('modelIdx') is not None:
                                placeholder['modelIdx'] = assistant_message['modelIdx']
                            history_messages[assistant_message_id] = placeholder

                    chat_defaults = {
                        key: metadata[key]
                        for key in ('input_controls',)
                        if isinstance(metadata.get(key), dict)
                    }
                    if form_data.get('attachment_overrides') is not None:
                        from open_webui.utils.skill_policy import attachment_overrides as parse_attachment_overrides

                        overrides = parse_attachment_overrides(form_data['attachment_overrides'])
                        metadata['attachment_overrides'] = overrides
                        chat_defaults['attachment_overrides'] = overrides
                    from open_webui.utils.projects import new_chat_workspace

                    workspace_meta = await new_chat_workspace(request, user, folder_id, form_data.get('machine_id'))
                    await Chats.insert_new_chat(
                        chat_id,
                        user.id,
                        ChatForm(
                            chat={
                                'id': chat_id,
                                'title': 'New Chat',
                                'models': [entry['model_id'] for entry in message_ids],
                                'machine_id': form_data.get('machine_id'),
                                'terminal_id': form_data.get('machine_id'),
                                'history': {
                                    'currentId': all_assistant_ids[0] if all_assistant_ids else user_message_id,
                                    'messages': history_messages,
                                },
                                'messages': [
                                    {'role': 'user', 'content': user_message.get('content', '')},
                                ]
                                if user_message_id
                                else [],
                                'files': metadata.get('files') or [],
                                **chat_defaults,
                                'tags': [],
                                'timestamp': int(time.time() * 1000),
                            },
                            variables=chat_variables,
                            folder_id=metadata.get('folder_id'),
                        ),
                        internal_meta=workspace_meta,
                    )
                    await publish_event(
                        request,
                        EVENTS.CHAT_CREATED,
                        actor=user,
                        subject_id=chat_id,
                        data={'title': 'New Chat'},
                    )
                    await emit_chat_list_event({**metadata, 'message_id': user_message_id}, chat_id)
                    if user_message_id:
                        await publish_event(
                            request,
                            EVENTS.MESSAGE_CREATED,
                            actor=user,
                            subject_id=user_message_id,
                            data={
                                'chat_id': chat_id,
                                'role': 'user',
                                'content_preview': user_message.get('content', '')[:300],
                            },
                        )
                    for assistant_message in message_ids:
                        assistant_message_id = assistant_message.get('message_id')
                        if assistant_message_id:
                            await publish_event(
                                request,
                                EVENTS.MESSAGE_CREATED,
                                actor=user,
                                subject_id=assistant_message_id,
                                data={
                                    'chat_id': chat_id,
                                    'role': 'assistant',
                                    'model': assistant_message.get('model_id'),
                                },
                            )

                    # Insert chat files from user message if any
                    user_message_files = user_message.get('files', [])
                    if user_message_files:
                        try:
                            await Chats.insert_chat_files(
                                chat_id,
                                user_message_id,
                                [
                                    file_item.get('id')
                                    for file_item in user_message_files
                                    if file_item.get('type') in ('file', 'filesystem')
                                ],
                                user.id,
                            )
                        except Exception as e:
                            log.debug('Error inserting chat files: %s', e)
                            pass

                    if initial_title_generation is not None and all_assistant_ids:
                        title_metadata = {
                            **metadata,
                            'message_id': all_assistant_ids[0],
                        }
                        event_emitter = await get_event_emitter(title_metadata, update_db=False)
                        title_ctx = {
                            'request': request,
                            'form_data': form_data,
                            'user': user,
                            'metadata': title_metadata,
                            'tasks': {TASKS.TITLE_GENERATION: initial_title_generation},
                            'event_emitter': event_emitter,
                        }

                        async def run_initial_title_generation():
                            try:
                                await background_tasks_handler(title_ctx)
                            except Exception:
                                log.exception('Error generating initial chat title')

                        asyncio.create_task(run_initial_title_generation())
                else:
                    chat = existing_chat
                    if chat is None or not await Chats.has_chat_access(chat_id, user, permission='write', chat=chat):
                        raise HTTPException(status_code=404, detail=ERROR_MESSAGES.NOT_FOUND)

                    user_message = metadata.get('user_message') or {}
                    assistant_message_id = metadata.get('assistant_message_id')
                    if assistant_message_id:
                        message = await Chats.get_message_by_id_and_message_id(chat_id, assistant_message_id)
                        if not message or (message.get('user_id') or chat.user_id) != user.id:
                            raise HTTPException(status_code=403, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
                        if any(
                            assistant_message.get('message_id') != assistant_message_id
                            for assistant_message in message_ids
                        ):
                            raise HTTPException(status_code=400, detail='Invalid response ID.')
                        metadata['user_message_id'] = message.get('parentId')
                    else:
                        turn = await Chats.insert_chat_turn(chat_id, user, user_message, message_ids)
                        event_emitter = await get_event_emitter(
                            {**metadata, 'message_id': turn['currentId']}, update_db=False
                        )
                        turn['messages'] = {
                            mid: {key: value for key, value in message.items() if key != 'meta'}
                            for mid, message in turn['messages'].items()
                        }
                        await event_emitter({'type': 'chat:messages', 'data': turn})
                        user_message_id = user_message.get('id')
                        await emit_chat_list_event({**metadata, 'message_id': user_message_id}, chat_id)
                        for message_id, message in turn['messages'].items():
                            if message_id != user_message_id and message.get('parentId') != user_message_id:
                                continue
                            await publish_event(
                                request,
                                EVENTS.MESSAGE_CREATED,
                                actor=user,
                                subject_id=message_id,
                                data={'chat_id': chat_id, 'role': message['role'], 'model': message.get('model')},
                            )
                        if user_message_id and not (
                            getattr(request.state, 'internal', False)
                            or (user_message.get('meta') or {}).get('internal')
                        ):
                            try:
                                from open_webui.utils.timers import cancel_timers_for_chat

                                await cancel_timers_for_chat(chat_id, 'chat.user_message', user.id)
                            except Exception:
                                log.exception('Failed to cancel chat.user_message timers for chat %s', chat_id)

                    if chat.user_id == user.id:
                        selected_chat_models = user_message.get('models') or [
                            assistant_message['model_id'] for assistant_message in message_ids
                        ]
                        chat_fields = {'models': selected_chat_models}
                        if metadata.get('files') is not None:
                            chat_fields['files'] = metadata['files']
                        # Rewriting the stored chat is slow on long chats; skip it when nothing changed.
                        if any(getattr(chat, key) != value for key, value in chat_fields.items()):
                            await Chats.update_chat_by_id(chat_id, chat_fields, touch=False)
                        if chat_variables != chat.variables:
                            await Chats.update_chat_variables_by_id(chat_id, chat_variables)
                    else:
                        tasks = {
                            key: value
                            for key, value in (tasks or {}).items()
                            if key not in (TASKS.TITLE_GENERATION, TASKS.TAGS_GENERATION)
                        } or None

                    user_message_files = user_message.get('files', [])
                    if user_message_files:
                        await Chats.insert_chat_files(
                            chat_id,
                            user_message.get('id'),
                            [
                                file.get('id')
                                for file in user_message_files
                                if file.get('type') in ('file', 'filesystem')
                            ],
                            user.id,
                        )

        request.state.metadata = metadata
        form_data['metadata'] = metadata

    except HTTPException:
        raise
    except Exception as e:
        log.warning(f'Error processing chat metadata: {e}')
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    async def continue_assistant_message(message_id, run_id):
        """Mark a continued assistant message as running under its new run, before the run starts."""
        if not (is_saved_chat_id(metadata.get('chat_id')) and metadata.get('assistant_message_id')):
            return
        async with Chats.edit_message_output(metadata['chat_id'], message_id) as message:
            if message is not None:
                # Continuations retain the original start, including approval pauses.
                # A historical response without a recorded start remains unknown.
                response_meta = dict(message.get('meta') or {})
                response_meta.pop('response_ended_at', None)
                if run_id:
                    response_meta['run_id'] = run_id
                message['meta'] = response_meta
                message['role'] = message.get('role') or 'assistant'
                message['done'] = False
                message['error'] = None

    async def process_chat(request, form_data, user, metadata, model, tasks=None):
        error_detail = None
        try:
            try:
                if is_saved_chat_id(metadata.get('chat_id')) and metadata.get('message_id'):
                    async with Chats.edit_message_output(metadata['chat_id'], metadata['message_id']) as message:
                        if message is not None:
                            response_meta = dict(message.get('meta') or {})
                            # Continuations retain the original start, including approval pauses.
                            # A historical response without a recorded start remains unknown.
                            if not metadata.get('assistant_message_id'):
                                response_meta['response_started_at'] = time.time()
                            response_meta.pop('response_ended_at', None)
                            message['meta'] = response_meta
                            message['done'] = False
                routed = model.get('owned_by') == 'router'
                if routed:
                    model = await route_chat_model(request, form_data, user, metadata, model)
                    metadata['model'] = model
                target_id = form_data['model']
                target = (
                    entry_model_infos[target_id]
                    if target_id in entry_model_infos
                    else await Models.get_model_by_id(target_id)
                )
                # 同一请求可扇出到不同协议，不能让第一个模型的默认值或能力污染其他分支。
                params = entry_params if not routed and metadata['model_id'] == model_id else model_params(target)
                controls = target.params.model_dump().get('model_controls', {}) if target else {}
                form_data['params'] = apply_model_controls(
                    copy.deepcopy(params), controls, model_controls.get(target_id, {})
                )
                if params.get('stream_response') is not None:
                    form_data['stream'] = params['stream_response']
                capabilities = ((model.get('info') or {}).get('meta') or {}).get('capabilities') or {}
                if tasks:
                    tasks = {key: value and capabilities.get(key, True) for key, value in tasks.items()}
                if form_data.get('stream') and capabilities.get('usage'):
                    form_data['stream_options'] = {**(form_data.get('stream_options') or {}), 'include_usage': True}
                metadata['params'].update(
                    stream_delta_chunk_size=params.get('stream_delta_chunk_size'),
                    reasoning_tags=params.get('reasoning_tags'),
                    compact_token_threshold=params.get('compact_token_threshold'),
                    function_calling=params.get('function_calling') or 'native',
                )
                # 后台任务只继承入口快照，不能提前取走路由模型稍后写入的 selected_model_id。
                request.state.metadata = dict(metadata)
                ctx = None
                # Saved chats load the message after approved tool calls run, so their results are kept
                if metadata.get('assistant_message_id') and not is_saved_chat_id(metadata.get('chat_id')):
                    ctx = await build_chat_response_context(request, form_data, user, model, metadata, tasks, [])
                form_data, metadata, events, paused = await process_chat_payload(
                    request, form_data, user, metadata, model, browser_tools=browser_tools
                )
                if paused:
                    return {'status': True, 'chat_id': metadata.get('chat_id'), 'paused': True}
                # Titled after routing, on the model the router picked.
                if is_new_chat and tasks and TASKS.TITLE_GENERATION in tasks and routed:
                    title_tasks = {TASKS.TITLE_GENERATION: tasks.pop(TASKS.TITLE_GENERATION)}
                    title_ctx = await build_chat_response_context(
                        request, form_data, user, model, metadata, title_tasks, []
                    )

                    async def run_router_title_generation():
                        try:
                            await background_tasks_handler(title_ctx)
                        except Exception:
                            log.exception('Error generating router chat title')

                    asyncio.create_task(run_router_title_generation())

                retry_budget = RetryBudget()
                # 首次派发会把模型系统提示写入消息，供工具续聊复用；重试不能在其上再次拼接。
                original_messages = form_data['messages']

                def generate_attempt():
                    messages = original_messages.copy()
                    if messages and messages[0]['role'] == 'system':
                        messages[0] = copy.deepcopy(messages[0])
                    form_data['messages'] = messages
                    # Keep model configuration local to the matching first dispatch. Retries reload it.
                    model_infos = (
                        {target_id: target}
                        if retry_budget.attempt == 1 and target is not None and target_id == form_data['model']
                        else None
                    )
                    return chat_completion_handler(request, form_data, user, model_infos=model_infos)

                response = await request_with_retry(generate_attempt, retry_budget, 'Chat completion request')

                if isinstance(response, Response) and response.status_code >= 400:
                    error_detail = get_response_error_detail(response)
                    if metadata.get('session_id') and metadata.get('chat_id'):
                        return None
                    return response

                if ctx is None:
                    ctx = await build_chat_response_context(request, form_data, user, model, metadata, tasks, events)
                else:
                    ctx.update(form_data=form_data, metadata=metadata, events=events)

                ctx['retry_budget'] = retry_budget
                return await process_chat_response(response, ctx)
            except asyncio.CancelledError:
                log.info('Chat processing was cancelled')
                try:

                    async def emit_cancel_event():
                        if is_saved_chat_id(metadata.get('chat_id')) and metadata.get('message_id'):
                            async with Chats.edit_message_output(
                                metadata['chat_id'], metadata['message_id']
                            ) as message:
                                if message is not None:
                                    response_meta = dict(message.get('meta') or {})
                                    response_meta.setdefault('response_ended_at', time.time())
                                    message['meta'] = response_meta
                                    message['done'] = True
                        event_emitter = await get_event_emitter(metadata)
                        if event_emitter:
                            await event_emitter({'type': 'chat:runs:cancel'})

                    await asyncio.shield(emit_cancel_event())
                except Exception:
                    pass
                raise  # re-raise to ensure proper task cancellation handling
            except Exception as e:
                error_detail = e.detail if isinstance(e, HTTPException) else str(e)
                if not (metadata.get('session_id') and metadata.get('chat_id')):
                    raise
                if isinstance(e, aiohttp.ClientPayloadError):
                    log.error('Model connection closed partway through the reply: %s', error_detail)
                    error_detail = ERROR_MESSAGES.MODEL_CONNECTION_CLOSED
            finally:
                if error_detail is not None:
                    log.error('Error processing chat payload: %s', error_detail)
                    if metadata.get('chat_id') and metadata.get('message_id'):
                        if is_saved_chat_id(metadata['chat_id']):
                            try:
                                await Chats.upsert_message_to_chat_by_id_and_message_id(
                                    metadata['chat_id'],
                                    metadata['message_id'],
                                    {
                                        'parentId': metadata.get('user_message_id'),
                                        'error': {'content': error_detail},
                                        'done': True,
                                        'meta': {'response_ended_at': time.time()},
                                    },
                                )
                            except Exception:
                                log.exception('Failed to save chat error')

                        try:
                            event_emitter = await get_event_emitter(metadata)
                            if event_emitter:
                                await event_emitter(
                                    {
                                        'type': 'chat:message:error',
                                        'data': {'error': {'content': error_detail}, 'done': True},
                                    }
                                )
                        except Exception:
                            log.exception('Failed to emit chat error')

                        try:
                            await publish_chat_failed_event(request, user, metadata, str(error_detail))
                        except Exception:
                            log.exception('Failed to publish chat failed event')
        finally:
            if metadata.get('run_id'):
                try:
                    await close_task_input(request.app.state.redis, metadata['run_id'])
                except Exception:
                    log.exception('Failed to close task input')
            # Clean up MCP clients.  Each client is isolated so one
            # failure doesn't skip the rest.
            #
            # MCPClient.disconnect() suppresses known transport teardown errors
            # while still propagating real task cancellation.
            try:
                if mcp_clients := metadata.get('mcp_clients'):
                    for client in reversed(list(mcp_clients.values())):
                        try:
                            await client.disconnect()
                        except BaseException as e:
                            log.debug('Error disconnecting MCP client: %s', e)
            except BaseException as e:
                log.debug('Error cleaning up MCP clients: %s', e)

            # Deregister this task, then emit chat:active=false if no others remain
            try:
                chat_id = metadata.get('chat_id')
                run_id = metadata.get('run_id')
                if chat_id and run_id:
                    await cleanup_run(request.app.state.redis, run_id, chat_id)
                    if not await has_active_runs(request.app.state.redis, chat_id):
                        event_emitter = await get_event_emitter(metadata, update_db=False)
                        if event_emitter:
                            try:
                                folder_id = metadata.get('folder_id') or await Chats.get_chat_folder_id(
                                    chat_id, user.id
                                )
                                await asyncio.shield(
                                    event_emitter(
                                        {
                                            'type': 'chat:active',
                                            'data': {'active': False, 'folder_id': folder_id},
                                        }
                                    )
                                )
                            except asyncio.CancelledError:
                                pass
            except Exception:
                pass

            try:
                chat_id = metadata.get('chat_id')
                if (
                    chat_id
                    and getattr(request.state, 'internal', False) is not True
                    and not await has_active_runs(request.app.state.redis, chat_id)
                ):
                    from open_webui.utils.subagents import get_pending_run, process_pending_internal_messages

                    await process_pending_internal_messages(
                        request, chat_id, user.id, get_pending_run(metadata, form_data.get('model'))
                    )
            except Exception:
                log.exception('Failed to process pending internal messages for chat %s', metadata.get('chat_id'))

    # Fan out: one task per model
    if metadata.get('session_id') and metadata.get('chat_id'):
        chat_runs = {}
        subagent_results = []
        is_internal = getattr(request.state, 'internal', False) is True
        chat_id = metadata['chat_id']

        for idx, assistant_message in enumerate(message_ids):
            target_model_id = assistant_message['model_id']
            assistant_message_id = assistant_message['message_id']
            if not assistant_message_id:
                continue

            if fallback_model is not None and target_model_id == model_id:
                target_model_id = fallback_model['id']

            resolved_model = request.app.state.MODELS.get(target_model_id, model)
            # 请求过滤器和工具会原地修改消息、附件和 request.state；仅多模型需要隔离整棵请求。
            model_form_data = copy.deepcopy(form_data) if len(message_ids) > 1 else dict(form_data)
            per_model_metadata = {
                **model_form_data['metadata'],
                'model_id': assistant_message['model_id'],
                'model': resolved_model,
                'message_id': assistant_message_id,
                'run_id': assistant_message['meta']['run_id'],
            }
            try:
                await open_task_input(
                    request.app.state.redis, per_model_metadata['run_id'], chat_id, assistant_message_id, user.id
                )
            except Exception:
                log.exception('Failed to open task input')

            # New replies were saved with their run; a continuation is saved before its run starts.
            await continue_assistant_message(assistant_message_id, assistant_message['meta']['run_id'])

            model_form_data.update(model=target_model_id, metadata=per_model_metadata)
            model_request = request
            if len(message_ids) > 1:
                state = {**request.scope['state'], 'model_id': assistant_message['model_id']}
                model_request = Request({**request.scope, 'state': state}, receive=request.receive)

            # Only the first model runs chat-level background tasks;
            # subsequent models only run follow-ups.
            process = process_chat(
                model_request,
                model_form_data,
                user,
                per_model_metadata,
                resolved_model,
                tasks
                if idx == 0
                else {
                    k: v for k, v in (tasks or {}).items() if k not in (TASKS.TITLE_GENERATION, TASKS.TAGS_GENERATION)
                }
                or None,
            )
            if is_internal:
                subagent_results.append(await process)
                continue

            run_id, task = await create_run(
                request.app.state.redis,
                process,
                id=chat_id,
                run_id=per_model_metadata['run_id'],
            )
            chat_runs[run_id] = task

        if is_internal:
            return {
                'status': True,
                'run_ids': [],
                'chat_id': chat_id,
                'results': subagent_results,
            }

        # Emit chat:active=true
        if chat_runs:
            event_emitter = await get_event_emitter(
                {**metadata, 'message_id': message_ids[0]['message_id']},
                update_db=False,
            )
            if event_emitter:
                folder_id = metadata.get('folder_id') or await Chats.get_chat_folder_id(chat_id, user.id)
                await event_emitter({'type': 'chat:active', 'data': {'active': True, 'folder_id': folder_id}})
                if reload_chat:
                    await event_emitter({'type': 'chat:reload'})

        # Automation chat runs must finish before their caller records success.
        if metadata.get('automation_id'):
            await asyncio.gather(*chat_runs.values())

        return {
            'status': True,
            'run_ids': list(chat_runs),
            'chat_id': chat_id,
        }
    else:
        # Legacy/direct: single model, synchronous
        metadata['message_id'] = message_ids[0]['message_id']
        try:
            if metadata['message_id']:
                await continue_assistant_message(metadata['message_id'], message_ids[0]['meta'].get('run_id'))
            return await process_chat(request, form_data, user, metadata, model, tasks)
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


# Alias for chat_completion (Legacy)
generate_chat_completions = chat_completion
generate_chat_completion = chat_completion


@app.post('/api/v1/chats/{id}/messages/{message_id}/resolve')
async def resolve_chat_message_tool_call(
    request: Request,
    id: str,
    message_id: str,
    form_data: ResolveToolCallForm,
    user=Depends(get_verified_user),
):
    resolution = await resolve_tool_call_output(id, message_id, form_data, user)
    if resolution['resume'] is None:
        return {'status': True, 'chat_id': id, 'message_id': message_id, 'run_ids': []}
    request.state.tool_approval_resume = (id, message_id, resolution['resume'])
    try:
        payload = await build_tool_approval_resume_payload(id, message_id, chat=resolution['chat'])
        result = await chat_completion(request, payload, user)
    finally:
        del request.state.tool_approval_resume
    return {
        'status': True,
        'chat_id': id,
        'message_id': message_id,
        **(result if isinstance(result, dict) else {}),
    }


# Expose as app.state so internal callers (e.g. automations) can
# use the full pipeline without importing from main.py (avoids circular deps).
app.state.CHAT_COMPLETION_HANDLER = chat_completion


# Anthropic Messages API Compatible Endpoint


from open_webui.utils.anthropic import (
    convert_anthropic_payload_to_chat_completions,
    convert_chat_completions_response_to_anthropic,
    convert_chat_completions_stream_to_anthropic,
    is_anthropic_messages_passthrough,
)


@app.post('/api/message/count_tokens')
@app.post('/api/v1/messages/count_tokens')  # Anthropic Messages token-count endpoint
async def count_message_tokens(
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    return {'input_tokens': await openai.count_anthropic_tokens(request, form_data, user)}


async def passthrough_anthropic_messages(request: Request, form_data: dict, user) -> Response | dict:
    requested_model, payload, url, key, headers, cookies = await openai.get_anthropic_request_target(
        request, form_data, user
    )
    request_url = f'{url.rstrip("/")}/messages'
    response = None
    streaming = False

    try:
        session = await get_session()
        response = await session.request(
            method='POST',
            url=request_url,
            data=JSONCodec.dumps(payload),
            headers=headers,
            cookies=cookies,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
            timeout=get_client_timeout(stream=bool(payload.get('stream'))),
        )

        if 'text/event-stream' in response.headers.get('Content-Type', ''):
            streaming = True
            return StreamingResponse(
                stream_wrapper(response),
                status_code=response.status,
                headers=openai._clean_proxy_headers(response.headers),
            )

        try:
            response_data = await response.json()
        except Exception:
            response_data = await response.text()

        if response.status >= 400:
            await openai.publish_model_provider_request_failed(
                request,
                actor=user,
                provider='openai-compatible',
                base_url=url,
                api_key=key,
                status=response.status,
                requested_model=requested_model,
                upstream_error=response_data,
            )
            retry_headers = {
                k: v for k, v in response.headers.items() if k.lower() in ('retry-after', 'retry-after-ms')
            }
            if isinstance(response_data, (dict, list)):
                return JSONResponse(status_code=response.status, content=response_data, headers=retry_headers)
            return Response(status_code=response.status, content=response_data, headers=retry_headers)

        return response_data
    except HTTPException:
        raise
    except Exception:
        log.exception('Failed to passthrough Anthropic Messages request for model %s', requested_model)
        raise HTTPException(status_code=502, detail=ERROR_MESSAGES.SERVER_CONNECTION_ERROR)
    finally:
        if not streaming:
            await cleanup_response(response)


@app.post('/api/message')
@app.post('/api/v1/messages')  # Anthropic Messages API compatible endpoint
async def generate_messages(
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    """
    Anthropic Messages API compatible endpoint.

    Accepts the Anthropic Messages API format, converts internally to OpenAI
    Chat Completions format, routes through the existing chat completion
    pipeline, then converts the response back to Anthropic Messages format.

    Supports both streaming and non-streaming requests.
    All models configured in Open WebUI are accessible via this endpoint.

    Authentication: Supports both standard Authorization header and
    Anthropic's x-api-key header (via middleware translation).
    """
    requested_model = form_data.get('model', '')
    set_audit_model(requested_model)

    model_id = requested_model
    model_info = await get_model_info(request, model_id)
    if model_info and model_info.base_model_id:
        model_id = model_info.base_model_id

    passthrough_params = []
    input_tokens = None
    models = request.app.state.OPENAI_MODELS
    if not models or model_id not in models:
        await openai.get_all_models(request, user=user)
        models = request.app.state.OPENAI_MODELS
    model = models.get(model_id)
    if model:
        url, _, api_config = await openai.get_openai_connection(model['urlIdx'])
        if is_anthropic_messages_passthrough(url, api_config):
            return await passthrough_anthropic_messages(request, form_data, user)
        passthrough_params = api_config.get('passthrough_params') or []
        try:
            input_tokens = await openai.count_anthropic_tokens(request, form_data, user)
        except Exception:
            # Counting must not turn a compatible generation request into an outage.
            log.warning('Unable to count Anthropic input tokens for model %s', requested_model, exc_info=True)

    # Translate Anthropic into OpenAI before sending it through the house plumbing.
    openai_payload = convert_anthropic_payload_to_chat_completions(form_data, passthrough_params)

    # Route through the existing chat_completion handler
    response = await chat_completion(request, openai_payload, user)

    # Translate back to Anthropic; the caller ordered that dialect.
    if isinstance(response, StreamingResponse):
        # Streaming response: wrap the generator to convert SSE format
        return StreamingResponse(
            convert_chat_completions_stream_to_anthropic(
                response.body_iterator, model=requested_model, input_tokens=input_tokens
            ),
            media_type='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'Connection': 'keep-alive',
            },
        )
    elif isinstance(response, dict):
        return convert_chat_completions_response_to_anthropic(
            response, model=requested_model, input_tokens=input_tokens
        )
    else:
        # Passthrough for error responses (JSONResponse, PlainTextResponse, etc.)
        return response


async def verify_chat_ownership(chat_id: str | None, user) -> None:
    """Temporary chats are per-socket and unsaved, so they have no owner to check."""
    if not chat_id or is_temporary_chat_id(chat_id):
        return

    # Channel messages need the membership and write-access gate that only /api/chat/completions has.
    if chat_id.startswith('channel:'):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Channel chats are not supported on this endpoint',
        )

    if not (user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS) and not await Chats.is_chat_owner(chat_id, user.id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.DEFAULT(),
        )


@app.post('/api/chat/completed')
async def chat_completed(request: Request, form_data: dict, user=Depends(get_verified_user)):
    """Deprecated: outlet filters now run inline during chat completion.
    Kept for backward compatibility with external integrations."""
    await verify_chat_ownership(form_data.get('chat_id'), user)

    try:
        return await chat_completed_handler(request, form_data, user)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


@app.post('/api/chat/actions/{action_id}')
async def chat_action(request: Request, action_id: str, form_data: dict, user=Depends(get_verified_user)):
    await verify_chat_ownership(form_data.get('chat_id'), user)

    try:
        return await chat_action_handler(request, action_id, form_data, user)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


# A run is a model reply (or sub-agent run) still generating in a chat.
@app.post('/api/v1/runs/{run_id}/cancel')
async def cancel_run_endpoint(request: Request, run_id: str, user=Depends(get_admin_user)):
    try:
        result = await stop_run(request.app.state.redis, run_id)
        return result
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@app.get('/api/v1/runs')
async def list_runs_endpoint(request: Request, user=Depends(get_admin_user)):
    return {'runs': await list_runs(request.app.state.redis)}

class InlineChipDisplay(BaseModel):
    type: str
    label: str
    title: str
    preview: str | None = None


class InlineChipRange(BaseModel):
    start: StrictInt
    end: StrictInt
    chip: InlineChipDisplay


class TaskInputForm(BaseModel):
    chat_id: str
    message_id: str
    id: str
    content: str
    files: list[dict] = []
    chips: list[InlineChipRange] | None = None


@app.post('/api/tasks/{task_id}/input')
async def submit_task_input(request: Request, task_id: str, form_data: TaskInputForm, user=Depends(get_verified_user)):
    if not form_data.id or (not form_data.content.strip() and not form_data.files):
        raise HTTPException(status_code=400, detail='Message is empty')
    item = {'id': form_data.id, 'content': form_data.content, 'files': form_data.files, 'timestamp': time.time()}
    if form_data.chips:
        item['chips'] = [chip.model_dump(exclude_none=True) for chip in form_data.chips]
    state = await queue_task_input(
        request.app.state.redis, task_id, form_data.chat_id, form_data.message_id, user.id, item
    )
    if state == 'closed':
        raise HTTPException(status_code=409, detail='The response ended before the message could be delivered')
    return {'status': state}


@app.get('/api/tasks/{task_id}/input/{input_id}')
async def task_input_status(
    request: Request, task_id: str, input_id: str, chat_id: str, message_id: str,
    user=Depends(get_verified_user),
):
    state = await get_task_input_status(request.app.state.redis, task_id, input_id, chat_id, message_id, user.id)
    if state is None:
        raise HTTPException(status_code=404, detail='Task input unavailable')
    if state in {'pending', 'claimed'} and task_id not in await list_run_ids_by_item_id(request.app.state.redis, chat_id):
        state = await get_task_input_status(request.app.state.redis, task_id, input_id, chat_id, message_id, user.id)
        if state is None:
            raise HTTPException(status_code=404, detail='Task input unavailable')
        if state in {'pending', 'claimed'}:
            state = 'closed'
    return {'status': state}



@app.get('/api/v1/chats/{chat_id:path}/runs')
async def list_runs_by_chat_id_endpoint(request: Request, chat_id: str, user=Depends(get_verified_user)):
    socket_id = get_temporary_chat_session_id(chat_id)
    if socket_id:
        owner = await get_temporary_chat(request.app.state.redis, chat_id)
        owner_id = owner['user_id'] if owner else await get_user_id_from_session_pool(socket_id)
        if owner_id != user.id and not (user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS):
            return {'run_ids': []}
    else:
        chat = await Chats.get_accessible_chat_by_id(chat_id, user, permission='write')
        if chat is None:
            return {'run_ids': []}

    run_ids = await list_run_ids_by_item_id(request.app.state.redis, chat_id)

    if not socket_id:
        run_ids = await Chats.filter_run_ids_by_user_id(chat, user.id, run_ids)

    log.debug('Run IDs for chat %s: %s', chat_id, run_ids)
    return {'run_ids': run_ids}


@app.post('/api/v1/chats/{chat_id:path}/runs/resume')
async def resume_temporary_chat(request: Request, chat_id: str, form_data: dict, user=Depends(get_verified_user)):
    session_id = form_data.get('session_id')
    if not isinstance(session_id, str) or not await register_temporary_chat_session(
        request.app.state.redis,
        chat_id,
        user.id,
        session_id,
        await get_user_id_from_session_pool(session_id),
        create=True,
    ):
        raise HTTPException(status_code=404, detail='Temporary chat expired or unavailable')
    return {
        'run_ids': await list_run_ids_by_item_id(request.app.state.redis, chat_id),
        'streams': await get_response_streams_by_chat_id(request.app.state.redis, chat_id),
    }


@app.post('/api/v1/chats/{chat_id:path}/runs/cancel')
async def cancel_runs_by_chat_id_endpoint(request: Request, chat_id: str, user=Depends(get_verified_user)):
    socket_id = get_temporary_chat_session_id(chat_id)
    chat = None
    if socket_id:
        owner = await get_temporary_chat(request.app.state.redis, chat_id)
        owner_id = owner['user_id'] if owner else await get_user_id_from_session_pool(socket_id)
        if owner_id != user.id and not (user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    else:
        chat = await Chats.get_accessible_chat_by_id(chat_id, user, permission='write')
        if chat is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    if socket_id:
        result = await stop_item_runs(request.app.state.redis, chat_id)
    else:
        run_ids = await Chats.filter_run_ids_by_user_id(
            chat, user.id, await list_run_ids_by_item_id(request.app.state.redis, chat_id)
        )
        result = {'status': True, 'message': 'No runs found.'}
        for run_id in run_ids:
            result = await stop_run(request.app.state.redis, run_id)

    if not socket_id and str(result.get('message', '')).startswith('No runs found'):
        messages_map = await Chats.get_messages_map_by_chat_id(chat_id) or {}
        for message_id, message in messages_map.items():
            if (message.get('user_id') or chat.user_id) != user.id:
                continue
            if message.get('role') != 'assistant' or message.get('done') is not False:
                continue

            output = message.get('output')
            if isinstance(output, list):
                for item in output:
                    if item.get('type') == 'function_call' and item.get('status') in {
                        'pending',
                        'queued',
                        'requires_approval',
                    }:
                        item['status'] = 'rejected'
                        item.pop('approved', None)

            await Chats.upsert_message_to_chat_by_id_and_message_id(
                chat_id,
                message_id,
                {'done': True, **({'output': output} if isinstance(output, list) else {})},
                touch=False,
            )
            result = {
                'status': True,
                'message': 'Finalized pending approval message.',
            }

            event_emitter = await get_event_emitter(
                {
                    'user_id': user.id,
                    'chat_id': chat_id,
                    'message_id': message_id,
                },
                update_db=False,
            )
            if event_emitter:
                await event_emitter({'type': 'chat:completion', 'data': {'done': True, 'output': output}})
                await event_emitter({'type': 'chat:runs:cancel'})
                await event_emitter({'type': 'chat:active', 'data': {'active': False}})

    return result


# Config Endpoints


@app.get('/api/config')
async def get_app_config(request: Request):
    user = None
    token = None

    auth_header = request.headers.get('Authorization')
    if auth_header:
        cred = get_http_authorization_cred(auth_header)
        if cred:
            token = cred.credentials

    if not token and 'token' in request.cookies:
        token = request.cookies.get('token')

    if token:
        try:
            data = decode_token(token)
        except Exception as e:
            log.debug(e)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail='Invalid token',
            )
        if data is not None and 'id' in data:
            user = await get_token_user(data, via_cookie=not auth_header)

    group_defaults = None
    if user is not None and user.role in ('admin', 'user'):
        group_defaults, _ = resolve_group_default_models(
            await Groups.get_groups_by_member_id(user.id, include_inherited=True)
        )

    onboarding = False
    if user is None:
        onboarding = not await Users.has_users()

    license_metadata = getattr(app.state, 'LICENSE_METADATA', None)
    user_count = await Users.get_num_users() if user is not None else None
    config = await Config.get_many(
        'oauth.enable',
        'oauth.auto_redirect',
        'ldap.enable',
        'ui.enable_signup',
        'ui.enable_login_form',
        'auth.enable_api_keys',
        'ui.enable_password_change_form',
        'machines.connections',
        'folders.enable',
        'folders.max_file_count',
        'folders.auto_project_message_threshold',
        'chat.workspace_engine',
        'channels.enable',
        'channels.encryption.enable',
        'teams.enable',
        'tasks.enable',
        'canvas.enable',
        'artifacts.enable',
        'apps.enable',
        'calendar.enable',
        'calendar.subscriptions.enable',
        'calendar.publishing.enable',
        'calendar.caldav.enable',
        'automations.enable',
        'automations.webhooks.enable',
        'notes.enable',
        'comments.enable',
        'notifications.enable',
        'chat.context_compaction.enable',
        'chat.tool_permissions.enable',
        'chat.tool_permissions.auto.enable',
        'web.search.enable',
        'web.search.confirmation.enable',
        'web.search.confirmation.content',
        'code_execution.enable',
        'code_interpreter.enable',
        'image_generation.enable',
        'video_generation.enable',
        'system_model.autocomplete.enable',
        'system_model.title.enable',
        'system_model.follow_up.enable',
        'system_model.tags.enable',
        'ui.enable_community_sharing',
        'ui.enable_message_rating',
        'ui.enable_user_webhooks',
        'users.enable_status',
        'google_drive.enable',
        'onedrive.enable',
        'memories.enable',
        'subagents.enable',
        'skills.lazy_loading.enable',
        'ui.default_models',
        'ui.default_pinned_models',
        'ui.default_interface_settings',
        'ui.visibility',
        'ui.i18n',
        'code_execution.engine',
        'code_interpreter.engine',
        'rag.file.max_size',
        'rag.file.max_count',
        'rag.full_context',
        'rag.enable_local_model_inference',
        'rag.embedding_engine',
        'rag.bypass_embedding_and_retrieval',
        'rag.full_context_char_threshold',
        'rag.full_text_threshold_type',
        'file.image_compression_width',
        'file.image_compression_height',
        'user.permissions',
        'ui.pending_user_overlay_title',
        'ui.pending_user_overlay_content',
        'ui.watermark',
    )

    branding = await get_site_branding(app.state.WEBUI_NAME)
    return {
        **({'onboarding': True} if onboarding else {}),
        'status': True,
        'name': branding['name'],
        'logo_url': branding['logo_url'],
        'version': VERSION,
        'default_locale': str(DEFAULT_LOCALE),
        'i18n': config.get('ui.i18n') or {},
        'oauth': {
            # Hide providers (and thus the login buttons / auto-redirect) when OAuth
            # is disabled, without clearing the admin's provider configuration.
            'providers': (
                {name: provider.get('name', name) for name, provider in OAUTH_PROVIDERS.items()}
                if config.get('oauth.enable', True)
                else {}
            ),
            'auto_redirect': config.get('oauth.auto_redirect'),
        },
        'features': {
            'slim': USE_SLIM,
            'auth_sessions': ENABLE_BEARER_SESSIONS,
            'browser_session_idle_timeout': BROWSER_SESSION_IDLE_SECONDS,
            'tether': False,
            # Public: required by login/signup page pre-auth
            'auth': WEBUI_AUTH,
            'auth_trusted_header': bool(WEBUI_AUTH_TRUSTED_EMAIL_HEADER),
            'enable_signup_password_confirmation': ENABLE_SIGNUP_PASSWORD_CONFIRMATION,
            'enable_ldap': config.get('ldap.enable'),
            'enable_signup': config.get('ui.enable_signup'),
            'enable_login_form': config.get('ui.enable_login_form'),
            'enable_websocket': ENABLE_WEBSOCKET_SUPPORT,
            **(
                {'websocket_heartbeat_interval': WEBSOCKET_HEARTBEAT_INTERVAL}
                if WEBSOCKET_HEARTBEAT_INTERVAL is not None
                else {}
            ),
            # Authenticated: only consumed by logged-in frontend
            **(
                {
                    'enable_api_keys': config.get('auth.enable_api_keys'),
                    'enable_password_change_form': config.get('ui.enable_password_change_form'),
                    'enable_version_update_check': ENABLE_VERSION_UPDATE_CHECK,
                    'offline_mode': OFFLINE_MODE,
                    'enable_pyodide_file_persistence': ENABLE_PYODIDE_FILE_PERSISTENCE,
                    'enable_public_active_users_count': ENABLE_PUBLIC_ACTIVE_USERS_COUNT,
                    'enable_easter_eggs': ENABLE_EASTER_EGGS,
                    'enable_plugins': ENABLE_PLUGINS,
                    'enable_tools': ENABLE_TOOLS,
                    'enable_functions': ENABLE_FUNCTIONS,
                    'enable_tool_servers': ENABLE_TOOL_SERVERS,
                    'enable_runtimes': False,
                    'enable_machines': ENABLE_TOOL_SERVERS
                    and any(connection.get('enabled', True) for connection in config.get('machines.connections') or []),
                    'enable_folders': config.get('folders.enable'),
                    'folder_max_file_count': config.get('folders.max_file_count'),
                    'auto_project_message_threshold': config.get('folders.auto_project_message_threshold'),
                    'chat_workspace_engine': config.get('chat.workspace_engine'),
                    'enable_channels': config.get('channels.enable'),
                    'enable_teams': config.get('teams.enable'),
                    'enable_tasks': config.get('tasks.enable'),
                    'enable_canvas': config.get('canvas.enable'),
                    'enable_artifacts': config.get('artifacts.enable'),
                    'enable_encrypted_channels': config.get('channels.encryption.enable'),
                    'enable_apps': config.get('apps.enable'),
                    'enable_calendar': config.get('calendar.enable'),
                    'enable_calendar_subscriptions': config.get('calendar.subscriptions.enable'),
                    'enable_calendar_publishing': config.get('calendar.publishing.enable'),
                    'enable_calendar_caldav': config.get('calendar.caldav.enable'),
                    'enable_automations': config.get('automations.enable'),
                    'enable_automation_webhooks': config.get('automations.webhooks.enable'),
                    'enable_notes': config.get('notes.enable'),
                    'enable_comments': config.get('comments.enable'),
                    'enable_notifications': config.get('notifications.enable'),
                    'enable_context_compaction': config.get('chat.context_compaction.enable'),
                    'enable_tool_permissions': config.get('chat.tool_permissions.enable'),
                    'enable_tool_permissions_auto': bool(
                        config.get('chat.tool_permissions.enable') and config.get('chat.tool_permissions.auto.enable')
                    ),
                    'enable_web_search': config.get('web.search.enable'),
                    'enable_web_search_confirmation': config.get('web.search.confirmation.enable'),
                    'web_search_confirmation_content': config.get('web.search.confirmation.content'),
                    'enable_code_execution': config.get('code_execution.enable'),
                    'enable_code_interpreter': config.get('code_interpreter.enable'),
                    'enable_image_generation': config.get('image_generation.enable'),
                    'enable_video_generation': config.get('video_generation.enable'),
                    'enable_autocomplete_generation': config.get('system_model.autocomplete.enable'),
                    'enable_title_generation': config.get('system_model.title.enable'),
                    'enable_follow_up_generation': config.get('system_model.follow_up.enable'),
                    'enable_tags_generation': config.get('system_model.tags.enable'),
                    'enable_community_sharing': config.get('ui.enable_community_sharing'),
                    'enable_message_rating': config.get('ui.enable_message_rating'),
                    'enable_user_webhooks': config.get('ui.enable_user_webhooks'),
                    'enable_user_status': config.get('users.enable_status'),
                    'enable_admin_export': ENABLE_ADMIN_EXPORT,
                    'enable_admin_chat_access': ENABLE_ADMIN_CHAT_ACCESS,
                    'enable_admin_analytics': ENABLE_ADMIN_ANALYTICS,
                    'enable_google_drive_integration': config.get('google_drive.enable'),
                    'enable_onedrive_integration': config.get('onedrive.enable'),
                    'enable_memories': config.get('memories.enable'),
                    'enable_subagents': config.get('subagents.enable'),
                    'enable_skill_lazy_loading': config.get('skills.lazy_loading.enable'),
                    **(
                        {
                            'enable_onedrive_personal': ENABLE_ONEDRIVE_PERSONAL,
                            'enable_onedrive_business': ENABLE_ONEDRIVE_BUSINESS,
                        }
                        if config.get('onedrive.enable')
                        else {}
                    ),
                }
                if user is not None
                else {}
            ),
        },
        **(
            {
                # Availability is checked by the client, against the model list it loads.
                'default_models': ','.join(group_defaults) if group_defaults else config.get('ui.default_models'),
                'fallback_default_models': config.get('ui.default_models'),
                'default_pinned_models': config.get('ui.default_pinned_models'),
                **({'user_count': user_count} if user_count is not None else {}),
                'code': {
                    'engine': config.get('code_execution.engine'),
                    'interpreter_engine': config.get('code_interpreter.engine'),
                },
                'file': {
                    'max_size': config.get('rag.file.max_size'),
                    'max_count': config.get('rag.file.max_count'),
                    'full_context': bool(
                        config.get('rag.full_context') or config.get('rag.bypass_embedding_and_retrieval')
                        or embedding_unavailable(config)
                    ),
                    'full_text_threshold': config.get('rag.full_context_char_threshold'),
                    'full_text_threshold_type': config.get('rag.full_text_threshold_type'),
                    'image_compression': {
                        'width': config.get('file.image_compression_width'),
                        'height': config.get('file.image_compression_height'),
                    },
                },
                'permissions': {**(config.get('user.permissions') or {})},
                'google_drive': {
                    'client_id': GOOGLE_DRIVE_CLIENT_ID,
                    'api_key': GOOGLE_DRIVE_API_KEY,
                },
                'onedrive': {
                    'client_id_personal': ONEDRIVE_CLIENT_ID_PERSONAL,
                    'client_id_business': ONEDRIVE_CLIENT_ID_BUSINESS,
                    'sharepoint_url': ONEDRIVE_SHAREPOINT_URL,
                    'sharepoint_tenant_id': ONEDRIVE_SHAREPOINT_TENANT_ID,
                },
                'ui': {
                    'default_interface_settings': config.get('ui.default_interface_settings'),
                    'visibility': config.get('ui.visibility'),
                    'pending_user_overlay_title': config.get('ui.pending_user_overlay_title'),
                    'pending_user_overlay_content': config.get('ui.pending_user_overlay_content'),
                    'response_watermark': config.get('ui.watermark'),
                    'iframe_csp': IFRAME_CSP,
                },
                'license_metadata': license_metadata,
                **(
                    {
                        'active_entries': user_count,
                    }
                    if user.role == 'admin' and license_metadata
                    else {}
                ),
            }
            if user is not None and (user.role in ['admin', 'user'])
            else {
                **(
                    {
                        'ui': {
                            'pending_user_overlay_title': config.get('ui.pending_user_overlay_title'),
                            'pending_user_overlay_content': config.get('ui.pending_user_overlay_content'),
                        }
                    }
                    if user and user.role == 'pending'
                    else {}
                ),
                **(
                    {
                        'metadata': {
                            'login_footer': license_metadata.get('login_footer', ''),
                            'auth_logo_position': license_metadata.get('auth_logo_position', ''),
                        }
                    }
                    if license_metadata
                    else {}
                ),
            }
        ),
    }


class EventWebhookForm(BaseModel):
    name: str | None = None
    url: str
    enabled: bool = True
    events: list[str] | None = None
    targets: list[dict[str, str]] | None = None


class EventWebhookUpdateForm(BaseModel):
    name: str | None = None
    url: str | None = None
    enabled: bool | None = None
    events: list[str] | None = None
    targets: list[dict[str, str]] | None = None


@app.get('/api/events')
async def get_event_catalog(user=Depends(get_admin_user)):
    return {
        'schema': VERSION,
        'events': get_event_catalog_items(),
    }


@app.get('/api/events/webhooks')
async def get_event_webhooks_api(user=Depends(get_admin_user)):
    return await get_event_webhooks()


@app.post('/api/events/webhooks')
async def create_event_webhook(request: Request, form_data: EventWebhookForm, user=Depends(get_admin_user)):
    try:
        webhook = await upsert_event_webhook(
            {
                'name': form_data.name,
                'url': form_data.url,
                'enabled': form_data.enabled,
                'events': form_data.events,
                'targets': form_data.targets,
            }
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    await publish_event(
        request,
        EVENTS.CONFIG_WEBHOOK_UPDATED,
        actor=user,
        subject_id=webhook['id'],
        subject_type='config',
        data={
            'action': 'created',
            'enabled': webhook.get('enabled'),
            'events': webhook.get('events'),
            'targets': webhook.get('targets'),
        },
    )
    return webhook


@app.put('/api/events/webhooks/{webhook_id}')
async def update_event_webhook(
    request: Request, webhook_id: str, form_data: EventWebhookUpdateForm, user=Depends(get_admin_user)
):
    webhooks = await get_event_webhooks()
    existing = next((webhook for webhook in webhooks if webhook.get('id') == webhook_id), None)
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Webhook not found')

    try:
        webhook = await upsert_event_webhook(
            {
                **existing,
                **form_data.model_dump(exclude_unset=True),
                'id': webhook_id,
            }
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    await publish_event(
        request,
        EVENTS.CONFIG_WEBHOOK_UPDATED,
        actor=user,
        subject_id=webhook_id,
        subject_type='config',
        data={
            'action': 'updated',
            'enabled': webhook.get('enabled'),
            'events': webhook.get('events'),
            'targets': webhook.get('targets'),
        },
    )
    return webhook


@app.delete('/api/events/webhooks/{webhook_id}')
async def delete_event_webhook_api(request: Request, webhook_id: str, user=Depends(get_admin_user)):
    deleted = await delete_event_webhook(webhook_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Webhook not found')

    await publish_event(
        request,
        EVENTS.CONFIG_WEBHOOK_UPDATED,
        actor=user,
        subject_id=webhook_id,
        subject_type='config',
        data={'action': 'deleted'},
    )
    return {'status': True}


@app.get('/api/version')
async def get_app_version():
    return {
        'version': VERSION,
        'deployment_id': DEPLOYMENT_ID,
    }


@app.get('/api/version/updates')
async def get_app_latest_release_version(user=Depends(get_verified_user)):
    return {'current': VERSION, 'latest': VERSION}


@app.get('/api/changelog')
async def get_app_changelog():
    return {key: CHANGELOG[key] for idx, key in enumerate(CHANGELOG) if idx < 5}


@app.get('/api/usage')
async def get_current_usage(user=Depends(get_verified_user)):
    """
    Get current usage statistics for Open WebUI.
    This is an experimental endpoint and subject to change.
    """
    try:
        # If public visibility is disabled, only allow admins to access this endpoint
        if not ENABLE_PUBLIC_ACTIVE_USERS_COUNT and user.role != 'admin':
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail='Access denied. Only administrators can view usage statistics.',
            )

        return {
            'model_ids': await get_models_in_use(),
            'user_count': await Users.get_active_user_count(),
        }
    except HTTPException:
        raise
    except Exception as e:
        log.error(f'Error getting usage statistics: {e}')
        raise HTTPException(status_code=500, detail='Internal Server Error')


# OAuth login & callback


try:
    if ENABLE_STAR_SESSIONS_MIDDLEWARE:
        redis_session_store = RedisStore(
            url=REDIS_URL,
            prefix=(f'{REDIS_KEY_PREFIX}:session:' if REDIS_KEY_PREFIX else 'session:'),
        )

        app.add_middleware(SessionAutoloadMiddleware)
        app.add_middleware(
            StarSessionsMiddleware,
            store=redis_session_store,
            cookie_name='owui-session',
            cookie_same_site=WEBUI_SESSION_COOKIE_SAME_SITE,
            cookie_https_only=WEBUI_SESSION_COOKIE_SECURE,
        )
        log.info('Using Redis for session')
    else:
        raise ValueError('No Redis URL provided')
except Exception as e:
    app.add_middleware(
        SessionMiddleware,
        secret_key=WEBUI_SECRET_KEY,
        session_cookie='owui-session',
        same_site=WEBUI_SESSION_COOKIE_SAME_SITE,
        https_only=WEBUI_SESSION_COOKIE_SECURE,
    )


async def register_client(request, client_id: str) -> bool:
    if not ENABLE_TOOL_SERVERS:
        raise HTTPException(status_code=403, detail='Tool servers are disabled')

    server_type, server_id = client_id.split(':', 1)

    connection = None
    connection_idx = None

    tool_server_connections = await Config.get('tool_server.connections', []) or []
    for idx, conn in enumerate(tool_server_connections):
        if conn.get('type', 'openapi') == server_type:
            info = conn.get('info') or {}
            if info.get('id') == server_id:
                connection = conn
                connection_idx = idx
                break

    if connection is None or connection_idx is None:
        log.warning(f'Unable to locate MCP tool server configuration for client {client_id} during re-registration')
        return False

    server_url = info.get('oauth_server_url') or connection.get('url')
    auth_type = connection.get('auth_type', 'none')
    oauth_scope = info.get('oauth_scope') or (connection.get('config') or {}).get('oauth_scope')
    oauth_server_key = (connection.get('config') or {}).get('oauth_server_key')

    try:
        # 重注册优先沿用原回调地址；未记录地址的旧连接仍使用原有请求上下文。
        saved_info = resolve_oauth_client_info(connection) if info.get('oauth_client_info') else {}
        if redirects := saved_info.get('redirect_uris'):
            request = SimpleNamespace(base_url=redirects[0].split('/oauth/clients/')[0])

        if auth_type == 'oauth_2.1_static':
            oauth_client_id = info.get('oauth_client_id') or saved_info.get('client_id', '')
            oauth_client_secret = info.get('oauth_client_secret') or saved_info.get('client_secret', '')
            if not saved_info and (not oauth_client_id or not oauth_client_secret):
                log.error('No stored OAuth client credentials for static client %s', client_id)
                return False
            oauth_client_info = await get_oauth_client_info_with_static_credentials(
                request,
                client_id,
                server_url,
                oauth_client_id=oauth_client_id,
                oauth_client_secret=oauth_client_secret,
                oauth_scope=oauth_scope,
            )
        elif auth_type == 'oauth_2.1_cimd':
            oauth_client_info = await get_oauth_client_info_with_client_id_metadata_document(
                request, client_id, server_url, oauth_scope=oauth_scope
            )
        else:
            oauth_client_info = await get_oauth_client_info_with_dynamic_client_registration(
                request,
                client_id,
                server_url,
                oauth_server_key,
                oauth_scope=oauth_scope,
            )

        # Without a discovery document the default endpoints would replace the saved ones
        if not oauth_client_info.issuer and saved_info.get('issuer'):
            raise ValueError(f'Could not discover the OAuth authorization server metadata for {server_url}')
    except InvalidToken:
        log.error(
            'OAuth client re-registration failed for %s: InvalidToken. '
            'Stored OAuth client data is invalid; reconnect this tool server.',
            client_id,
        )
        return False
    except Exception as e:
        log.error(
            'OAuth client re-registration failed for %s: %s',
            client_id,
            f'{type(e).__name__}: {e}' if str(e) else type(e).__name__,
        )
        return False

    try:
        connections = await Config.get('tool_server.connections', []) or []
        connections[connection_idx] = {
            **connection,
            'info': {
                **(connection.get('info') or {}),
                'oauth_client_info': encrypt_data(oauth_client_info.model_dump(mode='json')),
            },
        }
        await Config.upsert({'tool_server.connections': connections})
    except Exception as e:
        log.error(f'Failed to persist updated OAuth client info for tool server {client_id}: {e}')
        return False

    oauth_client_manager.remove_client(client_id)
    log.info('Re-registered OAuth client %s for tool server', client_id)
    return True


@app.get('/oauth/clients/{client_id}/authorize')
async def oauth_client_authorize(
    client_id: str,
    request: Request,
    response: Response,
    user=Depends(get_verified_user),
):
    # ensure_valid_client_registration
    if not ENABLE_TOOL_SERVERS:
        raise HTTPException(status_code=403, detail='Tool servers are disabled')

    client = await oauth_client_manager.get_client(client_id)
    client_info = await oauth_client_manager.get_client_info(client_id)
    if client is None or client_info is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)

    if not await oauth_client_manager._preflight_authorization_url(client, client_info):
        log.info(
            'Detected invalid OAuth client %s; attempting re-registration',
            client_id,
        )

        registered = await register_client(request, client_id)
        if not registered:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail='Failed to re-register OAuth client',
            )

        client = await oauth_client_manager.get_client(client_id)
        client_info = await oauth_client_manager.get_client_info(client_id)
        if client is None or client_info is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail='OAuth client unavailable after re-registration',
            )

        if not await oauth_client_manager._preflight_authorization_url(client, client_info):
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail='OAuth client registration is still invalid after re-registration',
            )

    return await oauth_client_manager.handle_authorize(request, client_id=client_id, user_id=user.id)


@app.get('/oauth/clients/{client_id}/metadata')
async def oauth_client_metadata(client_id: str):
    """The Client ID Metadata Document an authorization server fetches for a CIMD connector."""
    if not ENABLE_TOOL_SERVERS:
        raise HTTPException(status_code=403, detail='Tool servers are disabled')

    client_info = await oauth_client_manager.get_client_info(client_id)
    document = get_client_id_metadata_document(client_info) if client_info else None
    if document is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)

    return document


@app.get('/oauth/clients/{client_id}/callback')
async def oauth_client_callback(
    client_id: str,
    request: Request,
    response: Response,
):
    if not ENABLE_TOOL_SERVERS:
        raise HTTPException(status_code=403, detail='Tool servers are disabled')

    return await oauth_client_manager.handle_callback(
        request,
        client_id=client_id,
        response=response,
    )


@app.get('/oauth/{provider}/reauth')
async def oauth_reauthenticate(provider: str, request: Request):
    return await oauth_manager.handle_login(request, provider, reauthenticate=True)


@app.get('/oauth/{provider}/login')
async def oauth_login(provider: str, request: Request):
    return await oauth_manager.handle_login(request, provider)


@app.get('/oauth/{provider}/login/callback')
@app.get('/oauth/{provider}/callback')  # Legacy endpoint
async def oauth_login_callback(
    provider: str,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_async_session),
):
    """Handle the OAuth provider callback.

    Resolution order:
    1. Match by subject ID bound to the provider.
    2. If ``OAUTH_MERGE_ACCOUNTS_BY_EMAIL`` is enabled, match by email
       (note: some providers do not verify email addresses).
    3. If no match and ``ENABLE_OAUTH_SIGNUP`` is enabled, create a new user
       (fails if the email is already registered).
    """
    return await oauth_manager.handle_callback(request, provider, response, db=db)


# OIDC Back-Channel Logout


@app.post('/oauth/backchannel-logout')
async def oauth_backchannel_logout(
    request: Request,
    db: AsyncSession = Depends(get_async_session),
):
    if not ENABLE_OAUTH_BACKCHANNEL_LOGOUT:
        raise HTTPException(status_code=404)
    return await oauth_manager.handle_backchannel_logout(request, db=db)


@app.get('/manifest.json')
async def get_manifest_json():
    external_pwa_manifest_url = getattr(app.state, 'EXTERNAL_PWA_MANIFEST_URL', None)
    if external_pwa_manifest_url:
        # LICENSE covers this install-time Open WebUI branding surface, including
        # names, logos, manifests, metadata, and surrounding UI.
        # Do not alter, remove, obscure, or replace it except as LICENSE permits:
        # https://docs.openwebui.com/license.
        session = await get_session()
        async with session.get(
            external_pwa_manifest_url,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
        ) as r:
            r.raise_for_status()
            return await r.json()
    else:
        # LICENSE covers this generated Open WebUI install branding surface,
        # including names, logos, manifests, metadata, and surrounding UI.
        # Do not alter, remove, obscure, or replace it except as LICENSE permits:
        # https://docs.openwebui.com/license.
        branding = await get_site_branding(app.state.WEBUI_NAME)
        custom_logo = branding['logo_url'] != DEFAULT_LOGO_URL
        return {
            'name': branding['name'],
            'short_name': branding['name'],
            'description': f'{branding["name"]} is an open, extensible, user-friendly interface for AI that adapts to your workflow.',
            'start_url': '/',
            'display': 'standalone',
            'background_color': '#121212',
            'theme_color': '#121212',
            'icons': [
                # LICENSE covers this Open WebUI install icon.
                # Do not alter, remove, obscure, or replace it except as LICENSE permits:
                # https://docs.openwebui.com/license.
                {
                    'src': branding['logo_url'] if custom_logo else '/static/logo.png',
                    **({} if custom_logo else {'type': 'image/png'}),
                    'sizes': 'any' if custom_logo else '500x500',
                    'purpose': 'any',
                },
                {
                    'src': branding['logo_url'] if custom_logo else '/static/logo.png',
                    **({} if custom_logo else {'type': 'image/png'}),
                    'sizes': 'any' if custom_logo else '500x500',
                    'purpose': 'maskable',
                },
            ],
            'share_target': {
                'action': '/',
                'method': 'GET',
                'params': {'text': 'shared'},
            },
        }


@app.get('/opensearch.xml')
async def get_opensearch_xml():
    webui_url = await Config.get('webui.url')
    branding = await get_site_branding(app.state.WEBUI_NAME)
    name = escape(branding['name'])
    logo_url = branding['logo_url']
    if logo_url.startswith('/'):
        logo_url = f'{webui_url.rstrip("/")}{logo_url}'
    search_url = quoteattr(f'{webui_url.rstrip("/")}/?q={{searchTerms}}')
    # LICENSE covers this Open WebUI search identifier.
    # Do not alter, remove, obscure, or replace it except as LICENSE permits:
    # https://docs.openwebui.com/license.
    xml_content = rf"""
    <OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/" xmlns:moz="http://www.mozilla.org/2006/browser/search/">
    <ShortName>{name}</ShortName>
    <Description>Search {name}</Description>
    <InputEncoding>UTF-8</InputEncoding>
    <Image>{escape(logo_url)}</Image>
    <Url type="text/html" method="get" template={search_url}/>
    <moz:SearchForm>{escape(webui_url)}</moz:SearchForm>
    </OpenSearchDescription>
    """
    return Response(content=xml_content, media_type='application/xml')


def _sync_db_ping() -> None:
    """Verify the database is reachable with a simple SELECT 1.

    Uses a raw connection from the engine pool instead of the thread-local
    ScopedSession.  This is necessary because AppHTTPMiddleware
    deliberately skips healthcheck paths (/health, /ready, /health/db),
    so any ScopedSession opened on a healthcheck worker thread is never
    rolled back or removed.  If the session ever enters an invalid state
    (e.g. after a transient connection error), it stays broken on that
    thread permanently, causing PendingRollbackError on every subsequent
    probe — exactly the failure reported in #24605.

    A raw ``engine.connect()`` context manager obtains a fresh connection
    from the pool, executes the ping, and deterministically returns the
    connection regardless of success or failure.
    """
    with engine.connect() as conn:
        conn.execute(text('SELECT 1'))


async def async_db_ping() -> None:
    await asyncio.to_thread(_sync_db_ping)


@app.get('/health')
async def healthcheck():
    return {'status': True}


@app.get('/ready')
async def readiness_check():
    """
    Returns 200 only when the application is ready to accept traffic.
    """

    # Ensure application startup work has completed
    if not getattr(app.state, 'startup_complete', False):
        log.info('Readiness check failed: startup not complete')
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Startup not complete',
        )

    # Check database connectivity
    try:
        await async_db_ping()
    except Exception as e:
        log.warning(f'Readiness check DB ping failed: {e!r}')
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Database not ready',
        )

    # Check Redis connectivity if configured
    redis = app.state.redis
    if redis is not None:
        try:
            pong = await redis.ping()
            if pong is False:
                raise Exception('Redis PING returned False')
        except Exception as e:
            log.warning(f'Readiness check Redis ping failed: {e!r}')
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail='Redis not ready',
            )

    return {'status': True}


@app.get('/health/db')
async def check_db_health():
    """Verify database connectivity by issuing a lightweight ping."""
    try:
        await async_db_ping()
    except Exception as e:
        log.warning('Health check DB ping failed: %r', e)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Database not ready',
        )
    return {'status': True}


# Static assets & files
# Windows registry entries can override these with text/plain, which breaks module and wasm loading
mimetypes.add_type('text/javascript', '.js')
mimetypes.add_type('text/javascript', '.mjs')
mimetypes.add_type('application/wasm', '.wasm')
# Python before 3.13 only knows .webp from /etc/mime.types, which the Docker image does not ship
mimetypes.add_type('image/webp', '.webp')


@app.api_route('/static/favicon.png', methods=['GET', 'HEAD'], include_in_schema=False)
@app.api_route('/static/favicon-96x96.png', methods=['GET', 'HEAD'], include_in_schema=False)
@app.api_route('/static/favicon.svg', methods=['GET', 'HEAD'], include_in_schema=False)
@app.api_route('/static/favicon.ico', methods=['GET', 'HEAD'], include_in_schema=False)
@app.api_route('/static/apple-touch-icon.png', methods=['GET', 'HEAD'], include_in_schema=False)
@app.api_route('/static/logo.png', methods=['GET', 'HEAD'], include_in_schema=False)
@app.api_route('/static/splash.png', methods=['GET', 'HEAD'], include_in_schema=False)
@app.api_route('/static/splash-dark.png', methods=['GET', 'HEAD'], include_in_schema=False)
async def get_site_branding_asset(request: Request):
    branding = await get_site_branding(app.state.WEBUI_NAME)
    headers = {'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff'}
    logo_url = URL(branding['logo_url'])
    is_local_asset = logo_url.netloc == request.url.netloc and logo_url.path in {
        '/static/favicon.png', '/static/favicon-96x96.png', '/static/favicon.svg',
        '/static/favicon.ico', '/static/apple-touch-icon.png', '/static/logo.png',
        '/static/splash.png', '/static/splash-dark.png',
    }
    if branding['logo_url'] != DEFAULT_LOGO_URL and not is_local_asset:
        return RedirectResponse(branding['logo_url'], headers=headers)
    filename = request.url.path.rsplit('/', 1)[-1]
    file_path = os.path.join(STATIC_DIR, filename)
    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail='File not found')
    return FileResponse(file_path, headers=headers)

mimetypes.add_type('font/ttf', '.ttf')
mimetypes.add_type('font/otf', '.otf')
mimetypes.add_type('font/woff', '.woff')
mimetypes.add_type('font/woff2', '.woff2')

# Serve build-time static assets (CSS, JS, images, favicon, etc.)
app.mount('/static', StaticFiles(directory=STATIC_DIR), name='static')


@app.get('/cache/{path:path}')
async def serve_cache_file(
    path: str,
    user=Depends(get_verified_user),
):
    """Serve cached files (e.g. tool outputs) with path-traversal protection.

    Only ``image/*``, ``audio/*``, and ``video/*`` MIME types are served inline;
    everything else gets a ``Content-Disposition: attachment`` header to prevent
    XSS from user-generated HTML stored in the cache directory.
    """
    file_path = os.path.abspath(os.path.join(CACHE_DIR, path))
    # trailing os.sep is required: without it, a path resolving to a sibling
    # whose name starts with the cache-dir basename (e.g. cache_backup) passes
    cache_root = os.path.abspath(CACHE_DIR) + os.sep
    if not file_path.startswith(cache_root):
        raise HTTPException(status_code=404, detail='File not found')
    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail='File not found')

    mime, _ = mimetypes.guess_type(file_path)
    inline_safe = mime and mime.split('/', 1)[0] in {'image', 'audio', 'video'}
    headers = {'X-Content-Type-Options': 'nosniff'}
    if mime == 'image/svg+xml':
        headers['Content-Security-Policy'] = 'sandbox'
    if not inline_safe:
        headers['Content-Disposition'] = f'attachment; filename="{os.path.basename(file_path)}"'
    return FileResponse(file_path, headers=headers)


def swagger_ui_html(*args, **kwargs):
    return get_swagger_ui_html(
        *args,
        **kwargs,
        swagger_js_url='/static/swagger-ui/swagger-ui-bundle.js',
        swagger_css_url='/static/swagger-ui/swagger-ui.css',
        swagger_favicon_url='/static/swagger-ui/favicon.png',
    )


applications.get_swagger_ui_html = swagger_ui_html

if os.path.exists(FRONTEND_BUILD_DIR):
    pyodide_dir = FRONTEND_BUILD_DIR / 'pyodide'
    if os.path.exists(pyodide_dir):
        app.mount('/pyodide', CORSStaticFiles(directory=pyodide_dir), name='pyodide')

    app.mount(
        '/',
        SPAStaticFiles(directory=FRONTEND_BUILD_DIR, html=True),
        name='spa-static-files',
    )
else:
    log.warning(f"Frontend build directory not found at '{FRONTEND_BUILD_DIR}'. Serving API only.")
