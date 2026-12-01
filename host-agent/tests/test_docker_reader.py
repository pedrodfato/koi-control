import json
import time

import pytest

from koi_agent.operations.registry import OpError
from koi_docker_reader import client as client_mod
from koi_docker_reader.client import DockerAPIError, DockerClient, check_allowed, container_path
from koi_docker_reader.logs import MAX_LINE_CHARS, demux, parse
from koi_docker_reader.registry import DockerRegistry
from koi_docker_reader.sanitize import container
from koi_docker_reader.stats import compute
from tests.fakes import SECRET, STATS_V2, FakeDockerd, mux

C1 = "c1" * 32


@pytest.fixture
def dockerd(tmp_path):
    with FakeDockerd(str(tmp_path / "docker.sock")) as fake:
        yield fake


@pytest.fixture
def reg(dockerd):
    return DockerRegistry(DockerClient(dockerd.path, timeout=2))


def call(reg, op, params=None):
    handler, p = reg.resolve(op, params or {})
    return handler(p)


ALL_OPS = [
    ("docker.info", {}),
    ("docker.containers.list", {}),
    ("docker.containers.inspect", {"ref": "hermes"}),
    ("docker.containers.stats", {}),
    ("docker.containers.stats", {"ref": C1}),
    ("docker.containers.logs", {"ref": "hermes", "tail": 50, "since_seconds": 600}),
    ("docker.images.list", {}),
]


# ---------- só GET, só caminhos da allowlist ----------

def test_every_request_is_get_and_allowlisted(reg, dockerd):
    for op, params in ALL_OPS:
        call(reg, op, params)
    assert dockerd.requests, "nenhuma requisição registrada"
    for method, target in dockerd.requests:
        assert method == "GET", target
        path, _, query = target.partition("?")
        keys = {kv.split("=")[0] for kv in query.split("&") if kv}
        check_allowed(path, {k: 1 for k in keys})  # levanta se estiver fora da allowlist
        assert "follow" not in keys


def test_logs_query_has_tail_since_and_no_follow(reg, dockerd):
    before = int(time.time())
    call(reg, "docker.containers.logs", {"ref": "hermes", "tail": 37, "since_seconds": 600})
    target = next(t for _, t in dockerd.requests if "/logs" in t)
    q = dict(kv.split("=") for kv in target.split("?", 1)[1].split("&"))
    assert q["tail"] == "37" and q["stdout"] == "1" and q["stderr"] == "1" and q["timestamps"] == "1"
    assert before - 600 - 2 <= int(q["since"]) <= int(time.time()) - 600 + 2
    assert "follow" not in q


@pytest.mark.parametrize(
    "path,query",
    [
        ("/containers/create", {}),
        ("/containers/abc/exec", {}),
        ("/containers/abc/kill", {}),
        ("/exec/abc/start", {}),
        ("/containers/../images/json", {}),
        ("/containers/a/b/json", {}),
        ("/containers/%2e%2e/json", {}),
        ("/v1.44/containers/json", {}),
        ("/containers/abc/logs", {"follow": True}),
        ("/containers/json", {"filters": 1}),
        ("/containers/abc/logs", {"tail": "all"}),
        ("/images/abc/json", {}),
        ("/volumes", {}),
    ],
)
def test_client_refuses_anything_outside_allowlist(path, query):
    with pytest.raises(ValueError):
        check_allowed(path, query)


def test_client_has_no_method_other_than_get():
    public = {n for n in dir(DockerClient) if not n.startswith("_")}
    assert public == {"get_raw", "get_json"}
    assert "request(\"GET\"" in open(client_mod.__file__).read()
    for verb in ("POST", "PUT", "DELETE", "PATCH", "HEAD"):
        assert f'"{verb}"' not in open(client_mod.__file__).read()


def test_container_path_quotes_ref():
    # mesmo se um ref inválido escapasse do contrato, o caminho resultante sai da allowlist
    with pytest.raises(ValueError):
        check_allowed(container_path("../../images", "json"), {})
    with pytest.raises(ValueError):
        check_allowed(container_path("a?all=1", "json"), {})


# ---------- injeção e operações desconhecidas ----------

@pytest.mark.parametrize(
    "ref",
    ["../x", "..", "a/b", "a?all=1", "a#x", "%2e%2e", "-f", "", " hermes", "hermes\n", "hérmes", "a" * 129, "a;id", "$(id)"],
)
def test_injection_in_ref_is_rejected(reg, dockerd, ref):
    with pytest.raises(OpError) as exc:
        reg.resolve("docker.containers.inspect", {"ref": ref})
    assert exc.value.code == "invalid_params"
    assert dockerd.requests == []


@pytest.mark.parametrize(
    "op,params",
    [
        ("docker.containers.logs", {"ref": "hermes", "tail": 0}),
        ("docker.containers.logs", {"ref": "hermes", "tail": 1001}),
        ("docker.containers.logs", {"ref": "hermes", "since_seconds": -1}),
        ("docker.containers.logs", {"ref": "hermes", "since_seconds": 86_401}),
        ("docker.containers.logs", {"ref": "hermes", "follow": True}),
        ("docker.containers.list", {"all": True}),
        ("docker.info", {"method": "POST", "path": "/containers/create"}),
        ("docker.containers.stats", {"ref": "hermes", "stream": True}),
    ],
)
def test_bad_params_rejected(reg, dockerd, op, params):
    with pytest.raises(OpError) as exc:
        reg.resolve(op, params)
    assert exc.value.code == "invalid_params"
    assert dockerd.requests == []


@pytest.mark.parametrize(
    "op",
    ["docker.containers.kill", "docker.containers.exec", "docker.containers.create", "docker.raw", "docker.request",
     "system.snapshot", "system.info", "agent.ping", "shell.exec"],
)
def test_reader_refuses_unknown_and_non_docker_ops(reg, dockerd, op):
    with pytest.raises(OpError) as exc:
        reg.resolve(op, {})
    assert exc.value.code == "unknown_op"
    assert dockerd.requests == []


# ---------- allowlist de saída: nada sensível sai ----------

def test_no_secret_leaves_the_reader(reg):
    dump = json.dumps([call(reg, op, p) for op, p in ALL_OPS])
    assert SECRET not in dump
    for field in ('"Env"', '"Cmd"', '"Entrypoint"', '"Args"', '"Binds"', '"Source"', '"Log"', '"RegistryConfig"'):
        assert field not in dump


def test_container_fields(reg):
    c = call(reg, "docker.containers.inspect", {"ref": "hermes"})
    assert c["name"] == "hermes" and c["image"] == "hermes-hermes" and c["health"] == "healthy"
    assert c["labels"] == {"com.docker.compose.project": "hermes", "com.docker.compose.service": "hermes"}
    assert c["mounts"] == [{"type": "bind", "destination": "/opt/data", "rw": True, "name": None},
                           {"type": "volume", "destination": "/data", "rw": False, "name": "dados"}]
    assert c["ports"] == [{"container_port": "80", "protocol": "tcp", "host_ip": "127.0.0.1", "host_port": "8080"}]
    assert c["networks"] == ["hermes_default"]


def test_container_without_healthcheck(reg):
    # caso real do Hermes: sem State.Health (quebrou o template do Docker 29.10)
    cs = call(reg, "docker.containers.list")
    assert {c["name"]: c["health"] for c in cs} == {"hermes": "healthy", "sem-health": "-"}


@pytest.mark.parametrize(
    "raw",
    [None, [], "texto", {"Name": 5, "State": "x", "Config": [], "Mounts": "y", "NetworkSettings": {"Ports": 3}},
     {"State": {"Health": "quebrado"}, "Config": {"Labels": None}}],
)
def test_sanitizer_survives_garbage(raw):
    out = container(raw)
    assert out["health"] == "-" and out["mounts"] == [] and out["ports"] == []


def test_images_without_labels_and_dangling(reg):
    imgs = call(reg, "docker.images.list")
    assert imgs[0]["tags"] == ["hermes-hermes:latest"] and not imgs[0]["dangling"]
    assert imgs[1]["tags"] == [] and imgs[1]["dangling"]
    assert "labels" not in imgs[0]


# ---------- estatísticas ----------

def test_stats_cgroup_v2():
    s = compute(STATS_V2)
    assert s["cpu_percent"] == 20.0  # (1e9 / 1e10) * 2 cpus * 100
    assert s["mem_used"] == 200 << 20 and s["mem_limit"] == 1 << 30
    assert (s["net_rx_total"], s["net_tx_total"]) == (1024, 512)
    assert (s["blk_read_total"], s["blk_write_total"]) == (4096, 8192)
    assert s["pids"] == 7


def test_stats_cgroup_v1_and_first_sample():
    raw = {"cpu_stats": {"cpu_usage": {"total_usage": 5, "percpu_usage": [1, 2, 3, 4]}, "system_cpu_usage": 100},
           "precpu_stats": {},  # primeira amostra: sem precpu
           "memory_stats": {"usage": 500, "limit": 1000, "stats": {"total_inactive_file": 100}}}
    s = compute(raw)
    assert s["online_cpus"] == 4 and s["mem_used"] == 400 and s["cpu_percent"] >= 0


def test_stats_garbage_and_stopped():
    for raw in (None, {}, {"cpu_stats": "x", "memory_stats": {"usage": "muito"}}, {"networks": None}):
        s = compute(raw)
        assert s["cpu_percent"] == 0.0 and s["mem_used"] == 0.0


def test_stats_all_running(reg):
    out = call(reg, "docker.containers.stats")
    assert sorted(c["name"] for c in out["containers"]) == ["hermes", "sem-health"]


# ---------- logs ----------

def test_logs_demux_clean_and_utf8(reg):
    out = call(reg, "docker.containers.logs", {"ref": "hermes", "tail": 10})
    assert [(l["stream"], l["text"]) for l in out["lines"]] == [
        ("stdout", "OK iniciado"),
        ("stderr", "erro �� bytes ruins"),
    ]
    assert out["lines"][0]["ts"].startswith("2026-12-01T19:00:00")
    assert not out["truncated"]


def test_logs_tty_raw():
    out = parse(b"linha 1\r\nlinha \x1b]0;titulo\x07 2\n", multiplexed=False, truncated_input=False)
    assert [l["text"] for l in out["lines"]] == ["linha 1", "linha  2"]


def test_logs_partial_frame_and_caps():
    data = mux(1, b"completo\n") + mux(1, b"x" * 100)[:20]  # quadro final cortado
    assert [p for _, p in demux(data)] == [b"completo\n"]
    long = parse(mux(1, b"y" * (MAX_LINE_CHARS + 50) + b"\n"), True, False)
    assert long["lines"][0]["text"].endswith("[linha cortada]")
    big = parse(b"".join(mux(1, b"z" * 4000 + b"\n") for _ in range(200)), True, False)
    assert big["truncated"] and sum(len(l["text"]) for l in big["lines"]) <= 512 * 1024


def test_logs_input_truncated_flag():
    assert parse(mux(1, b"a\n"), True, truncated_input=True)["truncated"]


# ---------- falhas do Docker ----------

def test_docker_down(tmp_path):
    reg = DockerRegistry(DockerClient(str(tmp_path / "nao-existe.sock"), timeout=1))
    with pytest.raises(OpError) as exc:
        call(reg, "docker.info")
    assert exc.value.code == "docker_unavailable"


@pytest.mark.parametrize(
    "route,code",
    [
        ((500, {"message": "boom"}, "application/json"), "docker_error"),
        ((200, b"{nao json", "application/json"), "bad_response"),
        ((200, {"ok": 1}, "application/json", 3), "docker_timeout"),
    ],
)
def test_docker_errors_are_typed(tmp_path, route, code):
    with FakeDockerd(str(tmp_path / "d.sock"), {"/version": route, "/info": route}) as fake:
        reg = DockerRegistry(DockerClient(fake.path, timeout=1))
        with pytest.raises(OpError) as exc:
            call(reg, "docker.info")
        assert exc.value.code == code


def test_not_found(reg):
    with pytest.raises(OpError) as exc:
        call(reg, "docker.containers.inspect", {"ref": "nao-existe"})
    assert exc.value.code == "not_found"


def test_oversized_response(tmp_path, monkeypatch):
    monkeypatch.setattr(client_mod, "MAX_JSON_BYTES", 64)
    big = [{"Id": "x" * 64}] * 10
    with FakeDockerd(str(tmp_path / "d.sock"), {"/images/json": (200, big, "application/json")}) as fake:
        c = DockerClient(fake.path, timeout=1)
        with pytest.raises(DockerAPIError) as exc:
            c.get_json("/images/json")
        assert exc.value.code == "too_large"


def test_container_vanishing_between_list_and_inspect(tmp_path):
    routes = FakeDockerd.default_routes()
    del routes[f"/containers/{'c2' * 32}/json"]
    with FakeDockerd(str(tmp_path / "d.sock"), routes) as fake:
        reg = DockerRegistry(DockerClient(fake.path, timeout=2))
        assert [c["name"] for c in call(reg, "docker.containers.list")] == ["hermes"]
