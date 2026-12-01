"""Operações docker.* do contrato, executadas pelo koi-docker-reader."""

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from koi_shared import OPS
from pydantic import BaseModel

from koi_agent.operations.registry import ContractRegistry, Handler, OpError
from koi_docker_reader import logs, sanitize, stats
from koi_docker_reader.client import MAX_LOG_BYTES, DockerAPIError, DockerClient, container_path

MAX_CONTAINERS = 200
STATS_WORKERS = 4  # o /stats leva ~1-2 s por container; teto para não pesar no daemon


def _docker(fn):
    """Traduz erros do Docker em OpError tipado."""

    def wrapper(params: BaseModel) -> Any:
        try:
            return fn(params)
        except DockerAPIError as exc:
            raise OpError(exc.code, exc.message) from exc

    return wrapper


class DockerRegistry(ContractRegistry):
    def __init__(self, client: DockerClient | None = None) -> None:
        self.client = client or DockerClient()
        handlers: dict[str, Handler] = {
            "docker.info": _docker(self.info),
            "docker.containers.list": _docker(self.list_containers),
            "docker.containers.inspect": _docker(self.inspect),
            "docker.containers.stats": _docker(self.stats),
            "docker.containers.logs": _docker(self.logs),
            "docker.images.list": _docker(self.images),
        }
        wrong = [n for n in handlers if OPS[n].service != "docker"]
        if wrong:
            raise RuntimeError(f"o reader só executa operações docker: {wrong}")
        super().__init__(handlers)

    def info(self, _p: BaseModel) -> dict:
        return sanitize.info(self.client.get_json("/version"), self.client.get_json("/info"))

    def _ids(self, all_: bool) -> list[str]:
        listing = self.client.get_json("/containers/json", {"all": True} if all_ else {})
        ids = [c.get("Id") for c in listing if isinstance(c, dict) and isinstance(c.get("Id"), str)]
        return ids[:MAX_CONTAINERS]

    def list_containers(self, _p: BaseModel) -> list[dict]:
        out = []
        for cid in self._ids(all_=True):
            try:
                out.append(sanitize.container(self.client.get_json(container_path(cid, "json"))))
            except DockerAPIError as exc:
                if exc.code != "not_found":  # removido entre a listagem e o inspect
                    raise
        return sorted(out, key=lambda c: c["name"])

    def inspect(self, p: BaseModel) -> dict:
        return sanitize.container(self.client.get_json(container_path(p.ref, "json")))

    def _one_stats(self, ref: str) -> dict:
        raw = self.client.get_json(container_path(ref, "stats"), {"stream": False})
        result = stats.compute(raw)
        name = raw.get("name") if isinstance(raw, dict) else None
        result["id"] = raw.get("id") if isinstance(raw, dict) and isinstance(raw.get("id"), str) else None
        result["name"] = name.lstrip("/") if isinstance(name, str) else None
        return result

    def stats(self, p: BaseModel) -> dict:
        if p.ref:
            return {"containers": [self._one_stats(p.ref)]}
        ids = self._ids(all_=False)
        results: list[dict] = []
        with ThreadPoolExecutor(max_workers=STATS_WORKERS) as pool:
            for cid, fut in [(cid, pool.submit(self._one_stats, cid)) for cid in ids]:
                try:
                    results.append(fut.result())
                except DockerAPIError as exc:
                    if exc.code != "not_found":
                        results.append({"id": cid, "error": exc.code})
        return {"containers": results}

    def logs(self, p: BaseModel) -> dict:
        detail = sanitize.container(self.client.get_json(container_path(p.ref, "json")))
        query: dict[str, Any] = {"stdout": True, "stderr": True, "tail": p.tail, "timestamps": True}
        if p.since_seconds:
            query["since"] = int(time.time()) - p.since_seconds
        body, ctype, truncated = self.client.get_raw(container_path(p.ref, "logs"), query, limit=MAX_LOG_BYTES)
        multiplexed = "multiplexed" in ctype or ("raw-stream" not in ctype and not detail["tty"])
        parsed = logs.parse(body, multiplexed, truncated)
        return {
            "id": detail["id"], "name": detail["name"],
            "tail": p.tail, "since_seconds": p.since_seconds, **parsed,
        }

    def images(self, _p: BaseModel) -> list[dict]:
        raw = self.client.get_json("/images/json")
        return [sanitize.image(i) for i in (raw if isinstance(raw, list) else [])][:500]
