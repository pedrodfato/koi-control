"""Servidor Unix socket: uma requisição JSON por linha, uma resposta por linha."""

import asyncio
import contextlib
import grp
import json
import logging
import os
import stat

from koi_shared import MAX_FRAME_BYTES, AgentRequest, AgentResponse, ErrorBody
from pydantic import ValidationError

from koi_agent.config import AgentConfig
from koi_agent.operations.registry import OpError, Registry
from koi_agent.security.peercred import is_allowed, peer_cred

log = logging.getLogger("koi_agent")


class AgentServer:
    def __init__(self, config: AgentConfig, registry: Registry | None = None) -> None:
        self.config = config
        self.registry = registry or Registry(config.docker_reader_socket, config.journal_reader_socket,
                                             config.hermes_reader_socket)
        self._server: asyncio.base_events.Server | None = None

    async def start(self) -> None:
        path = self.config.socket_path
        if len(os.fsencode(path)) > 107:  # sun_path tem 108 bytes no Linux
            raise RuntimeError(f"caminho do socket longo demais (máx. 107 bytes): {path}")
        self._remove_stale_socket(path)
        old_umask = os.umask(0o117)  # socket nasce 0660, nunca acessível a "outros"
        try:
            self._server = await asyncio.start_unix_server(self._handle, path=path, limit=MAX_FRAME_BYTES)
        finally:
            os.umask(old_umask)
        os.chmod(path, 0o660)
        if self.config.socket_group:
            gid = grp.getgrnam(self.config.socket_group).gr_gid
            if os.stat(path).st_gid != gid:
                # uid -1 = mantém o dono. Trocar só o grupo para um grupo do qual o
                # processo faz parte não exige CAP_CHOWN.
                os.chown(path, -1, gid)
        log.info("ouvindo em %s", path)

    async def serve_forever(self) -> None:
        assert self._server is not None
        async with self._server:
            await self._server.serve_forever()

    async def close(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.config.socket_path)

    @staticmethod
    def _remove_stale_socket(path: str) -> None:
        try:
            mode = os.lstat(path).st_mode
        except FileNotFoundError:
            return
        if not stat.S_ISSOCK(mode):
            raise RuntimeError(f"{path} existe e não é um socket; recusando sobrescrever")
        os.unlink(path)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        sock = writer.get_extra_info("socket")
        cred = peer_cred(sock)
        if not is_allowed(cred, self.config.allowed_uids, self.config.allowed_gids):
            log.warning("conexão recusada: pid=%s uid=%s gid=%s", cred.pid, cred.uid, cred.gid)
            writer.close()
            return
        try:
            while True:
                try:
                    line = await asyncio.wait_for(reader.readline(), timeout=self.config.idle_timeout)
                except (TimeoutError, asyncio.LimitOverrunError, ValueError):
                    break
                if not line:
                    break
                response = await self._dispatch(line, cred.uid)
                writer.write(response.model_dump_json().encode() + b"\n")
                await writer.drain()
        except (ConnectionResetError, BrokenPipeError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _dispatch(self, line: bytes, uid: int) -> AgentResponse:
        try:
            req = AgentRequest.model_validate(json.loads(line))
        except (json.JSONDecodeError, UnicodeDecodeError, ValidationError):
            return AgentResponse(id="invalid", ok=False, error=ErrorBody(code="bad_request", message="requisição malformada"))

        try:
            handler, params = self.registry.resolve(req.op, req.params)
            result = await asyncio.wait_for(asyncio.to_thread(handler, params), timeout=self.config.op_timeout)
        except OpError as exc:
            log.warning("op=%s uid=%s erro=%s", req.op, uid, exc.code)
            return AgentResponse(id=req.id, ok=False, error=ErrorBody(code=exc.code, message=exc.message))
        except TimeoutError:
            log.error("op=%s uid=%s timeout", req.op, uid)
            return AgentResponse(id=req.id, ok=False, error=ErrorBody(code="timeout", message="operação excedeu o tempo limite"))
        except Exception:
            log.exception("op=%s uid=%s falhou", req.op, uid)
            return AgentResponse(id=req.id, ok=False, error=ErrorBody(code="internal", message="falha interna no agent"))

        log.debug("op=%s uid=%s ok", req.op, uid)
        return AgentResponse(id=req.id, ok=True, result=result)
