import asyncio
import json
import os

import pytest

from koi_agent.config import AgentConfig
from koi_agent.server import AgentServer


async def _roundtrip(path: str, payload: bytes) -> dict:
    reader, writer = await asyncio.open_unix_connection(path)
    writer.write(payload + b"\n")
    await writer.drain()
    line = await reader.readline()
    writer.close()
    return json.loads(line)


@pytest.fixture
def sock_path(tmp_path):
    return str(tmp_path / "agent.sock")


def _run(coro):
    return asyncio.run(coro)


def _with_server(sock_path, allowed_uids, fn):
    async def inner():
        server = AgentServer(AgentConfig(socket_path=sock_path, allowed_uids=allowed_uids))
        await server.start()
        task = asyncio.create_task(server.serve_forever())
        try:
            return await fn()
        finally:
            task.cancel()
            await server.close()

    return _run(inner())


def test_socket_permissions(sock_path):
    async def check():
        return oct(os.stat(sock_path).st_mode & 0o777)

    assert _with_server(sock_path, frozenset({os.getuid()}), check) == "0o660"


def test_snapshot_ok(sock_path):
    resp = _with_server(
        sock_path,
        frozenset({os.getuid()}),
        lambda: _roundtrip(sock_path, json.dumps({"id": "a1", "op": "system.snapshot"}).encode()),
    )
    assert resp["ok"] is True
    assert 0 <= resp["result"]["cpu"]["percent"] <= 100
    assert resp["result"]["memory"]["total"] > 0


@pytest.mark.parametrize(
    "payload,code",
    [
        ({"id": "a1", "op": "shell.exec", "params": {"cmd": "id"}}, "unknown_op"),
        ({"id": "a1", "op": "system.snapshot", "params": {"x": 1}}, "invalid_params"),
        ({"id": "a1; rm -rf /", "op": "system.snapshot"}, "bad_request"),
        ({"id": "a1", "op": "system.snapshot", "extra": True}, "bad_request"),
    ],
)
def test_rejects(sock_path, payload, code):
    resp = _with_server(
        sock_path, frozenset({os.getuid()}), lambda: _roundtrip(sock_path, json.dumps(payload).encode())
    )
    assert resp["ok"] is False
    assert resp["error"]["code"] == code


def test_garbage_line(sock_path):
    resp = _with_server(sock_path, frozenset({os.getuid()}), lambda: _roundtrip(sock_path, b"\x00\xff not json"))
    assert resp["error"]["code"] == "bad_request"


@pytest.mark.skipif(os.getuid() == 0, reason="root é sempre permitido")
def test_peer_not_allowed(sock_path):
    async def attempt():
        reader, writer = await asyncio.open_unix_connection(sock_path)
        try:
            writer.write(b'{"id":"a","op":"agent.ping"}\n')
            await writer.drain()
            return await reader.readline()
        except (ConnectionResetError, BrokenPipeError):
            return b""

    # o agent fecha a conexão sem responder
    assert _with_server(sock_path, frozenset(), attempt) == b""
