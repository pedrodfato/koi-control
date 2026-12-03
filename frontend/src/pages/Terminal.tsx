import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "../services/api";

type RunResult = {
  ok: boolean;
  error?: string | null;
  lines: string[];
  truncated?: boolean;
  ms?: number;
  needs_confirm?: boolean;
  prompt?: string;
};

type Entry = { line: string; result?: RunResult; note?: string; pending?: boolean };

const ALLOWED = /^[A-Za-z0-9._@: -]*$/;
const HISTORY_KEY = "koi.terminal.history";

function loadHistory(): string[] {
  try {
    const raw = JSON.parse(localStorage.getItem(HISTORY_KEY) ?? "[]");
    return Array.isArray(raw) ? raw.filter((x) => typeof x === "string").slice(-50) : [];
  } catch {
    return [];
  }
}

function saveHistory(h: string[]) {
  try {
    localStorage.setItem(HISTORY_KEY, JSON.stringify(h.slice(-50)));
  } catch {
    /* navegador sem storage: o histórico só dura a sessão */
  }
}

export function Terminal({ isAdmin }: { isAdmin: boolean }) {
  const [entries, setEntries] = useState<Entry[]>([
    { line: "", note: "terminal só leitura: cada linha escolhe um comando do catálogo. digite help." },
  ]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState<string | null>(null);
  const history = useRef<string[]>(loadHistory());
  const cursor = useRef<number>(history.current.length);
  const end = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLInputElement>(null);

  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
  }, [entries]);

  if (!isAdmin) {
    return <p className="glass p-4 text-sm text-ink-3">O terminal é restrito a administradores.</p>;
  }

  const send = (line: string, confirm: boolean) => {
    setBusy(true);
    setEntries((cur) => [...cur, { line: confirm ? `${line}  (confirmado)` : line, pending: true }]);
    api
      .post<RunResult>("/api/terminal/run", { line, confirm })
      .then((r) => {
        setEntries((cur) => [...cur.slice(0, -1), { line: cur[cur.length - 1].line, result: r }]);
        if (r.needs_confirm) setConfirming(line);
      })
      .catch((e) => {
        const msg = e instanceof ApiError ? (e.status === 429 ? "muitos comandos seguidos; espere um minuto" : e.message) : "falha ao falar com a API";
        setEntries((cur) => [...cur.slice(0, -1), { line: cur[cur.length - 1].line, result: { ok: false, error: msg, lines: [] } }]);
      })
      .finally(() => {
        setBusy(false);
        field.current?.focus();
      });
  };

  const submit = () => {
    const line = input.trim();
    setInput("");
    if (confirming) {
      const yes = /^(s|sim|y|yes)$/i.test(line);
      const pendingLine = confirming;
      setConfirming(null);
      if (yes) send(pendingLine, true);
      else setEntries((cur) => [...cur, { line: line || "n", note: "cancelado" }]);
      return;
    }
    if (!line) return;
    history.current = [...history.current.filter((h) => h !== line), line];
    cursor.current = history.current.length;
    saveHistory(history.current);
    if (line === "clear") {
      setEntries([]);
      return;
    }
    send(line, false);
  };

  const onKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") {
      e.preventDefault();
      if (!busy) submit();
    } else if (e.key === "ArrowUp" && !confirming) {
      e.preventDefault();
      cursor.current = Math.max(cursor.current - 1, 0);
      setInput(history.current[cursor.current] ?? "");
    } else if (e.key === "ArrowDown" && !confirming) {
      e.preventDefault();
      cursor.current = Math.min(cursor.current + 1, history.current.length);
      setInput(history.current[cursor.current] ?? "");
    } else if (e.key === "l" && e.ctrlKey) {
      e.preventDefault();
      setEntries([]);
    }
  };

  const invalid = !confirming && !ALLOWED.test(input);

  return (
    <div className="space-y-4">
      <header className="glass p-4 sm:p-5">
        <h1 className="font-display text-3xl font-semibold tracking-tight sm:text-4xl">Terminal</h1>
        <p className="mt-1 font-mono text-xs text-ink-3">
          somente leitura · sem shell, pipes ou redirecionamentos · cada comando fica na auditoria · ↑↓ histórico · ctrl+L limpa
        </p>
      </header>

      <section
        className="glass min-h-[60vh] p-4 font-mono text-xs leading-relaxed"
        onClick={() => field.current?.focus()}
        aria-label="Terminal administrativo"
      >
        <div className="max-h-[65vh] space-y-2 overflow-y-auto pr-1" role="log" aria-live="polite">
          {entries.map((e, i) => (
            <div key={i}>
              {e.line && (
                <div>
                  <span className="text-koi-bright">koi ›</span> <span className="text-ink">{e.line}</span>
                </div>
              )}
              {e.note && <div className="text-ink-3">{e.note}</div>}
              {e.pending && <div className="text-ink-3">…</div>}
              {e.result && (
                <>
                  {e.result.needs_confirm && <div className="text-warn">{e.result.prompt}</div>}
                  {e.result.error && <div className="text-crit">{e.result.error}</div>}
                  {e.result.lines.length > 0 && <pre className="whitespace-pre-wrap break-all text-ink-2">{e.result.lines.join("\n")}</pre>}
                  {e.result.truncated && <div className="text-warn">saída cortada no limite (400 linhas / 64 KB)</div>}
                  {e.result.ok && e.result.ms != null && <div className="text-ink-3">({e.result.ms} ms)</div>}
                </>
              )}
            </div>
          ))}
          <div ref={end} />
        </div>

        <label className="mt-3 flex items-center gap-2 border-t border-rim pt-3">
          <span className={confirming ? "text-warn" : "text-koi-bright"}>{confirming ? "[s/N] ›" : "koi ›"}</span>
          <input
            ref={field}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKey}
            maxLength={200}
            autoFocus
            spellCheck={false}
            autoComplete="off"
            aria-label={confirming ? "Confirmar (s ou n)" : "Comando"}
            className={`flex-1 bg-transparent text-ink outline-none ${invalid ? "text-crit" : ""}`}
            placeholder={confirming ? "s para continuar, n para cancelar" : "help"}
          />
        </label>
        {invalid && <p className="mt-1 text-crit">caractere não permitido: use letras, números, espaço e . _ @ : -</p>}
      </section>
    </div>
  );
}
