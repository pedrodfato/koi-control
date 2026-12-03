import { useCallback, useEffect, useState } from "react";
import { Panel } from "../components/Panel";
import { api, ApiError } from "../services/api";
import type { ActivityCategory, ActivityItem, ActivityPage } from "../services/types";

type Filter = "all" | ActivityCategory;

const CATEGORY: Record<ActivityCategory, { text: string; tone: string }> = {
  operational: { text: "operacional", tone: "border-koi/40 text-koi-bright" },
  security: { text: "segurança", tone: "border-crit/50 text-crit" },
  audit: { text: "auditoria", tone: "border-rim-strong text-ink-2" },
};

const KIND: Record<string, string> = {
  "service.failed": "serviço falhou",
  "service.recovered": "serviço recuperou",
  "service.restarted": "serviço reiniciou",
  "service.stopped": "serviço parou",
  "service.started": "serviço iniciou",
  "alert.open": "alerta aberto",
  "alert.acknowledged": "alerta reconhecido",
  "alert.resolved": "alerta resolvido",
  "security.new": "evento de segurança",
  "security.investigating": "evento em investigação",
  "security.resolved": "evento resolvido",
  "security.false_positive": "falso positivo",
  "auth.login": "login",
  "auth.logout": "logout",
  "auth.refresh_reuse": "refresh reutilizado",
  "docker.logs.read": "leitura de logs (Docker)",
  "journal.logs.read": "leitura de logs (journal)",
  "alert.ack": "reconheceu alerta",
  "alert.resolve": "resolveu alerta",
  "alert.rule.update": "alterou limites",
  "security.event.state": "triagem de evento",
};

function when(ts: number): string {
  return new Date(ts * 1000).toLocaleString("pt-BR");
}

export function Activity({ isAdmin }: { isAdmin: boolean }) {
  const [filter, setFilter] = useState<Filter>(isAdmin ? "all" : "operational");
  const [items, setItems] = useState<ActivityItem[] | null>(null);
  const [next, setNext] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const fetchPage = useCallback(
    (before: number | null) => {
      const q = new URLSearchParams({ category: filter, limit: "100" });
      if (before) q.set("before", String(before));
      setLoading(true);
      return api
        .get<ActivityPage>(`/api/activity?${q}`)
        .then((p) => {
          setError(null);
          setNext(p.next_before);
          return p.items;
        })
        .catch((e) => {
          setError(e instanceof ApiError ? e.message : "Falha ao falar com a API.");
          return [] as ActivityItem[];
        })
        .finally(() => setLoading(false));
    },
    [filter],
  );

  useEffect(() => {
    setItems(null);
    fetchPage(null).then(setItems);
  }, [fetchPage]);

  const filters: [Filter, string][] = isAdmin
    ? [
        ["all", "tudo"],
        ["operational", "operacional"],
        ["security", "segurança"],
        ["audit", "auditoria"],
      ]
    : [["operational", "operacional"]];

  return (
    <div className="space-y-4">
      <header className="glass p-4 sm:p-5">
        <h1 className="font-display text-3xl font-semibold tracking-tight sm:text-4xl">Atividade</h1>
        <p className="mt-1 font-mono text-xs text-ink-3">
          operacional, segurança e auditoria · cada item com a sua categoria{isAdmin ? "" : " · segurança e auditoria só para admin"}
        </p>
      </header>

      <Panel
        title="Linha do tempo"
        aside={
          <div className="flex gap-1 font-mono text-xs">
            {filters.map(([f, label]) => (
              <button
                key={f}
                type="button"
                aria-pressed={f === filter}
                onClick={() => setFilter(f)}
                className={`rounded-md px-2 py-1 ${f === filter ? "bg-koi/20 text-ink" : "text-ink-3 hover:text-ink"}`}
              >
                {label}
              </button>
            ))}
          </div>
        }
      >
        {error && <p className="text-sm text-crit">{error}</p>}
        {!items ? (
          <p className="py-6 text-center text-sm text-ink-3">Carregando…</p>
        ) : items.length === 0 ? (
          <p className="py-6 text-center text-sm text-ink-3">Nada registrado ainda.</p>
        ) : (
          <>
            <ol className="space-y-1.5 font-mono text-xs">
              {items.map((i, n) => (
                <li key={`${i.ref}-${i.kind}-${i.ts}-${n}`} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 border-t border-rim pt-1.5">
                  <span className="w-36 shrink-0 text-ink-3">{when(i.ts)}</span>
                  <span className={`shrink-0 rounded border px-1.5 text-[10px] uppercase tracking-wider ${CATEGORY[i.category].tone}`}>
                    {CATEGORY[i.category].text}
                  </span>
                  <span className={i.success === false ? "text-crit" : "text-ink"}>{KIND[i.kind] ?? i.kind}</span>
                  <span className="text-ink-2">{i.title}</span>
                  {i.actor && <span className="text-ink-3">por {i.actor}</span>}
                  {i.detail && <span className="w-full pl-36 text-ink-3 sm:pl-[10.5rem]">{i.detail}</span>}
                </li>
              ))}
            </ol>
            {next && (
              <button
                type="button"
                disabled={loading}
                onClick={() => fetchPage(next).then((more) => setItems((cur) => [...(cur ?? []), ...more]))}
                className="mt-3 rounded-md bg-white/10 px-3 py-1 font-mono text-xs text-ink hover:bg-white/15 disabled:opacity-50"
              >
                {loading ? "carregando…" : "carregar mais antigos"}
              </button>
            )}
          </>
        )}
      </Panel>
    </div>
  );
}
