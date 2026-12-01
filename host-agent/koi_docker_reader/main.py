import asyncio
import logging
import os
import signal

from koi_agent.config import AgentConfig
from koi_agent.server import AgentServer
from koi_docker_reader.client import DOCKER_SOCKET, DockerClient
from koi_docker_reader.registry import DockerRegistry


async def _run() -> None:
    config = AgentConfig.from_env(prefix="KOI_DOCKER_READER_", default_socket="/run/koi-docker/reader.sock")
    if not config.allowed_uids:
        raise SystemExit("defina KOI_DOCKER_READER_ALLOWED_USERS (ex.: koi-agent)")
    client = DockerClient(os.environ.get("KOI_DOCKER_SOCKET", DOCKER_SOCKET))
    server = AgentServer(config, DockerRegistry(client))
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
    logging.basicConfig(level=os.environ.get("KOI_DOCKER_READER_LOG_LEVEL", "INFO"),
                        format="%(levelname)s %(name)s: %(message)s")
    asyncio.run(_run())


if __name__ == "__main__":
    main()
