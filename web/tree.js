/* The loading scene: a cherry-blossom tree that grows with the video.
 *
 * Dusk palette (violet sky, pink sun, snow-capped mountains, city lights).
 * The tree is generated from a seed, so it keeps the same shape for the
 * whole run and only grows:
 *   0%        a sapling with a couple of buds
 *   ~20-60%   the trunk twists up and the branches spread out
 *   ~45-100%  blossoms open, and petals start drifting down
 *
 *   const scene = new GrowingTree(containerElement, "some seed");
 *   scene.setGrowth(0.42);          // 0..1
 *   scene.setState("done");         // "running" | "done" | "failed"
 */
(function () {
  "use strict";
  const NS = "http://www.w3.org/2000/svg";
  const W = 1600, H = 620;
  const BASE = { x: 900, y: 548 };        // where the trunk meets the hill
  const SUN = { x: 900, y: 300, r: 150 };

  const PAL = {
    sky: ["#1b1438", "#33256a", "#6a3c9c", "#b54a98", "#ee83b4"],
    sun: ["#fff3f8", "#ffc2dc", "#f36fac"],
    far: "#7b56ab", mid: "#553a8d", near: "#35265f", snow: "#f4dcf4",
    hill: "#140e2a", bark: "#170f2b", barkHi: "#3b2856",
    blossom: ["#ff6fae", "#ff8fc4", "#ffb3d4", "#e0479e", "#c2378f", "#ffd1e6"],
    lights: ["#ffe3f2", "#ffc2e6", "#dcc1ff", "#ffd9ae"],
  };

  // --------------------------------------------------------------- utils --
  function mulberry32(seed) {
    return function () {
      seed |= 0; seed = (seed + 0x6d2b79f5) | 0;
      let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  function hashSeed(str) {
    let h = 2166136261;
    for (const c of String(str)) { h ^= c.charCodeAt(0); h = Math.imul(h, 16777619); }
    return h >>> 0;
  }
  function el(tag, attrs, parent) {
    const node = document.createElementNS(NS, tag);
    for (const k in attrs) node.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(node);
    return node;
  }
  const clamp = (v, a = 0, b = 1) => Math.max(a, Math.min(b, v));
  const easeOut = (t) => 1 - Math.pow(1 - t, 3);
  function bezierPoint(s, t) {  // point along a quadratic segment
    const u = 1 - t;
    return { x: u * u * s.x1 + 2 * u * t * s.cx + t * t * s.x2,
             y: u * u * s.y1 + 2 * u * t * s.cy + t * t * s.y2 };
  }

  // -------------------------------------------------------- the tree shape --
  function buildTree(rand) {
    const segs = [];
    const tips = [];
    const r = (a, b) => a + rand() * (b - a);

    function add(x, y, ang, len, w, depth, born, span, curl) {
      const x2 = x + Math.cos(ang) * len, y2 = y + Math.sin(ang) * len;
      const mx = (x + x2) / 2, my = (y + y2) / 2;
      const off = curl * len;                       // bend for a gnarled look
      const cx = mx + Math.cos(ang + Math.PI / 2) * off;
      const cy = my + Math.sin(ang + Math.PI / 2) * off;
      const seg = { x1: x, y1: y, cx, cy, x2, y2, w, depth, born, span };
      segs.push(seg);
      return seg;
    }

    // Twisting trunk: an S-curve of short sections, thick at the base
    let x = BASE.x, y = BASE.y, t = 0;
    const trunkAngles = [-1.5, -1.9, -1.25, -1.72, -1.46];
    const trunkWidths = [40, 34, 28, 23, 19];
    let lastTrunk;
    trunkAngles.forEach((a, i) => {
      lastTrunk = add(x, y, a + r(-0.06, 0.06), 30, trunkWidths[i], 0, t, 0.05, r(-0.22, 0.22));
      x = lastTrunk.x2; y = lastTrunk.y2; t += 0.045;
    });

    const MAX_DEPTH = 5;
    function branch(x, y, ang, len, w, depth, born) {
      const span = depth === 1 ? 0.1 : 0.085;
      const s = add(x, y, ang, len, w, depth, born, span, r(-0.22, 0.22));
      if (depth >= MAX_DEPTH) {
        tips.push({ x: s.x2, y: s.y2, born: born + span, seg: s });
        return;
      }
      const n = depth <= 1 ? 3 : (rand() < 0.3 ? 3 : 2);
      const spread = depth <= 1 ? 0.62 : 0.5;
      for (let i = 0; i < n; i++) {
        let a = ang + (i - (n - 1) / 2) * spread + r(-0.16, 0.16);
        if (depth >= 2) a += Math.cos(a) > 0 ? 0.2 : -0.2;     // spread into an umbrella
        a = clamp(a, -Math.PI - 0.22, 0.22);
        branch(s.x2, s.y2, a, len * r(0.68, 0.8), w * 0.68, depth + 1,
               born + span * r(0.75, 0.95));
      }
    }
    // Three main limbs from the top of the trunk, plus one lower limb
    branch(x, y, -2.55, 92, 17, 1, t);
    branch(x, y, -1.62, 58, 14, 1, t + 0.01);
    branch(x, y, -0.62, 96, 17, 1, t + 0.02);
    const lowStart = segs[2];
    branch(lowStart.x2, lowStart.y2, -0.3, 64, 11, 2, 0.13);

    // Stretch the timeline so the last twig finishes at 80% growth
    const lastEnd = Math.max(...segs.map((s) => s.born + s.span));
    const k = 0.8 / lastEnd;
    segs.forEach((s) => { s.born *= k; s.span *= k; });
    tips.forEach((tp) => { tp.born *= k; });

    // Blossom clusters at every twig tip (and a few along the outer branches)
    const clusters = [];
    const addCluster = (px, py, born, size) => {
      const dots = [];
      const count = Math.round(r(9, 14) * size);
      for (let i = 0; i < count; i++) {
        dots.push({
          x: px + r(-26, 26) * size, y: py + r(-20, 14) * size,
          rad: r(4.5, 10) * (0.75 + size * 0.25),
          color: PAL.blossom[Math.floor(rand() * PAL.blossom.length)],
          opacity: r(0.62, 0.92),
          born: born + r(0, 0.1),
        });
      }
      clusters.push({ x: px, y: py, born, dots, size });
    };
    tips.forEach((tp) => addCluster(tp.x, tp.y, tp.born, 1));
    segs.filter((s) => s.depth >= 3 && rand() < 0.45).forEach((s) => {
      const p = bezierPoint(s, r(0.4, 0.9));
      addCluster(p.x, p.y, s.born + s.span, 0.7);
    });
    // Blossoms open between 45% and 97% growth, scattered across the whole
    // canopy (a cluster's flowers open over a short spell after it starts)
    clusters.forEach((c) => {
      c.born = 0.45 + rand() * 0.44;
      c.dots.forEach((d) => (d.born = c.born + rand() * 0.08));
    });

    return { segs, tips, clusters, trunkTop: lastTrunk };
  }

  // ------------------------------------------------------------ the scene --
  class GrowingTree {
    constructor(container, seed = "studio") {
      this.container = container;
      this.rand = mulberry32(hashSeed(seed));
      this.growth = -1;
      this.state = "running";
      container.classList.add("tree-scene");
      container.innerHTML = "";

      const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "xMidYMax slice",
                              role: "img", "aria-label": "A cherry blossom tree growing as your video is made" });
      this.svg = svg;
      container.appendChild(svg);
      this._defs(svg);
      this._backdrop(svg);

      const geo = buildTree(this.rand);
      this.geo = geo;
      this.treeG = el("g", { class: "tree-grow" }, svg);
      this.treeG.style.transformBox = "view-box";
      this.treeG.style.transformOrigin = `${BASE.x}px ${BASE.y}px`;
      this.swayG = el("g", { class: "tree-sway" }, this.treeG);
      this.swayG.style.transformBox = "view-box";
      this.swayG.style.transformOrigin = `${BASE.x}px ${BASE.y}px`;

      // soft pink glow behind the canopy
      const glowG = el("g", { filter: "url(#tg-blur)", opacity: "0.55" }, this.swayG);
      geo.clusters.forEach((c) => {
        c.glow = el("circle", { cx: c.x, cy: c.y, r: 34 * c.size, fill: "#ff78b4", class: "tg-pop" }, glowG);
      });
      // branches: bark plus a faint highlight on the thicker parts
      const barkG = el("g", { fill: "none", "stroke-linecap": "round" }, this.swayG);
      geo.segs.forEach((s) => {
        const d = `M${s.x1.toFixed(1)} ${s.y1.toFixed(1)} Q${s.cx.toFixed(1)} ${s.cy.toFixed(1)} ${s.x2.toFixed(1)} ${s.y2.toFixed(1)}`;
        s.path = el("path", { d, stroke: PAL.bark, pathLength: 1, class: "tg-branch" }, barkG);
        if (s.w > 9) {
          s.hi = el("path", { d, stroke: PAL.barkHi, pathLength: 1, class: "tg-branch",
                              transform: "translate(-2 0)" }, barkG);
        }
      });
      // blossoms
      const bloomG = el("g", {}, this.swayG);
      geo.clusters.forEach((c) => {
        c.dots.forEach((d) => {
          d.node = el("circle", { cx: d.x.toFixed(1), cy: d.y.toFixed(1), r: d.rad.toFixed(1),
                                  fill: d.color, opacity: d.opacity, class: "tg-pop" }, bloomG);
        });
      });
      // sapling buds (only while it's young)
      this.buds = el("g", { class: "tg-buds" }, this.swayG);
      el("ellipse", { cx: -14, cy: -5, rx: 16, ry: 7, fill: "#ff8fc4", transform: "rotate(-28)" }, this.buds);
      el("ellipse", { cx: 14, cy: -10, rx: 16, ry: 7, fill: "#ffb3d4", transform: "rotate(24)" }, this.buds);
      el("circle", { cx: 0, cy: -18, r: 7.5, fill: "#ff6fae" }, this.buds);

      this._foreground(svg);
      this._petals();
      this.setGrowth(0);
    }

    _defs(svg) {
      const defs = el("defs", {}, svg);
      const sky = el("linearGradient", { id: "tg-sky", x1: 0, y1: 0, x2: 0, y2: 1 }, defs);
      [[0, PAL.sky[0]], [0.3, PAL.sky[1]], [0.55, PAL.sky[2]], [0.75, PAL.sky[3]], [0.9, PAL.sky[4]]]
        .forEach(([o, c]) => el("stop", { offset: o, "stop-color": c }, sky));
      const sun = el("radialGradient", { id: "tg-sun" }, defs);
      [[0, PAL.sun[0]], [0.55, PAL.sun[1]], [1, PAL.sun[2]]]
        .forEach(([o, c]) => el("stop", { offset: o, "stop-color": c }, sun));
      const halo = el("radialGradient", { id: "tg-halo" }, defs);
      [[0, "#ff9ccb", 0.55], [0.5, "#f36fac", 0.22], [1, "#f36fac", 0]]
        .forEach(([o, c, a]) => el("stop", { offset: o, "stop-color": c, "stop-opacity": a }, halo));
      const mist = el("linearGradient", { id: "tg-mist", x1: 0, y1: 0, x2: 0, y2: 1 }, defs);
      [[0, "#f59ac2", 0], [0.5, "#f59ac2", 0.35], [1, "#f59ac2", 0]]
        .forEach(([o, c, a]) => el("stop", { offset: o, "stop-color": c, "stop-opacity": a }, mist));
      const blur = el("filter", { id: "tg-blur", x: "-50%", y: "-50%", width: "200%", height: "200%" }, defs);
      el("feGaussianBlur", { stdDeviation: 14 }, blur);
    }

    _ridge(yBase, amp, rough, color, parent, peak) {
      // smooth random skyline, optionally with one tall snow-capped peak
      const phases = [0, 1, 2, 3].map(() => this.rand() * Math.PI * 2);
      const pts = [];
      for (let x = -20; x <= W + 20; x += 16) {
        let y = yBase + amp * (0.5 * Math.sin(x / 210 + phases[0]) + 0.3 * Math.sin(x / 97 + phases[1]) +
                               rough * Math.sin(x / 37 + phases[2]));
        if (peak) {
          const d = Math.abs(x - peak.x) / peak.half;
          if (d < 1) y = Math.min(y, peak.top + (yBase - peak.top) * Math.pow(d, 1.35));
        }
        pts.push(`${x},${y.toFixed(1)}`);
      }
      el("path", { d: `M${pts.join(" L")} L${W + 20},${H} L-20,${H} Z`, fill: color }, parent);
      if (peak) {  // snow cap
        const capH = (yBase - peak.top) * 0.2;
        const capHalf = peak.half * Math.pow(0.2, 1 / 1.35);
        el("path", { d: `M${peak.x - capHalf},${peak.top + capH} L${peak.x},${peak.top} L${peak.x + capHalf},${peak.top + capH}
                         L${peak.x + capHalf * 0.55},${peak.top + capH * 0.8} L${peak.x + capHalf * 0.15},${peak.top + capH * 1.05}
                         L${peak.x - capHalf * 0.3},${peak.top + capH * 0.78} L${peak.x - capHalf * 0.7},${peak.top + capH * 1.02} Z`,
                     fill: PAL.snow, opacity: 0.9 }, parent);
      }
    }

    _backdrop(svg) {
      el("rect", { width: W, height: H, fill: "url(#tg-sky)" }, svg);
      const stars = el("g", {}, svg);
      for (let i = 0; i < 60; i++) {
        el("circle", { cx: this.rand() * W, cy: this.rand() * H * 0.35, r: 0.6 + this.rand() * 1.2,
                       fill: "#fff", opacity: 0.35 + this.rand() * 0.5, class: "tg-twinkle",
                       style: `animation-delay:${(this.rand() * 4).toFixed(2)}s` }, stars);
      }
      el("circle", { cx: SUN.x, cy: SUN.y, r: SUN.r * 2.4, fill: "url(#tg-halo)", class: "tg-halo" }, svg);
      el("circle", { cx: SUN.x, cy: SUN.y, r: SUN.r, fill: "url(#tg-sun)", opacity: 0.95 }, svg);

      const mtn = el("g", {}, svg);
      this._ridge(420, 60, 0.12, PAL.far, mtn, { x: 330, top: 205, half: 330 });
      this._ridge(455, 38, 0.2, PAL.mid, mtn);
      el("rect", { x: 0, y: 420, width: W, height: 90, fill: "url(#tg-mist)" }, svg);
      this._ridge(488, 22, 0.25, PAL.near, mtn);

      // city lights down in the valley
      const lights = el("g", {}, svg);
      for (let i = 0; i < 220; i++) {
        const x = this.rand() * W;
        const y = 492 + Math.pow(this.rand(), 0.7) * 70;
        el("circle", { cx: x.toFixed(1), cy: y.toFixed(1), r: (0.7 + this.rand() * 1.6).toFixed(2),
                       fill: PAL.lights[Math.floor(this.rand() * PAL.lights.length)],
                       opacity: (0.45 + this.rand() * 0.55).toFixed(2),
                       class: this.rand() < 0.45 ? "tg-twinkle" : "",
                       style: `animation-delay:${(this.rand() * 5).toFixed(2)}s` }, lights);
      }
    }

    _foreground(svg) {
      // the hill the tree stands on, drawn over the roots
      const hill = el("g", {}, svg);
      el("path", { d: `M520,${H} C640,560 760,${BASE.y - 6} ${BASE.x},${BASE.y - 8}
                       C1040,${BASE.y - 6} 1160,560 1290,${H} Z`, fill: PAL.hill }, hill);
      el("rect", { x: 0, y: 598, width: W, height: 30, fill: PAL.hill }, hill);
      // rocks and grass tufts
      [[760, 586, 18], [1030, 574, 14], [1120, 590, 22], [680, 600, 16]].forEach(([x, y, s]) =>
        el("ellipse", { cx: x, cy: y, rx: s, ry: s * 0.55, fill: "#221740" }, hill));
      for (let i = 0; i < 40; i++) {
        const gx = 600 + this.rand() * 620, gy = 560 + this.rand() * 50;
        el("path", { d: `M${gx},${gy} q2,-9 5,-12 M${gx + 3},${gy} q1,-7 -2,-10`, stroke: "#2a1d4c",
                     "stroke-width": 1.6, fill: "none" }, hill);
      }
      // a few fallen petals on the ground (they appear with the bloom)
      this.groundPetals = el("g", { class: "tg-ground" }, hill);
      for (let i = 0; i < 26; i++) {
        el("ellipse", { cx: 640 + this.rand() * 560, cy: 566 + this.rand() * 44, rx: 3, ry: 1.6,
                        fill: PAL.blossom[i % PAL.blossom.length], opacity: 0.8 }, this.groundPetals);
      }
    }

    _petals() {
      this.petalLayer = document.createElement("div");
      this.petalLayer.className = "tg-petals";
      this.container.appendChild(this.petalLayer);
      this.petals = [];
      for (let i = 0; i < 40; i++) {
        const p = document.createElement("i");
        p.style.left = `${38 + this.rand() * 40}%`;
        p.style.top = `${22 + this.rand() * 26}%`;
        p.style.animationDuration = `${7 + this.rand() * 7}s`;
        p.style.animationDelay = `${-this.rand() * 14}s`;
        p.style.setProperty("--drift", `${-60 - this.rand() * 140}px`);
        p.style.background = PAL.blossom[i % PAL.blossom.length];
        this.petalLayer.appendChild(p);
        this.petals.push(p);
      }
    }

    /** g: 0 (sapling) .. 1 (full bloom) */
    setGrowth(g) {
      g = clamp(g);
      if (Math.abs(g - this.growth) < 0.0005) return;
      this.growth = g;
      const t = 0.1 + g * 0.9;                  // 0% is already a little sapling
      const scale = 0.42 + 0.52 * easeOut(g);   // the whole tree gets bigger
      const thick = 0.5 + 0.5 * g;              // and the wood thickens
      this.treeG.style.transform = `scale(${scale.toFixed(4)})`;

      let growingTip = null;
      for (const s of this.geo.segs) {
        const f = clamp((t - s.born) / s.span);
        const vis = f > 0.001;
        for (const node of [s.path, s.hi]) {
          if (!node) continue;
          node.style.strokeDashoffset = (1 - f).toFixed(4);
          node.style.opacity = vis ? (node === s.hi ? 0.55 : 1) : 0;
        }
        s.path.style.strokeWidth = (s.w * thick).toFixed(2);
        if (s.hi) s.hi.style.strokeWidth = (s.w * thick * 0.28).toFixed(2);
        if (s.depth === 0 && vis) growingTip = bezierPoint(s, f);
      }
      for (const c of this.geo.clusters) {
        const open = clamp((t - c.born) / 0.06);
        c.glow.style.transform = `scale(${open.toFixed(3)})`;
        for (const d of c.dots) {
          const o = clamp((t - d.born) / 0.05);
          d.node.style.transform = `scale(${o.toFixed(3)})`;
        }
      }
      // buds sit on the growing tip of the sapling, then fade as branches appear
      const tip = growingTip || { x: BASE.x, y: BASE.y };
      this.buds.setAttribute("transform", `translate(${tip.x.toFixed(1)} ${tip.y.toFixed(1)})`);
      this.buds.style.opacity = clamp(1 - (g - 0.1) / 0.1).toFixed(3);

      // petals drift once the tree is in bloom
      const showing = g < 0.6 ? 0 : Math.round(((g - 0.6) / 0.4) * 22);
      this._showPetals(this.state === "done" ? this.petals.length : showing);
      this.groundPetals.style.opacity = clamp((g - 0.75) / 0.25).toFixed(3);
    }

    _showPetals(n) {
      this.petals.forEach((p, i) => p.classList.toggle("on", i < n));
    }

    /** Hold the scene still (and dim it a little) while paused. */
    setPaused(paused) {
      this.container.classList.toggle("tg-paused", !!paused);
    }

    /** "running" | "done" | "failed" */
    setState(state) {
      this.state = state;
      this.container.classList.toggle("tg-done", state === "done");
      this.container.classList.toggle("tg-failed", state === "failed");
      if (state === "done") this.setGrowth(1);
      this._showPetals(state === "done" ? this.petals.length :
        (state === "failed" ? 0 : Math.round(clamp((this.growth - 0.6) / 0.4) * 22)));
    }
  }

  window.GrowingTree = GrowingTree;
})();
