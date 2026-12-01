"""Cabeçalhos de segurança e proteção CSRF.

CSRF em duas camadas, além dos cookies SameSite=Strict:
1. métodos mutáveis exigem o cabeçalho X-Koi-CSRF. Um site de terceiros não
   consegue enviá-lo sem um preflight CORS, e a API não responde a CORS;
2. se o navegador mandar Origin, ele precisa estar na allowlist.
"""

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSRF_HEADER = "x-koi-csrf"

CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self' data:",
    "font-src 'self'",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])

SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
}


def origin_allowed(origin: str | None, allowed: list[str]) -> bool:
    return origin is not None and origin in allowed


class SecurityMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, allowed_origins: list[str]) -> None:
        super().__init__(app)
        self.allowed_origins = allowed_origins

    async def dispatch(self, request: Request, call_next):
        if request.url.path.startswith("/api/") and request.method not in SAFE_METHODS:
            origin = request.headers.get("origin")
            if origin is not None and not origin_allowed(origin, self.allowed_origins):
                return self._forbid("origem não permitida")
            if request.headers.get(CSRF_HEADER) != "1":
                return self._forbid("cabeçalho CSRF ausente")

        response = await call_next(request)
        for key, value in SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def _forbid(self, detail: str) -> JSONResponse:
        resp = JSONResponse({"detail": detail}, status_code=403)
        for key, value in SECURITY_HEADERS.items():
            resp.headers[key] = value
        return resp
