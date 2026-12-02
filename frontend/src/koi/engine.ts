/**
 * Lago ASCII: dois kois nadando no fundo da tela, rasterizados numa grade de
 * caracteres monoespaçados. Cada corpo é uma corrente de pontos (cada ponto segue
 * o anterior a uma distância fixa); a ondulação da cabeça se propaga pelo corpo.
 *
 * Coreografia: depois de 20 s nadando livres, os dois se encontram no centro e
 * giram um atrás do outro por 5 s (cabeça perseguindo cauda, como um yin-yang)
 * e voltam a nadar. No encontro e na soltura os dois seguem a MESMA espiral,
 * espelhada em relação a um centro comum: ficam sempre a 180° um do outro, então
 * nunca se atravessam.
 */

type Vec = { x: number; y: number };
type Ripple = { x: number; y: number; born: number };
type Palette = { base: string; patch: string; patch2: string; fin: string; eye: string };
type Phase = "swim" | "approach" | "gather" | "dance" | "release";

const BODY_RAMP = ".:-=+*#%@";
const COLORS = {
  water: "#081416",
  waterInk: "rgba(64, 120, 124, 0.32)",
  waterInkBright: "rgba(96, 160, 160, 0.42)",
  ripple: "rgba(150, 200, 196, ",
  shadow: "rgba(0, 0, 0, 0.45)",
  pad: "rgba(134, 169, 127, 0.55)",
  padDark: "rgba(92, 128, 88, 0.5)",
};

// kohaku: branco com manchas laranja e vermelhas
const KOHAKU: Palette = {
  base: "#EDE4D3",
  patch: "#E2782F",
  patch2: "#C8502A",
  fin: "rgba(237, 228, 211, 0.55)",
  eye: "#081416",
};

// koi azul: o complemento frio do kohaku (azul-cobalto, marinho e reflexos gelo)
const AI: Palette = {
  base: "#3D82D6",
  patch: "#1E4A8F",
  patch2: "#A9D2F5",
  fin: "rgba(140, 190, 240, 0.5)",
  eye: "#E8F1FA",
};

const SEGMENTS = 14;
const FONT_PX = 13;
const LINE_PX = 16;

const SWIM_SECONDS = 12; // nado totalmente livre
// aproximação com duração FIXA: esperar um alinhamento os deixaria circulando livres,
// e a corrente do corpo puxaria as caudas para o centro
const APPROACH_SECONDS = 6;
const APPROACH_EXTRA_SECONDS = 6; // tolerância se ainda estiverem perto um do outro
const JOIN_SECONDS = 4; // espiral espelhada lenta, começando na velocidade de nado
const DANCE_SECONDS = 5;
const RELEASE_SECONDS = 2.5;
const DANCE_PACE = 1.7; // na dança, a cabeça anda 1,7x a velocidade de nado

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

class Fish {
  spine: Vec[] = [];
  heading = 0;
  speed = 52;

  constructor(
    public palette: Palette,
    public seed: number, // muda a trajetória livre e o desenho das manchas
  ) {}

  get head() {
    return this.spine[0];
  }

  place(x: number, y: number, heading: number, seg: number) {
    this.heading = heading;
    this.spine = Array.from({ length: SEGMENTS }, (_, i) => ({
      x: x - Math.cos(heading) * seg * i,
      y: y - Math.sin(heading) * seg * i,
    }));
  }

  // a corrente: cada ponto segue o anterior a uma distância fixa
  follow(seg: number) {
    for (let i = 1; i < this.spine.length; i++) {
      const prev = this.spine[i - 1];
      const cur = this.spine[i];
      const dx = cur.x - prev.x;
      const dy = cur.y - prev.y;
      const d = Math.hypot(dx, dy) || 1;
      cur.x = prev.x + (dx / d) * seg;
      cur.y = prev.y + (dy / d) * seg;
    }
  }
}

export class KoiPond {
  private ctx: CanvasRenderingContext2D;
  private w = 0;
  private h = 0;
  private cw = 8;
  private cols = 0;
  private rows = 0;
  private maxW = 26;
  private seg = 18;
  private fish = [new Fish(KOHAKU, 0), new Fish(AI, 2.7)];
  private ripples: Ripple[] = [];
  private lastRipple = 0;
  private pads: { x: number; y: number; r: number; notch: number }[] = [];
  private raf = 0;
  private last = 0;
  private t = 0;
  private running = false;

  private phase: Phase = "swim";
  private phaseT = 0;
  // espiral compartilhada: centro, raio e ângulo do kohaku; o koi azul fica sempre a +180°
  private spiral = { c0: { x: 0, y: 0 }, r0: 0, theta: 0, omega0: 0, dir: 1 };
  // aproximação: lugar do kohaku no círculo (o do koi azul é o oposto)
  private approachPhi = 0;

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
    if (this.fish[0].spine.length === 0) {
      this.fish[0].place(this.w * 0.3, this.h * 0.55, -0.35, this.seg);
      this.fish[1].place(this.w * 0.72, this.h * 0.32, Math.PI - 0.4, this.seg);
    }
    this.pads = [
      { x: this.w * 0.88, y: this.h * 0.18, r: 46, notch: 2.4 },
      { x: this.w * 0.93, y: this.h * 0.3, r: 28, notch: 4.1 },
      { x: this.w * 0.08, y: this.h * 0.86, r: 38, notch: 0.9 },
    ];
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
      // ~30 fps: suficiente para os peixes e leve para o navegador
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

  // ---------- movimento ----------

  /** Raio do anel: cada peixe cobre ~40% da volta; entre a cabeça de um e a cauda do outro sobra folga. */
  private get orbitR() {
    const fishLen = this.seg * (SEGMENTS - 1);
    return Math.min((fishLen / Math.PI) * 1.25, Math.min(this.w, this.h) * 0.32);
  }

  private get center(): Vec {
    return { x: this.w / 2, y: this.h / 2 };
  }

  private setPhase(phase: Phase) {
    this.phase = phase;
    this.phaseT = 0;
    if (phase === "approach") {
      // sentido do giro decidido já na aproximação: os dois chegam vindo nessa direção
      const [a, b] = this.fish;
      const theta = Math.atan2(a.head.y - this.center.y, a.head.x - this.center.x);
      const fit = (d: number) =>
        Math.cos(angleDiff(a.heading, theta + (d * Math.PI) / 2)) +
        Math.cos(angleDiff(b.heading, theta + Math.PI + (d * Math.PI) / 2));
      this.spiral.dir = fit(1) >= fit(-1) ? 1 : -1;
      // dois lugares opostos escolhidos para que cada peixe ande no máximo 90° até o
      // seu, pelo próprio lado: os caminhos ficam em metades separadas e nunca se cruzam
      const a1 = Math.atan2(b.head.y - this.center.y, b.head.x - this.center.x) - Math.PI;
      this.approachPhi = Math.atan2(Math.sin(theta) + Math.sin(a1), Math.cos(theta) + Math.cos(a1));
    }
    if (phase === "gather") {
      // o centro da dança começa no ponto médio entre as cabeças: os dois já estão
      // em lados opostos dele, e a espiral espelhada mantém isso até o fim
      const [a, b] = this.fish;
      const c0 = { x: (a.head.x + b.head.x) / 2, y: (a.head.y + b.head.y) / 2 };
      // as cabeças começam exatamente sobre a espiral (raio = metade da distância
      // entre elas): sem salto na entrada, nem quando estão mais perto que o anel
      const r0 = Math.max(Math.hypot(a.head.x - c0.x, a.head.y - c0.y), this.maxW);
      const theta = Math.atan2(a.head.y - c0.y, a.head.x - c0.x);
      this.spiral = { c0, r0, theta, omega0: a.speed / r0, dir: this.spiral.dir };
    }
    if (phase === "swim") {
      // ao soltar, cada um segue na direção em que já estava indo
      for (const f of this.fish) {
        const [p, q] = f.spine;
        f.heading = Math.atan2(p.y - q.y, p.x - q.x);
      }
    }
  }

  private step(dt: number) {
    this.t += dt;
    this.phaseT += dt;

    if (this.phase === "swim" && this.phaseT >= SWIM_SECONDS) this.setPhase("approach");
    else if (this.phase === "approach" && this.phaseT >= APPROACH_SECONDS) {
      // o encontro só começa com as cabeças afastadas ao menos o tamanho do anel
      // (começar perto obriga a espiral a abrir com os corpos ainda livres)
      const [a, b] = this.fish;
      const apart = Math.hypot(a.head.x - b.head.x, a.head.y - b.head.y) / 2 >= this.orbitR * 0.9;
      if (apart || this.phaseT >= APPROACH_SECONDS + APPROACH_EXTRA_SECONDS) this.setPhase("gather");
    }
    else if (this.phase === "gather" && this.phaseT >= JOIN_SECONDS) this.setPhase("dance");
    else if (this.phase === "dance" && this.phaseT >= DANCE_SECONDS) this.setPhase("release");
    else if (this.phase === "release" && this.phaseT >= RELEASE_SECONDS) this.setPhase("swim");

    if (this.phase === "swim" || this.phase === "approach") {
      this.fish.forEach((f, i) => this.swim(f, i, dt));
      this.separate();
      for (const f of this.fish) f.follow(this.seg);
      this.repelBodies(); // o corpo curva para não encostar no outro (vale cauda e meio)
    } else {
      this.spiralStep(dt);
    }

    if (this.t - this.lastRipple > 0.9) {
      this.lastRipple = this.t;
      for (const f of this.fish) this.ripples.push({ x: f.head.x, y: f.head.y, born: this.t });
    }
    this.ripples = this.ripples.filter((r) => this.t - r.born < 3.2);
  }

  /**
   * Encontro, dança e soltura: os dois na mesma espiral, a 180° um do outro.
   * Encontro: o centro desliza até o meio da tela e o raio fecha até o anel.
   * Soltura: o raio abre e o giro desacelera até a velocidade de nado.
   */
  private spiralStep(dt: number) {
    const sp = this.spiral;
    const ease = (x: number) => x * x * (3 - 2 * x);
    const R = this.orbitR;
    const wait = this.fish[0].speed / R;
    const dance = (this.fish[0].speed * DANCE_PACE) / R;
    let c: Vec, r: number, omega: number;
    if (this.phase === "gather") {
      const k = ease(clamp(this.phaseT / JOIN_SECONDS, 0, 1));
      c = { x: sp.c0.x + (this.center.x - sp.c0.x) * k, y: sp.c0.y + (this.center.y - sp.c0.y) * k };
      // se começaram mais perto que o anel, o raio abre até ele ANTES de o corpo se
      // assentar na curva (num círculo menor, cada corpo daria mais de meia volta)
      const kr = sp.r0 < R ? ease(clamp(this.phaseT / (JOIN_SECONDS * 0.4), 0, 1)) : k;
      r = sp.r0 + (R - sp.r0) * kr;
      // a velocidade é definida na borda (linear): vai da de nado a 1,7x sem picos,
      // mesmo quando o raio começa pequeno
      const pace = this.fish[0].speed * (1 + (DANCE_PACE - 1) * k);
      omega = pace / r;
    } else if (this.phase === "dance") {
      c = this.center;
      r = R;
      omega = dance;
    } else {
      const k = ease(clamp(this.phaseT / RELEASE_SECONDS, 0, 1));
      c = this.center;
      r = R + this.maxW * 4 * k;
      omega = dance + (wait - dance) * k;
    }
    sp.theta += sp.dir * omega * dt;
    // O CORPO INTEIRO fica sobre a curva: cada ponto a uma distância fixa atrás da
    // cabeça, no mesmo círculo. Uma corrente "puxada" num círculo menor que o peixe
    // seria arrastada para o centro (tratriz) e as caudas se cruzariam.
    // Transição do encontro em duas etapas:
    //  - até 1,5 s: só a cabeça é guiada para a espiral; o corpo a segue como
    //    corrente (como no nado). Um corpo que segue a própria cabeça não atravessa nada.
    //  - 1,5 s a 2,5 s: o corpo, já perto da curva, se assenta nela.
    const t = this.phaseT;
    const chain = this.phase === "gather" && t < JOIN_SECONDS * 0.4;
    this.fish.forEach((f, i) => {
      const a = sp.theta + i * Math.PI;
      if (this.phase === "gather" && t < JOIN_SECONDS * 0.4) {
        const k = 1 - Math.exp(-dt * 5);
        f.head.x += (c.x + Math.cos(a) * r - f.head.x) * k;
        f.head.y += (c.y + Math.sin(a) * r - f.head.y) * k;
        return; // o corpo segue depois da separação, abaixo
      }
      // assentamento contínuo: a "força" cresce até o fim do encontro, sem degrau
      const ramp = clamp((t - JOIN_SECONDS * 0.4) / (JOIN_SECONDS * 0.6), 0, 1);
      const settle = this.phase === "gather" ? 1 - Math.exp(-dt * (4 + 36 * ramp * ramp)) : 1;
      f.spine.forEach((p, n) => {
        const an = a - (sp.dir * n * this.seg) / r;
        p.x += (c.x + Math.cos(an) * r - p.x) * settle;
        p.y += (c.y + Math.sin(an) * r - p.y) * settle;
      });
    });
    if (chain) {
      // enquanto o corpo ainda segue a cabeça, vale a mesma separação física do nado
      this.separate();
      for (const f of this.fish) f.follow(this.seg);
      this.repelBodies();
    } else if (this.phase === "gather") {
      // durante o assentamento os pontos migram até a curva; se um passar rente ao
      // outro, os dois são afastados (as posições finais nunca se tocam, então isso
      // só age na passagem)
      this.repelBodies();
    }
  }

  /** Nado livre: vagueia, volta das bordas e desvia do outro peixe. */
  private swim(f: Fish, i: number, dt: number) {
    const head = f.head;
    const speed = f.speed;
    // vagueia devagar; perto da borda, volta para dentro do lago
    const wander =
      Math.sin(this.t * 0.31 + f.seed) * 0.35 + Math.sin(this.t * 0.77 + 1.3 + f.seed * 1.7) * 0.25;
    const margin = Math.min(this.w, this.h) * 0.14;
    const outX = head.x < margin ? margin - head.x : head.x > this.w - margin ? head.x - (this.w - margin) : 0;
    const outY = head.y < margin ? margin - head.y : head.y > this.h - margin ? head.y - (this.h - margin) : 0;
    const outside = clamp((outX + outY) / margin, 0, 1.5);
    const toCenter = Math.atan2(this.h / 2 - head.y, this.w / 2 - head.x);
    let turn = angleDiff(f.heading, toCenter) * outside * 1.6;
    let pace = speed;
    if (this.phase === "approach") {
      // aproximação gradual: uma inclinação que cresce devagar e se mistura ao vagar
      const w = clamp(this.phaseT / APPROACH_SECONDS, 0, 1) ** 2 * 0.85;
      const aim = this.approachAim(f, i);
      turn += wander * 0.6 * (1 - w) + angleDiff(f.heading, Math.atan2(aim.y - head.y, aim.x - head.x)) * 1.6 * w;
      // quem está mais longe do seu lado apressa um pouco
      pace *= 1 + 0.2 * w * clamp(Math.abs(this.approachErr(f, i)), 0, 1);
    } else {
      turn += wander * 0.6;
    }
    turn += this.avoid(f, i);
    f.heading += turn * dt;
    // a cabeça oscila; a corrente transforma isso em nado
    const swim = f.heading + Math.sin(this.t * 5.2 + f.seed) * 0.22;
    head.x += Math.cos(swim) * pace * dt;
    head.y += Math.sin(swim) * pace * dt;
  }

  /** Quanto falta (em ângulo) para o peixe chegar ao seu lugar no círculo. */
  private approachErr(f: Fish, i: number): number {
    const ang = Math.atan2(f.head.y - this.center.y, f.head.x - this.center.x);
    return angleDiff(ang, this.approachPhi + i * Math.PI);
  }

  /**
   * Para onde cada peixe se inclina na aproximação: um ponto do círculo entre onde
   * ele está e o seu lugar, um pouco à frente no sentido do giro (chega já circulando).
   */
  private approachAim(f: Fish, i: number): Vec {
    const c = this.center;
    const ang = Math.atan2(f.head.y - c.y, f.head.x - c.x);
    // mira um ponto um pouco FORA do anel, no próprio lado: chega sem ficar circulando
    // (circular livre num raio menor que o peixe puxaria a cauda para o centro)
    const a = ang + clamp(this.approachErr(f, i), -0.6, 0.6) + this.spiral.dir * 0.25;
    const r = this.orbitR * 1.35;
    return { x: c.x + Math.cos(a) * r, y: c.y + Math.sin(a) * r };
  }

  /** Afasta, ponto a ponto, partes dos dois corpos que estejam perto demais. */
  private repelBodies() {
    const [a, b] = this.fish;
    const minGap = this.maxW * 1.3;
    for (const p of a.spine) {
      for (const q of b.spine) {
        const dx = p.x - q.x;
        const dy = p.y - q.y;
        const d = Math.hypot(dx, dy);
        if (d < minGap && d > 0.001) {
          const push = ((minGap - d) / d) * 0.25;
          p.x += dx * push;
          p.y += dy * push;
          q.x -= dx * push;
          q.y -= dy * push;
        }
      }
    }
  }

  /**
   * Separação física no nado livre: se a cabeça de um fica perto demais do corpo
   * do outro, ela é afastada diretamente (o corpo vem junto, porque segue a cabeça).
   * Complementa o desvio por virada, que sozinho não vence quando os dois nadam
   * lado a lado empurrados para o mesmo lado pela borda.
   */
  private separate() {
    const minGap = this.maxW * 1.5;
    this.fish.forEach((f, i) => {
      const other = this.fish[1 - i];
      let best = Infinity, px = 0, py = 0;
      for (const p of other.spine) {
        const d = Math.hypot(f.head.x - p.x, f.head.y - p.y);
        if (d < best) { best = d; px = p.x; py = p.y; }
      }
      if (best < minGap && best > 0.001) {
        const push = (minGap - best) * 0.35;
        f.head.x += ((f.head.x - px) / best) * push;
        f.head.y += ((f.head.y - py) / best) * push;
      }
    });
  }

  /**
   * Desvio: se a cabeça chega perto de qualquer parte do corpo do outro peixe,
   * vira para longe. A força cresce quanto mais perto, e prevalece sobre o vagar.
   */
  private avoid(f: Fish, i: number): number {
    const other = this.fish[1 - i];
    const radius = this.maxW * 3.2;
    let ax = 0, ay = 0, weight = 0;
    for (let k = 0; k < other.spine.length; k += 2) {
      const p = other.spine[k];
      const dx = f.head.x - p.x;
      const dy = f.head.y - p.y;
      const d = Math.hypot(dx, dy);
      if (d < radius && d > 0.001) {
        const w = (1 - d / radius) ** 2;
        ax += (dx / d) * w;
        ay += (dy / d) * w;
        weight += w;
      }
    }
    if (weight === 0) return 0;
    const away = Math.atan2(ay, ax);
    return clamp(angleDiff(f.heading, away) * 5 * Math.min(weight, 1.5), -3.6, 3.6);
  }

  // ---------- desenho ----------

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
    for (const f of this.fish) this.drawFish(f, true);
    for (const f of this.fish) this.drawFish(f, false);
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

  private drawFish(f: Fish, shadow: boolean) {
    const sp = f.spine;
    const pal = f.palette;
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
          // manchas: fixas no corpo, se movem junto com ele; a semente muda o desenho
          const patch =
            Math.sin(bestS * 10.5 + 1.2 + f.seed) + Math.sin(bestS * 4.7 + lat * 1.9 + 0.6 + f.seed * 0.7) * 0.9;
          const isEye = bestS > 0.05 && bestS < 0.11 && Math.abs(Math.abs(lat) - 0.62) < 0.2;
          if (isEye) this.put("o", c, r, pal.eye);
          else this.put(ch, c, r, patch > 1.15 ? pal.patch2 : patch > 0.35 ? pal.patch : pal.base);
          continue;
        }

        // nadadeira caudal: leque que abre depois do último ponto e tremula
        const tx = px - tail.x, ty = py - tail.y;
        const along = tx * Math.cos(tailDir) + ty * Math.sin(tailDir);
        const across = -tx * Math.sin(tailDir) + ty * Math.cos(tailDir);
        if (along > -this.seg * 0.3 && along < this.maxW * 2.1) {
          const u = Math.max(along, 0) / (this.maxW * 2.1);
          const flutter = Math.sin(this.t * 7 + f.seed - u * 3) * u * this.maxW * 0.6;
          const half = this.maxW * (0.2 + u * 0.95);
          if (Math.abs(across - flutter) < half && !(u > 0.75 && Math.abs(across - flutter) < half * 0.35)) {
            if (shadow) { this.put("~", c, r, COLORS.shadow); continue; }
            this.put(u > 0.55 ? (across > flutter ? "\\" : "/") : "~", c, r, pal.fin);
            continue;
          }
        }

        // nadadeiras peitorais: uma de cada lado, inclinadas para trás
        for (const s of [-1, 1]) {
          const ang = finDir + s * 1.05 + Math.sin(this.t * 3 + s + f.seed) * 0.18;
          const fx = px - (finRoot.x - Math.sin(finDir) * s * this.maxW * 0.6);
          const fy = py - (finRoot.y + Math.cos(finDir) * s * this.maxW * 0.6);
          const fa = fx * Math.cos(ang) + fy * Math.sin(ang);
          const fc = -fx * Math.sin(ang) + fy * Math.cos(ang);
          const len = this.maxW * 1.5;
          if (fa > 0 && fa < len && Math.abs(fc) < this.maxW * 0.42 * (1 - fa / len)) {
            this.put(shadow ? "," : fa / len > 0.5 ? "'" : "-", c, r, shadow ? COLORS.shadow : pal.fin);
            break;
          }
        }
      }
    }
  }
}
