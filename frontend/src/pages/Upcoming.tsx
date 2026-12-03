import type { PageId } from "../components/Sidebar";

const PLANS: Record<Exclude<PageId, "overview" | "docker" | "processes" | "services" | "alerts" | "security" | "activity" | "hermes">, { title: string; items: string[] }> = {
  terminal: {
    title: "Terminal",
    items: ["Terminal no navegador (como seu usuário, nunca root)", "Sessões persistentes com tmux", "Confirmação de senha para abrir"],
  },
};

export function Upcoming({ page }: { page: Exclude<PageId, "overview" | "docker" | "processes" | "services" | "alerts" | "security" | "activity" | "hermes"> }) {
  const plan = PLANS[page];
  return (
    <section className="glass max-w-2xl p-6 sm:p-8">
      <h1 className="font-display text-3xl font-semibold tracking-tight sm:text-4xl">{plan.title}</h1>
      <p className="mt-2 text-sm text-ink-2">Este módulo ainda não foi ligado ao host-agent. O que vai ter aqui:</p>
      <ul className="mt-5 space-y-2 font-mono text-sm text-ink-2">
        {plan.items.map((item) => (
          <li key={item} className="flex gap-3">
            <span aria-hidden="true" className="text-koi">
              ~
            </span>
            {item}
          </li>
        ))}
      </ul>
    </section>
  );
}
