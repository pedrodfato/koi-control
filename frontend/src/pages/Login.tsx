import { useState, type FormEvent } from "react";
import { ApiError } from "../services/api";
import { useAuth } from "../services/auth";

const USERNAME_RE = /^[a-z_][a-z0-9_-]{0,31}$/;

export function Login() {
  const { login } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!USERNAME_RE.test(username)) {
      setError("Use só letras minúsculas, números, _ ou -.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await login(username, password);
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) setError("Muitas tentativas. Espere um minuto e tente de novo.");
      else if (err instanceof ApiError && err.status === 401) setError("Usuário ou senha incorretos.");
      else setError("Não foi possível falar com a API.");
      setPassword("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="grid min-h-full place-items-center p-4">
      <form onSubmit={submit} className="glass w-full max-w-sm space-y-5 p-6 sm:p-8" noValidate>
        <div>
          <p className="font-display text-3xl font-semibold tracking-tight">
            koi<span className="text-koi-bright">·</span>control
          </p>
          <p className="mt-1 text-sm text-ink-3">Entre para administrar a VPS.</p>
        </div>

        <label className="block space-y-1.5">
          <span className="text-sm text-ink-2">Usuário</span>
          <input
            autoFocus
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            maxLength={32}
            value={username}
            onChange={(e) => setUsername(e.target.value.trim())}
            className="w-full rounded-lg border border-rim-strong bg-pond/60 px-3 py-2 font-mono text-sm outline-none focus:border-koi"
          />
        </label>

        <label className="block space-y-1.5">
          <span className="text-sm text-ink-2">Senha</span>
          <input
            type="password"
            autoComplete="current-password"
            maxLength={256}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="w-full rounded-lg border border-rim-strong bg-pond/60 px-3 py-2 font-mono text-sm outline-none focus:border-koi"
          />
        </label>

        {error && (
          <p role="alert" className="flex gap-2 text-sm text-crit">
            <span aria-hidden="true">▲</span>
            {error}
          </p>
        )}

        <button
          type="submit"
          disabled={busy || !username || !password}
          className="w-full rounded-lg bg-koi px-4 py-2.5 text-sm font-semibold text-pond transition-colors hover:bg-koi-bright disabled:opacity-50"
        >
          {busy ? "Entrando…" : "Entrar"}
        </button>
      </form>
    </main>
  );
}
