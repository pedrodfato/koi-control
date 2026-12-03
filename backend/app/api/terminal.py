"""Terminal administrativo: uma rota que recebe uma LINHA e devolve LINHAS de texto.

A linha nunca vira comando do host: services/terminal.parse() a casa com o catálogo e
valida cada argumento; só então o comando roda, com timeout e teto de saída. Só admin,
com CSRF (middleware) e rate limit. Toda tentativa executada ou recusada vai para a
auditoria com a linha normalizada; o conteúdo da saída nunca.
"""

import asyncio
import time

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Principal, client_ip, require_role
from app.core.ratelimit import limiter
from app.database.session import get_db
from app.services import audit, terminal

router = APIRouter(prefix="/api/terminal", tags=["terminal"])


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # o limite real (200 e allowlist) é aplicado em parse(); aqui só corta abuso de tamanho
    line: str = Field(max_length=1000)
    confirm: bool = False


@router.post("/run")
@limiter.limit("30/minute")
async def run(request: Request, body: RunIn, principal: Principal = Depends(require_role("admin")),
              db: AsyncSession = Depends(get_db)) -> dict:
    started = time.monotonic()
    try:
        cmd, values = terminal.parse(body.line)
    except terminal.TerminalError as exc:
        shown = terminal.clean_output([body.line[:60]])[0][0] if body.line else ""
        await audit.record(db, actor=principal.username, action="terminal.exec", success=False, ip=client_ip(request),
                           detail={"line": shown, "reason": "rejeitado"})
        return {"ok": False, "error": exc.message, "lines": []}
    line = terminal.normalize(cmd, values)
    if cmd.confirm and not body.confirm:
        return {"ok": False, "needs_confirm": True, "prompt": f"{line}: {cmd.confirm}. continuar? [s/N]", "lines": []}
    try:
        raw = await asyncio.wait_for(cmd.handler(values), timeout=terminal.TIMEOUT)
        lines, truncated = terminal.clean_output(raw)
        ok, error = True, None
    except terminal.TerminalError as exc:
        lines, truncated, ok, error = [], False, False, exc.message
    except TimeoutError:
        lines, truncated, ok, error = [], False, False, f"tempo esgotado ({terminal.TIMEOUT:.0f} s)"
    ms = int((time.monotonic() - started) * 1000)
    await audit.record(db, actor=principal.username, action="terminal.exec", success=ok, ip=client_ip(request),
                       target=cmd.name, detail={"line": line, "lines": len(lines), "truncated": truncated, "ms": ms,
                                                **({"reason": error} if error else {})})
    return {"ok": ok, "error": error, "lines": lines, "truncated": truncated, "ms": ms}
