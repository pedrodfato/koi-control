/**
 * Lago ASCII: um koi que nada pelo fundo da tela, rasterizado em uma grade de
 * caracteres monoespaçados. O corpo é uma corrente de pontos (cada ponto segue
 * o anterior a uma distância fixa); a ondulação da cabeça se propaga pelo corpo.
 */

type Vec = { x: number; y: number };
type Ripple = { x: number; y: number; born: number };

const BODY_RAMP = ".:-=+*#%@";
const COLORS = {
  water: "#081416",
  waterInk: "rgba(64, 120, 124, 0.32)",
  waterInkBright: "rgba(96, 160, 160, 0.42)",
  ripple: "rgba(150, 200, 196, ",
  shadow: "rgba(0, 0, 0, 0.45)",
  white: "#EDE4D3",
  orange: "#E2782F",
  red: "#C8502A",
  fin: "rgba(237, 228, 211, 0.55)",
  eye: "#081416",
  pad: "rgba(134, 169, 127, 0.55)",
  padDark: "rgba(92, 128, 88, 0.5)",
};

const SEGMENTS = 14;
const FONT_PX = 13;
const LINE_PX = 16;

function clamp(v: number, lo: number, hi: number) {
  return v < lo ? lo : v > hi ? hi : v;
}

function angleDiff(a: number, b: number) {
  let d = b - a;
  while (d > Math.PI) d -= Math.PI * 2;
  while (d < -Math.PI) d += Math.PI * 2;
  return d;
}

// pseudo-aleatório estável por célula, para o brilho da água não "ferver"
function hash(x: number, y: number) {
  const s = Math.sin(x * 127.1 + y * 311.7) * 43758.5453;
  return s - Math.floor(s);
}

export class KoiPond {
  private ctx: CanvasRenderingContext2D;
  private w = 0;
  private h = 0;
  private cw = 8;
  private cols = 0;
  private rows = 0;
  private spine: Vec[] = [];
  private heading = 0;
  private speed = 52;
  private maxW = 26;
  private seg = 18;
  private ripples: Ripple[] = [];
  private lastRipple = 0;
  private pads: { x: number; y: number; r: number; notch: number }[] = [];
  private raf = 0;
  private last = 0;
  private t = 0;
  private running = false;

  constructor(private canvas: HTMLCanvasElement, private reducedMotion: boolean) {
    const ctx = canvas.getContext("2d", { alpha: false });
    if (!ctx) throw new Error("canvas 2d indisponível");
    this.ctx = ctx;
  }

  resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    this.w = window.innerWidth;
    this.h = window.innerHeight;
    this.canvas.width = Math.floor(this.w * dpr);
    this.canvas.height = Math.floor(this.h * dpr);
    this.canvas.style.width = `${this.w}px`;
    this.canvas.style.height = `${this.h}px`;
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.ctx.font = `${FONT_PX}px "IBM Plex Mono", ui-monospace, monospace`;
    this.ctx.textBaseline = "middle";
    this.ctx.textAlign = "center";
    this.cw = Math.max(this.ctx.measureText("M").width, 6);
    this.cols = Math.ceil(this.w / this.cw);
    this.rows = Math.ceil(this.h / LINE_PX);

    this.maxW = clamp(Math.min(this.w, this.h) * 0.05, 22, 46);
    this.seg = this.maxW * 0.72;
    if (this.spine.length === 0) this.spawn();
    this.pads = [
      { x: this.w * 0.88, y: this.h * 0.18, r: 46, notch: 2.4 },
      { x: this.w * 0.93, y: this.h * 0.3, r: 28, notch: 4.1 },
      { x: this.w * 0.08, y: this.h * 0.86, r: 38, notch: 0.9 },
    ];
  }

  private spawn() {
    const x = this.w * 0.3;
    const y = this.h * 0.55;
    this.heading = -0.35;
    this.spine = Array.from({ length: SEGMENTS }, (_, i) => ({
      x: x - Math.cos(this.heading) * this.seg * i,
      y: y - Math.sin(this.heading) * this.seg * i,
    }));
  }

  start() {
    this.running = true;
    this.last = performance.now();
    if (this.reducedMotion) {
      this.step(0);
      this.draw();
      return;
    }
    const loop = (now: number) => {
      if (!this.running) return;
      const dt = Math.min((now - this.last) / 1000, 0.05);
      // ~30 fps: suficiente para o peixe e leve para o navegador
      if (now - this.last >= 33) {
        this.last = now;
        this.step(dt);
        this.draw();
      }
      this.raf = requestAnimationFrame(loop);
    };
    this.raf = requestAnimationFrame(loop);
  }

  stop() {
    this.running = false;
    cancelAnimationFrame(this.raf);
  }

  private step(dt: number) {
    this.t += dt;
    const head = this.spine[0];

    // vagueia devagar; perto da borda, volta para dentro do lago
    const wander = Math.sin(this.t * 0.31) * 0.35 + Math.sin(this.t * 0.77 + 1.3) * 0.25;
    const margin = Math.min(this.w, this.h) * 0.14;
    const outX = head.x < margin ? margin - head.x : head.x > this.w - margin ? head.x - (this.w - margin) : 0;
    const outY = head.y < margin ? margin - head.y : head.y > this.h - margin ? head.y - (this.h - margin) : 0;
    const outside = clamp((outX + outY) / margin, 0, 1.5);
    const toCenter = Math.atan2(this.h / 2 - head.y, this.w / 2 - head.x);
    this.heading += (wander * 0.6 + angleDiff(this.heading, toCenter) * outside * 1.6) * dt;

    // a cabeça oscila; a corrente transforma isso em nado
    const swim = this.heading + Math.sin(this.t * 5.2) * 0.22;
    head.x += Math.cos(swim) * this.speed * dt;
    head.y += Math.sin(swim) * this.speed * dt;
    for (let i = 1; i < this.spine.length; i++) {
      const prev = this.spine[i - 1];
      const cur = this.spine[i];
      const dx = cur.x - prev.x;
      const dy = cur.y - prev.y;
      const d = Math.hypot(dx, dy) || 1;
      cur.x = prev.x + (dx / d) * this.seg;
      cur.y = prev.y + (dy / d) * this.seg;
    }

    if (this.t - this.lastRipple > 0.9) {
      this.lastRipple = this.t;
      this.ripples.push({ x: head.x, y: head.y, born: this.t });
    }
    this.ripples = this.ripples.filter((r) => this.t - r.born < 3.2);
  }

  private width(s: number) {
    // cabeça arredondada, corpo cheio no primeiro terço, afinando até a cauda
    const body = Math.pow(Math.sin(Math.PI * clamp(s * 0.9 + 0.07, 0, 1)), 0.65);
    return this.maxW * body * (1 - 0.45 * s);
  }

  private put(ch: string, col: number, row: number, color: string, dx = 0, dy = 0) {
    this.ctx.fillStyle = color;
    this.ctx.fillText(ch, col * this.cw + this.cw / 2 + dx, row * LINE_PX + LINE_PX / 2 + dy);
  }

  private draw() {
    const { ctx } = this;
    ctx.fillStyle = COLORS.water;
    ctx.fillRect(0, 0, this.w, this.h);
    this.drawWater();
    this.drawRipples();
    this.drawPads();
    this.drawFish(true);
    this.drawFish(false);
  }

  private drawWater() {
    const t = this.t;
    for (let r = 0; r < this.rows; r++) {
      for (let c = 0; c < this.cols; c++) {
        const v = Math.sin(c * 0.11 + t * 0.5) + Math.sin(r * 0.23 - t * 0.35) + Math.sin((c + r * 2) * 0.05 + t * 0.22);
        // colunas alternadas: a ondulação fica rendada em vez de virar bloco
        if (v > 2.45 && (c + r) % 3 === 0) {
          this.put("~", c, r, v > 2.75 ? COLORS.waterInkBright : COLORS.waterInk);
        } else if (hash(c, r) > 0.985) {
          this.put(hash(r, c) > 0.5 ? "." : "`", c, r, COLORS.waterInk);
        }
      }
    }
  }

  private drawRipples() {
    for (const rp of this.ripples) {
      const age = this.t - rp.born;
      const radius = 10 + age * 34;
      const alpha = 0.38 * (1 - age / 3.2);
      const steps = Math.max(12, Math.floor((Math.PI * 2 * radius) / this.cw));
      const color = `${COLORS.ripple}${alpha.toFixed(3)})`;
      for (let i = 0; i < steps; i++) {
        const a = (i / steps) * Math.PI * 2;
        const col = Math.floor((rp.x + Math.cos(a) * radius) / this.cw);
        const row = Math.floor((rp.y + Math.sin(a) * radius * 0.85) / LINE_PX);
        this.put(age < 1 ? "o" : ".", col, row, color);
      }
    }
  }

  private drawPads() {
    for (const pad of this.pads) {
      const c0 = Math.floor((pad.x - pad.r) / this.cw);
      const c1 = Math.ceil((pad.x + pad.r) / this.cw);
      const r0 = Math.floor((pad.y - pad.r) / LINE_PX);
      const r1 = Math.ceil((pad.y + pad.r) / LINE_PX);
      for (let r = r0; r <= r1; r++) {
        for (let c = c0; c <= c1; c++) {
          const x = c * this.cw + this.cw / 2 - pad.x;
          const y = r * LINE_PX + LINE_PX / 2 - pad.y;
          const d = Math.hypot(x, y);
          if (d > pad.r) continue;
          // fenda em "V" típica da folha de lótus
          if (Math.abs(angleDiff(Math.atan2(y, x), pad.notch)) < 0.28 && d > pad.r * 0.15) continue;
          const edge = d / pad.r;
          this.put(edge > 0.82 ? "o" : edge > 0.5 ? "%" : "&", c, r, edge > 0.82 ? COLORS.padDark : COLORS.pad);
        }
      }
    }
  }

  private drawFish(shadow: boolean) {
    const sp = this.spine;
    const ox = shadow ? 7 : 0;
    const oy = shadow ? 11 : 0;
    const finReach = this.maxW * 2.4;

    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const p of sp) {
      minX = Math.min(minX, p.x); maxX = Math.max(maxX, p.x);
      minY = Math.min(minY, p.y); maxY = Math.max(maxY, p.y);
    }
    const c0 = Math.floor((minX - finReach + ox) / this.cw);
    const c1 = Math.ceil((maxX + finReach + ox) / this.cw);
    const r0 = Math.floor((minY - finReach + oy) / LINE_PX);
    const r1 = Math.ceil((maxY + finReach + oy) / LINE_PX);

    const tail = sp[sp.length - 1];
    const preTail = sp[sp.length - 2];
    const tailDir = Math.atan2(tail.y - preTail.y, tail.x - preTail.x);
    const finRoot = sp[3];
    const finDir = Math.atan2(sp[4].y - sp[2].y, sp[4].x - sp[2].x);

    for (let r = r0; r <= r1; r++) {
      for (let c = c0; c <= c1; c++) {
        const px = c * this.cw + this.cw / 2 - ox;
        const py = r * LINE_PX + LINE_PX / 2 - oy;

        // ponto mais próximo da espinha: posição ao longo do corpo (s) e lado
        let best = Infinity, bestS = 0, side = 0;
        for (let i = 0; i < sp.length - 1; i++) {
          const a = sp[i], b = sp[i + 1];
          const vx = b.x - a.x, vy = b.y - a.y;
          const len2 = vx * vx + vy * vy || 1;
          const u = clamp(((px - a.x) * vx + (py - a.y) * vy) / len2, 0, 1);
          const qx = a.x + vx * u, qy = a.y + vy * u;
          const d = Math.hypot(px - qx, py - qy);
          if (d < best) {
            best = d;
            bestS = (i + u) / (sp.length - 1);
            side = Math.sign(vx * (py - a.y) - vy * (px - a.x));
          }
        }

        const w = this.width(bestS);
        if (best < w) {
          if (shadow) { this.put("#", c, r, COLORS.shadow); continue; }
          const k = 1 - best / w;
          const ch = BODY_RAMP[Math.min(BODY_RAMP.length - 1, Math.floor(k * BODY_RAMP.length))];
          const lat = (best / w) * side;
          // manchas do kohaku: fixas no corpo, se movem junto com ele
          const patch = Math.sin(bestS * 10.5 + 1.2) + Math.sin(bestS * 4.7 + lat * 1.9 + 0.6) * 0.9;
          const isEye = bestS > 0.05 && bestS < 0.11 && Math.abs(Math.abs(lat) - 0.62) < 0.2;
          if (isEye) this.put("o", c, r, COLORS.eye);
          else this.put(ch, c, r, patch > 1.15 ? COLORS.red : patch > 0.35 ? COLORS.orange : COLORS.white);
          continue;
        }

        // nadadeira caudal: leque que abre depois do último ponto e tremula
        const tx = px - tail.x, ty = py - tail.y;
        const along = tx * Math.cos(tailDir) + ty * Math.sin(tailDir);
        const across = -tx * Math.sin(tailDir) + ty * Math.cos(tailDir);
        if (along > -this.seg * 0.3 && along < this.maxW * 2.1) {
          const u = Math.max(along, 0) / (this.maxW * 2.1);
          const flutter = Math.sin(this.t * 7 - u * 3) * u * this.maxW * 0.6;
          const half = this.maxW * (0.2 + u * 0.95);
          if (Math.abs(across - flutter) < half && !(u > 0.75 && Math.abs(across - flutter) < half * 0.35)) {
            if (shadow) { this.put("~", c, r, COLORS.shadow); continue; }
            this.put(u > 0.55 ? (across > flutter ? "\\" : "/") : "~", c, r, COLORS.fin);
            continue;
          }
        }

        // nadadeiras peitorais: uma de cada lado, inclinadas para trás
        for (const s of [-1, 1]) {
          const ang = finDir + s * 1.05 + Math.sin(this.t * 3 + s) * 0.18;
          const fx = px - (finRoot.x - Math.sin(finDir) * s * this.maxW * 0.6);
          const fy = py - (finRoot.y + Math.cos(finDir) * s * this.maxW * 0.6);
          const fa = fx * Math.cos(ang) + fy * Math.sin(ang);
          const fc = -fx * Math.sin(ang) + fy * Math.cos(ang);
          const len = this.maxW * 1.5;
          if (fa > 0 && fa < len && Math.abs(fc) < this.maxW * 0.42 * (1 - fa / len)) {
            this.put(shadow ? "," : fa / len > 0.5 ? "'" : "-", c, r, shadow ? COLORS.shadow : COLORS.fin);
            break;
          }
        }
      }
    }
  }
}
