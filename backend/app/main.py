import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from app.api import (
    activity,
    alerts,
    audit,
    auth,
    docker,
    hermes,
    notifications,
    processes,
    security,
    services,
    system,
    terminal,
    ws,
)
from app.core.config import get_settings
from app.core.middleware import SecurityMiddleware
from app.core.ratelimit import limiter
from app.database.session import dispose_db, init_db
from app.services import (
    alert_engine,
    docker_metrics,
    hermes_metrics,
    notifier,
    process_metrics,
    service_metrics,
    ssh_metrics,
    ufw_metrics,
)
from app.services.metrics import poll_forever

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db()
    # pollers independentes: Docker, processos ou systemd fora do ar não afetam as métricas do host
    pollers = [] if not get_settings().run_pollers else [
        asyncio.create_task(poll_forever()),
        asyncio.create_task(docker_metrics.poll_forever()),
        asyncio.create_task(process_metrics.poll_forever()),
        asyncio.create_task(service_metrics.poll_forever()),
        asyncio.create_task(ssh_metrics.poll_forever()),
        asyncio.create_task(ufw_metrics.poll_forever()),
        asyncio.create_task(hermes_metrics.poll_forever()),
        asyncio.create_task(notifier.send_forever()),
        asyncio.create_task(alert_engine.poll_forever()),
    ]
    try:
        yield
    finally:
        for task in pollers:
            task.cancel()
        for task in pollers:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await dispose_db()


def create_app() -> FastAPI:
    settings = get_settings()
    dev = settings.env == "dev"
    app = FastAPI(
        title="koi-control",
        lifespan=lifespan,
        docs_url="/api/docs" if dev else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if dev else None,
    )
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.add_middleware(SlowAPIMiddleware)
    app.add_middleware(SecurityMiddleware, allowed_origins=settings.allowed_origins)

    app.include_router(auth.router)
    app.include_router(system.router)
    app.include_router(audit.router)
    app.include_router(docker.router)
    app.include_router(processes.router)
    app.include_router(services.router)
    app.include_router(alerts.router)
    app.include_router(security.router)
    app.include_router(activity.router)
    app.include_router(hermes.router)
    app.include_router(notifications.router)
    app.include_router(terminal.router)
    app.include_router(ws.router)

    @app.get("/api/health")
    async def health() -> dict:
        return {"status": "ok"}

    dist = settings.frontend_dist
    if dist is not None and (dist / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str) -> FileResponse:
            if path == "api" or path.startswith("api/"):
                raise HTTPException(status.HTTP_404_NOT_FOUND, "rota inexistente")
            # só serve arquivos que existem dentro de dist; o resto cai no index.html
            candidate = (dist / path).resolve()
            if path and candidate.is_file() and candidate.is_relative_to(dist.resolve()):
                return FileResponse(candidate)
            return FileResponse(dist / "index.html")

    return app


app = create_app()
