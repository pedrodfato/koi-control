"""Dependências de autenticação/autorização compartilhadas por HTTP e WebSocket."""

import ipaddress
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import decode_token
from app.database.models import AuthSession, User
from app.database.session import get_db

ACCESS_COOKIE = "koi_access"
REFRESH_COOKIE = "koi_refresh"

ROLE_RANK = {"viewer": 0, "admin": 1}


@dataclass(frozen=True)
class Principal:
    user_id: int
    username: str
    role: str
    sid: str
    exp: int


def as_utc(dt: datetime | None) -> datetime | None:
    # SQLite devolve datetimes "naive"; tudo que gravamos é UTC
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=UTC)


async def session_is_active(db: AsyncSession, sid: str) -> AuthSession | None:
    sess = await db.get(AuthSession, sid)
    if sess is None or sess.revoked_at is not None:
        return None
    if as_utc(sess.expires_at) <= datetime.now(UTC):
        return None
    return sess


async def principal_from_token(db: AsyncSession, token: str | None) -> Principal | None:
    if not token:
        return None
    payload = decode_token(token, "access")
    if payload is None:
        return None
    sess = await session_is_active(db, payload["sid"])
    if sess is None or str(sess.user_id) != payload["sub"]:
        return None
    user = await db.get(User, sess.user_id)
    if user is None:
        return None
    # o papel vem do banco, não do token: rebaixar um usuário vale na hora
    return Principal(user.id, user.username, user.role, sess.id, int(payload["exp"]))


async def current_principal(request: Request, db: AsyncSession = Depends(get_db)) -> Principal:
    principal = await principal_from_token(db, request.cookies.get(ACCESS_COOKIE))
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sessão inválida ou expirada")
    return principal


def require_role(min_role: str):
    async def checker(principal: Principal = Depends(current_principal)) -> Principal:
        if ROLE_RANK.get(principal.role, -1) < ROLE_RANK[min_role]:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "permissão insuficiente")
        return principal

    return checker


def client_ip(request: Request) -> str | None:
    """IP de quem fez o pedido. Atrás do Tailscale Serve o socket mostra só o gateway do
    Docker; o IP real vem no primeiro item do X-Forwarded-For. Confiável porque a porta só
    escuta em 127.0.0.1 (quem manda o cabeçalho já está na VPS). Valor inválido é ignorado."""
    peer = request.client.host if request.client else None
    if not get_settings().trust_proxy_headers:
        return peer
    first = request.headers.get("x-forwarded-for", "").split(",", 1)[0].strip()
    if not first or len(first) > 45:
        return peer
    try:
        return str(ipaddress.ip_address(first))
    except ValueError:
        return peer
