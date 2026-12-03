import { useEffect, useMemo, useState } from "react";
import { Panel } from "../components/Panel";
import { TimeChart, type ChartSeries } from "../components/TimeChart";
import { api, ApiError } from "../services/api";
import { bytes, duration, pct } from "../services/format";
import type { HermesEvent, HermesOverview } from "../services/types";

const KIND: Record<string, { text: string; tone: string }> = {
  message_received: { text: "mensagem recebida", tone: "text-ink" },
  response_sent: { text: "resposta enviada", tone: "text-ok" },
  gateway_starting: { text: "gateway iniciando", tone: "text-warn" },
  gateway_running: { text: "gateway no ar", tone: "text-ok" },
  gateway_shutdown: { text: "gateway parou", tone: "text-crit" },
  platform_connected: { text: "plataforma conectada", tone: "text-ok" },
  telegram_error: { text: "falha no Telegram", tone: "text-crit" },
  api_call: { text: "chamada ao provedor", tone: "text-ink-3" },
  provider_rate_limit: { text: "limite de uso do provedor", tone: "text-warn" },
  provider_error: { text: "falha do provedor", tone: "text-crit" },
  agent_error: { text: "erro do agente", tone: "text-crit" },
};

const GATEWAY: Record<string, { text: string; tone: string }> = {
  running: { text: "no ar", tone: "text-ok" },
  starting: { text: "iniciando", tone: "text-warn" },
  stopped: { text: "parado", tone: "text-crit" },
  unknown: { text: "desconhecido", tone: "text-ink-3" },
};

const SERIES: ChartSeries[] = [
  { label: "recebidas", color: "#3a9bc8", format: (v) => `${Math.round(v)}` },
  { label: "respostas", color: "#86a97f", format: (v) => `${Math.round(v)}` },
  { label: "erros", color: "#e0533d", format: (v) => `${Math.round(v)}` },
];

function when(ts: number | null): string {
  return ts ? new Date(ts * 1000).toLocaleString("pt-BR") : "—";
}

function ago(ts: number | null): string {
  if (!ts) return "—";
  const s = Date.now() / 1000 - ts;
  return s < 60 ? "agora" : `há ${duration(s)}`;
}

function eventDetail(e: HermesEvent): string {
  const parts: string[] = [];
  if (e.platform) parts.push(e.platform);
  if (e.chars != null) parts.push(`${e.chars} caracteres`);
  if (e.duration != null) parts.push(`${e.duration.toFixed(1)} s`);
  if (e.api_calls != null) parts.push(`${e.api_calls} chamada(s)`);
  if (e.model) parts.push(e.model);
  if (e.count != null) parts.push(`${e.count} plataforma(s)`);
  if (e.detail) parts.push(e.detail);
  return parts.join(" · ");
}

export function Hermes() {
  const [data, setData] = useState<HermesOverview | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .get<HermesOverview>("/api/hermes")
        .then((d) => {
          if (!alive) return;
          setData(d);
          setError(null);
        })
        .catch((e) => alive && setError(e instanceof ApiError ? e.message : "Falha ao falar com a API."));
    load();
    const id = window.setInterval(load, 30_000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, []);

  const chart = useMemo(() => {
    const h = data?.hourly ?? [];
    return { t: h.map((x) => x.t), values: [h.map((x) => x.received), h.map((x) => x.responses), h.map((x) => x.errors)] };
  }, [data]);

  const c = data?.container;
  const g = data ? GATEWAY[data.gateway.state] : null;
  const a = data?.activity_24h;
  const uptime = c?.running && c.started_at ? (Date.now() - Date.parse(c.started_at)) / 1000 : null;

  return (
    <div className="space-y-4">
      <header className="glass flex flex-wrap items-end justify-between gap-x-6 gap-y-2 p-4 sm:p-5">
        <div>
          <h1 className="font-display text-3xl font-semibold tracking-tight sm:text-4xl">Hermes</h1>
          <p className="mt-1 font-mono text-xs text-ink-3">somente observação · sem conteúdo das conversas · nada é alterado no Hermes</p>
        </div>
        <dl className="tnum grid grid-cols-3 gap-x-6 font-mono text-xs">
          <div>
            <dt className="text-ink-3">gateway</dt>
            <dd className={g?.tone}>{g ? g.text : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">Telegram</dt>
            <dd className={data?.telegram.degraded ? "text-crit" : data?.telegram.last_ok ? "text-ok" : "text-ink-3"}>
              {data ? (data.telegram.degraded ? "com falhas" : data.telegram.last_ok ? "ok" : "sem sinal") : "—"}
            </dd>
          </div>
          <div>
            <dt className="text-ink-3">última atividade</dt>
            <dd>{data ? ago(data.last_activity) : "—"}</dd>
          </div>
        </dl>
      </header>

      {error && <p className="glass p-3 text-sm text-crit">{error}</p>}
      {data && (!data.status.available || data.status.unknown > 0) && (
        <p role="status" className="glass p-3 font-mono text-xs text-warn">
          {!data.status.available && `Leitor do Hermes indisponível (${data.status.error}). Verifique koi-hermes-reader. `}
          {data.status.unknown > 0 && `${data.status.unknown} linha(s) de aviso/erro do Hermes não reconhecida(s) na última coleta.`}
        </p>
      )}

      <div className="grid gap-4 xl:grid-cols-3">
        <Panel title="Container">
          {!c ? (
            <p className="text-sm text-ink-3">{data ? "Container do Hermes não encontrado (ou Docker indisponível)." : "Carregando…"}</p>
          ) : (
            <dl className="tnum grid grid-cols-2 gap-x-6 gap-y-2 font-mono text-xs">
              <div>
                <dt className="text-ink-3">estado</dt>
                <dd className={c.running ? "text-ok" : "text-crit"}>{c.running ? "rodando" : (c.state ?? "parado")}</dd>
              </div>
              <div>
                <dt className="text-ink-3">ligado há</dt>
                <dd>{uptime ? duration(uptime) : "—"}</dd>
              </div>
              <div>
                <dt className="text-ink-3">reinícios do container</dt>
                <dd className={c.restart_count ? "text-warn" : ""}>{c.restart_count}</dd>
              </div>
              <div>
                <dt className="text-ink-3">CPU · memória</dt>
                <dd>{c.stats ? `${pct(c.stats.cpu_percent)} · ${bytes(c.stats.mem_used)}` : "—"}</dd>
              </div>
            </dl>
          )}
        </Panel>

        <Panel title="Agente">
          <dl className="grid grid-cols-2 gap-x-6 gap-y-2 font-mono text-xs">
            <div className="col-span-2">
              <dt className="text-ink-3">modelo · provedor</dt>
              <dd className="break-all">{data ? `${data.model ?? "—"} · ${data.provider ?? "—"}` : "—"}</dd>
            </div>
            <div>
              <dt className="text-ink-3">gateway desde</dt>
              <dd>{when(data?.gateway.since ?? null)}</dd>
            </div>
            <div>
              <dt className="text-ink-3">plataformas</dt>
              <dd>{data?.gateway.platforms ?? "—"}</dd>
            </div>
            <div>
              <dt className="text-ink-3">última falha no Telegram</dt>
              <dd className={data?.telegram.degraded ? "text-crit" : "text-ink-3"}>{when(data?.telegram.last_error ?? null)}</dd>
            </div>
            <div>
              <dt className="text-ink-3">sessões ativas</dt>
              <dd className="text-ink-3">não exposto pelos logs</dd>
            </div>
          </dl>
        </Panel>

        <Panel title="Últimas 24 h">
          <dl className="tnum grid grid-cols-2 gap-x-6 gap-y-2 font-mono text-xs">
            <div>
              <dt className="text-ink-3">mensagens recebidas</dt>
              <dd className="text-lg">{a?.received ?? "—"}</dd>
            </div>
            <div>
              <dt className="text-ink-3">respostas</dt>
              <dd className="text-lg text-ok">{a?.responses ?? "—"}</dd>
            </div>
            <div>
              <dt className="text-ink-3">tempo médio de resposta</dt>
              <dd>{a?.avg_response_seconds != null ? `${a.avg_response_seconds} s` : "—"}</dd>
            </div>
            <div>
              <dt className="text-ink-3">falhas do provedor · do agente</dt>
              <dd className={a && a.provider_errors + a.agent_errors ? "text-crit" : ""}>
                {a ? `${a.provider_errors} · ${a.agent_errors}` : "—"}
              </dd>
            </div>
          </dl>
        </Panel>
      </div>

      <Panel title="Atividade por hora (24 h)">
        {chart.t.length >= 2 ? (
          <TimeChart t={chart.t} values={chart.values} series={SERIES} height={160} yFormat={(v) => `${Math.round(v)}`} ariaLabel="Atividade do Hermes por hora" />
        ) : (
          <p className="text-sm text-ink-3">{data ? "Poucos dados ainda." : "Carregando…"}</p>
        )}
      </Panel>

      <div className="grid gap-4 xl:grid-cols-3">
        <Panel title="Linha do tempo (sem conteúdo)" className="xl:col-span-2">
          {data && data.timeline.length ? (
            <ol className="space-y-1 font-mono text-xs">
              {data.timeline.map((e, i) => {
                const k = KIND[e.kind] ?? { text: e.kind, tone: "text-ink-2" };
                return (
                  <li key={`${e.ts}-${e.kind}-${i}`} className="flex flex-wrap gap-x-3">
                    <span className="text-ink-3">{when(e.ts)}</span>
                    <span className={k.tone}>{k.text}</span>
                    <span className="text-ink-3">{eventDetail(e)}</span>
                  </li>
                );
              })}
            </ol>
          ) : (
            <p className="text-sm text-ink-3">{data ? "Nenhum evento ainda." : "Carregando…"}</p>
          )}
        </Panel>

        <Panel title="Reinícios do gateway">
          {data && data.restarts.length ? (
            <ol className="space-y-1 font-mono text-xs">
              {data.restarts.map((r) => (
                <li key={r.ts} className="text-ink-2">
                  {when(r.ts)}
                </li>
              ))}
            </ol>
          ) : (
            <p className="text-sm text-ink-3">{data ? "Nenhum reinício registrado." : "Carregando…"}</p>
          )}
        </Panel>
      </div>
    </div>
  );
}
