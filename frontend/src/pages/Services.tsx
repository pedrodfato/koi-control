import { useEffect, useMemo, useState } from "react";
import { Panel } from "../components/Panel";
import { api } from "../services/api";
import { duration } from "../services/format";
import type { Svc, SvcEvent, SvcSnapshot } from "../services/types";

type StateFilter = "all" | "active" | "failed" | "inactive";
type EnabledFilter = "all" | "enabled" | "disabled" | "static";

const STATE_FILTERS: Record<StateFilter, string> = { all: "todos", active: "ativos", failed: "com falha", inactive: "inativos" };
const ENABLED_FILTERS: EnabledFilter[] = ["all", "enabled", "disabled", "static"];

const ACTIVE: Record<string, { text: string; tone: string; glyph: string }> = {
  active: { text: "ativo", tone: "text-ok", glyph: "●" },
  failed: { text: "com falha", tone: "text-crit", glyph: "▲" },
  inactive: { text: "inativo", tone: "text-ink-3", glyph: "■" },
  activating: { text: "iniciando", tone: "text-warn", glyph: "◌" },
  deactivating: { text: "parando", tone: "text-warn", glyph: "◌" },
  reloading: { text: "recarregando", tone: "text-warn", glyph: "◌" },
};

const EVENT: Record<string, { text: string; tone: string }> = {
  failed: { text: "falhou", tone: "text-crit" },
  recovered: { text: "recuperou", tone: "text-ok" },
  restarted: { text: "reiniciou", tone: "text-warn" },
  stopped: { text: "parou", tone: "text-warn" },
  started: { text: "iniciou", tone: "text-ok" },
};

function when(ts: number | null): string {
  return ts ? new Date(ts * 1000).toLocaleString("pt-BR") : "—";
}

function uptime(s: Svc, now: number): string {
  if (s.active !== "active" || !s.active_since) return "—";
  const secs = now - s.active_since;
  return secs < 60 ? "<1min" : duration(secs);
}

// disabled + ativado por socket é o normal (ex.: ssh.service via ssh.socket), não um problema
function enabledLabel(s: Svc): string {
  if (s.enabled === "disabled" && s.triggered_by.length) return `sob demanda (${s.triggered_by.join(", ")})`;
  return s.enabled ?? "—";
}

function StateBadge({ s }: { s: Svc }) {
  const st = ACTIVE[s.active] ?? { text: s.active, tone: "text-ink-2", glyph: "·" };
  return (
    <span className={`flex items-center gap-1.5 ${st.tone}`}>
      <span aria-hidden="true">{st.glyph}</span>
      {st.text}
      {s.active === "active" && s.sub !== "running" && <span className="text-ink-3">({s.sub})</span>}
    </span>
  );
}

type Props = { services: SvcSnapshot | null };

export function Services({ services }: Props) {
  const [stateF, setStateF] = useState<StateFilter>("all");
  const [enabledF, setEnabledF] = useState<EnabledFilter>("all");
  const [withUnloaded, setWithUnloaded] = useState(false);
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<string | null>(null);

  const all = useMemo(() => services?.services ?? [], [services]);
  const byUnit = useMemo(() => new Map(all.map((s) => [s.unit, s])), [all]);
  const now = services?.ts ?? Date.now() / 1000;

  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    return all.filter(
      (s) =>
        (withUnloaded || s.load !== "not-loaded") &&
        (stateF === "all" || s.active === stateF) &&
        (enabledF === "all" || s.enabled === enabledF) &&
        (!q || s.unit.toLowerCase().includes(q) || (s.description ?? "").toLowerCase().includes(q)),
    );
  }, [all, query, stateF, enabledF, withUnloaded]);

  const sum = services?.summary;
  const chosen = selected ? byUnit.get(selected) : undefined;

  return (
    <div className="space-y-4">
      <header className="glass flex flex-wrap items-end justify-between gap-x-6 gap-y-2 p-4 sm:p-5">
        <div>
          <h1 className="font-display text-3xl font-semibold tracking-tight sm:text-4xl">Serviços</h1>
          <p className="mt-1 font-mono text-xs text-ink-3">somente leitura · systemd</p>
        </div>
        <dl className="tnum grid grid-cols-4 gap-x-6 font-mono text-xs">
          <div>
            <dt className="text-ink-3">ativos</dt>
            <dd>{sum ? sum.active : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">com falha</dt>
            <dd className={sum?.failed ? "text-crit" : ""}>{sum ? sum.failed : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">inativos</dt>
            <dd>{sum ? sum.inactive : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">não carregados</dt>
            <dd>{sum ? sum.not_loaded : "—"}</dd>
          </div>
        </dl>
      </header>

      {services && !services.available && (
        <p role="alert" className="glass flex items-center gap-2 p-3 text-sm">
          <span aria-hidden="true" className="text-crit">
            ▲
          </span>
          Sem dados do systemd ({services.error}). Verifique <code className="font-mono">systemctl status koi-agent</code>.
        </p>
      )}

      <Panel title="Em destaque">
        {!services ? (
          <p className="py-4 text-center text-sm text-ink-3">Aguardando a primeira coleta…</p>
        ) : (
          <ul className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
            {services.highlights.map((unit) => {
              const s = byUnit.get(unit);
              return (
                <li key={unit}>
                  <button
                    type="button"
                    onClick={() => s && setSelected(unit)}
                    disabled={!s}
                    className={`w-full rounded-lg border p-3 text-left font-mono text-xs ${
                      s?.active === "failed" ? "border-crit/60 bg-crit/10" : "border-rim hover:bg-white/5"
                    } ${selected === unit ? "bg-koi/10" : ""}`}
                  >
                    <div className="mb-1 truncate text-ink">{unit}</div>
                    {s ? (
                      <>
                        <StateBadge s={s} />
                        <div className="mt-1 text-ink-3">
                          {s.active === "active" ? `ligado há ${uptime(s, now)}` : `desde ${when(s.inactive_since)}`}
                          {s.restarts ? <span className="text-warn"> · {s.restarts} reinício(s)</span> : null}
                        </div>
                        {s.triggered_by.length > 0 && <div className="text-ink-3">ativado por {s.triggered_by.join(", ")}</div>}
                      </>
                    ) : (
                      <span className="text-warn">não encontrado neste host</span>
                    )}
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </Panel>

      {chosen && <ServiceDetail key={chosen.unit} s={chosen} now={now} onClose={() => setSelected(null)} />}

      <Panel
        title="Serviços systemd"
        aside={
          <div className="flex flex-wrap items-center justify-end gap-2 font-mono text-xs">
            <label className="sr-only" htmlFor="svc-search">
              Buscar serviço
            </label>
            <input
              id="svc-search"
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="nome ou descrição"
              maxLength={64}
              className="w-40 rounded-md border border-rim bg-white/5 px-2 py-1 text-ink placeholder:text-ink-3"
            />
            {(Object.keys(STATE_FILTERS) as StateFilter[]).map((k) => (
              <button
                key={k}
                type="button"
                aria-pressed={k === stateF}
                onClick={() => setStateF(k)}
                className={`rounded-md px-2 py-1 ${k === stateF ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
              >
                {STATE_FILTERS[k]}
              </button>
            ))}
            <label className="sr-only" htmlFor="svc-enabled">
              Inicialização
            </label>
            <select
              id="svc-enabled"
              value={enabledF}
              onChange={(e) => setEnabledF(e.target.value as EnabledFilter)}
              className="rounded-md border border-rim bg-white/5 px-2 py-1 text-ink"
            >
              {ENABLED_FILTERS.map((k) => (
                <option key={k} value={k} className="bg-glass-strong">
                  {k === "all" ? "inicialização: todas" : k}
                </option>
              ))}
            </select>
            <label className="flex items-center gap-1 text-ink-3">
              <input type="checkbox" checked={withUnloaded} onChange={(e) => setWithUnloaded(e.target.checked)} />
              não carregados
            </label>
          </div>
        }
      >
        {!services ? (
          <p className="py-6 text-center text-sm text-ink-3">Aguardando a primeira coleta…</p>
        ) : rows.length === 0 ? (
          <p className="py-6 text-center text-sm text-ink-3">Nenhum serviço com esses filtros.</p>
        ) : (
          <div className="-mx-1 overflow-x-auto">
            <table className="tnum w-full min-w-[760px] text-left font-mono text-xs">
              <thead className="text-ink-3">
                <tr>
                  <th className="px-1 pb-2 font-normal">serviço</th>
                  <th className="px-1 pb-2 font-normal">estado</th>
                  <th className="px-1 pb-2 font-normal">inicialização</th>
                  <th className="whitespace-nowrap px-1 pb-2 text-right font-normal">ligado há</th>
                  <th className="px-1 pb-2 text-right font-normal">reinícios</th>
                  <th className="px-1 pb-2 text-right font-normal">PID</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((s) => (
                  <tr
                    key={s.unit}
                    onClick={() => setSelected(s.unit === selected ? null : s.unit)}
                    className={`cursor-pointer border-t border-rim hover:bg-white/5 ${s.active === "failed" ? "bg-crit/10" : ""} ${
                      selected === s.unit ? "bg-koi/10" : ""
                    }`}
                  >
                    <td className="px-1 py-1.5">
                      <button type="button" className="text-left text-ink hover:underline" aria-expanded={selected === s.unit}>
                        {s.unit}
                      </button>
                      {s.description && <div className="text-ink-3">{s.description}</div>}
                    </td>
                    <td className="px-1 py-1.5">
                      <StateBadge s={s} />
                    </td>
                    <td className="px-1 py-1.5 text-ink-2">{enabledLabel(s)}</td>
                    <td className="px-1 py-1.5 text-right text-ink-2">{uptime(s, now)}</td>
                    <td className={`px-1 py-1.5 text-right ${s.restarts ? "text-warn" : "text-ink-3"}`}>{s.restarts ?? "—"}</td>
                    <td className="px-1 py-1.5 text-right text-ink-3">{s.main_pid ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="mt-2 font-mono text-xs text-ink-3">
              {rows.length} de {all.length} units{services.truncated ? " · o agent cortou a lista em 1000" : ""} · atualiza a cada 15 s
            </p>
          </div>
        )}
      </Panel>
    </div>
  );
}

function ServiceDetail({ s, now, onClose }: { s: Svc; now: number; onClose: () => void }) {
  const [events, setEvents] = useState<SvcEvent[] | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .get<SvcEvent[]>(`/api/services/events?unit=${encodeURIComponent(s.unit)}&limit=50`)
        .then((e) => alive && setEvents(e))
        .catch(() => alive && setEvents([]));
    load();
    const id = window.setInterval(load, 30_000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [s.unit]);

  const exit = s.exit_code ? `${s.exit_code}, status ${s.exit_status}` : s.exit_status != null ? `status ${s.exit_status}` : "—";

  return (
    <Panel
      title={`${s.unit} · detalhes`}
      aside={
        <button type="button" onClick={onClose} className="font-mono text-xs text-ink-3 hover:text-ink">
          fechar ✕
        </button>
      }
    >
      <dl className="tnum mb-4 grid grid-cols-2 gap-x-6 gap-y-2 font-mono text-xs sm:grid-cols-4">
        <div>
          <dt className="text-ink-3">estado</dt>
          <dd>
            <StateBadge s={s} />
          </dd>
        </div>
        <div>
          <dt className="text-ink-3">inicialização</dt>
          <dd>{enabledLabel(s)}</dd>
        </div>
        <div>
          <dt className="text-ink-3">processo principal</dt>
          <dd>{s.main_pid ?? "nenhum"}</dd>
        </div>
        <div>
          <dt className="text-ink-3">ligado há</dt>
          <dd>{uptime(s, now)}</dd>
        </div>
        <div>
          <dt className="text-ink-3">último início</dt>
          <dd>{when(s.active_since)}</dd>
        </div>
        <div>
          <dt className="text-ink-3">último fim</dt>
          <dd>{when(s.inactive_since)}</dd>
        </div>
        <div>
          <dt className="text-ink-3">resultado · saída</dt>
          <dd className={s.result && s.result !== "success" ? "text-crit" : ""}>
            {s.result ?? "—"} · {exit}
          </dd>
        </div>
        <div>
          <dt className="text-ink-3">reinícios automáticos</dt>
          <dd className={s.restarts ? "text-warn" : ""}>{s.restarts ?? "—"}</dd>
        </div>
      </dl>

      <h3 className="mb-2 font-mono text-[11px] uppercase tracking-[0.18em] text-ink-3">Histórico (30 dias)</h3>
      {!events ? (
        <p className="text-sm text-ink-3">Carregando…</p>
      ) : events.length === 0 ? (
        <p className="text-sm text-ink-3">Nenhuma falha, reinício ou parada registrada desde que o koi-control passou a observar.</p>
      ) : (
        <ul className="space-y-1 font-mono text-xs">
          {events.map((e) => {
            const k = EVENT[e.kind] ?? { text: e.kind, tone: "text-ink-2" };
            return (
              <li key={e.id} className="flex gap-3">
                <span className="text-ink-3">{when(e.ts)}</span>
                <span className={k.tone}>{k.text}</span>
                {e.detail && <span className="text-ink-2">{e.detail}</span>}
              </li>
            );
          })}
        </ul>
      )}
      <p className="mt-4 font-mono text-xs text-ink-3">logs: disponíveis quando o leitor do journal entrar (fase 3)</p>
    </Panel>
  );
}
