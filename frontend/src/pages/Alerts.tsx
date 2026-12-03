import { useCallback, useEffect, useMemo, useState } from "react";
import { Panel } from "../components/Panel";
import { api, ApiError } from "../services/api";
import { duration } from "../services/format";
import type { Alert, AlertCategory, AlertDetail, AlertRule, AlertSeverity, AlertState, AlertSummary, NotifyPolicy, NotifyState } from "../services/types";

type View = "active" | "resolved" | "all";

const SEVERITY: Record<AlertSeverity, { text: string; tone: string; rank: number }> = {
  critical: { text: "critical", tone: "text-crit border-crit/60 bg-crit/10", rank: 0 },
  high: { text: "high", tone: "text-crit border-crit/30", rank: 1 },
  warning: { text: "warning", tone: "text-warn border-warn/40", rank: 2 },
  info: { text: "info", tone: "text-ink-2 border-rim", rank: 3 },
};

const STATE: Record<AlertState, { text: string; tone: string }> = {
  open: { text: "aberto", tone: "text-crit" },
  acknowledged: { text: "reconhecido", tone: "text-warn" },
  resolved: { text: "resolvido", tone: "text-ok" },
};

const CATEGORY: Record<AlertCategory, string> = {
  infrastructure: "Infraestrutura",
  docker: "Docker",
  services: "Serviços",
  security: "Segurança",
  hermes: "Hermes",
  system: "Sistema",
};

const VIEWS: Record<View, string> = { active: "ativos", resolved: "resolvidos", all: "todos" };

function when(ts: number | null): string {
  return ts ? new Date(ts * 1000).toLocaleString("pt-BR") : "—";
}

function ago(ts: number): string {
  const s = Date.now() / 1000 - ts;
  return s < 60 ? "agora" : `há ${duration(s)}`;
}

function errorText(e: unknown): string {
  return e instanceof ApiError ? e.message : "Falha ao falar com a API.";
}

type Props = { summary: AlertSummary | null; isAdmin: boolean };

export function Alerts({ summary, isAdmin }: Props) {
  const [view, setView] = useState<View>("active");
  const [category, setCategory] = useState<AlertCategory | "">("");
  const [list, setList] = useState<Alert[] | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [rules, setRules] = useState<AlertRule[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    const q = new URLSearchParams({ state: view, limit: "200" });
    if (category) q.set("category", category);
    api
      .get<Alert[]>(`/api/alerts?${q}`)
      .then((l) => {
        setList(l);
        setError(null);
      })
      .catch((e) => setError(errorText(e)));
  }, [view, category]);

  // recarrega quando o resumo muda (WebSocket) e a cada 30 s
  useEffect(() => {
    load();
    const id = window.setInterval(load, 30_000);
    return () => window.clearInterval(id);
  }, [load, summary]);

  useEffect(() => {
    api.get<AlertRule[]>("/api/alerts/rules").then(setRules).catch(() => setRules([]));
  }, []);

  const sorted = useMemo(
    () =>
      [...(list ?? [])].sort(
        (a, b) =>
          Number(a.state === "resolved") - Number(b.state === "resolved") ||
          SEVERITY[a.severity].rank - SEVERITY[b.severity].rank ||
          b.last_seen_at - a.last_seen_at,
      ),
    [list],
  );

  const sev = summary?.by_severity ?? {};

  return (
    <div className="space-y-4">
      <header className="glass flex flex-wrap items-end justify-between gap-x-6 gap-y-2 p-4 sm:p-5">
        <div>
          <h1 className="font-display text-3xl font-semibold tracking-tight sm:text-4xl">Alertas</h1>
          <p className="mt-1 font-mono text-xs text-ink-3">regras com janela e histerese · avaliadas a cada 10 s</p>
        </div>
        <dl className="tnum grid grid-cols-4 gap-x-6 font-mono text-xs">
          {(["critical", "high", "warning", "info"] as AlertSeverity[]).map((s) => (
            <div key={s}>
              <dt className="text-ink-3">{s}</dt>
              <dd className={sev[s] ? SEVERITY[s].tone.split(" ")[0] : ""}>{summary ? (sev[s] ?? 0) : "—"}</dd>
            </div>
          ))}
        </dl>
      </header>

      <Panel
        title="Alertas"
        aside={
          <div className="flex flex-wrap items-center gap-2 font-mono text-xs">
            {(Object.keys(VIEWS) as View[]).map((v) => (
              <button
                key={v}
                type="button"
                aria-pressed={v === view}
                onClick={() => setView(v)}
                className={`rounded-md px-2 py-1 ${v === view ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
              >
                {VIEWS[v]}
              </button>
            ))}
            <label className="sr-only" htmlFor="alert-category">
              Categoria
            </label>
            <select
              id="alert-category"
              value={category}
              onChange={(e) => setCategory(e.target.value as AlertCategory | "")}
              className="rounded-md border border-rim bg-white/5 px-2 py-1 text-ink"
            >
              <option value="" className="bg-glass-strong">
                todas as categorias
              </option>
              {(Object.keys(CATEGORY) as AlertCategory[]).map((c) => (
                <option key={c} value={c} className="bg-glass-strong">
                  {CATEGORY[c]}
                </option>
              ))}
            </select>
          </div>
        }
      >
        {error && <p className="text-sm text-crit">{error}</p>}
        {!list ? (
          <p className="py-6 text-center text-sm text-ink-3">Carregando…</p>
        ) : sorted.length === 0 ? (
          <p className="py-6 text-center text-sm text-ink-3">
            {view === "active" ? "Nenhum alerta ativo. Tudo dentro dos limites." : "Nenhum alerta neste filtro."}
          </p>
        ) : (
          <ul className="space-y-2">
            {sorted.map((a) => (
              <li key={a.id}>
                <button
                  type="button"
                  onClick={() => setSelected(a.id === selected ? null : a.id)}
                  aria-expanded={a.id === selected}
                  className={`flex w-full flex-wrap items-baseline gap-x-3 gap-y-1 rounded-lg border p-3 text-left font-mono text-xs hover:bg-white/5 ${
                    SEVERITY[a.severity].tone
                  } ${a.state === "resolved" ? "opacity-60" : ""} ${a.id === selected ? "bg-koi/10" : ""}`}
                >
                  <span className="uppercase">{a.severity}</span>
                  <span className="text-sm text-ink">{a.title}</span>
                  <span className="text-ink-2">{a.asset}</span>
                  <span className={STATE[a.state].tone}>{STATE[a.state].text}</span>
                  <span className="ml-auto text-ink-3">
                    {CATEGORY[a.category]} · {ago(a.last_seen_at)}
                    {a.occurrences > 1 ? ` · ${a.occurrences}×` : ""}
                  </span>
                  <span className="w-full text-ink-2">{a.description}</span>
                </button>
                {a.id === selected && <AlertDetailPanel id={a.id} isAdmin={isAdmin} onChange={load} />}
              </li>
            ))}
          </ul>
        )}
      </Panel>

      {isAdmin && <Notifications />}

      <Panel
        title="Regras e limites"
        aside={<span className="font-mono text-xs text-ink-3">{isAdmin ? "cada alteração fica na auditoria" : "somente leitura"}</span>}
      >
        {!rules ? (
          <p className="text-sm text-ink-3">Carregando…</p>
        ) : (
          <div className="-mx-1 overflow-x-auto">
            <table className="w-full min-w-[640px] text-left font-mono text-xs">
              <thead className="text-ink-3">
                <tr>
                  <th className="px-1 pb-2 font-normal">regra</th>
                  <th className="px-1 pb-2 font-normal">categoria</th>
                  <th className="px-1 pb-2 font-normal">severidade</th>
                  <th className="px-1 pb-2 font-normal">dispara / fecha</th>
                  <th className="px-1 pb-2 font-normal" />
                </tr>
              </thead>
              <tbody>
                {rules.map((r) => (
                  <RuleRow
                    key={r.id}
                    rule={r}
                    isAdmin={isAdmin}
                    onSaved={(updated) => setRules((cur) => (cur ?? []).map((x) => (x.id === updated.id ? updated : x)))}
                  />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  );
}

function AlertDetailPanel({ id, isAdmin, onChange }: { id: number; isAdmin: boolean; onChange: () => void }) {
  const [detail, setDetail] = useState<AlertDetail | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.get<AlertDetail>(`/api/alerts/${id}`).then(setDetail).catch((e) => setError(errorText(e)));
  }, [id]);

  const act = (action: "ack" | "resolve") => {
    setBusy(true);
    setError(null);
    api
      .post<AlertDetail>(`/api/alerts/${id}/${action}`, { note: note.trim() || null })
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
          <dt className="text-ink-3">aberto em</dt>
          <dd>{when(detail.opened_at)}</dd>
        </div>
        <div>
          <dt className="text-ink-3">visto por último</dt>
          <dd>{when(detail.last_seen_at)}</dd>
        </div>
        <div>
          <dt className="text-ink-3">regra</dt>
          <dd>{detail.rule}</dd>
        </div>
        <div>
          <dt className="text-ink-3">condição agora</dt>
          <dd className={detail.condition_active ? "text-crit" : "text-ok"}>{detail.condition_active ? "ativa" : "normal"}</dd>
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

      {isAdmin && detail.state !== "resolved" && (
        <div className="flex flex-wrap items-center gap-2">
          <label className="sr-only" htmlFor={`note-${id}`}>
            Nota
          </label>
          <input
            id={`note-${id}`}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            maxLength={200}
            placeholder="nota (opcional)"
            className="min-w-48 flex-1 rounded-md border border-rim bg-white/5 px-2 py-1 text-ink placeholder:text-ink-3"
          />
          {detail.state === "open" && (
            <button type="button" disabled={busy} onClick={() => act("ack")} className="rounded-md bg-warn/20 px-2 py-1 text-ink hover:bg-warn/30 disabled:opacity-50">
              reconhecer
            </button>
          )}
          <button
            type="button"
            disabled={busy || detail.condition_active}
            title={detail.condition_active ? "a condição ainda está ativa: reconheça em vez de resolver" : undefined}
            onClick={() => act("resolve")}
            className="rounded-md bg-ok/20 px-2 py-1 text-ink hover:bg-ok/30 disabled:opacity-50"
          >
            resolver
          </button>
        </div>
      )}
      {error && <p className="text-crit">{error}</p>}
    </div>
  );
}

const FIELD: Record<string, { label: string; min: number; max: number; step: number }> = {
  fire_at: { label: "dispara acima de (%)", min: 1, max: 100, step: 1 },
  clear_at: { label: "fecha abaixo de (%)", min: 1, max: 100, step: 1 },
  fire_after: { label: "janela de disparo (s)", min: 0, max: 3600, step: 10 },
  clear_after: { label: "janela de fechamento (s)", min: 0, max: 3600, step: 10 },
  threshold: { label: "quantidade", min: 1, max: 100, step: 1 },
  window: { label: "janela (s)", min: 60, max: 3600, step: 60 },
};

function RuleRow({ rule, isAdmin, onSaved }: { rule: AlertRule; isAdmin: boolean; onSaved: (r: AlertRule) => void }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<Record<string, number | boolean>>(rule.params);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const save = () => {
    // manda só o que mudou
    const changed = Object.fromEntries(Object.entries(draft).filter(([k, v]) => rule.params[k] !== v));
    if (Object.keys(changed).length === 0) {
      setEditing(false);
      return;
    }
    setBusy(true);
    setError(null);
    api
      .put<AlertRule>(`/api/alerts/rules/${rule.id}`, changed)
      .then((r) => {
        onSaved(r);
        setDraft(r.params);
        setEditing(false);
      })
      .catch((e) => setError(errorText(e)))
      .finally(() => setBusy(false));
  };

  return (
    <>
      <tr className={`border-t border-rim ${rule.enabled ? "" : "opacity-50"}`}>
        <td className="px-1 py-1.5 text-ink">
          {rule.title}
          {!rule.enabled && <span className="ml-2 text-ink-3">(desligada)</span>}
        </td>
        <td className="px-1 py-1.5 text-ink-2">{CATEGORY[rule.category]}</td>
        <td className={`px-1 py-1.5 ${SEVERITY[rule.severity].tone.split(" ")[0]}`}>{rule.severity}</td>
        <td className="px-1 py-1.5 text-ink-2">{rule.limits}</td>
        <td className="px-1 py-1.5 text-right">
          {isAdmin && (
            <button
              type="button"
              onClick={() => {
                setDraft(rule.params);
                setError(null);
                setEditing(!editing);
              }}
              aria-expanded={editing}
              className="rounded px-2 py-0.5 text-ink-3 hover:bg-white/5 hover:text-ink"
            >
              {editing ? "cancelar" : "editar"}
            </button>
          )}
        </td>
      </tr>
      {editing && (
        <tr>
          <td colSpan={5} className="px-1 pb-3">
            <div className="flex flex-wrap items-end gap-3 rounded-lg border border-rim p-3">
              {rule.editable.map((k) =>
                k === "enabled" ? (
                  <label key={k} className="flex items-center gap-2 text-ink-2">
                    <input type="checkbox" checked={Boolean(draft.enabled)} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} />
                    ligada
                  </label>
                ) : (
                  <label key={k} className="flex flex-col gap-1 text-ink-3">
                    {FIELD[k]?.label ?? k}
                    <input
                      type="number"
                      min={FIELD[k]?.min}
                      max={FIELD[k]?.max}
                      step={FIELD[k]?.step}
                      value={Number(draft[k])}
                      onChange={(e) => setDraft({ ...draft, [k]: e.target.valueAsNumber })}
                      className="w-32 rounded-md border border-rim bg-white/5 px-2 py-1 text-ink"
                    />
                  </label>
                ),
              )}
              <button type="button" disabled={busy} onClick={save} className="rounded-md bg-koi/20 px-3 py-1 text-ink hover:bg-koi/30 disabled:opacity-50">
                {busy ? "salvando…" : "salvar"}
              </button>
              {error && <p className="w-full text-crit">{error}</p>}
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

const KIND_LABEL: Record<string, string> = { open: "aberto", reopen: "reaberto", resolved: "resolvido", test: "teste" };
const SEND_STATUS: Record<string, { text: string; tone: string }> = {
  sent: { text: "enviada", tone: "text-ok" },
  pending: { text: "na fila", tone: "text-warn" },
  failed: { text: "falhou", tone: "text-crit" },
};

function Notifications() {
  const [state, setState] = useState<NotifyState | null>(null);
  const [draft, setDraft] = useState<NotifyPolicy | null>(null);
  const [msg, setMsg] = useState<{ text: string; tone: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api
      .get<NotifyState>("/api/notifications")
      .then((s) => {
        setState(s);
        setDraft((d) => d ?? s.policy);
      })
      .catch((e) => setMsg({ text: errorText(e), tone: "text-crit" }));
  }, []);

  useEffect(() => {
    load();
    const id = window.setInterval(load, 15_000);
    return () => window.clearInterval(id);
  }, [load]);

  if (!state || !draft) return null;
  const changed = Object.fromEntries(
    Object.entries(draft).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(state.policy[k as keyof NotifyPolicy])),
  );

  const save = () => {
    setBusy(true);
    api
      .put<NotifyPolicy>("/api/notifications/policy", changed)
      .then((p) => {
        setDraft(p);
        setMsg({ text: "política salva", tone: "text-ok" });
        load();
      })
      .catch((e) => setMsg({ text: errorText(e), tone: "text-crit" }))
      .finally(() => setBusy(false));
  };

  const test = () => {
    setBusy(true);
    api
      .post<{ id: number }>("/api/notifications/test")
      .then(() => {
        setMsg({ text: "mensagem de teste na fila; chega em alguns segundos", tone: "text-ok" });
        window.setTimeout(load, 6000);
      })
      .catch((e) => setMsg({ text: errorText(e), tone: "text-crit" }))
      .finally(() => setBusy(false));
  };

  const toggleCategory = (c: AlertCategory) => {
    const has = draft.categories.includes(c);
    setDraft({ ...draft, categories: has ? draft.categories.filter((x) => x !== c) : [...draft.categories, c] });
  };

  return (
    <Panel
      title="Notificações · Telegram"
      aside={
        <span className={`font-mono text-xs ${state.configured ? "text-ok" : "text-warn"}`}>
          {state.configured ? `bot configurado · chat ${state.chat}` : "bot não configurado (token e chat_id no servidor)"}
        </span>
      }
    >
      <div className="flex flex-wrap items-end gap-4 font-mono text-xs">
        <label className="flex items-center gap-2 text-ink-2">
          <input type="checkbox" checked={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} />
          enviar alertas
        </label>
        <label className="flex flex-col gap-1 text-ink-3">
          severidade mínima
          <select
            value={draft.min_severity}
            onChange={(e) => setDraft({ ...draft, min_severity: e.target.value as AlertSeverity })}
            className="rounded-md border border-rim bg-white/5 px-2 py-1 text-ink"
          >
            {(["critical", "high", "warning", "info"] as AlertSeverity[]).map((s) => (
              <option key={s} value={s} className="bg-glass-strong">
                {s}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2 text-ink-2">
          <input type="checkbox" checked={draft.notify_resolved} onChange={(e) => setDraft({ ...draft, notify_resolved: e.target.checked })} />
          avisar quando resolver
        </label>
        <fieldset className="flex flex-wrap gap-3">
          <legend className="mb-1 text-ink-3">categorias</legend>
          {(Object.keys(CATEGORY) as AlertCategory[]).map((c) => (
            <label key={c} className="flex items-center gap-1 text-ink-2">
              <input type="checkbox" checked={draft.categories.includes(c)} onChange={() => toggleCategory(c)} />
              {CATEGORY[c]}
            </label>
          ))}
        </fieldset>
        <button
          type="button"
          disabled={busy || Object.keys(changed).length === 0 || draft.categories.length === 0}
          onClick={save}
          className="rounded-md bg-koi/20 px-3 py-1 text-ink hover:bg-koi/30 disabled:opacity-40"
        >
          salvar
        </button>
        <button
          type="button"
          disabled={busy || !state.configured}
          onClick={test}
          className="rounded-md bg-white/10 px-3 py-1 text-ink hover:bg-white/15 disabled:opacity-40"
        >
          enviar teste
        </button>
      </div>
      {msg && <p className={`mt-2 font-mono text-xs ${msg.tone}`}>{msg.text}</p>}

      <h3 className="mb-1 mt-4 text-[11px] uppercase tracking-[0.18em] text-ink-3">Últimas mensagens</h3>
      {state.recent.length === 0 ? (
        <p className="text-sm text-ink-3">Nenhuma mensagem enviada ainda.</p>
      ) : (
        <ol className="space-y-1 font-mono text-xs">
          {state.recent.map((n) => (
            <li key={n.id} className="flex flex-wrap gap-x-3">
              <span className="text-ink-3">{when(n.created_at)}</span>
              <span className={SEND_STATUS[n.status].tone}>{SEND_STATUS[n.status].text}</span>
              <span className="text-ink-2">{KIND_LABEL[n.kind]}</span>
              <span>{n.title}</span>
              {n.attempts > 1 && <span className="text-ink-3">{n.attempts} tentativas</span>}
              {n.last_error && <span className="text-crit">{n.last_error}</span>}
            </li>
          ))}
        </ol>
      )}
    </Panel>
  );
}
