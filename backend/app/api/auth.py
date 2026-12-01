from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.deps import (
    ACCESS_COOKIE,
    REFRESH_COOKIE,
    Principal,
    as_utc,
    client_ip,
    current_principal,
    session_is_active,
)
from app.core.ratelimit import limiter
from app.core.security import decode_token, encode_token, new_id, verify_password
from app.database.models import AuthSession, User
from app.database.session import get_db
from app.schemas.auth import LoginIn, MeOut
from app.services import audit

router = APIRouter(prefix="/api/auth", tags=["auth"])

INVALID_LOGIN = "usuário ou senha inválidos"


def _set_auth_cookies(response: Response, user: User, sess: AuthSession, refresh_jti: str) -> int:
    s = get_settings()
    access = encode_token(typ="access", sub=str(user.id), sid=sess.id, role=user.role, jti=new_id(), ttl=s.access_ttl_seconds)
    refresh_ttl = max(int((as_utc(sess.expires_at) - datetime.now(UTC)).total_seconds()), 1)
    refresh = encode_token(typ="refresh", sub=str(user.id), sid=sess.id, role=user.role, jti=refresh_jti, ttl=refresh_ttl)
    common = {"httponly": True, "secure": s.cookie_secure, "samesite": "strict"}
    response.set_cookie(ACCESS_COOKIE, access, max_age=s.access_ttl_seconds, path="/", **common)
    # o refresh só viaja para as rotas de auth, nunca nas demais requisições
    response.set_cookie(REFRESH_COOKIE, refresh, max_age=refresh_ttl, path="/api/auth", **common)
    return s.access_ttl_seconds


def _clear_auth_cookies(response: Response) -> None:
    s = get_settings()
    response.delete_cookie(ACCESS_COOKIE, path="/", secure=s.cookie_secure, httponly=True, samesite="strict")
    response.delete_cookie(REFRESH_COOKIE, path="/api/auth", secure=s.cookie_secure, httponly=True, samesite="strict")


@router.post("/login", response_model=MeOut)
@limiter.limit("5/minute")
async def login(request: Request, body: LoginIn, response: Response, db: AsyncSession = Depends(get_db)) -> MeOut:
    s = get_settings()
    ip = client_ip(request)
    now = datetime.now(UTC)
    user = (await db.execute(select(User).where(User.username == body.username))).scalar_one_or_none()

    locked = user is not None and user.locked_until is not None and as_utc(user.locked_until) > now
    # verifica a senha sempre, mesmo bloqueado ou inexistente: o tempo de resposta não vaza nada
    password_ok = verify_password(user.password_hash if user else None, body.password)

    if user is None or locked or not password_ok:
        if user is not None and not locked:
            user.failed_logins += 1
            if user.failed_logins >= s.login_max_failures:
                exponent = user.failed_logins - s.login_max_failures
                seconds = min(s.lockout_base_seconds * (2**exponent), s.lockout_max_seconds)
                user.locked_until = now + timedelta(seconds=seconds)
        reason = "locked" if locked else "bad_credentials"
        await audit.record(db, actor=body.username, action="auth.login", success=False, ip=ip, detail={"reason": reason})
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, INVALID_LOGIN)

    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now
    refresh_jti = new_id()
    sess = AuthSession(
        id=new_id(),
        user_id=user.id,
        current_refresh_jti=refresh_jti,
        expires_at=now + timedelta(seconds=s.refresh_ttl_seconds),
        ip=ip,
        user_agent=(request.headers.get("user-agent") or "")[:256],
    )
    db.add(sess)
    await db.flush()
    ttl = _set_auth_cookies(response, user, sess, refresh_jti)
    await audit.record(db, actor=user.username, action="auth.login", success=True, ip=ip, target=sess.id)
    return MeOut(username=user.username, role=user.role, session_expires_at=int(now.timestamp()) + ttl)


@router.post("/refresh", response_model=MeOut)
@limiter.limit("30/minute")
async def refresh(request: Request, response: Response, db: AsyncSession = Depends(get_db)) -> MeOut:
    payload = decode_token(request.cookies.get(REFRESH_COOKIE) or "", "refresh")
    if payload is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sessão expirada")
    sess = await session_is_active(db, payload["sid"])
    if sess is None:
        _clear_auth_cookies(response)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sessão expirada")

    user = await db.get(User, sess.user_id)
    if payload["jti"] != sess.current_refresh_jti or user is None:
        # um refresh antigo foi reapresentado: o token vazou. Derruba a sessão inteira.
        sess.revoked_at = datetime.now(UTC)
        await audit.record(
            db, actor=user.username if user else "?", action="auth.refresh_reuse", success=False,
            ip=client_ip(request), target=sess.id,
        )
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sessão revogada")

    sess.current_refresh_jti = new_id()
    ttl = _set_auth_cookies(response, user, sess, sess.current_refresh_jti)
    await db.commit()
    return MeOut(username=user.username, role=user.role, session_expires_at=int(datetime.now(UTC).timestamp()) + ttl)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response, db: AsyncSession = Depends(get_db)) -> Response:
    payload = decode_token(request.cookies.get(ACCESS_COOKIE) or "", "access") or decode_token(
        request.cookies.get(REFRESH_COOKIE) or "", "refresh"
    )
    if payload is not None:
        sess = await db.get(AuthSession, payload["sid"])
        if sess is not None and sess.revoked_at is None:
            sess.revoked_at = datetime.now(UTC)
            user = await db.get(User, sess.user_id)
            await audit.record(
                db, actor=user.username if user else "?", action="auth.logout", success=True,
                ip=client_ip(request), target=sess.id,
            )
    response.status_code = status.HTTP_204_NO_CONTENT
    _clear_auth_cookies(response)
    return response


@router.get("/me", response_model=MeOut)
async def me(principal: Principal = Depends(current_principal)) -> MeOut:
    return MeOut(username=principal.username, role=principal.role, session_expires_at=principal.exp)
