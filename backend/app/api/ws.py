"""WebSocket de métricas ao vivo.

CORS não se aplica a WebSocket: sem conferir o Origin, qualquer site aberto no
navegador conseguiria abrir este socket com os cookies do usuário (CSWSH).
"""

import asyncio
import contextlib
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.config import get_settings
from app.core.deps import ACCESS_COOKIE, principal_from_token
from app.core.middleware import origin_allowed
from app.database.session import sessionmaker
from app.services import alert_engine, docker_metrics, process_metrics, service_metrics
from app.services.metrics import hub

router = APIRouter()

CLOSE_POLICY = 1008
CLOSE_AUTH_EXPIRED = 4401  # o cliente renova o token e reconecta


@router.websocket("/api/ws/metrics")
async def metrics_ws(ws: WebSocket) -> None:
    if not origin_allowed(ws.headers.get("origin"), get_settings().allowed_origins):
        await ws.close(code=CLOSE_POLICY)
        return
    async with sessionmaker()() as db:
        principal = await principal_from_token(db, ws.cookies.get(ACCESS_COOKIE))
    if principal is None:
        await ws.close(code=CLOSE_AUTH_EXPIRED)
        return

    await ws.accept()
    queue = hub.subscribe()

    async def sender() -> None:
        if hub.latest is not None:
            await ws.send_json({"type": "snapshot", "data": hub.latest})
        elif hub.agent_error:
            await ws.send_json({"type": "agent_status", "ok": False, "error": hub.agent_error})
        await ws.send_json({"type": "docker", "data": docker_metrics.docker_state.snapshot()})
        await ws.send_json({"type": "processes", "data": process_metrics.process_state.snapshot()})
        await ws.send_json({"type": "services", "data": service_metrics.service_state.snapshot()})
        await ws.send_json({"type": "alerts", "data": await alert_engine.get_engine().summary()})
        while True:
            await ws.send_json(await queue.get())

    async def receiver() -> None:
        # o cliente não manda nada útil; só detectamos a desconexão
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                return

    tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
    try:
        ttl = max(principal.exp - time.time(), 0)
        done, _ = await asyncio.wait(tasks, timeout=ttl, return_when=asyncio.FIRST_COMPLETED)
        if not done:
            await ws.close(code=CLOSE_AUTH_EXPIRED)
    except WebSocketDisconnect:
        pass
    finally:
        hub.unsubscribe(queue)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, Exception):
                await task
