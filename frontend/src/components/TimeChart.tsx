import { useEffect, useRef } from "react";
import uPlot from "uplot";

export type ChartSeries = { label: string; color: string; format: (v: number) => string };

type Props = {
  t: number[];
  values: (number | null)[][];
  series: ChartSeries[];
  height?: number;
  yMax?: number;
  yFormat: (v: number) => string;
  ariaLabel: string;
};

const AXIS = "#8fa5a8";

function timeLabel(ts: number, span: number) {
  const d = new Date(ts * 1000);
  // janelas curtas (ao vivo) precisam dos segundos, senão os rótulos se repetem
  const hm = d.toLocaleTimeString("pt-BR", span <= 900 ? undefined : { hour: "2-digit", minute: "2-digit" });
  return span > 86400 ? `${d.toLocaleDateString("pt-BR", { day: "2-digit", month: "2-digit" })} ${hm}` : hm;
}
const GRID = "rgba(143, 165, 168, 0.09)";

function fill(color: string) {
  return (u: uPlot) => {
    const g = u.ctx.createLinearGradient(0, u.bbox.top, 0, u.bbox.top + u.bbox.height);
    g.addColorStop(0, `${color}38`);
    g.addColorStop(1, `${color}00`);
    return g;
  };
}

function tooltipPlugin(series: ChartSeries[]): uPlot.Plugin {
  let tip: HTMLDivElement;
  return {
    hooks: {
      init: (u) => {
        tip = document.createElement("div");
        tip.className =
          "pointer-events-none absolute z-10 hidden rounded-lg border border-rim-strong bg-glass-strong px-3 py-2 font-mono text-xs text-ink shadow-lg";
        u.over.appendChild(tip);
      },
      setCursor: (u) => {
        const i = u.cursor.idx;
        if (i == null || u.cursor.left == null || u.cursor.left < 0) {
          tip.classList.add("hidden");
          return;
        }
        const time = new Date(u.data[0][i] * 1000).toLocaleTimeString("pt-BR");
        tip.replaceChildren();
        const head = document.createElement("div");
        head.className = "mb-1 text-ink-3";
        head.textContent = time;
        tip.appendChild(head);
        series.forEach((s, k) => {
          const v = u.data[k + 1][i];
          const row = document.createElement("div");
          row.className = "flex items-center gap-2";
          const dot = document.createElement("span");
          dot.className = "inline-block h-2 w-2 rounded-full";
          dot.style.background = s.color;
          const text = document.createElement("span");
          text.textContent = `${s.label} ${v == null ? "—" : s.format(v)}`;
          row.append(dot, text);
          tip.appendChild(row);
        });
        tip.classList.remove("hidden");
        const left = u.cursor.left + 14;
        const flip = left + tip.offsetWidth > u.over.clientWidth;
        tip.style.left = `${flip ? u.cursor.left - tip.offsetWidth - 14 : left}px`;
        tip.style.top = `${Math.max((u.cursor.top ?? 0) - 20, 0)}px`;
      },
    },
  };
}

export function TimeChart({ t, values, series, height = 160, yMax, yFormat, ariaLabel }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const plot = useRef<uPlot | null>(null);

  useEffect(() => {
    const el = host.current;
    if (!el) return;
    const opts: uPlot.Options = {
      width: el.clientWidth,
      height,
      padding: [8, 4, 0, 0],
      cursor: { points: { size: 8 }, drag: { x: false, y: false } },
      legend: { show: false },
      scales: { x: { time: true }, y: { range: (_u, _min, max) => [0, yMax ?? Math.max(max * 1.15, 1)] } },
      axes: [
        {
          stroke: AXIS,
          grid: { stroke: GRID, width: 1 },
          ticks: { show: false },
          font: "11px IBM Plex Mono",
          size: 28,
          values: (u, splits) => {
            const span = (u.scales.x.max ?? 0) - (u.scales.x.min ?? 0);
            return splits.map((s) => timeLabel(s, span));
          },
        },
        {
          stroke: AXIS,
          grid: { stroke: GRID, width: 1 },
          ticks: { show: false },
          font: "11px IBM Plex Mono",
          size: 64,
          values: (_u, splits) => splits.map(yFormat),
        },
      ],
      series: [
        {},
        ...series.map((s) => ({
          label: s.label,
          stroke: s.color,
          width: 2,
          fill: series.length === 1 ? fill(s.color) : undefined,
          points: { show: false },
        })),
      ],
      plugins: [tooltipPlugin(series)],
    };
    plot.current = new uPlot(opts, [t, ...values] as uPlot.AlignedData, el);

    const ro = new ResizeObserver(() => plot.current?.setSize({ width: el.clientWidth, height }));
    ro.observe(el);
    return () => {
      ro.disconnect();
      plot.current?.destroy();
      plot.current = null;
    };
    // as séries são fixas por gráfico; os dados entram pelo efeito abaixo
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [height, yMax]);

  useEffect(() => {
    plot.current?.setData([t, ...values] as uPlot.AlignedData);
  }, [t, values]);

  return (
    <figure className="m-0">
      {series.length > 1 && (
        <figcaption className="mb-2 flex gap-4 text-xs text-ink-2">
          {series.map((s) => (
            <span key={s.label} className="flex items-center gap-1.5">
              <span className="inline-block h-0.5 w-3 rounded" style={{ background: s.color }} />
              {s.label}
            </span>
          ))}
        </figcaption>
      )}
      <div ref={host} role="img" aria-label={ariaLabel} className="relative w-full" />
    </figure>
  );
}
