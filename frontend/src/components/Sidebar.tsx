import { useEffect } from "react";
import type { SocketState } from "../hooks/useMetricsSocket";

export type PageId = "overview" | "docker" | "processes" | "services" | "security" | "terminal" | "hermes" | "alerts" | "activity";

export const PAGES: { id: PageId; key: string; label: string }[] = [
  { id: "overview", key: "1", label: "Visão geral" },
  { id: "docker", key: "2", label: "Docker" },
  { id: "processes", key: "3", label: "Processos" },
  { id: "services", key: "4", label: "Serviços" },
  { id: "security", key: "5", label: "Segurança" },
  { id: "terminal", key: "6", label: "Terminal" },
  { id: "hermes", key: "7", label: "Hermes" },
  { id: "alerts", key: "8", label: "Alertas" },
  { id: "activity", key: "9", label: "Atividade" },
];

const STATE_LABEL: Record<SocketState, { text: string; tone: string; glyph: string }> = {
  live: { text: "ao vivo", tone: "text-ok", glyph: "●" },
  connecting: { text: "conectando", tone: "text-ink-3", glyph: "◌" },
  "agent-down": { text: "agent fora do ar", tone: "text-crit", glyph: "▲" },
  offline: { text: "sem conexão", tone: "text-warn", glyph: "■" },
};

type Props = {
  current: PageId;
  onSelect: (id: PageId) => void;
  hostname?: string;
  username: string;
  socket: SocketState;
  onLogout: () => void;
  alerts?: { active: number; critical: number };
};

export function Sidebar({ current, onSelect, hostname, username, socket, onLogout, alerts }: Props) {
  // atalhos 1–9, fora de campos de texto
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement;
      if (e.metaKey || e.ctrlKey || e.altKey || target.closest("input, textarea, [contenteditable]")) return;
      const page = PAGES.find((p) => p.key === e.key);
      if (page) onSelect(page.id);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onSelect]);

  const st = STATE_LABEL[socket];

  return (
    <aside className="glass flex flex-col gap-6 p-4 lg:sticky lg:top-4 lg:h-[calc(100vh-2rem)] lg:w-60">
      <div>
        <p className="font-display text-2xl font-semibold tracking-tight">
          koi<span className="text-koi-bright">·</span>control
        </p>
        <p className="mt-1 truncate font-mono text-xs text-ink-3">{hostname ?? "…"}</p>
      </div>

      <nav aria-label="Módulos">
        <ul className="flex gap-1 overflow-x-auto lg:flex-col">
          {PAGES.map((p) => {
            const active = p.id === current;
            return (
              <li key={p.id}>
                <button
                  type="button"
                  onClick={() => onSelect(p.id)}
                  aria-current={active ? "page" : undefined}
                  className={`flex w-full items-center gap-3 whitespace-nowrap rounded-lg px-3 py-2 text-left text-sm transition-colors ${
                    active ? "bg-koi/15 text-ink" : "text-ink-2 hover:bg-white/5 hover:text-ink"
                  }`}
                >
                  <kbd className={`font-mono text-[11px] ${active ? "text-koi-bright" : "text-ink-3"}`}>{p.key}</kbd>
                  {p.label}
                  {p.id === "alerts" && alerts && alerts.active > 0 && (
                    <span
                      className={`ml-auto rounded-full px-1.5 font-mono text-[11px] ${alerts.critical ? "bg-crit/25 text-crit" : "bg-warn/20 text-warn"}`}
                      aria-label={`${alerts.active} alerta(s) ativo(s)`}
                    >
                      {alerts.active}
                    </span>
                  )}
                </button>
              </li>
            );
          })}
        </ul>
      </nav>

      <div className="mt-auto space-y-3 border-t border-rim pt-4 text-xs">
        <p className={`flex items-center gap-2 font-mono ${st.tone}`}>
          <span aria-hidden="true">{st.glyph}</span>
          {st.text}
        </p>
        <div className="flex items-center justify-between text-ink-3">
          <span className="font-mono">{username}</span>
          <button type="button" onClick={onLogout} className="rounded px-2 py-1 text-ink-2 hover:bg-white/5 hover:text-ink">
            Sair
          </button>
        </div>
      </div>
    </aside>
  );
}
