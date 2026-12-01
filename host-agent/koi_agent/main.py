import asyncio
import logging
import os
import signal

from koi_agent.config import AgentConfig
from koi_agent.server import AgentServer


async def _run() -> None:
    server = AgentServer(AgentConfig.from_env())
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
    logging.basicConfig(
        level=os.environ.get("KOI_AGENT_LOG_LEVEL", "INFO"),
        format="%(levelname)s %(name)s: %(message)s",  # journald já carimba a hora
    )
    asyncio.run(_run())


if __name__ == "__main__":
    main()
