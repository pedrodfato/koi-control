import type { PageId } from "../components/Sidebar";

const PLANS: Record<Exclude<PageId, "overview">, { title: string; items: string[] }> = {
  docker: {
    title: "Docker",
    items: [
      "Containers e imagens",
      "Iniciar, parar e reiniciar containers",
      "Logs em tempo real",
      "CPU e RAM por container",
      "Volumes e redes",
    ],
  },
  processes: {
    title: "Processos",
    items: ["Lista com PID, usuário, CPU e memória", "Maiores consumidores de memória", "Encerrar processos (com confirmação)"],
  },
  services: {
    title: "Serviços",
    items: ["Units do systemd e status", "Start, stop e restart", "Habilitar e desabilitar no boot", "Logs do journal"],
  },
  security: {
    title: "Segurança",
    items: ["Regras do UFW", "Portas abertas", "Tentativas de login SSH", "Usuários e grupos", "Atualizações de segurança"],
  },
  terminal: {
    title: "Terminal",
    items: ["Terminal no navegador (como seu usuário, nunca root)", "Sessões persistentes com tmux", "Confirmação de senha para abrir"],
  },
  hermes: {
    title: "Hermes",
    items: ["Status do container do gateway", "Logs do agente", "Reiniciar o serviço", "CPU e RAM", "Integrações e automações"],
  },
};

export function Upcoming({ page }: { page: Exclude<PageId, "overview"> }) {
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
