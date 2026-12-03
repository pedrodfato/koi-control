import { useCallback, useEffect, useMemo, useState } from "react";
import { Panel } from "../components/Panel";
import { TimeChart, type ChartSeries } from "../components/TimeChart";
import { api, ApiError } from "../services/api";
import type { AuthOverview, FirewallOverview, SecurityEvent, SecurityEventDetail, SecurityState, SshOverview } from "../services/types";

type Tab = "events" | "ssh" | "firewall" | "auth";
type EventView = "open" | "closed" | "all";

const STATE: Record<SecurityState, { text: string; tone: string }> = {
  new: { text: "novo", tone: "text-crit" },
  investigating: { text: "investigando", tone: "text-warn" },
  resolved: { text: "resolvido", tone: "text-ok" },
  false_positive: { text: "falso positivo", tone: "text-ink-3" },
};

// espelha as transições aceitas pela API
const NEXT: Record<SecurityState, SecurityState[]> = {
  new: ["investigating", "resolved", "false_positive"],
  investigating: ["resolved", "false_positive", "new"],
  resolved: ["investigating"],
  false_positive: ["investigating"],
};

const SEVERITY_TONE: Record<string, string> = {
  critical: "text-crit",
  high: "text-crit",
  warning: "text-warn",
  info: "text-ink-2",
};

const REASON: Record<string, string> = {
  bad_credentials: "senha ou usuário errados",
  locked: "conta bloqueada",
  refresh_reuse: "refresh token reutilizado",
};

function when(ts: number | null): string {
  return ts ? new Date(ts * 1000).toLocaleString("pt-BR") : "—";
}

function errorText(e: unknown): string {
  return e instanceof ApiError ? e.message : "Falha ao falar com a API.";
}

export function Security({ isAdmin }: { isAdmin: boolean }) {
  const [tab, setTab] = useState<Tab>("events");

  return (
    <div className="space-y-4">
      <header className="glass flex flex-wrap items-end justify-between gap-x-6 gap-y-2 p-4 sm:p-5">
        <div>
          <h1 className="font-display text-3xl font-semibold tracking-tight sm:text-4xl">Segurança</h1>
          <p className="mt-1 font-mono text-xs text-ink-3">
            detecção por regras · não é um SIEM
          </p>
        </div>
        {isAdmin && (
          <nav className="flex gap-1 font-mono text-xs" aria-label="Submódulos de segurança">
            {(
              [
                ["events", "Eventos"],
                ["ssh", "SSH"],
                ["firewall", "Firewall"],
                ["auth", "Autenticação"],
              ] as [Tab, string][]
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                aria-pressed={id === tab}
                onClick={() => setTab(id)}
                className={`rounded-md px-3 py-1.5 ${id === tab ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
              >
                {label}
              </button>
            ))}
          </nav>
        )}
      </header>

      {!isAdmin ? (
        <p className="glass p-4 text-sm text-ink-3">Os dados de segurança são visíveis só para administradores.</p>
      ) : tab === "events" ? (
        <Events />
      ) : tab === "ssh" ? (
        <Ssh />
      ) : tab === "firewall" ? (
        <Firewall />
      ) : (
        <Auth />
      )}
    </div>
  );
}

function Events() {
  const [view, setView] = useState<EventView>("open");
  const [list, setList] = useState<SecurityEvent[] | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .get<SecurityEvent[]>(`/api/security/events?state=${view}`)
      .then((l) => {
        setList(l);
        setError(null);
      })
      .catch((e) => setError(errorText(e)));
  }, [view]);

  useEffect(() => {
    load();
    const id = window.setInterval(load, 30_000);
    return () => window.clearInterval(id);
  }, [load]);

  return (
    <Panel
      title="Eventos de segurança"
      aside={
        <div className="flex gap-1 font-mono text-xs">
          {(
            [
              ["open", "em aberto"],
              ["closed", "encerrados"],
              ["all", "todos"],
            ] as [EventView, string][]
          ).map(([v, label]) => (
            <button
              key={v}
              type="button"
              aria-pressed={v === view}
              onClick={() => setView(v)}
              className={`rounded-md px-2 py-1 ${v === view ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
            >
              {label}
            </button>
          ))}
        </div>
      }
    >
      {error && <p className="text-sm text-crit">{error}</p>}
      {!list ? (
        <p className="py-6 text-center text-sm text-ink-3">Carregando…</p>
      ) : list.length === 0 ? (
        <p className="py-6 text-center text-sm text-ink-3">
          {view === "open" ? "Nenhum evento em aberto." : "Nenhum evento neste filtro."}
        </p>
      ) : (
        <ul className="space-y-2">
          {list.map((e) => (
            <li key={e.id}>
              <button
                type="button"
                onClick={() => setSelected(e.id === selected ? null : e.id)}
                aria-expanded={e.id === selected}
                className={`flex w-full flex-wrap items-baseline gap-x-3 gap-y-1 rounded-lg border border-rim p-3 text-left font-mono text-xs hover:bg-white/5 ${
                  e.id === selected ? "bg-koi/10" : ""
                }`}
              >
                <span className={`uppercase ${SEVERITY_TONE[e.severity] ?? "text-ink-2"}`}>{e.severity}</span>
                <span className="text-sm text-ink">{e.title}</span>
                <span className="text-ink-2">{e.asset}</span>
                <span className={STATE[e.state].tone}>{STATE[e.state].text}</span>
                <span className="ml-auto text-ink-3">
                  {e.source} · {when(e.last_seen)}
                  {e.occurrences > 1 ? ` · ${e.occurrences}×` : ""}
                </span>
                <span className="w-full text-ink-2">{e.description}</span>
              </button>
              {e.id === selected && <EventDetail id={e.id} onChange={load} />}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

function EventDetail({ id, onChange }: { id: number; onChange: () => void }) {
  const [detail, setDetail] = useState<SecurityEventDetail | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.get<SecurityEventDetail>(`/api/security/events/${id}`).then(setDetail).catch((e) => setError(errorText(e)));
  }, [id]);

  const move = (state: SecurityState) => {
    setBusy(true);
    setError(null);
    api
      .post<SecurityEventDetail>(`/api/security/events/${id}/state`, { state, note: note.trim() || null })
      .then((d) => {
        setDetail(d);
        setNote("");
        onChange();
      })
      .catch((e) => setError(errorText(e)))
      .finally(() => setBusy(false));
  };

  if (!detail) return <p className="p-3 text-sm text-ink-3">{error ?? "Carregando…"}</p>;

  return (
    <div className="mt-1 space-y-3 rounded-lg border border-rim p-3 font-mono text-xs">
      <dl className="grid grid-cols-2 gap-x-6 gap-y-2 sm:grid-cols-4">
        <div>
          <dt className="text-ink-3">primeira vez</dt>
          <dd>{when(detail.first_seen)}</dd>
        </div>
        <div>
          <dt className="text-ink-3">última vez</dt>
          <dd>{when(detail.last_seen)}</dd>
        </div>
        <div>
          <dt className="text-ink-3">regra · tipo</dt>
          <dd>
            {detail.rule} · {detail.type}
          </dd>
        </div>
        <div>
          <dt className="text-ink-3">alerta ligado</dt>
          <dd>{detail.alert ? `#${detail.alert.id} (${detail.alert.state})` : "—"}</dd>
        </div>
      </dl>

      <div>
        <h3 className="mb-1 text-[11px] uppercase tracking-[0.18em] text-ink-3">Evidências</h3>
        <dl className="grid grid-cols-2 gap-x-6 gap-y-1 sm:grid-cols-4">
          {Object.entries(detail.evidence).map(([k, v]) => (
            <div key={k}>
              <dt className="text-ink-3">{k}</dt>
              <dd className="break-all">{typeof v === "object" ? JSON.stringify(v) : String(v)}</dd>
            </div>
          ))}
        </dl>
      </div>

      <div>
        <h3 className="mb-1 text-[11px] uppercase tracking-[0.18em] text-ink-3">Histórico de tratamento</h3>
        <ol className="space-y-1">
          {detail.transitions.map((t, i) => (
            <li key={i} className="flex flex-wrap gap-x-3">
              <span className="text-ink-3">{when(t.ts)}</span>
              <span>{t.actor}</span>
              <span className="text-ink-2">
                {t.from_state ? `${STATE[t.from_state].text} → ` : ""}
                <span className={STATE[t.to_state].tone}>{STATE[t.to_state].text}</span>
              </span>
              {t.note && <span className="text-ink-2">“{t.note}”</span>}
            </li>
          ))}
        </ol>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <label className="sr-only" htmlFor={`sec-note-${id}`}>
          Nota
        </label>
        <input
          id={`sec-note-${id}`}
          value={note}
          onChange={(e) => setNote(e.target.value)}
          maxLength={200}
          placeholder="nota (opcional)"
          className="min-w-48 flex-1 rounded-md border border-rim bg-white/5 px-2 py-1 text-ink placeholder:text-ink-3"
        />
        {NEXT[detail.state].map((s) => (
          <button
            key={s}
            type="button"
            disabled={busy}
            onClick={() => move(s)}
            className="rounded-md bg-white/10 px-2 py-1 text-ink hover:bg-white/15 disabled:opacity-50"
          >
            {STATE[s].text}
          </button>
        ))}
      </div>
      {error && <p className="text-crit">{error}</p>}
    </div>
  );
}

function Auth() {
  const [hours, setHours] = useState(24);
  const [data, setData] = useState<AuthOverview | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .get<AuthOverview>(`/api/security/auth?hours=${hours}`)
        .then((d) => alive && setData(d))
        .catch((e) => alive && setError(errorText(e)));
    load();
    const id = window.setInterval(load, 30_000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [hours]);

  return (
    <div className="space-y-4">
      <Panel
        title="Logins no koi-control por IP"
        aside={
          <div className="flex gap-1 font-mono text-xs">
            {[1, 24, 168].map((h) => (
              <button
                key={h}
                type="button"
                aria-pressed={h === hours}
                onClick={() => setHours(h)}
                className={`rounded-md px-2 py-1 ${h === hours ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
              >
                {h === 168 ? "7d" : `${h}h`}
              </button>
            ))}
          </div>
        }
      >
        {error && <p className="text-sm text-crit">{error}</p>}
        {!data ? (
          <p className="text-sm text-ink-3">Carregando…</p>
        ) : data.by_ip.length === 0 ? (
          <p className="text-sm text-ink-3">Nenhuma atividade de login no período.</p>
        ) : (
          <table className="tnum w-full text-left font-mono text-xs">
            <thead className="text-ink-3">
              <tr>
                <th className="pb-2 font-normal">IP</th>
                <th className="pb-2 text-right font-normal">falhas</th>
                <th className="pb-2 text-right font-normal">logins</th>
                <th className="pb-2 pl-4 font-normal">último motivo de falha</th>
                <th className="pb-2 text-right font-normal">última atividade</th>
              </tr>
            </thead>
            <tbody>
              {data.by_ip.map((r) => (
                <tr key={r.ip} className="border-t border-rim">
                  <td className="py-1.5 text-ink">{r.ip}</td>
                  <td className={`py-1.5 text-right ${r.failures ? "text-crit" : "text-ink-3"}`}>{r.failures}</td>
                  <td className="py-1.5 text-right text-ink-2">{r.successes}</td>
                  <td className="py-1.5 pl-4 text-ink-2">{r.last_failure_reason ? (REASON[r.last_failure_reason] ?? r.last_failure_reason) : "—"}</td>
                  <td className="py-1.5 text-right text-ink-3">{when(r.last_ts)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Panel>

      <Panel title="Tentativas recentes" aside={<span className="font-mono text-xs text-ink-3">usuários inexistentes aparecem ocultos</span>}>
        {data && data.recent.length > 0 ? (
          <ol className="space-y-1 font-mono text-xs">
            {data.recent.map((r, i) => (
              <li key={i} className="flex flex-wrap gap-x-3">
                <span className="text-ink-3">{when(r.ts)}</span>
                <span className={r.success ? "text-ok" : "text-crit"}>{r.success ? "ok" : "falha"}</span>
                <span className="text-ink-2">{r.action.replace("auth.", "")}</span>
                <span>{r.actor}</span>
                <span className="text-ink-3">{r.ip}</span>
                {r.reason && <span className="text-ink-2">{REASON[r.reason] ?? r.reason}</span>}
              </li>
            ))}
          </ol>
        ) : (
          <p className="text-sm text-ink-3">{data ? "Nada no período." : "Carregando…"}</p>
        )}
      </Panel>
    </div>
  );
}

const SSH_SERIES: ChartSeries[] = [
  { label: "falhas", color: "#e0533d", format: (v) => `${Math.round(v)}` },
  { label: "logins aceitos", color: "#86a97f", format: (v) => `${Math.round(v)}` },
];

function Ssh() {
  const [hours, setHours] = useState(24);
  const [data, setData] = useState<SshOverview | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .get<SshOverview>(`/api/security/ssh?hours=${hours}`)
        .then((d) => {
          if (!alive) return;
          setData(d);
          setError(null);
        })
        .catch((e) => alive && setError(errorText(e)));
    load();
    const id = window.setInterval(load, 60_000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [hours]);

  const chart = useMemo(() => {
    const h = data?.hourly ?? [];
    return { t: h.map((x) => x.t), values: [h.map((x) => x.failures), h.map((x) => x.accepted)] };
  }, [data]);

  const st = data?.status;
  const s = data?.summary;

  return (
    <div className="space-y-4">
      {error && <p className="glass p-3 text-sm text-crit">{error}</p>}
      {st && (!st.available || st.unparsed > 0 || st.truncated) && (
        <p role="status" className="glass p-3 font-mono text-xs text-warn">
          {!st.available && `Coleta de SSH indisponível (${st.error}). Verifique koi-journal-reader. `}
          {st.unparsed > 0 && `${st.unparsed} linha(s) do sshd não reconhecida(s) na última coleta. `}
          {st.truncated && "A última coleta atingiu o teto de 5000 linhas (pico de tentativas): parte ficou de fora."}
        </p>
      )}

      <Panel
        title="SSH"
        aside={
          <div className="flex gap-1 font-mono text-xs">
            {[1, 24, 168].map((h) => (
              <button
                key={h}
                type="button"
                aria-pressed={h === hours}
                onClick={() => setHours(h)}
                className={`rounded-md px-2 py-1 ${h === hours ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
              >
                {h === 168 ? "7d" : `${h}h`}
              </button>
            ))}
          </div>
        }
      >
        <dl className="tnum mb-4 grid grid-cols-2 gap-x-6 gap-y-2 font-mono text-xs sm:grid-cols-4">
          <div>
            <dt className="text-ink-3">logins aceitos</dt>
            <dd className="text-lg text-ok">{s ? s.accepted : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">falhas</dt>
            <dd className={`text-lg ${s?.failures ? "text-crit" : ""}`}>{s ? s.failures : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">IPs tentando</dt>
            <dd className="text-lg">{s ? s.ips_with_failures : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">tentativas com usuário inexistente</dt>
            <dd className="text-lg">{s ? s.invalid_users : "—"}</dd>
          </div>
        </dl>
        {chart.t.length >= 2 ? (
          <TimeChart t={chart.t} values={chart.values} series={SSH_SERIES} height={160} yFormat={(v) => `${Math.round(v)}`} ariaLabel="Falhas e logins de SSH por hora" />
        ) : (
          <p className="text-sm text-ink-3">{data ? "Poucos dados para o gráfico por hora ainda." : "Carregando…"}</p>
        )}
      </Panel>

      <div className="grid gap-4 xl:grid-cols-2">
        <Panel title="IPs que mais tentam">
          {data && data.top_ips.length ? (
            <table className="tnum w-full text-left font-mono text-xs">
              <thead className="text-ink-3">
                <tr>
                  <th className="pb-2 font-normal">IP</th>
                  <th className="pb-2 text-right font-normal">falhas</th>
                  <th className="pb-2 text-right font-normal">inexistentes</th>
                  <th className="pb-2 text-right font-normal">aceitos</th>
                  <th className="pb-2 text-right font-normal">usuários</th>
                  <th className="pb-2 text-right font-normal">última</th>
                </tr>
              </thead>
              <tbody>
                {data.top_ips.map((r) => (
                  <tr key={r.ip} className="border-t border-rim">
                    <td className="py-1.5 text-ink">{r.ip}</td>
                    <td className={`py-1.5 text-right ${r.failures ? "text-crit" : "text-ink-3"}`}>{r.failures}</td>
                    <td className="py-1.5 text-right text-ink-2">{r.invalid}</td>
                    <td className={`py-1.5 text-right ${r.accepted ? "text-ok" : "text-ink-3"}`}>{r.accepted}</td>
                    <td className="py-1.5 text-right text-ink-2">{r.users}</td>
                    <td className="py-1.5 text-right text-ink-3">{when(r.last_ts)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="text-sm text-ink-3">{data ? "Nenhuma tentativa no período." : "Carregando…"}</p>
          )}
        </Panel>

        <Panel title="Usuários mais tentados">
          {data && data.top_users.length ? (
            <ul className="space-y-1 font-mono text-xs">
              {data.top_users.map((u) => (
                <li key={u.user} className="flex items-baseline gap-3">
                  <span className="w-12 text-right text-ink-2">{u.count}</span>
                  <span className="text-ink">{u.user}</span>
                  <span className={u.valid ? "text-warn" : "text-ink-3"}>{u.valid ? "existe neste host" : "inexistente"}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-ink-3">{data ? "Nenhuma tentativa no período." : "Carregando…"}</p>
          )}
        </Panel>
      </div>

      <Panel title="Logins aceitos">
        {data && data.accepted.length ? (
          <ol className="space-y-1 font-mono text-xs">
            {data.accepted.map((a, i) => (
              <li key={i} className="flex flex-wrap gap-x-3">
                <span className="text-ink-3">{when(a.ts)}</span>
                <span className="text-ok">{a.user ?? "?"}</span>
                <span>{a.ip}</span>
                <span className={a.method === "password" ? "text-warn" : "text-ink-2"}>{a.method ?? "—"}</span>
              </li>
            ))}
          </ol>
        ) : (
          <p className="text-sm text-ink-3">{data ? "Nenhum login aceito no período." : "Carregando…"}</p>
        )}
      </Panel>
    </div>
  );
}

// portas com nome conhecido, só para leitura rápida da tabela
const PORT_NAME: Record<number, string> = {
  22: "ssh", 23: "telnet", 25: "smtp", 53: "dns", 80: "http", 110: "pop3", 123: "ntp", 143: "imap", 443: "https",
  445: "smb", 1433: "mssql", 3306: "mysql", 3389: "rdp", 5060: "sip", 5432: "postgres", 5900: "vnc",
  6379: "redis", 8080: "http-alt", 8443: "https-alt", 9200: "elasticsearch", 27017: "mongodb",
};

const FW_SERIES: ChartSeries[] = [{ label: "bloqueios", color: "#e0a43a", format: (v) => `${Math.round(v)}` }];

function Firewall() {
  const [hours, setHours] = useState(24);
  const [data, setData] = useState<FirewallOverview | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .get<FirewallOverview>(`/api/security/firewall?hours=${hours}`)
        .then((d) => {
          if (!alive) return;
          setData(d);
          setError(null);
        })
        .catch((e) => alive && setError(errorText(e)));
    load();
    const id = window.setInterval(load, 60_000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [hours]);

  const chart = useMemo(() => {
    const h = data?.hourly ?? [];
    return { t: h.map((x) => x.t), values: [h.map((x) => x.blocks)] };
  }, [data]);

  const st = data?.status;
  const s = data?.summary;

  return (
    <div className="space-y-4">
      {error && <p className="glass p-3 text-sm text-crit">{error}</p>}
      {st && (!st.available || st.unparsed > 0 || st.truncated) && (
        <p role="status" className="glass p-3 font-mono text-xs text-warn">
          {!st.available && `Coleta do firewall indisponível (${st.error}). `}
          {st.unparsed > 0 && `${st.unparsed} linha(s) [UFW BLOCK] não reconhecida(s) na última coleta. `}
          {st.truncated && "A última coleta atingiu o teto de 5000 linhas: parte dos bloqueios ficou de fora."}
        </p>
      )}

      <Panel
        title="Firewall (UFW) · bloqueios"
        aside={
          <div className="flex gap-1 font-mono text-xs">
            {[1, 24, 168].map((h) => (
              <button
                key={h}
                type="button"
                aria-pressed={h === hours}
                onClick={() => setHours(h)}
                className={`rounded-md px-2 py-1 ${h === hours ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
              >
                {h === 168 ? "7d" : `${h}h`}
              </button>
            ))}
          </div>
        }
      >
        <dl className="tnum mb-4 grid grid-cols-3 gap-x-6 font-mono text-xs">
          <div>
            <dt className="text-ink-3">bloqueios</dt>
            <dd className="text-lg">{s ? s.blocks : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">origens</dt>
            <dd className="text-lg">{s ? s.sources : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">portas diferentes</dt>
            <dd className="text-lg">{s ? s.ports : "—"}</dd>
          </div>
        </dl>
        {chart.t.length >= 2 ? (
          <TimeChart t={chart.t} values={chart.values} series={FW_SERIES} height={150} yFormat={(v) => `${Math.round(v)}`} ariaLabel="Bloqueios do firewall por hora" />
        ) : (
          <p className="text-sm text-ink-3">{data ? "Poucos dados para o gráfico por hora ainda." : "Carregando…"}</p>
        )}
        <p className="mt-3 font-mono text-xs text-ink-3">
          Bloqueio é o firewall fazendo o trabalho dele: aqui é contexto, não alarme. A regra de varredura de portas fica em Alertas (desligada por
          padrão).
        </p>
      </Panel>

      <div className="grid gap-4 xl:grid-cols-2">
        <Panel title="Origens mais bloqueadas">
          {data && data.top_sources.length ? (
            <table className="tnum w-full text-left font-mono text-xs">
              <thead className="text-ink-3">
                <tr>
                  <th className="pb-2 font-normal">origem</th>
                  <th className="pb-2 text-right font-normal">bloqueios</th>
                  <th className="pb-2 text-right font-normal">portas</th>
                  <th className="pb-2 text-right font-normal">última</th>
                </tr>
              </thead>
              <tbody>
                {data.top_sources.map((r) => (
                  <tr key={r.src} className="border-t border-rim">
                    <td className="py-1.5 text-ink">{r.src}</td>
                    <td className="py-1.5 text-right">{r.blocks}</td>
                    <td className={`py-1.5 text-right ${r.ports >= 10 ? "text-warn" : "text-ink-2"}`}>{r.ports}</td>
                    <td className="py-1.5 text-right text-ink-3">{when(r.last)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="text-sm text-ink-3">{data ? "Nenhum bloqueio no período." : "Carregando…"}</p>
          )}
        </Panel>

        <Panel title="Portas mais batidas">
          {data && data.top_ports.length ? (
            <table className="tnum w-full text-left font-mono text-xs">
              <thead className="text-ink-3">
                <tr>
                  <th className="pb-2 font-normal">porta</th>
                  <th className="pb-2 text-right font-normal">bloqueios</th>
                  <th className="pb-2 text-right font-normal">origens</th>
                </tr>
              </thead>
              <tbody>
                {data.top_ports.map((p) => (
                  <tr key={`${p.proto}-${p.dport}`} className="border-t border-rim">
                    <td className="py-1.5 text-ink">
                      {p.dport ?? "—"}/{p.proto.toLowerCase()}
                      {p.dport != null && PORT_NAME[p.dport] && <span className="text-ink-3"> · {PORT_NAME[p.dport]}</span>}
                    </td>
                    <td className="py-1.5 text-right">{p.blocks}</td>
                    <td className="py-1.5 text-right text-ink-2">{p.sources}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="text-sm text-ink-3">{data ? "Nenhum bloqueio no período." : "Carregando…"}</p>
          )}
        </Panel>
      </div>
    </div>
  );
}
