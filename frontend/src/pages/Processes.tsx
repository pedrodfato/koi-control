import { useEffect, useMemo, useState } from "react";
import { Panel } from "../components/Panel";
import { TimeChart, type ChartSeries } from "../components/TimeChart";
import { api } from "../services/api";
import { duration, mb, pct } from "../services/format";
import type { HistoryRange, Proc, ProcHistory, ProcMetric, ProcSnapshot } from "../services/types";

const RANGES: HistoryRange[] = ["1h", "6h", "24h", "7d"];
const PALETTE = ["#d9702a", "#3a9bc8", "#7fb069", "#c9a227", "#b56fd0"];
const MAX_ROWS = 200;

type SortKey = "cpu" | "mem" | "time";
const SORTS: Record<SortKey, { label: string; cmp: (a: Proc, b: Proc) => number }> = {
  cpu: { label: "CPU", cmp: (a, b) => b.cpu_percent - a.cpu_percent || b.mem_rss - a.mem_rss },
  mem: { label: "RAM", cmp: (a, b) => b.mem_rss - a.mem_rss || b.cpu_percent - a.cpu_percent },
  // mais antigo primeiro = há mais tempo rodando
  time: { label: "tempo", cmp: (a, b) => a.create_time - b.create_time },
};

const STATUS: Record<string, { text: string; tone: string }> = {
  running: { text: "rodando", tone: "text-ok" },
  sleeping: { text: "dormindo", tone: "text-ink-2" },
  idle: { text: "ocioso", tone: "text-ink-3" },
  "disk-sleep": { text: "aguardando E/S", tone: "text-warn" },
  stopped: { text: "parado", tone: "text-warn" },
  zombie: { text: "zumbi", tone: "text-crit" },
};

function age(seconds: number): string {
  return seconds < 60 ? "<1min" : duration(seconds);
}

function matches(p: Proc, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  if (/^\d+$/.test(q)) return p.pid === Number(q);
  return [p.name, p.exe_name, p.user].some((v) => v?.toLowerCase().includes(q));
}

type Props = { processes: ProcSnapshot | null };

export function Processes({ processes }: Props) {
  const [paused, setPaused] = useState<ProcSnapshot | null>(null);
  const [sort, setSort] = useState<SortKey>("cpu");
  const [query, setQuery] = useState("");
  const view = paused ?? processes;

  const rows = useMemo(() => {
    const list = (view?.processes ?? []).filter((p) => matches(p, query));
    return list.sort(SORTS[sort].cmp);
  }, [view, query, sort]);

  const now = view?.ts ?? Date.now() / 1000;
  const s = view?.summary;

  return (
    <div className="space-y-4">
      <header className="glass flex flex-wrap items-end justify-between gap-x-6 gap-y-2 p-4 sm:p-5">
        <div>
          <h1 className="font-display text-3xl font-semibold tracking-tight sm:text-4xl">Processos</h1>
          <p className="mt-1 font-mono text-xs text-ink-3">somente leitura · lido de /proc, sem argumentos de linha de comando</p>
        </div>
        <dl className="tnum grid grid-cols-4 gap-x-6 font-mono text-xs">
          <div>
            <dt className="text-ink-3">total</dt>
            <dd>{s ? s.total : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">rodando</dt>
            <dd>{s ? s.running : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">zumbis</dt>
            <dd className={s?.zombie ? "text-crit" : ""}>{s ? s.zombie : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">threads</dt>
            <dd>{s ? s.threads : "—"}</dd>
          </div>
        </dl>
      </header>

      {view && !view.available && (
        <p role="alert" className="glass flex items-center gap-2 p-3 text-sm">
          <span aria-hidden="true" className="text-crit">
            ▲
          </span>
          Sem lista de processos ({view.error}). Verifique <code className="font-mono">systemctl status koi-agent</code>.
        </p>
      )}

      <Panel
        title="Processos ativos"
        aside={
          <div className="flex flex-wrap items-center gap-2 font-mono text-xs">
            <label className="sr-only" htmlFor="proc-search">
              Buscar por PID, nome ou usuário
            </label>
            <input
              id="proc-search"
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="PID, nome ou usuário"
              maxLength={64}
              className="w-44 rounded-md border border-rim bg-white/5 px-2 py-1 text-ink placeholder:text-ink-3"
            />
            {(Object.keys(SORTS) as SortKey[]).map((k) => (
              <button
                key={k}
                type="button"
                aria-pressed={k === sort}
                onClick={() => setSort(k)}
                className={`rounded-md px-2 py-1 ${k === sort ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
              >
                {SORTS[k].label}
              </button>
            ))}
            <button
              type="button"
              aria-pressed={paused !== null}
              onClick={() => setPaused(paused ? null : processes)}
              className="rounded-md px-2 py-1 text-ink-3 hover:text-ink"
            >
              {paused ? "▶ retomar" : "❚❚ pausar"}
            </button>
          </div>
        }
      >
        {!view ? (
          <p className="py-6 text-center text-sm text-ink-3">Aguardando a primeira coleta…</p>
        ) : rows.length === 0 ? (
          <p className="py-6 text-center text-sm text-ink-3">Nenhum processo encontrado.</p>
        ) : (
          <div className="-mx-1 overflow-x-auto">
            <table className="tnum w-full min-w-[820px] text-left font-mono text-xs">
              <thead className="text-ink-3">
                <tr>
                  <th className="px-1 pb-2 font-normal">processo</th>
                  <th className="px-1 pb-2 text-right font-normal">PID</th>
                  <th className="px-1 pb-2 text-right font-normal">PPID</th>
                  <th className="px-1 pb-2 font-normal">usuário</th>
                  <th className="px-1 pb-2 text-right font-normal">CPU</th>
                  <th className="px-1 pb-2 text-right font-normal">RAM</th>
                  <th className="pb-2 pl-4 pr-1 font-normal">estado</th>
                  <th className="px-1 pb-2 text-right font-normal">rodando há</th>
                  <th className="px-1 pb-2 text-right font-normal">threads</th>
                </tr>
              </thead>
              <tbody>
                {rows.slice(0, MAX_ROWS).map((p) => {
                  const st = STATUS[p.status] ?? { text: p.status, tone: "text-ink-2" };
                  return (
                    <tr key={`${p.pid}-${p.create_time}`} className={`border-t border-rim ${p.status === "zombie" ? "bg-crit/10" : ""}`}>
                      <td className="px-1 py-1.5 text-ink">
                        {p.name}
                        {p.exe_name && p.exe_name !== p.name && <span className="text-ink-3"> · {p.exe_name}</span>}
                      </td>
                      <td className="px-1 py-1.5 text-right">{p.pid}</td>
                      <td className="px-1 py-1.5 text-right text-ink-3">{p.ppid ?? "—"}</td>
                      <td className="px-1 py-1.5 text-ink-2">{p.user ?? "—"}</td>
                      <td className="px-1 py-1.5 text-right">{pct(p.cpu_percent)}</td>
                      <td className="px-1 py-1.5 text-right">
                        {mb(p.mem_rss)} <span className="text-ink-3">{pct(p.mem_percent)}</span>
                      </td>
                      <td className={`py-1.5 pl-4 pr-1 ${st.tone}`}>{st.text}</td>
                      <td className="px-1 py-1.5 text-right text-ink-2">{p.create_time ? age(now - p.create_time) : "—"}</td>
                      <td className="px-1 py-1.5 text-right text-ink-2">{p.threads}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            <p className="mt-2 font-mono text-xs text-ink-3">
              {rows.length > MAX_ROWS ? `mostrando ${MAX_ROWS} de ${rows.length} · ` : ""}
              {view.truncated ? "o agent cortou a lista em 2000 processos · " : ""}
              {paused ? "pausado" : "atualiza a cada 5 s"}
            </p>
          </div>
        )}
      </Panel>

      <ProcessHistory />
    </div>
  );
}

function ProcessHistory() {
  const [range, setRange] = useState<HistoryRange>("1h");
  const [metric, setMetric] = useState<ProcMetric>("cpu");
  const [hist, setHist] = useState<ProcHistory | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .get<ProcHistory>(`/api/processes/history?range=${range}&metric=${metric}`)
        .then((h) => alive && setHist(h))
        .catch(() => undefined);
    load();
    const id = window.setInterval(load, 60_000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [range, metric]);

  const fmt = metric === "cpu" ? pct : mb;
  const series: ChartSeries[] = useMemo(
    () => (hist?.series ?? []).map((s, i) => ({ label: `${s.name} (${s.user})`, color: PALETTE[i % PALETTE.length], format: fmt })),
    [hist, fmt],
  );
  const values = useMemo(() => (hist?.series ?? []).map((s) => s.values), [hist]);
  // as séries do TimeChart são fixas por instância: troca de processos = gráfico novo
  const chartKey = `${metric}-${(hist?.series ?? []).map((s) => s.key).join("|")}`;

  return (
    <Panel
      title="Maiores consumidores · histórico"
      aside={
        <div className="flex gap-1 font-mono text-xs">
          {(["cpu", "mem"] as ProcMetric[]).map((m) => (
            <button
              key={m}
              type="button"
              aria-pressed={m === metric}
              onClick={() => setMetric(m)}
              className={`rounded-md px-2 py-1 ${m === metric ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
            >
              {m === "cpu" ? "CPU" : "RAM"}
            </button>
          ))}
          <span className="mx-1 text-ink-3">·</span>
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
      {hist && hist.t.length >= 2 ? (
        <TimeChart
          key={chartKey}
          t={hist.t}
          values={values}
          series={series}
          height={200}
          yFormat={fmt}
          ariaLabel={`Histórico de ${metric === "cpu" ? "CPU" : "memória"} dos maiores consumidores`}
        />
      ) : (
        <p className="py-6 text-center text-sm text-ink-3">Histórico ainda curto: o top-10 é gravado a cada minuto.</p>
      )}
    </Panel>
  );
}
