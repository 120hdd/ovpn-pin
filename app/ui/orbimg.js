/* The connection core, drawn from the picture of it.

   The orb is the mockup's own, cut out of it pixel for pixel (orb.png, a
   soft matte: at the outline each pixel's alpha comes from its brightness
   against the measured background, and the background's share is taken
   back out of its colour). No shape is guessed at.

   Measured, not chosen: in the mockup the ball's radius is 0.71 of the
   ring's (124 px against 174), and in orb.png it is 0.947 of the image's
   half-width. The canvas sits inside a ring of radius 108/107 of its own
   half-width, so the ball is drawn at 0.717 of that.

   Motion is one of four styles, read from the canvas's data-motion:
     float  a slow rise and fall with the faintest sway
     spin   a slow turn in the plane, all the way round
     pulse  a breath in and out
     still  no movement; a soft light passes over it now and then
   Each runs at the state's pace. Colour: the teal is replaced by the
   hero's --blob-b at each pixel's own brightness; white stays white, so
   the same orb reads silver, amber, teal, rose. Both ease. Same contract
   as sphere.js - window.OrbCore.init(canvas) -> true if it can draw. */

(function () {
  'use strict';

  const VERT = `#version 300 es
  in vec2 a_pos;
  void main() { gl_Position = vec4(a_pos, 0.0, 1.0); }`;

  const FRAG = `#version 300 es
  precision highp float;
  uniform sampler2D u_img;
  uniform vec2  u_res;
  uniform float u_roll;
  uniform float u_scale;
  uniform vec2  u_shift;
  uniform float u_sweep;
  uniform float u_sweepAt;
  uniform vec3  u_tint;
  uniform vec2  u_beadA;     // the two beads on the ring, in canvas half-widths
  uniform vec2  u_beadB;
  uniform vec3  u_colA;
  uniform vec3  u_colB;
  uniform float u_power;     // how strongly they light the orb
  uniform float u_sat;       // colour strength
  uniform float u_t;         // the shape's clock
  uniform float u_morph;     // how far the shape moves
  uniform float u_reach;     // how far a bead's colour spreads over the orb
  out vec4 o_col;

  // One bead's light on the orb at P with normal n: Lambert toward the
  // bead, a rim where the outline faces it, both falling off with distance.
  vec3 beadLight(vec2 bead, vec3 col, vec3 P, vec3 n, vec3 ns) {
    vec3 L3 = vec3(bead, 0.30);
    vec3 d = L3 - P;
    float dist = length(d);
    vec3 L = d / dist;
    // Close and local: strong within a third of the ball of the bead,
    // nearly gone across from it.
    float fall = exp(-dist * dist * 5.0);
    float diff = max(dot(n, L), 0.0);
    float toward = max(dot(normalize(ns.xy + 1e-4), normalize(bead)), 0.0);
    float rim = pow(1.0 - clamp(ns.z, 0.0, 1.0), 1.8) * toward;
    return col * (diff * 1.3 + rim * 1.8) * fall;
  }

  const float BALL_IN_IMAGE = 0.947;
  uniform float u_ballK;     // ball radius / canvas half-width, measured off the page
  const vec3  TEAL = vec3(0.655, 0.906, 0.875);   // the mockup's lit teal, measured

  mat2 rot(float a) { float c = cos(a), s = sin(a); return mat2(c, -s, s, c); }

  void main() {
    vec2 uv = (gl_FragCoord.xy * 2.0 - u_res) / min(u_res.x, u_res.y);
    vec2 b = (uv - u_shift) / (u_ballK * u_scale);
    b = rot(u_roll) * b;
    // The shape moves, as the old orb's did: a twist that travels out from
    // the middle, and two slow waves across it. The folds flow and the
    // outline with them.
    float rb = length(b);
    float ang = u_morph * 0.55 * sin(rb * 3.2 - u_t * 1.3) * smoothstep(1.1, 0.15, rb);
    b = rot(ang) * b;
    b += u_morph * 0.055 * vec2(sin(b.y * 3.1 + u_t * 1.1), sin(b.x * 2.7 - u_t * 0.9));
    vec2 s = b * BALL_IN_IMAGE;
    vec2 tuv = vec2(s.x * 0.5 + 0.5, 0.5 - s.y * 0.5);
    if (any(lessThan(tuv, vec2(0.0))) || any(greaterThan(tuv, vec2(1.0)))) { o_col = vec4(0.0); return; }

    // Premultiplied throughout, so filtering never drags in a dark fringe.
    vec4 c = texture(u_img, tuv);
    // The outline softened by a pixel on screen: alpha averaged over a small
    // cross the size of one screen pixel in the picture.
    vec2 d = fwidth(tuv) * 0.75;
    float a = (c.a * 2.0
             + texture(u_img, tuv + vec2(d.x, 0.0)).a + texture(u_img, tuv - vec2(d.x, 0.0)).a
             + texture(u_img, tuv + vec2(0.0, d.y)).a + texture(u_img, tuv - vec2(0.0, d.y)).a) / 6.0;
    if (a <= 0.002) { o_col = vec4(0.0); return; }
    vec3 rgb = c.a > 0.002 ? c.rgb / c.a : vec3(0.0);

    // The teal's hue replaced by the state's colour at this pixel's own
    // brightness; untouched when the state's colour is the teal itself.
    float tealness = clamp((rgb.g - rgb.r) * 2.6, 0.0, 1.0);
    float lum = dot(rgb, vec3(0.2126, 0.7152, 0.0722));
    float tl = dot(TEAL, vec3(0.2126, 0.7152, 0.0722));
    float same = 1.0 - smoothstep(0.0, 0.08, distance(u_tint, TEAL));
    // The orb itself is grey: its colour comes only from the beads. The
    // teal side of the picture is a little darker than its white side, so
    // the grey keeps the drawing's light and shade.
    float l2 = lum;
    rgb = vec3(l2) * vec3(0.96, 0.98, 1.0);

    // Lit by the two beads. The orb is taken as a ball for the broad light,
    // and the picture's own shading gives the folds something to catch it.
    vec2 cuv = (uv - u_shift);
    float R = u_ballK * u_scale;
    float rr = clamp(dot(cuv, cuv) / (R * R), 0.0, 1.0);
    vec3 ns = normalize(vec3(cuv / R, sqrt(1.0 - rr)));
    vec2 dl = vec2(dFdx(l2), dFdy(l2)) * 9.0;
    vec3 n = normalize(ns + vec3(-dl, 0.0));
    vec3 P = vec3(cuv, ns.z * R);
    // Near each bead the orb takes the bead's colour, at its own brightness,
    // so the colour travels round the orb as the beads do.
    float kr = 2.6 / (u_reach * u_reach);
    float inA = exp(-dot(cuv - u_beadA, cuv - u_beadA) * kr);
    float inB = exp(-dot(cuv - u_beadB, cuv - u_beadB) * kr);
    float shade = 0.25 + 1.05 * l2;
    vec3 tinted = rgb;
    tinted = mix(tinted, u_colA * shade, clamp(inA * u_power * u_sat * 0.9, 0.0, 0.95));
    tinted = mix(tinted, u_colB * shade, clamp(inB * u_power * u_sat * 0.9, 0.0, 0.95));
    rgb = tinted;
    vec3 glow = beadLight(u_beadA, u_colA, P, n, ns) + beadLight(u_beadB, u_colB, P, n, ns);
    rgb += glow * u_power * 0.55 * (0.45 + 0.55 * l2);

    // A soft band of light across the ball.
    float r2 = clamp(dot(b, b), 0.0, 1.0);
    float band = exp(-pow((dot(b, normalize(vec2(0.8, 0.6))) - u_sweepAt) * 2.4, 2.0));
    rgb += vec3(1.0) * u_sweep * band * (1.0 - r2);

    rgb = clamp(rgb, 0.0, 1.0);
    o_col = vec4(rgb * a, a);
  }`;

  // Pace of each state, and how much light passes over it.
  // Every state moves the same way - the calm of "not connected" - and
  // differs only in colour and in how strongly the beads light the orb.
  const MOTION = { pace: 1.0, sweep: 0.00, morph: 0.60 };
  const STATES = {
    off:   { ...MOTION, power: 1.00, sat: 1.00 },   // not connected
    busy:  { ...MOTION, power: 1.35, sat: 1.45 },   // connecting
    on:    { ...MOTION, power: 1.40, sat: 1.45 },   // connected
    ended: { ...MOTION, power: 1.25, sat: 1.40 },   // disconnected
    fail:  { ...MOTION, power: 1.30, sat: 1.45 },   // failed
  };

  const TEAL = [0.655, 0.906, 0.875];

  /* A colour as the page reports it. Both forms: a registered custom
     property (the page tweens the state's colours) comes back as
     rgb(r, g, b), not as the #rrggbb it was written in - and reading only
     the second left every bead falling back to teal. */
  function hexToRgb(v) {
    const t = String(v || '').trim();
    const m = /^#?([0-9a-f]{6})$/i.exec(t);
    if (m) {
      const n = parseInt(m[1], 16);
      return [(n >> 16 & 255) / 255, (n >> 8 & 255) / 255, (n & 255) / 255];
    }
    const r = /^rgba?\(\s*([\d.]+)[\s,]+([\d.]+)[\s,]+([\d.]+)/i.exec(t);
    return r ? [r[1] / 255, r[2] / 255, r[3] / 255] : null;
  }

  window.OrbCore = {
    init(canvas) {
      let gl;
      try {
        gl = canvas.getContext('webgl2', { alpha: true, premultipliedAlpha: true, antialias: false });
      } catch (_) { gl = null; }
      if (!gl) return false;

      function shader(type, src) {
        const s = gl.createShader(type);
        gl.shaderSource(s, src);
        gl.compileShader(s);
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
          console.error('orb shader:', gl.getShaderInfoLog(s));
          return null;
        }
        return s;
      }
      const vs = shader(gl.VERTEX_SHADER, VERT);
      const fs = shader(gl.FRAGMENT_SHADER, FRAG);
      if (!vs || !fs) return false;
      const prog = gl.createProgram();
      gl.attachShader(prog, vs);
      gl.attachShader(prog, fs);
      gl.bindAttribLocation(prog, 0, 'a_pos');
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
        console.error('orb link:', gl.getProgramInfoLog(prog));
        return false;
      }
      gl.useProgram(prog);
      gl.bindVertexArray(gl.createVertexArray());
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      gl.clearColor(0, 0, 0, 0);

      const U = {};
      for (const k of ['u_img', 'u_res', 'u_roll', 'u_scale', 'u_shift', 'u_sweep', 'u_sweepAt', 'u_tint',
                       'u_beadA', 'u_beadB', 'u_colA', 'u_colB', 'u_power', 'u_sat', 'u_t', 'u_morph', 'u_reach',
                       'u_ballK']) {
        U[k] = gl.getUniformLocation(prog, k);
      }

      const tex = gl.createTexture();
      let loaded = false;
      const img = new Image();
      img.onload = () => {
        gl.bindTexture(gl.TEXTURE_2D, tex);
        gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
        gl.generateMipmap(gl.TEXTURE_2D);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        loaded = true;
      };
      img.src = canvas.dataset.src || 'orb.png';

      const hero = canvas.closest('.hero') || document.getElementById('hero') || document.documentElement;
      function targets() {
        const s = STATES[hero.dataset.state] || STATES.off;
        const cs = getComputedStyle(hero);
        const accent = hexToRgb(cs.getPropertyValue('--bead-a')) || [0.44, 0.89, 0.78];
        const second = hexToRgb(cs.getPropertyValue('--bead-b')) || [0.92, 0.95, 1.0];
        return { ...s, tint: hexToRgb(cs.getPropertyValue('--blob-b')) || TEAL, colA: accent, colB: second };
      }
      let want = targets();
      const cur = { ...want, tint: want.tint.slice(), colA: want.colA.slice(), colB: want.colB.slice() };
      // The beads are driven from here rather than by CSS, so the light on
      // the orb is always exactly where the bead is.
      const orbits = Array.from(hero.querySelectorAll('.orbit'));
      for (const el of orbits) el.style.animation = 'none';
      let angA = 0.84, angB = 4.36;
      new MutationObserver(() => { want = targets(); })
        .observe(hero, { attributes: true, attributeFilter: ['data-state', 'data-scheme', 'style'] });

      function resize() {
        const dpr = Math.min(2, window.devicePixelRatio || 1);
        const w = Math.max(1, Math.round(canvas.clientWidth * dpr));
        const h = Math.max(1, Math.round(canvas.clientHeight * dpr));
        if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
        gl.viewport(0, 0, canvas.width, canvas.height);
      }

      const still = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
      let t = 0;
      let real = 0;
      let last = performance.now();
      const ease = (x, y, k) => x + (y - x) * k;

      // Each style as roll (radians), scale, and shift (in canvas half-widths).
      // Each style as roll (radians), scale, and shift (in canvas half-widths).
      // Sizes and distances never grow with the state's pace - only the
      // clock does - so connecting is quicker, not bigger.
      function pose(style, t, amp) {
        switch (style) {
          case 'spin':
            return { roll: -t * 0.15, scale: 1.0, sx: 0, sy: 0 };
          case 'pulse': {
            const k = 0.5 + 0.5 * Math.sin(t * 1.0);
            return { roll: 0, scale: 1.0 + 0.03 * amp * k, sx: 0, sy: 0 };
          }
          case 'sway':
            return { roll: 0.17 * amp * Math.sin(t * 0.35), scale: 1.0, sx: 0, sy: 0 };
          case 'liquid':
          case 'still':
            return { roll: 0, scale: 1.0, sx: 0, sy: 0 };
          case 'float':
          default:
            return { roll: 0.06 * amp * Math.sin(t * 0.5), scale: 1.0 + 0.01 * amp * Math.sin(t * 0.8 + 1.2),
                     sx: 0, sy: 0.045 * amp * Math.sin(t * 0.8) };
        }
      }

      let tick = 0;
      function frame(now) {
        if (!canvas.isConnected) return;   // replaced: this one is done
        // Nothing to draw for under a sheet (see body[data-covered] in app.js).
        if (document.hidden || document.body.dataset.covered === '1') {
          last = now;
          requestAnimationFrame(frame);
          return;
        }
        const dt = Math.min(0.05, (now - last) / 1000);
        last = now;
        // The page crossfades the state's colours over most of a second, so
        // they are read again every few frames rather than once on the
        // change - once would catch them at the start of the fade.
        if ((++tick % 6) === 0) want = targets();
        const k = 1 - Math.exp(-dt * 2.5);
        cur.pace = ease(cur.pace, want.pace, k);
        cur.sweep = ease(cur.sweep, want.sweep, k);
        cur.power = ease(cur.power, want.power, k);
        cur.sat = ease(cur.sat, want.sat, k);
        cur.morph = ease(cur.morph, want.morph, k);
        for (let i = 0; i < 3; i++) {
          cur.colA[i] = ease(cur.colA[i], want.colA[i], k);
          cur.colB[i] = ease(cur.colB[i], want.colB[i], k);
        }
        for (let i = 0; i < 3; i++) cur.tint[i] = ease(cur.tint[i], want.tint[i], k);
        // Per-orb settings from its canvas, read each frame so they can be
        // changed live: motion style, how much it moves and changes shape,
        // overall speed, and how far the beads' colour spreads.
        const ds = canvas.dataset;
        const speed = parseFloat(ds.speed || '1');
        const amp = parseFloat(ds.amp || '1');
        const morphK = parseFloat(ds.morph || '1');
        const reach = parseFloat(ds.reach || '1.35');
        if (!still) {
          t += dt * cur.pace * speed; real += dt * speed;
          // One bead goes round in about 26 s and the other back in about
          // 38 s at rest; both much faster while connecting.
          const run = cur.pace * speed;
          angA += dt * 0.242 * run;
          angB -= dt * 0.165 * run;
        }
        if (orbits[0]) orbits[0].style.transform = `rotate(${angA}rad)`;
        if (orbits[1]) orbits[1].style.transform = `rotate(${angB}rad)`;
        const style = canvas.dataset.motion || 'still';
        const p = still ? pose('still', 0, 0) : pose(style, t, amp);
        // The still style is the one that leans on the light to stay alive.
        const sweep = style === 'still' ? Math.max(cur.sweep, 0.07) : cur.sweep;
        resize();
        gl.clear(gl.COLOR_BUFFER_BIT);
        if (loaded) {
          gl.uniform1i(U.u_img, 0);
          gl.uniform2f(U.u_res, canvas.width, canvas.height);
          gl.uniform1f(U.u_roll, p.roll);
          gl.uniform1f(U.u_scale, p.scale);
          gl.uniform2f(U.u_shift, p.sx, p.sy);
          gl.uniform1f(U.u_sweep, sweep);
          gl.uniform1f(U.u_sweepAt, ((real * 0.32 * cur.pace) % 3.4) - 1.7);
          gl.uniform3fv(U.u_tint, cur.tint);
          // A CSS rotation of a from the top: x = sin a, y (up) = cos a. Where
          // the beads and the ring sit is measured against the canvas, so a
          // window of any size keeps them where they are drawn. The ring is
          // r=108 in a 222 viewBox; in the mockup the ball's radius is 0.71
          // of the ring's.
          const half = Math.max(1, canvas.clientWidth / 2);
          const stageHalf = orbits[0] ? orbits[0].clientWidth / 2 : half * 111 / 107;
          const BR = stageHalf / half;
          gl.uniform1f(U.u_ballK, 0.71 * (108 / 111) * stageHalf / half);
          gl.uniform2f(U.u_beadA, Math.sin(angA) * BR, Math.cos(angA) * BR);
          gl.uniform2f(U.u_beadB, Math.sin(angB) * BR, Math.cos(angB) * BR);
          gl.uniform3fv(U.u_colA, cur.colA);
          gl.uniform3fv(U.u_colB, cur.colB);
          gl.uniform1f(U.u_t, t);
          const shapeMoves = style === 'liquid' ? 1.6 : style === 'still' ? 0.25 : 1.0;
          gl.uniform1f(U.u_morph, still ? 0.0 : cur.morph * morphK * shapeMoves);
          gl.uniform1f(U.u_reach, reach);
          gl.uniform1f(U.u_power, cur.power);
          gl.uniform1f(U.u_sat, cur.sat);
          gl.drawArrays(gl.TRIANGLES, 0, 3);
        }
        requestAnimationFrame(frame);
      }
      requestAnimationFrame(frame);
      return true;
    },
  };
})();
