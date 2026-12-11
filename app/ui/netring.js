/* The network around the core: a route globe.

   A dotted globe a little larger than the orb, every country the app can
   reach a node on it, and the connection drawn as what it is - an arc from
   where you are to where your traffic comes out.

   Two canvases, so it has depth: #netRing sits behind the orb and
   #netRingFront above it. Anything on the far side of the globe is drawn
   behind, where the orb hides it; the route, its packets and the near half
   of the orbit cross in front. Only those few hairlines ever cross the
   orb's face - the dots and the other nodes stay behind it, so the body is
   never peppered.

     off   the globe turns slowly. Now and then a faint arc flickers between
           two nodes: other traffic, somewhere, the network being a network.
     busy  the globe turns to face the chosen exit. The route draws itself
           over and over while probe arcs fan out from you to other servers -
           looking for a way out.
     on    a handshake ring goes out once. Then the route holds, and packets
           run down it from the exit and, fewer, back up; how many is the
           real rate from window.onTraffic. The exit pulses.
     fail  the route breaks in the middle and the halves draw apart, red.

   Colour is the state's and nothing else, no blur, no shadows: a hairline,
   a dot, and the motion each one has a reason for. */

(function () {
  'use strict';

  const back = document.getElementById('netRing');
  const front = document.getElementById('netRingFront');
  const hero = document.getElementById('hero');
  if (!back || !front || !hero || !back.getContext) return;
  const bx = back.getContext('2d');
  const fx = front.getContext('2d');
  const still = matchMedia('(prefers-reduced-motion: reduce)');
  const TAU = Math.PI * 2;
  const D = Math.PI / 180;

  /* Roughly where each country is, in degrees: where its servers are where
     that differs much from the middle (Canada's south, Moscow). At this size
     a few degrees out is invisible. */
  const PLACES = {
    ad: [42.5, 1.5], ae: [24, 54], af: [33, 66], al: [41, 20], am: [40.1, 45],
    aq: [-75, 0], ar: [-34, -64], at: [47.5, 14.5], au: [-31, 146], az: [40.4, 47.7],
    ba: [44, 17.8], bd: [23.7, 90.3], be: [50.6, 4.6], bg: [42.7, 25.4], bh: [26, 50.5],
    bn: [4.5, 114.7], bo: [-16.5, -64.5], br: [-15, -48], bs: [24.5, -77.5], bt: [27.4, 90.4],
    by: [53.7, 28], bz: [17.2, -88.7], ca: [47, -79], ch: [46.8, 8.2], cl: [-33.5, -70.7],
    cn: [35, 110], co: [4.6, -74], cr: [9.9, -84], cy: [35, 33], cz: [49.8, 15.5],
    de: [51, 10], dk: [56, 10], do: [18.8, -70.2], dz: [33, 3], ec: [-1.8, -78],
    ee: [58.6, 25], eg: [28, 31], es: [40.4, -3.7], fi: [62, 26], fr: [46.6, 2.4],
    gb: [53, -1.5], ge: [42.3, 43.4], gl: [70, -42], gr: [39, 22], gt: [15.7, -90.2],
    hk: [22.3, 114.2], hn: [15, -86.5], hr: [45.1, 15.2], hu: [47.2, 19.5], id: [-4, 113],
    ie: [53.4, -8], il: [31.5, 34.9], in: [21, 78], iq: [33, 44], ir: [33, 53],
    is: [64.5, -19], it: [42.8, 12.5], jm: [18.1, -77.3], jo: [31, 36.5], jp: [36, 138],
    ke: [0, 38], kg: [41.2, 74.8], kh: [12.6, 105], kr: [36.5, 127.8], kz: [48, 67],
    la: [19.9, 102.5], lk: [7.9, 80.8], lt: [55.2, 23.9], lu: [49.8, 6.1], lv: [56.9, 24.6],
    ma: [31.8, -7.1], md: [47.4, 28.4], me: [42.7, 19.4], mk: [41.6, 21.7], mm: [21.9, 95.9],
    mn: [46.9, 103.8], mo: [22.2, 113.5], mt: [35.9, 14.4], mx: [21, -100], my: [3.5, 102],
    ng: [9.1, 8.7], nl: [52.1, 5.3], no: [60.5, 8.5], np: [28.4, 84.1], nz: [-40, 175],
    pa: [8.5, -80.8], pe: [-10, -76], ph: [13, 122], pk: [30.4, 69.3], pl: [52, 19.1],
    pr: [18.2, -66.5], pt: [39.4, -8.2], py: [-23.4, -58.4], qa: [25.3, 51.2], ro: [45.9, 25],
    rs: [44, 21], ru: [56, 40], sa: [24, 45], se: [60.1, 16], sg: [1.35, 103.8],
    si: [46.1, 14.9], sk: [48.7, 19.7], sv: [13.8, -88.9], th: [15.9, 100.9], tn: [34, 9.5],
    tr: [39, 33], tw: [23.7, 121], ua: [49, 31], uk: [53, -1.5], us: [38, -97],
    uy: [-32.5, -55.8], uz: [41.4, 64.6], ve: [7, -66], vn: [16, 107], za: [-29, 25],
  };

  const unit = (lat, lon) => {
    const c = Math.cos(lat * D);
    return [c * Math.sin(lon * D), Math.sin(lat * D), c * Math.cos(lon * D)];
  };
  const NODES = Object.keys(PLACES).filter((k) => k !== 'uk')
    .map((k) => ({ code: k, v: unit(PLACES[k][0], PLACES[k][1]), known: false }));
  const place = (code) => {
    const p = PLACES[String(code || '').toLowerCase()];
    return p ? unit(p[0], p[1]) : null;
  };

  /* The shell: a Fibonacci sphere, even everywhere, no poles bunching up. */
  const DOTS = [];
  {
    const N = 980, g = Math.PI * (3 - Math.sqrt(5));
    for (let i = 0; i < N; i++) {
      const y = 1 - (i + 0.5) * 2 / N, r = Math.sqrt(1 - y * y), a = i * g;
      DOTS.push([Math.cos(a) * r, y, Math.sin(a) * r]);
    }
  }

  /* Sizes as fractions of the stage's width: the orb's body comes to about
     0.36 of it, its lumps to about 0.44. */
  const G = 0.6;       // the globe: a clear band of shell round the orb
  const RO = 0.7;      // the orbit ring
  const PERSP = 0.11;

  const COLOURS = { off: [150, 196, 182], busy: [255, 202, 22], on: [79, 220, 188], fail: [255, 112, 132] };
  const COLOURS_WHITE = { off: [60, 96, 86], busy: [190, 134, 0], on: [16, 146, 116], fail: [196, 38, 68] };
  const PRESENCE = { off: 0.7, busy: 1, on: 1, fail: 0.85 };
  const SPIN = { off: 0.09, busy: 0.0, on: 0.0, fail: 0.02 };
  const ORBIT = { off: 0.22, busy: 1.1, on: 0.45, fail: 0.06 };

  let mode = hero.dataset.state || 'off';
  let col = (COLOURS[mode] || COLOURS.off).slice();
  let presence = 0;
  let yaw = -0.6, pitch = 0.32, want = null;    // want: {yaw, pitch} to face the route
  let orbit = 0;
  let clock = 0;
  let homeCode = 'ir', exitCode = '';
  let route = null;          // {pts: [[x,y,z]...], a, b}
  let packets = [];
  let flights = [];          // probe and chatter arcs: {pts, t, dur, hold, kind}
  let rate = { down: 0, up: 0 };
  let owed = { down: 0, up: 0 };
  let nextFlight = 1.5;
  let shock = -1;            // the handshake ring, 0..1 while it runs
  let pulse = 0;
  let broken = 0;            // the break, 0..1
  let last = 0, raf = 0;
  let W = 0;                 // the stage's width, CSS px

  const white = () => document.documentElement.dataset.theme === 'white';
  const target = () => ((white() ? COLOURS_WHITE : COLOURS)[mode] || COLOURS.off);
  const neutral = () => (white() ? [70, 84, 80] : [176, 190, 186]);
  const rgba = (c, a) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${Math.max(0, Math.min(1, a)).toFixed(3)})`;
  const ease = (from, to, k) => from + (to - from) * k;
  const wrap = (a) => ((a + Math.PI) % TAU + TAU) % TAU - Math.PI;

  /* A great-circle arc from a to b, lifted off the surface in the middle -
     higher the further it goes, as flight paths are drawn. */
  function arc(a, b, steps) {
    const dot = Math.max(-1, Math.min(1, a[0] * b[0] + a[1] * b[1] + a[2] * b[2]));
    const om = Math.acos(dot);
    const so = Math.sin(om) || 1e-6;
    // Kept low: a far probe lifted higher reaches the title over the orb.
    const lift = 0.05 + 0.16 * om / Math.PI;
    const pts = [];
    for (let i = 0; i <= steps; i++) {
      const t = i / steps;
      const ka = Math.sin((1 - t) * om) / so, kb = Math.sin(t * om) / so;
      const h = 1 + lift * Math.sin(Math.PI * t);
      pts.push([(a[0] * ka + b[0] * kb) * h, (a[1] * ka + b[1] * kb) * h, (a[2] * ka + b[2] * kb) * h]);
    }
    return pts;
  }

  /* Globe space to the view: turn the longitude to the front, tilt the
     latitude to the middle. z > 0 is toward the viewer. */
  let cy_ = 1, sy_ = 0, cp_ = 1, sp_ = 0;
  function turn() { cy_ = Math.cos(yaw); sy_ = Math.sin(yaw); cp_ = Math.cos(pitch); sp_ = Math.sin(pitch); }
  function view(v, out) {
    const x = v[0] * cy_ - v[2] * sy_;
    const z1 = v[2] * cy_ + v[0] * sy_;
    out[0] = x;
    out[1] = v[1] * cp_ - z1 * sp_;
    out[2] = z1 * cp_ + v[1] * sp_;
    return out;
  }
  const tmp = [0, 0, 0], tmp2 = [0, 0, 0];
  let CX = 0, CY = 0;
  function screen(p, r, out) {
    const k = 1 / (1 - PERSP * p[2]);
    out[0] = CX + p[0] * r * k;
    out[1] = CY - p[1] * r * k;
    return out;
  }

  /* Facing for a route: its midpoint up and to the left, near the edge of
     the globe, so the arc rises out past the orb's outline instead of being
     painted across its face. */
  function facing(a, b) {
    const m = [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
    const l = Math.hypot(m[0], m[1], m[2]) || 1;
    const lat = Math.asin(m[1] / l), lon = Math.atan2(m[0] / l, m[2] / l);
    return { yaw: lon + 0.62, pitch: lat - 0.52 };
  }

  /* A polyline in globe space, from t0 to t1 of its length, split by side:
     near segments on the front canvas, far ones behind (and fainter). */
  function strokePath(pts, t0, t1, radius, colour, alpha, width) {
    const n = pts.length - 1;
    const i0 = Math.max(0, Math.floor(t0 * n)), i1 = Math.min(n, Math.ceil(t1 * n));
    const sa = [0, 0], sb = [0, 0];
    for (let i = i0; i < i1; i++) {
      view(pts[i], tmp); view(pts[i + 1], tmp2);
      const z = (tmp[2] + tmp2[2]) / 2;
      const ctx = z > 0 ? fx : bx;
      screen(tmp, radius, sa); screen(tmp2, radius, sb);
      ctx.strokeStyle = rgba(colour, alpha * (z > 0 ? 1 : 0.42));
      ctx.lineWidth = width;
      ctx.beginPath(); ctx.moveTo(sa[0], sa[1]); ctx.lineTo(sb[0], sb[1]); ctx.stroke();
    }
  }

  function pointAt(pts, t, out) {
    const f = t * (pts.length - 1), i = Math.min(pts.length - 2, Math.floor(f)), k = f - i;
    const a = pts[i], b = pts[i + 1];
    out[0] = a[0] + (b[0] - a[0]) * k; out[1] = a[1] + (b[1] - a[1]) * k; out[2] = a[2] + (b[2] - a[2]) * k;
    return out;
  }

  function setRoute() {
    const a = place(homeCode), b = place(exitCode);
    route = a && b && (a[0] !== b[0] || a[2] !== b[2]) ? { pts: arc(a, b, 64), a, b } : null;
    want = route ? facing(a, b) : null;
  }

  function size() {
    const dpr = Math.min(devicePixelRatio || 1, 2);
    const w = back.clientWidth, h = back.clientHeight;
    if (!w || !h) return false;
    for (const c of [back, front]) {
      const pw = Math.round(w * dpr), ph = Math.round(h * dpr);
      if (c.width !== pw || c.height !== ph) { c.width = pw; c.height = ph; }
      c.getContext('2d').setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    const stage = back.parentElement;
    W = stage ? stage.clientWidth : w / 1.8;
    CX = w / 2; CY = h / 2;
    return true;
  }

  const perSecond = (bps) => (bps > 0 ? Math.min(9, 0.6 + Math.log10(1 + bps / 3000) * 2.1) : 0);

  function launch(a, b, kind, dur) {
    flights.push({ pts: arc(a, b, 40), t: 0, dur, hold: 0.35, kind });
  }

  function dot(ctx, x, y, r, style) {
    ctx.fillStyle = style;
    ctx.beginPath(); ctx.arc(x, y, r, 0, TAU); ctx.fill();
  }

  function frame(now) {
    raf = 0;
    const dt = last ? Math.min(0.05, (now - last) / 1000) : 0.016;
    last = now;
    // Stopped under a sheet too, as sphere.js is: the picker and settings
    // are opaque dialogs, and drawing both canvases every frame behind one
    // left the page no idle time - the picker's list, built a batch per
    // idle callback, then took seconds to fill in. Started again by the
    // observer on data-covered below.
    if (document.hidden || document.body.dataset.covered === '1') { last = 0; return; }
    if (!size()) { schedule(); return; }
    clock += dt;

    const tc = target();
    for (let i = 0; i < 3; i++) col[i] = ease(col[i], tc[i], Math.min(1, dt * 4));
    presence = ease(presence, PRESENCE[mode] || 0.7, Math.min(1, dt * 2.5));
    broken = ease(broken, mode === 'fail' ? 1 : 0, Math.min(1, dt * 2.2));

    // Turning: free while idle, toward the route otherwise, and a slow sway
    // once it is there so the globe never looks frozen.
    if (want && mode !== 'off') {
      const sway = mode === 'on' ? 0.16 * Math.sin(clock * 0.22) : 0;
      yaw += wrap(want.yaw + sway - yaw) * Math.min(1, dt * 1.6);
      pitch = ease(pitch, want.pitch, Math.min(1, dt * 1.6));
    } else {
      yaw += (SPIN[mode] || 0.05) * dt;
      pitch = ease(pitch, 0.3, Math.min(1, dt * 0.8));
    }
    turn();
    orbit += (ORBIT[mode] || 0.2) * dt;

    const w = back.clientWidth, h = back.clientHeight;
    bx.clearRect(0, 0, w, h); fx.clearRect(0, 0, w, h);
    const R = W * G;
    const body = W * 0.4;          // inside this, behind, the orb covers it
    const ink = neutral();
    const pr = presence;
    const sp = [0, 0];
    const hidden = () => {
      const dx = sp[0] - CX, dy = sp[1] - CY;
      return tmp[2] < 0 && dx * dx + dy * dy < body * body;
    };

    // The shell. Near dots brighter; far ones faint and, behind the body,
    // not drawn at all since the orb is in front of them.
    for (const d of DOTS) {
      view(d, tmp); screen(tmp, R, sp);
      if (hidden()) continue;
      const a = (tmp[2] > 0 ? 0.13 + 0.27 * tmp[2] : 0.06 + 0.06 * (1 + tmp[2])) * pr;
      const s = tmp[2] > 0 ? 1.15 : 0.9;
      bx.fillStyle = rgba(ink, a);
      bx.fillRect(sp[0] - s / 2, sp[1] - s / 2, s, s);
    }

    // The equator and one meridian, the faintest hairlines: enough to read
    // the shell as a globe that turns, not a cloud.
    const line = (fn, alpha) => {
      const STEPS = 72; let px = 0, py = 0;
      for (let i = 0; i <= STEPS; i++) {
        view(fn(i / STEPS * TAU), tmp); screen(tmp, R, sp);
        if (i && !hidden()) {
          bx.strokeStyle = rgba(col, alpha * pr * (tmp[2] > 0 ? 1 : 0.5));
          bx.lineWidth = 0.8;
          bx.beginPath(); bx.moveTo(px, py); bx.lineTo(sp[0], sp[1]); bx.stroke();
        }
        px = sp[0]; py = sp[1];
      }
    };
    line((a) => [Math.sin(a), 0, Math.cos(a)], 0.14);
    line((a) => [0, Math.sin(a), Math.cos(a)], 0.08);

    // The countries. The ones this app can reach show as nodes; the rest
    // are only a little brighter than the shell.
    for (const n of NODES) {
      view(n.v, tmp); screen(tmp, R, sp);
      if (hidden()) continue;
      const near = tmp[2] > 0 ? 1 : 0.45;
      dot(bx, sp[0], sp[1], n.known ? 1.35 : 0.9,
          n.known ? rgba(col, (0.34 + 0.3 * Math.max(0, tmp[2])) * near * pr)
            : rgba(ink, 0.22 * near * pr));
    }

    // Arcs that come and go: background chatter while idle, probes while
    // looking for an exit.
    nextFlight -= dt;
    if (nextFlight <= 0) {
      const known = NODES.filter((n) => n.known);
      const pool = known.length > 3 ? known : NODES;
      const pick = () => pool[(Math.random() * pool.length) | 0];
      if (mode === 'busy') {
        launch(place(homeCode) || pick().v, pick().v, 'probe', 0.55 + Math.random() * 0.35);
        nextFlight = 0.22 + Math.random() * 0.2;
      } else if (mode === 'off') {
        // Two nodes on the near side, so the arc is seen.
        let a = null, b = null;
        for (let k = 0; k < 14 && !(a && b); k++) {
          const n = pick(); view(n.v, tmp);
          if (tmp[2] > 0.25) { if (!a) a = n; else if (n !== a) b = n; }
        }
        if (a && b) launch(a.v, b.v, 'chatter', 1.3);
        nextFlight = 2.2 + Math.random() * 2.6;
      } else {
        nextFlight = 1;
      }
    }
    flights = flights.filter((f) => (f.t += dt / f.dur) < 1 + f.hold / f.dur + 0.6);
    for (const f of flights) {
      const head = Math.min(1, f.t);
      const fade = f.t <= 1 ? 1 : Math.max(0, 1 - (f.t - 1) / 0.6);
      const tail = Math.max(0, head - (f.kind === 'probe' ? 0.45 : 0.7));
      const c = f.kind === 'chatter' ? ink : col;
      const a = (f.kind === 'chatter' ? 0.3 : 0.5) * fade * pr;
      strokePath(f.pts, f.t > 1 ? Math.min(1, (f.t - 1) * 1.6) : tail, head, R, c, a, 0.9);
      if (f.t < 1) {
        view(pointAt(f.pts, head, tmp2), tmp); screen(tmp, R, sp);
        dot(tmp[2] > 0 ? fx : bx, sp[0], sp[1], 1.3, rgba(c, a * 1.6));
      }
    }

    // The route.
    if (route && mode !== 'off') {
      const pts = route.pts;
      if (mode === 'busy') {
        const drawn = (clock * 0.85) % 1.25;
        strokePath(pts, 0, 1, R, col, 0.14 * pr, 1);
        strokePath(pts, Math.max(0, drawn - 0.55), Math.min(1, drawn), R, col, 0.95 * pr, 1.4);
      } else if (mode === 'fail') {
        const g = 0.04 + 0.16 * broken;
        strokePath(pts, 0, 0.5 - g, R, col, 0.75 * pr, 1.3);
        strokePath(pts, 0.5 + g, 1, R, col, 0.45 * pr, 1.3);
      } else {
        strokePath(pts, 0, 1, R, col, 0.5 * pr, 1.2);
        // Packets: down the route from the exit (bright), up it from you.
        owed.down += (rate.down ? perSecond(rate.down) : 2) * dt;
        owed.up += (rate.up ? perSecond(rate.up) * 0.55 : 0.6) * dt;
        while (owed.down >= 1) { owed.down -= 1; packets.push({ t: 0, dir: -1, life: 1.3 + Math.random() * 0.4 }); }
        while (owed.up >= 1) { owed.up -= 1; packets.push({ t: 0, dir: 1, life: 1.7 + Math.random() * 0.5 }); }
      }
    }
    if (mode !== 'on') { owed.down = owed.up = 0; }
    packets = packets.filter((p) => (p.t += dt / p.life) < 1 && route && mode === 'on');
    for (const p of packets) {
      const pos = p.dir > 0 ? p.t : 1 - p.t;
      const len = 0.09;
      const from = p.dir > 0 ? Math.max(0, pos - len) : pos;
      const to = p.dir > 0 ? pos : Math.min(1, pos + len);
      const bright = p.dir < 0 ? 1 : 0.55;
      // The trail in four steps, brighter toward the head.
      for (let k = 0; k < 4; k++) {
        const a0 = from + (to - from) * k / 4, a1 = from + (to - from) * (k + 1) / 4;
        const kk = p.dir > 0 ? (k + 1) / 4 : (4 - k) / 4;
        strokePath(route.pts, a0, a1, R, col, bright * kk * kk * pr, 1.5);
      }
      view(pointAt(route.pts, pos, tmp2), tmp); screen(tmp, R, sp);
      dot(tmp[2] > 0 ? fx : bx, sp[0], sp[1], p.dir < 0 ? 1.6 : 1.2,
          rgba(p.dir < 0 ? [235, 255, 248] : col, bright * pr));
    }

    // Where you are, and where it comes out.
    if (route && mode !== 'off') {
      const me = white() ? [30, 40, 38] : [235, 245, 241];
      for (const [v, isExit] of [[route.a, false], [route.b, true]]) {
        view(v, tmp); screen(tmp, R, sp);
        const ctx = tmp[2] > 0 ? fx : bx;
        const near = tmp[2] > 0 ? 1 : 0.45;
        if (isExit) {
          dot(ctx, sp[0], sp[1], 2.4, rgba(col, 0.95 * near * pr));
          if (mode === 'on') {
            pulse = (pulse + dt / 2.2) % 1;
            ctx.strokeStyle = rgba(col, (1 - pulse) * 0.7 * near * pr);
            ctx.lineWidth = 1;
            ctx.beginPath(); ctx.arc(sp[0], sp[1], 2.4 + pulse * 13, 0, TAU); ctx.stroke();
          }
        } else {
          ctx.strokeStyle = rgba(me, 0.8 * near * pr);
          ctx.lineWidth = 1.1;
          ctx.beginPath(); ctx.arc(sp[0], sp[1], 3, 0, TAU); ctx.stroke();
          dot(ctx, sp[0], sp[1], 1, rgba(me, 0.8 * near * pr));
        }
      }
    }

    // The orbit: a ring tipped nearly edge-on and rolled off the level, its
    // far half behind the orb and its near half across it, with three
    // satellites trailing light. Faster while looking, slow when settled.
    const ROLL = -0.32, INC = 0.27;
    const cr = Math.cos(ROLL), sr = Math.sin(ROLL);
    const ro = W * RO;
    const at = (th, out) => {
      const x = Math.cos(th), yy = Math.sin(th) * INC;
      out[0] = CX + (x * cr - yy * sr) * ro;
      out[1] = CY - (x * sr + yy * cr) * ro;
      return Math.sin(th);
    };
    {
      const STEPS = 96; const a = [0, 0], b = [0, 0];
      for (let i = 0; i < STEPS; i++) {
        const z = (at(i / STEPS * TAU, a) + at((i + 1) / STEPS * TAU, b)) / 2;
        const ctx = z > 0 ? fx : bx;
        ctx.strokeStyle = rgba(col, (z > 0 ? 0.26 : 0.12) * pr);
        ctx.lineWidth = 0.9;
        ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
      }
      for (let s = 0; s < 3; s++) {
        const th = orbit + s * TAU / 3 + (s === 1 ? 0.4 : 0);
        const TRAIL = 0.7, N = 14;
        for (let k = 0; k < N; k++) {
          const t0 = th - TRAIL * (1 - k / N), t1 = th - TRAIL * (1 - (k + 1) / N);
          const z = (at(t0, a) + at(t1, b)) / 2;
          const ctx = z > 0 ? fx : bx;
          ctx.strokeStyle = rgba(col, ((k + 1) / N) ** 2 * 0.75 * pr * (z > 0 ? 1 : 0.5));
          ctx.lineWidth = 1.4;
          ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
        }
        const z = at(th, a);
        dot(z > 0 ? fx : bx, a[0], a[1], s === 0 ? 2.2 : 1.6, rgba(col, (z > 0 ? 1 : 0.5) * pr));
      }
    }

    // The handshake: once, as it connects - a ring leaving the orb.
    if (shock >= 0) {
      shock += dt / 1.3;
      if (shock >= 1) shock = -1;
      else {
        const e = 1 - (1 - shock) ** 3;
        bx.strokeStyle = rgba(col, (1 - shock) * 0.55 * pr);
        bx.lineWidth = 1.2;
        // Out to just past the globe, never as far as the text above and below.
        bx.beginPath(); bx.arc(CX, CY, W * (0.4 + 0.27 * e), 0, TAU); bx.stroke();
      }
    }

    if (!still.matches) schedule();
  }

  function schedule() { if (!raf) raf = requestAnimationFrame(frame); }

  new MutationObserver(() => {
    const was = mode;
    mode = hero.dataset.state || 'off';
    if (mode === 'on' && was !== 'on') { shock = 0; pulse = 0; }
    if (mode !== 'on') rate = { down: 0, up: 0 };
    if (mode !== 'busy') flights = flights.filter((f) => f.kind !== 'probe');
    if (still.matches) { presence = PRESENCE[mode] || 0.7; broken = mode === 'fail' ? 1 : 0; }
    schedule();
  }).observe(hero, { attributes: true, attributeFilter: ['data-state'] });
  new MutationObserver(schedule)
    .observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  document.addEventListener('visibilitychange', schedule);
  new MutationObserver(schedule)
    .observe(document.body, { attributes: true, attributeFilter: ['data-covered'] });
  if ('ResizeObserver' in window) new ResizeObserver(schedule).observe(back);
  if (still.addEventListener) still.addEventListener('change', schedule);

  if (still.matches) presence = PRESENCE[mode] || 0.7;
  schedule();

  window.netRing = {
    /* What app.js hands on from window.onTraffic; null when it stops. */
    feed(t) {
      rate = t && t.live ? { down: t.downRate || 0, up: t.upRate || 0 } : { down: 0, up: 0 };
    },
    /* Where you are, where it goes out, and every country on offer. Cheap
       to call on every render: nothing is rebuilt unless something moved. */
    route(home, exit, known) {
      home = String(home || 'ir').toLowerCase();
      exit = String(exit || '').toLowerCase();
      if (home === 'uk') home = 'gb';
      if (exit === 'uk') exit = 'gb';
      if (home !== homeCode || exit !== exitCode) {
        homeCode = home; exitCode = exit; setRoute(); schedule();
      }
      if (known && known.length) {
        const set = new Set(known.map((k) => {
          const c = String(k).toLowerCase();
          return c === 'uk' ? 'gb' : c;
        }));
        for (const n of NODES) n.known = set.has(n.code);
      }
    },
  };
})();
