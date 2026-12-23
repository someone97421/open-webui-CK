"""浏览器会话续期、活跃时间及本人会话管理；不开放设备授权。"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from open_webui.config import BROWSER_SESSION_IDLE_SECONDS
from open_webui.models.auth_sessions import AuthSessions
from open_webui.routers.mfa import MfaRoute
from open_webui.utils.auth import decode_token, get_human_user, revoke_session
from open_webui.utils.rate_limit import RateLimiter
from open_webui.utils.session_binding import BrowserProof
from open_webui.utils.sessions import (
    REFRESH_COOKIE,
    digest,
    require_same_origin,
    rotate_session,
    set_browser_cookies,
)
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter(route_class=MfaRoute)
limiter = RateLimiter(limit=30, window=60)


async def throttle(request, key: str | None = None):
    key = key or (request.client.host if request.client else 'unknown')
    if await limiter.is_limited(getattr(request.app.state, 'redis', None), 'sessions:' + digest(key)):
        raise HTTPException(429, 'Too many login attempts. Try again shortly.')


class BrowserRefreshForm(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID
    proof: BrowserProof | None = None
    socket_id: str | None = Field(default=None, min_length=1, max_length=128)


@router.post('/refresh/browser')
async def refresh_browser(form: BrowserRefreshForm, request: Request, response: Response):
    await require_same_origin(request)
    token = request.cookies.get(REFRESH_COOKIE)
    if not token:
        # An ordinary visit to the sign-in page has no session to resume.
        return None
    # Every page load renews, so limit each session rather than a shared address.
    await throttle(request, (decode_token(token) or {}).get('sid'))
    result = await rotate_session(
        token, form.request_id, browser=True, browser_proof=form.proof, socket_id=form.socket_id
    )
    set_browser_cookies(request, response, result)
    return {'expires_at': result['expires_at']}


@router.post('/activity', status_code=204)
async def record_browser_activity(request: Request, user=Depends(get_human_user)):
    await require_same_origin(request)
    if not request.cookies.get('token') or request.headers.get('authorization'):
        raise HTTPException(403, 'A browser session is required.')
    if BROWSER_SESSION_IDLE_SECONDS > 0:
        if not await AuthSessions.record_activity(request.state.claims['sid'], user.id):
            raise HTTPException(401, 'Session expired or revoked.')


@router.get('')
async def list_sessions(user=Depends(get_human_user)):
    return await AuthSessions.list(user.id)


@router.delete('/{session_id}')
async def revoke(session_id: UUID, user=Depends(get_human_user)):
    if not await revoke_session(str(session_id), user.id):
        raise HTTPException(404, 'Session not found.')
    return {'status': True}
