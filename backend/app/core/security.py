"""Hash de senha (argon2id) e emissão/validação de JWT."""

import time
import uuid
from typing import Literal

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.config import get_settings

_hasher = PasswordHasher()
# usado quando o usuário não existe, para o tempo de resposta não revelar isso
_DUMMY_HASH = _hasher.hash("koi-control-dummy-password")

ISSUER = "koi-control"
AUDIENCE = "koi-control-ui"
ALGORITHM = "HS256"

TokenType = Literal["access", "refresh"]


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def new_id() -> str:
    return uuid.uuid4().hex


def encode_token(*, typ: TokenType, sub: str, sid: str, role: str, jti: str, ttl: int) -> str:
    now = int(time.time())
    payload = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": sub,
        "sid": sid,
        "role": role,
        "typ": typ,
        "jti": jti,
        "iat": now,
        "exp": now + ttl,
    }
    return jwt.encode(payload, get_settings().secret_key.get_secret_value(), algorithm=ALGORITHM)


def decode_token(token: str, typ: TokenType) -> dict | None:
    try:
        payload = jwt.decode(
            token,
            get_settings().secret_key.get_secret_value(),
            algorithms=[ALGORITHM],  # lista fixa: impede o truque do alg=none
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub", "sid", "jti", "typ"]},
        )
    except jwt.PyJWTError:
        return None
    if payload.get("typ") != typ:
        return None
    return payload
