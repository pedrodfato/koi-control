import { useEffect, useMemo, useState } from "react";
import { Meter, Panel } from "../components/Panel";
import { TimeChart, type ChartSeries } from "../components/TimeChart";
import { api, ApiError } from "../services/api";
import { bytes, duration, pct, rate } from "../services/format";
import type {
  DockerContainer,
  DockerContainerDetail,
  DockerHistory,
  DockerImage,
  DockerLogs,
  DockerSnapshot,
  DockerSummary,
  HistoryRange,
} from "../services/types";

const KOI = "#d9702a";
const WATER = "#3a9bc8";
const RANGES: HistoryRange[] = ["1h", "6h", "24h", "7d"];

const HEALTH: Record<string, { text: string; tone: string; glyph: string }> = {
  healthy: { text: "saudável", tone: "text-ok", glyph: "●" },
  unhealthy: { text: "com falha", tone: "text-crit", glyph: "▲" },
  starting: { text: "iniciando", tone: "text-warn", glyph: "◌" },
  "-": { text: "sem healthcheck", tone: "text-ink-3", glyph: "·" },
};

function since(iso: string | null): string {
  if (!iso || iso.startsWith("0001")) return "—";
  const s = (Date.now() - Date.parse(iso)) / 1000;
  return Number.isFinite(s) && s >= 0 ? duration(s) : "—";
}

function StateBadge({ c }: { c: DockerContainer }) {
  if (!c.running) {
    return (
      <span className="flex items-center gap-1.5 text-ink-3">
        <span aria-hidden="true">■</span>
        {c.state === "exited" ? "parado" : c.state}
      </span>
    );
  }
  const h = HEALTH[c.health] ?? HEALTH["-"];
  return (
    <span className={`flex items-center gap-1.5 ${h.tone}`}>
      <span aria-hidden="true">{h.glyph}</span>
      {c.health === "-" ? "rodando" : h.text}
    </span>
  );
}

function errorText(e: unknown): string {
  if (e instanceof ApiError && e.status === 503) return "O leitor do Docker não respondeu.";
  if (e instanceof ApiError) return e.message;
  return "Falha ao falar com a API.";
}

type Props = { docker: DockerSnapshot | null; isAdmin: boolean };

export function Docker({ docker, isAdmin }: Props) {
  const [summary, setSummary] = useState<DockerSummary | null>(null);
  const [images, setImages] = useState<DockerImage[] | null>(null);
  const [selected, setSelected] = useState<string | null>(null);

  useEffect(() => {
    api.get<DockerSummary>("/api/docker/summary").then(setSummary).catch(() => undefined);
    api
      .get<DockerImage[]>("/api/docker/images")
      // imagens com tag primeiro (as que importam); sem tag (resíduo de build) no fim
      .then((list) => setImages([...list].sort((a, b) => Number(a.dangling) - Number(b.dangling) || (b.size ?? 0) - (a.size ?? 0))))
      .catch(() => setImages([]));
  }, [docker?.available]);

  const containers = useMemo(() => docker?.containers ?? [], [docker]);
  // sem limite configurado, o Docker reporta a RAM do host como "limite"
  const hostTotal = summary?.info?.mem_total ?? null;
  const counts = useMemo(
    () => ({
      running: containers.filter((c) => c.running).length,
      stopped: containers.filter((c) => !c.running).length,
      unhealthy: containers.filter((c) => c.health === "unhealthy").length,
    }),
    [containers],
  );

  return (
    <div className="space-y-4">
      <header className="glass flex flex-wrap items-end justify-between gap-x-6 gap-y-2 p-4 sm:p-5">
        <div>
          <h1 className="font-display text-3xl font-semibold tracking-tight sm:text-4xl">Docker</h1>
          <p className="mt-1 font-mono text-xs text-ink-3">
            {summary?.info?.version ? `Docker ${summary.info.version} · API ${summary.info.api_version} · cgroup v${summary.info.cgroup_version}` : "somente leitura"}
          </p>
        </div>
        <dl className="tnum grid grid-cols-3 gap-x-6 font-mono text-xs">
          <div>
            <dt className="text-ink-3">rodando</dt>
            <dd>{docker ? counts.running : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">parados</dt>
            <dd>{docker ? counts.stopped : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">com falha</dt>
            <dd className={counts.unhealthy ? "text-crit" : ""}>{docker ? counts.unhealthy : "—"}</dd>
          </div>
        </dl>
      </header>

      {docker && !docker.available && (
        <p role="alert" className="glass flex items-center gap-2 p-3 text-sm">
          <span aria-hidden="true" className="text-crit">
            ▲
          </span>
          Sem dados do Docker ({docker.error}). Verifique <code className="font-mono">systemctl status koi-docker-reader</code>.
          As métricas do host continuam normais.
        </p>
      )}

      <Panel title="Containers" aside={<span className="font-mono text-xs text-ink-3">atualiza a cada 10 s</span>}>
        {!docker ? (
          <p className="py-6 text-center text-sm text-ink-3">Aguardando a primeira coleta…</p>
        ) : containers.length === 0 ? (
          <p className="py-6 text-center text-sm text-ink-3">Nenhum container encontrado.</p>
        ) : (
          <div className="-mx-1 overflow-x-auto">
            <table className="tnum w-full min-w-[720px] text-left font-mono text-xs">
              <thead className="text-ink-3">
                <tr>
                  <th className="px-1 pb-2 font-normal">container</th>
                  <th className="px-1 pb-2 font-normal">estado</th>
                  <th className="px-1 pb-2 text-right font-normal">CPU</th>
                  <th className="px-1 pb-2 font-normal">memória</th>
                  <th className="px-1 pb-2 text-right font-normal">rede ↓ / ↑</th>
                  <th className="px-1 pb-2 text-right font-normal">ligado há</th>
                </tr>
              </thead>
              <tbody>
                {containers.map((c) => (
                  <tr
                    key={c.name}
                    className={`cursor-pointer border-t border-rim hover:bg-white/5 ${selected === c.name ? "bg-koi/10" : ""}`}
                    onClick={() => setSelected(c.name === selected ? null : c.name)}
                  >
                    <td className="px-1 py-2">
                      <button type="button" className="text-left text-ink hover:underline" aria-expanded={selected === c.name}>
                        {c.name}
                      </button>
                      <div className="text-ink-3">{c.compose_project ? `${c.compose_project} · ` : ""}{c.image}</div>
                    </td>
                    <td className="px-1 py-2">
                      <StateBadge c={c} />
                      {c.restart_count > 0 && <div className="text-warn">{c.restart_count} reinício(s)</div>}
                    </td>
                    <td className="px-1 py-2 text-right">{c.stats ? pct(c.stats.cpu_percent) : "—"}</td>
                    <td className="w-40 px-1 py-2">
                      {c.stats ? (
                        <>
                          <div className="mb-1 text-ink-2">
                            {bytes(c.stats.mem_used)}
                            {c.stats.mem_limit ? (
                              <span className="text-ink-3">
                                {" "}
                                {hostTotal && c.stats.mem_limit >= hostTotal ? `· sem limite (host ${bytes(hostTotal)})` : `/ ${bytes(c.stats.mem_limit)}`}
                              </span>
                            ) : null}
                          </div>
                          <Meter value={c.stats.mem_percent} label={`Memória de ${c.name}`} />
                        </>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="whitespace-nowrap px-1 py-2 text-right text-ink-2">
                      {c.stats ? `${rate(c.stats.net_rx_bps)} / ${rate(c.stats.net_tx_bps)}` : "—"}
                    </td>
                    <td className="px-1 py-2 text-right text-ink-2">{c.running ? since(c.started_at) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      {selected && <ContainerDetail key={selected} name={selected} isAdmin={isAdmin} />}

      <Panel title="Imagens">
        {!images ? (
          <p className="text-sm text-ink-3">Carregando…</p>
        ) : (
          <table className="tnum w-full text-left font-mono text-xs">
            <thead className="text-ink-3">
              <tr>
                <th className="pb-2 font-normal">tag</th>
                <th className="pb-2 font-normal">id</th>
                <th className="pb-2 text-right font-normal">tamanho</th>
                <th className="pb-2 text-right font-normal">em uso</th>
              </tr>
            </thead>
            <tbody>
              {images.map((i, n) => (
                <tr key={i.id ?? `sem-id-${n}`} className="border-t border-rim">
                  <td className="py-2 text-ink">{i.tags.length ? i.tags.join(", ") : <span className="text-ink-3">sem tag</span>}</td>
                  <td className="py-2 text-ink-3">{i.id?.replace("sha256:", "").slice(0, 12)}</td>
                  <td className="py-2 text-right text-ink-2">{i.size != null ? bytes(i.size) : "—"}</td>
                  <td className="py-2 text-right text-ink-2">{i.containers != null && i.containers >= 0 ? i.containers : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Panel>
    </div>
  );
}

const CPU_S: ChartSeries[] = [{ label: "CPU", color: KOI, format: pct }];
const MEM_S: ChartSeries[] = [{ label: "Memória", color: WATER, format: (v) => bytes(v) }];
const NET_S: ChartSeries[] = [
  { label: "Entrada", color: WATER, format: rate },
  { label: "Saída", color: KOI, format: rate },
];

function ContainerDetail({ name, isAdmin }: { name: string; isAdmin: boolean }) {
  const [detail, setDetail] = useState<DockerContainerDetail | null>(null);
  const [hist, setHist] = useState<DockerHistory | null>(null);
  const [range, setRange] = useState<HistoryRange>("1h");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.get<DockerContainerDetail>(`/api/docker/containers/${encodeURIComponent(name)}`).then(setDetail).catch((e) => setError(errorText(e)));
  }, [name]);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .get<DockerHistory>(`/api/docker/containers/${encodeURIComponent(name)}/history?range=${range}`)
        .then((h) => alive && setHist(h))
        .catch(() => undefined);
    load();
    const id = window.setInterval(load, 30_000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [name, range]);

  const cpuV = useMemo(() => [hist?.cpu ?? []], [hist]);
  const memV = useMemo(() => [hist?.mem_used ?? []], [hist]);
  const netV = useMemo(() => [hist?.net_rx ?? [], hist?.net_tx ?? []], [hist]);
  const enough = (hist?.t.length ?? 0) >= 2;

  return (
    <section className="space-y-4" aria-label={`Detalhes de ${name}`}>
      <Panel
        title={`${name} · detalhes`}
        aside={
          <div role="group" aria-label="Período" className="flex gap-1 font-mono text-xs">
            {RANGES.map((r) => (
              <button
                key={r}
                type="button"
                aria-pressed={r === range}
                onClick={() => setRange(r)}
                className={`rounded-md px-2 py-1 ${r === range ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
              >
                {r}
              </button>
            ))}
          </div>
        }
      >
        {error && <p className="text-sm text-crit">{error}</p>}
        {detail && (
          <dl className="tnum mb-4 grid grid-cols-2 gap-x-6 gap-y-2 font-mono text-xs sm:grid-cols-4">
            <div>
              <dt className="text-ink-3">política de reinício</dt>
              <dd>{detail.restart_policy || "—"}</dd>
            </div>
            <div>
              <dt className="text-ink-3">redes</dt>
              <dd>{detail.networks.join(", ") || "—"}</dd>
            </div>
            <div>
              <dt className="text-ink-3">portas publicadas</dt>
              <dd>
                {detail.ports.length
                  ? detail.ports.map((p) => `${p.host_ip}:${p.host_port}→${p.container_port}/${p.protocol}`).join(", ")
                  : "nenhuma"}
              </dd>
            </div>
            <div>
              <dt className="text-ink-3">limite de memória</dt>
              <dd>{detail.limits.memory ? bytes(detail.limits.memory) : "sem limite"}</dd>
            </div>
            <div className="col-span-2 sm:col-span-4">
              <dt className="text-ink-3">montagens</dt>
              <dd>
                {detail.mounts.length
                  ? detail.mounts.map((m) => `${m.destination} (${m.type}${m.rw ? "" : ", só leitura"})`).join(" · ")
                  : "nenhuma"}
              </dd>
            </div>
          </dl>
        )}
        {!enough ? (
          <p className="py-6 text-center text-sm text-ink-3">O histórico aparece depois de alguns minutos de coleta.</p>
        ) : (
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
            <div>
              <h3 className="mb-2 font-mono text-[11px] uppercase tracking-[0.18em] text-ink-3">CPU</h3>
              <TimeChart t={hist!.t} values={cpuV} series={CPU_S} height={140} yFormat={(v) => `${v}%`} ariaLabel={`CPU de ${name}`} />
            </div>
            <div>
              <h3 className="mb-2 font-mono text-[11px] uppercase tracking-[0.18em] text-ink-3">Memória</h3>
              <TimeChart t={hist!.t} values={memV} series={MEM_S} height={140} yFormat={(v) => bytes(v, 0)} ariaLabel={`Memória de ${name}`} />
            </div>
            <div>
              <h3 className="mb-2 font-mono text-[11px] uppercase tracking-[0.18em] text-ink-3">Rede</h3>
              <TimeChart t={hist!.t} values={netV} series={NET_S} height={140} yFormat={(v) => rate(v)} ariaLabel={`Rede de ${name}`} />
            </div>
          </div>
        )}
      </Panel>
      {isAdmin && <LogsPanel name={name} />}
    </section>
  );
}

const SINCE_OPTIONS: [number, string][] = [
  [0, "tudo (até o limite)"],
  [600, "10 min"],
  [3600, "1 h"],
  [21600, "6 h"],
  [86400, "24 h"],
];

function LogsPanel({ name }: { name: string }) {
  const [tail, setTail] = useState(200);
  const [sinceS, setSinceS] = useState(3600);
  const [logs, setLogs] = useState<DockerLogs | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function load() {
    setBusy(true);
    setError(null);
    try {
      setLogs(await api.get<DockerLogs>(`/api/docker/containers/${encodeURIComponent(name)}/logs?tail=${tail}&since_seconds=${sinceS}`));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Panel
      title={`${name} · logs recentes`}
      aside={<span className="font-mono text-[11px] text-ink-3">cada consulta fica registrada na auditoria</span>}
    >
      <div className="mb-3 flex flex-wrap items-end gap-3 text-xs">
        <label className="space-y-1">
          <span className="block text-ink-3">linhas</span>
          <select value={tail} onChange={(e) => setTail(Number(e.target.value))} className="rounded-md border border-rim-strong bg-pond px-2 py-1 font-mono">
            {[50, 200, 500, 1000].map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
        <label className="space-y-1">
          <span className="block text-ink-3">período</span>
          <select value={sinceS} onChange={(e) => setSinceS(Number(e.target.value))} className="rounded-md border border-rim-strong bg-pond px-2 py-1 font-mono">
            {SINCE_OPTIONS.map(([v, l]) => (
              <option key={v} value={v}>
                {l}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          onClick={load}
          disabled={busy}
          className="rounded-lg bg-koi px-3 py-1.5 font-semibold text-pond hover:bg-koi-bright disabled:opacity-50"
        >
          {busy ? "Carregando…" : logs ? "Atualizar logs" : "Carregar logs"}
        </button>
      </div>
      {error && <p className="text-sm text-crit">{error}</p>}
      {logs && (
        <>
          {logs.truncated && <p className="mb-2 text-xs text-warn">▲ Saída cortada no limite de tamanho. Reduza o número de linhas ou o período.</p>}
          {logs.lines.length === 0 ? (
            <p className="text-sm text-ink-3">
              Nenhuma linha de stdout/stderr neste período. Tente um período maior. Se continuar vazio, o
              aplicativo provavelmente grava os logs em arquivo dentro do container, e não na saída padrão.
            </p>
          ) : (
            // texto puro: o React escapa tudo; nada de HTML vindo dos logs
            <pre className="max-h-[28rem] overflow-auto rounded-lg bg-pond/80 p-3 font-mono text-[11px] leading-relaxed">
              {logs.lines.map((l, i) => (
                <div key={i} className={l.stream === "stderr" ? "text-warn" : "text-ink-2"}>
                  <span className="text-ink-3">{l.ts ? l.ts.slice(11, 19) : ""} </span>
                  {l.stream === "stderr" && <span className="text-crit">err </span>}
                  {l.text}
                </div>
              ))}
            </pre>
          )}
        </>
      )}
    </Panel>
  );
}
