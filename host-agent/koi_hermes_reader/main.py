import asyncio
import logging
import os
import signal

from koi_agent.config import AgentConfig
from koi_agent.server import AgentServer
from koi_hermes_reader.registry import LOGS_DIR, HermesRegistry


async def _run() -> None:
    config = AgentConfig.from_env(prefix="KOI_HERMES_READER_", default_socket="/run/koi-hermes/reader.sock")
    if not config.allowed_uids:
        raise SystemExit("defina KOI_HERMES_READER_ALLOWED_USERS (ex.: koi-agent)")
    server = AgentServer(config, HermesRegistry(os.environ.get("KOI_HERMES_READER_LOGS_DIR", LOGS_DIR)))
    await server.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    serve = asyncio.create_task(server.serve_forever())
    await stop.wait()
    serve.cancel()
    await server.close()


def main() -> None:
    logging.basicConfig(level=os.environ.get("KOI_HERMES_READER_LOG_LEVEL", "INFO"),
                        format="%(levelname)s %(name)s: %(message)s")
    asyncio.run(_run())


if __name__ == "__main__":
    main()
