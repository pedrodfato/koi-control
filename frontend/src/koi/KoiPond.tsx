import { useEffect, useRef } from "react";
import { KoiPond as Engine } from "./engine";

export function KoiPond() {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const engine = new Engine(canvas, reduced);
    let disposed = false;

    // mede a célula só depois que a fonte mono carregou
    document.fonts.ready.then(() => {
      if (disposed) return;
      engine.resize();
      engine.start();
    });

    const onResize = () => engine.resize();
    const onVisibility = () => (document.hidden ? engine.stop() : engine.start());
    window.addEventListener("resize", onResize);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      disposed = true;
      engine.stop();
      window.removeEventListener("resize", onResize);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, []);

  return <canvas ref={ref} aria-hidden="true" className="fixed inset-0 -z-10" />;
}
