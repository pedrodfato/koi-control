import type { ReactNode } from "react";

type Props = {
  title: string;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
};

export function Panel({ title, aside, children, className = "" }: Props) {
  return (
    <section className={`glass p-4 sm:p-5 ${className}`}>
      <header className="mb-3 flex items-baseline justify-between gap-3">
        <h2 className="font-mono text-[11px] font-medium uppercase tracking-[0.18em] text-ink-3">{title}</h2>
        {aside}
      </header>
      {children}
    </section>
  );
}

export function Meter({ value, label }: { value: number; label: string }) {
  const tone = value >= 90 ? "bg-crit" : value >= 75 ? "bg-warn" : "bg-koi";
  return (
    <div
      role="meter"
      aria-label={label}
      aria-valuenow={Math.round(value)}
      aria-valuemin={0}
      aria-valuemax={100}
      className="h-1.5 w-full overflow-hidden rounded-full bg-white/8"
    >
      <div className={`h-full rounded-full ${tone} transition-[width] duration-500`} style={{ width: `${Math.min(value, 100)}%` }} />
    </div>
  );
}
