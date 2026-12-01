import { useEffect, useMemo, useState } from "react";
import { Meter, Panel } from "../components/Panel";
import { TimeChart, type ChartSeries } from "../components/TimeChart";
import type { LiveSeries } from "../hooks/useMetricsSocket";
import { api } from "../services/api";
import { bytes, duration, pct, rate } from "../services/format";
import type { History, HistoryRange, Snapshot, SystemInfo } from "../services/types";

const KOI = "#d9702a";
const WATER = "#3a9bc8";

const CPU_SERIES: ChartSeries[] = [{ label: "CPU", color: KOI, format: pct }];
const MEM_SERIES: ChartSeries[] = [{ label: "RAM", color: WATER, format: pct }];
const NET_SERIES: ChartSeries[] = [
  { label: "Entrada", color: WATER, format: rate },
  { label: "Saída", color: KOI, format: rate },
];
const HIST_SERIES: ChartSeries[] = [
  { label: "CPU", color: KOI, format: pct },
  { label: "RAM", color: WATER, format: pct },
];

type Props = { latest: Snapshot | null; series: LiveSeries; info: SystemInfo | null; agentError: string | null };

function Readout({ label, value, detail, meter }: { label: string; value: string; detail: string; meter?: number }) {
  return (
    <div className="glass flex flex-col gap-2 p-4">
      <p className="font-mono text-[11px] uppercase tracking-[0.18em] text-ink-3">{label}</p>
      <p className="tnum font-display text-3xl font-semibold leading-none tracking-tight">{value}</p>
      <p className="tnum truncate font-mono text-xs text-ink-2">{detail}</p>
      {meter !== undefined && <Meter value={meter} label={label} />}
    </div>
  );
}

function HistoryPanel() {
  const [range, setRange] = useState<HistoryRange>("1h");
  const [data, setData] = useState<History | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .get<History>(`/api/system/history?range=${range}`)
        .then((h) => alive && (setData(h), setError(null)))
        .catch((e: Error) => alive && setError(e.message));
    load();
    const id = window.setInterval(load, 30_000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [range]);

  const memPct = useMemo(
    () => (data ? data.mem_used.map((u, i) => (data.mem_total[i] ? (u / data.mem_total[i]) * 100 : 0)) : []),
    [data],
  );
  const values = useMemo(() => [data?.cpu ?? [], memPct], [data, memPct]);

  return (
    <Panel
      title="Histórico de uso"
      className="xl:col-span-2"
      aside={
        <div role="group" aria-label="Período" className="flex gap-1 font-mono text-xs">
          {(["1h", "6h", "24h", "7d"] as HistoryRange[]).map((r) => (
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
      {error && <p className="text-sm text-crit">Não foi possível carregar o histórico: {error}</p>}
      {data && data.t.length < 2 ? (
        <p className="py-10 text-center text-sm text-ink-3">
          O histórico começa a aparecer depois de alguns minutos de coleta.
        </p>
      ) : (
        <TimeChart
          t={data?.t ?? []}
          values={values}
          series={HIST_SERIES}
          height={200}
          yMax={100}
          yFormat={(v) => `${v}%`}
          ariaLabel={`CPU e RAM nas últimas ${range}`}
        />
      )}
    </Panel>
  );
}

export function Overview({ latest, series, info, agentError }: Props) {
  const root = latest?.disks.find((d) => d.mountpoint === "/") ?? latest?.disks[0];
  const cpuVals = useMemo(() => [series.cpu], [series.cpu]);
  const memVals = useMemo(() => [series.mem], [series.mem]);
  const netVals = useMemo(() => [series.rx, series.tx], [series.rx, series.tx]);

  return (
    <div className="space-y-4">
      <header className="glass flex flex-wrap items-end justify-between gap-x-6 gap-y-2 p-4 sm:p-5">
        <div>
          <h1 className="font-display text-3xl font-semibold tracking-tight sm:text-4xl">Visão geral</h1>
          <p className="mt-1 font-mono text-xs text-ink-3">
            {info ? `${info.os} · kernel ${info.kernel} · ${info.arch}` : "carregando dados do host…"}
          </p>
        </div>
        <dl className="tnum grid grid-cols-2 gap-x-6 gap-y-1 font-mono text-xs sm:grid-cols-4">
          <div>
            <dt className="text-ink-3">ligado há</dt>
            <dd>{latest ? duration(latest.uptime) : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">carga 1/5/15</dt>
            <dd>{latest ? latest.cpu.load.map((l) => l.toFixed(2)).join(" ") : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">processos</dt>
            <dd>{latest?.processes ?? "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">temperatura</dt>
            <dd>{latest?.temperature ? `${latest.temperature.max.toFixed(0)} °C` : "N/D"}</dd>
          </div>
        </dl>
      </header>

      {agentError && (
        <p role="alert" className="glass flex items-center gap-2 border-crit/50 p-3 text-sm">
          <span aria-hidden="true" className="text-crit">
            ▲
          </span>
          O host-agent não respondeu ({agentError}). Verifique com <code className="font-mono">systemctl status koi-agent</code>.
        </p>
      )}

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Readout
          label="CPU"
          value={latest ? pct(latest.cpu.percent) : "—"}
          detail={info ? `${info.cpu_logical} núcleos · ${info.cpu_model}` : "…"}
          meter={latest?.cpu.percent}
        />
        <Readout
          label="Memória"
          value={latest ? bytes(latest.memory.used) : "—"}
          detail={latest ? `${bytes(latest.memory.available)} livres de ${bytes(latest.memory.total)}` : "…"}
          meter={latest?.memory.percent}
        />
        <Readout
          label={`Disco ${root?.mountpoint ?? ""}`}
          value={root ? pct(root.percent) : "—"}
          detail={root ? `${bytes(root.free)} livres de ${bytes(root.total)}` : "…"}
          meter={root?.percent}
        />
        <Readout
          label="Rede"
          value={latest ? rate(latest.network.rx_bps) : "—"}
          detail={latest ? `entrada · saída ${rate(latest.network.tx_bps)}` : "…"}
        />
      </div>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Panel title="CPU · últimos 5 min" aside={<CoreStrip cores={latest?.cpu.per_core} />}>
          <TimeChart t={series.t} values={cpuVals} series={CPU_SERIES} yMax={100} yFormat={(v) => `${v}%`} ariaLabel="Uso de CPU nos últimos 5 minutos" />
        </Panel>
        <Panel
          title="Memória · últimos 5 min"
          aside={
            latest && latest.memory.swap_total > 0 ? (
              <span className="tnum font-mono text-xs text-ink-3">
                swap {bytes(latest.memory.swap_used)} / {bytes(latest.memory.swap_total)}
              </span>
            ) : undefined
          }
        >
          <TimeChart t={series.t} values={memVals} series={MEM_SERIES} yMax={100} yFormat={(v) => `${v}%`} ariaLabel="Uso de memória nos últimos 5 minutos" />
        </Panel>
        <Panel title="Tráfego de rede · últimos 5 min">
          <TimeChart t={series.t} values={netVals} series={NET_SERIES} yFormat={(v) => rate(v)} ariaLabel="Tráfego de rede nos últimos 5 minutos" />
        </Panel>
        <Panel title="Armazenamento">
          <table className="tnum w-full text-left font-mono text-xs">
            <thead className="text-ink-3">
              <tr>
                <th className="pb-2 font-normal">montagem</th>
                <th className="pb-2 font-normal">dispositivo</th>
                <th className="pb-2 text-right font-normal">usado</th>
                <th className="w-1/3 pb-2 pl-4 font-normal">
                  <span className="sr-only">percentual</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {latest?.disks.map((d) => (
                <tr key={d.device} className="border-t border-rim">
                  <td className="py-2 pr-2 text-ink">{d.mountpoint}</td>
                  <td className="max-w-32 truncate py-2 pr-2 text-ink-2" title={`${d.device} (${d.fstype})`}>
                    {d.device}
                  </td>
                  <td className="whitespace-nowrap py-2 text-right text-ink-2">
                    {bytes(d.used)} / {bytes(d.total)}
                  </td>
                  <td className="py-2 pl-4">
                    <Meter value={d.percent} label={`Uso de ${d.mountpoint}`} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {latest && (
            <p className="tnum mt-3 font-mono text-xs text-ink-3">
              leitura {rate(latest.disk_io.read_bps)} · escrita {rate(latest.disk_io.write_bps)}
            </p>
          )}
        </Panel>
        <HistoryPanel />
      </div>
    </div>
  );
}

function CoreStrip({ cores }: { cores?: number[] }) {
  if (!cores?.length) return null;
  return (
    <div className="flex h-4 items-end gap-0.5" aria-label="Uso por núcleo">
      {cores.map((c, i) => (
        <span
          key={i}
          title={`núcleo ${i}: ${pct(c)}`}
          className="w-1.5 rounded-sm bg-koi/80"
          style={{ height: `${Math.max(c, 4)}%` }}
        />
      ))}
    </div>
  );
}
